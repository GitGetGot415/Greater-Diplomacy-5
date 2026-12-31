"""Predictive AI: AI countries read the unit orders players gave this turn.

The fixtures are artificial: one player country P at war with one AI country
A, on a few provinces laid out by hand, so no test depends on real map or
unit tuning.
"""

import unittest
from unittest import mock

import data.constants as c
from data import queries
# The movement processor first: importing ai_world on its own starts an existing import cycle.
from map_logic.system32 import movement_processor
from map_logic.system32 import combat_processor
from tests.stub_map_screen import StubMapScreen
from tests.test_supply import SupplyFixture, division, game, province
from tests.air_fixtures import controlled_air_library, tile as air_tile, wing, world as air_world
from map_logic.ai import ai_air_orders, ai_movement, ai_movement_paths, ai_retreat, ai_strike_orders, ai_world


def fixture_unit(owner, unit_id, path=None, speed=1):
    unit = {"owner": owner, "unit_id": unit_id, "type": "Fixture", "health": 10, "max_health": 10, "speed": speed}
    if path is not None:
        unit["order"] = {"type": "MOVE", "path": list(path)}
    return unit


def fighter(owner, unit_id, path=None, *, attack, health, speed=1):
    unit = fixture_unit(owner, unit_id, path, speed=speed)
    unit.update(attack=attack, defense=0, health=health, max_health=health)
    return unit


def planned_path(unit):
    return (unit.get("order") or {}).get("path", [])


class PredictiveFixture(unittest.TestCase):
    """P (a player) holds a front tile and a rear tile; A (the AI) borders the front."""

    def setUp(self):
        self.game = StubMapScreen(["P", "A"], human_players=("P",))
        self.game.set_war("P", "A")
        self.game.world.scenario_settings["predictive_ai"] = True
        # The fog rule has its own tests, which set the visible tiles directly.
        self.game.world.scenario_settings["fog_of_war"] = False
        self.a_home = self.game.home_of("A")["id"]
        self.front = self.game.add_province("P")["id"]
        self.rear = self.game.add_province("P")["id"]
        self.game.border(self.a_home, self.front)
        self.game.border(self.front, self.rear)

    def place(self, tile, unit):
        self.game.world.id_to_province[tile]["units"].append(unit)
        return unit

    def forecasts(self, viewer="A"):
        return ai_world.build(self.game).predicted_orders(viewer)


