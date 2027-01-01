import pygame
import data.constants as c
from ui.rendering.font_manager import fonts
from ui.dialogs.base import DialogScreen, open_dialog
from ui.widgets.ui_elements import TextField


# What makes the entry box read as "type here": a gold border, a hint while it is
# empty, and a caret that blinks.
INPUT_HINT = "Type here..."
CARET_BLINK_MS = 500
CARET_WIDTH = 2
# Clear's (color, hover color), keyed by whether there is text to clear.
CLEAR_COLORS = {True: ((160, 95, 20), (200, 125, 35)), False: ((85, 85, 85), (115, 115, 115))}


class _DialogField(TextField):
    """The entry box of a single-line dialog. It always has the focus, because the dialog has no other box."""

    def __init__(self, *args, **options):
        super().__init__(*args, placeholder=INPUT_HINT, **options)
        self.active = True

    def handle_event(self, event):
        super().handle_event(event)
        if event.type != pygame.KEYDOWN:
            self.active = True

    def _draw_caret(self, surface, color, x, y, height):
        if pygame.time.get_ticks() // CARET_BLINK_MS % 2 == 0:
            pygame.draw.rect(surface, color, (x, self.rect.y + 5, CARET_WIDTH, self.rect.height - 10))


class _BaseTextInputModal(DialogScreen):
    """Shared entry box, validation, clear-button state, and error drawing for text input dialogs."""

    # The entry box owns every key that types or edits, including keys bound to FULLSCREEN and mouse clicks.
    listening_for = True

    def __init__(self, surface, title, message, initial_text, validate, extra_h=0):
        super().__init__(surface, title, message, extra_h=extra_h)
        self.validate = validate
        self.text = str(initial_text) if initial_text is not None else ""
        self.error_text = ""

    def _set_text(self, text):
        self.text = text
        self.error_text = ""
        # Clear is red while there is something to clear.
        self.clear_button.set_colors(*CLEAR_COLORS[bool(self.text)])

    def _add_field(self, field, is_valid_char):
        if is_valid_char is not None:
            field._valid_char = is_valid_char
        field.active = True
        self.field = field
        self.elements.append(field)

    def _clear(self):
        """Erase the text. Undo brings it back."""
        self.field.apply_edit("", 0)
        self.field.active = True

    def _submit(self):
        value, self.error_text = self.validate(self.text)
        if self.error_text == "":
            self.answer(value)
        else:
            self.field.active = True

    def handle_key(self, event):
        if self.is_cancel_key(event.key):
            self.cancel()
        elif event.key == pygame.K_KP_ENTER or (event.key == pygame.K_RETURN and not self.field.active):
            self._submit()

    def _draw_error(self, surface, center_y):
        if self.error_text:
            err_surf = fonts.get("small").render(self.error_text, True, (230, 100, 100))
            surface.blit(err_surf, err_surf.get_rect(center=(self.panel_rect.centerx, center_y)))


class _TextInputModal(_BaseTextInputModal):
    BOX_MAX_W = 480
    BOX_MIN_H = 230
    BOX_CHROME_H = 210   # 120 of chrome plus the 90 the input row occupies
    #: The row of ready answers between the input row and OK.
    CHOICES_H, CHOICE_W, CHOICE_GAP = 50, 110, 8

    def __init__(self, surface, title, message, initial_text, is_valid_char, max_length, validate, numeric=False, choices_label="", choices=()):
        choices_h = self.CHOICES_H if choices else 0
        super().__init__(surface, title, message, initial_text, validate, extra_h=choices_h)
        self.choices_label = choices_label

        # Keep Clear in the input row, but outside the black text box: it is
        # easy to find without covering the value being entered.
        self.clear_rect = pygame.Rect(self.panel_rect.x + 40, self.panel_rect.bottom - 107 - choices_h, 64, 34)
        field_x = self.clear_rect.right + 8
        self._add_field(_DialogField(field_x, self.panel_rect.bottom - 110 - choices_h, self.panel_rect.right - field_x - 40, 40, self.text,
                                     numeric=numeric, max_length=max_length, on_change=self._set_text, on_submit=self._submit, pad_x=6),
                        is_valid_char)
        self.ok_rect = pygame.Rect(self.panel_rect.centerx - 140, self.panel_rect.bottom - 55, 120, 40)
        self.cancel_rect = pygame.Rect(self.panel_rect.centerx + 20, self.panel_rect.bottom - 55, 120, 40)

        self.clear_button = self.add_button(self.clear_rect, "Clear", *CLEAR_COLORS[False], self._clear)
        self.add_button(self.ok_rect, "OK", (0, 150, 0), (0, 190, 0), self._submit)
        self.add_button(self.cancel_rect, "Cancel", (150, 0, 0), (190, 0, 0), self.cancel)
        #: The place of the row, from its label to its last button.
        self.choices_rect = pygame.Rect(self.clear_rect.x, self.panel_rect.bottom - 107, self.field.rect.right - self.clear_rect.x, 34)
        x = self.choices_rect.right - len(choices) * (self.CHOICE_W + self.CHOICE_GAP) + self.CHOICE_GAP
        for text, enabled in choices:
            button = self.add_button(pygame.Rect(x, self.choices_rect.y, self.CHOICE_W, self.choices_rect.height), text,
                                     *c.UI_COLORS["light_blue"], lambda text=text: self.answer(text))
            button.disabled = not enabled
            x += self.CHOICE_W + self.CHOICE_GAP
        self._set_text(self.text)

    def draw_body(self, surface):
        self.draw_body_lines(surface)
        label = self.msg_font.render(self.choices_label, True, c.UI_TEXT_LIGHT)
        surface.blit(label, label.get_rect(midleft=self.choices_rect.midleft))
        self.field.background = {"style_name": "dialog",
                                 "border_color": (220, 80, 80) if self.error_text else c.COLOR_GOLD_HIGHLIGHT}
        self._draw_error(surface, self.field.rect.y - 14)


