import struct

from data.state_access import world_for, session_for, replace_mapping
import pygame
import json
import os
import copy
from typing import NamedTuple

import mod_loader
import modding
from map_logic.system32.time_handler import TimeHandler
from data.io import country_io, starting_defaults
import data.constants as c
from data import migrations, queries
# Preserve older imports without duplicate conversion rules.
from data.map import history_io
from data.map.map_cache import OPTIONAL_LAYER_FILES
from data.platform import LoadingSteps

from data.runtime_rules import rebuild
from data.state_access import BackendState
from map_logic.random_map import procedural_map_generator
from map_logic.system32 import unit_events, movement_processor, economy_processor
from map_logic.diplomacy import (diplomacy_events, diplomacy_lifecycle, faction_records,
                                 faction_leadership, puppet_actions, treaty_effects, war_actions)
from map_logic.territory import ownership
from map_logic import focus_trees, tactical_rules

# Each yield in _load_map_asset_steps starts one stage. Keep these totals with that pipeline.
MAP_ASSET_LOADING_STAGES = 10
PROCEDURAL_MAP_LOADING_STAGES = 2


def map_asset_loading_step_count(load_path):
    return PROCEDURAL_MAP_LOADING_STAGES if load_path == "PROCEDURAL" else MAP_ASSET_LOADING_STAGES


def _read_save_metadata(load_path):
    meta_path = os.path.join(load_path, "meta.json")
    if os.path.exists(meta_path):
        with open(meta_path, "r") as f:
            return json.load(f)
    return None


def _read_saved_provinces(load_path):
    json_path = os.path.join(load_path, "map_data.json")
    if not os.path.exists(json_path):
        raise FileNotFoundError(f"CRITICAL: map_data.json is missing from {load_path}")
    with open(json_path, "r") as f:
        return json.load(f)


def read_save_files(load_path, history_encoder=None):
    """Read meta.json, map_data.json, and the history of one save folder.

    Return (save_meta, map_data, history). save_meta is None for a map without
    meta.json. The files are not converted. See migrations.upgrade_save.
    A game that continues this save passes its history encoder. See history_io.read.
    """
    # Prefers the compressed form, falls back to the plain history.json that
    # every save made before compression still carries.
    save_meta = _read_save_metadata(load_path)
    map_data = _read_saved_provinces(load_path)
    history = {} if queries.saved_ironman_mode(save_meta) else history_io.read(load_path, history_encoder)
    return save_meta, map_data, history


def _require_turn_history(save_meta):
    if queries.saved_ironman_mode(save_meta):
        raise ValueError("Ironman mode disables turn history.")


def read_save_map_turns(load_path):
    """Read what the History and Timelapse screens draw for a save.

    Return (turns, provinces, loop_map). See history_io.MAP_FIELDS for the turns.
    provinces has the same id_map color keys and json_key fields as a live map.
    """
    save_meta = _read_save_metadata(load_path)
    _require_turn_history(save_meta)
    provinces = {_province_color(key): dict(province, json_key=key)
                 for key, province in _read_saved_provinces(load_path).items()}
    return history_io.read_map_turns(load_path), provinces, bool((save_meta or {}).get("loop_map"))


def read_scenario_country_selection(load_path, *, legacy_export_settings=None):
    """Read the nations and playable recommendations needed by the setup screen."""
    save_meta = _read_save_metadata(load_path)
    if save_meta is None:
        return {}, []
    if not isinstance(save_meta, dict):
        raise ValueError("meta.json must contain an object.")
    migrations.convert_scenario_interesting_countries(save_meta, legacy_export_settings)
    metadata = queries.normalized_scenario_metadata(save_meta.get("scenario_metadata", {}))
    entries = metadata.get("interesting_countries", [])
    if not entries:
        return {}, []

    map_data = _read_saved_provinces(load_path)
    migrations.upgrade_save(save_meta, map_data)
    queries.overlay_saved_province_data(map_data, save_meta.get("provinces", {}))
    for province in map_data.values():
        province["owner"] = _province_owner(province)
    nation_data = queries.merge_country_templates(save_meta["nation_data"])
    date = save_meta.get("date", {})
    if isinstance(date, dict) and all(type(date.get(key)) is int for key in ("year", "month", "day")):
        _apply_scenario_historical_leaders(load_path, nation_data, date["year"], date["month"], date["day"])
    return nation_data, queries.playable_interesting_countries(entries, map_data, nation_data)


def restore_scenario_metadata(context, save_meta, scenario_path=None):
    """Load optional author information and standalone export settings.

    Derive the editor name from its folder.
    """
    replace_mapping(world_for(context), "scenario_metadata", queries.normalized_scenario_metadata(
        (save_meta or {}).get("scenario_metadata", {})))
    replace_mapping(world_for(context), "standalone_export_settings", queries.normalized_standalone_export_settings(
        (save_meta or {}).get("standalone_export_settings")))
    session = session_for(context)
    session.editor_scenario_name = (
        os.path.basename(os.path.normpath(scenario_path)) if session.is_editor and scenario_path else "")


