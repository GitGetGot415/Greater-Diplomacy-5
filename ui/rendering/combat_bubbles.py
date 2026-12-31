"""The combat bubbles on the map: their records, colors, drawing, and hit test."""

import pygame
import data.constants as c
from data import queries
from ui.rendering import army_markers, map_utils, symbol_loader, unit_render_index
from ui.rendering.font_manager import fonts
from map_logic.system32.combat_forecast import simulate_combat as _simulate_combat


# The images are deliberately separate from outcome color.  A known battle
# gets the expected winner's muted country color, while a generic battle uses
# a distinct silhouette so its defensive/offensive status is not guessed.
COMBAT_BUBBLE_ASSETS = {
    queries.COMBAT_LOCATION_DEFENSE: "Defense Bubble",
    queries.COMBAT_LOCATION_OFFENSE: "Offense Bubble",
    queries.COMBAT_LOCATION_GENERIC: "Generic Bubble",
}
# Bubble art is intentionally compact so it does not hide the unit/order
# information around the tile.  The hit test below uses the image alpha mask,
# so there is no separate square padding to make the clickable area larger than
# the painted bubble.
COMBAT_BUBBLE_ICON_SCALE = 1.2
# Full battle display keeps the bubble readable while allowing the unit boxes
# underneath it to remain visible.
COMBAT_BUBBLE_FULL_ALPHA = 160
# Predicted bubbles are lighter still, so they are easy to distinguish from an
# active battle while retaining enough shape and color to be useful.
COMBAT_BUBBLE_FULL_PREDICTION_ALPHA = 96
# Battles outside the player's own front still get a useful hint when the
# province is fully visible.  Blend the expected capturer's country color with
# grey so this remains distinct from the stronger green/red local outlook.
COMBAT_BUBBLE_UNKNOWN_COLOR = (150, 150, 150)
COMBAT_BUBBLE_OUTCOME_COLOR_SATURATION = 0.75
_COMBAT_WINNER_UNSET = object()


def _desaturated_country_color(color):
    """Return a muted country color suitable for a distant battle bubble."""
    return tuple(round(COMBAT_BUBBLE_UNKNOWN_COLOR[index]
                     + (int(channel) - COMBAT_BUBBLE_UNKNOWN_COLOR[index])
                     * COMBAT_BUBBLE_OUTCOME_COLOR_SATURATION)
                 for index, channel in enumerate(color))


def _country_color(nation_data, nation):
    color = nation_data.get(nation, {}).get("color")
    if not isinstance(color, (list, tuple)) or len(color) < 3:
        return None
    return tuple(max(0, min(255, int(channel))) for channel in color[:3])


def _estimated_combat_winner(units, province, nation_data):
    """Return the country expected to win the engagement."""
    simulation = _simulate_combat(
        [units], nation_data, province=province)
    return simulation["winner_nation"]


def combat_outlook_color(sides, nation_data, province=None,
                         information_available=True, capture_owner=_COMBAT_WINNER_UNSET):
    """Return the expected winner's muted country color or neutral grey.

    The color does not depend on whether the local player is involved. Every
    informed battle uses the same forecast. Countries outside the battle cannot
    become its predicted winner.
    """
    if not information_available:
        return COMBAT_BUBBLE_UNKNOWN_COLOR
    owner = (capture_owner if capture_owner is not _COMBAT_WINNER_UNSET else
             _estimated_combat_winner(
                 [unit for side in sides for unit in side], province,
                 nation_data))
    color = _country_color(nation_data, owner)
    return (_desaturated_country_color(color)
            if color is not None else COMBAT_BUBBLE_UNKNOWN_COLOR)


def _combat_is_visible(map_screen, province_ids, *, own_unit=False):
    """One fog gate shared by predicted and persistent combat bubbles."""
    visible = map_screen.visible_provinces
    if visible is None:
        return True
    partial = map_screen.partial_visible_provinces or set()
    return own_unit or any(province_id in visible or province_id in partial
                           for province_id in province_ids)


def _combat_information_available(map_screen, province_id):
    """Whether the viewer has full unit information for this battle tile."""
    visible = map_screen.visible_provinces
    return visible is None or province_id in visible


def strategic_detail_markers_are_visible(map_screen):
    """Whether unit-level strategic markers belong at the current zoom."""
    # The map replaces combat and movement detail with formation markers at
    # army-group zoom.
    return not army_markers.uses_compact_army_icons(map_screen)


def combat_bubbles_are_visible(map_screen):
    """Whether combat bubbles belong in the current unit-overlay detail level."""
    return strategic_detail_markers_are_visible(map_screen)


def _combat_records_for_unit_view(map_screen, records):
    """Project cached full-battle forecasts onto identifiable filtered units."""
    if map_screen.unit_view_filter == "ALL":
        return records
    index = unit_render_index.index_for(map_screen)
    # The map discards this cache with its unit index at state boundaries.
    cached = map_screen._combat_unit_view_cache
    if cached is not None and cached[0] is records and cached[1] is index:
        return cached[2]
    filtered = [record for record in records
                if record["information_available"]
                and record["unit_ids"] & index.view_unit_object_ids]
    map_screen._combat_unit_view_cache = (records, index, filtered)
    return filtered


