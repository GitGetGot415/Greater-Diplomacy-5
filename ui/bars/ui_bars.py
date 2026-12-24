import pygame
import os
import sys
import math
from contextlib import contextmanager
from functools import lru_cache
import data.constants as c
from ui.background_styles import MAP_BAR_STYLES, MAP_CONFIRM_STYLES

from ui.rendering.font_manager import fonts
from ui.widgets import text_utils, ui_elements

PROVINCE_BG_FILE = "Province.png"
# Scrolling checkerboard drawn behind any screen that has no bg_image_path
# (see Screen.draw_checkerboard_background). The on-disk file is a plain
# red template -- it exists only to define the light/dark contrast ratio
# between squares; at runtime it's recolored to match each screen's own
# bg_color instead of being drawn red.
CHECKERBOARD_TEMPLATE_FILE = "Checkerboard.png"

# Yes/No confirmation buttons: size, and horizontal offset from the box centre.
CONFIRM_BTN_SIZE = (100, 40)
CONFIRM_BTN_DX = 130
# Room for the help button on the left of the checkbox.
IRONMAN_PANEL_LEFT_PADDING = 42
# Space above and below the checkbox and its help button.
IRONMAN_PANEL_VERTICAL_PADDING = 5


# Cache the images using a tuple (filename, scale, directory) as the key
_ui_images_cache = {}

# The province-menu artwork is a transparent full-screen PNG. Keep resized
# copies here as well so rendering and map hit-testing consult identical alpha
# pixels without scaling the background again for every mouse event.
_province_menu_background_cache = {}

# Recolored checkerboard tiles, cached by color and gradient strength so each screen only
# pays the generation cost once
_checkerboard_cache = {}
_checkerboard_scroll_clock = None


def checkerboard_scroll_offset():
    """Advance one shared animation phase without jumps when its speed changes."""
    global _checkerboard_scroll_clock
    ticks = pygame.time.get_ticks()
    if _checkerboard_scroll_clock is None:
        offset = ticks * c.CHECKERBOARD_SCROLL_SPEED / 1000.0
    else:
        previous_ticks, offset, previous_speed = _checkerboard_scroll_clock
        offset += max(0, ticks - previous_ticks) * previous_speed / 1000.0
    _checkerboard_scroll_clock = (ticks, offset, c.CHECKERBOARD_SCROLL_SPEED)
    return offset


@lru_cache(maxsize=32)
def scaled_checkerboard_tile(tile, size):
    """Cache checkerboard tiles at the camera's zoom and tilt scale."""
    if size == tile.get_size():
        return tile
    return pygame.transform.scale(tile, size)


@lru_cache(maxsize=32)
def opaque_checkerboard_tile(tile):
    """Apply checkerboard opacity after interpolation, once per background layer."""
    opaque = tile.copy()
    opaque.set_alpha(None)
    return opaque


@lru_cache(maxsize=4)
def checkerboard_canvas(size):
    """Reuse a padded drawing surface for fractional checkerboard movement."""
    return pygame.Surface((size[0] + 2, size[1] + 2), depth=32)


@lru_cache(maxsize=4)
def _checkerboard_blend_buffers(size):
    width, height = size
    # Explicit RGB storage prevents inheritance of macOS display pixel alpha.
    # Full-opacity interpolation can clear that alpha and hide the next overlay.
    return pygame.Surface((width, height + 1), depth=32), pygame.Surface(size, depth=32)


def draw_checkerboard_region(surface, pattern, rect, source_position, opacity):
    """Blend adjacent pixel positions before applying the layer's opacity."""
    if rect.width <= 0 or rect.height <= 0:
        return
    source_x, source_y = source_position
    x, y = math.floor(source_x), math.floor(source_y)
    fraction_x, fraction_y = source_x - x, source_y - y
    horizontal, blended = _checkerboard_blend_buffers(rect.size)
    pattern.set_alpha(None)
    horizontal.set_alpha(None)
    blended.set_alpha(None)
    try:
        horizontal.blit(pattern, (0, 0), (x, y, rect.width, rect.height + 1))
        if fraction_x:
            pattern.set_alpha(round(255 * fraction_x))
            horizontal.blit(pattern, (0, 0), (x + 1, y, rect.width, rect.height + 1))
        blended.blit(horizontal, (0, 0), (0, 0, rect.width, rect.height))
        if fraction_y:
            horizontal.set_alpha(round(255 * fraction_y))
            blended.blit(horizontal, (0, 0), (0, 1, rect.width, rect.height))
        blended.set_alpha(opacity)
        surface.blit(blended, rect.topleft)
    finally:
        pattern.set_alpha(opacity)

