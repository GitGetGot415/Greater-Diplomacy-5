"""Checks for focus tree definitions and scenario storage."""

import copy
import json
import unittest
from unittest.mock import patch

from data import migrations, queries
from data.map import load_map
from data.state_access import BackendState
from map_logic import focus_rules, focus_trees
from map_logic.actions import production_actions
from map_logic.actions.player_actions import PlayerActionError, PlayerActions
from map_logic.ai import scripted_events
from map_logic.system32.turn_processor import snapshot_history


def node(name, *, prerequisites=(), exclusive=()):
    return {"name": name, "turns": 2, "prerequisites": list(prerequisites), "exclusive": list(exclusive)}


MATERIALS_REWARD = {"kind": "grant_resources", "resource": "materials", "quantity": 10}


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
        default = {
            "survey": node("Survey"), "reserve": node("Reserve"),
            "grants": node("Grants", prerequisites=("survey", "reserve")) | {
                "prerequisite_mode": "any",
                "conditions": [{"kind": "date", "date": "1941-01-01", "operator": ">="}],
                "start_effects": [MATERIALS_REWARD, {"kind": "transfer_province", "provinces": [2], "country": None}],
                "effects": [{"kind": "grant_core", "provinces": [2, 3], "must_control": False},
                            MATERIALS_REWARD],
            },
        }
        events = [{"conditions": [{"kind": "has_claim", "provinces": [2, 3]}],
                   "actions": [{"kind": "grant_core", "provinces": [1]}]}]
        self.world.nation_data["A"]["scripted_events"] = events
        focus_trees.store_tree(self.world, None, default)
        custom = default | {"grants": default["grants"] | {"name": "Custom Grants"}}
        focus_trees.store_tree(self.world, "A", custom)
        encoded = json.loads(json.dumps(queries.build_save_dict(self.game, include_provinces=False)))
        migrations.upgrade_save(encoded, {})
        loaded = BackendState()
        loaded.world.nation_data = copy.deepcopy(encoded["nation_data"])
        load_map._restore_session_properties(loaded, encoded)

        for country in ("A", "B"):
            self.assertEqual(focus_trees.tree_for(loaded.world, country), focus_trees.tree_for(self.world, country))
        self.assertEqual(loaded.world.nation_data["A"]["scripted_events"], events)
        self.assertEqual(focus_trees.prerequisite_mode(focus_trees.tree_for(loaded.world, "B")["grants"]), "any")
        self.assertEqual(focus_trees.prerequisite_mode(focus_trees.tree_for(loaded.world, "A")["reserve"]), "all")
        self.assertNotIn("focus_tree", encoded["nation_data"]["B"])

        client = BackendState()
        load_map.apply_authoritative_snapshot(client, encoded)
        self.assertEqual(focus_trees.tree_for(client.world, "A"), custom)
        self.assertEqual(focus_trees.tree_for(client.world, "B"), default)

        snapshot_history(self.game)
        turn = self.world.time_manager.total_turns
        migrations.upgrade_history_turn(self.world.history[str(turn)], {})
        encoded["nation_data"]["A"].pop("focus_tree")
        self.assertTrue(load_map._apply_history_snapshot(encoded, self.world.history, turn))
        loaded.world.nation_data = encoded["nation_data"]
        load_map._restore_session_properties(loaded, encoded)
        self.assertEqual(focus_trees.tree_for(loaded.world, "A"), custom)
        self.assertEqual(focus_trees.tree_for(loaded.world, "B"), default)
        self.assertEqual(loaded.world.nation_data["A"]["scripted_events"], events)
        load_map._restore_session_properties(loaded, {"date": {"year": 2000, "month": 0, "day": 1}})
        self.assertEqual(focus_trees.tree_for(loaded.world, "B"), {})

    def test_alternatives_can_rejoin_and_later_require_one_specific_branch(self):
        tree = {
            "a": node("A", exclusive=("b",)),
            "b": node("B"),
            "join": node("Join", prerequisites=("a", "b")) | {"prerequisite_mode": "any"},
            "later": node("Later", prerequisites=("join", "b")),
        }
        focus_trees.validate_tree(tree)
        with self.assertRaises(ValueError):
            focus_trees.validate_tree(tree | {"join": node("Join", prerequisites=("a", "b"))})
        with self.assertRaises(ValueError):
            focus_trees.validate_tree(tree | {"later": node("Later", prerequisites=("join",), exclusive=("a", "b"))})
        with self.assertRaises(ValueError):
            focus_trees.validate_tree(tree | {"join": tree["join"] | {"prerequisite_mode": []}})


