"""The movement paths, bombardment arrows, and midpoint battles on the map."""

import pygame
import math
import data.constants as c
from data import queries
from map_logic import tactical_campaign
from ui.rendering import combat_bubbles, map_utils, symbol_loader, unit_render_index
from map_logic.system32 import combat_forecast, combat_rules


APPLY_TILT_TO_ARROWS = True # Whether the tilt compresses movement arrows
# Scale of the barrage sprite drawn between the gun and its target.
BOMBARDMENT_ARROW_SCALE = 1.0
ICON_MIDPOINT_BOUNCE = "Midpoint Bounce"
ICON_MIDPOINT_OVERRUN = "Midpoint Overrun"
# Scale of the marker shown halfway along a hostile head-on movement swap.
MIDPOINT_BOUNCE_SCALE = 1.0


def draw_bombardment_arrow(surface, map_screen, start_province, target_id,
                           bomb_range=1, alpha=255, force_visible=False):
    """Draws a barrage sprite pointing from a gun's tile at the tile it is shelling.

    Movement uses a Line/Circle/Triangle chain because a path has many hops;
    a barrage is a single throw, so one rotated sprite sat between the two tiles
    reads the direction on its own. The sprite depends on the gun's reach, so a
    long-range shot is distinguishable from a short one at a glance.
    """
    target_prov = map_screen.world.id_to_province.get(target_id)
    if not target_prov: return

    # --- FOG OF WAR VISIBILITY CHECK ---
    if not force_visible and map_screen.visible_provinces is not None:
        partial = map_screen.partial_visible_provinces or set()
        allowed = map_screen.visible_provinces.union(partial)
        if start_province["id"] not in allowed and target_id not in allowed:
            return

    cam = map_screen.camera
    icon_name = queries.get_bombardment_arrow_icon(bomb_range)
    arrow_img = symbol_loader.get_symbol(icon_name, cam.zoom * BOMBARDMENT_ARROW_SCALE)

    p1 = list(start_province["center"])
    p2 = list(target_prov["center"])

    # Account for map wrap to get the shortest continuous distance
    p2[0] = queries.get_wrapped_x(p1[0], p2[0], map_screen.world.map_w, map_screen.world.loop_map)

    offsets = [0, -map_screen.world.map_w, map_screen.world.map_w] if map_screen.world.loop_map else [0]

    for offset in offsets:
        start_pos = queries.world_to_screen(p1, map_screen, offset)
        end_pos = queries.world_to_screen(p2, map_screen, offset)

        mid = ((start_pos[0] + end_pos[0]) / 2, (start_pos[1] + end_pos[1]) / 2)

        # Culling
        if mid[0] < -50 or mid[0] > surface.get_width() + 50:
            continue

        dx = end_pos[0] - start_pos[0]
        dy = end_pos[1] - start_pos[1]
        angle = math.degrees(math.atan2(-dy, dx))

        if arrow_img:
            rotated = pygame.transform.rotate(arrow_img, angle)
            if alpha < 255:
                rotated = rotated.copy()
                rotated.set_alpha(alpha)
            rotated = map_utils.apply_tilt(rotated, cam.tilt_factor, APPLY_TILT_TO_ARROWS)
            surface.blit(rotated, rotated.get_rect(center=mid))
        else:
            # Fallback until the barrage sprite is present in assets/images
            pygame.draw.line(surface, (255, 200, 0), start_pos, end_pos,
                             max(2, int(3 * cam.zoom)))


def _midpoint_meetings(map_screen):
    """Return unpinned hostile crossings whose orders are knowable here.

    During the AI-move viewing phase all orders are deliberately rendered, so
    the marker must use the full board just like the movement arrows do. During
    ordinary play, only the local player's orders are known; limiting the
    resolver query prevents an enemy order from leaking through this preview.
    Spectators and the editor can inspect the whole board at any time.
    """
    player = map_screen.session.player_country
    full_board = (map_screen.session.viewing_ai_moves
                  or player in c.OBSERVERS
                  or map_screen.session.is_editor)
    visible_to = None if full_board else {player}
    records = [(unit, province) for province in map_screen.world.map_data.values()
               for unit in province.get("units", [])
               if visible_to is None or unit.get("owner") in visible_to]
    with queries.combat_supply(queries.presentation_supply(map_screen)):
        pinned = queries.find_movement_pins(map_screen, records)
    meetings = []
    for pair in combat_rules.find_meeting_pairs(
            map_screen.world.map_data, map_screen.world.nation_data, visible_to):
        prov_a, prov_b, side_a, side_b = combat_rules.meeting_sides(
            map_screen.world.id_to_province, pair, visible_to)
        side_a = [unit for unit in side_a if id(unit) not in pinned]
        side_b = [unit for unit in side_b if id(unit) not in pinned]
        if side_a and side_b:
            meetings.append((pair, prov_a, prov_b, side_a, side_b, pinned))
    return meetings