class OrderForecastTests(PredictiveFixture):
    def test_the_rule_is_off_by_default(self):
        self.place(self.front, fixture_unit("P", "retreating", [self.rear]))
        del self.game.world.scenario_settings["predictive_ai"]
        self.assertEqual(self.forecasts(), ())

    def test_a_player_withdrawal_is_forecast(self):
        unit = self.place(self.front, fixture_unit("P", "retreating", [self.rear]))
        (forecast,) = self.forecasts()
        self.assertIs(forecast.unit, unit)
        self.assertEqual((forecast.origin, forecast.steps, forecast.end), (self.front, (self.rear,), self.rear))
        self.assertTrue(forecast.withdraws)

    def test_steps_stop_at_this_turns_speed(self):
        far = self.game.add_province("P")["id"]
        self.game.border(self.rear, far)
        self.place(self.front, fixture_unit("P", "slow", [self.rear, far], speed=1))
        self.place(self.front, fixture_unit("P", "fast", [self.rear, far], speed=2))
        steps = {forecast.unit["unit_id"]: forecast.steps for forecast in self.forecasts()}
        self.assertEqual(steps, {"slow": (self.rear,), "fast": (self.rear, far)})

    def test_an_advance_into_enemy_land_is_not_a_withdrawal(self):
        self.place(self.front, fixture_unit("P", "attacking", [self.a_home]))
        (forecast,) = self.forecasts()
        self.assertFalse(forecast.withdraws)

    def test_a_unit_with_an_order_that_stays_is_forecast_in_place(self):
        unit = self.place(self.front, fixture_unit("P", "disbanding"))
        unit["order"] = {"type": "DISBAND"}
        (forecast,) = self.forecasts()
        self.assertEqual((forecast.steps, forecast.end), ((), self.front))

    def test_only_player_orders_are_read_and_only_by_ai_countries(self):
        self.place(self.a_home, fixture_unit("A", "ai unit", [self.front]))
        self.place(self.front, fixture_unit("P", "player unit", [self.rear]))
        self.assertEqual([forecast.unit["unit_id"] for forecast in self.forecasts()], ["player unit"])
        self.assertEqual(self.forecasts(viewer="P"), (), "a player's own planning never reads player orders")

    def test_tactical_play_is_left_out(self):
        self.place(self.front, fixture_unit("P", "retreating", [self.rear]))
        self.game.session.tactical_mode = True
        self.assertEqual(self.forecasts(), ())

    def test_an_order_is_known_once_the_unit_starts_on_or_enters_a_visible_tile(self):
        hidden = self.game.add_province("P")["id"]
        self.game.border(hidden, self.front)
        self.place(hidden, fixture_unit("P", "to the front", [self.front]))
        self.place(hidden, fixture_unit("P", "stays hidden", [self.rear]))
        world = ai_world.build(self.game)
        with mock.patch.object(world, "visible_provinces", return_value={self.front, self.a_home}):
            known = [forecast.unit["unit_id"] for forecast in world.predicted_orders("A")]
        self.assertEqual(known, ["to the front"])

    def test_the_fog_rule(self):
        forecast = queries.OrderForecast({}, 1, (2, 3), True)
        self.assertTrue(queries.order_forecast_is_known(forecast, None))
        self.assertTrue(queries.order_forecast_is_known(forecast, {1}))
        self.assertTrue(queries.order_forecast_is_known(forecast, {3}))
        self.assertFalse(queries.order_forecast_is_known(forecast, {4}))


class CaptureTests(PredictiveFixture):
    """A takes the front tile as P's strong stack leaves it, but only when that is safe.

    P's stack is far too strong for A's lone unit to attack, so an ordinary AI
    leaves it alone and any move onto the front tile comes from the forecast.
    """

    def setUp(self):
        super().setUp()
        self.ai_unit = self.place(self.a_home, fighter("A", "ai unit", attack=10, health=100))

    def strong_player_unit(self, tile, unit_id, path=None, speed=1):
        return self.place(tile, fighter("P", unit_id, path, attack=500, health=2000, speed=speed))

    def plan(self):
        ai_movement.process_ai_unit_orders(self.game, countries=["A"])
        return planned_path(self.ai_unit)

    def test_it_takes_a_tile_as_the_player_retreats_from_it(self):
        self.strong_player_unit(self.front, "retreating", [self.rear])
        self.assertEqual(self.plan(), [self.front])

    def test_without_the_rule_it_leaves_the_strong_stack_alone(self):
        self.strong_player_unit(self.front, "retreating", [self.rear])
        self.game.world.scenario_settings["predictive_ai"] = False
        self.assertEqual(self.plan(), [])

    def test_both_moves_happen_together_without_a_fight(self):
        player = self.strong_player_unit(self.front, "retreating", [self.rear])
        self.plan()
        movement_processor.process_movement(self.game)
        self.assertIn(self.ai_unit, self.game.world.id_to_province[self.front]["units"])
        self.assertIn(player, self.game.world.id_to_province[self.rear]["units"])
        self.assertEqual(self.ai_unit["health"], 100)

    def test_a_retreat_that_can_come_back_around_is_not_taken(self):
        """At speed 2 the retreating stack can reach A's only exit next turn."""
        self.strong_player_unit(self.front, "retreating", [self.rear], speed=2)
        self.assertEqual(self.plan(), [])

    def test_a_flank_waiting_beside_the_exit_is_not_taken(self):
        flank = self.game.add_province("P")["id"]
        self.game.border(flank, self.a_home)
        self.strong_player_unit(self.front, "retreating", [self.rear])
        self.strong_player_unit(flank, "waiting")
        self.assertEqual(self.plan(), [])

    def test_an_exit_next_to_unseen_ground_is_not_a_sure_escape(self):
        hidden = self.game.add_province("P")["id"]
        self.game.border(hidden, self.a_home)
        self.strong_player_unit(self.front, "retreating", [self.rear])
        self.game.ai_world = ai_world.build(self.game)
        seen = {self.a_home, self.front, self.rear}
        with mock.patch.object(self.game.ai_world, "visible_provinces", return_value=seen):
            # The hidden tile is empty enemy land, which A may still walk into.
            self.assertNotIn(self.front, self.plan())

    def test_an_advance_out_of_the_tile_is_pinned_so_the_tile_is_not_free(self):
        self.strong_player_unit(self.front, "advancing", [self.a_home])
        self.assertNotEqual(self.plan(), [self.front])

    def test_a_capture_that_would_leave_the_unit_out_of_supply_is_not_taken(self):
        self.strong_player_unit(self.front, "retreating", [self.rear])
        unsupplied = queries.SupplyStatus((0.0, 0.0, 0.0), 0.0)
        with mock.patch.object(queries.SupplySnapshot, "land_supply_after_capture",
                               return_value=(unsupplied,)) as forecast:
            self.assertEqual(self.plan(), [])
        self.assertEqual(forecast.call_args.args[1], {self.front: "A"})


