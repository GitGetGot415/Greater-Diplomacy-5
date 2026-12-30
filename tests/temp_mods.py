"""A temporary mods folder for tests, so that no test reads or changes the developer's own mods."""

import json
import os
import tempfile
from unittest import mock

import data.constants as c
import mod_loader
from data import mod_changes


def use_temp_mods(test):
    """Point the game at an empty mods folder until the test ends. Returns the folder.

    app_harness.boot must run first, because it replaces mod_folders.
    """
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    # Runs after the patches below stop, so the content is the game's own again.
    test.addCleanup(mod_changes.reload_content)
    folder = directory.name
    for patcher in (
        mock.patch.object(mod_loader, "MODS_DIR", folder),
        mock.patch.object(c, "MODS_DIR", folder),
        mock.patch.object(mod_loader, "STATE_PATH", os.path.join(folder, "enabled_mods.json")),
        mock.patch.object(mod_loader, "mod_folders", lambda: sorted(
            name for name in os.listdir(folder) if os.path.isdir(os.path.join(folder, name)))),
        mock.patch.object(mod_loader, "_active_mods", {}),
        mock.patch.object(mod_loader, "_active_sandbox", {}),
        mock.patch.object(mod_loader, "_start_assets", {}),
        mock.patch.object(mod_loader, "_renamed", {}),
    ):
        patcher.start()
        test.addCleanup(patcher.stop)
    return folder


def turn_on(mod_id):
    """Turn a mod on, as the Mods screen does."""
    mod_loader.set_mod_enabled(mod_id, True)
    mod_changes.reload_content()


def write_mod_file(mod_id, file_name, content):
    path = os.path.join(mod_loader.mod_path(mod_id), *file_name.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content if isinstance(content, str) else json.dumps(content))
