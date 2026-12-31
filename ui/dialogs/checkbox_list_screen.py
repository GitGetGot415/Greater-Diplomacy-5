"""Native pygame replacement for the tkinter "scrollable frame full of
tk.Checkbutton" panels.

Four tool windows were the same widget wearing different labels -- pick players
to skip, pick keys to regenerate, pick researched units to expose, pick which
country fields a data refresh may overwrite -- so they now share this screen.
Confirm hands back the checked keys; cancelling never calls on_confirm.
"""
import pygame
import data.constants as c
from ui.bars import ui_bars
from ui.navigation.modal_screen import ModalScreen
from ui.widgets.ui_elements import Button, MainTextField, checkbox_label, toggle_color
from ui.widgets import text_utils
from ui.rendering.font_manager import fonts


class CheckboxItem:
    """One toggleable row. `note` is right-aligned status text (e.g. [SUBMITTED])."""
    def __init__(self, key, label, checked=False, note="", note_color=c.UI_TEXT_LIGHT):
        self.key = key
        self.label = label
        self.checked = checked
        self.note = note
        self.note_color = note_color


class SectionHeader:
    """A non-clickable divider labelling the rows beneath it."""
    def __init__(self, label):
        self.label = label


class CheckboxListScreen(ModalScreen):
    PANEL_SIZE = (760, 620)
    ROW_HEIGHT = 30
    PAD = 20
    SEARCH_MAX_CHARS = 40

    # The BACK key clears the filter or closes the list, although the search box has focus.
    listening_for = None

    def __init__(self, game_state, title, prompt, items, on_confirm,
                 confirm_label="Confirm", show_select_all=True, extra_buttons=None,
                 footnote=None, confirm_sound="click", searchable=False):
        super().__init__(game_state, title)
        self.on_confirm = on_confirm
        self.confirm_label = confirm_label
        self.confirm_sound = confirm_sound
        self.show_select_all = show_select_all
        # Each entry is (label, color_preset, callback(screen)).
        self.extra_buttons = list(extra_buttons or [])
        self.footnote = footnote

        panel_w = self.PANEL_SIZE[0]
        self.prompt_lines = (text_utils.wrap_text(prompt, fonts.get("normal"), panel_w - 2 * self.PAD)
                             if prompt else [])
        self.search_field = MainTextField(0, 0, 0, 0, max_length=self.SEARCH_MAX_CHARS, on_change=self._filter_rows,
                                          pad_x=10, placeholder="Search...") if searchable else None
        self._layout()

        self.items = []
        #: The rows that match the search text, with the headers of their sections.
        self.visible_items = []
        self._row_layout = []
        self.set_items(items)

    # ------------------------------------------------------------------ #
    #                              LAYOUT                                #
    # ------------------------------------------------------------------ #

    def _layout(self):
        p = self.panel_rect
        line_h = fonts.get("normal").get_height()
        self.prompt_top = p.y + 52
        y = self.prompt_top + len(self.prompt_lines) * (line_h + 2)

        has_tools = self.show_select_all or self.extra_buttons or self.search_field
        self.tool_y = y + 6 if has_tools else y
        if has_tools:
            tool_w, tool_h = c.SIZES["checkbox_tool"]
            y = self.tool_y + tool_h + 10
            if self.search_field:
                # The search box fills the tool row after the buttons.
                buttons = (2 if self.show_select_all else 0) + len(self.extra_buttons)
                left = p.x + self.PAD + buttons * (tool_w + 8)
                self.search_field.rect.update(left, self.tool_y, p.right - self.PAD - left, tool_h)

        self.list_top = y
        footnote_h = 24 if self.footnote else 0
        self.list_view_h = (p.bottom - 66 - footnote_h) - self.list_top
        self.row_x = p.x + self.PAD

    # ------------------------------------------------------------------ #
    #                               ITEMS                                #
    # ------------------------------------------------------------------ #

    def set_items(self, items):
        """Swaps the rows in, carrying every still-present key's tick over.

        Lets an extra button (Load Moves) refresh the list without the user
        losing the boxes they already ticked.
        """
        checked = {i.key for i in self.items if isinstance(i, CheckboxItem) and i.checked}
        self.items = list(items)
        if checked:
            for item in self.items:
                if isinstance(item, CheckboxItem) and item.key in checked:
                    item.checked = True
        self.scroll.value = 0
        self.refresh_ui()

    def checked_keys(self):
        return [i.key for i in self.items if isinstance(i, CheckboxItem) and i.checked]

    def toggle(self, item):
        item.checked = not item.checked
        self.refresh_ui()

    def _set_all(self, value):
        """Ticks or clears every row that the search shows."""
        for item in self.visible_items:
            if isinstance(item, CheckboxItem):
                item.checked = value
        self.refresh_ui()

    def _filtered_items(self):
        if not self.search_field or not self.search_field.text:
            return self.items
        rows = [(item.label, item) for item in self.items if isinstance(item, CheckboxItem)]
        matches = {item for _label, item in text_utils.filter_picker_items(rows, self.search_field.text)}
        shown, header = [], None
        for item in self.items:
            if isinstance(item, SectionHeader):
                header = item
            elif item in matches:
                if header is not None:
                    shown.append(header)
                    header = None
                shown.append(item)
        return shown

    def _filter_rows(self, _text):
        self.scroll.value = 0
        self.refresh_ui()

    def handle_back_key(self):
        # As in ListSelectScreen, the first press clears an active filter.
        if self.search_field and self.search_field.text:
            self.search_field.set_text("")
        else:
            super().handle_back_key()

    def reload(self, items):
        """Convenience for extra-button callbacks that rebuild the row list."""
        self.set_items(items)

    # ------------------------------------------------------------------ #
    #                              CONFIRM                               #
    # ------------------------------------------------------------------ #

    def _confirm(self):
        self.on_confirm(self.checked_keys())
        self.exit_screen()

    # ------------------------------------------------------------------ #
    #                             RENDERING                              #
    # ------------------------------------------------------------------ #

    def refresh_ui(self):
        p = self.panel_rect
        self.elements = [self.search_field] if self.search_field else []
        self.visible_items = self._filtered_items()

        tool_w, _tool_h = c.SIZES["checkbox_tool"]
        x = p.x + self.PAD
        if self.show_select_all:
            self.elements.append(Button(x, self.tool_y, "checkbox_tool", "light_blue", "Select All",
                                        lambda: self._set_all(True), font_preset="normal", sound_kind="select_sub_category"))
            x += tool_w + 8
            self.elements.append(Button(x, self.tool_y, "checkbox_tool", "light_blue", "Deselect All",
                                        lambda: self._set_all(False), font_preset="normal", sound_kind="select_sub_category"))
            x += tool_w + 8
        for label, color, callback in self.extra_buttons:
            self.elements.append(Button(x, self.tool_y, "checkbox_tool", color, label,
                                        lambda cb=callback: cb(self), font_preset="normal"))
            x += tool_w + 8

        row_w, _row_h = c.SIZES["checkbox_row"]
        cull_top, cull_bottom = self.list_top - 1, self.list_top + self.list_view_h - self.ROW_HEIGHT + 2
        self.scroll.content_rect = pygame.Rect(p.x + self.PAD, self.list_top, p.width - 2 * self.PAD, self.list_view_h)
        self._row_layout = list(self.layout_list_rows(
            len(self.visible_items), self.ROW_HEIGHT, self.list_top, view_h=self.list_view_h,
            # Cull a row as soon as it would hang past the bottom of the view,
            # since the list height is derived from the panel and rarely divides evenly.
            cull_top=cull_top, cull_bottom=cull_bottom))

        for i, y in self._row_layout:
            item = self.visible_items[i]
            if isinstance(item, SectionHeader):
                continue  # Drawn as a label in draw(), not as a clickable row.
            btn = Button(self.row_x, y, "checkbox_row", toggle_color(item.checked),
                         checkbox_label(item.label, item.checked), lambda it=item: self.toggle(it),
                         font_preset="button_small", sound_kind="select_sub_category")
            btn.is_selected = item.checked
            self.add_list_row(btn)

        btn_y = p.bottom - 52
        self.elements.append(Button(p.x + self.PAD, btn_y - 5, "medium", "green",
                                    self.confirm_label, self._confirm, sound_kind=self.confirm_sound))
        cancel_w, _h = c.SIZES["small"]
        self.elements.append(Button(p.right - self.PAD - cancel_w, btn_y, "small", "red", "Cancel",
                                    self.exit_screen, sound_kind="back"))

    def additional_events(self, event):
        self.handle_list_scroll(event, content=True)

    def draw_body(self, surface):
        p = self.panel_rect
        font = fonts.get("normal")
        y = self.prompt_top
        for line in self.prompt_lines:
            surface.blit(font.render(line, True, (215, 215, 215)), (p.x + self.PAD, y))
            y += font.get_height() + 2

        if not self.visible_items:
            msg = font.render("No matches found." if self.items else "Nothing to show.", True, c.UI_TEXT_LIGHT)
            surface.blit(msg, msg.get_rect(center=(p.centerx, self.list_top + self.list_view_h // 2)))

    def draw_elements(self, surface):
        """Section labels and per-row status text sit over the rows, so they are
        drawn inside the same clip region as the buttons rather than after."""
        for el in self.elements:
            if not getattr(el, "is_scrollable", False):
                el.draw(surface)

        header_font = fonts.get("normal")
        note_font = fonts.get("small")
        row_w, _row_h = c.SIZES["checkbox_row"]
        with ui_bars.clip_scroll_region(surface, self.scroll.content_rect):
            for el in self.elements:
                if getattr(el, "is_scrollable", False):
                    el.draw(surface)

            for i, row_y in self._row_layout:
                item = self.visible_items[i]
                if isinstance(item, SectionHeader):
                    surf = header_font.render(item.label, True, c.COLOR_GOLD_HIGHLIGHT)
                    surface.blit(surf, (self.row_x + 4, row_y + 5))
                elif item.note:
                    surf = note_font.render(item.note, True, item.note_color)
                    surface.blit(surf, surf.get_rect(midright=(self.row_x + row_w - 10,
                                                               row_y + self.ROW_HEIGHT // 2)))

    def draw_foreground(self, surface):
        p = self.panel_rect
        if self.footnote:
            surf = fonts.get("small").render(self.footnote, True, (230, 180, 120))
            surface.blit(surf, surf.get_rect(center=(p.centerx, p.bottom - 74)))

        self.draw_list_scrollbar(surface, p.right - 26, self.list_top, self.list_view_h)
