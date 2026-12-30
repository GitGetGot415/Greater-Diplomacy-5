"""The Mod Maker must store only changes, apply them on Test, and never change the game's own files."""

import json
import os
import unittest
from unittest import mock

from tests import app_harness
from tests.temp_mods import use_temp_mods, write_mod_file

import data.constants as c
import mod_loader
from data import mod_changes, queries
from data.session_state import REALTIME, TOURNAMENT
from screens.editors import mod_maker
from ui import dialogs
from ui.navigation import screen_runner
from ui.widgets.ui_elements import TextField


class ModMakerTests(unittest.TestCase):
    def setUp(self):
        self.controller, self.surface = app_harness.boot()
        use_temp_mods(self)
        self.mod_id = mod_loader.create_mod("My Mod")
        patcher = mock.patch.object(dialogs, "show_info")
        self.show_info = patcher.start()
        self.addCleanup(patcher.stop)

    def open(self, **options):
        return mod_maker.ModMakerScreen(self.controller.states["MODS"], self.mod_id, **options)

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

    def test_a_typed_change_of_a_family_reaches_every_member_after_test(self):
        screen = self.open(category="units")
        family, members = next((family, names) for family, names in screen._members().items() if len(names) > 1)
        base = {name: queries.read_shipped_json("unit_library")[name]["health"] for name in members}
        screen.select_item(family)
        path = ("units", family, "health")
        screen.type_value(path, "10")
        screen.next_operation(path)
        screen.next_operation(path)
        self.press(screen, "Test")

        self.assertEqual(self.data_file("units"), {family: {"health": {"add": 10}}})
        self.assertTrue(mod_loader.is_mod_enabled(self.mod_id))
        self.assertEqual({name: queries.get_unit_library()[name]["health"] for name in members},
                         {name: value + 10 for name, value in base.items()})
        self.show_info.assert_called_once()

    def test_one_level_changes_alone_and_opens_its_family(self):
        screen = self.open(category="units")
        family, members = next((family, names) for family, names in screen._members().items() if len(names) > 1)
        screen = self.open(category="units", item=members[1])
        self.assertEqual((screen.item, screen.scope), (family, members[1]))
        screen.type_value(("units", members[1], "health"), "7")
        screen.test()
        library, base = queries.get_unit_library(), queries.read_shipped_json("unit_library")
        self.assertEqual(library[members[1]]["health"], 7)
        self.assertEqual(library[members[0]]["health"], base[members[0]]["health"])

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
        write_mod_file(self.mod_id, "mod.json", {"name": "By Hand", "sandbox": "on", "note": "keep"})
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

    def test_a_mod_needs_a_name(self):
        screen = self.open()
        screen.manifest["name"] = "  "
        with mock.patch.object(dialogs, "show_error") as show_error:
            self.assertFalse(screen.save())
        show_error.assert_called_once()

    def test_names_become_new_folders(self):
        self.assertEqual(mod_loader.create_mod("My  Mod!"), "my_mod_2")
        self.assertEqual(mod_loader.create_mod("../..\\"), "mod")
        self.assertEqual(mod_loader.create_mod("CON/Ünï"), "con_n")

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
        self.production = self.controller.states["PRODUCTION"]
        # Give the map its own content and stats again. Cleanups run in reverse order, so the mods are gone by then.
        self.addCleanup(self.production.refresh_ui)
        self.addCleanup(mod_changes.reload_content, self.map)
        self.addCleanup(mod_loader._active_mods.clear)
        patcher = mock.patch.object(mod_maker, "_open_mod", self.mod_id)
        patcher.start()
        self.addCleanup(patcher.stop)

    def edit_buttons(self):
        self.production.refresh_ui()
        return [el for el in self.production.elements if getattr(el, "text", "") == "Edit"]

    def test_edit_opens_the_open_mod_at_the_unit(self):
        buttons = self.edit_buttons()
        self.assertTrue(buttons)
        with mock.patch.object(screen_runner, "run_screen") as run_screen:
            buttons[-1].callback()
        screen = run_screen.call_args.args[0]()
        self.assertEqual((screen.mod.id, screen.game), (self.mod_id, self.map))
        self.assertIn(screen.item, screen._members())

    def test_no_edit_button_without_a_mod_or_in_multiplayer(self):
        for mode in (TOURNAMENT, REALTIME):
            with self.subTest(mode=mode), mock.patch.object(self.map.session, "mode", mode):
                self.assertIsNone(mod_maker.editable_mod(self.map))
        with mock.patch.object(mod_maker, "_open_mod", "deleted_mod"):
            self.assertEqual(self.edit_buttons(), [])
        with mock.patch.object(mod_maker, "_open_mod", None):
            self.assertEqual(self.edit_buttons(), [])

    def test_a_test_in_a_game_changes_its_units_now(self):
        unit = next(unit for province in self.map.world.map_data.values() for unit in province.get("units", []))
        family = queries.get_base_item_name(unit["type"], context=self.map)
        before = unit["attack"]
        screen = mod_maker.ModMakerScreen(self.map, self.mod_id, game=self.map, category="units", item=family)
        screen._operations["units", family, "attack"] = "add"
        screen.type_value(("units", family, "attack"), "1000")
        with mock.patch.object(dialogs, "show_info"):
            screen.test()
        self.assertGreater(queries.get_unit_library(self.map)[unit["type"]]["attack"], 1000 - 1)
        self.assertGreater(unit["attack"], before)


if __name__ == "__main__":
    unittest.main()
