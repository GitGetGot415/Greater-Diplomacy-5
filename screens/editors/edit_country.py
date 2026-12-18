# screens/editors/edit_country.py
import pygame
import unicodedata
from ui.navigation.screen import Screen
from ui.widgets.ui_elements import TextField, Button
from ui.widgets import ui_elements
from ui.rendering.font_manager import fonts
import data.constants as c
from data import queries
from ui import dialogs
from ui.dialogs import file_exchange, pickers
from data.io.country_io import DEFAULT_NATION_COLOR
from ui.rendering import country_names



# ==========================================
# LAYOUT
# ==========================================

# --- Editor UI Placement ---
EDIT_COUNTRY_UI_X1 = 50
EDIT_COUNTRY_UI_X2 = 450
EDIT_COUNTRY_UI_X3 = 850

# https://smilebasic.com/en/e-manual/manual28/
EDITOR_COLOR_PALETTE = [
    c.COLOR_BLACK,            # Black
    (32,32,32),         # Very Dark Grey
    (64,64,64),         # Dark Grey
    (96,96,96),         # Darkish Grey
    (128,128,128),      # Grey
    (196,196,196),      # Light Grey
    (220,220,220),      # Very Light Grey
    c.COLOR_WHITE,      # White
    
    (255,96,96),        # Light Red
    (255,200,20),       # Light Orange
    (255,255,128),      # Light Yellow
    (96,255,128),       # Lime
    (128,255,255),      # Light Indigo
    (64,64,255),        # Light Blue
    (200,64,255),       # Light Purple
    (255,128,255),      # Light Pink

    (255,0,0),          # Red
    (255,160,16),       # Orange
    (255,255,32),       # Yellow
    (0,192,0),          # Green
    (80,200,255),       # Indigo
    (0,0,255),          # Blue
    (160,32,255),       # Purple
    (255,96,208),       # Pink
    
    (196,0,0),          # Dark Red
    (200,120,12),       # Dark Orange
    (200,200,0),        # Dark Yellow
    (0,128,0),          # Dark Green
    (60,160,200),       # Dark Indigo
    (0,0,196),          # Dark Blue
    (120,16,200),       # Dark Purple
    (200,80,160),       # Dark Pink

    # (160,128,96),       # Oak Tree
    # (255,208,160),      # White Skin

    (128,0,0),          # Very Dark Red
    (160,80,10),        # Brown
    (128,128,0),        # Very Dark Yellow
    (0,64,0),           # Very Dark Green
    (32,128,160),       # Very Dark Indigo
    (0,0,128),          # Very Dark Blue
    (80,12,160),        # Very Dark Purple
    (160,60,120),       # Very Dark Pink

    # (128,0,128),        # Austria-Hungary
]

EDIT_COUNTRY_TITLE_X = 600
EDIT_COUNTRY_TITLE_Y = 20
EDIT_COUNTRY_ID_DISPLAY_X = c.SCREEN_WIDTH - 250
EDIT_COUNTRY_ID_DISPLAY_Y = c.SCREEN_HEIGHT - 40

EDIT_COUNTRY_SWITCH_BTN_X = 350
EDIT_COUNTRY_SWITCH_BTN_Y = 20
EDIT_COUNTRY_CANCEL_POS = (20, 20)
EDIT_COUNTRY_SAVE_POS = (140, 20)
EDIT_COUNTRY_ICON_STEP_X = 50
EDIT_COUNTRY_ICON_LABEL_GAP = 3
EDIT_COUNTRY_IMAGE_ACTION_GAP = 10
EDIT_COUNTRY_FLAG_PICKER_TILE_HEIGHT = 120
EDIT_COUNTRY_FLAG_ROW_Y = 400
EDIT_COUNTRY_PORTRAIT_ROW_Y = 520
EDIT_COUNTRY_TOOLS_ROW_Y = 375
EDIT_COUNTRY_UNDO_ROW_Y = 425
EDIT_COUNTRY_MAP_COLOR_POS = (EDIT_COUNTRY_UI_X3 + 100, 600)
EDIT_COUNTRY_RESET_COLOR_POS = (c.SCREEN_WIDTH - 330, 550)
EDIT_COUNTRY_COLOR_BUTTON_FONT_SIZE = 19
EDIT_COUNTRY_SWATCH_START_Y = 150
EDIT_COUNTRY_SWATCH_STEP = 45
EDIT_COUNTRY_SWATCH_COLUMNS = 8
EDIT_COUNTRY_PALETTE_PANEL_RECT = pygame.Rect(EDIT_COUNTRY_UI_X3 - 10, 100, 375, 375)
EDIT_COUNTRY_PALETTE_PANEL_COLORS = ((133, 91, 55), (72, 44, 29))
EDIT_COUNTRY_PALETTE_FRAME_COLOR = (192, 192, 192)
EDIT_COUNTRY_PALETTE_FRAME_WIDTH = 4
EDIT_COUNTRY_PALETTE_BORDER_WIDTH = 2
EDIT_COUNTRY_SIDE_TOOL_OFFSET_X = 225
EDIT_COUNTRY_NULL_COLOR_Y = EDIT_COUNTRY_TOOLS_ROW_Y + 45
EDIT_COUNTRY_SELECTED_COLOR_Y = EDIT_COUNTRY_TOOLS_ROW_Y + 20

