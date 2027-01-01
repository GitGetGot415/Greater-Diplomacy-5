"""Taking a faction's leadership off the country that founded it.

Leadership was permanent. Whoever created a faction spoke for it at the peace
table, chose who was kicked out and whether it existed at all, and no amount of
outgrowing them changed that -- a member with five times the leader's army still
had to ask permission to open talks, and still had its own territory put on the
table by somebody else.

The rule that replaces it is deliberately hard to trip by accident. Outweighing
the leader is not enough; two comparable powers do that to each other every
other turn as units are built and lost, and a bloc whose leadership changed on
that would be unreadable. It takes FACTION_CHALLENGE_MARGIN times their weight,
held for FACTION_CHALLENGE_TURNS consecutive turns, with the count reset by the
first turn it slips.
"""

import unittest


import data.constants as c
from data import queries
from data.session_state import REALTIME, TOURNAMENT
from map_logic.diplomacy import faction_leadership, war_score
from tests.stub_map_screen import StubMapScreen


class Bloc(unittest.TestCase):
    """Leader runs The Pact; Rival and Loyal are members.

    Weight is read off income (get_economic_power) rather than armies, so a
    test can say "twice as strong" in one line instead of placing units.
    """

    def setUp(self):
        self.game = StubMapScreen(["Leader", "Rival", "Loyal", "Outsider"])
        self.game.set_faction("The Pact", "Leader", "Rival", "Loyal")
        self.weigh("Leader", 1000)
        self.weigh("Rival", 1000)
        self.weigh("Loyal", 1000)

    def weigh(self, country, materials):
        self.game.set_income(country, materials=materials, fuel=0, manpower=0)

    def tick(self, times=1):
        for _ in range(times):
            faction_leadership.tick(self.game)

    def held(self, country):
        return faction_leadership.turns_held(country, self.game.world.nation_data)

    def leader(self):
        return queries.get_faction_leader("The Pact", self.game.world.nation_data)


class PressureTests(Bloc):
    def test_a_member_no_stronger_than_its_leader_never_starts_counting(self):
        self.tick(20)
        self.assertEqual(self.held("Rival"), 0)

    def test_nor_does_merely_pulling_ahead(self):
        """The margin is the whole point. Without it a bloc's leadership would
        follow whichever of two comparable powers last finished a tank."""
        self.weigh("Rival", 1400)   # 1.4x, under the 1.5x bar
        self.tick(20)
        self.assertEqual(self.held("Rival"), 0)

    def test_but_clearing_the_margin_does(self):
        self.weigh("Rival", 2000)
        self.tick(3)
        self.assertEqual(self.held("Rival"), 3)

    def test_and_one_bad_turn_puts_it_back_to_nothing(self):
        self.weigh("Rival", 2000)
        self.tick(5)
        self.weigh("Rival", 1000)
        self.tick(1)
        self.assertEqual(self.held("Rival"), 0)

    def test_the_leader_is_not_measured_against_itself(self):
        self.weigh("Leader", 9999)
        self.tick(10)
        self.assertEqual(self.held("Leader"), 0)

    def test_nor_is_a_nation_outside_the_faction(self):
        self.weigh("Outsider", 99999)
        self.tick(10)
        self.assertEqual(self.held("Outsider"), 0)

    def test_a_puppet_has_no_claim_to_press(self):
        """Its alignment is its master's. Leading a faction out from under the
        overlord that put it in one is the same broken state as joining one
        alone, and can_choose_own_faction is the rule that says so."""
        self.game.world.nation_data["Rival"]["master"] = "Outsider"
        self.weigh("Rival", 9999)
        self.tick(10)
        self.assertEqual(self.held("Rival"), 0)
        self.assertFalse(faction_leadership.can_claim(self.game, "Rival"))

    def test_the_count_is_dropped_on_the_way_out_of_the_faction(self):
        """Not merely on the next tick. Walking out is not a way to bank six
        turns of pressure against a bloc you might rejoin, and a save taken
        between turns would otherwise carry the stale number."""
        from map_logic.diplomacy import faction_actions

        self.weigh("Rival", 2000)
        self.tick(4)
        faction_actions.leave_faction(self.game.world.nation_data, "Rival")
        self.assertEqual(self.held("Rival"), 0)

    def test_and_when_the_faction_is_disbanded_under_them(self):
        from map_logic.diplomacy import faction_actions

        self.weigh("Rival", 2000)
        self.tick(4)
        faction_actions.finalize_disband_faction(self.game.world.nation_data, "Leader")
        self.assertEqual(self.held("Rival"), 0)


