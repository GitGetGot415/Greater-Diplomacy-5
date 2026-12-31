"""The rows of the Mod Maker's list and tabs, the field for a new name, and dragging files between folders."""

from dataclasses import dataclass
from typing import NamedTuple

import pygame

import data.constants as c
from ui import mobile_keyboard
from ui.background_styles import EDITOR_PANEL_STYLES
from ui.dialogs.file_browser_screen import FileBrowserScreen
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
from ui.widgets.ui_elements import Button, TextField, draw_pixel_panel

#: (normal, under the mouse) colors of the one accent color and of a plain button.
ACCENT_COLORS = (0, 110, 185), (30, 145, 225)
PLAIN_COLORS = (70, 70, 74), (100, 100, 106)
#: The Mod Maker's own colors for the shared button colors. Red keeps its meaning.
BUTTON_COLORS = {"green": ACCENT_COLORS, "blue": ACCENT_COLORS, "light_blue": PLAIN_COLORS}
SELECTED_ROW_COLOR, HOVER_ROW_COLOR = (66, 66, 72), (54, 54, 58)
#: An open item that the player does not see, and the line between two open items.
TAB_COLOR, TAB_EDGE_COLOR = (46, 46, 48), (24, 24, 25)
#: The text of a tab or an item that the mod changes.
CHANGED_COLOR = c.UI_COLORS["orange"][1]


def is_shortcut(event, key):
    """Whether an event is Ctrl, or Cmd on a Mac, with a key."""
    # AltGr reports Ctrl and Alt, and some keyboards type a letter with it.
    return (event.type == pygame.KEYDOWN and event.key == key and bool(event.mod & (pygame.KMOD_CTRL | pygame.KMOD_GUI))
            and not event.mod & (pygame.KMOD_ALT | pygame.KMOD_SHIFT))


