"""Map editor paint regions, bulk setup changes, and undo/redo state."""

import base64
import copy

import pygame

import data.constants as c
from data.state_access import world_for, session_for
from data import queries
from data.queries.unit_info import get_base_unit_name, units_with_air_cargo
from data.queries.units import apply_library_stats
from data.queries.images import load_png_b64
from data.queries.saves import normalized_interesting_countries, normalized_scenario_metadata, normalized_standalone_export_settings
from data.queries.files import validated_scenario_name

MAX_EDITOR_HISTORY = 30


def editor_brush_supports_fill(mode):
    return mode in ("NATION", "CORE")


def get_editor_paint_region(province, id_to_province, mode):
    """Return connected land with the same owner or core set as the clicked tile."""
    if not editor_brush_supports_fill(mode) or province.get("owner") in c.WATER_COUNTRIES:
        return []

    def tile_type(tile):
        return tile.get("owner") if mode == "NATION" else frozenset(tile.get("cores", []))

    source_type = tile_type(province)
    pending = [province]
    visited = {province["id"]}
    region = []
    while pending:
        current = pending.pop()
        region.append(current)
        for neighbor_id in current.get("neighbors", []):
            if neighbor_id in visited:
                continue
            visited.add(neighbor_id)
            neighbor = id_to_province.get(neighbor_id)
            if (neighbor is not None and neighbor.get("owner") not in c.WATER_COUNTRIES
                    and tile_type(neighbor) == source_type):
                pending.append(neighbor)
    return region


def _get_current_map_state(context):
    world_state = world_for(context)
    provinces = {}
    for color_key, prov in world_state.map_data.items():
        provinces[color_key] = {
            "owner": prov.get("owner"),
            "cores": copy.deepcopy(prov.get("cores", [])),
            "buildings": copy.deepcopy(prov.get("buildings", [])),
            "resources": copy.deepcopy(prov.get("resources", {})),
            "units": copy.deepcopy(prov.get("units", []))
        }
        if "building_queue" in prov:
            provinces[color_key]["building_queue"] = copy.deepcopy(prov["building_queue"])
    countries = {country_id: {key: copy.deepcopy(country[key]) for key in ("claims", "armies") if key in country}
                 for country_id, country in world_state.nation_data.items() if isinstance(country, dict)}
    return provinces, countries


def _apply_map_state(context, state):
    world_state = world_for(context)
    provinces, countries = state
    for color_key, saved_prov in provinces.items():
        prov = world_state.map_data.get(color_key)
        if prov:
            prov.update(copy.deepcopy(saved_prov))
    for country_id, saved_country in countries.items():
        country = world_state.nation_data.get(country_id)
        if country is not None:
            for key in ("claims", "armies"):
                if key in saved_country:
                    country[key] = copy.deepcopy(saved_country[key])
                else:
                    country.pop(key, None)
            
    # Apply the changes visually
    context.refresh_all_maps()


def save_editor_state(context):
    """Snapshots the current map data for the undo feature, clearing redo history."""
    # Any new physical edit destroys the active redo-timeline
    context.session.editor_redo_history.clear()
        
    context.session.editor_history.append(_get_current_map_state(context))
    
    if len(context.session.editor_history) > MAX_EDITOR_HISTORY:
        context.session.editor_history.pop(0)


def restore_editor_state(context):
    """Restores the last map state from the editor history (Undo)."""
    if not context.session.editor_history:
        context.show_feedback("Nothing to undo.")
        return
        
    # Save the current state to the redo stack before replacing it
    context.session.editor_redo_history.append(_get_current_map_state(context))
        
    last_state = context.session.editor_history.pop()
    _apply_map_state(context, last_state)
    context.show_feedback("Undo complete.")


def redo_editor_state(context):
    """Restores the next map state from the redo history (Redo)."""
    if not context.session.editor_redo_history:
        context.show_feedback("Nothing to redo.")
        return
        
    # Save the current state to the undo stack before replacing it
    context.session.editor_history.append(_get_current_map_state(context))
        
    next_state = context.session.editor_redo_history.pop()
    _apply_map_state(context, next_state)
    context.show_feedback("Redo complete.")


def can_bulk_edit_map(context):
    """Allow bulk setup changes only in an idle local map editor."""
    session = session_for(context)
    return bool(session.is_editor and not session.tactical_mode
                and not session.is_tournament and not session.is_realtime
                and not session.ai_is_thinking and not session.viewing_ai_moves
                and not session.is_refreshing and not session.is_saving)


