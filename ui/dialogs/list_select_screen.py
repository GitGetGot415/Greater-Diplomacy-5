import pygame
import data.constants as c
from ui import mobile_keyboard, sound_effects
from ui.widgets import ui_elements
from ui.widgets import text_utils
from ui.navigation.modal_screen import ModalScreen
from ui.widgets.ui_elements import Button
from ui.rendering.font_manager import fonts

from ui.widgets.ui_elements import process_text_input


class ListSelectScreen(ModalScreen):
    """In-engine stand-in for a tkinter listbox picker.

    Caches the screen behind a dimmed modal panel and shows a
    scrollable, clickable list of rows -- the pygame equivalent of the old
    "pick one item from a list" native dialogs.
    """
    PANEL_SIZE = (620, 560)
    ROW_HEIGHT = 40
    ROW_TOP = 154
    ROW_LABEL_MAX_CHARS = 42
    # Rows whose label equals this are drawn greyed-out and unclickable (list separators).
    SEPARATOR = "----------"

    SEARCH_BOX_Y = 92
    SEARCH_BOX_HEIGHT = 34
    SEARCH_MAX_CHARS = 40

    def __init__(self, game_state, title, prompt, items, on_confirm, *, is_enabled=None,
                 close_on_select=True, background_draw=None, selected_value=None, row_color=None):
        super().__init__(game_state, title)
        self.prompt = prompt
        self.items = list(items)
        self.on_confirm = on_confirm
        self.is_enabled = is_enabled
        #: Gives the button color for an item's value. Every row is blue without it.
        self.row_color = row_color or (lambda _value: "blue")
        self.close_on_select = close_on_select
        self.background_draw = background_draw
        self.selected_value = selected_value
        self.search_text = ""
        # Set by tapping the search box. See search_active.
        self.search_focused = False
        self.search_rect = pygame.Rect(self.panel_rect.x + 20, self.panel_rect.y + self.SEARCH_BOX_Y,
                                       self.panel_rect.width - 40, self.SEARCH_BOX_HEIGHT)
        self.visible_items = self.items
        if selected_value is not None:
            selected_row = next((index for index, item in enumerate(self.items)
                                 if self._item_value(item) == selected_value), None)
            self.scroll.ensure_row_visible(selected_row, self.ROW_HEIGHT, self.panel_rect.height - self.ROW_TOP - 30)
        self.refresh_ui()

    @property
    def search_active(self):
        """Whether typing filters the list.

        Without the phone keyboard, the search box is the screen's only text
        target, so typing always filters. With the phone keyboard, a focused box
        opens the keyboard, so the box is focused only after the player taps it.
        """
        return self.search_focused or not mobile_keyboard.uses_phone_keyboard()

    def select(self, item):
        if self.done or not self._item_enabled(item):
            return
        sound_effects.play_ui_sound("select_sub_category")
        self.on_confirm(self._item_value(item))
        if self.close_on_select:
            self.exit_screen()
        elif self.background_draw is not None and self.background is not None:
            # Refresh only after a selection; frames keep using the cached background.
            self.background_draw(self.background)

    def set_items(self, items):
        """Replace picker rows after a successful action without closing the picker."""
        self.items = list(items)
        self.scroll.value = 0
        self.refresh_ui()

    def _item_enabled(self, item):
        return text_utils.picker_item_label(item) != self.SEPARATOR and (self.is_enabled is None or self.is_enabled(item))

    @staticmethod
    def _item_value(item):
        return item[1] if isinstance(item, tuple) else item

    def _filtered_items(self):
        if not self.search_text:
            return self.items
        return [item for item in text_utils.filter_picker_items(self.items, self.search_text)
                if text_utils.picker_item_label(item) != self.SEPARATOR]

    def refresh_ui(self):
        self.elements = [Button(self.panel_rect.x + 20, self.panel_rect.y + 20, "small", "red",
                                "Cancel", self.exit_screen, sound_kind="back")]

        self.visible_items = self._filtered_items()

        row_top = self.panel_rect.y + self.ROW_TOP
        view_h = self.panel_rect.height - self.ROW_TOP - 30
        row_x = self.panel_rect.centerx - (c.SIZES["list_row"][0] // 2)

        # Cull below the search box's own bottom edge (plus a small gap) so the
        # clip region never starts mid-box -- otherwise a scrolled row can show
        # through the box's lower half instead of being hidden behind it.
        search_bottom = self.panel_rect.y + self.SEARCH_BOX_Y + self.SEARCH_BOX_HEIGHT
        cull_top, cull_bottom = search_bottom + 8, self.panel_rect.bottom - 20
        self.scroll.content_rect = pygame.Rect(self.panel_rect.x, cull_top, self.panel_rect.width, cull_bottom - cull_top)

        for i, y in self.layout_list_rows(len(self.visible_items), self.ROW_HEIGHT, row_top, view_h=view_h,
                                          cull_top=cull_top, cull_bottom=cull_bottom):
            item = self.visible_items[i]
            item_label = text_utils.picker_item_label(item)
            label = text_utils.truncate_chars(item_label, self.ROW_LABEL_MAX_CHARS)
            color = self.row_color(self._item_value(item))
            btn = Button(row_x, y, "list_row", color, label, lambda it=item: self.select(it),
                         sound_kind=None)
            btn.is_selected = self.selected_value is not None and self.selected_value == self._item_value(item)
            btn.apply_state(enabled=self._item_enabled(item), color=color)
            self.add_list_row(btn)

    def handle_back_key(self):
        # Escape clears an active filter first; only closes the screen once
        # the search box is already empty, so "give up on this search" and
        # "cancel the picker" are two separate presses instead of one.
        if self.search_text:
            self.search_text = ""
            self.scroll.value = 0
            self.refresh_ui()
        else:
            self.go_back()

    def _handle_search_key(self, event):
        if event.key == pygame.K_RETURN:
            for item in self.visible_items:
                if self._item_enabled(item):
                    self.select(item)
                    break
            return
        if event.key == pygame.K_ESCAPE:
            return  # handled by handle_back_key via dispatch_global_keys
        new_text, _status = process_text_input(event, self.search_text, max_length=self.SEARCH_MAX_CHARS)
        if new_text != self.search_text:
            self.search_text = new_text
            self.scroll.value = 0
            self.refresh_ui()

    def additional_events(self, event):
        if event.type == mobile_keyboard.KEYBOARD_DISMISSED:
            self.search_focused = False
            return
        # Before the list scroll, which consumes the press that starts a drag.
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self.search_focused = self.search_rect.collidepoint(event.pos)
        if self.handle_list_scroll(event, content=True):
            return
        if event.type == pygame.KEYDOWN and self.search_active:
            self._handle_search_key(event)

    def draw_body(self, surface):
        prompt_surf = fonts.get("normal").render(self.prompt, True, c.UI_TEXT_BRIGHT)
        surface.blit(prompt_surf, prompt_surf.get_rect(center=(self.panel_rect.centerx, self.panel_rect.y + 75)))

        self.draw_search_box(surface)

        if not self.visible_items:
            font = fonts.get("normal")
            msg = font.render("No matches found." if self.search_text else "Nothing to show.",
                              True, c.UI_TEXT_LIGHT)
            list_top = self.panel_rect.y + self.ROW_TOP
            view_h = self.panel_rect.height - self.ROW_TOP - 30
            surface.blit(msg, msg.get_rect(center=(self.panel_rect.centerx, list_top + view_h // 2)))

    def draw_foreground(self, surface):
        self.draw_list_scrollbar(surface, self.panel_rect.right - 30, self.panel_rect.y + self.ROW_TOP,
                                 self.panel_rect.height - self.ROW_TOP - 30)

    def draw_search_box(self, surface):
        # An active box also asks for the phone keyboard.
        ui_elements.draw_text_box(surface, self.search_rect, self.search_text, active=self.search_active,
                                  placeholder="Search...")
