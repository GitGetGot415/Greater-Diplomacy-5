"""Supply Drop calculation, orders, turn resolution, and mission help on small artificial maps."""

import asyncio
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

import pygame
import data.constants as c
from data import queries
from data.multiplayer.realtime.session import MapRealtimeDriver, RealtimeError, collect_map_commands
from map_logic.system32 import air_processor, turn_processor
from screens.game.orders import _AirMissionSelectScreen
from tests.air_fixtures import TransportFixture, tile, wing
from tests.test_supply import SupplyFixture, division, game, province
from tests.tournament_fixtures import fast_tournament_crypto


class SupplyDropCalculationTests(SupplyFixture):
    def assert_supply(self, snapshot, unit, *fractions):
        for actual, expected in zip(snapshot.fractions(unit), fractions, strict=True):
            self.assertAlmostEqual(actual, expected)

    def assert_same_total(self, after, before):
        for resource in c.ECON_RESOURCE_KEYS:
            totals = [sum(area.production[resource] for area in snapshot.for_country("A").areas.values()) for snapshot in (after, before)]
            self.assertAlmostEqual(*totals)

    def test_drop_moves_the_base_provinces_output_without_creating_supply(self):
        factory = province(1, "A", [2], output=(100, 60, 20))
        plain = province(2, "A", [1], output=(0, 10, 0))
        pocket = province(3, "A", output=(0, 0, 0))
        home, cut_off = division(plain), division(pocket)
        world = game(factory, plain, pocket)
        before = queries.SupplySnapshot(world)
        self.assert_supply(before, home, 1, 0.7, 0.2)
        self.assert_supply(before, cut_off, 0, 0, 0)

        after = before.with_supply_drops([("A", 1, 3)])
        # Only the factory province's output travels. The rest of its area stays.
        self.assert_supply(after, cut_off, 1, 0.6, 0.2)
        self.assert_supply(after, home, 0, 0.1, 0)
        self.assert_same_total(after, before)
        # The original snapshot stays valid for the phases that already used it.
        self.assert_supply(before, home, 1, 0.7, 0.2)
        self.assert_supply(before, cut_off, 0, 0, 0)
        self.assertIs(before.with_supply_drops([]), before)

    def test_drop_takes_only_what_the_target_area_needs(self):
        factory = province(1, "A", output=(500, 500, 500))
        pocket = province(2, "A", [3], output=(40, 0, 0))
        inner = province(3, "A", [2])
        unit = division(inner)
        snapshot = queries.SupplySnapshot(game(factory, pocket, inner)).with_supply_drops([("A", 1, 2)])
        self.assert_supply(snapshot, unit, 1, 1, 1)
        self.assertEqual(snapshot.for_country("A").areas[1].production, {"manpower": 440, "materials": 400, "fuel": 400})
        self.assertEqual(snapshot.for_country("A").production_tiles[1], {"manpower": 440, "materials": 400, "fuel": 400})

    def test_extra_aircraft_and_several_targets_never_duplicate_supply(self):
        factory = province(1, "A", output=(100, 100, 100))
        near, far = province(2, "A"), province(3, "A")
        first, second = division(near), division(far)
        before = queries.SupplySnapshot(game(factory, near, far))
        self.assert_supply(before.with_supply_drops([("A", 1, 2)] * 3), first, 1, 1, 1)
        shared = before.with_supply_drops([("A", 1, 2), ("A", 1, 3)])
        self.assert_supply(shared, first, 0.5, 0.5, 0.5)
        self.assert_supply(shared, second, 0.5, 0.5, 0.5)
        self.assert_same_total(shared, before)

    def test_chain_passes_supply_through_a_stop_in_any_order(self):
        factory = province(1, "A", output=(300, 300, 300))
        stop = province(2, "A", output=(0, 50, 0))
        pocket = province(3, "A")
        for _ in range(3):
            division(pocket)
        before = queries.SupplySnapshot(game(factory, stop, pocket))
        for flights in ([("A", 1, 2), ("A", 2, 3)], [("A", 2, 3), ("A", 1, 2)]):
            with self.subTest(flights=flights):
                after = before.with_supply_drops(flights)
                self.assert_supply(after, pocket["units"][0], 1, 1, 1)
                self.assert_same_total(after, before)
        # A lost first flight leaves the stop's own output.
        self.assert_supply(before.with_supply_drops([("A", 2, 3)]), pocket["units"][0], 0, 1 / 6, 0)
        # A lost second flight leaves the factory's output at home, because the stop needs none.
        broken = before.with_supply_drops([("A", 1, 2)])
        self.assert_supply(broken, pocket["units"][0], 0, 0, 0)
        self.assertEqual(broken.for_country("A").areas[1].production["manpower"], 300)

    def test_chain_through_one_connected_area_reaches_the_pocket(self):
        factory = province(1, "A", [2], output=(100, 100, 100))
        stop = province(2, "A", [1])
        pocket = province(3, "A")
        unit = division(pocket)
        before = queries.SupplySnapshot(game(factory, stop, pocket))
        self.assert_supply(before.with_supply_drops([("A", 2, 3)]), unit, 0, 0, 0)
        self.assert_supply(before.with_supply_drops([("A", 1, 2), ("A", 2, 3)]), unit, 1, 1, 1)

    def test_loop_moves_each_output_once(self):
        first = province(1, "A", output=(100, 0, 0))
        second = province(2, "A", output=(0, 100, 0))
        one, two = division(first), division(second)
        before = queries.SupplySnapshot(game(first, second))
        after = before.with_supply_drops([("A", 1, 2), ("A", 2, 1)])
        self.assert_same_total(after, before)
        self.assert_supply(after, one, 0, 1, 0)
        self.assert_supply(after, two, 1, 0, 0)

    def test_drop_reaches_divisions_on_enemy_land_with_no_supply_area(self):
        factory = province(1, "A", output=(100, 100, 100))
        hostile = province(2, "B", [3])
        beyond = province(3, "B", [2])
        unit = division(hostile)
        before = queries.SupplySnapshot(game(factory, hostile, beyond))
        after = before.with_supply_drops([("A", 1, 2)])
        self.assert_supply(before, unit, 0, 0, 0)
        self.assert_supply(after, unit, 1, 1, 1)
        self.assert_same_total(after, before)

    def test_drop_helps_the_area_that_supplies_a_front_on_enemy_land(self):
        factory = province(1, "A", output=(100, 100, 100))
        pocket = province(2, "A", [3])
        hostile = province(3, "B", [2])
        unit = division(hostile)
        after = queries.SupplySnapshot(game(factory, pocket, hostile)).with_supply_drops([("A", 1, 3)])
        self.assert_supply(after, unit, 1, 1, 1)

    def test_allied_divisions_share_a_drop_without_duplicating_it(self):
        factory = province(1, "A", output=(100, 100, 100))
        pocket = province(2, "C")
        hostile = province(3, "B")
        mine, ally = division(pocket), division(pocket, "C")
        stranded = division(hostile, "C")
        world = game(factory, pocket, hostile)
        world.world.nation_data["C"]["at_war_with"] = ["B"]
        world.world.nation_data["B"]["at_war_with"].append("C")
        before = queries.SupplySnapshot(world)
        self.assertEqual(before.with_supply_drops([("A", 1, 3)]).fractions(stranded), (0, 0, 0), "C is not an ally yet")
        world.world.nation_data["A"]["puppets"] = ["C"]
        world.world.nation_data["C"]["master"] = "A"
        before = queries.SupplySnapshot(world)
        after = before.with_supply_drops([("A", 1, 2)])
        self.assertGreater(after.status(mine).readiness, 0)
        self.assertGreater(after.status(ally).readiness, 0)
        received = sum(after.fractions(unit)[1] * 100 for unit in (mine, ally))
        self.assertAlmostEqual(received + after.for_country("A").production_tiles[1]["materials"], 100)
        self.assert_supply(before.with_supply_drops([("A", 1, 3)]), stranded, 1, 1, 1)

    def test_base_that_loses_its_surplus_no_longer_supplies_an_ally(self):
        factory = province(1, "A", [2], output=(100, 100, 100))
        ally_land = province(2, "C", [1])
        pocket = province(3, "A")
        ally = division(ally_land, "C")
        division(pocket)
        world = game(factory, ally_land, pocket)
        world.world.nation_data["A"]["puppets"] = ["C"]
        world.world.nation_data["C"]["master"] = "A"
        before = queries.SupplySnapshot(world)
        self.assert_supply(before, ally, 1, 1, 1)
        after = before.with_supply_drops([("A", 1, 3)])
        self.assert_supply(after, pocket["units"][0], 1, 1, 1)
        self.assert_supply(after, ally, 0, 0, 0)

    def test_province_without_output_or_a_lost_base_delivers_nothing(self):
        empty, lost, pocket = province(1, "A"), province(2, "B", output=(100, 100, 100)), province(3, "A")
        unit = division(pocket)
        snapshot = queries.SupplySnapshot(game(empty, lost, pocket)).with_supply_drops([("A", 1, 3), ("A", 2, 3)])
        self.assert_supply(snapshot, unit, 0, 0, 0)