class DifferentMods(NamedTuple):
    """The mods of a save and the mods that are on now. Each has an id, and a note that says what is different, or None."""
    saved: list
    active: list


def load_warnings(load_path):
    """(newer game version as text, DifferentMods) of a save or scenario. Each is None when there is nothing to tell the player.

    One from a newer game, or with other mods than the ones that are on now, can still load.
    Only games list their mods, so the second value has no meaning for a scenario or a base map.
    """
    try:
        save_meta = _read_save_metadata(load_path)
    except (OSError, ValueError):
        # The full load reports unreadable files with their own errors.
        return None, None
    if not isinstance(save_meta, dict):
        return None, None
    version = migrations.version_number(save_meta.get("version"))
    return f"v{version}" if version > migrations.CURRENT_VERSION else None, _different_mods(save_meta)


def _different_mods(save_meta):
    """The DifferentMods of a save, or None when they are the same. Only mods that change the game count. A save without a list had none."""
    active, renamed = {mod["id"]: mod for mod in mod_loader.gameplay_mods()}, mod_loader.renamed_mods()
    installed = mod_loader.mod_folders()
    try:
        saved = {renamed.get(mod["id"], mod["id"]): mod for mod in save_meta.get("mods", [])}
    except (KeyError, TypeError):
        # A damaged list names no mods.
        return None

    def note(mod_id):
        if mod_id not in active:
            return "off now" if mod_id in installed else "not installed"
        if mod_id not in saved:
            return "not in this save"
        # The save has only a hash of each mod, so it cannot tell what changed inside the mod.
        return "changed since this save" if saved[mod_id].get("hash", active[mod_id]["hash"]) != active[mod_id]["hash"] else None

    different = DifferentMods(*([{"id": mod_id, "note": note(mod_id)} for mod_id in mods] for mods in (saved, active)))
    return different if any(mod["note"] for mods in different for mod in mods) else None


def _saved_player_view(save_meta):
    """Return the offline viewing identity and active-player list for a save.

    Real-time matches save the authoritative server map. That map correctly
    uses ``None`` during the live session, but a completed result loaded from
    disk is an ordinary offline spectator replay.
    """
    realtime_match = save_meta.get("realtime_match")
    if isinstance(realtime_match, dict) and realtime_match.get("offline_view") == "spectator":
        return "Spectator", []
    player_country = save_meta.get("player_country", "None")
    loaded_players = save_meta.get("active_players", [player_country])
    return player_country, [] if loaded_players == ["None"] else loaded_players


def _repair_province(province, building_library):
    """Give a loaded province its queue lists. Clamp out-of-range building levels, built or queued, and drop buildings the active library lacks.

    A building that no active mod adds waits in inactive_buildings.
    """
    province.setdefault("unit_queue", [])
    province.setdefault("building_queue", [])
    migrations.clamp_building_queue(province["building_queue"], building_library)
    saved, waiting = province.get("buildings", []), province.pop("inactive_buildings", [])
    clamped = (migrations.clamp_building_level(name, building_library) for name in saved)
    province["buildings"] = [name for name in clamped if name is not None]
    if not isinstance(waiting, list):
        waiting = []
    for name in waiting:
        name = migrations.clamp_building_level(name, building_library)
        lines = {queries.building_line(other, building_library) for other in province["buildings"]}
        if name is not None and queries.building_line(name, building_library) not in lines:
            province["buildings"].append(name)
    # The building of a mod that is off does nothing, and it comes back with the mod.
    known = queries.get_building_library()
    inactive = [name for name in (*saved, *waiting) if isinstance(name, str)
                and not any(migrations.clamp_building_level(name, library) for library in (building_library, known))]
    if inactive:
        province["inactive_buildings"] = inactive
    resources = province.get("resources", {})
    province["resources"] = resources if isinstance(resources, dict) else {}

def _load_default_images(context, *, scrub_images=True):
    """Helper to ensure image data keys exist."""
    os.makedirs(c.FLAGS_DIR, exist_ok=True)
    os.makedirs(c.PORTRAITS_DIR, exist_ok=True)

    # Scrub existing massive b64 strings that match defaults instantly upon load to free RAM
    if scrub_images:
        queries.scrub_default_images(context.world.nation_data)

    for country_name, n_data in context.world.nation_data.items():
        if not n_data.get("flag_data"):
            n_data["flag_data"] = "DEFAULT"
        if not n_data.get("portrait_data"):
            n_data["portrait_data"] = "DEFAULT"


