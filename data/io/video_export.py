"""Write a sequence of pictures to an MP4 video file.

Desktop versions send raw pictures to a small FFmpeg program that ships with the
game. scripts/dependencies/build_video_encoder.sh builds it. The web and Android
versions use the browser's encoder. See data/io/browser_video.py.
"""

import contextlib
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

import pygame

from data.io import browser_video
from data.io.game_files import VIDEO_ENCODERS
from data.platform import IS_WEB, LoadingSteps

#: Pictures in each second of a video.
VIDEO_FPS = 30
#: The x264 quality. A lower number keeps more detail in thin borders and small names.
VIDEO_QUALITY = 16
STATUS = "Exporting Video..."
GAME_ROOT = Path(__file__).resolve().parents[2]


def _encoder_path():
    """Find the encoder beside the audio library, or return None."""
    name = VIDEO_ENCODERS.get(platform.system())
    if name is None:
        return None
    folders = [os.environ.get("RESOURCEPATH"), getattr(sys, "_MEIPASS", None)]
    if getattr(sys, "frozen", False):
        program_folder = Path(sys.executable).parent
        folders += [program_folder, program_folder.parent / "Resources"]
    folders.append(GAME_ROOT)
    return next((str(Path(folder) / name) for folder in folders if folder and (Path(folder) / name).is_file()), None)


def problem_steps(size):
    """Return why this device cannot export videos, or None when it can.

    Use this with yield from in a loading stage. It yields None while a browser answers.
    """
    if IS_WEB:
        supported = yield from browser_video.supported_steps(size, VIDEO_FPS)
        return None if supported else "This browser cannot make MP4 videos."
    return None if _encoder_path() else "This version of the game has no video encoder."


def export_steps(path, count, size, draw):
    """Return loading stages that write one picture for each index below count.

    draw(index) returns a surface of size. The video shows VIDEO_FPS pictures each second.
    """
    steps = (browser_video.encode_steps(path, count, size, VIDEO_FPS, draw, STATUS) if IS_WEB
             else _encode(path, count, size, draw))
    return LoadingSteps(steps, count + 1)


def _encoder_command(path, size):
    return [
        _encoder_path(), "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size[0]}x{size[1]}", "-r", str(VIDEO_FPS), "-i", "pipe:0",
        # Video players expect these color rules for large pictures.
        "-vf", "scale=out_color_matrix=bt709:out_range=tv",
        "-c:v", "libx264", "-crf", str(VIDEO_QUALITY), "-pix_fmt", "yuv420p", "-movflags", "+faststart", path,
    ]


def _encode(path, count, size, draw):
    """Write to a temporary file, so a failed export keeps an existing video."""
    descriptor, part_path = tempfile.mkstemp(prefix=".timelapse-", suffix=".mp4", dir=os.path.dirname(os.path.abspath(path)))
    os.close(descriptor)
    try:
        # A pipe for the errors could fill and stop the encoder, so they go to a file.
        with tempfile.TemporaryFile() as errors:
            encoder = subprocess.Popen(
                _encoder_command(part_path, size), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=errors, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                for index in range(count):
                    yield STATUS
                    picture = pygame.image.tobytes(draw(index), "RGB")
                    try:
                        encoder.stdin.write(picture)
                    except OSError:
                        # The encoder stopped. Its exit code and message are checked below.
                        break
                yield STATUS
            except BaseException:
                encoder.kill()
                raise
            finally:
                # Closing sends the last bytes, which fails again when the encoder stopped.
                with contextlib.suppress(OSError):
                    encoder.stdin.close()
                exit_code = encoder.wait()
            if exit_code:
                errors.seek(0)
                message = errors.read().decode("utf-8", "replace").strip()
                raise RuntimeError(message or f"The video encoder stopped with code {exit_code}.")
        os.replace(part_path, path)
    finally:
        if os.path.exists(part_path):
            os.remove(part_path)
