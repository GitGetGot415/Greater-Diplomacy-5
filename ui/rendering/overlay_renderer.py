"""Draws the map overlays: units, status icons, highlights, and the order of every layer."""

import pygame
import data.constants as c
from data import queries
from ui.rendering import army_markers, combat_bubbles, map_utils, symbol_loader, unit_boxes, unit_render_index
from data.io import country_io


APPLY_TILT_TO_STATUS_ICONS = True # Whether the tilt compresses training, disbanding, and construction icons
ICON_TRAINING = "Training"
ICON_CONSTRUCTION = "Hammer"
ICON_DISBANDING = "Disbanding"
ICON_REPAIRING = "Repairing"
ICON_UPGRADING = "Upgrading"
ICON_CONVERTING_TO_CONVOY = "Convoying"
ICON_CONVERTING_TO_LAND = "Unconvoying"
ICON_CONVERTING_TO_TRUCK = "Trucking"
ICON_CONVERTING_TO_SHIP = "Untrucking"
# Maps a unit's CONVERT order "to" field to the icon shown over the unit while converting
CONVERSION_ICONS = {
    "Convoy": ICON_CONVERTING_TO_CONVOY,
    "Land Unit": ICON_CONVERTING_TO_LAND,
    "Truck": ICON_CONVERTING_TO_TRUCK,
    "Ship": ICON_CONVERTING_TO_SHIP,
}
OVERLAY_STATUS_ICON_SCALE = 0.6
OVERLAY_STATUS_ICON_ALPHA = 180  # 0 to 255 transparency scale
BUILDING_ICON_SCALE = 1.0
# The square of a resource that has no picture
RESOURCE_FALLBACK_COLORS = {
    "Iron": (180, 180, 180), "Coal": (50, 50, 50), "Oil": (30, 30, 30), "Wheat": (220, 200, 60), "Fish": (90, 150, 210),
}


def status_icon(map_screen, name):
    """A faded, tilted overlay badge -- training, disbanding, converting, building.

    Four call sites wrote this out identically, each ending in set_alpha on what
    get_symbol handed back. That surface is now shared between every caller
    asking for the same picture at the same size, so the fade has to be part of
    the request rather than something done to the result: "Hammer" at 1.5x is
    both this badge and the main menu's mods button, and whichever drew last
    would have decided how solid the other one looked.
    """
    icon = symbol_loader.get_symbol(name, map_screen.camera.zoom * OVERLAY_STATUS_ICON_SCALE,
                                    alpha=OVERLAY_STATUS_ICON_ALPHA)
    if not icon:
        return None
    return map_utils.apply_tilt(icon, map_screen.camera.tilt_factor, APPLY_TILT_TO_STATUS_ICONS)


def draw_map_highlight(surface, map_screen, pid, color, base_radius=10, inset=0, is_justifying=False):
    """Draws a highlighted ellipse over a province for diplomatic or contextual screens."""
    prov = map_screen.world.id_to_province.get(pid)
    if not prov: return
    for offset in [0, -map_screen.world.map_w, map_screen.world.map_w]:
        sx, sy = queries.world_to_screen(prov["center"], map_screen, offset)
        if -100 < sx < c.SCREEN_WIDTH + 100:
            radius_x = max(2, int(base_radius * map_screen.camera.zoom))
            
            if is_justifying:
                radius_x = max(1, int(radius_x * 0.6))
            if inset > 0:
                radius_x = max(1, radius_x - (inset * max(1, int(1.5 * map_screen.camera.zoom))))
                
            radius_y = int(radius_x * map_screen.camera.tilt_factor) if c.APPLY_TILT_TO_OVERLAYS else radius_x
            
            ellipse_surf = pygame.Surface((radius_x*2, radius_y*2), pygame.SRCALPHA)
            pygame.draw.ellipse(ellipse_surf, (*color, 150), ellipse_surf.get_rect())
            surface.blit(ellipse_surf, (int(sx) - radius_x, int(sy) - radius_y))
            pygame.draw.ellipse(surface, color, pygame.Rect(int(sx) - radius_x, int(sy) - radius_y, radius_x*2, radius_y*2), max(2, int(2*map_screen.camera.zoom)))


