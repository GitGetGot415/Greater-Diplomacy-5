"""Covers the rule that a trade offer costs the same whoever makes it.

What a proposal promises is taken out of the proposer's hands when the offer is
*sent*, and given back if it is refused or lapses. That used to happen in the
trade screen's evaluate_input, which meant it happened for the player and for
nobody else:

  - an accepted AI trade handed over materials the AI never paid, minting them;
  - a rejected AI trade called the old refund helper on the AI, *refunding* an
    offer it had never funded -- so every offer the player turned down made the
    AI richer.

These tests drive the real diplomacy pass rather than the screen, so an AI's
offer and a player's offer go down the same path.
"""

import unittest


import data.constants as c
from data.multiplayer.realtime.session import MapRealtimeDriver, RealtimeError
from data.state_access import BackendState
from map_logic.diplomacy import deal, diplomacy_messages, player_diplomacy_actions
from tests.diplomacy_fixtures import trade_terms
from tests.stub_map_screen import StubMapScreen


OFFER = {"give_materials": 300, "take_fuel": 200}


class WartimeTradeTests(unittest.TestCase):
    def test_players_can_accept_trades_before_or_after_war_begins(self):
        for sender, receiver in (("A", "B"), ("B", "A")):
            for war_stage in ("draft", "delivery", "reply"):
                with self.subTest(sender=sender, war_stage=war_stage):
                    game = StubMapScreen(["A", "B"], human_players=("A", "B"))
                    if war_stage == "draft":
                        game.set_war("A", "B")
                    game.propose(sender, receiver, "TRADE", parameters=trade_terms(sender, receiver, **OFFER))
                    self.assertEqual(game.pending_action(sender, receiver), "TRADE")
                    game.run_turn()
                    self.assertTrue(game.inbound(receiver, sender))
                    self.assertEqual(game.world.nation_data[sender]["materials"], 700)
                    if war_stage == "delivery":
                        game.set_war("A", "B")
                    game.session.player_country = receiver
                    player_diplomacy_actions.handle_accept_req(game, sender, "")
                    self.assertEqual(diplomacy_messages.get_response_status(
                        game.world.nation_data, receiver, sender), (diplomacy_messages.RESPONSE_ACCEPT, "TRADE"))
                    if war_stage == "reply":
                        game.set_war("A", "B")
                    game.run_turn()
                    self.assertEqual((game.world.nation_data[sender]["materials"], game.world.nation_data[sender]["fuel"]),
                                     (700, 1200))
                    self.assertEqual((game.world.nation_data[receiver]["materials"], game.world.nation_data[receiver]["fuel"]),
                                     (1300, 800))
                    self.assertIn(receiver, game.world.nation_data[sender]["at_war_with"])
                    self.assertIn(sender, game.world.nation_data[receiver]["at_war_with"])
                    self.assertEqual(game.pending_action(sender, receiver), "")

    def test_ai_refuses_an_enemy_gift_and_refunds_it_after_delivery(self):
        game = StubMapScreen(["A", "B"], human_players=("A",))
        game.set_war("A", "B")
        game.propose("A", "B", "TRADE", parameters=trade_terms("A", "B", give_materials=300))
        game.run_turn()
        self.assertTrue(game.inbound("B", "A"))
        self.assertEqual(game.world.nation_data["A"]["materials"], 700)
        self.assertEqual(game.inbound("A", "B"), [])
        game.run_turn()
        self.assertEqual(game.world.nation_data["A"]["materials"], 1000)
        self.assertEqual(game.world.nation_data["B"]["materials"], 1000)
        self.assertTrue(game.inbound("A", "B"))
        self.assertEqual(game.pending_action("A", "B"), "")


    def test_a_comically_naive_ai_accepts_and_settles_an_enemy_trade(self):
        game = StubMapScreen(["A", "B"], human_players=("A",))
        game.world.scenario_settings["comically_naive_ai"] = True
        game.set_war("A", "B")
        game.propose("A", "B", "TRADE", parameters=trade_terms("A", "B", **OFFER))
        game.run_turn()
        game.run_turn()
        self.assertEqual((game.world.nation_data["A"]["materials"], game.world.nation_data["A"]["fuel"]),
                         (700, 1200))
        self.assertEqual((game.world.nation_data["B"]["materials"], game.world.nation_data["B"]["fuel"]),
                         (1300, 800))


