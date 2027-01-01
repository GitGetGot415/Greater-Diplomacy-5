"""Checks for scripts/benchmarks/ai_arena.py, the small map that screens rule-based AI changes.

Its results mean something only when the two countries of a battlefield start
equal, when a change reaches only the countries that have it, and when the same
rules on both sides give no difference.
"""

import importlib.util
import io
import os
import types
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from tests import app_harness  # noqa: F401  Sets up SDL without a window before the game imports.
from data import queries

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_tool():
    path = os.path.join(ROOT, "scripts", "benchmarks", "ai_arena.py")
    spec = importlib.util.spec_from_file_location("ai_arena", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ArenaMapTests(unittest.TestCase):
    def setUp(self):
        self.tool = load_tool()

    def test_the_two_sides_of_each_battlefield_are_mirror_images(self):
        provinces, ids, _rectangles = self.tool.build_provinces(3)
        by_id = {province["id"]: province for province in provinces.values()}
        mirror = {ids[index, side, column, row]: ids[index, 1 - side, column, row] for index, side, column, row in ids}
        self.assertEqual(len(by_id), len(ids))
        for tile, other in mirror.items():
            first, second = by_id[tile], by_id[other]
            self.assertEqual((first["terrain"], first["buildings"]), (second["terrain"], second["buildings"]))
            self.assertEqual({mirror[neighbor] for neighbor in first["neighbors"]}, set(second["neighbors"]))
            for neighbor in first["neighbors"]:
                self.assertIn(tile, by_id[neighbor]["neighbors"])

    def test_battlefields_do_not_touch(self):
        provinces, ids, _rectangles = self.tool.build_provinces(3)
        battlefield = {tile: place[0] for place, tile in ids.items()}
        for province in provinces.values():
            self.assertEqual({battlefield[neighbor] for neighbor in province["neighbors"]}, {battlefield[province["id"]]})


class RulesByCountryTests(unittest.TestCase):
    def setUp(self):
        self.tool = load_tool()

    def test_a_change_reaches_only_its_countries_and_is_removed_after(self):
        rules = types.SimpleNamespace(value="present")
        planner = types.SimpleNamespace(plan=lambda context, country: rules.value)
        original = planner.plan
        with patch.object(self.tool, "_planning_functions", lambda: ((planner, "plan", 1),)):
            with self.tool.rules_by_country([(rules, "value", "change")], {"First"}):
                self.assertEqual(planner.plan(None, "First"), "change")
                self.assertEqual(planner.plan(None, "Second"), "present")
            with self.assertRaises(ValueError):
                with self.tool.rules_by_country([(planner, "plan", None)], {"First"}):
                    pass
        self.assertEqual(rules.value, "present")
        self.assertIs(planner.plan, original)


class ArenaGameTests(unittest.TestCase):
    def test_equal_rules_give_no_difference_over_real_turns(self):
        tool = load_tool()
        turns = 2
        # Two battlefields are enough to cover both orders of the swap.
        with (patch.object(tool, "BATTLEFIELDS", tool.BATTLEFIELDS[-2:]), patch.dict(queries.get_settings()),
              redirect_stdout(io.StringIO())):
            games = {(0, swap): tool.play_game(0, swap, turns, [], log=True) for swap in (0, 1)}
            rows = tool.effects({key: measures for key, (measures, _lines) in games.items()})
        self.assertEqual(rows, {0: [(0.0, 0.0)], 1: [(0.0, 0.0)]})
        measures, lines = games[0, 0]
        self.assertTrue(all(army > 0 for _land, army in measures.values()))
        self.assertEqual(len(lines), turns * len(measures))


if __name__ == "__main__":
    unittest.main()
