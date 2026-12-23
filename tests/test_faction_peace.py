"""Covers peace between whole factions, driven through the real turn pass.

Three things this pins down:

  * A leader's settlement ends the war for every member of both blocs. It used
    to end it for exactly two nations, so a faction could be left half at war.
  * A member bound by terms it did not agree to may refuse, at the price of its
    faction -- and the rest of the treaty still stands.
  * The reported bug: an AI inside a faction offering a ceasefire to a
    faction-mate in peacetime. The LLM retaliation branch had no war check and
    fell back to targeting whoever had just messaged it, and accepting the
    result wrote a 12-turn truce that quietly opted the pair out of the bloc's
    wars.
"""

import unittest
from unittest import mock


import data.constants as c
from map_logic.ai import ai_tuning
from data import queries
from map_logic.diplomacy import (deal, diplomacy_messages, diplomacy_processor, peace_scope, player_diplomacy_actions, puppet_actions, ratification, treaty_effects)
from tests.stub_map_screen import StubMapScreen


def two_blocs(human_players=("A",)):
    """Entente (A leads, with S) at war with the Alliance (G leads, with T)."""
    game = StubMapScreen(["A", "S", "G", "T"], human_players=human_players)
    game.set_faction("Entente", "A", "S")
    game.set_faction("Alliance", "G", "T")
    for ours in ("A", "S"):
        for theirs in ("G", "T"):
            game.set_war(ours, theirs)
    # One shared frontier between all four. Land only moves to a nation that
    # can reach it (map_logic/diplomacy/reach.py), and a bloc of islands could
    # not cede anything to anybody.
    game.border(*[p["id"] for p in game.world.map_data.values()])
    return game


def at_war(game, a, b):
    return queries.are_at_war(a, b, game.world.nation_data)


def old_enough_to_settle(game):
    """Ages every running war past MIN_TURNS_FOR_CEASEFIRE.

    Nobody will discuss terms in the opening turns of a war, and a test that
    drives peace through the real turn pass has to get past that gate before it
    can test anything else. Written as the constant rather than a number,
    because these fixtures already went stale once when it moved from 2 to 6 --
    at which point three of them were asserting that a treaty which never
    happened had no effects, and passing.
    """
    for data in game.world.nation_data.values():
        if not isinstance(data, dict):
            continue
        data["war_durations"] = {enemy: ai_tuning.MIN_TURNS_FOR_CEASEFIRE
                                 for enemy in data.get("at_war_with", [])}


