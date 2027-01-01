"""Air rules across resolution, UI/AI, persistence and both network boundaries."""
import asyncio
import json
import math
import os
import tempfile
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pygame
from data import migrations, queries
import data.constants as c
from data.multiplayer.tournament import files as tournament_files
from data.multiplayer.realtime.session import (
    MapRealtimeDriver,
    RealtimeError,
    RealtimeServer,
    RealtimeSession,
    RealtimeConfig,
)
from map_logic.ai import ai_air_orders, ai_movement
from map_logic import politics
from map_logic.system32 import air_processor, combat_forecast, combat_processor, combat_rules, movement_processor
from screens.game.orders import Orders_Screen
from screens.game.map import Map
from tests.stub_map_screen import state_owner, synchronous_progress
from tests.air_fixtures import install_air_fixture, make_runtime_save, remove_version_stamp, runtime_map, tile, wing, world
from tests.politics_fixtures import policy_fixtures
from tests.stub_map_screen import bare_orders_screen
from tests.tournament_fixtures import fast_tournament_crypto

from tests.combat_fixtures import install_neutral_territory
from data.session_state import LOCAL_PLAY, REALTIME

# Territory damage is a politics rule; these tests measure combat mechanics.
install_neutral_territory(globals())


def load_old_units(game):
    """Convert fixture units as a load does: the conversion rules, then the load repairs."""
    migrations.upgrade_save({}, game.world.map_data)
    queries.refresh_unit_stats(game.world.map_data, game.world.nation_data, queries.get_unit_library())
    queries.normalize_air_orders(game.world.map_data)


class RangeTests(unittest.TestCase):
    def setUp(self):
        install_air_fixture(self)
        self.game = world()
        self.base = tile(self.game, 1, 8)
        self.plane = wing(self.base)
        self.radius = queries.air_order_radius(self.plane, "AIR_ATTACK")

    def test_reusable_strike_and_patrol_match_listed_range_and_half_reposition(self):
        for name, stats in queries.get_unit_library().items():
            if (not stats.get("air_role") or stats.get("air_consumable")
                    or stats.get("air_transport_capacity", 0)):
                continue
            with self.subTest(unit=name):
                unit = {"type": name}
                strike = queries.air_order_radius(unit, "AIR_ATTACK")
                self.assertEqual(strike, stats["air_range_px"])
                self.assertEqual(strike, queries.air_order_radius(unit, "AIR_REPOSITION") / 2)
                self.assertEqual(queries.air_order_radius(unit, "AIR_PATROL"), strike)

    def test_tile_edge_and_disconnected_pixels_count_when_center_is_outside(self):
        target = tile(self.game, 2, int(10 + self.radius), owner="B", center=(1500, 5))
        queries.build_air_geometry(self.game)
        self.assertEqual(queries.air_distance_squared(self.game, self.base, 2), self.radius ** 2)
        self.assertIn(2, queries.get_air_targets(self.game, self.plane, self.base, "AIR_ATTACK"))
        pygame.draw.rect(self.game.id_map, target["map_color"], (1800, 4, 4, 2))
        queries.build_air_geometry(self.game)
        self.assertIn(2, queries.get_air_targets(self.game, self.plane, self.base, "AIR_ATTACK"))

    def test_just_outside_radius_is_rejected(self):
        tile(self.game, 2, int(11 + self.radius), owner="B")
        with self.assertRaises(ValueError):
            queries.canonical_air_order(self.game, self.plane, self.base,
                {"type": "AIR_ATTACK", "target_id": 2})

    def test_range_crosses_the_seam_only_on_a_looping_map(self):
        self.game.world.map_w = self.game.id_map.get_width()
        # The base center is 10 pixels from the left edge, so these tiles are at the radius and outside it.
        edge = int(self.game.world.map_w + 10 - self.radius)
        near = tile(self.game, 2, edge - 4, owner="B")
        far = tile(self.game, 3, edge - 9, owner="B")
        for loop_map in (False, True):
            with self.subTest(loop_map=loop_map):
                self.game.world.loop_map = loop_map
                queries.build_air_geometry(self.game)
                for kind in ("AIR_ATTACK", "AIR_PATROL"):
                    targets = queries.get_air_targets(self.game, self.plane, self.base, kind)
                    self.assertEqual(near["id"] in targets, loop_map)
                    self.assertNotIn(far["id"], targets)
                self.assertEqual(queries.air_target_in_range(self.game, self.plane, self.base, "AIR_ATTACK", near["id"]), loop_map)
        # The other direction has the same distance.
        self.assertEqual(queries.air_distance_squared(self.game, near, self.base["id"]), self.radius ** 2)

    def test_range_outline_crosses_the_seam_only_on_a_looping_map(self):
        game = self.game
        game.world.map_w, game.world.map_h = 300, 200
        game.camera = SimpleNamespace(pos=pygame.Vector2(150, 0), zoom=1, tilt_factor=1)
        game.top_ui_height = game.total_ui_h = 0
        base = {"center": (290, 100)}
        screen = Orders_Screen()
        screen.map_screen = game
        color = (0, 255, 0)
        for loop_map in (False, True):
            with self.subTest(loop_map=loop_map):
                game.world.loop_map = loop_map
                surface = pygame.Surface((300, 200))
                screen.draw_air_range(surface, base, 50, color)
                columns = {x for x in range(300) for y in range(200) if surface.get_at((x, y))[:3] == color}
                self.assertEqual(max(columns) >= 150, loop_map)
                # Only a real map edge closes the circle with a line through its middle.
                self.assertEqual(any(surface.get_at((x, 100))[:3] == color for x in range(145, 155)), not loop_map)

    def test_camera_and_viewport_never_change_radius(self):
        tile(self.game, 2, 30, owner="B")
        before = queries.get_air_targets(self.game, self.plane, self.base, "AIR_ATTACK")
        self.game.camera = SimpleNamespace(zoom=0.01, pos=(10000, 999), tilt_factor=0.2)
        self.game.viewport = (1, 1)
        self.assertEqual(before, queries.get_air_targets(self.game, self.plane, self.base, "AIR_ATTACK"))

    def test_command_validation_checks_only_its_target_geometry(self):
        target = tile(self.game, 2, 30, owner="B")
        tile(self.game, 3, 900)
        queries.build_air_geometry(self.game)
        with patch.object(queries, "air_distance_squared", wraps=queries.air_distance_squared) as distance:
            queries.canonical_air_order(self.game, self.plane, self.base,
                {"type": "AIR_ATTACK", "target_id": target["id"]})
        self.assertEqual(distance.call_count, 1)
        self.assertEqual(distance.call_args.args[2], target["id"])

    def test_flight_crosses_water_and_foreign_land_without_adjacency(self):
        tile(self.game, 2, 25, water=True)
        target = tile(self.game, 3, int(10 + queries.air_order_radius(self.plane, "AIR_REPOSITION")), owner="A")
        order = queries.canonical_air_order(self.game, self.plane, self.base,
            {"type": "AIR_REPOSITION", "target_id": target["id"]})
        self.plane["order"] = order
        air_processor.process_air_orders(self.game)
        self.assertIn(self.plane, target["units"])
        self.assertEqual(target["owner"], "A")
        combat_processor.check_for_post_combat_captures(self.game)
        self.assertEqual(target["owner"], "A")

    def test_strike_water_but_cannot_land_or_launch_there(self):
        sea = tile(self.game, 2, 30, water=True)
        self.assertIn(2, queries.get_air_targets(self.game, self.plane, self.base, "AIR_ATTACK"))
        self.assertNotIn(2, queries.get_air_targets(self.game, self.plane, self.base, "AIR_REPOSITION"))
        with self.assertRaises(ValueError):
            queries.canonical_air_order(self.game, self.plane, sea, {"type": "AIR_PATROL"})

    def test_land_speed_does_not_define_flight_and_ordinary_move_is_illegal(self):
        target = tile(self.game, 2, 30, owner="B")
        self.base["neighbors"] = [2]
        self.plane["speed"] = 1000
        self.assertEqual(queries.air_order_radius(self.plane, "AIR_ATTACK"), self.radius)
        self.assertFalse(queries.can_unit_move_step(self.plane, self.base, target, self.game.world.nation_data))
        self.plane["order"] = {"type": "MOVE", "path": [2]}
        movement_processor.process_movement(self.game)
        self.assertIn(self.plane, self.base["units"])

    def test_geometry_rebuild_invalidates_distances(self):
        target = tile(self.game, 2, 30)
        first = queries.air_distance_squared(self.game, self.base, 2)
        self.game.id_map.fill((0, 0, 0), pygame.Rect(30, 4, 4, 2))
        pygame.draw.rect(self.game.id_map, target["map_color"], (900, 4, 4, 2))
        queries.build_air_geometry(self.game)
        self.assertGreater(queries.air_distance_squared(self.game, self.base, 2), first)

    def test_obsolete_air_move_cannot_pin_or_create_meeting_predictions(self):
        target = tile(self.game, 2, 30, owner="B")
        self.game.session.mode = LOCAL_PLAY
        self.plane["order"] = {"type": "MOVE", "path": [2]}
        defender = wing(target, "Infantry Type 1910", "B", {"type": "MOVE", "path": [1]})
        self.assertEqual(combat_rules.movers_into(self.base, 2), [])
        self.assertEqual(combat_rules.find_meeting_pairs(self.game.world.map_data, self.game.world.nation_data), [])
        self.assertEqual(queries.get_combat_predictions(self.game), [])
        tile(self.game, 3, 45, owner="A")
        defender["order"] = {"type": "MOVE", "path": [3]}
        with patch.object(combat_rules, "build_battle", side_effect=AssertionError("air movement fight")):
            combat_processor.process_pinning(self.game)
        self.assertEqual(defender["order"]["path"], [3])


class MissionSweepTests(unittest.TestCase):
    """A whole-map sweep resolves the mission once, not once per province."""

    def setUp(self):
        install_air_fixture(self)
        self.game = world()
        self.base = tile(self.game, 1, 8)
        self.plane = wing(self.base)
        self.radius = queries.air_order_radius(self.plane, "AIR_ATTACK")

    def spread_a_world(self):
        """Land, water, in range and out, so a sweep has something to reject."""
        tile(self.game, 2, 30, owner="B")
        tile(self.game, 3, int(11 + self.radius), owner="B")
        tile(self.game, 4, 34, water=True)
        tile(self.game, 5, 36, owner="A")
        tile(self.game, 6, 900, owner="B")
        queries.build_air_geometry(self.game)

    def test_the_sweep_returns_exactly_what_the_rule_admits(self):
        """Measured against the rule's own parts rather than a recorded target
        list, so a range or terrain change cannot make this pass for the wrong
        reason."""
        self.spread_a_world()
        # The fixture families carry no transport airframe, and a loaded
        # transport is the only aircraft that can drop -- without one the sweep
        # refuses every air drop before it measures a single province, and the
        # terrain rule for drops would go unmeasured.
        queries.get_unit_library(self.game)["Zeppelin I"]["air_transport_capacity"] = 4
        transport = wing(self.base, "Zeppelin I")
        transport["air_cargo"] = [queries.create_unit_dict(
            "Infantry", transport["owner"], queries.get_unit_library())]
        fleet = [self.plane, wing(self.base, "V1 Flying Bomb I"), transport]
        for capability in (queries.air_unit_can_strike, queries.air_unit_can_patrol,
                           queries.air_unit_can_air_drop):
            self.assertEqual({capability(unit, context=self.game) for unit in fleet}, {True, False},
                             f"the fleet stopped spanning {capability.__name__}")
        for unit in fleet:
            for kind in sorted(queries.AIR_ORDER_TYPES):
                with self.subTest(unit=unit["type"], kind=kind):
                    radius_squared = queries.air_mission_radius_squared(
                        self.game, unit, self.base, kind)
                    if radius_squared is None:
                        self.assertEqual(queries.get_air_targets(
                            self.game, unit, self.base, kind), set())
                        continue
                    admitted = {pid for pid, province in self.game.world.id_to_province.items()
                                if not (kind in ("AIR_REPOSITION", "AIR_DROP", "SUPPLY_DROP")
                                        and queries.is_water_province(province))
                                and queries.air_distance_squared(
                                    self.game, self.base, pid) <= radius_squared}
                    self.assertEqual(admitted, queries.get_air_targets(
                        self.game, unit, self.base, kind))

    def test_one_tile_and_the_whole_map_answer_alike(self):
        """Validating a command and previewing the map share one rule."""
        self.spread_a_world()
        for kind in sorted(queries.AIR_ORDER_TYPES):
            swept = queries.get_air_targets(self.game, self.plane, self.base, kind)
            for target_id in self.game.world.id_to_province:
                with self.subTest(kind=kind, target=target_id):
                    self.assertEqual(target_id in swept, queries.air_target_in_range(
                        self.game, self.plane, self.base, kind, target_id))

    def test_sweep_skips_distant_rectangles_and_checks_disconnected_tiles(self):
        distant = tile(self.game, 2, 900, owner="B")
        split = tile(self.game, 3, 800, owner="B")
        # The two pieces surround the base horizontally. Its bounding box
        # intersects the range but neither piece reaches it.
        self.base["center"] = (400, 5)
        pygame.draw.rect(self.game.id_map, split["map_color"], (20, 4, 4, 2))
        queries.build_air_geometry(self.game)
        with patch.object(queries, "air_distance_squared", wraps=queries.air_distance_squared) as distance:
            result = queries.get_air_targets(self.game, self.plane, self.base, "AIR_ATTACK",
                                             candidate_ids={distant["id"], split["id"]})
        self.assertEqual(result, set())
        distance.assert_called_once_with(self.game, self.base, split["id"])

    def test_the_sweep_resolves_the_mission_once_not_once_per_province(self):
        """What makes a whole-map sweep affordable: the airframe's role, its
        capabilities and its radius are facts about the aircraft, so a sweep may
        not re-derive them for every province it measures."""
        for province_id in range(2, 14):
            tile(self.game, province_id, 20 + province_id * 3, owner="B")
        queries.build_air_geometry(self.game)
        with patch.object(queries, "air_order_radius",
                          wraps=queries.air_order_radius) as radius, \
             patch.object(queries, "air_unit_can_strike",
                          wraps=queries.air_unit_can_strike) as strike:
            targets = queries.get_air_targets(self.game, self.plane, self.base, "AIR_ATTACK")
        self.assertTrue(targets)
        for counter in (radius, strike):
            self.assertLess(counter.call_count, len(self.game.world.id_to_province))

    def test_a_mission_no_tile_can_satisfy_sweeps_nothing(self):
        """The mission is refused before any province is measured."""
        tile(self.game, 2, 30, owner="B")
        queries.build_air_geometry(self.game)
        land_unit = wing(self.base, "Infantry")
        self.assertIsNone(queries.air_mission_radius_squared(
            self.game, land_unit, self.base, "AIR_ATTACK"))
        with patch.object(queries, "air_distance_squared",
                          side_effect=AssertionError("swept the map for a unit that cannot fly")):
            self.assertEqual(queries.get_air_targets(
                self.game, land_unit, self.base, "AIR_ATTACK"), set())

    def test_range_cache_reuses_equivalent_sweeps_and_keeps_results_independent(self):
        self.spread_a_world()
        cache = {}
        second_plane = wing(self.base)
        one_use_aircraft = wing(self.base, "V1 Flying Bomb I")
        expected = queries.get_air_targets(self.game, self.plane, self.base, "AIR_ATTACK")
        strike = queries.get_air_targets(self.game, self.plane, self.base, "AIR_ATTACK", cache=cache)
        self.assertEqual(list(strike), list(expected))
        strike.clear()
        with patch.object(queries, "air_distance_squared", side_effect=AssertionError("repeated geometry sweep")):
            patrol = queries.get_air_targets(self.game, second_plane, self.base, "AIR_PATROL", cache=cache)
            self.assertEqual(queries.get_air_targets(
                self.game, one_use_aircraft, self.base, "AIR_PATROL", cache=cache), set())
        self.assertEqual(list(patrol), list(expected))

    def test_range_cache_separates_land_restrictions_and_effective_radii(self):
        self.spread_a_world()
        cache = {}
        with patch.object(queries, "air_order_radius", return_value=self.radius) as radius:
            strike = queries.get_air_targets(self.game, self.plane, self.base, "AIR_ATTACK", cache=cache)
            reposition = queries.get_air_targets(self.game, self.plane, self.base, "AIR_REPOSITION", cache=cache)
            self.assertIn(4, strike)
            self.assertNotIn(4, reposition)
            radius.return_value = 1
            short_strike = queries.get_air_targets(self.game, self.plane, self.base, "AIR_ATTACK", cache=cache)
            self.assertNotIn(2, short_strike)
            warm_strike = queries.get_air_targets(self.game, self.plane, self.base, "AIR_ATTACK", cache=cache)
            admitted = {pid for pid in self.game.world.id_to_province if queries.air_target_in_range(
                self.game, self.plane, self.base, "AIR_ATTACK", pid)}
            self.assertEqual(warm_strike, admitted)
            other_base = self.game.world.id_to_province[2]
            self.assertIn(2, queries.get_air_targets(
                self.game, wing(other_base), other_base, "AIR_ATTACK", cache=cache))

    def test_range_sweep_checks_only_requested_tiles_and_caches_each_subset(self):
        self.spread_a_world()
        kind = "AIR_ATTACK"
        full = queries.get_air_targets(self.game, self.plane, self.base, kind)
        cache = {}
        with patch.object(queries, "air_distance_squared", wraps=queries.air_distance_squared) as distance:
            subset = queries.get_air_targets(self.game, self.plane, self.base, kind, cache=cache, candidate_ids={2, 6, 999})
        self.assertEqual(subset, full & {2, 6})
        self.assertEqual({call.args[2] for call in distance.call_args_list}, {2})
        self.assertEqual(queries.get_air_targets(
            self.game, self.plane, self.base, kind, cache=cache, candidate_ids={5}), full & {5})
        self.assertEqual(queries.get_air_targets(self.game, self.plane, self.base, kind, cache=cache), full)

    def test_air_candidates_check_live_target_legality_with_a_warm_range_cache(self):
        self.spread_a_world()
        cache = {}
        orders = ai_air_orders.legal_air_candidates(self.game, self.plane, self.base, range_cache=cache)
        self.assertTrue(cache)
        self.assertIn({"type": "AIR_ATTACK", "base_id": 1, "target_id": 2}, orders)
        self.game.world.id_to_province[2]["owner"] = "A"
        orders = ai_air_orders.legal_air_candidates(self.game, self.plane, self.base, range_cache=cache)
        self.assertNotIn({"type": "AIR_ATTACK", "base_id": 1, "target_id": 2}, orders)
        self.assertIn({"type": "AIR_REPOSITION", "base_id": 1, "target_id": 2}, orders)


