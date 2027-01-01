import pygame
import data.constants as c
from typing import NamedTuple
from ui.dialogs.base import DialogScreen, open_dialog
from ui.rendering.font_manager import fonts


class Choice(NamedTuple):
    """One button of a choice dialog. The dialog closes before it calls the callback, which is None for a button that only closes."""
    label: str
    callback: object
    color: str
    enabled: bool = True


class _ChoiceModal(DialogScreen):
    """A titled message with a row of buttons. The box is at least as wide as its buttons.

    Enter chooses the first button. Escape and BACK only close the dialog.
    """
    BUTTON_GAP = 20
    BUTTON_MIN_W = 120
    BUTTON_TEXT_PADDING = 12
    # Aligned lines start this far from the box edge, as in the message popup.
    TEXT_MARGIN = 40

    def __init__(self, surface, title, message, choices, *, align=None):
        if align is not None:
            self.BODY_ALIGN = align
        font = fonts.get("button")
        widths = [max(self.BUTTON_MIN_W, font.size(choice.label)[0] + 2 * self.BUTTON_TEXT_PADDING) for choice in choices]
        buttons_width = sum(widths) + self.BUTTON_GAP * (len(widths) - 1)
        self.BOX_MAX_W = max(self.BOX_MAX_W, buttons_width + 2 * self.BUTTON_GAP)
        super().__init__(surface, title, message)
        self.choices = choices
        x = self.panel_rect.centerx - buttons_width // 2
        for choice, width in zip(choices, widths):
            rect = pygame.Rect(x, self.panel_rect.bottom - 55, width, 40)
            button = self.add_button(rect, choice.label, *c.UI_COLORS[choice.color], lambda callback=choice.callback: self.answer(callback))
            if not choice.enabled:
                button.apply_state(enabled=False)
            x += width + self.BUTTON_GAP

    def handle_key(self, event):
        if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self.answer(self.choices[0].callback)
        else:
            super().handle_key(event)


def ask_choice(title, message, choices, *, align=None):
    """Show one button for each Choice, and call the callback of the one that the player chooses.

    `align` sets the message lines to "left", "center", or "right". The default is centered.
    The Disable Popup Confirmations setting does not skip this dialog, because its buttons are different actions.
    """
    open_dialog(lambda surface: _ChoiceModal(surface, title, message, choices, align=align),
                lambda callback: callback() if callback else None)
