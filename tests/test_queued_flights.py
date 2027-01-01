"""Flights beyond an aircraft's range: route choice, queued stops, lost stops, and destination ranges."""

import asyncio
from copy import deepcopy
import json
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pygame

from data import constants as c, queries
from data.map import save_map
from data.multiplayer.realtime.session import MapRealtimeDriver, RealtimeError
from data.session_state import LOCAL_PLAY
from map_logic.actions import unit_actions
from map_logic.ai import automation_logic
from map_logic.system32 import air_processor, movement_processor, turn_manager
from screens.game import automation_screen
from screens.game.map import Map
from tests import app_harness
from tests.air_fixtures import TransportFixture, patrol_world, runtime_map, tile, wing
from tests.test_carrier_aircraft import CARRIER, add_carrier_type
from ui.panels.unit_command_rows import BOMBARD_TARGET_COLOR, MOVE_TARGET_COLOR
from ui.rendering import map_renderer, order_arrows

FLIGHT_WING = "Flight Wing"
MOVE_RANGE = 80
IDLE = {"type": "MOVE", "path": []}


class QueuedFlightFixture(TransportFixture):
    """Land tiles in a row, each in Move range of only the tiles beside it."""

    def set_up_flights(self):
        self.set_up_transport()
        library = queries.get_unit_library()
        library[FLIGHT_WING] = dict(library["Monoplane Bomber I"], air_range_px=MOVE_RANGE / 2)
        with open(c.UNIT_DATA_PATH, "w", encoding="utf-8") as handle:
            json.dump(library, handle)
        self.stops = [self.destination, tile(self.game, 3, 150), tile(self.game, 4, 220)]
        queries.build_air_geometry(self.game)
        self.base["units"] = []
        self.wing = wing(self.base, FLIGHT_WING)
        queries.ensure_unit_ids(self.game.world.map_data)
        self.game.can_select_map_units = lambda: True
        self.game.invalidate_map_presentation_cache = Mock()
        self.game.show_feedback = Mock()
        self.game.selected_unit_records = lambda: [
            (self.wing, province) for province in self.game.world.map_data.values()
            if any(unit is self.wing for unit in province["units"])]

    def move(self, target, append=False):
        return Map.issue_selected_move_orders(self.game, target, append)

    def location(self):
        return next(province["id"] for province in self.game.world.map_data.values()
                    if any(unit is self.wing for unit in province["units"]))

    def validate(self, order, base=None):
        command = {"type": "unit_order", "province_id": (base or self.base)["id"], "unit_index": 0,
                   "unit_id": self.wing["unit_id"], "order": order}
        return MapRealtimeDriver(self.game).validate_draft("A", [command])[0]["order"]


