"""Older trade terms, peace sentences, and outcome notices become current records on load."""

import copy
import unittest

from data.migrations import conversions
from map_logic.ai import ai_prompts
from map_logic.diplomacy import deal, diplomacy_messages
from tests.diplomacy_fixtures import trade_terms

FLAT = {"give_materials": 500, "give_fuel": 0, "take_fuel": 200, "puppet_state": "NONE"}


def country(**fields):
    return {"pending_diplomacy": {}, "diplo_responses": {}, "inbox": [], **fields}


def converted(**countries):
    """The country records after each load path, which must agree and must change nothing on a second load."""
    results = []
    for convert in (conversions.convert_save, conversions.convert_history_turn):
        saved = {"nation_data": copy.deepcopy(countries)}
        convert(saved, {})
        first = copy.deepcopy(saved)
        convert(saved, {})
        if saved != first:
            raise AssertionError("a conversion changed current data")
        results.append(saved["nation_data"])
    if results[0] != results[1]:
        raise AssertionError("a save and a history turn converted differently")
    return results[0]


class TradeTermsTests(unittest.TestCase):
    def test_offers_answers_and_messages_get_the_same_deal(self):
        expected = trade_terms("A", "B", give_materials=500, take_fuel=200)
        countries = converted(
            A=country(pending_diplomacy={"B": {"action": "TRADE", "turns": 1, "parameters": dict(FLAT)}},
                      inbox=[{"sender": "To: B", "message_id": "sent", "parameters": dict(FLAT)}]),
            B=country(diplo_responses={"A": {"verdict": "ACCEPT", "action": "TRADE", "parameters": dict(FLAT)}},
                      inbox=[{"sender": "A", "message_id": "received", "parameters": dict(FLAT)}]),
            C=country(inbox=[{"sender": "B", "message_id": "forward", "forwarded": True, "original_sender": "A",
                              "original_receiver": "B", "parameters": dict(FLAT)}]))
        for record in (countries["A"]["pending_diplomacy"]["B"], countries["A"]["inbox"][0],
                       countries["B"]["diplo_responses"]["A"], countries["B"]["inbox"][0], countries["C"]["inbox"][0]):
            self.assertEqual(record["parameters"], expected)

    def test_the_puppet_choice_keeps_its_direction(self):
        for state, subject in (("SENDER", "B"), ("RECEIVER", "A"), ("UNKNOWN", "B")):
            with self.subTest(state=state):
                terms = {"give_fuel": 1, "puppet_state": state}
                countries = converted(A=country(pending_diplomacy={"B": {"action": "TRADE", "parameters": terms}}), B=country())
                self.assertEqual(countries["A"]["pending_diplomacy"]["B"]["parameters"],
                                 trade_terms("A", "B", give_fuel=1, puppet=subject))

    def test_a_save_drops_a_payment_that_is_not_finite_and_keeps_the_rest(self):
        for amount in (float("inf"), float("nan")):
            with self.subTest(amount=amount):
                countries = converted(A=country(pending_diplomacy={"B": {"action": "TRADE", "parameters": {**FLAT, "give_materials": amount}}}), B=country())
                self.assertEqual(countries["A"]["pending_diplomacy"]["B"]["parameters"], trade_terms("A", "B", take_fuel=200))

    def test_a_tournament_move_converts_its_trade_terms(self):
        move = {"country_id": "A", "player_intents": [{
            "type": "country_diplomacy", "pending": {"B": {"action": "TRADE", "parameters": dict(FLAT)}},
            "responses": {"C": {"verdict": "ACCEPT", "action": "TRADE", "parameters": dict(FLAT)}}}]}
        conversions.convert_move(move)
        command = move["player_intents"][0]
        self.assertEqual(command["pending"]["B"]["parameters"], trade_terms("A", "B", give_materials=500, take_fuel=200))
        self.assertEqual(command["responses"]["C"]["parameters"], trade_terms("C", "A", give_materials=500, take_fuel=200))

    def test_other_parameters_stay_unchanged(self):
        for parameters in (deal.white_peace_deal("A", "B"), {"puppet_type": "fixture"}, "text", None, 7):
            with self.subTest(parameters=parameters):
                countries = converted(A=country(pending_diplomacy={"B": {"action": "MSG:Hi", "parameters": parameters}}), B=country())
                self.assertEqual(countries["A"]["pending_diplomacy"]["B"]["parameters"], parameters)


class PeaceSentenceTests(unittest.TestCase):
    def offer(self, **request):
        countries = converted(A=country(at_war_with=["B"], pending_diplomacy={"B": {"action": "PEACE_TREATY", "turns": 1, **request}}),
                              B=country(at_war_with=["A"]))
        return countries["A"]["pending_diplomacy"]["B"]

    def test_a_demand_takes_the_named_tiles_from_the_target(self):
        terms = "Demand Claims (Territories demanded: 12, 44, 91 + cores)"
        for request in ({"parameters": terms}, {"parameters": {"peace_type": terms}}, {"message": terms}):
            with self.subTest(request=request):
                agreement = self.offer(**request)["parameters"]
                self.assertEqual(agreement["sides"], {"a": ["A"], "b": ["B"]})
                self.assertEqual(deal.clauses(agreement), [deal.tiles_clause("B", "A", [12, 44, 91], plus_originals=True)])

    def test_a_surrender_takes_from_the_proposer(self):
        agreement = self.offer(parameters="Surrender (Territories surrendered: 3, 7 + cores)")["parameters"]
        self.assertEqual(deal.clauses(agreement), [deal.tiles_clause("A", "B", [3, 7], plus_originals=True)])

    def test_prose_is_left_to_read_as_a_white_peace(self):
        self.assertNotIn("parameters", self.offer(message="This war has cost us both too much."))


