"""Save-dictionary builders and country-record compaction."""

import copy
import data.constants as c
import mod_loader
import modding
from data.io import standalone_music, starting_defaults
from data.state_access import session_for, world_for
from data.queries.countries import INTERESTING_COUNTRY_RANKS
from map_logic import politics
from map_logic.ai.ai_personality import LLM_BEHAVIOR_FIELD
from map_logic.diplomacy import faction_records, diplomacy_lifecycle, diplomacy_messages, peace_scope, volunteers
from data.queries.content import get_research_years
from data.queries.country_summary import get_shared_country_economy_summaries
from data import queries


def normalized_scenario_metadata(metadata):
    """Copy optional scenario information and normalize any country recommendations."""
    if not isinstance(metadata, dict):
        raise ValueError("Scenario metadata must be an object.")
    result = copy.deepcopy(metadata)
    for key in ("author", "description"):
        value = result.setdefault(key, "")
        if not isinstance(value, str):
            raise ValueError(f"Scenario {key} must be text.")
    if "interesting_countries" in result:
        result["interesting_countries"] = normalized_interesting_countries(result["interesting_countries"])
    return result


def normalized_interesting_countries(value):
    """Copy recommendations with valid country IDs and ranks, keeping one per country."""
    entries, listed = [], set()
    for entry in value if isinstance(value, list) else ():
        if (not isinstance(entry, dict) or not isinstance(entry.get("country"), str) or not entry["country"]
                or entry["country"] in listed or entry.get("rank") not in INTERESTING_COUNTRY_RANKS):
            continue
        description = entry.get("description")
        entries.append(dict(copy.deepcopy(entry), description=description if isinstance(description, str) else ""))
        listed.add(entry["country"])
    return entries

#: How the standalone background image fits the screen, in the order the export screen offers them.
#: fill covers the screen without stretching and crops the edges. stretch matches the screen exactly.
#: actual keeps the image's own size, centered.
STANDALONE_IMAGE_FITS = ("fill", "stretch", "actual")


def _is_rgb(value):
    return (isinstance(value, list) and len(value) == 3
            and all(type(channel) is int and 0 <= channel <= 255 for channel in value))


def normalized_standalone_export_settings(settings):
    """Copy standalone export settings. Missing or unreadable values use the defaults.

    The standalone menu fills background_color, an RGB list. background_image is Base64 text
    of a PNG file, or empty. The menu draws it over the background color.
    image_fit is one of STANDALONE_IMAGE_FITS. image_smoothing chooses smooth or nearest-pixel scaling.
    Unknown fields are kept. Maps saved before these settings existed use the default color.
    """
    result = copy.deepcopy(settings) if isinstance(settings, dict) else {}
    if not _is_rgb(result.get("background_color")):
        result["background_color"] = list(c.DEFAULT_BG_COLOR)
    if not isinstance(result.get("background_image"), str):
        result["background_image"] = ""
    if result.get("image_fit") not in STANDALONE_IMAGE_FITS:
        result["image_fit"] = STANDALONE_IMAGE_FITS[0]
    if not isinstance(result.get("image_smoothing"), bool):
        result["image_smoothing"] = True
    result.pop("interesting_countries", None)
    result["music"] = standalone_music.normalized_music(result.get("music"))
    return result


def normalized_conversation_colors(value):
    """Copy valid country RGB preferences at the save boundary."""
    if not isinstance(value, dict):
        return {}
    return {country: list(color) for country, color in value.items()
            if isinstance(country, str) and country
            and isinstance(color, (list, tuple)) and len(color) == 3
            and all(type(channel) is int and 0 <= channel <= 255 for channel in color)}