def _draw_status_icon(map_screen, surface, name, position):
    icon = status_icon(map_screen, name)
    if icon:
        surface.blit(icon, icon.get_rect(center=position))


def _fallback_icon(map_screen, color, size):
    """A plain square that stands in for a picture that is missing."""
    zoom = map_screen.camera.zoom
    tilt = map_screen.camera.tilt_factor if c.APPLY_TILT_TO_OVERLAYS else 1.0
    icon = pygame.Surface((int(size * zoom), int(size * zoom * tilt)))
    icon.fill(color)
    pygame.draw.rect(icon, c.COLOR_WHITE, icon.get_rect(), 1)
    return icon


def _tilted_symbol(map_screen, name, scale, **options):
    symbol = symbol_loader.get_symbol(name, map_screen.camera.zoom * scale, **options)
    return symbol and map_utils.apply_tilt(symbol, map_screen.camera.tilt_factor, c.APPLY_TILT_TO_OVERLAYS)


def _conversion_icon(units):
    """The icon of the first unit that changes between a land unit, a truck, a ship, and a convoy."""
    order = next((unit["order"] for unit in units if unit.get("order", {}).get("type") == "CONVERT"), None)
    icon = CONVERSION_ICONS.get(order.get("to")) if order else None
    if icon in (ICON_CONVERTING_TO_TRUCK, ICON_CONVERTING_TO_SHIP):
        return f"{icon} {max(1, min(c.MAX_CONVERSION_TURNS, order.get('turns_left', 1)))}"
    return icon


def _draw_units(map_screen, surface, province, sx, sy, is_partial, unit_index, hidden_unit_ids):
    """Draw the unit boxes and order icons of one province. Hidden units are in a compact marker or a battle bubble."""
    # Filtered once per province: a hidden submarine must not trip any
    # per-unit indicator (disband, conversion, the "?" blip) even in an
    # otherwise fully-visible province -- full province visibility and
    # per-submarine visibility are separate layers.
    units = [unit for unit in queries.filter_visible_units(
                unit_index.view_units_by_province.get(id(province), ()),
                map_screen.session.player_country, province, map_screen.world.nation_data)
             if id(unit) not in hidden_unit_ids]
    if units:
        draw_unit_icon(map_screen, surface, sx, sy, province, is_partial,
                       units=units, units_are_visible=True)
    if is_partial:
        return

    orders = {unit.get("order", {}).get("type") for unit in units}
    icons = [id(province) in unit_index.training_province_object_ids and ICON_TRAINING,
             "DISBAND" in orders and ICON_DISBANDING,
             "REPAIR" in orders and ICON_REPAIRING,
             "UPGRADE" in orders and ICON_UPGRADING,
             _conversion_icon(units)]
    for icon in filter(None, icons):
        _draw_status_icon(map_screen, surface, icon, (sx, sy))


