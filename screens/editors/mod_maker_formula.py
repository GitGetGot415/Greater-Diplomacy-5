"""The formula of one value in the Mod Maker: a text field, a graph of all levels, and examples.

data/mod_changes.py calculates the results. This view only shows them below the row of the value.
"""

import pygame

import data.constants as c
from data import formulas, mod_changes, unit_variants
from ui.dialogs import pickers
from ui.rendering.font_manager import fonts
from ui.widgets.ui_elements import TextField, draw_pixel_panel

#: (name, formula) of the formulas that a player can start from.
EXAMPLES = (
    ("Straight Line", "first * (1 + 0.1 * (level - 1))"),
    ("Exponential", "first * 1.05 ^ (level - 1)"),
    ("Slows Down", "first * sqrt(level)"),
    ("Doubles Every 10 Levels", "first * 2 ^ floor((level - 1) / 10)"),
    ("Steeper Than the Game", "game * 1.02 ^ (level - 1)"),
    ("Game with a Limit", "min(game, first * 10)"),
    ("Highest Level First", "first * (levels - level + 1)"),
    ("Wave", "game * (1 + 0.25 * sin(level / 3))"),
)


class FormulaEditor:
    """The open formula of the Mod Maker. It is as high as some rows of the values, directly below its own row."""
    ROWS = 5
    FIELD_H, GAP = 30, 10
    GRAPH_W, WORD_W, WORD_H, LINE_W = 560, 56, 16, 16
    GAME_COLOR, NEW_COLOR, WORD_COLOR = (150, 150, 155), c.COLOR_SUCCESS_GREEN, (120, 190, 255)
    GRAPH_COLOR, GRAPH_BORDER, GRID_COLOR, MARK_COLOR = (24, 24, 26), (70, 70, 74), (52, 52, 56), (110, 110, 116)

    def __init__(self, maker):
        self.maker = maker
        #: The path of the value whose formula is open, or None.
        self.path = None
        self._field = None
        #: The formula of the game for the open value. The player starts from it.
        self._game_formula = ""
        #: {path: the formula, or the change with a number, that the player left for the other kind of change}
        self._formulas, self._numbers = {}, {}

    # ------------------------------------------------------------------ #
    #                              THE DRAFT                              #
    # ------------------------------------------------------------------ #

    def text(self, path):
        change = self.maker.change_at(path)
        return str(change[mod_changes.FORMULA]) if mod_changes.is_formula(change) else ""

    def switch(self, path, operation):
        """The change of a value after the player goes to or from a formula. The formula and the number both come back later."""
        if operation == mod_changes.FORMULA:
            number = self._numbers[path] = self.maker.change_at(path)
            text = self._formulas.get(path) or _number_formula(number)
            return {operation: text} if text else None
        self._formulas[path] = self.text(path)
        number = self._numbers.get(path)
        if number is None:
            return None
        return {operation: next(iter(number.values())) if isinstance(number, dict) else number}

    def forget(self, path):
        self._formulas.pop(path, None)
        self._numbers.pop(path, None)

    def type(self, text):
        """The formula of the game itself is not a change."""
        self.maker.set_formula(self.path, "" if text == self._game_formula else text)

    def pick_example(self):
        def picked(text):
            self.type(text)
            self.open(self.path)

        pickers.open_listbox_selector(self.maker, "Examples", "Formula:", list(EXAMPLES), picked)

    # ------------------------------------------------------------------ #
    #                               LAYOUT                                #
    # ------------------------------------------------------------------ #

    def open(self, path):
        """Show the formula of a value, and let the player type in it."""
        self.path = path
        self.maker.reveal_formula()
        self.maker.refresh_ui()
        if self._field:
            self._field.active = True

    def close(self):
        self.path = None
        self.maker.refresh_ui()

    def build(self, row, area):
        """Add the controls. The area is part of the values, and scrolls with them."""
        maker, right = self.maker, area.right - 10
        self._game_formula = unit_variants.variant_formula(maker.item, row.path[-1]) or formulas.game_formula(row.values)
        self._field = TextField(area.x, area.y + 2, right - area.x, self.FIELD_H, self.text(self.path) or self._game_formula,
                                max_length=formulas.MAX_LENGTH, placeholder=self._game_formula, on_change=self.type, on_submit=self.close)
        done = maker.button(right - maker.RESET_W, self._graph_rect(area).bottom - maker.FIELD_H, maker.RESET_W, "light_blue", "Done", self.close,
                            preset="tiny_square")
        done.rect.height = maker.FIELD_H
        for element in (self._field, done):
            maker.add_pane_row("values", element)

    def _graph_rect(self, area):
        top = area.y + 2 + self.FIELD_H + self.GAP
        return pygame.Rect(area.x, top, self.GRAPH_W, area.bottom - self.GAP - top)

    # ------------------------------------------------------------------ #
    #                              RENDERING                              #
    # ------------------------------------------------------------------ #

    def draw(self, surface, row, area):
        graph, font = self._graph_rect(area), fonts.get("small")
        try:
            new = self.maker.new_values(row) if self.maker.has_change(row) else None
        except ValueError:
            new = None
        self._draw_graph(surface, graph, font, row.values, new)
        x, y = graph.right + self.GAP + 6, graph.y
        # The longest line is not the last one, because the Done button is at the right of that.
        for word, meaning in {formulas.PIECEWISE: "(level, value, added per level)", **mod_changes.formula_words(self.maker.item)}.items():
            name = surface.blit(font.render(word, True, self.WORD_COLOR), (x, y))
            surface.blit(font.render(meaning, True, self.GAME_COLOR), (max(x + self.WORD_W, name.right + 6), y))
            y += self.WORD_H
        y = graph.bottom - self.WORD_H
        for color, text in ((self.GAME_COLOR, "Game"), (self.NEW_COLOR, "New")):
            surface.fill(color, (x, y + font.get_height() // 2, self.LINE_W, 3))
            label = surface.blit(font.render(text, True, self.GAME_COLOR), (x + self.LINE_W + 6, y))
            x = label.right + self.GAP

    def _draw_graph(self, surface, rect, font, game, new):
        draw_pixel_panel(surface, rect, self.GRAPH_COLOR, self.GRAPH_BORDER, gradient_strength=0, border_width=1)
        shown = [*game, *(new or ())]
        low, high = min(0, *shown), max(0, *shown)
        high = high if high > low else low + 1
        marks = [(low + (high - low) * part, font.render(_axis_text(low + (high - low) * part, high - low), True, self.GAME_COLOR))
                 for part in (0, 0.5, 1)]
        left = max(label.get_width() for _value, label in marks) + 2 * self.GAP
        # The names of the first and last level are below the lines.
        plot = pygame.Rect(rect.x + left, rect.y + self.GAP, rect.width - left - 3 * self.GAP, rect.height - 2 * self.GAP - font.get_height())

        def place(index, value):
            return (plot.x + index * plot.width / max(1, len(game) - 1), plot.bottom - (value - low) / (high - low) * plot.height)

        for value, label in marks:
            y = place(0, value)[1]
            pygame.draw.line(surface, self.GRID_COLOR, (plot.x, y), (plot.right, y))
            surface.blit(label, label.get_rect(midright=(plot.x - self.GAP, y)))
        for index in (0, len(game) - 1):
            label = font.render(f"Level {index + 1}", True, self.GAME_COLOR)
            surface.blit(label, label.get_rect(midtop=(place(index, low)[0], plot.bottom + 4)).clamp(rect))
        lines = [(game, self.GAME_COLOR), *([(new, self.NEW_COLOR)] if new else [])]
        for values, color in lines:
            points = [place(index, value) for index, value in enumerate(values)]
            if len(points) > 1:
                pygame.draw.lines(surface, color, False, points, 2)
        mouse = pygame.mouse.get_pos()
        if plot.inflate(2 * self.GAP, 0).collidepoint(mouse) and self.maker.values_rect.collidepoint(mouse):
            index = max(0, min(len(game) - 1, round((mouse[0] - plot.x) * (len(game) - 1) / plot.width)))
            self._draw_level(surface, plot, font, index, place, lines)

    def _draw_level(self, surface, plot, font, index, place, lines):
        """Show the values of the level at the mouse."""
        x = place(index, 0)[0]
        pygame.draw.line(surface, self.MARK_COLOR, (x, plot.y), (x, plot.bottom))
        for values, color in lines:
            pygame.draw.circle(surface, color, place(index, values[index]), 4)
        numbers = " to ".join(_long_text(values[index]) for values, _color in lines)
        label = font.render(f"Level {index + 1}: {numbers}", True, c.UI_TEXT_BRIGHT)
        box = label.get_rect().inflate(10, 6)
        box.topleft = (x - self.GAP - box.width if x > plot.centerx else x + self.GAP, plot.y)
        draw_pixel_panel(surface, box, (54, 54, 58), (100, 100, 106), gradient_strength=0, border_width=1)
        surface.blit(label, label.get_rect(center=box.center))


def _number_formula(change):
    """The formula with the same result as a change with a number."""
    if change is None:
        return ""
    operation, number = next(iter(change.items())) if isinstance(change, dict) else ("set", change)
    if operation == "add" and number < 0:
        return f"game - {-number}"
    return {"set": "{}", "multiply": "game * {}", "add": "game + {}"}[operation].format(number)


def _long_text(value):
    return f"{value:,}" if isinstance(value, int) else f"{value:,.6g}"


def _axis_text(value, span):
    return f"{value:,.0f}" if span >= 10 else f"{value:.3g}"