class QueuedFlightRuleTests(QueuedFlightFixture, unittest.TestCase):
    def setUp(self):
        self.set_up_flights()

    def test_a_distant_move_flies_one_stop_each_turn_without_a_new_order(self):
        self.assertTrue(self.move(self.stops[-1]))
        self.assertEqual(self.wing["order"], {"type": "AIR_REPOSITION", "base_id": 1, "target_id": 2, "route": [3, 4]})
        for expected in (2, 3, 4):
            self.assertEqual(self.validate(self.wing["order"], self.game.world.id_to_province[self.location()]),
                             self.wing["order"])
            air_processor.process_air_orders(self.game)
            self.assertEqual(self.location(), expected)
        self.assertEqual(self.wing["order"], IDLE)

    def test_a_move_in_range_stays_one_flight(self):
        self.assertTrue(self.move(self.stops[0]))
        self.assertEqual(self.wing["order"], {"type": "AIR_REPOSITION", "base_id": 1, "target_id": 2})

    def test_the_route_has_the_fewest_turns_then_the_shortest_flight(self):
        detour = tile(self.game, 5, 120, center=(122, 30))
        queries.build_air_geometry(self.game)
        # Two stops are necessary. Tile 5 is in range too, but does not save a turn.
        self.assertEqual(queries.find_flight_route(self.game, self.wing, self.base, self.stops[1]), [2, 3])
        self.assertNotIn(detour["id"], queries.find_flight_route(self.game, self.wing, self.base, self.stops[2]))

    def test_the_route_crosses_the_seam_of_a_looping_map(self):
        world = self.game.world
        world.map_w = self.game.id_map.get_width()
        first, last = tile(self.game, 5, world.map_w - 60), tile(self.game, 6, world.map_w - 130)
        queries.build_air_geometry(self.game)
        self.assertIsNone(queries.find_flight_route(self.game, self.wing, self.base, last))
        world.loop_map = True
        queries.build_air_geometry(self.game)
        self.assertEqual(queries.find_flight_route(self.game, self.wing, self.base, last), [first["id"], last["id"]])

    def test_the_route_avoids_land_where_the_aircraft_cannot_stop(self):
        other = tile(self.game, 5, 70)
        queries.build_air_geometry(self.game)
        stop = self.stops[0]

        def visible_enemy():
            wing(stop, "Infantry Type 1910", "B")

        for block in (visible_enemy, lambda: stop.update(owner="B"), lambda: stop.update(owner="Unclaimed")):
            stop.update(owner="A", units=[])
            self.assertEqual(queries.find_flight_route(self.game, self.wing, self.base, self.stops[1]), [2, 3])
            block()
            self.assertEqual(queries.find_flight_route(self.game, self.wing, self.base, self.stops[1]), [other["id"], 3])

    def test_a_refused_route_keeps_the_current_order(self):
        self.assertTrue(self.move(self.stops[0]))
        before = deepcopy(self.wing["order"])
        self.stops[1]["owner"] = "B"
        self.assertFalse(self.move(self.stops[2]))
        self.assertEqual(self.wing["order"], before)

    def test_append_adds_the_players_own_stops(self):
        self.assertTrue(self.move(self.stops[0], append=True))
        self.assertTrue(self.move(self.base, append=True))
        self.assertTrue(self.move(self.stops[1], append=True))
        self.assertEqual(queries.flight_stops(self.wing["order"]), [2, 1, 2, 3])
        self.assertTrue(self.move(self.stops[1]))
        self.assertEqual(queries.flight_stops(self.wing["order"]), [2, 3])

    def test_a_lost_later_stop_does_not_change_the_flight(self):
        self.assertTrue(self.move(self.stops[2]))
        self.stops[2]["owner"] = "B"
        air_processor.process_air_orders(self.game)
        self.assertEqual(self.location(), 2)
        self.assertEqual(self.wing["order"], {"type": "AIR_REPOSITION", "base_id": 2, "target_id": 3, "route": [4]})

    def test_a_next_stop_lost_during_the_turn_ends_the_flight_at_its_base(self):
        self.assertTrue(self.move(self.stops[2]))
        self.stops[0]["owner"] = "B"
        air_processor.process_air_orders(self.game)
        self.assertEqual(self.location(), 1)
        self.assertEqual(self.wing["order"], IDLE)

    def test_an_aircraft_sent_home_drops_its_queued_stops(self):
        self.assertTrue(self.move(self.stops[2]))
        air_processor.process_air_orders(self.game)
        self.stops[0]["owner"] = "B"
        self.assertTrue(movement_processor.send_unit_home(self.game, self.stops[0], self.wing))
        self.assertEqual(self.wing["order"], IDLE)

    def test_clearing_troop_movement_stops_flights_but_keeps_missions(self):
        patrol = wing(self.base, FLIGHT_WING, order={"type": "AIR_PATROL", "priority": "WEAKEST"})
        before = deepcopy(patrol["order"])
        for target in (self.stops[2], self.stops[0]):
            with self.subTest(target=target["id"]):
                self.assertTrue(self.move(target))
                self.assertTrue(automation_logic.clear_player_movement(self.game))
                self.assertEqual(self.wing["order"], IDLE)
                self.assertEqual(patrol["order"], before)
                self.assertFalse(automation_logic.clear_player_movement(self.game))

    def test_end_turn_reports_any_lost_stop_like_an_illegal_march(self):
        self.game.session.mode = LOCAL_PLAY
        self.wing["custom_name"] = "Fixture Wing"
        for lost in self.stops:
            with self.subTest(lost=lost["id"]), patch.object(turn_manager.dialogs, "show_error") as error:
                self.assertTrue(self.move(self.stops[2]))
                before = deepcopy(self.wing["order"])
                self.assertTrue(turn_manager.local_orders_are_valid(self.game))
                lost["owner"] = "B"
                self.assertFalse(turn_manager.local_orders_are_valid(self.game))
                self.assertEqual(error.call_args.args[1], str(unit_actions.IllegalRouteError([self.wing], self.base)))
                self.assertIn("Fixture Wing", error.call_args.args[1])
                self.assertTrue(error.call_args.kwargs["action_label"])
                self.assertEqual(self.wing["order"], before)
                lost["owner"] = "A"

    def test_enemy_troops_at_a_later_stop_do_not_make_the_route_illegal(self):
        self.assertTrue(self.move(self.stops[2]))
        wing(self.stops[1], "Infantry Type 1910", "B")
        self.assertEqual(self.validate(self.wing["order"]), self.wing["order"])

    def test_multiplayer_rejects_bad_routes(self):
        flight = {"type": "AIR_REPOSITION", "base_id": 1, "target_id": 2}
        self.assertEqual(self.validate(dict(flight, route=[3, 4]))["route"], [3, 4])
        self.assertNotIn("route", self.validate(dict(flight, route=[])))
        for route in ([4], [2], [99], [True], ["3"], "3", {"3": 3}, [3, 2] * queries.MAX_UNIT_ORDER_PATH):
            with self.subTest(route=str(route)[:20]), self.assertRaises(RealtimeError):
                self.validate(dict(flight, route=route))

    def test_queued_flights_do_not_include_carriers(self):
        add_carrier_type()
        near, far = tile(self.game, 5, 60, water=True), tile(self.game, 6, 160, water=True)
        queries.build_air_geometry(self.game)
        ship = wing(near, CARRIER)
        wing(far, CARRIER)
        queries.ensure_unit_ids(self.game.world.map_data)
        self.assertFalse(self.move(far))
        self.assertTrue(self.move(self.stops[0]))
        self.assertFalse(self.move(near, append=True))
        self.assertTrue(self.move(near))
        self.assertEqual(self.wing["order"]["carrier_id"], ship["unit_id"])
        self.assertFalse(self.move(self.stops[0], append=True))
        with self.assertRaises(RealtimeError):
            self.validate(dict(self.wing["order"], route=[2]))

    def test_strikes_still_need_a_target_in_range(self):
        target = tile(self.game, 5, 100, owner="B")
        queries.build_air_geometry(self.game)
        self.assertFalse(self.move(target))

    def test_missiles_and_transports_keep_their_own_move_rules(self):
        transport = wing(self.base, "Monoplane Transport")
        order = queries.air_move_order(self.game, transport, self.base, self.stops[2], "MOVE")
        self.assertEqual(queries.flight_stops(order)[-1], 4)
        missile = wing(self.base, "V2 Rocket I")
        with self.assertRaises(ValueError):
            queries.air_move_order(self.game, missile, self.base, self.stops[2], "MOVE")


