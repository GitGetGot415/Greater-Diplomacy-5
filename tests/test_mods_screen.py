"""The Mods screen must show each mod's real state, without a restart or a click on the screen."""

import json
import os
import tempfile
import unittest
from unittest import mock

from tests import app_harness

import mod_loader
import data.constants as c
from data import mod_changes, queries
from screens.menus.mods import Mods

SANDBOX_LABELS = {"Restricted", "Unrestricted", "Restricting...", "Unrestricting...", "No Code"}


class ModsScreenStateTests(unittest.TestCase):
    def setUp(self):
        app_harness.boot()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.mods_dir = directory.name
        # Runs after the patches below stop, so the content is the game's own again.
        self.addCleanup(mod_changes.reload_content)
        for patcher in (
            mock.patch.object(mod_loader, "MODS_DIR", self.mods_dir),
            mock.patch.object(c, "MODS_DIR", self.mods_dir),
            mock.patch.object(mod_loader, "STATE_PATH", os.path.join(self.mods_dir, "enabled_mods.json")),
            mock.patch.object(mod_loader, "mod_folders", lambda: sorted(
                name for name in os.listdir(self.mods_dir) if os.path.isdir(os.path.join(self.mods_dir, name)))),
            mock.patch.object(mod_loader, "_active_mods", {}),
            mock.patch.object(mod_loader, "_active_sandbox", {}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, mod_id, file_name, content):
        path = os.path.join(self.mods_dir, mod_id, *file_name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))

    def add_mod(self, mod_id, sandbox="auto", *, running=False, code="VALUE = 1\n", data=None):
        self.write(mod_id, "mod.json", {"name": mod_id, "sandbox": sandbox})
        if code is not None:
            self.write(mod_id, "code/main.py", code)
        for name, changes in (data or {}).items():
            self.write(mod_id, f"data/{name}.json", changes)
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
        return next(el for el in screen.elements if getattr(el, "text", "").endswith(f" {mod_id}"))

    @staticmethod
    def notes(screen):
        return " ".join(text for parts, _x, _y in screen._row_subtext for text, _color in parts)

    @staticmethod
    def sandbox_button(screen):
        return next(el for el in screen.elements if getattr(el, "text", "") in SANDBOX_LABELS)

    def test_opening_the_screen_shows_a_mod_the_game_turned_off_elsewhere(self):
        self.add_mod("blocked", running=True)
        screen = self.open_screen()
        self.assertTrue(self.row(screen, "blocked").text.startswith("[TRUE]"))

        # The audit hook turns a blocked Restricted mod off from whatever screen it runs on.
        mod_loader.set_mod_enabled("blocked", False)
        screen.on_enter(None, None)

        self.assertTrue(self.row(screen, "blocked").text.startswith("[FALSE ON RESTART]"))

    def test_a_mod_that_asks_to_be_unrestricted_says_so_while_it_is_restricted(self):
        self.add_mod("needs_files", "off")
        info = mod_loader.describe_mod("needs_files")
        self.assertTrue(info["sandboxed"])
        self.assertTrue(info["requests_unrestricted"])
        self.assertIn("this mod asks to be Unrestricted", self.notes(self.open_screen()))

        mod_loader.set_mod_sandboxed("needs_files", False)
        self.assertFalse(mod_loader.describe_mod("needs_files")["requests_unrestricted"])
        self.assertNotIn("this mod asks to be Unrestricted", self.notes(self.open_screen()))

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
        self.row(screen, "code").callback()
        self.assertTrue(self.row(screen, "code").text.startswith("[TRUE ON RESTART]"))
        self.assertFalse(mod_loader.is_mod_active("code"))

    def test_a_data_mod_applies_when_the_player_turns_it_on_and_off(self):
        name, stats = next(iter(queries.get_unit_library().items()))
        before = stats["health"]
        self.add_mod("data_only", code=None, data={"units": {name: {"health": {"add": 7}}}})
        mod_loader.set_mod_enabled("data_only", False)
        screen = self.open_screen()
        self.assertTrue(self.sandbox_button(screen).disabled)

        self.row(screen, "data_only").callback()
        self.assertEqual(queries.get_unit_library()[name]["health"], before + 7)
        self.assertTrue(self.row(screen, "data_only").text.startswith("[TRUE]"))

        self.row(screen, "data_only").callback()
        self.assertEqual(queries.get_unit_library()[name]["health"], before)

    def test_a_broken_mod_shows_its_error_and_can_only_be_turned_off(self):
        for mod_id, path, text, error in (
                ("bad_code", "code/main.py", "def broken(:\n", "code/main.py: "),
                ("bad_data", "data/units.json", "{", "data/units.json is not valid JSON"),
                ("bad_target", "code/main.py", "from modding import after\n@after('data.gone.gone_function')\ndef f(_): pass\n",
                 "cannot find data.gone.gone_function")):
            with self.subTest(mod=mod_id):
                self.add_mod(mod_id)
                self.write(mod_id, path, text)
                screen = self.open_screen()
                self.assertIn(error, self.notes(screen))
                self.assertFalse(self.row(screen, mod_id).disabled)
                self.row(screen, mod_id).callback()
                self.assertFalse(mod_loader.is_mod_enabled(mod_id))
                self.assertTrue(self.row(screen, mod_id).disabled)

    def test_deleting_a_mod_removes_its_folder_and_settings(self):
        self.add_mod("old", code=None)
        screen = self.open_screen()
        screen.delete_item("old")
        self.assertFalse(os.path.exists(mod_loader.mod_path("old")))
        self.assertFalse(mod_loader.is_mod_enabled("old"))
        self.assertEqual(screen.mods, {})

    def test_the_help_button_explains_restricted_and_unrestricted_mods(self):
        screen = Mods()
        help_button = next(el for el in screen.elements if getattr(el, "text", "") == "?")
        with mock.patch("screens.menus.mods.dialogs.show_info") as show_info:
            help_button.callback()
        show_info.assert_called_once()
        title = show_info.call_args.args[0]
        self.assertIn("Restricted", title)
        self.assertIn("Unrestricted", title)


class MenuModsWarningTests(unittest.TestCase):
    """The main menu warns about mods before the Mods screen, until a mod is installed."""

    def setUp(self):
        self.menu = app_harness.boot()[0].states["MENU"]
        self.addCleanup(setattr, self.menu, "done", False)
        self.addCleanup(setattr, self.menu, "next_state", getattr(self.menu, "next_state", None))
        self.menu.done = False

    def press_mods(self, installed):
        with mock.patch.object(mod_loader, "mod_folders", return_value=installed), \
                mock.patch("screens.menus.menu.dialogs.ask_yes_no") as ask:
            self.menu.mods_btn.callback()
        return ask

    def test_without_mods_the_menu_asks_first_and_cancel_stays_on_the_menu(self):
        ask = self.press_mods([])
        ask.assert_called_once()
        self.assertFalse(self.menu.done)
        answer = ask.call_args.args[2]
        answer(False)
        self.assertFalse(self.menu.done)
        answer(True)
        self.assertEqual((self.menu.done, self.menu.next_state), (True, "MODS"))

    def test_with_a_mod_installed_the_menu_opens_the_mods_screen_at_once(self):
        ask = self.press_mods(["installed"])
        ask.assert_not_called()
        self.assertEqual((self.menu.done, self.menu.next_state), (True, "MODS"))


if __name__ == "__main__":
    unittest.main()
