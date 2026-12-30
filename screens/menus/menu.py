import time
import math
from functools import lru_cache

import pygame
import webbrowser
import threading
import urllib.request
import urllib.error
from ui.widgets import ui_elements
from ui import sound_effects
from ui.bars import ui_bars
from ui.navigation.screen import Screen
from ui.widgets.ui_elements import Button
import data.constants as c
from data.io import mod_assets
from data import queries
from data.migrations import version_number
from data.io import standalone_game
from screens.game import map_launch
from ui.dialogs import pickers
from data.platform import IS_WEB, browser_fetch_text, run_background, verified_https_context
from ui.rendering.font_manager import fonts
from ui.rendering.standalone_background import StandaloneBackground

from ui.dialogs.character_select_screen import CHARACTERS_DIR
from ui import dialogs
import mod_loader

MENU_BOTTOM_TEXT_COLOR = c.COLOR_WHITE
MENU_BOTTOM_TEXT_HOVER_COLOR = (100, 255, 100)

# --- Dynamic Menu Text & Links ---
MENU_VERSION_API_URL = "https://api.github.com/repos/GitGetGot415/Greater-Diplomacy-5/contents/version.txt"
MENU_VERSION_ACCEPT = "application/vnd.github.v3.raw"

# The first item will be placed at the bottom, and subsequent items will stack upwards.
MENU_BOTTOM_TEXTS = [
    {"main_text": "Discord - ", "link_text": "https://discord.gg/f5Jugz9SKa", "url": "https://discord.gg/f5Jugz9SKa/"},
    {"main_text": "Github - ", "link_text": "https://github.com/GitGetGot415/Greater-Diplomacy-5", "url": "https://github.com/GitGetGot415/Greater-Diplomacy-5/"}
]
MENU_BOTTOM_TEXT_START_X = 20
MENU_BOTTOM_TEXT_START_Y = c.SCREEN_HEIGHT - 40
MENU_BOTTOM_TEXT_STEP_Y = -30

MENU_MAIN_BUTTON_TABLE = [
    {
        "attribute": "load_game_btn",
        "text": "Load Game",
        "color": "yellow",
        "state": "LOAD_GAME",
        "image": "load_game",
        "text_size": 24,
    },
    {
        "attribute": "multiplayer_btn",
        "text": "Multiplayer",
        "color": "red",
        "state": "MULTIPLAYER_MENU",
        "image": "mail",
        "text_size": 24,
    },
    {
        "attribute": "map_editor_btn",
        "text": "Map Editor",
        "color": "orange",
        "state": "MAP_EDITOR_MENU",
        "image": "map_editor",
        "text_size": 24,
    },
]

MENU_BUTTON_TABLE = [
    {
        "attribute": "settings_btn",
        "text": "Settings",
        "color": "grey",
        "state": "SETTINGS",
        "image": "settings",
        "text_size": 24,
    },
    {
        "attribute": "music_btn",
        "text": "Music",
        "color": "blue",
        "state": "MUSIC_PLAYER",
        "image": "music",
        "text_size": 24,
    },
    {
        "attribute": "credits_btn",
        "text": "Credits",
        "color": "purple",
        "state": "CREDITS",
        "image": "credits",
        "text_size": 24,
    },
    {
        "attribute": "assets_btn",
        "text": "Assets",
        "color": "pink",
        "state": "VIEW_ASSETS",
        "image": "brush",
        "text_size": 24,
    },
    {
        "attribute": "mods_btn",
        "text": "Mods",
        "color": "light_blue",
        "state": "MODS",
        # A row's optional "action" names the Menu method its button calls in place of go_to(state).
        "action": "open_mods",
        "image": "mods",
        "text_size": 24,
    },
    {
        "attribute": "translate_btn",
        "text": "Translate",
        "color": "white",
        "state": "TRANSLATION_MENU",
        "image": "export",
        "text_size": 24,
    }
]

# A standalone game keeps only these table buttons, in this order below New Game. New Game starts its one scenario.
STANDALONE_MENU_STATES = ("LOAD_GAME", "SETTINGS", "MUSIC_PLAYER", "CREDITS")
# A standalone game's menu is one centered column of equal grey text buttons on the button panel.
STANDALONE_MENU_BUTTON_SIZE = (180, 38)
STANDALONE_MENU_BUTTON_GAP = 10
STANDALONE_MENU_TEXT_SIZE = 24
STANDALONE_MENU_BUTTON_COLOR = "grey"

# The sound each table button plays. Other buttons click.
MENU_BUTTON_SOUNDS = {"MUSIC_PLAYER": "open_music", "SETTINGS": "open_settings", "CREDITS": "paper",
                      "VIEW_ASSETS": "paper", "MODS": "paper", "TRANSLATION_MENU": "paper"}


def _menu_table_rows(table, standalone):
    if not standalone:
        return table
    return [row for row in table if row["state"] in STANDALONE_MENU_STATES]


MENU_WATERLINE_RATIO = 0.6
MENU_SKY_STEPPED = False  # False gives a smooth gradient
MENU_SKY_DITHERING = False
MENU_SKY_BANDS = 12
MENU_WATER_STEPPED = False
MENU_WATER_DITHERING = False
MENU_WATER_BANDS = 12

# Sign and grass platform shading
MENU_SIGN_GRADIENT_ENABLED = True
MENU_SIGN_GRADIENT_STRENGTH = 0.5
MENU_SCENERY_GRADIENT_ENABLED = True
MENU_SCENERY_GRADIENT_STRENGTH = 1.0
MENU_SCENERY_GRADIENT_START = 0.0   # image top (0.0 - 1.0)
MENU_SCENERY_GRADIENT_END = 0.5     # image bottom (0.0 - 1.0)
MENU_SCENERY_BRIGHTNESS = -10       # -255 to 255

# Center button group: position, panel appearance, and entrance animation
MENU_BUTTON_GROUP_POSITION = (460, 220)
MENU_BUTTON_PANEL_PADDING = 16
MENU_BUTTON_PANEL_COLOR = (45, 45, 70)
MENU_BUTTON_PANEL_GRADIENT_STRENGTH = 1.0
MENU_BUTTON_PANEL_BORDER_COLOR = (15, 15, 25)
MENU_BUTTON_PANEL_BORDER_WIDTH = 2
MENU_BUTTON_GROUP_INTRO_DELAY_MS = 200
MENU_BUTTON_GROUP_INTRO_DURATION_MS = 650
MENU_CUSTOM_BATTLE_POSITION = (c.SCREEN_WIDTH - 180, 70)

