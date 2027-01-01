"""Global rules from the Scripted Events editor forbid diplomatic outcomes for a whole game."""

import copy
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from tests.stub_map_screen import StubMapScreen
import data.constants as c
from data import queries
from data.map import load_map
from map_logic.ai import ai_evaluation
from map_logic.ai.scripted_events import process_scripted_events
from map_logic.actions import unit_actions
from map_logic.diplomacy import global_rules, restrictions, treaty_effects, volunteers, war_actions
from tests.test_scripted_diplomacy_actions import request
from map_logic.diplomacy.action_definitions import availability

ROOT = Path(__file__).resolve().parents[1]


def rule(country, rule_type, target, strength=global_rules.STRONG, bypass=True):
    return {"country": country, "rule": rule_type, "target": target, "strength": strength,
            "bypass_scripted_events": bypass}


class GlobalRuleTests(unittest.TestCase):
    def setUp(self):
        self.game = StubMapScreen(["A", "B", "C", "D", "P"], human_players=("A", "B"))
        self.game.world.scenario_settings["use_scripted_events"] = True

    def allowed(self, sender, target, action):
        return availability(self.game, sender, target, action).allowed

    def test_a_directional_rule_forbids_only_the_named_direction(self):
        self.game.world.global_rules = [rule("A", global_rules.DECLARE_WAR, "B")]

        result = availability(self.game, "A", "B", "WAR_DECLARATION")

        self.assertFalse(result.allowed)
        self.assertIn("may never", result.reason)
        self.assertTrue(self.allowed("B", "A", "WAR_DECLARATION"))

    def test_a_rule_with_an_end_stops_on_that_date_or_turn(self):
        time = self.game.world.time_manager
        time.year, time.month_index, time.day, time.total_turns = 1940, 5, 15, 10
        for until, allowed, wording in (
                ({"date": "1940-06-16"}, False, "before 1940-06-16"), ({"date": "1940-06-15"}, True, ""),
                ({"date": "1939-12-30"}, True, ""), ({"turn": 11}, False, "before turn 11"), ({"turn": 10}, True, "")):
            with self.subTest(until=until):
                self.game.world.global_rules = [{**rule("A", global_rules.DECLARE_WAR, "B"), "until": until}]
                result = availability(self.game, "A", "B", "WAR_DECLARATION")
                self.assertEqual(result.allowed, allowed)
                self.assertIn(wording, result.reason)
                self.assertNotIn("may never", result.reason)

    def test_disabling_scripted_events_disables_the_rules(self):
        self.game.world.global_rules = [rule("A", global_rules.DECLARE_WAR, "B")]
        self.game.world.scenario_settings["use_scripted_events"] = False

        self.assertTrue(self.allowed("A", "B", "WAR_DECLARATION"))

    def test_a_peace_rule_covers_the_members_a_leaders_peace_binds(self):
        self.game.set_faction("X", "C", "A")
        self.game.set_war("A", "B")
        self.game.set_war("C", "B")
        self.game.world.global_rules = [rule("A", global_rules.MAKE_PEACE, "B")]

        self.assertFalse(self.allowed("C", "B", "PEACE_TREATY"))
        self.assertFalse(self.allowed("B", "C", "PEACE_TREATY"))

    def test_a_faction_rule_covers_every_member_and_the_joiners_subjects(self):
        self.game.set_faction("X", "C", "B")
        self.game.world.nation_data["A"]["puppets"] = ["P"]
        self.game.world.nation_data["P"].update(master="A", puppet_type=c.PUPPET_TYPE_AUTONOMOUS)
        self.game.world.global_rules = [rule("B", global_rules.SHARE_FACTION, "P")]

        self.assertFalse(self.allowed("C", "A", "FACTION_INVITE"))
        self.assertFalse(self.allowed("A", "C", "JOIN_FACTION_REQ"))
        self.assertTrue(self.allowed("C", "D", "FACTION_INVITE"))

    def test_a_country_can_only_join_a_faction_that_has_the_named_country(self):
        self.game.set_faction("X", "C", "B")
        self.game.set_faction("Y", "D")
        self.game.world.global_rules = [rule("A", global_rules.JOIN_FACTION_WITHOUT, "B")]

        for leader, allowed in (("C", True), ("D", False)):
            with self.subTest(leader=leader):
                self.assertEqual(self.allowed(leader, "A", "FACTION_INVITE"), allowed)
                self.assertEqual(self.allowed("A", leader, "JOIN_FACTION_REQ"), allowed)
        self.assertTrue(self.allowed("D", "P", "FACTION_INVITE"))

    def test_a_country_can_only_start_a_faction_with_the_named_country(self):
        self.game.world.global_rules = [rule("A", global_rules.JOIN_FACTION_WITHOUT, "B")]

        for sender, target, allowed in (("A", "B", True), ("B", "A", True), ("A", "C", False), ("C", "A", False), ("C", "D", True)):
            with self.subTest(sender=sender, target=target):
                self.assertEqual(self.allowed(sender, target, "CREATE_FACTION"), allowed)

    def test_a_war_rule_covers_answering_a_call_to_arms(self):
        self.game.set_faction("X", "C", "A")
        self.game.set_war("C", "B")
        self.game.world.global_rules = [rule("A", global_rules.DECLARE_WAR, "B")]

        self.assertFalse(self.allowed("C", "A", "CALL_TO_ARMS"))
        self.assertFalse(self.allowed("A", "C", "JOIN_WARS"))

    def test_acceptance_is_refused_when_the_board_changed_while_the_offer_waited(self):
        self.game.set_faction("X", "C", "D")
        self.game.world.global_rules = [rule("A", global_rules.SHARE_FACTION, "B")]
        self.assertTrue(self.allowed("A", "C", "JOIN_FACTION_REQ"))
        queries.set_country_faction(self.game.world.nation_data, "B", "X")

        outcome = treaty_effects.apply_treaty_effect(self.game, "JOIN_FACTION_REQ", "A", "C")

        self.assertIn("may never", outcome.blocked)
        self.assertEqual(queries.get_country_faction('A', self.game.world.nation_data), "")

    def test_a_refused_trade_returns_the_proposers_escrow(self):
        self.game.world.global_rules = [rule("B", global_rules.TRADE, "A")]
        before = self.game.world.nation_data["A"]["materials"]

        outcome = treaty_effects.apply_treaty_effect(self.game, "TRADE", "A", "B", escrow={"materials": 50})

        self.assertTrue(outcome.blocked)
        self.assertEqual(self.game.world.nation_data["A"]["materials"], before + 50)

    def test_the_send_phase_drops_a_draft_written_before_the_rule(self):
        self.game.propose("A", "B", "WAR_DECLARATION")
        self.game.world.global_rules = [rule("A", global_rules.DECLARE_WAR, "B")]

        self.game.run_turn()

        self.assertFalse(queries.are_at_war("A", "B", self.game.world.nation_data))

    def test_crossed_white_peaces_do_not_settle_a_forbidden_peace(self):
        self.game.set_war("A", "B")
        self.game.propose("A", "B", "PEACE_TREATY")
        self.game.propose("B", "A", "PEACE_TREATY")
        self.game.world.global_rules = [rule("A", global_rules.MAKE_PEACE, "B")]

        self.game.run_turn()

        self.assertTrue(queries.are_at_war("A", "B", self.game.world.nation_data))

    def test_decent_and_weak_rules_bind_ai_senders_but_not_human_players(self):
        # A and B are human. C and D are AI.
        for strength in (global_rules.DECENT, global_rules.WEAK):
            with self.subTest(strength=strength):
                self.game.world.global_rules = [rule("A", global_rules.DECLARE_WAR, "C", strength),
                                          rule("C", global_rules.DECLARE_WAR, "A", strength)]

                self.assertTrue(self.allowed("A", "C", "WAR_DECLARATION"))
                self.assertFalse(self.allowed("C", "A", "WAR_DECLARATION"))

    def test_an_ai_refuses_and_cannot_accept_what_a_decent_rule_forbids(self):
        self.game.set_war("A", "C")
        self.game.world.global_rules = [rule("A", global_rules.MAKE_PEACE, "C", global_rules.DECENT)]
        self.assertTrue(self.allowed("A", "C", "PEACE_TREATY"))

        # The game passes country records that resolve to their world.
        nation_data = self.game.world.nation_data
        verdict = ai_evaluation.evaluate_verdict(nation_data, self.game.world.map_data, "C", "A", "PEACE_TREATY")
        outcome = treaty_effects.apply_treaty_effect(self.game, "PEACE_TREATY", "A", "C")

        self.assertFalse(verdict.accepted)
        self.assertIn("may never", verdict.reason)
        self.assertIn("may never", outcome.blocked)
        self.assertTrue(queries.are_at_war("A", "C", self.game.world.nation_data))

    def test_an_ai_may_accept_what_a_weak_rule_forbids(self):
        self.game.set_war("A", "C")
        self.game.world.global_rules = [rule("A", global_rules.MAKE_PEACE, "C", global_rules.WEAK)]
        self.assertFalse(self.allowed("C", "A", "PEACE_TREATY"))

        nation_data = self.game.world.nation_data
        verdict_check = global_rules.forbidden_reason(
            nation_data, "A", "C", "PEACE_TREATY", choices=(global_rules.Choice(True, accepting=True),))
        outcome = treaty_effects.apply_treaty_effect(self.game, "PEACE_TREATY", "A", "C")

        self.assertEqual(verdict_check, "")
        self.assertIsNone(outcome.blocked)
        self.assertFalse(queries.are_at_war("A", "C", self.game.world.nation_data))

    def test_decent_and_weak_rules_let_human_players_agree_with_each_other(self):
        for strength in (global_rules.DECENT, global_rules.WEAK):
            with self.subTest(strength=strength):
                self.game.world.global_rules = [rule("A", global_rules.TRADE, "B", strength)]
                accepting = global_rules.Choice(global_rules.is_ai_controlled(self.game, "B"), accepting=True)

                self.assertTrue(self.allowed("A", "B", "TRADE"))
                self.assertEqual(global_rules.forbidden_reason(
                    self.game, "A", "B", "TRADE", choices=(accepting,)), "")

    def test_scripted_events_break_a_rule_only_when_it_does_not_bypass_them(self):
        for bypass in (True, False):
            with self.subTest(bypass=bypass):
                self.game.world.global_rules = [rule("C", global_rules.DECLARE_WAR, "D", bypass=bypass)]

                self.assertFalse(self.allowed("C", "D", "WAR_DECLARATION"))
                self.assertEqual(
                    availability(self.game, "C", "D", "WAR_DECLARATION", scripted=True).allowed, not bypass)

    def test_a_scripted_declaration_reaches_war_when_the_rule_lets_events_through(self):
        self.game.world.global_rules = [rule("C", global_rules.DECLARE_WAR, "D", bypass=False)]
        self.game.world.nation_data["C"]["scripted_events"] = [request("WAR_DECLARATION", "D")]

        process_scripted_events(self.game)
        self.game.run_turn()

        self.assertTrue(queries.are_at_war("C", "D", self.game.world.nation_data))

    def test_a_scripted_declaration_is_skipped_when_the_rule_bypasses_events(self):
        self.game.world.global_rules = [rule("C", global_rules.DECLARE_WAR, "D")]
        self.game.world.nation_data["C"]["scripted_events"] = [request("WAR_DECLARATION", "D")]

        process_scripted_events(self.game)

        self.assertEqual(self.game.pending_action("C", "D"), "")

    def test_a_scripted_acceptance_follows_the_bypass_setting(self):
        self.game.world.global_rules = [rule("A", global_rules.TRADE, "C", global_rules.DECENT, bypass=False)]

        outcome = treaty_effects.apply_treaty_effect(self.game, "TRADE", "A", "C", scripted=True)
        self.assertIsNone(outcome.blocked)

        self.game.world.global_rules[0]["bypass_scripted_events"] = True
        outcome = treaty_effects.apply_treaty_effect(self.game, "TRADE", "A", "C", scripted=True)
        self.assertIn("may never", outcome.blocked)

    def test_find_rule_matches_mutual_rules_in_either_order(self):
        rules = [rule("A", global_rules.TRADE, "B"), rule("A", global_rules.GUARANTEE, "B")]

        self.assertTrue(global_rules.find_rule(rules, global_rules.TRADE, "B", "A"))
        self.assertTrue(global_rules.find_rule(rules, global_rules.GUARANTEE, "A", "B"))
        self.assertIsNone(global_rules.find_rule(rules, global_rules.GUARANTEE, "B", "A"))


