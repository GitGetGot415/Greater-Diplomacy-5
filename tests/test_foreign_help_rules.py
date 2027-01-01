"""The scenario rules that allow guarantees, volunteers and military attachés."""

import asyncio
import unittest

from map_logic.ai import scripted_events
from map_logic.diplomacy import diplomacy_processor, guarantees, military_attaches, volunteers
from map_logic.diplomacy.action_definitions import availability
from tests.stub_map_screen import StubMapScreen

RULES = {"allow_guarantees": (guarantees.ACTION, "D"),
         "allow_volunteers": (volunteers.ACTION, "B"),
         "allow_military_attaches": (military_attaches.ACTION, "B")}


def division():
    return {"owner": "A", "type": "Infantry Type 1910", "health": 100, "max_health": 100,
            "attack": 10, "defense": 10, "speed": 1, "order": {"type": "MOVE", "path": []}}


class ForeignHelpRuleTests(unittest.TestCase):
    """B and C are at war. A and D are at peace."""

    def setUp(self):
        self.game = StubMapScreen(["A", "B", "C", "D"], human_players=("A",))
        self.game.set_war("B", "C")
        self.game.border(self.game.home_of("A")["id"], self.game.home_of("B")["id"])
        self.countries = self.game.world.nation_data
        self.settings = self.game.world.scenario_settings
        self.settings["fog_of_war"] = True  # An attaché needs fog, whatever the default is.
        self.home = self.game.home_of("A")
        self.home["units"] = [division()]

    def allowed(self):
        return {rule for rule, (action, target) in RULES.items() if availability(self.game, "A", target, action).allowed}

    def test_every_rule_allows_its_action_by_default(self):
        self.assertFalse(RULES.keys() & self.settings.keys(), "an older scenario has none of these keys")
        self.assertEqual(self.allowed(), set(RULES))
        self.assertTrue(volunteers.can_offer(self.game, "A", "B")[0])

    def test_each_rule_turns_off_only_its_own_action(self):
        for rule, (action, target) in RULES.items():
            with self.subTest(rule=rule):
                self.settings[rule] = False
                self.assertEqual(self.allowed(), RULES.keys() - {rule})
                reason = diplomacy_processor.toggle_diplomacy_action(self.game, "A", target, action)
                self.assertEqual(reason, availability(self.game, "A", target, action).reason)
                self.assertNotIn(target, self.countries["A"]["pending_diplomacy"])
                self.settings[rule] = True

    def test_no_division_leaves_the_map_while_volunteers_are_off(self):
        self.settings["allow_volunteers"] = False
        details, error = volunteers.create_offer(self.game, "A", "B", [(self.home, self.home["units"][0])])
        self.assertIsNone(details)
        self.assertEqual(error, volunteers.can_offer(self.game, "A", "B")[1])
        self.assertEqual(len(self.home["units"]), 1)

    def test_a_scripted_event_follows_the_rules_too(self):
        for allowed in (False, True):
            with self.subTest(allowed=allowed):
                self.setUp()  # An event fires only once in each game.
                self.settings.update(use_scripted_events=True, allow_guarantees=allowed)
                self.countries["A"]["scripted_events"] = [{
                    "conditions": [{"kind": "always", "chain": "AND"}],
                    "actions": [{"kind": "draft_diplomacy", "request": guarantees.ACTION, "country": "D", "message": ""}],
                    "fire_once": True, "trigger_type": "Both"}]
                scripted_events.process_scripted_events(self.game)
                asyncio.run(diplomacy_processor.process_diplomacy_turn(self.game))
                self.assertEqual(guarantees.guaranteed_targets("A", self.countries), ["D"] if allowed else [])

    def test_help_that_already_exists_stays_and_can_still_end(self):
        self.countries["A"].update(guarantees=["D"], military_attaches=["B"])
        self.settings.update(dict.fromkeys(RULES, False))
        asyncio.run(diplomacy_processor.process_diplomacy_turn(self.game))
        self.assertEqual(guarantees.guaranteed_targets("A", self.countries), ["D"])
        self.assertEqual(military_attaches.hosts_for("A", self.countries), ["B"])
        for target, action in (("D", guarantees.REVOKE_ACTION), ("B", military_attaches.WITHDRAW_ACTION)):
            diplomacy_processor.toggle_diplomacy_action(self.game, "A", target, action)
        asyncio.run(diplomacy_processor.process_diplomacy_turn(self.game))
        self.assertEqual(guarantees.guaranteed_targets("A", self.countries), [])
        self.assertEqual(military_attaches.hosts_for("A", self.countries), [])


if __name__ == "__main__":
    unittest.main()
