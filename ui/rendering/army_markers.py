"""Compact army and area group markers, and their transitions between zoom levels."""

import pygame
import math
import data.constants as c
from data import queries
from ui.rendering import symbol_loader, unit_boxes, unit_render_index
from ui.rendering.font_manager import fonts
from data.io import country_io


# Zoom at which the compact icon reaches full size.
ARMY_GROUP_ICON_MAX_ZOOM = c.DEFAULT_COMPACT_UNIT_MARKER_ZOOM
ARMY_GROUP_TRANSITION_SECONDS = 0.1
# Compact markers must read as a formation rather than an ordinary division.
COMPACT_GROUP_MARKER_SCALE = 1.4
# Unit boxes have a readability floor. This applies an additional bounded zoom factor
# to formation circles so they still visibly shrink at the widest map view.
COMPACT_GROUP_MIN_ZOOM_SCALE = 0.5
# A group should replace several nearby division displays, not recreate one
# marker per province.  This fixed map-space radius keeps group membership and
# marker positions stable while the player changes strategic zoom.
AREA_UNIT_GROUP_WORLD_RADIUS = 90


def _compact_stack_key(stack_key):
    """Combine missions within each compact domain marker."""
    return stack_key[0], None


def split_display_records(records, unit_index, include_missions=True):
    """Partition cached records by domain, with missions in detailed views."""
    groups = {}
    for unit, province in records:
        key = unit_index.stack_keys[id(unit)]
        if not include_missions:
            key = _compact_stack_key(key)
        groups.setdefault(key, []).append((unit, province))
    return groups.items()


def space_compact_groups(groups):
    """Separate compact markers at the same center."""
    groups_by_center = {}
    for group in groups:
        groups_by_center.setdefault(tuple(group["center"]), []).append(group)
    for colliding_groups in groups_by_center.values():
        spacing = max(group["icon"].get_height() for group in colliding_groups) + 3
        for index, group in enumerate(colliding_groups):
            group["screen_offset"] = (0, round((index - (len(colliding_groups) - 1) / 2) * spacing))


def compact_unit_marker_zoom(map_screen):
    """Return the active strategic marker threshold, if enabled."""
    if c.COMPACT_UNIT_MARKERS and not map_screen.session.tactical_mode:
        return c.COMPACT_UNIT_MARKER_ZOOM
    return None


def uses_compact_army_icons(map_screen):
    """Whether the current strategic zoom replaces army stacks with icons."""
    marker_zoom = compact_unit_marker_zoom(map_screen)
    return marker_zoom is not None and map_screen.camera.zoom <= marker_zoom


def strategic_unit_fade_alphas(map_screen):
    """Clear legacy strategic-fade state and leave unit opacity unchanged.

    Strategic zoom now represents every fully visible non-combat unit with an
    army or area marker, rather than fading unorganized and foreign units out.
    The marker presentation owns its own short compression animation, so this
    compatibility helper intentionally returns no per-unit opacity overrides.
    """
    states = map_screen.strategic_unit_fade_states
    if states is None:
        states = {}
        map_screen.strategic_unit_fade_states = states
    states.clear()
    return {}


