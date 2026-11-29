"""Checks for focus tree definitions and scenario storage."""

import copy
import json
import unittest

from data import queries
from data.map import load_map
from data.state_access import BackendState
from map_logic import focus_trees
from map_logic.actions.player_actions import PlayerActionError, PlayerActions
from map_logic.system32.turn_processor import snapshot_history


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


class FocusProgressTests(unittest.TestCase):
    def setUp(self):
        self.game = BackendState()
        self.world = self.game.world
        self.world.nation_data = {"A": {"materials": 0, "is_playable": True},
                                  "B": {"materials": 0, "is_playable": True}}
        self.world.map_data = {(1, 1): {"id": 1, "json_key": "A1", "owner": "A"},
                               (1, 2): {"id": 2, "json_key": "B1", "owner": "B"}}
        self.world.scenario_settings["use_focus_trees"] = True
        self.tree = {"survey": node("Survey") | {"rewards": {"materials": 10}},
                     "grants": node("Grants", prerequisites=("survey",), exclusive=("reserve",)) | {"priority": 1},
                     "reserve": node("Reserve", prerequisites=("survey",))}
        focus_trees.store_tree(self.world, None, self.tree)

    def test_turns_complete_once_and_inherited_progress_is_independent(self):
        with self.assertRaisesRegex(ValueError, "Requires Survey"):
            focus_trees.queue_focus(self.world, "A", "grants")
        focus_trees.queue_focus(self.world, "A", "survey")
        focus_trees.undo_selection(self.world, "A")
        focus_trees.tick(self.world)
        self.assertEqual(focus_trees.progress_for(self.world, "A"), {})
        focus_trees.queue_focus(self.world, "A", "survey")
        focus_trees.tick(self.world)
        self.assertEqual(focus_trees.progress_for(self.world, "A")["turns_remaining"], 1)
        snapshot_history(self.game)
        self.world.scenario_settings["use_focus_trees"] = False
        focus_trees.tick(self.world)
        self.assertEqual(self.world.nation_data["A"]["materials"], 0)
        self.world.scenario_settings["use_focus_trees"] = True
        focus_trees.tick(self.world)
        focus_trees.tick(self.world)
        self.assertEqual(self.world.nation_data["A"]["materials"], 10)
        self.assertEqual(focus_trees.progress_for(self.world, "A")["completed"], ["survey"])
        self.assertEqual(focus_trees.progress_for(self.world, "B"), {})
        past = self.world.history["0"]["nation_data"]["A"]
        self.assertEqual(past["focus_progress"], {"active": "survey", "turns_remaining": 1})

    def test_exclusive_branch_locks_when_the_other_focus_starts(self):
        self.world.nation_data["A"]["focus_progress"] = {"completed": ["survey"]}
        focus_trees.queue_focus(self.world, "A", "grants")
        focus_trees.tick(self.world)
        with self.assertRaisesRegex(ValueError, "Excluded by Grants"):
            focus_trees.queue_focus(self.world, "A", "reserve")

    def test_ai_uses_legal_priorities_and_leaves_the_player_alone(self):
        self.game.session.active_players = ["A"]
        self.world.nation_data["B"]["focus_progress"] = {"completed": ["survey"]}
        focus_trees.queue_ai_focuses(self.game)
        self.assertEqual(focus_trees.progress_for(self.world, "B")["queued"], "grants")
        self.assertEqual(focus_trees.progress_for(self.world, "A"), {})

    def test_player_intent_accepts_only_the_focus_id_and_cannot_skip_requirements(self):
        service = PlayerActions(self.game)
        command = {"type": "focus_selection", "focus_id": "survey"}
        for invalid in (command | {"turns_remaining": 0}, command | {"focus_id": "grants"},
                        command | {"focus_id": ["survey"]}, command | {"country_id": "B"}):
            with self.subTest(command=invalid), self.assertRaises(PlayerActionError):
                service.validate_draft("A", [invalid])
        with self.assertRaises(PlayerActionError):
            service.validate_draft("A", [command, command])
        validated = service.validate_draft("A", [command])
        service.apply_validated_drafts({"A": validated})
        self.assertEqual(focus_trees.progress_for(self.world, "A"), {"queued": "survey"})
        self.assertEqual(focus_trees.progress_for(self.world, "B"), {})
