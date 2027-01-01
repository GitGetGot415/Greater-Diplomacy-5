"""Aircraft destination rules, random defense, and evacuation before ground attacks."""
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

from data import queries
import data.constants as c
from map_logic.ai import ai_tuning
from data.multiplayer.realtime.session import MapRealtimeDriver, RealtimeError
from map_logic.ai import ai_air_orders, ai_retreat, ai_strike_orders, ai_unit_eval, ai_world
from map_logic.system32 import air_processor, combat_rules, movement_processor, unit_events
from screens.game.map import Map
from tests.air_fixtures import controlled_air_library, tile, wing, world

from tests.combat_fixtures import install_neutral_territory

# Territory damage is a politics rule; these tests measure combat mechanics.
install_neutral_territory(globals())


class AirMissionPlanningTests(unittest.TestCase):
    def setUp(self):
        stats = {"attack": 800, "defense": 0, "health": 1000, "speed": 0,
                 "cost_materials": 1000, "cost_manpower": 100, "cost_fuel": 0,
                 "production_time": 2, "air_role": "aircraft", "air_range_px": 80}
        self.library = controlled_air_library()
        self.library.update({
            "Support Wing": stats,
            "Screen Wing": dict(stats, attack=100, health=2000, air_attack_multiplier=20),
            "Incoming Wing": dict(stats, attack=600),
            # Worth more than the wings that strike it, so a strike on its tile
            # has a positive projected exchange for the AI to weigh.
            "Ground Target": {key: value for key, value in dict(
                stats, attack=0, health=2000, cost_materials=5000).items()
                              if not key.startswith("air_")},
        })
        library_patch = patch.object(queries, "get_unit_library", return_value=self.library)
        library_patch.start()
        self.addCleanup(library_patch.stop)
        self.game = world()
        self.base = tile(self.game, 1, 8)
        self.enemy = tile(self.game, 2, 30, owner="B")
        self.screen = wing(self.base, "Screen Wing")
        self.support = wing(self.base, "Support Wing")
        self.incoming = wing(self.enemy, "Incoming Wing", "B")
        self.ground = wing(self.enemy, "Ground Target", "B")

    def plan(self):
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
            ai_air_orders.assign_air_orders(self.game, "A",
                [(self.support, self.base), (self.screen, self.base)])

    def test_capable_interceptor_defends_while_other_wing_strikes(self):
        self.plan()
        self.assertEqual(self.screen["order"]["type"], "AIR_PATROL")
        self.assertEqual(self.support["order"]["type"], "AIR_ATTACK")
        self.assertEqual(self.screen["order"], queries.canonical_air_order(
            self.game, self.screen, self.base, self.screen["order"]))

    def test_a_weak_air_multiplier_does_not_plan_the_strongest_wing_last(self):
        self.library["Support Wing"]["air_attack_multiplier"] = 0.5
        self.library["Heavy Wing"] = dict(self.library["Support Wing"], attack=900)
        wings = [(wing(self.base, "Heavy Wing"), self.base), (self.support, self.base), (self.screen, self.base)]
        # Every aircraft is checked for repair in the order the AI plans them.
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}), \
                patch.object(ai_air_orders, "_aircraft_repair_order", return_value=None) as planned:
            ai_air_orders.assign_air_orders(self.game, "A", wings)
        self.assertEqual([call.args[2]["type"] for call in planned.call_args_list], ["Screen Wing", "Heavy Wing", "Support Wing"])

    def test_another_interceptor_strikes_after_cover_saturates(self):
        # A target valuable enough that even an interceptor's light strike
        # pays; the AI never flies a strike it projects to lose.
        self.library["Ground Target"]["cost_materials"] = 20000
        another = wing(self.base, "Screen Wing")
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
            ai_air_orders.assign_air_orders(self.game, "A",
                [(self.screen, self.base), (another, self.base)])
        self.assertEqual(self.screen["order"]["type"], "AIR_PATROL")
        self.assertEqual(another["order"]["type"], "AIR_ATTACK")

    def test_planned_defense_intercepts_and_support_strike_resolves(self):
        self.incoming["order"] = queries.canonical_air_order(self.game, self.incoming, self.enemy,
            {"type": "AIR_ATTACK", "target_id": self.base["id"]})
        self.plan()
        ground_health = self.ground["health"]
        air_processor.process_air_orders(self.game)
        self.assertLessEqual(self.incoming["health"], 0)
        self.assertGreater(self.screen["health"], 0)
        self.assertLess(self.ground["health"], ground_health)
        self.assertIn(self.support, self.base["units"])

    def test_fort_damage_is_valued_only_for_capable_aircraft(self):
        self.enemy["units"].clear()
        self.enemy["buildings"] = ["Fort Lvl 1"]
        before = deepcopy(self.enemy)
        self.assertEqual(ai_air_orders._air_exchange_value(
            self.game, [self.support], [], target=self.enemy), 0)
        self.library["Support Wing"]["air_damages_forts"] = True
        self.assertGreater(ai_air_orders._air_exchange_value(
            self.game, [self.support], [], target=self.enemy), 0)
        self.assertEqual(self.enemy, before)

    def test_hidden_aircraft_do_not_trigger_defense_or_change_the_forecast(self):
        hidden = tile(self.game, 3, 50, owner="B")
        self.enemy["units"].remove(self.incoming)
        hidden["units"].append(self.incoming)
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": True}), patch.object(
                queries, "get_visible_provinces", return_value=({1, 2}, set())):
            ai_air_orders.assign_air_orders(self.game, "A", [(self.screen, self.base)])
        self.assertEqual(self.screen["order"]["type"], "AIR_ATTACK")

    def test_enemy_orders_do_not_change_mission_choice_and_forecasts_do_not_mutate_units(self):
        before = deepcopy(self.game.world.map_data)
        ai_air_orders._air_exchange_value(self.game, [self.screen], [self.incoming], air_combat=True)
        self.assertEqual(self.game.world.map_data, before)
        for order in ({"type": "AIR_ATTACK", "target_id": 1}, {"type": "AIR_PATROL"}, None):
            with self.subTest(order=order):
                self.incoming["order"] = order
                self.plan()
                self.assertEqual(self.screen["order"]["type"], "AIR_PATROL")

    def test_out_of_range_or_immune_threat_does_not_trigger_defense(self):
        """Only a visible, interceptable enemy that can reach us is a threat.

        Checked at the threat list rather than at the final order: an aircraft
        with no defensive job can still end up patrolling, when no strike it
        could join is worth flying.
        """
        remote = tile(self.game, 3, 800, owner="B")
        self.enemy["units"].remove(self.incoming)
        remote["units"].append(self.incoming)
        self.assertEqual(self.threats(), {})
        remote["units"].remove(self.incoming)
        self.enemy["units"].append(self.incoming)
        self.assertTrue(self.threats())
        self.library["Incoming Wing"]["air_interception_immune"] = True
        # A patrol cannot touch an immune strike, so it is no threat to plan
        # cover against. (Whether the interceptor then strikes depends on what
        # it adds to the strike group, which this fixture does not pin down.)
        self.assertEqual(self.threats(), {})

    def test_an_interceptor_guards_even_when_a_strike_is_worth_more(self):
        self.library["Ground Target"]["cost_materials"] = 10 ** 9
        self.plan()
        self.assertEqual(self.screen["order"]["type"], "AIR_PATROL")
        self.assertEqual(self.support["order"]["type"], "AIR_ATTACK")

    def raid(self):
        """The enemy strikes our base from a tile we cannot see, and the turn is reported.

        Returns the threats A then expects from what it can see and read.
        """
        for unit in (self.screen, self.support, self.incoming):
            unit.update(health=10 ** 6, max_health=10 ** 6)
        self.incoming["order"] = queries.canonical_air_order(self.game, self.incoming, self.enemy,
            {"type": "AIR_ATTACK", "target_id": self.base["id"]})
        with unit_events.record_turn(self.game):
            unit_events.run_step(self.game, "Air missions", air_processor.process_air_orders)
        return ai_world.for_screen(self.game).air_threats("A")

    def fog(self):
        self.enterContext(patch.dict(self.game.world.scenario_settings, {"fog_of_war": True}))
        return self.enterContext(patch.object(queries, "get_visible_provinces", return_value=({1}, set())))

    def test_a_raid_from_a_hidden_base_is_expected_again(self):
        self.fog()
        self.assertEqual(ai_world.for_screen(self.game).air_threats("A"), {})
        threats = self.raid()
        self.assertEqual({tile: [unit["type"] for unit in units] for tile, units in threats.items()},
                         {self.base["id"]: ["Incoming Wing"]})
        self.assertIsNot(threats[self.base["id"]][0], self.incoming, "its real state stays unknown")
        ai_air_orders.assign_air_orders(self.game, "A", [(self.screen, self.base)])
        self.assertEqual(self.screen["order"]["type"], "AIR_PATROL")
        self.game.world.time_manager.total_turns += 1
        self.assertEqual(ai_world.for_screen(self.game).air_threats("A"), {}, "only last turn's raid counts")

    def test_a_renamed_raider_still_counts(self):
        self.fog()
        self.incoming["custom_name"] = "Harmless Kites"
        self.assertEqual([len(units) for units in self.raid().values()], [1])

    def test_a_raider_that_is_now_visible_is_counted_once(self):
        view = self.fog()
        self.raid()
        view.return_value = ({1, 2}, set())
        self.assertEqual(ai_world.for_screen(self.game).air_threats("A")[self.base["id"]], [self.incoming])

    def test_a_one_use_weapon_or_an_enemy_at_peace_is_not_expected_again(self):
        self.fog()
        self.raid()
        with patch.dict(self.library["Incoming Wing"], {"air_consumable": True}):
            self.assertEqual(ai_world.for_screen(self.game).air_threats("A"), {})
        self.game.world.nation_data["A"]["at_war_with"] = ["C"]
        self.game.world.nation_data["B"]["at_war_with"] = ["C"]
        self.assertEqual(ai_world.for_screen(self.game).air_threats("A"), {})

    def test_allied_land_is_guarded_against_the_enemies_we_share(self):
        ally = tile(self.game, 3, 50, owner="D")
        countries = self.game.world.nation_data
        countries["D"] = dict(countries["A"], name="D", at_war_with=["B"])
        for name in ("A", "D"):
            queries.set_country_faction(countries, name, "Pact")
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
            self.assertNotIn(ally["id"], ai_world.for_screen(self.game).air_threats("A"))
            self.assertEqual(ai_world.for_screen(self.game).air_threats("A", allies=True)[ally["id"]], [self.incoming])
            countries["D"]["at_war_with"] = []
            self.assertNotIn(ally["id"], ai_world.for_screen(self.game).air_threats("A", allies=True))

    def threats(self, **settings):
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False, **settings}):
            return ai_world.for_screen(self.game).air_threats("A")

    def need(self, visible=None):
        """The missing share of the interception that A needs, from a new turn snapshot."""
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": visible is not None}), patch.object(
                queries, "get_visible_provinces", return_value=(visible, set())):
            return ai_unit_eval.air_threat_profile(ai_world.for_screen(self.game), "A", self.library)[0]

    def test_the_need_for_interceptors_falls_with_standing_and_ordered_cover(self):
        self.base["units"].remove(self.screen)
        # Raiders strong enough that one interceptor does not end the need.
        self.incoming["attack"] = 100 * self.library["Screen Wing"]["attack"]
        bare = self.need()
        self.assertEqual(bare, 1, "a wing without an interception bonus is no cover")
        self.base["units"].append(self.screen)
        standing = self.need()
        self.base["unit_queue"] = [{"unit_type": "Screen Wing"}]
        ordered = self.need()
        self.assertGreater(bare, standing)
        self.assertGreater(standing, ordered)
        self.incoming["attack"] = 1
        self.assertEqual(self.need(), 0, "enough cover ends the need")

    def test_only_visible_hostile_aircraft_in_reach_create_a_need(self):
        self.base["units"].remove(self.screen)
        self.assertGreater(self.need({1, 2}), 0)
        self.assertEqual(self.need({1}), 0)
        self.incoming["owner"] = "D"
        self.game.world.nation_data["D"] = dict(self.game.world.nation_data["A"], at_war_with=[])
        self.assertEqual(self.need(), 0)

    def test_tactical_patrol_counts_as_cover_without_changing_its_order(self):
        self.game.session.tactical_mode = True
        self.game.session.player_unit = self.screen
        self.screen["order"] = queries.canonical_air_order(self.game, self.screen, self.base,
            {"type": "AIR_PATROL", "priority": "RANDOM"})
        before = dict(self.screen["order"])
        self.plan()
        self.assertEqual(self.screen["order"], before)
        self.assertEqual(self.support["order"]["type"], "AIR_ATTACK")

    def test_ai_large_strike_projection_uses_every_aircraft_and_shared_efficiency(self):
        self.enemy["units"] = [self.ground]
        self.ground.update(health=100000, max_health=100000, attack=0)
        wings = [wing(self.base, "Support Wing") for _ in range(c.COMBAT_WIDTH * 2)]
        expected_damage = sum(unit["attack"] for unit in wings) * queries.air_stack_attack_efficiency(len(wings))
        pain = ai_unit_eval.unit_pain(self.library[self.ground["type"]], dict.fromkeys(ai_unit_eval.RESOURCES, 1.0))
        expected = expected_damage / self.ground["max_health"] * pain
        before = deepcopy(self.game.world.map_data)
        self.assertAlmostEqual(ai_air_orders._air_exchange_value(self.game, wings, [self.ground], target=self.enemy), expected)
        self.assertEqual(self.game.world.map_data, before)

    def test_ai_strike_comparison_includes_tactical_players_committed_stack(self):
        self.game.session.tactical_mode = True
        self.game.session.player_unit = self.support
        self.support["order"] = queries.canonical_air_order(self.game, self.support, self.base,
            {"type": "AIR_ATTACK", "target_id": self.enemy["id"]})
        before = deepcopy(self.support["order"])
        another = wing(self.base, "Support Wing")
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}), patch.object(
                ai_air_orders, "_air_exchange_value", wraps=ai_air_orders._air_exchange_value) as forecasts:
            ai_air_orders.assign_air_orders(self.game, "A", [(self.support, self.base), (another, self.base)])
        strike_stacks = [call.args[1] for call in forecasts.call_args_list if call.kwargs.get("target") is self.enemy]
        self.assertTrue(any({id(unit) for unit in stack} == {id(self.support), id(another)} for stack in strike_stacks))
        self.assertTrue(any(stack == [self.support] for stack in strike_stacks))
        self.assertEqual(self.support["order"], before)

    # --- strike value, grouping, protection and repair ---------------------

    def strike_only(self, *wings):
        """Plan these aircraft with no enemy aircraft around to defend against."""
        self.enemy["units"] = [u for u in self.enemy["units"] if u is not self.incoming]
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
            ai_air_orders.assign_air_orders(self.game, "A", [(w, self.base) for w in wings])

    def test_a_strike_that_loses_more_than_it_destroys_is_not_flown(self):
        """Why the AI stopped bombing warships: a target with a lot of health
        that hits back hard out-trades its attackers. Read from the projected
        exchange, not from what the target is called."""
        self.library["Armored Target"] = dict(self.library["Ground Target"],
                                              attack=5000, health=50000, cost_materials=100)
        self.enemy["units"] = [wing(self.enemy, "Armored Target", "B")]
        self.strike_only(self.support)
        self.assertNotEqual(self.support["order"]["type"], "AIR_ATTACK")

    def test_aircraft_strike_together_when_only_a_group_gets_through(self):
        """Each wing alone does nothing against this defense; two together do."""
        attack = self.library["Support Wing"]["attack"]
        pair = 2 * attack * queries.air_stack_attack_efficiency(2)
        self.library["Hard Target"] = dict(self.library["Ground Target"],
                                           defense=(attack + pair) / 2)
        self.enemy["units"] = [wing(self.enemy, "Hard Target", "B")]
        another = wing(self.base, "Support Wing")
        self.assertLessEqual(ai_air_orders._air_exchange_value(
            self.game, [self.support], self.enemy["units"], target=self.enemy), 0)
        self.strike_only(self.support, another)
        for plane in (self.support, another):
            self.assertEqual(plane["order"]["type"], "AIR_ATTACK")
            self.assertEqual(plane["order"]["target_id"], self.enemy["id"])

    def expected_health(self, visible=None):
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": visible is not None}), patch.object(
                queries, "get_visible_provinces", return_value=(visible, set())):
            return ai_air_orders.health_after_strikes(self.game, "A", [(self.support, self.base)])

    def order_strike(self):
        self.support["order"] = queries.canonical_air_order(self.game, self.support, self.base,
            {"type": "AIR_ATTACK", "target_id": self.enemy["id"]})

    def test_the_ground_planner_expects_the_damage_of_our_strikes(self):
        self.enemy["units"] = [self.ground]
        self.assertEqual(self.expected_health(), {}, "no strike is ordered")
        self.order_strike()
        expected = self.expected_health()[id(self.ground)]
        self.assertLess(expected, self.ground["health"])
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
            fights = ai_strike_orders._new_fights(self.game, "A", {
                "target_destinations": [self.enemy["id"]], "enemy_targets": {self.enemy["id"]}, "expedition_targets": set(),
                "active_battles": set(), "lost_battles": set(), "expected_health": {id(self.ground): expected}})
        self.assertEqual([unit["health"] for unit in fights[self.enemy["id"]]], [expected])
        air_processor.process_air_orders(self.game)
        self.assertAlmostEqual(self.ground["health"], expected)

    def test_a_unit_our_strike_should_destroy_still_holds_its_tile(self):
        self.enemy["units"] = [self.ground]
        self.ground["health"] = 2
        self.order_strike()
        self.assertEqual(self.expected_health(), {id(self.ground): 1})

    def test_a_visible_interceptor_lowers_the_damage_we_expect(self):
        self.enemy["units"] = [self.ground]
        self.order_strike()
        clear = self.expected_health()[id(self.ground)]
        cover = tile(self.game, 3, 50, owner="B")
        wing(cover, "Screen Wing", "B")["attack"] = 1
        met = self.expected_health({1, 2, 3}).get(id(self.ground), self.ground["health"])
        self.assertGreater(met, clear)
        self.assertAlmostEqual(self.expected_health({1, 2})[id(self.ground)], clear, msg="a hidden one is not read")

    def test_a_battle_is_judged_by_the_health_our_strikes_leave(self):
        self.enemy["units"] = [self.ground]
        self.ground["attack"] = 5000
        ours = wing(self.enemy, "Ground Target")
        ours.update(attack=500)
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
            self.assertTrue(ai_retreat.tile_is_lost(self.game, "A", self.enemy, {"A"}))
            self.assertFalse(ai_retreat.tile_is_lost(self.game, "A", self.enemy, {"A"}, health={id(self.ground): 1}))

    def test_strikes_go_first_to_land_our_ground_units_can_attack(self):
        self.enemy["units"] = [self.ground]
        front = tile(self.game, 3, 40, owner="B")
        wing(front, "Ground Target", "B")
        camp = tile(self.game, 4, 50)
        soldier = wing(camp, "Ground Target")

        def struck():
            self.support.pop("order", None)
            with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}), patch.object(
                    ai_tuning, "AI_STRIKE_SUPPORT_WEIGHT", 2):
                ai_air_orders.assign_air_orders(self.game, "A", [(self.support, self.base), (soldier, camp)])
            return self.support["order"]["target_id"]

        # The two targets are worth the same, so only our ground unit's reach decides.
        for near in (self.enemy, front):
            camp["neighbors"] = [near["id"]]
            self.assertEqual(struck(), near["id"])

    def test_a_patrol_is_worth_the_strike_it_blunts(self):
        """Interception happens before the strike, so a patrol protects the
        garrison below as well as trading in the air."""
        self.base["units"].append(wing(self.base, "Ground Target", "A"))
        threats = [self.incoming]
        air_only = ai_air_orders._air_exchange_value(self.game, [self.screen], threats, air_combat=True)
        unopposed = {}
        alone = ai_air_orders._patrol_protection_value(self.game, "A", [self.screen], threats, self.base, unopposed)
        self.assertGreater(alone, air_only)
        # A second patrol over the same tile faces the same strike, so only its own two forecasts run.
        with patch.object(ai_air_orders, "_air_exchange_value", wraps=ai_air_orders._air_exchange_value) as forecast:
            self.assertEqual(ai_air_orders._patrol_protection_value(self.game, "A", [self.screen], threats, self.base, unopposed), alone)
        self.assertEqual(forecast.call_count, 2)

    def test_a_wounded_aircraft_on_a_safe_factory_repairs(self):
        self.base["buildings"] = ["Basic Factory"]
        self.support["health"] = self.support["max_health"] * ai_tuning.AI_REPAIR_HEALTH_FRACTION / 2
        for resource in ("materials", "manpower", "fuel"):
            self.game.world.nation_data["A"][resource] = 10 ** 6
        self.strike_only(self.support)
        self.assertEqual(self.support["order"]["type"], "REPAIR")

    def test_a_wounded_aircraft_elsewhere_flies_to_a_factory_base(self):
        factory = tile(self.game, 3, 16)
        factory["buildings"] = ["Basic Factory"]
        self.support["health"] = self.support["max_health"] * ai_tuning.AI_REPAIR_HEALTH_FRACTION / 2
        self.strike_only(self.support)
        self.assertEqual(self.support["order"]["type"], "AIR_REPOSITION")
        self.assertEqual(self.support["order"]["target_id"], factory["id"])