# ==========================================
# UNIFIED UI HELPERS
# ==========================================

def calculate_scroll_snap(mouse_y, max_scroll, track_y, view_h):
    """Standardized math for dragging scrollbars."""
    if max_scroll >= 0: return 0
    handle_h = max(30, int(view_h * (view_h / max(1, view_h - max_scroll))))
    rel_y = mouse_y - track_y - (handle_h / 2)
    max_y = view_h - handle_h
    ratio = max(0.0, min(1.0, rel_y / max(1, max_y)))
    return ratio * max_scroll

def get_standard_scrollbar_rects(scroll_y, max_scroll, track_x, track_y, view_h, width=15):
    """Shared scrollbar geometry for drawing and input, including before first draw."""
    if max_scroll >= 0:
        return None, None
    track_rect = pygame.Rect(track_x, track_y, width, view_h)
    
    ratio = scroll_y / max_scroll
    handle_h = max(30, int(view_h * (view_h / (view_h - max_scroll))))
    handle_y = track_y + ratio * (view_h - handle_h)
    
    handle_rect = pygame.Rect(track_x, handle_y, width, handle_h)
    return track_rect, handle_rect


def draw_standard_scrollbar(surface, scroll_y, max_scroll, track_x, track_y, view_h, width=15):
    """Standardized scrollbar rendering to eliminate visual duplication across screens."""
    track_rect, handle_rect = get_standard_scrollbar_rects(
        scroll_y, max_scroll, track_x, track_y, view_h, width)
    if track_rect is not None:
        ui_elements.draw_slider(surface, track_rect, handle_rect)
    return track_rect, handle_rect

def calculate_scroll_snap_horizontal(mouse_x, min_value, max_value, track_x, track_w):
    """Horizontal counterpart to calculate_scroll_snap. Unlike the vertical
    version's fixed 0..max_scroll convention, min_value/max_value are passed
    explicitly so callers with their own signed scroll ranges (e.g. a
    timeline that can scroll both earlier and later than its start) can
    reuse the same drag-to-position math."""
    if max_value <= min_value: return min_value
    span = max_value - min_value
    handle_w = max(30, int(track_w * (track_w / (track_w + span))))
    rel_x = mouse_x - track_x - (handle_w / 2)
    max_x = track_w - handle_w
    ratio = max(0.0, min(1.0, rel_x / max(1, max_x)))
    return min_value + ratio * span

def draw_standard_scrollbar_horizontal(surface, value, min_value, max_value, track_x, track_y, track_w, height=15):
    """Horizontal counterpart to draw_standard_scrollbar -- see
    calculate_scroll_snap_horizontal for why the range is passed explicitly
    instead of assuming 0..max_scroll."""
    if max_value <= min_value:
        return None, None
    track_rect = pygame.Rect(track_x, track_y, track_w, height)

    span = max_value - min_value
    handle_w = max(30, int(track_w * (track_w / (track_w + span))))
    ratio = (value - min_value) / span
    handle_x = track_x + ratio * (track_w - handle_w)

    handle_rect = pygame.Rect(handle_x, track_y, handle_w, height)
    ui_elements.draw_slider(surface, track_rect, handle_rect)

    return track_rect, handle_rect

@contextmanager
def clip_scroll_region(surface, rect, line_color=(90, 90, 100), draw_top=True, draw_bottom=True):
    """Standard boundary for every scrollable region: real set_clip cropping.

    Replaces the old mix of "just don't draw rows past a pixel threshold"
    (which pops a whole row in/out at once) and each screen hand-rolling its
    own set_clip + border. `line_color`/`draw_top`/`draw_bottom` are accepted
    for backward compatibility with existing call sites but are otherwise
    unused -- the boundary is communicated by the scrollbar handle alone.

    Usage: `with ui_bars.clip_scroll_region(surface, rect, draw_top=..., draw_bottom=...): ...draw rows...`
    """
    old_clip = surface.get_clip()
    surface.set_clip(rect)
    try:
        yield
    finally:
        surface.set_clip(old_clip)