def _draw_buildings(map_screen, surface, province, sx, sy, is_partial, unit_index):
    """Draw the economy view of one province."""
    if is_partial:
        # An unknown building marker shows that there is something, and nothing more.
        if province.get("buildings") or province.get("building_queue"):
            marker = _tilted_symbol(map_screen, "Unknown Building", BUILDING_ICON_SCALE)
            if marker:
                surface.blit(marker, (sx - marker.get_width() // 2, sy - marker.get_height() // 2))
        return

    library = queries.get_building_library(map_screen)
    buildings = list(province.get("buildings", []))
    queue = province.get("building_queue", [])
    if queue and queue[0].get("item_name") == "Basic Factory":
        # A factory shows its workshop stages while it is built.
        buildings.append(f"Workshop Lvl {queries.basic_factory_stage(queue[0], library) + 1}")

    # Forts form the bottom layer, with factories/workshops in the middle and
    # recruitment centers on top. The sprites share a visual baseline even
    # though fort sprites grow in height with their level.
    layer_order = {"fortification": 0, "industry": 1, "recruitment": 2}
    buildings.sort(key=lambda name: layer_order.get(library.get(name, {}).get("group"), 1))

    # Match the baseline to the exact factory sprite that the centered
    # buildings use, including zoom and optional tilt rounding.
    reference = _tilted_symbol(map_screen, "Factory Lvl 1", BUILDING_ICON_SCALE)
    bottom = sy + (reference.get_height() + 1) // 2 if reference else sy

    # The game's own buildings share one place. New buildings of mods stand beside it,
    # first on the right, then on the left, and then farther away.
    beside = [name for name in buildings if "line" in library.get(name, {})]
    beside_step = reference.get_width() if reference else int(20 * map_screen.camera.zoom)

    for name in buildings:
        x = sx
        if name in beside:
            place = beside.index(name)
            x += (place // 2 + 1) * beside_step * (-1 if place % 2 else 1)
        group = library.get(name, {}).get("group")
        busy_factory = group == "industry" and id(province) in unit_index.producing_unit_province_object_ids
        symbol = _tilted_symbol(map_screen, name, BUILDING_ICON_SCALE, grayscale=busy_factory)
        if not symbol:
            color = (150, 150, 150)
            if "Factory" in name and not busy_factory:
                color = (100, 100, 200)
            if "Fort" in name:
                color = (120, 120, 120)
            symbol = _fallback_icon(map_screen, color, 12)
        # Fort sprites use their bottom edge as the baseline of the other
        # sprites, which keeps the fort visually underneath them.
        y = bottom - symbol.get_height() if group == "fortification" else sy - symbol.get_height() // 2
        surface.blit(symbol, (x - symbol.get_width() // 2, y))

    if queries.is_constructing_building(province):
        _draw_status_icon(map_screen, surface, ICON_CONSTRUCTION, (sx, sy))


def _draw_resources(map_screen, surface, province, sx, sy):
    """Draw the resource icons of one province in a centered row."""
    resources = province.get("resources", {})
    if not isinstance(resources, dict):
        return
    icons = [_tilted_symbol(map_screen, name, 0.8)
             or _fallback_icon(map_screen, RESOURCE_FALLBACK_COLORS.get(name, (200, 200, 200)), 15)
             for name, amount in resources.items() if amount > 0]
    if not icons:
        return
    spacing = max(1, int(20 * map_screen.camera.zoom))
    x = sx - (sum(icon.get_width() for icon in icons) + spacing * (len(icons) - 1)) // 2
    for icon in icons:
        surface.blit(icon, icon.get_rect(center=(x + icon.get_width() // 2, sy)))
        x += icon.get_width() + spacing


def _province_visibility(map_screen, province):
    """"full", "partial", or None for a province that the fog of war hides fully."""
    visible, partial = map_screen.visible_provinces, map_screen.partial_visible_provinces
    if visible is None or province["id"] in visible:
        return "full"
    strength = map_screen.world.scenario_settings.get("fog_of_war_strength", c.DEFAULT_FOG_OF_WAR_STRENGTH)
    if partial is not None and province["id"] in partial or strength == "lite":
        return "partial"
    return None


def draw_overlay_content(map_screen, surface, draw_combat=True):
    """Orchestrates what icons/symbols to draw over the map."""
    mode = map_screen.secondary_mode
    if mode == "BLANK":
        return []

    combat_records = []
    combat_unit_ids = set()
    if mode == "UNITS":
        combat_records = combat_bubbles.combat_bubble_records(map_screen)
        combat_unit_ids = {unit_id for record in combat_records
                           for unit_id in record.get("hidden_unit_ids", set())}
    # The compact-marker helpers are shared with the economy/resource views
    # while a transition is settling, so keep one index for the whole overlay
    # pass even when the final map layer is not the unit layer.
    unit_index = unit_render_index.index_for(map_screen)
    army_groups = army_markers.compact_army_groups(map_screen, combat_unit_ids)
    area_groups = army_markers.compact_area_unit_groups(
        map_screen, combat_unit_ids, unit_index.army_unit_object_ids(map_screen))
    desired_groups = [*army_groups, *area_groups]
    army_markers.space_compact_groups(desired_groups)
    compact_groups, transition_units, compact_unit_object_ids = army_markers.army_group_presentation(
        map_screen, desired_groups, combat_unit_ids)
    # This is transient render state, consumed by map_renderer when it draws
    # movement arrows later in the same frame; it is never part of a save.
    map_screen.compact_army_unit_object_ids = compact_unit_object_ids
    hidden_unit_ids = combat_unit_ids | compact_unit_object_ids

    if mode == "UNITS":
        # Include training queues without deployed units. Cull inactive and
        # off-screen provinces before checking fog and drawing their icons.
        render_candidates = unit_index.culled_candidates(map_screen, surface)
    else:
        render_candidates = unit_index.culled_provinces(map_screen, surface)

    map_w = map_screen.world.map_w
    offsets = [0, -map_w, map_w] if map_screen.world.loop_map else [0]
    for province, culled_sx, culled_sy in render_candidates:
        visibility = _province_visibility(map_screen, province)
        if not visibility:
            continue
        is_partial = visibility == "partial"

        for offset in offsets:
            # For the common non-looping unit view, the vectorized cull already
            # calculated the screen centre.
            is_culled = culled_sx is not None and not offset
            if is_culled:
                sx, sy = culled_sx, culled_sy
            else:
                sx, sy = queries.world_to_screen(province["center"], map_screen, offset)
            sx, sy = int(sx), int(sy)

            # The margin is generous because these are centre points and a tall
            # stack of unit boxes or a big building sprite hangs well outside it.
            if not (_on_screen(surface, sx, sy)
                    or is_culled and id(province) in unit_index.launching_province_object_ids):
                continue
            if mode == "UNITS":
                _draw_units(map_screen, surface, province, sx, sy, is_partial, unit_index, hidden_unit_ids)
            elif mode == "ECONOMY":
                _draw_buildings(map_screen, surface, province, sx, sy, is_partial, unit_index)
            elif mode == "RESOURCES" and not is_partial:
                _draw_resources(map_screen, surface, province, sx, sy)

    if mode == "UNITS":
        draw_army_group_transition_units(map_screen, surface, transition_units)
        army_markers.draw_compact_army_groups(map_screen, surface, compact_groups)
        # Map rendering passes draw_combat=False and paints these after movement
        # and bombardment arrows. Direct callers retain the old self-contained
        # behavior by leaving draw_combat at its default.
        if draw_combat:
            combat_bubbles.draw_combat_bubbles(map_screen, surface, combat_records)
    return combat_records


def _on_screen(surface, sx, sy):
    margin = unit_render_index.CULL_MARGIN
    return -margin < sx < surface.get_width() + margin and -margin < sy < surface.get_height() + margin


def draw_army_group_transition_units(map_screen, surface, transition_units):
    """Draw units travelling between their tiles and army marker, in one stack for each tile."""
    offsets = ([0, -map_screen.world.map_w, map_screen.world.map_w]
               if map_screen.world.loop_map else [0])
    stacks = {}
    for record in transition_units:
        stacks.setdefault((id(record["province"]), record["position"]), []).append(record)
    for (_province_id, position), records in stacks.items():
        for offset in offsets:
            sx, sy = queries.world_to_screen(position, map_screen, offset)
            if _on_screen(surface, sx, sy):
                draw_unit_icon(map_screen, surface, int(sx), int(sy),
                               records[0]["province"], units=[record["unit"] for record in records],
                               units_are_visible=True)


def _arranged_box_stacks(map_screen, unit_index, province, units, compact):
    """Return the boxes of these units from top to bottom, and whether any box has a mission badge.

    Each box is (owner, army, units, best unit, aircraft aboard). The unit index
    keeps the last arrangement of each province, because a moving map draws the
    same boxes at new positions. World changes replace the index.
    """
    session = map_screen.session
    is_selected = map_screen.is_unit_selected
    state = (tuple(id(unit) for unit in units), tuple(is_selected(unit) for unit in units),
             compact, session.tactical_mode, session.selection_mode, id(session.player_unit))
    kept_state, arrangement = unit_index.box_stacks.get(id(province), (None, None))
    if kept_state == state:
        return arrangement

    # Keep each owner's colors and split the divisions the player commands by army.
    nation_data = map_screen.world.nation_data
    player = session.player_country
    units_by_owner_and_command = {}
    for unit in units:
        owner = unit.get("owner", "Unclaimed")
        local_command = queries.unit_command_country(unit, nation_data) == player
        units_by_owner_and_command.setdefault((owner, local_command), []).append(unit)

    unit_stacks = []
    for (owner, local_command), owner_units in units_by_owner_and_command.items():
        if local_command:
            unit_stacks.extend((owner, army, army_units)
                               for army, army_units in
                               queries.group_units_by_army(owner_units, nation_data))
        else:
            unit_stacks.append((owner, None, owner_units))

    # Selection is part of the map presentation, not merely a border color.
    # Split every stack into its selected and unselected members so a mixed
    # stack remains readable and the two groups can be clicked independently.
    split_stacks = []
    for owner, army, stack_units in unit_stacks:
        # During tactical play only the player's one division is drawn apart;
        # every other division stays in its normal stack. Before play starts
        # (selection_mode) the unit picker needs the normal stacks unchanged.
        if session.tactical_mode and not session.selection_mode:
            if any(unit is session.player_unit for unit in stack_units):
                split_stacks.append((owner, army, [session.player_unit]))
                stack_units = [unit for unit in stack_units
                               if unit is not session.player_unit]
                if not stack_units:
                    continue
        for _key, records in army_markers.split_display_records(((unit, province) for unit in stack_units),
                                                                unit_index, include_missions=not compact):
            selected_units = [unit for unit, _province in records if is_selected(unit)]
            unselected_units = [unit for unit, _province in records if not is_selected(unit)]
            if selected_units:
                split_stacks.append((owner, army, selected_units))
            if unselected_units:
                split_stacks.append((owner, army, unselected_units))
    unit_stacks = split_stacks

    # Sort selected stacks above their unselected neighbours, while keeping a
    # tactical player's one controllable division above everything else.
    is_tactical = session.tactical_mode
    player_unit = session.player_unit

    def get_stack_sort_weight(stack):
        _owner, _army, owner_units = stack
        if is_tactical and any(u is player_unit for u in owner_units):
            return (2, 0)
        return (1 if any(is_selected(unit) for unit in owner_units) else 0,
                sum(u.get("health", 0) for u in owner_units))

    sorted_stacks = sorted(unit_stacks, key=get_stack_sort_weight, reverse=True)

    boxes = []
    for owner, army, members in sorted_stacks:
        if is_tactical and any(unit is player_unit for unit in members):
            best_unit = player_unit
        else:
            best_unit = queries.get_best_unit_by_defense_then_attack_then_speed(members)
        carried = [] if compact else [plane for unit in members for plane in unit.get("carrier_aircraft", ())]
        boxes.append((owner, army, members, best_unit, carried))
    has_badge = not compact and any(unit_boxes.mission_icon(unit_index.stack_keys[id(members[0])])
                                    for _owner, _army, members in sorted_stacks)
    arrangement = boxes, has_badge
    unit_index.box_stacks[id(province)] = state, arrangement
    return arrangement


def draw_unit_icon(map_screen, surface, sx, sy, province, is_partial=False,
                   units=None, units_are_visible=False):
    # Target-area pickers make force boxes translucent so their tiles remain
    # selectable underneath. The flag is transient and absent during ordinary
    # map rendering.
    alpha = getattr(map_screen, "_target_area_unit_box_alpha", 255)
    # Unknown stacks have no knowable domain. Keep their question marks in
    # All view only so toggling filters cannot reveal a fogged force's type.
    if (is_partial and map_screen.unit_view_filter != "ALL"):
        return
    # Filtered up front: a lone hidden submarine must not even trip the "?"
    # partial-fog blip, or its position leaks through despite being otherwise
    # invisible to anyone who isn't allied or already fighting it.
    if units is None:
        units = province.get("units", [])
    # Callers supplying explicit units (including animation frames) share the
    # same cached membership; classification never runs for every frame.
    if map_screen.unit_view_filter != "ALL":
        allowed = unit_render_index.index_for(map_screen).view_unit_object_ids
        units = [unit for unit in units if id(unit) in allowed]
    if not units_are_visible:
        units = queries.filter_visible_units(
            units, map_screen.session.player_country, province, map_screen.world.nation_data)
    if not units:
        return

    # At army-group zoom a partially visible tile has no safely identifiable
    # formation to summarize.  Leaving its ``?`` box on the map would add
    # unit-level clutter after every known force has been compacted, so hide it
    # until the player returns to the detailed unit view.
    if is_partial and army_markers.uses_compact_army_icons(map_screen):
        return

    scaled_w, scaled_h, display_scale = unit_boxes.unit_box_size(map_screen)
    compact = army_markers.uses_compact_army_icons(map_screen)

    if is_partial:
        final_surf = unit_boxes.unknown_box((scaled_w, scaled_h))
        if alpha < 255:
            final_surf = final_surf.copy()
            final_surf.set_alpha(alpha)
        surface.blit(final_surf, final_surf.get_rect(center=(sx, int(sy))))
        return

    unit_index = unit_render_index.index_for(map_screen)
    boxes, has_badge = _arranged_box_stacks(map_screen, unit_index, province, units, compact)
    gap = max(2, int(4 * display_scale)) # Spacing between stacked boxes
    row_height = max(scaled_h, unit_boxes.army_emblem_size(scaled_h)) if has_badge else scaled_h

    # Calculate the vertical offset to perfectly center the entire stack over the province
    row_heights = [max(row_height, unit_boxes.aircraft_column_height(planes, (scaled_w, scaled_h))) for *_box, planes in boxes]
    total_stack_height = sum(row_heights) + gap * (len(row_heights) - 1)

    # Start drawing from the top of the stack and move down.
    row_top = sy - (total_stack_height // 2)

    for (owner, army, owner_units, best_unit, carried), height in zip(boxes, row_heights):
        current_sy = row_top + height // 2
        # Move the offset down for the next owner's box in the stack.
        row_top += height + gap
        
        if not best_unit:
            continue

        unit_count = len(owner_units)
        owner_color = map_screen.country_colors.get(owner, country_io.DEFAULT_COUNTRY_COLOR)

        # --- TACTICAL MODE INVERSION ---
        is_player_tactical = map_screen.session.tactical_mode and map_screen.session.player_unit is best_unit

        final_surf = unit_boxes.unit_box(unit_boxes.unit_symbol_name(best_unit), owner_color, unit_count,
                                         is_player_tactical, (scaled_w, scaled_h), owner=owner)
        rect = final_surf.get_rect(center=(sx, int(current_sy)))
        if alpha < 255:
            icon_surface = pygame.Surface(final_surf.get_size(), pygame.SRCALPHA)
            local_rect = final_surf.get_rect()
            icon_surface.blit(final_surf, local_rect)
            indicator_left = unit_boxes.draw_army_unit_bands(
                icon_surface, owner_units, owner, map_screen.session.player_country,
                map_screen.world.nation_data, local_rect, scaled_w, army=army)
            unit_boxes.draw_army_emblem(icon_surface, army, local_rect, indicator_left, scaled_h)
            icon_surface.set_alpha(alpha)
            surface.blit(icon_surface, rect)
        else:
            surface.blit(final_surf, rect)
            indicator_left = unit_boxes.draw_army_unit_bands(
                surface, owner_units, owner, map_screen.session.player_country,
                map_screen.world.nation_data, rect, scaled_w, army=army)
            unit_boxes.draw_army_emblem(surface, army, rect, indicator_left, scaled_h)

        if not compact:
            unit_boxes.draw_stack_badge(surface, rect, unit_boxes.mission_icon(unit_index.stack_keys[id(best_unit)]), alpha)
            unit_boxes.draw_aircraft_aboard(map_screen, surface, rect, carried, province, owner_color, owner, display_scale, alpha)

        # Only visible, rendered owner stacks publish a hitbox.  The event
        # layer additionally checks authority before selecting, but never
        # publishing a hidden stack here prevents fog-of-war leakage.
        if alpha == 255:
            unit_boxes.publish_unit_stack_hitbox(map_screen, surface, rect, province,
                                                 owner_units, display_scale)
