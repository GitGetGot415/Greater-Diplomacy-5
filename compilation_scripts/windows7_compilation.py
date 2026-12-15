"""Package the game for Windows 7 SP1 (x64): a one-file executable without Windows 8+ dependencies.

Usage:
    python compilation_scripts/windows7_compilation.py [--python PATH] [--path-shim DLL] [--skip-install] [--reinstall] [--allow-host-python]

By default this locates a Windows 7-compatible Python 3.11-3.13 interpreter
(--python, GD5_WIN7_PYTHON, the current interpreter if compatible, or
C:\\Python311-Win7\\python.exe), supplies a verified Windows 7
api-ms-win-core-path-l1-1-0.dll shim if pythonXY.dll imports it, creates/reuses
a cached venv, installs Windows 7 dependencies from requirements.txt plus
PyInstaller, and builds dist/windows7.
"""

import argparse
import base64
from contextlib import ExitStack
import hashlib
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

# This script lives in compilation_scripts/ but every relative path below (dist_dir,
# the data dirs to copy, etc.) is meant to resolve against the actual project root, so
# hop up one level and put the root on sys.path before importing first-party packages.
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__" and REPO_ROOT not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import data.constants as c
from compilation_scripts import build_manifest as manifest
from compilation_scripts.build_support import distributed_files, reset_runtime_files, run_pyinstaller_build

WIN7_PYTHON_ENV = "GD5_WIN7_PYTHON"
WIN7_PATH_SHIM_ENV = "GD5_WIN7_PATH_SHIM"
DEFAULT_WIN7_PYTHONS = (
    r"C:\Python311-Win7\python.exe",
    r"C:\Python312-Win7\python.exe",
    r"C:\Python313-Win7\python.exe",
)
PATH_SHIM_DLL_NAME = "api-ms-win-core-path-l1-1-0.dll"
WINDOWS8_DLLS = frozenset({PATH_SHIM_DLL_NAME})
WINDOWS8_IMPORTS = frozenset({
    "CopyFile2",
    "CreateFile2",
    "GetSystemTimePreciseAsFileTime",
    "PathCchCombineEx",
    "PathCchSkipRoot",
    "WaitOnAddress",
    "WakeByAddressAll",
    "WakeByAddressSingle",
})
PATH_SHIM_EXPORTS = frozenset({"PathCchCombineEx", "PathCchSkipRoot", "PathCchFindExtension"})


def _resolve_explicit_python(candidate):
    if os.path.isfile(candidate):
        return os.path.abspath(candidate)
    resolved = shutil.which(candidate)
    if resolved and os.path.isfile(resolved):
        return os.path.abspath(resolved)
    raise FileNotFoundError(f"Python interpreter not found: {candidate}")


def _resolve_python(explicit_path):
    if explicit_path:
        return _resolve_explicit_python(explicit_path)
    env_path = os.environ.get(WIN7_PYTHON_ENV)
    if env_path:
        return _resolve_explicit_python(env_path)
    host_python = os.path.abspath(sys.executable)
    if _is_win7_compatible_python(host_python):
        return host_python
    for candidate in DEFAULT_WIN7_PYTHONS:
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
    return host_python


def _python_runtime_info(python_exe):
    if os.path.abspath(python_exe) == os.path.abspath(sys.executable):
        return sys.version_info[:2], sys.base_prefix, sys.prefix
    result = subprocess.run(
        [python_exe, "-c",
         "import sys; print(sys.version_info[0]); print(sys.version_info[1]); print(sys.base_prefix); print(sys.prefix)"],
        capture_output=True, text=True, check=True,
    )
    lines = result.stdout.strip().splitlines()
    return (int(lines[0]), int(lines[1])), lines[2], lines[3]


def find_python_dll(python_exe, version, base_prefix):
    """Return the path to pythonXY.dll for the target interpreter, or None."""
    dll_name = f"python{version[0]}{version[1]}.dll"
    for directory in (os.path.dirname(python_exe), base_prefix, os.path.join(base_prefix, "DLLs")):
        candidate = os.path.join(directory, dll_name)
        if os.path.isfile(candidate):
            return candidate
    return None


