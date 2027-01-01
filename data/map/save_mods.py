"""The copies of mods in a saved game.

A save lists the mods that changed its rules, and has a copy of each one in its folder mod_copies. The copies let a player compare
those mods with the mods that are on now, and play the save with its own mods. The game never runs a copy inside a save: the
player must install it first. Saves from before the copies have only the list.
"""

import itertools
import os
import shutil
import tempfile
from typing import NamedTuple

import mod_loader
import modding
from data import mod_changes

#: The folder of the copies in a save. Saving deletes this folder, so it must not have a name that other folders use, such as "mods".
COPIES_DIR = "mod_copies"
#: The end of the name of an installed copy when the player has another mod with the same name.
COPY_SUFFIX = " (from save)"


class DifferentMods(NamedTuple):
    """The mods of a save and the mods that are on now. Each has an id, and a note that says what is different, or None."""
    saved: list
    active: list
    #: The mod_loader.Mods of the save, from the mods folder or from the copies. None if one of them is not available.
    mods: list = None


def write_copies(save_path, saved_mods):
    """Replace the copies in a save. `saved_mods` is its gameplay_mods list. A mod that cannot be copied does not stop the save."""
    folder = os.path.join(save_path, COPIES_DIR)
    shutil.rmtree(folder, ignore_errors=True)
    names = {mod["id"] for mod in saved_mods}
    for mod in mod_loader.active_mods():
        if mod.id not in names:
            continue
        path = os.path.join(folder, mod.id)
        try:
            mod_loader.write_mod_copy(mod, path)
        except OSError as error:
            shutil.rmtree(path, ignore_errors=True)
            print(f"[WARN] The save has no copy of the mod '{mod.id}': {error}")


def copy_names(save_path):
    """The names of the mods that have a copy in a save."""
    folder = os.path.join(save_path, COPIES_DIR)
    if not os.path.isdir(folder):
        return []
    return sorted(name for name in os.listdir(folder) if os.path.isfile(os.path.join(folder, name, mod_loader.MOD_FILE)))


def different_mods(save_path, save_meta):
    """The DifferentMods of a save, or None when they are the same. Only mods that change the game count. A save without a list had none."""
    saved_mods = save_meta.get("mods", [])
    active, now = {mod["id"]: mod for mod in mod_loader.gameplay_mods()}, mod_loader.current_ids(saved_mods)
    try:
        saved = {now.get(mod["id"], mod["id"]): mod for mod in saved_mods}
    except (KeyError, TypeError):
        # A damaged list names no mods.
        return None
    installed = mod_loader.mod_folders()

    def note(mod_id):
        if mod_id not in active:
            return "off now" if mod_id in installed else "not installed"
        if mod_id not in saved:
            return "not in this save"
        return "changed since this save" if saved[mod_id].get("hash", active[mod_id]["hash"]) != active[mod_id]["hash"] else None

    lists = [[{"id": mod_id, "note": note(mod_id)} for mod_id in mods] for mods in (saved, active)]
    if not any(mod["note"] for mods in lists for mod in mods):
        return None
    mods = _saved_versions(save_path, saved)
    for entry, mod in zip(lists[0], mods):
        if mod is None:
            entry["note"] = f"{entry['note'] or 'same'}, no copy in this save"
    return DifferentMods(*lists, None if None in mods else mods)


def _saved_versions(save_path, saved):
    """The Mod of each mod in a save with the same rules and code, or None. Installed mods come before copies."""
    if not saved:
        return []
    installed = [mod_loader.read_mod(mod_loader.mod_path(mod_id)) for mod_id in mod_loader.mod_folders()]
    copies = [mod_loader.read_mod(os.path.join(save_path, COPIES_DIR, name)) for name in copy_names(save_path)]

    def version(mod_id, saved_mod):
        same_name_first = sorted(installed, key=lambda mod: mod.id != mod_id)
        return next((mod for mod in (*same_name_first, *copies) if not mod.error and mod.gameplay_hash == saved_mod.get("hash")), None)
    return [version(mod_id, saved_mod) for mod_id, saved_mod in saved.items()]


def is_installed(mod):
    return mod.path == mod_loader.mod_path(mod.id)


def use_mods(mods):
    """Install and turn on the mods of a save, and turn off the other mods that change the game. Returns the IDs that wait for a restart.

    Raises OSError or ModError. An installed mod is never replaced, and a mod from a save starts Restricted.
    """
    wanted = [mod.id if is_installed(mod) else _install(mod) for mod in mods]
    others = [mod_id for mod_id in mod_loader.mod_folders() if mod_id not in wanted and mod_loader.is_mod_enabled(mod_id)
              and not mod_loader.read_mod(mod_loader.mod_path(mod_id)).cosmetic]
    for mod_id in others:
        mod_loader.set_mod_enabled(mod_id, False)
    for mod_id in wanted:
        mod_loader.set_mod_enabled(mod_id, True)
    mod_changes.apply_settings()
    for mod_id in wanted:
        error = mod_loader.describe_mod(mod_id)["error"]
        if error:
            raise modding.ModError(f"{mod_id}: {error}")
    return [mod_id for mod_id in (*wanted, *others) if mod_loader.waits_for_restart(mod_loader.read_mod(mod_loader.mod_path(mod_id)))]


def _install(mod):
    """Copy a mod from a save into the mods folder. Returns its new ID."""
    name = _free_name(mod.id)
    os.makedirs(mod_loader.MODS_DIR, exist_ok=True)
    # The game skips dot folders, so a copy that fails leaves no broken mod.
    staging = tempfile.mkdtemp(prefix=".import-", dir=mod_loader.MODS_DIR)
    try:
        shutil.copytree(mod.path, staging, dirs_exist_ok=True)
        # A deleted mod with this name can have left its settings.
        mod_loader.set_mod_enabled(name, None)
        os.replace(staging, mod_loader.mod_path(name))
    except OSError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return name


def _free_name(mod_id):
    used = {name.casefold() for name in os.listdir(mod_loader.MODS_DIR)} if os.path.isdir(mod_loader.MODS_DIR) else set()
    copy_name = mod_id if mod_id.endswith(COPY_SUFFIX) else mod_id + COPY_SUFFIX
    names = itertools.chain((mod_id, copy_name), (f"{copy_name} {number}" for number in itertools.count(2)))
    name = next(name for name in names if name.casefold() not in used)
    error = mod_loader.name_error(name)
    if error:
        raise modding.ModError(error)
    return name