def _apply_history_snapshot(save_meta, history, history_turn):
    """Apply a selected turn to metadata before province state is loaded."""
    turn_key = str(history_turn)
    if turn_key not in history:
        return False

    snap = history[turn_key]
    if not isinstance(snap, dict):
        return False

    # Keep the selected turn immutable.  Loading a snapshot adds defaults and
    # may later resolve a turn, so sharing these objects with history would
    # silently rewrite the timeline that the player selected.
    if isinstance(snap.get("nation_data"), dict):
        save_meta["nation_data"] = copy.deepcopy(snap["nation_data"])
    if isinstance(snap.get("provinces"), dict):
        save_meta["provinces"] = copy.deepcopy(snap["provinces"])
    if "script_variables" in snap:
        save_meta["script_variables"] = copy.deepcopy(snap["script_variables"])
    # A turn before the first use of mod data has none.
    save_meta["mod_data"] = copy.deepcopy(snap.get("mod_data", {}))
    if "factions" in snap:
        save_meta["factions"] = copy.deepcopy(snap["factions"])
    else:
        save_meta.pop("factions", None)
    save_meta["tactical_player_unit_id"] = snap.get("tactical_player_unit_id")

    if "date" not in save_meta:
        save_meta["date"] = {}
    save_meta["date"]["day"] = snap.get("day", save_meta["date"].get("day", 1))
    save_meta["date"]["month"] = snap.get("month", save_meta["date"].get("month", 0))
    save_meta["date"]["year"] = snap.get("year", save_meta["date"].get("year", c.START_YEAR))
    save_meta["date"]["total_turns"] = int(history_turn)

    # Branch the timeline by discarding future turns, as before.
    keys_to_delete = [key for key in history if int(key) > int(history_turn)]
    for key in keys_to_delete:
        del history[key]
    return True


def _clear_loaded_world(context):
    context._supply_presentation = None
    context._supply_presentation_drops = None
    context._movement_speed_presentation = {}
    context.player_supply_projection = None
    context.tactical_combat_supply = (None, None)
    world_state = world_for(context)
    session_state = session_for(context)
    # Ensure no residual data from a previous map persists during the load
    replace_mapping(world_state, "map_data", {})
    replace_mapping(world_state, "id_to_province", {})
    replace_mapping(world_state, "nation_data", {})
    faction_records.restore(world_state, {})
    context.country_economy_summaries = {}
    replace_mapping(world_state, "history", {})
    world_state.ironman_mode = c.DEFAULT_IRONMAN_MODE
    replace_mapping(world_state, "raw_json_data", {})
    replace_mapping(world_state, "scenario_metadata", {})
    replace_mapping(world_state, "standalone_export_settings", {})
    world_state.default_focus_tree = {}
    session_state.conversation_colors = {}
    session_state.editor_scenario_name = ""
    session_state.tactical_mode = False
    session_state.player_unit = None


def _store_scenario_settings(context, scenario_settings):
    world_state = world_for(context)
    # --- UNIFIED SETTINGS LOADING ---
    if scenario_settings is None:
        scenario_settings = queries.get_scenario_settings()
    # Ensure we always have a dictionary to reference
    replace_mapping(world_state, "scenario_settings", copy.deepcopy(scenario_settings) if scenario_settings is not None else {
        "fog_of_war": c.DEFAULT_FOG_OF_WAR,
        "fog_of_war_strength": c.DEFAULT_FOG_OF_WAR_STRENGTH,
        "casus_belli_required": c.DEFAULT_CASUS_BELLI,
        "truce_turns": c.DEFAULT_TRUCE_TURNS,
        "force_time_appropriate_research": c.DEFAULT_FORCE_TIME_APPROPRIATE_RESEARCH,
    })
    if session_for(context).selection_mode:
        for key, default in starting_defaults.get_starting_default("game_setup").items():
            world_state.scenario_settings.setdefault(key, default)


def _load_procedural_world(context, load_presentation):
    world_state = world_for(context)
    session_state = session_for(context)
    procedural_map_generator.generate_new_world(context)

    # After generating the base geography, setup standard variables
    session_state.player_country = "None"
    session_state.active_players = []
    session_state.current_player_index = 0
    world_state.loop_map = True
    world_state.time_manager = TimeHandler(start_year=c.START_YEAR)

    # Load the base nation templates so they are ready for the randomizer
    replace_mapping(world_state, "nation_data", copy.deepcopy(country_io.load_all_country_data()))
    faction_records.restore(world_state)
    _load_default_images(context, scrub_images=load_presentation)
    context.nation_colors = country_io.nation_colors_from(world_state.nation_data)
    _apply_map_defaults(context, None)
    rebuild(context)


def _resolve_load_path(load_path):
    # --- DEFAULT FALLBACK LOGIC ---
    # If no path is provided (e.g., on main menu boot), default to the first available base map
    if not load_path:
        if os.path.exists(c.BASE_MAPS_DIR):
            available_maps = [d for d in os.listdir(c.BASE_MAPS_DIR) if os.path.isdir(os.path.join(c.BASE_MAPS_DIR, d))]
            if available_maps:
                load_path = os.path.join(c.BASE_MAPS_DIR, available_maps[0])

    if not load_path or not os.path.exists(load_path):
        raise FileNotFoundError(f"CRITICAL: No valid map found. Make sure {c.BASE_MAPS_DIR} contains at least one map folder.")
    return load_path


def _is_base_map(load_path):
    """True for a map folder directly inside the base maps directory."""
    return os.path.dirname(os.path.realpath(load_path)) == os.path.realpath(c.BASE_MAPS_DIR)


