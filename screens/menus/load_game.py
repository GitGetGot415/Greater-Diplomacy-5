import os
from ui import dialogs
from ui.dialogs import pickers
from ui.dialogs import file_exchange
from data.map import history_io, load_map
from ui.widgets.content_browser import ContentBrowserScreen
from screens.game import map_launch
from screens.setup.scenario_settings import saved_scenario_settings_text
from ui.widgets.ui_elements import Button, make_back_button
from ui.sound_effects import play_ui_sound
from ui.navigation import screen_runner
from ui.rendering.standalone_background import StandaloneBackground
from data.platform import IS_WEB, LoadingSteps
from data.io import standalone_game
import data.constants as c
from data import queries

from data.map.load_map import newer_version_message


class Load_Game(ContentBrowserScreen):
    back_state = "MENU"
    title = "Load Game"
    content_label = "saves"
    ACTION_COUNT = 5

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
        self.build_browser(self.managed_dir, "No saves yet. Save a game or import a .zip archive.")
        browse_button = Button(c.SCREEN_WIDTH - 496, 24, (160, 40), "blue", "Browse...", self.browse_save,
                               font_preset="button_small")
        import_button = Button(c.SCREEN_WIDTH - 324, 24, (160, 40), "green", "Import .zip",
                               lambda: file_exchange.import_zip_to_dir(self, self.managed_dir, self.reload_entries),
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
            self.add_browser_action("Scenario Settings", self.show_scenario_settings, 1, "pink",
                                    enabled=self.selection_can_open and not self.preview, sound_kind=None)
            self.add_browser_action("Rename", lambda: self.call_selected(self.start_rename), 2, "blue")
            self.add_browser_action("Export", lambda: self.call_selected(self.export_save_zip), 3, "green")
            self.add_browser_action("Delete…", lambda: self.call_selected(self.start_delete), 4, "red")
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
        file_exchange.export_dir_as_zip(os.path.join(self.managed_dir, folder_name), f"{folder_name}.zip",
                                        game_state=self)

    def browse_save(self):
        file_exchange.open_saved_content_folder(
            self, "Select Saved Game Folder", self.managed_dir,
            lambda path: self.load_specific_save(path, play_sound=False))

    def open_history_menu(self, folder_name):
        save_dir = os.path.join(self.managed_dir, folder_name)
        # Refused here, because a click on a turn in the list already plays a sound.
        message = newer_version_message(save_dir)
        if message:
            dialogs.show_info("Update Required", message)
            return
        def read_dates():
            yield "Loading History..."
            return load_map.read_save_history_dates(save_dir)

        def show_turns(turn_dates):
            if not turn_dates:
                has_file = any(os.path.exists(os.path.join(save_dir, name))
                               for name in (history_io.GZ_NAME, history_io.PLAIN_NAME))
                dialogs.show_info("No History", "History file is empty." if has_file
                                         else "No history available for this save.")
                return

            play_ui_sound("time_select")
            turns = sorted([int(k) for k in turn_dates])
            turn_by_label = {}
            items = []
            for t in turns:
                date_str = turn_dates[str(t)]
                label = f"Turn {t}: {date_str}"
                items.append(label)
                turn_by_label[label] = t

            def on_select(label):
                self.load_specific_save(folder_name, history_turn=turn_by_label[label])

            pickers.open_listbox_selector(self, f"History: {folder_name}", "Select a past turn to load:",
                                          items, on_select)

        screen_runner.run_loading(LoadingSteps(read_dates(), 1), "Loading History...", on_done=show_turns)

    def load_specific_save(self, folder_name, history_turn=None, *, play_sound=True):
        if self.preview:
            return
        message = newer_version_message(os.path.join(self.managed_dir, folder_name))
        if message:
            dialogs.show_info("Update Required", message)
            return
        # A history row already played its selection sound.
        if history_turn is None and play_sound:
            play_ui_sound("click")
        self.selected_save_path = os.path.join(self.managed_dir, folder_name)
        self.selected_history_turn = history_turn
        self.go_to("MAP")

    def read_directory(self, directory):
        # A fresh export has no saves. Preview never reads or creates the editor's save folder.
        return ([], "") if self.preview else super().read_directory(directory)
