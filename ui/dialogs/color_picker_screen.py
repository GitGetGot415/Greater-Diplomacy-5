"""Native pygame replacement for tkinter's colorchooser.askcolor.

RGB sliders and a hex field stay in sync with a live swatch. An optional
opacity slider adds an alpha channel to the color returned by OK.
"""
import re
import pygame
import data.constants as c
from ui.bars import ui_bars
from ui.navigation.modal_screen import ModalScreen
from ui.widgets.ui_elements import Button, TextField, Slider
from ui.rendering.font_manager import fonts

_HEX_RE = re.compile(r"[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?")


class ColorPickerScreen(ModalScreen):
    PANEL_SIZE = (460, 440)
    SLIDER_TOP = 150
    SLIDER_GAP = 60
    HEX_TOP = 320

    def __init__(self, game_state, title, initial_color, on_confirm, *, on_reset=None, allow_alpha=False):
        extra_height = self.SLIDER_GAP if allow_alpha else 0
        width, height = self.PANEL_SIZE
        super().__init__(game_state, title, panel_size=(width, height + extra_height))
        self.on_confirm = on_confirm
        self.on_reset = on_reset

        self.current_color = [int(value) for value in initial_color[:3]]
        if allow_alpha:
            self.current_color.append(int(initial_color[3]) if len(initial_color) > 3 else 255)

        slider_x = self.panel_rect.x + 40
        slider_w = self.panel_rect.width - 80
        self.sliders = [
            Slider(slider_x, self.panel_rect.y + self.SLIDER_TOP + index * self.SLIDER_GAP, slider_w,
                   self._channel_text(index), value, self._make_channel_cb(index), visual_max=255, allowed_max=255)
            for index, value in enumerate(self.current_color)
        ]

        self.hex_field = TextField(slider_x, self.panel_rect.y + self.HEX_TOP + extra_height, 140, 36,
                                   self._to_hex(), max_length=2 * len(self.current_color), on_submit=self._sync_from_hex)

        self.refresh_ui()

    # ------------------------------------------------------------------ #
    #                              SYNC                                   #
    # ------------------------------------------------------------------ #

    def _to_hex(self):
        return "".join(f"{value:02X}" for value in self.current_color)

    def _channel_text(self, index):
        value = self.current_color[index]
        if index == 3:
            return f"Opacity: {value / 255:.0%}"
        return f"{'RGB'[index]}: {value}"

    def _make_channel_cb(self, index):
        def _on_change(value):
            self.current_color[index] = int(value)
            self.sliders[index].text = self._channel_text(index)
            self.hex_field.text = self._to_hex()
        return _on_change

    def _sync_from_hex(self):
        text = self.hex_field.text.strip().lstrip("#")
        if len(text) > self.hex_field.max_length or not _HEX_RE.fullmatch(text):
            self.hex_field.text = self._to_hex()
            return
        channels = bytes.fromhex(text)
        self.current_color[:len(channels)] = channels
        for i, slider in enumerate(self.sliders[:len(channels)]):
            slider.value = self.current_color[i]
            ratio = slider.value / slider.visual_max
            slider.handle_rect.centerx = slider.rect.left + int(slider.rect.width * ratio)
            slider.text = self._channel_text(i)
        self.hex_field.text = self._to_hex()

    # ------------------------------------------------------------------ #
    #                              CONFIRM                                #
    # ------------------------------------------------------------------ #

    def _confirm(self):
        self.on_confirm(tuple(self.current_color))
        self.exit_screen()

    def _reset(self):
        if self.on_reset is not None:
            self.on_reset()
            self.exit_screen()

    def refresh_ui(self):
        confirm_x = self.panel_rect.centerx - (170 if self.on_reset is not None else 130)
        cancel_x = self.panel_rect.centerx + (70 if self.on_reset is not None else 10)
        self.elements = list(self.sliders) + [
            self.hex_field,
            Button(confirm_x, self.panel_rect.bottom - 55, "small", "green", "OK", self._confirm),
            Button(cancel_x, self.panel_rect.bottom - 55, "small", "red", "Cancel", self.exit_screen, sound_kind="back"),
        ]
        if self.on_reset is not None:
            self.elements.append(Button(self.panel_rect.centerx - 50, self.panel_rect.bottom - 55,
                                        "small", "orange", "Reset", self._reset))

    def draw_body(self, surface):
        swatch_rect = pygame.Rect(0, 0, 80, 80)
        swatch_rect.center = (self.panel_rect.right - 80, self.panel_rect.y + 90)
        ui_bars.draw_translucent_panel(surface, swatch_rect, pygame.Color(*self.current_color), c.COLOR_WHITE)

        hex_label = fonts.get("normal").render("Hex:", True, c.UI_TEXT_BRIGHT)
        surface.blit(hex_label, hex_label.get_rect(midright=(self.hex_field.rect.x - 4, self.hex_field.rect.centery)))