def draw_fullscreen_overlay(surface, alpha=180):
    """Draws a semi-transparent black overlay across the entire screen."""
    overlay = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT), pygame.SRCALPHA)
    overlay.fill((0, 0, 0, alpha))
    surface.blit(overlay, (0, 0))

def draw_modal_box(surface, rect, bg_color=(40, 40, 50), border_color=(100, 150, 255), border_width=2,
                   *, gradient_strength=1.0):
    """Draws a standardized modal background box with a border."""
    ui_elements.draw_pixel_panel(surface, rect, bg_color, border_color,
                                 border_width=border_width, gradient_strength=gradient_strength)

def draw_translucent_panel(surface, rect, rgba, border_color=None, border_width=2, radius=0):
    """A panel with an alpha fill -- the map-layered HUD boxes.

    draw_modal_box takes the same 4-tuple path, but six panels were building the
    SRCALPHA surface by hand because they also wanted a corner radius or no
    border at all. This is that variant, kept separate so neither call site has
    to pass arguments it doesn't use.
    """
    surface.blit(_translucent_panel_surface(rect.size, tuple(rgba), radius), rect.topleft)
    if border_color:
        pygame.draw.rect(surface, border_color, rect, border_width, border_radius=radius)


@lru_cache(maxsize=64)
def _translucent_panel_surface(size, rgba, radius):
    panel_surf = pygame.Surface(size, pygame.SRCALPHA)
    if radius:
        pygame.draw.rect(panel_surf, rgba, panel_surf.get_rect(), border_radius=radius)
    else:
        panel_surf.fill(rgba)
    return panel_surf


def draw_confirm_prompt(surface, box_rect, question, subtitle=None,
                        yes_label="CONFIRM", no_label="CANCEL",
                        yes_color=(0, 150, 0), no_color=(150, 0, 0),
                        overlay_alpha=180, hover=False,
                        bg=(40, 40, 40), border=(200, 200, 200), border_width=2,
                        gradient_strength=1.0, icon=None):
    """Draws a yes/no prompt in `box_rect` and returns its two button rects.

    For the confirmations the map draws as a render layer rather than as a
    screen -- picking a country, quitting to the menu -- so that they can keep
    gating map input through their own flags instead of going on the modal
    stack. Both carried their own copy of the dim / box / question / two
    buttons sequence, in different geometry.

    The returned rects are what the click handler must hit-test. Publishing
    them is the point: re-deriving the same buttons somewhere else is how the
    quit dialog ended up drawn and clicked in two different coordinate frames.

    `overlay_alpha` stays a parameter because the country picker deliberately
    dims less -- you are meant to keep seeing the map you are choosing from.
    """

    draw_fullscreen_overlay(surface, overlay_alpha)
    draw_modal_box(surface, box_rect, bg_color=bg, border_color=border, border_width=border_width,
                   gradient_strength=gradient_strength)

    if icon is not None:
        icon_rect = icon.get_rect(midtop=(box_rect.centerx, box_rect.y + 18))
        surface.blit(icon, icon_rect)
        pygame.draw.rect(surface, c.UI_TEXT_LIGHT, icon_rect, 1)
        question_y = icon_rect.bottom + 24
        subtitle_y = question_y + 32
        btn_y = box_rect.bottom - 65
    else:
        question_y = box_rect.y + 50
        subtitle_y = box_rect.y + 85
        btn_y = box_rect.bottom - 70

    max_text_width = max(40, box_rect.width - 32)
    font = fonts.get("heading2")
    head = font.render(text_utils.fit_text(question, font, max_text_width), True, c.COLOR_WHITE)
    surface.blit(head, head.get_rect(center=(box_rect.centerx, question_y)))
    if subtitle:
        sub_font = fonts.get("normal")
        sub = sub_font.render(text_utils.fit_text(subtitle, sub_font, max_text_width), True, c.UI_TEXT_LIGHT)
        surface.blit(sub, sub.get_rect(center=(box_rect.centerx, subtitle_y)))

    btn_w, btn_h = CONFIRM_BTN_SIZE
    yes_rect = pygame.Rect(box_rect.centerx - CONFIRM_BTN_DX, btn_y, btn_w, btn_h)
    no_rect = pygame.Rect(box_rect.centerx + 30, btn_y, btn_w, btn_h)

    mouse_pos = pygame.mouse.get_pos()
    btn_font = fonts.get("button")
    for rect, label, color in ((yes_rect, yes_label, yes_color), (no_rect, no_label, no_color)):
        # `hover` dims the button until the cursor is on it, which is the
        # quit dialog's existing feedback; the picker had none.
        shade = tuple(max(0, ch - 50) for ch in color) if hover and not rect.collidepoint(mouse_pos) else color
        ui_elements.draw_pixel_button(surface, rect, shade, hover_color=color)
        text = btn_font.render(label, True, c.COLOR_WHITE)
        surface.blit(text, text.get_rect(center=rect.center))

    return yes_rect, no_rect


