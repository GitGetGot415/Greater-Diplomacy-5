"""The Mods screen must show each mod's real state, without a restart or a click on the screen."""

import json
import os
import unittest
from unittest import mock

from tests import app_harness
from tests.temp_mods import use_temp_mods, write_mod_file

import mod_loader
import data.constants as c
from data import mod_changes, queries
from screens.menus.mods import Mods
from ui.widgets.content_browser import ContentRow

SANDBOX_LABELS = {"Restricted", "Unrestricted", "Restricting...", "Unrestricting..."}


class ModsScreenStateTests(unittest.TestCase):
    def setUp(self):
        app_harness.boot()
        self.mods_dir = use_temp_mods(self)

    def add_mod(self, mod_id, sandbox="auto", *, running=False, code="VALUE = 1\n", data=None):
        write_mod_file(mod_id, "mod.json", {"name": mod_id, "sandbox": sandbox})
        if code is not None:
            write_mod_file(mod_id, "code/main.py", code)
        for name, changes in (data or {}).items():
            write_mod_file(mod_id, f"data/{name}.json", changes)
        mod_loader.set_mod_enabled(mod_id, True)
        if running:
            mod_loader._active_mods[mod_id] = mod_loader.read_mod(mod_loader.mod_path(mod_id))
            mod_loader._active_sandbox[mod_id] = True

    @staticmethod
    def open_screen():
        screen = Mods()
        screen.on_enter(None, None)
        return screen

    @staticmethod
    def row(screen, mod_id):
        return next(el for el in screen.elements if isinstance(el, ContentRow) and el.text == mod_id)

    def switch(self, screen, mod_id):
        """The ON/OFF button beside a mod's row."""
        row = self.row(screen, mod_id)
        return next(el for el in screen.elements if getattr(el, "text", "") in ("ON", "OFF") and el.rect.y == row.rect.y)

    @staticmethod
    def restart(mod_id):
        return mod_loader.describe_mod(mod_id)["restart"]

    @staticmethod
    def details(screen):
        """The text of the selected mod, with the note beside its Restricted button."""
        parts = [part[0] if isinstance(part, tuple) else part for part in screen.selected_detail_texts()]
        return " ".join([*parts, screen.access_note(screen.selected_info)[0]])

    @staticmethod
    def sandbox_button(screen):
        return next((el for el in screen.elements if getattr(el, "text", "") in SANDBOX_LABELS), None)

    def test_opening_the_screen_shows_a_mod_the_game_turned_off_elsewhere(self):
        self.add_mod("blocked", running=True)
        screen = self.open_screen()
        self.assertEqual((self.switch(screen, "blocked").text, screen.restart_text), ("ON", ""))

        # The audit hook turns a blocked Restricted mod off from whatever screen it runs on.
        mod_loader.set_mod_enabled("blocked", False)
        screen.on_enter(None, None)

        self.assertEqual((self.switch(screen, "blocked").text, self.restart("blocked")), ("OFF", "off"))
        self.assertIn("blocked", screen.restart_text)

    def test_a_mod_that_asks_to_be_unrestricted_says_so_while_it_is_restricted(self):
        self.add_mod("needs_files", "off")
        info = mod_loader.describe_mod("needs_files")
        self.assertTrue(info["sandboxed"])
        self.assertTrue(info["requests_unrestricted"])
        self.assertIn("This mod asks to be Unrestricted", self.details(self.open_screen()))

        mod_loader.set_mod_sandboxed("needs_files", False)
        self.assertFalse(mod_loader.describe_mod("needs_files")["requests_unrestricted"])
        self.assertNotIn("This mod asks to be Unrestricted", self.details(self.open_screen()))

    def test_a_sandbox_on_mod_shows_the_restriction_it_runs_with_and_cannot_be_toggled(self):
        self.add_mod("always_restricted", "on", running=True)
        # A setting saved before the mod declared sandbox=on, or by an older build.
        mod_loader.set_mod_sandboxed("always_restricted", False)

        info = mod_loader.describe_mod("always_restricted")
        self.assertTrue(info["sandboxed"])
        self.assertEqual(info["sandboxed"], info["sandbox_active"])
        screen = self.open_screen()
        self.assertEqual(self.sandbox_button(screen).text, "Restricted")
        self.assertTrue(self.sandbox_button(screen).disabled)

    def test_a_mod_with_code_waits_for_a_restart(self):
        self.add_mod("code")
        mod_loader.set_mod_enabled("code", False)
        screen = self.open_screen()
        self.switch(screen, "code").callback()
        self.assertEqual((self.switch(screen, "code").text, self.restart("code")), ("ON", "on"))
        self.assertIn("code", screen.restart_text)
        self.assertFalse(mod_loader.is_mod_active("code"))

    def test_changed_code_and_access_of_a_running_mod_wait_for_a_restart(self):
        self.add_mod("code", running=True)
        self.assertIsNone(self.restart("code"))
        mod_loader.set_mod_sandboxed("code", False)
        self.assertEqual(self.restart("code"), "changes")
        mod_loader.set_mod_sandboxed("code", True)
        self.assertIsNone(self.restart("code"))
        write_mod_file("code", "code/main.py", "VALUE = 2\n")
        self.assertEqual(self.restart("code"), "changes")

    def test_images_wait_for_a_restart_until_they_match_the_start_of_the_game(self):
        self.add_mod("art", code=None)
        write_mod_file("art", "assets/images/Stack.png", "")
        mod_changes.reload_content()
        self.assertEqual(self.restart("art"), "changes")
        mod_loader.set_mod_enabled("art", False)
        mod_changes.reload_content()
        self.assertIsNone(self.restart("art"))

        # The game started with these images, so they stay until a restart.
        mod_loader._start_assets["art"] = mod_loader._asset_stamps(mod_loader.read_mod(mod_loader.mod_path("art")).assets)
        self.assertEqual(self.restart("art"), "changes")
        mod_loader.set_mod_enabled("art", True)
        mod_changes.reload_content()
        self.assertIsNone(self.restart("art"))

    def test_the_details_show_the_author_the_description_and_the_content(self):
        rule = next(iter(mod_changes.RULES))
        self.add_mod("full", data={mod_changes.RULES_FILE: {rule: 1}})
        write_mod_file("full", "mod.json", {"name": "full", "author": "Someone", "description": "What it does."})
        write_mod_file("full", "assets/sounds/click.wav", "")
        screen = self.open_screen()
        self.assertEqual(screen.selected_info["author"], "Someone")
        text = self.details(screen)
        self.assertIn("What it does.", text)
        self.assertIn("Changes: Code, Rules, Sounds", text)
        screen.draw(app_harness.boot()[1])

    def test_a_data_mod_applies_when_the_player_turns_it_on_and_off(self):
        name, stats = next(iter(queries.get_unit_library().items()))
        before = stats["health"]
        self.add_mod("data_only", code=None, data={"units": {name: {"health": {"add": 7}}}})
        mod_loader.set_mod_enabled("data_only", False)
        screen = self.open_screen()
        self.assertIsNone(self.sandbox_button(screen))

        self.switch(screen, "data_only").callback()
        self.assertEqual(queries.get_unit_library()[name]["health"], before + 7)
        self.assertEqual((self.switch(screen, "data_only").text, screen.restart_text), ("ON", ""))

        self.switch(screen, "data_only").callback()
        self.assertEqual(queries.get_unit_library()[name]["health"], before)

    def test_a_broken_mod_shows_its_error_and_can_only_be_turned_off(self):
        for mod_id, path, text, error in (
                ("bad_code", "code/main.py", "def broken(:\n", "code/main.py: "),
                ("bad_data", "data/units.json", "{", "data/units.json is not valid JSON"),
                ("bad_target", "code/main.py", "from modding import after\n@after('data.gone.gone_function')\ndef f(_): pass\n",
                 "cannot find data.gone.gone_function")):
            with self.subTest(mod=mod_id):
                self.add_mod(mod_id)
                write_mod_file(mod_id, path, text)
                screen = self.open_screen()
                screen.select_entry(next(entry for entry in screen.entries if entry.name == mod_id))
                self.assertIn(error, self.details(screen))
                self.assertFalse(self.switch(screen, mod_id).disabled)
                screen.activate_selected()
                self.assertFalse(mod_loader.is_mod_enabled(mod_id))
                self.assertTrue(self.switch(screen, mod_id).disabled)
                screen.activate_selected()
                self.assertFalse(mod_loader.is_mod_enabled(mod_id))

    def test_deleting_a_mod_removes_its_folder_and_settings(self):
        self.add_mod("old", code=None)
        screen = self.open_screen()
        screen.delete_item("old")
        self.assertFalse(os.path.exists(mod_loader.mod_path("old")))
        self.assertFalse(mod_loader.is_mod_enabled("old"))
        self.assertEqual((screen.entries, screen.selected_entry), ([], None))

    def test_the_help_beside_the_restricted_button_explains_it(self):
        self.add_mod("code")
        self.add_mod("data_only", code=None)
        screen = self.open_screen()
        for mod_id, explained in (("code", [False, True]), ("data_only", [False])):
            with self.subTest(mod=mod_id), mock.patch("screens.menus.mods.dialogs.show_info") as show_info:
                screen.select_entry(next(entry for entry in screen.entries if entry.name == mod_id))
                for element in screen.elements:
                    if getattr(element, "text", "") == "?":
                        element.callback()
                self.assertEqual(["Unrestricted" in call.args[0] + call.args[1] for call in show_info.call_args_list], explained)


class MenuModsButtonTests(unittest.TestCase):
    def setUp(self):
        self.menu = app_harness.boot()[0].states["MENU"]
        self.addCleanup(setattr, self.menu, "done", False)
        self.addCleanup(setattr, self.menu, "next_state", getattr(self.menu, "next_state", None))

    def test_the_menu_opens_the_mods_screen_without_a_warning(self):
        for installed in ([], ["installed"]):
            self.menu.done = False
            with self.subTest(installed=installed), mock.patch.object(mod_loader, "mod_folders", return_value=installed), \
                    mock.patch("screens.menus.menu.dialogs.ask_yes_no") as ask:
                self.menu.mods_btn.callback()
                ask.assert_not_called()
                self.assertEqual((self.menu.done, self.menu.next_state), (True, "MODS"))


if __name__ == "__main__":
    unittest.main()