class _MultilineTextInputModal(_BaseTextInputModal):
    """Multi-line wrapped text input modal matching the LLM behavior field."""

    BOX_MAX_W = 560
    BOX_MIN_H = 260
    BOX_CHROME_H = 170
    FIELD_HEIGHT = 170
    FIELD_MARGIN_X = 30

    def __init__(self, surface, title, message, initial_text, is_valid_char, max_length, validate):
        super().__init__(surface, title, message, initial_text, validate, extra_h=self.FIELD_HEIGHT)
        field_w = self.panel_rect.width - 2 * self.FIELD_MARGIN_X
        field_y = self.panel_rect.bottom - 75 - self.FIELD_HEIGHT
        self._add_field(TextField(self.panel_rect.x + self.FIELD_MARGIN_X, field_y, field_w, self.FIELD_HEIGHT,
                                  self.text, max_length=max_length, on_change=self._set_text,
                                  on_submit=self._submit, font_preset="small", wrap=True), is_valid_char)

        button_y = self.panel_rect.bottom - 55
        self.clear_rect = pygame.Rect(self.panel_rect.x + self.FIELD_MARGIN_X, button_y, 80, 40)
        self.ok_rect = pygame.Rect(self.panel_rect.right - self.FIELD_MARGIN_X - 250, button_y, 120, 40)
        self.cancel_rect = pygame.Rect(self.panel_rect.right - self.FIELD_MARGIN_X - 120, button_y, 120, 40)
        self.clear_button = self.add_button(self.clear_rect, "Clear", *CLEAR_COLORS[False], self._clear)
        self.add_button(self.ok_rect, "OK", (0, 150, 0), (0, 190, 0), self._submit)
        self.add_button(self.cancel_rect, "Cancel", (150, 0, 0), (190, 0, 0), self.cancel)
        self._set_text(self.text)

    def draw_body(self, surface):
        self.draw_body_lines(surface)
        self._draw_error(surface, self.field.rect.y - 14)


def ask_integer(title, message, on_result, minvalue=None, maxvalue=None, initial=None):
    """Answers on_result(int) once confirmed, or on_result(None) if cancelled."""

    def validate(text):
        if not text:
            return None, "Enter a number."
        try:
            value = int(text)
        except ValueError:
            return None, "Enter a whole number."
        if minvalue is not None and value < minvalue:
            return None, f"Minimum is {minvalue}."
        if maxvalue is not None and value > maxvalue:
            return None, f"Maximum is {maxvalue}."
        return value, ""

    initial_text = str(initial) if initial is not None else ""
    open_dialog(lambda surface: _TextInputModal(surface, title, message, initial_text, None, None, validate, numeric=True), on_result)


def _string_validator(allow_empty):
    """A function that returns (value, error message). The value is None while the player cannot use the text."""
    def validate(text):
        if not allow_empty and not text.strip():
            return None, "This field cannot be empty."
        return text, ""

    return validate


def ask_string(title, message, on_result, initial="", allow_empty=True, is_valid_char=None,
               max_length=None, choices_label="", choices=()):
    """Answers on_result(str) once confirmed, or on_result(None) if cancelled.

    is_valid_char(char) limits the typed and pasted characters. The default accepts printable characters.
    max_length stops new characters when the text reaches that length.
    choices has (text, enabled) of the buttons that answer with their own text, and choices_label is the text in front of them.
    """
    open_dialog(lambda surface: _TextInputModal(surface, title, message, initial, is_valid_char, max_length,
                                                _string_validator(allow_empty), choices_label=choices_label, choices=choices), on_result)


def ask_multiline_string(title, message, on_result, initial="", allow_empty=True, is_valid_char=None,
                         max_length=None):
    """Opens a wrapped multi-line text-entry dialog and answers on_result(str) or None."""
    open_dialog(lambda surface: _MultilineTextInputModal(surface, title, message, initial,
                                                         is_valid_char, max_length, _string_validator(allow_empty)),
                on_result)
