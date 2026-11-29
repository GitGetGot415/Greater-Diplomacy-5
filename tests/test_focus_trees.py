"""Checks for focus tree definitions and scenario storage."""

import copy
import json
import unittest

from data import queries
from data.map import load_map
from data.state_access import BackendState
from map_logic import focus_trees


def node(name, *, prerequisites=(), exclusive=()):
    return {"name": name, "turns": 2, "prerequisites": list(prerequisites), "exclusive": list(exclusive)}


class FocusTreeDefinitionsTests(unittest.TestCase):
    def setUp(self):
        self.game = BackendState()
        self.world = self.game.world
        self.world.nation_data = {"A": {}, "B": {}, "C": {}}

    def test_country_tree_overrides_shared_default_until_removed(self):
        default = {"survey": node("Survey")}
        custom = {"reserve": node("Reserve")}
        focus_trees.store_tree(self.world, None, default)
        focus_trees.store_tree(self.world, "A", custom)

        self.assertEqual(focus_trees.tree_for(self.world, "A"), custom)
        self.assertIs(focus_trees.tree_for(self.world, "B"), focus_trees.tree_for(self.world, "C"))
        self.assertEqual(focus_trees.tree_for(self.world, "B"), default)
        self.assertEqual(focus_trees.tree_for(self.world, "Unclaimed"), {})
        focus_trees.store_tree(self.world, "A", {})
        self.assertEqual(focus_trees.tree_for(self.world, "A"), default)

    def test_invalid_edit_leaves_previous_tree_intact(self):
        saved = {"survey": node("Survey")}
        focus_trees.store_tree(self.world, None, saved)
        cyclic = {"a": node("A", prerequisites=("b",)), "b": node("B", prerequisites=("a",))}
        missing = {"a": node("A", prerequisites=("b",))}
        unreachable = {"a": node("A", exclusive=("b",)), "b": node("B"),
                       "c": node("C", prerequisites=("a",)), "d": node("D", prerequisites=("b", "c"))}

        for invalid in (cyclic, missing, unreachable):
            with self.subTest(tree=invalid), self.assertRaises(ValueError):
                focus_trees.store_tree(self.world, None, invalid)
            self.assertEqual(self.world.default_focus_tree, saved)

    def test_serialized_default_and_custom_trees_restore_with_legacy_defaults(self):
        focus_trees.store_tree(self.world, None, {"survey": node("Survey")})
        focus_trees.store_tree(self.world, "A", {"reserve": node("Reserve")})
        encoded = json.loads(json.dumps(queries.build_save_dict(self.game, include_provinces=False)))
        loaded = BackendState()
        loaded.world.nation_data = copy.deepcopy(encoded["nation_data"])
        load_map._restore_session_properties(loaded, encoded)

        for country in ("A", "B"):
            self.assertEqual(focus_trees.tree_for(loaded.world, country), focus_trees.tree_for(self.world, country))
        self.assertNotIn("focus_tree", encoded["nation_data"]["B"])
        load_map._restore_session_properties(loaded, {"date": {"year": 2000, "month": 0, "day": 1}})
        self.assertEqual(focus_trees.tree_for(loaded.world, "B"), {})
