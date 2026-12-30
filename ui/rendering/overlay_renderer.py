import pygame
import math
import numpy as np
import data.constants as c
from data import queries
from map_logic import tactical_campaign
from ui.rendering import map_utils, symbol_loader
from ui.rendering.font_manager import fonts
from map_logic.system32 import combat_forecast, combat_rules
from map_logic.system32.combat_forecast import simulate_combat as _simulate_combat
from data.io import country_io

APPLY_TILT_TO_ARROWS = True # Whether the tilt compresses movement arrows
APPLY_TILT_TO_STATUS_ICONS = True # Whether the tilt compresses training, disbanding, and construction icons
# Scale of the barrage sprite drawn between the gun and its target.
BOMBARDMENT_ARROW_SCALE = 1.0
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
ICON_MIDPOINT_BOUNCE = "Midpoint Bounce"
ICON_MIDPOINT_OVERRUN = "Midpoint Overrun"
# Scale of the marker shown halfway along a hostile head-on movement swap.
MIDPOINT_BOUNCE_SCALE = 1.0
OVERLAY_STATUS_ICON_SCALE = 0.6
OVERLAY_STATUS_ICON_ALPHA = 180  # 0 to 255 transparency scale
BUILDING_ICON_SCALE = 1.0
UNIT_BOX_WIDTH = 80
UNIT_BOX_HEIGHT = 40
UNCOUNTED_BOX_WIDTH = 64 # Width of a box that shows one unit without a number
UNIT_BOX_BG_COLOR = (80, 80, 80, 200)
UNIT_BOX_TEXT_COLOR = c.COLOR_WHITE

#: How far outside the viewport a province centre may sit and still be drawn.
#: A province is culled by its centre, but what hangs off it is much bigger than
#: a point: a stack of unit boxes for six nations at full zoom is a few hundred
#: pixels tall, and cropping one at the screen edge would make it pop.
CULL_MARGIN = 250


