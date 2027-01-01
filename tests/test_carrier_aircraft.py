"""Aircraft aboard carriers: landing, launching, capacity, losses, and authoritative orders."""

import asyncio
from copy import deepcopy
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import pygame

from data import constants as c, queries
from data.multiplayer.realtime.session import MapRealtimeDriver, RealtimeError, collect_map_commands
from data.session_state import MAP_EDITOR
from map_logic.actions import unit_actions
from map_logic.system32 import air_processor, combat_processor, combat_rules, movement_processor
from screens.game import map_input
from tests.air_fixtures import TransportFixture, make_runtime_save, runtime_map, tile, wing
from tests.test_air_transport import move_intents
from tests.tournament_fixtures import fast_tournament_crypto
from ui.panels import sidebar_info
from ui.rendering import map_renderer, order_arrows, overlay_renderer, unit_boxes, unit_render_index

CARRIER = "Fixture Carrier I"
CAPACITY = 2


def add_carrier_type():
    """Add a ship type with controlled capacity to the active fixture library and its file."""
    library = queries.get_unit_library()
    library[CARRIER] = {"health": 900, "attack": 100, "defense": 10, "speed": 1,
                        "cost_materials": 500, "cost_manpower": 30, "cost_fuel": 20,
                        "production_time": 2, "naval_unit": True, "aircraft_capacity": CAPACITY}
    with open(c.UNIT_DATA_PATH, "w", encoding="utf-8") as handle:
        json.dump(library, handle)


class CarrierFixture(TransportFixture):
    def set_up_carrier(self):
        self.set_up_transport()
        add_carrier_type()
        self.sea = tile(self.game, 3, 40, water=True)
        self.far_sea = tile(self.game, 4, 60, water=True)
        self.enemy = tile(self.game, 5, 90, owner="B")
        self.sea["neighbors"], self.far_sea["neighbors"] = [4], [3]
        queries.build_air_geometry(self.game)
        self.ship = wing(self.sea, CARRIER)
        self.bomber = wing(self.base, "Monoplane Bomber I")

    def aboard(self, name="Monoplane Bomber I", ship=None):
        """Place a new aircraft directly on a ship."""
        plane = queries.create_unit_dict(name, "A", queries.get_unit_library())
        queries.ensure_unit_ids({"fixture": {"units": [plane]}})
        (ship or self.ship).setdefault("carrier_aircraft", []).append(plane)
        return plane

    def fly(self, plane, base, destination, mission=None):
        plane["order"] = queries.air_move_order(self.game, plane, base, destination, mission)

    def resolve_air(self):
        air_processor.process_air_orders(self.game)


