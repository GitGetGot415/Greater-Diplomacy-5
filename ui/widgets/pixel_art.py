"""Pixel-art controls and canvas editing shared by the country and general editors."""

from functools import lru_cache

import pygame

import data.constants as c
from ui.widgets import ui_elements


# https://smilebasic.com/en/e-manual/manual28/
EDITOR_COLOR_PALETTE = (
    c.COLOR_BLACK,            # Black
    (32,32,32),         # Very Dark Grey
    (64,64,64),         # Dark Grey
    (96,96,96),         # Darkish Grey
    (128,128,128),      # Grey
    (196,196,196),      # Light Grey
    (220,220,220),      # Very Light Grey
    c.COLOR_WHITE,      # White

    (255,96,96),        # Light Red
    (255,200,20),       # Light Orange
    (255,255,128),      # Light Yellow
    (96,255,128),       # Lime
    (128,255,255),      # Light Indigo
    (64,64,255),        # Light Blue
    (200,64,255),       # Light Purple
    (255,128,255),      # Light Pink

    (255,0,0),          # Red
    (255,160,16),       # Orange
    (255,255,32),       # Yellow
    (0,192,0),          # Green
    (80,200,255),       # Indigo
    (0,0,255),          # Blue
    (160,32,255),       # Purple
    (255,96,208),       # Pink

    (196,0,0),          # Dark Red
    (200,120,12),       # Dark Orange
    (200,200,0),        # Dark Yellow
    (0,128,0),          # Dark Green
    (60,160,200),       # Dark Indigo
    (0,0,196),          # Dark Blue
    (120,16,200),       # Dark Purple
    (200,80,160),       # Dark Pink

    # (160,128,96),       # Oak Tree
    # (255,208,160),      # White Skin

    (128,0,0),          # Very Dark Red
    (160,80,10),        # Brown
    (128,128,0),        # Very Dark Yellow
    (0,64,0),           # Very Dark Green
    (32,128,160),       # Very Dark Indigo
    (0,0,128),          # Very Dark Blue
    (80,12,160),        # Very Dark Purple
    (160,60,120),       # Very Dark Pink

    # (128,0,128),        # Austria-Hungary
)


def swatch_buttons(x, y, columns, step, set_color):
    buttons = []
    for index, color in enumerate(EDITOR_COLOR_PALETTE):
        row, column = divmod(index, columns)
        button = ui_elements.Button(x + column * step, y + row * step, "small_square", "grey", "",
                                    lambda value=color: set_color(value), show_text=False)
        button.set_colors(color)
        button.shading = False
        buttons.append(button)
    return buttons


def tool_buttons(x, y, step, selected, set_tool):
    tools = (("PICKER", "Color Picker", "color_picker"), ("BRUSH", "Brush", "brush"), ("FILL", "Fill", "paint"))
    return [ui_elements.Button(x + index * step, y, "small_square", "blue" if tool == selected else "grey", label,
                               lambda value=tool: set_tool(value), image=ui_elements.UI_ICONS.get(icon), show_text=False)
            for index, (tool, label, icon) in enumerate(tools)]


def history_buttons(x, y, step, undo, redo):
    buttons = []
    for index, (label, callback) in enumerate((("Undo", undo), ("Redo", redo))):
        button = ui_elements.Button(x + index * step, y, "small_square", "grey", label, callback)
        button.fit_text = button.fit_single_line = True
        buttons.append(button)
    return buttons


@lru_cache(maxsize=4)
def transparency_checkerboard(size, square):
    """Make a display background for pixels with alpha."""
    background = pygame.Surface(size)
    background.fill(c.COLOR_WHITE)
    for row, y in enumerate(range(0, size[1], square)):
        start_x = 0 if row % 2 else square
        for x in range(start_x, size[0], 2 * square):
            background.fill((192, 192, 192), (x, y, square, square))
    return background


def load_canvas_image(path, size, *, keep_alpha):
    image = pygame.image.load(path)
    if not keep_alpha:
        image = image.convert()
    return pygame.transform.scale(image.convert_alpha(), size)


def apply_tool(canvas, rect, position, tool, color, is_click):
    """Paint the canvas or return the color selected by the picker."""
    x = (position[0] - rect.x) * canvas.get_width() // rect.width
    y = (position[1] - rect.y) * canvas.get_height() // rect.height
    if tool == "BRUSH":
        canvas.set_at((x, y), color)
    elif is_click and tool == "FILL":
        target = canvas.get_at((x, y))
        if target == color:
            return None
        stack = [(x, y)]
        width, height = canvas.get_size()
        while stack:
            x, y = stack.pop()
            if 0 <= x < width and 0 <= y < height and canvas.get_at((x, y)) == target:
                canvas.set_at((x, y), color)
                stack.extend(((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)))
    elif is_click and tool == "PICKER":
        return canvas.get_at((x, y))
    return None


class CanvasHistory:
    """Undo and redo actions on canvases and their immutable metadata."""

    def __init__(self, *values):
        self._states = [self._copy(values)]
        self._index = 0

    @staticmethod
    def _copy(values):
        return tuple(value.copy() if isinstance(value, pygame.Surface) else value for value in values)

    @property
    def can_undo(self):
        return self._index > 0

    @property
    def can_redo(self):
        return self._index < len(self._states) - 1

    def record(self, *values):
        del self._states[self._index + 1:]
        self._states.append(self._copy(values))
        self._states = self._states[-30:]
        self._index = len(self._states) - 1

    def undo(self):
        self._index -= 1
        return self._copy(self._states[self._index])

    def redo(self):
        self._index += 1
        return self._copy(self._states[self._index])