def merge_country_templates(nation_data):
    """Restore catalog countries and add missing fields in place.

    Empty save records are references to the shared country catalog. Filling
    them in place preserves the saved iteration order, including custom IDs,
    and keeps catalog countries available unless a spectator explicitly deleted them.
    Copies keep live edits from changing the process-wide template cache.
    """
    deleted = nation_data.get("GLOBAL_EVENTS", {}).get("deleted_countries", [])
    for country in deleted:
        nation_data.pop(country, None)
    for country, template in queries.get_country_data().items():
        if country in deleted:
            continue
        if country not in nation_data:
            nation_data[country] = copy.deepcopy(template)
            continue
        current = nation_data[country]
        # SYNC FIX: Merge missing top-level and research keys from the base
        # template so old saves immediately get new fields and tech keys.
        for key, value in template.items():
            if key not in current:
                current[key] = copy.deepcopy(value)
        if "research" in template:
            research = current.setdefault("research", {})
            for key, value in template["research"].items():
                if key not in research:
                    research[key] = copy.deepcopy(value)
    return nation_data


def overlay_saved_province_data(map_data, saved_provinces):
    """Apply legacy or history province overlays to their map-data records."""
    malformed_resources = 0
    for json_key, saved_province in saved_provinces.items():
        province = map_data.get(json_key)
        if province is not None and saved_province:
            if not isinstance(saved_province, dict):
                continue
            # A pre-fix history snapshot could contain resource names as a
            # list: snapshot_history used a list copier on the resources dict.
            # Do not replace a valid current resource mapping with that known
            # malformed value.  There is no amount data to recover from it,
            # but preserving the current mapping avoids silent resource loss.
            overlay = copy.deepcopy(saved_province)
            resources = overlay.get("resources")
            if "resources" in overlay and not isinstance(resources, dict):
                malformed_resources += 1
                del overlay["resources"]
            _drop_replaced_inactive_buildings(province, overlay)
            province.update(overlay)
    if malformed_resources:
        print(f"[WARN] Ignored malformed saved resources in {malformed_resources} province overlay(s).")


_PROVINCE_STATE_DEFAULTS = {
    "cores": list,
    "units": list,
    "building_queue": list,
    "unit_queue": list,
    "orders": list,
    "resources": dict,
    "buildings": list,
}


def build_saved_province_data(data):
    """Build province state and retain the coastal flag in the saved format."""
    state = {"owner": data["owner"], "is_coastal": data.get("is_coastal", False),
             **{key: data.get(key, default()) for key, default in _PROVINCE_STATE_DEFAULTS.items()}}
    # Most provinces have no building of a mod that is off, so their data does not grow.
    if data.get("inactive_buildings"):
        state["inactive_buildings"] = data["inactive_buildings"]
    return state


def _drop_replaced_inactive_buildings(province, update):
    """An update with the buildings of another turn lists its inactive buildings only if it has some."""
    if "buildings" in update:
        province.pop("inactive_buildings", None)


def apply_snapshot_province_state(map_data, saved_provinces):
    """Apply present state fields and retain the loaded map's geometry."""
    by_json_key = {province.get("json_key"): province for province in map_data.values()}
    fields = ("owner", "inactive_buildings", *_PROVINCE_STATE_DEFAULTS)
    for json_key, update in saved_provinces.items():
        province = by_json_key.get(json_key)
        if not province or not isinstance(update, dict):
            continue
        _drop_replaced_inactive_buildings(province, update)
        province.update({key: copy.deepcopy(update[key]) for key in fields if key in update})
        # The snapshot is between turns, so the owner it gives is not a pending capture.
        province.pop("_turn_start_owner", None)


def build_map_data_save(context):
    """Return a self-contained map snapshot with current province state.

    Province state is stored in map_data.json for new saves. This makes the
    separate meta.json province overlay unnecessary while retaining the
    structural and unknown fields already attached to each live province.
    """
    world_state = world_for(context)
    return {
        data["json_key"]: copy.deepcopy(data)
        for data in world_state.map_data.values()
    }


def build_map_geometry_save(raw_map_data, saved_provinces):
    """Keep map geometry without fields already stored in the province snapshot.

    Preserve unknown fields and provinces without a matching state record.
    The loader restores current state through overlay_saved_province_data.
    """
    return {
        key: {field: copy.deepcopy(value) for field, value in province.items()
              if field not in saved_provinces.get(key, {})}
        for key, province in raw_map_data.items()
    }


def map_data_with_saved_provinces(map_data, saved_provinces):
    """Return map geometry with a legacy province snapshot embedded in it."""
    result = copy.deepcopy(map_data)
    overlay_saved_province_data(result, saved_provinces)
    return result


