"""Covers who a war is between and who may end it.

Peace had never heard of a faction. A single member could sign its own treaty
and leave a war its bloc was still fighting, which is the state behind an AI
sitting inside a faction while quietly ignoring one member of the enemy bloc.
"""

import unittest


from map_logic.diplomacy import peace_scope, puppet_actions
from data import queries
from tests.stub_map_screen import StubMapScreen


class UnalignedTests(unittest.TestCase):
    def setUp(self):
        self.game = StubMapScreen(["A", "B"])
        self.game.set_war("A", "B")

    def test_two_loners_negotiate_bilaterally(self):
        role = peace_scope.negotiation_role("A", "B", self.game.world.nation_data)
        self.assertEqual(role, peace_scope.BILATERAL)
        self.assertFalse(peace_scope.binds_whole_bloc(role))

    def test_the_sides_are_just_the_two_of_them(self):
        self.assertEqual(peace_scope.war_sides("A", "B", self.game.world.nation_data),
                         (["A"], ["B"]))

    def test_a_puppet_cannot_settle_its_own_war(self):
        self.game.world.nation_data["A"]["master"] = "C"
        self.assertIsNone(peace_scope.negotiation_role("A", "B", self.game.world.nation_data))
        self.assertIn("Puppets", peace_scope.refusal_reason("A", "B", self.game.world.nation_data))

    def test_bilateral_offers_include_fighting_subjects_in_both_directions(self):
        for country in ("P", "Q", "R", "Neutral", "Third"):
            self.game._add_country(country)
        world = self.game.world
        countries = world.nation_data
        puppet_actions.assign_puppet(world.map_data, countries, "A", "P")
        puppet_actions.assign_puppet(world.map_data, countries, "P", "Q")
        puppet_actions.assign_puppet(world.map_data, countries, "B", "R")
        # A scenario can also have a subject outside this particular war.
        countries["A"]["puppets"].append("Neutral")
        countries["Neutral"]["master"] = "A"
        self.game.set_war("Neutral", "Third")

        self.assertEqual(peace_scope.deal_sides("A", "B", countries), (["A", "P", "Q"], ["B", "R"]))
        self.assertEqual(peace_scope.deal_sides("B", "A", countries), (["B", "R"], ["A", "P", "Q"]))