class CarrierRuleTests(CarrierFixture, unittest.TestCase):
    def setUp(self):
        self.set_up_carrier()

    def test_aircraft_lands_before_the_carrier_sails_with_it(self):
        self.fly(self.bomber, self.base, self.sea)
        self.assertEqual(self.bomber["order"]["carrier_id"], self.ship["unit_id"])
        self.ship["order"] = {"type": "MOVE", "path": [self.far_sea["id"]]}
        self.resolve_air()
        self.assertNotIn(self.bomber, self.base["units"])
        self.assertIs(self.ship["carrier_aircraft"][0], self.bomber)
        movement_processor.process_movement(self.game)
        self.assertEqual(self.far_sea["units"], [self.ship])
        self.assertEqual(queries.air_unit_mission(self.bomber), "NONE")

    def test_planning_counts_landed_departing_and_incoming_aircraft(self):
        staying, leaving = self.aboard(), self.aboard()
        with self.assertRaisesRegex(ValueError, "space"):
            self.fly(self.bomber, self.base, self.sea)
        self.fly(leaving, self.sea, self.base)
        self.fly(self.bomber, self.base, self.sea)
        late = wing(self.base)
        with self.assertRaisesRegex(ValueError, "space"):
            self.fly(late, self.base, self.sea)
        self.resolve_air()
        self.assertEqual(self.ship["carrier_aircraft"], [staying, self.bomber])
        self.assertIn(leaving, self.base["units"])

    def test_group_move_counts_the_choices_of_the_same_group(self):
        group = [(self.bomber, self.base), *((wing(self.base), self.base) for _ in range(CAPACITY - 1))]
        choices = queries.plan_unit_move_orders(self.game, group, self.sea)
        self.assertEqual(len(choices), CAPACITY)
        with self.assertRaisesRegex(ValueError, "space"):
            queries.plan_unit_move_orders(self.game, [*group, (wing(self.base), self.base)], self.sea)

    def test_resolution_keeps_excess_aircraft_at_their_bases(self):
        planes = [self.bomber, *(wing(self.base) for _ in range(CAPACITY))]
        for plane in planes:
            plane["order"] = queries.canonical_air_order(self.game, plane, self.base, {
                "type": "AIR_REPOSITION", "target_id": self.sea["id"], "carrier_id": self.ship["unit_id"]})
        self.resolve_air()
        self.assertEqual(self.ship["carrier_aircraft"], planes[:CAPACITY])
        self.assertIn(planes[CAPACITY], self.base["units"])
        self.assertEqual(queries.air_unit_mission(planes[CAPACITY]), "NONE")

    def test_full_carriers_can_exchange_aircraft(self):
        other = wing(self.far_sea, CARRIER)
        first = [self.aboard() for _ in range(CAPACITY)]
        second = [self.aboard(ship=other) for _ in range(CAPACITY)]
        first[0]["order"] = {"type": "AIR_REPOSITION", "base_id": 3, "target_id": 4, "carrier_id": other["unit_id"]}
        second[0]["order"] = {"type": "AIR_REPOSITION", "base_id": 4, "target_id": 3, "carrier_id": self.ship["unit_id"]}
        self.resolve_air()
        self.assertEqual(self.ship["carrier_aircraft"], [first[1], second[0]])
        self.assertEqual(other["carrier_aircraft"], [second[1], first[0]])

    def test_an_aircraft_refused_elsewhere_keeps_its_space(self):
        other = wing(self.far_sea, CARRIER)
        stuck, _staying = self.aboard(), self.aboard()
        for _ in range(CAPACITY):
            self.aboard(ship=other)
        stuck["order"] = {"type": "AIR_REPOSITION", "base_id": 3, "target_id": 4, "carrier_id": other["unit_id"]}
        self.bomber["order"] = {"type": "AIR_REPOSITION", "base_id": 1, "target_id": 3, "carrier_id": self.ship["unit_id"]}
        self.resolve_air()
        self.assertEqual(len(self.ship["carrier_aircraft"]), CAPACITY)
        self.assertIn(stuck, self.ship["carrier_aircraft"])
        self.assertIn(self.bomber, self.base["units"])

    def test_only_your_reusable_aircraft_can_land_on_your_carrier(self):
        missile = wing(self.base, "V2 Rocket I")
        with self.assertRaises(ValueError):
            self.fly(missile, self.base, self.sea)
        with self.assertRaises(ValueError):
            queries.canonical_air_order(self.game, missile, self.base, {
                "type": "AIR_REPOSITION", "target_id": 3, "carrier_id": self.ship["unit_id"]})
        self.ship["owner"] = "C"
        self.game.world.nation_data["A"]["at_war_with"] = self.game.world.nation_data["C"]["at_war_with"] = ["B"]
        with self.assertRaisesRegex(ValueError, "your aircraft carriers"):
            self.fly(self.bomber, self.base, self.sea)
        self.ship.update(owner="A", type="Battleship I")
        with self.assertRaisesRegex(ValueError, "your aircraft carriers"):
            self.fly(self.bomber, self.base, self.sea)

    def test_puppet_aircraft_refused_by_a_master_carrier_get_their_own_message(self):
        countries = self.game.world.nation_data
        countries["A"]["puppets"] = ["C"]
        countries["C"].update(master="A", puppet_type=c.PUPPET_TYPE_INTEGRATED)
        countries["A"]["at_war_with"] = countries["C"]["at_war_with"] = ["B"]
        for puppet_unit, master_unit in ((self.bomber, self.ship), (self.ship, self.bomber)):
            with self.subTest(puppet_unit=puppet_unit["type"]):
                master_unit["owner"] = "A"
                master_unit.pop("puppet_commander", None)
                puppet_unit.update(owner="C", puppet_commander="A")
                with self.assertRaisesRegex(ValueError, "their own country"):
                    self.fly(self.bomber, self.base, self.sea, "CARRIER")
        # The player does not command this carrier, so the message must not reveal it.
        self.ship.pop("puppet_commander")
        with self.assertRaisesRegex(ValueError, "your aircraft carriers"):
            self.fly(self.bomber, self.base, self.sea, "CARRIER")

    def test_docked_carrier_loads_and_unloads_at_its_port(self):
        self.sea["units"].remove(self.ship)
        self.base["units"].append(self.ship)
        self.fly(self.bomber, self.base, self.base, "MOVE")
        self.assertNotIn("carrier_id", self.bomber["order"])
        self.fly(self.bomber, self.base, self.base, "CARRIER")
        self.resolve_air()
        self.assertIs(queries.aircraft_carrier_of(self.bomber, self.base), self.ship)
        self.fly(self.bomber, self.base, self.base, "CARRIER")
        self.assertNotIn("carrier_id", self.bomber["order"])
        self.resolve_air()
        self.assertIsNone(queries.aircraft_carrier_of(self.bomber, self.base))
        self.assertIn(self.bomber, self.base["units"])

    def test_aboard_aircraft_strike_from_a_contested_tile_and_return(self):
        plane = self.aboard()
        intruder = wing(self.sea, "Battleship I", "B")
        self.assertTrue(queries.is_country_in_combat_here("A", self.sea, self.game.world.nation_data))
        self.fly(plane, self.sea, self.sea)
        self.assertEqual(plane["order"]["type"], "AIR_ATTACK")
        self.resolve_air()
        self.assertLess(intruder["health"], intruder["max_health"])
        self.assertIn(plane, self.ship["carrier_aircraft"])
        self.fly(plane, self.sea, self.base)
        self.resolve_air()
        self.assertIn(plane, self.base["units"])

    def test_patrol_covers_the_start_tile_then_follows_the_carrier(self):
        fighter = self.aboard("Monoplane Fighter I")
        fighter["order"] = queries.canonical_air_order(self.game, fighter, self.sea, {"type": "AIR_PATROL"})
        raider = wing(self.enemy, "Monoplane Bomber I", "B", {"type": "AIR_ATTACK", "target_id": self.base["id"]})
        self.ship["order"] = {"type": "MOVE", "path": [self.far_sea["id"]]}
        self.resolve_air()
        self.assertLess(raider["health"], raider["max_health"])
        movement_processor.process_movement(self.game)
        health = raider["health"]
        raider["order"] = {"type": "AIR_ATTACK", "base_id": 5, "target_id": self.base["id"]}
        self.resolve_air()
        self.assertEqual(fighter["order"]["type"], "AIR_PATROL")
        self.assertEqual(fighter["order"]["base_id"], self.far_sea["id"])
        self.assertLess(raider["health"], health)

    def test_carrier_damage_and_combat_ignore_the_aircraft_aboard(self):
        strength = queries.calculate_unit_strength(self.ship)
        plane = self.aboard()
        enemy = wing(self.sea, "Battleship I", "B")
        self.assertEqual(queries.calculate_unit_strength(self.ship), strength)
        battle = combat_rules.build_battle([self.sea["units"]], self.game.world.nation_data)
        fighters = {id(unit) for exchange in combat_rules.exchange(battle, self.game.world.nation_data) for unit in exchange[0]}
        self.assertNotIn(id(plane), fighters)
        queries.apply_unit_health_loss(self.ship, self.ship["health"] / 2, sources=[(enemy, 1)])
        self.assertEqual(plane["health"], plane["max_health"])

    def test_sunk_carrier_loses_the_aircraft_aboard(self):
        plane = self.aboard()
        self.ship["health"] = 1
        wing(self.sea, "Battleship I", "B")
        combat_processor.process_combat(self.game)
        remaining = [unit for province in self.game.world.map_data.values()
                     for unit in queries.units_with_air_cargo(province["units"])]
        self.assertFalse(any(unit is self.ship or unit is plane for unit in remaining))

    def test_carrier_sunk_by_air_loses_returning_aircraft_but_not_departing_or_arriving_ones(self):
        striker, leaving = self.aboard(), self.aboard()
        self.ship["health"] = 1
        self.fly(striker, self.sea, self.enemy)
        self.fly(leaving, self.sea, self.base)
        self.fly(self.bomber, self.base, self.sea)
        wing(self.enemy, "Monoplane Bomber I", "B", {"type": "AIR_ATTACK", "target_id": self.sea["id"]})
        self.resolve_air()
        self.assertNotIn(self.ship, self.sea["units"])
        self.assertIn(leaving, self.base["units"])
        self.assertIn(self.bomber, self.base["units"])
        self.assertFalse(any(unit is striker for province in self.game.world.map_data.values() for unit in province["units"]))

    def test_aircraft_shot_down_on_a_mission_leaves_the_carrier(self):
        plane = self.aboard()
        plane["health"] = 1
        wing(self.enemy, "Monoplane Fighter I", "B", {"type": "AIR_PATROL"})
        self.fly(plane, self.sea, self.enemy)
        self.resolve_air()
        self.assertEqual(self.ship["carrier_aircraft"], [])

    def test_aircraft_aboard_survive_a_port_battle_that_destroys_based_aircraft(self):
        self.sea["units"].remove(self.ship)
        self.base["units"].append(self.ship)
        plane = self.aboard()
        wing(self.base, "Fixture Cargo", "B")
        self.resolve_air()
        self.assertEqual(self.bomber["health"], 0)
        self.assertEqual(plane["health"], plane["max_health"])
        self.assertTrue(queries.air_unit_can_launch(self.game, plane, self.base))

    def test_maintenance_waits_until_aircraft_unload(self):
        plane = self.aboard()
        plane["health"] /= 2
        self.base["is_coastal"] = True
        self.game.world.nation_data["A"]["research"]["trucks"] = 1
        self.sea["units"].remove(self.ship)
        self.base["units"].append(self.ship)
        for unit, order in ((self.ship, {"type": "DISBAND"}), (self.ship, {"type": "CONVERT", "to": "Truck"}),
                            (plane, {"type": "DISBAND"}), (plane, {"type": "REPAIR"}),
                            (plane, {"type": "CONVERT", "to": "Convoy"})):
            with self.subTest(unit=unit["type"], order=order), self.assertRaisesRegex(ValueError, "(?i)unload"):
                unit_actions.apply_action(self.game, "A", self.base, unit, order)

    def test_boarding_cancels_a_carrier_disband_or_pack_in_progress(self):
        for order in ({"type": "DISBAND", "turns_left": 1}, {"type": "CONVERT", "to": "Truck", "turns_left": 1}):
            with self.subTest(order=order):
                self.ship["order"] = order
                self.ship["carrier_aircraft"] = []
                with self.assertRaisesRegex(ValueError, "space"):
                    self.fly(self.bomber, self.base, self.sea)
                self.aboard()
                movement_processor.process_unit_maintenance_orders(self.game)
                self.assertIn(self.ship, self.sea["units"])
                self.assertEqual(self.ship["type"], CARRIER)
                self.assertFalse(self.ship["order"].get("path"))

    def test_loaded_transport_drops_from_the_sea_and_bounced_troops_embark(self):
        self.load()
        self.fly(self.plane, self.base, self.sea)
        self.resolve_air()
        self.assertEqual(self.ship["carrier_aircraft"], [self.plane])
        missions = queries.available_air_missions(self.game, self.plane, self.sea)
        self.assertIn("AIR_DROP", missions)
        self.assertNotIn("TRANSPORT", missions)
        with self.assertRaises(ValueError):
            queries.set_air_cargo(self.game, "A", self.plane, self.sea, [])
        shore = tile(self.game, 6, 55, owner="B")
        queries.build_air_geometry(self.game)
        self.fly(self.plane, self.sea, shore)
        self.resolve_air()
        self.assertIn(self.cargo, shore["units"])
        self.assertEqual(self.cargo["_previous_province_id"], self.sea["id"])
        self.assertIn(self.plane, self.ship["carrier_aircraft"])
        shore["units"].remove(self.cargo)
        self.sea["units"].append(self.cargo)
        movement_processor.process_beached_units(self.game)
        self.assertTrue(self.cargo["type"].startswith("Convoy"))

    def test_aircraft_aboard_are_army_members_and_change_owner_with_the_carrier(self):
        plane = self.aboard()
        countries, provinces = self.game.world.nation_data, self.game.world.map_data
        self.assertIn(plane["unit_id"], queries.get_unassigned_army("A", countries, provinces)["unit_ids"])
        plane["order"] = queries.canonical_air_order(self.game, plane, self.sea, {"type": "AIR_PATROL"})
        self.game.queue_editor_visual_refresh = Mock()
        with patch.object(self.game.session, "mode", MAP_EDITOR):
            self.assertEqual(queries.transfer_editor_units(self.game, [self.ship], "C"), 1)
        self.assertEqual(plane["owner"], "C")
        self.assertEqual(plane["order"], {})

    def test_foreign_viewers_see_aircraft_aboard_without_orders(self):
        plane = self.aboard()
        self.fly(plane, self.sea, self.base)
        self.game.world.scenario_settings["fog_of_war"] = False
        snapshot = queries.build_save_dict(self.game)
        projected = queries.player_snapshot_projection(self.game, snapshot, "B")
        foreign, = projected["provinces"][self.sea["json_key"]]["units"][0]["carrier_aircraft"]
        self.assertEqual((foreign["unit_id"], foreign["health"]), (plane["unit_id"], plane["health"]))
        self.assertNotIn("order", foreign)
        own = queries.player_snapshot_projection(self.game, snapshot, "A")
        self.assertEqual(own["provinces"][self.sea["json_key"]]["units"][0]["carrier_aircraft"], [plane])


