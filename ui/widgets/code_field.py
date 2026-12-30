"""A text field for Python code, with line numbers, colors, indentation, and undo."""

import keyword
import re
from bisect import bisect_right
from collections import deque

import pygame

import data.constants as c
from ui.rendering.font_manager import fonts
from ui.widgets.text_utils import wrap_paragraph_spans
from ui.widgets.ui_elements import TextField, draw_text_input_background

TAB_SPACES = 4
UNDO_LIMIT = 200
GUTTER_GAP = 10
NUMBER_COLOR = c.UI_TEXT_MUTED
#: The line that has the caret.
CURRENT_NUMBER_COLOR, CURRENT_ROW_COLOR = c.UI_TEXT_BRIGHT, (42, 42, 46)
BORDER_COLOR = (70, 70, 74)
ERROR_COLOR = c.UI_COLORS["red"][1]
ERROR_ROW_COLOR = (90, 30, 30)
SELECTION_COLOR = (45, 75, 140)
CODE_COLORS = {
    "comment": (120, 170, 120),
    "string": (230, 180, 120),
    "decorator": (235, 220, 130),
    "keyword": (130, 180, 255),
    "number": (180, 220, 170),
}
# A string without its end colors the rest of the line, or the rest of the code after three quotes.
_TOKENS = re.compile(
    r"(?P<comment>#[^\n]*)"
    r"|(?P<string>(?:\b[rbfuRBFU]{1,2})?(?:"
    r"'''(?:\\.|[^\\])*?(?:'''|\Z)|\"\"\"(?:\\.|[^\\])*?(?:\"\"\"|\Z)"
    r"|'(?:\\.|[^\\'\n])*'?|\"(?:\\.|[^\\\"\n])*\"?))"
    r"|(?P<decorator>^[ \t]*@[\w.]+)"
    rf"|(?P<keyword>\b(?:{'|'.join(keyword.kwlist)})\b)"
    r"|(?P<number>\b\d[\w.]*)",
    re.MULTILINE | re.DOTALL)


class _TabFont:
    """A font that measures and draws a tab as spaces."""

    def __init__(self, font):
        self.font = font

    def __getattr__(self, name):
        return getattr(self.font, name)

    def size(self, text):
        return self.font.size(text.expandtabs(TAB_SPACES))


