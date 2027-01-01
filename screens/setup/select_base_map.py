import os

import data.constants as c
from ui import dialogs
from ui.dialogs import file_exchange
from data.map.load_map import load_warnings
from data.platform import IS_WEB
from screens.game import map_launch
from ui.navigation.screen import ButtonMenuScreen
from ui.widgets.content_browser import ScenarioLibraryScreen
from ui.widgets.ui_elements import Button, make_back_button
from ui.sound_effects import play_ui_sound
from screens.setup import map_refresh


class Map_Editor_Menu(ButtonMenuScreen):
    back_state = "MENU"
    title = "Map Editor"
    bg_color = (40, 20, 60)

    def menu_buttons(self):
        return [
            ("New Map", "green", lambda: self.go_to("NEW_MAP")),
            ("Load Map", "blue", lambda: self.go_to("SELECT_BASE_MAP")),
        ]


class Select_Base_Map(ScenarioLibraryScreen):
    back_state = "MAP_EDITOR_MENU"
    title = "Load Map"
    content_label = "maps"
    ACTION_COUNT = 3

    # Resolve directory settings when the screen refreshes.
    CATEGORIES = {
        "CUSTOM_MAPS": ("Custom Maps", "SCENARIOS_CUSTOM_DIR"),
        "BASE_MAPS": ("Base Maps", "BASE_MAPS_DIR"),
        "OTHER_HISTORICAL": ("Historical Scenarios", "SCENARIOS_HISTORICAL_DIR"),
        "OTHER_ALTERNATE": ("Alternate Scenarios", "SCENARIOS_ALTERNATE_DIR"),
    }

    def __init__(self, *, choosing_sources=False):
        super().__init__()
        self.bg_color = (40, 20, 60)
        self.selected_save_path = None
        self.choosing_sources = choosing_sources
        self.sub_state = "BASE_MAPS" if self.choosing_sources else "CUSTOM_MAPS"
        self.sort_index = 1 if self.choosing_sources else 0
        self.refresh_ui()

    def on_enter(self, app, previous):
        # Refresh on entry. Frame updates use cached entries.
        self.sort_index = 1 if self.choosing_sources else 0
        self.set_sub_state("BASE_MAPS" if self.choosing_sources else "CUSTOM_MAPS")
        self.reload_entries()

    def get_title(self):
        return "New Map" if self.choosing_sources else self.title

    @property
    def library_mode(self):
        return self.choosing_sources

    @property
    def library_categories(self):
        return {state: source for state, source in self.CATEGORIES.items() if state != "CUSTOM_MAPS"}

    def prepare_map(self, app):
        map_launch.open_saved_map(app, self.selected_save_path, force_editor=True)
        return True

    def prepare_map_steps(self, app):
        return map_launch.open_saved_map_steps(app, self.selected_save_path, force_editor=True)

    @property
    def managed_dir(self):
        return c.SCENARIOS_CUSTOM_DIR

    def refresh_ui(self):
        _label, directory_attr = self.CATEGORIES[self.sub_state]
        directory = getattr(c, directory_attr)
        if self.choosing_sources:
            self.build_browser(directory, "No maps in this category.")
            self.elements.append(make_back_button(self.exit_screen))
            self.add_category_footer_action("Data Refresh", self.trigger_base_map_data_refresh, "purple",
                                            enabled=self.sub_state == "BASE_MAPS")
            self.open_button = self.add_primary_action("Create Map")
            return
        self.build_browser(directory, "")
        browse_button = Button(c.SCREEN_WIDTH - 496, 24, (160, 40), "blue", "Browse...", self.browse_map,
                               font_preset="button_small")
        browse_button.apply_state(enabled=not IS_WEB)
        self.elements.extend([
            make_back_button(self.exit_screen),
            browse_button,
            Button(c.SCREEN_WIDTH - 324, 24, (160, 40), "green", "Import", self.import_custom_map,
                   font_preset="button_small"),
            Button(c.SCREEN_WIDTH - 152, 24, (128, 40), "grey", "Refresh", self.reload_entries,
                   font_preset="button_small"),
        ])
        if self.selected_entry:
            self.add_browser_action("Rename", lambda: self.manage_selected(self.start_rename), 0, "blue")
            self.add_browser_action("Export", lambda: self.manage_selected(self.export_scenario_zip), 1, "green")
            self.add_browser_action("Delete…", lambda: self.manage_selected(self.start_delete), 2, "red")
        self.open_button = self.add_primary_action("Edit Map") if self.selection_can_open else None

    def import_custom_map(self):
        self.set_sub_state("CUSTOM_MAPS")
        file_exchange.import_zip_to_dir(self, self.managed_dir, c.MAP_ARCHIVE_EXTENSIONS, self.reload_entries)

    def manage_selected(self, handler):
        if self.sub_state == "CUSTOM_MAPS":
            self.call_selected(handler)

    def activate_selected(self):
        if self.selection_can_open:
            entry = self.selected_entry
            play_ui_sound("click")
            self.start_editor_with_map(entry.name, os.path.dirname(entry.path))

    def trigger_base_map_data_refresh(self):
        """Refresh base map data after confirmation."""
        if self.sub_state != "BASE_MAPS":
            return

        def on_confirm(confirm):
            if confirm:
                map_refresh.refresh_map_directories(self, [c.BASE_MAPS_DIR],
                                                   success_message="Synced base maps successfully.")

        dialogs.ask_yes_no(
            "Refresh Data",
            "Are you sure you want to refresh base map data?\nThis process may take a while.",
            on_confirm
        )

    def export_scenario_zip(self, scenario_name):
        file_exchange.export_dir_as_zip(os.path.join(self.managed_dir, scenario_name), scenario_name,
                                        c.MAP_ARCHIVE_EXTENSIONS, game_state=self)

    def browse_map(self):
        file_exchange.open_saved_content_folder(self, "Select Map Folder to Edit", self.managed_dir, self.edit_map)

    def start_editor_with_map(self, map_name, directory):
        self.edit_map(os.path.join(directory, map_name))

    def edit_map(self, path):
        def load():
            self.selected_save_path = path
            self.go_to("MAP")

        newer_version, _different_mods = load_warnings(path)
        map_launch.ask_about_newer_version(newer_version, "Map", load)

    def handle_back_key(self):
        if self.search_field.active:
            self.finish_search()
        else:
            self.go_back()