def combat_bubble_records(map_screen):
    """Describe every visible combat bubble and its Orders-screen destination.

    The records are intentionally data-only: rendering, unit hiding and input
    hit-testing all consume this same list so a combat category or click target
    cannot drift away from the image actually painted on the map.
    """
    if not combat_bubbles_are_visible(map_screen):
        return []

    # A combat forecast can simulate up to 100 volleys for every visible
    # clash.  It is presentation data during a planning turn, not animation
    # work: Map.invalidate_map_presentation_cache() advances this revision at
    # every local-order, fog, map-layer, snapshot and turn boundary.
    cache_key = (map_screen._presentation_cache_revision, map_screen.session.player_country,
                 id(map_screen.visible_provinces),
                 id(map_screen.partial_visible_provinces),
                 c.BATTLE_DISPLAY_MODE)
    cached = map_screen._combat_bubble_records_cache
    if cached is not None and cached[0] == cache_key:
        return _combat_records_for_unit_view(map_screen, cached[1])

    player = map_screen.session.player_country
    records = []

    for prediction in queries.get_combat_predictions(map_screen):
        if prediction["type"] == "meeting":
            continue

        province = map_screen.world.id_to_province[prediction["loc"]]
        if not _combat_is_visible(map_screen, [province["id"]]):
            continue
        sides = [[unit for units in prediction["forces"].values() for unit in units]]
        current_unit_ids = {id(unit) for unit in province.get("units", [])}
        battle_unit_ids = {id(unit) for side in sides for unit in side}
        actual_battle = queries.is_province_in_active_combat(
            province, map_screen.world.nation_data)
        with queries.combat_supply(queries.presentation_supply(map_screen)):
            combat_estimate = _simulate_combat(sides, map_screen.world.nation_data, province=province)
        information_available = _combat_information_available(
            map_screen, province["id"])
        winner_nation = combat_estimate["winner_nation"]
        category = (
            queries.get_combat_location_category(
                province, player, map_screen.world.nation_data, sides[0])
            if information_available else queries.COMBAT_LOCATION_GENERIC)
        records.append({
            "kind": "province",
            "province_id": province["id"],
            "center": province["center"],
            "category": category,
            "winner_nation": winner_nation,
            "color": combat_outlook_color(
                sides, map_screen.world.nation_data,
                province=province,
                information_available=information_available,
                capture_owner=winner_nation),
            "potential": not actual_battle,
            "estimated_turns": combat_estimate["turns"],
            "information_available": information_available,
            "unit_ids": battle_unit_ids,
            # Incoming attackers belong to the predicted fight, but are still
            # physically on their origin tiles. In compact mode, only units
            # currently on the battle tile are hidden under its bubble.
            "hidden_unit_ids": (
                battle_unit_ids & current_unit_ids
                if actual_battle and c.BATTLE_DISPLAY_MODE == "COMPACT"
                else set()),
            "orders_province_id": province["id"],
        })

    map_screen._combat_bubble_records_cache = (cache_key, records)
    return _combat_records_for_unit_view(map_screen, records)


def _combat_bubble_symbol(record, zoom):
    asset = COMBAT_BUBBLE_ASSETS[record["category"]]
    alpha = _combat_bubble_alpha(record)
    return symbol_loader.get_symbol(asset, zoom * COMBAT_BUBBLE_ICON_SCALE,
                                    color=record["color"], alpha=alpha)


def _combat_bubble_alpha(record):
    """Return the opacity for an active or predicted combat bubble."""
    if c.BATTLE_DISPLAY_MODE == "COMPACT":
        return 128 if record.get("potential") else 255
    if record.get("potential"):
        return COMBAT_BUBBLE_FULL_PREDICTION_ALPHA
    return COMBAT_BUBBLE_FULL_ALPHA


def _draw_combat_bubble_turns(surface, rect, bubble, record, zoom):
    """Draw the estimated remaining turns at the bubble's visual center."""
    turns = record.get("estimated_turns")
    label = ("?" if not record.get("information_available", True)
             else "?" if turns is None else str(max(0, int(turns))))
    text = fonts.get("tiny").render(label, True, c.COLOR_WHITE)

    # Render the label at the camera scale first. The subsequent fit is only a
    # guard against multi-digit values spilling over the bubble, so zooming the
    # map keeps the number proportional to the art behind it.
    zoom = max(0.01, float(zoom))
    text = pygame.transform.smoothscale(
        text, (max(1, int(text.get_width() * zoom)),
               max(1, int(text.get_height() * zoom))))

    # Bubble art is intentionally small. Scale the label to the central area so
    # two-digit estimates remain legible without spilling over the outline.
    max_width = max(1, int(bubble.get_width() * 0.68))
    max_height = max(1, int(bubble.get_height() * 0.68))
    scale = min(1.0, max_width / text.get_width(),
                max_height / text.get_height())
    if scale < 1.0:
        text = pygame.transform.smoothscale(
            text, (max(1, int(text.get_width() * scale)),
                   max(1, int(text.get_height() * scale))))

    alpha = _combat_bubble_alpha(record)
    text.set_alpha(alpha)
    shadow = text.copy()
    shadow.fill((0, 0, 0, alpha), special_flags=pygame.BLEND_RGBA_MULT)

    text_pos = text.get_rect(center=rect.center)
    shadow_pos = text_pos.move(1, 1)
    surface.blit(shadow, shadow_pos)
    surface.blit(text, text_pos)