class WhitePeaceActionTests(unittest.TestCase):
    """Releases had a separate CEASEFIRE action for a peace offer without terms."""

    def test_every_stored_action_becomes_a_peace_treaty(self):
        offer = {"action": "CEASEFIRE", "turns": 1, "message": "Surrender is not for us.", "parameters": {"old": "terms"}}
        choice = {"round_id": "r", "offers": {"A": {"action": "CEASEFIRE", "deal": deal.white_peace_deal("A", "B")}}}
        countries = converted(
            A=country(at_war_with=["B"], pending_diplomacy={"B": offer}, peace_choices={"B": choice},
                      diplo_cooldowns={"B": {"CEASEFIRE": 5, "PEACE_TREATY": 2}},
                      ai_requests=[{"action": "CEASEFIRE", "target": "B"}]),
            B=country(at_war_with=["A"], diplo_responses={"A": {"verdict": "ACCEPT", "action": "CEASEFIRE"}},
                      inbox=[{"sender": "A", "message_id": "a", "action": "CEASEFIRE"},
                             {"sender": "A", "message_id": "b", "action": "FIXTURE", "related_action": "CEASEFIRE"}]))
        request = countries["A"]["pending_diplomacy"]["B"]
        self.assertEqual(request["action"], "PEACE_TREATY")
        self.assertEqual(request["parameters"], deal.white_peace_deal("A", "B"))
        self.assertEqual(countries["A"]["diplo_cooldowns"], {"B": {"PEACE_TREATY": 5}})
        self.assertEqual(countries["B"]["diplo_responses"]["A"]["action"], "PEACE_TREATY")
        self.assertNotIn("CEASEFIRE", repr(countries))

    def test_a_new_offer_does_not_read_its_message_as_terms(self):
        offer = {"action": "PEACE_TREATY", "turns": 0, "request_id": "r", "message": "Surrender is not for us."}
        countries = converted(A=country(pending_diplomacy={"B": offer}), B=country())
        self.assertEqual(countries["A"]["pending_diplomacy"]["B"], offer)

    def test_a_tournament_move_converts_its_offer_and_answer(self):
        move = {"country_id": "A", "player_intents": [{
            "type": "country_diplomacy", "pending": {"B": {"action": "CEASEFIRE", "parameters": {"old": "terms"}}},
            "responses": {"C": {"verdict": "ACCEPT", "action": "CEASEFIRE"}}}]}
        conversions.convert_move(move)
        command = move["player_intents"][0]
        self.assertEqual(command["pending"], {"B": {"action": "PEACE_TREATY"}})
        self.assertEqual(command["responses"], {"C": {"verdict": "ACCEPT", "action": "PEACE_TREATY"}})

    def test_scripted_events_offer_and_answer_a_peace_treaty(self):
        event = {"conditions": [{"kind": "received_action", "country": "B", "proposal": "CEASEFIRE"}],
                 "actions": [{"kind": "draft_diplomacy", "request": "CEASEFIRE", "country": "B"},
                             {"type": "Send Ceasefire", "target": "B"}]}
        after = converted(A=country(scripted_events=[event]), B=country())["A"]["scripted_events"][0]
        self.assertEqual(after["conditions"][0]["proposal"], "PEACE_TREATY")
        self.assertEqual([action["request"] for action in after["actions"]], ["PEACE_TREATY", "PEACE_TREATY"])


class OutcomeNoticeTests(unittest.TestCase):
    def test_the_copies_of_one_outcome_share_an_identity(self):
        for text, outcome in conversions.LEGACY_SHARED_OUTCOMES.items():
            with self.subTest(outcome=outcome):
                notice = {"type": "DIPLOMACY", "content": text, "date": "Today", "system_notice": True, "read": True}
                countries = converted(**{owner: country(inbox=[dict(notice, sender=other, message_id=owner + "1"),
                                                               dict(notice, sender=f"To: {other}", message_id=owner + "2")])
                                         for owner, other in (("A", "B"), ("B", "A"))})
                (first,), (second,) = countries["A"]["inbox"], countries["B"]["inbox"]
                self.assertEqual((first["sender"], second["sender"]), ("B", "A"))
                self.assertEqual(diplomacy_messages.system_notice_id(first), diplomacy_messages.system_notice_id(second))
                self.assertEqual(first["content"], ai_prompts.AI_FALLBACK_RESPONSES[outcome])
                self.assertTrue(first["read"])

    def test_an_automatic_decline_names_both_countries(self):
        countries = {"A": country(name="Alpha"), "B": country(name="Beta")}
        named = diplomacy_messages.automatic_decline_text("A", "B", countries)
        for text in (conversions.LEGACY_AUTO_DECLINE, named):
            with self.subTest(text=text):
                notice = {"type": "DIPLOMACY", "action": "TRADE", "content": text}
                countries["A"]["inbox"] = [dict(notice, sender="B", message_id="a")]
                countries["B"]["inbox"] = [dict(notice, sender="To: A", message_id="b")]
                after = converted(**countries)
                for owner, other in (("A", "B"), ("B", "A")):
                    message = after[owner]["inbox"][0]
                    self.assertEqual((message["content"], message["sender"], message["related_action"]), (named, other, "TRADE"))
                    self.assertTrue(diplomacy_messages.is_system_notice(message))

    def test_a_country_that_writes_the_same_words_keeps_its_letter(self):
        letter = {"sender": "B", "type": "TEXT", "content": conversions.LEGACY_AUTO_DECLINE, "message_id": "a"}
        self.assertEqual(converted(A=country(inbox=[dict(letter)]), B=country())["A"]["inbox"], [letter])


if __name__ == "__main__":
    unittest.main()
