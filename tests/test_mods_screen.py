"""The Mods screen must show each mod's real state, without a restart or a click on the screen."""

import os
import tempfile
import unittest
from unittest import mock

from tests import app_harness

import mod_loader
from screens.menus.mods import Mods

SANDBOX_LABELS = {"Restricted", "Unrestricted", "Restricting...", "Unrestricting..."}


class ModsScreenStateTests(unittest.TestCase):
    def setUp(self):
        app_harness.boot()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.mods_dir = directory.name
        for patcher in (
            mock.patch.object(mod_loader, "MODS_DIR", self.mods_dir),
            mock.patch.object(mod_loader, "STATE_PATH", os.path.join(self.mods_dir, "enabled_mods.json")),
            mock.patch.object(mod_loader, "mod_files", lambda: sorted(
                name for name in os.listdir(self.mods_dir) if name.endswith(".py"))),
            mock.patch.object(mod_loader, "_active_mods", set()),
            mock.patch.object(mod_loader, "_active_sandbox", {}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def add_mod(self, filename, sandbox, *, running=False, target="data/constants.py"):
        # data/constants.py exists in every checkout, so the mod is valid.
        with open(os.path.join(self.mods_dir, filename), "w", encoding="utf-8") as f:
            f.write(f"# mod: target={target} sandbox={sandbox}\n")
        mod_loader.set_mod_enabled(filename, True)
        if running:
            mod_loader._active_mods.add(filename)
            mod_loader._active_sandbox[filename] = True

    @staticmethod
    def row_text(screen, filename):
        return next(el.text for el in screen.elements if getattr(el, "text", "").endswith(f" {filename}"))

    @staticmethod
    def notes(screen):
        return " ".join(text for parts, _x, _y in screen._row_subtext for text, _color in parts)

    @staticmethod
    def sandbox_button(screen):
        return next(el for el in screen.elements if getattr(el, "text", "") in SANDBOX_LABELS)

    def test_opening_the_screen_shows_a_mod_the_game_turned_off_elsewhere(self):
        self.add_mod("blocked.py", "auto", running=True)
        screen = Mods()
        self.assertTrue(self.row_text(screen, "blocked.py").startswith("[TRUE]"))

        # The audit hook turns a blocked Restricted mod off from whatever screen it runs on.
        mod_loader.set_mod_enabled("blocked.py", False)
        screen.on_enter(None, None)

        self.assertTrue(self.row_text(screen, "blocked.py").startswith("[FALSE ON RESTART]"))

    def test_a_mod_that_asks_to_be_unrestricted_says_so_while_it_is_restricted(self):
        self.add_mod("needs_files.py", "off")
        info = mod_loader.describe_mod("needs_files.py")
        self.assertTrue(info["sandboxed"])
        self.assertTrue(info["requests_unrestricted"])
        self.assertIn("this mod asks to be Unrestricted", self.notes(Mods()))

        mod_loader.set_mod_sandboxed("needs_files.py", False)
        self.assertFalse(mod_loader.describe_mod("needs_files.py")["requests_unrestricted"])
        self.assertNotIn("this mod asks to be Unrestricted", self.notes(Mods()))

    def test_a_sandbox_on_mod_shows_the_restriction_it_runs_with_and_cannot_be_toggled(self):
        self.add_mod("always_restricted.py", "on", running=True)
        # A setting saved before the mod declared sandbox=on, or by an older build.
        mod_loader.set_mod_sandboxed("always_restricted.py", False)

        info = mod_loader.describe_mod("always_restricted.py")
        self.assertTrue(info["sandboxed"])
        self.assertEqual(info["sandboxed"], info["sandbox_active"])
        screen = Mods()
        self.assertEqual(self.sandbox_button(screen).text, "Restricted")
        self.assertTrue(self.sandbox_button(screen).disabled)


    def test_a_target_file_that_does_not_exist_is_reported_as_not_found(self):
        self.add_mod("missing.py", "auto", target="data/no_such_module.py")
        info = mod_loader.describe_mod("missing.py")
        self.assertFalse(info["valid"])
        self.assertEqual(info["error"], "target file not found: data/no_such_module.py")
        # A path outside the game folder keeps its own message.
        self.add_mod("outside.py", "auto", target="../outside.py")
        self.assertEqual(mod_loader.describe_mod("outside.py")["error"],
                         "target must be a .py file inside the game folder")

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
        with mock.patch.object(mod_loader, "mod_files", return_value=installed), \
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
        ask = self.press_mods(["installed.py"])
        ask.assert_not_called()
        self.assertEqual((self.menu.done, self.menu.next_state), (True, "MODS"))


if __name__ == "__main__":
    unittest.main()