def _combat_bubble_key(record):
    """Return the stable identity used to carry hover state between frames."""
    if record["kind"] == "province":
        return record["kind"], record["province_id"]
    return record["kind"], tuple(record["pair"])


def _combat_bubble_is_hovered(map_screen, record):
    hovered = map_screen.hovered_combat_bubble
    return hovered is not None and _combat_bubble_key(hovered) == _combat_bubble_key(record)


def _highlight_combat_bubble(bubble):
    """Add a bright, shape-matched hover treatment to a bubble surface."""
    highlighted = bubble.copy()
    mask = pygame.mask.from_surface(bubble)
    overlay = mask.to_surface(setcolor=(255, 255, 255, 80),
                              unsetcolor=(0, 0, 0, 0))
    highlighted.blit(overlay, (0, 0))

    # The outline follows the alpha mask rather than the image rectangle, which
    # keeps the hover feedback consistent with the click target at the corners.
    outline = mask.outline()
    if len(outline) > 1:
        pygame.draw.lines(highlighted, (255, 255, 255, 255), True, outline, 1)
    return highlighted


def _combat_bubble_hit_mask(bubble):
    """Return a shaped hit mask, including the inside of hollow bubble art."""
    mask = pygame.mask.from_surface(bubble)
    center = (bubble.get_width() // 2, bubble.get_height() // 2)
    if mask.get_at(center):
        return mask

    # Potential Bubble is an outlined circle. Its transparent centre is still
    # part of the circular button, while its transparent corners are not.
    fill_surface = pygame.Surface(bubble.get_size(), pygame.SRCALPHA)
    bounds = mask.get_bounding_rects()[0]
    pygame.draw.ellipse(fill_surface, (255, 255, 255, 255), bounds)
    return pygame.mask.from_surface(fill_surface)


def _combat_bubble_instances(map_screen, record):
    """Yield each wrapped, screen-space instance of one rendered bubble."""
    bubble = _combat_bubble_symbol(record, map_screen.camera.zoom)
    if bubble is None:
        return
    bubble = map_utils.apply_tilt(bubble, map_screen.camera.tilt_factor,
                                  c.APPLY_TILT_TO_OVERLAYS)
    offsets = [0, -map_screen.world.map_w, map_screen.world.map_w] if map_screen.world.loop_map else [0]
    for offset in offsets:
        sx, sy = queries.world_to_screen(record["center"], map_screen, offset)
        yield bubble, bubble.get_rect(center=(int(sx), int(sy)))


def _draw_combat_bubble(surface, map_screen, record):
    """Draw one image-backed bubble at all wrapped map positions."""
    for bubble, rect in _combat_bubble_instances(map_screen, record):
        if (-unit_render_index.CULL_MARGIN < rect.centerx < surface.get_width() + unit_render_index.CULL_MARGIN
                and -unit_render_index.CULL_MARGIN < rect.centery < surface.get_height() + unit_render_index.CULL_MARGIN):
            if _combat_bubble_is_hovered(map_screen, record):
                bubble = _highlight_combat_bubble(bubble)
            surface.blit(bubble, rect)
            _draw_combat_bubble_turns(
                surface, rect, bubble, record, map_screen.camera.zoom)


def draw_combat_bubbles(map_screen, surface, records=None):
    """Draw asset-backed combat bubbles and return their shared records."""
    if (map_screen.secondary_mode != "UNITS"
            or not combat_bubbles_are_visible(map_screen)):
        return []
    records = combat_bubble_records(map_screen) if records is None else records
    for record in records:
        _draw_combat_bubble(surface, map_screen, record)
    return records


def combat_bubble_at_screen_pos(map_screen, screen_pos):
    """Return the rendered combat bubble hit by a map click or hover.

    The hitbox is the bubble surface's non-transparent pixels, after the same
    zoom and tilt transforms used for drawing.  In particular, transparent
    corners of the source PNG are not clickable.
    """
    if (map_screen.session.viewing_ai_moves
            or map_screen.secondary_mode != "UNITS"
            or not combat_bubbles_are_visible(map_screen)):
        return None
    click_x, click_y = screen_pos
    for record in reversed(combat_bubble_records(map_screen)):
        for bubble, rect in _combat_bubble_instances(map_screen, record):
            if not rect.collidepoint(click_x, click_y):
                continue
            local_x = click_x - rect.x
            local_y = click_y - rect.y
            if _combat_bubble_hit_mask(bubble).get_at((local_x, local_y)):
                return record
    return None
