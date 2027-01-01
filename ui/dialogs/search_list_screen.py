"""The parts that the pick-one list and the checkbox list share: the search box and the scrolling rows."""

import data.constants as c
from ui.navigation.modal_screen import ModalScreen
from ui.rendering.font_manager import fonts
from ui.widgets.ui_elements import MainTextField


class SearchListScreen(ModalScreen):
    """A modal panel with a scrollable list of rows that a search box can filter.

    A subclass sets ``items`` and ``visible_items``, and its refresh_ui lays out the rows.
    """
    SEARCH_MAX_CHARS = 40

    # The BACK key clears the filter or closes the list, although the search box has focus.
    listening_for = None
    search_field = None

    def make_search_field(self, rect, on_submit=None):
        return MainTextField(*rect, max_length=self.SEARCH_MAX_CHARS, on_submit=on_submit,
                             on_change=self._filter_rows, pad_x=10, placeholder="Search...")

    @property
    def search_text(self):
        return self.search_field.text if self.search_field else ""

    @search_text.setter
    def search_text(self, text):
        self.search_field.text = text

    def _filter_rows(self, _text):
        self.scroll.value = 0
        self.refresh_ui()

    def handle_back_key(self):
        # The first press clears an active filter and the next one closes the list, so
        # "give up on this search" and "cancel" are two separate presses.
        if self.search_text:
            self.search_field.set_text("")
        else:
            super().handle_back_key()

    def additional_events(self, event):
        self.handle_list_scroll(event, content=True)

    def draw_empty_message(self, surface, center_y):
        if self.visible_items:
            return
        message = fonts.get("normal").render("No matches found." if self.search_text else "Nothing to show.",
                                             True, c.UI_TEXT_LIGHT)
        surface.blit(message, message.get_rect(center=(self.panel_rect.centerx, center_y)))
