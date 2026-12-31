import subprocess
import sys
from bisect import bisect_right
from collections import deque
from functools import lru_cache

import pygame
try:
    # Not available in pygame-ce's WASM build; clipboard calls elsewhere already
    # guard against pygame.scrap being missing with their own try/except.
    import pygame.scrap
except ImportError:
    pass
import data.constants as c
from data import queries
from ui.background_styles import SLIDER_STYLES, TEXT_INPUT_STYLES
from ui import mobile_keyboard, sound_effects
from ui.rendering.font_manager import fonts
from ui.rendering import symbol_loader
from ui.widgets.text_utils import wrap_paragraph_spans, wrap_text

BACK_BTN_MAP_CENTER = (50, c.TOP_BAR_UI_CENTER_Y)
ICON_SPEED = "Lightning"
ICON_BOMBARD_RANGE = "Target"
RESOURCE_ICONS = {"materials": "Iron", "manpower": "Infantry", "fuel": "Oil"}

PROGRESS_FILL_COLOR = (80, 160, 80)
PROGRESS_DISABLED_FILL_COLOR = (100, 100, 100)

UI_ICONS = {}

_BUTTON_MIN_SHADE_COUNT = 5
_BUTTON_SHADE_HEIGHT = 10
_BUTTON_PIXEL_SIZE = 2
_BUTTON_HIGHLIGHT = 30
_BUTTON_SHADOW = 50
_BUTTON_PRESSED_DARKEN = 40
_BUTTON_BORDER_WIDTH = 2
_BUTTON_SELECTED_BORDER_WIDTH = 3
# Fitted labels shrink on one line down to the first size; if that is still too
# wide they wrap to two lines, starting no larger than the second size and
# shrinking down to the third.
_BUTTON_FIT_ONE_LINE_MIN_SIZE = 14
_BUTTON_FIT_TWO_LINE_MAX_SIZE = 16
_BUTTON_FIT_MIN_SIZE = 10
_BUTTON_FIT_MAX_LINES = 2
_BUTTON_LABEL_MARGIN = 6
_SLIDER_OUTLINE_COLOR = (20, 20, 20)