class CodeField(TextField):
    """A wrapped TextField in which Enter and Tab edit the code. A read-only field still lets the player select and copy."""

    def __init__(self, x, y, width, height, text="", on_change=None, *, read_only=False):
        super().__init__(x, y, width, height, text, on_change=on_change, wrap=True, font_preset="code")
        self.read_only = read_only
        #: The line that shows as wrong, counted from 1, or None.
        self.error_line = None
        self._font = None
        #: The line number of each row, or None for a row that continues a line.
        self._numbers = []
        self._colors = None, [], []
        self._undo, self._redo = deque(maxlen=UNDO_LIMIT), []
        # Typed letters of one word are one step for undo.
        self._step = self._last_step = None
        self._place_caret(0)

    @property
    def caret_position(self):
        """(line, column) of the caret, counted from 1. A tab counts as its spaces."""
        before = self.text[:self._caret]
        return before.count("\n") + 1, len(before[before.rfind("\n") + 1:].expandtabs(TAB_SPACES)) + 1

    # ---------------------------------------------------------------- #
    #                              EDITING                             #
    # ---------------------------------------------------------------- #

    def set_text(self, text):
        super().set_text(text)
        self._undo.clear()
        self._redo.clear()
        self._last_step = None
        self._place_caret(0)

    def apply_edit(self, text, caret):
        """Change the text as one step for undo, and scroll to the caret."""
        self._last_step = None
        self._set_text(text)
        self._place_caret(caret)
        _font, _view, line_height, lines = self._wrapped_layout()
        self._text_scroll.value = -self._wrapped_row(lines) * line_height
        self._text_scroll.scroll_by(0)

    def _set_text(self, text):
        if text != self.text:
            if self._step is None or self._step != self._last_step:
                self._undo.append((self.text, self._caret))
            self._last_step = self._step
            self._redo.clear()
        super()._set_text(text)

    def _travel(self, source, target):
        """Undo or redo one step."""
        if source:
            target.append((self.text, self._caret))
            text, caret = source.pop()
            super()._set_text(text)
            self._place_caret(caret)
            self._reveal_caret()
        self._last_step = None

    def _reveal_caret(self):
        _font, view, line_height, lines = self._wrapped_layout()
        self._text_scroll.ensure_row_visible(self._wrapped_row(lines), line_height, view.height)

    def _replace(self, start, end, text):
        self._set_text(self.text[:start] + text + self.text[end:])
        self._place_caret(start + len(text))
        self._reveal_caret()

    def _valid_char(self, ch):
        return ch in "\n\t" or ch.isprintable()

    def _handle_wrapped_pointer(self, event):
        if event.type == pygame.MOUSEBUTTONDOWN:
            self._last_step = None
        super()._handle_wrapped_pointer(event)

    def _edit_wrapped_text(self, event):
        key, mods = event.key, getattr(event, "mod", 0)
        shift = bool(mods & pygame.KMOD_SHIFT)
        # AltGr reports Ctrl and Alt. Many keyboards need it to type brackets.
        shortcut = bool(mods & (pygame.KMOD_CTRL | pygame.KMOD_GUI)) and not mods & pygame.KMOD_ALT
        moves = key in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_UP, pygame.K_DOWN, pygame.K_HOME, pygame.K_END)
        if key == pygame.K_ESCAPE:
            return "CANCEL"
        if key in (pygame.K_PAGEUP, pygame.K_PAGEDOWN):
            self._move_page(-1 if key == pygame.K_PAGEUP else 1, shift)
            return "TYPING"
        if moves or shortcut and key in (pygame.K_a, pygame.K_c):
            self._last_step = None
            return super()._edit_wrapped_text(event)
        if self.read_only:
            return "TYPING"
        if shortcut and key in (pygame.K_z, pygame.K_y):
            if key == pygame.K_y or shift:
                self._travel(self._redo, self._undo)
            else:
                self._travel(self._undo, self._redo)
            return "TYPING"
        if shortcut and key not in (pygame.K_x, pygame.K_v, pygame.K_BACKSPACE, pygame.K_DELETE):
            return "TYPING"

        start, end = sorted((self._caret, self._anchor))
        line_start = self.text.rfind("\n", 0, start) + 1
        before = self.text[line_start:start]
        if key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            indent = before[:len(before) - len(before.lstrip())]
            if before.split("#")[0].rstrip().endswith(":"):
                indent += self._indent_unit()
            self._replace(start, end, "\n" + indent)
        elif key == pygame.K_TAB:
            self._press_tab(start, end, line_start, before, shift)
        elif key == pygame.K_BACKSPACE and start == end and before and not before.strip(" ") and not len(before) % TAB_SPACES:
            self._replace(start - TAB_SPACES, end, "")
        else:
            typed = getattr(event, "unicode", "")
            if key in (pygame.K_BACKSPACE, pygame.K_DELETE):
                self._step = key
            elif not shortcut and start == end and (typed.isalnum() or typed == "_"):
                self._step = "word"
            status = super()._edit_wrapped_text(event)
            self._step = None
            return status
        return "TYPING"

    def _indent_unit(self):
        return "\t" if re.search(r"^\t", self.text, re.MULTILINE) else " " * TAB_SPACES

    def _press_tab(self, start, end, line_start, before, outdent):
        unit = self._indent_unit()
        if not outdent and "\n" not in self.text[start:end]:
            self._replace(start, end, unit if unit == "\t" else " " * (TAB_SPACES - len(before) % TAB_SPACES))
            return
        # A selection that ends at the start of a line does not include that line.
        block_end = self.text.find("\n", end - 1 if end > start else end)
        block_end = len(self.text) if block_end < 0 else block_end
        old = self.text[line_start:block_end].split("\n")
        if outdent:
            new = [re.sub(rf"^(?:\t| {{1,{TAB_SPACES}}})", "", line) for line in old]
        else:
            new = [unit + line if line else line for line in old]
        block = "\n".join(new)
        self._set_text(self.text[:line_start] + block + self.text[block_end:])
        if start == end:
            self._place_caret(max(line_start, start + len(new[0]) - len(old[0])))
        else:
            self._place_caret(line_start)
            self._place_caret(line_start + len(block), extend=True)
        self._reveal_caret()

    def _move_page(self, direction, extend):
        font, view, line_height, lines = self._wrapped_layout()
        row = self._wrapped_row(lines)
        x = font.size(self.text[lines[row][0]:self._caret])[0]
        row = max(0, min(len(lines) - 1, row + direction * max(1, view.height // line_height - 1)))
        self._place_caret(self._wrapped_index(font, lines[row], x), row, extend=extend)
        self._last_step = None
        self._reveal_caret()

    # ---------------------------------------------------------------- #
    #                          LAYOUT AND DRAWING                      #
    # ---------------------------------------------------------------- #

    def _text_font(self):
        font = fonts.get(self.font_preset)
        if self._font is None or self._font.font is not font:
            self._font = _TabFont(font)
        return self._font

    def _gutter_width(self):
        return self._text_font().size("0" * max(2, len(str(self.text.count("\n") + 1))))[0] + GUTTER_GAP

    def _text_view(self):
        view = super()._text_view()
        gutter = self._gutter_width()
        return pygame.Rect(view.x + gutter, view.y, view.width - gutter, view.height)

    def _line_spans(self, font, width):
        spans, self._numbers = [], []
        start = 0
        for number, line in enumerate(self.text.split("\n"), 1):
            rows = [(0, len(line))] if font.size(line)[0] <= width else wrap_paragraph_spans(line, font, width)
            spans += [(start + first, start + last) for first, last in rows]
            self._numbers += [number] + [None] * (len(rows) - 1)
            start += len(line) + 1
        return spans

    def _color_runs(self, start, end, text_color):
        """(start, end, color) of each part of one row."""
        if self._colors[0] != self.text:
            tokens = [(match.start(), match.end(), CODE_COLORS[match.lastgroup]) for match in _TOKENS.finditer(self.text)]
            self._colors = self.text, tokens, [token[0] for token in tokens]
        _text, tokens, starts = self._colors
        index = max(0, bisect_right(starts, start) - 1)
        while start < end:
            while index < len(tokens) and tokens[index][1] <= start:
                index += 1
            token = tokens[index] if index < len(tokens) else (end, end, None)
            if token[0] > start:
                stop, color = min(end, token[0]), text_color
            else:
                stop, color = min(end, token[1]), token[2]
            yield start, stop, color
            start = stop

    def _draw_wrapped_text(self, surface, text_color):
        # A read-only field must not open the phone keyboard.
        draw_text_input_background(surface, self.rect, self.active and not self.read_only, style_name="code", border_color=BORDER_COLOR)
        font, view, line_height, lines = self._wrapped_layout()
        scroll = self._text_scroll
        selection_start, selection_end = sorted((self._caret, self._anchor))
        caret_row = self._wrapped_row(lines)
        # A long line has more than one row. A selection shows the place itself, as in other code editors.
        current = range(0)
        if not self.read_only and selection_start == selection_end:
            top, bottom = caret_row, caret_row + 1
            while self._numbers[top] is None:
                top -= 1
            while bottom < len(lines) and self._numbers[bottom] is None:
                bottom += 1
            current = range(top, bottom)
        gutter = view.x - GUTTER_GAP
        old_clip = surface.get_clip()
        surface.set_clip(pygame.Rect(self.rect.x + 2, view.y, view.right - self.rect.x, view.height).clip(old_clip))
        first = max(0, int(-scroll.value) // line_height)
        for row in range(first, min(len(lines), first + view.height // line_height + 2)):
            start, end = lines[row]
            y = view.y + row * line_height + round(scroll.value)
            number = self._numbers[row]
            wrong = number is not None and number == self.error_line
            if wrong or row in current:
                surface.fill(ERROR_ROW_COLOR if wrong else CURRENT_ROW_COLOR, (self.rect.x + 2, y, view.right - self.rect.x, line_height))
            if number is not None:
                label = font.render(str(number), True, ERROR_COLOR if wrong else CURRENT_NUMBER_COLOR if row in current else NUMBER_COLOR)
                surface.blit(label, (gutter - label.get_width(), y))
            width_to = lambda index: font.size(self.text[start:index])[0]
            if self.active and max(start, selection_start) < min(end, selection_end):
                left, right = width_to(max(start, selection_start)), width_to(min(end, selection_end))
                surface.fill(SELECTION_COLOR, (view.x + left, y, right - left, line_height))
            for run_start, run_end, color in self._color_runs(start, end, text_color):
                # Tabs before the part move its place, so expand the row from its start.
                text = self.text[start:run_end].expandtabs(TAB_SPACES)[len(self.text[start:run_start].expandtabs(TAB_SPACES)):]
                if text.strip():
                    surface.blit(font.render(text, True, color), (view.x + width_to(run_start), y))
            if self.active and not self.read_only and row == caret_row:
                x = min(view.right - 1, view.x + width_to(self._caret))
                pygame.draw.line(surface, text_color, (x, y), (x, y + line_height - 1))
        surface.set_clip(old_clip)
        if scroll.limit:
            scroll.draw_scrollbar(surface, self.rect.right - self.WRAP_SCROLLBAR_WIDTH - self.WRAP_INSET_Y,
                                  view.y, view.height, self.WRAP_SCROLLBAR_WIDTH)