class DefenseTests(PredictiveFixture):
    """P's known orders attack A's home tile; A answers before the hit lands."""

    def setUp(self):
        super().setUp()
        self.a_rear = self.game.add_province("A")["id"]
        self.game.border(self.a_home, self.a_rear)
        self.defender = self.place(self.a_home, fighter("A", "defender", attack=10, health=100))

    def attack_home(self, attack, health):
        return self.place(self.front, fighter("P", "attacker", [self.a_home], attack=attack, health=health))

    def plan(self):
        ai_movement.process_ai_unit_orders(self.game, countries=["A"])

    def test_it_withdraws_before_an_attack_it_would_lose(self):
        self.attack_home(attack=500, health=2000)
        self.plan()
        self.assertEqual(planned_path(self.defender), [self.a_rear])

    def test_without_the_rule_it_does_not_see_the_attack_coming(self):
        self.attack_home(attack=500, health=2000)
        self.game.world.scenario_settings["predictive_ai"] = False
        self.plan()
        self.assertEqual(planned_path(self.defender), [])

    def test_it_holds_and_reinforces_when_a_reserve_turns_the_fight(self):
        self.attack_home(attack=60, health=300)
        reserve = self.place(self.a_rear, fighter("A", "reserve", attack=200, health=400))
        self.plan()
        self.assertEqual((planned_path(self.defender), planned_path(reserve)), ([], [self.a_home]))

    def test_a_tile_it_will_hold_is_not_left_for_easy_ground(self):
        """Its own tile is about to be a battle it wins, so it holds instead of moving off it."""
        empty = self.game.add_province("P")["id"]
        self.game.border(self.a_home, empty)
        self.attack_home(attack=1, health=10)
        self.plan()
        self.assertEqual(planned_path(self.defender), [])
        self.game.world.scenario_settings["predictive_ai"] = False
        self.defender.pop("order")
        self.plan()
        self.assertTrue(planned_path(self.defender), "without the forecast it leaves its tile")

    def test_a_retreat_avoids_tiles_on_player_routes(self):
        """Both rear tiles are equally exposed, so a plain retreat takes the lower id: the one P is entering."""
        other_rear = self.game.add_province("A")["id"]
        flank_a, flank_b = self.game.add_province("P")["id"], self.game.add_province("P")["id"]
        self.game.border(self.a_home, other_rear)
        self.game.border(self.a_rear, flank_a)
        self.game.border(other_rear, flank_b)
        self.attack_home(attack=500, health=2000)
        self.place(flank_a, fighter("P", "flanker", [self.a_rear], attack=500, health=2000))
        prov = self.game.world.id_to_province[self.a_home]
        self.assertEqual(ai_retreat.retreat_tile(self.game, "A", self.defender, prov, {"A"}, set(), set()),
                         self.a_rear)
        self.plan()
        self.assertEqual(planned_path(self.defender), [other_rear])

    def test_a_strike_that_pins_an_attack_goes_first(self):
        """Two fights it can win, one unit free to start them: the one that stops P's attack goes first."""
        striker = self.place(self.a_rear, fighter("A", "striker", attack=500, health=2000))
        # Holds the tile, so the striker is free, but starts no fight itself.
        self.place(self.a_rear, fighter("A", "guard", attack=0, health=2000))
        quiet, launching = self.game.add_province("P")["id"], self.game.add_province("P")["id"]
        self.game.border(self.a_rear, quiet)
        self.game.border(self.a_rear, launching)
        self.game.border(launching, self.a_home)
        self.place(quiet, fighter("P", "idle", attack=1, health=10))
        self.place(launching, fighter("P", "launching", [self.a_home], attack=1, health=10))
        self.plan()
        self.assertEqual(planned_path(striker), [launching])
        self.game.world.scenario_settings["predictive_ai"] = False
        striker.pop("order")
        self.plan()
        self.assertEqual(planned_path(striker), [quiet], "without the forecast the lower id goes first")