class AiTradeEscrowTests(unittest.TestCase):
    """B is an AI (only A is a human player), so this is the path that minted."""

    def setUp(self):
        self.game = StubMapScreen(["A", "B"], human_players=("A",))
        self.game.propose("B", "A", "TRADE", parameters=trade_terms("B", "A", **OFFER))

    def stock(self, country):
        data = self.game.world.nation_data[country]
        return data["materials"], data["fuel"]

    def test_nothing_leaves_the_treasury_while_the_offer_is_only_drafted(self):
        self.assertEqual(self.stock("B"), (1000, 1000))

    def test_sending_the_offer_escrows_what_it_promises(self):
        self.game.run_turn()
        self.assertEqual(self.stock("B"), (700, 1000))

    def test_a_rejected_offer_leaves_the_proposer_exactly_where_it_started(self):
        """The regression: this used to leave B with 1300 materials."""
        self.game.run_turn()
        self.game.answer("A", "B", diplomacy_messages.RESPONSE_REJECT, "TRADE")
        self.game.run_turn()

        self.assertEqual(self.stock("B"), (1000, 1000))
        self.assertEqual(self.stock("A"), (1000, 1000))

    def test_an_ignored_offer_is_refunded_too(self):
        self.game.run_turn()   # sent
        self.game.run_turn()   # no answer -> auto-declined
        self.game.run_turn()

        self.assertEqual(self.stock("B"), (1000, 1000))

    def test_an_accepted_offer_moves_resources_without_creating_any(self):
        self.game.run_turn()
        self.game.answer("A", "B", diplomacy_messages.RESPONSE_ACCEPT, "TRADE")
        self.game.run_turn()

        self.assertEqual(self.stock("B"), (700, 1200))
        self.assertEqual(self.stock("A"), (1300, 800))

    def test_the_world_total_is_conserved_either_way(self):
        before = sum(self.stock("A") + self.stock("B"))
        self.game.run_turn()
        self.game.answer("A", "B", diplomacy_messages.RESPONSE_ACCEPT, "TRADE")
        self.game.run_turn()

        self.assertEqual(sum(self.stock("A") + self.stock("B")), before)


class PlayerTradeEscrowTests(unittest.TestCase):
    """The same path from the human side. The trade screen no longer deducts as
    you type, so the engine has to be the one doing it."""

    def setUp(self):
        self.game = StubMapScreen(["A", "B"], human_players=("A",))
        self.game.propose("A", "B", "TRADE", parameters=trade_terms("A", "B", **OFFER))

    def stock(self, country):
        data = self.game.world.nation_data[country]
        return data["materials"], data["fuel"]

    def test_sending_escrows_the_players_side(self):
        self.game.run_turn()
        self.assertEqual(self.stock("A"), (700, 1000))

    def test_cancelling_a_draft_costs_nothing(self):
        self.game.propose("A", "B", "TRADE")   # re-queueing the same action undoes it
        self.assertEqual(self.stock("A"), (1000, 1000))

    def test_a_promise_larger_than_the_treasury_is_a_debt(self):
        """It used to escrow only what was there, which made the number in the
        box free: promise anything, be priced on it, pay what you happen to have.
        What a country may promise is capped at its income instead, and what it
        promises it owes."""
        self.game.world.nation_data["A"]["materials"] = 120
        self.game.propose("A", "B", "TRADE")   # clear the draft from setUp
        self.game.propose("A", "B", "TRADE", parameters=trade_terms("A", "B", **OFFER))

        self.game.run_turn()
        self.assertEqual(self.game.world.nation_data["A"]["materials"], -180)

        self.game.answer("B", "A", diplomacy_messages.RESPONSE_REJECT, "TRADE")
        self.game.run_turn()
        self.assertEqual(self.game.world.nation_data["A"]["materials"], 120,
                         "refunding the promise rather than the holding would mint")

    def test_a_promise_past_the_income_ceiling_is_trimmed_to_it(self):
        self.game.set_income("A", materials=200)
        self.game.propose("A", "B", "TRADE")   # clear the draft from setUp
        self.game.propose("A", "B", "TRADE",
                          parameters=trade_terms("A", "B", give_materials=99999999, take_fuel=10))

        self.game.run_turn()
        self.assertEqual(self.game.world.nation_data["A"]["materials"], 800)


