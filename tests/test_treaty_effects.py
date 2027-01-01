"""Pins the rules for an accepted diplomatic proposal.

diplomacy_processor used to implement this switch twice -- once for a proposal
a player accepted, once for one an AI accepted -- and the copies had drifted.
These tests assert the surviving implementation behaves identically whichever
side accepted, and cover the three divergences that were fixed rather than
preserved.
"""

import data.constants as c
from data import queries
import unittest
from unittest.mock import patch

from tests.diplomacy_fixtures import trade_terms
from tests.stub_map_screen import StubMapScreen
from tests.test_ai_responses import lines_for

from map_logic.ai import ai_evaluation, ai_opinion, ai_prompts
from map_logic.diplomacy import action_definitions, diplomacy_messages, diplomacy_processor, diplomacy_upkeep, treaty_effects, volunteers


class TreatyEffectTests(unittest.TestCase):
    def world(self, *countries):
        return StubMapScreen(countries or ("A", "B"))

    def apply(self, host, action, proposer="A", accepter="B", params=None):
        return treaty_effects.apply_treaty_effect(host, action, proposer, accepter, params)

    # -- the fixed divergences -------------------------------------------

    def test_puppet_trade_creates_the_puppet(self):
        """Regression: the AI-accepted branch transferred the resources but
        never called assign_puppet, so an accepted puppet-trade produced no
        puppet at all."""
        host = self.world()
        self.apply(host, "TRADE", params=trade_terms("A", "B", puppet="B"))
        self.assertEqual(host.world.nation_data["B"]["master"], "A")
        self.assertIn("B", host.world.nation_data["A"]["puppets"])

    def test_puppet_trade_the_other_way_round(self):
        host = self.world()
        self.apply(host, "TRADE", params=trade_terms("A", "B", puppet="A"))
        self.assertEqual(host.world.nation_data["A"]["master"], "B")
        self.assertIn("A", host.world.nation_data["B"]["puppets"])

    def test_plain_trade_creates_no_puppet(self):
        host = self.world()
        self.apply(host, "TRADE", params=trade_terms("A", "B", give_materials=10))
        self.assertEqual(host.world.nation_data["B"].get("master", ""), "")

    def test_accepting_peace_says_something(self):
        """Regression: this looked up an ACCEPT_PEACE fallback that was never
        defined, so the reply was delivered with no content."""
        host = self.world()
        host.set_war("A", "B")
        outcome = self.apply(host, "PEACE_TREATY")
        self.assertTrue(outcome.canned, "peace acceptance produced an empty message")
        self.assertIn("ACCEPT_PEACE", ai_prompts.AI_FALLBACK_RESPONSES)

    # -- goodwill from trades ---------------------------------------------

    def trading_world(self, income=1000):
        """Two countries with equal income, so a trade is a share of one turn's output."""
        host = self.world()
        host.economies = {name: {"total_inc": {"materials": income, "fuel": income}, "upkeep": {}} for name in ("A", "B")}
        for name in ("A", "B"):
            host.world.nation_data[name].update(materials=0, fuel=0)
        return host

    def goodwill(self, host, country, partner):
        mods = host.world.nation_data[country].get("temp_modifiers", {}).get(partner, {})
        return queries.modifier_value(mods.get("recent_trade", 0))

    def test_a_gift_improves_only_the_receivers_opinion(self):
        host = self.trading_world()
        before = queries.get_relation_score("B", "A", host.world.nation_data)
        self.apply(host, "TRADE", params=trade_terms("A", "B", give_materials=1000, give_fuel=1000))
        self.assertEqual(self.goodwill(host, "B", "A"), c.REL_MOD_TRADE_GAIN)
        self.assertEqual(self.goodwill(host, "A", "B"), 0)
        self.assertEqual(queries.get_relation_score("B", "A", host.world.nation_data), before + c.REL_MOD_TRADE_GAIN)

    def test_a_trade_that_suits_both_sides_improves_both_opinions(self):
        host = self.trading_world()
        host.economies["A"]["upkeep"] = {"fuel": 1000}
        host.economies["B"]["upkeep"] = {"materials": 1000}
        self.apply(host, "TRADE", params=trade_terms("A", "B", give_materials=1000, take_fuel=1000))
        self.assertGreater(self.goodwill(host, "A", "B"), 0)
        self.assertGreater(self.goodwill(host, "B", "A"), 0)

    def test_a_tiny_gift_earns_no_goodwill(self):
        host = self.trading_world(income=1000000)
        self.apply(host, "TRADE", params=trade_terms("A", "B", give_materials=1))
        self.assertEqual(self.goodwill(host, "B", "A"), 0)

    def test_trade_goodwill_stacks_to_its_limit_and_fades(self):
        host = self.trading_world()
        for _ in range(c.REL_MOD_MAX_TRADE_GAIN // c.REL_MOD_TRADE_GAIN + 1):
            self.apply(host, "TRADE", params=trade_terms("A", "B", give_materials=1000, give_fuel=1000))
        self.assertEqual(self.goodwill(host, "B", "A"), c.REL_MOD_MAX_TRADE_GAIN)
        diplomacy_upkeep.decay_modifiers_and_truces(host)
        self.assertEqual(self.goodwill(host, "B", "A"), c.REL_MOD_MAX_TRADE_GAIN - 1)

    def test_goodwill_counts_only_what_can_be_delivered(self):
        host = self.trading_world()
        host.economies["A"]["total_inc"] = {"materials": 0, "fuel": 0}
        self.apply(host, "TRADE", params=trade_terms("A", "B", give_materials=1000, give_fuel=1000))
        self.assertEqual(self.goodwill(host, "B", "A"), 0)

    def test_goodwill_does_not_depend_on_the_current_opinion(self):
        host = self.trading_world()
        host.economies["B"]["upkeep"] = {"materials": 1000}
        queries.add_temporary_modifier("B", "A", "general", 150, host.world.nation_data)
        neutral = self.trading_world()
        neutral.economies["B"]["upkeep"] = {"materials": 1000}
        for game in (host, neutral):
            self.apply(game, "TRADE", params=trade_terms("A", "B", give_materials=1000, take_fuel=1000))
        self.assertGreater(self.goodwill(host, "B", "A"), 0)
        self.assertEqual(self.goodwill(host, "B", "A"), self.goodwill(neutral, "B", "A"))

    def test_a_blocked_trade_earns_no_goodwill(self):
        host = self.trading_world()
        host.set_war("A", "B")
        self.apply(host, "TRADE", params=trade_terms("A", "B", give_materials=1000))
        self.assertEqual(self.goodwill(host, "B", "A"), 0)

    def test_a_wartime_trade_accepted_by_ai_is_blocked_and_its_escrow_returned(self):
        """Even a scripted AI acceptance cannot execute an enemy's trade."""
        host = self.world()
        host.set_war("A", "B")
        before = (int(host.world.nation_data["A"].get("materials", 0) or 0),
                  int(host.world.nation_data["B"].get("fuel", 0) or 0))
        outcome = treaty_effects.apply_treaty_effect(
            host, "TRADE", "A", "B", trade_terms("A", "B", give_materials=500, take_fuel=100),
            escrow={"materials": 500})
        self.assertIn(outcome.blocked, lines_for("TRADE_AT_WAR"))
        self.assertEqual(int(host.world.nation_data["A"].get("materials", 0)), before[0] + 500)
        self.assertEqual(int(host.world.nation_data["B"].get("fuel", 0) or 0), before[1])

    def test_military_access_says_something(self):
        host = StubMapScreen(("A", "B", "C"))
        host.set_war("A", "C")
        host.set_war("B", "C")
        outcome = self.apply(host, "REQ_MILITARY_ACCESS")
        self.assertTrue(outcome.canned)

    def test_founding_a_faction_is_always_logged(self):
        """Regression: only one of the two branches logged the global event, so
        a player-initiated faction left no trace in the event log."""
        host = self.world()
        self.apply(host, "CREATE_FACTION")
        log = host.world.nation_data.get("GLOBAL_EVENTS", {}).get("log", [])
        self.assertTrue(any("faction" in entry.lower() for entry in log),
                        "founding a faction logged no global event")
        self.assertFalse(any("Diplomatic agreement reached" in entry for entry in log))

    def test_trade_announcement_matches_for_queued_and_direct_ai_acceptance(self):
        for message in ("We accepted.", "The terms suit us."):
            with self.subTest(message=message):
                human = StubMapScreen(("A", "B"), human_players=("B",))
                human.propose("A", "B", "TRADE", parameters=trade_terms("A", "B", give_materials=1))
                human.answer("B", "A", diplomacy_messages.RESPONSE_ACCEPT, "TRADE", message)
                diplomacy_processor._process_queued_responses(human)

                ai = self.world("A", "B")
                ai.propose("A", "B", "TRADE", parameters=trade_terms("A", "B", give_materials=1))
                results = {("A", "B", "TRADE"): {"accepted": True, "message": message}}
                diplomacy_processor._resolve_ai_answer(ai, results, ["A", "B"], [], "A", "B", "TRADE", ai.pending("A", "B"))

                for host in (human, ai):
                    self.assertEqual(host.world.nation_data["GLOBAL_EVENTS"]["log"], ["Diplomatic agreement reached between B and A."])
                    self.assertEqual(host.inbound("A", "B"), [message])

    def test_a_refused_trade_without_a_message_uses_the_trade_lines(self):
        human = StubMapScreen(("A", "B"), human_players=("B",))
        human.propose("A", "B", "TRADE", parameters=trade_terms("A", "B", give_materials=1))
        human.answer("B", "A", diplomacy_messages.RESPONSE_REJECT, "TRADE", "")
        diplomacy_processor._process_queued_responses(human)
        answer, = human.inbound("A", "B")
        self.assertIn(answer, lines_for("REJECT_TRADE"))

        refused = ai_opinion.Peace(False, -1.0, "", "")
        for action, key in (("TRADE", "REJECT_TRADE"), ("REQ_MILITARY_ACCESS", "AI_OFF_REJECT")):
            with self.subTest(action=action):
                reply = ai_evaluation.canned_verdict_reply(
                    human.world.nation_data, human.world.map_data, "B", "A", action, verdict=refused)
                self.assertFalse(reply["accepted"])
                self.assertIn(reply["message"], lines_for(key))

        human.set_war("A", "B")
        reply = ai_evaluation.canned_verdict_reply(
            human.world.nation_data, human.world.map_data, "B", "A", "TRADE", verdict=refused)
        self.assertIn(reply["message"], lines_for("TRADE_AT_WAR"))

    def test_a_refused_war_request_never_uses_the_acceptance_lines(self):
        host = self.world()
        for action, accepted_key in (("CALL_TO_ARMS", "ANSWERED_CALL"), ("JOIN_WARS", "ACCEPTED_HELP")):
            for accepted, key in ((True, accepted_key), (False, "AI_OFF_REJECT")):
                with self.subTest(action=action, accepted=accepted):
                    verdict = ai_evaluation.Verdict(accepted, 1.0, "")
                    reply = ai_evaluation.canned_verdict_reply(
                        host.world.nation_data, host.world.map_data, "B", "A", action, verdict=verdict)
                    self.assertEqual(reply["accepted"], accepted)
                    self.assertIn(reply["message"], lines_for(key))

    def test_a_plain_answer_names_the_proposal(self):
        cases = ((diplomacy_messages.RESPONSE_ACCEPT, "SEND_VOLUNTEERS", "ACCEPT_GENERIC"),
                 (diplomacy_messages.RESPONSE_REJECT, "REQ_MILITARY_ACCESS", "REJECT_GENERIC"))
        for verdict, action, key in cases:
            with self.subTest(action=action):
                human = StubMapScreen(("A", "B"), human_players=("B",))
                human.propose("A", "B", action)
                human.answer("B", "A", verdict, action, "")
                with patch.object(volunteers, "accept_offer", return_value=(True, "")):
                    diplomacy_processor._process_queued_responses(human)
                answer, = human.inbound("A", "B")
                name = action_definitions.action_offer_name(action)
                self.assertIn(answer, [line.format(action=name) for line in lines_for(key)])

    def test_peace_blocked_at_resolution_does_not_announce_an_agreement(self):
        host = self.world()
        host.set_war("A", "B")
        host.propose("A", "B", "PEACE_TREATY")
        host.answer("B", "A", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY", "We accepted.")
        host.world.nation_data["A"]["at_war_with"].clear()
        host.world.nation_data["B"]["at_war_with"].clear()
        diplomacy_processor._process_queued_responses(host)

        self.assertEqual(host.inbound("A", "B"), [ai_prompts.AI_FALLBACK_RESPONSES["NO_WAR_TO_SETTLE"]])
        self.assertFalse(host.world.nation_data.get("GLOBAL_EVENTS", {}).get("log"))

    # -- role symmetry ---------------------------------------------------

    def test_faction_invite_puts_the_accepter_in_the_proposers_faction(self):
        host = self.world()
        queries.set_country_faction(host.world.nation_data, 'A', 'Pact')
        queries.set_faction_leadership(host.world.nation_data, 'A', True)
        self.apply(host, "FACTION_INVITE", "A", "B")
        self.assertEqual(queries.get_country_faction('B', host.world.nation_data), "Pact")

    def test_join_request_puts_the_proposer_in_the_accepters_faction(self):
        """The mirror image of the invite: roles swap, effect is the same."""
        host = self.world()
        queries.set_country_faction(host.world.nation_data, 'B', 'Pact')
        queries.set_faction_leadership(host.world.nation_data, 'B', True)
        self.apply(host, "JOIN_FACTION_REQ", "A", "B")
        self.assertEqual(queries.get_country_faction('A', host.world.nation_data), "Pact")

    def test_white_peace_ends_the_war_both_ways(self):
        host = self.world()
        host.set_war("A", "B")
        self.apply(host, "PEACE_TREATY")
        self.assertNotIn("B", host.world.nation_data["A"]["at_war_with"])
        self.assertNotIn("A", host.world.nation_data["B"]["at_war_with"])

    def test_military_access_is_one_way(self):
        host = StubMapScreen(("A", "B"), human_players=("B",))
        self.apply(host, "REQ_MILITARY_ACCESS", "A", "B")
        self.assertIn("A", host.world.nation_data["B"]["military_access"])
        self.assertNotIn("B", host.world.nation_data["A"]["military_access"])

    def test_swapping_the_roles_swaps_who_grants_access(self):
        host = StubMapScreen(("A", "B"), human_players=("A",))
        self.apply(host, "REQ_MILITARY_ACCESS", "B", "A")
        self.assertIn("B", host.world.nation_data["A"]["military_access"])
        self.assertNotIn("A", host.world.nation_data["B"]["military_access"])

    def test_a_shared_war_grant_ends_when_the_grantee_attacks_an_ally(self):
        host = StubMapScreen(("UK", "France", "Germany", "Greece"), human_players=())
        host.set_faction("Allies", "UK", "France")
        host.set_war("UK", "Greece")
        host.set_war("Germany", "Greece")
        self.assertEqual(self.apply(host, "REQ_MILITARY_ACCESS", "Germany", "UK").status, "applied")
        host.set_war("Germany", "France")
        diplomacy_upkeep.reconcile_ai_wartime_access(host)
        self.assertNotIn("Germany", host.world.nation_data["UK"]["military_access"])
        self.assertEqual(self.apply(host, "REQ_MILITARY_ACCESS", "Germany", "UK").status, "blocked")

    def test_a_scripted_grant_preserves_its_explicit_approval(self):
        host = StubMapScreen(("UK", "France", "Germany"), human_players=())
        host.set_faction("Allies", "UK", "France")
        host.set_war("Germany", "France")
        outcome = treaty_effects.apply_treaty_effect(host, "REQ_MILITARY_ACCESS", "Germany", "UK", scripted=True)
        diplomacy_upkeep.reconcile_ai_wartime_access(host)
        self.assertEqual(outcome.status, "applied")
        self.assertIn("Germany", host.world.nation_data["UK"]["military_access"])

    def test_ai_leaves_a_settled_war_alone_until_a_fresh_attack(self):
        from map_logic.system32.time_handler import TimeHandler

        host = StubMapScreen(("AI", "Ally", "Enemy"), human_players=("Ally",))
        host.world.time_manager = TimeHandler()
        host.set_faction("Pact", "Ally", "AI")
        host.set_war("Ally", "Enemy")
        data = host.world.nation_data
        data["AI"]["temp_modifiers"] = {"Enemy": {"recent_war": -5}}
        self.assertEqual(self.apply(host, "CALL_TO_ARMS", "Ally", "AI").status, "blocked")

        diplomacy_processor.send_message(host, "Enemy", "Ally", "Declaration of war",
                                          "DIPLOMACY", extra={"action": "WAR_DECLARATION"})
        self.assertEqual(self.apply(host, "CALL_TO_ARMS", "Ally", "AI").status, "applied")
        self.assertIn("Enemy", data["AI"]["at_war_with"])

    def test_a_subject_joins_through_its_overlord(self):
        from map_logic.diplomacy.puppet_actions import assign_puppet

        host = StubMapScreen(("Master", "Subject", "Ally", "Enemy"), human_players=("Master", "Ally"))
        host.set_faction("Pact", "Master", "Ally")
        data = host.world.nation_data
        assign_puppet(host.world.map_data, data, "Master", "Subject")
        host.set_war("Ally", "Enemy")

        self.assertEqual(self.apply(host, "CALL_TO_ARMS", "Ally", "Subject").status, "blocked")
        self.assertEqual(self.apply(host, "CALL_TO_ARMS", "Ally", "Master").status, "applied")
        self.assertIn("Enemy", data["Subject"]["at_war_with"])

    # -- blocked agreements ----------------------------------------------

    def test_invite_is_blocked_when_the_accepter_already_has_a_faction(self):
        host = self.world()
        queries.set_country_faction(host.world.nation_data, 'A', 'Pact')
        queries.set_country_faction(host.world.nation_data, 'B', 'Other')
        outcome = self.apply(host, "FACTION_INVITE", "A", "B")
        self.assertTrue(outcome.blocked)
        self.assertEqual(queries.get_country_faction('B', host.world.nation_data), "Other")

    def test_create_faction_is_blocked_when_either_side_is_taken(self):
        for taken in ("A", "B"):
            with self.subTest(taken=taken):
                host = self.world()
                queries.set_country_faction(host.world.nation_data, taken, 'Other')
                outcome = self.apply(host, "CREATE_FACTION")
                self.assertTrue(outcome.blocked)

    def test_unknown_action_does_nothing(self):
        host = self.world()
        outcome = self.apply(host, "NOT_A_REAL_ACTION")
        self.assertIsNone(outcome.blocked)
        self.assertIsNone(outcome.canned)

    def test_accepting_a_trade_that_eliminates_the_proposer_clears_response_once(self):
        """Regression: landless cleanup removes the response while its own
        processor is still settling it, so the normal final delete must be
        harmless."""
        host = StubMapScreen(("Bulgaria", "Ottoman Empire"), human_players=())
        bulgaria_province = host.home_of("Bulgaria")
        host.border(bulgaria_province["id"], host.home_of("Ottoman Empire")["id"])
        terms = {
            "v": 1,
            "kind": "TRADE",
            "sides": {"a": ["Bulgaria"], "b": ["Ottoman Empire"]},
            "clauses": [{"type": "TILES", "from": "Bulgaria",
                         "to": "Ottoman Empire", "ids": [bulgaria_province["id"]]}],
        }
        host.world.nation_data["Bulgaria"]["pending_diplomacy"]["Ottoman Empire"] = {
            "action": "TRADE", "parameters": terms}
        host.world.nation_data["Ottoman Empire"]["diplo_responses"]["Bulgaria"] = {
            "verdict": "ACCEPT", "action": "TRADE", "parameters": terms}

        diplomacy_processor._process_queued_responses(host)

        self.assertEqual(bulgaria_province["owner"], "Ottoman Empire")
        self.assertEqual(host.world.nation_data["Ottoman Empire"]["diplo_responses"], {})
        self.assertEqual(host.world.nation_data["Bulgaria"]["pending_diplomacy"], {})


if __name__ == "__main__":
    unittest.main()