@fast_tournament_crypto()
class CarrierMultiplayerTests(CarrierFixture, unittest.TestCase):
    def setUp(self):
        self.set_up_carrier()

    def client(self):
        """A client draft that launches one aircraft and lands another in its place."""
        launching, _staying = self.aboard(), self.aboard()
        client = deepcopy(self.game)
        provinces = client.world.id_to_province
        base, sea = provinces[self.base["id"]], provinces[self.sea["id"]]
        plane = next(unit for unit in base["units"] if unit["unit_id"] == self.bomber["unit_id"])
        departing = sea["units"][0]["carrier_aircraft"][0]
        departing["order"] = queries.air_move_order(client, departing, sea, base)
        plane["order"] = queries.air_move_order(client, plane, base, sea)
        plane["health"] = departing["health"] = 1
        return client, launching

    def commands(self, client):
        return [command for command in collect_map_commands(client, "A")
                if command["type"] in ("air_transport", "unit_order")]

    def assert_resolved(self, launching):
        self.resolve_air()
        self.assertIn(launching, self.base["units"])
        self.assertIn(self.bomber, self.ship["carrier_aircraft"])
        for plane in (launching, self.bomber):
            self.assertEqual(plane["health"], plane["max_health"])

    def test_realtime_accepts_a_departure_and_landing_and_keeps_host_health(self):
        client, launching = self.client()
        driver = MapRealtimeDriver(self.game)
        canonical = driver.validate_draft("A", self.commands(client))
        with patch("map_logic.system32.turn_processor.prepare_turn", new=AsyncMock()), \
                patch("map_logic.system32.turn_processor.resolve_turn_logic", new=AsyncMock()):
            driver.process_turn({"A": canonical})
        self.assert_resolved(launching)

    def test_realtime_rejects_unauthorized_malformed_or_stale_landings(self):
        client, _launching = self.client()
        commands = self.commands(client)
        driver = MapRealtimeDriver(self.game)
        foreign = wing(self.sea, CARRIER, "B")
        for changes in ({"carrier_id": foreign["unit_id"]}, {"carrier_id": "missing"}, {"carrier_id": 7},
                        {"carrier_id": [1]}, {"base_id": self.far_sea["id"]}, {"target_id": self.far_sea["id"]}):
            bad = deepcopy(commands)
            next(command for command in bad if command.get("unit_id") == self.bomber["unit_id"])["order"].update(changes)
            with self.subTest(changes=changes), self.assertRaises(RealtimeError):
                driver.validate_draft("A", bad)
        with self.assertRaises(RealtimeError):
            driver.validate_draft("B", commands)
        self.sea["units"].remove(self.ship)
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", commands)

    def test_overbooked_network_orders_cannot_exceed_the_capacity(self):
        for _ in range(CAPACITY):
            self.aboard()
        command = {"type": "unit_order", "province_id": self.base["id"], "unit_id": self.bomber["unit_id"],
                   "order": {"type": "AIR_REPOSITION", "target_id": self.sea["id"], "carrier_id": self.ship["unit_id"]}}
        canonical, = MapRealtimeDriver(self.game).validate_draft("A", [command])
        self.bomber["order"] = canonical["order"]
        self.resolve_air()
        self.assertEqual(len(self.ship["carrier_aircraft"]), CAPACITY)
        self.assertIn(self.bomber, self.base["units"])

    def test_tournament_move_launches_and_lands_and_keeps_host_health(self):
        client, launching = self.client()
        self.assertEqual(self.import_client(client)["loaded"], 1)
        self.assert_resolved(launching)

    def test_tournament_rejects_a_landing_on_a_foreign_carrier(self):
        client, _launching = self.client()
        foreign = wing(self.sea, CARRIER, "B")

        def edit(data):
            command = next(command for command in move_intents(data, "unit_order")
                           if command["unit_id"] == self.bomber["unit_id"])
            command["order"]["carrier_id"] = foreign["unit_id"]

        before = deepcopy(self.game.world.map_data)
        self.assertEqual(self.import_client(client, edit)["rejected"], 1)
        self.assertEqual(self.game.world.map_data, before)