def _load_map_images(context, load_path, load_presentation):
    world_state = world_for(context)
    if load_presentation:
        # --- 1. Image Assets ---
        # We no longer need the 'if load_path:' check because we guaranteed a path above
        context.terrain_map = pygame.image.load(os.path.join(load_path, "terrain.png")).convert()
        context.id_map = pygame.image.load(os.path.join(load_path, "id_map.png")).convert()

        # --- ADD THIS: Update map dimensions and camera constraints ---
        world_state.map_w, world_state.map_h = context.id_map.get_size()
        context.min_zoom = (c.SCREEN_HEIGHT - 120) / world_state.map_h

        try:
            context.political_map = pygame.image.load(
                os.path.join(load_path, OPTIONAL_LAYER_FILES["political"])).convert()
        except (pygame.error, OSError):
            context.political_map = pygame.image.load(os.path.join(load_path, "id_map.png")).convert()

        try:
            context.cores_map = pygame.image.load(
                os.path.join(load_path, OPTIONAL_LAYER_FILES["cores"])).convert()
        except (pygame.error, OSError):
            context.cores_map = context.id_map.copy()

    else:
        with open(os.path.join(load_path, "id_map.png"), "rb") as stream:
            header = stream.read(24)
        if len(header) != 24 or not header.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("The map id_map.png must be a PNG image.")
        world_state.map_w, world_state.map_h = struct.unpack(">II", header[16:24])


def _apply_map_defaults(context, map_settings):
    """A new game takes the map's defaults, never a copy in the player's settings."""
    if not session_for(context).selection_mode:
        return
    settings = world_for(context).scenario_settings
    settings.pop(queries.MAP_DEFAULTS_KEY, None)
    defaults = (map_settings or {}).get(queries.MAP_DEFAULTS_KEY)
    if isinstance(defaults, dict) and defaults:
        settings[queries.MAP_DEFAULTS_KEY] = copy.deepcopy(defaults)


def _apply_saved_scenario_settings(context, save_meta):
    world_state = world_for(context)
    session_state = session_for(context)
    # 3. OVERRIDE: If we are loading an existing save file, prefer settings from inside the save
    # Do NOT override if we are in selection mode (starting a new scenario), so player UI choices are respected.
    if save_meta and "scenario_settings" in save_meta:
        if not session_state.selection_mode:
            # Scenario settings -- including unit/building disables -- only ever
            # apply when starting a NEW scenario. A save already in progress
            # keeps exactly what was baked in at creation, full stop; the Unit /
            # Building Stats editor's current state (whatever it's since been
            # changed to) must never reach back into an already-played save.
            replace_mapping(world_state, "scenario_settings", save_meta["scenario_settings"])
        else:
            # Inject built-in scenario constants that shouldn't be wiped by the user's UI settings
            if "base_days_per_turn" in save_meta["scenario_settings"]:
                world_state.scenario_settings["base_days_per_turn"] = save_meta["scenario_settings"]["base_days_per_turn"]
            if "force_time_appropriate_research" in save_meta["scenario_settings"]:
                world_state.scenario_settings["force_time_appropriate_research"] = save_meta["scenario_settings"]["force_time_appropriate_research"]
    elif save_meta and not session_state.selection_mode:
        # Saves from before scenario settings must not inherit new range or building preferences.
        for key in ("unit_range_overrides", "building_stat_overrides", queries.MAP_DEFAULTS_KEY):
            world_state.scenario_settings.pop(key, None)
    _apply_map_defaults(context, (save_meta or {}).get("scenario_settings"))

    # Base maps and older scenarios may not have stored this setting yet. Add
    # the effective default to the live settings so an editor save writes it
    # explicitly to the new map's meta.json.
    world_state.scenario_settings.setdefault(
        "force_time_appropriate_research",
        c.DEFAULT_FORCE_TIME_APPROPRIATE_RESEARCH,
    )


def _load_nation_records(context, save_meta, disabled_tech_keys):
    world_state = world_for(context)
    # --- 3. Load Nation Data (The Critical Fix) ---
    if save_meta and "nation_data" in save_meta:
        replace_mapping(world_state, "nation_data", save_meta["nation_data"])
        context.country_economy_summaries = save_meta.get("country_economy_summaries", {})
    else:
        # Fallback to default starting data
        replace_mapping(world_state, "nation_data", {})
    # Restore empty template references and retain the legacy missing-field/
    # research migration through one shared path. Editor countries remain
    # fully available even when their saved records contain no duplicated data.
    queries.merge_country_templates(world_state.nation_data)

    # queries.get_relation_score derives current opinions from the world state,
    # including the countries' political and economic positions.
    if queries.get_scenario_flag("battle_royale", c.DEFAULT_BATTLE_ROYALE, world_state.scenario_settings):
        playable_nations = [n for n in world_state.nation_data.keys() if queries.is_playable(n, world_state.nation_data)]
        for c_name in playable_nations:
            c_data = world_state.nation_data[c_name]
            if "master" in c_data:
                c_data["master"] = ""
            c_data["puppets"] = []
            c_data["at_war_with"] = [other for other in playable_nations if other != c_name]

    if context.random_settings and "base_days_per_turn" in context.random_settings:
        world_state.scenario_settings["base_days_per_turn"] = context.random_settings["base_days_per_turn"]

    if disabled_tech_keys:
        # Every country template starts with a handful of techs pre-researched
        # (e.g. "infantry_type": 1, so basic Infantry is buildable turn one) --
        # if one of those is now disabled, that stale level has to go too, or
        # code that resolves "current researched year" from it (e.g.
        # get_infantry_family_year) falls back to a phantom unit name that was
        # just deleted from the library.
        for nation in world_state.nation_data.values():
            research = nation.get("research")
            if research:
                for key in disabled_tech_keys:
                    research.pop(key, None)