def set_editor_metadata(context, name, author, description, *, interesting_countries=None):
    """Apply scenario information only in an idle local editor."""
    if not can_bulk_edit_map(context):
        raise ValueError("Metadata changes require an idle local map editor.")
    name = validated_scenario_name(name)
    metadata = normalized_scenario_metadata({"author": author, "description": description})
    if interesting_countries is not None:
        entries = normalized_interesting_countries(interesting_countries)
        if entries != interesting_countries:
            raise ValueError("Interesting Countries must contain valid, unique entries.")
        metadata["interesting_countries"] = entries
    world_for(context).scenario_metadata.update(metadata)
    session_for(context).editor_scenario_name = name


def set_standalone_export_setting(context, key, value):
    """Change one standalone export setting only in an idle local editor."""
    if not can_bulk_edit_map(context):
        raise ValueError("Standalone export settings require an idle local map editor.")
    if key not in normalized_standalone_export_settings({}):
        raise ValueError(f"{key!r} is not a standalone export setting.")
    settings = world_for(context).standalone_export_settings
    updated = normalized_standalone_export_settings({**settings, key: value})
    if updated[key] != value:
        raise ValueError(f"{value!r} is not a valid {key} setting.")
    settings.clear()
    settings.update(updated)


def set_standalone_background_image(context, png):
    """Store the bytes of a PNG file as the standalone menu's background image."""
    text = base64.b64encode(png).decode("ascii")
    try:
        load_png_b64(text)
    except (ValueError, pygame.error) as error:
        raise ValueError("Select a PNG image.") from error
    set_standalone_export_setting(context, "background_image", text)


EDITOR_BUILDING_GROUPS = {
    "industry": "Factories",
    "recruitment": "Recruitment Centers",
    "fortification": "Forts",
}


def editor_building_targets(context, group):
    """Return the active types of one of the game's building groups in library order. New buildings of mods have their own line."""
    if group not in EDITOR_BUILDING_GROUPS:
        raise ValueError("Select factories, recruitment centers, or forts.")
    library = queries.get_building_library(context)
    return [name for name in library if queries.building_line(name, library) == group]


def set_editor_buildings(context, group, target):
    """Replace existing buildings in one group. Do not add buildings to other tiles."""
    if not can_bulk_edit_map(context):
        raise ValueError("Bulk changes require an idle local map editor.")
    building_types = set(editor_building_targets(context, group))
    if target not in building_types:
        raise ValueError("Select a building from the chosen group in the active building library.")
    changes = []
    for province in world_for(context).map_data.values():
        buildings = province.get("buildings", [])
        changes.extend((buildings, index) for index, name in enumerate(buildings)
                       if name in building_types and name != target)
    if changes:
        save_editor_state(context)
        for buildings, index in changes:
            buildings[index] = target
        context.queue_editor_visual_refresh()
    return len(changes)


def editor_recruitment_building_levels(context):
    """Return the active numbered recruitment buildings by level."""
    return {queries.get_building_level(name): name for name in editor_building_targets(context, "recruitment")
            if queries.base_item_name_from_text(name) == "Recruitment Building"}


def add_editor_recruitment_buildings(context, mode, level=None):
    """Add one recruitment building to each factory province without one."""
    if not can_bulk_edit_map(context):
        raise ValueError("Bulk changes require an idle local map editor.")
    if mode not in ("same", "double", "fixed"):
        raise ValueError("Select how to set the recruitment building level.")
    levels = editor_recruitment_building_levels(context)
    if not levels:
        raise ValueError("No recruitment buildings in the active building library.")
    if mode == "fixed" and (type(level) is not int or level not in levels):
        raise ValueError("Select an available recruitment building level.")

    factory_levels = {name: queries.get_building_level(name)
                      for name in editor_building_targets(context, "industry")
                      if name == "Basic Factory" or queries.base_item_name_from_text(name) == "Factory"}
    recruitment_types = set(editor_building_targets(context, "recruitment"))
    multiplier = 2 if mode == "double" else 1
    changes = []
    for province in world_for(context).map_data.values():
        buildings = province.get("buildings", [])
        factory_level = max((factory_levels[name] for name in buildings if name in factory_levels), default=0)
        if not factory_level or recruitment_types.intersection(buildings):
            continue
        target_level = level if mode == "fixed" else factory_level * multiplier
        available_level = min(levels, key=lambda candidate: (abs(candidate - target_level), candidate))
        changes.append((buildings, levels[available_level]))
    if changes:
        save_editor_state(context)
        for buildings, name in changes:
            buildings.append(name)
        context.queue_editor_visual_refresh()
    return len(changes)