# These optional bookkeeping fields have empty defaults at their readers.
# Do not generalize this to arbitrary empty values: an empty custom field may
# be an intentional override and must survive a save.
_EMPTY_COUNTRY_SAVE_FIELDS = {
    "pending_diplomacy": {},
    "relations": {},
    "diplo_responses": {},
    "military_attaches": [],
    "armies": [],
    "war_durations": {},
}


def _country_uses_only_template_defaults(country, template):
    """Whether restoring this record loses no authored or gameplay state."""
    if not isinstance(country, dict):
        return False
    for key, value in country.items():
        if key == "research" and isinstance(value, dict):
            # The loader already fills missing research keys. Preserve any
            # override or unknown technology, including an explicitly zero level.
            baseline = template.get(key, {})
            if any(tech not in baseline or level != baseline[tech]
                   for tech, level in value.items()):
                return False
        elif (key in ("flag_data", "portrait_data")
              and not template.get(key) and value in ("", "DEFAULT")):
            # _load_default_images resolves both to the same local/default asset.
            continue
        elif key in template:
            if value != template[key]:
                return False
        elif key not in _EMPTY_COUNTRY_SAVE_FIELDS or value != _EMPTY_COUNTRY_SAVE_FIELDS[key]:
            return False
    return True


def compact_nation_data(nation_data, *reference_blocks):
    """Replace unused, unmodified catalog records with empty template references.

    Keep every custom/modified record and the transitive country references in
    retained state, province data and metadata. Scanning dictionary keys too
    protects diplomacy tables and pre-war ownership maps. Unknown state is
    retained conservatively. Empty placeholders preserve iteration order (and
    thus AI/random/diplomacy ordering) without duplicating hundreds of templates.
    Live state and shared templates are never mutated.
    """
    templates = queries.get_country_data()
    candidates = {
        name for name, country in nation_data.items()
        if name in templates and name not in c.UNPLAYABLE_COUNTRIES
        and _country_uses_only_template_defaults(country, templates[name])
    }
    required = set(nation_data) - candidates
    pending = [nation_data[name] for name in required]
    pending.extend(reference_blocks)
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, (list, tuple, set)):
            pending.extend(value)
        elif isinstance(value, str) and value in nation_data and value not in required:
            required.add(value)
            pending.append(nation_data[value])
    return {name: country if name in required else {}
            for name, country in nation_data.items()}


def compact_save_nation_data(save_dict, map_data):
    """Compact a disk metadata payload, protecting all other saved fields."""
    references = {key: value for key, value in save_dict.items() if key != "nation_data"}
    save_dict["nation_data"] = compact_nation_data(
        save_dict["nation_data"], map_data, references)
    return save_dict


def saved_tactical_player_unit_id(context):
    """Identify the live tactical division without saving a second copy of the unit."""
    session = session_for(context)
    if not session.tactical_mode:
        return None
    if (session.is_editor or session.selection_mode or session.is_networked or session.player_unit is None):
        return None
    unit = session.player_unit
    if unit.get("health", 0) <= 0 or unit.get("owner") != session.player_country:
        return None
    world = world_for(context)
    if not any(other is unit for province in world.map_data.values()
               for other in queries.units_with_air_cargo(province.get("units", []))):
        return None
    queries.ensure_unit_ids(world.map_data)
    return unit["unit_id"]


def normalize_saved_diplomacy(context):
    """Canonicalize message identities before exporting live choices."""
    world_state = world_for(context)
    diplomacy_lifecycle.normalize_diplomatic_records(world_state.nation_data)


def build_saved_world_fields(context, *, include_provinces=True):
    """Build the world fields shared by saves and turn history."""
    world = world_for(context)
    fields = {
        "nation_data": faction_records.saved_country_projection(world.nation_data),
        "factions": copy.deepcopy(world.factions),
        "script_variables": world.script_variables,
        "tactical_player_unit_id": saved_tactical_player_unit_id(context),
    }
    # Only games with mods have this.
    if world.mod_data:
        fields["mod_data"] = modding.saved_copies(world.mod_data)
    if include_provinces:
        fields["provinces"] = {province["json_key"]: build_saved_province_data(province)
                               for province in world.map_data.values()}
    return fields