class AirResolutionTests(unittest.TestCase):
    def setUp(self):
        install_air_fixture(self)
        self.game = world()
        self.base = tile(self.game, 1, 8)
        self.target = tile(self.game, 2, 30, owner="B")
        self.defender_base = tile(self.game, 3, 50, owner="B")

    def attack(self, name="Monoplane Bomber I"):
        return wing(self.base, name, order={"type": "AIR_ATTACK", "target_id": 2})

    def patrol(self, priority="WEAKEST"):
        return wing(self.defender_base, "Monoplane Fighter I", "B",
                    {"type": "AIR_PATROL", "priority": priority})

    def combat_fixture(self, base, name, owner, attack=80, health=1000, defense=0, order=None):
        # Artificial combat stats isolate resolution from content tuning.
        unit = wing(base, name, owner, order)
        unit.update(attack=attack, health=health, max_health=health, defense=defense)
        return unit

    def test_bomber_patrol_intercepts_and_remains_at_its_base(self):
        attacker = self.combat_fixture(self.base, "Monoplane Bomber I", "A",
            order={"type": "AIR_ATTACK", "target_id": self.target["id"]})
        defender = self.combat_fixture(self.defender_base, "Monoplane Bomber I", "B",
            order={"type": "AIR_PATROL", "priority": "STRONGEST"})
        before = defender["health"]
        with patch.object(combat_rules, "build_battle", wraps=combat_rules.build_battle) as battles:
            air_processor.process_air_orders(self.game)
        self.assertTrue(any(any(unit is defender for side in call.args[0] for unit in side)
                            for call in battles.call_args_list))
        self.assertLess(defender["health"], before)
        self.assertIn(defender, self.defender_base["units"])
        self.assertEqual(defender["order"]["type"], "AIR_PATROL")
        self.assertIn(attacker, self.base["units"])

    def test_patrol_interception_uses_half_movement_radius_and_tile_edges(self):
        defender = self.combat_fixture(self.defender_base, "Monoplane Fighter I", "B",
            order={"type": "AIR_PATROL", "priority": "WEAKEST"})
        radius = queries.air_order_radius(defender, "AIR_PATROL")
        self.assertEqual(radius, queries.air_order_radius(defender, "AIR_REPOSITION") / 2)
        for offset, intercepts in ((0, True), (1, False)):
            with self.subTest(offset=offset):
                self.base["units"] = []
                edge_x = self.defender_base["center"][0] + radius + offset
                with pygame.PixelArray(self.game.id_map) as pixels:
                    pixels.replace(self.target["map_color"], (0, 0, 0))
                # The target's distant center must not remove its permitted
                # edge coverage, or grant coverage to a fully out-of-range tile.
                self.target = tile(self.game, 2, int(edge_x), owner="B", width=1,
                    center=(edge_x + radius, self.defender_base["center"][1]))
                self.base["center"] = (edge_x, self.defender_base["center"][1])
                attacker = self.combat_fixture(self.base, "Monoplane Bomber I", "A",
                    order={"type": "AIR_ATTACK", "target_id": self.target["id"]})
                defender["health"] = defender["max_health"]
                before = defender["health"]
                queries.build_air_geometry(self.game)
                with patch.object(combat_rules, "build_battle", wraps=combat_rules.build_battle) as battles:
                    air_processor.process_air_orders(self.game)
                participated = any(any(unit is defender for side in call.args[0] for unit in side)
                                   for call in battles.call_args_list)
                self.assertEqual(participated, intercepts)
                self.assertEqual(defender["health"] < before, intercepts)
                self.assertIn(attacker, self.base["units"])

    def test_strike_is_reciprocal_normal_combat_and_retains_losses_at_base(self):
        aircraft = self.combat_fixture(self.base, "Monoplane Bomber I", "A",
            order={"type": "AIR_ATTACK", "target_id": 2})
        defender = self.combat_fixture(self.target, "Infantry Type 1910", "B")
        # Strikes must use normal attack, even if a custom aircraft has a
        # separate bombardment stat. Wounds and political modifiers are shared.
        aircraft["bombard_attack"] = aircraft["attack"] * 10
        aircraft["health"] *= 0.6
        politics.set_axis_value(self.game.world.nation_data, "B", politics.QUALITY, c.POLITICS_MAX)
        battle = combat_rules.build_battle([[aircraft], [defender]], self.game.world.nation_data,
            terrain=self.target["terrain"], convert_aircraft=False, air_mission_sides={0})
        expected = combat_rules.projected_incoming_damage(battle, self.game.world.nation_data)
        before = {id(u): u["health"] for u in (aircraft, defender)}
        air_processor.process_air_orders(self.game)
        for unit in (aircraft, defender):
            self.assertAlmostEqual(before[id(unit)] - unit["health"], expected[id(unit)])
        self.assertGreater(expected[id(aircraft)], 0)
        self.assertGreater(expected[id(defender)], 0)
        self.assertTrue(queries.is_air_unit(aircraft))
        self.assertIn(aircraft, self.base["units"])
        self.assertNotIn(aircraft, self.target["units"])
        self.assertEqual(aircraft["order"], {"type": "MOVE", "path": []})
        damaged = (aircraft["health"], defender["health"])
        air_processor.process_air_orders(self.game)
        self.assertEqual((aircraft["health"], defender["health"]), damaged)
        self.assertEqual(self.target["owner"], "B")

    def test_ground_defender_and_aircraft_fire_even_when_both_destroyed(self):
        aircraft = self.combat_fixture(self.base, "Monoplane Bomber I", "A", attack=200,
            health=100, order={"type": "AIR_ATTACK", "target_id": 2})
        defender = self.combat_fixture(self.target, "Infantry Type 1910", "B", attack=200, health=100)
        air_processor.process_air_orders(self.game)
        self.assertLessEqual(aircraft["health"], 0)
        self.assertLessEqual(defender["health"], 0)
        self.assertEqual(self.base["units"], [])
        self.assertEqual(self.target["units"], [])
        self.assertEqual(self.target["owner"], "B")

    def test_tanks_cannot_damage_aircraft_during_actual_strikes(self):
        library = queries.get_unit_library()
        tank_name = next(name for name, stats in library.items()
            if queries.classify_unit_group(queries.get_base_unit_name(name), stats) == queries.UNIT_GROUP_TANKS)
        aircraft = self.combat_fixture(self.base, "Monoplane Bomber I", "A",
            order={"type": "AIR_ATTACK", "target_id": 2})
        tank = self.combat_fixture(self.target, tank_name, "B", attack=10000)
        air_processor.process_air_orders(self.game)
        self.assertEqual(aircraft["health"], aircraft["max_health"])
        self.assertLess(tank["health"], tank["max_health"])
        self.assertTrue(queries.is_air_unit(aircraft))

    def test_strike_fields_all_aircraft_but_keeps_garrison_terrain_width(self):
        terrain = next(name for name, width in c.COMBAT_WIDTH_BY_TERRAIN.items()
                       if width != c.COMBAT_WIDTH)
        self.target["terrain"] = terrain
        width = combat_rules.combat_width_for_terrain(terrain)
        slots = combat_rules.lane_slots(1, width)
        attackers = [self.combat_fixture(self.base, "Monoplane Bomber I", "A",
            order={"type": "AIR_ATTACK", "target_id": 2}) for _ in range(slots + 2)]
        defenders = [self.combat_fixture(self.target, "Infantry Type 1910", "B")
                      for _ in range(slots + 2)]
        air_processor.process_air_orders(self.game)
        for units, count in ((attackers, len(attackers)), (defenders, slots)):
            self.assertEqual(sum(u["health"] < u["max_health"] for u in units), count)
        self.assertTrue(all(queries.is_air_unit(u) for u in attackers))

    def test_strike_obeys_multiparty_lanes_and_leaves_bystanders_alone(self):
        self.game.world.nation_data["D"] = {"at_war_with": [], "name": "Neutral"}
        aircraft = self.combat_fixture(self.base, "Monoplane Bomber I", "A",
            order={"type": "AIR_ATTACK", "target_id": 2})
        defenders = [self.combat_fixture(self.target, "Infantry Type 1910", owner)
                     for owner in ("B", "C")]
        neutral = self.combat_fixture(self.target, "Infantry Type 1910", "D", attack=10000)
        battle = combat_rules.build_battle([[aircraft], defenders], self.game.world.nation_data,
            terrain=self.target["terrain"], convert_aircraft=False, air_mission_sides={0})
        self.assertEqual(len(battle.lanes), 2)
        expected = combat_rules.projected_incoming_damage(battle, self.game.world.nation_data)
        air_processor.process_air_orders(self.game)
        for unit in [aircraft] + defenders:
            self.assertAlmostEqual(unit["max_health"] - unit["health"], expected[id(unit)])
        self.assertEqual(neutral["health"], neutral["max_health"])

    def test_fort_protects_garrison_only_and_is_damaged_after_exchange(self):
        self.target["buildings"] = ["Fort Lvl 5"]
        level = queries.get_fort_level(self.target)
        aircraft = self.combat_fixture(self.base, "Monoplane Bomber I", "A",
            order={"type": "AIR_ATTACK", "target_id": 2})
        # An attacker stationed in its own fort must not get that fort's defense
        # while flying a strike over the enemy target.
        self.base["buildings"] = ["Fort Lvl 5"]
        defender = self.combat_fixture(self.target, "Infantry Type 1910", "B")
        bonus = queries.get_fort_defense_bonus(self.target, defender, self.game.world.nation_data,
                                               combat_active=True)
        damage = aircraft["attack"] * combat_rules.effective_damage_multiplier(aircraft, self.game.world.nation_data)
        air_processor.process_air_orders(self.game)
        self.assertAlmostEqual(defender["max_health"] - defender["health"], max(0, damage - bonus))
        self.assertAlmostEqual(aircraft["max_health"] - aircraft["health"], defender["attack"])
        self.assertEqual(queries.get_fort_level(self.target), level - 1)

    def test_empty_fort_still_takes_damage_from_a_completed_strike(self):
        self.target["buildings"] = ["Fort Lvl 5"]
        level = queries.get_fort_level(self.target)
        aircraft = self.attack()
        air_processor.process_air_orders(self.game)
        self.assertEqual(queries.get_fort_level(self.target), level - 1)
        self.assertIn(aircraft, self.base["units"])

    def test_only_capable_aircraft_damage_hostile_forts(self):
        for name, stats in queries.get_unit_library().items():
            if not stats.get("air_role"):
                continue
            with self.subTest(unit=name):
                self.base["units"] = []
                self.target["buildings"] = ["Fort Lvl 5"]
                before = queries.get_fort_level(self.target)
                attacker = self.attack(name)
                expected = before - int(queries.air_unit_can_damage_forts(attacker))
                air_processor.process_air_orders(self.game)
                self.assertEqual(queries.get_fort_level(self.target), expected)

    def test_mixed_wings_count_only_capable_fort_hits(self):
        self.target["buildings"] = ["Fort Lvl 5"]
        before = queries.get_fort_level(self.target)
        attackers = [self.attack(name) for name in ("Biplane Fighter I", "Monoplane Bomber I", "Jet Fighter I")]
        expected_hits = sum(queries.air_unit_can_damage_forts(u) for u in attackers)
        air_processor.process_air_orders(self.game)
        self.assertEqual(queries.get_fort_level(self.target), before - expected_hits)

    def test_fort_damage_capability_is_data_driven_even_for_fighters(self):
        attacker = self.attack("Biplane Fighter I")
        self.target["buildings"] = ["Fort Lvl 5"]
        before = queries.get_fort_level(self.target)
        library = dict(queries.get_unit_library())
        library[attacker["type"]] = dict(library[attacker["type"]], air_damages_forts=True)
        with patch.object(queries, "get_unit_library", return_value=library):
            air_processor.process_air_orders(self.game)
        self.assertEqual(queries.get_fort_level(self.target), before - 1)

    def test_capable_aircraft_cannot_damage_nonhostile_fort(self):
        self.target["owner"] = "A"
        self.target["buildings"] = ["Fort Lvl 5"]
        before = queries.get_fort_level(self.target)
        self.attack()
        air_processor.process_air_orders(self.game)
        self.assertEqual(queries.get_fort_level(self.target), before)

    def test_naval_defender_can_fire_back_during_a_strike_at_sea(self):
        sea = tile(self.game, 4, 40, water=True)
        aircraft = self.combat_fixture(self.base, "Monoplane Bomber I", "A",
            order={"type": "AIR_ATTACK", "target_id": sea["id"]})
        self.combat_fixture(sea, "Battleship I", "B")
        air_processor.process_air_orders(self.game)
        self.assertLess(aircraft["health"], aircraft["max_health"])
        self.assertIn(aircraft, self.base["units"])
        self.assertEqual(sea["owner"], "Ocean")

    def test_one_use_weapons_take_return_fire_and_are_consumed(self):
        for name in ("V1 Flying Bomb I", "V2 Rocket I"):
            with self.subTest(unit=name):
                self.base["units"] = []
                self.target["units"] = []
                weapon = self.combat_fixture(self.base, name, "A",
                    order={"type": "AIR_ATTACK", "target_id": 2})
                defender = self.combat_fixture(self.target, "Infantry Type 1910", "B")
                with patch.object(queries, "apply_unit_health_loss",
                                  wraps=queries.apply_unit_health_loss) as health_loss:
                    air_processor.process_air_orders(self.game)
                # Consumption clears health, so the health-loss call records the
                # defender's return fire. V2 immunity applies only to interception.
                self.assertTrue(any(call.args[0] is weapon and call.args[1] > 0
                                    for call in health_loss.call_args_list))
                self.assertLess(defender["health"], defender["max_health"])
                self.assertNotIn(weapon, self.base["units"])

    def test_once_only_returns_exact_base_and_retains_damage(self):
        attacker = self.attack()
        self.patrol()
        victim = wing(self.target, "Infantry Type 1910", "B")
        original_health = attacker["health"]
        air_processor.process_air_orders(self.game)
        self.assertIn(attacker, self.base["units"])
        self.assertLess(attacker["health"], original_health)
        damaged_health = victim["health"]
        air_processor.process_air_orders(self.game)
        self.assertEqual(victim["health"], damaged_health)
        self.assertEqual(attacker["order"], {"type": "MOVE", "path": []})
        self.assertEqual(self.target["owner"], "B")

    def test_all_attacking_wings_and_all_covering_fighters_share_one_battle(self):
        attackers = [self.attack() for _ in range(c.COMBAT_WIDTH)]
        defenders = [self.patrol() for _ in range(c.COMBAT_WIDTH)]
        build = combat_rules.build_battle
        with patch.object(combat_rules, "build_battle", wraps=build) as calls:
            air_processor.process_air_orders(self.game)
        self.assertEqual(calls.call_count, 1)
        self.assertEqual({id(u) for u in calls.call_args.args[0][0]},
                         {id(u) for u in attackers + defenders})
        battle = build([attackers + defenders], self.game.world.nation_data,
                       width=c.COMBAT_WIDTH, air_combat=True)
        self.assertEqual(len(battle.lanes), 1)
        self.assertEqual(len(battle.lanes[0].a.front), len(attackers))
        self.assertEqual(len(battle.lanes[0].b.front), len(defenders))
        self.assertEqual(battle.width, len(attackers + defenders))
        self.assertFalse(battle.lanes[0].a.reserve + battle.lanes[0].b.reserve)

    def test_three_hostile_air_sides_use_shared_lanes_without_width(self):
        self.attack()
        self.patrol()
        third_base = tile(self.game, 4, 70, owner="C")
        wing(third_base, "Monoplane Fighter I", "C", {"type": "AIR_PATROL"})
        battles = []
        build = combat_rules.build_battle
        def record(*args, **kwargs):
            battle = build(*args, **kwargs)
            battles.append(battle)
            return battle
        with patch.object(combat_rules, "build_battle", side_effect=record):
            air_processor.process_air_orders(self.game)
        self.assertEqual(len(battles[0].lanes), 3)
        self.assertTrue(all(battles[0].shares[id(unit)] == 2
                            for province in self.game.world.map_data.values() for unit in province["units"]))
        self.assertTrue(all(not side.reserve for lane in battles[0].lanes for side in (lane.a, lane.b)))

    def test_air_stack_curve_and_floor(self):
        breakpoint = c.AIR_STACK_EFFICIENCY_BREAKPOINT
        # The tolerance keeps float error from rounding an exact square up to the next count.
        floor_count = math.ceil(((c.AIR_STACK_LARGE_EFFICIENCY_BASE - c.AIR_STACK_MIN_ATTACK_EFFICIENCY)
                                / c.AIR_STACK_LARGE_EFFICIENCY_PENALTY) ** 2 + 1 - 1e-9)
        for count in (0, 1, 2, 3, 10, breakpoint - 1, breakpoint, breakpoint + 1,
                      26, floor_count - 1, floor_count, floor_count + 1, 100):
            with self.subTest(count=count):
                base, penalty = ((1.0, c.AIR_STACK_EFFICIENCY_PENALTY) if count <= breakpoint else
                                 (c.AIR_STACK_LARGE_EFFICIENCY_BASE, c.AIR_STACK_LARGE_EFFICIENCY_PENALTY))
                expected = max(c.AIR_STACK_MIN_ATTACK_EFFICIENCY,
                               base - penalty * max(0, count - 1) ** 0.5)
                self.assertAlmostEqual(queries.air_stack_attack_efficiency(count), expected)
        self.assertGreater(queries.air_stack_attack_efficiency(floor_count - 1), c.AIR_STACK_MIN_ATTACK_EFFICIENCY)
        self.assertAlmostEqual(queries.air_stack_attack_efficiency(floor_count), c.AIR_STACK_MIN_ATTACK_EFFICIENCY)

    def test_equal_aircraft_stacks_gain_total_attack_at_every_size(self):
        previous_attack = 0
        for count in range(1, 101):
            with self.subTest(count=count):
                total_attack = count * queries.air_stack_attack_efficiency(count)
                self.assertGreater(total_attack, previous_attack)
                previous_attack = total_attack

    def test_large_interceptions_scale_each_stack_and_damage_every_aircraft(self):
        breakpoint = c.AIR_STACK_EFFICIENCY_BREAKPOINT
        for attackers_count, defenders_count in ((1, 2), (3, 10), (breakpoint, breakpoint + 1),
                                                 (26, 30), (40, 2), (50, 51)):
            with self.subTest(attackers=attackers_count, defenders=defenders_count):
                self.base["units"] = []
                self.defender_base["units"] = []
                attackers = [self.combat_fixture(self.base, "Monoplane Bomber I", "A", health=100000,
                    order={"type": "AIR_ATTACK", "target_id": 2}) for _ in range(attackers_count)]
                defenders = [self.combat_fixture(self.defender_base, "Monoplane Bomber I", "B", health=100000,
                    order={"type": "AIR_PATROL"}) for _ in range(defenders_count)]
                air_processor.process_air_orders(self.game)
                for units, enemies in ((attackers, defenders), (defenders, attackers)):
                    incoming = sum(enemy["attack"] for enemy in enemies) * queries.air_stack_attack_efficiency(len(enemies))
                    for unit in units:
                        self.assertAlmostEqual(unit["max_health"] - unit["health"], incoming / len(units))

    def test_large_strike_scales_attack_before_defense_without_changing_saved_stats(self):
        count = c.COMBAT_WIDTH * 2
        attackers = [self.combat_fixture(self.base, "Monoplane Bomber I", "A", health=100000,
            order={"type": "AIR_ATTACK", "target_id": 2}) for _ in range(count)]
        defender = self.combat_fixture(self.target, "Infantry Type 1910", "B", health=100000, defense=17)
        attack = sum(unit["attack"] for unit in attackers) * queries.air_stack_attack_efficiency(count)
        battle = combat_rules.build_battle([attackers, [defender]], self.game.world.nation_data,
            terrain=self.target["terrain"], convert_aircraft=False, air_mission_sides={0})
        before = deepcopy(self.game.world.map_data)
        predicted = combat_rules.projected_incoming_damage(battle, self.game.world.nation_data)
        self.assertEqual(self.game.world.map_data, before)
        self.assertAlmostEqual(predicted[id(defender)], attack - defender["defense"])
        shots = combat_rules.exchange(battle, self.game.world.nation_data, with_sources=True)
        sources = next(sources for targets, _attack, sources in shots if targets == [defender])
        self.assertEqual({id(unit) for unit, _amount in sources}, {id(unit) for unit in attackers})
        self.assertAlmostEqual(sum(amount for _unit, amount in sources), attack)
        air_processor.process_air_orders(self.game)
        self.assertAlmostEqual(defender["max_health"] - defender["health"], predicted[id(defender)])
        saved = json.loads(json.dumps(queries.build_save_dict(self.game)))
        stored = saved["provinces"][self.base["json_key"]]["units"]
        for unit, restored in zip(attackers, stored):
            self.assertAlmostEqual(unit["max_health"] - unit["health"], predicted[id(unit)])
            self.assertEqual(restored["attack"], before[self.base["map_color"]]["units"][0]["attack"])

    def test_allied_aircraft_from_separate_bases_share_efficiency_and_neutrals_do_not(self):
        self.game.world.nation_data['A'].update(at_war_with=['B'])
        queries.set_country_faction(self.game.world.nation_data, 'A', 'Fixture Coalition')
        self.game.world.nation_data['C'].update(at_war_with=['B'])
        queries.set_country_faction(self.game.world.nation_data, 'C', 'Fixture Coalition')
        self.game.world.nation_data["B"]["at_war_with"] = ["A", "C"]
        self.game.world.nation_data["D"] = {"at_war_with": []}
        ally_base = tile(self.game, 4, 70, owner="C")
        attackers = [self.combat_fixture(base, "Monoplane Bomber I", owner, health=100000,
            order={"type": "AIR_ATTACK", "target_id": 2})
            for base, owner in ((self.base, "A"), (ally_base, "C")) for _ in range(10)]
        neutral = self.combat_fixture(ally_base, "Monoplane Bomber I", "D", health=100000)
        defender = self.combat_fixture(self.target, "Infantry Type 1910", "B", attack=0, health=100000)
        air_processor.process_air_orders(self.game)
        expected = sum(unit["attack"] for unit in attackers) * queries.air_stack_attack_efficiency(len(attackers))
        self.assertAlmostEqual(defender["max_health"] - defender["health"], expected)
        self.assertEqual(neutral["health"], neutral["max_health"])

    def test_hostile_stacks_have_separate_efficiency_and_split_attack_across_lanes(self):
        units = {owner: [self.combat_fixture(self.base, "Monoplane Bomber I", owner, health=100000)
                         for _ in range(count)] for owner, count in (("A", 10), ("B", 3), ("C", 2))}
        battle = combat_rules.build_battle([sum(units.values(), [])], self.game.world.nation_data,
                                           air_combat=True, width=1)
        self.assertEqual(battle.width, sum(len(stack) for stack in units.values()))
        shots = combat_rules.exchange(battle, self.game.world.nation_data, with_sources=True)
        for owner, stack in units.items():
            total = sum(amount for _targets, _attack, sources in shots
                        for unit, amount in sources if unit["owner"] == owner)
            self.assertAlmostEqual(total, sum(unit["attack"] for unit in stack)
                                   * queries.air_stack_attack_efficiency(len(stack)))
            self.assertTrue(all(battle.shares[id(unit)] == 2 for unit in stack))

    def test_strike_recalculates_efficiency_after_interception_losses(self):
        weak = self.combat_fixture(self.base, "Monoplane Bomber I", "A", health=1,
            order={"type": "AIR_ATTACK", "target_id": 2})
        survivors = [self.combat_fixture(self.base, "Monoplane Bomber I", "A", health=100000,
            order={"type": "AIR_ATTACK", "target_id": 2}) for _ in range(2)]
        self.combat_fixture(self.defender_base, "Monoplane Bomber I", "B", health=100000,
            order={"type": "AIR_PATROL"})
        defender = self.combat_fixture(self.target, "Infantry Type 1910", "B", attack=0, health=100000)
        air_processor.process_air_orders(self.game)
        self.assertLessEqual(weak["health"], 0)
        expected = sum(unit["attack"] * combat_rules.effective_damage_multiplier(unit, self.game.world.nation_data)
                       for unit in survivors) * queries.air_stack_attack_efficiency(len(survivors))
        self.assertAlmostEqual(defender["max_health"] - defender["health"], expected)

    def test_fighter_multiplier_only_against_air_and_not_transports(self):
        fighter = wing(self.base, "Monoplane Fighter I")
        aircraft = wing(self.target, "Monoplane Bomber I", "B")
        ground = wing(self.target, "Infantry Type 1910", "B")
        air_attack = combat_rules.damage_shots([fighter], [aircraft], air_to_air=True)[0][1]
        ground_attack = combat_rules.damage_shots([fighter], [ground])[0][1]
        self.assertAlmostEqual(air_attack, ground_attack * queries.air_unit_stats(fighter)["air_attack_multiplier"])
        queries.load_transport(aircraft, "Convoy")
        self.assertEqual(combat_rules.damage_shots([fighter], [aircraft])[0][1], ground_attack)

    def test_canonical_tanks_category_is_immune_but_infantry_is_not(self):
        plane = self.attack()
        # Isolate category immunity from the aircraft's tunable armor.
        plane["defense"] = 0
        library = queries.get_unit_library()
        tank_name = next(name for name, stats in library.items()
                         if queries.classify_unit_group(queries.get_base_unit_name(name), stats) == queries.UNIT_GROUP_TANKS)
        tank = wing(self.target, tank_name, "B")
        infantry = wing(self.target, "Infantry Type 1910", "B")
        for attacker, expected in ((tank, 0), (infantry, infantry["attack"])):
            before = plane["health"]
            for targets, damage in combat_rules.damage_shots([attacker], [plane]):
                combat_processor.apply_group_damage(damage, targets)
            self.assertEqual(before - plane["health"], expected)

    def test_ships_deal_full_damage_and_submarines_none_to_every_aircraft(self):
        library = queries.get_unit_library()
        ships = [name for name in library if queries.is_naval_unit(name)] + ["Convoy"]
        self.assertTrue(any(queries.is_submarine_unit(name) for name in ships))
        aircraft = [{"type": name} for name, stats in library.items() if stats.get("air_role")]
        for name in ships:
            expected = 0 if queries.is_submarine_unit(name) else 1
            with self.subTest(ship=name):
                self.assertEqual({queries.unit_target_damage_multiplier({"type": name}, plane) for plane in aircraft}, {expected})
                self.assertEqual(queries.unit_target_damage_multiplier({"type": name}, {"type": "Battleship I"}), 1)

    def test_ships_and_submarines_fire_back_at_strikes_by_the_shared_rule(self):
        for name, share in (("Battleship I", 1), ("Submarine I", 0)):
            with self.subTest(ship=name):
                self.base["units"] = []
                sea = tile(self.game, 4, 40, water=True)
                aircraft = self.combat_fixture(self.base, "Monoplane Bomber I", "A",
                    order={"type": "AIR_ATTACK", "target_id": sea["id"]})
                ship = self.combat_fixture(sea, name, "B")
                attack = ship["attack"] * combat_rules.effective_damage_multiplier(ship, self.game.world.nation_data, province=sea)
                air_processor.process_air_orders(self.game)
                self.assertAlmostEqual(aircraft["max_health"] - aircraft["health"], attack * share)
                self.assertLess(ship["health"], ship["max_health"])

    def test_bombardment_obeys_tank_category_immunity(self):
        rocket = self.attack("V2 Rocket I")
        gun = wing(self.target, "WW1 Railroad Gun I", "B")
        self.target["neighbors"] = [1]
        gun["order"] = {"type": "BOMBARD", "target_id": 1}
        health = rocket["health"]
        self.assertEqual(queries.classify_unit_group(queries.get_base_unit_name(gun["type"]),
            queries.get_unit_library()[gun["type"]]), queries.UNIT_GROUP_TANKS)
        combat_processor.process_bombardments(self.game)
        self.assertEqual(rocket["health"], health)

    def test_ground_combat_destroys_aircraft_before_damage(self):
        aircraft = self.attack("V2 Rocket I")
        original = dict(aircraft)
        tank = wing(self.base, "WW1 Tank I", "B")
        combat_processor.process_combat(self.game)
        self.assertEqual(aircraft["health"], 0)
        self.assertNotIn(aircraft, self.base["units"])
        self.assertEqual(aircraft["type"], original["type"])
        self.assertNotIn("original_type", aircraft)
        self.assertEqual(tank["health"], tank["max_health"])

    def test_ground_preview_projects_destruction_without_mutating(self):
        aircraft = self.attack()
        tank = wing(self.base, "WW1 Tank I", "B")
        before = dict(aircraft)
        battle = combat_rules.build_battle([[aircraft, tank]], self.game.world.nation_data)
        self.assertEqual(battle.profiles[id(aircraft)]["health"], 0)
        self.assertEqual(battle.profiles[id(aircraft)]["attack"], 0)
        self.assertEqual(battle.lanes, [])
        self.assertEqual(combat_rules.projected_incoming_damage(battle, self.game.world.nation_data)[id(aircraft)], aircraft["max_health"])
        self.assertEqual(aircraft, before)

    def test_interceptions_repeat_in_requested_force_strength_order(self):
        third_target = tile(self.game, 4, 80, owner="B")
        for priority, expected_first in (("WEAKEST", 2), ("STRONGEST", 4)):
            with self.subTest(priority=priority):
                self.base["units"] = []
                self.defender_base["units"] = []
                self.attack()
                wing(self.base, order={"type": "AIR_ATTACK", "target_id": third_target["id"]})
                wing(self.base, order={"type": "AIR_ATTACK", "target_id": third_target["id"]})
                defender = self.patrol(priority)
                defender["health"] = defender["max_health"] = sum(
                    unit["attack"] for unit in self.base["units"]) * 2
                seen = []
                real = combat_rules.build_battle
                def record(sides, *args, **kwargs):
                    seen.append((next(u["order"]["target_id"] for u in sides[0]
                                      if u["order"]["type"] == "AIR_ATTACK"), defender["health"]))
                    return real(sides, *args, **kwargs)
                with patch.object(combat_rules, "build_battle", side_effect=record):
                    air_processor.process_air_orders(self.game)
                self.assertEqual(seen[0][0], expected_first)
                self.assertEqual(len(seen), 2)
                self.assertLess(seen[1][1], seen[0][1])

    def test_overlapping_coverage_respects_every_compatible_priority(self):
        middle = tile(self.game, 4, 80, owner="B")
        other_base = tile(self.game, 5, 100, owner="B")
        weakest = tile(self.game, 6, 120, owner="B")
        for target, count in ((self.target, 2), (middle, 3), (weakest, 1)):
            for _ in range(count):
                wing(self.base, order={"type": "AIR_ATTACK", "target_id": target["id"]})
        first = self.patrol()
        second = wing(other_base, "Monoplane Fighter I", "B", {"type": "AIR_PATROL"})
        for defender in (first, second):
            defender["health"] = defender["max_health"] = sum(
                unit["attack"] for unit in self.base["units"]) * 2
        real_targets = queries.get_air_targets
        real_build = combat_rules.build_battle
        seen = []
        def coverage(game, unit, base, kind):
            if kind == "AIR_PATROL":
                return {2, 4} if unit is first else {4, 6}
            return real_targets(game, unit, base, kind)
        def record(sides, *args, **kwargs):
            seen.append(next(unit["order"]["target_id"] for unit in sides[0]
                             if unit["order"]["type"] == "AIR_ATTACK"))
            return real_build(sides, *args, **kwargs)
        with patch.object(queries, "get_air_targets", side_effect=coverage), \
                patch.object(combat_rules, "build_battle", side_effect=record):
            air_processor.process_air_orders(self.game)
        self.assertEqual(seen, [2, 6, 4])

    def test_fixture_interception_immunity_and_consumption(self):
        for name, intercepted in (("V1 Flying Bomb I", True), ("V2 Rocket I", False)):
            with self.subTest(unit=name):
                self.base["units"] = []
                self.defender_base["units"] = []
                attacker = self.attack(name)
                self.patrol()
                with patch.object(combat_rules, "build_battle", wraps=combat_rules.build_battle) as build:
                    air_processor.process_air_orders(self.game)
                self.assertEqual(bool(build.call_count), intercepted)
                self.assertNotIn(attacker, self.base["units"])

    def test_destroyed_aircraft_has_no_ground_impact(self):
        attacker = self.attack("V1 Flying Bomb I")
        attacker["health"] = 1
        self.patrol()
        victim = wing(self.target, "Infantry Type 1910", "B")
        health = victim["health"]
        self.target["buildings"] = ["Fort Lvl 5"]
        fort_level = queries.get_fort_level(self.target)
        air_processor.process_air_orders(self.game)
        self.assertEqual(victim["health"], health)
        self.assertEqual(queries.get_fort_level(self.target), fort_level)
        self.assertNotIn(attacker, self.base["units"])

    def test_convoy_roundtrip_retains_fraction_and_original_type(self):
        unit = self.attack("V2 Rocket I")
        self.base["is_coastal"] = True
        unit["health"] *= 0.6
        unit["order"] = queries.air_conversion_order(unit)
        movement_processor.process_unit_maintenance_orders(self.game, order_types={"CONVERT"})
        self.assertTrue(queries.is_air_transport(unit))
        self.assertAlmostEqual(unit["health"] / unit["max_health"], 0.6)
        unit["health"] *= 0.5
        unit["order"] = queries.air_conversion_order(unit)
        movement_processor.process_unit_maintenance_orders(self.game, order_types={"CONVERT"})
        self.assertEqual(unit["type"], "V2 Rocket I")
        self.assertAlmostEqual(unit["health"] / unit["max_health"], 0.3)
        self.assertNotIn("original_type", unit)

    def test_one_use_restrictions_and_full_strike_range(self):
        for name in ("V1 Flying Bomb I", "V2 Rocket I"):
            unit = self.attack(name)
            for kind in ("AIR_PATROL", "AIR_REPOSITION"):
                with self.subTest(unit=name, kind=kind), self.assertRaises(ValueError):
                    queries.canonical_air_order(self.game, unit, self.base, {"type": kind, "target_id": 2})
            self.assertEqual(queries.air_order_radius(unit, "AIR_ATTACK"), queries.air_unit_stats(unit)["air_range_px"])