class CarrierSaveTests(CarrierFixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests import app_harness
        app_harness.boot()

    def test_aircraft_aboard_and_their_patrol_survive_save_and_load(self):
        self.set_up_carrier()
        with tempfile.TemporaryDirectory() as directory:
            game, _, _, _ = make_runtime_save(directory)
            port = game.world.id_to_province[1]
            ship = wing(port, CARRIER)
            fighter = self.aboard("Monoplane Fighter I", ship)
            fighter["health"] /= 2
            fighter["order"] = queries.canonical_air_order(game, fighter, port, {"type": "AIR_PATROL"})
            from data.map import save_map
            from screens.game.map import Map
            with patch.object(c, "SAVES_DIR", directory):
                asyncio.run(save_map.save_map_data(game, "carrier"))
            loaded = Map(load_path=os.path.join(directory, "carrier"), skip_initial_income=True)
        restored = next(unit for unit in loaded.world.id_to_province[1]["units"] if unit["unit_id"] == ship["unit_id"])
        plane, = restored["carrier_aircraft"]
        self.assertEqual((plane["unit_id"], plane["health"], plane["order"]),
                         (fighter["unit_id"], fighter["health"], fighter["order"]))


class CarrierInterfaceTests(CarrierFixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests import app_harness
        _controller, cls.surface = app_harness.boot()

    def setUp(self):
        from screens.game.orders import Orders_Screen
        self.set_up_transport()
        add_carrier_type()
        self.game = runtime_map()
        self.game.session.selection_mode = False
        self.port = self.game.world.id_to_province[1]
        self.port["units"].clear()
        self.sea = tile(self.game, 40, 40, water=True)
        queries.build_air_geometry(self.game)
        self.ship = wing(self.sea, CARRIER)
        self.plane = self.aboard()
        self.orders = Orders_Screen()

    def open_orders(self, *selected, province=None):
        self.game.select_map_units(selected)
        self.orders.start_with_province(province or self.sea, self.game)

    def dock(self):
        self.sea["units"].remove(self.ship)
        self.port["units"].append(self.ship)

    def choose_mission(self, plane, base, mission):
        """Use the real popup opened from the aircraft's own row."""
        from ui.navigation import modal_stack
        self.orders.open_air_mission_select(queries.units_with_carrier_aircraft(base["units"]).index(plane), base)
        wrapper = modal_stack.active()
        try:
            index = next(i for i, choice in enumerate(wrapper.screen.choices) if choice[0] == mission)
            button = wrapper.screen.elements[index]
            self.assertFalse(button.disabled)
            button.callback()
            wrapper.update()
        finally:
            if modal_stack.active() is wrapper:
                modal_stack.pop()

    def test_selecting_a_carrier_lists_its_aircraft_below_it_with_commands(self):
        escort = wing(self.sea, CARRIER)
        self.open_orders(self.ship, escort)
        self.assertEqual([row[1] for row in self.orders._roster_rows], [self.ship, self.plane, escort])
        self.assertIn(id(self.plane), self.orders._command_unit_ids)
        self.assertFalse(self.game.is_unit_selected(self.plane))
        self.orders.draw(self.surface)

    def test_menu_launches_an_aircraft_and_clear_all_orders_cancels_it(self):
        self.open_orders(self.ship)
        self.choose_mission(self.plane, self.sea, "MOVE")
        self.orders.set_air_target(self.port)
        self.assertEqual(self.plane["order"]["target_id"], self.port["id"])
        self.open_orders(self.plane)
        self.orders.clear_all_orders()
        self.assertEqual(queries.air_unit_mission(self.plane), "NONE")

    def test_carrier_mission_lands_an_aircraft_and_the_group_respects_the_capacity(self):
        planes = [wing(self.port) for _ in range(CAPACITY)]
        self.open_orders(*planes, province=self.port)
        self.choose_mission(planes[0], self.port, "CARRIER")
        self.assertEqual(self.orders._air_target_mission, "CARRIER")
        self.orders.set_air_target(self.sea)
        self.assertEqual(planes[0]["order"]["carrier_id"], self.ship["unit_id"])
        self.choose_mission(planes[1], self.port, "CARRIER")
        self.orders.set_air_target(self.sea)
        self.assertEqual(queries.air_unit_mission(planes[1]), "NONE")

    def click_target(self, mission, stack, button):
        """Click a map point where a unit icon covers the port tile, and return the aircraft's order."""
        plane = wing(self.port)
        self.open_orders(plane, province=self.port)
        self.choose_mission(plane, self.port, mission)
        position = next((x, y) for x in range(0, c.SCREEN_WIDTH, 20) for y in range(0, c.SCREEN_HEIGHT, 20)
                        if not self.orders.panel_rect.collidepoint(x, y)
                        and not map_input.map_ui_bar_at_position(self.game, (x, y)))
        self.game.unit_hover_hitboxes = [dict(stack, rect=pygame.Rect(position, (1, 1)))]
        with patch.object(queries, "get_clicked_province", return_value=self.port):
            for kind in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                self.orders.handle_events([pygame.event.Event(kind, pos=position, button=button)])
        return plane.get("order") or {}

    def test_carrier_target_click_on_a_unit_icon_selects_the_tile_of_that_unit(self):
        self.ship["carrier_aircraft"] = []
        icon = {"province": self.sea, "units": [self.ship]}
        for button in (1, 3):
            with self.subTest(button=button):
                self.assertEqual(self.click_target("CARRIER", icon, button).get("carrier_id"), self.ship["unit_id"])

    def test_target_click_uses_the_tile_for_other_missions_and_merged_markers(self):
        self.ship["carrier_aircraft"] = []
        icon = {"province": self.sea, "units": [self.ship]}
        self.assertEqual(self.click_target("MOVE", icon, 1).get("target_id"), self.port["id"])
        merged = {"province": self.sea, "units": [self.ship, wing(self.port)]}
        self.assertNotIn("carrier_id", self.click_target("CARRIER", merged, 1))

    def test_landing_shows_the_carrier_icon_in_orders_and_on_the_map(self):
        plane, transport = wing(self.port), wing(self.port, "Monoplane Transport I")
        transport["air_cargo"] = [queries.create_unit_dict("Fixture Cargo", "A", queries.get_unit_library())]
        self.ship["carrier_aircraft"] = []
        self.assertEqual(queries.air_unit_mission_icon(transport), "TRANSPORT")
        for unit in (plane, transport):
            with self.subTest(unit=unit["type"]):
                # The usual move click also lands on a carrier.
                self.fly(unit, self.port, self.sea)
                self.assertEqual(queries.air_unit_mission(unit), "MOVE")
                self.assertEqual(queries.air_unit_mission_icon(unit), "CARRIER")
                self.assertEqual(queries.unit_map_stack_key(unit), ("AIR", "CARRIER"))
        self.fly(plane, self.port, self.port, "MOVE")
        self.assertEqual(queries.air_unit_mission_icon(plane), "MOVE")

    def test_carrier_mission_unloads_in_port_without_a_target(self):
        self.dock()
        self.open_orders(self.ship, province=self.port)
        self.choose_mission(self.plane, self.port, "CARRIER")
        self.assertIsNone(self.orders.bombarding_unit_index)
        air_processor.process_air_orders(self.game)
        self.assertIn(self.plane, self.port["units"])
        self.assertFalse(self.ship.get("carrier_aircraft"))

    def test_loaded_carrier_and_aircraft_aboard_cannot_be_disbanded(self):
        self.dock()
        self.open_orders(self.ship, province=self.port)
        for index, unit in enumerate((self.ship, self.plane)):
            with self.subTest(unit=unit["type"]):
                self.orders.disband_unit(index, self.port)
                self.assertNotEqual((unit.get("order") or {}).get("type"), "DISBAND")
        self.assertEqual(self.orders._batch_command_candidates("DISBAND"), [])

    def test_select_all_includes_aircraft_aboard(self):
        self.open_orders(self.ship)
        self.orders.select_unit("ALL")
        self.assertTrue(self.game.is_unit_selected(self.plane))

    def test_details_show_the_aircraft_aboard(self):
        self.open_orders(self.ship)
        key, unit, province, _index = self.orders._roster_rows[0]
        self.assertIn(f"Aircraft aboard: 1 / {CAPACITY}",
                      self.orders._unit_portrait_tooltip_lines(key, unit, province))
        sidebar_info.prepare_unit_roster(self.game, self.sea)
        _combat, _battle, rows = self.game._unit_roster_cache[self.sea["id"]]
        self.assertEqual([kind for kind, _name, _health in rows[id(self.ship)]["carried"]], ["Aircraft"])

    def test_research_describes_the_capacity(self):
        requirement = queries.get_unit_research_requirement(CARRIER, context=self.game)
        text = " ".join(queries.get_tech_unlocks(*requirement, context=self.game))
        self.assertIn(f"Holds {CAPACITY} aircraft", text)

    def drawn_aircraft(self):
        """Return the aircraft boxes and mission icons drawn beside the carriers' map box."""
        self.game.camera.zoom = c.MAX_CAMERA_ZOOM
        self.game.unit_stack_hitboxes = []
        self.game._presentation_cache_revision += 1
        with patch.object(unit_boxes, "unit_box", wraps=unit_boxes.unit_box) as boxes, \
                patch.object(unit_boxes, "draw_stack_badge", wraps=unit_boxes.draw_stack_badge) as badges:
            overlay_renderer.draw_unit_icon(self.game, self.surface, 200, 200, self.sea)
        # The first box and badge belong to the ship itself.
        self.assertEqual(boxes.call_args_list[0].args[0], CARRIER)
        colors = {tuple(call.args[1]) for call in boxes.call_args_list}
        self.assertEqual(colors, {tuple(self.game.country_colors["A"])})
        return ([(call.args[0], call.args[2]) for call in boxes.call_args_list[1:]],
                [call.args[2] for call in badges.call_args_list[1:]], [call.args[1] for call in badges.call_args_list])

    def test_map_shows_each_aircraft_and_its_mission_beside_the_carrier(self):
        fighter = self.aboard("Monoplane Fighter I")
        fighter["order"] = queries.canonical_air_order(self.game, fighter, self.sea, {"type": "AIR_PATROL"})
        boxes, missions, (ship, top, bottom) = self.drawn_aircraft()
        self.assertEqual(boxes, [(self.plane["type"], None), (fighter["type"], None)])
        self.assertEqual(missions, [None, c.AIR_MISSION_ICONS[fighter["order"]["priority"]]])
        self.assertLessEqual(ship.right, min(top.left, bottom.left))
        self.assertLessEqual(top.bottom, bottom.top)
        self.game.session.player_country = "B"
        self.assertEqual(self.drawn_aircraft()[:2], (boxes, [None, None]))

    def test_map_shows_no_aircraft_beside_an_empty_carrier(self):
        self.ship["carrier_aircraft"] = []
        self.assertEqual(self.drawn_aircraft()[:2], ([], []))

    def test_map_gives_each_aircraft_of_a_fleet_its_own_box(self):
        other = wing(self.sea, CARRIER)
        aircraft = [self.plane, self.aboard(ship=other), self.aboard(ship=other)]
        self.assertEqual(self.drawn_aircraft()[0], [(plane["type"], None) for plane in aircraft])
        self.assertEqual([stack["units"] for stack in self.game.unit_stack_hitboxes if stack["units"][0] in aircraft],
                         [[plane] for plane in aircraft])

    def test_stacked_carriers_keep_their_aircraft_columns_apart(self):
        other = wing(self.sea, CARRIER)
        for _index in range(4):
            self.aboard()
            self.aboard(ship=other)
        self.game.select_map_units([other])
        self.drawn_aircraft()
        rects = [stack["rect"] for stack in self.game.unit_stack_hitboxes]
        self.assertEqual(len(rects), 11)
        self.assertTrue(all(rect.collidelist(rects[index + 1:]) == -1 for index, rect in enumerate(rects)))

    def drag(self, handler, start, end):
        """Send a real left-button press, move, and release to one map handler."""
        for kind, position, button in ((pygame.MOUSEBUTTONDOWN, start, {"button": 1}), (pygame.MOUSEMOTION, end, {}),
                                       (pygame.MOUSEBUTTONUP, end, {"button": 1})):
            handler(pygame.event.Event(kind, pos=position, **button))

    def test_clicking_an_aircraft_box_selects_only_that_aircraft(self):
        other = self.aboard("Monoplane Fighter I")
        self.game.secondary_mode = "UNITS"
        self.enterContext(patch.object(self.game, "change_state"))
        self.orders.start_with_province(self.sea, self.game)
        for name, handler in (("map", lambda event: map_input._handle_map_unit_selection(self.game, event, False)),
                              ("orders", lambda event: self.orders._handle_map_selection_event(event, False))):
            for plane in (self.plane, other):
                with self.subTest(screen=name, plane=plane["type"]):
                    self.game.clear_map_unit_selection()
                    self.drawn_aircraft()
                    box = next(stack["rect"] for stack in self.game.unit_stack_hitboxes if stack["units"] == [plane])
                    self.drag(handler, box.center, box.center)
                    self.assertEqual(self.game.selected_unit_records(), [(plane, self.sea)])

    def test_dragging_over_a_loaded_carrier_selects_a_group_that_can_sail(self):
        self.game.secondary_mode = "UNITS"
        self.enterContext(patch.object(self.game, "change_state"))
        self.drawn_aircraft()
        ship, plane = (next(stack["rect"] for stack in self.game.unit_stack_hitboxes if stack["units"] == [unit])
                       for unit in (self.ship, self.plane))
        everything = ship.union(plane).inflate(10, 10)
        handler = lambda event: map_input._handle_map_unit_selection(self.game, event, False)
        self.drag(handler, everything.topleft, everything.bottomright)
        self.assertEqual(self.game.selected_unit_records(), [(self.ship, self.sea)])
        self.drag(handler, (plane.left + 1, plane.top + 1), everything.bottomright)
        self.assertEqual(self.game.selected_unit_records(), [(self.plane, self.sea)])

    def test_map_draws_the_flight_path_of_an_aircraft_aboard(self):
        self.game.camera.zoom = c.MAX_CAMERA_ZOOM
        self.fly(self.plane, self.sea, self.port)
        self.game._presentation_cache_revision += 1
        with patch.object(order_arrows, "draw_split_movement_path") as path:
            map_renderer.draw_map_screen(self.game, self.surface)
        self.assertEqual([(call.args[2]["id"], call.args[3]) for call in path.call_args_list],
                         [(self.sea["id"], [self.port["id"]])])

    def test_flight_path_starts_at_the_aircraft_box_on_the_map_and_in_orders(self):
        self.fly(self.plane, self.sea, self.port)
        self.game.secondary_mode = "UNITS"
        self.game.visible_provinces = None
        self.game.camera.zoom = c.MAX_CAMERA_ZOOM
        self.game.camera.pos.update(self.sea["center"][0] - 10, self.sea["center"][1] - 10)
        for loop, tilt in ((False, 1.0), (True, 0.6)):
            with self.subTest(loop=loop, tilt=tilt), patch.object(self.game.world, "loop_map", loop), \
                    patch.object(self.game.camera, "tilt_factor", tilt), \
                    patch.object(order_arrows, "draw_split_movement_path") as path:
                self.game._presentation_cache_revision += 1
                self.game.select_map_units([self.plane])
                map_renderer.draw_map_screen(self.game, self.surface)
                self.orders.start_with_province(self.sea, self.game)
                self.orders._draw_selected_order_paths(self.surface, [(self.plane, self.sea)], (255, 255, 255))
                box = next(stack["rect"] for stack in self.game.unit_stack_hitboxes if stack["units"] == [self.plane])
                self.assertEqual(path.call_count, 2)
                for call in path.call_args_list:
                    start = queries.world_to_screen(call.args[2]["center"], self.game)
                    self.assertAlmostEqual(start[0], box.centerx)
                    self.assertAlmostEqual(start[1], box.centery)

    def test_flight_path_keeps_its_start_while_the_carrier_is_far_off_screen(self):
        self.fly(self.plane, self.sea, self.port)
        self.game.secondary_mode = "UNITS"
        self.game.visible_provinces = None
        zoom = self.game.camera.zoom = c.MAX_CAMERA_ZOOM
        far = (self.surface.get_width() + 2 * unit_render_index.CULL_MARGIN) / zoom
        starts = []
        for distance in (10, far, -far):
            self.game.camera.pos.update(self.sea["center"][0] - distance, self.sea["center"][1] - 10)
            self.game._presentation_cache_revision += 1
            with patch.object(order_arrows, "draw_split_movement_path") as path:
                map_renderer.draw_map_screen(self.game, self.surface)
            starts.append(path.call_args.args[2]["center"])
        self.assertNotEqual(starts[0], self.sea["center"])
        for start in starts[1:]:
            # Boxes are drawn at whole pixels, so allow one pixel of rounding.
            self.assertAlmostEqual(start[0], starts[0][0], delta=1 / zoom)
            self.assertAlmostEqual(start[1], starts[0][1], delta=1 / zoom)

    def test_expanding_marker_shows_every_aircraft_of_a_fleet_at_once(self):
        other = wing(self.sea, CARRIER)
        self.aboard(ship=other)
        self.game.camera.zoom = c.MAX_CAMERA_ZOOM
        self.game.camera.pos.update(self.sea["center"][0] - 10, self.sea["center"][1] - 10)
        self.game._presentation_cache_revision += 1
        overlay_renderer.draw_unit_icon(self.game, self.surface, 100, 100, self.sea)
        settled = [stack["units"] for stack in self.game.unit_stack_hitboxes]
        self.game.unit_stack_hitboxes = []
        overlay_renderer.draw_army_group_transition_units(self.game, self.surface, [
            {"unit": ship, "province": self.sea, "position": self.sea["center"]} for ship in (self.ship, other)])
        self.assertEqual([stack["units"] for stack in self.game.unit_stack_hitboxes], settled)

    def test_flight_path_starts_at_the_tile_while_the_aircraft_box_is_not_drawn(self):
        self.fly(self.plane, self.sea, self.port)
        self.game.carried_aircraft_positions = {}
        self.assertIs(unit_boxes.order_path_start(self.game, self.plane, self.sea), self.sea)

    def test_tactical_orders_list_aircraft_below_their_carrier(self):
        from screens.game.tactical_orders import Tactical_Orders_Screen
        other = wing(self.sea, CARRIER)
        self.game.session.tactical_mode = True
        screen = Tactical_Orders_Screen()
        screen.start_with_province(self.sea, self.game)
        self.assertEqual([row[1] for row in screen._other_rows], [self.ship, self.plane, other])
        screen.draw(self.surface)


if __name__ == "__main__":
    unittest.main()
