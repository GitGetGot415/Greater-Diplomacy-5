"""The army editor: an army's name, map emblem, and general, and the canvas for a custom emblem."""

from pathlib import Path

import pygame

import data.constants as c
from data import queries
from ui import dialogs
from ui.background_styles import ARMY_EDITOR_STYLES
from ui.bars import ui_bars
from ui.dialogs import file_exchange, pickers
from ui.navigation import screen_runner
from ui.navigation.modal_screen import ModalScreen
from ui.rendering import symbol_loader
from ui.rendering.font_manager import fonts
from ui.widgets import pixel_art, ui_elements
from ui.widgets.ui_elements import Button, Slider, TextField

EDITOR_BORDER = (125, 175, 240)
EDITOR_MIN_HEIGHT = 480
EDITOR_TABS = ("Army", "General")
EDITOR_TAB_TOP = 8
EDITOR_TAB_LEFT = 185
EDITOR_TAB_GAP = 6
EDITOR_TAB_HEIGHT = 32
FOOTER_BUTTON_SIZE = (98, 26)
FOOTER_BUTTON_GAP = 10

SYMBOL_TILE_SIZE = 40
SYMBOL_TILE_STEP = SYMBOL_TILE_SIZE + 8
SYMBOLS_PER_ROW = 12
SYMBOL_GRID_X = 35
SYMBOL_GRID_Y = 118
SYMBOL_CONTROLS_GAP = 14
EDITOR_WIDTH = 2 * SYMBOL_GRID_X + SYMBOLS_PER_ROW * SYMBOL_TILE_STEP - (SYMBOL_TILE_STEP - SYMBOL_TILE_SIZE)
COLOR_BAR_SIZE = (310, 18)
COLOR_BAR_STEP = 33
COLOR_CHANNELS = (("Red", (215, 75, 75)), ("Green", (75, 205, 105)), ("Blue", (80, 140, 230)))
SAMPLE_SIZE = (94, 44)
ROTATION_BUTTON_SIZE = (56, 27)
ROTATION_BUTTON_STEP = ROTATION_BUTTON_SIZE[0] + 6
FLIP_BUTTON_SIZE = (80, 27)
CONTROL_ROW_ROTATION_OFFSET = 160
CONTROL_ROW_FLIP_OFFSET = 415
CONTROL_ROW_X = (EDITOR_WIDTH - CONTROL_ROW_FLIP_OFFSET - FLIP_BUTTON_SIZE[0]) // 2
EMBLEM_BUTTON_COLOR = (39, 60, 95)

GENERAL_PORTRAIT_DRAW_SIZE = 240
GENERAL_CANVAS_CHECKER_SIZE = 12
GENERAL_PALETTE_STEP = 42
CANVAS_TOOL_STEP = 46
GENERAL_IMAGE_BUTTON_WIDTH = 76
GENERAL_IMAGE_BUTTON_STEP = GENERAL_IMAGE_BUTTON_WIDTH + 6

EMBLEM_DIALOG_SIZE = (500, 440)
EMBLEM_PIXEL_SIZE = 14
EMBLEM_CANVAS_SIZE = c.ARMY_CUSTOM_SYMBOL_SIZE * EMBLEM_PIXEL_SIZE
EMBLEM_GRID_COLOR = (130, 145, 170)
EMBLEM_SIDE_X = 330
EMBLEM_SIDE_BUTTON_WIDTH = 135
#: (label, saved pixel, canvas color, button color)
EMBLEM_BRUSHES = (
    ("Red", c.ARMY_CUSTOM_SYMBOL_RED, c.DEFAULT_ARMY_SYMBOL_COLOR, (215, 75, 75)),
    ("Black", c.ARMY_CUSTOM_SYMBOL_BLACK, c.COLOR_BLACK, (15, 15, 20)),
    ("Erase", c.ARMY_CUSTOM_SYMBOL_EMPTY, (190, 202, 222), (65, 75, 95)),
)