def compact_army_group_icon(army, best_unit, owner_color, owner, size, count,
                            zoom=ARMY_GROUP_ICON_MAX_ZOOM):
    """Return a larger circular formation marker with its icon and count."""
    if isinstance(size, tuple):
        box_size = size
    else:
        box_size = (round(size * unit_boxes.UNIT_BOX_WIDTH / unit_boxes.UNIT_BOX_HEIGHT), size)
    zoom_fraction = min(1.0, max(0.0, zoom / ARMY_GROUP_ICON_MAX_ZOOM))
    zoom_scale = (COMPACT_GROUP_MIN_ZOOM_SCALE
                  + ((1.0 - COMPACT_GROUP_MIN_ZOOM_SCALE) * zoom_fraction))
    diameter = max(8, round(max(box_size) * COMPACT_GROUP_MARKER_SCALE * zoom_scale))
    army_signature = None
    if army is not None:
        # Custom emblems are JSON row lists; snapshot their contents for the
        # hashable cache key so edits also produce a fresh marker.
        army_signature = (
            army.get("id"), army.get("symbol"), tuple(army.get("custom_symbol") or ()),
            tuple(army.get("symbol_color") or ()), army.get("symbol_rotation"),
            army.get("symbol_flipped"))
    key = ("compact-group", army_signature, unit_boxes.unit_symbol_name(best_unit),
           tuple(owner_color), owner, count, diameter, c.UNIT_ART_STYLE)

    def build():
        marker = pygame.Surface((diameter, diameter), pygame.SRCALPHA)
        center = (diameter // 2, diameter // 2)
        radius = max(1, diameter // 2 - 1)
        pygame.draw.circle(marker, unit_boxes.UNIT_BOX_BG_COLOR, center, radius)
        pygame.draw.circle(marker, owner_color, center, radius,
                           max(1, round(diameter * 0.08)))

        has_authored_emblem = bool(army and (army.get("symbol")
                                               or army.get("custom_symbol")))
        formation_icon = unit_boxes.army_emblem_surface(army, max(8, round(diameter * 0.58)))
        if formation_icon is None and not has_authored_emblem:
            formation_icon = symbol_loader.get_symbol(
                unit_boxes.unit_symbol_name(best_unit), 2.5, color=owner_color, country=owner)
        if formation_icon:
            max_icon_size = max(1, round(diameter * 0.46))
            if (formation_icon.get_width() > max_icon_size
                    or formation_icon.get_height() > max_icon_size):
                scale = min(max_icon_size / formation_icon.get_width(),
                            max_icon_size / formation_icon.get_height())
                formation_icon = pygame.transform.smoothscale(
                    formation_icon,
                    (max(1, round(formation_icon.get_width() * scale)),
                     max(1, round(formation_icon.get_height() * scale))))
            marker.blit(formation_icon, formation_icon.get_rect(
                center=(round(diameter * 0.36), center[1])))

        font = fonts.get("button")
        count_text = font.render(str(count), True, unit_boxes.UNIT_BOX_TEXT_COLOR)
        count_shadow = font.render(str(count), True, c.COLOR_BLACK)
        max_count_size = max(1, round(diameter * 0.34))
        if (count_text.get_width() > max_count_size
                or count_text.get_height() > max_count_size):
            scale = min(max_count_size / count_text.get_width(),
                        max_count_size / count_text.get_height())
            count_text = pygame.transform.smoothscale(
                count_text, (max(1, round(count_text.get_width() * scale)),
                             max(1, round(count_text.get_height() * scale))))
            count_shadow = pygame.transform.smoothscale(
                count_shadow, count_text.get_size())
        count_center = (round(diameter * 0.68), center[1])
        marker.blit(count_shadow, count_shadow.get_rect(
            center=(count_center[0] + 1, count_center[1] + 1)))
        marker.blit(count_text, count_text.get_rect(center=count_center))
        return marker

    return unit_boxes.cache_box(key, build)


def _army_average_center(records, map_screen):
    """Return the average world position of an army's live unit records."""
    return queries.get_average_province_center(
        [province for _unit, province in records], map_screen.world.loop_map,
        map_screen.world.map_w)


def compact_army_groups(map_screen, combat_unit_ids):
    """Build separate domain markers for each local army.

    A marker requires every live member to be resolved, then represents only
    members matching the current view. Those divisions remain in their normal
    per-province view while any is in a combat bubble; selecting all matching
    members expands the marker immediately.
    """
    if not uses_compact_army_icons(map_screen):
        return []

    player_country = map_screen.session.player_country
    armies = queries.get_armies(player_country, map_screen.world.nation_data, map_screen.world.map_data)
    if not armies:
        return []
    unit_index = unit_render_index.index_for(map_screen)
    live_by_id = {
        unit.get("unit_id"): (unit, province)
        for unit, province in unit_index.records
        if queries.unit_command_country(unit, map_screen.world.nation_data) == player_country
        and isinstance(unit.get("unit_id"), str)
    }
    scaled_w, scaled_h, _display_scale = unit_boxes.unit_box_size(map_screen)
    box_size = (scaled_w, scaled_h)
    is_selected = map_screen.is_unit_selected
    groups = []
    for army in armies:
        member_ids = army.get("unit_ids", [])
        if not isinstance(member_ids, list) or not member_ids:
            continue
        records = [live_by_id[unit_id] for unit_id in member_ids
                   if unit_id in live_by_id]
        if len(records) != len(member_ids):
            continue
        records = [(unit, province) for unit, province in records
                   if id(unit) in unit_index.view_unit_object_ids]
        if not records:
            continue
        if any(id(unit) in combat_unit_ids for unit, _province in records):
            continue
        # A partial selection remains visible and controllable, but it must
        # not displace the marker. Its center and fallback art describe all
        # matching members; only unselected ones are hidden by the marker.
        for stack_key, domain_records in split_display_records(records, unit_index, include_missions=False):
            units = [unit for unit, _province in domain_records if not is_selected(unit)]
            if not units:
                continue
            best_unit = queries.get_best_unit_by_defense_then_attack_then_speed(
                [unit for unit, _province in domain_records])
            if not best_unit:
                continue
            owner_color = map_screen.nation_colors.get(player_country, country_io.DEFAULT_NATION_COLOR)
            icon = compact_army_group_icon(army, best_unit, owner_color, player_country,
                                           box_size, len(units), zoom=map_screen.camera.zoom)
            groups.append({"army": army, "units": units,
                           "presentation_id": (army["id"] if stack_key == ("LAND", None)
                                               else ("army", army["id"], stack_key)),
                           "province": domain_records[0][1],
                           "center": _army_average_center(domain_records, map_screen),
                           "icon": icon})
    space_compact_groups(groups)
    return groups


def _province_is_fully_visible(map_screen, province):
    """Whether strategic markers may reveal this province's unit details."""
    visible_provinces = map_screen.visible_provinces
    return (visible_provinces is None
            or province.get("id") in visible_provinces)


def _area_group_distance(first, second, map_screen):
    """Return map distance while taking a looping map's seam into account."""
    delta_x = second[0] - first[0]
    if map_screen.world.loop_map:
        if delta_x > map_screen.world.map_w / 2:
            delta_x -= map_screen.world.map_w
        elif delta_x < -map_screen.world.map_w / 2:
            delta_x += map_screen.world.map_w
    return math.hypot(delta_x, second[1] - first[1])


def _nearby_area_clusters(records, map_screen):
    """Partition one country's unit records into compact nearby map areas."""
    if not records:
        return []
    radius = AREA_UNIT_GROUP_WORLD_RADIUS
    clusters = []
    # Stable spatial ordering keeps markers from changing merely because units
    # happen to be stored in a different province-dictionary order.
    ordered_records = sorted(
        records,
        key=lambda record: (record[1]["center"][0], record[1]["center"][1],
                            str(record[0].get("unit_id", ""))))
    for record in ordered_records:
        center = record[1]["center"]
        nearby = [cluster for cluster in clusters
                  if _area_group_distance(cluster["anchor"], center, map_screen) <= radius]
        if nearby:
            min(nearby, key=lambda cluster: _area_group_distance(
                cluster["anchor"], center, map_screen))["records"].append(record)
        else:
            clusters.append({"anchor": center, "records": [record]})
    return [cluster["records"] for cluster in clusters]


def _area_unit_clusters(map_screen, combat_unit_ids, organized_unit_object_ids):
    """Cluster visible units outside armies by owner, domain, and nearby map position.

    The clusters do not depend on zoom, camera position, selection, or colors, so
    frames share them until the unit index, fog, battles, or armies change.
    """
    unit_index = unit_render_index.index_for(map_screen)
    visible_provinces = map_screen.visible_provinces
    cached = map_screen._area_unit_cluster_cache
    if (cached is not None and cached[0] is unit_index and cached[1] is visible_provinces
            and cached[2] == combat_unit_ids and cached[3] == organized_unit_object_ids):
        return cached[4]

    records_by_owner = {}
    for province in unit_index.occupied_provinces:
        if not _province_is_fully_visible(map_screen, province):
            continue
        for unit in queries.filter_visible_units(
                unit_index.view_units_by_province.get(id(province), ()), map_screen.session.player_country, province,
                map_screen.world.nation_data):
            if id(unit) in combat_unit_ids or id(unit) in organized_unit_object_ids:
                continue
            owner = unit.get("owner")
            if not isinstance(owner, str):
                continue
            stack_key = _compact_stack_key(unit_index.stack_keys[id(unit)])
            records_by_owner.setdefault((owner, stack_key), []).append((unit, province))

    clusters = []
    for (owner, stack_key), records in records_by_owner.items():
        for cluster_records in _nearby_area_clusters(records, map_screen):
            units = [unit for unit, _province in cluster_records]
            best_unit = queries.get_best_unit_by_defense_then_attack_then_speed(units)
            if not best_unit:
                continue
            anchor_province = cluster_records[0][1]
            anchor_id = anchor_province.get("id", anchor_province["center"])
            clusters.append({"owner": owner, "units": units, "best_unit": best_unit,
                             # A stable cluster identity lets this virtual stack
                             # use the same compression animation as a real army.
                             "presentation_id": (("area", owner, anchor_id)
                                                 if stack_key == ("LAND", None)
                                                 else ("area", owner, anchor_id, stack_key)),
                             "province": anchor_province,
                             "center": _army_average_center(cluster_records, map_screen)})
    map_screen._area_unit_cluster_cache = (unit_index, visible_provinces, frozenset(combat_unit_ids),
                                           frozenset(organized_unit_object_ids), clusters)
    return clusters


def compact_area_unit_groups(map_screen, combat_unit_ids, organized_unit_object_ids):
    """Build fog-safe strategic markers for ungrouped and foreign units.

    Persistent armies retain their existing average-position markers.  Units
    outside those armies are instead clustered by owner and nearby map
    position.  That gives every visible force a map presence without exposing
    another country's private army organization or making one marker per
    scattered division.  Partially visible provinces do not reveal a marker at
    this formation-level detail.
    """
    if not uses_compact_army_icons(map_screen):
        return []

    is_selected = map_screen.is_unit_selected
    scaled_w, scaled_h, _display_scale = unit_boxes.unit_box_size(map_screen)
    box_size = (scaled_w, scaled_h)
    groups = []
    for cluster in _area_unit_clusters(map_screen, combat_unit_ids, organized_unit_object_ids):
        units, owner = cluster["units"], cluster["owner"]
        # A selected local area stays expanded, so the selection remains
        # obvious and can be manipulated without a marker covering it.
        if any(is_selected(unit) for unit in units):
            continue
        owner_color = map_screen.nation_colors.get(owner, country_io.DEFAULT_NATION_COLOR)
        icon = compact_army_group_icon(None, cluster["best_unit"], owner_color, owner,
                                       box_size, len(units), zoom=map_screen.camera.zoom)
        groups.append({"army": None, "units": units,
                       "presentation_id": cluster["presentation_id"],
                       "province": cluster["province"],
                       "center": cluster["center"],
                       "icon": icon})

    # Several countries can still produce a marker at exactly the same map
    # point.  Separate only those collisions, instead of offsetting all area
    # groups by their source province.
    space_compact_groups(groups)
    return groups


def _interpolate_army_position(start, target, progress, map_screen):
    """Move between two world positions, taking the short path across a seam."""
    delta_x = target[0] - start[0]
    if map_screen.world.loop_map:
        if delta_x > map_screen.world.map_w / 2:
            delta_x -= map_screen.world.map_w
        elif delta_x < -map_screen.world.map_w / 2:
            delta_x += map_screen.world.map_w
    x = start[0] + (delta_x * progress)
    if map_screen.world.loop_map:
        x %= map_screen.world.map_w
    return x, start[1] + ((target[1] - start[1]) * progress)


def _compact_group_presentation_id(group):
    """Return the stable transition key for a real army or virtual area."""
    presentation_id = group.get("presentation_id")
    if presentation_id is not None:
        return presentation_id
    army = group.get("army")
    return army.get("id") if army else None


def army_group_presentation(map_screen, desired_groups, combat_unit_ids):
    """Animate army markers into and out of the expanded unit presentation."""
    states = map_screen.army_group_transition_states
    if states is None:
        states = {}
        map_screen.army_group_transition_states = states
    viewer = (map_screen.session.player_country, map_screen.session.viewing_ai_moves)
    if getattr(map_screen, "_army_group_viewer", viewer) != viewer:
        states.clear()
    map_screen._army_group_viewer = viewer
    if not c.ARMY_GROUP_ANIMATIONS:
        # The setting is allowed to change while a marker is moving. Drop any
        # in-flight state so it cannot resume later, then publish exactly the
        # groups requested for this frame with no transitional unit displays.
        states.clear()
        suppressed_unit_ids = {
            id(unit)
            for group in desired_groups
            for unit in group["units"]
        }
        return list(desired_groups), [], suppressed_unit_ids

    now = pygame.time.get_ticks() / 1000.0
    unit_index = unit_render_index.index_for(map_screen)
    live_records = unit_index.live_by_object_id
    desired_by_army = {
        presentation_id: group
        for group in desired_groups
        for presentation_id in [_compact_group_presentation_id(group)]
        if presentation_id is not None
    }
    presented_groups, transition_units, suppressed_unit_ids = [], [], set()
    desired_unit_ids = {id(unit) for group in desired_groups for unit in group["units"]}

    def start_compression(group, unit_ids):
        return {"phase": "compress", "unit_ids": unit_ids,
                "member_ids": unit_ids,
                "starts": {unit_id: live_records[unit_id][1]["center"] for unit_id in unit_ids},
                "center": group["center"], "icon": group["icon"],
                "province": group["province"], "started_at": now}

    for army_id, group in desired_by_army.items():
        unit_ids = tuple(id(unit) for unit in group["units"])
        state = states.get(army_id)
        if state is None:
            state = states[army_id] = start_compression(group, unit_ids)
        elif state["unit_ids"] != unit_ids:
            if state["phase"] == "collapsed" and group.get("army") is not None:
                # The state remembers all members it has collapsed.  That
                # lets a selection swap (A selected, then B selected) emit
                # only B from the marker instead of rebuilding every other
                # unit's compression animation.  This is only meaningful for
                # a persistent army: an automatic area changing membership
                # means units moved or disappeared, not that they were
                # selected. Keep the existing center so a partial selection
                # does not make the marker jump.
                member_ids = tuple(dict.fromkeys((*state.get("member_ids", ()),
                                                  *unit_ids)))
                selected_before = set(member_ids) - set(state["unit_ids"])
                selected_now = set(member_ids) - set(unit_ids)
                departing_ids = tuple(unit_id for unit_id in state["unit_ids"]
                                      if unit_id in selected_now - selected_before)
                if departing_ids:
                    state.setdefault("departures", []).append({
                        "unit_ids": departing_ids,
                        "center": state["center"], "started_at": now,
                    })
                state["unit_ids"] = unit_ids
                state["member_ids"] = member_ids
                state["icon"] = group["icon"]
                state["province"] = group["province"]
            else:
                state = states[army_id] = start_compression(group, unit_ids)
        state["stack_key"] = _compact_stack_key(unit_index.stack_keys[unit_ids[0]])
        state["screen_offset"] = group.get("screen_offset", (0, 0))
        suppressed_unit_ids.update(unit_ids)
        if state["phase"] == "compress":
            progress = min(1.0, (now - state["started_at"])
                           / ARMY_GROUP_TRANSITION_SECONDS)
            if progress >= 1.0:
                state["phase"] = "collapsed"
                presented_groups.append(group)
            else:
                presented_groups.append(dict(group, alpha=round(255 * progress)))
                for unit_id in unit_ids:
                    unit, province = live_records[unit_id]
                    transition_units.append({"unit": unit, "province": province,
                                             "position": _interpolate_army_position(
                                                 state["starts"][unit_id], state["center"],
                                                 progress, map_screen)})
        else:
            presented_groups.append(group)

        active_departures = []
        selected_unit_ids = set(state.get("member_ids", ())) - set(unit_ids)
        for departure in state.get("departures", []):
            # A unit that has been deselected since its departure started is
            # back inside the marker and should not keep an old animation.
            departure_unit_ids = tuple(
                unit_id for unit_id in departure["unit_ids"]
                if unit_id in selected_unit_ids and unit_id in live_records
                and unit_id not in desired_unit_ids)
            if not departure_unit_ids:
                continue
            progress = min(1.0, (now - departure["started_at"])
                           / ARMY_GROUP_TRANSITION_SECONDS)
            if progress >= 1.0:
                continue
            active_departures.append(dict(departure, unit_ids=departure_unit_ids))
            suppressed_unit_ids.update(departure_unit_ids)
            for unit_id in departure_unit_ids:
                unit, province = live_records[unit_id]
                transition_units.append({"unit": unit, "province": province,
                                         "position": _interpolate_army_position(
                                             departure["center"], province["center"],
                                             progress, map_screen)})
        if active_departures:
            state["departures"] = active_departures
        else:
            state.pop("departures", None)

    for army_id, state in list(states.items()):
        if army_id in desired_by_army:
            continue
        records = [live_records[unit_id] for unit_id in state["unit_ids"]
                   if unit_id in live_records and unit_id not in desired_unit_ids
                   and _compact_stack_key(unit_index.stack_keys[unit_id]) == state["stack_key"]]
        if not records or any(id(unit) in combat_unit_ids for unit, _province in records):
            del states[army_id]
            continue
        if state["phase"] != "expand":
            state["phase"] = "expand"
            state["started_at"] = now
        progress = min(1.0, (now - state["started_at"])
                       / ARMY_GROUP_TRANSITION_SECONDS)
        if progress >= 1.0:
            del states[army_id]
            continue
        suppressed_unit_ids.update(id(unit) for unit, _province in records)
        for unit, province in records:
            transition_units.append({"unit": unit, "province": province,
                                     "position": _interpolate_army_position(
                                         state["center"], province["center"],
                                         progress, map_screen)})
        presented_groups.append({"army": None, "units": [unit for unit, _province in records],
                                 "province": state["province"], "center": state["center"],
                                 "icon": state["icon"],
                                 "screen_offset": state["screen_offset"],
                                 "alpha": round(255 * (1.0 - progress))})
    return presented_groups, transition_units, suppressed_unit_ids


def transitions_are_running(map_screen):
    """Whether an army marker still moves, so that the next frame differs from this one."""
    return any(state["phase"] != "collapsed" or state.get("departures")
               for state in (map_screen.army_group_transition_states or {}).values())


def draw_compact_army_groups(map_screen, surface, groups):
    """Draw strategic army markers at the average positions of their units."""
    _scaled_w, _scaled_h, display_scale = unit_boxes.unit_box_size(map_screen)
    offsets = ([0, -map_screen.world.map_w, map_screen.world.map_w]
               if map_screen.world.loop_map else [0])
    for group in groups:
        icon = group["icon"]
        alpha = group.get("alpha", 255)
        if alpha < 255:
            icon = icon.copy()
            icon.set_alpha(alpha)
        for offset in offsets:
            sx, sy = queries.world_to_screen(group["center"], map_screen, offset)
            screen_offset = group.get("screen_offset", (0, 0))
            sx += screen_offset[0]
            sy += screen_offset[1]
            if not (-unit_render_index.CULL_MARGIN < sx < surface.get_width() + unit_render_index.CULL_MARGIN
                    and -unit_render_index.CULL_MARGIN < sy < surface.get_height() + unit_render_index.CULL_MARGIN):
                continue
            rect = icon.get_rect(center=(int(sx), int(sy)))
            surface.blit(icon, rect)
            unit_boxes.publish_unit_stack_hitbox(
                map_screen, surface, rect, group["province"], group["units"],
                map_screen.session.player_country, display_scale)