def _restore_session_properties(context, save_meta):
    world_state = world_for(context)
    session_state = session_for(context)
    focus_trees.restore_trees(world_state, save_meta or {})
    # --- 4. Set Player/Map Properties ---
    if save_meta:
        saved_player_country, saved_active_players = _saved_player_view(save_meta)
        session_state.player_country = saved_player_country

        # --- HOTSEAT FIX ---
        # If we are in selection mode (new scenario/random map), we MUST start with an empty list
        if session_state.selection_mode:
            session_state.active_players = []
        else:
            session_state.active_players = saved_active_players

        session_state.current_player_index = save_meta.get("current_player_index", 0)
        world_state.loop_map = save_meta.get("loop_map", False)
        world_state.default_research = save_meta.get("default_research", None)
        world_state.script_variables = save_meta.get("script_variables", [])
        # Saves written before global rules existed have none.
        world_state.global_rules = save_meta.get("global_rules", [])
        # Saves written before this field existed have no waits.
        world_state.ai_war_waits = save_meta.get("ai_war_waits", {})

        world_state.time_manager = TimeHandler(start_year=save_meta["date"]["year"])
        world_state.time_manager.day = save_meta["date"]["day"]
        world_state.time_manager.month_index = save_meta["date"]["month"]
        world_state.time_manager.total_turns = save_meta["date"].get("total_turns", 0)
    else:
        session_state.player_country = "None"
        session_state.active_players = []
        session_state.current_player_index = 0
        world_state.loop_map = True
        world_state.default_research = None
        world_state.script_variables = []
        world_state.global_rules = []
        world_state.ai_war_waits = {}
        world_state.time_manager = TimeHandler(start_year=c.START_YEAR)

    # Games without mods, and saves written before mods could store data, do not have this field.
    world_state.mod_data = mod_loader.with_current_ids((save_meta or {}).get("mod_data", {}))
    use_saved_game_state = not (session_state.selection_mode or session_state.is_editor)
    local_metadata = (save_meta or {}) if use_saved_game_state else {}
    world_state.ironman_mode = queries.saved_ironman_mode(local_metadata) if use_saved_game_state else c.DEFAULT_IRONMAN_MODE
    if "player_supply" in local_metadata:
        context.player_supply_projection = queries.normalize_supply_projection(local_metadata["player_supply"])
    session_state.conversation_colors = queries.normalized_conversation_colors(local_metadata.get("conversation_colors"))
    session_state.last_autosave_turn = world_state.time_manager.total_turns
    unit_events.restore(context, local_metadata)

    # Loading a scenario supplies its saved/default player metadata, which is
    # deliberately ``None`` for an unstarted map.  The editor is not an
    # unstarted player session, though: it owns no nation and must retain its
    # distinct sentinel after both its initial load and a later Load action.
    if session_state.is_editor:
        session_state.player_country = "Editor"
        session_state.active_players = []
        session_state.current_player_index = 0
        session_state.selection_mode = False


def _restore_tactical_player(context, save_meta):
    """Bind saved tactical control to the repaired map's live unit identity."""
    session = session_for(context)
    session.tactical_mode = False
    session.player_unit = None
    if (session.is_editor or session.selection_mode or session.is_networked):
        return
    unit_id = (save_meta or {}).get("tactical_player_unit_id")
    # Older saves did not record tactical control. Never guess a division.
    if not isinstance(unit_id, str) or not unit_id:
        return
    library = queries.get_unit_library(context)
    for province in world_for(context).map_data.values():
        for unit in queries.units_with_air_cargo(province.get("units", [])):
            # Land divisions aboard convoys, ships packed into trucks, and warships retain control.
            if (unit.get("unit_id") == unit_id and unit.get("health", 0) > 0
                    and unit.get("owner") == session.player_country
                    and (tactical_rules.packed_ship_type(unit.get("type"), library)
                         or tactical_rules.tactical_unit_eligible(unit.get("original_type", unit.get("type")), library))):
                session.player_unit = unit
                session.tactical_mode = True
                return
    # A missing or ineligible division ends tactical control, as when the division dies in play.
    session.player_country = "Spectator"
    session.active_players = ["Spectator"]
    session.current_player_index = 0


def _province_color(json_key):
    """The id_map color that a saved province key names, such as "(10, 20, 30)"."""
    return tuple(map(int, json_key.strip("()").split(",")))


def _province_owner(province):
    return c.WATER_MAPPING.get(province.get("terrain", "plains"), province.get("owner", "None"))