def _band_layout(height, shade_count=None):
    """Shade band count and pixel-aligned band edges for a height. Buttons pick the
    count from their height; pass `shade_count` to force one."""
    if shade_count is None:
        shade_count = max(_BUTTON_MIN_SHADE_COUNT,
                          (height + _BUTTON_SHADE_HEIGHT - 1) // _BUTTON_SHADE_HEIGHT)
    shade_count = min(shade_count, max(1, height // _BUTTON_PIXEL_SIZE))
    boundaries = [0] + [
        (i * height // shade_count // _BUTTON_PIXEL_SIZE) * _BUTTON_PIXEL_SIZE
        for i in range(1, shade_count)
    ] + [height]
    return shade_count, boundaries


def _dither_squares(width, boundaries):
    """Yield (x, y, band, checker) for the checkerboard squares that blend each pair
    of neighbouring bands: the shade is `shades[band - 1 + checker]`."""
    for band, boundary in enumerate(boundaries[1:-1], start=1):
        for y in (boundary - _BUTTON_PIXEL_SIZE, boundary):
            for x in range(0, width, _BUTTON_PIXEL_SIZE):
                checker = (x // _BUTTON_PIXEL_SIZE + y // _BUTTON_PIXEL_SIZE) % 2
                yield x, y, band, checker


def _dithers(width, height, shade_count):
    """Small buttons use bands without dithering."""
    return height >= shade_count * _BUTTON_PIXEL_SIZE * 3


@lru_cache(maxsize=128)
def _button_background(size, color, pressed, border_width, gradient_strength=1.0,
                       bevel_enabled=True, *, force_dithering=False):
    """Cache stepped shading and bevels by geometry, color, state, strength, and dithering."""
    if gradient_strength < 0:
        raise ValueError("Gradient strength must be zero or greater.")
    background = pygame.Surface(size)
    width, height = size
    if width <= 0 or height <= 0:
        return background

    light = tuple(min(255, channel + _BUTTON_HIGHLIGHT) for channel in color)
    dark = tuple(max(0, channel - _BUTTON_SHADOW) for channel in color)
    gradient_light = tuple(min(255, channel + round(_BUTTON_HIGHLIGHT * gradient_strength))
                           for channel in color)
    gradient_dark = tuple(max(0, channel - round(_BUTTON_SHADOW * gradient_strength))
                          for channel in color)
    shade_count, boundaries = _band_layout(height)
    shades = [queries.lerp_color(gradient_light, gradient_dark, i / max(1, shade_count - 1))
              for i in range(shade_count)]
    for i, shade in enumerate(shades):
        background.fill(shade, (0, boundaries[i], width,
                                boundaries[i + 1] - boundaries[i]))

    # Blend shade boundaries with the shared square pattern.
    if gradient_strength and (force_dithering or _dithers(width, height, shade_count)):
        for x, y, band, checker in _dither_squares(width, boundaries):
            background.fill(shades[band - 1 + checker],
                            (x, y, min(_BUTTON_PIXEL_SIZE, width - x), _BUTTON_PIXEL_SIZE))

    # Place the bevel inside the existing selection or hover outline.
    inner = background.get_rect().inflate(-2 * border_width, -2 * border_width)
    bevel = min(_BUTTON_PIXEL_SIZE, inner.width // 2, inner.height // 2)
    if bevel_enabled and bevel > 0:
        top_left, bottom_right = (dark, light) if pressed else (light, dark)
        background.fill(top_left, (inner.x, inner.y, inner.width, bevel))
        background.fill(top_left, (inner.x, inner.y, bevel, inner.height))
        background.fill(bottom_right, (inner.x, inner.bottom - bevel, inner.width, bevel))
        background.fill(bottom_right, (inner.right - bevel, inner.y, bevel, inner.height))
    return background


@lru_cache(maxsize=32)
def _gradient_overlay(size, gradient_strength, stepped, bands, dithering=True,
                      start=0.0, end=1.0, brightness=0):
    """Cached (add, subtract) shade surfaces holding the button gradient for a size.
    Stepped uses the button layout with optional dithered edges: `bands` color bands, or the
    count a button of this height picks (one per `_BUTTON_SHADE_HEIGHT` pixels) when
    `bands` is None. Smooth gives every pixel step its own shade and no dithering."""
    width, height = size
    shade_count, boundaries = _band_layout(height, bands if stepped else height)
    light = round(_BUTTON_HIGHLIGHT * gradient_strength)
    dark = round(_BUTTON_SHADOW * gradient_strength)
    deltas = []
    for i in range(shade_count):
        position = i / max(1, shade_count - 1)
        progress = max(0.0, min(1.0, (position - start) / (end - start)))
        deltas.append(round(light + (-dark - light) * progress + brightness))
    add, sub = pygame.Surface(size), pygame.Surface(size)

    def paint(delta, rect):
        delta = max(-255, min(255, delta))
        add.fill((max(delta, 0),) * 3, rect)
        sub.fill((max(-delta, 0),) * 3, rect)

    for i, delta in enumerate(deltas):
        paint(delta, (0, boundaries[i], width, boundaries[i + 1] - boundaries[i]))
    if stepped and dithering and gradient_strength and _dithers(width, height, shade_count):
        for x, y, band, checker in _dither_squares(width, boundaries):
            paint(deltas[band - 1 + checker],
                  (x, y, min(_BUTTON_PIXEL_SIZE, width - x), _BUTTON_PIXEL_SIZE))
    return add, sub


def apply_button_gradient(image, gradient_strength=1.0, stepped=True, bands=None, *, dithering=True,
                          start=0.0, end=1.0, brightness=0):
    """Return a copy of `image` with the button's top-light to bottom-dark shading.
    RGB-only blends keep the image's transparency intact."""
    if gradient_strength < 0:
        raise ValueError("Gradient strength must be zero or greater.")
    if not 0 <= start < end <= 1:
        raise ValueError("Gradient positions must satisfy 0 <= start < end <= 1.")
    if not -255 <= brightness <= 255:
        raise ValueError("Brightness must be between -255 and 255.")
    add, sub = _gradient_overlay(image.get_size(), gradient_strength, stepped, bands, dithering,
                                 start, end, brightness)
    shaded = image.copy()
    shaded.blit(add, (0, 0), special_flags=pygame.BLEND_RGB_ADD)
    shaded.blit(sub, (0, 0), special_flags=pygame.BLEND_RGB_SUB)
    return shaded


def draw_color_gradient(surface, rect, colors, *, stepped=True, bands=None, dithering=True):
    """Draw color stops with the shared band layout and square transitions."""
    if rect.width <= 0 or rect.height <= 0:
        return
    if stepped:
        count, boundaries = _band_layout(rect.height, bands)
    else:
        count = rect.height
        boundaries = list(range(count + 1))
    shades = []
    for band in range(count):
        position = band / max(1, count - 1) * (len(colors) - 1)
        index = min(int(position), len(colors) - 2)
        shade = queries.lerp_color(colors[index], colors[index + 1], position - index)
        shades.append(shade)
        surface.fill(shade, (rect.x, rect.y + boundaries[band], rect.width,
                             boundaries[band + 1] - boundaries[band]))
    if stepped and dithering and _dithers(rect.width, rect.height, count):
        for x, y, band, checker in _dither_squares(rect.width, boundaries):
            surface.fill(shades[band - 1 + checker],
                         (rect.x + x, rect.y + y,
                          min(_BUTTON_PIXEL_SIZE, rect.width - x), _BUTTON_PIXEL_SIZE))


def draw_pixel_background(surface, rect, style):
    """Draw cached shade bands without a border or bevel."""
    if rect.width <= 0 or rect.height <= 0:
        return
    color = tuple(style["color"])
    if len(color) == 4:
        background = _translucent_background(rect.size, color, False, 0,
                                             style["gradient_strength"], False)
    else:
        background = _button_background(rect.size, color, False, 0,
                                        style["gradient_strength"], False)
    surface.blit(background, rect)


@lru_cache(maxsize=128)
def _translucent_background(size, color, recessed, border_width, gradient_strength, bevel_enabled=True):
    """Cache translucent copies without changing shared opaque backgrounds."""
    background = _button_background(size, color[:3], recessed, border_width,
                                    gradient_strength, bevel_enabled).copy()
    background.set_alpha(color[3])
    return background


def draw_pixel_panel(surface, rect, color, border_color=(20, 20, 20), *, gradient_strength=1.0,
                     border_width=2, recessed=False):
    """Draw a square panel with cached shading, bevels, and optional transparency."""
    if rect.width <= 0 or rect.height <= 0:
        return
    color = tuple(color)
    if len(color) == 4:
        background = _translucent_background(rect.size, color, recessed, border_width,
                                             gradient_strength)
    else:
        background = _button_background(rect.size, color, recessed, border_width,
                                        gradient_strength)
    surface.blit(background, rect)
    if border_color is not None and border_width:
        pygame.draw.rect(surface, border_color, rect, border_width)


def _button_style(rect, color, hover_color, pressed_color, selected, disabled, pressed, border_color=None,
                  hover_blocked=False, hovered=None):
    """Resolve shared button colors, outline width, and pressed state."""
    hovered = not hover_blocked and (rect.collidepoint(pygame.mouse.get_pos()) if hovered is None else hovered)
    if pressed is None:
        pressed = pygame.mouse.get_pressed()[0]
    depressed = not disabled and pressed and hovered
    current_color = color
    if disabled:
        current_color = c.UI_COLORS["grey"][0]
    elif depressed:
        current_color = pressed_color or tuple(max(0, ch - _BUTTON_PRESSED_DARKEN) for ch in color[:3])
    elif hovered:
        current_color = hover_color or tuple(min(255, ch + _BUTTON_HIGHLIGHT) for ch in color[:3])
    outline = border_color or (c.COLOR_WHITE if hovered else (20, 20, 20))
    if selected:
        outline = c.COLOR_GOLD_HIGHLIGHT
    elif disabled:
        outline = c.COLOR_DIM_BORDER
    width = _BUTTON_SELECTED_BORDER_WIDTH if selected else _BUTTON_BORDER_WIDTH
    return current_color, outline, width, depressed


def draw_pixel_button(surface, rect, color, *, hover_color=None, pressed_color=None,
                      selected=False, disabled=False, pressed=None,
                      border_color=None, gradient_strength=1.0, hovered=None):
    """Draw button states. Callers retain their existing labels and input handlers."""
    current_color, outline, width, depressed = _button_style(
        rect, color, hover_color, pressed_color, selected, disabled, pressed, border_color, hovered=hovered)
    draw_pixel_panel(surface, rect, current_color, outline,
                     border_width=width, recessed=depressed, gradient_strength=gradient_strength)


def draw_progress_bar(surface, rect, ratio, color=PROGRESS_FILL_COLOR, *,
                      track_color=(40, 40, 60), border_color=(200, 200, 200), disabled=False):
    """Clip a cached full-width fill so progress changes reuse the same shading."""
    draw_pixel_panel(surface, rect, track_color, border_color, recessed=True)
    inner = rect.inflate(-4, -4)
    if inner.width <= 0 or inner.height <= 0:
        return
    fill_width = int(inner.width * max(0.0, min(1.0, ratio)))
    if fill_width:
        fill_color = PROGRESS_DISABLED_FILL_COLOR if disabled else color
        # Thin progress fills still need dithering below the button-height threshold.
        background = _button_background(inner.size, tuple(fill_color[:3]), False, 0,
                                        force_dithering=True)
        surface.blit(background, inner, (0, 0, fill_width, inner.height))


def parse_pos(val, limit, size):
    if isinstance(val, str):
        if "centered" in val:
            base = (limit / 2) - (size / 2)
            if "+" in val:
                return base + int(val.split("+")[-1])
            if "-" in val:
                return base - int(val.split("-")[-1])
            return base
    return val

def scale_icon(icon_name, size):
    """Fetches a symbol and scales it to a square of `size`, or None if missing."""
    icon_surf = symbol_loader.SYMBOLS.get(icon_name)
    if not icon_surf:
        return None
    return _scaled_ui_icon(icon_surf, size)

@lru_cache(maxsize=128)
def _scaled_ui_icon(icon_surf, size):
    return pygame.transform.smoothscale(icon_surf, (size, size))

def draw_notification_badge(surface, rect, text, color=None):
    """Draws the small red circle + text badge used to flag a button (unread
    counts, "you have a free research slot", "this scenario setting isn't at
    its default", ...). Single shared implementation so every badge in the
    game looks and behaves the same.
    """
    color = color or c.MSG_NOTIFICATION_COLOR
    bx, by = rect.right - 10, rect.top + 10
    radius = max(12, 9 + 3 * (len(text) - 1))
    pygame.draw.circle(surface, color, (bx, by), radius)
    pygame.draw.circle(surface, c.COLOR_WHITE, (bx, by), radius, 1)

    font = fonts.get("tiny")
    txt_surf = font.render(text, True, c.COLOR_WHITE)
    surface.blit(txt_surf, txt_surf.get_rect(center=(bx, by)))

class Button:
    shading = True
    right_image = None
    notification_color = None

    # UPDATED: Added font_preset parameter defaulting to "button"
    def __init__(self, x, y, size_preset, color_preset, text, callback, image=None, show_text=True, layout="horizontal", font_preset="button", font_size=None, sound_kind="click"):
        if isinstance(size_preset, (tuple, list)):
            self.width, self.height = (int(size_preset[0]), int(size_preset[1]))
        else:
            self.width, self.height = c.SIZES.get(size_preset, (200, 50))
        final_x = parse_pos(x, c.SCREEN_WIDTH, self.width)
        final_y = parse_pos(y, c.SCREEN_HEIGHT, self.height)
        self.rect = pygame.Rect(final_x, final_y, self.width, self.height)

        self.set_palette(color_preset)

        self.text = text
        self.callback = callback
        # None lets the opened screen play its own sound.
        self.sound_kind = sound_kind
        self.image = image 
        self.show_text = show_text
        self.layout = layout

        # Pull the requested font preset or explicit size from the FontManager
        self.font = fonts.get_size(font_size) if font_size is not None else fonts.get(font_preset)
        self.font_point_size = int(font_size) if font_size is not None else fonts.presets[font_preset]["size"]

        self.visible = True
        self.is_pressed = False

        self.is_selected = False
        self.disabled = False
        self.text_align = "center"
        # Opt-in: shrink a plain (image-less) label to fit the button width.
        self.fit_text = False
        # With fit_text: only shrink the font, never wrap, for buttons too short for two lines.
        self.fit_single_line = False
        # Opt-in for vertical layouts: sit the image this far above the bottom
        # edge instead of at the default offset, so it fills the space below the label.
        self.image_bottom_margin = None
        # The space between the image and the label in horizontal layouts.
        self.image_label_gap = 10
        # Optional Button drawn over this one: while the mouse is on it, this
        # button does not show its hover highlight.
        self.hover_blocker = None
        self.notification_count = 0
        # Overrides notification_count's digit text with an arbitrary string
        # (e.g. "!"). Same badge, just not a count.
        self.notification_text = None

        # Optional callable: when set, a click only registers (sound + callback)
        # if it returns True. Lets a button stay visible/clickable-looking while
        # scrolled behind a fixed overlay without the click sfx sneaking through.
        self.click_guard = None

    # ------------------------------------------------------------------ #
    #                         APPEARANCE HELPERS                         #
    # ------------------------------------------------------------------ #

    def set_palette(self, color_preset):
        """Recolors the button from a c.UI_COLORS preset name.

        Always the way to change a button's color: it keeps base, hover and
        pressed shades in step, which hand-assigning `.color`/`.hover_color`
        at the call site did not.
        """
        base, hover = c.UI_COLORS.get(color_preset, c.UI_COLORS["grey"])
        self.set_colors(base, hover)

    def set_colors(self, base, hover=None):
        """Recolors the button from raw RGB values (palette swatches, etc.)."""
        self.color = base
        self.hover_color = base if hover is None else hover
        self.pressed_color = tuple(max(0, ch - _BUTTON_PRESSED_DARKEN) for ch in base[:3])

    def apply_state(self, visible=None, enabled=None, text=None, color=None):
        """Updates the per-frame dynamic bits of a button in one call.

        Passing `enabled=False` greys the button out, which is why color and
        enabled-ness are set together rather than by separate assignments.
        """
        if visible is not None:
            self.visible = visible
        if text is not None:
            self.text = text
        if enabled is not None:
            self.disabled = not enabled
        if color is not None or enabled is not None:
            self.set_palette("grey" if self.disabled else (color or "green"))

    def fit_label(self, text, max_width):
        """Returns (font, text) with the label shrunk, then wrapped, to fit max_width."""
        if self.fit_single_line:
            for size in range(self.font_point_size, _BUTTON_FIT_MIN_SIZE - 1, -1):
                font = self.font if size == self.font_point_size else fonts.get_size(size)
                if font.size(text)[0] <= max_width:
                    break
            return font, text

        def attempt(size, max_lines):
            font = self.font if size == self.font_point_size else fonts.get_size(size)
            # Only the wrapped pass may split a word that is too wide for one line.
            lines = wrap_text(text, font, max_width, break_long_words=max_lines > 1)
            fits = len(lines) <= max_lines and all(font.size(line)[0] <= max_width for line in lines)
            return fits, font, "\n".join(lines)

        for size in range(self.font_point_size, _BUTTON_FIT_ONE_LINE_MIN_SIZE - 1, -1):
            fits, font, fitted = attempt(size, 1)
            if fits:
                return font, fitted
        start = min(self.font_point_size, _BUTTON_FIT_TWO_LINE_MAX_SIZE)
        for size in range(start, _BUTTON_FIT_MIN_SIZE - 1, -1):
            fits, font, fitted = attempt(size, _BUTTON_FIT_MAX_LINES)
            if fits:
                break
        return font, fitted

    def draw_label(self, surface, text, max_width=None, **anchor):
        """Blits the button's text with its standard 1px drop shadow.

        `anchor` takes any pygame rect keyword (center=, midleft=, midtop=...),
        which is what lets every layout branch below share one blit path.
        `max_width` shrinks, then wraps, the text until it fits (down to a readable minimum).
        """
        font = self.font
        if max_width:
            font, text = self.fit_label(text, max_width)
        if "\n" in text:
            lines = [(line, font.render(line, True, c.COLOR_WHITE))
                     for line in text.splitlines()]
            block_rect = pygame.Rect(0, 0,
                                     max(line.get_width() for _text, line in lines),
                                     sum(line.get_height() for _text, line in lines))
            anchor_name, anchor_value = next(iter(anchor.items()))
            setattr(block_rect, anchor_name, anchor_value)
            y = block_rect.y
            for line_text, line in lines:
                line_rect = (line.get_rect(left=block_rect.left, y=y) if self.text_align == "left"
                             else line.get_rect(centerx=block_rect.centerx, y=y))
                shadow = font.render(line_text, True, c.COLOR_BLACK)
                surface.blit(shadow, (line_rect.x + 1, line_rect.y + 1))
                surface.blit(line, line_rect)
                y += line.get_height()
            return block_rect
        text_surf = font.render(text, True, c.COLOR_WHITE)
        text_rect = text_surf.get_rect(**anchor)
        surface.blit(font.render(text, True, c.COLOR_BLACK), (text_rect.x + 1, text_rect.y + 1))
        surface.blit(text_surf, text_rect)
        return text_rect

    def right_image_rect(self):
        if self.right_image is not None:
            return self.right_image.get_rect(midright=(self.rect.right - 5, self.rect.centery))

    def draw(self, surface):
        if not self.visible: return

        current_color, outline, width, depressed = _button_style(
            self.rect, self.color, self.hover_color, self.pressed_color,
            self.is_selected, self.disabled, self.is_pressed,
            hover_blocked=self.hover_blocker is not None
            and self.hover_blocker.rect.collidepoint(pygame.mouse.get_pos()))
        if self.shading:
            self.draw_gradient_rect(surface, current_color, self.rect, pressed=depressed)
        else:
            pygame.draw.rect(surface, current_color, self.rect)
        pygame.draw.rect(surface, outline, self.rect, width)

        labelled = bool(self.image and self.text and self.show_text)
        # Some compact action buttons pair their label with a small status
        # image at the far edge. Keep this separate from ``image``: that one
        # is the button's primary icon and participates in its own layouts.
        right_image_rect = self.right_image_rect()

        if self.image:
            if not labelled:
                img_anchor = {"center": self.rect.center}
            elif self.layout == 'vertical':
                if self.image_bottom_margin is None:
                    # Shifted down slightly to make room for the text above it
                    img_anchor = {"center": (self.rect.centerx, self.rect.centery + 10)}
                else:
                    img_anchor = {"midbottom": (self.rect.centerx, self.rect.bottom - self.image_bottom_margin)}
            else:
                img_anchor = {"midleft": (self.rect.x + 10, self.rect.centery)}
            img_rect = self.image.get_rect(**img_anchor)
            surface.blit(self.image, img_rect)

        if labelled:
            if self.layout == 'vertical':
                # Centered in the band between the button's top edge and the image.
                self.draw_label(surface, self.text, self.rect.width - 2 * _BUTTON_LABEL_MARGIN,
                                center=(self.rect.centerx, (self.rect.y + img_rect.top) // 2))
            else:
                self.draw_label(surface, self.text, midleft=(img_rect.right + self.image_label_gap, self.rect.centery))
        elif self.text and not self.image:
            fit_width = self.rect.width - 2 * _BUTTON_LABEL_MARGIN if self.fit_text else None
            if self.text_align == "left":
                self.draw_label(surface, self.text, fit_width,
                                midleft=(self.rect.x + 10, self.rect.centery))
            elif right_image_rect:
                # Centre the label in the space left of the indicator, rather
                # than underneath the image or across the button as a whole.
                text_right = right_image_rect.left - 4
                self.draw_label(surface, self.text, fit_width,
                                center=((self.rect.left + text_right) // 2,
                                        self.rect.centery))
            else:
                self.draw_label(surface, self.text, fit_width, center=self.rect.center)

        if right_image_rect:
            surface.blit(self.right_image, right_image_rect)

        badge_text = self.notification_text
        if not badge_text and self.notification_count > 0:
            badge_text = str(self.notification_count)
        if badge_text:
            draw_notification_badge(surface, self.rect, badge_text,
                                    self.notification_color)

    def draw_gradient_rect(self, surface, color, rect, pressed=False):
        if rect.width <= 0 or rect.height <= 0:
            return
        border_width = _BUTTON_SELECTED_BORDER_WIDTH if self.is_selected else _BUTTON_BORDER_WIDTH
        background = _button_background(rect.size, tuple(color[:3]), pressed, border_width)
        surface.blit(background, rect)

    def handle_event(self, event):
        if not self.visible or self.disabled: return

        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            if getattr(event, "mobile_drag", False):
                return
            if self.rect.collidepoint(event.pos) and (self.click_guard is None or self.click_guard()):
                self.is_pressed = True

        if event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            if self.is_pressed:
                self.is_pressed = False
                if self.rect.collidepoint(event.pos) and (self.click_guard is None or self.click_guard()):
                    if self.sound_kind is not None:
                        sound_effects.play_ui_sound(self.sound_kind)
                    self.callback()


class Checkbox(Button):
    """A clickable label with a square check indicator at the right edge."""
    BOX_SIZE = 22
    PANEL_PADDING = 8

    def __init__(self, x, y, size, label, callback):
        super().__init__(x, y, size, "grey", label, callback, font_preset="button_small")
        self.set_colors(c.MODAL_BG, (55, 55, 65))

    def draw(self, surface):
        if not self.visible:
            return

        content = self.rect.inflate(-2 * self.PANEL_PADDING, 0)
        label_color = c.UI_TEXT_MUTED if self.disabled else c.UI_TEXT_BRIGHT
        label = self.font.render(self.text, True, label_color)
        label_rect = label.get_rect(midleft=content.midleft)
        surface.blit(self.font.render(self.text, True, c.COLOR_BLACK), label_rect.move(1, 1))
        surface.blit(label, label_rect)

        box = pygame.Rect(0, 0, self.BOX_SIZE, self.BOX_SIZE)
        box.midright = content.midright
        hovered = self.rect.collidepoint(pygame.mouse.get_pos())
        fill, border, width, _ = _button_style(
            self.rect, self.color, self.hover_color, self.pressed_color, False, self.disabled, self.is_pressed,
            border_color=None if hovered else c.INPUT_BORDER, hovered=hovered)
        draw_pixel_panel(surface, box, fill, border, border_width=width, recessed=True)
        if self.is_selected:
            mark_color = c.UI_TEXT_MUTED if self.disabled else c.COLOR_SUCCESS_GREEN
            points = ((box.left + 5, box.centery), (box.centerx - 1, box.bottom - 6), (box.right - 5, box.top + 6))
            pygame.draw.lines(surface, mark_color, False, points, 3)


#: Where a back button sits, by the kind of screen it is on.
BACK_BTN_STYLES = {
    # Full-screen menus and editors draw their own title, so the button tucks
    # into the top-left corner.
    "menu": c.BACK_BTN_TOPLEFT,
    # Screens layered over the map have to clear the top bar, so they sit lower
    # and slightly further in.
    "map": BACK_BTN_MAP_CENTER,
}


def make_back_button(on_click, style="menu", pos=None, label="Back", color="red"):
    """The one way to build a screen's back button.

    There were ~40 of these written out by hand in four different position
    conventions, and one file (faction.py) used two of them for the same
    button on two of its screens. The two dominant conventions are kept as two
    named styles rather than merged: collapsing them would move the button on
    every menu screen or on every map-layered screen, for no benefit.

    Pass `pos` to place the button relative to a panel; it wins over `style`.
    """
    x, y = pos if pos is not None else BACK_BTN_STYLES.get(style, c.BACK_BTN_TOPLEFT)
    return Button(x, y, "small", color, label, on_click, sound_kind="back")


def toggle_color(is_selected):
    """The button color for a row or tab that is selected or not."""
    return "green" if is_selected else "grey"


def on_off_color(is_on):
    """The button color for a control labelled ON or OFF."""
    return "green" if is_on else "red"


def make_choice_button(x, y, size_preset, label, is_selected, on_click, *, enabled=True,
                       idle_color="blue", **button_options):
    """One button in a group of options: green with the gold border when selected.

    An unavailable option is greyed and cannot be clicked.
    """
    button = Button(x, y, size_preset, "green" if is_selected else idle_color, label, on_click, **button_options)
    button.is_selected = is_selected
    if not enabled:
        button.apply_state(enabled=False)
    return button


def checkbox_label(text, is_checked):
    """The text of a list row that is ticked or not ticked."""
    return f"{'[X]' if is_checked else '[  ]'} {text}"


def make_on_off_button(x, y, is_on, on_click):
    """The small ON/OFF button in a list row."""
    return Button(x, y, "tiny_square", on_off_color(is_on), "ON" if is_on else "OFF", on_click,
                  font_preset="button_small")


def make_toggle_button(x, y, size_preset, label, is_on, on_click, **button_options):
    """A button labelled "<label>: ON" or "<label>: OFF"."""
    return Button(x, y, size_preset, on_off_color(is_on), f"{label}: {'ON' if is_on else 'OFF'}",
                  on_click, **button_options)


# Settings and Music open over a timelapse, a tactical battle, or the Mod Maker, along the top edge.
OVERLAY_BUTTON_SIZE = (40, 40)
OVERLAY_ICON_SIZE = (28, 28)
OVERLAY_BUTTON_GAP = 10
OVERLAY_BUTTON_TOP = 20


def make_overlay_buttons(right, open_state, top=OVERLAY_BUTTON_TOP):
    """The Music and Settings buttons, from the right edge to the left. open_state receives the screen's state name."""
    buttons = []
    for symbol, state, color, sound in (("Music", "MUSIC_PLAYER", "blue", "open_music"),
                                        ("Gear", "SETTINGS", "grey", "open_settings")):
        right -= OVERLAY_BUTTON_SIZE[0]
        icon = symbol_loader.get_symbol(symbol, zoom=1, fit_size=OVERLAY_ICON_SIZE)
        buttons.append(Button(right, top, OVERLAY_BUTTON_SIZE, color, "",
                              lambda state=state: open_state(state), image=icon, show_text=False, sound_kind=sound))
        right -= OVERLAY_BUTTON_GAP
    return buttons


def make_info_button(x, y, on_click, y_offset=0):
    """Builds the standard small help button beside a settings control.

    Each screen owns its own local ``y_offset`` because its neighboring control
    size is local layout, while the button's behavior and visual identity stay
    consistent everywhere. The popup it opens plays the info sound.
    """
    return Button(x, y + y_offset, "scenario_setting_info", "light_blue", "?", on_click,
                  sound_kind=None)


def draw_political_compass(surface, rect, position, preview=None,
                           labels=(("Planned", "Market"), ("Libertarian", "Authoritarian"))):
    """Draw a square compass of two politics axes: the first across, the second up.

    ``labels`` names each axis's (minimum, maximum) ends in the same order.
    """
    style = SLIDER_STYLES["track"]
    draw_pixel_panel(surface, rect, style["color"], c.COLOR_DIM_BORDER,
                     gradient_strength=style["gradient_strength"])
    plot = rect.inflate(-16, -16)
    span = c.POLITICS_MAX - c.POLITICS_MIN

    def point(coordinates):
        x, y = coordinates
        return (plot.left + round(plot.width * (x - c.POLITICS_MIN) / span),
                plot.bottom - round(plot.height * (y - c.POLITICS_MIN) / span))

    zero_x, zero_y = point((c.POLITICS_START, c.POLITICS_START))
    pygame.draw.line(surface, c.UI_TEXT_MUTED, (plot.left, zero_y), (plot.right, zero_y))
    pygame.draw.line(surface, c.UI_TEXT_MUTED, (zero_x, plot.top), (zero_x, plot.bottom))

    current = pygame.Rect(0, 0, 7, 7)
    current.center = point(position)
    pygame.draw.rect(surface, c.COLOR_GOLD_HIGHLIGHT, current)
    if preview is not None and preview != position:
        next_marker = current.copy()
        next_marker.center = point(preview)
        pygame.draw.rect(surface, c.UI_TEXT_LIGHT, next_marker, 1)

    small = fonts.get("small")
    (x_low, x_high), (y_low, y_high) = labels
    for text, anchor, coordinates in (
        (y_high, "midbottom", (rect.centerx, rect.top - 2)),
        (y_low, "midtop", (rect.centerx, rect.bottom + 2)),
        (x_low, "midright", (rect.left - 8, zero_y)),
        (x_high, "midleft", (rect.right + 8, zero_y)),
    ):
        caption = small.render(text, True, c.UI_TEXT_LIGHT)
        surface.blit(caption, caption.get_rect(**{anchor: coordinates}))


def draw_slider(surface, rect, handle_rect, *, dragging=False, allowed_ratio=1.0,
                progress_ratio=None):
    """Draw a recessed track and a handle with the cached button shading."""
    if rect.width <= 0 or rect.height <= 0:
        return
    border = _BUTTON_BORDER_WIDTH
    style = SLIDER_STYLES["track"]
    background = _button_background(rect.size, tuple(style["color"]), True, border,
                                    style["gradient_strength"])
    surface.blit(background, rect)

    # Clip full-track backgrounds so movement reuses the same cached shading.
    if allowed_ratio < 1.0:
        start = int(rect.width * max(0.0, allowed_ratio))
        style = SLIDER_STYLES["locked"]
        locked = _button_background(rect.size, tuple(style["color"]), True, border,
                                    style["gradient_strength"])
        surface.blit(locked, (rect.x + start, rect.y),
                     (start, 0, rect.width - start, rect.height))
        pygame.draw.line(surface, _SLIDER_OUTLINE_COLOR,
                         (rect.x + start, rect.top), (rect.x + start, rect.bottom - 1), border)
    if progress_ratio is not None:
        width = int(rect.width * max(0.0, min(1.0, progress_ratio)))
        style = SLIDER_STYLES["progress"]
        progress = _button_background(rect.size, tuple(style["color"]), False, border,
                                      style["gradient_strength"])
        surface.blit(progress, rect, (0, 0, width, rect.height))
    pygame.draw.rect(surface, _SLIDER_OUTLINE_COLOR, rect, border)

    hovered = handle_rect.collidepoint(pygame.mouse.get_pos())
    style = SLIDER_STYLES["handle"]
    color = tuple(style["color"])
    if dragging:
        color = tuple(max(0, channel - 40) for channel in color)
    elif hovered:
        color = tuple(min(255, channel + _BUTTON_HIGHLIGHT) for channel in color)
    handle = _button_background(handle_rect.size, color, dragging, border,
                                style["gradient_strength"])
    surface.blit(handle, handle_rect)
    pygame.draw.rect(surface, c.COLOR_WHITE if hovered or dragging else _SLIDER_OUTLINE_COLOR,
                     handle_rect, border)

class Slider:
    def __init__(self, x, y, width, text, initial_val, callback, visual_max=1.0, allowed_max=1.0, *, click_track=False):
        self.rect = pygame.Rect(x, y, width, 20)
        self.visual_max = visual_max
        self.allowed_max = allowed_max
        
        self.value = max(0.0, min(initial_val, self.allowed_max))
        ratio = self.value / self.visual_max if self.visual_max > 0 else 0
        
        self.handle_rect = pygame.Rect(x + (width * ratio) - 10, y - 5, 20, 30)
        self.text = text
        self.callback = callback
        self.click_track = click_track
        self.dragging = False
        self.visible = True
        # A disabled slider ignores input. It normally reads OFF.
        self.disabled = False
        self.show_value_when_disabled = False
        self.click_guard = None

        # --- COMBINED TRACKERS ---
        self.last_display_string = self.get_display_string()
        self.last_sound_tick = 0

    def set_value(self, value):
        """Move the handle to a value that did not come from the pointer. The callback does not run."""
        self.value = max(0.0, min(value, self.allowed_max))
        ratio = self.value / self.visual_max if self.visual_max > 0 else 0
        self.handle_rect.centerx = self.rect.left + int(self.rect.width * ratio)

    def get_display_string(self):
        """
        Determines the exact text to render. 
        """
        if self.disabled and not self.show_value_when_disabled:
            return f"{self.text.split(':')[0]}: OFF"
        if ":" in self.text:
            return self.text
        else:
            return f"{self.text}: {int(self.value * 100)}%"

    def draw(self, surface):
        if not self.visible: return
        
        allowed_ratio = self.allowed_max / self.visual_max if self.visual_max > 0 else 1.0
        if self.disabled:
            draw_slider(surface, self.rect, pygame.Rect(0, 0, 0, 0), allowed_ratio=0.0)
        else:
            draw_slider(surface, self.rect, self.handle_rect, dragging=self.dragging,
                        allowed_ratio=allowed_ratio)
        
        slider_font = fonts.get("normal")
        
        display_text = self.get_display_string()
        txt = slider_font.render(display_text, True,
                                 c.UI_TEXT_MUTED if self.disabled else c.COLOR_WHITE)
            
        surface.blit(txt, (self.rect.x, self.rect.y - 25))

    def handle_event(self, event):
        if not self.visible: return 
        if self.disabled:
            self.dragging = False
            return
        
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            on_handle = self.handle_rect.collidepoint(event.pos)
            if not (on_handle or self.click_track and self.rect.collidepoint(event.pos)):
                return
            if self.click_guard is not None and not self.click_guard():
                return
            self.dragging = True
            self.last_display_string = self.get_display_string()
            if not on_handle:
                self._set_from_pointer(event.pos[0])

        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            self.dragging = False

        elif event.type == pygame.MOUSEMOTION and self.dragging:
            if not (getattr(event, "mobile_touch", False) or pygame.mouse.get_pressed()[0]):
                # The button-up event was missed (e.g. a focus hiccup) -- don't
                # let the handle keep free-following the cursor forever.
                self.dragging = False
                return
            self._set_from_pointer(event.pos[0])

    def _set_from_pointer(self, pointer_x):
        clamped_x = max(self.rect.left, min(pointer_x, self.rect.right))
        raw_ratio = (clamped_x - self.rect.left) / self.rect.width
        max_ratio = self.allowed_max / self.visual_max if self.visual_max > 0 else 1.0
        clamped_ratio = min(raw_ratio, max_ratio)

        self.handle_rect.centerx = self.rect.left + int(self.rect.width * clamped_ratio)
        self.value = clamped_ratio * self.visual_max
        self.callback(self.value)

        current_display = self.get_display_string()
        if current_display != self.last_display_string:
            self.last_display_string = current_display
            current_time = pygame.time.get_ticks()
            if current_time - self.last_sound_tick > 50:
                sound_effects.play_ui_sound("slider")
                self.last_sound_tick = current_time

def _text_box_text_x(rect, inner, text_width, pad_x, active):
    """Left edge for text in a single-line box, keeping an active caret visible."""
    text_x = rect.x + pad_x
    if not active:
        return text_x
    available_width = max(1, inner.right - text_x)
    return text_x - max(0, text_width - available_width)


def draw_text_input_background(surface, rect, active=False, *, style_name=None,
                               bg_color=None, border_color=None, gradient_strength=None):
    """Draw a text-entry background from the editable style settings.

    Every text box draws through here, so an active box also asks for the
    phone's on-screen keyboard.
    """
    if active:
        mobile_keyboard.request()
    style = TEXT_INPUT_STYLES[style_name if style_name is not None else
                              "active" if active else "inactive"]
    if bg_color is None:
        bg_color = style["color"]
    if gradient_strength is None:
        gradient_strength = style["gradient_strength"]
    if border_color is None:
        border_color = c.INPUT_BORDER_ACTIVE if active else c.INPUT_BORDER
    draw_pixel_panel(surface, rect, bg_color, border_color, recessed=True,
                     gradient_strength=gradient_strength)


def draw_text_box(surface, rect, text, active=False, font=None, placeholder=None,
                  pad_x=10, show_caret=True, *, bg_color=None, border_color=None,
                  gradient_strength=None, text_color=c.COLOR_WHITE, wrap=False):
    """Draw a text entry box with optional word wrapping.

    Nine screens carried their own copy of these four steps, between them using
    six different fills and four different borders for the same widget. The
    colors come from the shared palette now. `font` stays a parameter because
    the boxes genuinely differ in size, from the unit-rename strip to the
    faction title bar.

    The clip is intersected with whatever is already set rather than replacing
    it, so a box drawn inside a scrolling pane still gets cut off at the pane's
    edge instead of escaping it.
    """
    font = font or fonts.get("normal")

    draw_text_input_background(surface, rect, active, bg_color=bg_color,
                               border_color=border_color, gradient_strength=gradient_strength)

    if not text and placeholder:
        text, text_color = placeholder, c.UI_TEXT_MUTED
    elif active and show_caret:
        text += "|"

    old_clip = surface.get_clip()
    inner = rect.inflate(-6, -4)
    surface.set_clip(inner.clip(old_clip) if old_clip else inner)
    # Keep the caret visible while typing and show the start when unfocused.
    if wrap:
        inset_y = 4
        line_height = font.get_linesize()
        visible_lines = max(1, (rect.height - 2 * inset_y) // line_height)
        lines = wrap_text(text, font, max(1, rect.width - 2 * pad_x))
        lines = lines[-visible_lines:] if active else lines[:visible_lines]
        for row, line in enumerate(lines):
            surface.blit(font.render(line, True, text_color),
                         (rect.x + pad_x, rect.y + inset_y + row * line_height))
    else:
        text_surf = font.render(text, True, text_color)
        text_x = _text_box_text_x(rect, inner, text_surf.get_width(), pad_x, active)
        surface.blit(text_surf, text_surf.get_rect(midleft=(text_x, rect.centery)))
    surface.set_clip(old_clip)


class TextField:
    """A text entry box with optional word wrapping and the same interface as Button
    (.rect, .visible, .handle_event(event), .draw(surface)) so it can sit in a
    screen's `self.elements` list and get events/drawing for free.

    Click to focus; typing while focused edits `.text`. Enter calls on_submit
    (if given) and unfocuses; Escape or closing the phone keyboard just
    unfocuses. Screens that need Tab-like
    behaviour between fields should defocus other fields themselves on click.
    on_change receives the new text after each edit, for a screen that applies
    the value while the player types. A numeric field accepts whole numbers, or
    decimals when `decimal` is set. A disabled field shows muted text and
    ignores edits. The mouse and the arrow keys place the caret and select text.
    Ctrl, or Cmd on a Mac, works with A, C, X, V, Z, and Y. A single-line field
    is one row that moves sideways to show the caret. A wrapped field scrolls.
    An empty field shows its placeholder. `background` holds the options of
    draw_text_input_background for a field that does not have the usual look.
    """
    WRAP_INSET_Y = 4
    WRAP_SCROLLBAR_WIDTH = 15
    UNDO_LIMIT = 200
    # The border of a single-line field. No text shows on it.
    EDGE = 3
    MOVE_KEYS = (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_UP, pygame.K_DOWN, pygame.K_HOME, pygame.K_END)
    # The keys that do something with Ctrl. The others type nothing.
    EDIT_SHORTCUT_KEYS = (pygame.K_c, pygame.K_x, pygame.K_v, pygame.K_BACKSPACE, pygame.K_DELETE, pygame.K_RETURN, pygame.K_ESCAPE)

    def __init__(self, x, y, width, height, initial_text="", numeric=False,
                max_length=None, on_submit=None, label=None, on_change=None, pad_x=8, font_preset="normal", *, wrap=False,
                decimal=False, placeholder=None, background=None):
        self.rect = pygame.Rect(x, y, width, height)
        self._text = str(initial_text)
        self.numeric = numeric
        self.decimal = decimal
        self.max_length = max_length
        self.on_submit = on_submit
        self.label = label
        self.on_change = on_change
        self.pad_x = pad_x
        self.font_preset = font_preset
        self.text_color = c.COLOR_WHITE
        self.wrap = wrap
        self.placeholder = placeholder
        self.background = background or {}
        self.visible = True
        self.disabled = False
        self.active = False
        self.click_guard = None
        # ScrollState's scrollbar renderer imports this widget module.
        from ui.widgets.scroll_state import ScrollState

        self._text_scroll = ScrollState()
        # How far the text of a single-line field is to the left, so that the caret shows.
        self._side_offset = 0
        self._selecting = False
        self._undo, self._redo = deque(maxlen=self.UNDO_LIMIT), []
        self._reset_editing()

    @property
    def text(self):
        return self._text

    @text.setter
    def text(self, text):
        """A screen shows another text. The player did not type it, so on_change does not get it."""
        if text != self._text:
            self._text = text
            self._reset_editing()

    def _reset_editing(self):
        self._caret = self._anchor = len(self._text)
        self._caret_row = None
        self._text_scroll.value = 0
        self._line_cache = None
        self._undo.clear()
        self._redo.clear()
        # Typed letters of one word are one step for undo.
        self._last_step = None

    def _valid_char(self, ch):
        return ch.isprintable()

    def _valid_number_char(self, ch, before, after):
        """Whether a number can have this character between the text before it and the text after it."""
        if ch == "-":
            return not before and "-" not in after
        return not after.startswith("-") and (ch.isdigit() or self.decimal and ch == "." and "." not in before + after)

    def handle_event(self, event):
        if not self.visible:
            return

        if event.type == mobile_keyboard.KEYBOARD_DISMISSED:
            self.active = False
            self.cancel_pointer_input()
            return

        if event.type == pygame.WINDOWFOCUSLOST:
            self.cancel_pointer_input()
            return

        if event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.MOUSEMOTION, pygame.MOUSEWHEEL):
            self._handle_pointer(event)
            return

        if self.disabled or not self.active or event.type != pygame.KEYDOWN:
            return

        status = self._edit_text(event)
        if status == "SUBMIT":
            self.active = False
            if self.on_submit:
                self.on_submit()
        elif status == "CANCEL":
            self.active = False

    def set_text(self, text):
        """Replace the field text and reset the caret, the scroll state, and undo."""
        text = str(text)
        is_new = text != self._text
        self._text = text
        self._reset_editing()
        if is_new and self.on_change:
            self.on_change(text)

    def apply_edit(self, text, caret):
        """Change the text as one step for undo, and scroll to the caret."""
        self._set_text(text)
        self._place_caret(caret)
        _font, _view, line_height, lines = self._wrapped_layout()
        self._text_scroll.value = -self._wrapped_row(lines) * line_height
        self._text_scroll.scroll_by(0)

    def _set_text(self, text, step=None):
        """Change the text. Changes in sequence with the same `step` are one step for undo."""
        if text == self._text:
            return
        if step is None or step != self._last_step:
            self._undo.append((self._text, self._caret))
        self._last_step = step
        self._redo.clear()
        self._text = text
        if self.on_change:
            self.on_change(text)

    def _travel(self, source, target):
        """Undo or redo one step."""
        self._last_step = None
        if source:
            target.append((self._text, self._caret))
            self._text, caret = source.pop()
            self._place_caret(caret)
            self._reveal_caret()
            if self.on_change:
                self.on_change(self._text)

    def _reveal_caret(self):
        _font, view, line_height, lines = self._wrapped_layout()
        self._text_scroll.ensure_row_visible(self._wrapped_row(lines), line_height, view.height)

    @property
    def selection(self):
        """(start, end) of the selected text. Both are the place of the caret if the player selected nothing."""
        return tuple(sorted((self._caret, self._anchor)))

    @property
    def selected_text(self):
        start, end = self.selection
        return self.text[start:end]

    @property
    def is_selecting(self):
        """Whether the player holds the mouse button to select text."""
        return self._selecting

    def take_focus(self, other):
        """Continue where the player types in another field, after a screen built its fields again."""
        self.active = other.active
        self._caret, self._anchor, self._text_scroll.value = other._caret, other._anchor, other._text_scroll.value
        self._side_offset = other._side_offset
        if self.text == other.text:
            self._undo, self._redo = other._undo, other._redo

    def cancel_pointer_input(self):
        self._selecting = False
        self._text_scroll.cancel()

    def _text_font(self):
        return fonts.get(self.font_preset)

    def _text_view(self):
        """The area of the text, and of the scrollbar of a wrapped field."""
        if self.wrap:
            return self.rect.inflate(-2 * self.pad_x, -2 * self.WRAP_INSET_Y)
        font = self._text_font()
        # The row can be higher than the field.
        return pygame.Rect(self.rect.x + self.pad_x, self.rect.centery - font.get_height() // 2,
                           max(1, self.rect.width - self.pad_x - self.EDGE), font.get_linesize())

    def _text_left(self, view):
        """The x position of the start of each row."""
        return view.x - self._side_offset

    def _show_caret_sideways(self, font, view):
        """Move the text of a single-line field, so that the caret shows. A field without focus shows the start."""
        if self.wrap or not self.active:
            self._side_offset = 0
            return
        caret, room = font.size(self.text[:self._caret])[0], view.width - 1
        offset = min(max(self._side_offset, caret - room), caret)
        self._side_offset = max(0, min(offset, font.size(self.text)[0] - room))

    def _line_spans(self, font, width):
        return wrap_paragraph_spans(self.text, font, width) if self.wrap else [(0, len(self.text))]

    def _wrapped_layout(self):
        font = self._text_font()
        view = self._text_view()
        if self.wrap:
            view.width = max(1, view.width - self.WRAP_SCROLLBAR_WIDTH)
        line_height = font.get_linesize()
        cache_key = (self.text, font, view.width)
        if self._line_cache is None or self._line_cache[0] != cache_key:
            self._line_cache = cache_key, self._line_spans(font, view.width)
        lines = self._line_cache[1]
        self._text_scroll.limit = min(0, view.height - len(lines) * line_height)
        self._text_scroll.scroll_by(0)
        if not self._text_scroll.limit:
            self._text_scroll.track = self._text_scroll.handle = None
            self._text_scroll.cancel()
        self._caret = min(self._caret, len(self.text))
        self._anchor = min(self._anchor, len(self.text))
        return font, view, line_height, lines

    def _wrapped_index(self, font, line, x):
        start, end = line
        width_at = lambda index: font.size(self.text[start:index])[0]
        right = min(end, start + bisect_right(range(start, end + 1), x, key=width_at))
        left = max(start, right - 1)
        return min((left, right), key=lambda index: abs(x - width_at(index)))

    def _wrapped_row(self, lines):
        if self._caret_row is not None and self._caret_row < len(lines):
            start, end = lines[self._caret_row]
            if start <= self._caret <= end:
                return self._caret_row
        return bisect_right(lines, self._caret, key=lambda line: line[0]) - 1

    def _place_caret(self, index, row=None, *, extend=False):
        self._caret, self._caret_row = index, row
        if not extend:
            self._anchor = index

    def _handle_pointer(self, event):
        scroll = self._text_scroll
        if event.type == pygame.MOUSEBUTTONDOWN:
            self._last_step = None
        if event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            self.cancel_pointer_input()
            return
        if event.type == pygame.MOUSEWHEEL:
            if self.rect.collidepoint(getattr(event, "pos", None) or pygame.mouse.get_pos()):
                _, _, line_height, _ = self._wrapped_layout()
                scroll.scroll_by(event.y * line_height)
            return
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self.cancel_pointer_input()
            font, view, line_height, lines = self._wrapped_layout()
            if scroll.press_scrollbar(event.pos):
                return
            is_hit = (not self.disabled and self.rect.collidepoint(event.pos)
                      and (self.click_guard is None or self.click_guard()))
            self.active = is_hit
            if not is_hit:
                return
            self._selecting = True
            extend = bool(pygame.key.get_mods() & pygame.KMOD_SHIFT)
        elif event.type == pygame.MOUSEMOTION:
            if scroll.bar_drag:
                scroll.snap(event.pos)
                return
            if not self.active or not self._selecting or self.disabled:
                return
            extend = True
            font, view, line_height, lines = self._wrapped_layout()
        else:
            return

        x, y = event.pos
        if event.type == pygame.MOUSEMOTION and not view.top <= y < view.bottom:
            scroll.scroll_by(line_height if y < view.top else -line_height)
            y = max(view.top, min(view.bottom - 1, y))
        row = (y - view.y - round(scroll.value)) // line_height
        row = min(len(lines) - 1, max(0, row))
        self._place_caret(self._wrapped_index(font, lines[row], x - self._text_left(view)), row, extend=extend)

    @staticmethod
    def _is_shortcut(event):
        """Whether Ctrl, or Cmd on a Mac, is down. AltGr reports Ctrl and Alt, and many keyboards need it to type brackets."""
        mods = getattr(event, "mod", 0)
        return bool(mods & (pygame.KMOD_CTRL | pygame.KMOD_GUI)) and not mods & pygame.KMOD_ALT

    def _edit_text(self, event):
        font, view, line_height, lines = self._wrapped_layout()
        key = event.key
        extend = bool(getattr(event, "mod", 0) & pygame.KMOD_SHIFT)
        shortcut = self._is_shortcut(event)
        start, end = self.selection
        row = self._wrapped_row(lines)
        if shortcut and key in (pygame.K_z, pygame.K_y):
            if key == pygame.K_y or extend:
                self._travel(self._redo, self._undo)
            else:
                self._travel(self._undo, self._redo)
            return "TYPING"
        if key in self.MOVE_KEYS or shortcut and key in (pygame.K_a, pygame.K_c):
            self._last_step = None
        if shortcut and key == pygame.K_a:
            self._anchor = 0
            self._place_caret(len(self.text), extend=True)
        elif key in (pygame.K_LEFT, pygame.K_RIGHT):
            step = -1 if key == pygame.K_LEFT else 1
            index = max(0, min(len(self.text), self._caret + step))
            if not extend and start != end:
                index = start if step < 0 else end
            self._place_caret(index, extend=extend)
        elif key in (pygame.K_UP, pygame.K_DOWN):
            x = font.size(self.text[lines[row][0]:self._caret])[0]
            target_row = max(0, min(len(lines) - 1, row + (-1 if key == pygame.K_UP else 1)))
            self._place_caret(self._wrapped_index(font, lines[target_row], x), target_row, extend=extend)
        elif key in (pygame.K_HOME, pygame.K_END):
            if shortcut:
                row = 0 if key == pygame.K_HOME else len(lines) - 1
            self._place_caret(lines[row][int(key == pygame.K_END)], row, extend=extend)
        elif shortcut and key not in self.EDIT_SHORTCUT_KEYS:
            return "TYPING"
        else:
            step = None
            if shortcut and key in (pygame.K_c, pygame.K_x):
                if start == end or not _copy_to_clipboard(self.text[start:end]) or key == pygame.K_c:
                    return "TYPING"
                inserted = ""
            elif key in (pygame.K_BACKSPACE, pygame.K_DELETE):
                step = key
                if start == end:
                    if key == pygame.K_BACKSPACE:
                        start = max(0, start - 1)
                    else:
                        end = min(len(self.text), end + 1)
                inserted = ""
            else:
                capacity = None if self.max_length is None else max(0, self.max_length - len(self.text) + end - start)
                before, after = self.text[:start], self.text[end:]

                def is_valid(ch):
                    nonlocal before
                    if not self._valid_char(ch) or self.numeric and not self._valid_number_char(ch, before, after):
                        return False
                    before += ch
                    return True

                inserted, status = process_text_input(event, "", max_length=capacity, validation_func=is_valid)
                if not inserted:
                    return status
                if start == end and inserted == event.unicode and (inserted.isalnum() or inserted == "_"):
                    step = "word"
            after = len(self.text) - end
            self._set_text(self.text[:start] + inserted + self.text[end:], step)
            # A field can remove characters before the caret, such as zeros in front of a number.
            self._place_caret(max(0, len(self.text) - after))
            _, view, line_height, lines = self._wrapped_layout()
        self._text_scroll.ensure_row_visible(self._wrapped_row(lines), line_height, view.height)
        return "TYPING"

    def _draw_background(self, surface):
        draw_text_input_background(surface, self.rect, self.active, **self.background)

    def _draw_caret(self, surface, color, x, y, height):
        pygame.draw.line(surface, color, (x, y), (x, y + height - 1))

    def _draw_text(self, surface, text_color):
        self._draw_background(surface)
        font, view, line_height, lines = self._wrapped_layout()
        self._show_caret_sideways(font, view)
        scroll, text_left = self._text_scroll, self._text_left(view)
        old_clip = surface.get_clip()
        surface.set_clip((view if self.wrap else self.rect.inflate(-2 * self.EDGE, -4)).clip(old_clip))
        if self.placeholder and not self.text:
            surface.blit(font.render(self.placeholder, True, c.UI_TEXT_MUTED), (text_left, view.y))
        selection_start, selection_end = self.selection
        caret_row = self._wrapped_row(lines)
        for row, (start, end) in enumerate(lines):
            y = view.y + row * line_height + round(scroll.value)
            if y + line_height <= view.top or y >= view.bottom:
                continue
            if self.active and selection_start < end and selection_end > start and selection_start != selection_end:
                left = font.size(self.text[start:max(start, selection_start)])[0]
                right = font.size(self.text[start:min(end, selection_end)])[0]
                surface.fill(c.UI_ACCENT_BLUE, (text_left + left, y, right - left, line_height))
            surface.blit(font.render(self.text[start:end], True, text_color), (text_left, y))
            if self.active and row == caret_row:
                x = min(view.right - 1, text_left + font.size(self.text[start:self._caret])[0])
                self._draw_caret(surface, text_color, x, y, font.get_height())
        surface.set_clip(old_clip)
        if scroll.limit:
            scroll.draw_scrollbar(surface, self.rect.right - self.WRAP_SCROLLBAR_WIDTH - self.WRAP_INSET_Y,
                                  view.y, view.height, self.WRAP_SCROLLBAR_WIDTH)

    def draw(self, surface):
        if not self.visible:
            return

        if self.label:
            label_font = fonts.get("normal")
            label_surf = label_font.render(self.label, True, c.UI_TEXT_BRIGHT)
            surface.blit(label_surf, label_surf.get_rect(midright=(self.rect.x - 10, self.rect.centery)))

        self._draw_text(surface, c.UI_TEXT_MUTED if self.disabled else self.text_color)


class MainTextField(TextField):
    """The only text field of a screen, which takes the keys without a click.

    A focused field keeps the phone keyboard open. With the phone keyboard, the
    field thus has focus only after the player taps it, until the player taps
    elsewhere or closes the keyboard.
    """

    @property
    def focused(self):
        """Whether the field holds the keyboard focus, also while it is disabled."""
        return self._tapped or not mobile_keyboard.uses_phone_keyboard()

    @property
    def active(self):
        return self.focused and not self.disabled

    @active.setter
    def active(self, active):
        self._tapped = active


def field_text(get_field):
    """A property for the text of a field, so that a screen reads and sets it under its own name."""
    return property(lambda screen: get_field(screen).text,
                    lambda screen, text: setattr(get_field(screen), "text", text))


def _copy_to_clipboard(text):
    try:
        pygame.scrap.put_text(text)
    except (AttributeError, pygame.error):
        # Clipboard access is optional on SDL targets without pygame.scrap.
        return False
    return True


def _clipboard_text():
    """Returns OS clipboard text, or an empty string when it is unavailable."""

    def as_text(value):
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="ignore").replace("\x00", "")
        return str(value).replace("\x00", "")

    try:
        if hasattr(pygame.scrap, "get_text"):
            clip_text = pygame.scrap.get_text()
            if clip_text:
                return as_text(clip_text)
        if not pygame.scrap.get_init():
            pygame.scrap.init()
        clip_bytes = pygame.scrap.get(pygame.SCRAP_TEXT)
        if not clip_bytes:
            raise RuntimeError("SDL clipboard is empty")
        return as_text(clip_bytes)
    except (pygame.error, RuntimeError, AttributeError, NotImplementedError):
        # Clipboard support is optional on some SDL targets. On macOS, the
        # bundled app can have an SDL clipboard that is unavailable even when
        # the system clipboard is populated, so use Apple's built-in command
        # line clipboard reader as a fallback.
        if sys.platform == "darwin":
            try:
                result = subprocess.run(
                    ["/usr/bin/pbpaste"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=1,
                )
                if result.returncode == 0:
                    return as_text(result.stdout)
            except (OSError, subprocess.SubprocessError):
                pass

        # Typing should continue to work normally when a platform does not
        # provide clipboard access.
        return ""


def process_text_input(event, current_text, max_length=None, validation_func=None):
    if event.type != pygame.KEYDOWN:
        return current_text, "TYPING"

    if event.key == pygame.K_BACKSPACE:
        return current_text[:-1], "TYPING"
    elif event.key == pygame.K_RETURN:
        return current_text, "SUBMIT"
    elif event.key == pygame.K_ESCAPE:
        return current_text, "CANCEL"
    elif ((event.key == pygame.K_v and
           ((getattr(event, "mod", 0) | pygame.key.get_mods()) & (pygame.KMOD_CTRL | pygame.KMOD_GUI))) or
          (event.key == pygame.K_INSERT and
           ((getattr(event, "mod", 0) | pygame.key.get_mods()) & pygame.KMOD_SHIFT))):
        for char in _clipboard_text():
            if max_length is not None and len(current_text) >= max_length:
                break
            if validation_func:
                if validation_func(char):
                    current_text += char
            elif char.isprintable():
                current_text += char
        return current_text, "TYPING"
    else:
        if max_length is not None and len(current_text) >= max_length:
            return current_text, "TYPING"

        char = event.unicode
        
        if validation_func:
            if not validation_func(char):
                return current_text, "TYPING"
        elif not char.isprintable():
            return current_text, "TYPING"

        return current_text + char, "TYPING"

def draw_icon_row(surface, font, base_text, entries, x, y, color,
                  icon_size=None, icon_gap=4, empty_text=None):
    """Draws "<label>  [icon] value  [icon] value ..." on one line.

    Every stat line in the game (costs, yields, combat, bombardment) is this
    same shape, so they all funnel through here; the callers below only differ
    in which icons they pick and how the values are formatted.

    `entries` is a sequence of (icon_name, display_text) pairs, already
    filtered and formatted by the caller. Text can also be a sequence of
    (text, color) parts. `icon_size` defaults to the font
    height so icons line up with the text; pass a number to pin it.

    Returns the x position just past the last thing drawn, so callers can
    chain multiple colored segments onto the same line.
    """
    base_surf = font.render(base_text, True, color)
    surface.blit(base_surf, (x, y))
    curr_x = x + base_surf.get_width()

    size = max(16, font.get_height()) if icon_size is None else icon_size

    for icon_name, display_text in entries:
        icon_surf = scale_icon(icon_name, size)
        if icon_surf:
            surface.blit(icon_surf, (curr_x, y + 2))
            curr_x += size + icon_gap

        parts = ((display_text, color),) if isinstance(display_text, str) else display_text
        for index, (text, text_color) in enumerate(parts):
            suffix = "   " if index == len(parts) - 1 else ""
            val_surf = font.render(text + suffix, True, text_color)
            surface.blit(val_surf, (curr_x, y))
            curr_x += val_surf.get_width()

    if not entries and empty_text:
        empty_surf = font.render(empty_text, True, color)
        surface.blit(empty_surf, (curr_x, y))
        curr_x += empty_surf.get_width()

    return curr_x

def draw_wrapped_icon_row(surface, font, entries, x, y, color, max_width,
                          line_height=None, icon_size=None, icon_gap=4):
    """Draws an icon/value row that wraps complete entries to new lines.

    Unlike character-wrapping text, an icon and its value always stay together.
    The returned position is the end of the final line, which is useful to
    callers that want to place another label after the wrapped content.
    """
    line_height = font.get_height() if line_height is None else line_height
    end_x = x
    end_y = y
    line_end = x + max(1, max_width)
    size = max(16, font.get_height()) if icon_size is None else icon_size

    for icon_name, display_text in entries:
        icon_surf = scale_icon(icon_name, size)
        value_surf = font.render(f"{display_text}   ", True, color)
        entry_width = value_surf.get_width()
        if icon_surf:
            entry_width += size + icon_gap

        if end_x > x and end_x + entry_width > line_end:
            end_x = x
            end_y += line_height

        if icon_surf:
            surface.blit(icon_surf, (end_x, end_y + 2))
            end_x += size + icon_gap
        surface.blit(value_surf, (end_x, end_y))
        end_x += value_surf.get_width()

    return end_x, end_y

def get_combat_stat_entries(atk, df, hp, spd, labeled=True, defense_bonus=0):
    """Builds the same combat-stat entries used by ``draw_combat_stats``."""
    defense_text = queries.format_number(df)
    if defense_bonus:
        defense_text += f" + {queries.format_number(defense_bonus)}"

    if labeled:
        stats = [
            (c.ICON_ATTACK, f"ATK: {queries.format_number(atk)}"),
            (c.ICON_DEFENSE, f"DEF: {defense_text}"),
            (c.ICON_HEALTH, f"HP: {queries.format_number(hp)}"),
            (ICON_SPEED, f"SPD: {queries.format_number(spd)}"),
        ]
    else:
        stats = [
            (c.ICON_ATTACK, queries.format_number(atk)),
            (c.ICON_DEFENSE, defense_text),
            (c.ICON_HEALTH, queries.format_number(hp)),
            (ICON_SPEED, queries.format_number(spd)),
        ]
    if not df and not defense_bonus:
        stats.pop(1)
    return stats

def get_bombardment_stat_entries(dmg, rng, labeled=True):
    """Builds the entries used by ``draw_bombardment_stats``."""
    if labeled:
        return [(c.ICON_BOMBARDMENT, f"DMG: {queries.format_number(dmg)}"),
                (ICON_BOMBARD_RANGE, f"RNG: {queries.format_number(rng)}")]
    return [(c.ICON_BOMBARDMENT, queries.format_number(dmg)),
            (ICON_BOMBARD_RANGE, queries.format_number(rng))]

def draw_resource_string(surface, font, base_text, mat, man, fuel, x, y, color, is_yield=False,
                         *, previous_values=None, previous_color=None):
    """Resource row, optionally comparing previous and new values per resource.

    Resources are omitted when both their previous and new values are zero.
    """
    entries = []
    for resource, val in (("materials", mat), ("manpower", man), ("fuel", fuel)):
        try:
            numeric = float(val)
        except (ValueError, TypeError):
            continue
        previous = 0 if previous_values is None else previous_values[resource]
        if numeric == 0 and previous == 0:
            continue

        values = (val,) if previous_values is None else (previous, val)
        formatted = []
        for value in values:
            text = queries.format_number(value)
            if is_yield and float(value) > 0 and not text.startswith("+"):
                text = f"+{text}"
            formatted.append(text)
        display_val = formatted[0] if previous_values is None else (
            (f"{formatted[0]} -> ", color if previous_color is None else previous_color),
            (formatted[1], color))
        entries.append((RESOURCE_ICONS[resource], display_val))

    # 16px icons and a 20px step, rather than the font-height sizing the stat
    # rows use, keeps the resource glyphs at their long-standing HUD size.
    return draw_icon_row(surface, font, base_text, entries, x, y, color,
                          icon_size=16, icon_gap=4,
                          empty_text="None" if is_yield else "Free")

def draw_combat_stats(surface, font, base_text, atk, df, hp, spd, x, y, color,
                      labeled=True, defense_bonus=0):
    """Attack/defense/health/speed row.

    Defense is hidden entirely when both base defense and its optional tile
    bonus are 0, the same way a free resource cost is hidden in
    draw_resource_string.  A tile bonus is shown separately as ``base + bonus``
    (for example ``0 + 50`` for infantry on a level-5 fort).
    `labeled=False` drops the "ATK:"-style prefixes and shows bare numbers
    next to each icon, for compact single-line layouts.
    """
    stats = get_combat_stat_entries(atk, df, hp, spd, labeled, defense_bonus)
    return draw_icon_row(surface, font, base_text, stats, x, y, color)

def draw_bombardment_stats(surface, font, dmg, rng, x, y, color, base_text="Bombardment:   ", labeled=True):
    """Bombardment damage/range row.
    Caller is responsible for only calling this for units that can bombard."""
    entries = get_bombardment_stat_entries(dmg, rng, labeled)
    return draw_icon_row(surface, font, base_text, entries, x, y, color)

def draw_time_stat(surface, font, turns, x, y, color, icon_name="Clock"):
    """Single 'clock icon + turn count' stat, used where a full "Build Time:
    N turns" label would take up too much space (e.g. compact list rows)."""
    return draw_icon_row(surface, font, "", [(icon_name, str(turns))], x, y, color,
                          icon_size=16, icon_gap=4)

def draw_stat_separator(surface, font, x, y, color=(130, 130, 130)):
    """Draws a '| ' divider between differently-colored stat segments packed
    onto the same line, and returns the x position just past it."""
    sep_surf = font.render("| ", True, color)
    surface.blit(sep_surf, (x, y))
    return x + sep_surf.get_width()
