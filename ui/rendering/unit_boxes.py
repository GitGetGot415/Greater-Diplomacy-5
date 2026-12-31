"""The unit boxes on the map, with their badges, army emblems, and carried aircraft."""

import pygame
import data.constants as c
from data import queries
from ui.rendering import symbol_loader, unit_render_index
from ui.rendering.font_manager import fonts


UNIT_BOX_WIDTH = 80
UNIT_BOX_HEIGHT = 40
UNCOUNTED_BOX_WIDTH = 64 # Width of a box that shows one unit without a number
UNIT_BOX_BG_COLOR = (80, 80, 80, 200)
UNIT_BOX_TEXT_COLOR = c.COLOR_WHITE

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


def unit_box_size(map_screen):
    """The on-screen size of one unit box at the current zoom and tilt."""
    # Dampened Scaling rules
    display_scale = 0.25 + (map_screen.camera.zoom * 0.12)
    scaled_w = max(20, int(UNIT_BOX_WIDTH * display_scale))
    scaled_h = max(8, int(UNIT_BOX_HEIGHT * display_scale))
    if map_screen.camera.tilt_factor < 0.99 and c.APPLY_TILT_TO_OVERLAYS:
        scaled_h = max(8, int(scaled_h * map_screen.camera.tilt_factor))
    return scaled_w, scaled_h, display_scale


def mission_icon(stack_key):
    domain, mission = stack_key
    return c.AIR_MISSION_ICONS[mission] if domain == "AIR" and mission != "NONE" else None


def _aircraft_box_size(box_size):
    """Return the size of one carried aircraft's box beside a ship's box."""
    width, height = (length * CARRIED_AIRCRAFT_BOX_RATIO for length in box_size)
    return max(8, round(width * UNCOUNTED_BOX_WIDTH / UNIT_BOX_WIDTH)), max(8, round(height))


def aircraft_column_height(planes, box_size):
    """Return the height of the aircraft column beside one stack."""
    return max(0, len(planes) * (_aircraft_box_size(box_size)[1] + CARRIED_AIRCRAFT_ROW_GAP) - CARRIED_AIRCRAFT_ROW_GAP)


def order_path_start(map_screen, unit, province):
    """Start an aircraft's path at its own box beside its carrier, else at the tile."""
    center = map_screen.carried_aircraft_positions.get(id(unit))
    return province if center is None else {"id": province["id"], "center": center}


def draw_aircraft_aboard(map_screen, surface, box_rect, planes, province, color, owner, display_scale, alpha=255):
    """Draw each carried aircraft right of its ship, followed by its mission.

    A box is a normal map hitbox, so clicking it selects only that aircraft.
    Its map position is kept for this frame's order arrows.
    """
    cam = map_screen.camera
    stack_keys = unit_render_index.index_for(map_screen).stack_keys
    size = _aircraft_box_size(box_rect.size)
    y = box_rect.centery - aircraft_column_height(planes, box_rect.size) // 2
    for plane in planes:
        box = unit_box(unit_symbol_name(plane), color, None, False, size, owner=owner)
        if alpha < 255:
            box = box.copy()
            box.set_alpha(alpha)
        rect = pygame.Rect((box_rect.right + AIR_MISSION_GAP, y), size)
        surface.blit(box, rect)
        draw_stack_badge(surface, rect, mission_icon(stack_keys[id(plane)]), alpha)
        if alpha == 255:
            publish_unit_stack_hitbox(map_screen, surface, rect, province, [plane], owner, display_scale)
        # Reverse queries.world_to_screen. A looped map can draw this box one map width away.
        map_x = queries.get_wrapped_x(province["center"][0], rect.centerx / cam.zoom + cam.pos.x,
                                      map_screen.world.map_w, map_screen.world.loop_map)
        map_y = (rect.centery - map_screen.top_ui_height) / (cam.zoom * cam.tilt_factor) + cam.pos.y
        map_screen.carried_aircraft_positions[id(plane)] = map_x, map_y
        y += size[1] + CARRIED_AIRCRAFT_ROW_GAP


def draw_stack_badge(surface, box_rect, icon_name, alpha=255):
    """Draw a transparent badge image with the same size rule as army emblems."""
    if icon_name is None:
        return
    size = army_emblem_size(box_rect.height)
    icon = symbol_loader.get_symbol(icon_name, 1, style="classic", fit_size=(size, size))
    def build():
        badge = pygame.Surface((size, size), pygame.SRCALPHA)
        if icon is not None:
            badge.blit(icon, icon.get_rect(center=badge.get_rect().center))
        return badge
    badge = cache_box(("stack-badge", icon_name, size, icon), build)
    if alpha < 255:
        badge = badge.copy()
        badge.set_alpha(alpha)
    rect = badge.get_rect(midleft=(box_rect.right + AIR_MISSION_GAP, box_rect.centery))
    surface.blit(badge, rect)


def cache_box(key, build):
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

    return cache_box((symbol_name, tuple(border_color), count, inverted, size,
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

    return cache_box(("?", (), 0, False, size), build)


def _army_band_width(scaled_width):
    return max(2, min(5, round(scaled_width * 0.1)))


def army_emblem_size(scaled_height):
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
    badge_size = army_emblem_size(scaled_height)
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


def publish_unit_stack_hitbox(map_screen, surface, rect, province, units, owner,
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
