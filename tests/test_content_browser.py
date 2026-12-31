"""Selection, file operations, input, and cache boundaries in saved-content browsers."""

import json
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from tests import app_harness

import pygame


def key(code, text=""):
    return pygame.event.Event(pygame.KEYDOWN, key=code, unicode=text, mod=0)


def button_named(screen, text):
    return next(element for element in screen.elements if getattr(element, "text", None) == text)


class ContentBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.controller, cls.surface = app_harness.boot()

    def setUp(self):
        from data import constants as c

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for setting in ("SAVES_DIR", "SCENARIOS_CUSTOM_DIR", "BASE_MAPS_DIR",
                        "SCENARIOS_HISTORICAL_DIR", "SCENARIOS_ALTERNATE_DIR"):
            path = self.root / setting
            path.mkdir()
            patcher = mock.patch.object(c, setting, str(path))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.constants = c
        patcher = mock.patch("ui.navigation.screen.sync_persisted_dir")
        self.persist = patcher.start()
        self.addCleanup(patcher.stop)

    def bundle(self, name="Campaign", setting="SAVES_DIR", meta=None, modified=100):
        directory = Path(getattr(self.constants, setting)) / name
        directory.mkdir()
        (directory / "map_data.json").write_text("{}", encoding="utf-8")
        if meta is not None:
            (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        os.utime(directory, (modified, modified))
        return directory

    def save_screen(self):
        from screens.menus.load_game import Load_Game
        return Load_Game()

    def map_screen(self, *, choosing_sources=False):
        from screens.setup.select_base_map import Select_Base_Map
        return Select_Base_Map(choosing_sources=choosing_sources)

    def new_game_screen(self):
        from screens.setup.new_game import New_Game
        return New_Game()

    def library_screens(self):
        return self.new_game_screen(), self.map_screen(choosing_sources=True)

    def preview_browsers(self):
        return (("SAVES_DIR", self.save_screen, "Load Game"),
                ("SCENARIOS_CUSTOM_DIR", self.map_screen, "Edit Map"),
                ("SCENARIOS_HISTORICAL_DIR", self.new_game_screen, "Start Game"),
                ("BASE_MAPS_DIR", lambda: self.map_screen(choosing_sources=True), "Create Map"))

    def click(self, screen, button):
        with mock.patch("pygame.mouse.get_pos", return_value=button.rect.center):
            screen.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=button.rect.center),
                pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=button.rect.center),
            ])

    def test_selection_starts_empty_and_clicking_selected_row_clears_it(self):
        self.bundle("Save")
        self.bundle("Map", "SCENARIOS_CUSTOM_DIR")
        for screen, name, action in ((self.save_screen(), "Save", "Load Game"),
                                     (self.map_screen(), "Map", "Edit Map")):
            with self.subTest(name=name):
                self.assertIsNone(screen.selected_entry)
                self.assertFalse(screen.selection_can_open)
                self.assertIsNone(screen.open_button)
                self.click(screen, button_named(screen, name))
                self.assertEqual(screen.selected_entry.name, name)
                self.assertTrue(screen.selection_can_open)
                self.assertIsNotNone(screen.open_button)
                self.click(screen, button_named(screen, name))
                self.assertIsNone(screen.selected_entry)
                self.assertFalse(screen.selection_can_open)
                self.assertIsNone(screen.open_button)
                screen.handle_events([key(pygame.K_DOWN)])
                self.assertEqual(screen.selected_entry.name, name)

    def test_new_game_and_new_map_play_category_and_item_selection_sounds_once(self):
        self.bundle("Fixture", "SCENARIOS_ALTERNATE_DIR")
        for screen in self.library_screens():
            with self.subTest(screen=type(screen).__name__), \
                    mock.patch("ui.sound_effects.play_ui_sound") as sound:
                self.click(screen, button_named(screen, "Alternate Scenarios"))
                sound.assert_called_once_with("select_category")
                sound.reset_mock()
                self.click(screen, button_named(screen, "Fixture"))
                sound.assert_called_once_with("select_sub_category")
                self.assertEqual(screen.selected_entry.name, "Fixture")
                self.assertFalse(screen.done)

    def test_random_scenario_category_plays_one_selection_sound(self):
        screen = self.new_game_screen()
        with mock.patch("ui.sound_effects.play_ui_sound") as sound:
            self.click(screen, button_named(screen, "Random Scenario"))
        sound.assert_called_once_with("select_category")
        self.assertEqual(screen.next_state, "RANDOM_SETUP")

    def test_start_game_offers_one_playable_recommendation_and_back_keeps_the_scenario(self):
        from screens.setup.country_select import Country_Select_Screen

        entry = {"country": "Scenario country", "rank": "minor", "description": "A recommended start"}
        path = self.bundle("Recommended", "SCENARIOS_CUSTOM_DIR", {
            "nation_data": {entry["country"]: {"is_playable": True}},
            "scenario_metadata": {"interesting_countries": [entry]},
        })
        (path / "map_data.json").write_text(json.dumps({"land": {"owner": entry["country"]}}), encoding="utf-8")
        screen = self.new_game_screen()
        screen.set_sub_state("MAP_EDITOR")
        self.click(screen, button_named(screen, "Recommended"))
        self.click(screen, button_named(screen, "Start Game"))
        self.assertEqual(screen.next_state, "COUNTRY_SELECT")

        selector = Country_Select_Screen()
        app = SimpleNamespace(states={"NEW_GAME": screen, "COUNTRY_SELECT": selector})
        selector.on_enter(app, screen)
        self.assertEqual(selector.scenario_path, str(path))
        self.assertEqual(selector.entries, [entry])
        selector.exit_screen()
        self.assertEqual(selector.next_state, "NEW_GAME")
        screen.on_enter(app, selector)
        self.assertEqual(screen.selected_entry.path, str(path))

    def test_start_game_opens_the_map_picker_when_no_recommendation_is_playable(self):
        from screens.setup import new_game

        entry = {"country": "Country without territory", "rank": "major", "description": ""}
        path = self.bundle("No playable recommendations", "SCENARIOS_CUSTOM_DIR", {
            "nation_data": {entry["country"]: {"is_playable": True}},
            "scenario_metadata": {"interesting_countries": [entry]},
        })
        screen = self.new_game_screen()
        screen.set_sub_state("MAP_EDITOR")
        self.click(screen, button_named(screen, path.name))
        self.click(screen, button_named(screen, "Start Game"))
        self.assertEqual(screen.next_state, "MAP")
        with mock.patch.object(new_game.map_launch, "open_new_map_steps") as launch:
            self.assertIs(screen.prepare_map_steps(self.controller), launch.return_value)
        launch.assert_called_once_with(self.controller, load_path=str(path), is_scenario=True)

    def test_random_scenario_map_and_algorithm_choices_play_one_selection_sound(self):
        from screens.setup.random_setup import Random_Setup

        self.bundle("Fixture Map", "BASE_MAPS_DIR")
        with mock.patch.object(Random_Setup, "calculate_max_countries", return_value=50):
            screen = Random_Setup()
        with mock.patch("ui.sound_effects.play_ui_sound") as sound:
            self.click(screen, button_named(screen, "Random Map"))
            sound.assert_called_once_with("select_sub_category")
            self.assertTrue(screen.procedural_world)
            sound.reset_mock()
            algorithm = next(item for item in screen.elements
                             if getattr(item, "text", "").startswith("Type: "))
            self.click(screen, algorithm)
            sound.assert_called_once_with("select_sub_category")
            self.assertEqual(screen.proc_type_index, 1)
            sound.reset_mock()
            self.click(screen, button_named(screen, "Fixture Map"))
            sound.assert_called_once_with("select_sub_category")
            self.assertFalse(screen.procedural_world)

    def test_selection_does_not_open_and_primary_action_loads_the_selected_save(self):
        self.bundle("Alpha")
        beta = self.bundle("Beta", modified=200)
        screen = self.save_screen()
        with mock.patch.object(screen, "load_specific_save") as load:
            self.click(screen, button_named(screen, "Alpha"))
            load.assert_not_called()
            screen.handle_events([key(pygame.K_DOWN)])
            # Recently modified sorting puts Beta before Alpha.
            screen.handle_events([key(pygame.K_UP)])
            self.assertEqual(screen.selected_entry.path, str(beta))
            self.click(screen, button_named(screen, "Load Game"))
        load.assert_called_once_with("Beta")

    def test_scenario_settings_views_the_selected_saves_rules_without_loading_or_writing(self):
        from data import queries
        from ui import dialogs

        recorded = {"free_repairs": True, "fog_of_war": True, "fog_of_war_strength": "extreme",
                    "days_per_turn": "Default", "base_days_per_turn": 13, "unit_disabled": ["Fixture Family"]}
        self.bundle("Recorded", meta={"scenario_settings": recorded, "ironman_mode": True})
        self.bundle("Other", meta={"scenario_settings": {"free_repairs": False, "fog_of_war": False}})
        screen = self.save_screen()
        with mock.patch.object(dialogs, "show_info") as info, \
                mock.patch.object(queries, "get_scenario_settings", side_effect=AssertionError("read setup preferences")), \
                mock.patch.object(queries, "save_scenario_settings") as save, \
                mock.patch.object(screen, "load_specific_save") as load:
            self.click(screen, button_named(screen, "Recorded"))
            self.assertTrue(button_named(screen, "History").disabled)
            self.click(screen, button_named(screen, "Scenario Settings"))
            text = info.call_args.args[1]
            self.assertIn("Free Repairs: ON", text)
            self.assertIn("Fog of War: Extreme", text)
            self.assertIn("Days Per Turn: 13", text)
            self.assertIn("Units: Custom overrides", text)

            self.click(screen, button_named(screen, "Other"))
            self.click(screen, button_named(screen, "Scenario Settings"))
            text = info.call_args.args[1]
            self.assertIn("Free Repairs: OFF", text)
            self.assertIn("Fog of War: Off", text)
            self.assertEqual(screen.selected_entry.name, "Other")
            load.assert_not_called()
            save.assert_not_called()

    def test_scenario_settings_handles_an_older_save_without_recorded_rules(self):
        from ui import dialogs

        self.bundle("Older", meta={"date": {"total_turns": 7}})
        screen = self.save_screen()
        self.click(screen, button_named(screen, "Older"))
        with mock.patch.object(dialogs, "show_info") as info:
            self.click(screen, button_named(screen, "Scenario Settings"))
        self.assertIn("unavailable", info.call_args.args[1])
        self.assertTrue(screen.selection_can_open)

    def test_search_is_case_insensitive_and_empty_results_cannot_open(self):
        self.bundle("Alpha")
        self.bundle("BETA")
        screen = self.save_screen()
        screen.search_field.active = True
        screen.handle_events([key(pygame.K_b, "b"), key(pygame.K_e, "e")])
        self.assertEqual([entry.name for entry in screen.filtered_entries], ["BETA"])
        with mock.patch.object(screen, "activate_selected") as activate:
            screen.handle_events([key(pygame.K_RETURN)])
        activate.assert_not_called()
        screen.search_field.text = "missing"
        screen.filter_entries("missing")
        self.assertIsNone(screen.selected_entry)
        with mock.patch.object(screen, "load_specific_save") as load:
            screen.activate_selected()
        load.assert_not_called()
        self.click(screen, button_named(screen, "Clear"))
        self.assertEqual(len(screen.filtered_entries), 2)

    def test_the_autosave_stays_first_and_has_its_own_color_in_every_sort_order(self):
        autosave = self.constants.AUTOSAVE_NAME
        for index, name in enumerate(("Alpha", autosave, "Zulu", f"{autosave} kept")):
            self.bundle(name, modified=100 + index)
        screen = self.save_screen()
        for _sort in screen.SORTS:
            with self.subTest(sort=screen.SORTS[screen.sort_index][0]):
                names = [entry.name for entry in screen.filtered_entries]
                self.assertEqual(names[0], autosave)
                self.assertEqual(len(names), 4)
                self.assertNotIn(button_named(screen, autosave).color,
                                 {button_named(screen, name).color for name in names[1:]})
            screen.cycle_sort()

    def test_sort_order_and_refresh_preserve_selection(self):
        self.bundle("Alpha", modified=100)
        self.bundle("beta", modified=200)
        screen = self.save_screen()
        self.assertEqual([entry.name for entry in screen.filtered_entries], ["beta", "Alpha"])
        self.click(screen, button_named(screen, "beta"))
        screen.cycle_sort()
        self.assertEqual([entry.name for entry in screen.filtered_entries], ["Alpha", "beta"])
        self.assertEqual(screen.selected_entry.name, "beta")
        screen.cycle_sort()
        self.assertEqual([entry.name for entry in screen.filtered_entries], ["beta", "Alpha"])
        self.bundle("New", modified=300)
        screen.reload_entries()
        self.assertEqual(screen.selected_entry.name, "beta")
        self.assertEqual(len(screen.entries), 3)

    def test_hidden_entries_and_regular_files_are_not_browsed(self):
        self.bundle("Visible")
        self.bundle(".Hidden")
        (Path(self.constants.SAVES_DIR) / "notes.txt").write_text("fixture", encoding="utf-8")
        screen = self.save_screen()
        self.assertEqual([entry.name for entry in screen.entries], ["Visible"])

    def test_draw_update_scroll_and_search_use_cached_files(self):
        from data import queries

        for index in range(12):
            self.bundle(f"Save {index:02d}", meta={"scenario_metadata": {"description": "Details " * 150}})
        screen = self.save_screen()
        self.click(screen, button_named(screen, "Save 00"))
        screen.draw(self.surface)
        with mock.patch("os.scandir", side_effect=AssertionError("Unexpected directory scan")), \
                mock.patch.object(queries, "read_saved_content_summary", side_effect=AssertionError("Unexpected metadata read")):
            screen.update()
            screen.draw(self.surface)
            for pane in ("items", "details"):
                with mock.patch("pygame.mouse.get_pos", return_value=screen.regions[pane].center):
                    screen.handle_events([pygame.event.Event(pygame.MOUSEWHEEL, y=-2, x=0)])
            screen.search_field.text = "Save"
            screen.filter_entries("Save")
        self.assertLess(screen.pane_scroll("details"), 0)

    def test_scroll_is_routed_to_the_hovered_pane_and_keyboard_reaches_the_last_item(self):
        for index in range(18):
            self.bundle(f"Save {index:02d}")
        screen = self.save_screen()
        with mock.patch("pygame.mouse.get_pos", return_value=screen.detail_panel.center):
            screen.handle_events([pygame.event.Event(pygame.MOUSEWHEEL, y=-2, x=0)])
        self.assertEqual(screen.pane_scroll("items"), 0)
        screen.handle_events([key(pygame.K_DOWN) for _ in range(30)])
        self.assertEqual(screen.selected_entry, screen.filtered_entries[-1])
        self.assertLess(screen.pane_scroll("items"), 0)
        screen.draw(self.surface)

    def test_dragging_content_scrolls_without_selecting_a_row(self):
        for index in range(12):
            self.bundle(f"Save {index:02d}")
        screen = self.save_screen()
        screen.draw(self.surface)
        row = button_named(screen, "Save 02")
        start = row.rect.center
        end = (start[0], start[1] - 50)
        with mock.patch("pygame.mouse.get_pos", return_value=end), \
                mock.patch.object(screen, "select_entry") as select:
            screen.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=start),
                pygame.event.Event(pygame.MOUSEMOTION, pos=end, rel=(0, -50), buttons=(1, 0, 0)),
                pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=end),
            ])
        select.assert_not_called()
        self.assertLess(screen.pane_scroll("items"), 0)

    def test_escape_releases_search_focus_before_leaving(self):
        from ui.navigation.screen import dispatch_global_keys, keyboard_input_is_captured

        for screen in (self.save_screen(), self.map_screen()):
            with self.subTest(screen=type(screen).__name__):
                screen.search_field.active = True
                self.assertTrue(keyboard_input_is_captured(screen))
                dispatch_global_keys(screen, key(pygame.K_ESCAPE))
                self.assertFalse(screen.search_field.active)
                self.assertFalse(screen.done)
                dispatch_global_keys(screen, key(pygame.K_ESCAPE))
                self.assertTrue(screen.done)
                self.assertEqual(screen.next_state, "MAP_EDITOR_MENU" if screen.content_label == "maps" else "MENU")

    def test_rename_and_confirmed_delete_refresh_entries_and_sync_storage(self):
        from ui import dialogs

        self.bundle("Original")
        screen = self.save_screen()
        self.click(screen, button_named(screen, "Original"))
        with mock.patch.object(dialogs, "ask_string") as ask:
            self.click(screen, button_named(screen, "Rename"))
        ask.call_args.args[2]("Renamed")
        self.assertEqual(screen.selected_entry.name, "Renamed")
        self.assertFalse((Path(self.constants.SAVES_DIR) / "Original").exists())
        with mock.patch.object(dialogs, "ask_yes_no") as ask:
            self.click(screen, button_named(screen, "Delete…"))
        self.assertTrue((Path(self.constants.SAVES_DIR) / "Renamed").exists())
        ask.call_args.args[2](False)
        self.assertEqual(len(screen.entries), 1)
        ask.call_args.args[2](True)
        self.assertEqual(screen.entries, [])
        self.persist.assert_has_calls([mock.call(self.constants.SAVES_DIR), mock.call(self.constants.SAVES_DIR)])

    def test_map_editor_menu_routes_to_separate_new_and_load_screens(self):
        from screens.setup.select_base_map import Map_Editor_Menu

        main_menu = self.controller.states["MENU"]
        with mock.patch.object(main_menu, "go_to") as navigate:
            main_menu.map_editor_btn.callback()
        navigate.assert_called_once_with("MAP_EDITOR_MENU")
        self.assertIsInstance(self.controller.states["MAP_EDITOR_MENU"], Map_Editor_Menu)
        self.assertTrue(self.controller.states["NEW_MAP"].choosing_sources)
        self.assertFalse(self.controller.states["SELECT_BASE_MAP"].choosing_sources)
        self.assertIsNot(self.controller.states["NEW_MAP"], self.controller.states["SELECT_BASE_MAP"])
        for label, target in (("New Map", "NEW_MAP"), ("Load Map", "SELECT_BASE_MAP")):
            menu = Map_Editor_Menu()
            menu.draw(self.surface)
            self.click(menu, button_named(menu, label))
            self.assertTrue(menu.done)
            self.assertEqual(menu.next_state, target)
        for use_key in (False, True):
            menu = Map_Editor_Menu()
            if use_key:
                menu.handle_back_key()
            else:
                self.click(menu, button_named(menu, "Back"))
            self.assertTrue(menu.done)
            self.assertEqual(menu.next_state, "MENU")

    def test_map_screens_keep_their_mode_on_reentry_and_back_returns_to_editor_menu(self):
        for choosing_sources in (False, True):
            for use_key in (False, True):
                screen = self.map_screen(choosing_sources=choosing_sources)
                screen.search_field.text = "Previous search"
                screen.search_field.active = True
                screen.on_enter(self.controller, self.controller.states["MAP_EDITOR_MENU"])
                self.assertEqual(screen.choosing_sources, choosing_sources)
                self.assertEqual(screen.sub_state, "BASE_MAPS" if choosing_sources else "CUSTOM_MAPS")
                self.assertEqual(screen.search_field.text, "")
                self.assertFalse(screen.search_field.active)
                if use_key:
                    screen.handle_back_key()
                else:
                    self.click(screen, button_named(screen, "Back"))
                self.assertTrue(screen.done)
                self.assertEqual(screen.next_state, "MAP_EDITOR_MENU")

    def test_new_map_sources_select_before_opening_and_load_browser_has_no_new_map_button(self):
        self.bundle("Custom", "SCENARIOS_CUSTOM_DIR")
        self.bundle("Base", "BASE_MAPS_DIR")
        screen = self.map_screen()
        self.assertIsNone(screen.selected_entry)
        self.assertFalse(any(getattr(element, "text", None) == "Base Maps" for element in screen.elements))
        self.assertFalse(any(getattr(element, "text", None) == "New Map" for element in screen.elements))
        screen = self.map_screen(choosing_sources=True)
        self.assertFalse(any(getattr(element, "text", None) == "Custom Maps" for element in screen.elements))
        screen.draw(self.surface)
        self.click(screen, button_named(screen, "Base Maps"))
        self.assertEqual(screen.sub_state, "BASE_MAPS")
        self.assertFalse(any(getattr(element, "text", None) == "Rename" for element in screen.elements))
        button_named(screen, "Data Refresh")
        screen.draw(self.surface)
        with mock.patch.object(screen, "start_editor_with_map") as edit:
            self.click(screen, button_named(screen, "Base"))
            edit.assert_not_called()
            self.click(screen, button_named(screen, "Create Map"))
        edit.assert_called_once_with("Base", self.constants.BASE_MAPS_DIR)
        screen.handle_back_key()
        self.assertEqual(screen.next_state, "MAP_EDITOR_MENU")
        screen = self.map_screen()
        self.click(screen, button_named(screen, "Custom"))
        with mock.patch.object(screen, "start_editor_with_map") as edit:
            self.click(screen, button_named(screen, "Edit Map"))
        edit.assert_called_once_with("Custom", self.constants.SCENARIOS_CUSTOM_DIR)

    def test_both_libraries_require_selection_and_launch_the_selected_path(self):
        from screens.game import map_launch

        scenario = self.bundle("Scenario", "SCENARIOS_HISTORICAL_DIR")
        base = self.bundle("Base", "BASE_MAPS_DIR")
        game_screen, editor_screen = self.library_screens()
        for screen, name, path, action, editor in (
                (game_screen, "Scenario", scenario, "Start Game", False),
                (editor_screen, "Base", base, "Create Map", True)):
            with self.subTest(editor=editor):
                screen.update()
                screen.draw(self.surface)
                self.assertIsNone(screen.open_button)
                self.assertFalse(any(getattr(element, "text", None) == action for element in screen.elements))
                screen.handle_events([key(pygame.K_RETURN)])
                self.assertFalse(screen.done)
                self.click(screen, button_named(screen, name))
                self.assertFalse(screen.done)
                self.assertTrue(button_named(screen, action).visible)
                self.assertFalse(button_named(screen, action).disabled)
                previous_button = screen.open_button
                self.click(screen, button_named(screen, name))
                screen.update()
                screen.draw(self.surface)
                self.assertIsNone(screen.open_button)
                self.assertNotIn(previous_button, screen.elements)
                self.click(screen, previous_button)
                self.assertFalse(screen.done)
                self.click(screen, button_named(screen, name))
                self.click(screen, button_named(screen, action))
                self.assertEqual(screen.selected_save_path, str(path))
                self.assertEqual(screen.next_state, "MAP")
                if editor:
                    with mock.patch.object(map_launch, "open_saved_map") as launch:
                        screen.prepare_map(self.controller)
                    launch.assert_called_once_with(self.controller, str(path), force_editor=True)
                else:
                    with mock.patch.object(map_launch, "open_new_map") as launch:
                        screen.prepare_map(self.controller)
                    launch.assert_called_once_with(self.controller, load_path=str(path), is_scenario=True)

    def test_library_category_switch_clears_selection_search_and_uses_the_new_directory(self):
        self.bundle("Same Name", "SCENARIOS_HISTORICAL_DIR")
        alternate = self.bundle("Same Name", "SCENARIOS_ALTERNATE_DIR")
        self.bundle("Base", "BASE_MAPS_DIR")
        for screen in self.library_screens():
            with self.subTest(screen=type(screen).__name__):
                screen.handle_events([key(pygame.K_DOWN)])
                self.assertIsNotNone(screen.selected_entry)
                screen.search_field.text = "Same"
                self.click(screen, button_named(screen, "Alternate Scenarios"))
                self.assertEqual(screen.search_field.text, "")
                self.assertIsNone(screen.selected_entry)
                self.assertEqual([entry.path for entry in screen.entries], [str(alternate)])
                self.assertFalse(screen.selection_can_open)
                if "BASE_MAPS" in screen.library_categories:
                    self.assertTrue(button_named(screen, "Data Refresh").disabled)
                screen.draw(self.surface)

    def test_libraries_block_bad_metadata_and_refresh_after_external_repairs(self):
        from data import queries

        scenario = self.bundle("Scenario", "SCENARIOS_HISTORICAL_DIR")
        base = self.bundle("Base", "BASE_MAPS_DIR")
        for path in (scenario, base):
            (path / "meta.json").write_text("{broken", encoding="utf-8")
        for screen in self.library_screens():
            with self.subTest(screen=type(screen).__name__):
                screen.handle_events([key(pygame.K_DOWN)])
                path = Path(screen.selected_entry.path)
                self.assertTrue(screen.selection_error)
                with mock.patch.object(screen, "go_to") as go:
                    screen.handle_events([key(pygame.K_RETURN)])
                go.assert_not_called()
                (path / "meta.json").write_text(json.dumps({"scenario_metadata": {
                    "author": "Creator", "description": "Repaired"}}), encoding="utf-8")
                self.click(screen, button_named(screen, "Refresh"))
                self.assertTrue(screen.selection_can_open)
                self.assertEqual(screen.summary_for(screen.selected_entry)["description"], "Repaired")
                # Unknown metadata cannot replace browser validation fields.
                (path / "meta.json").write_text(json.dumps({"scenario_metadata": {
                    "error": "Injected", "details": None}}), encoding="utf-8")
                self.assertEqual(queries.read_saved_content_summary(str(path))["error"], "")

    def test_library_draw_scroll_search_and_sort_reuse_cached_files(self):
        from data import queries
        from ui.widgets.content_browser import ScenarioLibraryScreen

        count = self.constants.SCREEN_HEIGHT // ScenarioLibraryScreen.LIBRARY_ROW_HEIGHT + 2
        for setting in ("SCENARIOS_HISTORICAL_DIR", "BASE_MAPS_DIR"):
            for index in range(count):
                self.bundle(f"Item {index:02d}", setting, meta={"scenario_metadata": {
                    "description": "Details " * 150}})
        for screen in self.library_screens():
            with self.subTest(screen=type(screen).__name__):
                screen.handle_events([key(pygame.K_DOWN)])
                with mock.patch("os.scandir", side_effect=AssertionError("Unexpected directory scan")), \
                        mock.patch.object(queries, "read_saved_content_summary", side_effect=AssertionError("Unexpected metadata read")), \
                        mock.patch("pygame.image.load", side_effect=AssertionError("Unexpected image read")), \
                        mock.patch("builtins.open", side_effect=AssertionError("Unexpected file read")):
                    screen.update()
                    screen.draw(self.surface)
                    for pane in ("items", "details"):
                        with mock.patch("pygame.mouse.get_pos", return_value=screen.regions[pane].center):
                            screen.handle_events([pygame.event.Event(pygame.MOUSEWHEEL, y=-2, x=0)])
                    screen.search_field.text = "Item"
                    screen.filter_entries("Item")
                    screen.cycle_sort()
                    screen.draw(self.surface)
                # A new selection can read its preview. Frames must reuse it.
                screen.handle_events([key(pygame.K_DOWN) for _ in range(count + 2)])
                with mock.patch("builtins.open", side_effect=AssertionError("Unexpected file read")), \
                        mock.patch("pygame.image.load", side_effect=AssertionError("Unexpected image read")):
                    screen.update()
                    screen.draw(self.surface)
                self.assertEqual(screen.selected_entry, screen.filtered_entries[-1])
                self.assertLess(screen.pane_scroll("items"), 0)

    def test_library_categories_load_only_the_selected_preview_and_clear_it_on_category_change(self):
        for setting in ("SCENARIOS_HISTORICAL_DIR", "SCENARIOS_ALTERNATE_DIR",
                        "SCENARIOS_CUSTOM_DIR", "BASE_MAPS_DIR"):
            directory = self.bundle("Scenario", setting)
            shutil.copyfile(self.constants.DEFAULT_FLAG_PATH, directory / "terrain.png")
        with mock.patch("pygame.image.load", wraps=pygame.image.load) as load:
            screens = self.library_screens()
            load.assert_not_called()
            for screen in screens:
                for label, _setting in screen.library_categories.values():
                    with self.subTest(screen=type(screen).__name__, category=label):
                        load.reset_mock()
                        self.click(screen, button_named(screen, label))
                        self.assertIsNone(screen.detail_preview)
                        load.assert_not_called()
                        self.click(screen, button_named(screen, "Scenario"))
                        self.assertIsNotNone(screen.detail_preview)
                        load.assert_called_once()
                        self.assertTrue(screen.selection_can_open)
                        screen.draw(self.surface)

    def test_browsers_cache_previews_after_selection_and_reuse_them_during_input(self):
        for setting, make_screen, _action in self.preview_browsers():
            with self.subTest(setting=setting):
                for name in ("First", "Second"):
                    directory = self.bundle(name, setting)
                    shutil.copyfile(self.constants.DEFAULT_FLAG_PATH, directory / "terrain.png")
                screen = make_screen()
                screen.draw(self.surface)
                with mock.patch("pygame.image.load", wraps=pygame.image.load) as load:
                    load.assert_not_called()
                    self.click(screen, button_named(screen, "First"))
                    self.assertIsNotNone(screen.detail_preview)
                    self.assertEqual(load.call_count, 1)
                    with mock.patch("builtins.open", side_effect=AssertionError("Unexpected file read")):
                        screen.draw(self.surface)
                        screen.update()
                        screen.refresh_ui()
                        screen.cycle_sort()
                        with mock.patch("pygame.mouse.get_pos", return_value=screen.regions["details"].center):
                            screen.handle_events([pygame.event.Event(pygame.MOUSEWHEEL, y=-1, x=0)])
                        self.click(screen, button_named(screen, "First"))
                        self.assertIsNone(screen.detail_preview)
                        self.click(screen, button_named(screen, "First"))
                        self.assertIsNotNone(screen.detail_preview)
                    self.assertEqual(load.call_count, 1, load.call_args_list)
                    self.click(screen, button_named(screen, "Second"))
                    self.assertEqual(load.call_count, 2)
                    self.assertIsNotNone(screen.detail_preview)

    def test_missing_and_invalid_previews_do_not_block_opening(self):
        for setting, make_screen, action in self.preview_browsers():
            for name, contents in (("Missing", None), ("Wrong format", b"not a PNG"),
                                    ("Damaged PNG", b"\x89PNG\r\n\x1a\ninvalid")):
                with self.subTest(setting=setting, name=name):
                    directory = self.bundle(name, setting)
                    if contents is not None:
                        (directory / "terrain.png").write_bytes(contents)
                    screen = make_screen()
                    self.click(screen, button_named(screen, name))
                    self.assertIsNone(screen.detail_preview)
                    self.assertTrue(screen.selection_can_open)
                    screen.draw(self.surface)
                    self.click(screen, button_named(screen, action))
                    self.assertEqual(screen.next_state, "MAP")
                    self.assertEqual(screen.selected_save_path, str(directory))

    def test_refresh_reloads_preview_after_external_file_changes(self):
        for setting, make_screen, _action in self.preview_browsers():
            with self.subTest(setting=setting):
                directory = self.bundle("Map", setting)
                screen = make_screen()
                self.click(screen, button_named(screen, "Map"))
                self.assertIsNone(screen.detail_preview)
                terrain = directory / "terrain.png"
                shutil.copyfile(self.constants.DEFAULT_FLAG_PATH, terrain)
                screen.refresh_ui()
                self.assertIsNone(screen.detail_preview)
                self.click(screen, button_named(screen, "Refresh"))
                self.assertIsNotNone(screen.detail_preview)
                terrain.unlink()
                self.click(screen, button_named(screen, "Refresh"))
                self.assertIsNone(screen.detail_preview)

    def test_refresh_uses_live_directory_settings(self):
        for screen in self.library_screens():
            with self.subTest(screen=type(screen).__name__):
                setting = screen.library_categories[screen.sub_state][1]
                with tempfile.TemporaryDirectory() as replacement:
                    path = Path(replacement) / "Replacement"
                    path.mkdir()
                    (path / "map_data.json").write_text("{}", encoding="utf-8")
                    with mock.patch.object(self.constants, setting, replacement):
                        self.click(screen, button_named(screen, "Refresh"))
                        self.assertEqual([entry.path for entry in screen.entries], [str(path)])
                        screen.handle_events([key(pygame.K_DOWN)])
                        self.assertTrue(screen.selection_can_open)

    def test_return_from_scenario_settings_preserves_category_and_selection(self):
        scenario = self.bundle("Alternate", "SCENARIOS_ALTERNATE_DIR")
        screen = self.new_game_screen()
        self.click(screen, button_named(screen, "Alternate Scenarios"))
        self.click(screen, button_named(screen, "Alternate"))
        self.click(screen, button_named(screen, "Scenario Settings"))
        self.assertEqual(screen.next_state, "SCENARIO_SETTINGS")
        settings = object()
        screen.on_enter(SimpleNamespace(states={"SCENARIO_SETTINGS": settings}), settings)
        self.assertEqual(screen.sub_state, "ALTERNATE")
        self.assertEqual(screen.selected_entry.path, str(scenario))
        self.click(screen, button_named(screen, "Random Scenario"))
        self.assertEqual(screen.next_state, "RANDOM_SETUP")

    def test_library_search_enter_and_escape_follow_shared_browser_navigation(self):
        from ui.navigation.screen import dispatch_global_keys

        self.bundle("Scenario", "SCENARIOS_HISTORICAL_DIR")
        self.bundle("Base", "BASE_MAPS_DIR")
        for screen in self.library_screens():
            screen.handle_events([key(pygame.K_DOWN)])
            screen.search_field.active = True
            with mock.patch.object(screen, "activate_selected") as activate:
                screen.handle_events([key(pygame.K_RETURN)])
            activate.assert_not_called()
            screen.search_field.active = True
            dispatch_global_keys(screen, key(pygame.K_ESCAPE))
            self.assertFalse(screen.search_field.active)
            self.assertFalse(screen.done)
            dispatch_global_keys(screen, key(pygame.K_ESCAPE))
            self.assertTrue(screen.done)
            self.assertEqual(screen.next_state, "MAP_EDITOR_MENU" if screen.content_label == "maps" else "MENU")

    def test_import_uses_existing_exchange_and_refreshes_after_success(self):
        from ui.dialogs import file_exchange

        for screen, directory, extensions in (
                (self.save_screen(), self.constants.SAVES_DIR, self.constants.SAVE_ARCHIVE_EXTENSIONS),
                (self.map_screen(), self.constants.SCENARIOS_CUSTOM_DIR, self.constants.MAP_ARCHIVE_EXTENSIONS)):
            with self.subTest(screen=type(screen).__name__), \
                    mock.patch.object(file_exchange, "import_zip_to_dir") as import_zip:
                self.click(screen, button_named(screen, "Import"))
                args = import_zip.call_args.args
                self.assertEqual(args[:3], (screen, directory, extensions))
                self.bundle("Imported", "SAVES_DIR" if directory == self.constants.SAVES_DIR else "SCENARIOS_CUSTOM_DIR")
                args[3]()
                self.assertIsNone(screen.selected_entry)
                self.assertEqual(screen.entries[0].name, "Imported")

    def test_export_uses_the_selected_directory_and_existing_exchange(self):
        from ui.dialogs import file_exchange

        save = self.bundle("Campaign")
        custom = self.bundle("Custom", "SCENARIOS_CUSTOM_DIR")
        for screen, path, extensions in ((self.save_screen(), save, self.constants.SAVE_ARCHIVE_EXTENSIONS),
                                         (self.map_screen(), custom, self.constants.MAP_ARCHIVE_EXTENSIONS)):
            with self.subTest(screen=type(screen).__name__), \
                    mock.patch.object(file_exchange, "export_dir_as_zip") as export:
                self.click(screen, button_named(screen, path.name))
                self.click(screen, button_named(screen, "Export"))
                export.assert_called_once_with(str(path), path.name, extensions, game_state=screen)

    def test_browse_opens_a_game_or_editor_map_outside_the_default_library(self):
        from ui.dialogs import pickers

        outside = self.root / "External"
        outside.mkdir()
        (outside / "map_data.json").write_text("{}")
        for screen in (self.save_screen(), self.map_screen()):
            with self.subTest(screen=type(screen).__name__), \
                    mock.patch.object(pickers, "open_file_browser") as browser, \
                    mock.patch.object(screen, "go_to") as go:
                self.click(screen, button_named(screen, "Browse..."))
                self.assertEqual(browser.call_args.kwargs["mode"], "select_folder")
                go.assert_not_called()
                browser.call_args.kwargs["on_result"](str(outside))
                self.assertEqual(screen.selected_save_path, str(outside))
                go.assert_called_once_with("MAP")

    def test_browse_rejects_incomplete_saves_asks_about_newer_ones_and_can_be_canceled(self):
        from ui import dialogs
        from ui.dialogs import pickers

        outside = self.root / "External"
        outside.mkdir()
        newer = self.root / "Newer"
        newer.mkdir()
        (newer / "map_data.json").write_text("{}")
        (newer / "meta.json").write_text('{"version": "v999999"}')
        for screen in (self.save_screen(), self.map_screen()):
            with self.subTest(screen=type(screen).__name__), \
                    mock.patch.object(pickers, "open_file_browser") as browser, \
                    mock.patch.object(dialogs, "show_error") as error, \
                    mock.patch.object(dialogs, "ask_yes_no", side_effect=lambda *args, **options: args[2](True)) as ask, \
                    mock.patch.object(screen, "go_to") as go:
                self.click(screen, button_named(screen, "Browse..."))
                picked = browser.call_args.kwargs["on_result"]
                picked(None)
                error.assert_not_called()
                picked(str(outside))
                error.assert_called_once()
                go.assert_not_called()
                picked(str(newer))
                error.assert_called_once()
                ask.assert_called_once()
                go.assert_called_once()

    def test_a_map_or_scenario_from_a_newer_game_opens_only_after_the_player_agrees(self):
        from data import migrations
        from screens.multiplayer.multiplayer_new import Multiplayer_New
        from screens.multiplayer.realtime_multiplayer import Realtime_Scenario_Select
        from ui import dialogs

        newer = f"v{migrations.CURRENT_VERSION + 1}"
        paths = {version: self.bundle(version, "SCENARIOS_CUSTOM_DIR", {"version": version, "nation_data": {}})
                 for version in (newer, f"v{migrations.CURRENT_VERSION}")}

        def editor(path):
            screen = self.map_screen()
            return screen, lambda: screen.start_editor_with_map(path.name, str(path.parent))

        def new_game(path):
            screen = self.new_game_screen()
            return screen, lambda: screen.start_scenario(path.name, str(path.parent))

        def real_time(path):
            screen = Realtime_Scenario_Select()
            return screen, lambda: screen.select(str(path))

        def tournament(path):
            screen = Multiplayer_New()
            return screen, lambda: screen.start_host_setup(path.name, str(path.parent))

        for opener in (editor, new_game, real_time, tournament):
            for version, path in paths.items():
                for answer in (False, True):
                    screen, start = opener(path)
                    with self.subTest(opener=opener.__name__, version=version, answer=answer), \
                            mock.patch.object(dialogs, "ask_yes_no", side_effect=lambda *args, **options: args[2](answer)) as ask, \
                            mock.patch.object(dialogs, "ask_string") as ask_name, mock.patch.object(screen, "go_to") as go:
                        start()
                        self.assertEqual(ask.call_count, version == newer)
                        # The tournament setup continues with a name, and the other screens go to the next screen.
                        self.assertEqual(ask_name.called or go.called, answer or version != newer)

    def test_background_refresh_reloads_only_when_work_finishes(self):
        screen = self.map_screen()
        with mock.patch.object(screen, "reload_entries") as reload:
            screen.is_refreshing = True
            screen.update()
            screen.update()
            reload.assert_not_called()
            screen.is_refreshing = False
            screen.update()
            screen.update()
        reload.assert_called_once()

    def test_controller_refreshes_browsers_on_entry(self):
        import main
        from screens.menus.load_game import Load_Game
        from screens.setup.select_base_map import Select_Base_Map

        for state, screen_class in (("LOAD_GAME", Load_Game), ("SELECT_BASE_MAP", Select_Base_Map),
                                    ("NEW_MAP", Select_Base_Map)):
            previous = SimpleNamespace(next_state=state, done=True)
            target = (screen_class(choosing_sources=state == "NEW_MAP")
                      if screen_class is Select_Base_Map else screen_class())
            controller = SimpleNamespace(active_state=previous, states={state: target})
            with mock.patch.object(screen_class, "reload_entries") as reload_entries:
                main.Controller.flip_state(controller)
            reload_entries.assert_called_once()
            self.assertIs(controller.active_state, target)

    def test_summary_uses_existing_metadata_and_display_names_without_loading_history(self):
        from data import queries

        path = self.bundle(meta={"version": self.constants.GAME_VERSION,
                                 "date": {"day": 15, "month": 2, "year": 1234, "total_turns": 7},
                                 "player_country": "fixture_id",
                                 "nation_data": {"fixture_id": {"name": "Display Name"}},
                                 "scenario_metadata": {"author": "Fixture", "description": "Description"}})
        with mock.patch.object(queries, "get_country_data", return_value={}), \
                mock.patch("builtins.open", wraps=open) as reads:
            summary = queries.read_saved_content_summary(str(path))
        reads.assert_called_once_with(str(path / "meta.json"), encoding="utf-8")
        self.assertEqual(summary["error"], "")
        self.assertIn("Player: Display Name", summary["details"])
        self.assertIn("Author: Fixture", summary["details"])
        self.assertIn("Description", summary["details"])
        self.assertIn("Turn: 7", summary["details"])

    def test_missing_metadata_is_supported_and_bad_metadata_blocks_opening(self):
        from data import queries

        path = self.bundle()
        self.assertEqual(queries.read_saved_content_summary(str(path))["error"], "")
        for payload in ("{broken", "[]", '{"scenario_metadata": {"author": []}}'):
            with self.subTest(payload=payload):
                (path / "meta.json").write_text(payload, encoding="utf-8")
                screen = self.save_screen()
                self.click(screen, button_named(screen, path.name))
                self.assertTrue(screen.selection_error)
                with mock.patch.object(screen, "load_specific_save") as load:
                    screen.activate_selected()
                load.assert_not_called()
        (path / "map_data.json").unlink()
        (path / "meta.json").unlink()
        self.assertTrue(queries.read_saved_content_summary(str(path))["error"])

    def test_web_image_loading_uses_file_paths_instead_of_streams(self):
        from data import queries
        from data.queries import images
        from screens.setup.country_select import Country_Select_Screen

        flag_surface = pygame.Surface(self.constants.FLAG_SIZE, pygame.SRCALPHA)
        flag_surface.fill((20, 80, 180, 255))
        flag_b64 = queries.encode_surf_to_b64(flag_surface)
        real_load = pygame.image.load
        loaded_paths = []

        def path_only_load(source, *args, **kwargs):
            if not isinstance(source, (str, os.PathLike)):
                raise RuntimeError("can't access resource on platform")
            loaded_paths.append(os.fspath(source))
            return real_load(source, *args, **kwargs)

        images.clear_image_cache()
        self.addCleanup(images.clear_image_cache)
        entry = {"country": "Scenario country", "rank": "minor", "description": "A recommended start"}
        nation_data = {entry["country"]: {"is_playable": True, "flag_data": flag_b64}}
        directory = self.bundle("Preview Map", "SCENARIOS_CUSTOM_DIR")
        shutil.copyfile(self.constants.DEFAULT_FLAG_PATH, directory / "terrain.png")

        with mock.patch.object(images, "IS_WEB", True), \
                mock.patch("pygame.image.load", side_effect=path_only_load):
            with tempfile.TemporaryDirectory() as temp_dir, \
                    mock.patch.object(images.tempfile, "gettempdir", return_value=temp_dir):
                selector = Country_Select_Screen()
                selector.show(nation_data, [entry])
                decoded = selector.images[entry["country"]]["flag"]
                self.assertEqual(pygame.image.tobytes(decoded, "RGBA"), pygame.image.tobytes(flag_surface, "RGBA"))
                self.assertTrue(any(path.startswith(temp_dir) and path.endswith(".png") for path in loaded_paths))
                self.assertEqual(os.listdir(temp_dir), [])

            loaded_paths.clear()
            browser = self.new_game_screen()
            browser.set_sub_state("MAP_EDITOR")
            self.click(browser, button_named(browser, "Preview Map"))
            self.assertIsNotNone(browser.detail_preview)
            self.assertEqual(loaded_paths, [str(directory / "terrain.png")])

            with tempfile.TemporaryDirectory() as temp_dir, \
                    mock.patch.object(images.tempfile, "gettempdir", return_value=temp_dir), \
                    mock.patch("pygame.image.load", side_effect=pygame.error("unreadable")):
                with self.assertRaises(pygame.error):
                    images.load_png_b64(flag_b64)
                self.assertEqual(os.listdir(temp_dir), [])
