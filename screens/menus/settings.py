import pygame
from ui.widgets import ui_elements
from ui import sound_effects
from ui.widgets.ui_elements import Button, Slider, TextField, make_info_button, make_toggle_button
from ui.navigation.screen import Screen
import data.constants as c
from data import queries
from data.io import settings_schema, standalone_game
from data.number_utils import count_label
from ui.dialogs import pickers
from ui.rendering.font_manager import fonts
from ui.rendering.standalone_background import StandaloneBackground
from ui.bars import ui_bars
from ui import dialogs
from map_logic.ai import ai_handler
from screens.menus.keybinds import default_keybinds

MAX_API_KEY_LENGTH = 200
MAX_MODEL_NAME_LENGTH = 150


# All categories share one fixed frame; changing a category only rebuilds its controls.
SETTINGS_CATEGORIES = (("GENERAL", "General"), ("AI", "AI Responses"), ("FILES", "Default Paths"))
SETTINGS_MARGIN = 32
SETTINGS_PANEL_TOP = 100
SETTINGS_PANEL_HEIGHT = 604
SETTINGS_NAV_WIDTH = 240
SETTINGS_PANEL_GAP = 18
SETTINGS_CONTENT_X = SETTINGS_MARGIN + SETTINGS_NAV_WIDTH + SETTINGS_PANEL_GAP
SETTINGS_CONTENT_WIDTH = c.SCREEN_WIDTH - SETTINGS_CONTENT_X - SETTINGS_MARGIN
SETTINGS_NAV_RECT = (SETTINGS_MARGIN, SETTINGS_PANEL_TOP, SETTINGS_NAV_WIDTH, SETTINGS_PANEL_HEIGHT)
SETTINGS_CONTENT_RECT = (SETTINGS_CONTENT_X, SETTINGS_PANEL_TOP, SETTINGS_CONTENT_WIDTH, SETTINGS_PANEL_HEIGHT)
SETTINGS_PADDING = 28
SETTINGS_X = SETTINGS_CONTENT_X + SETTINGS_PADDING
SETTINGS_SECOND_X = SETTINGS_X + 458
SETTINGS_FIRST_Y = SETTINGS_PANEL_TOP + 80
SETTINGS_NAV_SIZE = (SETTINGS_NAV_WIDTH - 24, 44)
SETTINGS_NAV_GAP = 58
SETTINGS_OPTION_SIZE = (c.SIZES["setting_option"][0], 32)
SETTINGS_LINK_SIZE = (330, 43)
SETTINGS_LINK_GAP = 6
SETTINGS_SLIDER_WIDTH = 300
SETTINGS_BACK_POS = (SETTINGS_MARGIN, 28)
SETTINGS_RESET_Y = SETTINGS_PANEL_TOP + SETTINGS_PANEL_HEIGHT - 56
SETTINGS_RESET_SIZE = (320, 36)
SETTINGS_INFO_GAP_X = 10
SETTINGS_INFO_X = SETTINGS_X + SETTINGS_OPTION_SIZE[0] + SETTINGS_INFO_GAP_X
SETTINGS_AI_TOGGLE_Y = SETTINGS_PANEL_TOP + 66
SETTINGS_AI_PROVIDER_Y = SETTINGS_AI_TOGGLE_Y + 82
SETTINGS_AI_PROVIDER_STEP_X = 116
SETTINGS_BOX_X = SETTINGS_X
SETTINGS_BOX_W = 400
SETTINGS_BOX_H = 35
SETTINGS_KEY_BOX_Y = SETTINGS_AI_PROVIDER_Y + 74
SETTINGS_MOD_BOX_Y = SETTINGS_KEY_BOX_Y + 75
SETTINGS_AI_IMMERSION_Y = SETTINGS_MOD_BOX_Y + 112
SETTINGS_AI_LABEL_OFFSET_Y = 30
SETTINGS_AI_THREAD_Y = SETTINGS_AI_IMMERSION_Y + 8
SETTINGS_AI_INJECTION_Y = SETTINGS_AI_IMMERSION_Y + 48
SETTINGS_CLEAR_BTN_GAP_X = 10
SETTINGS_PANEL_COLOR = (34, 40, 52)
SETTINGS_PANEL_BORDER = (90, 110, 140)
SETTINGS_BACKGROUND_COLOR = (32, 34, 40)
# General: two columns of option buttons on the left, everything else on the right.
GENERAL_LIST_BUTTON_SIZE = (220, 30)
GENERAL_LIST_ROW_HEIGHT = 44
GENERAL_LIST_INFO_GAP = 8
GENERAL_LIST_HEADING_OFFSET_Y = 12
GENERAL_LIST_WIDTH = GENERAL_LIST_BUTTON_SIZE[0] + GENERAL_LIST_INFO_GAP + c.SIZES["scenario_setting_info"][0]
GENERAL_LIST_COLUMN_GAP = 14
GENERAL_RIGHT_X = SETTINGS_X + 572
GENERAL_FIRST_SLIDER_Y = SETTINGS_FIRST_Y + 25
GENERAL_SLIDER_GAP = 52
GENERAL_COLOR_Y = GENERAL_FIRST_SLIDER_Y + 5 * GENERAL_SLIDER_GAP - 13
GENERAL_COLOR_ROW_GAP = 38
GENERAL_COLOR_LABEL_WIDTH = 170
GENERAL_COLOR_SWATCH_X = GENERAL_RIGHT_X + GENERAL_COLOR_LABEL_WIDTH
GENERAL_COLOR_SWATCH_HEIGHT = 30
GENERAL_COLOR_BUTTON_SIZE = (56, 30)
GENERAL_COLOR_GAP = 8
GENERAL_LINK_Y = GENERAL_COLOR_Y + 2 * GENERAL_COLOR_ROW_GAP + 12
COMPACT_MARKER_ZOOM_LABEL = "Compact Marker Zoom"

SETTINGS_AI_INFO_TITLE = "LLM AI"
SETTINGS_AI_INFO_TEXT = (
    "LLM AI lets a large language model (the LLM) from the provider you choose handle "
    "diplomacy for AI countries. The LLM only handles diplomacy.\n"
    "\n"
    "The rule-based AI still runs every AI country. The rule-based AI moves armies, "
    "builds, researches, and decides which diplomatic actions are legal. The LLM chooses "
    "from those legal actions and writes the messages, so the LLM cannot break the game's "
    "rules.\n"
    "\n"
    "With LLM AI off, the rule-based AI makes every choice, and AI countries answer with "
    "prewritten lines.\n"
    "\n"
    "When the LLM reads a letter for a country, the letter can change that country's "
    "opinion of the letter's writer. The writer can be a player or another AI country.\n"
    "\n"
    "Maximum AI Threads sets how many LLM requests run at once. More threads speed up "
    "hosted providers, but more threads can slow a local Ollama model."
)

