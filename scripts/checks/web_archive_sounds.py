"""Check that every sound effect the packed web code names is in the web archive.

Usage:
    python scripts/checks/web_archive_sounds.py dist/web/package/web_stage.apk

pygbag's optimizer once rewrote '.wav"' paths in the packed code to '.ogg"' while
the WAV files stayed WAV, so those effects were silent in the browser. This reads
the archive that the browser downloads, not the source tree. A path to an .mp3
also accepts the .ogg file that html_compilation.py converts it to, because the
game loads that file in the browser (ui/music_playback.py, pygame_audio_path).
"""

import re
import sys
import zipfile

# Sound effect paths are written as f"{SOUNDS_DIR}/Name.ext" or f"{c.SOUNDS_DIR}/Name.ext".
SOUND_REFERENCE = re.compile(r"SOUNDS_DIR\}/([^\"'{}]+?\.(?:wav|ogg|mp3))")


def missing_sounds(archive_path):
    """Return (sound path, packed file) for each named sound that the archive does not have."""
    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        sound_files = {name.rsplit("/", 1)[1] for name in names if "/sounds/" in name}
        references = {}
        for name in names:
            if name.endswith(".py"):
                text = archive.read(name).decode("utf-8", "replace")
                for match in SOUND_REFERENCE.finditer(text):
                    references.setdefault(match.group(1), name)
    if not references:
        raise ValueError(f"{archive_path} has no code that names a sound effect, so this check found nothing to compare.")
    missing = []
    for sound, source in sorted(references.items()):
        accepted = {sound}
        if sound.lower().endswith(".mp3"):
            accepted.add(sound[:-4] + ".ogg")
        if not accepted & sound_files:
            missing.append((sound, source))
    return missing


def main(argv):
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    missing = missing_sounds(argv[0])
    for sound, source in missing:
        print(f"{source} names {sound}, but the archive has no such sound file.")
    if missing:
        print(f"{len(missing)} sound effects would be silent in the browser.")
        return 1
    print(f"Every sound effect that the packed code names is in {argv[0]}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