class BlocTests(unittest.TestCase):
    """Entente (A leads, with S) against the Alliance (G leads, with T)."""

    def setUp(self):
        self.game = StubMapScreen(["A", "S", "G", "T"], human_players=("A",))
        self.game.set_faction("Entente", "A", "S")
        self.game.set_faction("Alliance", "G", "T")
        for ours in ("A", "S"):
            for theirs in ("G", "T"):
                self.game.set_war(ours, theirs)

    def test_the_sides_are_the_whole_blocs(self):
        mine, theirs = peace_scope.war_sides("A", "G", self.game.world.nation_data)
        self.assertEqual(sorted(mine), ["A", "S"])
        self.assertEqual(sorted(theirs), ["G", "T"])

    def test_a_leader_speaks_for_its_bloc(self):
        role = peace_scope.negotiation_role("A", "G", self.game.world.nation_data)
        self.assertEqual(role, peace_scope.BLOC_LEADER)
        self.assertTrue(peace_scope.binds_whole_bloc(role))

    def test_a_leader_deal_binds_every_member(self):
        mine, theirs = peace_scope.deal_sides("A", "G", self.game.world.nation_data)
        self.assertEqual(sorted(mine), ["A", "S"])
        self.assertEqual(peace_scope.bound_members(mine, "A"), ["S"])

    def test_a_leader_may_settle_with_an_individual_enemy_member(self):
        """Only T settles; G and the rest of the Alliance fight on."""
        role = peace_scope.negotiation_role("A", "T", self.game.world.nation_data)
        self.assertEqual(role, peace_scope.MEMBER_SEPARATE_PEACE)
        self.assertEqual(peace_scope.refusal_reason("A", "T", self.game.world.nation_data), "")
        mine, theirs = peace_scope.deal_sides("A", "T", self.game.world.nation_data)
        self.assertEqual(sorted(mine), ["A", "S"])
        self.assertEqual(theirs, ["T"])

    def test_a_member_may_offer_the_leader_the_same_limited_peace(self):
        role = peace_scope.negotiation_role("S", "G", self.game.world.nation_data)
        self.assertEqual(role, peace_scope.MEMBER_SEPARATE_PEACE)
        mine, theirs = peace_scope.deal_sides("S", "G", self.game.world.nation_data)
        self.assertEqual(mine, ["S"])
        self.assertEqual(sorted(theirs), ["G", "T"])

    def test_a_member_level_peace_includes_the_departing_members_puppet(self):
        self.game._add_country("P")
        world = self.game.world
        countries = world.nation_data
        puppet_actions.assign_puppet(world.map_data, countries, "T", "P")
        self.assertEqual(peace_scope.deal_sides("A", "T", countries), (["A", "S"], ["T", "P"]))
        self.assertEqual(peace_scope.deal_sides("T", "A", countries), (["T", "P"], ["A", "S"]))

    def test_a_separate_peace_is_one_nation_against_the_whole_enemy_bloc(self):
        mine, theirs = peace_scope.deal_sides("S", "G", self.game.world.nation_data)
        self.assertEqual(mine, ["S"])
        self.assertEqual(sorted(theirs), ["G", "T"])
        self.assertEqual(peace_scope.bound_members(mine, "S"), [])

    def test_a_member_still_cannot_pick_off_another_member(self):
        self.assertIsNone(peace_scope.negotiation_role("S", "T", self.game.world.nation_data))

    def test_a_faction_mate_at_peace_is_not_dragged_to_the_table(self):
        neutral = "N"
        self.game.world.nation_data[neutral] = dict(self.game.world.nation_data["S"], name=neutral,
                                              at_war_with=[], truces={})
        self.game.add_province(neutral)
        queries.set_country_faction(self.game.world.nation_data, neutral, 'Entente')

        mine, _ = peace_scope.war_sides("A", "G", self.game.world.nation_data)
        self.assertNotIn(neutral, mine)

    def test_the_signatory_is_a_party_even_if_it_has_stopped_fighting(self):
        """A leader negotiating for its bloc need not personally still be at
        war with anyone left standing, but it is the one signing."""
        self.game.world.nation_data["A"]["at_war_with"] = []
        mine, theirs = peace_scope.war_sides("A", "G", self.game.world.nation_data)
        self.assertIn("A", mine)
        self.assertIn("S", mine)
        self.assertTrue(theirs)

    def test_leader_can_still_open_member_peace_when_only_an_ally_fights(self):
        """The map action must be peace, not a second war declaration."""
        self.game.world.nation_data["A"]["at_war_with"].remove("T")
        self.game.world.nation_data["T"]["at_war_with"].remove("A")

        self.assertFalse(queries.are_at_war("A", "T", self.game.world.nation_data))
        self.assertTrue(peace_scope.has_settleable_war("A", "T", self.game.world.nation_data))
        mine, theirs = peace_scope.deal_sides("A", "T", self.game.world.nation_data)
        self.assertEqual(sorted(mine), ["A", "S"])
        self.assertEqual(theirs, ["T"])


class LeadershipTests(unittest.TestCase):
    def setUp(self):
        self.game = StubMapScreen(["A", "S", "G"], human_players=("A",))
        self.game.set_faction("Entente", "A", "S")
        self.game.set_war("A", "G")
        self.game.set_war("S", "G")

    def test_an_unaligned_enemy_can_still_be_talked_to_directly(self):
        self.assertEqual(peace_scope.negotiation_role("A", "G", self.game.world.nation_data),
                         peace_scope.BLOC_LEADER)

    def test_a_bloc_deal_with_a_loner_still_binds_the_bloc(self):
        mine, theirs = peace_scope.deal_sides("A", "G", self.game.world.nation_data)
        self.assertEqual(sorted(mine), ["A", "S"])
        self.assertEqual(theirs, ["G"])

    def test_puppets_ride_along_on_their_masters_side(self):
        self.game.world.nation_data["P"] = dict(self.game.world.nation_data["S"], name="P",
                                          faction="", at_war_with=["G"], puppets=[])
        self.game.add_province("P")
        self.game.world.nation_data["P"]["master"] = "A"
        self.game.world.nation_data["A"]["puppets"] = ["P"]
        self.game.world.nation_data["G"]["at_war_with"].append("P")

        mine, _ = peace_scope.war_sides("A", "G", self.game.world.nation_data)
        self.assertIn("P", mine)


if __name__ == "__main__":
    unittest.main()
