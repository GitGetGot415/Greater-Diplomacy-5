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

    def add_mod(self, filename, sandbox, *, running=False):
        # data/constants.py exists in every checkout, so the mod is valid.
        with open(os.path.join(self.mods_dir, filename), "w", encoding="utf-8") as f:
            f.write(f"# mod: target=data/constants.py sandbox={sandbox}\n")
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


if __name__ == "__main__":
    unittest.main()
