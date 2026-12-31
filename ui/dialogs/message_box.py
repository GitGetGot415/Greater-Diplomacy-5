import pygame
import data.constants as c
from ui import sound_effects
from ui.bars import ui_bars
from ui.dialogs.base import DialogScreen, _lighten, open_dialog
from ui.rendering.font_manager import fonts
from ui.widgets.text_utils import render_inline_text

_KIND_ACCENTS = {
    "info": (80, 150, 220),
    "success": (60, 170, 90),
    "warning": (210, 160, 40),
    "error": (200, 70, 70),
}


class _MessageModal(DialogScreen):
    """A titled message with one OK button. The "info" kind is the blue popup:
    it plays Info.mp3 when it opens and Back.wav when it closes.

    Every message popup shares this scrolling body, including help text and
    Credits entries (person_info._PersonInfoModal). A box taller than the
    window stops at the window edge. Its content then scrolls with a draggable
    scrollbar, the mouse wheel, Up and Down, and Page Up and Page Down, while OK
    stays visible.

    A subclass adds content below the message: it reports where that content
    ends with set_content_bottom, draws it in draw_extra_content, and answers
    clicks in handle_content_click.
    """
    BOX_MAX_W = 520
    BOX_CHROME_H = 170   # 110 of chrome plus the 60 the OK row occupies
    PANEL_BORDER_WIDTH = 3
    PASSES_RESULT = False
    #: The scrollbar sits in the right margin, so text never runs under it.
    TEXT_MARGIN = 40
    CONTENT_BUTTON_GAP = 10
    VIEWPORT_MARGIN = 20
    SCROLLBAR_WIDTH = 15
    SCROLLBAR_GAP = 12
    ACTION_BUTTON_GAP = 40

    def __init__(self, surface, title, message, kind, inline_parts=None, extra_h=0, *, align=None, opening_sound=None,
                 fit_width=False, action_label=None):
        if align is not None:
            self.BODY_ALIGN = align
        if fit_width:
            widest = max(fonts.get("normal").size(line)[0] for line in message.split("\n"))
            self.BOX_MAX_W = max(self.BOX_MAX_W, widest + 2 * self.TEXT_MARGIN)
        self.accent = _KIND_ACCENTS.get(kind, _KIND_ACCENTS["info"])
        self.is_info = self.accent == _KIND_ACCENTS["info"]
        opening_sound = opening_sound or ("info" if self.is_info else None)
        if opening_sound:
            sound_effects.play_ui_sound(opening_sound)
        self.inline_lines = (render_inline_text(inline_parts, fonts.get("normal"),
                             max(1, min(self.BOX_MAX_W, surface.get_width() - 40) - 2 * self.TEXT_MARGIN),
                             (210, 210, 210), wrap=True) if inline_parts is not None else None)
        self.inline_height = sum(line.get_height() + 2 for line in self.inline_lines or [])
        super().__init__(surface, title, message, extra_h=extra_h)
        self.panel_rect.height = min(self.panel_rect.height, surface.get_height() - 2 * self.VIEWPORT_MARGIN)
        self.panel_rect.centery = surface.get_height() // 2
        self.PANEL_BORDER = self.accent
        self.ok_rect = pygame.Rect(self.panel_rect.centerx - 60, self.panel_rect.bottom - 55, 120, 40)
        if action_label is not None:
            self.PASSES_RESULT = True
            self.action_rect = self.ok_rect.copy()
            shift = (self.ok_rect.width + self.ACTION_BUTTON_GAP) // 2
            self.action_rect.x -= shift
            self.ok_rect.x += shift
            # The action owns its sound.
            self.add_button(self.action_rect, action_label, (0, 100, 150), (0, 140, 190), lambda: self.answer(True))
        self.ok_button = self.add_button(self.ok_rect, "OK", self.accent, _lighten(self.accent), self.answer,
                                         sound_kind="back" if self.is_info else "click")

        # Plain lines are drawn centred on BODY_DY, so the content starts half
        # a line above it.
        self.content_rect = pygame.Rect(
            self.panel_rect.x + self.TEXT_MARGIN,
            self.panel_rect.y + self.BODY_DY - self.msg_font.get_height() // 2,
            self.panel_rect.width - 2 * self.TEXT_MARGIN, 0)
        self.content_rect.height = max(
            0, self.ok_rect.top - self.CONTENT_BUTTON_GAP - self.content_rect.top)
        self.set_content_bottom(self.content_rect.top + self.body_height())

    # -- scrolling ------------------------------------------------------ #

    def set_content_bottom(self, bottom):
        """Records where the unscrolled content ends, which sets how far it scrolls."""
        self.scroll.limit = min(0, self.content_rect.bottom - bottom)
        self._set_scroll(self.scroll.value)

    def _scrollbar_rects(self):
        return (self.content_rect.right + self.SCROLLBAR_GAP, self.content_rect.top,
                self.content_rect.height)

    def _set_scroll(self, value):
        scroll = self.scroll
        scroll.value = max(scroll.limit, min(0, value))
        # Kept current between frames, so a click before the first draw hits the bar.
        scroll.track, scroll.handle = ui_bars.get_standard_scrollbar_rects(
            scroll.value, scroll.limit, *self._scrollbar_rects(), width=self.SCROLLBAR_WIDTH)

    def _scroll_key_step(self, key):
        return {pygame.K_DOWN: c.SCROLL_STEP, pygame.K_UP: -c.SCROLL_STEP,
                pygame.K_PAGEDOWN: self.content_rect.height,
                pygame.K_PAGEUP: -self.content_rect.height}.get(key, 0)

    def cancel(self):
        """Closes the popup. The blue popup closes with the Back sound."""
        self.answer(sound="back" if self.is_info else None)

    def handle_key(self, event):
        if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_SPACE) or self.is_cancel_key(event.key):
            self.cancel()
        else:
            self._set_scroll(self.scroll.value - self._scroll_key_step(event.key))

    def body_height(self):
        if self.inline_lines is None:
            return super().body_height()
        return self.inline_height

    def draw_body_lines(self, surface, offset_y=0):
        clip = surface.get_clip()
        surface.set_clip(clip.clip(self.content_rect))
        try:
            if self.inline_lines is None:
                return super().draw_body_lines(surface, offset_y + self.scroll.value)
            y = self.content_rect.top + offset_y + self.scroll.value
            for line in self.inline_lines:
                surface.blit(line, (self.content_rect.left, y))
                y += line.get_height() + 2
            return y
        finally:
            surface.set_clip(clip)

    def additional_events(self, event):
        if event.type == pygame.KEYDOWN:
            self.handle_key(event)
        elif event.type == pygame.MOUSEWHEEL:
            self._set_scroll(self.scroll.value + event.y * c.SCROLL_STEP)
        elif event.type == pygame.MOUSEMOTION and self.scroll.bar_drag:
            self.scroll.snap(event.pos)
            self._set_scroll(self.scroll.value)
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            self.scroll.bar_drag = False
        elif event.type == pygame.WINDOWFOCUSLOST:
            self.scroll.bar_drag = False
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            if self.scroll.press_scrollbar(event.pos):
                self._set_scroll(self.scroll.value)
            elif not getattr(event, "mobile_drag", False) and self.content_rect.collidepoint(event.pos):
                self.handle_content_click(event.pos)

    def handle_content_click(self, pos):
        """A click on the visible content. Return True when it was used."""
        return False

    def draw_extra_content(self, surface):
        """Content below the message, drawn clipped to the scrolled content area."""
        pass

    def draw_body(self, surface):
        self.draw_body_lines(surface)
        clip = surface.get_clip()
        surface.set_clip(clip.clip(self.content_rect))
        try:
            self.draw_extra_content(surface)
        finally:
            surface.set_clip(clip)
        self.scroll.draw_scrollbar(surface, *self._scrollbar_rects(), width=self.SCROLLBAR_WIDTH)


