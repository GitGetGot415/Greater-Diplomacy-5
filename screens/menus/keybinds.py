import pygame
from ui.navigation.screen import Screen
from ui.widgets.ui_elements import Button, make_back_button, make_info_button
import data.constants as c
from data import queries
from data.io import keybind_io, settings_schema
# Preserve the screen import used by startup and older callers.
from data.io.keybind_io import default_keybinds
from ui import dialogs
from ui.widgets import text_utils
from ui.rendering.font_manager import fonts

# --- Keybinds screen layout ---
KEYBINDS_BUTTON_SIZE = (290, 32)
KEYBINDS_LABEL_MARGIN = 8
KEYBINDS_COLUMN_GAP_X = 24
KEYBINDS_ROW_START_Y = 118
KEYBINDS_ROW_GAP_Y = 36
# A section's heading sits this far above its first row; a later section in a
# column starts this far below the last row of the one before it.
KEYBINDS_HEADING_OFFSET_Y = 18
KEYBINDS_SECTION_GAP_Y = 32
KEYBINDS_RESET_Y = c.SCREEN_HEIGHT - 70
KEYBINDS_WARNING_TOP_Y = 560
KEYBINDS_WARNING_SIDE_MARGIN = 55
# Each binding gets an adjacent clear button. The compact two-line
# Orders/Production toggle sits beside its row in the right column.
KEYBINDS_REMOVE_GAP_X = 5
KEYBINDS_REMOVE_SIZE = (28, 28)
KEYBINDS_REMOVE_Y_NUDGE = (KEYBINDS_BUTTON_SIZE[1] - KEYBINDS_REMOVE_SIZE[1]) // 2
KEYBINDS_COLUMN_WIDTH = KEYBINDS_BUTTON_SIZE[0] + KEYBINDS_REMOVE_GAP_X + KEYBINDS_REMOVE_SIZE[0]
KEYBINDS_TOGGLE_GAP_X = 8
KEYBINDS_TOGGLE_SIZE = (140, 34)
KEYBINDS_TOGGLE_Y_NUDGE = (KEYBINDS_BUTTON_SIZE[1] - KEYBINDS_TOGGLE_SIZE[1]) // 2
KEYBINDS_EXTRA_WIDTH = (KEYBINDS_TOGGLE_GAP_X + KEYBINDS_TOGGLE_SIZE[0]
                        + KEYBINDS_TOGGLE_GAP_X + c.SIZES["scenario_setting_info"][0])
KEYBINDS_INFO_Y_NUDGE = (KEYBINDS_BUTTON_SIZE[1] - c.SIZES["scenario_setting_info"][1]) // 2

TOGGLE_INFO_TEXT = (
    "When on, pressing this key also jumps straight to the screen its view "
    "mode implies -- Orders (or Battle, if the province is fighting) for the "
    "Orders key, Production for the Production key -- instead of only "
    "switching the map's view mode. Works independently of the Map "
    "Navigation setting (Classic/Preemptive) in Settings: it jumps whenever "
    "this is on, in either mode, and never jumps when it's off."
)

# (action, label) in screen order. Bindings belong to starting_defaults.json.
KEYBIND_ACTIONS = (
    ("FULLSCREEN", "Fullscreen"),
    ("BACK", "Back"),
    ("CLEAR_ORDERS", "Clear Orders"),
)

# Map-mode bindings (green bottom-left row).
MAP_MODE_KEYBIND_ACTIONS = (
    ("MAP_TERRAIN", "Terrain"),
    ("MAP_POLITICAL", "Political"),
    ("MAP_RELATIONS", "Relations"),
    ("MAP_CORES", "Cores"),
    ("MAP_FACTIONS", "Factions"),
)

# Map-view bindings (red bottom-left row plus Names toggle).
MAP_VIEW_KEYBIND_ACTIONS = (
    ("VIEW_RESOURCES", "Resources"),
    ("VIEW_BLANK", "Blank"),
    ("ORDERS", "Orders"),
    ("ECONOMY", "Production"),
    ("TOGGLE_NAMES", "Names"),
)

# Map-camera bindings sit together below the mouse clicks.
MAP_PANNING_KEYBIND_ACTIONS = (
    ("PAN_LEFT", "Pan Left"),
    ("PAN_RIGHT", "Pan Right"),
    ("PAN_UP", "Pan Up"),
    ("PAN_DOWN", "Pan Down"),
)

# Keyboard mouse clicks head the left column.
MOUSE_CLICK_KEYBIND_ACTIONS = (
    ("MOUSE_LEFT_CLICK", "Left Click"),
    ("MOUSE_MIDDLE_CLICK", "Middle Click"),
    ("MOUSE_RIGHT_CLICK", "Right Click"),
)