class CountryRuleTests(unittest.TestCase):
    """Rules that limit what one country does on its own, without a target."""

    def setUp(self):
        self.game = StubMapScreen(["A", "B", "C"], human_players=("A",))
        self.world = self.game.world
        self.world.scenario_settings["use_scripted_events"] = True
        self.home, self.next_tile = self.game.home_of("A"), self.game.add_province("A")
        self.game.border(self.home["id"], self.next_tile["id"])
        self.unit = {"owner": "A", "type": "Infantry Type 1910", "health": 1, "max_health": 1}
        war_actions.finalize_war(self.world.map_data, self.world.nation_data, "B", "C")

    def allowed(self):
        """The country rules that let country A act now."""
        world = self.world
        results = {
            global_rules.MOVE_UNITS: queries.can_unit_move_step(self.unit, self.home, self.next_tile, world.nation_data,
                                                                context=self.game),
            global_rules.DISBAND_UNITS: not unit_actions.disband_error(self.game, self.home, self.unit),
            global_rules.RECRUIT_UNITS: not restrictions.recruitment_block_reason(self.game, "A"),
            global_rules.SEND_VOLUNTEERS: volunteers.can_offer(self.game, "A", "B")[0],
            global_rules.DECLARE_ANY_WAR: availability(self.game, "A", "B", "WAR_DECLARATION").allowed,
        }
        return {rule_type for rule_type, passed in results.items() if passed}

    def test_each_rule_stops_only_its_own_action_until_it_ends(self):
        every_rule = set(global_rules.COUNTRY_RULES)
        self.assertEqual(self.allowed(), every_rule)
        for rule_type in global_rules.COUNTRY_RULES:
            with self.subTest(rule_type):
                self.world.global_rules = [{**rule("A", rule_type, ""), "until": {"turn": 5}}]
                self.world.time_manager.total_turns = 4
                self.assertEqual(self.allowed(), every_rule - {rule_type})
                self.world.time_manager.total_turns = 5
                self.assertEqual(self.allowed(), every_rule)

    def test_a_decent_rule_does_not_bind_a_human_player(self):
        self.world.global_rules = [rule("A", rule_type, "", global_rules.DECENT) for rule_type in global_rules.COUNTRY_RULES]
        self.assertEqual(self.allowed(), set(global_rules.COUNTRY_RULES))
        self.game.session.active_players = []
        self.assertEqual(self.allowed(), set())

    def test_a_peace_rule_stops_while_the_country_is_at_war(self):
        for peace_only in (True, False):
            with self.subTest(peace_only=peace_only):
                self.world.global_rules = [{**rule("A", global_rules.MOVE_UNITS, ""), "peace_only": peace_only}]
                self.assertNotIn(global_rules.MOVE_UNITS, self.allowed())
        war_actions.finalize_war(self.world.map_data, self.world.nation_data, "C", "A")
        for peace_only in (True, False):
            with self.subTest(at_war=True, peace_only=peace_only):
                self.world.global_rules[0]["peace_only"] = peace_only
                self.assertEqual(global_rules.MOVE_UNITS in self.allowed(), peace_only)