input_box_x = EDIT_COUNTRY_UI_X1
second_right_ui_x = EDIT_COUNTRY_UI_X2
right_ui_x = EDIT_COUNTRY_UI_X3

# Identity text fields in display order.
EDIT_COUNTRY_FIELDS = (
    ("COUNTRY_NAME", "Country Name:"),
    ("ADJECTIVE", "Adjective:"),
    ("NAME", "Leader Name:"),
    ("TITLE", "Leader Title:"),
)
EDIT_COUNTRY_FIELDS_TOP_Y = 490
EDIT_COUNTRY_FIELD_STEP_Y = 60
EDIT_COUNTRY_FIELD_SIZE = (300, 40)
EDIT_COUNTRY_FIELD_LABEL_GAP = 20


def _field_text(key):
    """Exposes one identity field's text as an ordinary screen attribute."""
    return property(lambda screen: screen.fields[key].text,
                    lambda screen, text: setattr(screen.fields[key], "text", text))


def render_edit_country_buttons(edit_screen):
    """Renders the buttons for the Edit Country Screen."""
    icons = ui_elements.UI_ICONS
    edit_screen.elements = []

    edit_screen.btn_cancel = Button(*EDIT_COUNTRY_CANCEL_POS, "small", "red", "Cancel", edit_screen.exit_screen, sound_kind="back")

    # save_and_exit is the only place this screen writes anything back, so
    # taking it away is the whole of read-only: drawing on the canvas still
    # works and is discarded on the way out, which is what Cancel already does.
    if edit_screen.can_edit:
        edit_screen.btn_save = Button(*EDIT_COUNTRY_SAVE_POS, "medium", "green", "Save Changes", edit_screen.save_and_exit)
    else:
        edit_screen.btn_save = Button(*EDIT_COUNTRY_SAVE_POS, "medium", "grey", "Spectator: Read Only", lambda: None)

    # Switch country graphics configuration handler
    edit_screen.btn_switch_appearance = Button(
        EDIT_COUNTRY_SWITCH_BTN_X,
        EDIT_COUNTRY_SWITCH_BTN_Y,
        "medium", "orange", "Switch Appearance",
        edit_screen.open_switch_appearance_menu
    )

    # Both image rows use the same Export, Import, Set, and Reset controls.
    for column_x, row_y, kind, attr in ((EDIT_COUNTRY_UI_X1, EDIT_COUNTRY_FLAG_ROW_Y, "flag", "flag"),
                                        (EDIT_COUNTRY_UI_X2, EDIT_COUNTRY_PORTRAIT_ROW_Y, "portrait", "port")):
        label = kind.capitalize()
        setattr(edit_screen, "btn_exp_" + attr, Button(
            column_x, row_y, "small_square", "blue", "Export " + label,
            getattr(edit_screen, "export_" + kind), image=icons.get("export"), show_text=False, font_preset="tiny"))
        setattr(edit_screen, "btn_imp_" + attr, Button(
            column_x + EDIT_COUNTRY_ICON_STEP_X, row_y, "small_square", "green", "Import " + label,
            getattr(edit_screen, "import_" + kind), image=icons.get("import"), show_text=False, font_preset="tiny"))
        set_button = Button(column_x + 2 * EDIT_COUNTRY_ICON_STEP_X, row_y, "small", "orange", "Set",
                            lambda k=kind: edit_screen.choose_library_image(k))
        setattr(edit_screen, "btn_set_" + attr, set_button)
        setattr(edit_screen, "btn_reset_" + attr, Button(
            set_button.rect.right + EDIT_COUNTRY_IMAGE_ACTION_GAP, row_y, "small", "red", "Reset",
            lambda k=kind: edit_screen.trigger_reset(k.upper())))

    edit_screen.btn_reset_map_color = Button(*EDIT_COUNTRY_RESET_COLOR_POS, "small", "red", "Reset Color", edit_screen.reset_map_color, font_size=EDIT_COUNTRY_COLOR_BUTTON_FONT_SIZE)

    edit_screen.elements.extend([
        edit_screen.btn_cancel, edit_screen.btn_save, edit_screen.btn_switch_appearance,
        edit_screen.btn_exp_flag, edit_screen.btn_imp_flag, edit_screen.btn_set_flag, edit_screen.btn_reset_flag,
        edit_screen.btn_exp_port, edit_screen.btn_imp_port, edit_screen.btn_set_port, edit_screen.btn_reset_port,
        edit_screen.btn_reset_map_color
    ])

    for i, color in enumerate(edit_screen.palette):
        x = EDIT_COUNTRY_UI_X3 + (i % EDIT_COUNTRY_SWATCH_COLUMNS) * EDIT_COUNTRY_SWATCH_STEP
        y = EDIT_COUNTRY_SWATCH_START_Y + (i // EDIT_COUNTRY_SWATCH_COLUMNS) * EDIT_COUNTRY_SWATCH_STEP
        btn = Button(x, y, "small_square", "grey", "", lambda c_val=color: edit_screen.set_color(c_val), show_text=False)
        btn.set_colors(color)
        btn.shading = False
        edit_screen.elements.append(btn)

    # Drawing tools are a one-of-three picker; the active tool shows blue
    for slot, (tool, label, icon_name) in enumerate((("PICKER", "Color Picker", "color_picker"),
                                                    ("BRUSH", "Brush", "brush"),
                                                    ("FILL", "Fill", "paint"))):
        edit_screen.elements.append(
            Button(EDIT_COUNTRY_UI_X3 + slot * EDIT_COUNTRY_ICON_STEP_X, EDIT_COUNTRY_TOOLS_ROW_Y, "small_square",
                   "blue" if edit_screen.draw_mode == tool else "grey", label,
                   lambda t=tool: edit_screen.set_tool(t), image=icons.get(icon_name), show_text=False)
        )

    for slot, (label, callback) in enumerate((("Undo", edit_screen.undo), ("Redo", edit_screen.redo))):
        button = Button(EDIT_COUNTRY_UI_X3 + slot * EDIT_COUNTRY_ICON_STEP_X, EDIT_COUNTRY_UNDO_ROW_Y, "small_square", "grey", label, callback)
        button.fit_text = button.fit_single_line = True
        edit_screen.elements.append(button)

    side_tool_x = EDIT_COUNTRY_UI_X3 + EDIT_COUNTRY_SIDE_TOOL_OFFSET_X
    edit_screen.elements.extend([
        Button(*EDIT_COUNTRY_MAP_COLOR_POS, "small", "orange", "Map Color", edit_screen.pick_map_color, font_size=EDIT_COUNTRY_COLOR_BUTTON_FONT_SIZE),
        Button(side_tool_x, EDIT_COUNTRY_TOOLS_ROW_Y, "small_square", "light_grey", "Brush Color", edit_screen.pick_custom_brush_color, image=icons.get("colors"), show_text=False),
        Button(side_tool_x, EDIT_COUNTRY_NULL_COLOR_Y, "small_square", "light_grey", "Null Color", lambda: edit_screen.set_color((0, 0, 0, 0)), image=icons.get("red_line"), show_text=False)
    ])
    edit_screen.elements.extend(edit_screen.fields.values())

class Edit_Country_Screen(Screen):

    back_state = "MAP"

    country_name = _field_text("COUNTRY_NAME")
    adjective = _field_text("ADJECTIVE")
    leader_name = _field_text("NAME")
    leader_title = _field_text("TITLE")

    def __init__(self):
        super().__init__()
        self.bg_color = (30, 30, 40)
        self.map_screen = None
        self.editing_country = None
        
        # Dimensions
        self.flag_size = c.FLAG_SIZE
        self.portrait_size = c.PORTRAIT_SIZE
        
        # Scaled drawing constraints
        self.flag_scale = 6
        self.portrait_scale = 6

        self.flag_rect = pygame.Rect(input_box_x, 150, self.flag_size[0] * self.flag_scale, self.flag_size[1] * self.flag_scale)
        self.portrait_rect = pygame.Rect(second_right_ui_x, 150, self.portrait_size[0] * self.portrait_scale, self.portrait_size[1] * self.portrait_scale)
        
        self.flag_surf = pygame.Surface(self.flag_size, pygame.SRCALPHA)
        self.portrait_surf = pygame.Surface(self.portrait_size, pygame.SRCALPHA)
        self.flag_surf.fill((255, 255, 255, 255))
        self.portrait_surf.fill((255, 255, 255, 255))
        
        # Editor State
        self.active_color = c.COLOR_BLACK
        self.draw_mode = "BRUSH" # Can be "BRUSH" or "FILL"
        self.fields = {key: TextField(input_box_x, EDIT_COUNTRY_FIELDS_TOP_Y + row * EDIT_COUNTRY_FIELD_STEP_Y, *EDIT_COUNTRY_FIELD_SIZE,
                                      max_length=c.COUNTRY_NAME_MAX_LENGTH, pad_x=10)
                       for row, (key, _label) in enumerate(EDIT_COUNTRY_FIELDS)}

        self.is_drawing = False
        self.history = []
        self.history_index = -1

        self.new_map_color = list(DEFAULT_NATION_COLOR)

        # Original state trackers for unsaved changes popup
        self.orig_country_name = ""
        self.orig_adjective = ""
        self.orig_leader_name = ""
        self.orig_leader_title = ""
        self.orig_map_color = list(DEFAULT_NATION_COLOR)
        
        self.palette = EDITOR_COLOR_PALETTE
        self.palette_background = pygame.Surface(EDIT_COUNTRY_PALETTE_PANEL_RECT.size)
        palette_rect = self.palette_background.get_rect()
        ui_elements.draw_color_gradient(self.palette_background, palette_rect, EDIT_COUNTRY_PALETTE_PANEL_COLORS, stepped=False)
        frame_rect = palette_rect.inflate(-2 * EDIT_COUNTRY_PALETTE_BORDER_WIDTH, -2 * EDIT_COUNTRY_PALETTE_BORDER_WIDTH)
        inner_border_rect = frame_rect.inflate(-2 * EDIT_COUNTRY_PALETTE_FRAME_WIDTH, -2 * EDIT_COUNTRY_PALETTE_FRAME_WIDTH)
        pygame.draw.rect(self.palette_background, c.COLOR_BLACK, palette_rect, EDIT_COUNTRY_PALETTE_BORDER_WIDTH)
        pygame.draw.rect(self.palette_background, EDIT_COUNTRY_PALETTE_FRAME_COLOR, frame_rect, EDIT_COUNTRY_PALETTE_FRAME_WIDTH)
        pygame.draw.rect(self.palette_background, c.COLOR_BLACK, inner_border_rect, EDIT_COUNTRY_PALETTE_BORDER_WIDTH)

    def on_enter(self, app, previous):
        self.back_state = "PUPPETS" if previous is not None and previous is app.states.get("PUPPETS") else "MAP"
        self.start_editor(app.states["MAP"])

    def start_editor(self, map_ref):
        self.map_screen = map_ref
        
        # Uses the explicit editing_country flag set by the map screen
        self.editing_country = getattr(self.map_screen, "editing_country", self.map_screen.session.player_country)
        
        # Load existing data
        p_data = self.map_screen.world.nation_data[self.editing_country]
        self.country_name = p_data.get("name", self.editing_country)
        self.adjective = p_data.get("adjective", "")
        self.leader_name = p_data.get("leader_name", "")
        self.leader_title = p_data.get("leader_title", "")
        self.new_map_color = list(p_data.get("color", DEFAULT_NATION_COLOR))

        # Track the original baseline to check for unsaved changes on exit
        self.orig_country_name = self.country_name
        self.orig_adjective = self.adjective
        self.orig_leader_name = self.leader_name
        self.orig_leader_title = self.leader_title
        self.orig_map_color = list(self.new_map_color)

        # Added .copy() here to protect the global image cache from being mutated by the brush tools!
        self.flag_surf = queries.decode_b64_to_surf(p_data.get("flag_data", "DEFAULT"), self.flag_size, is_portrait=False, country_name=self.editing_country).copy()
        self.portrait_surf = queries.decode_b64_to_surf(p_data.get("portrait_data", "DEFAULT"), self.portrait_size, is_portrait=True, country_name=self.editing_country).copy()
            
        # Initialize History
        self.history = [(self.flag_surf.copy(), self.portrait_surf.copy())]
        self.history_index = 0
            
        self.refresh_ui()

    def has_unsaved_changes(self):
        if self.history_index > 0: return True
        if self.country_name != self.orig_country_name: return True
        if self.adjective != self.orig_adjective: return True
        if self.leader_name != self.orig_leader_name: return True
        if self.leader_title != self.orig_leader_title: return True
        if self.new_map_color != self.orig_map_color: return True
        return False

    def pick_map_color(self):
        """Opens a native color picker to select the country's map color."""
        def on_confirm(color):
            self.new_map_color = list(color)
        pickers.open_color_picker(self, "Choose Map Color", tuple(self.new_map_color), on_confirm)

    def pick_custom_brush_color(self):
        """Opens a native color picker to select a custom drawing color."""
        def on_confirm(color):
            # Re-append the full opacity alpha channel (255) to the returned RGB tuple
            self.active_color = tuple(color) + (255,)
        # Slice to [:3] so we only pass RGB to the picker, dropping the Alpha
        pickers.open_color_picker(self, "Choose Brush Color", tuple(self.active_color)[:3], on_confirm)

    def _export_image(self, surf, suffix, fallback_name):
        """Export a flag or portrait to the player's chosen PNG destination."""
        safe_name = "".join(ch for ch in self.country_name if ch.isalnum() or ch in " _-") or fallback_name
        file_exchange.export_file(f"{safe_name}_{suffix}.png", lambda path: pygame.image.save(surf, path),
                                   game_state=self)

    def export_flag(self):
        self._export_image(self.flag_surf, "flag", "Flag")

    def export_portrait(self):
        self._export_image(self.portrait_surf, "portrait", "Portrait")

    def import_flag(self):
        self._import_image("flag", c.FLAGS_DIR)

    def import_portrait(self):
        self._import_image("portrait", c.PORTRAITS_DIR)

    def _import_image(self, kind, directory):
        pickers.open_file_browser(self, f"Select {kind.title()} Image", directory,
                                  extensions=[".png", ".jpg", ".jpeg", ".bmp"],
                                  on_result=lambda path: self._apply_image(path, kind, from_library=False))

    def choose_library_image(self, kind):
        directory = c.FLAGS_DIR if kind == "flag" else c.PORTRAITS_DIR
        tile_height = EDIT_COUNTRY_FLAG_PICKER_TILE_HEIGHT if kind == "flag" else None
        pickers.open_asset_image_picker(self, f"Set {kind.title()}", directory,
                                       lambda path: self._apply_image(path, kind, from_library=True), tile_height=tile_height)

    def _apply_image(self, path, kind, *, from_library):
        if not path:
            return
        label = kind.title()
        try:
            image = pygame.image.load(path)
            # Library PNGs keep the transparency shown in their thumbnails.
            image = image.convert_alpha() if from_library else image.convert()
            image = pygame.transform.scale(image, getattr(self, f"{kind}_size"))
        except (pygame.error, OSError):
            self.map_screen.show_feedback(f"{label} {'selection' if from_library else 'import'} failed.")
            return
        setattr(self, f"{kind}_surf", image)
        self.save_state()
        self.map_screen.show_feedback(f"{label} {'set' if from_library else 'imported'}.")

    def refresh_ui(self):
        render_edit_country_buttons(self)

    def set_color(self, color):
        self.active_color = color

    def set_tool(self, tool):
        self.draw_mode = tool            
        self.refresh_ui()

    def save_state(self):
        """Saves the current drawing for undo/redo."""
        # Cut off any redo history if we make a new action
        self.history = self.history[:self.history_index + 1]
        self.history.append((self.flag_surf.copy(), self.portrait_surf.copy()))
        if len(self.history) > 30: # Limit history to 30 steps
            self.history.pop(0)
        else:
            self.history_index += 1
            
    def undo(self):
        if self.history_index > 0:
            self.history_index -= 1
            self.flag_surf = self.history[self.history_index][0].copy()
            self.portrait_surf = self.history[self.history_index][1].copy()

    def redo(self):
        if self.history_index < len(self.history) - 1:
            self.history_index += 1
            self.flag_surf = self.history[self.history_index][0].copy()
            self.portrait_surf = self.history[self.history_index][1].copy()

    def trigger_reset(self, target_type):
        """Asks before resetting "FLAG" or "PORTRAIT" to its default."""
        name = target_type.title()
        dialogs.ask_yes_no(f"Reset {name}", f"Reset {name} to Default?",
                           lambda confirmed: self.confirm_reset(target_type) if confirmed else None)

    def reset_map_color(self):
        """Resets the map color to the original value stored upon entering the editor."""
        self.new_map_color = list(self.orig_map_color)
        self.map_screen.show_feedback("Map color reset to default.")
        self.save_state()

    def confirm_reset(self, target_type):
        if target_type == "FLAG":
            self.flag_surf = queries.decode_b64_to_surf("DEFAULT", self.flag_size, is_portrait=False, country_name=self.editing_country)
        elif target_type == "PORTRAIT":
            self.portrait_surf = queries.decode_b64_to_surf("DEFAULT", self.portrait_size, is_portrait=True, country_name=self.editing_country)

        self.map_screen.show_feedback(f"{target_type.capitalize()} reset to default.")
        self.save_state()

    def open_switch_appearance_menu(self):
        """Opens a floating Tkinter tree configuration list to copy assets from another nation."""
        items = [n for n in sorted(list(self.map_screen.world.nation_data.keys()), key=lambda k: unicodedata.normalize('NFKD', k).encode('ascii', 'ignore').decode('utf-8').lower()) if n not in c.UNPLAYABLE_NATIONS]
        def cb(chosen_country):
            src_data = self.map_screen.world.nation_data[chosen_country]
            self.country_name = src_data.get("name", chosen_country)
            self.adjective = src_data.get("adjective", "")
            self.leader_name = src_data.get("leader_name", "")
            self.leader_title = src_data.get("leader_title", "")
            self.new_map_color = list(src_data.get("color", DEFAULT_NATION_COLOR))
            
            self.flag_surf = queries.decode_b64_to_surf(src_data.get("flag_data", "DEFAULT"), self.flag_size, is_portrait=False, country_name=chosen_country)
            self.portrait_surf = queries.decode_b64_to_surf(src_data.get("portrait_data", "DEFAULT"), self.portrait_size, is_portrait=True, country_name=chosen_country)
            
            self.save_state()
            self.map_screen.show_feedback("Appearance copied from " + queries.get_country_display_name(
                chosen_country, self.map_screen.world.nation_data) + "!")
        pickers.open_listbox_selector(
            self, "Switch Appearance Profile", "Select Target Country look:",
            queries.country_picker_items(items, self.map_screen.world.nation_data), cb)

    @property
    def can_edit(self):
        """Whether this viewer may commit changes to the country's appearance.

        A spectator has always been able to edit anyone's identity outright.
        The switch exists so a host can hand out the view without the power;
        it defaults to True, so nothing anybody could do yesterday stops.
        """
        if self.map_screen and self.map_screen.session.player_country == "Spectator":
            return c.SPECTATOR_CAN_EDIT_APPEARANCE
        return not self.map_screen or queries.realtime_turn_open(self.map_screen)

    def save_and_exit(self):
        if not self.can_edit:
            return
        if (self.map_screen.session.is_realtime
                and self.editing_country != self.map_screen.session.player_country):
            controller = self.map_screen.world.nation_data.get(self.map_screen.session.player_country, {})
            subject = self.map_screen.world.nation_data.get(self.editing_country, {})
            if (self.editing_country not in controller.get("puppets", [])
                    or subject.get("puppet_type") != c.PUPPET_TYPE_INTEGRATED):
                self.map_screen.show_feedback("Only your integrated subjects may be edited in real-time multiplayer.")
                return
        p_data = self.map_screen.world.nation_data[self.editing_country]
        queries.apply_country_appearance(self.map_screen.world.nation_data, self.editing_country, {
            "name": self.country_name, "adjective": self.adjective,
            "leader_name": self.leader_name, "leader_title": self.leader_title,
            "flag_data": queries.encode_surf_to_b64(self.flag_surf),
            "portrait_data": queries.encode_surf_to_b64(self.portrait_surf)})

        # Scrub it immediately to keep RAM clean
        queries.scrub_default_images({self.editing_country: p_data})
        
        # Refresh Country Name Cache
        country_names.clear_country_name_cache(self.map_screen)
        
        # COLOR SAVE LOGIC
        old_color = p_data.get("color")
        if list(old_color) != list(self.new_map_color):
            queries.apply_country_appearance(self.map_screen.world.nation_data, self.editing_country,
                                             {"color": self.new_map_color})
            
            # Update the quick-lookup dict in the map screen
            self.map_screen.nation_colors[self.editing_country] = tuple(self.new_map_color)
            
            # Trigger full map re-renders so the new color shows up instantly!
            self.map_screen.refresh_map_layers("political", "cores")

        # Both multiplayer hosts validate this narrow appearance draft.
        if (self.map_screen.session.is_networked
                and self.editing_country != self.map_screen.session.player_country):
            self.map_screen.session.pending_subject_appearances[self.editing_country] = queries.country_appearance_draft(p_data)
        
        self.map_screen.show_feedback("Country data saved.")
        self.finish_exit()

    def execute_draw(self, mx, my, is_click):
        """Handles applying the brush or fill onto the proper surface"""
        def apply(surf, rect, scale):
            rel_x = (mx - rect.x) // scale
            rel_y = (my - rect.y) // scale
            
            if 0 <= rel_x < surf.get_width() and 0 <= rel_y < surf.get_height():
                if self.draw_mode == "BRUSH":
                    surf.set_at((rel_x, rel_y), self.active_color)
                elif self.draw_mode == "FILL" and is_click:
                    # Fast DFS Flood Fill
                    target_color = surf.get_at((rel_x, rel_y))
                    if target_color == self.active_color: 
                        return
                    
                    w, h = surf.get_size()
                    stack = [(rel_x, rel_y)]
                    
                    while stack:
                        x, y = stack.pop()
                        if surf.get_at((x, y)) == target_color:
                            surf.set_at((x, y), self.active_color)
                            if x > 0: stack.append((x - 1, y))
                            if x < w - 1: stack.append((x + 1, y))
                            if y > 0: stack.append((x, y - 1))
                            if y < h - 1: stack.append((x, y + 1))
                            
                elif self.draw_mode == "PICKER" and is_click:
                    self.active_color = surf.get_at((rel_x, rel_y))
                    self.draw_mode = "BRUSH" # Auto-revert back to the brush after picking
                    self.refresh_ui()

        if self.flag_rect.collidepoint(mx, my):
            apply(self.flag_surf, self.flag_rect, self.flag_scale)
        elif self.portrait_rect.collidepoint(mx, my):
            apply(self.portrait_surf, self.portrait_rect, self.portrait_scale)

    @property
    def listening_for(self):
        return any(field.active for field in self.fields.values())

    def handle_events(self, events):
        # Undo and redo go to the canvases and never reach a focused text field.
        for event in events:
            if event.type == pygame.KEYDOWN and pygame.key.get_mods() & (pygame.KMOD_CTRL | pygame.KMOD_GUI):
                if event.key == pygame.K_z:
                    self.undo()
                    continue
                if event.key == pygame.K_y:
                    self.redo()
                    continue
            super().handle_events([event])

    def additional_events(self, event):
        # 1. Fire a drawing execute on click
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            mx, my = event.pos
            if self.flag_rect.collidepoint(mx, my) or self.portrait_rect.collidepoint(mx, my):
                self.is_drawing = True
            self.execute_draw(mx, my, is_click=True)
            
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            if self.is_drawing:
                self.is_drawing = False
                self.save_state()

        # 2. Continuous Drawing Logic (Dragging)
        elif event.type == pygame.MOUSEMOTION and pygame.mouse.get_pressed()[0]:
            mx, my = event.pos
            self.execute_draw(mx, my, is_click=False)

    def additional_draw(self, surface):
        title_font = fonts.get("title")
        heading_font = fonts.get("heading2")
        normal_font = fonts.get("normal")

        surface.blit(title_font.render("Edit Country Identity", True, c.COLOR_WHITE), (EDIT_COUNTRY_TITLE_X, EDIT_COUNTRY_TITLE_Y))

        # Render Scaled Canvases
        scaled_flag = pygame.transform.scale(self.flag_surf, (self.flag_rect.width, self.flag_rect.height))
        scaled_portrait = pygame.transform.scale(self.portrait_surf, (self.portrait_rect.width, self.portrait_rect.height))
        
        surface.blit(scaled_flag, self.flag_rect.topleft)
        surface.blit(scaled_portrait, self.portrait_rect.topleft)
        
        # Borders around canvases
        pygame.draw.rect(surface, (200, 200, 200), self.flag_rect, 2)
        pygame.draw.rect(surface, (200, 200, 200), self.portrait_rect, 2)

        # Labels
        surface.blit(heading_font.render("Flag (60x40)", True, c.UI_TEXT_LIGHT), (input_box_x, 110))
        surface.blit(heading_font.render("Leader Portrait (60x60)", True, c.UI_TEXT_LIGHT), (second_right_ui_x, 110))

        for label, buttons in (("Export", (self.btn_exp_flag, self.btn_exp_port)),
                               ("Import", (self.btn_imp_flag, self.btn_imp_port))):
            for button in buttons:
                button.draw_label(surface, label, midtop=(button.rect.centerx, button.rect.bottom + EDIT_COUNTRY_ICON_LABEL_GAP))
        
        surface.blit(self.palette_background, EDIT_COUNTRY_PALETTE_PANEL_RECT)
        surface.blit(heading_font.render("Color Palette", True, c.UI_TEXT_LIGHT), (right_ui_x, 110))
        
        # Render Active Color Indicator ("selected")
        color_x = c.SCREEN_WIDTH - 150
        color_y = EDIT_COUNTRY_SELECTED_COLOR_Y
        
        if self.active_color == (0, 0, 0, 0):
            # Draw a dark background and blit the red line icon over it
            pygame.draw.rect(surface, (40, 40, 40), (color_x, color_y, 60, 60))
            red_line_icon = ui_elements.UI_ICONS.get("red_line")
            if red_line_icon:
                # Scale it slightly smaller than the box so the border still looks clean
                scaled_icon = pygame.transform.scale(red_line_icon, (50, 50))
                surface.blit(scaled_icon, (color_x + 5, color_y + 5))
        else:
            pygame.draw.rect(surface, self.active_color, (color_x, color_y, 60, 60))
            
        pygame.draw.rect(surface, c.COLOR_WHITE, (color_x, color_y, 60, 60), 2)
        surface.blit(normal_font.render("Selected", True, c.UI_TEXT_LIGHT), (color_x, color_y - 20))

        # --- Map Color Preview ---
        map_color_x = c.SCREEN_WIDTH - 200
        map_color_y = 600
        surface.blit(heading_font.render("Map Color", True, c.UI_TEXT_LIGHT), (map_color_x, map_color_y - 30))
        pygame.draw.rect(surface, self.new_map_color, (map_color_x, map_color_y, 60, 40))
        pygame.draw.rect(surface, c.COLOR_WHITE, (map_color_x, map_color_y, 60, 40), 2)

        # Text field labels sit above their boxes, which draw with the other elements.
        for key, label in EDIT_COUNTRY_FIELDS:
            field_rect = self.fields[key].rect
            surface.blit(normal_font.render(label, True, c.UI_TEXT_LIGHT),
                         (field_rect.x, field_rect.y - EDIT_COUNTRY_FIELD_LABEL_GAP))

        # --- Draw Original Key Country ID block ---
        id_display_x = EDIT_COUNTRY_ID_DISPLAY_X
        id_display_y = EDIT_COUNTRY_ID_DISPLAY_Y
        id_text = f"Country ID: {self.editing_country}"
        id_surf = normal_font.render(id_text, True, c.UI_TEXT_MUTED)
        surface.blit(id_surf, (id_display_x, id_display_y))