class BlocPeaceTests(unittest.TestCase):
    """A is human and leads the Entente; G leads the Alliance and is an AI."""

    def setUp(self):
        self.game = two_blocs()

    def sides(self):
        return peace_scope.deal_sides("A", "G", self.game.world.nation_data)

    def test_a_leaders_white_peace_ends_the_war_for_everyone(self):
        mine, theirs = self.sides()
        agreement = deal.new(deal.KIND_PEACE, mine, theirs, [deal.white_peace()])

        self.game.propose("A", "G", "PEACE_TREATY", parameters=agreement)
        self.game.run_turn()
        self.game.answer("G", "A", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY")
        self.game.run_turn()

        for ours in ("A", "S"):
            for theirs_n in ("G", "T"):
                self.assertFalse(at_war(self.game, ours, theirs_n),
                                 f"{ours} is still at war with {theirs_n}")

    def test_the_truce_covers_every_pair(self):
        mine, theirs = self.sides()
        agreement = deal.new(deal.KIND_PEACE, mine, theirs, [deal.white_peace()])

        self.game.propose("A", "G", "PEACE_TREATY", parameters=agreement)
        self.game.run_turn()
        self.game.answer("G", "A", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY")
        self.game.run_turn()

        self.assertEqual(self.game.world.nation_data["S"]["truces"]["T"], c.TRUCE_TURNS)

    def test_a_leader_can_cede_a_members_territory(self):
        self.game.world.scenario_settings["fog_of_war"] = False
        self.game.home_of("S")["units"].append({"owner": "S", "attack": 1000, "health": 100})
        theirs_prov = self.game.add_province("T", cores=["T"])
        self.game.border(self.game.home_of("S")["id"], theirs_prov["id"])
        mine, theirs = self.sides()
        agreement = deal.new(deal.KIND_PEACE, mine, theirs, [
            deal.white_peace(),
            deal.tiles_clause("T", "S", [theirs_prov["id"]]),
        ])

        self.game.propose("A", "G", "PEACE_TREATY", parameters=agreement)
        self.game.run_turn()
        self.game.answer("G", "A", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY")
        self.game.run_turn()

        self.assertEqual(self.game.owner_of(theirs_prov["id"]), "S")


class RatificationTests(unittest.TestCase):
    """S is a human member of A's bloc, so it gets a real say."""

    def setUp(self):
        self.game = two_blocs(human_players=("A", "S"))
        self.at_stake = self.game.add_province("S", cores=["S"])
        self.game.border(self.game.home_of("G")["id"], self.at_stake["id"])
        mine, theirs = peace_scope.deal_sides("A", "G", self.game.world.nation_data)
        self.deal = deal.new(deal.KIND_PEACE, mine, theirs, [
            deal.white_peace(),
            deal.tiles_clause("S", "G", [self.at_stake["id"]]),
        ])

    def reach_acceptance(self):
        self.game.propose("A", "G", "PEACE_TREATY", parameters=self.deal)
        self.game.run_turn()
        self.game.answer("G", "A", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY")
        self.game.run_turn()

    def test_a_bound_member_is_asked_before_it_takes_effect(self):
        self.reach_acceptance()

        asked = ratification.pending_for(self.game.world.nation_data, "S")
        self.assertTrue(asked)
        self.assertEqual(asked["signatory"], "A")
        self.assertEqual(self.game.owner_of(self.at_stake["id"]), "S",
                         "nothing moves until the member answers")
        self.assertTrue(at_war(self.game, "S", "G"))

    def test_ratifying_lets_the_treaty_through(self):
        self.reach_acceptance()
        ratification.answer(self.game.world.nation_data, "S", ratification.RATIFY)
        self.game.run_turn()

        self.assertEqual(self.game.owner_of(self.at_stake["id"]), "G")
        self.assertFalse(at_war(self.game, "S", "G"))
        self.assertEqual(queries.get_country_faction('S', self.game.world.nation_data), "Entente")

    def test_pending_ratification_blocks_a_second_treaty_for_the_same_war(self):
        self.reach_acceptance()
        original = self.game.world.nation_data["A"]["pending_treaty"]
        mine, theirs = peace_scope.deal_sides("G", "A", self.game.world.nation_data)
        second = deal.new(deal.KIND_PEACE, mine, theirs, [deal.white_peace()])
        result = treaty_effects.apply_treaty_effect(self.game, "PEACE_TREATY", "G", "A", second)

        self.assertEqual(result.status, "blocked")
        self.assertIs(self.game.world.nation_data["A"]["pending_treaty"], original)
        self.assertEqual(ratification.pending_for(self.game.world.nation_data, "S")["treaty_id"], original["treaty_id"])
        self.assertTrue(at_war(self.game, "S", "G"))

    def test_both_countries_choosing_the_same_treaty_opens_its_ratification_only(self):
        self.game.session.active_players = ["A", "G", "S"]
        self.game.propose("A", "G", "PEACE_TREATY", parameters=self.deal)
        mine, theirs = peace_scope.deal_sides("G", "A", self.game.world.nation_data)
        self.game.propose("G", "A", "PEACE_TREATY", parameters=deal.new(deal.KIND_PEACE, mine, theirs, [deal.white_peace()]))
        self.game.run_turn()
        for accepter, proposer in (("G", "A"), ("A", "G")):
            self.game.answer(accepter, proposer, diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY")
        self.game.run_turn()
        data = self.game.world.nation_data
        round_id = peace_scope.pending_choice(data, "A", "G")["round_id"]
        self.assertFalse(ratification.pending_for(data, "S"))
        self.assertTrue(peace_scope.choose_offer(data, "A", "G", round_id, "A"))
        self.assertTrue(peace_scope.choose_offer(data, "G", "A", round_id, "A"))
        self.game.run_turn()
        self.assertEqual(ratification.pending_for(data, "S")["deal"], self.deal)
        self.assertTrue(at_war(self.game, "S", "G"))

    def test_custom_acceptance_only_announces_peace_after_ratification(self):
        self.game.propose("A", "G", "PEACE_TREATY", parameters=self.deal)
        self.game.run_turn()
        self.game.answer("G", "A", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY", "We accepted your terms.")
        self.game.run_turn()

        def announcements():
            return [entry for entry in self.game.world.nation_data.get("GLOBAL_EVENTS", {}).get("log", [])
                    if entry.startswith(("PEACE:", "Diplomatic agreement reached"))]

        self.assertTrue(ratification.pending_for(self.game.world.nation_data, "S"))
        self.assertEqual(announcements(), [])
        ratification.answer(self.game.world.nation_data, "S", ratification.RATIFY)
        self.game.run_turn()
        self.assertEqual([entry.split(":", 1)[0] for entry in announcements()], ["PEACE"])

    def test_refusing_costs_the_faction_and_keeps_the_war(self):
        self.reach_acceptance()
        ratification.answer(self.game.world.nation_data, "S", ratification.REFUSE)
        self.game.run_turn()

        self.assertEqual(self.game.owner_of(self.at_stake["id"]), "S", "kept its land")
        self.assertEqual(queries.get_country_faction('S', self.game.world.nation_data), "", "lost its faction")
        self.assertTrue(at_war(self.game, "S", "G"), "fights on alone")

    def test_the_rest_of_the_treaty_survives_a_refusal(self):
        self.reach_acceptance()
        ratification.answer(self.game.world.nation_data, "S", ratification.REFUSE)
        self.game.run_turn()

        self.assertFalse(at_war(self.game, "A", "G"),
                         "the leader's own peace still holds")

    def test_silence_is_taken_as_consent_eventually(self):
        """A member cannot hold a bloc's settlement open forever by ignoring it."""
        self.reach_acceptance()
        for _ in range(c.RATIFICATION_TURNS + 1):
            self.game.run_turn()

        self.assertEqual(self.game.owner_of(self.at_stake["id"]), "G")
        self.assertFalse(ratification.pending_for(self.game.world.nation_data, "S"))

    def test_a_member_with_nothing_at_stake_is_not_asked(self):
        mine, theirs = peace_scope.deal_sides("A", "G", self.game.world.nation_data)
        plain = deal.new(deal.KIND_PEACE, mine, theirs, [deal.white_peace()])

        self.game.propose("A", "G", "PEACE_TREATY", parameters=plain)
        self.game.run_turn()
        self.game.answer("G", "A", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY")
        self.game.run_turn()

        self.assertFalse(ratification.pending_for(self.game.world.nation_data, "S"))
        self.assertFalse(at_war(self.game, "S", "G"))


class AcceptingBlocRatificationTests(unittest.TestCase):
    """The bloc that *accepts* terms gets a veto too.

    open_round was run from the proposer alone, so the roster of members a
    treaty binds was read off whichever side happened to draft it. A bloc whose
    leader accepted somebody else's terms had no say at all -- which is
    saves/oh my god germany italy wtf: the Soviet Union proposed, Germany
    accepted for the Axis, four Finnish provinces changed hands, and Finland was
    never asked. Which side wrote the paper is not a fact about who it binds.
    """

    def setUp(self):
        self.game = two_blocs(human_players=("A", "T"))
        old_enough_to_settle(self.game)
        self.at_stake = self.game.add_province("T", cores=["T"])
        self.game.border(self.game.home_of("A")["id"], self.at_stake["id"])

        mine, theirs = peace_scope.deal_sides("A", "G", self.game.world.nation_data)
        self.deal = deal.new(deal.KIND_PEACE, mine, theirs, [
            deal.white_peace(),
            deal.tiles_clause("T", "A", [self.at_stake["id"]]),
        ])

    def reach_acceptance(self):
        self.game.propose("A", "G", "PEACE_TREATY", parameters=self.deal)
        self.game.run_turn()
        self.game.answer("G", "A", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY")
        self.game.run_turn()

    def test_the_member_being_signed_away_is_asked(self):
        self.reach_acceptance()

        asked = ratification.pending_for(self.game.world.nation_data, "T")
        self.assertTrue(asked, "T lost a province in a deal it never saw")
        self.assertEqual(asked["signatory"], "G",
                         "asked in the name of the leader that bound it")
        self.assertEqual(self.game.owner_of(self.at_stake["id"]), "T",
                         "nothing moves until the member answers")

    def test_and_can_refuse_it(self):
        self.reach_acceptance()
        ratification.answer(self.game.world.nation_data, "T", ratification.REFUSE)
        self.game.run_turn()

        self.assertEqual(self.game.owner_of(self.at_stake["id"]), "T", "kept its land")
        self.assertEqual(queries.get_country_faction('T', self.game.world.nation_data), "", "lost its faction")
        self.assertTrue(at_war(self.game, "T", "A"), "fights on alone")

    def test_a_puppet_is_not_asked_and_does_not_walk_out(self):
        """Its wars are its master's business, in this direction as in the rest.

        finalize_faction_leave refuses to move a puppet, so a puppet that
        refused would be struck out of the treaty, keep its faction anyway, and
        be left fighting alone while its overlord was at peace.
        """
        self.game.world.nation_data["T"]["master"] = "G"
        self.game.world.nation_data["G"]["puppets"] = ["T"]
        self.reach_acceptance()

        self.assertFalse(ratification.pending_for(self.game.world.nation_data, "T"))
        self.assertEqual(self.game.owner_of(self.at_stake["id"]), "A")

    def test_a_refusing_members_puppet_keeps_its_war_and_occupation(self):
        self.game._add_nation("P")
        world = self.game.world
        nations = world.nation_data
        puppet_actions.assign_puppet(world.map_data, nations, "T", "P")
        occupied = self.game.add_province("P", cores=["A"])
        mine, theirs = peace_scope.deal_sides("A", "G", nations)
        self.deal = deal.new(deal.KIND_PEACE, mine, theirs, deal.clauses(self.deal))
        self.reach_acceptance()
        self.assertTrue(ratification.pending_for(nations, "T"))
        ratification.answer(nations, "T", ratification.REFUSE)
        self.game.run_turn()

        self.assertFalse(at_war(self.game, "A", "G"))
        self.assertTrue(at_war(self.game, "A", "T"))
        self.assertTrue(at_war(self.game, "A", "P"))
        self.assertEqual(occupied["owner"], "P")


class RatificationRouteTests(unittest.TestCase):
    """The player-facing half: a bound member has to be able to answer.

    The engine can settle a bloc treaty perfectly and it is still broken if the
    only way to refuse one is from a Python prompt.
    """

    def setUp(self):
        self.game = two_blocs(human_players=("A", "S"))
        at_stake = self.game.add_province("S", cores=["S"])
        self.game.border(self.game.home_of("G")["id"], at_stake["id"])
        mine, theirs = peace_scope.deal_sides("A", "G", self.game.world.nation_data)
        agreement = deal.new(deal.KIND_PEACE, mine, theirs, [
            deal.white_peace(), deal.tiles_clause("S", "G", [at_stake["id"]])])

        self.game.propose("A", "G", "PEACE_TREATY", parameters=agreement)
        self.game.run_turn()
        self.game.answer("G", "A", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY")
        self.game.run_turn()
        self.game.session.player_country = "S"

    def test_the_member_is_told_there_is_something_to_answer(self):
        self.assertTrue(ratification.pending_for(self.game.world.nation_data, "S"))

    def test_the_ask_arrives_in_the_inbox(self):
        received = self.game.inbound("S", "A")
        self.assertTrue(any("bind you" in line for line in received))

    def test_ratifying_through_the_player_handler_records_a_verdict(self):
        player_diplomacy_actions.handle_ratify_treaty(self.game, True)
        self.assertEqual(ratification.pending_for(self.game.world.nation_data, "S")["verdict"],
                         ratification.RATIFY)

    def test_refusing_through_the_player_handler_records_a_verdict(self):
        player_diplomacy_actions.handle_ratify_treaty(self.game, False)
        self.assertEqual(ratification.pending_for(self.game.world.nation_data, "S")["verdict"],
                         ratification.REFUSE)

    def test_the_answer_is_acted_on_next_turn(self):
        player_diplomacy_actions.handle_ratify_treaty(self.game, False)
        self.game.run_turn()

        self.assertEqual(queries.get_country_faction('S', self.game.world.nation_data), "")
        self.assertFalse(ratification.pending_for(self.game.world.nation_data, "S"))

    def test_a_nation_with_nothing_pending_is_not_asked_to_answer(self):
        self.game.session.player_country = "A"
        self.assertFalse(ratification.pending_for(self.game.world.nation_data, "A"))
        self.assertEqual(player_diplomacy_actions.handle_ratify_treaty(self.game, True), "")


class MemberSeparatePeaceTests(unittest.TestCase):
    """S settles only with the enemy leader's bloc while remaining an ally."""

    def setUp(self):
        self.game = two_blocs(human_players=("S", "G"))
        old_enough_to_settle(self.game)

    def test_a_member_settling_with_an_enemy_leader_leaves_its_faction(self):
        mine, theirs = peace_scope.deal_sides("S", "G", self.game.world.nation_data)
        agreement = deal.new(deal.KIND_PEACE, mine, theirs, [deal.white_peace()])

        self.game.propose("S", "G", "PEACE_TREATY", parameters=agreement)
        self.game.run_turn()
        self.game.answer("G", "S", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY")
        self.game.run_turn()

        self.assertEqual(queries.get_country_faction('S', self.game.world.nation_data), "")
        self.assertFalse(at_war(self.game, "S", "G"))
        self.assertFalse(at_war(self.game, "S", "T"))

    def test_separate_peace_blocks_rejoining_through_the_truce(self):
        game = self.game
        game.world.scenario_settings["truce_turns"] = 3
        data = game.world.nation_data
        mine, theirs = peace_scope.deal_sides("S", "G", data)
        agreement = deal.new(deal.KIND_PEACE, mine, theirs, [deal.white_peace()])
        game.propose("S", "G", "PEACE_TREATY", parameters=agreement)
        game.run_turn()
        game.answer("G", "S", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY")
        game.run_turn()

        self.assertTrue(queries.has_active_truce("S", "G", data))
        truce_turns = data["S"]["truces"]["G"]
        game.propose("S", "G", "JOIN_FACTION_REQ")
        self.assertEqual(game.pending_action("S", "G"), "JOIN_FACTION_REQ")
        diplomacy_messages.clear_pending(data, "S", "G")
        prior_messages = game.inbound("S", "A")
        for _ in range(truce_turns):
            self.assertTrue(queries.has_active_truce("S", "G", data))
            game.propose("S", "A", "JOIN_FACTION_REQ")
            game.propose("A", "S", "FACTION_INVITE")
            self.assertFalse(game.pending("S", "A"))
            self.assertFalse(game.pending("A", "S"))
            diplomacy_messages.set_pending(data, "S", "A", "JOIN_FACTION_REQ")
            diplomacy_messages.set_pending(data, "A", "S", "FACTION_INVITE")
            game.run_turn()
            self.assertEqual(queries.get_country_faction("S", data), "")
            self.assertFalse(game.pending("S", "A"))
            self.assertFalse(game.pending("A", "S"))
            self.assertEqual(game.inbound("S", "A"), prior_messages)

        self.assertFalse(queries.has_active_truce("S", "G", data))
        game.propose("S", "A", "JOIN_FACTION_REQ")
        game.propose("A", "S", "FACTION_INVITE")
        game.run_turn()
        self.assertEqual(queries.get_country_faction("S", data), "Entente")

    def test_an_old_delivered_offer_without_exit_closes_and_refunds(self):
        data = self.game.world.nation_data
        mine, theirs = peace_scope.deal_sides("S", "G", data)
        agreement = deal.new(deal.KIND_PEACE, mine, theirs, [deal.white_peace()])
        diplomacy_messages.set_pending(data, "S", "G", "PEACE_TREATY", parameters=agreement)
        pending = diplomacy_messages.get_pending(data, "S", "G")
        pending.update(turns=1, escrow={"materials": 10})
        before = data["S"]["materials"]
        treaty_effects.expire_obsolete_peace(data)
        self.assertFalse(diplomacy_messages.get_pending(data, "S", "G"))
        self.assertEqual(data["S"]["materials"], before + 10)
        self.assertEqual(queries.get_country_faction('S', data), "Entente")

    def test_its_faction_fights_the_enemy_leader_on(self):
        mine, theirs = peace_scope.deal_sides("S", "G", self.game.world.nation_data)
        agreement = deal.new(deal.KIND_PEACE, mine, theirs, [deal.white_peace()])

        self.game.propose("S", "G", "PEACE_TREATY", parameters=agreement)
        self.game.run_turn()
        self.game.answer("G", "S", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY")
        self.game.run_turn()

        self.assertTrue(at_war(self.game, "A", "G"))

    def test_membership_exit_is_part_of_the_delivered_terms(self):
        """The member and opposing leader see who leaves before agreeing."""
        agreement = deal.new(deal.KIND_PEACE, ["S"], ["G", "T"], [deal.white_peace()])

        self.game.propose("S", "G", "PEACE_TREATY", parameters=agreement)
        self.game.run_turn()
        data = self.game.world.nation_data
        offer = diplomacy_messages.get_pending(data, "S", "G")
        self.assertIn({"type": deal.FACTION_EXIT, "nation": "S"}, offer["parameters"]["clauses"])
        self.assertEqual(queries.get_country_faction('S', data), "Entente")


class UnalignedSeparatePeaceTests(unittest.TestCase):
    def test_unaligned_player_can_accept_a_members_offer_to_leave(self):
        game = StubMapScreen(["Player", "Leader", "Member"], human_players=("Player", "Leader", "Member"))
        game.set_faction("Alliance", "Leader", "Member")
        game.set_war("Player", "Leader")
        game.set_war("Player", "Member")
        old_enough_to_settle(game)
        data = game.world.nation_data
        mine, theirs = peace_scope.deal_sides("Member", "Player", data)
        agreement = deal.new(deal.KIND_PEACE, mine, theirs, [deal.white_peace()])

        game.propose("Member", "Player", "PEACE_TREATY", parameters=agreement)
        game.run_turn()
        player_diplomacy_actions.handle_accept_req(game, "Member", "")
        self.assertEqual(diplomacy_messages.get_response_status(data, "Player", "Member"),
                         (diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY"))
        self.assertTrue(at_war(game, "Player", "Member"))
        self.assertEqual(queries.get_country_faction("Member", data), "Alliance")

        game.run_turn()
        self.assertFalse(at_war(game, "Player", "Member"))
        self.assertEqual(queries.get_country_faction("Member", data), "")
        self.assertTrue(at_war(game, "Player", "Leader"))


class LeaderToMemberPeaceTests(unittest.TestCase):
    """A leader can send terms directly to one non-leader enemy member."""

    def setUp(self):
        self.game = two_blocs(human_players=("A", "T"))
        old_enough_to_settle(self.game)

    def test_the_limited_deal_ends_only_the_named_members_front(self):
        mine, theirs = peace_scope.deal_sides("A", "T", self.game.world.nation_data)
        agreement = deal.new(deal.KIND_PEACE, mine, theirs, [deal.white_peace()])

        self.game.propose("A", "T", "PEACE_TREATY", parameters=agreement)
        self.game.run_turn()
        self.game.answer("T", "A", diplomacy_messages.RESPONSE_ACCEPT, "PEACE_TREATY")
        self.game.run_turn()

        for ours in ("A", "S"):
            self.assertFalse(at_war(self.game, ours, "T"),
                             f"{ours} should be at peace with the named member")
            self.assertTrue(at_war(self.game, ours, "G"),
                            f"{ours} should still be fighting the enemy leader")
        self.assertEqual(queries.get_country_faction('T', self.game.world.nation_data), "")

    def test_map_peace_button_routes_to_terms_when_only_an_ally_fights(self):
        self.game.world.nation_data["A"]["at_war_with"].remove("T")
        self.game.world.nation_data["T"]["at_war_with"].remove("A")
        self.game.selected_province = self.game.home_of("T")

        with mock.patch("screens.game.deal_screen.open_peace_menu") as open_menu:
            player_diplomacy_actions.handle_declare_war(self.game)

        open_menu.assert_called_once_with(self.game, "T")

    def test_leader_can_accept_a_members_offer_to_leave(self):
        mine, theirs = peace_scope.deal_sides("T", "A", self.game.world.nation_data)
        agreement = deal.new(deal.KIND_PEACE, mine, theirs, [deal.white_peace()])

        self.game.propose("T", "A", "PEACE_TREATY", parameters=agreement)
        self.game.run_turn()
        self.game.selected_province = self.game.home_of("T")
        self.game.mail_draft_text = ""
        self.game.mail_input_active = False
        player_diplomacy_actions.handle_accept_req(self.game)
        self.game.run_turn()

        self.assertFalse(at_war(self.game, "T", "A"))
        self.assertFalse(at_war(self.game, "T", "S"))
        self.assertTrue(at_war(self.game, "G", "A"))
        self.assertEqual(queries.get_country_faction('T', self.game.world.nation_data), "")


class AlliesAreNotTrucedTests(unittest.TestCase):
    """No two nations in the same faction should hold a truce against each other.

    Found by running the 1939 scenario for forty turns and asserting it. Joining
    a faction you were at war with a member of goes through settle_with_faction,
    which calls finalize_neutral -- and finalize_neutral writes a twelve-turn
    non-aggression pact. So allies ended up listed as holding truces against
    each other, and the pact outlived the alliance if either of them walked out.
    """

    def test_joining_a_faction_you_were_fighting_leaves_no_truce_behind(self):
        game = StubMapScreen(["A", "S", "G"], human_players=("A",))
        game.set_faction("Entente", "A")
        game.set_war("S", "A")

        from map_logic.diplomacy.faction_actions import finalize_faction_join
        finalize_faction_join(game.world.map_data, game.world.nation_data, "A", "S")

        self.assertEqual(queries.get_country_faction('S', game.world.nation_data), "Entente")
        self.assertFalse(at_war(game, "S", "A"))
        self.assertNotIn("A", game.world.nation_data["S"].get("truces", {}))
        self.assertNotIn("S", game.world.nation_data["A"].get("truces", {}))

    def test_an_ordinary_peace_still_writes_its_truce(self):
        """Only faction-mates are exempt -- the truce is what stops a war being
        restarted the turn after it ends."""
        game = StubMapScreen(["A", "B"])
        game.set_war("A", "B")

        from map_logic.diplomacy.war_actions import finalize_neutral
        finalize_neutral(game.world.nation_data, "A", "B")

        self.assertEqual(game.world.nation_data["A"]["truces"]["B"], c.TRUCE_TURNS)

    def test_no_faction_mates_are_truced_after_a_run_of_turns(self):
        game = two_blocs(human_players=("A",))
        for _ in range(6):
            game.run_turn()

        for nation, data in game.world.nation_data.items():
            for other in data.get("truces", {}):
                self.assertFalse(
                    queries.are_in_same_faction(nation, other, game.world.nation_data),
                    f"{nation} holds a truce against its own ally {other}")


class FactionMateCeasefireTests(unittest.TestCase):
    """The reported bug, at the branch that caused it."""

    def setUp(self):
        self.game = two_blocs(human_players=("A",))
        self.delayed = []

    def retaliate(self, sender, target, default_target="A"):
        """One model reply, as _process_pass2_delayed_actions delivers it.

        `default_target` is the nation whose proposal the sender is answering --
        which is what an unresolvable target silently became.
        """
        diplomacy_processor._process_ai_retaliation(
            self.game, sorted(self.game.world.nation_data), self.delayed, sender,
            {"action": "CEASEFIRE", "action_target": target, "message": ""},
            default_target=default_target)

    def queued(self):
        return [(entry[0], entry[1], entry[2]) for entry in self.delayed]

    def test_an_unnamed_target_no_longer_becomes_whoever_just_wrote_to_us(self):
        """The bug exactly: S answers its faction-mate A's call to arms, the
        model returns CEASEFIRE with no usable target, and get_valid_target
        hands back `default_target` -- A. That queued a ceasefire offer to an
        ally, in peacetime."""
        self.retaliate("S", "NONE", default_target="A")
        self.assertEqual(self.queued(), [])

    def test_a_garbled_target_is_dropped_rather_than_redirected(self):
        self.retaliate("S", "Freedonia", default_target="A")
        self.assertEqual(self.queued(), [])

    def test_a_ceasefire_naming_a_faction_mate_outright_is_dropped_too(self):
        self.retaliate("S", "A")
        self.assertEqual(self.queued(), [])

    def test_a_ceasefire_with_an_actual_enemy_still_goes_out(self):
        self.retaliate("A", "G")
        self.assertEqual(self.queued(), [("A", "G", "CEASEFIRE")])

    def test_a_leader_can_offer_a_member_level_ceasefire_to_an_enemy_member(self):
        self.retaliate("A", "T")
        self.assertEqual(self.queued(), [("A", "T", "CEASEFIRE")])

    def test_a_follow_up_ceasefire_is_validated_too(self):
        """_flush_queued_ai_actions injected these with no checks at all."""
        self.game.world.nation_data["S"]["queued_ai_actions"] = [
            {"target": "A", "action": "CEASEFIRE"}]

        diplomacy_processor._flush_queued_ai_actions(self.game)

        self.assertEqual(self.game.pending_action("S", "A"), "")

    def test_a_legitimate_follow_up_still_lands(self):
        self.game.world.nation_data["A"]["queued_ai_actions"] = [
            {"target": "G", "action": "CEASEFIRE"}]

        diplomacy_processor._flush_queued_ai_actions(self.game)

        self.assertEqual(self.game.pending_action("A", "G"), "CEASEFIRE")

    def test_no_faction_mate_ever_ends_up_truced_with_another(self):
        """The consequence that made the bug bite: a truce between allies makes
        join_faction_wars skip them for twelve turns."""
        for _ in range(4):
            self.game.run_turn()

        for a, b in (("A", "S"), ("G", "T")):
            self.assertNotIn(b, self.game.world.nation_data[a].get("truces", {}))
            self.assertNotIn(a, self.game.world.nation_data[b].get("truces", {}))


if __name__ == "__main__":
    unittest.main()