# Unit command-row actions occupy the lower center column.
UNIT_KEYBIND_ACTIONS = (
    ("UNIT_CONVERT", "Convert"),
    ("UNIT_REPAIR", "Repair"),
    ("UNIT_UPGRADE", "Upgrade"),
    ("UNIT_BOMBARD_MISSION", "Bombard/Mission"),
    ("UNIT_RENAME", "Rename"),
    ("UNIT_DISBAND", "Disband"),
)

ALL_KEYBIND_ACTIONS = (MOUSE_CLICK_KEYBIND_ACTIONS
                       + MAP_PANNING_KEYBIND_ACTIONS
                       + MAP_MODE_KEYBIND_ACTIONS
                       + MAP_VIEW_KEYBIND_ACTIONS
                       + UNIT_KEYBIND_ACTIONS
                       + KEYBIND_ACTIONS)

#: Actions that carry the "change screen with this keybind" toggle -- the two
#: that also switch the map's view mode, and so have a screen the keybind
#: could jump straight into. Back/Fullscreen don't have one.
SCREEN_TOGGLE_ACTIONS = ("ORDERS", "ECONOMY")

# Columns, left to right, each a list of (heading, actions) sections, top to bottom.
KEYBIND_COLUMNS = (
    (("Mouse Clicks", MOUSE_CLICK_KEYBIND_ACTIONS), ("Map Panning", MAP_PANNING_KEYBIND_ACTIONS)),
    (("Map Mode", MAP_MODE_KEYBIND_ACTIONS), ("Unit Actions", UNIT_KEYBIND_ACTIONS)),
    (("Map View", MAP_VIEW_KEYBIND_ACTIONS), ("Other Keybinds", KEYBIND_ACTIONS)),
)


def _binding_sections():
    """Yield (x, y of the first row, heading, actions) for every section."""
    widths = [
        KEYBINDS_COLUMN_WIDTH + (KEYBINDS_EXTRA_WIDTH
                                 if any(action in SCREEN_TOGGLE_ACTIONS
                                        for _heading, actions in sections
                                        for action, _label in actions)
                                 else 0)
        for sections in KEYBIND_COLUMNS
    ]
    group_width = sum(widths) + (len(KEYBIND_COLUMNS) - 1) * KEYBINDS_COLUMN_GAP_X
    x = (c.SCREEN_WIDTH - group_width) // 2
    for width, sections in zip(widths, KEYBIND_COLUMNS):
        y = KEYBINDS_ROW_START_Y
        for heading, actions in sections:
            yield x, y, heading, actions
            y += len(actions) * KEYBINDS_ROW_GAP_Y + KEYBINDS_SECTION_GAP_Y
        x += width + KEYBINDS_COLUMN_GAP_X


def keybind_conflicts(keybinds):
    """Return every shared key and its user-facing actions, without rejecting it."""
    by_key = {}
    defaults = default_keybinds()
    for action, label in ALL_KEYBIND_ACTIONS:
        key = keybinds.get(action, defaults[action])
        if key is not None:
            by_key.setdefault(key, []).append(label)
    return [(key, labels) for key, labels in by_key.items() if len(labels) > 1]