def _pe_rva_to_offset(sections, rva):
    for virtual_address, size, raw_pointer in sections:
        if virtual_address <= rva < virtual_address + size:
            return raw_pointer + (rva - virtual_address)
    return None


def _pe_cstr(data, offset):
    end = data.index(b"\x00", offset)
    return data[offset:end].decode("utf-8", errors="replace")


def windows8_python_dll_imports(dll_path):
    """Return Windows 8+ DLL or function imports found in pythonXY.dll."""
    if not dll_path or not os.path.isfile(dll_path):
        return []
    with open(dll_path, "rb") as handle:
        data = handle.read()
    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    num_sections = struct.unpack_from("<H", data, pe_offset + 6)[0]
    opt_size = struct.unpack_from("<H", data, pe_offset + 20)[0]
    magic = struct.unpack_from("<H", data, pe_offset + 24)[0]
    import_rva, _ = struct.unpack_from("<II", data, pe_offset + 24 + (120 if magic == 0x20B else 104))
    if not import_rva:
        return []
    sec_offset = pe_offset + 24 + opt_size
    sections = []
    for index in range(num_sections):
        vs, va, raw_size, raw_ptr = struct.unpack_from("<IIII", data, sec_offset + index * 40 + 8)
        sections.append((va, max(vs, raw_size), raw_ptr))

    step, fmt, ord_flag = (8, "<Q", 1 << 63) if magic == 0x20B else (4, "<I", 1 << 31)
    descriptor = _pe_rva_to_offset(sections, import_rva)
    found = []
    while descriptor is not None:
        ilt_rva, _, _, name_rva, iat_rva = struct.unpack_from("<IIIII", data, descriptor)
        if not name_rva:
            break
        dll = _pe_cstr(data, _pe_rva_to_offset(sections, name_rva))
        if dll.lower() in WINDOWS8_DLLS:
            found.append(dll)
        table = _pe_rva_to_offset(sections, ilt_rva or iat_rva)
        while table is not None:
            entry = struct.unpack_from(fmt, data, table)[0]
            if not entry:
                break
            if not (entry & ord_flag):
                hint_off = _pe_rva_to_offset(sections, entry)
                if hint_off is not None:
                    fn = _pe_cstr(data, hint_off + 2)
                    if fn in WINDOWS8_IMPORTS:
                        found.append(f"{dll}!{fn}")
            table += step
        descriptor += 20
    return found


def _is_path_shim_only(imports):
    return bool(imports) and all(
        item.lower() == PATH_SHIM_DLL_NAME or item.lower().startswith(PATH_SHIM_DLL_NAME + "!")
        for item in imports
    )


def _is_win7_compatible_python(python_exe):
    version, base_prefix, _ = _python_runtime_info(python_exe)
    if version < (3, 10):
        return False
    dll_path = find_python_dll(python_exe, version, base_prefix)
    imports = windows8_python_dll_imports(dll_path)
    return not imports or _is_path_shim_only(imports)


def _cache_root():
    return os.path.join(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(), "gd5-win7-build")


def _sha256_matches(path, expected):
    if not os.path.isfile(path):
        return False
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest() == expected