class QueuedFlightDisplayTests(QueuedFlightFixture, unittest.TestCase):
    def setUp(self):
        self.set_up_flights()

    def test_moving_aircraft_show_both_ranges_at_the_last_stop(self):
        screen = self.screen()
        transport = wing(self.base, "Monoplane Transport")
        for unit, mission in ((self.wing, "AIR_ATTACK"), (transport, "AIR_DROP")):
            move, strike = (queries.air_order_radius(unit, kind) for kind in ("AIR_REPOSITION", mission))
            screen._air_range_records = [(unit, self.base)]
            for target in (self.stops[0], self.stops[2]):
                with self.subTest(unit=unit["type"], target=target["id"]):
                    unit["order"] = queries.air_move_order(self.game, unit, self.base, target, "MOVE")
                    screen._refresh_air_range_previews()
                    self.assertEqual(screen.air_range_previews, [(self.base, move)])
                    self.assertEqual(screen.air_strike_range_previews, [])
                    self.assertEqual(screen.air_flight_end_previews,
                                     [(target, move, MOVE_TARGET_COLOR), (target, strike, BOMBARD_TARGET_COLOR)])
            unit["order"] = dict(IDLE)
            screen._refresh_air_range_previews()
            self.assertEqual(screen.air_range_previews, [(self.base, move)])
            self.assertEqual(screen.air_strike_range_previews, [])
            self.assertEqual(screen.air_flight_end_previews, [])

    def test_only_the_ranges_at_the_last_stop_are_dashed(self):
        game, screen = self.game, self.screen()
        game.world.map_w, game.world.map_h = 800, 400
        game.camera = SimpleNamespace(pos=pygame.Vector2(0, 0), zoom=1, tilt_factor=1)
        game.top_ui_height = game.total_ui_h = 0
        target = self.stops[0]
        screen._air_range_records = [(self.wing, self.base)]
        self.wing["order"] = queries.air_move_order(game, self.wing, self.base, target, "MOVE")
        screen._refresh_air_range_previews()
        with patch.object(screen, "draw_air_range", wraps=screen.draw_air_range) as draw:
            screen.draw_range_previews(pygame.Surface((800, 400)))
        self.assertEqual([(call.args[1], call.kwargs.get("dashed", False)) for call in draw.call_args_list],
                         [(self.base, False), (target, True), (target, True)])
        drawn = []
        for dashed in (False, True):
            surface = pygame.Surface((800, 400))
            screen.draw_air_range(surface, {"center": (400, 200)}, 100, MOVE_TARGET_COLOR, dashed=dashed)
            drawn.append(pygame.mask.from_threshold(surface, MOVE_TARGET_COLOR, (1, 1, 1)).count())
        self.assertGreater(drawn[1], 0)
        self.assertLess(drawn[1], drawn[0])

    def test_orders_show_the_last_stop_and_every_arrow(self):
        screen = self.screen()
        self.assertTrue(self.move(self.stops[2]))
        summary = screen._order_summary(0, self.wing)[0]
        self.assertIn("P4", summary)
        self.assertIn("3t", summary)
        self.game.is_unit_selected = lambda unit: unit is self.wing
        self.game.carried_aircraft_positions = {}
        with patch.object(order_arrows, "draw_split_movement_path") as path:
            screen._draw_selected_order_paths(None, [(self.wing, self.base)], (255, 255, 255))
        self.assertEqual(path.call_args.args[3:5], ([2, 3, 4], 1))


