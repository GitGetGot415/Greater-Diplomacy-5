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


from map_logic.diplomacy import diplomacy_messages, player_diplomacy_actions
from tests.stub_map_screen import StubMapScreen


OFFER = {"give_materials": 300, "give_fuel": 0,
         "take_materials": 0, "take_fuel": 200, "puppet_state": "NONE"}


class WartimeTradeTests(unittest.TestCase):
    def test_players_can_accept_trades_before_or_after_war_begins(self):
        for sender, receiver in (("A", "B"), ("B", "A")):
            for war_stage in ("draft", "delivery", "reply"):
                with self.subTest(sender=sender, war_stage=war_stage):
                    game = StubMapScreen(["A", "B"], human_players=("A", "B"))
                    if war_stage == "draft":
                        game.set_war("A", "B")
                    game.propose(sender, receiver, "TRADE", parameters=dict(OFFER))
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
        game.propose("A", "B", "TRADE", parameters={"give_materials": 300})
        game.run_turn()
        self.assertTrue(game.inbound("B", "A"))
        self.assertEqual(game.world.nation_data["A"]["materials"], 700)
        self.assertEqual(game.inbound("A", "B"), [])
        game.run_turn()
        self.assertEqual(game.world.nation_data["A"]["materials"], 1000)
        self.assertEqual(game.world.nation_data["B"]["materials"], 1000)
        self.assertTrue(game.inbound("A", "B"))
        self.assertEqual(game.pending_action("A", "B"), "")


class AiTradeEscrowTests(unittest.TestCase):
    """B is an AI (only A is a human player), so this is the path that minted."""

    def setUp(self):
        self.game = StubMapScreen(["A", "B"], human_players=("A",))
        self.game.propose("B", "A", "TRADE", parameters=dict(OFFER))

    def stock(self, nation):
        data = self.game.world.nation_data[nation]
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
        self.game.propose("A", "B", "TRADE", parameters=dict(OFFER))

    def stock(self, nation):
        data = self.game.world.nation_data[nation]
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
        What a nation may promise is capped at its income instead, and what it
        promises it owes."""
        self.game.world.nation_data["A"]["materials"] = 120
        self.game.propose("A", "B", "TRADE")   # clear the draft from setUp
        self.game.propose("A", "B", "TRADE", parameters=dict(OFFER))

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
                          parameters={"give_materials": 99999999, "take_fuel": 10})

        self.game.run_turn()
        self.assertEqual(self.game.world.nation_data["A"]["materials"], 800)


if __name__ == "__main__":
    unittest.main()