class MenuRow(Button):
    """A row of plain text. Only the open row and the row under the mouse have a background."""
    TEXT_X = 12
    DOT = 6
    INDENT, ARROW_W = 14, 14
    #: The width of an icon and the space behind it.
    ICON_W = 23
    #: The space at the right of the text, and the place of the dot in it.
    RIGHT_W, DOT_X = 18, 12

    def __init__(self, rect, text, selected, callback, *, sound_kind, depth=0, is_open=None, icon=None):
        """`depth` counts the folders around the row. `is_open` is None for a row that is not a folder. `icon` is a small image or None."""
        super().__init__(rect.x, rect.y, rect.size, "grey", text, callback, font_preset="button_small", sound_kind=sound_kind)
        self.is_selected = selected
        self.text_color = c.UI_TEXT_LIGHT
        #: Whether the row has a dot for changes that are not saved yet.
        self.unsaved = False
        #: Whether the row is lit, because new files go into this folder.
        self.is_marked = False
        self.is_open = is_open
        self.indent = depth * self.INDENT
        self.icon = icon
        self._text_x = self.TEXT_X + self.indent + (0 if is_open is None else self.ARROW_W) + (self.ICON_W if icon else 0)
        self._label = text_utils.fit_text(text, self.font, rect.width - self._text_x - self.RIGHT_W)

    def _is_hovered(self, rect):
        return rect.collidepoint(pygame.mouse.get_pos()) and not self.disabled

    def draw(self, surface):
        if not self.visible:
            return
        self._draw_back(surface)
        text = self._render_label()
        surface.blit(text, text.get_rect(midleft=(self.rect.x + self._text_x, self.rect.centery)))
        if self.icon:
            surface.blit(self.icon, self.icon.get_rect(midleft=(self.rect.x + self._text_x - self.ICON_W, self.rect.centery)))
        if self.is_open is not None:
            self._draw_arrow(surface)
        if self.unsaved:
            surface.fill(c.UI_TEXT_BRIGHT, (self.rect.right - self.DOT_X, self.rect.centery - self.DOT // 2, self.DOT, self.DOT))

    def _render_label(self):
        return self.font.render(self._label, True, c.COLOR_DIM_BORDER if self.disabled else self.text_color)

    def _draw_back(self, surface):
        if self.is_selected or self.is_marked or self._is_hovered(self.rect):
            draw_pixel_panel(surface, self.rect, SELECTED_ROW_COLOR if self.is_selected else HOVER_ROW_COLOR, None,
                             gradient_strength=0.3, border_width=0, recessed=self.is_pressed)
        if self.is_selected:
            surface.fill(ACCENT_COLORS[1], (self.rect.x, self.rect.y, 3, self.rect.height))

    def _draw_arrow(self, surface):
        """An arrow of square steps that points down for an open folder, and right for a closed one."""
        x, y = self.rect.x + self.TEXT_X + self.indent, self.rect.centery
        for step in range(4):
            length = 8 - 2 * step
            part = (x + step, y - 2 + step, length, 1) if self.is_open else (x + 2 + step, y - 4 + step, 1, length)
            surface.fill(self.text_color, part)


@dataclass(eq=False)
class EditorTab:
    """One open item of the Mod Maker."""
    category: str
    item: str
    label: str = ""
    #: Whether the next item that opens replaces this one. A change or a double click keeps the tab.
    is_preview: bool = True
    #: Where the player scrolled the values of the item.
    scroll: int = 0
    #: A higher number means that the player used the tab later.
    used: int = 0


class CrossRow(MenuRow):
    """A row with a cross that is a button of its own."""
    CROSS_W, CROSS = 20, 8
    #: (normal, under the mouse) background of the cross. None shows no background.
    CROSS_COLORS = None, PLAIN_COLORS[0]

    def __init__(self, rect, text, selected, on_open, on_cross, **options):
        super().__init__(rect, text, selected, self._activate, sound_kind="select_sub_category", **options)
        self._on_open, self._on_cross = on_open, on_cross
        #: Whether the mouse button went down on the cross.
        self._at_cross = False

    @property
    def cross_rect(self):
        raise NotImplementedError

    def _activate(self):
        (self._on_cross if self._at_cross else self._on_open)()

    def handle_event(self, event):
        if event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
            at_cross = self.cross_rect.collidepoint(event.pos)
            if event.type == pygame.MOUSEBUTTONDOWN:
                self._at_cross = at_cross
            elif self._at_cross != at_cross:
                self.is_pressed = False
        super().handle_event(event)

    def draw(self, surface):
        super().draw(surface)
        if not self.visible:
            return
        rect = self.cross_rect
        color = self.CROSS_COLORS[self._is_hovered(rect)]
        if color:
            draw_pixel_panel(surface, rect, color, None, gradient_strength=0.3, border_width=0)
        # The color of a changed name is hard to see on a red button.
        cross_color = c.UI_TEXT_LIGHT if self.CROSS_COLORS[0] else self.text_color
        x, y = rect.centerx - self.CROSS // 2, rect.centery - self.CROSS // 2
        for step in range(self.CROSS):
            for left in (step, self.CROSS - 1 - step):
                surface.fill(cross_color, (x + left, y + step, 2, 1))


class OwnRow(CrossRow):
    """Something that the mod itself has: a code file, a folder, or a new unit or building.

    The cross deletes it, and a click on its name can rename it.
    """
    TEXT_X = 30
    # Darker than a red button, because every row has one.
    CROSS_COLORS = (145, 0, 0), c.UI_COLORS["red"][0]

    def __init__(self, rect, text, selected, on_open, on_cross, on_name, **options):
        super().__init__(rect, text, selected, on_open, on_cross, **options)
        self._on_name = on_name
        self._at_name = False
        #: Whether a text field covers the name and takes the clicks.
        self.is_renaming = False

    @property
    def cross_rect(self):
        rect = pygame.Rect(0, 0, self.CROSS_W, self.CROSS_W)
        rect.midleft = self.rect.x + 6, self.rect.centery
        return rect

    @property
    def name_rect(self):
        return pygame.Rect(self.rect.x + self._text_x - 4, self.rect.y, self.font.size(self._label)[0] + 8, self.rect.height)

    def field_rect(self):
        """The place of the text field for a new name."""
        x = self.name_rect.x
        return pygame.Rect(x, self.rect.y, self.rect.right - x, self.rect.height)

    def _activate(self):
        if self._at_name and not self._at_cross:
            self._on_name()
        else:
            super()._activate()

    def handle_event(self, event):
        if self.is_renaming:
            return
        if event.type == pygame.MOUSEBUTTONDOWN:
            self._at_name = self.name_rect.collidepoint(event.pos)
        super().handle_event(event)

    def draw(self, surface):
        super().draw(surface)
        # The next click on this name changes it.
        if self.visible and (self.is_selected or self.is_marked) and self._is_hovered(self.name_rect):
            pygame.draw.rect(surface, PLAIN_COLORS[1], self.name_rect.inflate(0, -6), 1)


class EditorTabRow(CrossRow):
    """The button of an EditorTab, with a cross that closes it. The middle mouse button closes it too."""
    RIGHT_W, DOT_X = 48, 38
    MAX_W = 240
    #: The rows of pixels in one step of a slanted name.
    SLANT = 4

    def __init__(self, x, y, height, tab, label, selected, on_open, on_close, icon=None):
        width = min(self.MAX_W, fonts.get("button_small").size(label)[0] + self.TEXT_X + self.RIGHT_W + (self.ICON_W if icon else 0))
        super().__init__(pygame.Rect(x, y, width, height), label, selected, on_open, on_close, icon=icon)
        self.tab = tab

    @property
    def cross_rect(self):
        rect = pygame.Rect(0, 0, self.CROSS_W, self.CROSS_W)
        rect.midright = self.rect.right - 5, self.rect.centery
        return rect

    def handle_event(self, event):
        if event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP) and event.button == 2 and self.rect.collidepoint(event.pos):
            event = pygame.event.Event(event.type, button=1, pos=self.cross_rect.center)
        super().handle_event(event)

    def _render_label(self):
        text = super()._render_label()
        if not self.tab.is_preview:
            return text
        # The next item replaces a tab with slanted text. Each step moves some rows of pixels to the right.
        width, height = text.get_size()
        slanted = pygame.Surface((width + height // self.SLANT, height), pygame.SRCALPHA)
        for y in range(height):
            slanted.blit(text, ((height - 1 - y) // self.SLANT, y), (0, y, width, 1))
        return slanted

    def _draw_back(self, surface):
        color = EDITOR_PANEL_STYLES["mod_maker"]["color"] if self.is_selected else HOVER_ROW_COLOR if self._is_hovered(self.rect) else TAB_COLOR
        draw_pixel_panel(surface, self.rect, color, None, gradient_strength=0.3, border_width=0)
        surface.fill(TAB_EDGE_COLOR, (self.rect.right - 1, self.rect.y, 1, self.rect.height))
        if self.is_selected:
            surface.fill(ACCENT_COLORS[1], (self.rect.x, self.rect.y, self.rect.width - 1, 2))


class NameEdit:
    """The player types a new name in a row of the list."""

    def __init__(self, maker):
        self.maker = maker
        #: The row that gets a new name, or None.
        self.key = None
        self._field, self._name, self._on_name = None, None, None
        #: (row, time) of the last click on a name, to find a double click.
        self._last_click = None, 0

    @property
    def is_active(self):
        return self.key is not None

    def click(self, key, is_open, start):
        """Click the name of a row. The first click opens the item, and the next one calls `start` to edit the name."""
        now = pygame.time.get_ticks()
        is_double = self._last_click[0] == key and now - self._last_click[1] <= FileBrowserScreen.DOUBLE_CLICK_MS
        self._last_click = key, now
        # A double click keeps the tab of an item, and it opens and closes a folder.
        if is_open and not is_double:
            start()
        else:
            self.maker.select_row(key)

    def start(self, key, name, on_name, max_length, *, selected=None, is_valid_char=None):
        """Edit a name. `on_name` uses the new one and returns whether that worked. The first `selected` letters are selected."""
        for element in self.maker.elements:
            if isinstance(element, TextField):
                element.active = False
        field = TextField(0, 0, 0, 0, name, max_length=max_length, font_preset="button_small", pad_x=4)
        if is_valid_char:
            field._valid_char = is_valid_char
        field._place_caret(0)
        field._place_caret(len(name) if selected is None else selected, extend=True)
        field.active = True
        self.key, self._field, self._name, self._on_name = key, field, name, on_name
        self.maker.refresh_ui()

    def place(self):
        """Put the field on its row, after the screen built its rows again."""
        row = self.maker.item_rows.get(self.key)
        if row:
            row.is_renaming = True
            self._field.rect = row.field_rect()
            self.maker.add_pane_row("items", self._field)

    def cancel(self):
        self.key = None
        self.maker.refresh_ui()

    def finish(self):
        """Use the name that the player typed. Returns whether that worked. The player can correct a name with an error."""
        name = self._field.text.strip()
        if not name or name == self._name:
            self.cancel()
            return True
        key, self.key = self.key, None
        if self._on_name(name):
            return True
        self.key, self._field.active = key, True
        return False

    def handle_event(self, event):
        """Use an event while the player types a name. Returns whether nothing else must get it."""
        if not self.is_active:
            return False
        if event.type == mobile_keyboard.KEYBOARD_DISMISSED or event.type == pygame.KEYDOWN and event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self.finish()
            return True
        if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
            self.cancel()
            return True
        if is_shortcut(event, pygame.K_s):
            return not self.finish()
        # The other buttons are the mouse wheel.
        if event.type != pygame.MOUSEBUTTONDOWN or event.button > 3:
            return False
        pane = self.maker.pane_rects()["items"]
        if self._field in self.maker.elements and self._field.rect.clip(pane).collidepoint(event.pos):
            return False
        # A click on something else keeps the new name, and then does its own work.
        rows = list(self.maker.item_rows)
        if not self.finish():
            return True
        # The new name can move the rows, so a click on the list could reach the wrong one.
        return list(self.maker.item_rows) != rows and pane.collidepoint(event.pos)


class DropTarget(NamedTuple):
    """Where a dragged row goes."""
    folder: str
    #: The item that comes after the dragged one, or None for the end of the folder.
    before: str = None
    #: Whether the player chose a place between two rows. Otherwise the folder decides.
    placed: bool = True
    #: The line, or the row of the folder, that shows the place.
    mark: pygame.Rect = None


class ListDrag:
    """The player drags a file or a folder to another place in the list of code files."""
    THRESHOLD = 6
    #: How near to the edge of the list the mouse scrolls it, and how fast.
    SCROLL_EDGE, SCROLL_STEP = 18, 6

    def __init__(self, page):
        self.page = page
        #: The path of the dragged row, or None.
        self.key = None
        self.is_active = False
        self.position = self._start = (0, 0)

    def cancel(self):
        self.key, self.is_active = None, False

    def _row_at(self, position):
        maker = self.page.maker
        if not maker.pane_rects()["items"].collidepoint(position):
            return None
        return next((key for key, row in maker.item_rows.items() if row.rect.collidepoint(position)), None)

    def can_start_at(self, position):
        """Whether a drag of a row can start at a place. The search shows no folders, and the cross is a button."""
        key = None if self.page.maker.search.text else self._row_at(position)
        return key is not None and not self.page.maker.item_rows[key].cross_rect.collidepoint(position)

    def handle_event(self, event):
        """Use an event. Returns whether the screen must not get it."""
        maker = self.page.maker
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self.cancel()
            # A swipe of a finger scrolls the list. A finger that holds first drags the row.
            swipe = getattr(event, "mobile_drag", False) and not getattr(event, "mobile_hold", False)
            if not swipe and self.can_start_at(event.pos):
                self.key, self._start = self._row_at(event.pos), event.pos
        elif self.key is None:
            return False
        elif event.type == pygame.MOUSEMOTION:
            if not event.buttons[0]:
                self.cancel()
                return False
            self.position = event.pos
            if not self.is_active and max(abs(event.pos[0] - self._start[0]), abs(event.pos[1] - self._start[1])) >= self.THRESHOLD:
                self.is_active = True
                # The row is not a click any more, and the list must not scroll with the mouse.
                maker.cancel_pointer_input(keep_drag=True)
            return self.is_active
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            self.position = event.pos
            key, target = self.key, self.target() if self.is_active else None
            was_active = self.is_active
            self.cancel()
            if target:
                self.page.drop(key, target)
            return was_active
        elif event.type == pygame.KEYDOWN and self.is_active:
            self.cancel()
            return True
        return False

    def target(self):
        """The DropTarget under the mouse, or None where the dragged row cannot go."""
        maker, code = self.page.maker, self.page.maker.code
        pane = maker.pane_rects()["items"]
        if not pane.collidepoint(self.position):
            return None
        name = code.name(self.key)
        key = self._row_at(self.position)
        if key is None:
            bottom = max((row.rect.bottom for row in maker.item_rows.values()), default=pane.y)
            return DropTarget("", mark=pygame.Rect(pane.x, bottom - 1, pane.width, 2))
        row, over = maker.item_rows[key], code.name(key)
        if over == name or over.startswith(f"{name}/"):
            return None
        part = (self.position[1] - row.rect.y) / row.rect.height
        if row.is_open is not None and part >= 0.25 and (part < 0.75 or row.is_open):
            return DropTarget(over, placed=False, mark=row.rect)
        folder = over.rpartition("/")[0]
        after = part >= 0.5
        siblings = [entry.name for entry in code.children(folder) if entry.name != name]
        index = siblings.index(over) + after
        line = pygame.Rect(row.rect.x + row.indent, row.rect.bottom - 1 if after else row.rect.y - 1, row.rect.width - row.indent, 2)
        return DropTarget(folder, siblings[index] if index < len(siblings) else None, mark=line)

    def update(self):
        """Scroll the list while the mouse is at its edge."""
        if not self.is_active:
            return
        maker = self.page.maker
        pane, scroll = maker.pane_rects()["items"], maker.pane("items")
        y, before = self.position[1], scroll.value
        if abs(y - pane.top) <= self.SCROLL_EDGE:
            scroll.scroll_by(self.SCROLL_STEP)
        elif abs(y - pane.bottom) <= self.SCROLL_EDGE:
            scroll.scroll_by(-self.SCROLL_STEP)
        if scroll.value != before:
            maker.refresh_ui()

    def draw(self, surface):
        if not self.is_active:
            return
        target = self.target()
        if target and target.placed:
            surface.fill(ACCENT_COLORS[1], target.mark)
        elif target:
            pygame.draw.rect(surface, ACCENT_COLORS[1], target.mark, 2)
        font = fonts.get("small")
        text = font.render(self.page.maker.code.name(self.key).rsplit("/", 1)[-1], True, c.UI_TEXT_BRIGHT)
        # Below the mouse, so that the name does not hide the place.
        icon = self.page.icon(self.key)
        icon_w = MenuRow.ICON_W if icon else 0
        box = pygame.Rect(self.position[0] + 10, self.position[1] + 11, text.get_width() + icon_w + 12, text.get_height() + 6)
        draw_pixel_panel(surface, box, SELECTED_ROW_COLOR, ACCENT_COLORS[1], gradient_strength=0.3, border_width=1)
        if icon:
            surface.blit(icon, icon.get_rect(midleft=(box.x + 6, box.centery)))
        surface.blit(text, text.get_rect(midleft=(box.x + 6 + icon_w, box.centery)))