def editor_unit_targets(context, mode, value):
    """Choose family equipment by year or one-based family level."""
    if mode not in ("year", "level") or type(value) is not int or value < 1:
        raise ValueError("Enter a positive whole year or family level.")
    library = queries.get_unit_library(context)
    tree = queries.get_tech_tree(context)
    families = {}
    for name in library:
        metadata = queries.get_unit_metadata(name, library, context=context)
        requirements = [metadata["research"]] + metadata["requirements"]
        years = []
        for requirement in requirements:
            if "year" in requirement or "minimum_year" in requirement:
                years.append(requirement.get("year", requirement.get("minimum_year")))
            else:
                timeline = tree.get(requirement["tech"], {}).get("years", [])
                level = requirement["level"]
                if 0 < level <= len(timeline):
                    years.append(timeline[level - 1])
        families.setdefault(metadata["family"], []).append(
            (metadata["tier_order"], name, max(years) if years else None))
    targets = {}
    for family, tiers in families.items():
        tiers.sort(key=lambda item: item[0])
        if mode == "level":
            targets[family] = tiers[min(value, len(tiers)) - 1][1]
        else:
            eligible = [item for item in tiers if item[2] is not None and item[2] <= value]
            if eligible:
                targets[family] = eligible[-1][1]
    return targets


def set_editor_units(context, mode, value):
    """Change placed equipment, including cargo, without changing unit identity."""
    if not can_bulk_edit_map(context):
        raise ValueError("Bulk changes require an idle local map editor.")
    library = queries.get_unit_library(context)
    targets = editor_unit_targets(context, mode, value)
    changes = []
    skipped = 0
    for province in world_for(context).map_data.values():
        for unit in units_with_air_cargo(province.get("units", [])):
            current = queries.get_base_unit_type(unit)
            if current not in library:
                skipped += 1
                continue
            family = get_base_unit_name(current, library, context=context)
            target = targets.get(family)
            if target is None:
                skipped += 1
            elif target != current:
                changes.append((unit, target))
    if changes:
        save_editor_state(context)
        for unit, target in changes:
            if queries.is_in_transport(unit):
                mode = queries.get_transport_mode(unit) or "convoy"
                transport = "Convoy" if mode == "convoy" else "Truck"
                unit["original_type"] = target
                unit["type"] = f"{transport} ({target})"
            else:
                unit["type"] = target
            apply_library_stats(unit, library, world_for(context).nation_data)
            unit["order"] = {}
        context.queue_editor_visual_refresh()
    return len(changes), skipped


def editor_unit_owner_choices(context):
    """Return (label, ID) picker rows for every country that can own placed units."""
    nation_data = world_for(context).nation_data
    country_ids = sorted((country_id for country_id in nation_data
                          if country_id not in c.UNPLAYABLE_COUNTRIES),
                         key=lambda country_id: queries.get_country_display_name(
                             country_id, nation_data).lower())
    return queries.country_picker_items(country_ids, nation_data)


def transfer_editor_units(context, units, country_id):
    """Give placed units and their air cargo to another country.

    Orders are cleared because the previous owner planned them.
    """
    world_state = world_for(context)
    if country_id not in world_state.nation_data or country_id in c.UNPLAYABLE_COUNTRIES:
        raise ValueError("Select a country that can own units.")
    units = [unit for unit in units if unit.get("order") or any(
        member.get("owner") != country_id for member in units_with_air_cargo([unit]))]
    if not units:
        return 0
    save_editor_state(context)
    for unit in units:
        queries.set_unit_owner(unit, country_id, context=context)
        for member in queries.units_with_carrier_aircraft([unit]):
            member["order"] = {}
    queries.normalize_armies(world_state.nation_data, world_state.map_data)
    context.queue_editor_visual_refresh()
    return len(units)


def reset_editor_diplomacy(context):
    """Clear live diplomatic setup. Preserve territory, cores, and historical messages."""
    if not can_bulk_edit_map(context):
        raise ValueError("Bulk changes require an idle local map editor.")
    # Diplomacy imports queries during startup. Resolve its owners after initialization.
    from map_logic.diplomacy import diplomacy_lifecycle

    diplomacy_lifecycle.reset_editor_setup(context)
    # Map-only undo cannot restore diplomatic state or off-map volunteer placement.
    session_for(context).editor_history.clear()
    session_for(context).editor_redo_history.clear()
    context.refresh_diplomacy_maps()
