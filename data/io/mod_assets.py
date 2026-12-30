"""Load the game's own images and sounds, or the files that mods use in place of them.

A mod's assets/ folder has the layout of assets/ in a release, so mods/<id>/assets/images/Stack.png replaces the game's
Stack.png. A replacement sound can have another sound extension. The last active mod wins.
"""

import os

import pygame

import mod_loader
from data.io import game_files

IMAGE_EXTENSION = ".png"
SOUND_EXTENSIONS = (".wav", ".mp3", ".ogg")
#: Folders whose images are not loaded through this module.
OTHER_FOLDERS = {"art", "unused", "copyright", "music"}


def asset_name(path):
    """The name that a mod uses for one of the game's asset files, such as "images/Stack.png"."""
    return game_files.distribution_asset_path(path).removeprefix(game_files.ASSETS_ROOT_DIR + "/")


def mod_file(mod, name):
    """The file of one mod that replaces an asset, or None."""
    stem, extension = os.path.splitext(name)
    names = [stem + other for other in SOUND_EXTENSIONS] if extension.lower() in SOUND_EXTENSIONS else []
    return next((mod.assets[option] for option in (name, *names) if option in mod.assets), None)


def replacement(path):
    """The file that the active mods use for an asset, or None."""
    mods = [mod for mod in mod_loader.active_mods() if mod.assets]
    if not mods:
        return None
    name = asset_name(path)
    return next((file for mod in reversed(mods) if (file := mod_file(mod, name))), None)


def load(path, loader):
    """Return loader(file) for an asset. A mod's file that cannot load is skipped, so the game keeps its own."""
    file = replacement(path)
    if file is not None:
        try:
            return loader(file)
        except Exception as error:
            # Pygame, its mixer, and the file system all report an unreadable file in their own way.
            print(f"[WARN] The game uses its own {asset_name(path)}, because it cannot load {file}: {error}")
    return loader(path)


def load_image(path):
    return load(path, pygame.image.load)


def replaceable_images():
    """{asset name: file} for the game's images that a mod can replace."""
    return {name: str(source) for source, relative in game_files.asset_files(".")
            if (name := asset_name(relative)).endswith(IMAGE_EXTENSION) and name.split("/")[0] not in OTHER_FOLDERS}
