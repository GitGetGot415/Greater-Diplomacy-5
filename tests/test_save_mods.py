"""A save keeps copies of its mods, so that a player can compare them with the mods that are on now and play with them."""

import asyncio
import json
import os
import tempfile
import unittest
import zipfile
from unittest import mock

import pygame

from tests import app_harness
from tests.temp_mods import turn_on, use_temp_mods, write_mod_file

import data.constants as c
import mod_loader
import modding
from data import mod_changes, mod_compare, queries
from data.map import load_map, save_map, save_mods
from screens.menus.load_game import Load_Game
from ui import dialogs
from ui.dialogs import file_exchange
from ui.dialogs.choices import Choice, _ChoiceModal

RULE = "TRUCK_ATK"


class SaveModCase(unittest.TestCase):
    def setUp(self):
        app_harness.boot()
        self.mods = use_temp_mods(self)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.save = os.path.join(directory.name, "save")
        os.mkdir(self.save)
        # Mods with code run only after a restart, which these tests imitate with start().
        patcher = mock.patch.dict(mod_loader._broken_mods, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, name, value=7, code=None, **files):
        mod_loader.create_mod(name)
        write_mod_file(name, "data/rules.json", {RULE: value})
        if code is not None:
            write_mod_file(name, "code/main.py", code)
        for file_name, content in files.items():
            write_mod_file(name, f"data/{file_name}.json", content)
        mod_loader.set_mod_enabled(name, True)

    @staticmethod
    def start():
        """Read the mods that are on, as a new start of the game does."""
        mod_loader.use_data_mods([mod_loader.read_mod(mod_loader.mod_path(name)) for name in mod_loader.mod_folders()
                                  if mod_loader.is_mod_enabled(name)])

    def write_save(self):
        """Save a game with the mods that are on now."""
        meta = {"mods": mod_loader.gameplay_mods()}
        with open(os.path.join(self.save, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f)
        save_mods.write_copies(self.save, meta["mods"])

    def different(self):
        return load_map.load_warnings(self.save)[1]

    def remove(self, name):
        mod_loader.set_mod_enabled(name, None)
        mod_loader.shutil.rmtree(mod_loader.mod_path(name))

    def enabled(self):
        return [name for name in mod_loader.mod_folders() if mod_loader.is_mod_enabled(name)]


class CopyTests(SaveModCase):
    def test_every_save_has_copies_of_the_mods_that_are_on(self):
        game = app_harness.boot_map()
        self.make("Rules")
        self.make("Off")
        mod_loader.set_mod_enabled("Off", False)
        self.start()
        write_mod_file("Rules", "assets/images/Stack.png", "picture")
        path = os.path.join(self.save, "game")
        asyncio.run(save_map.save_map_data(game, save_path=path))
        self.assertEqual(save_mods.copy_names(path), ["Rules"])
        self.assertTrue(os.path.isfile(os.path.join(path, save_mods.COPIES_DIR, "Rules", "assets", "images", "Stack.png")))
        self.assertIsNone(load_map.load_warnings(path)[1])
        mod_loader.use_data_mods([])
        asyncio.run(save_map.save_map_data(game, save_path=path, overwrite=True))
        self.assertEqual(save_mods.copy_names(path), [])

    def test_a_copy_has_the_code_and_rules_that_the_game_uses(self):
        self.make("Code", code="VALUE = 1\n")
        self.start()
        write_mod_file("Code", "code/main.py", "VALUE = 2\n")
        write_mod_file("Code", "code/extra.py", "VALUE = 3\n")
        write_mod_file("Code", "data/rules.json", {RULE: 8})
        self.write_save()
        copy = mod_loader.read_mod(os.path.join(self.save, save_mods.COPIES_DIR, "Code"))
        self.assertEqual(copy.gameplay_hash, mod_loader.gameplay_mods()[0]["hash"])
        self.assertEqual((copy.data, list(copy.code)), ({"rules": {RULE: 7}}, ["code/main.py"]))

    def test_a_mod_that_cannot_be_copied_does_not_stop_the_save(self):
        self.make("Rules")
        self.start()
        self.remove("Rules")
        self.write_save()
        self.assertEqual(save_mods.copy_names(self.save), [])

    def test_export_can_leave_the_copies_out(self):
        self.make("Rules")
        self.start()
        self.write_save()
        archive = os.path.join(self.mods, "save.zip")
        for include, answer in ((True, True), (False, False), (None, None)):
            if os.path.exists(archive):
                os.remove(archive)

            def export(_name, produce, **_options):
                produce(archive)

            with self.subTest(include=include), mock.patch.object(c, "SAVES_DIR", os.path.dirname(self.save)), \
                    mock.patch.object(dialogs, "ask_yes_no", lambda _title, _text, on_result, **_options: on_result(answer)), \
                    mock.patch.object(file_exchange, "export_file", export):
                Load_Game().export_save_zip("save")
                self.assertEqual(os.path.exists(archive), include is not None)
                if include is not None:
                    with zipfile.ZipFile(archive) as content:
                        names = [name.replace("\\", "/") for name in content.namelist()]
                    self.assertIn("meta.json", names)
                    self.assertEqual(f"{save_mods.COPIES_DIR}/Rules/mod.json" in names, include)


class UseModsTests(SaveModCase):
    def test_a_missing_mod_is_installed_and_other_rules_are_turned_off(self):
        self.make("Save Mod")
        self.start()
        self.write_save()
        self.remove("Save Mod")
        self.make("Other", 9)
        mod_loader.create_mod("Look")
        write_mod_file("Look", "data/text.json", {"TIMEOUT": "No answer."})
        turn_on("Look")
        different = self.different()
        self.assertEqual(different.saved, [{"id": "Save Mod", "note": "not installed"}])
        self.assertEqual(save_mods.use_mods(different.mods), [])
        self.assertEqual(self.enabled(), ["Look", "Save Mod"])
        self.assertTrue(mod_loader.is_mod_sandboxed("Save Mod"))
        self.assertEqual(getattr(c, RULE), 7)
        self.assertIsNone(self.different())

    def test_a_different_version_of_the_player_stays(self):
        self.make("Rules")
        self.start()
        self.write_save()
        write_mod_file("Rules", "data/rules.json", {RULE: 9})
        turn_on("Rules")
        save_mods.use_mods(self.different().mods)
        copy = "Rules" + save_mods.COPY_SUFFIX
        self.assertEqual((mod_loader.mod_folders(), self.enabled()), (["Rules", copy], [copy]))
        self.assertEqual(mod_loader.read_mod(mod_loader.mod_path("Rules")).data["rules"], {RULE: 9})
        self.assertIsNone(self.different())
        # The installed copy is found again, so a second use does not install another one.
        turn_on("Rules")
        mod_loader.set_mod_enabled(copy, False)
        turn_on("Rules")
        save_mods.use_mods(self.different().mods)
        self.assertEqual(mod_loader.mod_folders(), ["Rules", copy])

    def test_a_save_without_mods_turns_them_off(self):
        self.write_save()
        self.make("Rules")
        turn_on("Rules")
        self.assertEqual(save_mods.use_mods(self.different().mods), [])
        self.assertEqual(self.enabled(), [])
        self.assertIsNone(self.different())

    def test_a_mod_with_code_waits_for_a_restart(self):
        self.make("Code", code="VALUE = 1\n")
        self.start()
        self.write_save()
        self.remove("Code")
        mod_loader.use_data_mods([])
        self.assertEqual(save_mods.use_mods(self.different().mods), ["Code"])
        self.assertIsNotNone(self.different())
        self.start()
        self.assertIsNone(self.different())

    def test_a_copy_that_was_changed_cannot_be_used(self):
        self.make("Rules")
        self.start()
        self.write_save()
        self.remove("Rules")
        mod_loader.use_data_mods([])
        with open(os.path.join(self.save, save_mods.COPIES_DIR, "Rules", "data", "rules.json"), "w", encoding="utf-8") as f:
            json.dump({RULE: 99}, f)
        different = self.different()
        self.assertIsNone(different.mods)
        self.assertIn("no copy", different.saved[0]["note"])

    def test_a_name_that_this_computer_cannot_use_installs_nothing(self):
        mod = mod_loader.Mod("CON", self.save)
        with self.assertRaises(modding.ModError):
            save_mods.use_mods([mod])
        self.assertEqual(mod_loader.mod_folders(), [])

    def test_the_data_of_a_mod_follows_its_installed_copy(self):
        self.make("Rules" + save_mods.COPY_SUFFIX)
        self.start()
        saved = [{"id": "Rules", "hash": mod_loader.gameplay_mods()[0]["hash"]}]
        data = {"count": 1}
        self.assertEqual(mod_loader.with_current_ids({"Rules": data}, saved), {"Rules" + save_mods.COPY_SUFFIX: data})
        for damaged in (None, "text", 5, [5], [{}], [{"id": []}]):
            self.assertEqual(mod_loader.with_current_ids({"Rules": data}, damaged), {"Rules": data})


class PopupTests(SaveModCase):
    def setUp(self):
        super().setUp()
        self.screen = Load_Game()
        self.shown = []
        self.warnings = []
        self.accept = True
        for target, name, replacement in ((dialogs, "ask_choice", self.choose), (dialogs, "ask_yes_no", self.answer),
                                          (dialogs, "show_info", lambda title, text, on_result=None, **_options: self.shown.append((title, text))),
                                          (self.screen, "go_to", lambda state: self.shown.append(state))):
            patcher = mock.patch.object(target, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def choose(self, _title, _text, choices, **_options):
        self.choices = {choice.label: choice for choice in choices}

    def answer(self, title, _text, on_result, **_options):
        self.warnings.append(title)
        on_result(self.accept)

    def open(self):
        self.screen.load_specific_save(self.save)

    def test_the_mods_of_a_save_need_the_import_warnings(self):
        for code, warnings in ((None, 1), ("VALUE = 1\n", 2)):
            name = f"Mod {warnings}"
            with self.subTest(code=code):
                self.make(name, code=code)
                self.start()
                self.write_save()
                self.remove(name)
                mod_loader.use_data_mods([])
                self.open()
                for accept in (False, True):
                    self.accept, self.warnings, self.shown = accept, [], []
                    self.choices["Use Save's Mods"].callback()
                    self.assertEqual(len(self.warnings), warnings if accept else 1)
                    self.assertEqual(name in mod_loader.mod_folders(), accept)
                self.assertEqual(self.shown[0] if code is None else self.shown[0][0], "MAP" if code is None else "Restart the Game")
                mod_loader.use_data_mods([])

    def test_an_installed_mod_needs_no_warning(self):
        self.make("Rules")
        self.start()
        self.write_save()
        mod_loader.set_mod_enabled("Rules", False)
        mod_loader.use_data_mods([])
        self.open()
        self.choices["Use Save's Mods"].callback()
        self.assertEqual((self.warnings, self.shown, self.enabled()), ([], ["MAP"], ["Rules"]))

    def test_details_show_the_numbers(self):
        self.write_save()
        self.make("Rules")
        turn_on("Rules")
        self.open()
        self.choices["Details"].callback()
        self.assertIn(mod_changes.RULES["TRUCK_ATK"].label, self.shown[0][1])

    def test_a_save_without_copies_offers_only_to_load(self):
        self.make("Rules")
        self.start()
        self.write_save()
        mod_loader.shutil.rmtree(os.path.join(self.save, save_mods.COPIES_DIR))
        self.remove("Rules")
        mod_loader.use_data_mods([])
        self.open()
        self.assertEqual([label for label, choice in self.choices.items() if choice.enabled], ["Load", "Cancel"])


class ChoiceDialogTests(unittest.TestCase):
    def test_each_button_and_key_gives_its_own_answer(self):
        app_harness.boot()
        first, second = mock.Mock(), mock.Mock()
        options = (Choice("First", first, "green"), Choice("Second", second, "blue"), Choice("Off", second, "blue", False), Choice("Cancel", None, "red"))

        def click(index):
            def act(dialog):
                position = dialog.elements[index].rect.center
                dialog.handle_events([pygame.event.Event(kind, button=1, pos=position) for kind in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP)])
            return act

        def press(key):
            return lambda dialog: dialog.handle_events([pygame.event.Event(pygame.KEYDOWN, key=key, unicode="", mod=0)])

        for name, act, done, answer in (("first", click(0), True, first), ("second", click(1), True, second), ("disabled", click(2), False, None),
                                        ("cancel", click(3), True, None), ("enter", press(pygame.K_RETURN), True, first), ("escape", press(pygame.K_ESCAPE), True, None)):
            with self.subTest(action=name):
                dialog = _ChoiceModal(pygame.display.get_surface(), "Title", "Text", options)
                act(dialog)
                self.assertEqual((dialog.done, dialog.result), (done, answer))


class CompareTests(unittest.TestCase):
    @staticmethod
    def mod(**data):
        return mod_loader.Mod("Mod", "", data=data)

    def test_it_names_each_value_that_is_different(self):
        app_harness.boot()
        name, stats = next(item for item in queries.read_shipped_json("building_library").items() if item[1].get("time"))
        tech = next(iter(queries.read_shipped_json("tech_tree")))
        new = self.mod(buildings={name: {"time": {"set": stats["time"] + 3}}}, research={tech: {"cost": {"add": 1}}},
                       rules={RULE: getattr(c, RULE) + 1}, units={"New Tank": {"based_on": "Light Tank"}})
        found = mod_compare.differences([], [new])
        self.assertIn(f"{stats['time']} → {stats['time'] + 3}", found["Buildings"][0])
        self.assertIn("New Tank: new", found["Units"])
        self.assertTrue(any("Research Cost" in line for line in found["Research"]))
        self.assertIn(mod_changes.RULES["TRUCK_ATK"].label, found["Rules: Combat"][0])
        self.assertIn("New Tank: removed", mod_compare.differences([new], [])["Units"])
        self.assertEqual(mod_compare.differences([new], [new]), {})

    def test_it_names_mods_with_different_code(self):
        app_harness.boot()
        first, second = (mod_loader.Mod("Code", "", code_files=["main.py"], code_hash=text) for text in "ab")
        self.assertEqual(mod_compare.differences([first], [second]), {"Different code": ["Code"]})
        self.assertEqual(mod_compare.differences([first], [first]), {})


if __name__ == "__main__":
    unittest.main()
