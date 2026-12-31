"""The formula of one value in the Mod Maker: a text field, a graph of all levels, and examples.

data/mod_changes.py calculates the results. This view only shows them below the row of the value.
"""

import pygame

import data.constants as c
from data import formulas, mod_changes, mod_items, unit_variants
from screens.editors import mod_maker_items
from ui.dialogs import pickers
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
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
    GRAPH_W, WORD_W, WORD_H, LINE_W = 500, 56, 16, 16
    ADD_W = 110
    #: How many of the units or buildings in the formula have a line next to the graph.
    SHOWN_ITEMS = 2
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

    def add_item(self):
        """Choose another unit or building and one of its values, and put the word for it in the formula."""
        maker, own_field = self.maker, self.path[-1]
        kind = mod_maker_items.KINDS[maker.category][0]
        changes = maker.content.changes(mod_items.LIBRARIES[maker.category])
        # The word replaces the formula of the game, but not what the player typed.
        text, caret = (self._field.text, self._field._caret) if self.text(self.path) else ("", 0)

        def picked_item(family):
            stats = [(mod_changes.field_label(stat), stat) for stat in changes.stats(family) if (family, stat) != (maker.item, own_field)]
            pickers.open_listbox_selector(maker, family, "Value:", stats, lambda stat: picked(changes.word_of(family, stat, own_field)),
                                          selected_value=own_field)

        def picked(word):
            self.type(text[:caret] + word + text[caret:])
            self.open(self.path)
            self._field._place_caret(caret + len(word))

        pickers.open_listbox_selector(maker, f"Add {kind}", f"{kind}:", [(family, family) for family in changes.families], picked_item)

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
        maker.add_pane_row("values", self._field)
        bottom = self._graph_rect(area).bottom - maker.FIELD_H
        for y, label, callback in ((bottom - maker.FIELD_H - self.GAP // 2, f"Add {mod_maker_items.KINDS[maker.category][0]}", self.add_item),
                                   (bottom, "Done", self.close)):
            button = maker.button(right - self.ADD_W, y, self.ADD_W, "light_blue", label, callback, preset="tiny_square")
            button.rect.height = maker.FIELD_H
            maker.add_pane_row("values", button)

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
        # The longest line is not one of the last ones, because the buttons are at the right of those.
        for word, meaning in ((formulas.PIECEWISE, "(level, value, added per level)"), *mod_changes.FORMULA_WORDS.items()):
            name = surface.blit(font.render(word, True, self.WORD_COLOR), (x, y))
            surface.blit(font.render(meaning, True, self.GAME_COLOR), (max(x + self.WORD_W, name.right + 6), y))
            y += self.WORD_H
        changes = self.maker.content.changes(mod_items.LIBRARIES[self.maker.category])
        for _word, family, stat in changes.references(self._field.text, self.path[-1])[:self.SHOWN_ITEMS]:
            meaning = text_utils.fit_text(f"{family}: {mod_changes.field_label(stat)}", font, area.right - self.ADD_W - 2 * self.GAP - x)
            surface.blit(font.render(meaning, True, self.WORD_COLOR), (x, y))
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
            else:
                pygame.draw.circle(surface, color, points[0], 4)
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