class FocusProgressTests(unittest.TestCase):
    def setUp(self):
        self.game = BackendState()
        self.world = self.game.world
        self.world.nation_data = {"A": {"materials": 0, "is_playable": True},
                                  "B": {"materials": 0, "is_playable": True}}
        self.world.map_data = {(1, 1): {"id": 1, "json_key": "A1", "owner": "A"},
                               (1, 2): {"id": 2, "json_key": "B1", "owner": "B"}}
        self.world.scenario_settings["use_focus_trees"] = True
        self.tree = {"survey": node("Survey") | {"effects": [MATERIALS_REWARD]},
                     "grants": node("Grants", prerequisites=("survey",), exclusive=("reserve",)) | {"priority": 1},
                     "reserve": node("Reserve", prerequisites=("survey",))}
        focus_trees.store_tree(self.world, None, self.tree)

    def resolve_focuses(self):
        focus_trees.start_queued(self.game)
        focus_trees.tick(self.game)

    def test_either_completed_focus_unlocks_the_same_authoritative_selection(self):
        tree = {
            "a": node("A", exclusive=("b",)),
            "b": node("B"),
            "join": node("Join", prerequisites=("a", "b")) | {"prerequisite_mode": "any", "priority": 1},
        }
        focus_trees.store_tree(self.world, None, tree)
        service = PlayerActions(self.game)
        choice = {"type": "focus_selection", "focus_id": "join"}
        with self.assertRaises(PlayerActionError):
            service.validate_draft("A", [choice])
        for completed in ("a", "b"):
            with self.subTest(completed=completed):
                self.world.nation_data["A"]["focus_progress"] = {"completed": [completed]}
                service.apply_validated_drafts({"A": service.validate_draft("A", [choice])})
                focus_trees.start_queued(self.game)
                self.assertEqual(focus_trees.progress_for(self.world, "A")["active"], "join")

        self.world.nation_data["B"]["focus_progress"] = {"completed": ["b"]}
        focus_trees.queue_ai_focuses(self.game)
        self.assertEqual(focus_trees.progress_for(self.world, "B")["queued"], "join")

    def test_exact_date_and_turn_are_checked_before_the_clock_advances(self):
        time = self.world.time_manager
        time.year, time.month_index, time.day, time.total_turns = 1941, 8, 30, 9
        self.tree["survey"]["turns"] = 1
        self.tree["survey"]["conditions"] = [
            {"kind": "date", "date": "1941-09-30", "operator": "=="},
            {"kind": "turn", "turn": 9, "operator": "<="},
        ]
        focus_trees.store_tree(self.world, None, self.tree)
        focus_trees.queue_focus(self.world, "A", "survey")
        focus_trees.start_queued(self.game)
        time.process_time(1)
        focus_trees.tick(self.game)
        self.assertEqual(focus_trees.progress_for(self.world, "A")["completed"], ["survey"])
        with self.assertRaises(ValueError):
            focus_trees.queue_focus(self.world, "B", "survey")
        self.assertIsNone(focus_rules.parse_date("1941-01-31"))

    def test_comparisons_use_scripted_variable_and_numeric_rules(self):
        self.world.nation_data["A"]["materials"] = 8
        self.world.script_variables = [{"name": "support", "type": "int", "value": "4"},
                                       {"name": "flag", "type": "string", "value": "yes"}]
        for entry in (
            {"kind": "resource_reserve", "resource": "materials", "operator": "<", "amount": 9},
            {"kind": "scenario_variable", "variable": "support", "operator": ">", "value": "3"},
            {"kind": "scenario_variable", "variable": "flag", "operator": "!=", "value": "no"},
        ):
            with self.subTest(entry=entry):
                self.assertEqual(focus_rules.first_unmet(self.world, "A", [entry]), "")
        self.assertEqual(focus_rules.condition_operators(self.world, focus_rules.CONDITIONS["scenario_variable"], "flag"), ("==", "!="))

    def test_scripted_actions_and_focus_rewards_share_variable_state(self):
        self.world.script_variables = [{"name": "support", "type": "int", "value": "2"}]
        run = scripted_events.EventRun(self.game, self.world, {"A"}, [], None)
        scripted_events._run_action(run, "A", {"kind": "modify_variable", "variable": "support", "operation": "Add", "value": "2"})
        condition = {"kind": "scenario_variable", "variable": "support", "operator": "==", "value": "4"}
        self.assertEqual(focus_rules.first_unmet(self.world, "A", [condition]), "")

        reward = {"kind": "modify_variable", "variable": "support", "operation": "Set", "value": "7"}
        self.assertEqual(list(focus_rules.apply_rewards(self.game, "A", [reward])), [])
        condition["value"] = "7"
        self.assertTrue(scripted_events._conditions_met(run, "A", [condition]))
        multiply = {**reward, "operation": "Multiply", "value": "3"}
        focus_rules.validate_entries([multiply], focus_rules.REWARDS)
        self.assertEqual(list(focus_rules.apply_rewards(self.game, "A", [multiply])), [])
        self.assertFalse(scripted_events._conditions_met(run, "A", [condition]))
        self.assertTrue(scripted_events._conditions_met(run, "A", [condition | {"value": "21"}]))

    def test_a_reversed_condition_names_what_is_missing(self):
        condition = {"kind": "at_war", "countries": ["B"], "negate": True}
        focus_rules.validate_entries([condition], focus_rules.CONDITIONS)
        self.assertEqual(focus_rules.first_unmet(self.world, "A", [condition]), "")
        self.world.nation_data["A"]["at_war_with"] = ["B"]
        self.assertIn("at peace with", focus_rules.first_unmet(self.world, "A", [condition]))
        with self.assertRaises(ValueError):
            focus_rules.validate_entries([condition | {"negate": "yes"}], focus_rules.CONDITIONS)

    def test_a_focus_can_change_the_name_and_color_of_its_country(self):
        rewards = [{"kind": "edit_name", "name_type": "leader_name", "value": "New Leader"}, {"kind": "edit_color", "color": [1, 2, 3]}]
        focus_rules.validate_entries(rewards, focus_rules.REWARDS)
        self.assertEqual(list(focus_rules.apply_rewards(self.game, "A", rewards)), [])
        country = self.world.nation_data["A"]
        self.assertEqual((country["leader_name"], country["color"]), ("New Leader", [1, 2, 3]))
        for color in ([1, 2], [1, 2, 256], "1,2,3"):
            with self.subTest(color=color), self.assertRaises(ValueError):
                focus_rules.validate_entries([{"kind": "edit_color", "color": color}], focus_rules.REWARDS)

    def test_turns_complete_once_and_inherited_progress_is_independent(self):
        with self.assertRaisesRegex(ValueError, "Requires Survey"):
            focus_trees.queue_focus(self.world, "A", "grants")
        focus_trees.queue_focus(self.world, "A", "survey")
        focus_trees.undo_selection(self.world, "A")
        self.resolve_focuses()
        self.assertEqual(focus_trees.progress_for(self.world, "A"), {})
        focus_trees.queue_focus(self.world, "A", "survey")
        self.resolve_focuses()
        self.assertEqual(focus_trees.progress_for(self.world, "A")["turns_remaining"], 1)
        snapshot_history(self.game)
        self.world.scenario_settings["use_focus_trees"] = False
        self.resolve_focuses()
        self.assertEqual(self.world.nation_data["A"]["materials"], 0)
        self.world.scenario_settings["use_focus_trees"] = True
        self.resolve_focuses()
        self.resolve_focuses()
        self.assertEqual(self.world.nation_data["A"]["materials"], 10)
        self.assertEqual(focus_trees.progress_for(self.world, "A")["completed"], ["survey"])
        self.assertEqual(focus_trees.progress_for(self.world, "B"), {})
        past = self.world.history["0"]["nation_data"]["A"]
        self.assertEqual(past["focus_progress"], {"active": "survey", "turns_remaining": 1})

    def test_start_conditions_are_shared_by_players_host_and_ai(self):
        self.game.session.active_players = ["B"]
        self.tree["survey"]["conditions"] = [{"kind": "resource_reserve", "resource": "materials", "operator": ">=", "amount": 20}]
        focus_trees.store_tree(self.world, None, self.tree)
        with self.assertRaises(ValueError):
            focus_trees.queue_focus(self.world, "A", "survey")
        with self.assertRaises(PlayerActionError):
            PlayerActions(self.game).validate_draft("A", [{"type": "focus_selection", "focus_id": "survey"}])
        focus_trees.queue_ai_focuses(self.game)
        self.assertEqual(focus_trees.progress_for(self.world, "A"), {})
        self.world.nation_data["A"]["materials"] = 20
        focus_trees.queue_ai_focuses(self.game)
        self.assertEqual(focus_trees.progress_for(self.world, "A")["queued"], "survey")

    def test_ordered_starting_and_completion_rewards_apply_once_at_each_stage(self):
        self.world.script_variables = [{"name": "support", "type": "int", "value": "0"}]
        set_value = {"kind": "modify_variable", "variable": "support", "operation": "Set", "value": "2"}
        multiply = {"kind": "modify_variable", "variable": "support", "operation": "Multiply", "value": "3"}
        skipped = {"kind": "grant_core", "provinces": [999]}
        self.tree["survey"]["start_effects"] = [set_value, skipped, multiply]
        self.tree["survey"]["effects"] = [multiply, skipped, set_value]
        focus_trees.store_tree(self.world, None, self.tree)
        focus_trees.queue_focus(self.world, "A", "survey")
        support = self.world.script_variables[0]
        self.assertEqual(support["value"], "0")

        focus_trees.start_queued(self.game)
        self.assertEqual(support["value"], "6")
        progress = focus_trees.progress_for(self.world, "A")
        self.assertEqual(len(progress["skipped_rewards"]["survey"]), 1)
        focus_trees.restore_trees(self.world, {"default_focus_tree": self.world.default_focus_tree})
        support["value"] = "7"
        self.resolve_focuses()
        self.assertEqual(support["value"], "7")
        self.resolve_focuses()
        self.assertEqual(support["value"], "2")
        self.assertEqual(len(progress["skipped_rewards"]["survey"]), 2)
        support["value"] = "9"
        self.resolve_focuses()
        self.assertEqual(support["value"], "9")

    def test_skipped_rewards_do_not_prevent_other_rewards_or_follow_ups(self):
        country = self.world.nation_data["A"]
        country["research"] = {"industry": 1}
        own_tile = self.world.map_data[(1, 1)]
        own_tile["cores"] = ["A"]
        self.world.id_to_province = {tile["id"]: tile for tile in self.world.map_data.values()}
        self.world.script_variables = [{"name": "settlement", "type": "int", "value": "0"}]
        self.tree["survey"]["turns"] = 1
        self.tree["survey"]["effects"] += [
            {"kind": "grant_core", "provinces": [1]},
            {"kind": "research_level", "technology": "industry", "level": 1},
            {"kind": "modify_variable", "variable": "settlement", "operation": "Set", "value": "1"},
        ]
        focus_trees.store_tree(self.world, None, self.tree)
        tree = {"industry": {"max_lvl": 1, "cost": 8}}
        with patch.object(queries, "get_tech_tree", return_value=tree):
            focus_trees.queue_focus(self.world, "A", "survey")
            self.resolve_focuses()
            self.resolve_focuses()

        progress = focus_trees.progress_for(self.world, "A")
        self.assertEqual(len(progress["skipped_rewards"]["survey"]), 2)
        self.assertEqual(progress["completed"], ["survey"])
        self.assertEqual(country["research"]["industry"], 1)
        self.assertEqual(own_tile["cores"], ["A"])
        self.assertEqual(country["materials"], 10)
        self.assertEqual(self.world.script_variables[0]["value"], "1")
        focus_trees.queue_focus(self.world, "A", "grants")
        snapshot_history(self.game)
        meta = {"date": {}}
        self.assertTrue(load_map._apply_history_snapshot(meta, self.world.history, 0))
        self.assertEqual(meta["nation_data"]["A"]["focus_progress"], progress)
        self.assertEqual(meta["script_variables"], self.world.script_variables)

    def test_core_reward_can_grant_a_core_without_changing_the_tiles_owner(self):
        foreign = self.world.map_data[(1, 2)]
        foreign["cores"] = ["B"]
        unclaimed = {"id": 3, "owner": "Unclaimed", "cores": []}
        self.world.id_to_province = {2: foreign, 3: unclaimed}
        reward = {"kind": "grant_core", "provinces": [2]}

        for guarded in (reward, reward | {"must_control": True}):
            self.assertTrue(list(focus_rules.apply_rewards(self.game, "A", [guarded])))
            self.assertEqual(foreign["cores"], ["B"])

        rewards = [reward | {"provinces": [target], "must_control": False} for target in (2, 3)]
        self.tree["survey"].update(turns=1, effects=rewards)
        focus_trees.store_tree(self.world, None, self.tree)
        focus_trees.queue_focus(self.world, "A", "survey")
        self.resolve_focuses()

        self.assertEqual((foreign["owner"], foreign["cores"]), ("B", ["B", "A"]))
        self.assertEqual((unclaimed["owner"], unclaimed["cores"]), ("Unclaimed", ["A"]))
        self.assertFalse(focus_trees.progress_for(self.world, "A").get("skipped_rewards"))

    def test_research_progress_uses_normal_prerequisites_and_completion(self):
        country = self.world.nation_data["A"]
        country["research_queue"] = [{"tech_name": "industry", "points_remaining": 5}]
        template = {"industry": {"max_lvl": 2, "cost": 8, "req": {"mechanics": 1}}}
        reward = {"kind": "research_progress", "technology": "industry", "level": 1, "points": 2}
        with patch.object(queries, "get_tech_tree", return_value=template):
            self.assertEqual(len(list(focus_rules.apply_rewards(self.game, "A", [reward]))), 1)
            self.assertEqual(country["research_queue"][0]["points_remaining"], 5)
            country["research"] = {"mechanics": 1}
            self.assertEqual(list(focus_rules.apply_rewards(self.game, "A", [reward])), [])
            self.assertEqual(country["research_queue"][0]["points_remaining"], 3)
            self.assertEqual(list(focus_rules.apply_rewards(self.game, "A", [reward | {"points": 10}])), [])
            self.assertEqual(country["research"]["industry"], 1)
            self.assertEqual(country["research_queue"], [])
            self.assertNotIn("industry", country.get("research_progress", {}))

    def test_transfer_checks_current_owner_and_claims_are_queued_once(self):
        self.world.map_data[(1, 3)] = {"id": 3, "owner": "B"}
        self.world.map_data[(1, 4)] = {"id": 4, "owner": "B"}
        self.world.id_to_province = {tile["id"]: tile for tile in self.world.map_data.values()}
        claim = {"kind": "queue_claim", "provinces": [2, 4]}
        transfer = {"kind": "transfer_province", "provinces": [2], "country": "B"}
        self.assertEqual(list(focus_rules.apply_rewards(self.game, "A", [claim])), [])
        run = scripted_events.EventRun(self.game, self.world, {"A", "B"}, [], None)
        country = self.world.nation_data["A"]
        queued_claims = list(country["claim_queue"])
        self.assertEqual([item["prov_id"] for item in queued_claims], [2, 4])
        scripted_events._run_action(run, "A", claim)
        self.assertEqual(country["claim_queue"], queued_claims)
        self.assertEqual(len(list(focus_rules.apply_rewards(self.game, "A", [claim]))), 2)
        tile = self.world.id_to_province[2]
        tile["owner"] = "C"
        self.assertEqual(len(list(focus_rules.apply_rewards(self.game, "A", [transfer]))), 1)
        self.assertEqual(tile["owner"], "C")
        tile["owner"] = "B"
        self.assertEqual(list(focus_rules.apply_rewards(self.game, "A", [transfer])), [])
        self.assertEqual(tile["owner"], "A")
        self.assertEqual(tile["_turn_start_owner"], "A")
        self.assertNotIn(2, self.world.nation_data["B"].get("claims", []))

        action = {"kind": "give_province", "country": "A", "provinces": [3], "must_control": True}
        third_tile = self.world.id_to_province[3]
        scripted_events._run_action(run, "A", action)
        self.assertEqual(third_tile["owner"], "B")
        scripted_events._run_action(run, "B", action)
        self.assertEqual(third_tile["owner"], "A")
        self.assertIn(3, self.world.nation_data["B"]["claims"])

        give_reward = {"kind": "give_province", "provinces": [2], "country": "B", "must_control": True}
        self.assertTrue(list(focus_rules.apply_rewards(self.game, "B", [give_reward | {"country": "A"}])))
        self.assertEqual(tile["owner"], "A")
        self.assertEqual(list(focus_rules.apply_rewards(self.game, "A", [give_reward])), [])
        self.assertEqual(tile["owner"], "B")
        self.assertIn(2, self.world.nation_data["A"]["claims"])

    def test_grouped_province_rules_require_every_condition_and_apply_each_eligible_reward(self):
        country = self.world.nation_data["A"]
        own = self.world.map_data[(1, 1)]
        second = {"id": 3, "owner": "A"}
        self.world.map_data[(1, 3)] = second
        self.world.id_to_province = {tile["id"]: tile for tile in self.world.map_data.values()}
        claims = {"provinces": [2, 3]}
        core = {"provinces": [2, 1, 3]}
        own["name"] = "Capital Region"
        self.assertEqual(focus_rules.describe(self.world, {"kind": "has_claim", **claims}, focus_rules.CONDITIONS),
                         "Hold a claim on Province 2, 3")
        self.assertEqual(focus_rules.describe(self.world, {"kind": "queue_claim", **claims}, focus_rules.REWARDS),
                         "Start a claim on Province 2, 3")
        self.assertEqual(focus_rules.describe(self.world, {"kind": "grant_core", **core}, focus_rules.REWARDS),
                         "Grant a core on Province 2, Capital Region, Province 3 (Must Control)")
        self.assertEqual(focus_rules.describe(self.world, {"kind": "grant_core", "provinces": [1, 2, 3]}, focus_rules.REWARDS),
                         "Grant a core on Capital Region, Province 2, 3 (Must Control)")
        condition = {"kind": "has_claim", **claims}
        reward = {"kind": "grant_core", **core}
        self.tree["survey"].update(turns=1, conditions=[condition], effects=[reward])
        focus_trees.store_tree(self.world, None, self.tree)
        country["claims"] = [2]
        with self.assertRaises(ValueError):
            focus_trees.queue_focus(self.world, "A", "survey")
        country["claims"].append(3)
        focus_trees.queue_focus(self.world, "A", "survey")
        self.resolve_focuses()
        self.assertEqual(own["cores"], ["A"])
        self.assertEqual(second["cores"], ["A"])
        self.assertEqual(len(focus_trees.progress_for(self.world, "A")["skipped_rewards"]["survey"]), 1)

        own["cores"].clear()
        second["cores"].clear()
        self.world.scenario_settings["use_scripted_events"] = True
        country["scripted_events"] = json.loads(json.dumps([{
            "trigger_type": "Both",
            "conditions": [condition],
            "actions": [reward],
        }]))
        country["claims"].remove(3)
        scripted_events.process_scripted_events(self.game)
        self.assertEqual((own["cores"], second["cores"]), ([], []))
        country["claims"].append(3)
        scripted_events.process_scripted_events(self.game)
        self.assertEqual((own["cores"], second["cores"]), (["A"], ["A"]))
        for bad in ([], 2, [2, 2], [-1]):
            with self.subTest(provinces=bad), self.assertRaises(ValueError):
                focus_rules.validate_entries([{"kind": "grant_core", "provinces": bad}], focus_rules.REWARDS)

    def test_transfer_from_any_owner_uses_the_same_settlement_for_focuses_and_events(self):
        self.world.nation_data["C"] = {}
        tile = self.world.map_data[(1, 2)]
        tile["owner"] = "C"
        other_tile = {"id": 3, "owner": "B"}
        self.world.map_data[(1, 3)] = other_tile
        self.world.id_to_province = {province["id"]: province for province in self.world.map_data.values()}
        reward = {"kind": "transfer_province", "provinces": [2], "country": None}
        focus_rules.validate_entries([reward], focus_rules.REWARDS)
        self.assertEqual(list(focus_rules.apply_rewards(self.game, "A", [reward])), [])
        self.assertTrue(list(focus_rules.apply_rewards(self.game, "A", [reward])))
        self.world.scenario_settings["use_scripted_events"] = True
        self.world.nation_data["A"]["scripted_events"] = [{
            "trigger_type": "Both", "conditions": [{"kind": "always"}],
            "actions": [reward | {"provinces": [3]}]}]
        scripted_events.process_scripted_events(self.game)
        for province, previous in ((tile, "C"), (other_tile, "B")):
            self.assertEqual(province["owner"], "A")
            self.assertEqual(province["_turn_start_owner"], "A")
            self.assertNotIn(province["id"], self.world.nation_data[previous].get("claims", []))
        with self.assertRaises(ValueError):
            focus_rules.validate_entries([{"kind": "give_province", "provinces": [2], "country": None,
                                           "must_control": True}], focus_rules.REWARDS)

    def test_construction_reward_uses_normal_queue_and_creates_no_refund(self):
        tile = self.world.map_data[(1, 1)]
        tile["cores"] = ["A"]
        self.world.id_to_province = {1: tile}
        queue = {"kind": "queue_building", "provinces": [1], "building": "Fixture Factory"}
        advance = {"kind": "advance_building", "provinces": [1], "building": "Fixture Factory", "turns": 2}
        with patch.object(queries, "get_building_library", return_value={"Fixture Factory": {"group": "industry"}}), \
                patch.object(queries, "get_building_required_tech", return_value=("", 0)), \
                patch.object(queries, "get_building_cost", return_value={"time": 4, "cost_materials": 10}):
            self.assertEqual(list(focus_rules.apply_rewards(self.game, "A", [queue, advance])), [])
            self.assertEqual(tile["building_queue"][0]["turns_remaining"], 2)
            production_actions.cancel_production(self.game, "A", tile, "building_queue", 0, authority="server")
        self.assertEqual(self.world.nation_data["A"]["materials"], 0)

    def test_exclusive_branch_locks_when_the_other_focus_starts(self):
        self.world.nation_data["A"]["focus_progress"] = {"completed": ["survey"]}
        focus_trees.queue_focus(self.world, "A", "grants")
        self.resolve_focuses()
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
