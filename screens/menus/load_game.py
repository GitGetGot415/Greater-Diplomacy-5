import os
import mod_loader
import modding
from ui import dialogs
from ui.dialogs import file_exchange
from data.map import history_io, save_mods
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
from data import mod_compare, queries

from data.map.load_map import load_warnings

# The most mods that each list of the Different Mods popup names, so that the popup fits on the screen.
MAX_LISTED_MODS = 8
# The most lines of the Details popup.
MAX_CHANGE_LINES = 200


def different_mods_text(different_mods):
    """Both lists of a load_map.DifferentMods, with what is different about each mod."""
    def listed(mods):
        # The mods with a difference come first, so that a long list does not hide them.
        mods = sorted(mods, key=lambda mod: mod["note"] is None)
        lines = [f"- {mod_loader.mod_names([mod])}" + (f" ({mod['note']})" if mod["note"] else "") for mod in mods[:MAX_LISTED_MODS]]
        if len(mods) > MAX_LISTED_MODS:
            lines.append(f"...and {len(mods) - MAX_LISTED_MODS} more")
        return "\n".join(lines or ["- None"])

    return (f"Mods in this save:\n{listed(different_mods.saved)}\n\nMods that are on now:\n{listed(different_mods.active)}\n\n"
            "Load keeps the mods that are on now. Use Save's Mods turns on the mods of this save and turns off your other mods "
            "that change the game. This also affects your other games.")


def changes_text(mods):
    """What is different in the game now, compared with the mods of a save. The popup scrolls, but it draws every line."""
    now = [mod for mod in mod_loader.active_mods() if not mod.cosmetic]
    lines = []
    for heading, differences in mod_compare.differences(mods, now).items():
        lines += ["", heading, *(f"- {line}" for line in differences)]
    if not lines:
        return "No numbers are different."
    if len(lines) > MAX_CHANGE_LINES:
        lines = [*lines[:MAX_CHANGE_LINES], "", f"...and {len(lines) - MAX_CHANGE_LINES} more lines"]
    return "\n".join(["Each line shows the value with the mods of this save, and then the value now. Scenario settings can still change these values.", *lines])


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
        path = os.path.join(self.managed_dir, folder_name)
        mods = save_mods.copy_names(path)
        if not mods:
            file_exchange.export_dir_as_zip(path, folder_name, c.SAVE_ARCHIVE_EXTENSIONS, game_state=self)
            return

        def export(include):
            if include is not None:
                file_exchange.export_dir_as_zip(path, folder_name, c.SAVE_ARCHIVE_EXTENSIONS, game_state=self,
                                                leave_out=() if include else (save_mods.COPIES_DIR,))

        dialogs.ask_yes_no("Include Mods", f"This save has copies of its mods: {mod_loader.mod_names([{'id': name} for name in mods])}.\n\n"
                           "Include them, so that other players can use them?",
                           export, yes_label="Include", no_label="Leave Out", back_label="Cancel")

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

        def load():
            self.selected_save_path = os.path.join(self.managed_dir, folder_name)
            self.selected_history_turn = history_turn
            self.go_to("MAP")

        def check_mods():
            if different_mods:
                self.ask_about_mods(different_mods, load)
            else:
                load()

        newer_version, different_mods = load_warnings(os.path.join(self.managed_dir, folder_name))
        map_launch.ask_about_newer_version(newer_version, "Save", check_mods)

    def ask_about_mods(self, different_mods, load):
        """Ask which mods to play a save with, and then call load()."""
        mods = different_mods.mods

        def show_details():
            dialogs.show_info("Changes", changes_text(mods), lambda: self.ask_about_mods(different_mods, load), align="left")

        def use_save_mods():
            file_exchange.confirm_mods([mod for mod in mods if not save_mods.is_installed(mod)], turn_on)

        def turn_on():
            try:
                waiting = save_mods.use_mods(mods)
            except (OSError, modding.ModError) as error:
                dialogs.show_error("Could Not Use the Mods", str(error))
                return
            if waiting:
                dialogs.show_info("Restart the Game", f"These mods change after a restart: {', '.join(waiting)}.\n\n"
                                  "Restart the game, and then load this save again.")
            else:
                load()

        available = mods is not None
        dialogs.ask_choice("Different Mods", different_mods_text(different_mods),
                           (dialogs.Choice("Load", load, "green"), dialogs.Choice("Use Save's Mods", use_save_mods, "purple", available),
                            dialogs.Choice("Details", show_details, "blue", available), dialogs.Choice("Cancel", None, "red")), align="left")

    def read_directory(self, directory):
        # A fresh export has no saves. Preview never reads or creates the editor's save folder.
        return ([], "") if self.preview else super().read_directory(directory)