def _load_provinces(context, raw_map_data, save_meta, disabled_units):
    world_state = world_for(context)
    # --- 5. Province Processing ---
    replace_mapping(world_state, "raw_json_data", raw_map_data)
    bldg_lib = queries.get_building_library(context)

    # Older saves kept mutable province values in meta.json. New saves store
    # those values directly in map_data.json; this overlay remains for old saves
    # and history snapshots that still include a per-turn province block.
    if save_meta and "provinces" in save_meta:
        queries.overlay_saved_province_data(
            world_state.raw_json_data, save_meta["provinces"])

    for k, v in world_state.raw_json_data.items():
        color_tuple = _province_color(k)

        v["owner"] = _province_owner(v)
        # The map is between turns, so no capture is pending. A selected past
        # turn would otherwise keep the owners of the turn saved last.
        v.pop("_turn_start_owner", None)

        v["cores"] = v.get("cores", [])
        # Remove disabled units from provinces and transport cargo.
        queries.remove_units_of_families(v, disabled_units)
        _repair_province(v, bldg_lib)

        v["json_key"], v["map_color"] = k, color_tuple

        world_state.map_data[color_tuple] = v
        world_state.id_to_province[v["id"]] = v


def _repair_factions(context, save_meta):
    world_state = world_for(context)
    session_state = session_for(context)
    # --- REPAIR FACTION ROSTERS ---
    # Runs before the pre-war maps below, which are built off the rosters.
    diplomacy_lifecycle.normalize_diplomacy_channels(world_state.nation_data)
    factions_disabled = (
        queries.get_scenario_flag("disable_factions", c.DEFAULT_DISABLE_FACTIONS, world_state.scenario_settings)
        or queries.get_scenario_flag("battle_royale", c.DEFAULT_BATTLE_ROYALE, world_state.scenario_settings))
    if save_meta and "factions" in save_meta:
        faction_records.restore(context, save_meta["factions"])
        if factions_disabled:
            faction_records.restore(context, {})
    elif factions_disabled:
        faction_records.restore(context, {})
    else:
        # Preserve the established repair order before converting old country fields.
        migrations.repair_faction_rosters(dict(world_state.nation_data), world_state.map_data)
        faction_records.restore(context)

    # A saved game can be written immediately after the last territorial
    # faction member falls. Do not revive that exhausted bloc on load: without
    # a member that owns land, its exiles have no path back into the world.
    if not session_state.is_editor:
        exhausted_factions = ownership.retire_exhausted_factions(context)
        if exhausted_factions:
            # Retiring a normal nation removes its diplomacy immediately; this
            # completes the other half of ordinary cleanup for former exiles.
            movement_processor.process_dead_nations(context)

    # A faction needs a chair before any screen, peace negotiation, or AI can
    # reason about it.  Turn processing heals this state too, but a loaded save
    # must already be internally consistent before its first turn.
    faction_leadership.repair_leaderless_factions(context)

    # Init Pre-War Maps for Factions starting at war
    for record in world_state.factions.values():
        fac = record["name"]
        if not record["pre_war_borders"] and queries.is_faction_at_war(fac, world_state.nation_data):
            queries.save_faction_pre_war_map(fac, world_state.map_data, world_state.nation_data)


def _apply_scenario_historical_leaders(load_path, nation_data, year, month, day):
    """Apply timeline appearances to built-in historical scenarios."""
    if load_path and c.SCENARIOS_HISTORICAL_DIR.replace("\\", "/") in str(load_path).replace("\\", "/"):
        queries.apply_historical_leader_timeline(nation_data, year, month, day)


def load_map_assets(context, load_path, scenario_settings=None, *, load_presentation=True):
    """Load synchronously for backend tools and callers with their own worker."""
    for _ in load_map_asset_steps(context, load_path, scenario_settings,
                                  load_presentation=load_presentation):
        pass


def load_map_asset_steps(context, load_path, scenario_settings=None, *, load_presentation=True):
    return LoadingSteps(
        _load_map_asset_steps(context, load_path, scenario_settings, load_presentation=load_presentation),
        map_asset_loading_step_count(load_path))