SETTINGS_AI_IMMERSION_LABEL = "Immersion"
SETTINGS_AI_IMMERSION_INFO_TEXT = (
    "LITE AI: The LLM only answers messages and notes that you write yourself.\n"
    "\n"
    "FULL AI: The LLM answers all of your proposals and messages. The rule-based AI still "
    "chooses which proposals AI countries make, and AI countries use prewritten lines with "
    "each other.\n"
    "\n"
    "MAJOR AI: Everything in FULL AI. The LLM also handles the diplomacy of the major "
    "countries: leading powers, faction leaders, and countries that border you or fight "
    "you. For these countries, the LLM chooses which proposals to make, writes letters to "
    "other countries and to you, and keeps private notes of their plans.\n"
    "\n"
    "ABSOLUTE AI: The LLM handles the diplomacy of every AI country. This is the most "
    "lifelike level and the slowest, because the LLM receives the most requests each "
    "turn."
)

# Help follows each setting when its category is rebuilt. setting_info fills {default} from the setting's current default.
SETTINGS_INFO = {
    "fullscreen": ("Toggle Fullscreen",
     "Switches the game window between fullscreen and windowed mode."),
    "checkerboard_water": ("Checkerboard Water",
     "Shows an opaque blue checkerboard on the ocean, aligned with the sky pattern at the horizon. "
     "The water pattern follows "
     "camera movement, zoom, and tilt. {default} by default."),
    "show_province_gaps": ("Show Province Gaps",
     "Shows the thin space between provinces on the map and in timelapses. "
     "Without it, provinces with the same owner look like one area until you point at one. {default} by default."),
    "show_fps": ("Show FPS",
     "Displays a live frames-per-second counter on screen."),
    "show_turn_counter": ("Show Turn Counter",
     "Shows the current turn number next to the date on the map."),
    "disable_popup_confirmations": ("Disable Popup Confirmations",
     "Actions happen at once, without a popup that asks you to confirm them. "
     "Popups that offer more than one action still open, such as Save or Don't save. {default} by default."),
    "show_unclaimed": ("Show Unassigned",
     "Shows the Unassigned army card for divisions under your command that are outside army groups. "
     "{default} by default. The card stays hidden when all units are assigned."),
    "show_strategic_intro_popup": ("Show Strategic Tutorial",
     "Shows the Help window when a fresh strategic game begins. Its categories cover the "
     "basics, from map controls to production, research, and diplomacy. "
     "The Help button on the map reopens it."),
    "show_tactical_intro_popup": ("Show Tactical Tutorial",
     "Shows the Help window when a fresh tactical game begins. "
     "The Help button on the map reopens it."),
    "control_mode": ("Controls",
     "Auto chooses Mobile controls on Android and iOS and Desktop controls on other systems at startup. "
     "Mobile supports tap to select, hold and release for a right-click action, drag to pan, and pinch to zoom. "
     "Desktop uses the existing mouse and keyboard controls. Changing controls cancels unfinished touch gestures."),
    "map_navigation_mode": ("Map Navigation",
     "Classic: clicking a tile always opens the plain province menu, and the "
     "Resources/Blank/Units/Economy ui view buttons only switch "
     "the map's view mode. Orders and Production are reached only through "
     "their own buttons; Battle is opened from Orders. \n"
     "Preemptive: a click jumps "
     "straight into the screen the current view mode implies (Orders for "
     "Units, including a fighting tile). "
     "Click to switch between them."),
    "battle_display_mode": ("Battle Display",
     "Compact hides units that are currently fighting beneath an opaque combat "
     "bubble. Full keeps those units visible and makes the bubble translucent. "
     "Click to switch between them."),
    "prompt_injection_protection": ("Prompt Injection Protection",
     "Off: a message can trick the LLM with fake instructions, such as \"ignore all previous "
     "instructions\". \n"
     "On: the LLM is told not to follow instructions inside messages, letters, and events. "
     "This makes the tricks harder, but it cannot stop them all, especially with small models. \n"
     "In multiplayer, the host's setting applies. {default} by default."),
    "army_group_animations": ("Army Group Animations",
     "Controls the compression and expansion animation when units become or "
     "leave a strategic army-group marker. Disabling it switches immediately."),
    "center_on_clicked_unit": ("Center on Clicked Unit",
     "On: left-clicking a unit on the map or its row in Orders selects the unit and centers the map on it. "
     "The map zooms in if the unit is too close to the map edge to center. "
     "Shift-clicking units on the map does not move it. "
     "Right-click a row to deselect its unit. \n"
     "Off: left-clicking a unit selects it without moving the map, and "
     "left-clicking the row of the only selected unit deselects it. {default} by default."),
    "compact_unit_markers": ("Compact Unit Markers",
     "Replaces unit stacks with smaller army and area markers when the map is zoomed out. "
     "Compact Marker Zoom sets the zoom level where the markers appear. "
     "Tactical games do not use them. {default} by default."),
}


def setting_info(key):
    """The title and help text of a setting, with its default from starting_defaults.json."""
    title, text = SETTINGS_INFO[key]
    if "{default}" in text:
        text = text.format(default="On" if settings_schema.defaults()[key] else "Off")
    return title, text


def make_option_buttons(options, on_select, current, size="ai_opinion", color="blue", font_preset="small"):
    """Share selection styling and callback binding for provider and immersion choices."""
    return [ui_elements.make_choice_button(x, y, size, label, value == current, lambda v=value: on_select(v), idle_color=color, font_preset=font_preset) for x, y, value, label in options]