class Keybinds(Screen):
    """Settings sub-screen: every rebindable key, moved out of Settings itself
    so that screen doesn't have to grow a row per action."""

    preview = False
    back_state = "SETTINGS"
    title = "Keybinds"
    # The player can assign a function key.
    captures_function_keys = True

    def __init__(self, controller, *, preview=False):
        super().__init__()
        self.controller = controller
        self.preview = preview
        self.bg_color = (40, 40, 40)
        self.listening_for = None
        self.refresh_ui()

    def start_listening(self, action):
        self.listening_for = action
        self.refresh_ui()

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen)]

        for x, y, _heading, actions in _binding_sections():
            self._add_binding_column(actions, x, y)

        self.elements.append(
            Button("centered", KEYBINDS_RESET_Y, "medium", "red", "Reset to Defaults", self.reset_defaults)
        )

    def _add_binding_column(self, actions, x, y):
        """Build one section's keybind rows from the canonical action list."""
        toggle_x = x + KEYBINDS_COLUMN_WIDTH + KEYBINDS_TOGGLE_GAP_X
        info_x = toggle_x + KEYBINDS_TOGGLE_SIZE[0] + KEYBINDS_TOGGLE_GAP_X
        for action, label in actions:
            self._add_binding_button(action, label, x, y)
            if action in SCREEN_TOGGLE_ACTIONS:
                on = getattr(self.controller, self.screen_toggle_attr(action))
                self.elements.append(
                    Button(toggle_x, y + KEYBINDS_TOGGLE_Y_NUDGE, KEYBINDS_TOGGLE_SIZE, "green" if on else "red",
                           "Change Screen\nWith This Keybind",
                           lambda a=action: self.toggle_screen_change(a),
                           font_preset="tiny")
                )
                self.elements.append(
                    make_info_button(
                        info_x, y,
                        lambda: dialogs.show_info("Change Screen With This Keybind", TOGGLE_INFO_TEXT),
                        y_offset=KEYBINDS_INFO_Y_NUDGE)
                )
            y += KEYBINDS_ROW_GAP_Y

    def _add_binding_button(self, action, label, x, y):
        """Build a button that either shows or captures one binding."""
        if self.listening_for == action:
            text = "Press any key..."
        else:
            key = self.controller.keybinds.get(action, keybind_io.default_keybind(action))
            key_name = pygame.key.name(key).upper() if key is not None else "UNASSIGNED"
            text = f"{label} Key: {key_name}"
        text_width = KEYBINDS_BUTTON_SIZE[0] - 2 * KEYBINDS_LABEL_MARGIN
        text = "\n".join(text_utils.wrap_text(text, fonts.get("small"), text_width))
        self.elements.append(
            Button(x, y, KEYBINDS_BUTTON_SIZE, "grey", text,
                   lambda a=action: self.start_listening(a), font_preset="small")
        )
        self.elements.append(
            Button(x + KEYBINDS_BUTTON_SIZE[0] + KEYBINDS_REMOVE_GAP_X,
                   y + KEYBINDS_REMOVE_Y_NUDGE, KEYBINDS_REMOVE_SIZE, "red", "x",
                   lambda a=action: self.remove_binding(a), font_preset="tiny")
        )

    def remove_binding(self, action):
        """Persist an explicitly unassigned key without affecting other bindings."""
        self.controller.keybinds[action] = None
        self.listening_for = None
        if not self.preview:
            queries.save_global_settings(self.controller)
        self.refresh_ui()

    def screen_toggle_attr(self, action):
        """Controller attribute backing `action`'s "change screen with this
        keybind" toggle -- see data.io.settings_schema."""
        return f"{action.lower()}_key_changes_screen"

    def toggle_screen_change(self, action):
        attr = self.screen_toggle_attr(action)
        setattr(self.controller, attr, not getattr(self.controller, attr))
        if not self.preview:
            queries.save_global_settings(self.controller)
        self.refresh_ui()

    def reset_defaults(self):
        self.controller.keybinds = default_keybinds()
        defaults = settings_schema.defaults()
        for action in SCREEN_TOGGLE_ACTIONS:
            attr = self.screen_toggle_attr(action)
            setattr(self.controller, attr, defaults[attr])
        if not self.preview:
            queries.save_global_settings(self.controller)
        self.refresh_ui()

    def additional_events(self, event):
        if self.listening_for and event.type == pygame.KEYDOWN:
            self.controller.keybinds[self.listening_for] = event.key
            if not self.preview:
                queries.save_global_settings(self.controller)
            self.listening_for = None
            self.refresh_ui()

    def handle_back_key(self):
        # Ignore Escape while a key is being rebound; it belongs to the capture.
        if not self.listening_for:
            self.go_back()

    def additional_draw(self, surface):
        """Label the sections and expose non-blocking duplicate-key warnings."""
        font = fonts.get("small")
        for x, y, heading, _actions in _binding_sections():
            label = font.render(heading, True, c.UI_TEXT_DIM)
            surface.blit(label, label.get_rect(
                center=(x + KEYBINDS_BUTTON_SIZE[0] // 2, y - KEYBINDS_HEADING_OFFSET_Y)))

        conflicts = keybind_conflicts(self.controller.keybinds)
        if not conflicts:
            return
        warning_font = fonts.get("tiny")
        heading = font.render("Keybind Warning", True, (255, 195, 85))
        surface.blit(heading, (KEYBINDS_WARNING_SIDE_MARGIN, KEYBINDS_WARNING_TOP_Y))
        y = KEYBINDS_WARNING_TOP_Y + heading.get_height() + 3
        max_width = c.SCREEN_WIDTH - (2 * KEYBINDS_WARNING_SIDE_MARGIN)
        for key, labels in conflicts:
            message = (f"{pygame.key.name(key).upper()} is assigned to "
                       f"{', '.join(labels)}. Both actions may trigger together.")
            for line in text_utils.wrap_text(message, warning_font, max_width):
                text = warning_font.render(line, True, (255, 220, 155))
                surface.blit(text, (KEYBINDS_WARNING_SIDE_MARGIN, y))
                y += text.get_height() + 2
