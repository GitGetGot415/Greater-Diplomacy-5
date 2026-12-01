"""Package the game for Windows 7 SP1 (x64): a one-file executable without Windows 8+ dependencies.

Usage:
    python compilation_scripts/windows7_compilation.py [--python PATH] [--allow-host-python]

Use a Windows 7-patched Python 3.10-3.13 interpreter (via --python,
GD5_WIN7_PYTHON, or by invoking this script with that interpreter), or pass
--allow-host-python when building with a standard host Python for VxKex.
"""

import argparse
import os
import shutil
import subprocess
import sys

try:
    import pefile
except ImportError:
    pefile = None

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
WINDOWS8_DLLS = frozenset({"api-ms-win-core-path-l1-1-0.dll"})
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


def _resolve_python(explicit_path):
    candidate = explicit_path or os.environ.get(WIN7_PYTHON_ENV) or sys.executable
    if os.path.isfile(candidate):
        return os.path.abspath(candidate)
    resolved = shutil.which(candidate)
    if resolved and os.path.isfile(resolved):
        return os.path.abspath(resolved)
    raise FileNotFoundError(f"Python interpreter not found: {candidate}")


def _python_runtime_info(python_exe):
    if os.path.abspath(python_exe) == os.path.abspath(sys.executable):
        return sys.version_info[:2], sys.base_prefix
    result = subprocess.run(
        [python_exe, "-c", "import sys; print(sys.version_info[0]); print(sys.version_info[1]); print(sys.base_prefix)"],
        capture_output=True, text=True, check=True,
    )
    lines = result.stdout.strip().splitlines()
    return (int(lines[0]), int(lines[1])), lines[2]


def find_python_dll(python_exe, version, base_prefix):
    """Return the path to pythonXY.dll for the target interpreter, or None."""
    dll_name = f"python{version[0]}{version[1]}.dll"
    for directory in (os.path.dirname(python_exe), base_prefix, os.path.join(base_prefix, "DLLs")):
        candidate = os.path.join(directory, dll_name)
        if os.path.isfile(candidate):
            return candidate
    return None


def windows8_python_dll_imports(dll_path):
    """Return Windows 8+ DLL or function imports found in pythonXY.dll."""
    if pefile is None or not dll_path or not os.path.isfile(dll_path):
        return []
    pe = pefile.PE(dll_path, fast_load=True)
    try:
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
        found = []
        for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", []):
            dll = entry.dll.decode("utf-8", errors="replace")
            if dll.lower() in WINDOWS8_DLLS:
                found.append(dll)
            for imp in entry.imports:
                if imp.name:
                    fn = imp.name.decode("utf-8", errors="replace")
                    if fn in WINDOWS8_IMPORTS:
                        found.append(f"{dll}!{fn}")
        return found
    finally:
        pe.close()


def _validate_target_python(python_exe, allow_host_python):
    version, base_prefix = _python_runtime_info(python_exe)
    if version < (3, 10):
        raise RuntimeError(f"GD5 requires Python 3.10 or newer; got Python {version[0]}.{version[1]} ({python_exe}).")
    dll_path = find_python_dll(python_exe, version, base_prefix)
    incompat = windows8_python_dll_imports(dll_path)
    if incompat and not allow_host_python:
        listed = ", ".join(incompat)
        raise RuntimeError(
            f"{dll_path} imports Windows 8+ APIs ({listed}). "
            f"Pass --python <path-to-win7-python.exe> or set {WIN7_PYTHON_ENV} to a Windows 7-patched "
            "Python 3.10-3.13 interpreter, or pass --allow-host-python to build for VxKex."
        )


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Build GD5 for Windows 7 SP1.")
    parser.add_argument("--python", default=None, help=f"Path to Windows 7-patched Python 3.10-3.13 (or set {WIN7_PYTHON_ENV}).")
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
        _validate_target_python(target_python, args.allow_host_python)
    except (OSError, RuntimeError, subprocess.CalledProcessError, ValueError) as error:
        print(f"Windows 7 build setup error: {error}", file=sys.stderr)
        sys.exit(1)

    print("Running PyInstaller for Windows 7...")
    run_pyinstaller_build(
        repo_root=REPO_ROOT,
        dist_relative=manifest.WINDOWS7_DIST_DIR,
        platform_name="windows7",
        label="Windows 7",
        pyinstaller_args=manifest.windows7_arguments(),
        archive_base=f"GD5 WINDOWS 7 {c.GAME_VERSION}",
        archive_format="zip",
        archive_ext="zip",
        python_executable=target_python,
        run_cmd=subprocess.run,
        files_fn=distributed_files,
        reset_fn=reset_runtime_files,
    )


if __name__ == "__main__":
    main()
