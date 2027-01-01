"""Guarantees are unilateral, defensive, and short-lived when war begins."""

import asyncio
from data import queries
import unittest
from collections import defaultdict
from unittest.mock import patch


from map_logic.diplomacy import guarantees
from map_logic.diplomacy import diplomacy_processor
from map_logic.diplomacy import faction_actions
from map_logic.diplomacy import puppet_actions
from map_logic.diplomacy import war_actions
from map_logic.ai import ai_opinion
from tests.stub_map_screen import StubMapScreen


def country(**extra):
    data = {"at_war_with": [], "faction": "",
            "master": "", "puppets": [], "military_access": []}
    data.update(extra)
    return data


class GuaranteeTests(unittest.TestCase):
    def test_ai_war_desire_falls_when_the_target_is_guaranteed(self):
        class World:
            def __init__(self):
                self.nation_data = {"A": country(), "B": country(), "G": country()}
                self.claim_pressure = defaultdict(int)
                self.provs_by_owner = {"B": [1]}

            def power_ratio(self, attacker, target):
                return (2.0, 2.0) if target == "B" else (0.5, 0.5)

            def war_power_ratio(self, attacker, target):
                return self.power_ratio(attacker, target)

            def relation(self, _a, _b):
                return 0

        world = World()
        personality = {"caution": 0.5, "aggression": 0.5, "ambition": 0.5}
        with patch("map_logic.ai.ai_opinion.traits", return_value=personality):
            unguarded = ai_opinion.war_desire(world, "A", "B")
            world.nation_data["G"]["guarantees"] = ["B"]
            guarded = ai_opinion.war_desire(world, "A", "B")

        self.assertLess(guarded, unguarded)

    def test_guarantee_resolves_without_an_acceptance(self):
        screen = StubMapScreen(["A", "B"])
        diplomacy_processor.toggle_diplomacy_action(
            screen, "A", "B", guarantees.ACTION)

        asyncio.run(diplomacy_processor.process_diplomacy_turn(screen))

        self.assertEqual(guarantees.guaranteed_targets("A", screen.world.nation_data), ["B"])
        self.assertNotIn("B", screen.world.nation_data["A"]["pending_diplomacy"])

    def test_revoke_resolves_without_an_acceptance(self):
        screen = StubMapScreen(["A", "B"])
        screen.world.nation_data["A"]["guarantees"] = ["B"]
        diplomacy_processor.toggle_diplomacy_action(
            screen, "A", "B", guarantees.REVOKE_ACTION)

        asyncio.run(diplomacy_processor.process_diplomacy_turn(screen))

        self.assertEqual(guarantees.guaranteed_targets("A", screen.world.nation_data), [])
        self.assertNotIn("B", screen.world.nation_data["A"]["pending_diplomacy"])

    def test_only_a_peaceful_non_faction_target_can_be_guaranteed(self):
        data = {"A": country(), "B": country()}
        self.assertTrue(guarantees.grant("A", "B", data)[0])

        queries.set_country_faction(data, 'B', 'Bloc')
        self.assertFalse(guarantees.is_eligible("A", "B", data)[0])
        guarantees.reconcile(data)
        self.assertEqual(guarantees.guaranteed_targets("A", data), [])

    def test_defensive_declaration_calls_guarantor_before_removal(self):
        data = {"ATTACKER": country(), "DEFENDER": country(),
                "GUARANTOR": country(guarantees=["DEFENDER"])}

        war_actions.finalize_war({}, data, "ATTACKER", "DEFENDER")

        self.assertIn("ATTACKER", data["DEFENDER"]["at_war_with"])
        self.assertIn("ATTACKER", data["GUARANTOR"]["at_war_with"])
        self.assertNotIn("DEFENDER", data["GUARANTOR"].get("guarantees", []))

    def test_guarantee_does_not_help_a_country_that_started_the_war(self):
        data = {"ATTACKER": country(), "DEFENDER": country(),
                "GUARANTOR": country(guarantees=["ATTACKER"])}

        war_actions.finalize_war({}, data, "ATTACKER", "DEFENDER")

        self.assertNotIn("ATTACKER", data["GUARANTOR"]["at_war_with"])
        self.assertNotIn("DEFENDER", data["GUARANTOR"]["at_war_with"])

    def test_guarantee_honours_defence_even_when_a_truce_exists(self):
        data = {"ATTACKER": country(truces={"GUARANTOR": 8}),
                "DEFENDER": country(),
                "GUARANTOR": country(guarantees=["DEFENDER"],
                                     truces={"ATTACKER": 8})}

        war_actions.finalize_war({}, data, "ATTACKER", "DEFENDER")

        self.assertIn("ATTACKER", data["GUARANTOR"]["at_war_with"])
        self.assertNotIn("ATTACKER", data["GUARANTOR"]["truces"])

    def test_joining_a_faction_immediately_ends_guarantees_over_joiner(self):
        data = {"HOST": country(faction="Bloc", is_faction_leader=True),
                "JOINER": country(), "GUARANTOR": country(guarantees=["JOINER"])}

        self.assertTrue(faction_actions.finalize_faction_join({}, data, "HOST", "JOINER"))

        self.assertEqual(guarantees.guaranteed_targets("GUARANTOR", data), [])

    def test_a_master_and_its_puppet_cannot_guarantee_each_other(self):
        data = {"MASTER": country(), "PUPPET": country(), "SIBLING": country()}
        for puppet in ("PUPPET", "SIBLING"):
            puppet_actions.assign_puppet({}, data, "MASTER", puppet)

        self.assertFalse(guarantees.grant("MASTER", "PUPPET", data)[0])
        self.assertFalse(guarantees.grant("PUPPET", "MASTER", data)[0])
        # This one still matters: it applies when the master attacks the other puppet.
        self.assertTrue(guarantees.grant("SIBLING", "PUPPET", data)[0])

    def test_becoming_a_puppet_ends_the_guarantees_with_the_master(self):
        data = {"MASTER": country(guarantees=["PUPPET"]), "PUPPET": country(guarantees=["MASTER"]), "OTHER": country(guarantees=["PUPPET"])}

        puppet_actions.assign_puppet({}, data, "MASTER", "PUPPET")

        self.assertEqual(guarantees.guaranteed_targets("MASTER", data), [])
        self.assertEqual(guarantees.guaranteed_targets("PUPPET", data), [])
        self.assertEqual(guarantees.guaranteed_targets("OTHER", data), ["PUPPET"])


if __name__ == "__main__":
    unittest.main()