class MaintenanceOrderTests(PredictiveFixture):
    """Disband, repair, upgrade and convert orders finish before anything moves."""

    def maintenance(self, unit, kind, turns_left=1, **fields):
        unit["order"] = {"type": kind, "turns_left": turns_left, **fields}
        return unit

    def test_the_forecast_shows_the_unit_as_it_will_fight(self):
        unit = self.place(self.front, fighter("P", "repairing", attack=10, health=100))
        unit["health"] = 20
        self.maintenance(unit, "REPAIR")
        (forecast,) = self.forecasts()
        self.assertEqual((forecast.fighting_unit["health"], unit["health"]), (100, 20))
        self.assertFalse(forecast.removed)

    def test_a_disband_is_forecast_as_gone(self):
        self.maintenance(self.place(self.front, fighter("P", "leaving", attack=10, health=100)), "DISBAND")
        (forecast,) = self.forecasts()
        self.assertTrue(forecast.removed)

    def test_an_order_with_turns_left_after_this_one_changes_nothing_yet(self):
        unit = self.maintenance(self.place(self.front, fighter("P", "slow", attack=10, health=100)), "DISBAND", 2)
        self.assertIs(movement_processor.unit_after_maintenance(self.game, unit), unit)

    def test_a_tile_whose_stack_disbands_is_taken(self):
        ai_unit = self.place(self.a_home, fighter("A", "ai unit", attack=10, health=100))
        self.maintenance(self.place(self.front, fighter("P", "leaving", attack=500, health=2000)), "DISBAND")
        ai_movement.process_ai_unit_orders(self.game, countries=["A"])
        self.assertEqual(planned_path(ai_unit), [self.front])

    def test_the_turn_and_the_forecast_finish_an_order_the_same_way(self):
        live = self.place(self.front, fighter("P", "repairing", attack=10, health=100))
        live["health"] = 20
        self.maintenance(live, "REPAIR")
        forecast = movement_processor.unit_after_maintenance(self.game, live)
        movement_processor.process_unit_maintenance_orders(self.game)
        self.assertEqual(forecast, live)