# Edit these RGB colors
MENU_SKY_START_COLOR = (24, 28, 65)
MENU_SKY_END_COLOR = (220, 120, 140)

# Fade
MENU_SKY_FADE_ENABLED = True
MENU_SKY_START_FADE_COLOR = (24, 28, 65)
MENU_SKY_END_FADE_COLOR = (160, 60, 80)
MENU_SKY_FADE_CYCLE_SECONDS = 8.0  # Full cycle: original colors to targets and back
# Options: "linear", "ease_in", "ease_out", "ease_in_out"
MENU_SKY_FADE_IN_EASING = "ease_in_out"  # Original colors to target colors
MENU_SKY_FADE_OUT_EASING = "ease_in_out"  # Target colors back to original colors

MENU_WATER_START_COLOR = (30, 62, 160)
MENU_WATER_END_COLOR = (10, 25, 55)
MENU_WATER_START_FADE_COLOR = (20, 42, 115)
MENU_WATER_END_FADE_COLOR = (6, 15, 35)
MENU_CHECKERBOARD_COLOR = (60, 30, 90)
MENU_CHECKERBOARD_OPACITY = 50  # 0 hides the overlay; 255 makes it opaque
MENU_WATER_CHECKERBOARD_OPACITY = 30  # Reflected pattern: 0 hides it; 255 makes it opaque
MENU_WATER_CHECKERBOARD_HEIGHT_SCALE = 0.5  # 0.5 gives half-height squares; must be greater than zero
MENU_WATER_CHECKERBOARD_ANGLE = 50.0  # Degrees from vertical. Negative angles slant the other way; 0 is vertical


@lru_cache(maxsize=4)
def _menu_background(size, sky_start_color=MENU_SKY_START_COLOR, sky_end_color=MENU_SKY_END_COLOR,
                     water_start_color=MENU_WATER_START_COLOR, water_end_color=MENU_WATER_END_COLOR):
    """Cache the sky and water by viewport size and current endpoint colors."""
    width, height = size
    background = pygame.Surface(size)
    sky_height = round(height * MENU_WATERLINE_RATIO)
    colors = (sky_start_color, sky_end_color)
    ui_elements.draw_color_gradient(
        background, pygame.Rect(0, 0, width, sky_height), colors,
        stepped=MENU_SKY_STEPPED, bands=MENU_SKY_BANDS, dithering=MENU_SKY_DITHERING)
    ui_elements.draw_color_gradient(
        background, pygame.Rect(0, sky_height, width, height - sky_height),
        (water_start_color, water_end_color),
        stepped=MENU_WATER_STEPPED, bands=MENU_WATER_BANDS, dithering=MENU_WATER_DITHERING)
    return background


def _menu_fade_progress(progress, easing):
    """Apply the selected speed curve to one direction of the background fade."""
    if easing == "linear":
        return progress
    if easing == "ease_in":
        return progress * progress
    if easing == "ease_out":
        return 1.0 - (1.0 - progress) ** 2
    if easing == "ease_in_out":
        return (1.0 - math.cos(math.pi * progress)) / 2.0
    raise ValueError(
        f"Unknown sky fade easing {easing!r}. "
        "Use linear, ease_in, ease_out, or ease_in_out in MENU_SKY_FADE_IN_EASING and MENU_SKY_FADE_OUT_EASING.")


def _menu_gradient_colors():
    """Fade sky and water endpoints together with one shared timing and easing calculation."""
    if not MENU_SKY_FADE_ENABLED:
        return (MENU_SKY_START_COLOR, MENU_SKY_END_COLOR,
                MENU_WATER_START_COLOR, MENU_WATER_END_COLOR)
    if MENU_SKY_FADE_CYCLE_SECONDS <= 0:
        raise ValueError("MENU_SKY_FADE_CYCLE_SECONDS must be greater than zero.")
    phase = (pygame.time.get_ticks() / (1000.0 * MENU_SKY_FADE_CYCLE_SECONDS)) % 1.0
    if phase < 0.5:
        blend = _menu_fade_progress(phase * 2.0, MENU_SKY_FADE_IN_EASING)
    else:
        blend = 1.0 - _menu_fade_progress((phase - 0.5) * 2.0, MENU_SKY_FADE_OUT_EASING)
    return (queries.lerp_color(MENU_SKY_START_COLOR, MENU_SKY_START_FADE_COLOR, blend),
            queries.lerp_color(MENU_SKY_END_COLOR, MENU_SKY_END_FADE_COLOR, blend),
            queries.lerp_color(MENU_WATER_START_COLOR, MENU_WATER_START_FADE_COLOR, blend),
            queries.lerp_color(MENU_WATER_END_COLOR, MENU_WATER_END_FADE_COLOR, blend))


@lru_cache(maxsize=2)
def _menu_checkerboard_overlay(tile, opacity, reflected=False, height_scale=1.0):
    """Cache a transparent copy without changing the shared checkerboard tile."""
    overlay = pygame.transform.flip(tile, False, True) if reflected else tile.copy()
    if reflected:
        if height_scale <= 0:
            raise ValueError("MENU_WATER_CHECKERBOARD_HEIGHT_SCALE must be greater than zero.")
        height = max(1, round(tile.get_height() * height_scale))
        if height != tile.get_height():
            overlay = pygame.transform.scale(overlay, (tile.get_width(), height))
    overlay.set_alpha(opacity)
    return overlay


def _ease_out_expo(t):
    """Fast start that eases into the resting position: 1 - 2^-10t."""
    if t <= 0:
        return 0.0
    if t >= 1:
        return 1.0
    return 1 - pow(2, -10 * t)

def _lerp(a, b, t):
    return a + (b - a) * t

def _load_scaled_image(path, factor):
    """Loads a PNG and scales it by `factor` with nearest-neighbour scaling,
    which keeps pixel art crisp instead of the blur smoothscale would add."""
    raw = mod_assets.load_image(path).convert_alpha()
    size = (int(raw.get_width() * factor), int(raw.get_height() * factor))
    return pygame.transform.scale(raw, size)

