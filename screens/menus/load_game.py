import os
from ui import dialogs
from ui.dialogs import file_exchange
from data.map import history_io
from ui.widgets.content_browser import ContentBrowserScreen
from screens.game import map_launch, timelapse_screen
from screens.setup.scenario_settings import saved_scenario_settings_text
from ui.widgets.ui_elements import Button, make_back_button
from ui.sound_effects import play_ui_sound
from ui.rendering import timelapse
from ui.rendering.standalone_background import StandaloneBackground
from data.platform import IS_WEB
from data.io import standalone_game
import data.constants as c
from data import queries

from data.map.load_map import load_warnings


class Load_Game(ContentBrowserScreen):
    back_state = "MENU"
    title = "Load Game"
    content_label = "saves"
    ACTION_COUNT = 6
    # The app, which the timelapse uses to open Settings and Music. on_enter sets it.
    controller = None

    def __init__(self, *, standalone=None, preview=False, standalone_settings=None):
        super().__init__()
        self.is_standalone = standalone_game.IS_STANDALONE if standalone is None else standalone
        self.preview = preview
        self.standalone_background = StandaloneBackground.from_game(standalone_settings) if self.is_standalone else None
        self.bg_color = (50, 0, 50)
        self.refresh_ui()

    def draw_background(self, surface):
        if self.is_standalone:
            self.standalone_background.draw(surface)
        else:
            super().draw_background(surface)

    def on_enter(self, app, previous):
        self.controller = app
        # Refresh on entry. Frame updates use cached entries.
        self.selected_entry = None
        self.reload_entries()

    def prepare_map(self, app):
        map_launch.open_saved_map(app, self.selected_save_path,
                                  history_turn=self.selected_history_turn)
        return True

    def prepare_map_steps(self, app):
        return map_launch.open_saved_map_steps(
            app, self.selected_save_path, history_turn=self.selected_history_turn)

    @property
    def managed_dir(self):
        return c.SAVES_DIR

    def refresh_ui(self):
        self.build_browser(self.managed_dir, "No saves yet. Save a game or import a .gd5save or .zip file.")
        browse_button = Button(c.SCREEN_WIDTH - 496, 24, (160, 40), "blue", "Browse...", self.browse_save,
                               font_preset="button_small")
        import_button = Button(c.SCREEN_WIDTH - 324, 24, (160, 40), "green", "Import",
                               lambda: file_exchange.import_zip_to_dir(self, self.managed_dir, c.SAVE_ARCHIVE_EXTENSIONS, self.reload_entries),
                               font_preset="button_small")
        # A standalone game plays only its own scenario, so it cannot open saves from other folders or archives.
        browse_button.apply_state(enabled=not IS_WEB and not self.is_standalone and not self.preview)
        import_button.apply_state(enabled=not self.is_standalone and not self.preview)
        self.elements.extend([
            make_back_button(self.exit_screen),
            browse_button,
            import_button,
            Button(c.SCREEN_WIDTH - 152, 24, (128, 40), "grey", "Refresh", self.reload_entries,
                   font_preset="button_small"),
        ])
        if self.selected_entry:
            ironman_mode = self.summary_for(self.selected_entry)["ironman_mode"]
            self.add_browser_action("History", lambda: self.call_selected(self.open_history_menu), 0, "purple",
                                    enabled=self.selection_can_open and not ironman_mode, sound_kind=None)
            self.add_browser_action("Timelapse", lambda: self.call_selected(self.open_timelapse_menu), 1, "yellow",
                                    enabled=self.selection_can_open and not ironman_mode, sound_kind=None)
            settings_button = self.add_browser_action(
                "Scenario Settings", self.show_scenario_settings, 2, "pink",
                enabled=self.selection_can_open and not self.preview, sound_kind=None)
            settings_button.fit_text = True
            self.add_browser_action("Rename", lambda: self.call_selected(self.start_rename), 3, "blue")
            self.add_browser_action("Export", lambda: self.call_selected(self.export_save_zip), 4, "green")
            self.add_browser_action("Delete…", lambda: self.call_selected(self.start_delete), 5, "red")
        self.open_button = self.add_primary_action("Load Game") if self.selection_can_open else None

    def is_pinned(self, entry):
        return queries.is_autosave_name(entry.name)

    def make_content_row(self, rect, entry):
        row = super().make_content_row(rect, entry)
        if self.is_pinned(entry):
            row.set_palette("hot_pink")
        return row

    def show_scenario_settings(self):
        if not self.preview and self.selection_can_open:
            settings = self.summary_for(self.selected_entry)["scenario_settings"]
            dialogs.show_info("Scenario Settings", saved_scenario_settings_text(settings), align="left")

    def activate_selected(self):
        if self.preview:
            return
        if self.selection_can_open:
            self.call_selected(self.load_specific_save)

    def export_save_zip(self, folder_name):
        file_exchange.export_dir_as_zip(os.path.join(self.managed_dir, folder_name), folder_name,
                                        c.SAVE_ARCHIVE_EXTENSIONS, game_state=self)

    def browse_save(self):
        file_exchange.open_saved_content_folder(
            self, "Select Saved Game Folder", self.managed_dir,
            lambda path: self.load_specific_save(path, play_sound=False))

    def open_history_menu(self, folder_name):
        # The player can change the saves folder in Settings while this menu is open, so keep the full path.
        save_dir = os.path.abspath(os.path.join(self.managed_dir, folder_name))
        self.open_turn_viewer(folder_name, on_load=lambda turn: self.load_specific_save(save_dir, history_turn=turn))

    def open_timelapse_menu(self, folder_name):
        self.open_turn_viewer(folder_name)

    def open_turn_viewer(self, folder_name, on_load=None):
        """Show the recorded turns of a save. on_load receives the turn that the player chooses."""
        save_dir = os.path.join(self.managed_dir, folder_name)

        def show_empty(turn_count):
            has_file = any(os.path.exists(os.path.join(save_dir, name))
                           for name in (history_io.GZ_NAME, history_io.PLAIN_NAME))
            dialogs.show_info("No History", "A timelapse needs at least two turns." if turn_count
                              else "History file is empty." if has_file
                              else "No history available for this save.")

        timelapse_screen.open_timelapse(lambda: timelapse.saved_timelapse(save_dir), folder_name,
                                        on_load=on_load, on_empty=show_empty, controller=self.controller)

    def load_specific_save(self, folder_name, history_turn=None, *, play_sound=True):
        if self.preview:
            return
        # The History screen's button already played a sound.
        if history_turn is None and play_sound:
            play_ui_sound("click")

        def load(confirmed=True):
            if confirmed:
                self.selected_save_path = os.path.join(self.managed_dir, folder_name)
                self.selected_history_turn = history_turn
                self.go_to("MAP")

        def check_mods(confirmed=True):
            if confirmed and missing:
                dialogs.ask_yes_no("Missing Mods", f"This game used mods that are not on now: {missing}.\n\n"
                                   "The game keeps the data of these mods. Load it without them?",
                                   load, yes_label="Load", no_label="Cancel")
            else:
                load(confirmed)

        newer_version, missing = load_warnings(os.path.join(self.managed_dir, folder_name))
        if newer_version:
            dialogs.ask_yes_no("Newer Save", f"This save was made with {newer_version}. This game is {c.GAME_VERSION}.\n\n"
                               "Parts of the save can be lost or not work correctly. Load it?",
                               check_mods, yes_label="Load", no_label="Cancel")
        else:
            check_mods()

    def read_directory(self, directory):
        # A fresh export has no saves. Preview never reads or creates the editor's save folder.
        return ([], "") if self.preview else super().read_directory(directory)
