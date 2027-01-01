import pygame
import io
import os
import asyncio
import shutil
import traceback
import weakref
from datetime import datetime
import data.constants as c
import modding
from data import queries
from data.map import history_io, save_mods
from data.map.map_cache import remove_optional_layer_files
from data.platform import sync_persisted_dir
from data.session_state import LOCAL_PLAY, SAVE_STAGES
from data.state_access import session_for


# Marks a history snapshot whose images have already been scrubbed, so a save
# does not redo identical work for every turn it has ever recorded.
HISTORY_SCRUBBED_KEY = "_scrubbed"


#: {map surface: its PNG file} for autosaves. An entry goes when its surface does.
_AUTOSAVE_PICTURES = weakref.WeakKeyDictionary()


def _save_picture(surface, path, *, autosave):
    """Write a map picture. Local play never paints on it, so autosaves encode it only once."""
    if not autosave:
        pygame.image.save(surface, path)
        return
    if surface not in _AUTOSAVE_PICTURES:
        encoded = io.BytesIO()
        pygame.image.save(surface, encoded, path)
        _AUTOSAVE_PICTURES[surface] = encoded.getvalue()
    with open(path, "wb") as f:
        f.write(_AUTOSAVE_PICTURES[surface])


def editor_save_path(name):
    """Resolve a scenario folder inside the configured custom scenario directory."""
    name = queries.validated_scenario_name(name)
    if not name:
        raise ValueError("Enter a scenario name before resolving its folder.")
    root = os.path.realpath(c.SCENARIOS_CUSTOM_DIR)
    path = os.path.join(root, name)
    if os.path.commonpath((root, os.path.realpath(path))) != root:
        raise ValueError("The scenario folder must be inside the custom scenarios directory.")
    return path


async def _write_save_files(self, save_path, *, autosave=False):
    """Write every file of a save or scenario into an existing folder."""
    queries.scrub_default_images(self.world.nation_data)

    # 1. Consolidated Data Structure
    # map_data.json now carries the full current province state. Keep the
    # separate meta.json province block only in multiplayer snapshots.
    save_dict = queries.build_save_dict(
        self, include_provinces=False, compact_countries=True, include_local_preferences=True)
    self.session.progress["save"].completed = 1
    await asyncio.sleep(0)

    # Indented JSON makes saves and scenario exports easy to inspect and
    # diff. Short lists and objects stay on one line to keep files smaller.
    # Autosaves run between turns, so they use the faster compact JSON.
    dump_text = history_io.dump_compact_text if autosave else history_io.dump_save_text
    with open(os.path.join(save_path, "meta.json"), "w") as f:
        f.write(dump_text(save_dict))
    self.session.progress["save"].completed = 2
    await asyncio.sleep(0)

    # Structural map and current province state, so the save is self-contained.
    with open(os.path.join(save_path, "map_data.json"), "w") as f:
        f.write(dump_text(queries.build_map_data_save(self)))
    self.session.progress["save"].completed = 3
    await asyncio.sleep(0)

    # History
    # Scrub images from history snapshots before writing (they were
    # skipped at snapshot time for speed). Each snapshot is scrubbed
    # once and flagged: the work is identical every time, and redoing
    # it for all 130 turns on every save was most of the save's cost.
    history = {} if self.world.ironman_mode else self.world.history
    for turn_snap in history.values():
        nd = turn_snap.get("nation_data")
        if nd and not turn_snap.get(HISTORY_SCRUBBED_KEY):
            queries.scrub_default_images(nd)
            turn_snap[HISTORY_SCRUBBED_KEY] = True
            self.world.history_encoder.forget(turn_snap)
    history_io.write(save_path, history, encoder=self.world.history_encoder)
    self.session.progress["save"].completed = 4
    await asyncio.sleep(0)

    # Political and cores surfaces are derived from map/province data and
    # regenerated during Map initialization. Remove stale cache files when
    # overwriting an older save, and persist only the required map images.
    remove_optional_layer_files(save_path)
    _save_picture(self.terrain_map, os.path.join(save_path, "terrain.png"), autosave=autosave)
    _save_picture(self.id_map, os.path.join(save_path, "id_map.png"), autosave=autosave)
    save_mods.write_copies(save_path, save_dict.get("mods", ()))
    self.session.progress["save"].completed = 5