class Menu(Screen):
    # Intro animation timings, in ms. Title drops from above, sign slides in
    # from the right. Center buttons rise together with their panel.
    # Other controls and bottom text keep their separate entrance timings.
    TITLE_INTRO_MS = 900
    SIGN_INTRO_MS = 900
    # Hildehrand slides in from the left, just slightly after the sign starts
    # sliding in from the right, so the two don't read as one flat block
    # arriving together.
    HILDEHRAND_INTRO_DELAY_MS = 150
    # Nearest-neighbour upscale applied to whichever character portrait is picked.
    HILDEHRAND_SCALE = 2
    BUTTON_INTRO_DURATION_MS = 500
    BUTTON_INTRO_CASCADE_MS = 650
    INTRO_SLIDE_START_MARGIN = 40
    EXIT_INTRO_START_MARGIN = 2000
    GROUND_INTRO_START_MARGIN = 1600
    SIGN_INTRO_START_MARGIN = 200
    # How far below the screen bottom rows start from, so they're fully
    # hidden (not just off their mark) until their delay elapses.
    BUTTON_INTRO_START_MARGIN = 60

    @staticmethod
    def _stagger_by_y(target_ys, cascade_ms):
        """Maps each y position to a start delay: smaller y (higher on
        screen) gets a smaller delay, larger y gets a larger delay."""
        min_y, max_y = min(target_ys), max(target_ys)
        spread = max_y - min_y
        if spread <= 0:
            return lambda y: 0.0
        return lambda y: (y - min_y) / spread * cascade_ms

    def __init__(self, standalone_title=None, standalone_settings=None):
        """Build the main menu. A standalone game's menu uses its title and export settings.

        The Standalone Export screen previews a standalone menu by passing the title and
        settings of the game that it sets up. Otherwise a standalone game reads its own.
        """
        super().__init__()
        if standalone_title is None and standalone_game.IS_STANDALONE:
            standalone_title, standalone_settings = standalone_game.title(), standalone_game.export_settings()
        self.is_standalone = standalone_title is not None
        self.standalone_settings = (queries.normalized_standalone_export_settings(standalone_settings)
                                    if self.is_standalone else None)
        self.standalone_background = StandaloneBackground(standalone_settings) if self.is_standalone else None

        # Hildehrand stands near the left edge of the screen, scaled the same
        # nearest-neighbour way as The Sign.png (not smoothscale) so the
        # pixel art stays crisp instead of blurring. The portrait is anchored
        # by its BOTTOM-LEFT corner rather than its center: every portrait
        # grows up-and-right from this one fixed point, so a short/narrow
        # image never looks like it's floating above the ground, and a
        # tall/wide one never sinks through the floor or gets cut off past
        # the edge of the screen.
        #
        # --- EDIT THESE TWO NUMBERS TO MOVE HILDEHRAND ---
        hildehrand_anchor_x = 25   # distance from the left edge of the screen
        hildehrand_anchor_y = (c.SCREEN_HEIGHT // 2) + 120   # the "floor" line the feet rest on
        self._hildehrand_anchor_bottomleft = (hildehrand_anchor_x, hildehrand_anchor_y)

        if self.is_standalone:
            # A standalone game's menu draws only its chosen background: no sign, ground, or portrait.
            self.sign_image = self.sign_rect = None
            self.right_ground_image = self.right_ground_rect = None
            self.left_ground_image = self.left_ground_rect = None
            self.hildehrand_image = None
        else:
            self._load_scenery()

        self._hildehrand_draw_pos = (
            self.hildehrand_image.get_rect(bottomleft=self._hildehrand_anchor_bottomleft).topleft
            if self.hildehrand_image else self._hildehrand_anchor_bottomleft
        )

        self.title_image = self.title_rect = None
        # A standalone game's menu shows no title. Its Credits screen names Greater Diplomacy 5.
        try:
            if not self.is_standalone:
                raw_title = mod_assets.load_image(f"{c.BACKGROUNDS_DIR}/Title.png").convert_alpha()
                title_width = min(raw_title.get_width(), c.SCREEN_WIDTH - 80)
                title_scale = title_width / raw_title.get_width()
                title_size = (title_width, int(raw_title.get_height() * title_scale))
                self.title_image = pygame.transform.smoothscale(raw_title, title_size)
                self.title_rect = self.title_image.get_rect()
                self.title_rect.left = 20
                self.title_rect.top = 20
        except (pygame.error, OSError) as e:
            print(f"[ERROR] Could not load the title image: {e}")
            self.title_image = None
            self.title_rect = None

        # Intro animation clock; title/sign/buttons/text all ease in relative
        # to this timestamp. Start horizontally animated art off-screen even
        # before the first update() tick, so it cannot flash at its resting
        # position for one frame.
        self.intro_start_ticks = pygame.time.get_ticks()
        self._title_draw_pos = self.title_rect.topleft if self.title_rect else (0, 0)
        self._sign_draw_pos = (
            c.SCREEN_WIDTH + self.sign_rect.width + self.SIGN_INTRO_START_MARGIN,
            self.sign_rect.y,
        ) if self.sign_rect else (0, 0)
        self._right_ground_draw_pos = (
            c.SCREEN_WIDTH + self.GROUND_INTRO_START_MARGIN,
            self.right_ground_rect.y,
        ) if self.right_ground_rect else (0, 0)
        self._left_ground_draw_pos = (
            -self.left_ground_rect.width - self.GROUND_INTRO_START_MARGIN,
            self.left_ground_rect.y,
        ) if self.left_ground_rect else (0, 0)

        # (y offset from centre, label, color, icon, destination state) — one row
        # per centred menu entry, so adding a screen is a single line here.
        # Both menu button groups are generated from separate table settings.
        self.elements = []

        # The primary New Game action is standalone so its position, size, and
        # text size can be edited independently from the other menu buttons.
        new_game_button_size = (200, 100)
        new_game_text_size = 28
        self.new_game_btn = Button(
            MENU_BUTTON_GROUP_POSITION[0],
            MENU_BUTTON_GROUP_POSITION[1],
            new_game_button_size,
            "green",
            "New Game",
            self.start_standalone_game if self.is_standalone else lambda: self.go_to("NEW_GAME"),
            image=ui_elements.UI_ICONS.get("new_game"),
            font_size=new_game_text_size,
        )
        self.elements.append(self.new_game_btn)

        main_button_size = (200, 45)
        main_table_x, main_table_y = (MENU_BUTTON_GROUP_POSITION[0], MENU_BUTTON_GROUP_POSITION[1] + 110)
        main_button_w, main_button_h = main_button_size
        main_columns = 1
        for index, button_data in enumerate(_menu_table_rows(MENU_MAIN_BUTTON_TABLE, self.is_standalone)):
            row, column = divmod(index, main_columns)
            button = Button(
                main_table_x + column * (main_button_w + 10),
                main_table_y + row * (main_button_h + 10),
                main_button_size,
                button_data["color"],
                button_data["text"],
                lambda state=button_data["state"]: self.go_to(state),
                image=ui_elements.UI_ICONS.get(button_data.get("image")),
                font_size=button_data.get("text_size"),
            )
            setattr(self, button_data["attribute"], button)
            self.elements.append(button)

        button_size = (130, 40)
        table_x, table_y = MENU_BUTTON_GROUP_POSITION[0] + 210, MENU_BUTTON_GROUP_POSITION[1]
        button_w, button_h = button_size
        columns = 1
        for index, button_data in enumerate(_menu_table_rows(MENU_BUTTON_TABLE, self.is_standalone)):
            row, column = divmod(index, columns)
            button = Button(
                table_x + column * (button_w + 10),
                table_y + row * (button_h + 5),
                button_size,
                button_data["color"],
                button_data["text"],
                (getattr(self, button_data["action"]) if "action" in button_data
                 else lambda state=button_data["state"]: self.go_to(state)),
                image=ui_elements.UI_ICONS.get(button_data.get("image")),
                font_size=button_data.get("text_size"),
                sound_kind=MENU_BUTTON_SOUNDS.get(button_data["state"], "click"),
            )
            setattr(self, button_data["attribute"], button)
            self.elements.append(button)
        if self.is_standalone:
            self._build_standalone_buttons()

        self._center_button_targets = [(button, button.rect.topleft) for button in self.elements]
        bounds = self.new_game_btn.rect.unionall([button.rect for button in self.elements])
        self._button_panel_target = bounds.inflate(2 * MENU_BUTTON_PANEL_PADDING, 2 * MENU_BUTTON_PANEL_PADDING)
        self.button_panel_rect = self._button_panel_target.copy()

        self.bottom_texts = []
        font = fonts.get("heading2")
        
        current_y = MENU_BOTTOM_TEXT_START_Y
        # The Discord and GitHub links belong to Greater Diplomacy 5, not to a standalone game.
        for item in [] if self.is_standalone else MENU_BOTTOM_TEXTS:
            link_text = item.get("link_text", "")
            main_text = item.get("main_text", "")
            url = item.get("url")
            
            # Fetch width of the main text to correctly offset the link text to its right
            main_w = font.size(main_text)[0] if main_text else 0
            
            # Setup dedicated rectangles for click masking and isolated drawing
            main_rect = pygame.Rect(MENU_BOTTOM_TEXT_START_X, current_y, main_w, font.get_height())
            link_rect = pygame.Rect(MENU_BOTTOM_TEXT_START_X + main_w, current_y, font.size(link_text)[0] if link_text else 0, font.get_height())
            
            self.bottom_texts.append({
                "link_text": link_text,
                "main_text": main_text,
                "url": url,
                "link_rect": link_rect,
                "main_rect": main_rect,
                "_intro_target_main_y": main_rect.y,
                "_intro_target_link_y": link_rect.y,
            })
            current_y += MENU_BOTTOM_TEXT_STEP_Y

        self.version_status = ""
        self.version_color = c.UI_TEXT_MUTED # Grey

        # Add refresh button in bottom right, above the text status
        self.refresh_btn = Button(
            c.SCREEN_WIDTH - 120,
            c.SCREEN_HEIGHT - 90,
            "small",
            "grey",
            "Refresh",
            self.trigger_version_check,
            font_preset="small"
        )
        self.elements.append(self.refresh_btn)

        # Small button beneath Hildehrand that opens the portrait editor: the
        # picker for any portrait under assets/characters/ plus the gradient.
        # Positioned off a fixed spot, not the image itself, so it never moves
        # when a taller or shorter portrait gets picked.
        self.edit_portrait_btn = Button(
            50,
            500,
            "edit_portrait",
            "purple",
            "Edit Portrait",
            lambda: self.go_to("EDIT_PORTRAIT"),
            font_preset="small",
        )
        # A standalone game has no portrait to edit.
        if not self.is_standalone:
            self.elements.append(self.edit_portrait_btn)

        # Exit lives in the top-right corner on desktop builds and uses the
        # shared modal dialog so the game is never closed accidentally by a
        # single click. Browsers cannot close their own tab, so omit this
        # control from the web build entirely.
        self.exit_btn = None
        if not IS_WEB:
            self.exit_btn = Button(
                c.SCREEN_WIDTH - 120,
                20,
                "small",
                "red",
                "Exit",
                self.confirm_exit,
                font_preset="button", sound_kind="back",
            )
            self.elements.append(self.exit_btn)

        self.custom_battle_btn = Button(
            *MENU_CUSTOM_BATTLE_POSITION, (160, 40), "green", "Custom Battle",
            lambda: self.go_to("CUSTOM_BATTLE"), font_size=20)
        self.elements.append(self.custom_battle_btn)

        # These controls skip the rise-from-bottom cascade below and instead
        # slide in horizontally: the refresh and exit buttons from the right,
        # alongside the sign and in the top corner respectively, and the
        # portrait edit button from the left, alongside Hildehrand.
        right_intro_buttons = [self.refresh_btn, self.custom_battle_btn]
        if self.is_standalone:
            # A standalone game has no custom battles, and the GD5 version check would call it outdated
            # whenever GD5 releases. The Refresh button only repeats that check.
            for button in right_intro_buttons:
                self.elements.remove(button)
        if self.exit_btn:
            right_intro_buttons.append(self.exit_btn)
        for button in right_intro_buttons:
            button._intro_from_right = True
        if self.exit_btn:
            self.exit_btn._intro_start_margin = self.EXIT_INTRO_START_MARGIN
        self.edit_portrait_btn._intro_from_left = True

        # Cascade the rise-in by vertical position: rows near the top of the
        # screen start first, rows near the bottom start last.
        all_target_ys = [btn.rect.y for btn in self.elements] + \
                         [item["_intro_target_main_y"] for item in self.bottom_texts]
        delay_for_y = self._stagger_by_y(all_target_ys, self.BUTTON_INTRO_CASCADE_MS)

        for btn in self.elements:
            btn._intro_target_y = btn.rect.y
            btn._intro_target_x = btn.rect.x
            btn._intro_delay = delay_for_y(btn.rect.y)

        for item in self.bottom_texts:
            item["_intro_delay"] = delay_for_y(item["_intro_target_main_y"])

        # The version text isn't a Button, so it rides the same right-edge
        # slide-in as the refresh button just above it, sharing its delay.
        self._version_text_intro_delay = 0.0 if self.is_standalone else self.refresh_btn._intro_delay
        self._version_draw_pos = (0, 0)
        self._position_center_buttons(0.0)

        if self.is_standalone:
            # A standalone game's menu shows no version text.
            self.version_status = ""
        else:
            self.trigger_version_check()

    def _load_scenery(self):
        """Load the sign, both grounds, and the Hildehrand portrait for the GD5 menu."""
        try:
            raw_image = mod_assets.load_image(f"{c.ASSETS_DIR}/The Sign.png").convert_alpha()
            
            # --- EDIT THIS NUMBER TO CHANGE THE SIZE ---
            # 1.0 is normal size. 0.5 is half size. 2.0 is double size.
            scale_factor = 2
            
            new_size = (int(raw_image.get_width() * scale_factor), int(raw_image.get_height() * scale_factor))
            self.sign_image = pygame.transform.scale(raw_image, new_size)
            # Keep the sign attached to one fixed bottom-right point, just as
            # the portrait is attached to its bottom-left point. The values
            # preserve the sign's previous resting location while making its
            # placement independent of the asset's height.
            sign_anchor_x = c.SCREEN_WIDTH - 50
            sign_anchor_y = 480
            self._sign_anchor_bottomright = (sign_anchor_x, sign_anchor_y)
            self.sign_rect = self.sign_image.get_rect(bottomright=self._sign_anchor_bottomright)
        except (pygame.error, OSError) as e:
            print(f"[ERROR] Could not load the sign image: {e}")
            self.sign_image = None
            self.sign_rect = None

        # The right ground sits directly beneath the sign's post, scaled the
        # same as the sign so the pixel art matches, and rides along with the
        # sign's slide-in as a single unit rather than animating on its own.
        try:
            raw_ground = mod_assets.load_image(f"{c.ASSETS_DIR}/Right Ground.png").convert_alpha()
            ground_size = (int(raw_ground.get_width() * scale_factor), int(raw_ground.get_height() * scale_factor))
            self.right_ground_image = pygame.transform.scale(raw_ground, ground_size)
            self.right_ground_rect = self.right_ground_image.get_rect()
            self.right_ground_rect.left = 900
            self.right_ground_rect.top = 460
        except (pygame.error, OSError) as e:
            print(f"[ERROR] Could not load the right ground image: {e}")
            self.right_ground_image = None
            self.right_ground_rect = None

        # The left ground is the same prop mirrored onto the left side of the
        # screen, sliding in from the left independently of the sign. Mirrored
        # off the right ground's own left-edge distance so the two sit
        # symmetrically either side of the screen's centre.
        try:
            raw_left_ground = mod_assets.load_image(f"{c.ASSETS_DIR}/Left Ground.png").convert_alpha()
            left_ground_size = (int(raw_left_ground.get_width() * scale_factor),
                                int(raw_left_ground.get_height() * scale_factor))
            self.left_ground_image = pygame.transform.scale(raw_left_ground, left_ground_size)
            self.left_ground_rect = self.left_ground_image.get_rect()
            self.left_ground_rect.right = c.SCREEN_WIDTH - 900
            self.left_ground_rect.top = 460
        except (pygame.error, OSError) as e:
            print(f"[ERROR] Could not load the left ground image: {e}")
            self.left_ground_image = None
            self.left_ground_rect = None

        if MENU_SIGN_GRADIENT_ENABLED and self.sign_image is not None:
            self.sign_image = ui_elements.apply_button_gradient(
                self.sign_image, MENU_SIGN_GRADIENT_STRENGTH, stepped=False)
        for name in ("right_ground_image", "left_ground_image"):
            image = getattr(self, name)
            if image is not None and (MENU_SCENERY_GRADIENT_ENABLED or MENU_SCENERY_BRIGHTNESS):
                strength = MENU_SCENERY_GRADIENT_STRENGTH if MENU_SCENERY_GRADIENT_ENABLED else 0
                setattr(self, name, ui_elements.apply_button_gradient(
                    image, strength, stepped=False, start=MENU_SCENERY_GRADIENT_START,
                    end=MENU_SCENERY_GRADIENT_END, brightness=MENU_SCENERY_BRIGHTNESS))

        self.hildehrand_choice = queries.get_hildehrand_choice()
        (self.hildehrand_gradient, self.hildehrand_gradient_strength,
         self.hildehrand_gradient_stepped,
         self.hildehrand_gradient_bands) = queries.get_hildehrand_gradient()
        self.hildehrand_gradient_dithering = queries.get_hildehrand_dithering()
        try:
            self._hildehrand_plain_image = _load_scaled_image(
                f"{CHARACTERS_DIR}/{self.hildehrand_choice}", self.HILDEHRAND_SCALE)
        except (pygame.error, OSError) as e:
            print(f"[ERROR] Could not load the Hildehrand image: {e}")
            self._hildehrand_plain_image = None
        self._refresh_hildehrand_image()

    def _build_standalone_buttons(self):
        """Replace the menu buttons with one centered column: New Game, then STANDALONE_MENU_STATES."""
        rows = {row["state"]: row for row in MENU_MAIN_BUTTON_TABLE + MENU_BUTTON_TABLE}
        column = [("new_game_btn", "New Game", None)] + [
            (rows[state]["attribute"], rows[state]["text"], state) for state in STANDALONE_MENU_STATES]
        width, height = STANDALONE_MENU_BUTTON_SIZE
        top = (c.SCREEN_HEIGHT - len(column) * height - (len(column) - 1) * STANDALONE_MENU_BUTTON_GAP) // 2
        self.elements = []
        for index, (attribute, text, state) in enumerate(column):
            callback = self.start_standalone_game if state is None else (
                lambda state=state: self.go_to(state))
            button = Button((c.SCREEN_WIDTH - width) // 2, top + index * (height + STANDALONE_MENU_BUTTON_GAP),
                            STANDALONE_MENU_BUTTON_SIZE, STANDALONE_MENU_BUTTON_COLOR, text, callback,
                            font_size=STANDALONE_MENU_TEXT_SIZE, sound_kind=MENU_BUTTON_SOUNDS.get(state, "click"))
            setattr(self, attribute, button)
            self.elements.append(button)

    def start_standalone_game(self):
        """Open the country selector if more than one recommendation is playable."""
        path = standalone_game.scenario_path()
        try:
            nation_data, entries = standalone_game.country_selection(path)
        except (OSError, ValueError) as error:
            dialogs.show_error("New Game", str(error))
            return
        if len(entries) > 1:
            self.country_selection = path, nation_data, entries
            self.go_to("COUNTRY_SELECT")
        else:
            self.go_to("MAP")

    def prepare_map(self, app):
        # Only a standalone game's New Game button opens MAP from the main menu.
        map_launch.open_saved_map(app, standalone_game.scenario_path())
        return True

    def prepare_map_steps(self, app):
        return map_launch.open_saved_map_steps(app, standalone_game.scenario_path())

    def _position_center_buttons(self, progress):
        """Move the panel and all center buttons with the same vertical offset."""
        start_offset = c.SCREEN_HEIGHT + self.BUTTON_INTRO_START_MARGIN - self._button_panel_target.top
        offset = round(_lerp(start_offset, 0, progress))
        self.button_panel_rect.y = self._button_panel_target.y + offset
        for button, (x, y) in self._center_button_targets:
            button.rect.topleft = (x, y + offset)

    def open_mods(self):
        """Warn before the Mods screen opens, until the player has a mod installed."""
        if mod_loader.mod_folders():
            self.go_to("MODS")
            return
        dialogs.ask_yes_no(
            "READ ME!!! PLEASE!!!",
            "Mods can do literally anything. This includes things like stealing your passwords or obtaining other information they really shouldn't get. RESTRICTING / SANDBOXING THE MOD IS NOT PERFECT AND CAN BE BYPASSED. "
            "Before importing a mod, ask yourself where did this mod come from, and if you know the person who gave it to you or if you just met them like 5 minutes ago. If anything seems suspicious, DON'T IMPORT THE MOD. "
            "Also consider briefly looking at the code of the mod to ensure that it seems legit and doesn't do anything nefarious. ",
            lambda confirmed: self.go_to("MODS") if confirmed else None,
            yes_label="Ok I get it",
            no_label="Cancel",
        )

    def confirm_exit(self):

        dialogs.ask_yes_no(
            "Exit Game",
            "Are you sure you want to exit the game?",
            self._exit_game,
            yes_label="Exit",
            no_label="Cancel",
        )

    def handle_back_key(self):
        # The main menu has nothing to go back to, so this stays silent.
        self.exit_screen()

    @staticmethod
    def _exit_game(confirmed):
        if confirmed:
            # Without a popup, the Exit button already played this sound.
            if not c.DISABLE_POPUP_CONFIRMATIONS:
                sound_effects.play_ui_sound("back")
            # Let the main loop handle cleanup and platform-specific shutdown.
            pygame.event.post(pygame.event.Event(pygame.QUIT))

    def set_hildehrand_choice(self, rel_path):
        try:
            image = _load_scaled_image(f"{CHARACTERS_DIR}/{rel_path}", self.HILDEHRAND_SCALE)
        except (pygame.error, OSError) as e:
            print(f"[ERROR] Could not load the Hildehrand image: {e}")
            return
        self.hildehrand_choice = rel_path
        self._hildehrand_plain_image = image
        self._refresh_hildehrand_image()
        self.save_hildehrand_settings()

    def toggle_hildehrand_gradient(self):
        self.hildehrand_gradient = not self.hildehrand_gradient
        self._refresh_hildehrand_image()
        self.save_hildehrand_settings()

    def toggle_hildehrand_gradient_stepped(self):
        self.hildehrand_gradient_stepped = not self.hildehrand_gradient_stepped
        self._refresh_hildehrand_image()
        self.save_hildehrand_settings()

    def toggle_hildehrand_gradient_dithering(self):
        if not (self.hildehrand_gradient and self.hildehrand_gradient_stepped):
            return
        self.hildehrand_gradient_dithering = not self.hildehrand_gradient_dithering
        self._refresh_hildehrand_image()
        self.save_hildehrand_settings()

    def set_hildehrand_gradient_bands(self, bands):
        """Live slider update. The caller saves once the drag ends."""
        self.hildehrand_gradient_bands = bands
        self._refresh_hildehrand_image()

    def set_hildehrand_gradient_strength(self, strength):
        """Live slider update. The caller saves once the drag ends."""
        self.hildehrand_gradient_strength = strength
        self._refresh_hildehrand_image()

    def save_hildehrand_settings(self):
        queries.save_hildehrand_portrait(self.hildehrand_choice, self.hildehrand_gradient,
                                         self.hildehrand_gradient_strength,
                                         self.hildehrand_gradient_stepped,
                                         self.hildehrand_gradient_bands,
                                         gradient_dithering=self.hildehrand_gradient_dithering)

    def _refresh_hildehrand_image(self):
        """Builds the drawn portrait from the plain one, shaded when the gradient is on.
        The anchor is the bottom-left corner, so the image size never moves the feet."""
        plain = self._hildehrand_plain_image
        if plain and self.hildehrand_gradient:
            self.hildehrand_image = ui_elements.apply_button_gradient(
                plain, self.hildehrand_gradient_strength, self.hildehrand_gradient_stepped,
                self.hildehrand_gradient_bands, dithering=self.hildehrand_gradient_dithering)
        else:
            self.hildehrand_image = plain

    def trigger_version_check(self):
        if self.version_status != "Checking version...":
            self.version_status = "Checking version..."
            self.version_color = c.UI_TEXT_MUTED
            if IS_WEB:
                run_background(self.check_version_web)
            else:
                threading.Thread(target=self.check_version, daemon=True).start()

    def _set_version_status(self, fetched_version):
        fetched_version = fetched_version.strip()
        current_number = version_number(c.GAME_VERSION)
        fetched_number = version_number(fetched_version)
        if not current_number or not fetched_number:
            raise ValueError("Invalid game version")
        if current_number == fetched_number:
            self.version_status = f"Version: {c.GAME_VERSION} (Up to date)"
            self.version_color = c.COLOR_SUCCESS_GREEN
        elif current_number > fetched_number:
            self.version_status = f"Dev version: {c.GAME_VERSION} (Current: {fetched_version})"
            self.version_color = (100, 160, 255)
        else:
            self.version_status = f"Outdated! Latest: {fetched_version} (Current: {c.GAME_VERSION})"
            self.version_color = (255, 100, 100)

    async def check_version_web(self):
        try:
            # Let the browser own TLS and User-Agent. Only Accept is needed,
            # which also avoids a CORS preflight for custom request headers.
            status, text = await browser_fetch_text(
                MENU_VERSION_API_URL, headers={"Accept": MENU_VERSION_ACCEPT})
            if status in (403, 429):
                status, text = await browser_fetch_text(
                    f"{c.VERSION_CHECK_URL}?t={int(time.time())}")
            if status != 200:
                raise OSError(f"Version check returned HTTP {status}")
            self._set_version_status(text)
        except OSError:
            self.version_status = f"Version: {c.GAME_VERSION} (Offline)"
            self.version_color = (255, 200, 100)
        except ValueError:
            self.version_status = f"Version: {c.GAME_VERSION} (Error checking)"
            self.version_color = (255, 100, 100)

    def check_version(self):
        try:
            # We use the GitHub API directly instead of the raw content URL because 
            # raw.githubusercontent.com aggressively caches files for 5 minutes via Fastly CDN,
            # and ignores query parameters. The API serves the exact real-time content.
            req = urllib.request.Request(
                MENU_VERSION_API_URL,
                headers={
                    'User-Agent': 'Greater-Diplomacy-5-Game',
                    'Accept': MENU_VERSION_ACCEPT,
                    'Cache-Control': 'no-cache'
                }
            )
            
            ctx = verified_https_context()

            try:
                response = urllib.request.urlopen(req, timeout=3, context=ctx)
            except urllib.error.HTTPError as e:
                # If we hit the GitHub API rate limit (60 requests/hr for unauthenticated),
                # fallback to the raw CDN URL which might be delayed but won't crash
                if e.code == 403 or e.code == 429:
                    bust_url = f"{c.VERSION_CHECK_URL}?t={int(time.time())}"
                    req = urllib.request.Request(bust_url, headers={'User-Agent': 'Greater-Diplomacy-5-Game'})
                    response = urllib.request.urlopen(req, timeout=3, context=ctx)
                else:
                    raise e

            self._set_version_status(response.read().decode('utf-8'))

            # FORCE TEXT:
            # self.version_status = "Version: v30 (Up to date)"
            # self.version_color = c.COLOR_SUCCESS_GREEN
        except urllib.error.URLError:
            self.version_status = f"Version: {c.GAME_VERSION} (Offline)"
            self.version_color = (255, 200, 100) # Orange
        except (OSError, ValueError):
            self.version_status = f"Version: {c.GAME_VERSION} (Error checking)"
            self.version_color = (255, 100, 100) # Red

    def additional_events(self, event):
        # We hook into mouse clicks here to make the hyperlinks functional
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for item in self.bottom_texts:
                if item["url"] and item["link_text"] and item["link_rect"].collidepoint(event.pos):
                    webbrowser.open(item["url"])

                    # Play the UI click sound for auditory feedback
                    pickers.play_click_sound()

    def update(self):
        # Drives the whole intro: title drops from above, the sign slides in
        # from the right. Center buttons rise together with their panel;
        # other controls and bottom text retain their individual timings.
        # A standalone game's menu has no intro animation. Every part starts at rest.
        elapsed = math.inf if self.is_standalone else pygame.time.get_ticks() - self.intro_start_ticks

        if self.title_rect:
            t = _ease_out_expo(elapsed / self.TITLE_INTRO_MS)
            start_y = -self.title_rect.height
            self._title_draw_pos = (self.title_rect.x, int(_lerp(start_y, self.title_rect.y, t)))

        if self.sign_rect:
            t = _ease_out_expo(elapsed / self.SIGN_INTRO_MS)
            start_x = c.SCREEN_WIDTH + self.sign_rect.width + self.SIGN_INTRO_START_MARGIN
            self._sign_draw_pos = (int(_lerp(start_x, self.sign_rect.x, t)), self.sign_rect.y)

            if self.right_ground_rect:
                ground_start_x = c.SCREEN_WIDTH + self.GROUND_INTRO_START_MARGIN
                self._right_ground_draw_pos = (int(_lerp(ground_start_x, self.right_ground_rect.x, t)), self.right_ground_rect.y)

        if self.left_ground_rect:
            t = _ease_out_expo(elapsed / self.SIGN_INTRO_MS)
            ground_start_x = -self.left_ground_rect.width - self.GROUND_INTRO_START_MARGIN
            self._left_ground_draw_pos = (int(_lerp(ground_start_x, self.left_ground_rect.x, t)), self.left_ground_rect.y)

        if self.hildehrand_image:
            rest_rect = self.hildehrand_image.get_rect(bottomleft=self._hildehrand_anchor_bottomleft)
            local_elapsed = elapsed - self.HILDEHRAND_INTRO_DELAY_MS
            t = _ease_out_expo(local_elapsed / self.SIGN_INTRO_MS) if local_elapsed > 0 else 0.0
            start_x = -rest_rect.width - self.INTRO_SLIDE_START_MARGIN
            self._hildehrand_draw_pos = (int(_lerp(start_x, rest_rect.x, t)), rest_rect.y)

        rise_start_y = c.SCREEN_HEIGHT + self.BUTTON_INTRO_START_MARGIN
        slide_start_x_right = c.SCREEN_WIDTH + self.INTRO_SLIDE_START_MARGIN

        group_elapsed = elapsed - MENU_BUTTON_GROUP_INTRO_DELAY_MS
        group_progress = (1.0 if MENU_BUTTON_GROUP_INTRO_DURATION_MS <= 0
                          else _ease_out_expo(group_elapsed / MENU_BUTTON_GROUP_INTRO_DURATION_MS))
        self._position_center_buttons(group_progress if group_elapsed >= 0 else 0.0)

        for btn in self.elements:
            if any(btn is button for button, _ in self._center_button_targets):
                continue
            local_elapsed = elapsed - btn._intro_delay
            t = _ease_out_expo(local_elapsed / self.BUTTON_INTRO_DURATION_MS) if local_elapsed > 0 else 0.0
            if getattr(btn, "_intro_from_right", False):
                start_margin = getattr(btn, "_intro_start_margin", self.INTRO_SLIDE_START_MARGIN)
                btn.rect.x = int(_lerp(c.SCREEN_WIDTH + start_margin, btn._intro_target_x, t))
            elif getattr(btn, "_intro_from_left", False):
                slide_start_x_left = -btn.rect.width - self.INTRO_SLIDE_START_MARGIN
                btn.rect.x = int(_lerp(slide_start_x_left, btn._intro_target_x, t))
            else:
                btn.rect.y = int(_lerp(rise_start_y, btn._intro_target_y, t))

        version_font = fonts.get("heading2")
        v_width = version_font.size(self.version_status)[0]
        target_v_x = c.SCREEN_WIDTH - v_width - 20
        v_y = c.SCREEN_HEIGHT - version_font.get_height() - 10
        local_elapsed = elapsed - self._version_text_intro_delay
        t = _ease_out_expo(local_elapsed / self.BUTTON_INTRO_DURATION_MS) if local_elapsed > 0 else 0.0
        self._version_draw_pos = (int(_lerp(slide_start_x_right, target_v_x, t)), v_y)

        for item in self.bottom_texts:
            local_elapsed = elapsed - item["_intro_delay"]
            t = _ease_out_expo(local_elapsed / self.BUTTON_INTRO_DURATION_MS) if local_elapsed > 0 else 0.0
            item["main_rect"].y = int(_lerp(rise_start_y, item["_intro_target_main_y"], t))
            item["link_rect"].y = int(_lerp(rise_start_y, item["_intro_target_link_y"], t))

    def draw_background(self, surface):
        if self.is_standalone:
            self.standalone_background.draw(surface)
            return
        colors = _menu_gradient_colors()
        surface.blit(_menu_background(surface.get_size(), *colors), (0, 0))
        if MENU_CHECKERBOARD_OPACITY > 0 or MENU_WATER_CHECKERBOARD_OPACITY > 0:
            tile = ui_bars.get_checkerboard_tile(MENU_CHECKERBOARD_COLOR)
            horizon = round(surface.get_height() * MENU_WATERLINE_RATIO)
            old_clip = surface.get_clip()
            try:
                for reflected, opacity, rect in (
                        (False, MENU_CHECKERBOARD_OPACITY,
                         pygame.Rect(0, 0, surface.get_width(), horizon)),
                        (True, MENU_WATER_CHECKERBOARD_OPACITY,
                         pygame.Rect(0, horizon, surface.get_width(), surface.get_height() - horizon))):
                    if opacity <= 0:
                        continue
                    overlay = _menu_checkerboard_overlay(
                        tile, opacity, reflected,
                        MENU_WATER_CHECKERBOARD_HEIGHT_SCALE if reflected else 1.0)
                    surface.set_clip(old_clip.clip(rect))
                    self.draw_checkerboard_background(
                        surface, MENU_CHECKERBOARD_COLOR, tile=overlay,
                        reflection_y=horizon if reflected else None,
                        reflection_scale=overlay.get_height() / tile.get_height() if reflected else 1.0,
                        reflection_shear=math.tan(math.radians(MENU_WATER_CHECKERBOARD_ANGLE)) if reflected else 0.0)
            finally:
                surface.set_clip(old_clip)

    def additional_draw(self, surface):
        ui_elements.draw_pixel_panel(
            surface, self.button_panel_rect, MENU_BUTTON_PANEL_COLOR, MENU_BUTTON_PANEL_BORDER_COLOR,
            gradient_strength=MENU_BUTTON_PANEL_GRADIENT_STRENGTH,
            border_width=MENU_BUTTON_PANEL_BORDER_WIDTH)
        if self.title_image:
            surface.blit(self.title_image, self._title_draw_pos)

        if self.right_ground_image:
            surface.blit(self.right_ground_image, self._right_ground_draw_pos)

        if self.left_ground_image:
            surface.blit(self.left_ground_image, self._left_ground_draw_pos)

        if self.sign_image:
            surface.blit(self.sign_image, self._sign_draw_pos)

        if self.hildehrand_image:
            surface.blit(self.hildehrand_image, self._hildehrand_draw_pos)

        mouse_pos = pygame.mouse.get_pos()
        
        for item in self.bottom_texts:
            is_hovered = item["url"] and item["link_text"] and item["link_rect"].collidepoint(mouse_pos)
            link_color = MENU_BOTTOM_TEXT_HOVER_COLOR if is_hovered else c.MENU_BOTTOM_TEXT_LINK_COLOR
            
            # --- Draw the Main Chunk (Now on the Left) ---
            if item["main_text"]:
                fonts.draw_text_with_shadow(surface, item["main_text"], item["main_rect"].x, item["main_rect"].y, "heading2", MENU_BOTTOM_TEXT_COLOR)

            # --- Draw the Link Chunk (Now on the Right) ---
            if item["link_text"]:
                fonts.draw_text_with_shadow(surface, item["link_text"], item["link_rect"].x, item["link_rect"].y, "heading2", link_color)
                
                # Dynamic Underline for hovered active links
                if is_hovered:
                    pygame.draw.line(surface, link_color, (item["link_rect"].left, item["link_rect"].bottom - 2), (item["link_rect"].right, item["link_rect"].bottom - 2), 2)

        # --- Draw Version Text (Bottom Right) ---
        v_x, v_y = self._version_draw_pos
        if self.version_status:
            fonts.draw_text_with_shadow(surface, self.version_status, v_x, v_y, "heading2", self.version_color)
