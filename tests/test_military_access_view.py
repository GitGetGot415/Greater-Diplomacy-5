"""Military access is stored on the granting side only.

That makes the two directions genuinely different questions -- who may march
through this nation, and whose land it may march through -- and only the first
was answerable without a sweep. Neither was listed anywhere in the UI; access
showed up solely as the enabled/disabled state of a button.
"""

import random
import unittest


from data import queries
from map_logic.diplomacy import puppet_actions, war_actions


class MilitaryAccessViewTests(unittest.TestCase):
    def setUp(self):
        # Avaria lets Borland and Cirenia through. Nobody lets Avaria through.
        self.nation_data = {
            "Avaria": {"military_access": ["Borland", "Cirenia"]},
            "Borland": {"military_access": ["Cirenia"]},
            "Cirenia": {},
            "GLOBAL_EVENTS": ["not a nation"],
        }

    def test_granted_by_lists_who_may_walk_through_us(self):
        self.assertEqual(queries.get_military_access_granted_by("Avaria", self.nation_data),
                         ["Borland", "Cirenia"])

    def test_granted_to_lists_whose_land_we_may_walk_through(self):
        self.assertEqual(queries.get_military_access_granted_to("Cirenia", self.nation_data),
                         ["Avaria", "Borland"])

    def test_the_two_directions_are_not_the_same_question(self):
        """Access is one-way: Avaria grants Borland passage, not the reverse."""
        self.assertIn("Borland", queries.get_military_access_granted_by("Avaria", self.nation_data))
        self.assertNotIn("Borland", queries.get_military_access_granted_to("Avaria", self.nation_data))

    def test_a_nation_granting_nothing_reports_nothing(self):
        self.assertEqual(queries.get_military_access_granted_by("Cirenia", self.nation_data), [])

    def test_a_nation_nobody_admits_reports_nothing(self):
        self.assertEqual(queries.get_military_access_granted_to("Avaria", self.nation_data), [])

    def test_non_nation_entries_are_skipped(self):
        """nation_data carries GLOBAL_EVENTS, which is a list, not a nation."""
        self.assertEqual(queries.get_military_access_granted_to("not a nation", self.nation_data), [])

    def test_the_returned_list_is_a_copy(self):
        """Callers must not be able to grant access by editing a panel's list."""
        got = queries.get_military_access_granted_by("Avaria", self.nation_data)
        got.append("Dessia")
        self.assertNotIn("Dessia", self.nation_data["Avaria"]["military_access"])

    def test_an_unknown_nation_is_handled(self):
        self.assertEqual(queries.get_military_access_granted_by("Nowhere", self.nation_data), [])


class InheritedPassageTests(unittest.TestCase):
    def setUp(self):
        self.nations = {country: {} for country in ("Master", "Subject", "Subsubject", "Ally", "Grantor")}
        self.port = {"owner": "Grantor", "terrain": "plains", "is_coastal": True}
        puppet_actions.assign_puppet({}, self.nations, "Master", "Subject")
        puppet_actions.assign_puppet({}, self.nations, "Subject", "Subsubject")

    def test_nested_subjects_inherit_one_way_grants_until_revoked(self):
        self.nations["Grantor"]["military_access"] = ["Master"]
        self.assertTrue(queries.can_land_units_enter("Subsubject", self.port, self.nations))
        self.assertTrue(queries.can_ships_enter("Subsubject", self.port, self.nations))
        self.assertFalse(queries.needs_military_access_request("Subsubject", "Grantor", self.nations))
        self.assertFalse(queries.can_use_passage("Grantor", "Subsubject", self.nations))
        self.assertEqual(queries.get_military_access_granted_by("Grantor", self.nations), ["Master"])

        war_actions.revoke_military_access(self.nations, "Grantor", "Master")
        self.assertTrue(queries.needs_military_access_request("Subsubject", "Grantor", self.nations))
        self.assertFalse(queries.can_ships_enter("Subsubject", self.port, self.nations))

    def test_subject_uses_masters_faction_passage_until_independent(self):
        queries.set_country_faction(self.nations, "Master", "Test Faction")
        queries.set_country_faction(self.nations, "Ally", "Test Faction")
        self.assertTrue(queries.can_use_passage("Subject", "Ally", self.nations))

        puppet_actions.break_puppet_link(self.nations, "Master", "Subject")
        self.assertFalse(queries.can_use_passage("Subject", "Ally", self.nations))
        self.assertFalse(queries.can_use_passage("Subsubject", "Ally", self.nations))

    def test_enemy_port_cannot_be_used_through_master(self):
        self.nations["Grantor"]["military_access"] = ["Master"]
        war_actions.link_war(self.nations, "Subject", "Grantor")
        self.assertFalse(queries.can_ships_enter("Subject", self.port, self.nations))
        self.assertTrue(queries.can_land_units_enter("Subject", self.port, self.nations))

    def test_passage_owners_match_the_rule_for_every_country(self):
        rng = random.Random(3)
        names = [f"Fixture {number}" for number in range(9)]
        allowed = 0
        for case in range(60):
            nations = {name: {"military_access": rng.sample(names, 2), "at_war_with": rng.sample(names, rng.randrange(3))} for name in names}
            for subject in rng.sample(names, 4):
                nations[subject]["master"] = rng.choice(names)
            for member in rng.sample(names, 3):
                queries.set_country_faction(nations, member, "Test Faction")
            grantors = {name: {owner for owner in names if name in nations[owner]["military_access"]} for name in names}
            for name in names:
                expected = {owner for owner in names if queries.can_use_passage(name, owner, nations)}
                allowed += len(expected)
                with self.subTest(case=case, name=name):
                    self.assertEqual(queries.passage_owners(name, nations, grantors), expected)
        self.assertGreater(allowed, 0)


if __name__ == "__main__":
    unittest.main()