def draw_emblem(surface, army, center, size):
    """Draw an army's custom or picked emblem with its color, rotation, and flip."""
    color = tuple(queries.normalize_army_symbol_color(army.get("symbol_color")))
    if army.get("custom_symbol"):
        emblem = symbol_loader.get_custom_army_symbol(army["custom_symbol"], size, color)
    elif not army.get("symbol"):
        return
    else:
        key = f"{c.ARMY_SYMBOL_KEY_PREFIX}{army['symbol']}"
        native_size = symbol_loader.get_native_size(key, style="classic")
        if not native_size:
            return
        emblem = symbol_loader.get_symbol(key, size * 2 / max(native_size), color=color, style="classic")
    if emblem:
        emblem = symbol_loader.orient_army_symbol(
            emblem, queries.normalize_army_symbol_rotation(army.get("symbol_rotation")),
            queries.normalize_army_symbol_flipped(army.get("symbol_flipped")))
        surface.blit(emblem, emblem.get_rect(center=center))


def open_army_editor(map_screen, army, on_done=None):
    if army["id"] != c.UNASSIGNED_ARMY_ID:
        screen_runner._run_pygame_sub_screen(map_screen, ArmyEditor(map_screen, army), on_done=on_done)


def _small_button(x, y, size, color, text, callback, *, selected=False, sound_kind="click"):
    """A button with small text. `color` is a palette name or an RGB value. Back buttons have no sound_kind: go_back plays it."""
    button = Button(x, y, size, color if isinstance(color, str) else "grey", text, callback, font_preset="tiny", sound_kind=sound_kind)
    if not isinstance(color, str):
        button.set_colors(color, queries.lerp_color(color, c.COLOR_WHITE, 0.15))
    button.is_selected = selected
    return button


