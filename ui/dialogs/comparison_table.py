import pygame
import data.constants as c
from ui.rendering.font_manager import fonts
from ui.dialogs.base import open_dialog
from ui.dialogs.message_box import _MessageModal
from ui.widgets.text_utils import fit_text

_BOX_W = 640
_LABEL_COLUMN_W = 220
_ROW_GAP = 6
_FOOTER_GAP = 18
_RULE_COLOR = (90, 90, 110)
_RULE_WIDTH = 2
_LABEL_COLOR = c.UI_TEXT_MUTED
_VALUE_COLOR = c.UI_TEXT_LIGHT
_HEADING_COLOR = c.UI_TEXT_BRIGHT
_TOTAL_COLOR = c.COLOR_GOLD_HIGHLIGHT


class _ComparisonTableModal(_MessageModal):
    """The blue information popup with two sides compared row by row.

    The left side's values are in the left column, row labels in the middle,
    and the right side's values in the right column. Centered footer lines
    follow the table. Text is rendered once when the popup opens; scrolling
    comes from _MessageModal.
    """
    BOX_MAX_W = _BOX_W

    def __init__(self, surface, title, headings, rows, footer_lines):
        font = fonts.get("normal")
        row_h = font.get_height() + _ROW_GAP
        box_w = min(self.BOX_MAX_W, surface.get_width() - 40)
        content_w = box_w - 2 * self.TEXT_MARGIN
        value_w = (content_w - _LABEL_COLUMN_W) // 2
        table_h = row_h * (len(rows) + 1)
        footer_h = _FOOTER_GAP + len(footer_lines) * row_h if footer_lines else 0
        super().__init__(surface, title, "", "info", extra_h=table_h + footer_h)

        def render(text, width, color):
            return font.render(fit_text(text, font, width), True, color)

        left = self.content_rect.left
        centers = (left + value_w // 2, left + value_w + _LABEL_COLUMN_W // 2,
                   left + value_w + _LABEL_COLUMN_W + value_w // 2)
        # (surface, center x, unscrolled top) for every piece of text, and the
        # unscrolled y of every rule.
        self.texts, self.rules = [], []
        y = self.content_rect.top
        for text, center in zip(headings, (centers[0], centers[2])):
            self.texts.append((render(text, value_w, _HEADING_COLOR), center, y))
        y += row_h
        self.rules.append(y - _ROW_GAP // 2)
        for left_text, label, right_text, is_total in rows:
            value_color = _TOTAL_COLOR if is_total else _VALUE_COLOR
            if is_total:
                self.rules.append(y - _ROW_GAP // 2)
            self.texts += [(render(left_text, value_w, value_color), centers[0], y),
                           (render(label, _LABEL_COLUMN_W, value_color if is_total else _LABEL_COLOR),
                            centers[1], y),
                           (render(right_text, value_w, value_color), centers[2], y)]
            y += row_h
        if footer_lines:
            y += _FOOTER_GAP
            for line in footer_lines:
                self.texts.append((render(line, content_w, _VALUE_COLOR), self.panel_rect.centerx, y))
                y += row_h
        self.set_content_bottom(y)

    def draw_extra_content(self, surface):
        offset = self.scroll.value
        for y in self.rules:
            pygame.draw.line(surface, _RULE_COLOR, (self.content_rect.left, y + offset),
                             (self.content_rect.right, y + offset), _RULE_WIDTH)
        for text_surface, center_x, y in self.texts:
            surface.blit(text_surface, (center_x - text_surface.get_width() // 2, y + offset))


def show_comparison_table(title, headings, rows, footer_lines=(), on_result=None):
    """Popup that compares two sides row by row.

    headings is (left heading, right heading). rows is a list of
    (left value, label, right value, is_total); a total row is highlighted and
    has a rule above it. footer_lines are centered below the table.
    """
    open_dialog(lambda surface: _ComparisonTableModal(surface, title, headings, rows, list(footer_lines)),
                on_result)