def show_message(title, message, kind="info", on_result=None, *, inline_parts=None, align=None, opening_sound=None,
                 fit_width=False, action_label=None):
    """Drop-in replacement for messagebox.showinfo / showwarning / showerror.

    `kind` picks the accent color: "info", "success", "warning", or "error".
    `align` sets plain message lines to "left", "center", or "right". The default is centered.
    `opening_sound` selects a UI sound for the dialog to play when it opens.
    `fit_width` widens the box to keep each line of `message` unwrapped, up to the window width.
    on_result, if given, is called (with no arguments) once the user dismisses it.
    `action_label` adds a button beside OK. on_result then receives True for that button and None otherwise.
    """
    open_dialog(lambda surface: _MessageModal(surface, title, message, kind, inline_parts, align=align, opening_sound=opening_sound,
                                              fit_width=fit_width, action_label=action_label),
                on_result)


def show_info(title, message, on_result=None, *, inline_parts=None, align=None, fit_width=False):
    show_message(title, message, kind="info", on_result=on_result, inline_parts=inline_parts,
                 align=align, fit_width=fit_width)


def show_success(title, message, on_result=None):
    show_message(title, message, kind="success", on_result=on_result)


def show_warning(title, message, on_result=None, *, opening_sound=None):
    show_message(title, message, kind="warning", on_result=on_result, opening_sound=opening_sound)


def show_error(title, message, on_result=None, *, action_label=None):
    show_message(title, message, kind="error", on_result=on_result, action_label=action_label)