def saved_ironman_mode(metadata):
    """Read the save-wide history setting. Only a JSON boolean can enable it."""
    return isinstance(metadata, dict) and metadata.get("ironman_mode") is True


def build_save_dict(context, *, include_provinces=True, compact_countries=False, include_local_preferences=False):
    """Standardize save state; only disk saves opt into country compaction.

    Network snapshots keep complete records for projection and authentication;
    they do not rely on the recipient having an identical country catalog.
    Disk saves opt into local display preferences. Network snapshots omit them.
    """
    world_state = world_for(context)
    normalize_saved_diplomacy(world_state)
    session_state = session_for(context)
    # Local import: avoids a circular import with map_logic.system32.unit_events.
    from map_logic.system32 import unit_events
    scenario_settings = world_state.scenario_settings or {}
    # Keep this setting explicit in every new save. Older base maps omit it,
    # but their effective default is OFF and that default should survive the
    # editor's copy/save path instead of disappearing from meta.json.
    scenario_settings.setdefault("force_time_appropriate_research",
                                 starting_defaults.get_starting_rule("force_time_appropriate_research"))

    save_dict = {
        **build_saved_world_fields(context, include_provinces=include_provinces),
        "version": c.GAME_VERSION,
        "generated_at": queries.datetime.now().isoformat(),
        "date": {
            "day": world_state.time_manager.day,
            "month": world_state.time_manager.month_index,
            "year": world_state.time_manager.year,
            "total_turns": world_state.time_manager.total_turns
        },
        "loop_map": world_state.loop_map,
        "player_country": session_state.player_country,
        "active_players": session_state.active_players,
        "current_player_index": session_state.current_player_index,
        "scenario_settings": scenario_settings,
        "scenario_metadata": normalized_scenario_metadata(world_state.scenario_metadata),
        "standalone_export_settings": normalized_standalone_export_settings(world_state.standalone_export_settings),
        "global_rules": world_state.global_rules,
        "ai_war_waits": world_state.ai_war_waits,
        "default_research": world_state.default_research,
        "research_years": get_research_years(context=context),
        "unit_event_log": unit_events.saved_log(context),
        "unit_event_read_turns": unit_events.saved_reads(context),
    }
    if world_state.ironman_mode:
        save_dict["ironman_mode"] = world_state.ironman_mode
    # A scenario can move to players without these mods, so only a game lists them.
    if not session_state.is_editor and (mods := mod_loader.gameplay_mods()):
        save_dict["mods"] = mods
    if world_state.default_focus_tree:
        save_dict["default_focus_tree"] = copy.deepcopy(world_state.default_focus_tree)
    if include_local_preferences:
        save_dict["conversation_colors"] = normalized_conversation_colors(session_state.conversation_colors)
    realtime_metadata = context.realtime_match_metadata
    if isinstance(realtime_metadata, dict):
        # Additive metadata keeps the normal save/load format compatible with
        # old single-player and tournament files.
        save_dict["realtime_match"] = realtime_metadata
    
    if compact_countries:
        compact_save_nation_data(save_dict, world_state.map_data)
    return save_dict


# Country fields only the country itself may see. Every multiplayer and spectator view removes them.
PRIVATE_COUNTRY_FIELDS = (
    "production_queue", "current_research", "research_queue", "research_progress", "research", "inbox",
    "pending_diplomacy", "pending_reactions", "diplo_responses", "draft_lists", "peace_choices", "queued_ai_actions", "ai_notebook",
    "release_puppet_queue", "focus_progress", "pending_volunteer_send_homes", "pending_military_attache_revocations",
    "orders", "armies", "automation", "materials", "manpower", "fuel", "manpower_pool", "materials_pool",
    "fuel_pool", *politics.DRIFT_KEYS, "research_funding_slider", "new_puppet_siphon_rates")


def strip_private_unit_orders(unit):
    # Hold preferences still classify the visible enemy reserve panels.
    for field in ("order", "lane_target", "repair_trip"):
        unit.pop(field, None)


