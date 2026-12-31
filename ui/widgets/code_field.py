"""A text field for Python code, with line numbers, colors, indentation, undo, and a search."""

import keyword
import re
from bisect import bisect_left, bisect_right
from collections import deque

import pygame

import data.constants as c
from ui.rendering.font_manager import fonts
from ui.widgets.scroll_state import ScrollState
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
MATCH_COLOR = (95, 70, 25)
#: The space behind the longest line, so that the caret fits there.
LINE_END_ROOM = 12
#: How far one step of the mouse wheel scrolls sideways.
SIDE_STEP = 40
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
    """A TextField in which Enter and Tab edit the code. A read-only field still lets the player select and copy.

    It uses the rows of a wrapped TextField, but each line is one row. Long lines scroll sideways.
    """

    def __init__(self, x, y, width, height, text="", on_change=None, *, read_only=False):
        super().__init__(x, y, width, height, text, on_change=on_change, wrap=True, font_preset="code")
        self.read_only = read_only
        #: Whether the text is Python code. Other text has no colors, and a line that ends with ":" does not indent the next one.
        self.is_code = True
        #: The line that shows as wrong, counted from 1, or None.
        self.error_line = None
        self._font = None
        self._side_scroll = ScrollState("x")
        #: The places in the text that the next drawing scrolls to sideways. The last one matters most.
        self._shown_places = ()
        self._longest = None, 0
        #: The text that the player searches for, and ((text, query), the (start, end) of each match).
        self._query = ""
        self._matches = None, []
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

    @property
    def selection(self):
        """(start, end) of the selected text. Both are the place of the caret if the player selected nothing."""
        return tuple(sorted((self._caret, self._anchor)))

    @property
    def selected_text(self):
        start, end = self.selection
        return self.text[start:end]

    # ---------------------------------------------------------------- #
    #                              SEARCH                              #
    # ---------------------------------------------------------------- #

    def set_query(self, query):
        """Mark every place that has this text. Capital letters make no difference. An empty text marks nothing."""
        self._query = query

    @property
    def matches(self):
        """(start, end) of each place that has the query."""
        key = self.text, self._query
        if self._matches[0] != key:
            found = re.finditer(re.escape(self._query), self.text, re.IGNORECASE) if self._query else ()
            self._matches = key, [match.span() for match in found]
        return self._matches[1]

    @property
    def match_number(self):
        """The number of the selected match, counted from 1, or None."""
        selected = tuple(sorted((self._caret, self._anchor)))
        index = bisect_left(self.matches, selected)
        return index + 1 if self.matches[index:index + 1] == [selected] else None

    def go_to_match(self, step):
        """Select the next match (1), the one before (-1), or the first one from the start of the selection (0)."""
        if not self.matches:
            return
        start, end = sorted((self._caret, self._anchor))
        if step < 0:
            index = bisect_left(self.matches, (start,)) - 1
        else:
            index = bisect_left(self.matches, (end if step and start != end else start,)) % len(self.matches)
        start, end = self.matches[index]
        self._last_step = None
        self._place_caret(start)
        self._place_caret(end, extend=True)
        self._shown_places = start, end
        _font, view, line_height, lines = self._wrapped_layout()
        top = self._wrapped_row(lines) * line_height
        if not 0 <= top + self._text_scroll.value <= view.height - line_height:
            # The code around the match shows too.
            self._text_scroll.value = view.height // 2 - top
            self._text_scroll.scroll_by(0)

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

    def _place_caret(self, index, row=None, *, extend=False):
        super()._place_caret(index, row, extend=extend)
        self._shown_places = (index,)

    def cancel_pointer_input(self):
        super().cancel_pointer_input()
        self._side_scroll.cancel()

    def _handle_wrapped_pointer(self, event):
        side = self._side_scroll
        if event.type == pygame.MOUSEBUTTONDOWN:
            self._last_step = None
            if event.button == 1 and side.press_scrollbar(event.pos):
                return
        elif event.type == pygame.MOUSEMOTION and side.bar_drag:
            side.snap(event.pos)
            return
        elif event.type == pygame.MOUSEWHEEL and self.rect.collidepoint(getattr(event, "pos", None) or pygame.mouse.get_pos()):
            shift = pygame.key.get_mods() & pygame.KMOD_SHIFT
            side.scroll_by(SIDE_STEP * (event.y if shift else -event.x))
            if shift:
                return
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
            if self.is_code and before.split("#")[0].rstrip().endswith(":"):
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
        view = pygame.Rect(view.x + gutter, view.y, view.width - gutter, view.height)
        if self._line_width() > view.width - self.WRAP_SCROLLBAR_WIDTH:
            view.height -= self.WRAP_SCROLLBAR_WIDTH + self.WRAP_INSET_Y
        return view

    def _line_width(self):
        """The width that the longest line needs."""
        font = self._text_font()
        if self._longest[0] != (self.text, font):
            self._longest = (self.text, font), max(font.size(line)[0] for line in self.text.split("\n")) + LINE_END_ROOM
        return self._longest[1]

    def _wrapped_layout(self):
        font, view, line_height, lines = super()._wrapped_layout()
        side = self._side_scroll
        side.limit = min(0, view.width - self._line_width())
        side.scroll_by(0)
        if not side.limit:
            side.track = side.handle = None
            side.cancel()
        return font, view, line_height, lines

    def _text_left(self, view):
        return view.x + round(self._side_scroll.value)

    def _scroll_sideways(self, font, view):
        """Show the places that changed since the last drawing."""
        side = self._side_scroll
        for place in self._shown_places:
            x = font.size(self.text[self.text.rfind("\n", 0, place) + 1:place])[0]
            side.value = max(min(side.value, view.width - LINE_END_ROOM - x), -x)
        side.scroll_by(0)
        self._shown_places = ()

    def _line_spans(self, font, width):
        spans, start = [], 0
        for line in self.text.split("\n"):
            spans.append((start, start + len(line)))
            start += len(line) + 1
        return spans

    def _color_runs(self, start, end, text_color):
        """(start, end, color) of each part of one row."""
        key = self.text, self.is_code
        if self._colors[0] != key:
            tokens = [(match.start(), match.end(), CODE_COLORS[match.lastgroup]) for match in _TOKENS.finditer(self.text)] if self.is_code else []
            self._colors = key, tokens, [token[0] for token in tokens]
        _key, tokens, starts = self._colors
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
        self._scroll_sideways(font, view)
        scroll, left = self._text_scroll, self._text_left(view)
        selection_start, selection_end = sorted((self._caret, self._anchor))
        caret_row = self._wrapped_row(lines)
        # A selection shows the place itself, as in other code editors.
        marks_row = not self.read_only and selection_start == selection_end
        gutter = view.x - GUTTER_GAP
        old_clip = surface.get_clip()
        area = pygame.Rect(self.rect.x + 2, view.y, view.right - self.rect.x, view.height).clip(old_clip)
        first = max(0, int(-scroll.value) // line_height)
        for row in range(first, min(len(lines), first + view.height // line_height + 2)):
            start, end = lines[row]
            y = view.y + row * line_height + round(scroll.value)
            wrong, current = row + 1 == self.error_line, marks_row and row == caret_row
            surface.set_clip(area)
            if wrong or current:
                surface.fill(ERROR_ROW_COLOR if wrong else CURRENT_ROW_COLOR, (self.rect.x + 2, y, view.right - self.rect.x, line_height))
            label = font.render(str(row + 1), True, ERROR_COLOR if wrong else CURRENT_NUMBER_COLOR if current else NUMBER_COLOR)
            surface.blit(label, (gutter - label.get_width(), y))

            # The code scrolls sideways behind the line numbers.
            surface.set_clip(view.clip(area))
            x_of = lambda index: left + font.size(self.text[start:index])[0]
            for match_start, match_end in self.matches[bisect_left(self.matches, (start,)):bisect_left(self.matches, (end,))]:
                surface.fill(MATCH_COLOR, (x_of(match_start), y, x_of(match_end) - x_of(match_start), line_height))
            # The selected match shows while the player types in the search.
            if (self.active or self._query) and max(start, selection_start) < min(end, selection_end):
                x, right = x_of(max(start, selection_start)), x_of(min(end, selection_end))
                surface.fill(SELECTION_COLOR, (x, y, right - x, line_height))
            for run_start, run_end, color in self._color_runs(start, end, text_color):
                x = x_of(run_start)
                if x >= view.right:
                    break
                # Tabs before the part move its place, so expand the row from its start.
                text = self.text[start:run_end].expandtabs(TAB_SPACES)[len(self.text[start:run_start].expandtabs(TAB_SPACES)):]
                if text.strip():
                    surface.blit(font.render(text, True, color), (x, y))
            if self.active and not self.read_only and row == caret_row:
                pygame.draw.line(surface, text_color, (x_of(self._caret), y), (x_of(self._caret), y + line_height - 1))
        surface.set_clip(old_clip)
        if scroll.limit:
            scroll.draw_scrollbar(surface, self.rect.right - self.WRAP_SCROLLBAR_WIDTH - self.WRAP_INSET_Y,
                                  view.y, view.height, self.WRAP_SCROLLBAR_WIDTH)
        if self._side_scroll.limit:
            self._side_scroll.draw_scrollbar(surface, view.x, self.rect.bottom - self.WRAP_SCROLLBAR_WIDTH - self.WRAP_INSET_Y,
                                             view.width, self.WRAP_SCROLLBAR_WIDTH)