class BombardmentTests(PredictiveFixture):
    """P shells A's home before attacking it; shells land before anything moves."""

    def setUp(self):
        super().setUp()
        self.a_rear = self.game.add_province("A")["id"]
        self.game.border(self.a_home, self.a_rear)
        self.defender = self.place(self.a_home, fighter("A", "defender", attack=10, health=100))
        # A fight the defender wins at full health (see DefenseTests).
        self.place(self.front, fighter("P", "attacker", [self.a_home], attack=30, health=150))

    def shell_home(self, damage=90):
        self.enterContext(mock.patch.object(queries, "get_bombardment_range", side_effect=lambda unit_type, *_args, **_kwargs:
                                            1 if unit_type == "Fixture Gun" else 0))
        gun = self.place(self.front, fighter("P", "gun", attack=1, health=100))
        gun.update(type="Fixture Gun", bombard_attack=damage, order={"type": "BOMBARD", "target_id": self.a_home})
        return gun

    def test_a_gun_that_cannot_make_the_shot_is_not_forecast(self):
        gun = self.shell_home()
        gun["type"] = "Fixture"
        ai_movement.process_ai_unit_orders(self.game, countries=["A"])
        self.assertEqual(planned_path(self.defender), [])

    def test_a_defender_that_would_hold_still_holds_without_the_shelling(self):
        ai_movement.process_ai_unit_orders(self.game, countries=["A"])
        self.assertEqual(planned_path(self.defender), [])

    def test_it_withdraws_when_the_shelling_first_leaves_it_too_weak(self):
        self.shell_home()
        ai_movement.process_ai_unit_orders(self.game, countries=["A"])
        self.assertEqual(planned_path(self.defender), [self.a_rear])

    def test_the_forecast_matches_the_turns_bombardment_and_changes_nothing(self):
        gun = self.shell_home()
        prov = self.game.world.id_to_province[self.a_home]
        forecast = combat_processor.forecast_barrages(prov, {"P": [gun]}, self.game.world.nation_data)
        self.assertEqual(self.defender["health"], 100)
        combat_processor.process_bombardments(self.game)
        self.assertEqual(forecast[id(self.defender)], self.defender["health"])
        self.assertLess(self.defender["health"], 100)


class AirThreatTests(unittest.TestCase):
    """B (a player) has a bomber that can reach A's air base, and infantry next to it."""

    def setUp(self):
        stats = {"attack": 800, "defense": 0, "health": 1000, "speed": 0, "cost_materials": 1000,
                 "cost_manpower": 100, "cost_fuel": 0, "production_time": 2,
                 "air_role": "aircraft", "air_range_px": 80}
        library = controlled_air_library()
        library["Incoming Wing"] = dict(stats, attack=600)
        self.enterContext(mock.patch.object(queries, "get_unit_library", return_value=library))
        self.game = air_world()
        self.game.session.active_players = ["B"]
        self.game.world.scenario_settings.update(predictive_ai=True, fog_of_war=False)
        self.base = air_tile(self.game, 1, 8)
        self.enemy = air_tile(self.game, 2, 30, owner="B")
        self.elsewhere = air_tile(self.game, 3, 60, owner="B")
        self.bomber = wing(self.enemy, "Incoming Wing", "B")

    def patrol_threats(self):
        return ai_world.for_screen(self.game).air_threats("A")

    def test_a_plane_with_an_unknown_order_threatens_everything_in_reach(self):
        self.assertIn(self.base["id"], self.patrol_threats())

    def test_a_known_strike_threatens_only_its_target(self):
        self.bomber["order"] = {"type": "AIR_ATTACK", "target_id": self.base["id"], "base_id": self.enemy["id"]}
        self.assertEqual(self.patrol_threats(), {self.base["id"]: [self.bomber]})
        self.bomber["order"]["target_id"] = self.elsewhere["id"]
        self.assertEqual(self.patrol_threats(), {})

    def test_a_known_patrol_threatens_nothing(self):
        self.bomber["order"] = {"type": "AIR_PATROL", "base_id": self.enemy["id"]}
        self.assertEqual(self.patrol_threats(), {})
        self.game.world.scenario_settings["predictive_ai"] = False
        self.assertIn(self.base["id"], self.patrol_threats(), "without the rule every order is unknown")

    def test_a_ground_unit_with_a_known_route_threatens_only_that_route(self):
        infantry = wing(self.enemy, "Infantry Type 1910", "B")
        infantry["speed"] = 1
        self.enemy["neighbors"] = [self.base["id"], self.elsewhere["id"]]
        self.base["neighbors"] = [self.enemy["id"]]
        self.elsewhere["neighbors"] = [self.enemy["id"]]
        infantry["order"] = {"type": "MOVE", "path": [self.elsewhere["id"]]}
        self.assertNotIn(self.base["id"], ai_air_orders._air_base_threats(self.game, "A", None))
        infantry["order"]["path"] = [self.base["id"]]
        self.assertIn(self.base["id"], ai_air_orders._air_base_threats(self.game, "A", None))