class SupplyDropTurnTests(SupplyFixture):
    def setUp(self):
        super().setUp()
        self.library["Supply Test Transport"] = {"health": 100, "air_role": "transport", "air_range_px": 10, "air_transport_capacity": 1}
        self.library["Supply Test Fighter"] = {"health": 100, "air_role": "fighter", "air_range_px": 10, "air_attack_multiplier": 1}
        # Each province's center holds its ID, so distance follows the IDs.
        self.enterContext(patch.object(queries, "air_distance_squared", side_effect=lambda _context, base, target: (base["id"] - target) ** 2))

    def transport(self, base, target, **extra):
        return division(base, kind="Supply Test Transport", attack=0,
                        order={"type": "SUPPLY_DROP", "base_id": base["id"], "target_id": target["id"]}, **extra)

    def resolve(self, world):
        multipliers = []
        combat = lambda _context: multipliers.append({unit["unit_id"]: queries.unit_supply_multiplier(unit)
                                                       for tile in world.world.map_data.values() for unit in tile["units"]})
        with (patch.object(c, "RECORD_HISTORY", False),
              patch.object(turn_processor.politics, "tick", return_value=None),
              patch.object(turn_processor.combat_processor, "process_combat", side_effect=combat),
              patch.object(turn_processor.research_processor, "process_national_research")):
            asyncio.run(turn_processor.resolve_turn_logic(world))
        return multipliers[0]

    def siege(self):
        factory = province(1, "A", output=(100, 100, 100))
        pocket = province(2, "A")
        return factory, pocket, division(pocket), self.transport(factory, pocket)

    def test_turn_supplies_combat_and_attrition_and_repeats_the_mission(self):
        factory, pocket, unit, plane = self.siege()
        world = game(factory, pocket)
        income = queries.calculate_all_economies(world.world.map_data, world.world.nation_data, context=world)["A"]["total_inc"]
        for _turn in range(2):
            self.assertEqual(self.resolve(world)[unit["unit_id"]], 1)
            self.assertEqual(unit["health"], 100)
            self.assertIn(plane, factory["units"])
            self.assertEqual(plane["order"], {"type": "SUPPLY_DROP", "base_id": 1, "target_id": 2})
        self.assertEqual(queries.calculate_all_economies(world.world.map_data, world.world.nation_data, context=world)["A"]["total_inc"], income)
        plane["order"] = {"type": "MOVE", "path": []}
        self.assertEqual(self.resolve(world)[unit["unit_id"]], 0)
        self.assertEqual(unit["health"], 90)

    def test_interception_stops_the_delivery_and_keeps_the_supply_at_the_base(self):
        factory, pocket, unit, plane = self.siege()
        guard = division(factory)
        enemy_base = province(3, "B")
        division(enemy_base, "B", kind="Supply Test Fighter", attack=10000, order={"type": "AIR_PATROL", "priority": "WEAKEST", "base_id": 3})
        multipliers = self.resolve(game(factory, pocket, enemy_base))
        self.assertNotIn(plane, factory["units"])
        self.assertEqual((multipliers[unit["unit_id"]], multipliers[guard["unit_id"]]), (0, 1))
        self.assertEqual((unit["health"], guard["health"]), (90, 100))

    def test_enemy_strike_on_the_same_tile_is_a_separate_flight(self):
        factory, pocket, _unit, plane = self.siege()
        enemy_base = province(3, "B")
        division(enemy_base, "B", kind="Supply Test Fighter", attack=10000,
                 order={"type": "AIR_ATTACK", "base_id": 3, "target_id": 2})
        division(pocket, kind="Supply Test Fighter", attack=1, order={"type": "AIR_PATROL", "priority": "WEAKEST", "base_id": 2})
        world = game(factory, pocket, enemy_base)
        self.assertEqual(air_processor.process_air_orders(world), [("A", 1, 2)])
        self.assertEqual(plane["health"], 100)

    def test_delivered_fuel_lets_the_pocket_move_in_the_same_turn(self):
        factory, pocket, unit, _plane = self.siege()
        middle, far = province(3, "A", [2, 4]), province(4, "A", [3])
        pocket["neighbors"], unit["speed"] = [3], 3
        unit["order"] = {"type": "MOVE", "path": [3, 4]}
        self.resolve(game(factory, pocket, middle, far))
        self.assertIn(unit, far["units"])

    def test_turn_cancels_a_mission_that_became_impossible(self):
        factory, pocket, unit, plane = self.siege()
        home = province(3, "A", [2])
        pocket.update(owner="B", neighbors=[3])
        unit["order"] = {"type": "MOVE", "path": [3]}
        self.resolve(game(factory, pocket, home))
        self.assertIn(unit, home["units"])
        self.assertEqual(pocket["owner"], "B")
        self.assertFalse(queries.air_unit_has_mission(plane), "The target is enemy land without friendly troops")

    def test_mission_continues_after_the_supplied_troops_capture_the_target(self):
        factory, pocket, _unit, plane = self.siege()
        pocket["owner"] = "B"
        self.resolve(game(factory, pocket))
        self.assertEqual(pocket["owner"], "A")
        self.assertEqual(plane["order"]["type"], "SUPPLY_DROP")

    def test_preview_includes_only_supply_drops_the_viewer_can_see(self):
        factory, pocket, unit, plane = self.siege()
        world = game(factory, pocket)
        readiness = lambda: queries.unit_supply_status(queries.presentation_supply(world), unit).readiness
        queries.prepare_presentation_supply(world)
        self.assertEqual(readiness(), 1)
        world.session.player_country = "B"
        queries.prepare_presentation_supply(world)
        self.assertEqual(readiness(), 0)
        world.session.player_country = "A"
        plane["order"] = {"type": "MOVE", "path": []}
        queries.prepare_presentation_supply(world)
        self.assertEqual(readiness(), 0)

    def test_an_order_edit_rebuilds_the_preview_only_when_planned_drops_change(self):
        factory, pocket, unit, plane = self.siege()
        world = game(factory, pocket)
        readiness = lambda: queries.unit_supply_status(queries.presentation_supply(world), unit).readiness
        world._supply_presentation_drops = None
        queries.prepare_presentation_supply(world, orders_only=True)
        self.assertEqual(readiness(), 1)

        shown = queries.presentation_supply(world)
        unit["order"] = {"type": "MOVE", "path": [1]}
        queries.prepare_presentation_supply(world, orders_only=True)
        self.assertIs(queries.presentation_supply(world), shown)

        plane["order"] = {"type": "MOVE", "path": []}
        queries.prepare_presentation_supply(world, orders_only=True)
        self.assertEqual(readiness(), 0)

        # Any other change rebuilds the preview, because it can change supply directly.
        unit["health"] = 50
        shown = queries.presentation_supply(world)
        queries.prepare_presentation_supply(world)
        self.assertIsNot(queries.presentation_supply(world), shown)

    def test_multiplayer_client_adds_planned_drops_to_the_hosts_values(self):
        factory, pocket, unit, plane = self.siege()
        world = game(factory, pocket)
        world.world.scenario_settings["fog_of_war"] = True
        snapshot = queries.player_snapshot_projection(world, queries.build_save_dict(world), "A")
        world.player_supply_projection = projection = queries.normalize_supply_projection(snapshot["player_supply"])
        self.assertEqual(projection[unit["unit_id"]], (0, 0, 0))
        queries.prepare_presentation_supply(world)
        self.assertEqual(queries.unit_supply_status(queries.presentation_supply(world), unit).fractions, (1, 1, 1))
        self.assertEqual(projection[unit["unit_id"]], (0, 0, 0), "The host's values stay unchanged")
        plane["order"] = {"type": "MOVE", "path": []}
        queries.prepare_presentation_supply(world)
        self.assertEqual(queries.unit_supply_status(queries.presentation_supply(world), unit).fractions, (0, 0, 0))