# Space kept on each side of a panel title. A longer title ends in an ellipsis.
PANEL_TITLE_MARGIN = 16


def draw_panel_frame(surface, rect, title=None, bg=None, border=None, border_width=3,
                     title_dy=None, font_preset="heading2", gradient_strength=1.0):
    """The standard modal panel: filled box, border, and a centred title.

    Every modal screen repeated this same three-step sequence with its own
    slightly different colors and title offset. Defaults come from the shared
    palette so they all land on one look; the arguments stay for the screens
    that genuinely need something else.
    """
    draw_modal_box(surface, rect,
                   bg_color=c.MODAL_BG if bg is None else bg,
                   border_color=c.MODAL_BORDER if border is None else border,
                   border_width=border_width, gradient_strength=gradient_strength)
    if title:
        dy = c.MODAL_TITLE_Y_OFFSET if title_dy is None else title_dy
        fitted = text_utils.fit_text(title, fonts.get(font_preset), rect.width - 2 * PANEL_TITLE_MARGIN)
        return draw_centered_title(surface, fitted, rect.y + dy, font_preset, center_x=rect.centerx)
    return None


def draw_screen_panel(surface, screen, title):
    """Draws a screen's panel from its panel_rect and PANEL_* and TITLE_* settings.

    ModalScreen and MapOverlayScreen declare the same settings.
    """
    style = screen.PANEL_STYLE
    return draw_panel_frame(surface, screen.panel_rect, title,
                            bg=style["color"] if style else screen.PANEL_BG, border=screen.PANEL_BORDER,
                            border_width=screen.PANEL_BORDER_WIDTH,
                            title_dy=screen.TITLE_Y_OFFSET,
                            font_preset=screen.TITLE_PRESET,
                            gradient_strength=style["gradient_strength"] if style else 1.0)


def set_display_mode(size, flags=0):
    """Create an opaque display surface for the game and standalone tools."""
    if sys.platform == "darwin":
        # The default Metal window surface on macOS has an alpha channel.
        # Most blits set that alpha to zero. Later blits with set_alpha, and
        # copies of the display, then read that zero as transparent: faded
        # icons draw at full strength, and text and bubble corners turn black.
        # The OpenGL window surface has no alpha channel, as on Windows.
        os.environ.setdefault("SDL_FRAMEBUFFER_ACCELERATION", "opengl")
    surface = pygame.display.set_mode(size, flags)
    # If the window surface still has an alpha channel, do not blend onto it.
    # Zero destination alpha can turn text into white rectangles.
    surface.set_alpha(None)
    return surface