class FleetRouteTests(PredictiveFixture):
    """P's warship sails from one sea tile into the next."""

    def setUp(self):
        super().setUp()
        water = c.WATER_TERRAINS[0]
        self.harbor = self.game.add_province("Ocean", terrain=water)["id"]
        self.lane = self.game.add_province("Ocean", terrain=water)["id"]
        self.game.border(self.harbor, self.lane)
        self.ship = self.place(self.harbor, fighter("P", "warship", [self.lane], attack=50, health=100))
        self.ship["type"] = "Convoy (Fixture)"  # any naval type; a convoy is naval by name

    def unsafe(self):
        return ai_movement_paths.compute_unsafe_waters(self.game, "A")

    def test_the_water_a_known_fleet_enters_is_unsafe(self):
        self.assertEqual(self.unsafe(), {self.harbor: 50, self.lane: 50})

    def test_without_the_rule_only_where_it_stands_is_unsafe(self):
        self.game.world.scenario_settings["predictive_ai"] = False
        self.assertEqual(self.unsafe(), {self.harbor: 50})


class EncirclementTests(SupplyFixture):
    """B (a player) drives two tiles deep into A's land; A (the AI) cuts the road behind.

    Supply comes only from B's home tile (1), so the tile B starts from (3) is
    the advance's only road home. B's stack is far too strong to fight.
    """

    def board(self, predictive=True, *, exit_in_reach=False):
        self.home_b = province(1, "B", [3], output=(100, 100, 100))
        self.home_a = province(2, "A", [5, 6] if exit_in_reach else [6], output=(300, 300, 300))
        self.start = province(3, "B", [1, 4, 6])
        self.deep = province(4, "A", [3, 5])
        self.deeper = province(5, "A", [4, 2] if exit_in_reach else [4])
        self.flank = province(6, "A", [2, 3])
        self.mover = division(self.start, "B", attack=500, speed=2)
        self.mover["order"] = {"type": "MOVE", "path": [self.deep["id"], self.deeper["id"]]}
        self.cutter = division(self.home_a, "A", attack=10, speed=2)
        self.world = game(self.home_b, self.home_a, self.start, self.deep, self.deeper, self.flank)
        self.world.world.scenario_settings["predictive_ai"] = predictive
        self.world.session.active_players = ["B"]
        ai_movement.process_ai_unit_orders(self.world, countries=["A"])
        return planned_path(self.cutter)

    def test_it_slips_in_behind_the_advance_and_cuts_its_supply(self):
        self.assertEqual(self.board(), [self.flank["id"], self.start["id"]])
        movement_processor.process_movement(self.world)
        self.assertIn(self.cutter, self.start["units"])
        self.assertIn(self.mover, self.deeper["units"])
        self.assertEqual(queries.SupplySnapshot(self.world).status(self.mover).readiness, 0)

    def test_without_the_rule_it_does_not(self):
        self.assertEqual(self.board(predictive=False), [])

    def test_it_never_reaches_the_start_tile_soon_enough_to_meet_the_advance_there(self):
        """Arriving at step 0 would meet the stack before it left (and pin it); only later arrivals are behind it."""
        earliest = ai_strike_orders._tiles_behind_advances([queries.OrderForecast({}, 3, (4, 5), False)])
        self.assertEqual(earliest, {3: 1, 4: 2})

    def test_a_cut_the_advance_can_turn_back_on_is_refused(self):
        """Here the stack ends beside A's home, and can reach the cutter's only exit next turn."""
        self.assertEqual(self.board(exit_in_reach=True), [])


if __name__ == "__main__":
    unittest.main()
