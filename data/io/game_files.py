"""Name the game files used by the source tree and distributions.

Release builds and standalone game exports both read these lists.
Release builds do not ship compilation_scripts/, so a running game cannot read build_manifest.py.
Keep this module free of game and packaging engine imports.
"""

import os
from pathlib import Path


ASSETS_ROOT_DIR = "assets"
GLOBAL_ASSETS_DIR = f"{ASSETS_ROOT_DIR}/Global-Assets"
LOCAL_ASSETS_DIR = f"{ASSETS_ROOT_DIR}/local"
MUSIC_ASSET_DIR = f"{ASSETS_ROOT_DIR}/music"
GLOBAL_ASSET_FOLDERS = ("flags", "portraits", "terrains", "symbols", "mouse", "sounds", "file_system")

SOURCE_PACKAGES = ("data", "ui", "screens", "map_logic")
SOURCE_FILES = ("main.py", "mod_loader.py", "modding.py", "mod_javascript.py", "beepbox_audio.py")
DESKTOP_SOURCE_FILES = SOURCE_FILES + ("soloud.py",)
NATIVE_BINARIES = ("win64-libsoloud.dll", "mac64-libsoloud.dylib", "lin64-libsoloud.so")
#: The video export program for each platform.system() name. A release ships only its own.
VIDEO_ENCODERS = {"Windows": "win64-ffmpeg.exe", "Darwin": "mac64-ffmpeg", "Linux": "lin64-ffmpeg"}
LICENSE_FILE = "LICENSE"
# Standalone games are exported here, one folder per game.
EXPORTS_DIR = "exports"


def asset_source_root(root, source_directory):
    """Use the requested source folder or the flat assets folder in a distribution."""
    return source_directory if (Path(root) / source_directory).is_dir() else ASSETS_ROOT_DIR


def distribution_asset_path(path):
    """Return the stable path used by releases and saved asset references."""
    path = str(path).replace("\\", "/")
    for source in (LOCAL_ASSETS_DIR, GLOBAL_ASSETS_DIR):
        if path == source or path.startswith(source + "/"):
            return ASSETS_ROOT_DIR + path[len(source):]
    return path


def music_track_path(path, music_root):
    """Resolve a saved track reference against the current music folder."""
    path = distribution_asset_path(path)
    album_path = path.removeprefix(MUSIC_ASSET_DIR + "/")
    if album_path != path:
        return (Path(music_root) / album_path).as_posix()
    return path


def asset_folders(root):
    """Map asset folder names to their locations in this copy of the game."""
    root = Path(root)
    assets = root / asset_source_root(root, LOCAL_ASSETS_DIR)
    shared_folder = root / GLOBAL_ASSETS_DIR
    folders = {path.name: path for path in assets.iterdir() if path != shared_folder and path.is_dir()} if assets.is_dir() else {}
    shared = asset_source_root(root, GLOBAL_ASSETS_DIR)
    if shared == GLOBAL_ASSETS_DIR:
        folders.update({name: root / shared / name for name in GLOBAL_ASSET_FOLDERS})
    return folders


def package_files(root, directory):
    """Yield files under a directory with paths relative to the game root."""
    root = Path(root)
    for parent, directories, filenames in os.walk(root / directory):
        directories[:] = [name for name in directories if name != "__pycache__"]
        parent = Path(parent)
        relative = parent.relative_to(root)
        for name in filenames:
            yield parent / name, relative / name


def asset_files(root):
    """Yield source files and their paths under assets/ in a distribution."""
    assets = Path(ASSETS_ROOT_DIR)
    local = Path(root) / asset_source_root(root, LOCAL_ASSETS_DIR)
    if local.is_dir():
        for path in local.iterdir():
            if path.is_file():
                yield path, assets / path.name
    for name, base in asset_folders(root).items():
        if name == "__pycache__":
            continue
        for source, relative in package_files(base, "."):
            yield source, assets / name / relative