def acquire_surface(size=None, caption=None):
    """Returns (surface, owns_display), creating a window only when none exists.

    Used by the standalone paths -- the dev tools in scripts/editors and
    scripts/maps run outside the game's main loop, with no display up yet.
    """
    surface = pygame.display.get_surface()
    if surface is not None:
        return surface, False

    if not pygame.get_init():
        pygame.init()
    surface = set_display_mode(size or (c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
    if caption:
        pygame.display.set_caption(caption)
    return surface, True


def release_surface(owns_display):
    """Tears down a display acquire_surface created, and only that one."""
    if owns_display:
        pygame.display.quit()


def draw_centered_title(surface, text, y_pos, font_preset="heading1", color=c.COLOR_WHITE, shadow=False,
                        center_x=None):
    """Draws title text centered on the screen, or on center_x when given."""
    title_font = fonts.get(font_preset)
    title_surf = title_font.render(text, True, color)
    x_pos = (c.SCREEN_WIDTH // 2 if center_x is None else center_x) - title_surf.get_width() // 2
    if shadow:
        surface.blit(title_font.render(text, True, c.COLOR_BLACK), (x_pos + 1, y_pos + 1))
    rect = title_surf.get_rect(topleft=(x_pos, y_pos))
    surface.blit(title_surf, rect)
    return rect

# ==========================================
# CACHE & DRAWING
# ==========================================

def get_ui_image(filename, scale=1.0, directory=c.ASSETS_DIR):
    cache_key = (filename, scale, directory)
    
    if cache_key not in _ui_images_cache:
        try:
            # Load the original image (Change .convert() to .convert_alpha())
            img = pygame.image.load(os.path.join(directory, filename)).convert_alpha()
            
            # Apply scaling if the scale multiplier is not exactly 1.0
            if scale != 1.0:
                new_w = max(1, int(img.get_width() * scale))
                new_h = max(1, int(img.get_height() * scale))
                img = pygame.transform.scale(img, (new_w, new_h))
                
            _ui_images_cache[cache_key] = img
            
        except FileNotFoundError:
            print(f"Warning: {directory}/{filename} not found. Using fallback.")
            fallback = pygame.Surface((64, 64))
            fallback.fill((40, 40, 40))
            _ui_images_cache[cache_key] = fallback
            
    return _ui_images_cache[cache_key]


def get_province_menu_background(size):
    """Return the province-menu art at ``size`` for drawing and input masks."""
    size = tuple(size)
    if size not in _province_menu_background_cache:
        background = get_ui_image(PROVINCE_BG_FILE, directory=c.BACKGROUNDS_DIR)
        if background.get_size() != size:
            background = pygame.transform.scale(background, size)
        _province_menu_background_cache[size] = background
    return _province_menu_background_cache[size]


def province_menu_occludes_map_position(position, size):
    """Whether an opaque province-menu pixel covers a map click position."""
    background = get_province_menu_background(size)
    x, y = position
    if not background.get_rect().collidepoint(x, y):
        return True
    return background.get_at((x, y)).a > 0

def get_checkerboard_tile(base_color):
    """Builds (and caches) a checkerboard tile tinted to base_color.

    The on-disk template (CHECKERBOARD_TEMPLATE_FILE) is plain red -- it's
    only sampled to learn the brightness ratio between its two squares and
    its seam line versus its base square. Those ratios are then applied to
    base_color via uniform per-channel scaling, which changes value without
    touching hue, so every screen gets a checkerboard in its own bg_color
    rather than the template's literal red.

    base_color is quantized before use so callers with a continuously
    changing color (the Map screen's zoom-driven ocean tint) can't grow the
    cache without bound -- a couple of shades of visual precision buys an
    always-small cache.
    """
    quantized = tuple(min(255, max(0, round(ch / 4) * 4)) for ch in base_color)
    gradient_strength = c.CHECKERBOARD_GRADIENT_STRENGTH
    cache_key = (quantized, gradient_strength)
    if cache_key in _checkerboard_cache:
        return _checkerboard_cache[cache_key]
    base_color = quantized

    template = get_ui_image(CHECKERBOARD_TEMPLATE_FILE, directory=c.BACKGROUNDS_DIR)
    square = template.get_width() // 2

    color_a = template.get_at((square // 2, square // 2))[:3]
    color_b = template.get_at((square + square // 2, square // 2))[:3]
    seam = template.get_at((square, square // 2))[:3]

    def brightness(color):
        return sum(color) / 3.0

    base_brightness = brightness(color_a) or 1.0
    ratio_b = brightness(color_b) / base_brightness
    ratio_seam = brightness(seam) / base_brightness

    def scale(color, ratio):
        return tuple(min(255, max(0, int(ch * ratio))) for ch in color)

    shade_a = tuple(base_color)
    shade_b = scale(base_color, ratio_b)
    shade_seam = scale(base_color, ratio_seam)

    tile_size = square * 2
    tile = pygame.Surface((tile_size, tile_size))
    for row in range(2):
        for col in range(2):
            color = shade_a if (row + col) % 2 == 0 else shade_b
            ui_elements.draw_pixel_panel(
                tile, pygame.Rect(col * square, row * square, square, square),
                color, border_color=None, border_width=0,
                gradient_strength=gradient_strength,
            )
    pygame.draw.line(tile, shade_seam, (0, square), (tile_size, square))
    pygame.draw.line(tile, shade_seam, (square, 0), (square, tile_size))

    _checkerboard_cache[cache_key] = tile
    return tile

@lru_cache(maxsize=2)
def get_sheared_checkerboard(tile, size, shear):
    """Cache a tiled pattern with horizontal row offsets and level horizontal lines."""
    tile_w, tile_h = tile.get_size()
    width, height = size
    pattern = pygame.Surface((width + tile_w, height + tile_h), pygame.SRCALPHA)
    # Copy opaque rows, then apply opacity once. RGB source alpha otherwise produces opaque dark pixels.
    opaque_tile = tile.copy()
    opaque_tile.set_alpha(255)
    for y in range(pattern.get_height()):
        offset = round(shear * y) % tile_w
        for x in range(offset - tile_w, pattern.get_width(), tile_w):
            pattern.blit(opaque_tile, (x, y), (0, y % tile_h, tile_w, 1))
    pattern.set_alpha(tile.get_alpha())
    return pattern


def map_unit_view_toggle_rect(map_screen):
    """Return the visible filter toggle's input area, including when collapsed."""
    # Lightweight screens without filter controls do not construct this button.
    if (not map_screen.unit_view_buttons
            or map_screen.hide_raised_rect):
        return None
    button = map_screen.btn_unit_view_toggle
    return button.rect if button is not None and button.visible else None


def map_unit_view_bar_rect(map_screen):
    """Return the live unit-filter bar for drawing, layout and input."""
    # Older tools/test doubles do not construct the map's filter controls.
    buttons = map_screen.unit_view_buttons
    if (not any(button.visible for button in buttons.values())
            or map_screen.hide_raised_rect):
        return None
    rect = map_screen.unit_view_bar_rect
    # Older lightweight screens do not have animation state.
    offset = getattr(map_screen, "unit_view_bar_offset", 0)
    visible = rect.clip(rect.move(0, offset))
    return visible if visible.height else None


def _draw_map_bar(surface, rect, style_name):
    style = MAP_BAR_STYLES[style_name]
    ui_elements.draw_pixel_panel(surface, rect, style["color"],
                                gradient_strength=style["gradient_strength"])


def map_ironman_panel_rect(map_screen):
    if not map_screen.session.selection_mode:
        return None
    # Lightweight map screens can omit the setup controls.
    checkbox = getattr(map_screen, "btn_setup_ironman_mode", None)
    if checkbox is None or not checkbox.visible:
        return None
    panel = checkbox.rect.copy()
    panel.left -= IRONMAN_PANEL_LEFT_PADDING
    panel.top -= IRONMAN_PANEL_VERTICAL_PADDING
    panel.width = map_screen.bot_bar_rect.right - panel.left
    panel.height = map_screen.bot_bar_rect.bottom - panel.top
    return panel


def draw_ui_bars(map_screen, surface):
    # --- LAYER 4: UI BARS & HUD ---
    _draw_map_bar(surface, map_screen.top_bar_rect, "top")
    ironman_panel = map_ironman_panel_rect(map_screen)
    if ironman_panel is not None:
        ui_elements.draw_pixel_panel(surface, ironman_panel, c.MODAL_BG, c.COLOR_DIM_BORDER)
    _draw_map_bar(surface, map_screen.bot_bar_rect, "bottom")
    unit_view_rect = map_unit_view_bar_rect(map_screen)
    if unit_view_rect is not None:
        old_clip = surface.get_clip()
        surface.set_clip(old_clip.clip(unit_view_rect))
        offset = getattr(map_screen, "unit_view_bar_offset", 0)
        _draw_map_bar(surface, map_screen.unit_view_bar_rect.move(0, offset), "unit_filter")
        surface.set_clip(old_clip)
    
    if not map_screen.session.selection_mode and not map_screen.hide_raised_rect:
        _draw_map_bar(surface, map_screen.raised_rect, "left")
        _draw_map_bar(surface, map_screen.ui_background_rect, "bottom_left")