@fast_tournament_crypto()
class AirIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.content_library = queries.get_unit_library()
        self.content_tree = queries.get_tech_tree()
        install_air_fixture(self)
        self.game = world()
        self.base = tile(self.game, 1, 8)
        self.target = tile(self.game, 2, 30, owner="B")
        self.base["neighbors"] = [2]
        self.target["neighbors"] = [1]
        self.plane = wing(self.base)

    def test_multiplayer_draft_allows_large_stacks_and_uses_scaled_resolution(self):
        self.base["units"] = []
        self.target["units"] = []
        aircraft = [wing(self.base) for _ in range(c.COMBAT_WIDTH * 2)]
        for unit in aircraft:
            unit.update(attack=80, defense=0, health=100000, max_health=100000)
        defender = wing(self.target, "Infantry Type 1910", "B")
        defender.update(attack=0, defense=0, health=100000, max_health=100000)
        order = {"type": "AIR_ATTACK", "target_id": 2}
        commands = MapRealtimeDriver(self.game).validate_draft("A", [
            {"type": "unit_order", "province_id": 1, "unit_index": index,
             "unit_id": unit["unit_id"], "order": order} for index, unit in enumerate(aircraft)])
        for unit, command in zip(aircraft, commands):
            unit["order"] = command["order"]
        expected = sum(unit["attack"] for unit in aircraft) * queries.air_stack_attack_efficiency(len(aircraft))
        air_processor.process_air_orders(self.game)
        self.assertAlmostEqual(defender["max_health"] - defender["health"], expected)

    def test_listed_strike_boundary_agrees_in_ai_networks_and_resolution(self):
        radius = queries.air_unit_stats(self.plane)["air_range_px"]
        target = tile(self.game, 3, int(self.base["center"][0] + radius), owner="B")
        enemy = wing(target, "Infantry Type 1910", "B")
        order = {"type": "AIR_ATTACK", "target_id": target["id"]}
        canonical = queries.canonical_air_order(self.game, self.plane, self.base, order)
        self.assertIn(canonical, ai_air_orders.legal_air_candidates(self.game, self.plane, self.base))
        command = {"type": "unit_order", "province_id": self.base["id"], "unit_index": 0,
                   "unit_id": self.plane["unit_id"], "order": order}
        self.assertEqual(MapRealtimeDriver(self.game).validate_draft("A", [command])[0]["order"], canonical)
        self.plane["order"] = canonical
        health = enemy["health"]
        air_processor.process_air_orders(self.game)
        self.assertLess(enemy["health"], health)
        self.assertIn(self.plane, self.base["units"])
        self.assertNotIn(self.plane, target["units"])

    def test_legacy_patrol_defaults_and_save_transport_roundtrip(self):
        fighter = wing(self.base, "Biplane Fighter I", order={"type": "AIR_PATROL"})
        queries.normalize_air_orders(self.game.world.map_data)
        self.assertEqual(fighter["order"]["priority"], queries.AIR_DEFAULT_PRIORITY)
        queries.load_transport(self.plane, "Convoy")
        saved = json.loads(json.dumps(queries.build_save_dict(self.game)))
        recovered = saved["provinces"][self.base["json_key"]]["units"]
        queries.revert_transport(recovered[0])
        self.assertEqual(recovered[0]["type"], "Monoplane Bomber I")
        self.assertTrue(queries.air_unit_can_damage_forts(recovered[0]))
        self.assertNotIn("air_damages_forts", recovered[0])
        self.assertEqual(recovered[1]["order"], fighter["order"])
        self.assertNotIn("_air_geometry", saved)

    def test_placeholder_migration_is_idempotent_and_preserves_damage(self):
        self.plane.update(max_health=1000, health=250, attack=100)
        queries.refresh_unit_stats(self.game.world.map_data, {}, queries.get_unit_library())
        self.assertEqual(self.plane["attack"], queries.get_unit_library()[self.plane["type"]]["attack"])
        self.assertAlmostEqual(self.plane["health"] / self.plane["max_health"], 0.25)
        before = dict(self.plane)
        queries.refresh_unit_stats(self.game.world.map_data, {}, queries.get_unit_library())
        self.assertEqual(self.plane, before)

    def test_ai_candidates_are_canonical_and_heuristic_issues_attack(self):
        # Something worth hitting: a strike on empty ground destroys nothing,
        # and the AI only flies strikes with a positive projected exchange.
        defender = wing(self.target, "Infantry Type 1910", "B")
        defender.update(attack=0, defense=0)
        candidates = ai_air_orders.legal_air_candidates(self.game, self.plane, self.base)
        for order in candidates:
            self.assertEqual(order, queries.canonical_air_order(self.game, self.plane, self.base, order))
        with patch("map_logic.ai.ai_handler.call_llm", create=True) as llm:
            ai_air_orders.assign_air_orders(self.game, "A", [(self.plane, self.base)])
            llm.assert_not_called()
        self.assertEqual(self.plane["order"]["type"], "AIR_ATTACK")

    def test_ui_strike_and_patrol_enforce_ownership_and_tactical_permission(self):
        screen = bare_orders_screen()
        screen.map_screen = self.game
        screen.read_only = False
        screen.refresh_ui = Mock()
        screen._mark_draft_changed = Mock()
        self.game.show_feedback = Mock()
        screen.target_province = self.base
        screen.bombarding_unit_province = self.base
        fighter = wing(self.base, "Biplane Fighter I")
        screen.set_air_mission(fighter, self.base, "WEAKEST")
        self.assertEqual(fighter["order"]["priority"], queries.AIR_DEFAULT_PRIORITY)
        screen.set_air_mission(fighter, self.base, "STRONGEST")
        self.assertEqual(fighter["order"]["priority"], "STRONGEST")
        self.game.session.tactical_mode = True
        self.game.session.player_unit = self.plane
        before = dict(fighter["order"])
        screen.set_air_mission(fighter, self.base, "NONE")
        self.assertEqual(fighter["order"], before)
        screen.set_bombard_target(0, self.target, self.base)
        self.assertNotEqual(self.plane["order"]["type"], "AIR_ATTACK")
        self.game.session.player_country = "Spectator"
        self.plane["order"] = {}
        screen.set_bombard_target(0, self.target, self.base)
        self.assertEqual(self.plane["order"], {})

    def test_realtime_air_orders_authority_and_malformed_input(self):
        driver = MapRealtimeDriver(self.game)
        command = {"type": "unit_order", "province_id": 1, "unit_index": 0,
                   "order": {"type": "AIR_ATTACK", "target_id": 2}}
        canonical = driver.validate_draft("A", [command])[0]
        self.assertEqual(canonical["order"]["base_id"], 1)
        self.assertEqual(self.plane["order"]["type"], "MOVE")
        with self.assertRaises(RealtimeError):
            driver.validate_draft("B", [command])
        for order in ({"type": "AIR_ATTACK", "target_id": True},
                      {"type": "AIR_ATTACK", "target_id": 999},
                      {"type": "AIR_ATTACK", "target_id": 2, "base_id": 2},
                      {"type": ["AIR_ATTACK"]}, {"type": "AIR_PATROL", "priority": "INVALID"}):
            with self.subTest(order=order), self.assertRaises(RealtimeError):
                driver.validate_draft("A", [dict(command, order=order)])
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [command, command])

    @policy_fixtures({"id": "range_fixture", "effects": {"aircraft_range": 1.25}})
    def test_range_policy_extends_strike_range_until_cancellation(self):
        policy_id = "range_fixture"
        nation_data = self.game.world.nation_data
        politics.set_axis_value(nation_data, "A", politics.STRATEGY, 3)
        kind = "AIR_ATTACK"
        normal_radius = queries.air_order_radius(self.plane, kind, context=self.game)
        boost = politics.policy(policy_id)["effects"]["aircraft_range"]
        target = tile(self.game, 3, int(self.base["center"][0] + normal_radius * (1 + boost) / 2), owner="B")
        order = {"type": kind, "target_id": target["id"]}
        command = {"type": "unit_order", "province_id": 1, "unit_index": 0, "order": order}
        driver = MapRealtimeDriver(self.game)
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [command])

        self.assertTrue(politics.activate_or_cancel_policy(nation_data, "A", policy_id))
        self.assertEqual(queries.air_order_radius(self.plane, kind, context=self.game), normal_radius)
        for _ in range(c.POLICY_ACTIVATION_TURNS):
            politics.tick(self.game)
        self.assertAlmostEqual(queries.air_order_radius(self.plane, kind, context=self.game), normal_radius * boost)
        self.assertIn(target["id"], queries.get_air_targets(self.game, self.plane, self.base, kind))

        cancel = {"type": "country_preferences", "political_drift": 0,
                  politics.POLICY_KEY: {policy_id: {"status": politics.POLICY_CANCELLING}}}
        draft = driver.validate_draft("A", [cancel, command])
        driver.apply_validated_drafts({"A": draft})
        self.assertEqual(self.plane["order"]["target_id"], target["id"])
        politics.tick(self.game)
        air_processor.process_air_orders(self.game)
        self.assertEqual(self.plane["order"]["type"], "MOVE")

    @policy_fixtures({"id": "land_speed_fixture", "effects": {"land_speed": 2}})
    def test_realtime_cancelling_land_speed_policy_refreshes_host_unit_stats(self):
        policy_id = "land_speed_fixture"
        nation_data = self.game.world.nation_data
        infantry = wing(self.base, "Infantry Type 1910")
        baseline_speed = infantry["speed"]
        self.assertTrue(politics.activate_or_cancel_policy(nation_data, "A", policy_id))
        for _ in range(c.POLICY_ACTIVATION_TURNS):
            politics.tick(self.game)
        queries.apply_library_stats(infantry, queries.get_unit_library(), nation_data)
        infantry["health"] = infantry["max_health"] * 0.5

        driver = MapRealtimeDriver(self.game)
        command = {"type": "country_preferences", "political_drift": 0,
                   politics.POLICY_KEY: {policy_id: {"status": politics.POLICY_CANCELLING}}}
        draft = driver.validate_draft("A", [command])
        self.assertGreater(infantry["speed"], baseline_speed)
        driver.apply_validated_drafts({"A": draft})

        self.assertEqual(infantry["speed"], baseline_speed)
        self.assertEqual(politics.policy_state(nation_data, "A", policy_id)["status"], politics.POLICY_CANCELLING)
        self.assertAlmostEqual(infantry["health"] / infantry["max_health"], 0.5)

    def test_realtime_strike_return_fire_occurs_only_at_server_resolution(self):
        from map_logic.system32 import turn_processor
        self.target["buildings"] = ["Fort Lvl 5"]
        fort_level = queries.get_fort_level(self.target)
        defender = wing(self.target, "Infantry Type 1910", "B")
        self.plane["defense"] = 0
        before = self.plane["health"]
        driver = MapRealtimeDriver(self.game)
        command = {"type": "unit_order", "province_id": 1, "unit_index": 0,
                   "order": {"type": "AIR_ATTACK", "target_id": 2}}
        draft = driver.validate_draft("A", [command])
        self.assertEqual(self.plane["health"], before)
        self.assertEqual(self.plane["order"]["type"], "MOVE")
        self.assertEqual(queries.get_fort_level(self.target), fort_level)
        async def resolve_air(game):
            air_processor.process_air_orders(game)
        # Exercise command application and the server's turn hook, isolating
        # the air phase from unrelated economy and diplomacy requirements.
        with patch.object(turn_processor, "prepare_turn", new_callable=AsyncMock), \
                patch.object(turn_processor, "resolve_turn_logic", side_effect=resolve_air):
            driver.process_turn({"A": draft})
        self.assertLess(self.plane["health"], before)
        self.assertIn(self.plane, self.base["units"])
        self.assertLess(defender["health"], defender["max_health"])
        self.assertEqual(queries.get_fort_level(self.target), fort_level - 1)

    def test_realtime_air_drafts_reject_stale_locked_and_nonplanning_turns(self):
        driver = MapRealtimeDriver(self.game)
        session = RealtimeSession(RealtimeConfig("air-test", {}, 2, 5, 10), ["A", "B"], "Host", driver)
        host = session.players[session.host_id]
        host.country_id = "A"
        commands = [{"type": "unit_order", "province_id": 1, "unit_index": 0,
                     "order": {"type": "AIR_ATTACK", "target_id": 2}}]
        with self.assertRaises(RealtimeError):
            session.sync_draft(host.player_id, session.turn_number, commands)
        session.phase = "TURN"
        session.sync_draft(host.player_id, session.turn_number, commands)
        self.assertEqual(host.draft[0]["order"]["type"], "AIR_ATTACK")
        self.assertEqual(self.plane["order"]["type"], "MOVE")
        with self.assertRaises(RealtimeError):
            session.sync_draft(host.player_id, session.turn_number + 1, commands)
        host.submitted = True
        with self.assertRaises(RealtimeError):
            session.sync_draft(host.player_id, session.turn_number, commands)

    def test_snapshot_hides_orders_and_fogged_units_including_initial_geometry(self):
        enemy = wing(self.target, "Monoplane Fighter I", "B", {"type": "AIR_PATROL"})
        remote = tile(self.game, 3, 1000, owner="B")
        hidden = wing(remote, "V2 Rocket I", "B")
        saved = queries.build_save_dict(self.game)
        saved["_raw_map_data"] = {p["json_key"]: dict(p) for p in self.game.world.map_data.values()}
        projected = queries.player_snapshot_projection(self.game, saved, "A")
        self.assertEqual(projected["provinces"][remote["json_key"]]["units"], [])
        self.assertNotIn("order", projected["provinces"][self.target["json_key"]]["units"][0])
        self.assertEqual(projected["_raw_map_data"][remote["json_key"]]["units"], [])
        self.assertIn("order", enemy)
        self.assertIn(hidden, remote["units"])
        server = object.__new__(RealtimeServer)
        server.session = SimpleNamespace(driver=MapRealtimeDriver(self.game),
            players={"guest": SimpleNamespace(country_id="A")})
        payload = server._project_payload({"state": {"game_state": saved}}, "guest")
        self.assertEqual(payload["state"]["game_state"], projected)

    def test_realtime_stable_id_handles_filtered_client_index(self):
        foreign = wing(self.base, "Monoplane Bomber I", "B")
        self.game.world.nation_data["A"]["at_war_with"] = ["C"]
        self.game.world.nation_data["B"]["at_war_with"] = ["C"]
        self.base["units"] = [foreign, self.plane]
        self.target["owner"] = "C"
        command = {"type": "unit_order", "province_id": 1, "unit_index": 0,
            "unit_id": self.plane["unit_id"], "order": {"type": "AIR_ATTACK", "target_id": 2}}
        canonical = MapRealtimeDriver(self.game).validate_draft("A", [command])[0]
        self.assertEqual(canonical["unit_index"], 1)

    def test_tournament_command_roundtrip_retains_host_stats_and_position(self):
        self.target["buildings"] = ["Fort Lvl 5"]
        fort_level = queries.get_fort_level(self.target)
        defender = wing(self.target, "Infantry Type 1910", "B")
        self.plane["defense"] = 0
        self.plane["order"] = {"type": "AIR_ATTACK", "base_id": 1, "target_id": 2}
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "air.gd5move")
            tournament_files.export_move_file(self.game, path, "player-key")
            with open(path) as f:
                data = tournament_files.decrypt_dict(json.load(f)["data"], "player-key")
            orders = [command for command in data["player_intents"] if command["type"] == "unit_order"]
            self.assertEqual([order["unit_id"] for order in orders], [self.plane["unit_id"]])
            self.assertNotIn("provinces", data)
            self.plane["order"] = {}
            health = self.plane["health"]
            with patch.object(tournament_files, "run_with_progress", synchronous_progress):
                result = tournament_files.load_move_files(self.game, [path, path], {"A": "player-key"})
            self.assertEqual(result["loaded"], 1)
            self.assertEqual(result["rejected"], 1)
            self.assertEqual(self.plane["health"], health)
            self.assertIs(self.base["units"][0], self.plane)
            self.assertEqual(self.plane["order"]["type"], "AIR_ATTACK")
            self.assertEqual(queries.get_fort_level(self.target), fort_level)
            air_processor.process_air_orders(self.game)
            self.assertLess(self.plane["health"], health)
            self.assertLess(defender["health"], defender["max_health"])
            self.assertIn(self.plane, self.base["units"])
            self.assertEqual(queries.get_fort_level(self.target), fort_level - 1)

    def test_tactical_ai_preserves_the_commanded_aircraft_order(self):
        self.game.session.tactical_mode = True
        self.game.session.player_unit = self.plane
        self.plane["order"] = {"type": "AIR_ATTACK", "target_id": 2, "base_id": 1}
        before = dict(self.plane["order"])
        collected, _provinces = ai_movement._reset_orders_and_collect_units(self.game, ["A"])
        self.assertNotIn((self.plane, self.base), collected["A"])
        ai_air_orders.assign_air_orders(self.game, "A", [(self.plane, self.base)])
        self.assertEqual(self.plane["order"], before)

    def test_tournament_stale_air_move_is_rejected_without_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "stale.gd5move")
            self.plane["order"] = {"type": "AIR_ATTACK", "base_id": 1, "target_id": 2}
            tournament_files.export_move_file(self.game, path, "player-key")
            self.game.world.time_manager.total_turns += 1
            self.plane["order"] = {}
            with patch.object(tournament_files, "run_with_progress", synchronous_progress):
                result = tournament_files.load_move_files(self.game, [path], {"A": "player-key"})
            self.assertEqual(result["rejected"], 1)
            self.assertEqual(self.plane["order"], {})

    def test_fighter_ground_strike_never_receives_air_bonus(self):
        attacker = wing(self.base, "Monoplane Fighter I", order={"type": "AIR_ATTACK", "target_id": 2})
        based_enemy = wing(self.target, "Monoplane Bomber I", "B")
        # Isolate the air bonus from the target's tunable armor.
        based_enemy["defense"] = 0
        before = based_enemy["health"]
        expected = attacker["attack"] * combat_rules.effective_damage_multiplier(attacker, self.game.world.nation_data)
        air_processor.process_air_orders(self.game)
        self.assertAlmostEqual(before - based_enemy["health"], expected)
        self.assertTrue(queries.is_air_unit(based_enemy))

    def test_regeneration_preserves_air_stats_and_research_contract(self):
        from data.generators.generate_data import build_unit_data_text, build_research_template_text
        regenerated_units = json.loads(build_unit_data_text())
        regenerated_tree = json.loads(build_research_template_text())
        for name, stats in self.content_library.items():
            if stats.get("air_role"):
                self.assertEqual(regenerated_units[name], stats)
        for key, entry in self.content_tree.items():
            if entry.get("category") == "AIR":
                self.assertEqual(regenerated_tree[key], entry)


