"""Military attachés share vision only while their host remains eligible and shows something new."""

import asyncio
import unittest


from data import queries
from map_logic.ai import ai_evaluation, ai_prompts
from map_logic.diplomacy import (diplomacy_processor, faction_actions, military_attaches, puppet_actions, treaty_effects, volunteers, war_actions)
from map_logic.diplomacy.action_definitions import availability
from tests.stub_map_screen import MapDouble, StubMapScreen


def country(**extra):
    data = {"at_war_with": [], "faction": "", "master": "",
            "puppets": [], "military_access": [], "temp_modifiers": {},
            "pending_diplomacy": {}, "claims": []}
    data.update(extra)
    return data


class MilitaryAttacheTests(unittest.TestCase):
    def test_treaty_acceptance_deploys_an_attache(self):
        screen = StubMapScreen(["A", "B", "C"])
        screen.set_war("B", "C")

        outcome = treaty_effects.apply_treaty_effect(
            screen, military_attaches.ACTION, "A", "B")

        self.assertIsNone(outcome.blocked)
        self.assertEqual(military_attaches.hosts_for("A", screen.world.nation_data), ["B"])

    def test_ai_accepts_an_attache_without_enemy_support(self):
        data = {"A": country(), "B": country(), "C": country()}
        data["B"]["at_war_with"] = ["C"]
        data["C"]["at_war_with"] = ["B"]

        verdict = ai_evaluation.evaluate_verdict(
            data, {}, "B", "A", military_attaches.ACTION)

        self.assertTrue(verdict.accepted)

    def test_ai_rejects_attache_sender_supporting_its_enemy_with_volunteers(self):
        data = {"A": country(), "B": country(at_war_with=["C"]),
                "C": country(at_war_with=["B"])}
        data["A"]["volunteer_missions"] = {"C": {"state": volunteers.DEPLOYED}}

        verdict = ai_evaluation.evaluate_verdict(
            data, {}, "B", "A", military_attaches.ACTION)

        self.assertFalse(verdict.accepted)

    def test_ai_rejects_attache_sender_observing_its_enemy(self):
        data = {"A": country(military_attaches=["C"]), "B": country(at_war_with=["C"]),
                "C": country(at_war_with=["B"])}

        verdict = ai_evaluation.evaluate_verdict(
            data, {}, "B", "A", military_attaches.ACTION)

        self.assertFalse(verdict.accepted)

    def test_sender_can_withdraw_an_attache_unilaterally(self):
        screen = StubMapScreen(["A", "B", "C"])
        screen.set_war("B", "C")
        screen.world.nation_data["A"]["military_attaches"] = ["B"]
        diplomacy_processor.toggle_diplomacy_action(
            screen, "A", "B", military_attaches.WITHDRAW_ACTION)

        asyncio.run(diplomacy_processor.process_diplomacy_turn(screen))

        self.assertEqual(military_attaches.hosts_for("A", screen.world.nation_data), [])

    def test_ai_hosts_schedule_then_both_revoke_attachés_observing_opposite_sides(self):
        data = {"A": country(military_attaches=["B", "C"]),
                "B": country(at_war_with=["C"]), "C": country(at_war_with=["B"])}

        scheduled = military_attaches.schedule_conflict_revocations_for_ai_hosts(data)

        self.assertEqual(scheduled, [("A", "B"), ("A", "C")])
        self.assertEqual(military_attaches.hosts_for("A", data), ["B", "C"])
        self.assertEqual(military_attaches.process_scheduled_revocations(data),
                         [("A", "B"), ("A", "C")])
        self.assertEqual(military_attaches.hosts_for("A", data), [])

    def allied_conflicts(self):
        """Yield each way that A and B are on opposing sides, with the reason key for A."""
        for label, key in (("faction", "ALLIED_CONFLICT_FACTION"), ("subject", "ALLIED_CONFLICT_SUBJECT"),
                           ("overlord", "ALLIED_CONFLICT_SUBJECT"), ("host side", "ALLIED_CONFLICT_HOST_SIDE")):
            screen = StubMapScreen(["A", "B", "C", "D"])
            countries = screen.world.nation_data
            screen.set_war("B", "C")
            if label == "faction":
                screen.set_faction("Pact", "C", "A")
            elif label == "host side":
                screen.set_faction("Pact", "B", "D")
                screen.set_war("A", "D")
            else:
                master, subject = ("A", "C") if label == "subject" else ("C", "A")
                countries[master]["puppets"] = [subject]
                countries[subject]["master"] = master
            with self.subTest(label=label):
                yield screen, ai_prompts.AI_FALLBACK_RESPONSES[key]

    def test_ai_refuses_an_attache_when_the_two_sides_are_at_war(self):
        for screen, reason in self.allied_conflicts():
            verdict = ai_evaluation.evaluate_verdict(
                screen.world.nation_data, screen.world.map_data, "B", "A", military_attaches.ACTION)
            self.assertFalse(verdict.accepted)
            self.assertEqual(verdict.reason, reason)
            self.assertEqual(verdict.confidence, 1.0)

    def test_ai_revokes_an_attache_when_the_two_sides_are_at_war(self):
        for screen, reason in self.allied_conflicts():
            screen.world.nation_data["A"]["military_attaches"] = ["B"]
            for _turn in range(2):
                self.assertEqual(military_attaches.hosts_for("A", screen.world.nation_data), ["B"])
                asyncio.run(diplomacy_processor.process_diplomacy_turn(screen))
            self.assertEqual(military_attaches.hosts_for("A", screen.world.nation_data), [])
            self.assertTrue(any(reason in message for message in screen.inbound("A", "B")))

    def game(self, *countries):
        """A game with fog where each country after A is at war with the last one."""
        screen = StubMapScreen(list(countries), human_players=("A", "B"))
        screen.world.scenario_settings["fog_of_war"] = True
        for host in countries[1:-1]:
            screen.set_war(host, countries[-1])
        return screen

    def shared_views(self):
        """Yield each way that A already sees what B sees."""
        for label in ("faction", "own puppet", "own master", "fellow puppet", "puppet of own puppet"):
            screen = self.game("A", "B", "M", "X")
            countries, map_data = screen.world.nation_data, screen.world.map_data
            if label == "faction":
                screen.set_faction("Pact", "A", "B")
            else:
                links = {"own puppet": [("A", "B")], "own master": [("B", "A")], "fellow puppet": [("M", "A"), ("M", "B")],
                         "puppet of own puppet": [("A", "M"), ("M", "B")]}[label]
                for master, puppet in links:
                    puppet_actions.assign_puppet(map_data, countries, master, puppet)
            with self.subTest(label=label):
                yield screen

    def test_nobody_can_send_an_attache_that_shows_nothing_new(self):
        for screen in self.shared_views():
            countries = screen.world.nation_data
            self.assertTrue(queries.get_enemies("B", countries))
            before = queries.viewer_visible_provinces(screen.world, "A")
            self.assertLessEqual(queries.viewer_visible_provinces(screen.world, "B"), before)

            self.assertFalse(availability(screen, "A", "B", military_attaches.ACTION).allowed)
            screen.propose("A", "B", military_attaches.ACTION)
            self.assertNotIn("B", countries["A"]["pending_diplomacy"])
            self.assertFalse(military_attaches.ai_can_accept("A", "B", countries)[0])
            self.assertFalse(military_attaches.send("A", "B", countries)[0])

    def test_an_attache_ends_when_the_two_countries_start_to_share_their_view(self):
        for label in ("faction", "puppet"):
            with self.subTest(label=label):
                screen = self.game("A", "B", "X")
                countries, map_data = screen.world.nation_data, screen.world.map_data
                self.assertTrue(military_attaches.send("A", "B", countries)[0])
                if label == "faction":
                    screen.set_faction("Pact", "B")
                    self.assertTrue(faction_actions.finalize_faction_join(map_data, countries, "B", "A"))
                else:
                    self.assertTrue(puppet_actions.assign_puppet(map_data, countries, "B", "A"))
                self.assertFalse(countries["A"].get("military_attaches"))

    def test_an_accepted_request_fails_after_the_countries_join_one_faction(self):
        screen = self.game("A", "B", "X")
        screen.set_faction("Pact", "A", "B")
        outcome = treaty_effects.apply_treaty_effect(screen, military_attaches.ACTION, "A", "B")
        self.assertEqual(outcome.status, "blocked")
        self.assertEqual(military_attaches.hosts_for("A", screen.world.nation_data), [])

    def test_one_attache_covers_the_whole_side_of_its_host(self):
        screen = self.game("A", "B", "D", "E", "X")
        countries = screen.world.nation_data
        screen.set_faction("Pact", "B", "D")
        self.assertTrue(military_attaches.send("A", "B", countries)[0])
        for host, allowed in (("B", False), ("D", False), ("E", True)):
            with self.subTest(host=host):
                self.assertEqual(availability(screen, "A", host, military_attaches.ACTION).allowed, allowed)

    def test_two_attaches_stay_when_their_hosts_join_one_faction(self):
        screen = self.game("A", "B", "D", "X")
        countries = screen.world.nation_data
        for host in ("B", "D"):
            self.assertTrue(military_attaches.send("A", host, countries)[0])
        screen.set_faction("Pact", "B", "D")
        self.assertEqual(military_attaches.reconcile(countries), [])
        self.assertEqual(military_attaches.hosts_for("A", countries), ["B", "D"])

    def test_no_attache_without_fog_of_war(self):
        screen = self.game("A", "B", "X")
        for fog in (True, False):
            with self.subTest(fog=fog):
                screen.world.scenario_settings["fog_of_war"] = fog
                self.assertEqual(availability(screen, "A", "B", military_attaches.ACTION).allowed, fog)

    def test_simultaneous_opposite_side_requests_are_accepted_then_both_revoked(self):
        data = {"A": country(), "B": country(at_war_with=["C"]),
                "C": country(at_war_with=["B"])}

        self.assertTrue(military_attaches.ai_can_accept("A", "B", data)[0])
        self.assertTrue(military_attaches.ai_can_accept("A", "C", data)[0])
        self.assertTrue(military_attaches.send("A", "B", data)[0])
        self.assertTrue(military_attaches.send("A", "C", data)[0])

        self.assertEqual(
            military_attaches.schedule_conflict_revocations_for_ai_hosts(data),
            [("A", "B"), ("A", "C")])
        self.assertEqual(military_attaches.hosts_for("A", data), ["B", "C"])
        self.assertEqual(military_attaches.process_scheduled_revocations(data),
                         [("A", "B"), ("A", "C")])

    def test_simultaneous_requests_revoke_on_the_following_diplomacy_turn(self):
        screen = StubMapScreen(["A", "B", "C"])
        screen.set_war("B", "C")
        diplomacy_processor.toggle_diplomacy_action(
            screen, "A", "B", military_attaches.ACTION)
        diplomacy_processor.toggle_diplomacy_action(
            screen, "A", "C", military_attaches.ACTION)

        asyncio.run(diplomacy_processor.process_diplomacy_turn(screen))  # Requests travel.
        asyncio.run(diplomacy_processor.process_diplomacy_turn(screen))  # Both AI hosts accept.

        self.assertEqual(military_attaches.hosts_for("A", screen.world.nation_data), ["B", "C"])
        self.assertEqual(screen.world.nation_data["B"].get(military_attaches.PENDING_REVOKE_KEY), ["A"])
        self.assertEqual(screen.world.nation_data["C"].get(military_attaches.PENDING_REVOKE_KEY), ["A"])

        asyncio.run(diplomacy_processor.process_diplomacy_turn(screen))  # Scheduled revocations resolve.

        self.assertEqual(military_attaches.hosts_for("A", screen.world.nation_data), [])

    def test_ai_host_revokes_existing_attache_during_turn_resolution(self):
        screen = StubMapScreen(["A", "B", "C"])
        screen.set_war("B", "C")
        screen.world.nation_data["A"]["military_attaches"] = ["B"]
        screen.world.nation_data["A"]["volunteer_missions"] = {
            "C": {"state": volunteers.OUTBOUND, "travel_turns": 2, "turns_left": 2,
                  "held_units": []}}

        asyncio.run(diplomacy_processor.process_diplomacy_turn(screen))

        self.assertEqual(military_attaches.hosts_for("A", screen.world.nation_data), ["B"])
        asyncio.run(diplomacy_processor.process_diplomacy_turn(screen))

        self.assertEqual(military_attaches.hosts_for("A", screen.world.nation_data), [])

    def test_player_host_can_revoke_a_foreign_attache(self):
        screen = StubMapScreen(["A", "B", "C"], human_players=("B",))
        screen.set_war("B", "C")
        screen.world.nation_data["A"]["military_attaches"] = ["B"]
        diplomacy_processor.toggle_diplomacy_action(
            screen, "B", "A", military_attaches.REVOKE_ACTION)

        asyncio.run(diplomacy_processor.process_diplomacy_turn(screen))

        self.assertEqual(military_attaches.hosts_for("A", screen.world.nation_data), [])

    def test_attache_adds_the_host_s_unit_vision(self):
        class VisionMap(MapDouble):
            player_country = "A"
            tactical_mode = False
            player_unit = None

        screen = VisionMap()
        screen.world.nation_data = {"A": country(), "B": country(at_war_with=["C"]),
                              "C": country(at_war_with=["B"])}
        screen.world.map_data = {
            "one": {"id": 1, "owner": "A", "neighbors": [], "units": []},
            "two": {"id": 2, "owner": "C", "neighbors": [], "units": []},
            "three": {"id": 3, "owner": "C", "neighbors": [],
                      "units": [{"owner": "B"}]},
        }
        screen.world.id_to_province = {p["id"]: p for p in screen.world.map_data.values()}

        before, _partial = queries.get_visible_provinces(screen)
        screen.world.nation_data["A"]["military_attaches"] = ["B"]
        after, _partial = queries.get_visible_provinces(screen)

        self.assertNotIn(3, before)
        self.assertIn(3, after)

    def test_attache_is_withdrawn_when_the_host_leaves_its_last_war(self):
        data = {"A": country(military_attaches=["B"]), "B": country(at_war_with=["C"]),
                "C": country(at_war_with=["B"])}

        war_actions.finalize_neutral(data, "B", "C")

        self.assertEqual(military_attaches.hosts_for("A", data), [])

    def test_attache_is_withdrawn_when_sender_and_host_go_to_war(self):
        data = {"A": country(military_attaches=["B"]), "B": country(at_war_with=["C"]),
                "C": country(at_war_with=["B"])}

        war_actions.finalize_war({}, data, "A", "B")

        self.assertEqual(military_attaches.hosts_for("A", data), [])


if __name__ == "__main__":
    unittest.main()