class ServerPaymentTests(unittest.TestCase):
    """A changed client can write any amount, so the server checks offers, peace terms, and answers."""

    def drafts(self, amount):
        for kind, action in ((deal.KIND_TRADE, "TRADE"), (deal.KIND_PEACE, "PEACE_TREATY")):
            payment = {**deal.resources_clause("B", "A", "materials", 1), "amount": amount}
            yield action, {"pending": {"B": {"action": action, "message": "", "parameters": deal.new(kind, ["A"], ["B"], [payment])}}}
        yield "answer", {"responses": {"B": {"verdict": diplomacy_messages.RESPONSE_ACCEPT, "action": "TRADE", "message": "",
                                             "parameters": trade_terms("B", "A", give_materials=1)
                                             | {"clauses": [{**deal.resources_clause("B", "A", "materials", 1), "amount": amount}]}}}}

    def test_the_server_takes_only_payable_amounts(self):
        game = StubMapScreen(["A", "B"], human_players=("A", "B"))
        game.set_war("A", "B")
        game.propose("B", "A", "TRADE", parameters=trade_terms("B", "A", give_materials=1))
        game.run_turn()
        context = BackendState()
        context.world.nation_data.update(game.world.nation_data)
        context.world.map_data.update(game.world.map_data)
        driver = MapRealtimeDriver(context)
        largest = 10 ** c.DEAL_MAX_AMOUNT_DIGITS - 1
        for amount in (1, largest):
            for label, draft in self.drafts(amount):
                with self.subTest(label=label, amount=amount):
                    driver.validate_draft("A", [{"type": "country_diplomacy", **draft}])
        for amount in (0, -1, largest + 1, 10 ** 400, 5.0, "abc", True, None):
            for label, draft in self.drafts(amount):
                with self.subTest(label=label, amount=amount):
                    with self.assertRaises(RealtimeError) as caught:
                        driver.validate_draft("A", [{"type": "country_diplomacy", **draft}])
                    self.assertEqual(str(caught.exception), deal.amount_problem(amount))
        for amount in (float("inf"), float("nan")):
            old_terms = {"pending": {"B": {"action": "TRADE", "message": "", "parameters": {"give_materials": amount}}}}
            for label, draft in (*self.drafts(amount), ("old terms", old_terms)):
                with self.subTest(label=label, amount=amount), self.assertRaises(RealtimeError):
                    driver.validate_draft("A", [{"type": "country_diplomacy", **draft}])
        for label, draft in self.drafts(1):
            offer = next(iter(draft.values()))["B"]
            for clauses in (None, "abc", ["abc"]):
                offer["parameters"]["clauses"] = clauses
                with self.subTest(label=label, clauses=clauses), self.assertRaises(RealtimeError):
                    driver.validate_draft("A", [{"type": "country_diplomacy", **draft}])


class TradeTerritoryConflictTests(unittest.TestCase):
    """A province can be in only one open offer from its sender, and a trade
    that settles after its province has gone tells both sides what was dropped."""

    def setUp(self):
        self.game = StubMapScreen(["A", "B", "C"], human_players=("A", "B", "C"))
        self.province = self.game.add_province("A")["id"]
        self.game.border(self.province, *(self.game.home_of(n)["id"] for n in "ABC"))

    def offer(self, giver, receiver, payer, recipient):
        return deal.new(deal.KIND_TRADE, [payer], [recipient], [
            deal.tiles_clause(giver, receiver, [self.province]),
            deal.resources_clause(receiver, giver, "materials", 100)])

    def test_a_sender_cannot_put_one_province_in_two_open_offers(self):
        self.assertEqual(self.game.propose("A", "B", "TRADE", parameters=self.offer("A", "B", "A", "B")),
                         "Message drafted. Will send at end of turn.")
        reason = self.game.propose("A", "C", "TRADE", parameters=self.offer("A", "C", "A", "C"))
        self.assertIn("already in your offer to", reason)
        self.assertEqual(self.game.pending_action("A", "C"), "")
        self.game.run_turn()
        reason = self.game.propose("A", "C", "TRADE", parameters=self.offer("A", "C", "A", "C"))
        self.assertIn("already in your offer to", reason, "an offer in flight is still open")

    def test_a_trade_whose_province_has_gone_reports_the_drop_to_both_sides(self):
        self.game.propose("B", "A", "TRADE", parameters=self.offer("A", "B", "B", "A"))
        self.game.propose("C", "A", "TRADE", parameters=self.offer("A", "C", "C", "A"))
        self.game.run_turn()
        for sender in "BC":
            self.game.answer("A", sender, diplomacy_messages.RESPONSE_ACCEPT, "TRADE")
        self.game.run_turn()

        winner = self.game.owner_of(self.province)
        self.assertIn(winner, ("B", "C"))
        loser = "C" if winner == "B" else "B"
        for owner, other in ((loser, "A"), ("A", loser)):
            self.assertTrue(any("Trade note:" in text and "could not be given" in text
                                for text in self.game.inbound(owner, other)))
        for owner, other in ((winner, "A"), ("A", winner)):
            self.assertFalse(any("Trade note:" in text for text in self.game.inbound(owner, other)))
        self.assertEqual(self.game.world.nation_data[loser]["materials"], 900,
                         "the other terms still settle")

    def test_server_rejects_a_draft_that_names_one_province_twice(self):
        context = BackendState()
        context.world.nation_data.update(self.game.world.nation_data)
        context.world.map_data.update(self.game.world.map_data)
        driver = MapRealtimeDriver(context)
        command = {"type": "country_diplomacy", "pending": {
            receiver: {"action": "TRADE", "message": "", "parameters": self.offer("A", receiver, "A", receiver)}
            for receiver in "BC"}}
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [command])
        del command["pending"]["C"]
        driver.validate_draft("A", [command])
        diplomacy_messages.set_pending(context.world.nation_data, "A", "B", "TRADE", turns=1,
                                       parameters=self.offer("A", "B", "A", "B"))
        command["pending"] = {"C": {"action": "TRADE", "message": "",
                                    "parameters": self.offer("A", "C", "A", "C")}}
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [command])


if __name__ == "__main__":
    unittest.main()