class _UnitRenderIndex:
    """Cache provinces with units or matching training queues for map rendering.

    The game state remains the province/unit dictionaries.  This index only
    stores references into that state plus compact NumPy arrays for province
    centers and unit counts.  Building it at a presentation boundary avoids
    repeatedly walking every empty province and lets viewport culling happen
    in one vectorized operation before the per-stack drawing code runs.
    """

    def __init__(self, map_data, view_filter=queries.DEFAULT_UNIT_VIEW_FILTER,
                 player_country=None, viewing_ai_moves=False, nation_data=None):
        occupied = []
        records = []
        centers = []
        counts = []
        self.view_units_by_province = {}
        self.training_province_object_ids = set()
        self.producing_unit_province_object_ids = set()
        self.stack_keys = {}
        # Carriers whose aircraft have order arrows are drawn even off screen,
        # because the arrows start at the aircraft boxes and can cross the view.
        self.launching_province_object_ids = set()
        launching = []
        view_records = []

        for province in map_data.values():
            units = province.get("units", [])
            producing_units = queries.is_training_troops(province)
            if producing_units:
                self.producing_unit_province_object_ids.add(id(province))
            training = producing_units and (
                view_filter == queries.DEFAULT_UNIT_VIEW_FILTER
                or queries.is_training_troops(province, view_filter))
            if training:
                self.training_province_object_ids.add(id(province))
            if not units and not training:
                continue
            occupied.append(province)
            records.extend((unit, province) for unit in units)
            for unit in queries.units_with_carrier_aircraft(units):
                stack_key = queries.unit_map_stack_key(unit)
                if (stack_key[0] == "AIR" and player_country is not None
                        and not queries.can_view_unit_orders(unit, player_country, viewing_ai_moves, nation_data=nation_data)):
                    stack_key = ("AIR", "NONE")
                self.stack_keys[id(unit)] = stack_key
            launching.append(any(
                (plane.get("order") or {}).get("type") in queries.AIR_TARGET_MISSION_TYPES.values()
                and self.stack_keys[id(plane)] != ("AIR", "NONE")
                for unit in units for plane in unit.get("carrier_aircraft", ())))
            if launching[-1]:
                self.launching_province_object_ids.add(id(province))
            view_units = tuple(unit for unit in units
                               if queries.unit_matches_view_filter(unit, view_filter))
            self.view_units_by_province[id(province)] = view_units
            view_records.extend((unit, province) for unit in view_units)
            centers.append(province.get("center", (0.0, 0.0)))
            counts.append(len(units))

        self.occupied_provinces = tuple(occupied)
        self.records = tuple(records)
        self.view_records = tuple(view_records)
        self.view_unit_object_ids = {id(unit) for unit, _province in view_records}
        self.live_by_object_id = {
            id(unit): (unit, province) for unit, province in self.records
        }
        self.centers = np.asarray(centers, dtype=np.float64)
        if not self.centers.size:
            self.centers = np.empty((0, 2), dtype=np.float64)
        else:
            self.centers = self.centers.reshape((-1, 2))
        self.launching = np.asarray(launching, dtype=bool)
        self.unit_counts = np.asarray(counts, dtype=np.int32)
        self.total_units = int(self.unit_counts.sum(dtype=np.int64))
        self._map_data = map_data
        self._all_provinces = None

    def culled_candidates(self, map_screen, surface):
        """Return unit or training provinces near this viewport, and carriers launching aircraft."""
        if not self.occupied_provinces:
            return ()

        cam = map_screen.camera
        # Lightweight map doubles used by editor/tests may only expose zoom
        # and tilt.  Keep their established per-province path; real Map
        # instances always provide camera.pos and take the vectorized route.
        if not hasattr(cam, "pos"):
            candidates = []
            for province in self.occupied_provinces:
                offsets = ([0, -map_screen.world.map_w, map_screen.world.map_w]
                           if map_screen.world.loop_map and map_screen.world.map_w else [0])
                positions = [queries.world_to_screen(
                    province["center"], map_screen, offset)
                    for offset in offsets]
                sx, sy = positions[0]
                sx, sy = int(sx), int(sy)
                if any(-CULL_MARGIN < int(copy_sx) < surface.get_width() + CULL_MARGIN
                       and -CULL_MARGIN < int(copy_sy) < surface.get_height() + CULL_MARGIN
                       for copy_sx, copy_sy in positions):
                    candidates.append((province, float(sx), float(sy)))
            return tuple(candidates)

        screen_x, screen_y, visible = self._positions_near_viewport(self.centers, map_screen, surface)
        indexes = np.flatnonzero(visible | self.launching)
        return tuple(
            (self.occupied_provinces[int(index)],
             float(screen_x[index]), float(screen_y[index]))
            for index in indexes
        )

    def culled_provinces(self, map_screen, surface):
        """Return every province near this viewport, for views that draw more than units."""
        # Lightweight map doubles can lack camera.pos, as in culled_candidates.
        if not hasattr(map_screen.camera, "pos"):
            return tuple((province, None, None) for province in self._map_data.values())
        if self._all_provinces is None:
            provinces = tuple(self._map_data.values())
            centers = np.asarray([province["center"] for province in provinces], dtype=np.float64).reshape((-1, 2))
            self._all_provinces = provinces, centers
        provinces, centers = self._all_provinces
        screen_x, screen_y, visible = self._positions_near_viewport(centers, map_screen, surface)
        return tuple((provinces[int(index)], float(screen_x[index]), float(screen_y[index]))
                     for index in np.flatnonzero(visible))

    @staticmethod
    def _positions_near_viewport(centers, map_screen, surface):
        """Return the screen positions of these centers and which of them are near the viewport."""
        cam = map_screen.camera
        screen_x = (centers[:, 0] - cam.pos.x) * cam.zoom
        screen_y = ((centers[:, 1] - cam.pos.y) * cam.zoom
                     * cam.tilt_factor + map_screen.top_ui_height)
        visible = (
            (screen_x > -CULL_MARGIN)
            & (screen_x < surface.get_width() + CULL_MARGIN)
            & (screen_y > -CULL_MARGIN)
            & (screen_y < surface.get_height() + CULL_MARGIN)
        )
        if map_screen.world.loop_map and map_screen.world.map_w:
            # The overlay later draws the copies at x +/- map_w. Include a
            # province when any copy is on screen, especially on narrow looped
            # maps where the viewport can straddle the seam.
            wrapped_screen_x = map_screen.world.map_w * cam.zoom
            for offset_x in (-wrapped_screen_x, wrapped_screen_x):
                copy_x = screen_x + offset_x
                visible |= (
                    (copy_x > -CULL_MARGIN)
                    & (copy_x < surface.get_width() + CULL_MARGIN)
                ) & (
                    (screen_y > -CULL_MARGIN)
                    & (screen_y < surface.get_height() + CULL_MARGIN)
                )
        return screen_x, screen_y, visible


def _unit_render_index(map_screen):
    """Return the unit index for the current presentation revision."""
    revision = map_screen._presentation_cache_revision
    # Compatibility for render tools and test doubles predating view filters.
    view_filter = map_screen.unit_view_filter
    player_country = map_screen.session.player_country
    viewing_ai_moves = map_screen.session.viewing_ai_moves
    # A real Map owns explicit invalidation boundaries.  Small test/editor
    # doubles do not, so rebuild for them and reflect direct list mutations
    # rather than retaining stale unit references.
    if revision is None:
        return _UnitRenderIndex(map_screen.world.map_data, view_filter, player_country, viewing_ai_moves, map_screen.world.nation_data)

    cached = map_screen._unit_render_index_cache
    cache_key = (revision, view_filter, player_country, viewing_ai_moves)
    if cached is not None and cached[0] == cache_key:
        return cached[1]

    index = _UnitRenderIndex(map_screen.world.map_data, view_filter, player_country, viewing_ai_moves, map_screen.world.nation_data)
    map_screen._unit_render_index_cache = (cache_key, index)
    return index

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
    # Lightweight query/render doubles without a camera retain the ordinary
    # detailed presentation.  A live strategic map instead replaces combat
    # and movement detail with formation markers once it reaches army-group
    # zoom.
    return (map_screen.camera is None
            or not uses_compact_army_icons(map_screen))


def combat_bubbles_are_visible(map_screen):
    """Whether combat bubbles belong in the current unit-overlay detail level."""
    return strategic_detail_markers_are_visible(map_screen)


