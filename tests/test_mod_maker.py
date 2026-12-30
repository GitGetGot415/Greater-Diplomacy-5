"""The Mod Maker must store only changes, apply them when the mod is on, and never change the game's own files."""

import json
import os
import unittest
from unittest import mock

from tests import app_harness
from tests.temp_mods import turn_on, use_temp_mods, write_mod_file

import mod_loader
import modding
from data import mod_changes, queries
from data.session_state import REALTIME, TOURNAMENT
from screens.editors import mod_maker
from ui import dialogs
from ui.widgets.ui_elements import TextField


class ModMakerTests(unittest.TestCase):
    def setUp(self):
        self.controller, self.surface = app_harness.boot()
        use_temp_mods(self)
        self.mod_id = mod_loader.create_mod("My Mod")

    def open(self, **options):
        screen = mod_maker.ModMakerScreen()
        screen.open(self.mod_id, **options)
        return screen

    def data_file(self, name):
        path = os.path.join(mod_loader.mod_path(self.mod_id), "data", f"{name}.json")
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    @staticmethod
    def press(screen, label):
        next(el for el in screen.elements if getattr(el, "text", None) == label and hasattr(el, "callback")).callback()

    def test_every_tab_and_item_opens_and_draws(self):
        screen = self.open()
        for category in mod_maker.CATEGORIES:
            screen.select_category(category)
            screen.draw(self.surface)
            for _label, item in screen.items() if category != "details" else ():
                with self.subTest(category=category, item=item):
                    screen.select_item(item)
                    self.assertTrue(screen.page or screen.value_rows())
            screen.draw(self.surface)

    def test_a_typed_change_of_a_family_reaches_every_member_after_save(self):
        turn_on(self.mod_id)
        screen = self.open(category="units")
        family, members = next((family, names) for family, names in screen._members().items() if len(names) > 1)
        base = {name: queries.read_shipped_json("unit_library")[name]["health"] for name in members}
        screen.select_item(family)
        path = ("units", family, "health")
        screen.type_value(path, "10")
        screen.next_operation(path)
        screen.next_operation(path)
        self.press(screen, "Save")

        self.assertEqual(self.data_file("units"), {family: {"health": {"add": 10}}})
        self.assertEqual({name: queries.get_unit_library()[name]["health"] for name in members},
                         {name: value + 10 for name, value in base.items()})

    def test_the_name_of_one_level_opens_its_family(self):
        family, members = next((family, names) for family, names in self.open(category="units")._members().items() if len(names) > 1)
        self.assertEqual(self.open(category="units", item=members[1]).item, family)

    def test_hand_made_changes_of_one_level_survive_a_save(self):
        name = next(iter(queries.read_shipped_json("unit_library")))
        change = {name: {"health": {"add": 7}}}
        write_mod_file(self.mod_id, "data/units.json", change)
        self.assertTrue(self.open(category="units").save())
        self.assertEqual(self.data_file("units"), change)

    def test_the_fields_on_the_screen_edit_the_mod(self):
        screen = self.open(category=mod_changes.RULES_FILE)
        fields = [el for el in screen.elements if isinstance(el, TextField) and el is not screen.search]
        rows = screen.value_rows()
        self.assertTrue(fields)
        fields[0].set_text("1.5.")
        self.assertIsNone(screen.change_at(rows[0].path))
        fields[0].set_text("0.25")
        self.assertEqual(screen.change_at(rows[0].path), {"set": 0.25})
        self.press(screen, "Reset")
        self.assertEqual(screen.data, {})

    def test_removing_the_last_change_removes_its_data_file(self):
        rule = next(iter(mod_changes.RULES))
        screen = self.open(category=mod_changes.RULES_FILE)
        screen.type_value((mod_changes.RULES_FILE, rule), "1")
        self.assertTrue(screen.save())
        self.assertIsNotNone(self.data_file("rules"))
        screen.reset_value((mod_changes.RULES_FILE, rule))
        self.assertTrue(screen.save())
        self.assertIsNone(self.data_file("rules"))

    def test_hand_made_details_and_combined_changes_survive_a_save(self):
        change = {"multiply": 2, "add": 1}
        rule = next(iter(mod_changes.RULES))
        write_mod_file(self.mod_id, "mod.json", {"sandbox": "on", "note": "keep"})
        write_mod_file(self.mod_id, "data/rules.json", {rule: change})
        screen = self.open(category=mod_changes.RULES_FILE)
        screen.next_operation((mod_changes.RULES_FILE, next(name for name in mod_changes.RULES if name != rule)))
        self.assertTrue(screen.save())
        self.assertEqual(self.data_file("rules"), {rule: change})
        manifest = mod_loader.read_mod(mod_loader.mod_path(self.mod_id)).manifest
        self.assertEqual((manifest["sandbox"], manifest["note"]), ("on", "keep"))

    def test_back_asks_before_it_discards_changes(self):
        screen = self.open(category=mod_changes.RULES_FILE)
        screen.type_value((mod_changes.RULES_FILE, next(iter(mod_changes.RULES))), "1")
        for answer in (False, True):
            with self.subTest(answer=answer), mock.patch.object(dialogs, "ask_yes_no", lambda *args, **options: args[2](answer)):
                screen.exit_screen()
                self.assertEqual(screen.done, answer)
        self.assertIsNone(self.data_file("rules"))

    def test_the_header_button_turns_the_mod_on_and_off(self):
        name, stats = next(iter(queries.get_unit_library().items()))
        before = stats["health"]
        write_mod_file(self.mod_id, "data/units.json", {name: {"health": {"add": 7}}})
        screen = self.open()
        self.press(screen, "Mod: OFF")
        self.assertTrue(mod_loader.is_mod_active(self.mod_id))
        self.assertEqual(queries.get_unit_library()[name]["health"], before + 7)
        self.press(screen, "Mod: ON")
        self.assertFalse(mod_loader.is_mod_active(self.mod_id))
        self.assertEqual(queries.get_unit_library()[name]["health"], before)

    def test_tabs_items_and_buttons_follow_the_draft_while_the_player_types(self):
        screen = self.open(category=mod_changes.RULES_FILE)
        field = next(el for el in screen.elements if isinstance(el, TextField) and el is not screen.search)
        controls = {label: next(el for el in screen.elements if getattr(el, "text", None) == label)
                    for label in ("Save", "Reset", mod_maker.CATEGORIES[mod_changes.RULES_FILE].label, screen.item)}
        *buttons, tab, item = controls.values()

        def shown():
            self.assertIn(field, screen.elements)
            return ([button.disabled for button in buttons], *((row.text_color == mod_maker.CHANGED_COLOR, row.unsaved)
                                                               for row in (tab, item)))

        unchanged, changed = ([True, True], (False, False), (False, False)), ([False, False], (True, True), (True, True))
        self.assertEqual(shown(), unchanged)
        field.set_text("0.25")
        self.assertEqual(shown(), changed)
        field.set_text("")
        self.assertEqual(shown(), unchanged)

        field.set_text("0.25")
        self.assertTrue(screen.save())
        save, reset = (next(el for el in screen.elements if getattr(el, "text", None) == label) for label in ("Save", "Reset"))
        self.assertEqual((save.disabled, reset.disabled), (True, False))
        # The mod still changes the item, but nothing waits for Save.
        for row in (screen._tabs[mod_changes.RULES_FILE], screen._item_buttons[screen.item]):
            self.assertEqual((row.text_color, row.unsaved), (mod_maker.CHANGED_COLOR, False))

    def test_each_tab_shows_its_own_unsaved_changes(self):
        screen = self.open()
        screen._set_detail("author", "Someone")
        screen.files["images/Stack.png"] = "new.png"
        screen.files["sounds/New.wav"] = "new.wav"
        screen.show_changes()
        self.assertEqual({key for key, tab in screen._tabs.items() if tab.unsaved}, {"details", "art", "sounds"})

    def test_the_areas_of_the_screen_do_not_overlap(self):
        screen = self.open()
        for category in mod_maker.CATEGORIES:
            screen.select_category(category)
            areas = [screen.tabs_rect, screen.editor_rect, screen.status_rect]
            if category != "details":
                areas.append(screen.list_rect)
            with self.subTest(category=category):
                self.assertEqual([area.collidelistall(areas) for area in areas], [[index] for index in range(len(areas))])
                for name, pane in screen.pane_rects().items():
                    self.assertTrue((screen.list_rect if name == "items" else screen.editor_rect).contains(pane))

    def test_save_waits_for_a_change_of_the_details(self):
        screen = self.open()
        save = next(el for el in screen.elements if getattr(el, "text", None) == "Save")
        field = next(el for el in screen.elements if isinstance(el, TextField))
        name = field.text
        for text, disabled in (("Another Name", False), (name, True)):
            field.set_text(text)
            self.assertEqual(save.disabled, disabled)

    def test_edit_and_back_go_between_the_mods_screen_and_the_mod_maker(self):
        mods, maker = self.controller.states["MODS"], self.controller.states["MOD_MAKER"]
        for screen in (mods, maker):
            self.addCleanup(setattr, screen, "done", False)
        other = mod_loader.create_mod("Another Mod")
        mods.on_enter(self.controller, None)
        self.assertNotEqual(mods.selected_entry.name, self.mod_id)
        mods.select_entry(next(entry for entry in mods.entries if entry.name == self.mod_id))
        with mock.patch.object(mod_maker, "_open_mod", None):
            self.press(mods, "Edit")
            self.assertEqual((mods.done, mods.next_state), (True, "MOD_MAKER"))
            maker.on_enter(self.controller, mods)
        self.assertEqual((maker.mod.id, maker.map_screen), (self.mod_id, None))
        maker.exit_screen()
        self.assertEqual((maker.done, maker.next_state), (True, "MODS"))
        mods.select_entry(next(entry for entry in mods.entries if entry.name == other))
        mods.on_enter(self.controller, maker)
        self.assertEqual(mods.selected_entry.name, self.mod_id)

    def test_a_mod_needs_a_name(self):
        screen = self.open()
        screen.manifest["name"] = "  "
        with mock.patch.object(dialogs, "show_error") as show_error:
            self.assertFalse(screen.save())
        show_error.assert_called_once()

    def folders(self):
        return mod_loader.mod_folders()

    def test_the_folder_of_a_new_mod_has_its_exact_name(self):
        for name in ("Flame Tank!", "Ünï v1.2"):
            self.assertEqual(mod_loader.create_mod(name), name)
        self.assertEqual(self.folders(), ["Flame Tank!", "My Mod", "Ünï v1.2"])

    def test_names_that_are_used_or_cannot_be_folders_are_refused(self):
        before = self.folders()
        for name in ("My Mod", "my mod", "", " ", "../..", "a/b", "a:b", ".hidden", "end.", "CON", "enabled_mods.json"):
            mod_loader.set_mod_enabled("My Mod", False)
            with self.subTest(name=name), self.assertRaises(modding.ModError):
                mod_loader.create_mod(name)
        self.assertEqual(self.folders(), before)

    def test_a_refused_name_returns_to_the_typed_text(self):
        typed = []

        def ask_string(_title, _text, done, initial="", **_options):
            typed.append(initial)
            if len(typed) == 1:
                done("my mod")

        with mock.patch.object(dialogs, "ask_string", ask_string), mock.patch.object(dialogs, "show_error") as show_error:
            mod_maker.create_mod(self.controller.states["MODS"])
        show_error.assert_called_once()
        self.assertEqual(typed, ["", "my mod"])

    def test_save_renames_the_folder_and_keeps_the_settings_and_every_file(self):
        write_mod_file(self.mod_id, "code/main.py", "VALUE = 1\n")
        write_mod_file(self.mod_id, "assets/images/Stack.png", "")
        mod_loader.set_mod_enabled(self.mod_id, True)
        screen = self.open(category="code")
        rule = next(iter(mod_changes.RULES))
        screen.set_change((mod_changes.RULES_FILE, rule), {"set": 1})
        screen.manifest["name"] = " New Name "
        self.assertTrue(screen.save())

        self.assertEqual(self.folders(), ["New Name"])
        self.assertEqual((mod_loader.is_mod_enabled("New Name"), mod_loader.is_mod_enabled("My Mod")), (True, False))
        mod = mod_loader.read_mod(mod_loader.mod_path("New Name"))
        self.assertEqual((mod.data, list(mod.assets), mod.manifest["old_names"]),
                         ({"rules": {rule: {"set": 1}}}, ["images/Stack.png"], ["My Mod"]))
        self.assertEqual((screen.mod.id, screen.item, screen.has_unsaved_changes()), ("New Name", mod.code_files[0], False))
        screen.draw(self.surface)

        # A name with other capital letters is the same mod, so it can change to that.
        screen.manifest["name"] = "NEW name"
        self.assertTrue(screen.save())
        self.assertEqual(self.folders(), ["NEW name"])

    def test_save_refuses_the_name_of_another_mod(self):
        mod_loader.create_mod("Other")
        screen = self.open()
        screen.manifest["name"] = "other"
        with mock.patch.object(dialogs, "show_error") as show_error:
            self.assertFalse(screen.save())
        show_error.assert_called_once()
        self.assertEqual(self.folders(), ["My Mod", "Other"])

    def test_mod_json_needs_no_name_and_a_name_in_it_changes_nothing(self):
        write_mod_file("empty", "mod.json", {})
        write_mod_file("folder", "mod.json", {"name": "Old Name"})
        for mod_id in ("empty", "folder"):
            mod = mod_loader.read_mod(mod_loader.mod_path(mod_id))
            self.assertEqual((mod.error, mod.name, mod.manifest), (None, mod_id, {}))
        maker = self.controller.states["MOD_MAKER"]
        maker.open("folder")
        self.assertEqual(maker.manifest["name"], "folder")
        self.assertTrue(maker.save())
        with open(os.path.join(mod_loader.mod_path("folder"), "mod.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"author": "", "description": ""})

    def test_the_starter_code_file_loads_and_never_replaces_code(self):
        path = mod_loader.create_code_file(self.mod_id)
        self.assertIsNone(mod_loader.read_mod(mod_loader.mod_path(self.mod_id)).error)
        with open(path, "w", encoding="utf-8") as f:
            f.write("MINE = 1\n")
        mod_loader.create_code_file(self.mod_id)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "MINE = 1\n")


class ModMakerInGameTests(unittest.TestCase):
    def setUp(self):
        self.controller, self.surface = app_harness.boot()
        self.map = app_harness.boot_map()
        use_temp_mods(self)
        self.mod_id = mod_loader.create_mod("My Mod")
        turn_on(self.mod_id)
        self.production = self.controller.states["PRODUCTION"]
        # Give the map its own content and stats again. Cleanups run in reverse order, so the mods are gone by then.
        self.addCleanup(self.production.refresh_ui)
        self.addCleanup(mod_changes.reload_content, self.map)
        self.addCleanup(mod_loader.set_mod_enabled, self.mod_id, False)
        patcher = mock.patch.object(mod_maker, "_open_mod", self.mod_id)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.maker = self.controller.states["MOD_MAKER"]
        for screen in (self.production, self.maker):
            self.addCleanup(setattr, screen, "done", False)

    def edit_buttons(self):
        self.production.refresh_ui()
        return [el for el in self.production.elements if getattr(el, "text", "") == "Edit"]

    def test_edit_opens_the_open_mod_at_the_unit(self):
        buttons = self.edit_buttons()
        self.assertTrue(buttons)
        buttons[-1].callback()
        self.assertEqual((self.production.done, self.production.next_state), (True, "MOD_MAKER"))
        self.maker.on_enter(self.controller, self.production)
        self.assertEqual((self.maker.mod.id, self.maker.map_screen), (self.mod_id, self.map))
        self.assertIn(self.maker.item, self.maker._members())

    def test_back_returns_to_the_same_place_in_production(self):
        self.production.infantry_mode = "kept"
        self.addCleanup(setattr, self.production, "infantry_mode", "normal")
        with mock.patch.object(self.production, "refresh_ui") as refresh:
            mod_maker.open_mod_maker(self.production, self.mod_id)
            self.maker.on_enter(self.controller, self.production)
            self.maker.exit_screen()
            self.assertEqual(self.maker.next_state, "PRODUCTION")
            self.production.on_enter(self.controller, self.maker)
            refresh.assert_called_once()
            self.assertEqual(self.production.infantry_mode, "kept")
            self.production.on_enter(self.controller, self.map)
            self.assertEqual(self.production.infantry_mode, "normal")

    def test_no_edit_button_without_an_active_mod_or_in_multiplayer(self):
        for mode in (TOURNAMENT, REALTIME):
            with self.subTest(mode=mode), mock.patch.object(self.map.session, "mode", mode):
                self.assertIsNone(mod_maker.editable_mod(self.map))
        with mock.patch.object(mod_maker, "_open_mod", "deleted_mod"):
            self.assertEqual(self.edit_buttons(), [])
        with mock.patch.object(mod_maker, "_open_mod", None):
            self.assertEqual(self.edit_buttons(), [])
        mod_loader.set_mod_enabled(self.mod_id, False)
        mod_changes.reload_content()
        self.assertEqual(self.edit_buttons(), [])

    def test_a_save_in_a_game_changes_its_units_now(self):
        unit = next(unit for province in self.map.world.map_data.values() for unit in province.get("units", []))
        family = queries.get_base_item_name(unit["type"], context=self.map)
        before = unit["attack"]
        screen = self.maker
        screen.open(self.mod_id, self.map, "units", family)
        screen._operations["units", family, "attack"] = "add"
        screen.type_value(("units", family, "attack"), "1000")
        self.assertTrue(screen.save())
        self.assertGreater(queries.get_unit_library(self.map)[unit["type"]]["attack"], 1000 - 1)
        self.assertGreater(unit["attack"], before)


if __name__ == "__main__":
    unittest.main()
