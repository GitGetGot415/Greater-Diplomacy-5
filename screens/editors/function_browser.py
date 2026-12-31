"""Find an event, a function, or a constant of the game, see what it does, and add code for it to a mod."""

import pygame

import data.constants as c
from data import mod_code
from ui.background_styles import EDITOR_PANEL_STYLES
from ui.navigation.modal_screen import ModalScreen
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
from ui.widgets.code_field import JAVASCRIPT, PYTHON, CodeField
from ui.widgets.ui_elements import TextField, make_back_button

#: (label, decorator) of the ways to change a function.
CHANGES = (("Before", "before"), ("After", "after"), ("Wrap", "wrap"), ("Replace", "replace"))
SCRIPT_CHANGES = (("After", "after"),)
#: (label, kind) of the ways to use a constant.
CONSTANT_USES = (("Change", "change"), ("Insert", "insert"))


class FunctionBrowser(ModalScreen):
    """`on_pick` receives the picked CodeItem and the name of its decorator, or "change" or "insert" for a constant.

    JavaScript can use only some of the functions and constants, so the list has only those.
    """
    PANEL_STYLE = EDITOR_PANEL_STYLES["mod_maker"]

    CONTENT_Y = 56
    FOOTER_Y = 56
    ITEMS_W = 380
    ITEM_ROW_H = 34
    SEARCH_H = 30
    SHOW_ALL_W = 140
    COLUMN_GAP = 24
    SCROLLBAR_W = 15
    HEADER_H = 40
    LINE_H = 20
    DESCRIPTION_LINES = 3
    #: The module, the description, and the callers.
    INFO_H = 5 * LINE_H + 8
    BUTTON_W = 130

    def __init__(self, game_state, on_pick, *, constants=False, language=PYTHON):
        super().__init__(game_state, "Find Constant" if constants else "Find Function")
        self.on_pick = on_pick
        self.constants = constants
        self.is_script = language is JAVASCRIPT
        self.show_all = False
        area = self.content_rect
        self.search = TextField(area.x, area.y, self.ITEMS_W - self.SHOW_ALL_W - 8, self.SEARCH_H, on_change=self._search)
        self.search.active = True
        self.code = CodeField(*self.code_rect, read_only=True)
        self.code.language = language
        self._items, self.item = [], None
        self._can_replace = False
        self._callers = ""
        self._list_items()

    # ------------------------------------------------------------------ #
    #                               CONTENT                               #
    # ------------------------------------------------------------------ #

    def _list_items(self):
        if self.is_script:
            items = mod_code.useful_constants() if self.constants else mod_code.script_functions()
        elif self.constants:
            items = mod_code.all_constants() if self.show_all else mod_code.useful_constants()
        else:
            items = [*mod_code.events(), *(mod_code.all_functions() if self.show_all else mod_code.useful_functions())]
        self._items = mod_code.search(items, self.search.text)
        self.pane("items").value = 0
        if self.item not in self._items:
            self.select(self._items[0] if self._items else None)
        else:
            self.refresh_ui()

    def _search(self, _text):
        self._list_items()

    def toggle_show_all(self):
        self.show_all = not self.show_all
        self._list_items()

    def select(self, item):
        self.item = item
        self._can_replace, self._callers, text, place = False, "", "", 0
        if item and item.is_event:
            text = mod_code.snippet(item, "on")
        elif item and item.is_constant:
            text, place = (mod_code.script_snippet(item), 0) if self.is_script else mod_code.constant_source(item)
            readers = mod_code.readers(item)
            if readers:
                self._callers = f"Used by: {', '.join(target.rpartition('.')[2] for target in readers)}"
        elif item:
            text = mod_code.script_snippet(item) if self.is_script else mod_code.function_source(item)
            self._can_replace = not self.is_script and mod_code.can_replace(item)
            callers = mod_code.callers(item)
            if callers:
                self._callers = f"Called by: {', '.join(target.rpartition('.')[2] for target in callers)}"
        self.code.apply_edit(text, place)
        self.refresh_ui()

    def pick(self, kind):
        self.on_pick(self.item, kind)
        self.exit_screen()

    # ------------------------------------------------------------------ #
    #                               LAYOUT                                #
    # ------------------------------------------------------------------ #

    @property
    def content_rect(self):
        p = self.panel_rect
        top = p.y + self.CONTENT_Y
        return pygame.Rect(p.x + self.PAD, top, p.width - 2 * self.PAD, p.bottom - self.FOOTER_Y - 14 - top)

    @property
    def detail_rect(self):
        area = self.content_rect
        x = area.x + self.ITEMS_W + self.COLUMN_GAP
        return pygame.Rect(x, area.y, area.right - x, area.height)

    @property
    def code_rect(self):
        area = self.detail_rect
        y = area.y + self.HEADER_H + self.INFO_H
        return pygame.Rect(area.x, y, area.width, area.bottom - y)

    def pane_rects(self):
        area = self.content_rect
        top = area.y + self.SEARCH_H + 8
        return {"items": pygame.Rect(area.x, top, self.ITEMS_W, area.bottom - top)}

    def refresh_ui(self):
        p, area = self.panel_rect, self.content_rect
        show_all = self.toggle(area.x + self.ITEMS_W - self.SHOW_ALL_W, area.y, self.SHOW_ALL_W, self.show_all, "Show All",
                               self.toggle_show_all)
        show_all.rect.height = self.SEARCH_H
        show_all.disabled = self.is_script
        self.elements = [self.search, show_all]
        rect = self.pane_rects()["items"]
        self.pane("items").content_rect = rect
        width = self.ITEMS_W - self.SCROLLBAR_W - 6
        for index, y in self.pane_rows("items", len(self._items), rect.y, rect.height, self.ITEM_ROW_H):
            item = self._items[index]
            button = self.button(rect.x, y, width, "green" if item.is_event else "blue",
                                 self._row_text(item, width // 9), lambda picked=item: self.select(picked),
                                 sound_kind="select_sub_category")
            button.is_selected = item == self.item
            self.add_pane_row("items", button)
        y = p.bottom - self.FOOTER_Y
        self.elements.append(make_back_button(self.exit_screen, pos=(p.x + self.PAD, y)))
        if self.item is None:
            return
        self.elements.append(self.code)
        changes = (("Add", "on"),) if self.item.is_event else CONSTANT_USES if self.item.is_constant else SCRIPT_CHANGES if self.is_script else CHANGES
        for index, (label, kind) in enumerate(changes):
            button = self.button(self.detail_rect.x + index * (self.BUTTON_W + 10), y, self.BUTTON_W, "green", label,
                                 lambda picked=kind: self.pick(picked), preset="small")
            button.disabled = kind == "replace" and not self._can_replace
            self.elements.append(button)

    @staticmethod
    def _row_text(item, max_chars):
        # The last keys of a long constant tell it from the others in its table.
        if item.is_constant and len(item.name) > max_chars:
            return c.ELLIPSIS + item.name[len(c.ELLIPSIS) - max_chars:]
        return text_utils.truncate_chars(item.name, max_chars)

    def additional_events(self, event):
        self.route_pane_scroll(event)

    # ------------------------------------------------------------------ #
    #                              RENDERING                              #
    # ------------------------------------------------------------------ #

    def draw_elements(self, surface):
        self.draw_panes(surface)

    def draw_body(self, surface):
        pane = self.pane_rects()["items"]
        self.draw_pane_scrollbar(surface, "items", pane.right - self.SCROLLBAR_W, pane.y, pane.height)
        area, item = self.detail_rect, self.item
        if item is None:
            self.label(surface, "No matches found.", (area.x, area.y), c.UI_TEXT_MUTED, preset="normal")
            return
        title = text_utils.fit_text(item.name, fonts.get("heading2"), area.width)
        self.label(surface, title, (area.x, area.y + 4), c.COLOR_GOLD_HIGHLIGHT, preset="heading2")
        y = area.y + self.HEADER_H
        font = fonts.get("small")
        self.label(surface, item.module or "Event", (area.x, y))
        lines = text_utils.wrap_text(item.description, font, area.width, max_lines=self.DESCRIPTION_LINES, ellipsis=c.ELLIPSIS)
        for index, line in enumerate(lines, 1):
            self.label(surface, line, (area.x, y + index * self.LINE_H), c.UI_TEXT_BRIGHT)
        self.label(surface, text_utils.fit_text(self._callers, font, area.width), (area.x, y + (len(lines) + 1) * self.LINE_H))