def _ensure_path_shim(explicit_shim, python_exe, base_prefix):
    """Return a verified Windows 7 api-ms-win-core-path-l1-1-0.dll path."""
    if explicit_shim or os.environ.get(WIN7_PATH_SHIM_ENV):
        shim = explicit_shim or os.environ[WIN7_PATH_SHIM_ENV]
        if not os.path.isfile(shim):
            raise FileNotFoundError(f"Windows 7 path shim DLL not found: {shim}")
        return os.path.abspath(shim)

    for directory in (os.path.dirname(python_exe), base_prefix, os.path.join(base_prefix, "DLLs")):
        candidate = os.path.join(directory, PATH_SHIM_DLL_NAME)
        if _sha256_matches(candidate, manifest.WINDOWS7_PATH_SHIM_DLL_SHA256):
            return candidate

    cached = os.path.join(_cache_root(), "shim", PATH_SHIM_DLL_NAME)
    if _sha256_matches(cached, manifest.WINDOWS7_PATH_SHIM_DLL_SHA256):
        return cached

    os.makedirs(os.path.dirname(cached), exist_ok=True)
    temporary = cached + ".download"
    print(f"Downloading Windows 7 {PATH_SHIM_DLL_NAME} shim...", flush=True)
    try:
        request = urllib.request.Request(
            manifest.WINDOWS7_PATH_SHIM_URL,
            headers={"User-Agent": "Greater-Diplomacy-5-Build"},
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            archive_bytes = response.read()
        if hashlib.sha256(archive_bytes).hexdigest() != manifest.WINDOWS7_PATH_SHIM_ZIP_SHA256:
            raise ValueError("Windows 7 path shim archive checksum mismatch.")
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            dll_bytes = archive.read(manifest.WINDOWS7_PATH_SHIM_ENTRY)
        if hashlib.sha256(dll_bytes).hexdigest() != manifest.WINDOWS7_PATH_SHIM_DLL_SHA256:
            raise ValueError("Windows 7 path shim DLL checksum mismatch.")
        with open(temporary, "wb") as output:
            output.write(dll_bytes)
        os.replace(temporary, cached)
        return cached
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _validate_target_python(python_exe, allow_host_python, explicit_shim):
    version, base_prefix, prefix = _python_runtime_info(python_exe)
    if version < (3, 10):
        raise RuntimeError(f"GD5 requires Python 3.10 or newer; got Python {version[0]}.{version[1]} ({python_exe}).")
    dll_path = find_python_dll(python_exe, version, base_prefix)
    incompat = windows8_python_dll_imports(dll_path)
    extra_binaries = ()
    if incompat:
        if _is_path_shim_only(incompat):
            shim = _ensure_path_shim(explicit_shim, python_exe, base_prefix)
            extra_binaries = (shim,)
        elif not allow_host_python:
            listed = ", ".join(incompat)
            raise RuntimeError(
                f"{dll_path} imports Windows 8+ APIs ({listed}). "
                f"Pass --python <path-to-win7-python.exe> or set {WIN7_PYTHON_ENV} to a Windows 7-compatible "
                "Python 3.11-3.13 interpreter, or pass --allow-host-python to build for VxKex."
            )
    return version, base_prefix, prefix, extra_binaries


def filtered_win7_requirements(requirements_path):
    """Return requirements.txt specs excluding Windows 8+ packages, plus pyinstaller."""
    specs = []
    with open(requirements_path, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.split("#", 1)[0].strip()
            if not line:
                continue
            dist_name = re.split(r"[<>=!~;\s\[]", line, maxsplit=1)[0].lower().replace("_", "-")
            if dist_name in manifest.WINDOWS7_EXCLUDED_DISTRIBUTIONS:
                continue
            specs.append(line)
    specs.append("pyinstaller")
    return specs


def _venv_cache_dir(python_exe, version):
    key = hashlib.sha256(os.path.abspath(python_exe).encode("utf-8")).hexdigest()[:12]
    return os.path.join(_cache_root(), f"py{version[0]}.{version[1]}-{key}")


def _ensure_build_venv(python_exe, version, base_prefix, prefix):
    if os.path.normcase(os.path.abspath(prefix)) != os.path.normcase(os.path.abspath(base_prefix)):
        return python_exe
    venv_dir = _venv_cache_dir(python_exe, version)
    venv_python = os.path.join(venv_dir, "Scripts", "python.exe")
    if not os.path.isfile(venv_python):
        print(f"Creating Windows 7 build venv at {venv_dir}...")
        subprocess.run([python_exe, "-m", "venv", venv_dir], check=True)
    return venv_python


def _ensure_dependencies(build_python, requirements_path, *, reinstall=False):
    specs = filtered_win7_requirements(requirements_path)
    stamp_path = os.path.join(os.path.dirname(os.path.dirname(build_python)), ".gd5-win7-deps.sha256")
    digest = hashlib.sha256("\n".join(specs).encode("utf-8")).hexdigest()
    if not reinstall and os.path.isfile(stamp_path):
        with open(stamp_path, "r", encoding="utf-8") as handle:
            if handle.read().strip() == digest:
                return
    print("Installing Windows 7 build dependencies...")
    subprocess.run([build_python, "-m", "pip", "install", *specs], check=True)
    with open(stamp_path, "w", encoding="utf-8") as handle:
        handle.write(digest)


def _find_ffmpeg_exe():
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    tools_dir = os.path.join(_cache_root(), "ffmpeg-tools")
    for search_root in (None, tools_dir):
        if search_root and os.path.isdir(search_root) and search_root not in sys.path:
            sys.path.insert(0, search_root)
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except ImportError:
            pass
    os.makedirs(tools_dir, exist_ok=True)
    print("Installing imageio-ffmpeg for Windows 7 audio rendering...", flush=True)
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--upgrade", "--target", tools_dir, "imageio-ffmpeg"],
        check=True,
    )
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _open_js_synth_context(beepbox_audio, song, synth_source):
    if beepbox_audio.is_available():
        stack = ExitStack()
        context, _ = stack.enter_context(beepbox_audio._native_js_context())
        context.eval(synth_source)
        context.eval(beepbox_audio._JS_BRIDGE)
        return stack, context
    import quickjs
    context = quickjs.Context()
    context.eval(synth_source)
    context.eval(beepbox_audio._JS_BRIDGE)
    return ExitStack(), context


def _render_song_pcm(beepbox_audio, context, song):
    samples = beepbox_audio._native_sample_data(song) if song["format"] == "UltraBox" else None
    if samples is not None:
        context.eval("globalThis.gd5NativeSamples = " + json.dumps(samples))
    song_literal = json.dumps(json.dumps(song))
    info = json.loads(context.eval(f"gd5Init({song_literal}, {beepbox_audio.SAMPLE_RATE}, 1.0, 0.0)"))
    while not context.eval("gd5SamplesReady()"):
        pass
    total_frames = max(1, int(math.ceil(info["length"] * beepbox_audio.SAMPLE_RATE)))
    chunks = []
    rendered = 0
    while rendered < total_frames:
        frames = min(16384, total_frames - rendered)
        chunks.append(base64.b64decode(context.eval(f"gd5Render({frames})")))
        rendered += frames
    return b"".join(chunks)


def _encode_pcm_to_ogg(ffmpeg_exe, pcm_bytes, sample_rate, output_path):
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    temporary = output_path + ".tmp.ogg"
    try:
        result = subprocess.run(
            [ffmpeg_exe, "-y", "-f", "s16le", "-ar", str(sample_rate), "-ac", "2",
             "-i", "pipe:0", "-c:a", "libvorbis", "-q:a", "4", temporary],
            input=pcm_bytes,
            capture_output=True,
        )
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg OGG encoding failed: {result.stderr.decode(errors='replace')}")
        os.replace(temporary, output_path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _staged_beepbox_songs(music_dir, beepbox_audio):
    songs = []
    for root, _, filenames in os.walk(music_dir):
        for filename in sorted(filenames):
            if filename.lower().endswith(".json"):
                path = os.path.join(root, filename)
                if beepbox_audio.is_beepbox_song(path):
                    songs.append(path)
    return songs


def render_win7_beepbox_music(dist_dir):
    """Pre-render staged BeepBox/UltraBox JSON tracks to OGG for Windows 7."""
    import beepbox_audio

    music_dir = os.path.join(dist_dir, "assets", "music")
    if not os.path.isdir(music_dir):
        return
    song_paths = _staged_beepbox_songs(music_dir, beepbox_audio)
    if not song_paths:
        return

    cache_dir = os.path.join(_cache_root(), "music-cache")
    os.makedirs(cache_dir, exist_ok=True)
    ffmpeg_exe = None
    contexts = {}
    synth_hashes = {}
    try:
        print(f"Preparing {len(song_paths)} Windows 7 OGG music tracks...", flush=True)
        for index, json_path in enumerate(song_paths, 1):
            song = beepbox_audio._read_song(json_path)
            fmt = song["format"]
            if fmt not in synth_hashes:
                synth_hashes[fmt] = hashlib.sha256(beepbox_audio._synth_source(song).encode("utf-8")).hexdigest()[:16]
            with open(json_path, "rb") as handle:
                track_hash = hashlib.sha256(handle.read() + synth_hashes[fmt].encode("ascii")).hexdigest()
            cached_ogg = os.path.join(cache_dir, f"{track_hash}.ogg")
            if not os.path.isfile(cached_ogg):
                if ffmpeg_exe is None:
                    ffmpeg_exe = _find_ffmpeg_exe()
                if fmt not in contexts:
                    contexts[fmt] = _open_js_synth_context(beepbox_audio, song, beepbox_audio._synth_source(song))
                _, context = contexts[fmt]
                print(f"  [{index}/{len(song_paths)}] Rendering {os.path.basename(json_path)}...", flush=True)
                pcm = _render_song_pcm(beepbox_audio, context, song)
                _encode_pcm_to_ogg(ffmpeg_exe, pcm, beepbox_audio.SAMPLE_RATE, cached_ogg)
            shutil.copy2(cached_ogg, os.path.splitext(json_path)[0] + ".ogg")
            os.remove(json_path)
    finally:
        for stack, _ in contexts.values():
            stack.close()


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Build GD5 for Windows 7 SP1.")
    parser.add_argument("--python", default=None, help=f"Path to Windows 7-compatible Python 3.11-3.13 (or set {WIN7_PYTHON_ENV}).")
    parser.add_argument("--path-shim", default=None, help=f"Path to Windows 7 {PATH_SHIM_DLL_NAME} shim (or set {WIN7_PATH_SHIM_ENV}).")
    parser.add_argument("--skip-install", action="store_true", help="Skip creating/updating the cached build venv.")
    parser.add_argument("--reinstall", action="store_true", help="Re-run pip install in the Windows 7 build venv.")
    parser.add_argument("--allow-host-python", action="store_true",
                        help="Allow building even if pythonXY.dll imports Windows 8+ APIs (for example, for VxKex).")
    return parser.parse_args(argv)


def main(argv=None):
    if not sys.platform.startswith("win"):
        print(f"The Windows 7 build must run on Windows. This is {sys.platform}.")
        sys.exit(1)

    args = _parse_args(argv)
    try:
        target_python = _resolve_python(args.python)
        version, base_prefix, prefix, extra_binaries = _validate_target_python(
            target_python, args.allow_host_python, args.path_shim
        )
        if not args.skip_install:
            target_python = _ensure_build_venv(target_python, version, base_prefix, prefix)
            _ensure_dependencies(target_python, os.path.join(REPO_ROOT, "requirements.txt"), reinstall=args.reinstall)
    except (OSError, RuntimeError, subprocess.CalledProcessError, ValueError, zipfile.BadZipFile) as error:
        print(f"Windows 7 build setup error: {error}", file=sys.stderr)
        sys.exit(1)

    print("Running PyInstaller for Windows 7...")
    run_pyinstaller_build(
        repo_root=REPO_ROOT,
        dist_relative=manifest.WINDOWS7_DIST_DIR,
        platform_name="windows7",
        label="Windows 7",
        pyinstaller_args=manifest.windows7_arguments(extra_binaries=extra_binaries),
        archive_base=f"GD5 WINDOWS 7 {c.GAME_VERSION} (for older computers)",
        archive_format="zip",
        archive_ext="zip",
        python_executable=target_python,
        run_cmd=subprocess.run,
        files_fn=distributed_files,
        reset_fn=reset_runtime_files,
        post_stage_fn=render_win7_beepbox_music,
    )


if __name__ == "__main__":
    main()
