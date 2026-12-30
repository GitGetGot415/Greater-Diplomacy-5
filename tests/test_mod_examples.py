"""The example mods and the modding guide must work with the current game."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import app_harness
from tests.temp_mods import use_temp_mods

import mod_loader
import modding
from data import mod_changes

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "documentation" / "modding"
EXAMPLES = sorted(path for path in (GUIDE / "examples").iterdir() if path.is_dir())

#: Starts the real game with the mods of argv[1], as main.py does.
RUNNER = """
import os, sys
sys.path.insert(0, ".")
import mod_loader
mod_loader.MODS_DIR = sys.argv[1]
mod_loader.STATE_PATH = os.path.join(sys.argv[1], "enabled_mods.json")
import main
main._import_project_modules()
from data.queries.tech import get_unmodified_research_points
import data.constants as c
import modding
mod_loader.run_code(main)
assert not mod_loader._broken_mods, mod_loader._broken_mods
import pygame
pygame.init()
main.ui_bars.set_display_mode((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
main.fonts.init_fonts(c.FONT_PATH_DEFAULT)
from data.map.load_map import load_backend_state
context = load_backend_state(sys.argv[2], is_scenario=True)
for event in ("turn_ended", "turn_ended"):
    modding.emit(event, context)
print("TURNS", context.world.mod_data)
print("RESEARCH", get_unmodified_research_points(2) / (c.BASE_RESEARCH_POINTS_PER_DAY * 2))
print("BUTTONS", sum(getattr(element, "text", "") == "Campaign Diary" for element in main.Credits().elements))
print("NOTICES", modding.notices)
"""


class ExampleModTests(unittest.TestCase):
    def test_the_data_of_each_example_fits_the_game(self):
        app_harness.boot()
        folder = use_temp_mods(self)
        self.assertTrue(EXAMPLES)
        for example in EXAMPLES:
            with self.subTest(example=example.name):
                shutil.copytree(example, os.path.join(folder, example.name))
                mod = mod_loader.read_mod(mod_loader.mod_path(example.name))
                self.assertIsNone(mod.error)
                if mod.has_code:
                    continue
                mod_loader.set_mod_enabled(mod.id, True)
                mod_changes.reload_content()
                self.assertTrue(mod_loader.is_mod_active(mod.id))
                self.assertEqual(mod_changes.problems(mod.id), [])
                self.assertEqual(len(mod_changes.events()), len(mod.data.get("events", {})))

    def test_the_code_example_runs_restricted_in_the_real_game(self):
        app_harness.boot()
        with tempfile.TemporaryDirectory() as folder:
            shutil.copytree(GUIDE / "examples" / "campaign_diary", os.path.join(folder, "campaign_diary"))
            with open(os.path.join(folder, "enabled_mods.json"), "w", encoding="utf-8") as f:
                f.write('{"campaign_diary": {"enabled": true, "sandboxed": true}}')
            process = subprocess.run([sys.executable, "-c", RUNNER, folder, app_harness.SCENARIO_PATH], cwd=ROOT, timeout=90,
                                     capture_output=True, text=True, encoding="utf-8", errors="replace",
                                     env={**os.environ, "SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy"})
        output = process.stdout + process.stderr
        self.assertEqual(process.returncode, 0, output[-3000:])
        for line in ("TURNS {'campaign_diary': {'turns': 2}}", "RESEARCH 2.0", "BUTTONS 1", "NOTICES []"):
            self.assertIn(line, output)

    def test_the_guide_names_every_event_and_only_real_targets(self):
        text = (GUIDE / "MODDING.md").read_text(encoding="utf-8")
        self.assertEqual({name for name in modding.EVENTS if f"| `{name}` |" not in text}, set())
        for target in re.findall(r'@(?:before|after|wrap|replace)\("([^"]+)"\)', text):
            self.assertEqual(mod_loader.find_target(target), target)
        for link in re.findall(r"\]\((examples/[^)]+)\)", text):
            self.assertTrue((GUIDE / link).is_dir(), link)


if __name__ == "__main__":
    unittest.main()