class AirGroundTransportTests(unittest.TestCase):
    def setUp(self):
        install_air_fixture(self)
        self.game = world()
        self.base = tile(self.game, 1, 8)
        self.base["is_coastal"] = True
        self.land = tile(self.game, 2, 30)
        self.sea = tile(self.game, 3, 50, water=True)
        self.base["neighbors"] = [2, 3]
        self.land["neighbors"] = [1]
        self.sea["neighbors"] = [1]

    def test_ground_casualty_estimates_share_hostility_checks_and_refresh_each_battle(self):
        self.game.world.nation_data["C"]["at_war_with"] = []
        for country in ("A", "B"):
            self.game.world.nation_data[country]["at_war_with"].remove("C")
        aircraft = [wing(self.base) for _ in range(30)]
        neutral = [wing(self.base, owner="C") for _ in range(30)]
        volunteer = wing(self.base)
        volunteer["volunteer_host"] = "C"
        neutral.append(volunteer)
        carried = wing(self.base)
        queries.load_transport(carried, "Convoy")
        aircraft.append(carried)
        for hostile in (False, True):
            if hostile:
                wing(self.base, "Infantry Type 1910", "B")
            before = deepcopy(self.base["units"])
            with patch.object(queries, "aircraft_caught_in_ground_combat",
                              wraps=queries.aircraft_caught_in_ground_combat) as caught:
                battle = combat_rules.build_battle([self.base["units"]], self.game.world.nation_data)
            self.assertEqual(caught.call_count, 2)
            for unit in aircraft:
                profile = battle.profiles.get(id(unit), unit)
                self.assertEqual(profile["health"], 0 if hostile else unit["health"])
            for unit in neutral:
                self.assertNotIn(id(unit), battle.profiles)
            self.assertEqual(self.base["units"], before)

    def test_ground_casualty_cache_keeps_meeting_endpoints_separate(self):
        left = [wing(self.base) for _ in range(20)]
        right = [wing(self.land) for _ in range(20)]
        enemy = wing(self.base, "Infantry Type 1910", "B")
        before = deepcopy(left + right)
        with patch.object(queries, "aircraft_caught_in_ground_combat",
                          wraps=queries.aircraft_caught_in_ground_combat) as caught:
            battle = combat_rules.build_battle([left + [enemy], right], self.game.world.nation_data)
        self.assertEqual(caught.call_count, 2)
        for unit in left:
            self.assertNotIn(id(unit), battle.profiles)
        for unit in right:
            self.assertEqual(battle.profiles[id(unit)]["health"], 0)
        self.assertEqual(left + right, before)

    def test_air_conversion_and_multiplayer_validation_accept_only_convoys(self):
        for name, stats in queries.get_unit_library().items():
            if not stats.get("air_role"):
                continue
            with self.subTest(unit=name):
                self.base["units"] = []
                unit = wing(self.base, name)
                order = queries.air_conversion_order(unit)
                self.assertEqual(order["to"], "Convoy")
                driver = MapRealtimeDriver(self.game)
                command = {"type": "unit_order", "province_id": 1, "unit_index": 0,
                           "unit_id": unit["unit_id"], "order": order}
                self.assertEqual(driver.validate_draft("A", [command])[0]["order"], order)
                bad = dict(order, to="Truck")
                with self.assertRaises(RealtimeError):
                    driver.validate_draft("A", [dict(command, order=bad)])
                with self.assertRaises(ValueError):
                    queries.load_transport(unit, "Truck")
                self.assertFalse(queries.is_air_transport(unit))

    def test_conversion_coast_and_unloading_land_requirements(self):
        unit = wing(self.land)
        with self.assertRaises(ValueError):
            queries.canonical_unit_order(self.game, "A", self.land, unit, queries.air_conversion_order(unit))
        unit["order"] = queries.air_conversion_order(unit)
        movement_processor.process_unit_maintenance_orders(self.game, order_types={"CONVERT"})
        self.assertTrue(queries.is_air_unit(unit))
        queries.load_transport(unit, "Convoy")
        with self.assertRaises(ValueError):
            queries.canonical_unit_order(self.game, "A", self.sea, unit, queries.air_conversion_order(unit))

    def test_ui_and_editor_conversion_use_convoys(self):
        from screens.editors.brush_screens import Convoy_Converter_Screen
        unit = wing(self.base)
        self.game.show_feedback = Mock()
        self.game.queue_editor_visual_refresh = Mock()
        screen = bare_orders_screen()
        screen.map_screen = self.game
        screen.target_province = self.base
        screen.read_only = False
        screen.refresh_ui = Mock()
        screen._mark_draft_changed = Mock()
        screen.convert_unit(0, self.base)
        self.assertEqual(unit["order"], queries.air_conversion_order(unit))
        self.base["is_coastal"] = False
        unit["order"] = {}
        screen.convert_unit(0, self.base)
        self.assertEqual(unit["order"], {})
        editor = object.__new__(Convoy_Converter_Screen)
        editor.map_screen = self.game
        editor.province = self.base
        editor.unit_lib = queries.get_unit_library()
        editor.selected = {0}
        editor.save()
        self.assertTrue(queries.is_air_transport(unit))
        self.assertEqual(unit["type"], "Convoy (Monoplane Bomber I)")
        editor.selected = set()
        editor.save()
        self.assertTrue(queries.is_air_unit(unit))

    def test_missile_routes_agree_with_ui_ai_networks_and_ground_speed(self):
        for name in ("V1 Flying Bomb I", "V2 Rocket I"):
            with self.subTest(unit=name):
                self.base["units"] = []
                self.land["units"] = []
                unit = wing(self.base, name)
                speed = queries.get_unit_library()[name]["speed"]
                route = [2]
                previous = self.land
                for offset in range(speed):
                    next_tile = tile(self.game, 4 + offset, 80 + offset * 8)
                    previous["neighbors"].append(next_tile["id"])
                    next_tile["neighbors"] = [previous["id"]]
                    route.append(next_tile["id"])
                    previous = next_tile
                self.game.selected_unit_records = lambda: [(unit, self.base)]
                self.game.can_select_map_units = lambda: True
                self.game.invalidate_map_presentation_cache = Mock()
                self.game.show_feedback = Mock()
                self.game.select_map_units = Mock()
                Map.issue_selected_move_orders(self.game, previous)
                self.assertEqual(unit["order"], {"type": "MOVE", "path": route})
                command = {"type": "unit_order", "province_id": 1, "unit_index": 0,
                           "unit_id": unit["unit_id"], "order": unit["order"]}
                self.assertEqual(MapRealtimeDriver(self.game).validate_draft("A", [command])[0]["order"], unit["order"])
                self.assertFalse(queries.can_unit_move_step(unit, self.base, self.sea, self.game.world.nation_data))
                with self.assertRaises(ValueError):
                    queries.canonical_air_order(self.game, unit, self.base,
                        {"type": "AIR_REPOSITION", "target_id": 2})
                movement_processor.process_movement(self.game)
                self.assertIn(unit, self.game.world.id_to_province[route[speed - 1]]["units"])
                self.assertEqual(unit["order"]["path"], route[speed:])

    def test_heuristic_missiles_relocate_without_converting(self):
        for name in ("V1 Flying Bomb I", "V2 Rocket I"):
            with self.subTest(unit=name):
                self.base["units"] = []
                unit = wing(self.base, name)
                radius = queries.air_order_radius(unit, "AIR_ATTACK")
                self.game.id_map.fill((0, 0, 0), pygame.Rect(80, 0, 2300, 32))
                tile(self.game, 4, int(self.base["center"][0] + radius + 8), owner="B")
                queries.build_air_geometry(self.game)
                with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
                    ai_air_orders.assign_air_orders(self.game, "A", [(unit, self.base)])
                self.assertEqual(unit["order"], {"type": "MOVE", "path": [2]})

    def test_a_missile_out_of_range_heads_for_the_nearest_tile_it_can_strike_from(self):
        unit = wing(self.base, "V1 Flying Bomb I")
        radius = int(queries.air_order_radius(unit, "AIR_ATTACK"))
        # Tile 5 is next to the base. Tile 4 has the lower id, but lies beyond tile 5.
        near = tile(self.game, 5, 100)
        far = tile(self.game, 4, 150)
        self.base["neighbors"], near["neighbors"], far["neighbors"] = [5], [1, 4], [5]
        tile(self.game, 6, 100 + radius - 10, owner="B")
        queries.build_air_geometry(self.game)
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
            ai_air_orders.assign_air_orders(self.game, "A", [(unit, self.base)])
        self.assertEqual(unit["order"], {"type": "MOVE", "path": [5]})

    def test_ground_combat_spares_neutrals_and_air_convoys_at_sea(self):
        self.game.world.nation_data["C"]["at_war_with"] = []
        for nation in ("A", "B"):
            self.game.world.nation_data[nation]["at_war_with"].remove("C")
        aircraft = wing(self.base)
        neutral = wing(self.base, owner="C")
        tank = wing(self.base, "WW1 Tank I", "B")
        carried = wing(self.sea)
        queries.load_transport(carried, "Convoy")
        wing(self.sea, "Submarine I", "B")
        combat_processor.process_combat(self.game)
        self.assertNotIn(aircraft, self.base["units"])
        self.assertIn(neutral, self.base["units"])
        self.assertEqual(neutral["health"], neutral["max_health"])
        self.assertEqual(tank["health"], tank["max_health"])
        self.assertTrue(queries.is_air_transport(carried))
        self.assertEqual(carried["type"], "Convoy (Monoplane Bomber I)")

    def test_heuristic_missile_uses_a_convoy_for_an_island_crossing(self):
        unit = wing(self.base, "V2 Rocket I")
        self.base["neighbors"] = [3]
        self.sea["neighbors"] = [1, 2]
        self.land["neighbors"] = [3]
        radius = queries.air_order_radius(unit, "AIR_ATTACK")
        tile(self.game, 4, int(self.base["center"][0] + radius + 8), owner="B")
        queries.build_air_geometry(self.game)
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
            ai_air_orders.assign_air_orders(self.game, "A", [(unit, self.base)])
        self.assertEqual(unit["order"], queries.air_conversion_order(unit))
        movement_processor.process_unit_maintenance_orders(self.game, order_types={"CONVERT"})
        self.assertTrue(queries.is_air_transport(unit))
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": False}):
            ai_air_orders.assign_air_orders(self.game, "A", [(unit, self.base)])
        self.assertEqual(unit["order"], {"type": "MOVE", "path": [3, 2]})

    def test_old_air_truck_saved_at_sea_becomes_a_convoy(self):
        unit = wing(self.sea)
        queries.load_transport(unit, "Convoy")
        unit.update(type="Truck (Monoplane Bomber I)", max_health=c.TRUCK_MAX_HP,
                    health=c.TRUCK_MAX_HP * 0.4, naval_unit=False)
        load_old_units(self.game)
        self.assertEqual(unit["type"], "Convoy (Monoplane Bomber I)")
        self.assertTrue(unit["naval_unit"])
        self.assertAlmostEqual(unit["health"] / unit["max_health"], 0.4)
        self.assertEqual(unit["original_attack"], queries.get_unit_library()["Monoplane Bomber I"]["attack"])

    def test_missile_crossing_a_ground_enemy_dies_without_dealing_damage(self):
        self.land["owner"] = "B"
        missile = wing(self.base, "V2 Rocket I", order={"type": "MOVE", "path": [2]})
        enemy = wing(self.land, "Infantry Type 1910", "B", {"type": "MOVE", "path": [1]})
        before = dict(missile)
        estimate = combat_forecast.estimated_combat_outcome([[missile], [enemy]], self.game.world.nation_data)
        self.assertEqual(estimate["winner_side"], 1)
        self.assertEqual(missile, before)
        combat_processor.process_meeting_engagements(self.game)
        self.assertNotIn(missile, self.base["units"])
        self.assertEqual(enemy["health"], enemy["max_health"])
        self.assertFalse(enemy.get("_combat_locked", False))

    def test_air_convoy_crossing_a_shore_enemy_keeps_its_sea_profile(self):
        convoy = wing(self.sea)
        queries.load_transport(convoy, "Convoy")
        enemy = wing(self.base, "Infantry Type 1910", "B")
        battle = combat_rules.build_battle([[convoy], [enemy]], self.game.world.nation_data,
                                           grounded_sides={1})
        self.assertNotIn(id(convoy), battle.profiles)
        expected = combat_rules.projected_incoming_damage(battle, self.game.world.nation_data)
        before = convoy["health"]
        with patch.object(queries, "prepare_aircraft_for_ground_combat",
                          wraps=queries.prepare_aircraft_for_ground_combat) as prepare:
            combat_forecast.estimated_combat_outcome([[convoy], [enemy]], self.game.world.nation_data, grounded_sides={1})
        self.assertFalse(prepare.call_args_list[0].kwargs["on_land"])
        combat_processor.resolve_meeting_engagement(self.sea, self.base, [convoy], [enemy], self.game.world.nation_data)
        self.assertEqual(convoy["health"], before - expected.get(id(convoy), 0))
        self.assertTrue(queries.is_air_transport(convoy))

    def test_aircraft_convoys_cannot_land_in_enemy_territory(self):
        self.land["owner"] = "B"
        for defenders in (False, True):
            with self.subTest(defenders=defenders):
                self.base["units"] = []
                self.land["units"] = []
                self.sea["units"] = []
                unit = wing(self.sea)
                queries.load_transport(unit, "Convoy")
                self.sea["neighbors"] = [2]
                unit["order"] = {"type": "MOVE", "path": [2]}
                if defenders:
                    wing(self.land, "Infantry Type 1910", "B")
                movement_processor.process_movement(self.game)
                combat_processor.process_combat(self.game)
                combat_processor.check_for_post_combat_captures(self.game)
                self.assertEqual(self.land["owner"], "B")
                self.assertNotIn(unit, self.land["units"])
                self.assertIn(unit, self.sea["units"])
                self.assertTrue(queries.is_air_transport(unit))
                self.assertEqual(unit["order"]["path"], [])

    def test_legacy_trucks_and_pending_orders_migrate_idempotently(self):
        carried = wing(self.base)
        queries.load_transport(carried, "Convoy")
        # Deliberate old-save fixture: current gameplay cannot create this Truck.
        carried.update(type="Truck (Monoplane Bomber I)", max_health=c.TRUCK_MAX_HP,
                       health=c.TRUCK_MAX_HP * 0.4, naval_unit=False,
                       order={"type": "MOVE", "path": [2]})
        pending = wing(self.base, "V1 Flying Bomb I")
        pending["order"] = {"type": "CONVERT", "to": "Truck", "turns_left": 1}
        missile = wing(self.land, "V2 Rocket I")
        missile["order"] = {"type": "MOVE", "path": [1]}
        load_old_units(self.game)
        self.assertTrue(queries.is_air_unit(carried))
        self.assertNotIn("original_type", carried)
        self.assertAlmostEqual(carried["health"] / carried["max_health"], 0.4)
        self.assertEqual(carried["order"]["path"], [])
        self.assertEqual(pending["order"], queries.air_conversion_order(pending))
        self.assertEqual(missile["order"]["path"], [1])
        saved = json.loads(json.dumps(queries.build_save_dict(self.game)))
        load_old_units(self.game)
        self.assertEqual(json.loads(json.dumps(queries.build_save_dict(self.game)))["provinces"], saved["provinces"])