@fast_tournament_crypto()
class SupplyDropOrderTests(TransportFixture, TestCase):
    def setUp(self):
        self.set_up_transport()
        self.target = tile(self.game, 4, 30)
        queries.build_air_geometry(self.game)

    def order(self, target, unit=None, base=None):
        return queries.air_move_order(self.game, unit or self.plane, base or self.base, target, "SUPPLY_DROP")

    def test_order_uses_half_move_range_and_shows_as_its_own_mission(self):
        radius = queries.air_order_radius(self.plane, "AIR_REPOSITION") / 2
        self.assertEqual(queries.air_order_radius(self.plane, "SUPPLY_DROP"), radius)
        self.plane["order"] = self.order(self.target)
        self.assertEqual(self.plane["order"], {"type": "SUPPLY_DROP", "base_id": 1, "target_id": 4})
        self.assertEqual(queries.air_unit_mission_icon(self.plane), "SUPPLY_DROP")
        far = tile(self.game, 5, int(self.base["center"][0] + radius + 1))
        queries.build_air_geometry(self.game)
        with self.assertRaises(ValueError):
            self.order(far)

    def test_order_requires_an_empty_transport_on_its_own_land(self):
        bomber = wing(self.base, "Monoplane Bomber I")
        with self.assertRaises(ValueError):
            self.order(self.target, bomber)
        self.plane["order"] = self.order(self.target)
        self.load()
        self.assertEqual(self.plane["order"]["type"], "MOVE", "Loading troops ends the supply mission")
        with self.assertRaises(ValueError):
            self.order(self.target)
        queries.set_air_cargo(self.game, "A", self.plane, self.base, [])
        self.base["owner"] = "C"
        self.assertNotIn("SUPPLY_DROP", queries.available_air_missions(self.game, self.plane, self.base))
        with self.assertRaises(ValueError):
            self.order(self.target)

    def test_target_is_own_land_or_land_with_friendly_ground_units(self):
        countries = self.game.world.nation_data
        sea = tile(self.game, 5, 36, water=True)
        foreign = tile(self.game, 6, 42, owner="B")
        queries.build_air_geometry(self.game)
        for target in (sea, self.base, foreign):
            with self.subTest(target=target["id"]), self.assertRaises(ValueError):
                self.order(target)
        ally = wing(foreign, "Fixture Cargo", "C")
        with self.assertRaises(ValueError):
            self.order(foreign)
        for country, other in (("A", "C"), ("C", "A")):
            countries[country]["at_war_with"].remove(other)
        countries["A"]["puppets"], countries["C"]["master"] = ["C"], "A"
        self.assertEqual(self.order(foreign)["target_id"], foreign["id"])
        foreign["units"].remove(ally)
        wing(foreign, "Fixture Cargo", "A")
        self.assertEqual(self.order(foreign)["target_id"], foreign["id"])

    def test_player_can_order_and_cancel_the_mission(self):
        screen = self.screen()
        screen.set_air_mission(self.plane, self.base, "SUPPLY_DROP")
        self.assertEqual(self.plane["order"].get("type"), "MOVE")
        screen.set_air_target(self.target)
        self.assertEqual(self.plane["order"]["type"], "SUPPLY_DROP")
        self.assertIn(f"P{self.target['id']}", screen._order_summary(0, self.plane)[0])
        screen.set_air_mission(self.plane, self.base, "NONE")
        self.assertFalse(queries.air_unit_has_mission(self.plane))

    def test_realtime_and_tournament_accept_valid_orders_and_reject_others(self):
        client = deepcopy(self.game)
        plane = client.world.id_to_province[1]["units"][0]
        plane["order"] = {"type": "SUPPLY_DROP", "base_id": 1, "target_id": 4}
        commands = [command for command in collect_map_commands(client, "A") if command["type"] in ("air_transport", "unit_order")]
        driver = MapRealtimeDriver(self.game)
        canonical = driver.validate_draft("A", commands)
        self.assertIn(plane["order"], [command.get("order") for command in canonical])
        with self.assertRaises(RealtimeError):
            driver.validate_draft("B", commands)
        for bad in ({"target_id": 1}, {"target_id": "4"}, {"base_id": 2}, {"target_id": 999}):
            broken = deepcopy(commands)
            next(command for command in broken if (command.get("order") or {}).get("type") == "SUPPLY_DROP")["order"].update(bad)
            with self.subTest(bad=bad), self.assertRaises(RealtimeError):
                driver.validate_draft("A", broken)

        self.assertEqual(self.import_client(client)["loaded"], 1)
        self.assertEqual(self.plane["order"], plane["order"])
        plane["order"]["target_id"] = 1
        self.assertEqual(self.import_client(client)["rejected"], 1)

    def test_every_mission_has_a_help_button_even_when_disabled(self):
        pygame.font.init()
        chosen = Mock()
        popup = _AirMissionSelectScreen(self.screen(), c.AIR_MISSION_CHOICES, chosen, enabled_missions={"NONE"})
        buttons = [element for element in popup.elements if element.text == "?"]
        self.assertEqual(len(buttons), len(c.AIR_MISSION_CHOICES))
        self.assertEqual(set(c.AIR_MISSION_HELP), {mission for mission, _label, _icon in c.AIR_MISSION_CHOICES})
        for button, (mission, _label, _icon) in zip(buttons, c.AIR_MISSION_CHOICES, strict=True):
            with self.subTest(mission=mission), patch("ui.panels.aircraft_commands.dialogs.show_info") as info:
                self.assertFalse(button.disabled)
                button.callback()
                self.assertEqual(info.call_args.args, c.AIR_MISSION_HELP[mission])
        chosen.assert_not_called()
        self.assertFalse(popup.done)