class ClaimTests(Bloc):
    def qualify(self, country="Rival", turns=c.FACTION_CHALLENGE_TURNS):
        self.weigh(country, 2000)
        self.tick(turns)

    def test_one_turn_short_is_short(self):
        self.qualify(turns=c.FACTION_CHALLENGE_TURNS - 1)
        self.assertFalse(faction_leadership.can_claim(self.game, "Rival"))

    def test_and_the_last_one_unlocks_it(self):
        self.qualify()
        self.assertTrue(faction_leadership.can_claim(self.game, "Rival"))

    def claims(self):
        return {row["nation"]: row["claim"] for row in faction_leadership.member_strengths(self.game, "The Pact")}

    def test_the_screen_can_say_how_far_along_it_is(self):
        self.qualify(turns=3)
        claim = self.claims()["Rival"]
        self.assertEqual((claim["held"], claim["needed"], claim["ahead"]), (3, c.FACTION_CHALLENGE_TURNS, True))

    def test_only_members_free_to_challenge_have_a_claim(self):
        self.game.world.nation_data["Loyal"]["master"] = "Leader"
        claims = self.claims()
        self.assertEqual(set(claims), {"Leader", "Rival", "Loyal"})
        self.assertIsNone(claims["Leader"])
        self.assertIsNone(claims["Loyal"])
        self.assertIsNotNone(claims["Rival"])


class TransferTests(Bloc):
    def setUp(self):
        super().setUp()
        self.weigh("Rival", 2000)
        self.tick(c.FACTION_CHALLENGE_TURNS)
        faction_leadership.transfer(self.game.world.nation_data, "Leader", "Rival")

    def test_exactly_one_nation_leads_afterwards(self):
        flags = [n for n in ("Leader", "Rival", "Loyal")
                 if queries.is_faction_leader(n, self.game.world.nation_data)]
        self.assertEqual(flags, ["Rival"])

    def test_the_faction_itself_is_untouched(self):
        """Its name, its roster and its pre-war map are keyed by the faction and
        not by whoever leads it, so a handover moves two booleans and nothing
        else has to be rewritten."""
        self.assertEqual(sorted(queries.get_faction_members("The Pact",
                                                            self.game.world.nation_data)),
                         ["Leader", "Loyal", "Rival"])

    def test_every_member_starts_counting_again(self):
        """The new leader is a new bar. A country that had been closing on the old
        one has not outweighed anybody yet."""
        self.assertEqual(self.held("Rival"), 0)
        self.assertEqual(self.held("Loyal"), 0)

    def test_the_deposed_leader_resents_it_and_nobody_else_does(self):
        mods = self.game.world.nation_data["Leader"].get("temp_modifiers", {})
        self.assertIn("deposed", mods.get("Rival", {}))
        self.assertNotIn("deposed",
                         self.game.world.nation_data["Loyal"].get("temp_modifiers", {})
                         .get("Rival", {}))

    def test_the_old_leader_can_now_start_a_claim_of_its_own(self):
        """Nothing is one-way about this. It is still in the faction, and if it
        rebuilds it can take the chair back the same way it lost it."""
        self.weigh("Leader", 4000)
        self.tick(c.FACTION_CHALLENGE_TURNS)
        self.assertTrue(faction_leadership.can_claim(self.game, "Leader"))