class GlobalRuleSaveTests(unittest.TestCase):
    @staticmethod
    def built_in_map():
        base = ROOT / c.BASE_MAPS_DIR
        return next(base / name for name in sorted(os.listdir(base))
                    if (base / name / "map_data.json").is_file())

    def test_older_saves_have_no_rules_and_new_rules_survive_a_reload(self):
        source = self.built_in_map()
        _meta, provinces, _history = load_map.read_save_files(source)
        key, province = next(iter(provinces.items()))
        province = copy.deepcopy(province)
        province.update(owner="Fixture", units=[], unit_queue=[], building_queue=[])
        # A save written before global rules existed has no global_rules field.
        older = {"version": c.GAME_VERSION,
                 "date": {"year": c.START_YEAR, "month": 0, "day": 1, "total_turns": 0},
                 "nation_data": {"Fixture": {"is_playable": True}},
                 "player_country": "Fixture", "active_players": ["Fixture"]}
        settings = queries.get_default_scenario_settings()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(source / "id_map.png", root / "id_map.png")
            (root / "meta.json").write_text(json.dumps(older))
            (root / "map_data.json").write_text(json.dumps({key: province}))
            game = load_map.load_backend_state(root, skip_initial_income=True, scenario_settings=settings)
            self.assertEqual(game.world.global_rules, [])

            rules = [rule("Fixture", global_rules.MAKE_PEACE, "Other"),
                     {**rule("Fixture", global_rules.TRADE, "Other"), "until": {"date": "1941-01-01"}}]
            game.world.global_rules = copy.deepcopy(rules)
            (root / "meta.json").write_text(json.dumps(queries.build_save_dict(game, include_provinces=False)))
            restored = load_map.load_backend_state(root, skip_initial_income=True, scenario_settings=settings)
            self.assertEqual(restored.world.global_rules, rules)


if __name__ == "__main__":
    unittest.main()
