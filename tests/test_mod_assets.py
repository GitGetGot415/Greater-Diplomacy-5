"""The game must load a mod's images and sounds in place of its own, and keep its own when a mod's file is bad."""

import os
import types
import unittest
from unittest import mock

import pygame

from tests import app_harness

import data.constants as c
import mod_loader
from data.io import mod_assets
from ui import sound_effects


class AssetLookupTests(unittest.TestCase):
    def setUp(self):
        app_harness.boot()

    def use(self, *mods):
        patcher = mock.patch.object(mod_loader, "active_mods", return_value=[
            mod_loader.Mod(str(index), "", assets=assets) for index, assets in enumerate(mods)])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_last_mod_wins_in_the_source_tree_and_in_a_release(self):
        self.use({"images/Stack.png": "first"}, {"images/Stack.png": "second"}, {"images/Other.png": "third"})
        for path in (f"{c.ASSETS_DIR}/Stack.png", "assets/images/Stack.png", os.path.join("assets", "images", "Stack.png")):
            self.assertEqual(mod_assets.replacement(path), "second")
        self.assertIsNone(mod_assets.replacement("assets/images/Stick.png"))

    def test_the_game_keeps_its_own_file_when_a_mods_file_cannot_load(self):
        self.use({"images/Stack.png": "missing folder/missing.png"})
        own = pygame.image.load(f"{c.ASSETS_DIR}/Stack.png")
        self.assertEqual(mod_assets.load_image(f"{c.ASSETS_DIR}/Stack.png").get_size(), own.get_size())
        sound = types.SimpleNamespace(load=mock.Mock(side_effect=lambda path: int(path == "bad.wav")))
        self.use({"sounds/Back.wav": "bad.wav"})
        sound_effects.load_soloud_sound(sound, f"{c.SOUNDS_DIR}/Back.wav")
        self.assertEqual([call.args[0] for call in sound.load.call_args_list], ["bad.wav", f"{c.SOUNDS_DIR}/Back.wav"])


if __name__ == "__main__":
    unittest.main()