def _load_map_asset_steps(context, load_path, scenario_settings=None, *, load_presentation=True):
    """Load the same world in stages that the browser can run between frames."""
    yield "Preparing Map..."
    world_state = world_for(context)
    session_state = session_for(context)
    _clear_loaded_world(context)
    has_explicit_path = bool(load_path)

    _store_scenario_settings(context, scenario_settings)

    # --- PROCEDURAL INTERCEPT ---
    if load_path == "PROCEDURAL":
        yield "Generating Map..."
        _load_procedural_world(context, load_presentation)
        return

    load_path = _resolve_load_path(load_path)

    yield "Loading Map Images..."
    _load_map_images(context, load_path, load_presentation)

    # 2. Read the save and convert it to the current version before any of it is used.
    yield "Reading Game Data..."
    # A selected turn is upgraded in place below, so its history no longer matches the file.
    save_meta, raw_map_data, history = read_save_files(
        load_path, world_state.history_encoder if context.history_turn is None else None)
    yield "Preparing Game Data..."
    if session_state.selection_mode and isinstance(save_meta, dict):
        # Standalone export imports this loader as well.
        from data.io import standalone_game
        legacy_settings = standalone_game.legacy_export_settings_for_scenario(load_path)
        if legacy_settings is not None:
            migrations.convert_scenario_interesting_countries(save_meta, legacy_settings)
    migrations.upgrade_save(save_meta if save_meta is not None else {}, raw_map_data)
    # Other snapshots stay in their saved format. Only the selected turn becomes live state.
    if context.history_turn is not None:
        _require_turn_history(save_meta)
        migrations.upgrade_history_turn(history.get(str(context.history_turn)), raw_map_data)
    restore_scenario_metadata(context, save_meta, load_path if has_explicit_path else None)

    _apply_saved_scenario_settings(context, save_meta)

    # Active libraries and indexes belong to this world.
    yield "Preparing Libraries..."
    runtime = rebuild(context)
    unit_lib = runtime.libraries["unit_library"]
    tech_tree = runtime.libraries["tech_tree"]
    disabled_tech_keys = runtime.disabled_tech_keys
    # The map editor applies the map's own defaults. See queries.get_category_setting.
    disabled_units = set(queries.get_category_setting(
        world_state.scenario_settings, "unit_disabled", [], map_editor=session_state.is_editor))

    replace_mapping(world_state, "history", history)

    if save_meta:
        # These compare saved research with the active tree, so they run after it is selected.
        # Every snapshot shares the save's research_years, so this one converts all history.
        saved_years = save_meta.get("research_years")
        migrations.migrate_infantry_research(save_meta, tech_tree, world_state.history)
        if save_meta["research_years"] != saved_years:
            world_state.history_encoder.restart()

    if context.history_turn is not None and save_meta:
        _apply_history_snapshot(save_meta, world_state.history, context.history_turn)

    if save_meta:
        # These change only live state, so they run after a selected turn becomes live.
        migrations.clamp_research_levels(save_meta, tech_tree)
        migrations.grant_research_prerequisites(save_meta, tech_tree)
    # This also runs after a selected turn becomes live.
    migrations.clamp_saved_unit_levels(save_meta or {}, raw_map_data, unit_lib)

    yield "Loading Countries..."
    _load_nation_records(context, save_meta, disabled_tech_keys)

    _load_default_images(context, scrub_images=load_presentation)
    # --- THE FIX: Use .get() with a fallback color ---
    context.nation_colors = country_io.nation_colors_from(world_state.nation_data)

    _restore_session_properties(context, save_meta)
    if _is_base_map(load_path):
        # Base maps are templates. Their stored year is ignored so a new map starts
        # where the research timeline and the default starting research begin.
        world_state.time_manager.year = c.START_YEAR

    tm = world_state.time_manager
    _apply_scenario_historical_leaders(load_path, world_state.nation_data, tm.year, tm.month_index, tm.day)

    yield "Loading Provinces..."
    _load_provinces(context, raw_map_data, save_meta, disabled_units)

    # Units always take their stats from the active library.
    yield "Preparing Units..."
    queries.refresh_unit_stats(world_state.map_data, world_state.nation_data, unit_lib)
    queries.normalize_air_orders(world_state.map_data)
    yield "Preparing Map Geometry..."
    if load_presentation:
        queries.build_air_geometry(context)
    else:
        # Geometry needs pixels, but a backend retains no display surface.
        queries.build_air_geometry(context, pygame.image.load(os.path.join(load_path, "id_map.png")))

    yield "Preparing Diplomacy..."
    _repair_factions(context, save_meta)
    if save_meta and not (session_state.is_editor or session_state.selection_mode):
        active_nations = queries.get_politically_active_nations(world_state.map_data, world_state.nation_data)
        war_actions.reconcile_retired_military_access(world_state.nation_data, active_nations)
    treaty_effects.expire_obsolete_peace(world_state.nation_data)

    queries.repair_spawned_territories(world_state.nation_data, world_state.map_data)

    # --- AUTO NAME STARTING UNITS ---
    unit_counters = {}
    for prov in world_state.map_data.values():
        for unit in queries.units_with_air_cargo(prov.get("units", [])):
            if not unit.get("custom_name"):
                unit["custom_name"] = queries.generate_unit_custom_name(unit, unit_counters, context=context)

    # Army rosters are saved on countries while their members live in
    # provinces.  Repair both ends together after every map load, including
    # legacy maps which need persistent unit IDs generated for the first time.
    queries.normalize_armies(world_state.nation_data, world_state.map_data)
    puppet_actions.reconcile_division_command(world_state.map_data, world_state.nation_data)
    _restore_tactical_player(context, save_meta)

    # --- FORCE TIME-APPROPRIATE RESEARCH ---
    # Only when actually starting a fresh game from a scenario (selection_mode) --
    # never on a save already in progress, where research has since moved on
    # through normal play, and never on an editor load, which drives this itself
    # (see research_screens.py / date_economy_screens.py) so manual per-nation
    # edits between those triggers aren't clobbered on every re-open.
    if session_state.selection_mode and queries.get_scenario_flag(
            "force_time_appropriate_research", c.DEFAULT_FORCE_TIME_APPROPRIATE_RESEARCH,
            world_state.scenario_settings):
        queries.apply_time_appropriate_research_to_map(context, world_state.time_manager.year)

    # A new game starts with no world events. This runs after the load repairs
    # above, whose notes would otherwise be the new game's first news.
    if session_state.selection_mode:
        diplomacy_events.clear_global_events(world_state.nation_data)