class TurnTests(Bloc):
    """The whole path: queue the action the way the button does, run the turn."""

    def qualify(self):
        self.weigh("Rival", 2000)
        self.tick(c.FACTION_CHALLENGE_TURNS)

    def claim(self):
        return self.game.propose("Rival", "Rival", "CLAIM_FACTION_LEADERSHIP")

    def test_a_qualified_claim_changes_the_leader(self):
        self.qualify()
        self.claim()
        self.game.run_turn()
        self.assertEqual(self.leader(), "Rival")

    def test_strongest_simultaneous_claimant_wins_even_if_processed_later(self):
        """The earlier nation_data entry must not beat a stronger challenger."""
        self.weigh("Rival", 2000)
        self.weigh("Loyal", 3000)
        self.tick(c.FACTION_CHALLENGE_TURNS)
        self.assertTrue(faction_leadership.can_claim(self.game, "Rival"))
        self.assertTrue(faction_leadership.can_claim(self.game, "Loyal"))

        self.claim()
        self.game.propose("Loyal", "Loyal", "CLAIM_FACTION_LEADERSHIP")
        self.game.run_turn()

        strongest = max(("Rival", "Loyal"),
                        key=lambda country: faction_leadership.power_of(self.game, country))
        self.assertEqual(self.leader(), strongest)
        self.assertEqual(faction_leadership.turns_held("Rival", self.game.world.nation_data), 0)

    def test_equal_power_simultaneous_claims_choose_randomly_among_the_strongest(self):
        from random import choice as real_choice
        from unittest.mock import patch

        self.weigh("Rival", 2000)
        self.weigh("Loyal", 2000)
        self.tick(c.FACTION_CHALLENGE_TURNS)

        self.claim()
        self.game.propose("Loyal", "Loyal", "CLAIM_FACTION_LEADERSHIP")
        def choose_claimant(options):
            if set(options) == {"Rival", "Loyal"}:
                return "Loyal"
            return real_choice(options)

        with patch.object(faction_leadership.random, "choice", side_effect=choose_claimant) as choose:
            self.game.run_turn()

        self.assertEqual(self.leader(), "Loyal")
        self.assertTrue(any(set(call.args[0]) == {"Rival", "Loyal"}
                            for call in choose.call_args_list))

    def test_and_tells_the_rest_of_the_faction(self):
        self.qualify()
        self.claim()
        self.game.run_turn()
        self.assertTrue(self.game.inbound("Loyal", "Rival"),
                        "the other members heard nothing about it")

    def test_a_claim_whose_army_evaporates_in_transit_does_nothing(self):
        """It is queued a turn ahead, and a turn is long enough to lose the war
        that justified it. Re-checked where it executes rather than trusted from
        where it was pressed."""
        self.qualify()
        self.claim()
        self.weigh("Rival", 100)
        self.game.run_turn()
        self.assertEqual(self.leader(), "Leader")

    def test_an_unqualified_claim_does_nothing(self):
        self.claim()
        self.game.run_turn()
        self.assertEqual(self.leader(), "Leader")


class AiClaimTests(Bloc):
    """The AI takes the chair too, or the mechanic is the player's alone."""

    def setUp(self):
        super().setUp()
        self.weigh("Rival", 2000)
        self.tick(c.FACTION_CHALLENGE_TURNS)

    def offered(self, ambition):
        from map_logic.ai import ai_candidates, ai_diplomacy

        settings = {"ai_personality_overrides": {"Rival": {"ambition": ambition}}}
        self.game.world.nation_data["Rival"].pop("personality", None)
        bag = ai_candidates.Collector("Rival", {})
        ai_diplomacy._claim_faction_leadership(bag, self.game, "Rival", settings)
        return [candidate.action for candidate in bag.ranked()]

    def test_an_ambitious_member_takes_it(self):
        self.assertIn("CLAIM_FACTION_LEADERSHIP", self.offered(0.9))

    def test_a_content_one_stays_a_follower(self):
        """However heavy it has grown. Otherwise the strongest army in every
        bloc mechanically ends up at its head, which is a rule rather than a
        decision."""
        self.assertEqual(self.offered(0.1), [])

    def test_and_nobody_claims_what_they_have_not_earned(self):
        self.weigh("Rival", 1000)
        self.tick(1)
        self.assertEqual(self.offered(0.9), [])