class QueuedFlightMapTests(QueuedFlightFixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app_harness.boot()

    def test_the_map_hides_later_stops_while_the_turn_plays(self):
        self.set_up_flights()
        game = runtime_map()
        base = game.world.id_to_province[1]
        fighter = base["units"][0]
        fighter["order"] = {"type": "AIR_REPOSITION", "base_id": 1, "target_id": 2, "route": [1, 2]}
        game.secondary_mode = "UNITS"
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        for viewing, expected in ((False, [2, 1, 2]), (True, [2])):
            game.session.viewing_ai_moves = viewing
            game._presentation_cache_revision += 1
            with patch.object(order_arrows, "draw_split_movement_path") as path:
                map_renderer.draw_map_screen(game, surface)
            self.assertEqual(path.call_args.args[3], expected)

    def test_the_automation_clear_button_removes_the_flight_arrow(self):
        self.set_up_flights()
        game = runtime_map()
        fighter = game.world.id_to_province[1]["units"][0]
        fighter["order"] = {"type": "AIR_REPOSITION", "base_id": 1, "target_id": 2, "route": [1]}
        game.secondary_mode = "UNITS"
        game.session.viewing_ai_moves = False
        game._presentation_cache_revision += 1
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        screen = automation_screen.Automation_Screen(game)
        with patch.object(order_arrows, "draw_split_movement_path") as path:
            map_renderer.draw_map_screen(game, surface)
            path.assert_called_once()
            with patch.object(automation_screen, "ask_yes_no", side_effect=lambda _title, _text, answer: answer(True)):
                screen.confirm_then(automation_screen.clear_player_movement, "Fixture question")
            self.assertEqual(fighter["order"], IDLE)
            path.reset_mock()
            map_renderer.draw_map_screen(game, surface)
            path.assert_not_called()

    def test_the_automate_movement_button_shows_the_new_orders(self):
        self.set_up_flights()
        game = runtime_map()
        fighter = game.world.id_to_province[1]["units"][0]
        fighter["order"] = dict(IDLE)
        game.secondary_mode = "UNITS"
        game._presentation_cache_revision += 1
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        screen = automation_screen.Automation_Screen(game)

        def give_order(_context, *, countries):
            self.assertEqual(countries, ["A"])
            fighter["order"] = {"type": "AIR_ATTACK", "base_id": 1, "target_id": 2}

        with patch.object(order_arrows, "draw_split_movement_path") as path:
            map_renderer.draw_map_screen(game, surface)
            path.assert_not_called()
            with patch.object(automation_screen, "ask_yes_no", side_effect=lambda _title, _text, answer: answer(True)), \
                    patch.object(automation_logic.ai_movement, "process_ai_unit_orders", side_effect=give_order):
                screen.confirm_then(automation_screen.automate_player_movement, "Fixture question")
            map_renderer.draw_map_screen(game, surface)
            path.assert_called_once()

    def test_a_queued_flight_survives_save_and_load(self):
        self.set_up_flights()
        game, fighter, _rocket = patrol_world()
        for pid, x in ((3, 40), (4, 60)):
            tile(game, pid, x)
        game.world.raw_json_data = {p["json_key"]: dict(p) for p in game.world.map_data.values()}
        fighter["order"] = {"type": "AIR_REPOSITION", "base_id": 1, "target_id": 3, "route": [4]}
        game.show_feedback = Mock()
        with tempfile.TemporaryDirectory() as directory, patch.object(c, "SAVES_DIR", directory):
            asyncio.run(save_map.save_map_data(game, "queued-flight"))
            loaded = Map(load_path=os.path.join(directory, "queued-flight"), skip_initial_income=True)
        base = loaded.world.id_to_province[1]
        restored = next(unit for unit in base["units"] if unit["unit_id"] == fighter["unit_id"])
        self.assertEqual(restored["order"], fighter["order"])
        self.assertEqual(queries.canonical_air_order(loaded, restored, base, restored["order"]), fighter["order"])


if __name__ == "__main__":
    unittest.main()