def ai_info_button(title, text, x, y, height):
    """The [?] button beside an AI control or label of the given height."""
    # Inline parts keep a long explanation left-aligned and scrollable.
    return make_info_button(x, y, lambda: dialogs.show_info(title, text, inline_parts=[(text, None)]),
                            y_offset=(height - c.SIZES["scenario_setting_info"][1]) // 2)


def autosave_interval_text(interval):
    return f"Autosave Every: {count_label(interval, 'Turn')}"


def general_list_columns(screen):
    """The General options as two columns. Each row is a heading string, or (setting, kind, callback)."""
    left = [
        "Interface",
        ("show_strategic_intro_popup", "toggle", lambda: screen.toggle_intro_popup(False)),
        ("show_tactical_intro_popup", "toggle", lambda: screen.toggle_intro_popup(True)),
        ("show_turn_counter", "toggle", screen.toggle_turn_counter),
        ("disable_popup_confirmations", "toggle", screen.toggle_popup_confirmations),
        "Controls",
        ("control_mode", "value", screen.cycle_control_mode),
        ("map_navigation_mode", "value", screen.toggle_map_navigation_mode),
        ("center_on_clicked_unit", "toggle", screen.toggle_center_on_clicked_unit),
    ]
    right = [
        "Units",
        ("show_unclaimed", "toggle", screen.toggle_show_unclaimed),
        ("army_group_animations", "toggle", screen.toggle_army_group_animations),
        ("battle_display_mode", "value", screen.toggle_battle_display_mode),
        ("compact_unit_markers", "toggle", screen.toggle_compact_unit_markers),
        "Display",
        ("fullscreen", "action", screen.toggle_full),
        ("show_fps", "toggle", screen.toggle_fps),
        ("checkerboard_water", "toggle", screen.toggle_checkerboard_water),
        ("show_province_gaps", "toggle", screen.toggle_province_gaps),
    ]
    if screen.is_standalone:
        # A standalone game has no tactical mode.
        left = [row for row in left if row[0] != "show_tactical_intro_popup"]
    return left, right


def render_general_list(screen):
    """Build both columns of the option list."""
    for column, rows in enumerate(general_list_columns(screen)):
        x = screen.content_x + column * (GENERAL_LIST_WIDTH + GENERAL_LIST_COLUMN_GAP)
        for index, row in enumerate(rows):
            y = SETTINGS_FIRST_Y + index * GENERAL_LIST_ROW_HEIGHT
            if isinstance(row, str):
                screen.list_headings.append((row, x, y + GENERAL_LIST_HEADING_OFFSET_Y))
                continue
            key, kind, callback = row
            label = SETTINGS_INFO[key][0]
            if kind == "toggle":
                button = make_toggle_button(x, y, GENERAL_LIST_BUTTON_SIZE, label, getattr(screen.controller, key), callback, font_preset="small")
            elif kind == "value":
                button = Button(x, y, GENERAL_LIST_BUTTON_SIZE, "purple", f"{label}: {getattr(screen.controller, key).title()}", callback, font_preset="small")
            else:
                button = Button(x, y, GENERAL_LIST_BUTTON_SIZE, "blue", label, callback, font_preset="small")
                if screen.preview:
                    button.apply_state(enabled=False)
            screen.elements.append(button)
            screen.elements.append(screen.setting_info_button(key, x + GENERAL_LIST_BUTTON_SIZE[0] + GENERAL_LIST_INFO_GAP, y, GENERAL_LIST_BUTTON_SIZE[1]))


def render_settings_buttons(settings_screen):
    """Build navigation and only the active category's controls."""
    screen = settings_screen
    screen.elements = [ui_elements.make_back_button(screen.save_and_go_back, pos=SETTINGS_BACK_POS)]
    if not screen.is_standalone:
        screen.elements.extend(ui_elements.make_choice_button(SETTINGS_MARGIN + 12, SETTINGS_PANEL_TOP + 24 + index * SETTINGS_NAV_GAP, SETTINGS_NAV_SIZE, label, screen.sub_state == category, lambda value=category: screen.set_sub_state(value), idle_color="grey", font_preset="small", sound_kind="select_category") for index, (category, label) in enumerate(screen.categories()))
    screen.ai_fields = {}
    screen.fps_slider = screen.ai_thread_slider = None
    screen.checkerboard_gradient_slider = screen.checkerboard_speed_slider = None
    screen.compact_unit_marker_zoom_slider = None
    screen.autosave_slider = None
    screen.list_headings = []

    if screen.sub_state == "GENERAL":
        render_general_list(screen)
        # Each slider maps its handle with the same scale as its callback, so rebuilding never moves the handle.
        controller = screen.controller
        interval_span = c.MAX_AUTOSAVE_INTERVAL_TURNS - c.MIN_AUTOSAVE_INTERVAL_TURNS
        zoom = controller.compact_unit_marker_zoom
        zoom_span = c.MAX_COMPACT_UNIT_MARKER_ZOOM - c.MIN_COMPACT_UNIT_MARKER_ZOOM
        slider_ys = [GENERAL_FIRST_SLIDER_Y + index * GENERAL_SLIDER_GAP for index in range(5)]
        screen.autosave_slider = Slider(screen.second_x, slider_ys[0], SETTINGS_SLIDER_WIDTH, autosave_interval_text(controller.autosave_interval_turns), controller.autosave_interval_turns - c.MIN_AUTOSAVE_INTERVAL_TURNS, screen.set_autosave_interval, visual_max=interval_span, allowed_max=interval_span)
        screen.fps_slider = Slider(screen.second_x, slider_ys[1], SETTINGS_SLIDER_WIDTH, f"Max FPS: {controller.target_fps}", (controller.target_fps - c.MIN_TARGET_FPS) / (c.MAX_TARGET_FPS - c.MIN_TARGET_FPS), screen.set_fps)
        screen.checkerboard_gradient_slider = Slider(screen.second_x, slider_ys[2], SETTINGS_SLIDER_WIDTH, f"Checkerboard Gradient: {controller.checkerboard_gradient_strength:.2f}", controller.checkerboard_gradient_strength, screen.set_checkerboard_gradient, visual_max=c.MAX_CHECKERBOARD_GRADIENT_STRENGTH, allowed_max=c.MAX_CHECKERBOARD_GRADIENT_STRENGTH)
        screen.checkerboard_speed_slider = Slider(screen.second_x, slider_ys[3], SETTINGS_SLIDER_WIDTH, f"Checkerboard Speed: {controller.checkerboard_scroll_speed:g}", controller.checkerboard_scroll_speed, screen.set_checkerboard_speed, visual_max=c.MAX_CHECKERBOARD_SCROLL_SPEED, allowed_max=c.MAX_CHECKERBOARD_SCROLL_SPEED)
        screen.compact_unit_marker_zoom_slider = Slider(screen.second_x, slider_ys[4], SETTINGS_SLIDER_WIDTH, f"{COMPACT_MARKER_ZOOM_LABEL}: {zoom:.1f}×", zoom - c.MIN_COMPACT_UNIT_MARKER_ZOOM, screen.set_compact_unit_marker_zoom, visual_max=zoom_span, allowed_max=zoom_span, click_track=True)
        screen.compact_unit_marker_zoom_slider.disabled = not controller.compact_unit_markers
        screen.compact_unit_marker_zoom_slider.show_value_when_disabled = True
        screen.elements.extend([screen.autosave_slider, screen.fps_slider, screen.checkerboard_gradient_slider, screen.checkerboard_speed_slider, screen.compact_unit_marker_zoom_slider])

        links = [
            ("purple", "Keybinds", screen.open_keybinds, ui_bars.get_ui_image("Keybind.png", scale=0.6)),
            ("purple", "Mouse Settings", screen.open_mouse_settings, ui_bars.get_ui_image("Blank.png", scale=0.4, directory=c.MOUSE_DIR)),
        ]
        # A standalone game ships only the classic unit art.
        if not screen.is_standalone:
            links.append(("blue", "Unit Art", screen.open_unit_art, ui_bars.get_ui_image("Brush.png", scale=0.6)))
        for index, (color, label, callback, image) in enumerate(links):
            screen.elements.append(Button(screen.second_x, GENERAL_LINK_Y + index * (SETTINGS_LINK_SIZE[1] + SETTINGS_LINK_GAP), SETTINGS_LINK_SIZE, color, label, callback, image=image, font_preset="small"))

    elif screen.sub_state == "AI":
        ai_is_on = screen.ai_mode != "OFF"
        screen.elements.extend([
            make_toggle_button(SETTINGS_X, SETTINGS_AI_TOGGLE_Y, SETTINGS_OPTION_SIZE, "LLM AI", ai_is_on, screen.toggle_ai_enabled),
            ai_info_button(SETTINGS_AI_INFO_TITLE, SETTINGS_AI_INFO_TEXT, SETTINGS_INFO_X, SETTINGS_AI_TOGGLE_Y, SETTINGS_OPTION_SIZE[1]),
        ])
        if ai_is_on:
            screen.elements.extend(make_option_buttons([(SETTINGS_X + index * SETTINGS_AI_PROVIDER_STEP_X, SETTINGS_AI_PROVIDER_Y, mode, screen.AI_PROVIDER_LABELS.get(mode, mode)) for index, mode in enumerate(screen.ai_modes[1:])], screen.set_ai_mode, screen.ai_mode))
            for box_type, box_x, box_y, _label in screen.ai_field_rows():
                clear_x = box_x + SETTINGS_BOX_W + SETTINGS_CLEAR_BTN_GAP_X
                default_x = clear_x + c.SIZES["small_square"][0] + SETTINGS_CLEAR_BTN_GAP_X
                field = TextField(box_x, box_y, SETTINGS_BOX_W, SETTINGS_BOX_H, screen.get_field(box_type), max_length=MAX_MODEL_NAME_LENGTH if box_type == "MOD" else MAX_API_KEY_LENGTH, on_change=lambda text, box=box_type: screen.set_field(box, text), pad_x=5)
                screen.ai_fields[box_type] = field
                screen.elements.extend([field, Button(clear_x, box_y, "small_square", "red", "X", lambda box=box_type: screen.clear_input(box))])
                if box_type == "MOD":
                    screen.elements.append(Button(default_x, box_y, "small", "blue", "Default", screen.reset_model_default))
            # MAJOR lets the LLM drive diplomacy for the countries a player notices,
            # between FULL's human-facing diplomacy and ABSOLUTE's every country.
            screen.elements.extend(make_option_buttons([(SETTINGS_X + index * SETTINGS_AI_PROVIDER_STEP_X, SETTINGS_AI_IMMERSION_Y, level, f"{level} AI") for index, level in enumerate(c.AI_IMMERSION_LEVELS)], screen.set_ai_immersion_level, screen.ai_immersion_level, size=(108, 32), color="red"))
            label_font = fonts.get("normal")
            screen.elements.append(ai_info_button(
                SETTINGS_AI_IMMERSION_LABEL, SETTINGS_AI_IMMERSION_INFO_TEXT,
                SETTINGS_X + label_font.size(SETTINGS_AI_IMMERSION_LABEL)[0] + SETTINGS_INFO_GAP_X,
                SETTINGS_AI_IMMERSION_Y - SETTINGS_AI_LABEL_OFFSET_Y, label_font.get_height()))
            screen.ai_thread_slider = Slider(SETTINGS_SECOND_X + 38, SETTINGS_AI_THREAD_Y, SETTINGS_SLIDER_WIDTH, f"Maximum AI Threads: {screen.ai_threads}", (screen.ai_threads - c.MIN_AI_THREADS) / (c.MAX_AI_THREADS - c.MIN_AI_THREADS), screen.set_ai_threads)
            screen.elements.append(screen.ai_thread_slider)
            screen.elements.append(make_toggle_button(SETTINGS_X, SETTINGS_AI_INJECTION_Y, SETTINGS_OPTION_SIZE, SETTINGS_INFO["prompt_injection_protection"][0], screen.prompt_injection_protection, screen.toggle_prompt_injection_protection))
            screen.elements.append(screen.setting_info_button("prompt_injection_protection", SETTINGS_INFO_X, SETTINGS_AI_INJECTION_Y, SETTINGS_OPTION_SIZE[1]))

    # Field rows are shared with drawing so labels, controls and swatches agree.
    for y, kind, key, _label in screen.preference_rows():
        edit_x = SETTINGS_X + screen.DIR_BOX_W + SETTINGS_CLEAR_BTN_GAP_X if kind == "dir" else screen.color_swatch_x + screen.COLOR_BOX_W + GENERAL_COLOR_GAP
        size = c.SIZES["small"] if kind == "dir" else GENERAL_COLOR_BUTTON_SIZE
        gap = SETTINGS_CLEAR_BTN_GAP_X if kind == "dir" else GENERAL_COLOR_GAP
        screen.elements.extend([
            Button(edit_x, y, size, "blue", "Edit", lambda name=key: screen.edit_setting(name), font_preset="button" if kind == "dir" else "small"),
            Button(edit_x + size[0] + gap, y, size, "red", "Reset", lambda name=key: screen.reset_setting(name), font_preset="button" if kind == "dir" else "small"),
        ])
    reset_label = dict(screen.categories())[screen.sub_state]
    screen.elements.append(Button(screen.content_x, SETTINGS_RESET_Y, SETTINGS_RESET_SIZE, "red", f"Reset {reset_label} Defaults", screen.reset_category_defaults, font_preset="small"))
    for element in screen.elements:
        if isinstance(element, Button):
            element.fit_text = True
            element.fit_single_line = True


class Settings(Screen):
    preview = False
    title = "Settings"
    fps_slider = None
    ai_thread_slider = None
    #: The active provider's TextField per box type, rebuilt with the buttons.
    ai_fields = {}

    # Hosted providers use API keys and model names. Ollama uses a base URL.
    # Custom uses a base URL, a model name and an optional API key.
    AI_MODES = ["OFF", "OLLAMA", "GEMINI", "CHATGPT", "CLAUDE", "DEEPSEEK", "KIMI", "OPENROUTER", "CUSTOM"]
    # Preserve service-name capitalization in the UI.
    AI_PROVIDER_LABELS = {"OPENROUTER": "OpenRouter"}
    AI_FIELD_SUFFIX = {"KEY": "api_key", "MOD": "model", "URL": "base_url"}

    # key -> (constants attribute to keep in sync, default value, picker title)
    DIR_FIELDS = {
        "saves_dir":            ("SAVES_DIR",            c.DEFAULT_SAVES_DIR,     "Select Saves Directory"),
        "custom_scenarios_dir": ("SCENARIOS_CUSTOM_DIR", c.DEFAULT_SCENARIOS_CUSTOM_DIR, "Select Custom Scenarios Directory"),
        "tournament_saves_dir": ("TOURNAMENT_SAVES_DIR", c.DEFAULT_TOURNAMENT_SAVES_DIR, "Select Tournament Saves Directory"),
    }
    # key -> (constants attribute, constants attribute holding the default, picker title)
    COLOR_FIELDS = {
        "ocean_light_color": ("OCEAN_LIGHT_BLUE", "DEFAULT_OCEAN_LIGHT_BLUE", "Select Zoom-In Water Color"),
        "ocean_dark_color":  ("OCEAN_DARK_BLUE",  "DEFAULT_OCEAN_DARK_BLUE",  "Select Zoom-Out Water Color"),
    }

    # Category resets retain credentials, models, URLs, audio, and Unit Art.
    GENERAL_RESET_FIELDS = (
        "target_fps", "show_fps", "show_turn_counter", "disable_popup_confirmations", "autosave_interval_turns",
        "checkerboard_water", "show_province_gaps", "checkerboard_gradient_strength", "checkerboard_scroll_speed",
        "show_strategic_intro_popup", "show_tactical_intro_popup", "show_unclaimed", "center_on_clicked_unit", "map_navigation_mode", "control_mode",
        "battle_display_mode", "army_group_animations", "compact_unit_markers", "compact_unit_marker_zoom", "mouse_button_actions",
    ) + tuple(COLOR_FIELDS)
    CATEGORY_RESET_FIELDS = {
        "GENERAL": GENERAL_RESET_FIELDS + ("orders_key_changes_screen", "economy_key_changes_screen"),
        "AI": ("ai_mode", "ai_immersion_level", "ai_threads", "prompt_injection_protection"),
        "FILES": tuple(DIR_FIELDS),
    }

    DIR_BOX_W = 400
    DIR_BOX_H = 35
    COLOR_BOX_W = 32

    def __init__(self, controller, *, standalone=None, preview=False, standalone_settings=None):
        super().__init__()
        self.controller = controller
        self.is_standalone = standalone_game.IS_STANDALONE if standalone is None else standalone
        self.preview = preview
        self.content_rect = pygame.Rect(SETTINGS_CONTENT_RECT)
        self.standalone_background = None
        if self.is_standalone:
            self.content_rect.centerx = c.SCREEN_WIDTH // 2
            self.standalone_background = StandaloneBackground.from_game(standalone_settings)
        # All content anchors move with the panel; Back remains at the screen edge.
        offset_x = self.content_rect.x - SETTINGS_CONTENT_X
        self.content_x = SETTINGS_X + offset_x
        self.second_x = GENERAL_RIGHT_X + offset_x
        self.color_swatch_x = GENERAL_COLOR_SWATCH_X + offset_x
        self.bg_color = SETTINGS_BACKGROUND_COLOR
        self.sub_state = "GENERAL"
        self.back_state = "MENU"

        self.sfx_volume = self.controller.sfx_volume
        self.ai_mode = self.controller.ai_mode
        self.ai_immersion_level = self.controller.ai_immersion_level
        self.prompt_injection_protection = self.controller.prompt_injection_protection
        self.ai_modes = self.AI_MODES

        self.last_ai_mode = self.ai_mode if self.ai_mode != "OFF" else c.AI_MODE_REENABLE_FALLBACK

        self.fullscreen = False

        # Mirror the controller's editable string state onto "<attr>_text" locals:
        # the API key / model name pair per provider, plus the path settings.
        for attr in self.editable_attrs():
            setattr(self, f"{attr}_text", getattr(self.controller, attr))

        self.show_strategic_intro_popup = self.controller.show_strategic_intro_popup
        self.show_tactical_intro_popup = self.controller.show_tactical_intro_popup
        self.show_unclaimed = self.controller.show_unclaimed
        self.center_on_clicked_unit = self.controller.center_on_clicked_unit

        self.ai_threads = self.controller.ai_threads
        self.show_fps = self.controller.show_fps
        self.show_turn_counter = self.controller.show_turn_counter
        self.disable_popup_confirmations = self.controller.disable_popup_confirmations
        self.checkerboard_water = self.controller.checkerboard_water
        self.show_province_gaps = self.controller.show_province_gaps
        self.map_navigation_mode = self.controller.map_navigation_mode
        self.control_mode = self.controller.control_mode
        self.battle_display_mode = self.controller.battle_display_mode
        self.army_group_animations = self.controller.army_group_animations

        for key in list(self.DIR_FIELDS) + list(self.COLOR_FIELDS):
            setattr(self, key, getattr(self.controller, key))

        self.refresh_ui()

    def save_settings(self):
        """Preview uses a separate controller and never writes player preferences."""
        if not self.preview:
            queries.save_global_settings(self.controller)

    def apply_runtime_settings(self, values):
        if not self.preview:
            c.apply_runtime_settings(values)

    def on_enter(self, app, previous):
        self.return_to_previous_context(app, previous)
        # The navigation tutorial may persist its opt-out while Settings
        # is closed; rebuild so its toggle always reflects that value.
        self.refresh_ui()

    def draw_background(self, surface):
        if self.is_standalone:
            self.standalone_background.draw(surface)
        else:
            super().draw_background(surface)
            ui_elements.draw_pixel_panel(surface, pygame.Rect(SETTINGS_NAV_RECT), SETTINGS_PANEL_COLOR, SETTINGS_PANEL_BORDER, gradient_strength=0.25)
        ui_elements.draw_pixel_panel(surface, self.content_rect, SETTINGS_PANEL_COLOR, SETTINGS_PANEL_BORDER, gradient_strength=0.25)

    def categories(self):
        """Standalone games and export previews omit AI and path configuration."""
        return tuple(item for item in SETTINGS_CATEGORIES if not self.is_standalone or item[0] not in ("AI", "FILES"))

    def set_sub_state(self, state):
        if state not in dict(self.categories()):
            return
        self.cancel_pointer_input()
        super().set_sub_state(state)

    def setting_info_button(self, key, x, y, height):
        """The [?] button beside a setting control of the given height."""
        title, text = setting_info(key)
        return make_info_button(x, y, lambda: dialogs.show_info(title, text), y_offset=(height - c.SIZES["scenario_setting_info"][1]) // 2)

    # ------------------------------------------------------------------ #
    #                       AI PROVIDER TEXT FIELDS                      #
    # ------------------------------------------------------------------ #

    @classmethod
    def provider_boxes(cls, mode):
        """The text boxes a provider's settings use."""
        return ("URL", "MOD", "KEY") if mode == "CUSTOM" else ("KEY", "MOD")

    @classmethod
    def editable_attrs(cls):
        """Controller attributes for provider credentials and models."""
        return [cls.provider_field_attr(mode, box_type)
                for mode in cls.AI_MODES if mode != "OFF"
                for box_type in cls.provider_boxes(mode)]

    @classmethod
    def provider_field_attr(cls, mode, box_type):
        """Use a URL field for Ollama and API-key fields for hosted providers."""
        if mode == "OLLAMA" and box_type == "KEY":
            return "ollama_base_url"
        return f"{mode.lower()}_{cls.AI_FIELD_SUFFIX[box_type]}"

    def ai_field_rows(self):
        """Share field positions and labels across rendering and input handling.

        Each row is (box type, x, y, label). Custom's optional key box is in
        the second column, beside its URL box.
        """
        provider_name = self.AI_PROVIDER_LABELS.get(self.ai_mode, self.ai_mode.capitalize())
        if self.ai_mode == "CUSTOM":
            return [
                ("URL", SETTINGS_BOX_X, SETTINGS_KEY_BOX_Y, "Custom Base URL:"),
                ("MOD", SETTINGS_BOX_X, SETTINGS_MOD_BOX_Y, "Custom Model Name:"),
                ("KEY", SETTINGS_SECOND_X, SETTINGS_KEY_BOX_Y, "Paste Custom API Key (optional):"),
            ]
        return [
            ("KEY", SETTINGS_BOX_X, SETTINGS_KEY_BOX_Y,
             "Ollama Base URL (blank = localhost):" if self.ai_mode == "OLLAMA"
             else f"Paste {provider_name} API Key:"),
            ("MOD", SETTINGS_BOX_X, SETTINGS_MOD_BOX_Y, f"{provider_name} Model Name:"),
        ]

    def field_attr(self, box_type):
        """Controller attribute for an editable field in the active mode."""
        return self.provider_field_attr(self.ai_mode, box_type)

    @property
    def active_input(self):
        """The focused box as "{MODE}_KEY" or "{MODE}_MOD", or None."""
        for box_type, field in self.ai_fields.items():
            if field.active:
                return f"{self.ai_mode}_{box_type}"
        return None

    @property
    def text_input_active(self):
        return self.active_input is not None or super().text_input_active

    def get_field(self, box_type):
        return getattr(self, f"{self.field_attr(box_type)}_text", "")

    def set_field(self, box_type, text):
        """Writes a box's text to the screen state and its trimmed form to the controller."""
        attr = self.field_attr(box_type)
        setattr(self, f"{attr}_text", text)
        setattr(self.controller, attr, text.strip())
        if box_type in self.ai_fields:
            self.ai_fields[box_type].text = text

    def toggle_fps(self):
        self.show_fps = not self.show_fps
        self.controller.show_fps = self.show_fps
        self.save_settings()
        self.refresh_ui()

    def toggle_checkerboard_water(self):
        self.checkerboard_water = not self.checkerboard_water
        self.controller.checkerboard_water = self.checkerboard_water
        self.apply_runtime_settings({"checkerboard_water": self.checkerboard_water})
        self.save_settings()
        self.refresh_ui()

    def toggle_province_gaps(self):
        """Save whether maps show the space between provinces. An open map changes when the player returns to it."""
        self.show_province_gaps = not self.show_province_gaps
        self.controller.show_province_gaps = self.show_province_gaps
        self.apply_runtime_settings({"show_province_gaps": self.show_province_gaps})
        self.save_settings()
        self.refresh_ui()

    def toggle_map_navigation_mode(self):
        """Cycles between CLASSIC (click always opens the plain province menu;
        the view-mode row only swaps the map overlay) and PREEMPTIVE (both of
        those also jump straight into whatever screen the view mode implies).
        See data.constants.MAP_NAVIGATION_MODE."""
        self.map_navigation_mode = "PREEMPTIVE" if self.map_navigation_mode == "CLASSIC" else "CLASSIC"
        self.controller.map_navigation_mode = self.map_navigation_mode
        self.apply_runtime_settings({"map_navigation_mode": self.map_navigation_mode})
        self.save_settings()
        self.refresh_ui()

    def cycle_control_mode(self):
        self.control_mode = c.CONTROL_MODES[(c.CONTROL_MODES.index(self.control_mode) + 1)
                                            % len(c.CONTROL_MODES)]
        self.controller.control_mode = self.control_mode
        self.apply_runtime_settings({"control_mode": self.control_mode})
        self.controller.touch_input.cancel()
        self.save_settings()
        self.refresh_ui()

    def toggle_battle_display_mode(self):
        """Cycles between the compact and full map battle presentations."""
        self.battle_display_mode = (
            "COMPACT" if self.battle_display_mode == "FULL" else "FULL")
        self.controller.battle_display_mode = self.battle_display_mode
        self.apply_runtime_settings({"battle_display_mode": self.battle_display_mode})
        self.save_settings()
        self.refresh_ui()

    def open_unit_art(self):
        self.go_to("UNIT_ART")

    def open_keybinds(self):
        self.go_to("KEYBINDS")

    def open_mouse_settings(self):
        self.go_to("MOUSE_SETTINGS")

    def toggle_intro_popup(self, tactical_mode):
        """Persist the startup tutorial preference for one play mode."""
        name = settings_schema.intro_popup_setting(tactical_mode)
        enabled = not getattr(self, name)
        setattr(self, name, enabled)
        setattr(self.controller, name, enabled)
        self.save_settings()
        self.refresh_ui()

    def toggle_show_unclaimed(self):
        """Save whether the army tray displays units outside army groups."""
        self.show_unclaimed = not self.show_unclaimed
        self.controller.show_unclaimed = self.show_unclaimed
        self.apply_runtime_settings({"show_unclaimed": self.show_unclaimed})
        self.save_settings()
        self.refresh_ui()

    def toggle_center_on_clicked_unit(self):
        """Save whether a left-click on an Orders unit row centers the camera."""
        self.center_on_clicked_unit = not self.center_on_clicked_unit
        self.controller.center_on_clicked_unit = self.center_on_clicked_unit
        self.apply_runtime_settings({"center_on_clicked_unit": self.center_on_clicked_unit})
        self.save_settings()
        self.refresh_ui()

    def toggle_turn_counter(self):
        self.show_turn_counter = not self.show_turn_counter
        self.controller.show_turn_counter = self.show_turn_counter
        self.apply_runtime_settings({"show_turn_counter": self.show_turn_counter})
        self.save_settings()
        self.refresh_ui()

    def toggle_popup_confirmations(self):
        """Ask twice before turning popup confirmations off. Turning them back on is immediate."""
        if self.disable_popup_confirmations:
            self._set_popup_confirmations_disabled(False)
            return

        def ask_again(confirmed):
            if not confirmed:
                return
            # Give the second popup a background without the closed first popup.
            self.draw(pygame.display.get_surface())
            dialogs.ask_yes_no(
                "REALLY???",
                "You're actually going to do this???\n"
                "I do hope you know what you're doing...",
                lambda really: self._set_popup_confirmations_disabled(True) if really else None,
                destructive=True)

        dialogs.ask_yes_no(
            "Disable Popup Confirmations",
            "Are you SURE you want to disable all popup confirmations?\n"
            "Do you know what the consequences of this are?\n"
            "Deleting, overwriting, and quitting without saving have no warning.\n"
            "Warnings about mods and large files will not show.\n"
            "You will get the result of your actions immediately.",
            ask_again, destructive=True)

    def _set_popup_confirmations_disabled(self, disabled):
        self.disable_popup_confirmations = disabled
        self.controller.disable_popup_confirmations = disabled
        self.apply_runtime_settings({"disable_popup_confirmations": disabled})
        self.save_settings()
        self.refresh_ui()

    def toggle_army_group_animations(self):
        """Persist whether strategic army markers animate between presentations."""
        self.army_group_animations = not self.army_group_animations
        self.controller.army_group_animations = self.army_group_animations
        self.apply_runtime_settings({"army_group_animations": self.army_group_animations})
        self.save_settings()
        self.refresh_ui()

    def toggle_compact_unit_markers(self):
        enabled = not self.controller.compact_unit_markers
        self.controller.compact_unit_markers = enabled
        self.apply_runtime_settings({"compact_unit_markers": enabled})
        self.save_settings()
        self.refresh_ui()

    def set_ai_threads(self, val):
        # Scale 0.0-1.0 to MIN_AI_THREADS-MAX_AI_THREADS
        threads = c.MIN_AI_THREADS + int(val * (c.MAX_AI_THREADS - c.MIN_AI_THREADS))
        self.ai_threads = threads
        self.controller.ai_threads = threads
        if self.ai_thread_slider is not None:
            self.ai_thread_slider.text = f"Maximum AI Threads: {threads}"
        # Silently save whenever the slider moves
        self.save_settings()

    def set_ai_mode(self, mode):
        self.ai_mode = mode
        self.controller.ai_mode = mode
        # Provider clients and the shared HTTP session are cached between turns;
        # drop them so the next call is built against the provider just picked.
        if not self.preview:
            ai_handler.reset_clients()
        self.refresh_ui()

    def set_ai_immersion_level(self, level):
        self.ai_immersion_level = level
        self.controller.ai_immersion_level = level
        self.refresh_ui()

    def toggle_prompt_injection_protection(self):
        self.prompt_injection_protection = not self.prompt_injection_protection
        self.controller.prompt_injection_protection = self.prompt_injection_protection
        self.refresh_ui()

    def clear_input(self, box_type):
        """Generic method to clear the currently visible input box."""
        self.set_field(box_type, "")
        self.refresh_ui()

    def reset_model_default(self):
        """Sets the active provider's model to the default a new settings file gets."""
        self.set_field("MOD", settings_schema.defaults()[self.field_attr("MOD")])
        self.refresh_ui()

    def refresh_ui(self):
        if self.sub_state not in dict(self.categories()):
            self.sub_state = "GENERAL"
        # Either tutorial can change its preference while Settings is
        # closed, so re-read the cached persisted values whenever this screen
        # rebuilds rather than showing a stale controller value.
        saved = {} if self.preview else queries.get_settings()
        for tactical_mode in (False, True):
            name = settings_schema.intro_popup_setting(tactical_mode)
            enabled = settings_schema.read_setting(saved, name, getattr(self.controller, name))
            setattr(self, name, enabled)
            setattr(self.controller, name, enabled)
        render_settings_buttons(self)

    def toggle_ai_enabled(self):
        if self.ai_mode == "OFF":
            self.set_ai_mode(self.last_ai_mode)
        else:
            self.last_ai_mode = self.ai_mode
            self.set_ai_mode("OFF")

    def reset_defaults(self):
        self.controller.keybinds = default_keybinds()
        self._reset_fields(self.GENERAL_RESET_FIELDS + ("ai_threads",))


    def reset_category_defaults(self):
        """Reset only this category, preserving API keys, models, URLs and audio."""
        names = self.CATEGORY_RESET_FIELDS[self.sub_state]
        if self.sub_state == "GENERAL":
            self.controller.keybinds = default_keybinds()
            self.controller.touch_input.cancel()
        if self.sub_state == "AI" and not self.preview:
            ai_handler.reset_clients()
        self._reset_fields(names)

    def _reset_fields(self, names):
        defaults = settings_schema.defaults()
        for name in names:
            if name in self.DIR_FIELDS or name in self.COLOR_FIELDS:
                self.reset_setting(name, refresh=False)
            else:
                setattr(self.controller, name, defaults[name])
                if hasattr(self, name):
                    setattr(self, name, defaults[name])
        self.apply_runtime_settings({name: defaults[name] for name in names})
        self.save_settings()
        self.refresh_ui()

    # ------------------------------------------------------------------ #
    #                     PATH & COLOR PREFERENCES                       #
    # ------------------------------------------------------------------ #

    def apply_setting(self, key, value, refresh=True):
        """Stores a path/color on the screen, the controller and constants at once.

        All three had to be written together for the change to take effect, and
        forgetting one was the failure mode of the per-setting methods this
        replaces.
        """
        const_attr = (self.DIR_FIELDS.get(key) or self.COLOR_FIELDS[key])[0]
        setattr(self, key, value)
        setattr(self.controller, key, value)
        if not self.preview:
            setattr(c, const_attr, value)
        self.save_settings()
        if refresh:
            self.refresh_ui()

    def edit_setting(self, key):
        """Opens the native picker for a path or color setting."""
        current = getattr(self, key)

        def on_chosen(chosen):
            if chosen:
                self.apply_setting(key, chosen)

        if key in self.DIR_FIELDS:
            _const, _default, title = self.DIR_FIELDS[key]
            pickers.ask_directory(self, title, current, on_chosen)
        else:
            _const, _default_attr, title = self.COLOR_FIELDS[key]
            pickers.ask_color(self, title, current, on_chosen)

    def reset_setting(self, key, refresh=True):
        """Restores a path or color setting to its shipped default."""
        self.apply_setting(key, settings_schema.defaults()[key], refresh=refresh)

    def set_checkerboard_gradient(self, val):
        strength = round(val, 2)
        self.controller.checkerboard_gradient_strength = strength
        self.apply_runtime_settings({"checkerboard_gradient_strength": strength})
        self.checkerboard_gradient_slider.text = f"Checkerboard Gradient: {strength:.2f}"
        self.save_settings()

    def set_checkerboard_speed(self, val):
        speed = round(val)
        self.controller.checkerboard_scroll_speed = speed
        self.apply_runtime_settings({"checkerboard_scroll_speed": speed})
        self.checkerboard_speed_slider.text = f"Checkerboard Speed: {speed}"
        self.save_settings()

    def set_autosave_interval(self, val):
        interval = c.MIN_AUTOSAVE_INTERVAL_TURNS + round(val)
        self.controller.autosave_interval_turns = interval
        self.apply_runtime_settings({"autosave_interval_turns": interval})
        self.autosave_slider.text = autosave_interval_text(interval)
        self.save_settings()

    def set_compact_unit_marker_zoom(self, value):
        zoom = settings_schema.normalize_compact_unit_marker_zoom(c.MIN_COMPACT_UNIT_MARKER_ZOOM + value)
        if zoom == self.controller.compact_unit_marker_zoom:
            return
        self.controller.compact_unit_marker_zoom = zoom
        self.apply_runtime_settings({"compact_unit_marker_zoom": zoom})
        self.compact_unit_marker_zoom_slider.text = f"{COMPACT_MARKER_ZOOM_LABEL}: {zoom:.1f}×"
        self.save_settings()

    def set_fps(self, val):
        fps = int(c.MIN_TARGET_FPS + (val * (c.MAX_TARGET_FPS - c.MIN_TARGET_FPS)))
        self.controller.target_fps = fps
        if self.fps_slider is not None:
            self.fps_slider.text = f"Max FPS: {fps}"

    # ------------------------------------------------------------------ #
    #                             RENDERING                              #
    # ------------------------------------------------------------------ #

    def preference_rows(self):
        """Return the active category's path or color rows for controls and drawing."""
        if self.sub_state == "FILES":
            return [(SETTINGS_FIRST_Y + 35 + index * 108, "dir", key, label) for index, (key, label) in enumerate((("saves_dir", "Saves Path:"), ("custom_scenarios_dir", "Custom Maps Path:"), ("tournament_saves_dir", "Tournament Saves Path:")))]
        if self.sub_state == "GENERAL":
            return [(GENERAL_COLOR_Y + index * GENERAL_COLOR_ROW_GAP, "color", key, label) for index, (key, label) in enumerate((("ocean_light_color", "Zoom-In Water Color:"), ("ocean_dark_color", "Zoom-Out Water Color:")))]
        return []

    def draw_path_box(self, surface, rect, text):
        """Draws one of the screen's read-only path boxes."""
        ui_elements.draw_text_box(surface, rect, text, pad_x=5)

    def additional_draw(self, surface):
        font = fonts.get("normal")
        heading = fonts.get("heading2").render(dict(self.categories())[self.sub_state], True, c.UI_TEXT_LIGHT)
        surface.blit(heading, (self.content_x, SETTINGS_PANEL_TOP + 22))
        for label, x, y in self.list_headings:
            surface.blit(font.render(label, True, c.UI_TEXT_LIGHT), (x, y))
        for y, kind, key, label in self.preference_rows():
            if kind == "dir":
                surface.blit(font.render(label, True, c.UI_TEXT_LIGHT), (self.content_x, y - 30))
                self.draw_path_box(surface, pygame.Rect(self.content_x, y, self.DIR_BOX_W, self.DIR_BOX_H), getattr(self, key))
            else:
                surface.blit(fonts.get("small").render(label, True, c.UI_TEXT_LIGHT), (self.second_x, y + 6))
                # Swatches stay flat so the selected color is shown accurately.
                swatch = pygame.Rect(self.color_swatch_x, y, self.COLOR_BOX_W, GENERAL_COLOR_SWATCH_HEIGHT)
                pygame.draw.rect(surface, getattr(self, key), swatch)
                pygame.draw.rect(surface, SETTINGS_PANEL_BORDER, swatch, 1)
        if self.sub_state == "AI" and self.ai_mode != "OFF":
            for _box_type, box_x, box_y, label in self.ai_field_rows():
                surface.blit(font.render(label, True, c.UI_TEXT_LIGHT), (box_x, box_y - 30))
            for label, y in (("Provider", SETTINGS_AI_PROVIDER_Y), (SETTINGS_AI_IMMERSION_LABEL, SETTINGS_AI_IMMERSION_Y)):
                surface.blit(font.render(label, True, c.UI_TEXT_LIGHT), (self.content_x, y - SETTINGS_AI_LABEL_OFFSET_Y))

    def save_and_go_back(self, execute_exit=True):
        self.save_settings()
        
        if execute_exit:
            self.exit_screen()

    def handle_back_key(self):
        sound_effects.play_ui_sound("back")
        self.save_and_go_back()

    def toggle_full(self):
        if self.preview:
            return
        self.controller.toggle_fullscreen()
        self.fullscreen = getattr(self.controller, 'is_fullscreen', False)

    def set_volume(self, val):
        self.sfx_volume = val
        self.controller.sfx_volume = val
        if not self.preview:
            sound_effects.set_sfx_volume(val)