class AirMissionSelectionTests(unittest.TestCase):
    def setUp(self):
        install_air_fixture(self)
        self.game = world()
        self.base = tile(self.game, 1, 8)
        self.target = tile(self.game, 2, 30, owner="B")
        self.unit = wing(self.base, "Monoplane Fighter I")
        self.game.show_feedback = Mock()
        self.screen = Orders_Screen()
        self.screen.map_screen = self.game
        self.screen.target_province = self.base
        self.screen.refresh_ui = Mock()
        self.screen._mark_draft_changed = Mock()

    def buttons(self):
        with patch.object(self.screen, "_add_action_button", side_effect=lambda *a, **k: Mock()) as add:
            self.screen._build_unit_action_buttons(0, 0, self.unit, self.base, 0, None)
        return {call.args[2]: call for call in add.call_args_list}

    def test_icon_tracks_each_mission_and_upgrade_stays_separate(self):
        from ui.panels.unit_command_rows import ACTION_COL_BOMBARD, ACTION_COL_UPGRADE
        for mission, icon in (("NONE", "No Mission"), ("WEAKEST", "Weakest First"),
                              ("STRONGEST", "Strongest First"), ("RANDOM", "Random First")):
            with self.subTest(mission=mission):
                self.screen.set_air_mission(self.unit, self.base, mission)
                buttons = self.buttons()
                self.assertEqual(buttons[ACTION_COL_BOMBARD].args[6], icon)
                self.assertEqual(buttons[ACTION_COL_UPGRADE].args[6], "Upgrading")
                self.assertFalse(buttons[ACTION_COL_UPGRADE].kwargs["enabled"])
        self.unit["order"] = {"type": "AIR_ATTACK", "base_id": 1, "target_id": 2}
        self.assertEqual(self.buttons()[ACTION_COL_BOMBARD].args[6], "Strike Selected")

    def test_move_icon_tracks_relocation_and_ground_movement(self):
        from pathlib import Path
        from ui.panels.unit_command_rows import ACTION_COL_BOMBARD
        asset = Path(__file__).resolve().parents[1] / c.ASSETS_DIR / "Air Move.png"
        self.assertEqual(asset.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        for name, order in (("Monoplane Fighter I", {"type": "AIR_REPOSITION", "target_id": 2}),
                            ("V1 Flying Bomb I", {"type": "MOVE", "path": [2]}),
                            ("V2 Rocket I", {"type": "MOVE", "path": [2]})):
            with self.subTest(unit=name):
                self.unit["type"] = name
                self.unit["order"] = order
                self.assertEqual(self.buttons()[ACTION_COL_BOMBARD].args[6], "Air Move")
                self.unit["order"] = queries.air_move_order(self.game, self.unit, self.base, self.target, mission="STRIKE")
                self.assertEqual(self.buttons()[ACTION_COL_BOMBARD].args[6], "Strike Selected")
                self.screen.set_air_mission(self.unit, self.base, "NONE")
                self.assertEqual(self.buttons()[ACTION_COL_BOMBARD].args[6], "No Mission")

    def test_selector_shows_all_missions_and_disables_unsupported_defense(self):
        for name in ("Monoplane Fighter I", "Monoplane Bomber I", "V1 Flying Bomb I", "V2 Rocket I"):
            with self.subTest(unit=name):
                self.unit["type"] = name
                before = dict(self.unit["order"])
                with patch("ui.panels.aircraft_commands._AirMissionSelectScreen") as popup, \
                        patch("ui.navigation.screen_runner._run_pygame_sub_screen"):
                    self.screen.open_air_mission_select(0, self.base)
                choices = [choice[0] for choice in popup.call_args.args[1]]
                self.assertEqual(choices, [choice[0] for choice in c.AIR_MISSION_CHOICES])
                expected = {"NONE", "MOVE", "STRIKE"}
                if queries.air_unit_can_patrol(self.unit):
                    expected.update(("CARRIER", *queries.AIR_INTERCEPTION_PRIORITIES))
                self.assertEqual(popup.call_args.kwargs["enabled_missions"], expected)
                self.assertEqual(self.unit["order"], before)
                if "WEAKEST" not in expected:
                    self.screen.set_air_mission(self.unit, self.base, "WEAKEST")
                    self.assertEqual(self.unit["order"], before)

    def test_strike_selection_preserves_patrol_until_a_valid_target_is_chosen(self):
        self.screen.set_air_mission(self.unit, self.base, "WEAKEST")
        before = dict(self.unit["order"])
        self.screen.set_air_mission(self.unit, self.base, "STRIKE", row_key=0)
        self.assertEqual(self.unit["order"], before)
        self.screen.set_air_target(self.base)
        self.assertEqual(self.unit["order"], before)
        self.assertEqual(self.screen._air_target_mission, "STRIKE")
        self.screen.set_air_target(self.target)
        self.assertEqual(self.unit["order"]["type"], "AIR_ATTACK")
        self.assertIsNone(self.screen.bombarding_unit_index)

    def test_no_mission_clears_patrol_and_pending_strike_targeting(self):
        self.screen.set_air_mission(self.unit, self.base, "STRONGEST")
        self.screen.set_air_mission(self.unit, self.base, "NONE")
        self.assertEqual(self.unit["order"], {"type": "MOVE", "path": []})
        self.screen.set_air_mission(self.unit, self.base, "STRIKE")
        self.screen.set_air_mission(self.unit, self.base, "NONE")
        self.assertIsNone(self.screen.bombarding_unit_index)

    def test_move_choice_and_cancel_targeting_preserve_paid_orders_until_commit(self):
        refund = {"cost_materials": 37, "cost_manpower": 0, "cost_fuel": 0}
        self.unit["order"] = {"type": "REPAIR", "refund": refund}
        before = deepcopy(self.unit["order"])
        materials = self.game.world.nation_data["A"]["materials"]
        self.screen.set_air_mission(self.unit, self.base, "MOVE")
        self.assertEqual(self.unit["order"], before)
        self.screen.cancel_bombard_targeting()
        self.assertEqual(self.unit["order"], before)
        self.assertEqual(self.game.world.nation_data["A"]["materials"], materials)
        self.screen.set_air_mission(self.unit, self.base, "MOVE")
        self.screen.set_air_target(self.target)
        self.assertEqual(self.unit["order"], before)
        self.screen.set_air_target(self.base)
        self.assertEqual(self.unit["order"]["type"], "AIR_REPOSITION")
        self.assertEqual(self.game.world.nation_data["A"]["materials"], materials + refund["cost_materials"])

    def test_pending_move_and_strike_recheck_live_identity_permissions_and_launch_rules(self):
        for mission in ("MOVE", "STRIKE"):
            for condition in ("foreign", "tactical", "read_only", "removed", "replaced_province",
                              "combat", "water", "transport", "realtime_submitted"):
                with self.subTest(mission=mission, condition=condition):
                    self.setUp()
                    before = deepcopy(self.unit["order"])
                    self.screen.set_air_mission(self.unit, self.base, mission)
                    if condition == "foreign":
                        self.unit["owner"] = "B"
                    elif condition == "tactical":
                        self.game.session.tactical_mode = True
                        self.game.session.player_unit = wing(self.base)
                    elif condition == "read_only":
                        self.screen.read_only = True
                    elif condition == "removed":
                        self.base["units"] = []
                    elif condition == "replaced_province":
                        self.game.world.id_to_province[1] = dict(self.base)
                    elif condition == "combat":
                        wing(self.base, "Infantry Type 1910", "B")
                    elif condition == "water":
                        self.base["terrain"] = c.WATER_TERRAINS[0]
                    elif condition == "transport":
                        queries.load_transport(self.unit, "Convoy")
                    else:
                        self.game.can_select_map_units = lambda: False
                    self.screen.set_air_target(self.target if mission == "STRIKE" else self.base)
                    self.assertEqual(self.unit["order"], before)
                    self.screen._mark_draft_changed.assert_not_called()

    def test_active_mission_button_opens_selector_and_no_mission_cancels(self):
        from ui.panels.unit_command_rows import ACTION_COL_BOMBARD
        missions = [{"type": "AIR_PATROL", "priority": priority}
                    for priority in queries.AIR_INTERCEPTION_PRIORITIES]
        missions += [{"type": "AIR_ATTACK", "target_id": self.target["id"]},
                     {"type": "AIR_REPOSITION", "target_id": self.base["id"]}]
        for mission in missions:
            with self.subTest(mission=mission):
                self.unit["order"] = queries.canonical_air_order(self.game, self.unit, self.base, mission)
                before = deepcopy(self.unit["order"])
                with patch("ui.panels.aircraft_commands._AirMissionSelectScreen") as popup, \
                        patch("ui.navigation.screen_runner._run_pygame_sub_screen"):
                    self.buttons()[ACTION_COL_BOMBARD].args[5]()
                    popup.assert_called_once()
                    self.assertEqual(self.unit["order"], before)
                    popup.call_args.args[2]("NONE")
                self.assertFalse(queries.air_unit_has_mission(self.unit))

    def test_selection_rechecks_stale_identity_permissions_and_combat(self):
        for condition in ("foreign", "tactical", "read_only", "removed", "replaced_province", "combat", "water"):
            self.setUp()
            before = dict(self.unit["order"])
            if condition == "foreign":
                self.unit["owner"] = "B"
            elif condition == "tactical":
                self.game.session.tactical_mode = True
                self.game.session.player_unit = wing(self.base)
            elif condition == "read_only":
                self.screen.read_only = True
            elif condition == "removed":
                self.base["units"] = []
            elif condition == "replaced_province":
                self.game.world.id_to_province[1] = dict(self.base)
            elif condition == "combat":
                wing(self.base, "Infantry Type 1910", "B")
            elif condition == "water":
                self.base["terrain"] = c.WATER_TERRAINS[0]
            for mission in queries.AIR_INTERCEPTION_PRIORITIES:
                with self.subTest(condition=condition, mission=mission):
                    self.screen.set_air_mission(self.unit, self.base, mission)
                    self.assertEqual(self.unit["order"], before)

    def test_mission_orders_use_existing_multiplayer_commands(self):
        for mission in ("NONE", "MOVE", "STRIKE", *queries.AIR_INTERCEPTION_PRIORITIES):
            with self.subTest(mission=mission):
                self.screen.set_air_mission(self.unit, self.base, mission)
                if mission in ("MOVE", "STRIKE"):
                    self.screen.set_air_target(self.target if mission == "STRIKE" else self.base)
                order = dict(self.unit["order"])
                command = {"type": "unit_order", "province_id": 1, "unit_index": 0,
                           "unit_id": self.unit["unit_id"], "order": order}
                self.assertEqual(MapRealtimeDriver(self.game).validate_draft("A", [command])[0]["order"], order)

    def test_aircraft_cannot_upgrade_between_families_through_ui_networks_or_execution(self):
        self.base["buildings"] = ["Factory Lvl 1"]
        self.game.world.nation_data["A"]["research"] = {key: stats.get("max_lvl", 1)
                                                   for key, stats in queries.get_tech_tree().items()}
        for name, stats in queries.get_unit_library().items():
            tech = queries.get_unit_research_requirement(name)[0]
            if stats.get("air_role") and queries.get_tech_tree()[tech]["max_lvl"] == 1:
                self.assertIsNone(queries.get_upgrade_target(name, self.game.world.nation_data["A"]["research"],
                                                            queries.get_unit_library(), queries.get_tech_tree()))
        self.screen.upgrade_unit(0, "Jet Fighter I", self.base)
        self.assertNotEqual(self.unit["order"].get("type"), "UPGRADE")
        order = {"type": "UPGRADE", "target_type": "Jet Fighter I"}
        command = {"type": "unit_order", "province_id": 1, "unit_index": 0, "order": order}
        with self.assertRaises(RealtimeError):
            MapRealtimeDriver(self.game).validate_draft("A", [command])
        self.unit["order"] = dict(order, turns_left=1)
        movement_processor.process_unit_maintenance_orders(self.game, order_types={"UPGRADE"})
        self.assertEqual(self.unit["type"], "Monoplane Fighter I")

    def test_numbered_aircraft_use_existing_upgrade_button_and_rule(self):
        from ui.panels.unit_command_rows import ACTION_COL_UPGRADE
        # Artificial numbered family isolates the control from content tuning.
        stats = dict(queries.get_unit_library()[self.unit["type"]])
        library = {"Test Plane I": stats, "Test Plane II": dict(stats)}
        tree = {"test_plane": {"max_lvl": 2, "req": {}, "years": [1900, 1901]}}
        self.unit["type"] = "Test Plane I"
        self.screen.unit_library = library
        self.game.world.nation_data["A"]["research"] = {"test_plane": 2}
        self.base["buildings"] = ["Factory Lvl 1"]
        with patch.object(queries, "get_unit_library", return_value=library), \
                patch.object(queries, "get_tech_tree", return_value=tree):
            target = queries.get_upgrade_target(self.unit["type"], {"test_plane": 2}, library, tree)
            button = self.buttons()[ACTION_COL_UPGRADE]
            self.assertTrue(button.kwargs["enabled"])
            button.args[5]()
            self.assertEqual(self.unit["order"]["target_type"], target)
            movement_processor.process_unit_maintenance_orders(self.game, order_types={"UPGRADE"})
            self.assertEqual(self.unit["type"], target)

    def test_aircraft_upgrades_agree_in_ui_ai_networks_and_resolution(self):
        from ui.panels.unit_command_rows import ACTION_COL_UPGRADE
        library, tree = queries.get_unit_library(), queries.get_tech_tree()
        for name, stats in library.items():
            if not stats.get("air_role") or queries.get_unit_tier(name) != 1:
                continue
            tech = queries.get_unit_research_requirement(name)[0]
            if tree[tech]["max_lvl"] == 1:
                self.assertIsNone(queries.get_upgrade_target(name, {tech: 1}, library, tree))
                continue
            with self.subTest(unit=name):
                self.base["units"] = []
                self.unit = wing(self.base, name)
                self.unit["health"] *= 0.6
                tech = queries.get_unit_research_requirement(name)[0]
                self.game.world.nation_data["A"]["research"] = {tech: tree[tech]["max_lvl"]}
                self.base["buildings"] = ["Factory Lvl 1"]
                self.screen.unit_library = library
                target = queries.get_upgrade_target(name, self.game.world.nation_data["A"]["research"], library, tree)
                button = self.buttons()[ACTION_COL_UPGRADE]
                self.assertTrue(button.kwargs["enabled"])
                button.args[5]()
                self.assertEqual(self.unit["order"]["target_type"], target)
                command = {"type": "unit_order", "province_id": 1, "unit_index": 0,
                           "unit_id": self.unit["unit_id"], "order": self.unit["order"]}
                self.assertEqual(MapRealtimeDriver(self.game).validate_draft("A", [command])[0]["order"]["target_type"], target)
                upgrade = dict(self.unit["order"])
                # The AI repairs a wounded aircraft rather than upgrading it: an
                # upgrade keeps the health percentage, so it would stay wounded.
                self.unit["order"] = {}
                with patch.object(ai_air_orders, "_air_base_threats", return_value=set()):
                    ai_air_orders.assign_air_orders(self.game, "A", [(self.unit, self.base)])
                self.assertEqual(self.unit["order"]["type"], "REPAIR")
                healthy = dict(self.unit, health=self.unit["max_health"], order={})
                self.base["units"] = [healthy]
                with patch.object(ai_air_orders, "_air_base_threats", return_value=set()):
                    ai_air_orders.assign_air_orders(self.game, "A", [(healthy, self.base)])
                self.assertEqual(healthy["order"]["target_type"], target)
                self.base["units"] = [self.unit]
                self.unit["order"] = upgrade
                before = {field: self.unit[field] for field in ("health", "max_health", "attack", "defense", "speed")}
                movement_processor.process_unit_maintenance_orders(self.game, order_types={"UPGRADE"})
                self.assertEqual(self.unit["type"], target)
                stats = library[target]
                self.assertAlmostEqual(self.unit["health"] / self.unit["max_health"], before["health"] / before["max_health"])
                self.assertEqual(self.unit["max_health"], stats["health"])
                for field in ("attack", "defense", "speed"):
                    self.assertEqual(self.unit[field], stats[field])

    def test_aircraft_upgrade_cancels_when_research_factory_or_combat_disallows_it(self):
        for condition in ("research", "factory", "combat"):
            with self.subTest(condition=condition):
                self.base["units"] = []
                self.unit = wing(self.base, "Monoplane Fighter I")
                self.base["buildings"] = ["Factory Lvl 1"]
                self.game.world.nation_data["A"]["research"] = {"piston_fighter": 2}
                self.unit["order"] = {"type": "UPGRADE", "target_type": "Monoplane Fighter II", "turns_left": 1}
                if condition == "research":
                    self.game.world.nation_data["A"]["research"] = {}
                elif condition == "factory":
                    self.base["buildings"] = []
                else:
                    wing(self.base, "Infantry Type 1910", "B")
                movement_processor.process_unit_maintenance_orders(self.game, order_types={"UPGRADE"})
                self.assertEqual(self.unit["type"], "Monoplane Fighter I")
                self.assertNotEqual(self.unit["order"]["type"], "UPGRADE")


class GroupAirMissionSelectionTests(unittest.TestCase):
    def setUp(self):
        install_air_fixture(self)
        self.game = world()
        self.base = tile(self.game, 1, 8)
        self.target = tile(self.game, 2, 30, owner="B")
        self.remote = tile(self.game, 3, 900)
        self.fighter = wing(self.base, "Monoplane Fighter I")
        self.bomber = wing(self.remote, "Monoplane Bomber I")
        self.v1 = wing(self.base, "V1 Flying Bomb I")
        self.v2 = wing(self.remote, "V2 Rocket I")
        self.ground = wing(self.base, "Infantry Type 1910")
        self.carried = wing(self.base, "Monoplane Bomber I")
        queries.load_transport(self.carried, "Convoy")
        self.foreign = wing(self.target, "Monoplane Bomber I", "B")
        self.records = [(self.fighter, self.base), (self.bomber, self.remote),
                        (self.v1, self.base), (self.v2, self.remote),
                        (self.ground, self.base), (self.carried, self.base),
                        (self.foreign, self.target)]
        self.game.selected_unit_records = lambda: list(self.records)
        self.game.show_feedback = Mock()
        self.screen = Orders_Screen()
        self.screen.map_screen = self.game
        self.screen.target_province = self.base
        self.screen.refresh_ui = Mock()
        self.screen._mark_draft_changed = Mock()

    def test_batch_eligibility_scans_each_base_once_and_rechecks_live_changes(self):
        records = [(wing(base, "Monoplane Fighter I"), base)
                   for base in (self.base, self.remote) for _ in range(30)]
        for unit, _base in records:
            unit["health"] /= 2
        self.records = records
        for hostile in (False, True):
            if hostile:
                wing(self.base, "Infantry Type 1910", "B")
            expected = [(unit, base) for unit, base in records if not hostile or base is self.remote]
            with patch.object(queries, "air_unit_can_launch", wraps=queries.air_unit_can_launch) as launch:
                self.assertEqual(self.screen._batch_command_candidates("MISSION"), expected)
            self.assertEqual(launch.call_count, 2)
            with patch.object(queries, "is_nation_in_combat_here",
                              wraps=queries.is_nation_in_combat_here) as combat, \
                    patch.object(queries, "has_industry", return_value=True):
                self.assertEqual(self.screen._batch_command_candidates("REPAIR"), expected)
            self.assertEqual(combat.call_count, 2)
        removed, _base = records[-1]
        self.remote["units"].remove(removed)
        self.assertNotIn((removed, self.remote), self.screen._batch_command_candidates("MISSION"))

    def test_patrol_capability_and_ai_candidates_cover_every_reusable_aircraft(self):
        for name, stats in queries.get_unit_library().items():
            if not stats.get("air_role"):
                continue
            with self.subTest(unit=name):
                unit = {"type": name, "owner": "A"}
                expected = not stats.get("air_consumable", False) and not stats.get("air_transport_capacity", 0)
                self.assertEqual(queries.air_unit_can_patrol(unit), expected)
                candidates = ai_air_orders.legal_air_candidates(self.game, unit, self.base)
                self.assertEqual(any(order["type"] == "AIR_PATROL" for order in candidates), expected)
                self.assertEqual(bool(queries.get_air_targets(self.game, unit, self.base, "AIR_PATROL")), expected)
        self.assertFalse(queries.air_unit_can_patrol(self.carried))
        self.assertFalse(queries.air_unit_can_patrol(self.ground))

    def test_heuristic_bomber_defends_when_no_visible_enemy_target_exists(self):
        with patch.dict(self.game.world.scenario_settings, {"fog_of_war": True}), \
                patch.object(queries, "get_visible_provinces", return_value=({1, 3}, set())):
            ai_air_orders.assign_air_orders(self.game, "A", [(self.bomber, self.remote)])
        self.assertEqual(self.bomber["order"], queries.canonical_air_order(self.game, self.bomber, self.remote,
            {"type": "AIR_PATROL", "priority": queries.AIR_DEFAULT_PRIORITY}))

    def test_group_selector_counts_aircraft_and_always_offers_every_choice(self):
        from screens.game.orders import AIR_MISSION_CHOICES
        self.assertEqual(len(self.screen._batch_command_candidates("MISSION")), 4)
        # Even a selection containing only missiles retains the defense choices.
        self.records = [(self.v1, self.base), (self.v2, self.remote)]
        with patch("screens.game.orders._AirMissionSelectScreen") as popup, \
                patch("ui.navigation.screen_runner._run_pygame_sub_screen"):
            self.screen.open_selected_air_mission_select()
        self.assertEqual(popup.call_args.args[1], AIR_MISSION_CHOICES)
        self.records = [(self.bomber, self.remote)]
        popup.call_args.args[2]("STRONGEST")
        self.assertNotEqual(self.bomber["order"]["type"], "AIR_PATROL")

    def test_group_patrol_skips_weapons_transports_and_foreign_units_without_refunds(self):
        refund = {"cost_materials": 37, "cost_manpower": 0, "cost_fuel": 0}
        for unit in (self.fighter, self.bomber, self.v1):
            unit["order"] = {"type": "REPAIR", "refund": refund}
        before = {id(unit): unit["order"] for unit, _base in self.records}
        resources = self.game.world.nation_data["A"]["materials"]
        self.screen.set_selected_air_mission("STRONGEST")
        for unit, base in self.records:
            if unit is self.fighter or unit is self.bomber:
                self.assertEqual(unit["order"], queries.canonical_air_order(self.game, unit, base,
                    {"type": "AIR_PATROL", "priority": "STRONGEST"}))
            else:
                self.assertIs(unit["order"], before[id(unit)])
        self.assertEqual(self.game.world.nation_data["A"]["materials"], resources + 2 * refund["cost_materials"])
        self.screen._mark_draft_changed.assert_called_once()

    def test_group_strike_targeting_is_atomic_and_uses_captured_selection(self):
        records = self.records[:3]
        old_orders = [unit["order"] for unit, _base in records]
        self.screen.set_selected_air_mission("STRIKE", records)
        self.assertEqual([unit["order"] for unit, _base in records], old_orders)
        self.assertEqual(self.screen._air_target_mission, "STRIKE")
        self.screen._mark_draft_changed.assert_not_called()
        self.screen.set_air_target(self.target)
        self.assertEqual([unit["order"] for unit, _base in records], old_orders)
        # A distant member makes the whole target invalid. Move its base into range.
        self.remote["center"] = self.base["center"]
        self.game._air_distances.clear()
        self.records = [(self.ground, self.base)]
        self.screen.set_air_target(self.target)
        for unit, base in records:
            self.assertEqual(unit["order"], queries.canonical_air_order(self.game, unit, base,
                {"type": "AIR_ATTACK", "target_id": self.target["id"]}))
        self.assertIsNone(self.screen.bombarding_unit_index)

    def test_group_selector_preserves_orders_until_no_mission_is_chosen(self):
        idle = wing(self.base, "Monoplane Bomber I", order={"type": "REPAIR", "refund": {
            "cost_materials": 17, "cost_fuel": 0, "cost_manpower": 0}})
        self.records.append((idle, self.base))
        idle_order = deepcopy(idle["order"])
        materials = self.game.world.nation_data["A"]["materials"]
        self.fighter["order"] = {"type": "AIR_PATROL", "priority": "RANDOM"}
        self.bomber["order"] = {"type": "AIR_REPOSITION", "target_id": self.base["id"]}
        self.v1["order"] = {"type": "AIR_ATTACK", "target_id": self.target["id"]}
        self.v2["order"] = {"type": "MOVE", "path": [self.base["id"]]}
        self.ground["order"] = {"type": "MOVE", "path": [self.target["id"]]}
        before = deepcopy(self.ground["order"])
        # An invalid launch base must still allow cancellation.
        self.remote["terrain"] = c.WATER_TERRAINS[0]
        with patch("screens.game.orders._AirMissionSelectScreen") as popup, \
                patch("ui.navigation.screen_runner._run_pygame_sub_screen"):
            self.screen.open_selected_air_mission_select()
            popup.assert_called_once()
            self.assertEqual(idle["order"], idle_order)
            # Exclude the paid idle order from this cancellation choice.
            self.screen.set_selected_air_mission("NONE", self.records[:4])
        for unit in (self.fighter, self.bomber, self.v1, self.v2):
            self.assertFalse(queries.air_unit_has_mission(unit))
        self.assertEqual(self.ground["order"], before)
        self.assertEqual(idle["order"], idle_order)
        self.assertEqual(self.game.world.nation_data["A"]["materials"], materials)
        self.assertEqual(self.carried["order"], {"type": "MOVE", "path": []})

    def test_group_no_mission_clears_aircraft_orders_and_pending_targeting(self):
        for unit, _base in self.records:
            unit["order"] = {"type": "DISBAND", "turns_left": 1}
        before = [unit["order"] for unit, _base in self.records]
        self.screen.set_selected_air_mission("STRIKE")
        self.assertEqual([unit["order"] for unit, _base in self.records], before)
        self.assertEqual(self.screen._air_target_mission, "STRIKE")
        self.screen.set_selected_air_mission("NONE")
        self.assertIsNone(self.screen.bombarding_unit_index)
        for index, (unit, _base) in enumerate(self.records):
            if index < 4:
                self.assertEqual(unit["order"], {"type": "MOVE", "path": []})
            else:
                self.assertIs(unit["order"], before[index])

    def test_group_patrol_rechecks_live_permissions_and_identity(self):
        for condition in ("foreign", "tactical", "read_only", "removed", "replaced_province",
                          "combat", "water", "transport", "realtime_submitted"):
            for mission in queries.AIR_INTERCEPTION_PRIORITIES:
                with self.subTest(condition=condition, mission=mission):
                    self.setUp()
                    records = [(self.bomber, self.remote)]
                    before = self.bomber["order"]
                    if condition == "foreign":
                        self.bomber["owner"] = "B"
                    elif condition == "tactical":
                        self.game.session.tactical_mode = True
                        self.game.session.player_unit = self.fighter
                    elif condition == "read_only":
                        self.screen.read_only = True
                    elif condition == "removed":
                        self.remote["units"] = [self.v2]
                    elif condition == "replaced_province":
                        self.game.world.id_to_province[3] = dict(self.remote)
                    elif condition == "combat":
                        wing(self.remote, "Infantry Type 1910", "B")
                    elif condition == "water":
                        self.remote["terrain"] = c.WATER_TERRAINS[0]
                    elif condition == "transport":
                        queries.load_transport(self.bomber, "Convoy")
                    elif condition == "realtime_submitted":
                        self.game.can_select_map_units = lambda: False
                    self.screen.set_selected_air_mission(mission, records)
                    self.assertIs(self.bomber["order"], before)

    def test_group_patrols_use_authoritative_existing_network_commands(self):
        self.screen.set_selected_air_mission("WEAKEST")
        commands = [{"type": "unit_order", "province_id": base["id"],
            "unit_index": base["units"].index(unit), "unit_id": unit["unit_id"], "order": dict(unit["order"])}
            for unit, base in self.records[:2]]
        self.assertEqual([c["order"] for c in MapRealtimeDriver(self.game).validate_draft("A", commands)],
                         [c["order"] for c in commands])
        for bad in (dict(commands[1], order={"type": "AIR_PATROL", "priority": []}),
                    dict(commands[1], order={"type": "AIR_PATROL", "base_id": self.base["id"]}),
                    dict(commands[1], unit_id=self.v2["unit_id"], province_id=self.remote["id"], unit_index=1)):
            with self.subTest(command=bad):
                with self.assertRaises(RealtimeError):
                    MapRealtimeDriver(self.game).validate_draft("A", [bad])
        with self.assertRaises(RealtimeError):
            MapRealtimeDriver(self.game).validate_draft("B", commands)


@fast_tournament_crypto()
class AirAppSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests import app_harness
        cls.controller, cls.surface = app_harness.boot()

    def setUp(self):
        install_air_fixture(self)

    def test_runtime_maps_have_independent_state_without_save_files(self):
        with patch("data.map.load_map.read_save_files", side_effect=AssertionError("fixture read a save")), \
                patch("data.map.save_map.save_map_data", side_effect=AssertionError("fixture wrote a save")):
            first, second = runtime_map(), runtime_map()
        first_base, second_base = first.world.id_to_province[1], second.world.id_to_province[1]
        self.assertIs(first_base, first.world.map_data[first_base["map_color"]])
        first_base["units"][0]["health"] = 1
        first.world.nation_data["A"]["materials"] = 0
        first.select_map_units(first_base["units"])
        self.assertNotEqual(second_base["units"][0]["health"], 1)
        self.assertNotEqual(second.world.nation_data["A"]["materials"], 0)
        self.assertFalse(second.selected_unit_ids)
        self.assertIsNot(first.id_map, second.id_map)

    def test_orders_command_icons_are_cached_per_request(self):
        from screens.game.orders import AIR_MISSION_CHOICES
        screen = Orders_Screen()
        for button_size in (c.SIZES["orders_action_icon"], c.SIZES["list_row"]):
            for _mission, _label, name in AIR_MISSION_CHOICES:
                with self.subTest(name=name, button_size=button_size):
                    icon = screen._get_action_icon(name, button_size)
                    self.assertIsNotNone(icon)
                    self.assertIs(icon, screen._get_action_icon(name, button_size))
    def test_bomber_patrol_save_roundtrip_preserves_mission_and_priority(self):
        with tempfile.TemporaryDirectory() as directory:
            _original, bomber, _rocket, path = make_runtime_save(directory, patrol_type="Monoplane Bomber I")
            loaded = Map(load_path=path, skip_initial_income=True)
            base = loaded.world.id_to_province[1]
            restored = base["units"][0]
            self.assertEqual(restored["unit_id"], bomber["unit_id"])
            self.assertEqual(restored["order"], bomber["order"])
            self.assertEqual(restored["order"], queries.canonical_air_order(loaded, restored, base, restored["order"]))

    @policy_fixtures({"id": "range_fixture", "max_quality": 4, "effects": {"aircraft_range": 1.25}},
                     {"id": "defense_fixture", "min_strategy": 1, "effects": {"defense": 1.15}},
                     {"id": "health_fixture", "min_strategy": 1, "effects": {"max_health": 1.3}},
                     {"id": "land_stats_fixture", "min_quality": 0, "effects": {"land_speed": 2, "land_max_health": 0.6}})
    def test_policies_survive_save_load_and_selected_history(self):
        from data.map import save_map
        from map_logic.system32 import turn_processor

        game = runtime_map()
        policy_ids = tuple(politics.POLICIES_BY_ID)
        base_id = 1
        infantry = wing(game.world.id_to_province[base_id], "Infantry Type 1910")
        original_speed = infantry["speed"]
        politics.set_axis_value(game.world.nation_data, "A", politics.QUALITY, 1)
        politics.set_axis_value(game.world.nation_data, "A", politics.STRATEGY, 3)
        for policy_id in policy_ids:
            self.assertTrue(politics.activate_or_cancel_policy(game.world.nation_data, "A", policy_id))
        turn_processor.snapshot_history(game)
        history_turn = game.world.time_manager.total_turns
        past = game.world.history[str(history_turn)]["nation_data"]["A"]
        past["quality_value"] = -past.pop(politics.QUALITY_VALUE_KEY)
        past["quality_drift"] = 1
        for _ in range(c.POLICY_ACTIVATION_TURNS):
            owners = politics.tick(game)
            if owners:
                queries.refresh_unit_stats(game.world.map_data, game.world.nation_data, queries.get_unit_library(game), owners=owners)

        with tempfile.TemporaryDirectory() as directory, patch.object(c, "SAVES_DIR", directory):
            asyncio.run(save_map.save_map_data(game, "policy-roundtrip"))
            path = os.path.join(directory, "policy-roundtrip")
            loaded = Map(load_path=path, skip_initial_income=True)
            historical = Map(load_path=path, history_turn=history_turn, skip_initial_income=True)
            self.assertEqual(politics.axis_value(loaded.world.nation_data, "A", politics.QUALITY), 1)
            self.assertEqual(politics.axis_value(historical.world.nation_data, "A", politics.QUALITY), 1)
            self.assertEqual(politics.axis_drift(historical.world.nation_data, "A", politics.QUALITY), -1)
            for policy_id in policy_ids:
                self.assertEqual(politics.policy_state(loaded.world.nation_data, "A", policy_id)["status"],
                                 politics.POLICY_ACTIVE)
                self.assertEqual(politics.policy_state(historical.world.nation_data, "A", policy_id)["status"],
                                 politics.POLICY_ACTIVATING)
            current_ground = next(member for member in loaded.world.id_to_province[base_id]["units"]
                                  if member["unit_id"] == infantry["unit_id"])
            historical_ground = next(member for member in historical.world.id_to_province[base_id]["units"]
                                     if member["unit_id"] == infantry["unit_id"])
            land_speed_bonus = politics.policy("land_stats_fixture")["effects"]["land_speed"]
            self.assertEqual(current_ground["speed"], original_speed + land_speed_bonus)
            self.assertEqual(current_ground["max_health"], infantry["max_health"])
            self.assertEqual(historical_ground["speed"], original_speed)

    def test_numbered_aircraft_and_legacy_names_survive_actual_save_load(self):
        from data.map import save_map
        library = queries.get_unit_library()
        aircraft_years = {tech: data["years"] for tech, data in queries.get_tech_tree().items()
                          if any(stats.get("air_role") and queries.get_unit_tier(name) > 0
                                 and queries.get_unit_research_requirement(name)[0] == tech
                                 for name, stats in library.items())}
        for legacy in (False, True):
            with self.subTest(legacy=legacy), tempfile.TemporaryDirectory() as directory:
                game, _, _, _ = make_runtime_save(directory)
                base = game.world.id_to_province[1]
                base["units"] = []
                research = {}
                names = []
                for tech, years in aircraft_years.items():
                    level = 1 if legacy else len(years)
                    name = f"{queries.get_tech_tree()[tech]['display_name']} {c.ROMAN_NUMERALS[level]}"
                    names.append(name)
                    research[tech] = level
                    aircraft = wing(base, name, order={"type": "AIR_PATROL", "priority": "RANDOM"})
                    aircraft["health"] *= 0.6
                    if legacy and tech != "jet_bomber":
                        aircraft["type"] = queries.get_base_unit_name(name)
                queries.load_transport(base["units"][-1], "Convoy")
                base["unit_queue"] = [{"unit_type": queries.get_base_unit_name(name) if legacy and queries.get_base_unit_name(name) in migrations.LEGACY_AIRCRAFT_NAMES else name,
                                       "turns_remaining": 1} for name in names]
                country = game.world.nation_data["A"]
                country.update(research=research, research_progress={"biplane": 123, "jet_bomber": 321},
                    research_queue=[{"tech_name": "biplane" if legacy else "jet_bomber", "points_remaining": 234}],
                    custom_production_units=[queries.get_base_unit_name(name) if legacy and queries.get_base_unit_name(name) in migrations.LEGACY_AIRCRAFT_NAMES else name for name in names])
                with patch.object(c, "SAVES_DIR", directory):
                    asyncio.run(save_map.save_map_data(game, "air-levels"))
                if legacy:
                    remove_version_stamp(os.path.join(directory, "air-levels"))
                loaded = Map(load_path=os.path.join(directory, "air-levels"), skip_initial_income=True)
                restored = loaded.world.id_to_province[1]["units"]
                self.assertEqual([unit["type"] for unit in restored], names[:-1] + [f"Convoy ({names[-1]})"])
                self.assertEqual(restored[-1]["original_type"], names[-1])
                for old, new in zip(base["units"], restored):
                    self.assertEqual(new["unit_id"], old["unit_id"])
                    self.assertAlmostEqual(new["health"] / new["max_health"], old["health"] / old["max_health"])
                self.assertEqual([item["unit_type"] for item in loaded.world.id_to_province[1]["unit_queue"]], names)
                self.assertEqual(loaded.world.nation_data["A"]["research"], research)
                # Loading drops work on tracks that the saved levels complete (clamp_research_levels).
                tree = queries.get_tech_tree()
                done = {tech for tech, level in research.items() if level >= tree[tech]["max_lvl"]}
                self.assertEqual(loaded.world.nation_data["A"]["research_progress"],
                                 {tech: points for tech, points in country["research_progress"].items() if tech not in done})
                self.assertEqual(loaded.world.nation_data["A"]["research_queue"],
                                 [project for project in country["research_queue"] if project["tech_name"] not in done])
                self.assertEqual(loaded.world.nation_data["A"]["custom_production_units"], names)

    def test_random_patrol_survives_save_load(self):
        with tempfile.TemporaryDirectory() as directory:
            _original, fighter, _rocket, path = make_runtime_save(directory, priority="RANDOM")
            loaded = Map(load_path=path, skip_initial_income=True)
            restored = loaded.world.id_to_province[1]["units"][0]
            self.assertEqual(restored["unit_id"], fighter["unit_id"])
            self.assertEqual(restored["order"], fighter["order"])
            self.assertEqual(restored["order"]["priority"], "RANDOM")

    def test_group_mission_callback_sets_orders_and_draws_from_cache(self):
        from ui.navigation import modal_stack
        from screens.game.orders import BATCH_BTN_ROW_OFFSET_Y
        from ui.panels.unit_command_rows import PANEL_Y
        loaded = runtime_map()
        loaded.session.selection_mode = False
        loaded.session.player_country = "A"
        base = loaded.world.id_to_province[1]
        bomber = wing(base, "Monoplane Bomber I")
        missile = wing(base, "V1 Flying Bomb I")
        wing(base, "Infantry Type 1910")
        loaded.select_map_units(base["units"])
        screen = Orders_Screen()
        screen.start_with_province(base, loaded)
        mission_button = next(button for button in screen.elements
                              if getattr(button, "text", "").startswith("Set Mission"))
        eligible = len(screen._batch_command_candidates("MISSION"))
        self.assertEqual(mission_button.text, f"Set Mission ({eligible})")
        batch_buttons = [button for button in screen.elements
                         if button.rect.y == PANEL_Y + BATCH_BTN_ROW_OFFSET_Y]
        self.assertEqual(len(batch_buttons), 4)
        mission_button.callback()
        wrapper = modal_stack.active()
        popup = wrapper.screen
        try:
            self.assertEqual(popup.choices, c.AIR_MISSION_CHOICES)
            popup.elements[next(i for i, choice in enumerate(popup.choices)
                                if choice[0] == "STRONGEST")].callback()
            wrapper.update()
            self.assertEqual(bomber["order"]["type"], "AIR_PATROL")
            self.assertNotEqual(missile["order"]["type"], "AIR_PATROL")
        finally:
            if modal_stack.active() is wrapper:
                modal_stack.pop()
        screen.disband_selected_units()
        screen.set_selected_air_mission("RANDOM")
        self.assertEqual(bomber["order"]["priority"], "RANDOM")
        with patch.object(queries, "canonical_air_order", side_effect=AssertionError("frame air rule")), \
                patch.object(queries, "get_air_targets", side_effect=AssertionError("frame range sweep")), \
                patch.object(queries, "air_unit_can_launch", side_effect=AssertionError("frame mission eligibility")):
            screen.draw(self.surface)

    def test_move_click_strikes_once_and_checks_strike_range_in_multiplayer(self):
        loaded = runtime_map()
        loaded.session.selection_mode = False
        loaded.session.player_country = "A"
        base = loaded.world.id_to_province[1]
        fighter = base["units"][0]
        fighter["order"] = {"type": "MOVE", "path": []}
        radius = queries.air_order_radius(fighter, "AIR_ATTACK")
        edge_x = base["center"][0] + radius
        outside = tile(loaded, 3, int(edge_x + 1), owner="B", width=1)
        touching = tile(loaded, 4, int(edge_x), owner="B", width=1,
            center=(edge_x + radius, base["center"][1]))
        queries.build_air_geometry(loaded)
        loaded.select_map_units([fighter])
        screen = Orders_Screen()
        screen.start_with_province(base, loaded)
        position = (screen.panel_rect.right + 100, screen.panel_rect.centery)
        screen.exit_screen = Mock()
        for target, expected in ((outside, False), (touching, True)):
            with patch.object(c, "MOUSE_BUTTON_ACTIONS", c.default_mouse_button_actions()), \
                    patch.object(queries, "get_clicked_province", return_value=target), \
                    patch.object(loaded, "issue_selected_move_orders", wraps=loaded.issue_selected_move_orders) as move:
                for event_type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                    screen.handle_events([pygame.event.Event(event_type, button=3, pos=position)])
            move.assert_called_once()
            self.assertEqual(fighter["order"].get("type") == "AIR_ATTACK", expected)
        command = {"type": "unit_order", "province_id": base["id"], "unit_index": 0,
                   "unit_id": fighter["unit_id"], "order": dict(fighter["order"])}
        self.assertEqual(MapRealtimeDriver(loaded).validate_draft("A", [command])[0]["order"], fighter["order"])
        invalid = dict(command, order={"type": "AIR_ATTACK", "target_id": outside["id"]})
        with self.assertRaises(RealtimeError):
            MapRealtimeDriver(loaded).validate_draft("A", [invalid])
        screen.exit_screen.assert_not_called()

    def test_air_mission_popup_loads_valid_assets_and_applies_a_choice(self):
        from pathlib import Path
        from ui.navigation import modal_stack
        from ui.rendering import symbol_loader
        loaded = runtime_map()
        loaded.session.selection_mode = False
        loaded.session.player_country = "A"
        base = loaded.world.id_to_province[1]
        fighter = base["units"][0]
        fighter["order"] = {"type": "MOVE", "path": []}
        loaded.select_map_units([fighter])
        screen = Orders_Screen()
        screen.start_with_province(base, loaded)
        screen.open_air_mission_select(0, base)
        wrapper = modal_stack.active()
        popup = wrapper.screen
        try:
            self.assertEqual(popup.choices, c.AIR_MISSION_CHOICES)
            for index, (_mission, _label, icon) in enumerate(popup.choices):
                asset = Path(c.ASSETS_DIR) / (icon + ".png")
                self.assertEqual(asset.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(symbol_loader._resolve_name(icon)[1], icon)
            with patch.object(queries, "canonical_air_order", side_effect=AssertionError("frame air rule")), \
                    patch.object(queries, "get_air_targets", side_effect=AssertionError("frame range sweep")):
                wrapper.draw(self.surface)
            weakest_index = next(i for i, choice in enumerate(popup.choices) if choice[0] == "WEAKEST")
            popup.elements[weakest_index].callback()
            wrapper.update()
            self.assertEqual(fighter["order"]["priority"], "WEAKEST")
            self.assertIsNot(modal_stack.active(), wrapper)
        finally:
            if modal_stack.active() is wrapper:
                modal_stack.pop()

    def test_menu_move_and_strike_accept_both_clicks_retarget_and_survive_save_load(self):
        from data.map import save_map
        from ui.navigation import modal_stack
        for mission in ("MOVE", "STRIKE"):
            for button in (1, 3):
                with self.subTest(mission=mission, button=button), tempfile.TemporaryDirectory() as directory:
                    _original, _fighter, _rocket, path = make_runtime_save(directory)
                    loaded = Map(load_path=path, skip_initial_income=True)
                    loaded.session.selection_mode = False
                    loaded.session.player_country = "A"
                    base = loaded.world.id_to_province[1]
                    unit = base["units"][0]
                    loaded.select_map_units([unit])
                    target = base if mission == "MOVE" else loaded.world.id_to_province[2]
                    replacement = tile(loaded, 3, 50, owner="A" if mission == "MOVE" else "B")
                    queries.build_air_geometry(loaded)
                    screen = Orders_Screen()
                    screen.start_with_province(base, loaded)
                    screen.exit_screen = Mock()
                    before = deepcopy(unit["order"])
                    screen.open_air_mission_select(0, base)
                    wrapper = modal_stack.active()
                    popup = wrapper.screen
                    popup.elements[next(i for i, choice in enumerate(popup.choices)
                                        if choice[0] == mission)].callback()
                    wrapper.update()
                    self.assertEqual(unit["order"], before)
                    self.assertEqual(screen._air_target_mission, mission)
                    with patch.object(queries, "air_order_radius", side_effect=AssertionError("frame range calculation")), \
                            patch.object(queries, "canonical_air_order", side_effect=AssertionError("frame air rule")):
                        screen.draw_range_previews(self.surface)
                    screen.draw(self.surface)
                    position = (screen.panel_rect.right + 100, screen.panel_rect.centery)
                    with patch.object(pygame.mouse, "get_pos", return_value=position), \
                            patch.object(queries, "get_clicked_province", return_value=target), \
                            patch.object(screen, "set_air_target", wraps=screen.set_air_target) as choose:
                        for event_type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                            screen.handle_events([pygame.event.Event(event_type, button=button, pos=position)])
                    choose.assert_called_once_with(target)
                    self.assertIsNone(screen._air_target_mission)
                    self.assertEqual(queries.air_unit_mission(unit), mission)
                    with patch.object(pygame.mouse, "get_pos", return_value=position), \
                            patch.object(queries, "get_clicked_province", return_value=replacement):
                        for event_type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                            screen.handle_events([pygame.event.Event(event_type, button=3, pos=position)])
                    self.assertEqual(queries.air_unit_mission(unit), mission)
                    self.assertEqual(unit["order"]["target_id"], replacement["id"])
                    screen.exit_screen.assert_not_called()
                    with patch.object(c, "SAVES_DIR", directory):
                        asyncio.run(save_map.save_map_data(loaded, "retargeted"))
                    recovered = Map(load_path=os.path.join(directory, "retargeted"), skip_initial_income=True)
                    self.assertEqual(recovered.world.id_to_province[1]["units"][0]["order"], unit["order"])

    def test_unavailable_air_missions_remain_visible_and_ignore_clicks(self):
        from ui.navigation import modal_stack
        for name, invalid_base in (("V1 Flying Bomb I", False), ("V2 Rocket I", False),
                                   ("Monoplane Fighter I", True)):
            with self.subTest(unit=name, invalid_base=invalid_base):
                game = world()
                base = tile(game, 1, 8, water=invalid_base)
                unit = wing(base, name)
                screen = Orders_Screen()
                screen.map_screen = game
                screen.set_air_mission = Mock()
                screen.open_air_mission_select(0, base)
                wrapper = modal_stack.active()
                popup = wrapper.screen
                try:
                    self.assertEqual(popup.choices, c.AIR_MISSION_CHOICES)
                    for index, (mission, _label, _icon) in enumerate(popup.choices):
                        button = popup.elements[index]
                        unavailable = mission in ("CARRIER", "TRANSPORT", "AIR_DROP", "SUPPLY_DROP") or mission in queries.AIR_INTERCEPTION_PRIORITIES or (
                            invalid_base and mission in ("MOVE", "STRIKE"))
                        self.assertEqual(button.disabled, unavailable)
                        self.assertTrue(button.visible)
                        if unavailable:
                            for event_type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                                button.handle_event(pygame.event.Event(event_type,
                                    button=1, pos=button.rect.center))
                            button.callback()
                            screen.set_air_mission.assert_not_called()
                            self.assertIs(modal_stack.active(), wrapper)
                    popup.elements[0].callback()
                    screen.set_air_mission.assert_called_once_with(unit, base, "NONE", None)
                finally:
                    if modal_stack.active() is wrapper:
                        modal_stack.pop()

    def test_dismissing_air_mission_popup_preserves_idle_order(self):
        from ui.navigation import modal_stack
        game = world()
        base = tile(game, 1, 8)
        fighter = wing(base, "Monoplane Fighter I")
        screen = Orders_Screen()
        screen.map_screen = game
        before = dict(fighter["order"])
        screen.open_air_mission_select(0, base)
        wrapper = modal_stack.active()
        wrapper.screen.handle_back_key()
        wrapper.update()
        self.assertIsNot(modal_stack.active(), wrapper)
        self.assertEqual(fighter["order"], before)

    def test_actual_load_unpacks_legacy_air_trucks_with_health_and_identity_intact(self):
        with tempfile.TemporaryDirectory() as directory:
            _original, _fighter, rocket, path = make_runtime_save(directory, legacy_truck=True)
            loaded = Map(load_path=path, skip_initial_income=True)
            recovered = loaded.world.id_to_province[1]["units"][1]
            self.assertTrue(queries.is_air_unit(recovered))
            self.assertEqual(recovered["type"], rocket["original_type"])
            self.assertEqual(recovered["unit_id"], rocket["unit_id"])
            self.assertNotIn("original_type", recovered)
            self.assertAlmostEqual(recovered["health"] / recovered["max_health"], 0.4)

    def test_actual_save_load_and_air_orders_panel_draw_cache_only(self):
        with tempfile.TemporaryDirectory() as directory:
            original, fighter, rocket, path = make_runtime_save(directory)
            loaded = Map(load_path=path, skip_initial_income=True)
            loaded.session.selection_mode = False
            loaded.session.player_country = "A"
            base = loaded.world.id_to_province[1]
            self.assertEqual(base["units"][0]["order"], fighter["order"])
            self.assertTrue(queries.is_air_transport(base["units"][1]))
            self.assertEqual(base["units"][1]["original_type"], rocket["original_type"])
            loaded.select_map_units(base["units"])
            screen = Orders_Screen()
            screen.start_with_province(base, loaded)
            screen.start_bombard_targeting(0, base)
            with patch.object(queries, "get_air_targets", side_effect=AssertionError("frame range calculation")), \
                    patch.object(queries, "build_air_geometry", side_effect=AssertionError("frame geometry scan")):
                screen.draw(self.surface)

    def test_strike_losses_survive_actual_save_load(self):
        from data.map import save_map
        with tempfile.TemporaryDirectory() as directory:
            game, aircraft, _rocket, _path = make_runtime_save(directory)
            aircraft["defense"] = 0
            aircraft["order"] = {"type": "AIR_ATTACK", "base_id": 1, "target_id": 2}
            wing(game.world.id_to_province[2], "Infantry Type 1910", "B")
            before = aircraft["health"]
            air_processor.process_air_orders(game)
            self.assertLess(aircraft["health"], before)
            with patch.object(c, "SAVES_DIR", directory):
                asyncio.run(save_map.save_map_data(game, "after-strike"))
            loaded = Map(load_path=os.path.join(directory, "after-strike"), skip_initial_income=True)
            recovered = next(u for u in loaded.world.id_to_province[1]["units"]
                             if u["unit_id"] == aircraft["unit_id"])
            self.assertEqual(recovered["health"], aircraft["health"])
            self.assertEqual(recovered["order"], aircraft["order"])
            self.assertTrue(queries.is_air_unit(recovered))

    def test_group_orders_draw_and_update_reuse_the_selection_snapshot(self):
        loaded = runtime_map()
        base = loaded.world.id_to_province[1]
        aircraft = [base["units"][0]] + [
            wing(base, "Biplane Fighter I") for _ in range(30)]
        loaded.select_map_units(aircraft)
        screen = Orders_Screen()
        screen.start_with_province(base, loaded)
        with patch.object(loaded, "selected_unit_records",
                          wraps=loaded.selected_unit_records) as selected:
            screen.refresh_ui()
        selected.assert_called_once_with()
        self.assertEqual([unit for _key, unit, _base, _index in screen._roster_rows], aircraft)
        with patch.object(loaded, "selected_unit_records",
                          side_effect=AssertionError("frame selection scan")), \
                patch.object(screen, "_visible_rows",
                             side_effect=AssertionError("frame roster scan")), \
                patch.object(screen, "_order_summary",
                             side_effect=AssertionError("frame order rules")), \
                patch.object(queries, "common_army_for_units",
                             side_effect=AssertionError("frame army lookup")), \
                patch.object(pygame.mouse, "get_pos", return_value=screen.panel_rect.center):
            for _ in range(2):
                screen.update()
                screen.draw(self.surface)

    def test_group_orders_refresh_cached_records_after_state_and_permission_changes(self):
        loaded = runtime_map()
        base = loaded.world.id_to_province[1]
        first = base["units"][0]
        second = wing(base, "Biplane Fighter I")
        loaded.select_map_units([first, second])
        screen = Orders_Screen()
        screen.start_with_province(base, loaded)
        loaded.select_map_units([second])
        screen.update()
        self.assertEqual(screen._selected_display_records, [(second, base)])
        second["order"] = {"type": "AIR_PATROL", "base_id": base["id"], "priority": "RANDOM"}
        loaded.invalidate_map_presentation_cache()
        screen.update()
        row_key = screen._roster_rows[0][0]
        self.assertEqual(screen._row_order_summaries[row_key], screen._order_summary(row_key, second))
        player = SimpleNamespace(submitted=False, eliminated=False)
        loaded.session.mode = REALTIME
        loaded.realtime_player_id = "fixture-player"
        loaded.realtime_session = SimpleNamespace(phase="TURN", players={"fixture-player": player})
        screen.update()
        self.assertFalse(screen.read_only)
        previous_order = deepcopy(second["order"])
        player.submitted = True
        screen.update()
        self.assertTrue(screen.read_only)
        screen.set_selected_air_mission("NONE")
        self.assertEqual(second["order"], previous_order)

    def test_roster_refresh_reuses_overlay_until_selected_ranges_change(self):
        loaded = runtime_map()
        base = loaded.world.id_to_province[1]
        remote = loaded.world.id_to_province[2]
        first = base["units"][0]
        second = wing(remote, "Biplane Fighter I")
        loaded.select_map_units([first, second])
        screen = Orders_Screen()
        screen.start_with_province(base, loaded)
        screen.draw_range_previews(self.surface)
        cached = screen._air_range_layer
        cached_key = screen._air_range_layer_key
        screen.refresh_ui()
        with patch.object(screen, "draw_air_range", side_effect=AssertionError("unchanged overlay")):
            screen.draw_range_previews(self.surface)
        self.assertIs(screen._air_range_layer, cached)
        self.assertEqual(screen._air_range_layer_key, cached_key)
        loaded.select_map_units([second])
        screen.refresh_ui()
        with patch.object(screen, "draw_air_range", wraps=screen.draw_air_range) as draw:
            screen.draw_range_previews(self.surface)
        draw.assert_called_once_with(cached, remote,
            queries.air_order_radius(second, "AIR_REPOSITION"), (0, 255, 0))
        self.assertNotEqual(screen._air_range_layer_key, cached_key)
        loaded.clear_map_unit_selection()
        screen.refresh_ui()
        self.assertIsNone(screen._air_range_layer)

    def test_range_preview_rules_are_shared_by_equivalent_aircraft(self):
        loaded = runtime_map()
        base = loaded.world.id_to_province[1]
        remote = loaded.world.id_to_province[2]
        patrol = base["units"][0]
        idle = [wing(base, "Biplane Fighter I") for _ in range(30)]
        remote_idle = wing(remote, "Biplane Fighter I")
        missile = wing(base, "V2 Rocket I")
        records = [(unit, base) for unit in [patrol, *idle, missile]] + [(remote_idle, remote)]
        screen = Orders_Screen()
        screen.map_screen = loaded
        screen._air_range_records = records
        for destination in (base, remote):
            expected_move, expected_strike = [], []
            for unit, origin in records:
                kind = queries.air_range_preview_kind(loaded, unit, destination)
                expected = expected_move if kind == "AIR_REPOSITION" else expected_strike
                preview = (origin, queries.air_order_radius(unit, kind))
                if preview not in expected:
                    expected.append(preview)
            with patch.object(queries, "air_range_preview_kind",
                              wraps=queries.air_range_preview_kind) as kind_rule, \
                    patch.object(queries, "air_order_radius",
                                 wraps=queries.air_order_radius) as radius_rule:
                screen._refresh_air_range_previews(destination)
            self.assertEqual(kind_rule.call_count, 3)
            self.assertEqual(radius_rule.call_count, 3)
            self.assertEqual(screen.air_range_previews, expected_move)
            self.assertEqual(screen.air_strike_range_previews, expected_strike)

    def test_air_range_previews_deduplicate_and_use_cached_rules(self):
        from ui.panels.unit_command_rows import BOMBARD_TARGET_COLOR, MOVE_TARGET_COLOR
        loaded = runtime_map()
        loaded.session.selection_mode = False
        loaded.session.player_country = "A"
        base = loaded.world.id_to_province[1]
        fighter = base["units"][0]
        duplicate = wing(base, "Biplane Fighter I", order={"type": "AIR_PATROL"})
        loaded.select_map_units([fighter, duplicate])
        screen = Orders_Screen()
        screen.start_with_province(base, loaded)
        loaded.camera.pos.update(0, 0)
        loaded.camera.zoom = 2
        loaded.camera.tilt_factor = 0.5
        self.assertEqual(len(screen.air_range_previews), 0)
        self.assertEqual(len(screen.air_strike_range_previews), 1)
        for kind, color in (("AIR_REPOSITION", MOVE_TARGET_COLOR), ("AIR_ATTACK", BOMBARD_TARGET_COLOR)):
            with self.subTest(kind=kind):
                for unit in (fighter, duplicate):
                    unit["order"] = ({"type": "AIR_PATROL"} if kind == "AIR_ATTACK"
                                     else {"type": "MOVE", "path": []})
                screen.refresh_ui()
                clip_before = self.surface.get_clip()
                with patch.object(pygame.draw, "ellipse", wraps=pygame.draw.ellipse) as ellipse, \
                        patch.object(screen, "draw_target_markers", side_effect=AssertionError("air tile markers")), \
                        patch.object(queries, "get_air_targets", side_effect=AssertionError("frame targets")), \
                        patch.object(queries, "air_order_radius", side_effect=AssertionError("frame radius")):
                    screen.draw_range_previews(self.surface)
                self.assertEqual(ellipse.call_count, 1)
                self.assertEqual(self.surface.get_clip(), clip_before)

    def test_air_range_hover_events_switch_the_cached_circle_and_lock_active_missions(self):
        from ui.panels.unit_command_rows import BOMBARD_TARGET_COLOR, MOVE_TARGET_COLOR
        loaded = runtime_map()
        loaded.session.selection_mode = False
        loaded.session.player_country = "A"
        base = loaded.world.id_to_province[1]
        enemy = loaded.world.id_to_province[2]
        fighter = base["units"][0]
        fighter["order"] = {"type": "MOVE", "path": []}
        loaded.select_map_units([fighter])
        screen = Orders_Screen()
        screen.start_with_province(base, loaded)
        position = (screen.panel_rect.right + 100, screen.panel_rect.centery)
        targets = ((base, MOVE_TARGET_COLOR, "AIR_REPOSITION"),
                   (None, MOVE_TARGET_COLOR, "AIR_REPOSITION"),
                   (enemy, BOMBARD_TARGET_COLOR, "AIR_ATTACK"),
                   (None, BOMBARD_TARGET_COLOR, "AIR_ATTACK"),
                   (base, MOVE_TARGET_COLOR, "AIR_REPOSITION"),
                   (None, MOVE_TARGET_COLOR, "AIR_REPOSITION"))
        for index, (target, color, kind) in enumerate(targets):
            with self.subTest(target=target["id"] if target else None, index=index):
                event_position = (position[0] + index, position[1])
                with patch.object(pygame.mouse, "get_pos", return_value=event_position), \
                        patch.object(queries, "get_clicked_province", return_value=target):
                    screen.handle_events([pygame.event.Event(pygame.MOUSEMOTION,
                        pos=event_position, rel=(1, 0), buttons=(0, 0, 0))])
                previous_key = screen._air_range_layer_key
                with patch.object(screen, "draw_air_range", wraps=screen.draw_air_range) as draw, \
                        patch.object(queries, "air_range_preview_kind", side_effect=AssertionError("frame mission rule")), \
                        patch.object(queries, "air_order_radius", side_effect=AssertionError("frame radius")), \
                        patch.object(queries, "get_clicked_province", side_effect=AssertionError("unchanged input")):
                    screen.draw_range_previews(self.surface)
                    screen._refresh_air_range_hover(event_position)
                if screen._air_range_layer_key != previous_key:
                    draw.assert_called_once_with(screen._air_range_layer, base,
                        queries.air_order_radius(fighter, kind), color)
                else:
                    draw.assert_not_called()
                if target is None:
                    screen.refresh_ui()
                    with patch.object(screen, "draw_air_range") as refreshed_draw:
                        screen.draw_range_previews(self.surface)
                    refreshed_draw.assert_not_called()
        # Moving over controls also retains the last preview.
        screen._refresh_air_range_hover(screen.panel_rect.center)
        self.assertEqual(screen.air_strike_range_previews, [])
        self.assertEqual(screen.air_range_previews,
                         [(base, queries.air_order_radius(fighter, "AIR_REPOSITION"))])
        screen.set_air_mission(fighter, base, "RANDOM")
        self.assertEqual(screen.air_range_previews, [])
        self.assertEqual(screen.air_strike_range_previews,
                         [(base, queries.air_order_radius(fighter, "AIR_PATROL"))])

    def test_range_cache_invalidates_camera_radius_and_clip(self):
        game = world()
        game.world.map_w, game.world.map_h = 160, 120
        base = tile(game, 1, 8)
        game.camera = SimpleNamespace(pos=pygame.Vector2(-10, -10), zoom=1, tilt_factor=1)
        game.top_ui_height = game.total_ui_h = 0
        screen = Orders_Screen()
        screen.map_screen = game
        screen.target_province = base
        plane = wing(base)
        screen._air_range_records = [(plane, base)]
        screen._refresh_air_range_previews()
        surface = pygame.Surface((200, 150), pygame.SRCALPHA)
        clip = pygame.Rect(2, 3, 195, 140)
        surface.set_clip(clip)
        with patch.object(pygame.draw, "ellipse", wraps=pygame.draw.ellipse) as ellipse:
            screen.draw_range_previews(surface)
            screen.draw_range_previews(surface)
            self.assertEqual(ellipse.call_count, 1)
            self.assertEqual(surface.get_clip(), clip)
            game.camera.pos.x += 5
            screen.draw_range_previews(surface)
            game.camera.zoom = 0.5
            screen.draw_range_previews(surface)
            queries.air_unit_stats(plane)["air_range_px"] += 10
            screen._refresh_air_range_previews()
            screen.draw_range_previews(surface)
            surface.set_clip(pygame.Rect(5, 6, 170, 100))
            screen.draw_range_previews(surface)
            self.assertEqual(ellipse.call_count, 5)

    def test_many_air_bases_share_one_reusable_overlay_and_one_blit(self):
        class RecordingSurface(pygame.Surface):
            def blit(self, *args, **kwargs):
                self.blit_count += 1
                return super().blit(*args, **kwargs)

        game = world()
        game.world.map_w, game.world.map_h = 2400, 1600
        game.camera = SimpleNamespace(pos=pygame.Vector2(0, 0), zoom=1, tilt_factor=1)
        game.top_ui_height = game.total_ui_h = 0
        screen = Orders_Screen()
        screen.map_screen = game
        for index in range(60):
            base = tile(game, index + 1, index * 10,
                        center=(100 + index % 10 * 140, 100 + index // 10 * 120))
            plane = wing(base, order={"type": "AIR_PATROL"} if index % 2 else None)
            screen._air_range_records.append((plane, base))
        screen.target_province = base
        screen._refresh_air_range_previews()
        surface = RecordingSurface((1600, 900))
        surface.blit_count = 0
        with patch.object(pygame, "Surface", wraps=pygame.Surface) as allocate, \
                patch.object(screen, "draw_air_range", wraps=screen.draw_air_range) as draw:
            screen.draw_range_previews(surface)
            self.assertEqual(draw.call_count, len(screen._air_range_records))
            cached = screen._air_range_layer
            with patch.object(screen, "draw_air_range", side_effect=AssertionError("frame rasterization")), \
                    patch.object(queries, "air_order_radius", side_effect=AssertionError("frame range rules")):
                for _ in range(3):
                    screen.draw_range_previews(surface)
            for _ in range(3):
                game.camera.pos.x += 1
                screen.draw_range_previews(surface)
            allocate.assert_called_once()
        self.assertIs(screen._air_range_layer, cached)
        self.assertEqual(surface.blit_count, 7)

    def test_range_overlay_invalidates_tilt_wrap_map_viewport_and_mission(self):
        game = world()
        game.world.map_w, game.world.map_h = 300, 200
        game.camera = SimpleNamespace(pos=pygame.Vector2(0, 0), zoom=1, tilt_factor=1)
        game.top_ui_height = game.total_ui_h = 0
        base = tile(game, 1, 8)
        plane = wing(base)
        screen = Orders_Screen()
        screen.map_screen = game
        screen.target_province = base
        screen._air_range_records = [(plane, base)]
        screen._refresh_air_range_previews()
        surface = pygame.Surface((320, 240))
        screen.draw_range_previews(surface)
        changes = (
            (game.camera, "tilt_factor", 0.5),
            (game, "loop_map", True),
            (game, "map_w", 400),
            (game, "map_h", 300),
            (game, "top_ui_height", 10),
            (game, "total_ui_h", 20),
        )
        for target, field, value in changes:
            with self.subTest(field=field):
                previous_key = screen._air_range_layer_key
                setattr(state_owner(target, field), field, value)
                with patch.object(screen, "draw_air_range", wraps=screen.draw_air_range) as draw:
                    screen.draw_range_previews(surface)
                    screen.draw_range_previews(surface)
                draw.assert_called_once()
                self.assertNotEqual(screen._air_range_layer_key, previous_key)
        previous_layer = screen._air_range_layer
        screen.draw_range_previews(pygame.Surface((500, 350)))
        self.assertIsNot(screen._air_range_layer, previous_layer)
        for change in (lambda: base.update(center=(50, 40)),
                       lambda: plane.update(order={"type": "AIR_PATROL"})):
            previous_key = screen._air_range_layer_key
            change()
            screen._refresh_air_range_previews()
            with patch.object(screen, "draw_air_range", wraps=screen.draw_air_range) as draw:
                screen.draw_range_previews(surface)
                screen.draw_range_previews(surface)
            draw.assert_called_once()
            self.assertNotEqual(screen._air_range_layer_key, previous_key)

    def test_tournament_players_share_the_snapshot_and_apply_fog_locally(self):
        with tempfile.TemporaryDirectory() as directory:
            game, fighter, _rocket, _path = make_runtime_save(directory)
            far = tile(game, 3, 1500, owner="B")
            hidden = wing(far, "V2 Rocket I", "B")
            game.world.raw_json_data = {p["json_key"]: dict(p) for p in game.world.map_data.values()}
            archive = os.path.join(directory, "air.gd5tour")
            with patch.object(c, "TOURNAMENT_SAVES_DIR", directory), \
                    patch.object(tournament_files, "run_with_progress", synchronous_progress):
                tournament_files.export_tournament(game, archive, "host-key", {"A": "a-key", "B": "b-key"})
                with open(archive) as handle:
                    payload = json.load(handle)
                entry = payload["verification_table"][
                    tournament_files.key_index("a-key", tournament_files.read_key_salt(payload))]
                context = tournament_files.decrypt_dict(entry["enc_session"], "a-key")["sk"]
                self.assertEqual(context, game.session.multiplayer_session_key)
                self.assertIsInstance(tournament_files.decrypt_dict(payload["game_data"], context), dict)
                self.assertNotIn("player_game_data", payload)
                result = tournament_files.load_tournament(archive, "a-key")
                self.assertTrue(result[0])
                loaded = Map(load_path=result[3], skip_initial_income=True)
                self.assertEqual(loaded.world.id_to_province[3]["units"][0]["unit_id"], hidden["unit_id"])
                tournament_files.strip_sensitive_data_for_viewer(loaded, "A")
                visible, _partial = queries.get_visible_provinces(loaded)
                self.assertNotIn(3, visible)
                self.assertEqual(loaded.world.id_to_province[1]["units"][0]["unit_id"], fighter["unit_id"])
                self.assertIn(hidden, far["units"])

    def test_ground_combat_rosters_show_cached_casualties_without_mutating_aircraft(self):
        from ui.panels import sidebar_info
        from screens.game.battle_screen import Battle_Screen
        loaded = runtime_map()
        loaded.session.selection_mode = False
        loaded.session.player_country = "A"
        base = loaded.world.id_to_province[1]
        aircraft = base["units"][0]
        wing(base, "WW1 Tank I", "B")
        loaded.selected_province = base
        loaded.invalidate_map_presentation_cache()
        battle_screen = Battle_Screen(loaded, base, loaded, self.surface.get_rect())
        sidebar_row = loaded._unit_roster_cache[1][2][id(aircraft)]
        battle_row = battle_screen.view.combat_row_data[id(aircraft)]
        self.assertEqual(sidebar_row["attack"], battle_row["attack"])
        self.assertEqual(sidebar_row["profile"]["attack"], 0)
        self.assertEqual(battle_row["profile"]["health"], 0)
        with patch.object(combat_rules, "build_battle", side_effect=AssertionError("frame battle")), \
                patch.object(queries, "ground_combat_profile", side_effect=AssertionError("frame conversion")), \
                patch.object(combat_rules, "effective_damage_multiplier", side_effect=AssertionError("frame damage")):
            sidebar_info.draw_unit_roster(loaded, self.surface, base, base["units"], True, 0, 0, 370)
            battle_screen.draw(self.surface)
        self.assertTrue(queries.is_air_unit(aircraft))

    def test_editor_air_brush_requires_land(self):
        from screens.game import map_input 
        loaded = runtime_map(force_editor=True)
        loaded.secondary_mode = "BLANK"
        loaded.editor_mode = "UNIT"
        loaded.brush_unit = "Monoplane Bomber I"
        base = loaded.world.id_to_province[1]
        event = pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=(600, 400), button=1)
        for terrain, allowed in (("Plains", True), (c.WATER_TERRAINS[0], False)):
            with self.subTest(terrain=terrain):
                base["terrain"] = terrain
                before = len(base["units"])
                with patch.object(queries, "get_clicked_province", return_value=base):
                    map_input.handle_map_events(loaded, event)
                self.assertEqual(len(base["units"]), before + int(allowed))


if __name__ == "__main__":
    unittest.main()