class ContenderTests(Bloc):
    """What the faction screen prints under the leader's name, and what puts
    the (!) on the Faction button for everyone in the bloc.

    Before this, a claim was legible from exactly one place -- the button on the
    faction screen, which only ever spoke about the player. A leader had no way
    to know it was being challenged, and the first anybody heard of a handover
    was the handover.
    """

    def contenders(self):
        return faction_leadership.contenders(self.game.world.nation_data, "The Pact")

    def test_a_quiet_faction_has_nobody_to_report(self):
        self.tick(20)
        self.assertEqual(self.contenders(), [])

    def test_a_member_building_a_claim_is_named_with_its_progress(self):
        self.weigh("Rival", 2000)
        self.tick(2)
        self.assertEqual(self.contenders(),
                         [("Rival", 2, c.FACTION_CHALLENGE_TURNS)])

    def test_several_members_can_be_closing_at_once(self):
        """The screen has to be a list, not a line."""
        self.weigh("Rival", 2000)
        self.tick(3)
        self.weigh("Loyal", 2000)
        self.tick(1)

        self.assertEqual([n for n, _held, _needed in self.contenders()],
                         ["Rival", "Loyal"])

    def test_the_nearest_claim_is_listed_first(self):
        self.weigh("Rival", 2000)
        self.tick(3)
        self.weigh("Loyal", 2000)
        self.tick(1)

        held = [h for _n, h, _needed in self.contenders()]
        self.assertEqual(held, sorted(held, reverse=True))

    def test_a_claim_that_slips_stops_being_reported(self):
        self.weigh("Rival", 2000)
        self.tick(3)
        self.weigh("Rival", 1000)
        self.tick(1)
        self.assertEqual(self.contenders(), [])

    def test_a_nation_in_no_faction_asks_about_nothing(self):
        self.assertEqual(faction_leadership.contenders(self.game.world.nation_data, ""), [])


class SuccessionTests(Bloc):
    """A faction whose leader is conquered gets another one.

    Peace is negotiated with whoever runs a bloc (peace_scope.negotiation_role),
    so a bloc with nobody running it is one nobody can ever make peace with.
    saves/PORTUGAL IS GONE WHY UK CANT PEACE is the United Kingdom alone in The
    Portugal Pact, at war, with no leader and no way to get one: tick saw the
    state and deliberately left it alone, and `eligible` needs a living leader
    to measure a challenger against.
    """

    def orphan(self):
        """Take the leader off the map the way a conquest does."""
        from map_logic.territory import ownership 
        for prov in list(self.game.world.map_data.values()):
            if prov.get("owner") == "Leader":
                ownership.conquer_province(self.game, prov, "Outsider")

    def test_the_chair_stays_with_the_exiled_leader(self):
        self.weigh("Rival", 5000)
        self.orphan()
        self.assertEqual(self.leader(), "Leader")

    def test_an_exiled_leader_does_not_yield_to_the_strongest_member(self):
        self.weigh("Loyal", 5000)
        self.orphan()
        self.assertEqual(self.leader(), "Leader")

    def test_the_conquered_leader_remains_in_the_faction(self):
        self.orphan()
        self.assertEqual(queries.get_country_faction('Leader', self.game.world.nation_data), "The Pact")
        self.assertTrue(queries.is_faction_leader('Leader', self.game.world.nation_data))

    def test_exactly_one_nation_leads_afterwards(self):
        self.orphan()
        leaders = [n for n in ("Leader", "Rival", "Loyal")
                   if queries.is_faction_leader(n, self.game.world.nation_data)]
        self.assertEqual(len(leaders), 1)

    def test_existing_challenges_are_not_reset_by_exile(self):
        self.weigh("Rival", 5000)
        self.tick(3)
        self.orphan()
        self.assertEqual(self.held("Loyal"), 0)
        self.assertEqual(self.held("Rival"), 3)

    def test_a_save_already_left_leaderless_heals_on_the_next_turn(self):
        """tick used to name this state in a comment and step over it."""
        for member in ("Leader", "Rival", "Loyal"):
            queries.set_faction_leadership(self.game.world.nation_data, member, False)
        self.weigh("Loyal", 5000)

        self.tick(1)

        self.assertEqual(self.leader(), "Loyal")

    def test_a_faction_with_no_territory_is_disbanded(self):
        from map_logic.territory import ownership 
        for prov in list(self.game.world.map_data.values()):
            if prov.get("owner") in ("Leader", "Rival", "Loyal"):
                ownership.conquer_province(self.game, prov, "Outsider")

        for member in ("Leader", "Rival", "Loyal"):
            self.assertEqual(queries.get_country_faction(member, self.game.world.nation_data), "")
            self.assertNotIn(member, queries.get_politically_active_countries(
                self.game.world.map_data, self.game.world.nation_data))