async def save_map_data(self, save_name=None, *, overwrite=False, save_path=None):
    """Saves logical data and visual state. Runs as a background coroutine (see
    data.platform.run_background) so a 'Saving...' screen can be shown instead
    of freezing the window while a large history.json/images are written."""
    try:
        # --- CONDITIONAL PATH LOGIC ---
        if save_path is not None:
            # Only the UI's explicit destination choice bypasses the default roots.
            save_path = os.path.abspath(save_path)
            save_name = os.path.basename(save_path)
            if self.session.is_editor:
                queries.validated_scenario_name(save_name)
            os.makedirs(save_path, exist_ok=overwrite)
        elif self.session.is_editor:
            if not save_name:
                save_name = session_for(self).editor_scenario_name or (
                    "MapExport_" + datetime.now().strftime("%Y-%m-%d_%H-%M-%S"))
            save_path = editor_save_path(save_name)
            # Creating the directory here also rejects a collision after the UI check.
            os.makedirs(save_path, exist_ok=overwrite)
        else:
            # Standard Game Save
            if not save_name:
                save_name = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            save_path = os.path.join(c.SAVES_DIR, save_name)
            os.makedirs(save_path, exist_ok=True)

        await _write_save_files(self, save_path)

        # Web builds restore both saved games and custom scenarios at startup.
        sync_persisted_dir(c.SCENARIOS_CUSTOM_DIR if self.session.is_editor else c.SAVES_DIR)
        if self.session.is_editor:
            session_for(self).editor_scenario_name = os.path.basename(save_path)

        modding.emit("game_saved", self, save_path)
        self.show_feedback(f"Exported: {save_name} to {save_path}" if self.session.is_editor else f"Saved: {save_name} to {save_path}")
        return save_path
    except (OSError, ValueError) as e:
        print(f"[ERROR] Save failed:\n{traceback.format_exc()}")
        self.show_feedback(f"Save failed: {e}")
    finally:
        self.session.is_saving = False


def _publish_autosave(new_path, retired_path):
    """Replace the autosave with a complete new save. Put the previous one back on failure."""
    path = os.path.join(c.SAVES_DIR, c.AUTOSAVE_NAME)
    had_autosave = os.path.exists(path)
    if had_autosave:
        os.replace(path, retired_path)
    try:
        os.replace(new_path, path)
    except OSError:
        if had_autosave:
            os.replace(retired_path, path)
        raise


async def autosave(self):
    """Save a local game after a resolved turn when the autosave interval has passed.

    The turn worker calls this while turn processing still blocks input.
    """
    session = self.session
    session.autosave_error = ""
    turn = self.world.time_manager.total_turns
    if session.mode != LOCAL_PLAY or turn - session.last_autosave_turn < c.AUTOSAVE_INTERVAL_TURNS:
        return
    session.loading_status_text = "Autosaving..."
    session.progress["save"].completed = 0
    session.progress["save"].total = SAVE_STAGES
    session.is_saving = True
    # Write to a hidden folder first, so an interrupted autosave leaves the previous one untouched.
    work_path = os.path.join(c.SAVES_DIR, c.AUTOSAVE_WORK_DIR)
    new_path = os.path.join(work_path, "new")
    try:
        # The folder remains if the game closed during an autosave.
        if os.path.exists(work_path):
            shutil.rmtree(work_path)
        os.makedirs(new_path)
        await _write_save_files(self, new_path, autosave=True)
        _publish_autosave(new_path, os.path.join(work_path, "old"))
        session.last_autosave_turn = turn
        modding.emit("game_saved", self, os.path.join(c.SAVES_DIR, c.AUTOSAVE_NAME))
    except (OSError, ValueError) as error:
        print(f"[ERROR] Autosave failed:\n{traceback.format_exc()}")
        session.autosave_error = f"Autosave failed: {error}"
    finally:
        shutil.rmtree(work_path, ignore_errors=True)
        session.is_saving = False
    sync_persisted_dir(c.SAVES_DIR)