def load_backend_state(load_path, *, is_scenario=False, scenario_settings=None, history_turn=None,
                       skip_initial_income=False, feedback=None):
    """Load the same world rules without surfaces, widgets, or a map screen."""
    context = BackendState(feedback=feedback)
    context.load_path = load_path
    context.history_turn = history_turn
    context.session.selection_mode = is_scenario
    load_map_assets(context, load_path, scenario_settings, load_presentation=False)
    economy_processor.initialize_income(context, skip=skip_initial_income)
    modding.emit("map_loaded", context)
    return context


def apply_authoritative_snapshot(context, snapshot):
    """Replace mutable game state on a map with a player's filtered snapshot.

    Real-time clients apply each server broadcast with this, and a tournament
    player's loaded map applies its own projection. See queries.player_snapshot_projection.
    """
    world_state = world_for(context)
    if not isinstance(snapshot, dict):
        return
    if "script_variables" in snapshot:
        world_state.script_variables = copy.deepcopy(snapshot["script_variables"])
    context._supply_presentation = None
    context._supply_presentation_drops = None
    context._movement_speed_presentation = {}
    context.player_supply_projection = queries.normalize_supply_projection(snapshot.get("player_supply"))
    world_state.scenario_metadata = queries.normalized_scenario_metadata(snapshot.get("scenario_metadata", {}))
    settings = snapshot.get("scenario_settings")
    if isinstance(settings, dict):
        world_state.scenario_settings = copy.deepcopy(settings)
        rebuild(context)
    # Badges are local preferences. Server broadcasts must not mark them unread again.
    local_event_reads = unit_events.saved_reads(context)
    clear_selection = getattr(context, "clear_map_unit_selection", None)
    if clear_selection:
        clear_selection()
    # Message read and popup flags are local UI state, not game-state changes.
    # The server deliberately keeps inbound messages unread so a reconnecting
    # player can still discover them.  Retain a matching local message's flags
    # while replacing the authoritative diplomatic/game data, otherwise every
    # state broadcast makes an already handled offer look new again.
    local_message_state = {}
    player_country = context.session.player_country
    current_player = context.world.nation_data.get(player_country, {})
    for message in current_player.get("inbox", []) if isinstance(current_player, dict) else []:
        if not isinstance(message, dict):
            continue
        message_id = message.get("message_id")
        if message_id:
            local_message_state[message_id] = {
                key: message[key] for key in ("read", "popup_shown", "spectator_read")
                if key in message
            }

    nation_data = copy.deepcopy(snapshot.get("nation_data", world_state.nation_data))
    if "nation_data" in snapshot:
        research_snapshot = {"nation_data": nation_data}
        if "research_years" in snapshot:
            research_snapshot["research_years"] = snapshot["research_years"]
        migrations.migrate_infantry_research(research_snapshot, queries.get_tech_tree(context))
    diplomacy_lifecycle.normalize_diplomatic_records(nation_data)
    incoming_player = nation_data.get(player_country, {}) if isinstance(nation_data, dict) else {}
    for message in incoming_player.get("inbox", []) if isinstance(incoming_player, dict) else []:
        if not isinstance(message, dict):
            continue
        saved_state = local_message_state.get(message.get("message_id"))
        if saved_state:
            message.update(saved_state)
    replace_mapping(world_for(context), "nation_data", nation_data)
    focus_trees.restore_trees(world_state, snapshot)
    if "nation_data" in snapshot or "factions" in snapshot:
        faction_records.restore(context, snapshot.get("factions"))
    context.country_economy_summaries = copy.deepcopy(snapshot.get("country_economy_summaries", {}))
    queries.apply_snapshot_province_state(world_state.map_data, snapshot.get("provinces", {}))
    date = snapshot.get("date", {})
    if isinstance(date, dict):
        world_state.time_manager.day = date.get("day", world_state.time_manager.day)
        world_state.time_manager.month_index = date.get("month", world_state.time_manager.month_index)
        world_state.time_manager.year = date.get("year", world_state.time_manager.year)
        world_state.time_manager.total_turns = date.get("total_turns", world_state.time_manager.total_turns)
    unit_events.restore(context, snapshot | {"unit_event_read_turns": local_event_reads})
    # These are local intent buffers.  The processed server snapshot has now
    # either applied or rejected them. Start the next turn with fresh drafts.
    if context.session.is_realtime:
        context.session.pending_faction_rename = None
        context.session.pending_subject_appearances = {}
        context.session.realtime_volunteer_drafts = {}
    if context.presentation_enabled:
        context.refresh_all_maps()