class StrengthTests(unittest.TestCase):
    def test_the_scale_is_the_one_the_peace_table_uses(self):
        """A second definition of "stronger" would be a second answer to the
        question the leverage bar already answers."""
        game = StubMapScreen(["A"])
        self.assertEqual(faction_leadership.power_of(game, "A"),
                         war_score.country_power(game, "A"))

    def test_the_member_list_uses_that_scale_and_ranks_by_it(self):
        game = StubMapScreen(["A", "B", "C"])
        game.set_faction("The Pact", "A", "B", "C")
        for country, materials in (("A", 2000), ("B", 5000), ("C", 1000)):
            game.set_income(country, materials=materials)
        rows = faction_leadership.member_strengths(game, "The Pact")
        self.assertEqual([row["nation"] for row in rows], ["B", "A", "C"])
        for row in rows:
            self.assertAlmostEqual(row["power"]["total"], faction_leadership.power_of(game, row["nation"]))
        self.assertAlmostEqual(sum(row["share"] for row in rows), 1.0)

    def test_a_faction_without_strength_has_no_shares(self):
        game = StubMapScreen(["A", "B"])
        game.set_faction("The Pact", "A", "B")
        for country in ("A", "B"):
            game.set_income(country, materials=0, fuel=0, manpower=0)
        rows = faction_leadership.member_strengths(game, "The Pact")
        self.assertEqual([row["share"] for row in rows], [0.0, 0.0])
        self.assertFalse(any(row["claim"] and row["claim"]["ahead"] for row in rows))

    def test_a_network_player_reads_the_income_that_the_host_sent(self):
        """The player's copy has no foreign research, so a local income sum is wrong."""
        game = StubMapScreen(["A", "B"])
        game.set_faction("The Pact", "A", "B")
        game.set_income("B", materials=1000, fuel=0, manpower=0)
        game.country_economy_summaries = {"B": {"resources": [
            {"resource": resource, "income": income}
            for resource, income in (("materials", 4000), ("fuel", 0), ("manpower", 0))]}}
        local = war_score.country_power(game, "B")
        own = war_score.country_power(game, "A")
        for mode in (TOURNAMENT, REALTIME):
            game.session.mode = mode
            self.assertAlmostEqual(war_score.country_power(game, "B"), local * 4)
            self.assertEqual(war_score.country_power(game, "A"), own)

    def test_spending_a_stockpile_does_not_change_strength(self):
        """Economic strength is income only. Queuing production spends the
        stockpile at once, and that must not weaken a challenger mid-turn."""
        game = StubMapScreen(["A"])
        before = war_score.country_power(game, "A")
        for resource in ("manpower", "materials", "fuel"):
            game.world.nation_data["A"][resource] = 0
        self.assertEqual(war_score.country_power(game, "A"), before)

    def test_a_bloc_is_the_sum_of_its_members(self):
        game = StubMapScreen(["A", "B"])
        self.assertAlmostEqual(
            war_score._bloc_power(game, ["A", "B"]),
            war_score.country_power(game, "A") + war_score.country_power(game, "B"))


if __name__ == "__main__":
    unittest.main()
