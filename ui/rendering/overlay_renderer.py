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


def draw_overlay_content(map_screen, surface, draw_combat=True):
    """Orchestrates what icons/symbols to draw over the map."""
    if map_screen.secondary_mode == "BLANK":
        return []

    # --- Render Combat Prediction Bubbles ---
    combat_records = []
    combat_unit_ids = set()
    if map_screen.secondary_mode == "UNITS":
        combat_records = combat_bubbles.combat_bubble_records(map_screen)
        combat_unit_ids = {unit_id for record in combat_records
                           for unit_id in record.get("hidden_unit_ids", set())}
    # ---------------------------------------------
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
    strategic_unit_alphas = army_markers.strategic_unit_fade_alphas(map_screen)
    # This is transient render state, consumed by map_renderer when it draws
    # movement arrows later in the same frame; it is never part of a save.
    map_screen.compact_army_unit_object_ids = compact_unit_object_ids

    if map_screen.secondary_mode == "UNITS":
        # Include training queues without deployed units. Cull inactive and
        # off-screen provinces before checking fog and drawing their icons.
        render_candidates = unit_index.culled_candidates(map_screen, surface)
    else:
        render_candidates = unit_index.culled_provinces(map_screen, surface)

    for province, culled_sx, culled_sy in render_candidates:
        
        # --- FOG OF WAR VISIBILITY CHECK ---
        is_partial = False
        if map_screen.visible_provinces is not None and province["id"] not in map_screen.visible_provinces:
            if map_screen.partial_visible_provinces is not None and province["id"] in map_screen.partial_visible_provinces:
                is_partial = True
            elif map_screen.world.scenario_settings.get("fog_of_war_strength", c.DEFAULT_FOG_OF_WAR_STRENGTH) == "lite":
                is_partial = True
            else:
                continue # Completely hidden
            
        cx, cy = province["center"]

        # Wrapping logic for screen coordinates.  For the common non-looping
        # unit view, the vectorized cull already calculated the screen centre.
        offsets = [0, -map_screen.world.map_w, map_screen.world.map_w] if map_screen.world.loop_map else [0]
        
        for offset in offsets:
            if culled_sx is not None and not offset:
                sx, sy = culled_sx, culled_sy
            else:
                sx, sy = queries.world_to_screen((cx, cy), map_screen, offset)
            sx, sy = int(sx), int(sy)

            # Culling. The height half of this was missing, so a zoomed-in map
            # composed and blitted the icons for every tile above and below the
            # viewport -- most of the map, at the zoom people actually fight at.
            # The margin is generous because these are centre points and a tall
            # stack of unit boxes or a big building sprite hangs well outside it.
            if (-unit_render_index.CULL_MARGIN < sx < surface.get_width() + unit_render_index.CULL_MARGIN
                    and -unit_render_index.CULL_MARGIN < sy < surface.get_height() + unit_render_index.CULL_MARGIN
                    or culled_sx is not None and not offset and id(province) in unit_index.launching_province_object_ids):

                # --- UNIT VIEW ---
                if map_screen.secondary_mode == "UNITS":
                    # .get, like every other read of this key below it. A
                    # province dict is not guaranteed to carry one -- the editor
                    # and the map tools both build provinces without it.
                    #
                    # Filtered once per province: a hidden submarine must not
                    # trip any per-unit indicator (disband, conversion, the "?"
                    # blip) even in an otherwise fully-visible province -- full
                    # province visibility and per-submarine visibility are
                    # separate layers.
                    visible_units = [unit for unit in queries.filter_visible_units(
                        unit_index.view_units_by_province.get(id(province), ()), map_screen.session.player_country,
                        province, map_screen.world.nation_data)
                        if id(unit) not in combat_unit_ids]
                    display_units = [unit for unit in visible_units
                                     if id(unit) not in compact_unit_object_ids]
                    units_by_alpha = {}
                    target_area_picker_alpha = getattr(
                        map_screen, "_target_area_unit_box_alpha", 255)
                    for unit in display_units:
                        alpha = min(strategic_unit_alphas.get(id(unit), 255),
                                    target_area_picker_alpha)
                        if alpha > 0:
                            units_by_alpha.setdefault(alpha, []).append(unit)
                    for alpha, alpha_units in units_by_alpha.items():
                        draw_unit_icon(map_screen, surface, sx, sy, province,
                                       is_partial, units=alpha_units,
                                       units_are_visible=True, alpha=alpha)
                    status_units = [unit for unit in display_units
                                    if strategic_unit_alphas.get(id(unit), 255) == 255]

                    if not is_partial and id(province) in unit_index.training_province_object_ids:
                        training_sym = status_icon(map_screen, ICON_TRAINING)
                        if training_sym:
                            rect = training_sym.get_rect(center=(sx, sy))
                            surface.blit(training_sym, rect)

                    # --- Disband Indicator ---
                    if not is_partial and any(u.get("order", {}).get("type") == "DISBAND" for u in status_units):
                        disband_sym = status_icon(map_screen, ICON_DISBANDING)
                        if disband_sym:
                            rect = disband_sym.get_rect(center=(sx, sy))
                            surface.blit(disband_sym, rect)

                    # --- Repair Indicator ---
                    if not is_partial and any(u.get("order", {}).get("type") == "REPAIR" for u in status_units):
                        repair_sym = status_icon(map_screen, ICON_REPAIRING)
                        if repair_sym:
                            rect = repair_sym.get_rect(center=(sx, sy))
                            surface.blit(repair_sym, rect)

                    # --- Upgrade Indicator ---
                    if not is_partial and any(u.get("order", {}).get("type") == "UPGRADE" for u in status_units):
                        upgrade_sym = status_icon(map_screen, ICON_UPGRADING)
                        if upgrade_sym:
                            rect = upgrade_sym.get_rect(center=(sx, sy))
                            surface.blit(upgrade_sym, rect)

                    # --- Conversion Indicator (Convoy/Truck transformations) ---
                    if not is_partial:
                        convert_order = next((u.get("order", {}) for u in status_units
                                               if u.get("order", {}).get("type") == "CONVERT"), None)
                        convert_icon = None
                        if convert_order:
                            base_icon = CONVERSION_ICONS.get(convert_order.get("to"))
                            if base_icon in (ICON_CONVERTING_TO_TRUCK, ICON_CONVERTING_TO_SHIP):
                                turns_left = max(1, min(c.MAX_CONVERSION_TURNS, convert_order.get("turns_left", 1)))
                                convert_icon = f"{base_icon} {turns_left}"
                            else:
                                convert_icon = base_icon
                        if convert_icon:
                            convert_sym = status_icon(map_screen, convert_icon)
                            if convert_sym:
                                rect = convert_sym.get_rect(center=(sx, sy))
                                surface.blit(convert_sym, rect)

                # --- ECONOMY VIEW ---
                elif map_screen.secondary_mode == "ECONOMY":
                    if is_partial:
                        # Show an unknown building marker if any infrastructure exists
                        if province.get("buildings") or province.get("building_queue"):
                            sym = symbol_loader.get_symbol("Unknown Building", map_screen.camera.zoom * BUILDING_ICON_SCALE)
                            if sym:
                                sym = map_utils.apply_tilt(sym, map_screen.camera.tilt_factor, c.APPLY_TILT_TO_OVERLAYS)
                                draw_x = sx - (sym.get_width() // 2)
                                draw_y = sy - (sym.get_height() // 2)
                                surface.blit(sym, (draw_x, draw_y))
                        continue # Hide specific economy details in partial vision
                    
                    # Draw Buildings
                    buildings = province.get("buildings", []).copy()
                    
                    # --- NEW: Inject transitional workshop building ---
                    b_queue = province.get("building_queue", [])
                    if b_queue and b_queue[0].get("item_name") == "Basic Factory":
                        stage = queries.basic_factory_stage(b_queue[0], queries.get_building_library(map_screen))
                        buildings.append(f"Workshop Lvl {stage + 1}")

                    # Forts form the bottom layer, with factories/workshops in
                    # the middle and recruitment centers on top.  The sprites
                    # share a visual baseline even though fort sprites grow in
                    # height with their level.
                    b_lib = queries.get_building_library(map_screen)
                    layer_order = {"fortification": 0, "industry": 1, "recruitment": 2}
                    buildings = sorted(
                        buildings,
                        key=lambda b: layer_order.get(b_lib.get(b, {}).get("group"), 1),
                    )

                    # Match the baseline to the exact factory sprite that the
                    # existing centered-building path uses, including zoom and
                    # optional tilt rounding.
                    building_zoom = map_screen.camera.zoom * BUILDING_ICON_SCALE
                    reference_symbol = symbol_loader.get_symbol("Factory Lvl 1", building_zoom)
                    if reference_symbol:
                        reference_symbol = map_utils.apply_tilt(
                            reference_symbol, map_screen.camera.tilt_factor,
                            c.APPLY_TILT_TO_OVERLAYS)
                        building_bottom = sy + (reference_symbol.get_height() + 1) // 2
                    else:
                        building_bottom = sy
                    
                    # The game's own buildings share one place. New buildings of mods stand beside it,
                    # first on the right, then on the left, and then farther away.
                    beside = [name for name in buildings if "line" in b_lib.get(name, {})]
                    beside_step = reference_symbol.get_width() if reference_symbol else int(20 * map_screen.camera.zoom)

                    for b_name in buildings:

                        offset_x = 0
                        if b_name in beside:
                            place = beside.index(b_name)
                            offset_x = (place // 2 + 1) * beside_step * (-1 if place % 2 else 1)
                        offset_y = 0
                        
                        sym_name = b_name
                        busy_factory = (
                            b_lib.get(b_name, {}).get("group") == "industry"
                            and id(province) in unit_index.producing_unit_province_object_ids)
                        symbol = symbol_loader.get_symbol(sym_name, building_zoom, grayscale=busy_factory)
                        
                        if symbol:
                            symbol = map_utils.apply_tilt(symbol, map_screen.camera.tilt_factor, c.APPLY_TILT_TO_OVERLAYS)
                            # All building sprites share the tile's horizontal
                            # centre. Fort sprites use their bottom edge as the
                            # same baseline as those 19px-high sprites, keeping
                            # the fort visually underneath them.
                            is_fort = b_lib.get(b_name, {}).get("group") == "fortification"
                            draw_x = sx + offset_x - (symbol.get_width() // 2)
                            if is_fort:
                                draw_y = building_bottom + offset_y - symbol.get_height()
                            else:
                                draw_y = sy + offset_y - (symbol.get_height() // 2)
                            surface.blit(symbol, (draw_x, draw_y))
                        else:
                            # Fallback colored squares for different types
                            color = (150, 150, 150) # Grey for any other building
                            if "Factory" in b_name and not busy_factory:
                                color = (100, 100, 200) # Blue-ish for an idle factory
                            if "Fort" in b_name: color = (120, 120, 120) # Grey for fort
                            
                            w_scaled = int(12 * map_screen.camera.zoom)
                            h_scaled = int(12 * map_screen.camera.zoom * (map_screen.camera.tilt_factor if c.APPLY_TILT_TO_OVERLAYS else 1.0))
                            
                            # Center the rect using the same logic
                            is_fort = b_lib.get(b_name, {}).get("group") == "fortification"
                            fallback_y = (building_bottom + offset_y - h_scaled
                                          if is_fort
                                          else sy + offset_y - (h_scaled // 2))
                            rect = pygame.Rect(
                                sx + offset_x - (w_scaled // 2),
                                fallback_y,
                                w_scaled, 
                                h_scaled
                            )
                            pygame.draw.rect(surface, color, rect)
                            pygame.draw.rect(surface, c.COLOR_WHITE, rect, 1) # Border
                    
                    # Draw Construction Hammer
                    if queries.is_constructing_building(province):
                        hammer_sym = status_icon(map_screen, ICON_CONSTRUCTION)
                        if hammer_sym:
                            rect = hammer_sym.get_rect(center=(sx, sy))
                            surface.blit(hammer_sym, rect)
                
                # --- RESOURCES VIEW ---
                elif map_screen.secondary_mode == "RESOURCES":
                    if is_partial: continue # Hide resources in partial vision
                    
                    resources = province.get("resources", {})
                    if isinstance(resources, dict) and resources:
                        resource_items = [(res_type, amount) for res_type, amount in resources.items() if amount > 0]
                        if resource_items:
                            icon_spacing = max(1, int(20 * map_screen.camera.zoom))
                            icons = []
                            for res_type, amount in resource_items:
                                sym = symbol_loader.get_symbol(res_type, map_screen.camera.zoom * 0.8)
                                if sym:
                                    sym = map_utils.apply_tilt(sym, map_screen.camera.tilt_factor, c.APPLY_TILT_TO_OVERLAYS)
                                    icons.append((sym, res_type))
                                else:
                                    c_col = (200, 200, 200)
                                    if res_type == "Iron": c_col = (180, 180, 180)
                                    if res_type == "Coal": c_col = (50, 50, 50)
                                    if res_type == "Oil": c_col = (30, 30, 30)
                                    if res_type == "Wheat": c_col = (220, 200, 60)
                                    if res_type == "Fish": c_col = (90, 150, 210)
                                    w_scaled = int(15 * map_screen.camera.zoom)
                                    h_scaled = int(15 * map_screen.camera.zoom * (map_screen.camera.tilt_factor if c.APPLY_TILT_TO_OVERLAYS else 1.0))
                                    icons.append((None, res_type, c_col, w_scaled, h_scaled))

                            total_width = 0
                            for icon in icons:
                                if icon[0] is not None:
                                    total_width += icon[0].get_width()
                                else:
                                    total_width += icon[3]
                            total_width += icon_spacing * (len(icons) - 1)

                            current_x = sx - (total_width // 2)
                            for icon in icons:
                                if icon[0] is not None:
                                    sym = icon[0]
                                    rect = sym.get_rect(center=(current_x + sym.get_width() // 2, sy))
                                    surface.blit(sym, rect)
                                    current_x += sym.get_width() + icon_spacing
                                else:
                                    c_col, w_scaled, h_scaled = icon[2], icon[3], icon[4]
                                    rect = pygame.Rect(current_x, sy - (h_scaled // 2), w_scaled, h_scaled)
                                    pygame.draw.rect(surface, c_col, rect)
                                    pygame.draw.rect(surface, c.COLOR_WHITE, rect, 1)
                                    current_x += w_scaled + icon_spacing

    if map_screen.secondary_mode == "UNITS":
        draw_army_group_transition_units(map_screen, surface, transition_units)
        army_markers.draw_compact_army_groups(map_screen, surface, compact_groups)

    # Map rendering passes draw_combat=False and paints these after movement
    # and bombardment arrows. Direct callers retain the old self-contained
    # behavior by leaving draw_combat at its default.
    if draw_combat and map_screen.secondary_mode == "UNITS":
        combat_bubbles.draw_combat_bubbles(map_screen, surface, combat_records)
    return combat_records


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
            if (-unit_render_index.CULL_MARGIN < sx < surface.get_width() + unit_render_index.CULL_MARGIN
                    and -unit_render_index.CULL_MARGIN < sy < surface.get_height() + unit_render_index.CULL_MARGIN):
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
                   units=None, units_are_visible=False, alpha=255):
    # Target-area pickers make force boxes translucent so their tiles remain
    # selectable underneath. The flag is transient and absent during ordinary
    # map rendering.
    alpha = min(alpha, getattr(map_screen, "_target_area_unit_box_alpha", 255))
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
        owner_color = map_screen.nation_colors.get(owner, country_io.DEFAULT_NATION_COLOR)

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
                                                 owner_units, owner, display_scale)