def _combat_records_for_unit_view(map_screen, records):
    """Project cached full-battle forecasts onto identifiable filtered units."""
    if map_screen.unit_view_filter == "ALL":
        return records
    index = _unit_render_index(map_screen)
    # Optional only for older render tools/test doubles. Live maps own this
    # presentation cache and invalidate its unit index at state boundaries.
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
    # every local-order, fog, map-layer, snapshot and turn boundary.  Small
    # isolated render doubles intentionally have no revision and keep the
    # straightforward uncached behaviour those callers expect.
    revision = map_screen._presentation_cache_revision
    cache_key = None
    if revision is not None:
        cache_key = (revision, map_screen.session.player_country,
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

    if cache_key is not None:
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
        if (-CULL_MARGIN < rect.centerx < surface.get_width() + CULL_MARGIN
                and -CULL_MARGIN < rect.centery < surface.get_height() + CULL_MARGIN):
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
    if not strategic_detail_markers_are_visible(map_screen):
        return []

    player = map_screen.session.player_country
    full_board = (map_screen.session.viewing_ai_moves
                  or player in ("Spectator", "Editor")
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
    return outcomes


def draw_midpoint_bounces(map_screen, surface):
    """Draw a rotated bounce or overrun marker halfway between hostile swaps.

    The marker is placed from the same shortest wrapped edge used by movement
    paths, then rotated in the direction the relevant side is moving. This
    keeps the art aligned with the actual edge even when the map loops
    horizontally.
    """
    if not map_screen.session.viewing_ai_moves and not (
            map_screen.session.player_country in ("Spectator", "Editor")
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

            if (mid[0] < -CULL_MARGIN or mid[0] > surface.get_width() + CULL_MARGIN
                    or mid[1] < -CULL_MARGIN or mid[1] > surface.get_height() + CULL_MARGIN):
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

def draw_overlay_content(map_screen, surface, draw_combat=True):
    """Orchestrates what icons/symbols to draw over the map."""
    if map_screen.secondary_mode == "BLANK":
        return []

    # --- Render Combat Prediction Bubbles ---
    combat_records = []
    combat_unit_ids = set()
    if map_screen.secondary_mode == "UNITS":
        combat_records = combat_bubble_records(map_screen)
        combat_unit_ids = {unit_id for record in combat_records
                           for unit_id in record.get("hidden_unit_ids", set())}
    # ---------------------------------------------
    # The compact-marker helpers are shared with the economy/resource views
    # while a transition is settling, so keep one index for the whole overlay
    # pass even when the final map layer is not the unit layer.
    unit_index = _unit_render_index(map_screen)
    army_groups = compact_army_groups(map_screen, combat_unit_ids)
    organized_unit_ids = {
        unit_id
        for army in queries.get_armies(
            map_screen.session.player_country, map_screen.world.nation_data, map_screen.world.map_data)
        for unit_id in army.get("unit_ids", [])
        if isinstance(unit_id, str)
    }
    organized_unit_object_ids = {
        id(unit)
        for unit, _province in unit_index.records
        if (queries.unit_command_country(unit, map_screen.world.nation_data) == map_screen.session.player_country
            and unit.get("unit_id") in organized_unit_ids)
    }
    area_groups = compact_area_unit_groups(
        map_screen, combat_unit_ids, organized_unit_object_ids)
    desired_groups = [*army_groups, *area_groups]
    _space_compact_groups(desired_groups)
    compact_groups, transition_units, compact_unit_object_ids = army_group_presentation(
        map_screen, desired_groups, combat_unit_ids)
    strategic_unit_alphas = strategic_unit_fade_alphas(map_screen)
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
            if (-CULL_MARGIN < sx < surface.get_width() + CULL_MARGIN
                    and -CULL_MARGIN < sy < surface.get_height() + CULL_MARGIN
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
                        rem = b_queue[0].get("turns_remaining", c.BASIC_FACTORY_TURNS)
                        lvl = 1 if rem >= 17 else 2 if rem >= 13 else 3 if rem >= 9 else 4 if rem >= 5 else 5
                        buildings.append(f"Workshop Lvl {lvl}")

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
        draw_compact_army_groups(map_screen, surface, compact_groups)

    # Map rendering passes draw_combat=False and paints these after movement
    # and bombardment arrows. Direct callers retain the old self-contained
    # behavior by leaving draw_combat at its default.
    if draw_combat and map_screen.secondary_mode == "UNITS":
        draw_combat_bubbles(map_screen, surface, combat_records)
    return combat_records

#: Composed unit boxes, keyed by everything that is drawn into one. Building a
#: box means a fresh surface, a colorized symbol, two font renders and a
#: supersampled downscale, and a zoomed-out map asks for a few hundred of them a
#: frame -- almost all repeats, since "German Reich, Infantry, 3" looks the same
#: on every tile it appears. Keyed on the drawn size rather than the zoom so a
#: box survives the zoom lerp settling.
UNIT_BOXES = {}

#: Same reasoning as symbol_loader.SCALED_CACHE_LIMIT: dropped wholesale, since
#: it refills from what is on screen within a frame.
UNIT_BOX_CACHE_LIMIT = 2000

# Army organization is shown immediately beside each of the player's map
# stacks.  Organized forces render as separate stacks, while this narrow band
# retains the army color at a glance.
ARMY_UNIT_BAND_GAP = 2
ARMY_EMBLEM_MIN_SIZE = 14
ARMY_EMBLEM_MAX_SIZE = 32
ARMY_EMBLEM_HEIGHT_RATIO = 0.8
ARMY_EMBLEM_GAP = 6
AIR_MISSION_GAP = 5
# Aircraft aboard a carrier are drawn beside it as smaller boxes in one column.
CARRIED_AIRCRAFT_BOX_RATIO = 0.75
CARRIED_AIRCRAFT_ROW_GAP = 2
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


def unit_box_size(map_screen):
    """The on-screen size of one unit box at the current zoom and tilt."""
    # Dampened Scaling rules
    display_scale = 0.25 + (map_screen.camera.zoom * 0.12)
    scaled_w = max(20, int(UNIT_BOX_WIDTH * display_scale))
    scaled_h = max(8, int(UNIT_BOX_HEIGHT * display_scale))
    if map_screen.camera.tilt_factor < 0.99 and c.APPLY_TILT_TO_OVERLAYS:
        scaled_h = max(8, int(scaled_h * map_screen.camera.tilt_factor))
    return scaled_w, scaled_h, display_scale


def _compact_stack_key(stack_key):
    """Combine missions within each compact domain marker."""
    return stack_key[0], None


def _split_display_records(records, unit_index, include_missions=True):
    """Partition cached records by domain, with missions in detailed views."""
    groups = {}
    for unit, province in records:
        key = unit_index.stack_keys[id(unit)]
        if not include_missions:
            key = _compact_stack_key(key)
        groups.setdefault(key, []).append((unit, province))
    return groups.items()


def _mission_icon(stack_key):
    domain, mission = stack_key
    return c.AIR_MISSION_ICONS[mission] if domain == "AIR" and mission != "NONE" else None


def _aircraft_box_size(box_size):
    """Return the size of one carried aircraft's box beside a ship's box."""
    width, height = (length * CARRIED_AIRCRAFT_BOX_RATIO for length in box_size)
    return max(8, round(width * UNCOUNTED_BOX_WIDTH / UNIT_BOX_WIDTH)), max(8, round(height))


def _aircraft_column_height(planes, box_size):
    """Return the height of the aircraft column beside one stack."""
    return max(0, len(planes) * (_aircraft_box_size(box_size)[1] + CARRIED_AIRCRAFT_ROW_GAP) - CARRIED_AIRCRAFT_ROW_GAP)


def order_path_start(map_screen, unit, province):
    """Start an aircraft's path at its own box beside its carrier, else at the tile."""
    center = map_screen.carried_aircraft_positions.get(id(unit))
    return province if center is None else {"id": province["id"], "center": center}


def _draw_aircraft_aboard(map_screen, surface, box_rect, planes, province, color, owner, display_scale, alpha=255):
    """Draw each carried aircraft right of its ship, followed by its mission.

    A box is a normal map hitbox, so clicking it selects only that aircraft.
    Its map position is kept for this frame's order arrows.
    """
    cam = map_screen.camera
    stack_keys = _unit_render_index(map_screen).stack_keys
    size = _aircraft_box_size(box_rect.size)
    y = box_rect.centery - _aircraft_column_height(planes, box_rect.size) // 2
    for plane in planes:
        box = unit_box(unit_symbol_name(plane), color, None, False, size, owner=owner)
        if alpha < 255:
            box = box.copy()
            box.set_alpha(alpha)
        rect = pygame.Rect((box_rect.right + AIR_MISSION_GAP, y), size)
        surface.blit(box, rect)
        _draw_stack_badge(surface, rect, _mission_icon(stack_keys[id(plane)]), alpha)
        if alpha == 255:
            _publish_unit_stack_hitbox(map_screen, surface, rect, province, [plane], owner, display_scale)
        # Reverse queries.world_to_screen. A looped map can draw this box one map width away.
        map_x = queries.get_wrapped_x(province["center"][0], rect.centerx / cam.zoom + cam.pos.x,
                                      map_screen.world.map_w, map_screen.world.loop_map)
        map_y = (rect.centery - map_screen.top_ui_height) / (cam.zoom * cam.tilt_factor) + cam.pos.y
        map_screen.carried_aircraft_positions[id(plane)] = map_x, map_y
        y += size[1] + CARRIED_AIRCRAFT_ROW_GAP


def _draw_stack_badge(surface, box_rect, icon_name, alpha=255):
    """Draw a transparent badge image with the same size rule as army emblems."""
    if icon_name is None:
        return
    size = _army_emblem_size(box_rect.height)
    icon = symbol_loader.get_symbol(icon_name, 1, style="classic", fit_size=(size, size))
    def build():
        badge = pygame.Surface((size, size), pygame.SRCALPHA)
        if icon is not None:
            badge.blit(icon, icon.get_rect(center=badge.get_rect().center))
        return badge
    badge = _cache_box(("stack-badge", icon_name, size, icon), build)
    if alpha < 255:
        badge = badge.copy()
        badge.set_alpha(alpha)
    rect = badge.get_rect(midleft=(box_rect.right + AIR_MISSION_GAP, box_rect.centery))
    surface.blit(badge, rect)


def _space_compact_groups(groups):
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


def _cache_box(key, build):
    box = UNIT_BOXES.get(key)
    if box is None:
        box = build()
        if len(UNIT_BOXES) >= UNIT_BOX_CACHE_LIMIT:
            UNIT_BOXES.clear()
        UNIT_BOXES[key] = box
    return box


#: The border + colorized symbol art for one (unit type, nation color,
#: inverted) combination, before the per-turn unit count is drawn on top.
#: Unlike UNIT_BOXES this key excludes `count` and `size` -- a stack's count
#: changes almost every turn on an active front, which used to invalidate the
#: whole box (colorize the symbol, draw the border, fit it to width) even
#: though none of that actually depends on how many units are in the stack.
#: This stays a near-permanent cache instead of being rebuilt every turn.
_BOX_TEMPLATES = {}
_BOX_TEMPLATE_CACHE_LIMIT = 500


def _get_box_template(symbol_name, border_color, inverted, owner=None, counted=True):
    key = (symbol_name, tuple(border_color), inverted, c.UNIT_ART_STYLE, owner, counted)
    cached = _BOX_TEMPLATES.get(key)
    if cached is not None:
        return cached

    internal_w = UNIT_BOX_WIDTH if counted else UNCOUNTED_BOX_WIDTH
    internal_h = UNIT_BOX_HEIGHT
    box_surf = pygame.Surface((internal_w, internal_h), pygame.SRCALPHA)

    if inverted:
        box_surf.fill(c.COLOR_WHITE)
        pygame.draw.rect(box_surf, c.COLOR_BLACK, box_surf.get_rect(), 4)
        symbol = (symbol_loader.get_symbol(symbol_name, 2.5, color=c.COLOR_BLACK, country=owner)
                  if symbol_name else None)
    else:
        box_surf.fill(UNIT_BOX_BG_COLOR)
        pygame.draw.rect(box_surf, border_color, box_surf.get_rect(), 4)
        symbol = (symbol_loader.get_symbol(symbol_name, 2.5, color=border_color, country=owner)
                  if symbol_name else None)

    text_x = 10
    if symbol:
        # Constrain the symbol itself if it's too wide
        max_sym_w = int(UNIT_BOX_WIDTH * 0.6) # Limit symbol to 60% of the full box width
        if symbol.get_width() > max_sym_w:
            ratio = max_sym_w / symbol.get_width()
            new_h = max(1, int(symbol.get_height() * ratio))
            symbol = pygame.transform.smoothscale(symbol, (max_sym_w, new_h))

        sym_rect = (symbol.get_rect(midleft=(8, internal_h // 2)) if counted
                    else symbol.get_rect(center=box_surf.get_rect().center))
        box_surf.blit(symbol, sym_rect)
        text_x = sym_rect.right + 8
    if len(_BOX_TEMPLATES) >= _BOX_TEMPLATE_CACHE_LIMIT:
        _BOX_TEMPLATES.clear()
    result = (box_surf, text_x)
    _BOX_TEMPLATES[key] = result
    return result


def unit_box(symbol_name, border_color, count, inverted, size, owner=None):
    """One nation's box: its color, the unit it leads with, and how many.

    A `count` of None draws a narrower box without a number, for a single unit.

    Drawn at UNIT_BOX_WIDTH x UNIT_BOX_HEIGHT and supersampled down to `size`,
    which is what keeps it crisp at any zoom. `inverted` is the tactical-mode
    player's own division, drawn black on white so they can find themselves.
    `owner` is the stack's nation id, so a style with nation-specific art
    (see symbol_loader.py) draws the right one.
    """
    def build():
        internal_h = UNIT_BOX_HEIGHT
        internal_w = UNIT_BOX_WIDTH
        template, text_x = _get_box_template(symbol_name, border_color, inverted, owner, count is not None)
        if count is None:
            return pygame.transform.smoothscale(template, size)
        box_surf = template.copy()

        if inverted:
            text_color = c.COLOR_BLACK
            shadow_color = c.COLOR_WHITE
        else:
            text_color = UNIT_BOX_TEXT_COLOR
            shadow_color = c.COLOR_BLACK

        # Draw Unit Count Text
        font = fonts.get("button")
        count_str = str(count)
        count_txt = font.render(count_str, True, text_color)
        shadow_txt = font.render(count_str, True, shadow_color)

        # --- TEXT COMPRESSION FIX (UNIFORM SCALE) ---
        # Ensure we never pass a 0 or negative width to smoothscale
        max_text_w = max(1, internal_w - text_x - 6)

        # If the text is wider than the space we have, scale it down uniformly to fit
        if count_txt.get_width() > max_text_w:
            scale_ratio = max_text_w / count_txt.get_width()
            new_w = int(max_text_w)
            new_h = max(1, int(count_txt.get_height() * scale_ratio))
            count_txt = pygame.transform.smoothscale(count_txt, (new_w, new_h))
            shadow_txt = pygame.transform.smoothscale(shadow_txt, (new_w, new_h))

        txt_y = (internal_h // 2) - (count_txt.get_height() // 2)
        box_surf.blit(shadow_txt, (text_x + 2, txt_y + 2))
        box_surf.blit(count_txt, (text_x, txt_y))

        # Supersampling/Anti-aliasing final stretch down
        return pygame.transform.smoothscale(box_surf, size)

    return _cache_box((symbol_name, tuple(border_color), count, inverted, size,
                       c.UNIT_ART_STYLE, owner), build)


def unknown_box(size):
    """The box a tile gets under partial vision: somebody is there, no more."""
    def build():
        internal_w = UNIT_BOX_WIDTH
        internal_h = UNIT_BOX_HEIGHT
        box_surf = pygame.Surface((internal_w, internal_h), pygame.SRCALPHA)
        box_surf.fill(UNIT_BOX_BG_COLOR)
        pygame.draw.rect(box_surf, (150, 150, 150), box_surf.get_rect(), 4)

        font = fonts.get("button")
        txt = font.render("?", True, UNIT_BOX_TEXT_COLOR)
        box_surf.blit(txt, txt.get_rect(center=(internal_w // 2, internal_h // 2)))

        return pygame.transform.smoothscale(box_surf, size)

    return _cache_box(("?", (), 0, False, size), build)


def _army_band_width(scaled_width):
    return max(2, min(5, round(scaled_width * 0.1)))


def _army_emblem_size(scaled_height):
    return max(ARMY_EMBLEM_MIN_SIZE, min(ARMY_EMBLEM_MAX_SIZE,
               round(scaled_height * ARMY_EMBLEM_HEIGHT_RATIO)))


def draw_army_unit_bands(surface, owner_units, owner, player_country, nation_data,
                          box_rect, scaled_width, army=None):
    """Draw a local army-color marker beside a stack.

    A grouped stack supplies ``army`` and therefore gets one solid marker;
    the per-unit fallback retains the helper's behavior for any older caller.
    Neither form reveals organization information for another country.
    Returns the left edge reserved for any further stack-side indicators.
    """
    commanded_units = [unit for unit in owner_units if unit.get("owner") == owner
                       and queries.unit_command_country(unit, nation_data) == player_country]
    if not commanded_units:
        return box_rect.left
    colors = ([tuple(queries.normalize_army_symbol_color(army.get("symbol_color")))]
              if army is not None else
              [queries.army_color_for_unit(unit, nation_data) for unit in commanded_units])
    colors = [color for color in colors if color is not None]
    if not colors:
        return box_rect.left

    band_width = _army_band_width(scaled_width)
    band_left = box_rect.left - ARMY_UNIT_BAND_GAP - band_width
    for index, color in enumerate(colors):
        top = box_rect.top + round(index * box_rect.height / len(colors))
        bottom = box_rect.top + round((index + 1) * box_rect.height / len(colors))
        pygame.draw.rect(surface, color, (band_left, top, band_width,
                                          max(1, bottom - top)))
    return band_left


def army_emblem_surface(army, size):
    """Return an army's oriented emblem at ``size``, or ``None`` when blank."""
    if army is None or not (army.get("symbol") or army.get("custom_symbol")):
        return None

    custom_symbol = army.get("custom_symbol")
    if custom_symbol:
        color = tuple(queries.normalize_army_symbol_color(
            army.get("symbol_color", c.DEFAULT_ARMY_SYMBOL_COLOR)))
        badge = symbol_loader.get_custom_army_symbol(custom_symbol, size, color)
    else:
        key = f"{c.ARMY_SYMBOL_KEY_PREFIX}{army['symbol']}"
        native_size = symbol_loader.get_native_size(key, style="classic")
        if not native_size:
            return None
        zoom = (size * 2) / max(native_size)
        badge = symbol_loader.get_symbol(
            key, zoom,
            color=tuple(army.get("symbol_color", c.DEFAULT_ARMY_SYMBOL_COLOR)),
            style="classic")
    if not badge:
        return None
    rotation = queries.normalize_army_symbol_rotation(army.get("symbol_rotation"))
    flipped = queries.normalize_army_symbol_flipped(army.get("symbol_flipped"))
    return symbol_loader.orient_army_symbol(badge, rotation, flipped)


def draw_army_emblem(surface, army, box_rect, indicator_left, scaled_height):
    """Draw an organized stack's one large identifying emblem, if it has one."""
    badge_size = _army_emblem_size(scaled_height)
    badge = army_emblem_surface(army, badge_size)
    if not badge:
        return
    center = (indicator_left - ARMY_EMBLEM_GAP - badge.get_width() // 2,
              box_rect.centery)
    surface.blit(badge, badge.get_rect(center=center))


def unit_symbol_name(unit):
    """Return the map-art name for a unit, including dynamic transports."""
    unit_type = unit.get("type", "")
    if unit_type.startswith("Convoy"):
        return "Convoy"
    if unit_type.startswith("Truck"):
        return "Truck"
    return unit_type


def compact_army_group_icon(army, best_unit, owner_color, owner, size, count,
                            zoom=ARMY_GROUP_ICON_MAX_ZOOM):
    """Return a larger circular formation marker with its icon and count."""
    if isinstance(size, tuple):
        box_size = size
    else:
        box_size = (round(size * UNIT_BOX_WIDTH / UNIT_BOX_HEIGHT), size)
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
    key = ("compact-group", army_signature, unit_symbol_name(best_unit),
           tuple(owner_color), owner, count, diameter, c.UNIT_ART_STYLE)

    def build():
        marker = pygame.Surface((diameter, diameter), pygame.SRCALPHA)
        center = (diameter // 2, diameter // 2)
        radius = max(1, diameter // 2 - 1)
        pygame.draw.circle(marker, UNIT_BOX_BG_COLOR, center, radius)
        pygame.draw.circle(marker, owner_color, center, radius,
                           max(1, round(diameter * 0.08)))

        has_authored_emblem = bool(army and (army.get("symbol")
                                               or army.get("custom_symbol")))
        formation_icon = army_emblem_surface(army, max(8, round(diameter * 0.58)))
        if formation_icon is None and not has_authored_emblem:
            formation_icon = symbol_loader.get_symbol(
                unit_symbol_name(best_unit), 2.5, color=owner_color, country=owner)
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
        count_text = font.render(str(count), True, UNIT_BOX_TEXT_COLOR)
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

    return _cache_box(key, build)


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
    unit_index = _unit_render_index(map_screen)
    live_by_id = {
        unit.get("unit_id"): (unit, province)
        for unit, province in unit_index.records
        if queries.unit_command_country(unit, map_screen.world.nation_data) == player_country
        and isinstance(unit.get("unit_id"), str)
    }
    scaled_w, scaled_h, _display_scale = unit_box_size(map_screen)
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
        for stack_key, domain_records in _split_display_records(records, unit_index, include_missions=False):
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
    _space_compact_groups(groups)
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
    unit_index = _unit_render_index(map_screen)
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
    scaled_w, scaled_h, _display_scale = unit_box_size(map_screen)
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
    _space_compact_groups(groups)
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
    unit_index = _unit_render_index(map_screen)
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


def _publish_unit_stack_hitbox(map_screen, surface, rect, province, units, owner,
                               display_scale):
    """Publish and highlight one rendered unit stack or compact army marker."""
    hover_hitbox = {"rect": pygame.Rect(rect), "province": province,
                    "units": list(units)}
    map_screen.unit_hover_hitboxes.append(hover_hitbox)
    hovered_stack = map_screen.hovered_unit_stack
    if (hovered_stack and hovered_stack.get("province") is province
            and {id(unit) for unit in hovered_stack.get("units", [])}
            == {id(unit) for unit in units}):
        pygame.draw.rect(surface, (130, 220, 255), rect.inflate(4, 4),
                         max(2, int(2 * display_scale)), border_radius=3)

    player = map_screen.session.player_country
    commandable = [unit for unit in units if queries.unit_command_country(unit, map_screen.world.nation_data) == player]
    if not commandable:
        return
    map_screen.unit_stack_hitboxes.append({"rect": pygame.Rect(rect),
                                            "province": province,
                                            "units": commandable})
    is_selected = map_screen.is_unit_selected
    if any(is_selected(unit) for unit in units):
        pygame.draw.rect(surface, c.COLOR_GOLD_HIGHLIGHT, rect.inflate(4, 4),
                         max(2, int(2 * display_scale)), border_radius=3)

    # Right-drag selection is a preview, not a second selection state.
    drag = map_screen.unit_selection_drag
    if drag:
        drag_rect = pygame.Rect(
            drag["start"],
            (drag["current"][0] - drag["start"][0],
             drag["current"][1] - drag["start"][1]))
        drag_rect.normalize()
        if drag_rect.colliderect(rect):
            pygame.draw.rect(surface, (110, 255, 170), rect.inflate(7, 7),
                             max(2, int(2 * display_scale)), border_radius=4)


def draw_compact_army_groups(map_screen, surface, groups):
    """Draw strategic army markers at the average positions of their units."""
    _scaled_w, _scaled_h, display_scale = unit_box_size(map_screen)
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
            if not (-CULL_MARGIN < sx < surface.get_width() + CULL_MARGIN
                    and -CULL_MARGIN < sy < surface.get_height() + CULL_MARGIN):
                continue
            rect = icon.get_rect(center=(int(sx), int(sy)))
            surface.blit(icon, rect)
            _publish_unit_stack_hitbox(
                map_screen, surface, rect, group["province"], group["units"],
                map_screen.session.player_country, display_scale)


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
            if (-CULL_MARGIN < sx < surface.get_width() + CULL_MARGIN
                    and -CULL_MARGIN < sy < surface.get_height() + CULL_MARGIN):
                draw_unit_icon(map_screen, surface, int(sx), int(sy),
                               records[0]["province"], units=[record["unit"] for record in records],
                               units_are_visible=True)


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
        allowed = _unit_render_index(map_screen).view_unit_object_ids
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
    if is_partial and uses_compact_army_icons(map_screen):
        return

    scaled_w, scaled_h, display_scale = unit_box_size(map_screen)
    compact = uses_compact_army_icons(map_screen)

    if is_partial:
        final_surf = unknown_box((scaled_w, scaled_h))
        if alpha < 255:
            final_surf = final_surf.copy()
            final_surf.set_alpha(alpha)
        surface.blit(final_surf, final_surf.get_rect(center=(sx, int(sy))))
        return

    # Keep each owner's colors and split the divisions the player commands by army.
    nation_data = map_screen.world.nation_data
    player = map_screen.session.player_country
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
    is_selected = map_screen.is_unit_selected
    unit_index = _unit_render_index(map_screen)
    split_stacks = []
    for owner, army, stack_units in unit_stacks:
        # During tactical play only the player's one division is drawn apart;
        # every other division stays in its normal stack. Before play starts
        # (selection_mode) the unit picker needs the normal stacks unchanged.
        if map_screen.session.tactical_mode and not map_screen.session.selection_mode:
            if any(unit is map_screen.session.player_unit for unit in stack_units):
                split_stacks.append((owner, army, [map_screen.session.player_unit]))
                stack_units = [unit for unit in stack_units
                               if unit is not map_screen.session.player_unit]
                if not stack_units:
                    continue
        for _key, records in _split_display_records(((unit, province) for unit in stack_units),
                                                    unit_index, include_missions=not compact):
            selected_units = [unit for unit, _province in records if is_selected(unit)]
            unselected_units = [unit for unit, _province in records if not is_selected(unit)]
            if selected_units:
                split_stacks.append((owner, army, selected_units))
            if unselected_units:
                split_stacks.append((owner, army, unselected_units))
    unit_stacks = split_stacks

    gap = max(2, int(4 * display_scale)) # Spacing between stacked boxes
    row_height = max(scaled_h, _army_emblem_size(scaled_h)) if not compact and any(
        _mission_icon(unit_index.stack_keys[id(members[0])])
        for _owner, _army, members in unit_stacks) else scaled_h

    # Sort selected stacks above their unselected neighbours, while keeping a
    # tactical player's one controllable division above everything else.
    is_tactical = map_screen.session.tactical_mode
    player_unit = map_screen.session.player_unit
    
    def get_stack_sort_weight(stack):
        _owner, _army, owner_units = stack
        if is_tactical and any(u is player_unit for u in owner_units):
            return (2, 0)
        return (1 if any(is_selected(unit) for unit in owner_units) else 0,
                sum(u.get("health", 0) for u in owner_units))

    sorted_stacks = sorted(unit_stacks, key=get_stack_sort_weight, reverse=True)

    # 2. Calculate the vertical offset to perfectly center the entire stack over the province
    aircraft_aboard = [[] if compact else [plane for unit in members for plane in unit.get("carrier_aircraft", ())]
                       for _owner, _army, members in sorted_stacks]
    row_heights = [max(row_height, _aircraft_column_height(planes, (scaled_w, scaled_h))) for planes in aircraft_aboard]
    total_stack_height = sum(row_heights) + gap * (len(row_heights) - 1)

    # Start drawing from the top of the stack and move down.
    row_top = sy - (total_stack_height // 2)

    for (owner, army, owner_units), carried, height in zip(sorted_stacks, aircraft_aboard, row_heights):
        current_sy = row_top + height // 2
        # Move the offset down for the next owner's box in the stack.
        row_top += height + gap
        
        if is_tactical and any(u is player_unit for u in owner_units):
            best_unit = player_unit
        else:
            best_unit = queries.get_best_unit_by_defense_then_attack_then_speed(owner_units)
        
        if not best_unit:
            continue

        unit_count = len(owner_units)
        owner_color = map_screen.nation_colors.get(owner, country_io.DEFAULT_NATION_COLOR)

        # --- TACTICAL MODE INVERSION ---
        is_player_tactical = map_screen.session.tactical_mode and map_screen.session.player_unit is best_unit

        final_surf = unit_box(unit_symbol_name(best_unit), owner_color, unit_count,
                              is_player_tactical, (scaled_w, scaled_h), owner=owner)
        rect = final_surf.get_rect(center=(sx, int(current_sy)))
        if alpha < 255:
            icon_surface = pygame.Surface(final_surf.get_size(), pygame.SRCALPHA)
            local_rect = final_surf.get_rect()
            icon_surface.blit(final_surf, local_rect)
            indicator_left = draw_army_unit_bands(
                icon_surface, owner_units, owner, map_screen.session.player_country,
                map_screen.world.nation_data, local_rect, scaled_w, army=army)
            draw_army_emblem(icon_surface, army, local_rect, indicator_left, scaled_h)
            icon_surface.set_alpha(alpha)
            surface.blit(icon_surface, rect)
        else:
            surface.blit(final_surf, rect)
            indicator_left = draw_army_unit_bands(
                surface, owner_units, owner, map_screen.session.player_country,
                map_screen.world.nation_data, rect, scaled_w, army=army)
            draw_army_emblem(surface, army, rect, indicator_left, scaled_h)

        if not compact:
            _draw_stack_badge(surface, rect, _mission_icon(unit_index.stack_keys[id(best_unit)]), alpha)
            _draw_aircraft_aboard(map_screen, surface, rect, carried, province, owner_color, owner, display_scale, alpha)

        # Only visible, rendered owner stacks publish a hitbox.  The event
        # layer additionally checks authority before selecting, but never
        # publishing a hidden stack here prevents fog-of-war leakage.
        if alpha == 255:
            _publish_unit_stack_hitbox(map_screen, surface, rect, province,
                                       owner_units, owner, display_scale)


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