def midpoint_bounce_outcomes(map_screen):
    """Describe each predicted swap and whether it becomes an immediate overrun.

    A meeting engagement exchanges one volley before movement continues. If a
    side is completely destroyed by that first exchange, the stronger side
    does not actually bounce; it keeps moving into the other province. Slower
    fights still use the ordinary bounce marker because both sides survive the
    first exchange and are stopped there for the turn. Tactical crossings show
    the player's advance instead; the resulting tile battle is still undecided.
    """
    if not combat_bubbles.strategic_detail_markers_are_visible(map_screen):
        return []

    # Like the combat bubbles, these forecasts change only with the map state.
    cache_key = (map_screen._presentation_cache_revision, map_screen.session.player_country,
                 map_screen.session.viewing_ai_moves, map_screen.session.is_editor)
    cached = map_screen._midpoint_bounce_cache
    if cached is not None and cached[0] == cache_key:
        return cached[1]

    outcomes = []
    for pair, prov_a, prov_b, side_a, side_b, pinned in _midpoint_meetings(map_screen):
        tactical_side = tactical_campaign.tactical_meeting_side(
            map_screen, prov_a, prov_b, side_a, side_b, pinned_units=pinned)
        if tactical_side is not None:
            origin, target = ((prov_a, prov_b) if tactical_side == 0 else (prov_b, prov_a))
            outcomes.append({"pair": pair, "origin_id": origin["id"], "target_id": target["id"], "overrun": True})
            continue
        with queries.combat_supply(queries.presentation_supply(map_screen)):
            winner_side = combat_forecast.meeting_overrun_side(
                prov_a, prov_b, side_a, side_b, map_screen.world.nation_data)
        is_overrun = winner_side is not None

        if winner_side == 1:
            origin_id, target_id = prov_b["id"], prov_a["id"]
        else:
            origin_id, target_id = prov_a["id"], prov_b["id"]

        outcomes.append({
            "pair": pair,
            "origin_id": origin_id,
            "target_id": target_id,
            "overrun": is_overrun,
        })
    map_screen._midpoint_bounce_cache = (cache_key, outcomes)
    return outcomes


def draw_midpoint_bounces(map_screen, surface):
    """Draw a rotated bounce or overrun marker halfway between hostile swaps.

    The marker is placed from the same shortest wrapped edge used by movement
    paths, then rotated in the direction the relevant side is moving. This
    keeps the art aligned with the actual edge even when the map loops
    horizontally.
    """
    if not map_screen.session.viewing_ai_moves and not (
            map_screen.session.player_country in c.OBSERVERS
            or map_screen.session.is_editor):
        return

    outcomes = midpoint_bounce_outcomes(map_screen)
    if not outcomes:
        return

    cam = map_screen.camera

    allowed = None
    visible_provinces = map_screen.visible_provinces
    if visible_provinces is not None:
        partial = map_screen.partial_visible_provinces or set()
        allowed = visible_provinces.union(partial)

    offsets = [0, -map_screen.world.map_w, map_screen.world.map_w] if map_screen.world.loop_map else [0]
    for outcome in outcomes:
        start_province = map_screen.world.id_to_province.get(outcome["origin_id"])
        end_province = map_screen.world.id_to_province.get(outcome["target_id"])
        if not start_province or not end_province:
            continue

        icon_name = (ICON_MIDPOINT_OVERRUN
                     if outcome["overrun"] else ICON_MIDPOINT_BOUNCE)
        bounce_img = symbol_loader.get_symbol(
            icon_name, cam.zoom * MIDPOINT_BOUNCE_SCALE)
        if bounce_img is None:
            continue

        # Match movement-path fog behavior: a visible endpoint is enough to
        # show the edge, while two hidden endpoints reveal nothing.
        if allowed is not None and not (
                start_province["id"] in allowed or end_province["id"] in allowed):
            continue

        p1 = list(start_province["center"])
        p2 = list(end_province["center"])
        p2[0] = queries.get_wrapped_x(
            p1[0], p2[0], map_screen.world.map_w, map_screen.world.loop_map)

        for offset in offsets:
            start_pos = queries.world_to_screen(p1, map_screen, offset)
            end_pos = queries.world_to_screen(p2, map_screen, offset)
            mid = ((start_pos[0] + end_pos[0]) / 2,
                   (start_pos[1] + end_pos[1]) / 2)

            if (mid[0] < -unit_render_index.CULL_MARGIN or mid[0] > surface.get_width() + unit_render_index.CULL_MARGIN
                    or mid[1] < -unit_render_index.CULL_MARGIN or mid[1] > surface.get_height() + unit_render_index.CULL_MARGIN):
                continue

            dx = end_pos[0] - start_pos[0]
            dy = end_pos[1] - start_pos[1]
            if dx == 0 and dy == 0:
                continue
            angle = math.degrees(math.atan2(-dy, dx))
            rotated = pygame.transform.rotate(bounce_img, angle)
            rotated = map_utils.apply_tilt(
                rotated, cam.tilt_factor, APPLY_TILT_TO_ARROWS)
            surface.blit(rotated, rotated.get_rect(center=mid))