def _symbol_grid_height():
    """The height of the picker grid, including the no-emblem and custom choices."""
    rows = -(-(len(queries.army_symbol_choices()) + 2) // SYMBOLS_PER_ROW)
    return rows * SYMBOL_TILE_STEP - (SYMBOL_TILE_STEP - SYMBOL_TILE_SIZE)


class _ColorSlider(Slider):
    """One 0-255 color channel: its name on the left, a filled bar, and its value on the right."""

    def __init__(self, x, y, name, color, value, callback):
        super().__init__(x, y, COLOR_BAR_SIZE[0], name, value / 255, callback, click_track=True)
        self.rect.height = COLOR_BAR_SIZE[1]
        self.bar_color = color

    def draw(self, surface):
        font = fonts.get("tiny")
        surface.blit(font.render(self.text, True, self.bar_color), (self.rect.x - 96, self.rect.y + 2))
        ui_elements.draw_progress_bar(surface, self.rect, self.value, self.bar_color,
                                      track_color=(16, 22, 37), border_color=(140, 175, 220))
        surface.blit(font.render(str(round(self.value * 255)), True, (240, 240, 245)), (self.rect.right + 10, self.rect.y + 2))


class _CanvasScreen(ModalScreen):
    """A panel with a canvas: strokes, undo and redo, and Save and Cancel."""
    PANEL_STYLE = ARMY_EDITOR_STYLES["main"]
    PANEL_BORDER = EDITOR_BORDER
    PANEL_BORDER_WIDTH = 2
    is_drawing = False

    def paint(self, position, is_click):
        """Apply the current tool at a canvas position. Return True when a stroke is in progress."""
        raise NotImplementedError

    def record(self):
        """Add the finished stroke to self.history."""
        raise NotImplementedError

    def restore(self, snapshot):
        """Show one state of self.history."""
        raise NotImplementedError

    def undo(self):
        if self.history.can_undo:
            self.restore(self.history.undo())

    def redo(self):
        if self.history.can_redo:
            self.restore(self.history.redo())

    def finish_stroke(self):
        if self.is_drawing:
            self.is_drawing = False
            self.record()

    def cancel_pointer_input(self):
        self.finish_stroke()
        super().cancel_pointer_input()

    def handle_canvas_event(self, event):
        """Undo and redo keys, and strokes. Return True when a key was used."""
        # Text that the player types has its own undo.
        if event.type == pygame.KEYDOWN and not self.listening_for and event.mod & (pygame.KMOD_CTRL | pygame.KMOD_GUI):
            action = {pygame.K_z: self.undo, pygame.K_y: self.redo}.get(event.key)
            if action is not None:
                action()
                return True
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1 and self.canvas_rect.collidepoint(event.pos):
            self.is_drawing = self.paint(event.pos, True)
        elif event.type == pygame.MOUSEMOTION and self.is_drawing and event.buttons[0] and self.canvas_rect.collidepoint(event.pos):
            self.paint(event.pos, False)
        elif event.type == pygame.WINDOWFOCUSLOST or (event.type == pygame.MOUSEBUTTONUP and event.button == 1):
            self.finish_stroke()
        return False


class ArmyEditor(_CanvasScreen):
    """Edits a draft of one army. Only Save changes the army."""
    OVERLAY_ALPHA = 105

    def __init__(self, map_screen, army):
        height = max(EDITOR_MIN_HEIGHT, SYMBOL_GRID_Y + _symbol_grid_height() + SYMBOL_CONTROLS_GAP
                     + (len(COLOR_CHANNELS) - 1) * COLOR_BAR_STEP + COLOR_BAR_SIZE[1] + 16 + SAMPLE_SIZE[1] + 44)
        super().__init__(map_screen, None, panel_size=(EDITOR_WIDTH, height))
        self.army_id, self.country_id = army["id"], map_screen.session.player_country
        general = army.get("general", {})
        portrait = general.get("portrait_data")
        self.draft = {
            "name": army["name"],
            "general_name": general.get("name", ""),
            "general_portrait_name": general.get("portrait_name", ""),
            "general_portrait": (queries.decode_b64_to_surf(portrait, c.PORTRAIT_SIZE, is_portrait=True).copy()
                                 if portrait else None),
            "symbol": army.get("symbol", ""),
            "symbol_color": queries.normalize_army_symbol_color(army.get("symbol_color")),
            "symbol_rotation": queries.normalize_army_symbol_rotation(army.get("symbol_rotation")),
            "symbol_flipped": queries.normalize_army_symbol_flipped(army.get("symbol_flipped")),
            "custom_symbol": queries.normalize_army_custom_symbol(army.get("custom_symbol")),
        }
        rect = self.panel_rect
        self.active_tab = EDITOR_TABS[0]
        self.canvas_rect = pygame.Rect(rect.x + 20, rect.y + 142, GENERAL_PORTRAIT_DRAW_SIZE, GENERAL_PORTRAIT_DRAW_SIZE)
        self.palette_x = self.canvas_rect.right + 26
        self.colors_y = rect.y + SYMBOL_GRID_Y + _symbol_grid_height() + SYMBOL_CONTROLS_GAP
        self.sample_rect = pygame.Rect(
            (rect.x + CONTROL_ROW_X, self.colors_y + (len(COLOR_CHANNELS) - 1) * COLOR_BAR_STEP + COLOR_BAR_SIZE[1] + 16), SAMPLE_SIZE)
        self.army_name = TextField(
            rect.x + 70, rect.y + 57, rect.width - 92, 28, initial_text=self.draft["name"], max_length=queries.ARMY_NAME_MAX_LENGTH,
            on_change=lambda name: self._set("name", name), font_preset="tiny")
        self.general_name = TextField(
            rect.x + 70, rect.y + 91, rect.width - 92, 28, initial_text=self.draft["general_name"],
            max_length=queries.GENERAL_NAME_MAX_LENGTH, on_change=lambda name: self._set("general_name", name), font_preset="tiny")
        self.history = pixel_art.CanvasHistory(self.draft["general_portrait"], self.draft["general_portrait_name"])
        self.active_color = pygame.Color(c.COLOR_BLACK)
        self.draw_mode = "BRUSH"
        self.refresh_ui()

    def _set(self, name, value):
        self.draft[name] = value

    # -- controls ------------------------------------------------------- #

    def refresh_ui(self):
        rect = self.panel_rect
        self.elements = []
        for index, tab in enumerate(EDITOR_TABS):
            button = ui_elements.make_choice_button(
                rect.x + EDITOR_TAB_LEFT + index * (c.SIZES["browser_tool"][0] + EDITOR_TAB_GAP), rect.y + EDITOR_TAB_TOP,
                "browser_tool", tab, tab == self.active_tab, lambda selected=tab: self.select_tab(selected),
                idle_color="light_blue", sound_kind="select_category")
            button.rect.height = EDITOR_TAB_HEIGHT
            self.elements.append(button)
        footer_x, footer_y = rect.centerx - FOOTER_BUTTON_SIZE[0] - FOOTER_BUTTON_GAP // 2, rect.bottom - 42
        self.elements += [
            _small_button(rect.right - 30, rect.y + 10, (18, 18), "red", "X", self.handle_back_key, sound_kind=None),
            _small_button(footer_x, footer_y, FOOTER_BUTTON_SIZE, "green", "Save", self.save),
            _small_button(footer_x + FOOTER_BUTTON_SIZE[0] + FOOTER_BUTTON_GAP, footer_y, FOOTER_BUTTON_SIZE, "grey", "Cancel",
                          self.handle_back_key, sound_kind=None),
        ]
        if self.active_tab == "General":
            self._add_general_controls()
        else:
            self._add_army_controls()

    def _add_army_controls(self):
        rect, draft = self.panel_rect, self.draft
        self.emblem_tiles = []
        for index, symbol in enumerate(["", *queries.army_symbol_choices(), None]):
            row, column = divmod(index, SYMBOLS_PER_ROW)
            x, y = rect.x + SYMBOL_GRID_X + column * SYMBOL_TILE_STEP, rect.y + SYMBOL_GRID_Y + row * SYMBOL_TILE_STEP
            size = (SYMBOL_TILE_SIZE, SYMBOL_TILE_SIZE)
            if symbol is None:
                tile = _small_button(x, y, size, EMBLEM_BUTTON_COLOR, "Custom", self.draw_custom_emblem, selected=bool(draft["custom_symbol"]))
                tile.fit_text = tile.fit_single_line = True
            else:
                tile = _small_button(x, y, size, EMBLEM_BUTTON_COLOR, "", lambda value=symbol: self._pick_symbol(value),
                                     selected=not draft["custom_symbol"] and draft["symbol"] == symbol, sound_kind="select_sub_category")
                self.emblem_tiles.append((symbol, tile))
            self.elements.append(tile)
        for channel, (name, color) in enumerate(COLOR_CHANNELS):
            self.elements.append(_ColorSlider(rect.x + 116, self.colors_y + channel * COLOR_BAR_STEP, name, color, draft["symbol_color"][channel],
                                              lambda value, index=channel: self._set_channel(index, value)))
        row_y = self.sample_rect.y + 8
        for index, rotation in enumerate(c.ARMY_SYMBOL_ROTATIONS):
            self.elements.append(_small_button(
                rect.x + CONTROL_ROW_X + CONTROL_ROW_ROTATION_OFFSET + index * ROTATION_BUTTON_STEP, row_y, ROTATION_BUTTON_SIZE,
                EMBLEM_BUTTON_COLOR, f"{rotation}", lambda value=rotation: self._set_and_refresh("symbol_rotation", value),
                selected=draft["symbol_rotation"] == rotation, sound_kind="select_category"))
        self.elements += [
            _small_button(rect.x + CONTROL_ROW_X + CONTROL_ROW_FLIP_OFFSET, row_y, FLIP_BUTTON_SIZE, EMBLEM_BUTTON_COLOR, "Flip",
                          lambda: self._set_and_refresh("symbol_flipped", not draft["symbol_flipped"]), selected=draft["symbol_flipped"]),
            self.army_name,
        ]

    def _add_general_controls(self):
        canvas = self.canvas_rect
        x, tools_y, action_y = self.palette_x, canvas.top + 5 * GENERAL_PALETTE_STEP, canvas.bottom + 14
        icons = ui_elements.UI_ICONS
        self.export_portrait_button = self.button(canvas.x + 2 * GENERAL_IMAGE_BUTTON_STEP, action_y,
                                                  GENERAL_IMAGE_BUTTON_WIDTH, "blue", "Export", self._export_portrait)
        self.elements += [
            *pixel_art.swatch_buttons(x, canvas.top, 8, GENERAL_PALETTE_STEP, self._set_color),
            *pixel_art.tool_buttons(x, tools_y, CANVAS_TOOL_STEP, self.draw_mode, self._set_tool),
            Button(x + 3 * CANVAS_TOOL_STEP, tools_y, "small_square", "light_grey", "Brush Color",
                   self._pick_color, image=icons.get("colors"), show_text=False),
            Button(x + 4 * CANVAS_TOOL_STEP, tools_y, "small_square", "light_grey", "Null Color",
                   lambda: self._set_color((0, 0, 0, 0)), image=icons.get("red_line"), show_text=False),
            *pixel_art.history_buttons(x, action_y, CANVAS_TOOL_STEP, self.undo, self.redo),
            self.button(canvas.x, action_y, GENERAL_IMAGE_BUTTON_WIDTH, "orange", "Set", self._choose_portrait),
            self.button(canvas.x + GENERAL_IMAGE_BUTTON_STEP, action_y, GENERAL_IMAGE_BUTTON_WIDTH, "green", "Import", self._import_portrait),
            self.export_portrait_button,
            self.button(x + 2 * CANVAS_TOOL_STEP, action_y, 146, "red", "Remove General", self._remove_general),
            self.general_name,
        ]
        self.export_portrait_button.disabled = self.draft["general_portrait"] is None

    def select_tab(self, tab):
        self.army_name.active = self.general_name.active = False
        self.active_tab = tab
        self.refresh_ui()

    # -- the Army tab ---------------------------------------------------- #

    def _set_and_refresh(self, name, value):
        self._set(name, value)
        self.refresh_ui()

    def _pick_symbol(self, symbol):
        self._set("custom_symbol", None)
        self._set_and_refresh("symbol", symbol)

    def _set_channel(self, channel, value):
        self.draft["symbol_color"][channel] = round(255 * value)

    def draw_custom_emblem(self):
        screen_runner._run_pygame_sub_screen(self.map_screen, CustomEmblemEditor(self.map_screen, self.draft["custom_symbol"], self._use_custom_emblem))

    def _use_custom_emblem(self, custom_symbol):
        self._set("symbol", "")
        self._set_and_refresh("custom_symbol", custom_symbol)

    # -- the General tab ------------------------------------------------- #

    def _set_color(self, color):
        self.active_color = pygame.Color(color)

    def _set_tool(self, tool):
        self.draw_mode = tool
        self.refresh_ui()

    def _pick_color(self):
        pickers.open_color_picker(self, "Choose Brush Color", self.active_color, self._set_color, allow_alpha=True)

    def _choose_portrait(self):
        pickers.open_asset_image_picker(self, "Set Portrait", c.PORTRAITS_DIR, self.load_portrait)

    def _import_portrait(self):
        pickers.open_file_browser(self, "Select Portrait Image", c.PORTRAITS_DIR,
                                  extensions=[".png", ".jpg", ".jpeg", ".bmp"], on_confirm_callback=self.load_portrait)

    def _export_portrait(self):
        if self.draft["general_portrait"] is not None:
            name = self.general_name.text.strip() or self.draft["general_portrait_name"]
            file_exchange.export_png(self.draft["general_portrait"], name, "General", game_state=self)

    def load_portrait(self, path):
        if self.done:
            return
        try:
            portrait = pixel_art.load_canvas_image(path, c.PORTRAIT_SIZE, keep_alpha=True)
        except (pygame.error, OSError):
            self.map_screen.show_feedback("Portrait load failed.")
            return
        portrait_name = "".join(char for char in Path(path).stem if char.isprintable()).strip()
        self._set_portrait(portrait, portrait_name[:queries.GENERAL_NAME_MAX_LENGTH].rstrip())
        self.record()

    def _general_name_follows_portrait(self):
        return self.general_name.text.strip() in ("", self.draft["general_portrait_name"])

    def _set_portrait(self, portrait, portrait_name):
        if self._general_name_follows_portrait():
            self.general_name.set_text(portrait_name)
        self._set("general_portrait", portrait)
        self._set("general_portrait_name", portrait_name)

    def _remove_general(self):
        self.general_name.set_text("")
        self._set_portrait(None, "")
        self.history = pixel_art.CanvasHistory(None, "")

    def restore(self, snapshot):
        portrait, portrait_name = snapshot
        if portrait_name != self.draft["general_portrait_name"]:
            self._set_portrait(portrait, portrait_name)
        else:
            self._set("general_portrait", portrait)

    def record(self):
        self.history.record(self.draft["general_portrait"], self.draft["general_portrait_name"])

    def paint(self, position, is_click):
        portrait = self.draft["general_portrait"]
        picking = self.draw_mode == "PICKER"
        if portrait is None:
            portrait = pygame.Surface(c.PORTRAIT_SIZE, pygame.SRCALPHA)
            if not picking:
                self._set("general_portrait", portrait)
        color = pixel_art.apply_tool(portrait, self.canvas_rect, position, self.draw_mode, self.active_color, is_click)
        if color is not None:
            self._set_color(color)
            self._set_tool("BRUSH")
        return not picking

    # -- input and saving ------------------------------------------------ #

    def army_exists(self):
        """Whether the player still controls this army. A turn can remove it while the editor is open."""
        world, country = self.map_screen.world, self.map_screen.session.player_country
        return self.country_id == country and any(
            army["id"] == self.army_id for army in queries.get_armies(country, world.nation_data, world.map_data))

    def handle_events(self, events):
        for event in events:
            if self.done:
                return
            if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                self.handle_back_key()
            elif event.type == pygame.KEYDOWN and event.key == pygame.K_RETURN:
                self.save()
            elif self.active_tab != "General" or not self.handle_canvas_event(event):
                super().handle_events([event])

    def handle_back_key(self):
        self.go_back()

    def save(self):
        draft, world = self.draft, self.map_screen.world
        if not self.army_exists() or not queries.realtime_turn_open(self.map_screen):
            return
        general = None
        general_name, portrait = draft["general_name"].strip(), draft["general_portrait"]
        if general_name or portrait is not None:
            general = {"name": general_name}
            if portrait is not None:
                general["portrait_data"] = queries.encode_surf_to_b64(portrait)
                if draft["general_portrait_name"]:
                    general["portrait_name"] = draft["general_portrait_name"]
        army = queries.update_army_presentation(
            self.country_id, self.army_id, draft["name"], draft["symbol"], draft["symbol_color"], draft["symbol_rotation"],
            draft["symbol_flipped"], draft["custom_symbol"], world.nation_data, world.map_data, general=general)
        if army is None:
            if not draft["name"].strip():
                self.map_screen.show_feedback("Enter an army name.")
            else:
                dialogs.show_warning("I think you forgot something", "You need to give your general both a name and a portrait!", opening_sound="info")
            return
        self.map_screen.invalidate_map_presentation_cache(orders_only=True)
        self.map_screen.show_feedback(f"Updated {army['name']}.")
        self.finish_exit()

    def update(self):
        if not self.army_exists():
            self.finish_exit()
        elif self.active_tab == "General":
            self.export_portrait_button.disabled = self.draft["general_portrait"] is None

    # -- drawing --------------------------------------------------------- #

    def draw_body(self, surface):
        rect = self.panel_rect
        surface.blit(fonts.get("button").render("Edit Army", True, (235, 245, 255)), (rect.x + 18, rect.y + 11))
        active_tab = self.elements[EDITOR_TABS.index(self.active_tab)].rect
        for start, end in ((rect.left + 20, active_tab.left), (active_tab.right, rect.right - 20)):
            pygame.draw.line(surface, EDITOR_BORDER, (start, active_tab.bottom), (end, active_tab.bottom))
        if self.active_tab == "General":
            self._draw_general(surface)
        else:
            self._draw_army(surface)

    def _draw_army(self, surface):
        rect, sample = self.panel_rect, self.sample_rect
        for text, position in (("Name", (rect.x + 20, rect.y + 66)), ("Map emblem", (rect.x + 20, rect.y + 98)),
                               ("Rotation", (sample.right + 12, sample.y + 15))):
            self.label(surface, text, position, preset="tiny")
        style = ARMY_EDITOR_STYLES["emblem_preview"]
        ui_elements.draw_pixel_panel(surface, sample, style["color"], (110, 155, 215), recessed=True,
                                     gradient_strength=style["gradient_strength"])
        draw_emblem(surface, self.draft, sample.center, 32)

    def _draw_general(self, surface):
        rect, canvas = self.panel_rect, self.canvas_rect
        self.general_name.text_color = c.UI_TEXT_LIGHT if self._general_name_follows_portrait() else c.COLOR_WHITE
        for text, position in (("Name", (rect.x + 20, rect.y + 98)), ("Portrait", (canvas.x, canvas.y - 19)),
                               ("Color Palette", (self.palette_x, canvas.y - 19))):
            self.label(surface, text, position, preset="tiny")
        surface.blit(pixel_art.transparency_checkerboard(canvas.size, GENERAL_CANVAS_CHECKER_SIZE), canvas)
        portrait = self.draft["general_portrait"]
        if portrait is not None:
            surface.blit(pygame.transform.scale(portrait, canvas.size), canvas)
        pygame.draw.rect(surface, EDITOR_BORDER, canvas, 2)
        swatch = pygame.Rect(self.palette_x + 5 * CANVAS_TOOL_STEP, canvas.y + 5 * GENERAL_PALETTE_STEP, 40, 40)
        pygame.draw.rect(surface, c.COLOR_WHITE, swatch)
        ui_bars.draw_translucent_panel(surface, swatch, self.active_color)
        pygame.draw.rect(surface, EDITOR_BORDER, swatch, 2)

    def draw_foreground(self, surface):
        if self.active_tab == "Army":
            for symbol, tile in self.emblem_tiles:
                draw_emblem(surface, {**self.draft, "symbol": symbol, "custom_symbol": None}, tile.rect.center, 26)
        self.draw_feedback(surface)


class CustomEmblemEditor(_CanvasScreen):
    """The canvas of a custom emblem. Done gives the drawn rows to on_done."""
    OVERLAY_ALPHA = 130

    def __init__(self, map_screen, custom_symbol, use_emblem):
        super().__init__(map_screen, None, panel_size=EMBLEM_DIALOG_SIZE)
        self.use_emblem = use_emblem
        self.canvas_rect = pygame.Rect(self.panel_rect.x + 20, self.panel_rect.y + 82, EMBLEM_CANVAS_SIZE, EMBLEM_CANVAS_SIZE)
        self.canvas = self._blank_canvas()
        colors = {pixel: color for _name, pixel, color, _button_color in EMBLEM_BRUSHES}
        for y, row in enumerate(queries.normalize_army_custom_symbol(custom_symbol) or ()):
            for x, pixel in enumerate(row):
                self.canvas.set_at((x, y), colors[pixel])
        self.history = pixel_art.CanvasHistory(self.canvas)
        self.brush_color = c.DEFAULT_ARMY_SYMBOL_COLOR
        self.refresh_ui()

    @staticmethod
    def _blank_canvas():
        canvas = pygame.Surface((c.ARMY_CUSTOM_SYMBOL_SIZE, c.ARMY_CUSTOM_SYMBOL_SIZE))
        canvas.fill(EMBLEM_BRUSHES[-1][2])
        return canvas

    def rows(self):
        """The drawn emblem as saved, or None for an empty canvas."""
        pixels = {tuple(color): pixel for _name, pixel, color, _button_color in EMBLEM_BRUSHES}
        size = range(c.ARMY_CUSTOM_SYMBOL_SIZE)
        return queries.normalize_army_custom_symbol(["".join(pixels[tuple(self.canvas.get_at((x, y)))[:3]] for x in size) for y in size])

    def refresh_ui(self):
        rect, x = self.panel_rect, self.panel_rect.x + EMBLEM_SIDE_X
        self.elements = [
            *(_small_button(x, rect.y + 114 + index * 43, (EMBLEM_SIDE_BUTTON_WIDTH, 32), button_color, name,
                            lambda value=color: self._assign("brush_color", value), selected=color == self.brush_color)
              for index, (name, _pixel, color, button_color) in enumerate(EMBLEM_BRUSHES)),
            _small_button(x, rect.y + 268, (EMBLEM_SIDE_BUTTON_WIDTH, 30), "grey", "Clear", self._clear),
            *pixel_art.history_buttons(x, rect.y + 312, CANVAS_TOOL_STEP, self.undo, self.redo),
            _small_button(rect.right - 224, rect.bottom - 42, (94, 26), "green", "Done", self._finish),
            _small_button(rect.right - 120, rect.bottom - 42, (94, 26), "grey", "Cancel", self.go_back, sound_kind=None),
        ]

    def paint(self, position, is_click):
        pixel_art.apply_tool(self.canvas, self.canvas_rect, position, "BRUSH", self.brush_color, is_click)
        return True

    def restore(self, snapshot):
        self.canvas, = snapshot

    def record(self):
        self.history.record(self.canvas)

    def _clear(self):
        self.canvas = self._blank_canvas()
        self.record()

    def _finish(self):
        rows = self.rows()
        if rows is None:
            self.map_screen.show_feedback("Draw at least one red or black pixel.")
            return
        self.finish_exit()
        self.use_emblem(rows)

    def handle_events(self, events):
        for event in events:
            if self.done:
                return
            if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                self.handle_back_key()
            elif event.type == pygame.KEYDOWN and event.key == pygame.K_RETURN:
                self._finish()
            elif not self.handle_canvas_event(event):
                super().handle_events([event])

    def draw_body(self, surface):
        rect, canvas = self.panel_rect, self.canvas_rect
        surface.blit(fonts.get("button").render("Draw Custom Emblem", True, (235, 245, 255)), (rect.x + 18, rect.y + 15))
        size = c.ARMY_CUSTOM_SYMBOL_SIZE
        self.label(surface, f"{size} x {size} pixels; red, black, or erase", (rect.x + 20, rect.y + 49), preset="tiny")
        self.label(surface, "Brush", (rect.x + EMBLEM_SIDE_X, rect.y + 82), preset="tiny")
        surface.blit(pygame.transform.scale(self.canvas, canvas.size), canvas)
        for x in range(canvas.left, canvas.right, EMBLEM_PIXEL_SIZE):
            for y in range(canvas.top, canvas.bottom, EMBLEM_PIXEL_SIZE):
                pygame.draw.rect(surface, EMBLEM_GRID_COLOR, (x, y, EMBLEM_PIXEL_SIZE, EMBLEM_PIXEL_SIZE), 1)
        pygame.draw.rect(surface, (150, 190, 245), canvas, 2)

    def draw_foreground(self, surface):
        self.draw_feedback(surface)
