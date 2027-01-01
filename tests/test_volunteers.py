"""Volunteer offers, travel, returns, and host-side military behaviour."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch


from tests.stub_map_screen import StubMapScreen
from data import queries
import data.constants as c
from map_logic.actions import unit_actions
from map_logic.ai import ai_evaluation, ai_movement, ai_order_workers, ai_prompts
from map_logic.diplomacy import diplomacy_messages, diplomacy_processor, volunteers
from map_logic.system32 import combat_forecast, combat_processor, combat_rules
from screens.game.battle_view import BattleView
from ui.information import ui_info_popup
from tests.test_ai_orders import GridScreen, fixture_unit


def division(owner):
    return {"owner": owner, "type": "Infantry Type 1910", "health": 100,
            "max_health": 100, "attack": 10, "defense": 10, "speed": 1,
            "order": {"type": "MOVE", "path": []}}


class VolunteerTests(unittest.TestCase):
    def game(self, human_players=("A",)):
        game = StubMapScreen(["A", "B", "C"], human_players=human_players)
        game.set_war("B", "C")
        game.border(game.home_of("A")["id"], game.home_of("B")["id"])
        return game

    def offer(self, game, count=1):
        home = game.home_of("A")
        home["units"] = [division("A") for _ in range(count)]
        details, error = volunteers.create_offer(game, "A", "B", [(home, home["units"][0])])
        self.assertFalse(error)
        diplomacy_processor.toggle_diplomacy_action(
            game, "A", "B", volunteers.ACTION,
            f"We offer {details['count']} volunteer divisions. They arrive in {details['travel_turns']} turns.",
            parameters=details)
        return details

    def test_cap_rounds_up_and_is_shared(self):
        game = self.game()
        home = game.home_of("A")
        home["units"] = [division("A") for _ in range(11)]
        self.assertEqual(volunteers.cap(game, "A"), 2)
        details, error = volunteers.create_offer(game, "A", "B", [(home, home["units"][0])])
        self.assertFalse(error)
        self.assertEqual(volunteers.remaining_capacity(game, "A"), 1)
        self.assertEqual(details["count"], 1)

    def test_ai_accepts_and_bordering_volunteers_deploy_immediately(self):
        game = self.game()
        self.offer(game)
        game.run_turn()  # offer arrives
        game.run_turn()  # AI accepts

        host_home = game.home_of("B")
        volunteer_units = [u for u in host_home["units"] if u.get("owner") == "A"]
        self.assertEqual(len(volunteer_units), 1)
        self.assertEqual(volunteer_units[0].get("volunteer_host"), "B")
        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "B"), volunteers.DEPLOYED)

    def test_ai_rejects_volunteers_from_a_country_aiding_its_enemy(self):
        game = self.game()
        game.world.nation_data["A"]["volunteer_missions"] = {
            "C": {"state": volunteers.DEPLOYED}}

        verdict = ai_evaluation.evaluate_verdict(
            game.world.nation_data, game.world.map_data, "B", "A", volunteers.ACTION)

        self.assertFalse(verdict.accepted)

    def test_ai_rejects_volunteers_from_a_country_observing_its_enemy(self):
        game = self.game()
        game.world.nation_data["A"]["military_attaches"] = ["C"]

        verdict = ai_evaluation.evaluate_verdict(
            game.world.nation_data, game.world.map_data, "B", "A", volunteers.ACTION)

        self.assertFalse(verdict.accepted)

    def test_ai_rejects_volunteers_from_a_country_in_its_enemy_s_faction(self):
        game = self.game()
        game.set_faction("Pact", "C", "A")

        verdict = ai_evaluation.evaluate_verdict(
            game.world.nation_data, game.world.map_data, "B", "A", volunteers.ACTION)

        self.assertFalse(verdict.accepted)
        self.assertEqual(verdict.reason, ai_prompts.AI_FALLBACK_RESPONSES["ALLIED_CONFLICT_FACTION"])
        self.assertEqual(verdict.confidence, 1.0)

    def test_ai_sends_volunteers_home_when_the_donor_joins_its_enemy_s_faction(self):
        game = self.game()
        self.offer(game)
        game.run_turn()  # Offer arrives.
        game.run_turn()  # AI accepts.
        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "B"), volunteers.DEPLOYED)

        game.set_faction("Pact", "C", "A")
        game.run_turn()  # AI schedules the send-home.
        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "B"), volunteers.DEPLOYED)
        game.run_turn()  # The scheduled send-home starts.

        self.assertNotEqual(volunteers.mission_state(game.world.nation_data, "A", "B"), volunteers.DEPLOYED)
        reason = ai_prompts.AI_FALLBACK_RESPONSES["ALLIED_CONFLICT_FACTION"]
        self.assertTrue(any(reason in message for message in game.inbound("A", "B")))

    def test_ai_schedules_conflicting_volunteers_for_next_turn_send_home(self):
        game = self.game()
        game.world.nation_data["A"]["volunteer_missions"] = {
            "B": {"state": volunteers.DEPLOYED, "travel_turns": 1, "held_units": []},
            "C": {"state": volunteers.DEPLOYED, "travel_turns": 1, "held_units": []},
        }

        scheduled = volunteers.schedule_conflict_send_homes_for_ai_hosts(game.world.nation_data)

        self.assertEqual(scheduled, [("A", "B"), ("A", "C")])
        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "B"), volunteers.DEPLOYED)
        self.assertEqual(volunteers.process_scheduled_send_homes(game), [("A", "B"), ("A", "C")])
        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "B"), volunteers.RETURNING)
        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "C"), volunteers.RETURNING)

    def test_simultaneous_opposite_side_offers_accept_before_next_turn_send_home(self):
        game = self.game()
        home = game.home_of("A")
        home["units"] = [division("A") for _ in range(11)]
        for host in ("B", "C"):
            details, error = volunteers.create_offer(
                game, "A", host, [(home, home["units"][0])])
            self.assertFalse(error)
            diplomacy_processor.toggle_diplomacy_action(
                game, "A", host, volunteers.ACTION,
                "We offer volunteer divisions.", parameters=details)

        game.run_turn()  # Both offers travel.
        game.run_turn()  # Both AI hosts accept and schedule a send-home.

        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "B"), volunteers.DEPLOYED)
        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "C"), volunteers.OUTBOUND)
        self.assertEqual(game.world.nation_data["B"].get(volunteers.PENDING_SEND_HOME_KEY), ["A"])
        self.assertEqual(game.world.nation_data["C"].get(volunteers.PENDING_SEND_HOME_KEY), ["A"])

        game.run_turn()  # Both scheduled send-homes start now.

        self.assertFalse(volunteers.mission_state(game.world.nation_data, "A", "B"))
        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "C"), volunteers.RETURNING)

    def test_player_host_can_send_foreign_volunteers_home(self):
        game = self.game(human_players=("B",))
        unit = division("A")
        unit["volunteer_host"] = "B"
        unit["volunteer_origin_id"] = game.home_of("A")["id"]
        game.home_of("B")["units"] = [unit]
        game.world.nation_data["A"]["volunteer_missions"] = {
            "B": {"state": volunteers.DEPLOYED, "travel_turns": 1, "held_units": []}}
        diplomacy_processor.toggle_diplomacy_action(
            game, "B", "A", volunteers.SEND_HOME_ACTION)

        asyncio.run(diplomacy_processor.process_diplomacy_turn(game))

        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "B"), volunteers.RETURNING)

    def test_rejection_restores_the_selected_origin(self):
        game = self.game(human_players=("A", "B"))
        self.offer(game)
        origin = game.home_of("A")
        game.run_turn()
        diplomacy_processor.toggle_diplomatic_response(
            game.world.nation_data, "B", "A", diplomacy_messages.RESPONSE_REJECT, volunteers.ACTION)
        game.run_turn()
        self.assertEqual(len(origin["units"]), 1)
        self.assertFalse(volunteers.mission_state(game.world.nation_data, "A", "B"))

    def test_same_turn_offer_withdrawal_restores_divisions(self):
        game = self.game()
        self.offer(game)
        self.assertFalse(game.home_of("A")["units"])
        volunteers.cancel_offer(game, "A", "B")
        self.assertEqual(len(game.home_of("A")["units"]), 1)
        self.assertFalse(game.pending_action("A", "B"))

    def test_recall_is_a_reversible_unilateral_turn_action(self):
        game = self.game()
        self.offer(game)
        game.run_turn()
        game.run_turn()
        diplomacy_processor.toggle_diplomacy_action(
            game, "A", "B", volunteers.RECALL_ACTION,
            "We are recalling our volunteer divisions.")
        self.assertEqual(game.pending_action("A", "B"), volunteers.RECALL_ACTION)
        diplomacy_processor.toggle_diplomacy_action(
            game, "A", "B", volunteers.RECALL_ACTION)
        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "B"), volunteers.DEPLOYED)
        self.assertFalse(game.pending_action("A", "B"))

    def test_orders_uses_volunteer_host_for_neutral_territory_entry(self):
        game = self.game()
        host_home = game.home_of("B")
        host_extension = game.add_province("B", cores=["B"])
        game.border(host_home["id"], host_extension["id"])
        unit = division("A")
        unit["volunteer_host"] = "B"
        host_home["units"] = [unit]
        self.assertTrue(queries.can_unit_move_step(unit, host_home, host_extension,
                                                   game.world.nation_data, context=game))

    def test_recall_uses_return_travel_then_send_unit_home(self):
        game = self.game()
        self.offer(game)
        game.run_turn()
        game.run_turn()
        mission = game.world.nation_data["A"]["volunteer_missions"]["B"]
        mission["travel_turns"] = 1
        self.assertTrue(volunteers.recall(game, "A", "B"))
        self.assertFalse(game.home_of("A")["units"])
        game.run_turn()
        self.assertEqual(len(game.home_of("A")["units"]), 1)
        self.assertFalse(volunteers.mission_state(game.world.nation_data, "A", "B"))

    def test_one_turn_arrival_and_automatic_recall(self):
        game = StubMapScreen(["A", "B", "C"], human_players=("A",))
        game.set_war("B", "C")
        middle = game.add_province("Unclaimed")
        game.border(game.home_of("A")["id"], middle["id"])
        game.border(middle["id"], game.home_of("B")["id"])
        details = self.offer(game)
        self.assertEqual(details["travel_turns"], 1)
        game.run_turn()
        game.run_turn()  # accepted; one travel turn remains
        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "B"), volunteers.OUTBOUND)
        game.run_turn()
        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "B"), volunteers.DEPLOYED)

        game.world.nation_data["B"]["at_war_with"] = []
        game.world.nation_data["C"]["at_war_with"] = []
        game.run_turn()
        self.assertEqual(volunteers.mission_state(game.world.nation_data, "A", "B"), volunteers.RETURNING)
        game.run_turn()
        self.assertEqual(len(game.home_of("A")["units"]), 1)

    def test_volunteers_capture_factory_for_the_host_not_the_donor(self):
        game = self.game()
        enemy_home = game.home_of("C")
        enemy_home["buildings"] = ["Basic Factory"]
        host_home = game.home_of("B")
        host_home["buildings"] = ["Basic Factory"]
        host_home["building_queue"] = [{"item_name": "Factory Lvl 1"}]
        new_host_factory = game.add_province("B")
        new_host_factory["building_queue"] = [{"item_name": "Basic Factory"}]
        unit = division("A")
        unit["volunteer_host"] = "B"
        enemy_home["units"] = [unit]
        combat_processor.check_for_post_combat_captures(game)

        self.assertEqual(enemy_home["owner"], "B")
        self.assertEqual(queries.get_factory_count("A", game.world.map_data), 0)
        self.assertEqual(queries.get_factory_count("B", game.world.map_data), 3)
        self.assertEqual(
            queries.get_building_cost("Basic Factory", "A", game.world.map_data, {}, game.world.nation_data)["cost_manpower"],
            c.BASIC_FACTORY_BASE_COST_X,
        )
        self.assertEqual(
            queries.get_building_cost("Basic Factory", "B", game.world.map_data, {}, game.world.nation_data)["cost_manpower"],
            c.BASIC_FACTORY_BASE_COST_X + (3 * c.BASIC_FACTORY_COST_MULTIPLIER),
        )

    def test_destroyed_volunteers_free_capacity_and_clear_the_mission(self):
        game = self.game()
        home = game.home_of("A")
        home["units"] = [division("A") for _ in range(10)]
        details, error = volunteers.create_offer(
            game, "A", "B", [(home, home["units"][0])])
        self.assertFalse(error)
        diplomacy_processor.toggle_diplomacy_action(
            game, "A", "B", volunteers.ACTION,
            "We offer a volunteer division.", parameters=details)
        game.run_turn()
        game.run_turn()
        host_home = game.home_of("B")
        host_home["units"] = [unit for unit in host_home["units"]
                              if unit.get("owner") != "A"]

        self.assertEqual(volunteers.remaining_capacity(game, "A"), 1)
        self.assertFalse(volunteers.mission_state(game.world.nation_data, "A", "B"))
        self.assertTrue(volunteers.available_units(game, "A"))

    def volunteer_lists(self, game, country, viewer, visible):
        game.session.player_country = viewer
        game.visible_provinces = visible
        return ui_info_popup._volunteer_lists(game, country)

    def test_diplomatic_info_lists_volunteers_without_hidden_information(self):
        game = self.game()
        game._presentation_cache_revision = 0
        host_home = game.home_of("B")
        mission = {"state": volunteers.AWAITING, "held_units": [{"unit": division("A")}, {"unit": division("A")}]}
        game.world.nation_data["A"]["volunteer_missions"] = {"B": mission}
        self.assertEqual(self.volunteer_lists(game, "A", "C", None), ([], [], {}))

        mission["state"] = volunteers.OUTBOUND
        game._presentation_cache_revision += 1
        self.assertEqual(self.volunteer_lists(game, "A", "C", set()), (["B"], [], {}))
        self.assertEqual(self.volunteer_lists(game, "B", "C", set()), ([], ["A"], {}))
        self.assertEqual(self.volunteer_lists(game, "B", "B", set()), ([], ["A"], {"A": "2 units"}))

        mission.update(state=volunteers.DEPLOYED, held_units=[])
        host_home["units"] = [dict(division("A"), volunteer_host="B"), division("B")]
        game._presentation_cache_revision += 1
        self.assertEqual(self.volunteer_lists(game, "B", "C", set()), ([], ["A"], {}))
        self.assertEqual(self.volunteer_lists(game, "B", "C", {host_home["id"]}), ([], ["A"], {"A": "1 visible unit"}))
        self.assertEqual(self.volunteer_lists(game, "B", "A", set()), ([], ["A"], {"A": "1 unit"}))

        host_home["units"] = []
        game._presentation_cache_revision += 1
        self.assertEqual(self.volunteer_lists(game, "A", "A", set()), ([], [], {}))
        self.assertEqual(self.volunteer_lists(game, "A", "C", set()), (["B"], [], {}))

    def test_multiplayer_views_hide_private_volunteer_records(self):
        game = self.game()
        for province in game.world.map_data.values():
            province["json_key"] = str(province["id"])
        held = [{"unit": division("A"), "origin_id": game.home_of("A")["id"]} for _ in range(2)]
        records = {state: {"state": state, "travel_turns": 2, "turns_left": 1, "held_units": held}
                   for state in (volunteers.AWAITING, volunteers.OUTBOUND, volunteers.RETURNING)}
        records[volunteers.DEPLOYED] = {"state": volunteers.DEPLOYED, "travel_turns": 2, "held_units": []}
        public = {volunteers.OUTBOUND: {"state": volunteers.OUTBOUND}, volunteers.DEPLOYED: {"state": volunteers.DEPLOYED}}
        counted = {"state": volunteers.OUTBOUND, "unit_count": len(held)}
        for state, record in records.items():
            game.world.nation_data["A"]["volunteer_missions"] = {"B": record}
            for fog in (True, False):
                game.world.scenario_settings["fog_of_war"] = fog
                for viewer in ("A", "B", "C", c.TOURNAMENT_SPECTATOR):
                    with self.subTest(state=state, fog=fog, viewer=viewer):
                        expected = public.get(state)
                        if viewer == "A":
                            expected = record
                        elif state == volunteers.OUTBOUND and (viewer == "B" or not fog):
                            expected = counted
                        view = queries.player_snapshot_projection(game, {"nation_data": game.world.nation_data}, viewer)
                        self.assertEqual(view["nation_data"]["A"]["volunteer_missions"], {"B": expected} if expected else {})
            self.assertEqual(len(record["held_units"]), 0 if state == volunteers.DEPLOYED else len(held))

    def test_diplomatic_info_reads_the_count_of_a_multiplayer_view(self):
        game = self.game()
        game._presentation_cache_revision = 0
        game.world.nation_data["A"]["volunteer_missions"] = {"B": {
            "state": volunteers.OUTBOUND, "held_units": [{"unit": division("A")}, {"unit": division("A")}]}}
        game.world.nation_data["A"]["volunteer_missions"] = volunteers.public_missions(game.world.nation_data, "A", "B", set())
        self.assertEqual(self.volunteer_lists(game, "B", "B", set()), ([], ["A"], {"A": "2 units"}))

    def test_volunteer_battle_is_donor_controlled_and_gets_an_outlook(self):
        game = self.game()
        game.world.nation_data["B"]["color"] = (30, 120, 220)
        game.world.nation_data["C"]["color"] = (220, 50, 50)
        volunteer = division("A")
        volunteer["volunteer_host"] = "B"
        enemy = division("C")
        # Make this an explicit victory instead of an equal-defense stalemate.
        volunteer.update(type="Volunteer forecast fixture", attack=1000, defense=0)
        enemy.update(type="Volunteer forecast fixture", attack=0, defense=0)
        province = game.home_of("B")
        province["units"] = [volunteer, enemy]

        battle = combat_rules.build_battle([province["units"]], game.world.nation_data)
        screen = object.__new__(BattleView)
        screen.player = "A"
        screen.battle = battle
        screen.province = province
        screen.map_screen = SimpleNamespace(tactical_mode=False, player_unit=None)

        lane = battle.lanes[0]
        self.assertTrue(screen.is_mine(lane.a) or screen.is_mine(lane.b))
        near, far = screen.near_far(lane)
        self.assertTrue(screen.is_mine(near))
        self.assertFalse(screen.is_mine(far))
        outcome = combat_forecast.estimated_combat_outcome(
            [province["units"]], game.world.nation_data, province=province)
        self.assertEqual(outcome["winner_nation"], "B")


class VolunteerOrderTests(unittest.TestCase):
    """Cirenia is at peace and sends one division to Avaria, which fights Bruland for an empty tile."""

    def setUp(self):
        self.enterContext(patch.object(queries, "get_unit_library", return_value={"Fixture Rifles": {"naval_unit": False, "cost_materials": 10}}))
        self.screen = GridScreen({1: ("Dorvik", [2]), 2: ("Avaria", [1, 3]), 3: ("Avaria", [2, 4]), 4: ("Bruland", [3]), 5: ("Cirenia", [])},
                                 scenario_settings={"fog_of_war": False})
        self.nations = self.screen.world.nation_data
        self.nations["Dorvik"] = {"at_war_with": []}
        self.volunteer = dict(fixture_unit("Cirenia"), volunteer_host="Avaria", volunteer_origin_id=5)

    def plan(self, *countries, humans=("Player",)):
        self.screen.session.active_players = list(humans)
        ai_movement.process_ai_unit_orders(self.screen, countries=list(countries))

    def test_a_lone_volunteer_leaves_a_quiet_border_for_the_front(self):
        self.screen.place(2, self.volunteer)
        self.plan("Cirenia", "Avaria")
        self.assertEqual(self.volunteer["order"]["path"][:1], [3])

    def test_volunteers_attack_for_a_human_host_without_touching_its_army(self):
        order = {"type": "MOVE", "path": [2]}
        own = dict(fixture_unit("Avaria"), order=order, combat_stance="RESERVE")
        self.screen.place(3, own, self.volunteer, fixture_unit("Bruland"))
        self.plan("Cirenia", humans=("Avaria",))
        self.assertEqual((own["order"], own["combat_stance"]), ({"type": "MOVE", "path": [2]}, "RESERVE"))
        self.screen.world.id_to_province[3]["units"].pop()
        self.plan("Cirenia", humans=("Avaria",))
        self.assertEqual(self.volunteer["order"]["path"], [4])
        self.assertIs(own["order"], order)

    def test_a_human_keeps_command_of_the_volunteers_it_sent(self):
        self.volunteer["order"] = {"type": "MOVE", "path": [2]}
        self.screen.place(3, self.volunteer)
        self.plan("Avaria", humans=("Cirenia",))
        self.assertEqual(self.volunteer["order"]["path"], [2])

    def test_the_donor_pays_for_repairs_at_the_hosts_factory(self):
        self.volunteer.update(health=1, max_health=100)
        self.nations["Cirenia"]["materials"] = self.nations["Avaria"]["materials"] = 100
        self.screen.place(3, self.volunteer)
        with patch.object(queries, "has_industry", return_value=True):
            self.plan("Cirenia", "Avaria")
        self.assertEqual(self.volunteer["order"]["type"], "REPAIR")
        self.assertLess(self.nations["Cirenia"]["materials"], 100)
        self.assertEqual(self.nations["Avaria"]["materials"], 100)

    def test_a_volunteer_boards_by_its_hosts_battles_even_while_its_donor_fights_the_host(self):
        port = self.screen.world.id_to_province[3]
        port["is_coastal"] = True
        self.nations["Cirenia"]["at_war_with"] = ["Avaria"]
        self.screen.place(3, self.volunteer, fixture_unit("Avaria"))
        order = {"type": "CONVERT", "turns_left": 1, "to": "Convoy"}
        self.assertEqual(unit_actions.canonical_order(self.screen, "Cirenia", port, self.volunteer, order)["to"], "Convoy")
        self.nations["Cirenia"]["at_war_with"] = []
        self.screen.place(3, fixture_unit("Bruland"))
        with self.assertRaisesRegex(ValueError, "combat"):
            unit_actions.canonical_order(self.screen, "Cirenia", port, self.volunteer, order)

    def test_a_worker_returns_a_volunteers_order_in_the_hosts_plan(self):
        self.screen.place(3, self.volunteer)
        self.screen.session.active_players = ["Player"]
        index = ai_order_workers._UnitIndex(self.screen)
        self.assertEqual((index.commanded.get("Avaria"), index.commanded.get("Cirenia")), ([0], None))


if __name__ == "__main__":
    unittest.main()