def player_snapshot_projection(context, snapshot, country_id, *, player_supply=None):
    """Filter a network save before transmission, including raw map geometry."""
    world_state = world_for(context)
    result = copy.deepcopy(snapshot)
    result.pop("tactical_player_unit_id", None)
    visible = queries.viewer_visible_provinces(world_state, country_id)
    result["player_supply"] = queries.SupplySnapshot(context).player_summary(country_id, visible, player_supply)
    # Mod code can store anything here, including data that this player must not see.
    result.pop("mod_data", None)
    # Only the map editor uses these settings, and a background image can be large.
    result.pop("standalone_export_settings", None)
    metadata = result.get("scenario_metadata")
    if isinstance(metadata, dict):
        metadata.pop("interesting_countries", None)
    # Local import: avoids a circular import with map_logic.system32.unit_events.
    from map_logic.system32 import unit_events
    report = unit_events.normalize_log(result.get("unit_event_log"),
                                      result.get("date", {}).get("total_turns", 0))
    report["events"] = [row for row in report["events"] if row["owner"] == country_id]
    result["unit_event_log"] = report
    result["unit_event_read_turns"] = {
        owner: turn for owner, turn in result.get("unit_event_read_turns", {}).items()
        if owner == country_id and turn == report["turn"]}
    result["country_economy_summaries"] = get_shared_country_economy_summaries(
        country_id, world_state.map_data, world_state.nation_data, context=context)
    # New record fields must not bypass the established country visibility policy.
    result["factions"] = {
        identity: {key: copy.deepcopy(record[key])
                   for key in ("name", "leader", "members", "pre_war_borders") if key in record}
        for identity, record in result.get("factions", {}).items()}
    for other_id, country in result.get("nation_data", {}).items():
        if not isinstance(country, dict):
            continue
        country.pop(LLM_BEHAVIOR_FIELD, None)
        country.pop(diplomacy_messages.LLM_REPLY_DIAGNOSTICS_FIELD, None)
        if other_id != country_id:
            peace = country.get("pending_diplomacy", {}).get(country_id, {})
            for field in PRIVATE_COUNTRY_FIELDS:
                country.pop(field, None)
            if "volunteer_missions" in country:
                country["volunteer_missions"] = volunteers.public_missions(result["nation_data"], other_id)
            # A recipient needs the delivered offer and its identity to answer it.
            # Keep drafts, escrow, and messages addressed to anybody else private.
            if isinstance(peace, dict) and peace.get("action") == peace_scope.PEACE_ACTION and peace.get("turns", 0) > 0:
                country["pending_diplomacy"] = {country_id: {key: peace[key] for key in (
                    "action", "turns", "request_id", "parameters", "message", "delivered_turn") if key in peace}}
    by_key = {p["json_key"]: p for p in world_state.map_data.values()}
    for key, province in result.get("provinces", {}).items():
        original = by_key.get(key)
        if original is None:
            continue
        can_see = visible is None or original["id"] in visible
        province["units"] = [unit for unit in province.get("units", [])
            if queries.is_unit_visible_on_map(unit, country_id, original, world_state.nation_data, visible)]
        for unit in queries.units_with_air_cargo(province["units"]):
            commander = queries.unit_command_country(unit, world_state.nation_data)
            if unit.get("owner") != country_id and commander != country_id:
                strip_private_unit_orders(unit)
                unit.pop("puppet_commander", None)
        if original.get("owner") != country_id:
            for field in ("building_queue", "unit_queue", "orders"):
                province[field] = []
        if not can_see:
            province["resources"] = {}
            province["buildings"] = []
            province.pop("inactive_buildings", None)
    for key, raw in result.get("_raw_map_data", {}).items():
        projected = result.get("provinces", {}).get(key)
        if projected is not None:
            for field in ("units", "building_queue", "unit_queue", "orders", "resources", "buildings"):
                raw[field] = copy.deepcopy(projected.get(field, []))
        else:
            raw["units"] = []
            raw["building_queue"] = raw["unit_queue"] = raw["orders"] = []
    result["player_country"] = country_id
    return result