class AirMoveSafetyTests(unittest.TestCase):
    def setUp(self):
        library = controlled_air_library()
        library["Test Wing"] = dict(library["Monoplane Bomber I"], air_range_px=80)
        library["Test Missile"] = dict(library["V1 Flying Bomb I"], air_range_px=80)
        library_patch = patch.object(queries, "get_unit_library", return_value=library)
        library_patch.start()
        self.addCleanup(library_patch.stop)
        self.game = world()
        self.base = tile(self.game, 1, 8)
        self.enemy = tile(self.game, 2, 30, owner="B")
        self.safe = tile(self.game, 3, 70)
        self.plane = wing(self.base, "Test Wing")
        self.game.can_select_map_units = lambda: True
        self.game.selected_unit_records = lambda: [(self.plane, self.base)]
        self.game.invalidate_map_presentation_cache = Mock()
        self.game.show_feedback = Mock()

    def move(self, target):
        return Map.issue_selected_move_orders(self.game, target)

    def test_enemy_move_becomes_strike_and_survivor_stays_at_base(self):
        self.assertTrue(self.move(self.enemy))
        self.assertEqual(self.plane["order"]["type"], "AIR_ATTACK")
        air_processor.process_air_orders(self.game)
        self.assertIn(self.plane, self.base["units"])
        self.assertNotIn(self.plane, self.enemy["units"])
        self.assertEqual(self.enemy["owner"], "B")

    def test_friendly_land_with_hostile_units_is_struck_without_landing(self):
        wing(self.safe, "Infantry Type 1910", "B")
        self.assertTrue(self.move(self.safe))
        self.assertEqual(self.plane["order"], queries.canonical_air_order(
            self.game, self.plane, self.base, {"type": "AIR_ATTACK", "target_id": self.safe["id"]}))
        air_processor.process_air_orders(self.game)
        self.assertIn(self.plane, self.base["units"])
        self.assertNotIn(self.plane, self.safe["units"])

    def test_friendly_empty_land_is_repositioned(self):
        self.assertTrue(self.move(self.safe))
        self.assertEqual(self.plane["order"]["type"], "AIR_REPOSITION")
        air_processor.process_air_orders(self.game)
        self.assertIn(self.plane, self.safe["units"])

    def test_fogged_units_do_not_turn_a_click_into_a_strike(self):
        wing(self.safe, "Infantry Type 1910", "B")
        self.game.visible_provinces = {self.base["id"]}
        self.assertFalse(queries.air_move_is_strike(self.game, self.plane, self.safe))
        self.assertTrue(queries.air_move_is_strike(self.game, self.plane, self.enemy))

    def test_patrols_block_movement_atomically_until_canceled(self):
        from screens.game.orders import Orders_Screen
        other = wing(self.base, "Test Wing")
        self.game.selected_unit_records = lambda: [(other, self.base), (self.plane, self.base)]
        screen = Orders_Screen()
        screen.map_screen = self.game
        screen.refresh_ui = Mock()
        screen._mark_draft_changed = Mock()
        missions = [{"type": "AIR_PATROL", "priority": priority}
                    for priority in queries.AIR_INTERCEPTION_PRIORITIES]
        for mission in missions:
            for destination in (self.safe, self.enemy):
                for append in (False, True):
                    with self.subTest(mission=mission, destination=destination["id"], append=append):
                        other["order"] = {"type": "MOVE", "path": []}
                        self.plane["order"] = queries.canonical_air_order(
                            self.game, self.plane, self.base, mission)
                        before = deepcopy([other["order"], self.plane["order"]])
                        self.game.invalidate_map_presentation_cache.reset_mock()
                        self.assertFalse(Map.issue_selected_move_orders(self.game, destination, append))
                        self.assertEqual([other["order"], self.plane["order"]], before)
                        self.game.invalidate_map_presentation_cache.assert_not_called()
                        screen.set_air_mission(self.plane, self.base, "NONE")
                        self.assertFalse(queries.air_unit_has_mission(self.plane))
                        self.assertTrue(Map.issue_selected_move_orders(self.game, destination, append))

    def test_move_and_strike_retarget_without_cancellation_and_keep_their_kind(self):
        enemy = tile(self.game, 4, 55, owner="B")
        friendly = tile(self.game, 5, 100)
        for mission, original, destination, invalid in (
                ("STRIKE", self.enemy, enemy, self.safe),
                ("MOVE", self.safe, friendly, self.enemy)):
            with self.subTest(mission=mission):
                self.plane["order"] = queries.air_move_order(
                    self.game, self.plane, self.base, original, mission=mission)
                self.assertTrue(self.move(destination))
                self.assertEqual(self.plane["order"]["target_id"], destination["id"])
                self.assertEqual(queries.air_unit_mission(self.plane), mission)
                before = deepcopy(self.plane["order"])
                self.assertFalse(self.move(invalid))
                self.assertEqual(self.plane["order"], before)

    def test_retargeting_a_mixed_group_preserves_every_order_if_any_target_is_invalid(self):
        other = wing(self.base, "Test Wing")
        self.plane["order"] = queries.air_move_order(self.game, self.plane, self.base, self.enemy, mission="STRIKE")
        other["order"] = queries.air_move_order(self.game, other, self.base, self.safe, mission="MOVE")
        self.game.selected_unit_records = lambda: [(self.plane, self.base), (other, self.base)]
        for destination in (self.enemy, self.safe):
            with self.subTest(destination=destination["id"]):
                before = deepcopy([self.plane["order"], other["order"]])
                self.assertFalse(self.move(destination))
                self.assertEqual([self.plane["order"], other["order"]], before)

    def test_one_use_weapon_ground_route_can_be_retargeted_without_cancellation(self):
        self.plane["type"] = "Test Missile"
        self.base["neighbors"] = [self.safe["id"]]
        self.assertTrue(self.move(self.safe))
        nearer = tile(self.game, 4, 40)
        self.base["neighbors"].append(nearer["id"])
        self.assertTrue(self.move(nearer))
        self.assertEqual(self.plane["order"], {"type": "MOVE", "path": [nearer["id"]]})
        before = deepcopy(self.plane["order"])
        self.assertFalse(self.move(self.enemy))
        self.assertEqual(self.plane["order"], before)
        self.plane["order"] = {"type": "MOVE", "path": []}
        self.assertTrue(self.move(self.enemy))
        self.assertEqual(self.plane["order"]["type"], "AIR_ATTACK")

    def test_preview_uses_the_current_mission_or_the_visible_hover_target(self):
        from screens.game.orders import Orders_Screen
        screen = Orders_Screen()
        screen.map_screen = self.game
        screen._air_range_records = [(self.plane, self.base)]

        def check(destination, kind):
            screen._refresh_air_range_previews(destination)
            expected = [(self.base, queries.air_order_radius(self.plane, kind))]
            # A Move order also shows both ranges at its destination.
            moving = self.plane["order"].get("type") == "AIR_REPOSITION"
            ends = [(self.safe, queries.air_order_radius(self.plane, end_kind))
                    for end_kind in ("AIR_REPOSITION", "AIR_ATTACK") if moving]
            self.assertEqual(screen.air_range_previews, expected if kind == "AIR_REPOSITION" else [])
            self.assertEqual(screen.air_strike_range_previews, [] if kind == "AIR_REPOSITION" else expected)
            self.assertEqual([preview[:2] for preview in screen.air_flight_end_previews], ends)

        check(None, "AIR_REPOSITION")
        check(self.safe, "AIR_REPOSITION")
        check(self.enemy, "AIR_ATTACK")
        enemy = wing(self.safe, "Infantry Type 1910", "B")
        check(self.safe, "AIR_ATTACK")
        self.game.visible_provinces = {self.base["id"]}
        check(self.safe, "AIR_REPOSITION")
        check(self.enemy, "AIR_ATTACK")
        self.safe["units"].remove(enemy)
        for kind in ("AIR_ATTACK", "AIR_PATROL", "AIR_REPOSITION"):
            self.plane["order"] = queries.canonical_air_order(self.game, self.plane, self.base,
                {"type": kind, "target_id": self.safe["id"] if kind == "AIR_REPOSITION"
                 else self.enemy["id"]})
            for destination in (None, self.safe, self.enemy):
                with self.subTest(kind=kind, destination=destination):
                    check(destination, kind)
        self.plane["type"] = "Test Missile"
        self.plane["order"] = {"type": "MOVE", "path": []}
        check(self.safe, "AIR_ATTACK")

    def test_army_target_area_preserves_an_aircrafts_active_ground_route(self):
        self.plane["type"] = "Test Missile"
        self.base["neighbors"] = [self.safe["id"]]
        queries.ensure_unit_ids(self.game.world.map_data)
        army = queries.create_army("A", [self.plane["unit_id"]],
            self.game.world.nation_data, self.game.world.map_data)
        self.plane["order"] = {"type": "MOVE", "path": [self.safe["id"]]}
        before = deepcopy(self.plane["order"])
        for target in (self.base, self.safe):
            with self.subTest(target=target["id"]):
                army["defense_area"] = [target["id"]]
                self.assertEqual(queries.queue_army_defense_orders(self.game, "A", army["id"]), 0)
                self.assertEqual(self.plane["order"], before)
        self.plane["order"] = {"type": "MOVE", "path": []}
        self.assertEqual(queries.queue_army_defense_orders(self.game, "A", army["id"]), 1)

    def test_cancel_then_move_drafts_remain_valid_for_multiplayer(self):
        from screens.game.orders import Orders_Screen
        screen = Orders_Screen()
        screen.map_screen = self.game
        screen.refresh_ui = Mock()
        screen._mark_draft_changed = Mock()
        for destination in (self.safe, self.enemy):
            with self.subTest(destination=destination["id"]):
                patrol = queries.canonical_air_order(self.game, self.plane, self.base,
                    {"type": "AIR_PATROL", "priority": "RANDOM"})
                self.plane["order"] = patrol
                screen.set_air_mission(self.plane, self.base, "NONE")
                self.assertTrue(self.move(destination))
                draft = deepcopy(self.plane["order"])
                # Hosts retain their original patrol until the final draft arrives.
                self.plane["order"] = patrol
                command = {"type": "unit_order", "province_id": self.base["id"],
                    "unit_index": 0, "unit_id": self.plane["unit_id"], "order": draft}
                self.assertEqual(MapRealtimeDriver(self.game).validate_draft("A", [command])[0]["order"], draft)
                self.assertEqual(self.plane["order"], patrol)

    def test_direct_retarget_drafts_are_valid_for_multiplayer(self):
        destination = tile(self.game, 4, 50, owner="B")
        self.assertTrue(self.move(self.enemy))
        original = deepcopy(self.plane["order"])
        self.assertTrue(self.move(destination))
        draft = deepcopy(self.plane["order"])
        self.plane["order"] = original
        command = {"type": "unit_order", "province_id": self.base["id"],
            "unit_index": 0, "unit_id": self.plane["unit_id"], "order": draft}
        self.assertEqual(MapRealtimeDriver(self.game).validate_draft("A", [command])[0]["order"], draft)
        self.assertEqual(self.plane["order"], original)

    def test_unclaimed_destination_rejects_flight_and_missile_ground_movement(self):
        self.safe["owner"] = "Unclaimed"
        self.base["neighbors"] = [self.safe["id"]]
        for name in ("Test Wing", "Test Missile"):
            with self.subTest(unit=name):
                self.plane["type"] = name
                before = dict(self.plane["order"])
                self.assertFalse(self.move(self.safe))
                self.assertEqual(self.plane["order"], before)
                self.assertIsNone(queries.find_unit_move_path(self.plane, self.base,
                    self.safe["id"], self.game.world.id_to_province, self.game.world.nation_data))

    def test_missile_click_on_hostile_units_uses_a_strike(self):
        self.plane["type"] = "Test Missile"
        wing(self.safe, "Infantry Type 1910", "B")
        self.assertTrue(self.move(self.safe))
        self.assertEqual(self.plane["order"]["type"], "AIR_ATTACK")

    def test_mixed_selection_out_of_range_preserves_all_orders(self):
        remote = tile(self.game, 4, 800)
        distant = wing(remote, "Test Wing")
        self.game.selected_unit_records = lambda: [(self.plane, self.base), (distant, remote)]
        before = [dict(unit["order"]) for unit in (self.plane, distant)]
        self.assertFalse(self.move(self.enemy))
        self.assertEqual([unit["order"] for unit in (self.plane, distant)], before)

    def test_multiplayer_validates_random_patrol_and_destination_rules(self):
        def validate(order):
            command = {"type": "unit_order", "province_id": 1, "unit_index": 0,
                       "unit_id": self.plane["unit_id"], "order": order}
            return MapRealtimeDriver(self.game).validate_draft("A", [command])[0]["order"]

        self.assertEqual(validate({"type": "AIR_PATROL", "priority": "RANDOM"})["priority"], "RANDOM")
        wing(self.safe, "Infantry Type 1910", "B")
        self.assertEqual(validate({"type": "AIR_ATTACK", "target_id": 3})["type"], "AIR_ATTACK")
        self.safe["owner"] = "Unclaimed"
        for order in ({"type": "AIR_REPOSITION", "target_id": 2},
                      {"type": "AIR_REPOSITION", "target_id": 3},
                      {"type": "AIR_PATROL", "priority": []},
                      {"type": "AIR_ATTACK", "target_id": 2, "base_id": 3}):
            with self.subTest(order=order):
                command = {"type": "unit_order", "province_id": 1, "unit_index": 0,
                           "unit_id": self.plane["unit_id"], "order": order}
                with self.assertRaises(RealtimeError):
                    MapRealtimeDriver(self.game).validate_draft("A", [command])

    def test_ai_relocates_before_striking_when_ground_units_can_reach_base(self):
        attacker = wing(self.enemy, "Infantry Type 1910", "B")
        attacker["speed"] = 1
        self.enemy["neighbors"] = [self.base["id"]]
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}), \
                patch.object(queries, "get_air_targets", wraps=queries.get_air_targets) as targets:
            ai_air_orders.assign_air_orders(self.game, "A", [(self.plane, self.base)])
        # No mission is planned from the base it leaves. Destinations may be compared.
        self.assertEqual([call.args[3] for call in targets.call_args_list
                          if call.args[1] is self.plane and call.args[2] is self.base],
                         ["AIR_REPOSITION"])
        self.assertEqual(self.plane["order"]["type"], "AIR_REPOSITION")
        self.assertEqual(self.plane["order"]["target_id"], self.safe["id"])
        air_processor.process_air_orders(self.game)
        self.assertIn(self.plane, self.safe["units"])

    def test_ai_avoids_other_threatened_bases_and_respects_hidden_units(self):
        attacker = wing(self.enemy, "Infantry Type 1910", "B")
        attacker["speed"] = 1
        self.enemy["neighbors"] = [self.base["id"], self.safe["id"]]
        inland = tile(self.game, 4, 110)
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
            ai_air_orders.assign_air_orders(self.game, "A", [(self.plane, self.base)])
        self.assertEqual(self.plane["order"]["target_id"], inland["id"])
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": True}), patch.object(
                queries, "get_visible_provinces", return_value=({1, 3, 4}, set())):
            self.assertEqual(ai_air_orders._air_base_threats(self.game, "A", {1, 3, 4}), set())
            ai_air_orders.assign_air_orders(self.game, "A", [(self.plane, self.base)])
        self.assertEqual(self.plane["order"]["type"], "AIR_PATROL")

    def line_of_bases(self, *positions):
        """Friendly tiles in a row behind the base, each one step farther from the enemy's infantry."""
        attacker = wing(self.enemy, "Infantry Type 1910", "B")
        attacker["speed"] = 1
        self.enemy["neighbors"] = [self.base["id"]]
        row = [self.base]
        for number, x in enumerate(positions, 10):
            row.append(tile(self.game, number, x))
            row[-2]["neighbors"].append(number)
        # Only the row is within the flight. Its first tile is the nearest.
        self.game.world.map_data.pop(self.safe["map_color"])
        self.game.world.id_to_province.pop(self.safe["id"])
        queries.build_air_geometry(self.game)
        return row

    def plan_base(self):
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}), \
                patch.object(ai_tuning, "AI_AIR_BASE_SAFE_TURNS", 2), \
                patch.object(ai_tuning, "AI_AIR_BASE_LASTING_TURNS", 3):
            ai_air_orders.assign_air_orders(self.game, "A", [(self.plane, self.base)])

    def test_arrivals_give_the_first_turn_each_tile_can_be_entered(self):
        row = self.line_of_bases(40, 50, 60)
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
            arrivals = ai_air_orders._air_base_arrivals(self.game, "A", None, 3)
            self.assertEqual([arrivals.get(base["id"]) for base in row], [1, 2, 3, None])
            self.enemy["units"][0]["speed"] = 2
            arrivals = ai_air_orders._air_base_arrivals(self.game, "A", None, 3)
            self.assertEqual([arrivals.get(base["id"]) for base in row], [1, 1, 2, 2])

    def test_evacuation_skips_the_nearest_tile_the_enemy_reaches_next_turn(self):
        row = self.line_of_bases(40, 50, 60)
        self.plan_base()
        self.assertEqual(self.plane["order"]["type"], "AIR_REPOSITION")
        # The last tile keeps the enemy in range and stays safe the longest.
        self.assertEqual(self.plane["order"]["target_id"], row[3]["id"])

    def test_evacuation_keeps_a_target_in_range_before_the_deepest_base(self):
        row = self.line_of_bases(40, 90, 130)
        self.plan_base()
        self.assertEqual(self.plane["order"]["target_id"], row[2]["id"])

    def test_evacuation_takes_a_base_safe_this_turn_when_no_other_lasts(self):
        row = self.line_of_bases(40)
        self.plan_base()
        self.assertEqual(self.plane["order"]["target_id"], row[1]["id"])

    def test_a_damaged_aircraft_evacuates_to_a_lasting_factory(self):
        row = self.line_of_bases(40, 90, 130)
        for base in (row[1], row[3]):
            base["buildings"] = ["Basic Factory"]
        self.plane["health"] = self.plane["max_health"] * ai_tuning.AI_REPAIR_ON_SITE_FRACTION / 2
        self.plan_base()
        self.assertEqual(self.plane["order"]["target_id"], row[3]["id"])

    def test_a_repair_flight_skips_a_nearer_factory_the_enemy_reaches_next_turn(self):
        row = self.line_of_bases(40, 90, 160)
        for base in (row[1], row[3]):
            base["buildings"] = ["Basic Factory"]
        # It starts on a safe tile with no factory, nearer to the first factory.
        self.base["units"].remove(self.plane)
        self.base = row[2]
        self.base["units"].append(self.plane)
        self.plane["health"] = self.plane["max_health"] * ai_tuning.AI_REPAIR_ON_SITE_FRACTION / 2
        self.plan_base()
        self.assertEqual(self.plane["order"]["type"], "AIR_REPOSITION")
        self.assertEqual(self.plane["order"]["target_id"], row[3]["id"])

    def test_an_idle_aircraft_does_not_move_up_to_the_edge_of_the_enemys_reach(self):
        row = self.line_of_bases(40, 90, 120, 200)
        self.base["units"].remove(self.plane)
        self.base = row[4]
        self.base["units"].append(self.plane)
        queries.build_air_geometry(self.game)
        self.plan_base()
        self.assertEqual(self.plane["order"]["type"], "AIR_REPOSITION")
        self.assertEqual(self.plane["order"]["target_id"], row[2]["id"])

    def test_tactical_division_keeps_its_order_during_evacuation(self):
        self.game.session.tactical_mode = True
        self.game.session.player_unit = self.plane
        self.plane["order"] = {"type": "AIR_PATROL", "base_id": 1, "priority": "RANDOM"}
        before = dict(self.plane["order"])
        wing(self.enemy, "Infantry Type 1910", "B")
        self.enemy["neighbors"] = [1]
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
            ai_air_orders.assign_air_orders(self.game, "A", [(self.plane, self.base)])
        self.assertEqual(self.plane["order"], before)

    def test_threat_reach_uses_ground_speed_and_legal_edges_without_enemy_orders(self):
        attacker = wing(self.enemy, "Infantry Type 1910", "B")
        middle = tile(self.game, 4, 40)
        self.enemy["neighbors"] = [middle["id"]]
        middle["neighbors"] = [self.base["id"]]
        attacker["order"] = {"type": "MOVE", "path": []}
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
            attacker["speed"] = 1
            self.assertNotIn(1, ai_air_orders._air_base_threats(self.game, "A", None))
            attacker["speed"] = 2
            self.assertIn(1, ai_air_orders._air_base_threats(self.game, "A", None))
            middle["terrain"] = c.WATER_TERRAINS[0]
            self.assertNotIn(1, ai_air_orders._air_base_threats(self.game, "A", None))

    def test_legacy_patrol_default_and_invalid_saved_landing_cancel_safely(self):
        self.plane["order"] = {"type": "AIR_PATROL"}
        queries.normalize_air_orders(self.game.world.map_data)
        self.assertEqual(self.plane["order"]["priority"], queries.AIR_DEFAULT_PRIORITY)
        self.plane["order"] = {"type": "AIR_REPOSITION", "base_id": 1, "target_id": 2}
        air_processor.process_air_orders(self.game)
        self.assertIn(self.plane, self.base["units"])
        self.assertEqual(self.plane["order"], {"type": "MOVE", "path": []})

    def test_resolution_rejects_old_missile_and_convoy_paths_into_unclaimed_land(self):
        self.safe["owner"] = "Unclaimed"
        self.base["neighbors"] = [self.safe["id"]]
        self.base["is_coastal"] = self.safe["is_coastal"] = True
        for name, carried in (("Test Missile", False), ("Test Wing", True)):
            with self.subTest(unit=name, carried=carried):
                self.plane["type"] = name
                if carried:
                    queries.load_transport(self.plane, "Convoy")
                self.plane["order"] = {"type": "MOVE", "path": [self.safe["id"]]}
                movement_processor.process_movement(self.game)
                self.assertIn(self.plane, self.base["units"])
                self.assertNotIn(self.plane, self.safe["units"])
                self.assertEqual(self.plane["order"]["path"], [])

    def test_random_priority_shuffles_missions_once_before_interception(self):
        self.plane["owner"] = "B"
        self.base["owner"] = "B"
        self.plane["order"] = {"type": "AIR_PATROL", "base_id": 1, "priority": "RANDOM"}
        self.enemy["owner"] = self.safe["owner"] = "B"
        launch = tile(self.game, 4, 50)
        wing(launch, "Test Wing", order={"type": "AIR_ATTACK", "target_id": 2})
        wing(launch, "Test Wing", order={"type": "AIR_ATTACK", "target_id": 3})
        seen = []
        build = combat_rules.build_battle

        def record(sides, *args, **kwargs):
            if kwargs.get("air_combat"):
                seen.append(next(u["order"]["target_id"] for u in sides[0]
                                 if u["order"]["type"] == "AIR_ATTACK"))
            return build(sides, *args, **kwargs)

        with patch.object(air_processor.random, "shuffle", side_effect=lambda items: items.reverse()) as shuffle, \
                patch.object(combat_rules, "build_battle", side_effect=record):
            air_processor.process_air_orders(self.game)
        shuffle.assert_called_once()
        self.assertEqual(seen[0], 3)


if __name__ == "__main__":
    unittest.main()