def draw_movement_path(surface, map_screen, start_province, path_ids, color=(255, 255, 0), alpha=255, force_visible=False):
    """Draws a multi-segment path with lines underneath circles and a triangle at the end."""
    if not path_ids: return

    cam = map_screen.camera

    # Build an ordered list of all nodes in the path
    nodes = [start_province]
    for step_id in path_ids:
        target_node = map_screen.world.id_to_province.get(step_id)
        if target_node:
            nodes.append(target_node)

    if len(nodes) < 2: return
    
    # --- FOG OF WAR VISIBILITY CHECK ---
    def is_segment_visible(n1, n2):
        if force_visible or map_screen.visible_provinces is None:
            return True
        partial = map_screen.partial_visible_provinces or set()
        allowed = map_screen.visible_provinces.union(partial)
        # If EITHER the start or end of this specific segment is visible, draw the segment!
        return n1["id"] in allowed or n2["id"] in allowed

    # Grab the UI symbols (Base scale is tweaked for zoom)
    line_base = symbol_loader.get_symbol("Line", cam.zoom * 1, color)
    circle_img = symbol_loader.get_symbol("Circle", cam.zoom * 1, color)
    triangle_img = symbol_loader.get_symbol("Triangle", cam.zoom * 1, color)

    offsets = [0, -map_screen.world.map_w, map_screen.world.map_w] if map_screen.world.loop_map else [0]

    # PASS 1: Draw all lines FIRST so they render underneath the shapes
    for i in range(len(nodes) - 1):
        n1 = nodes[i]
        n2 = nodes[i+1]
        
        # --- Apply the fog mask ---
        if not is_segment_visible(n1, n2):
            continue
            
        p1 = list(n1["center"])
        p2 = list(n2["center"])

        # Account for map wrap to get the shortest continuous distance
        p2[0] = queries.get_wrapped_x(p1[0], p2[0], map_screen.world.map_w, map_screen.world.loop_map)

        for offset in offsets:
            # 1. Get the actual tilted screen coordinates for final placement
            start_pos = queries.world_to_screen(p1, map_screen, offset)
            end_pos = queries.world_to_screen(p2, map_screen, offset)

            # Basic culling to avoid drawing off-screen lines
            min_x = min(start_pos[0], end_pos[0])
            max_x = max(start_pos[0], end_pos[0])
            if max_x < 0 or min_x > surface.get_width():
                continue

            # 2. Calculate un-tilted logic for the raw rotation and length
            usx1 = (p1[0] + offset - cam.pos.x) * cam.zoom
            usy1 = (p1[1] - cam.pos.y) * cam.zoom
            usx2 = (p2[0] + offset - cam.pos.x) * cam.zoom
            usy2 = (p2[1] - cam.pos.y) * cam.zoom

            udx = usx2 - usx1
            udy = usy2 - usy1
            udist = math.hypot(udx, udy)
            uangle = math.degrees(math.atan2(-udy, udx))

            if line_base and int(udist) > 0:
                thickness = max(2, int(4 * cam.zoom))
                
                # Scale base image to the UN-TILTED distance
                scaled_line = pygame.transform.scale(line_base, (int(udist), thickness))
                
                # Rotate by the UN-TILTED angle
                rotated_line = pygame.transform.rotate(scaled_line, uangle)
                
                if alpha < 255:
                    rotated_line.set_alpha(alpha)
                    
                # --- THE FIX: Apply the tilt compression to the final rotated block ---
                rotated_line = map_utils.apply_tilt(rotated_line, cam.tilt_factor, APPLY_TILT_TO_ARROWS)
                
                # Place it at the TILTED midpoint
                rect = rotated_line.get_rect(center=((start_pos[0] + end_pos[0])/2, (start_pos[1] + end_pos[1])/2))
                surface.blit(rotated_line, rect)
            else:
                pygame.draw.line(surface, color, start_pos, end_pos, max(1, int(3 * cam.zoom)))

    # PASS 2: Draw the node markers on top of the lines
    for i in range(1, len(nodes)):
        n1 = nodes[i-1]
        n2 = nodes[i]
        
        # --- Apply the fog mask ---
        if not is_segment_visible(n1, n2):
            continue

        p1 = list(n1["center"])
        p2 = list(n2["center"])

        is_last = (i == len(nodes) - 1)

        # Apply the exact same map wrap logic to the endpoints
        p2[0] = queries.get_wrapped_x(p1[0], p2[0], map_screen.world.map_w, map_screen.world.loop_map)

        for offset in offsets:
            start_pos = queries.world_to_screen(p1, map_screen, offset)
            end_pos = queries.world_to_screen(p2, map_screen, offset)

            # Culling Check
            if end_pos[0] < -50 or end_pos[0] > surface.get_width() + 50:
                continue

            dx = end_pos[0] - start_pos[0]
            dy = end_pos[1] - start_pos[1]
            angle = math.degrees(math.atan2(-dy, dx))

            if is_last:
                if triangle_img:
                    rotated_tri = pygame.transform.rotate(triangle_img, angle)
                    if alpha < 255: rotated_tri.set_alpha(alpha)
                    rotated_tri = map_utils.apply_tilt(rotated_tri, cam.tilt_factor, APPLY_TILT_TO_ARROWS)
                    rect = rotated_tri.get_rect(center=end_pos)
                    surface.blit(rotated_tri, rect)
                else:
                    head_size = 15 * cam.zoom
                    angle_rad = math.atan2(dy, dx)
                    left_wing = (end_pos[0] - head_size * math.cos(angle_rad - math.pi / 6),
                                 end_pos[1] - head_size * math.sin(angle_rad - math.pi / 6))
                    right_wing = (end_pos[0] - head_size * math.cos(angle_rad + math.pi / 6),
                                   end_pos[1] - head_size * math.sin(angle_rad + math.pi / 6))
                    pygame.draw.polygon(surface, color, [end_pos, left_wing, right_wing])
            else:
                if circle_img:
                    draw_circle = circle_img.copy() if alpha < 255 else circle_img
                    if alpha < 255: draw_circle.set_alpha(alpha)
                    draw_circle = map_utils.apply_tilt(draw_circle, cam.tilt_factor, APPLY_TILT_TO_ARROWS)
                    rect = draw_circle.get_rect(center=end_pos)
                    surface.blit(draw_circle, rect)
                else:
                    radius_x = max(3, int(4 * cam.zoom))
                    radius_y = int(radius_x * cam.tilt_factor) if APPLY_TILT_TO_ARROWS else radius_x
                    pygame.draw.ellipse(surface, color, pygame.Rect(int(end_pos[0]) - radius_x, int(end_pos[1]) - radius_y, radius_x*2, radius_y*2))


def draw_split_movement_path(surface, map_screen, start_prov, path, speed, base_color, force_visible=False):
    """Standardized helper to draw multi-segment movement paths with queued opacity."""
    if not path: return
    
    immediate_path = path[:speed]
    queued_path = path[speed:]
    
    if immediate_path:
        draw_movement_path(surface, map_screen, start_prov, immediate_path, color=base_color, force_visible=force_visible)
        
    if queued_path:
        bright_color = (min(255, base_color[0] + 150), min(255, base_color[1] + 150), min(255, base_color[2] + 150))
        q_start = map_screen.world.id_to_province.get(immediate_path[-1]) if immediate_path else start_prov
        draw_movement_path(surface, map_screen, q_start, queued_path, color=bright_color, alpha=120, force_visible=force_visible)
