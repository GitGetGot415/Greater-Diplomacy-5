"""Standing orders must survive the AI's per-turn movement re-plan.

ai_construction issues DISBAND, then ai_movement runs a few lines later in
prepare_turn and used to clear every AI unit's order back to MOVE. DISBAND is
only executed later still, by movement_processor, so the order was always gone
by the time anything could act on it -- which meant no AI unit had ever been
disbanded in the game's history: peacetime militia accumulated forever and the
obsolete-unit cull never ran once.
"""

import unittest
from unittest.mock import patch


import data.constants as c
from data import queries
from map_logic.ai import ai_tuning
from tests.stub_map_screen import MapDouble, fill_state_defaults
from map_logic.ai import ai_air_orders, ai_front_guard, ai_movement, ai_movement_paths, ai_retreat, ai_strike_orders, ai_world
from map_logic.system32 import combat_forecast


class FakeScreen(MapDouble):
    def __init__(self, units):
        self.world.map_data = {
            "p1": {"id": 1, "json_key": "p1", "owner": "Avaria", "neighbors": [],
                   "units": units}
        }
        self.world.id_to_province = {1: self.world.map_data["p1"]}
        self.world.nation_data = {"Avaria": {}}
        fill_state_defaults(self)


def unit(order):
    return {"type": "Militia I", "owner": "Avaria", "health": 500, "order": order}


class OrderResetTests(unittest.TestCase):

    def reset(self, units):
        screen = FakeScreen(units)
        return ai_movement._reset_orders_and_collect_units(screen, ["Avaria"])

    def test_a_disband_order_survives_the_reset(self):
        u = unit({"type": "DISBAND", "turns_left": 1})
        self.reset([u])
        self.assertEqual(u["order"]["type"], "DISBAND")

    def test_a_converting_unit_is_left_alone(self):
        u = unit({"type": "CONVERT", "turns_left": 2, "to": "Convoy"})
        self.reset([u])
        self.assertEqual(u["order"]["type"], "CONVERT")
        self.assertEqual(u["order"]["turns_left"], 2, "the timer must not restart")

    def test_a_committed_unit_is_not_offered_for_re_tasking(self):
        """Leaving the order alone but still handing the unit to the movement
        planner would just get the order overwritten a moment later."""
        busy = unit({"type": "DISBAND", "turns_left": 1})
        free = unit({"type": "MOVE", "path": [7]})
        country_units, _ = self.reset([busy, free])
        collected = [u for u, _prov in country_units["Avaria"]]
        self.assertEqual(collected, [free])

    def test_an_ordinary_move_order_is_still_cleared(self):
        """The re-plan is the point; a stale path must not survive."""
        u = unit({"type": "MOVE", "path": [3, 4, 5]})
        self.reset([u])
        self.assertEqual(u["order"], {"type": "MOVE", "path": []})

    def test_a_bombard_order_is_cleared_so_the_ai_re_aims(self):
        """Bombardment is decided fresh each turn from where the enemy is now."""
        u = unit({"type": "BOMBARD", "target_id": 9})
        self.reset([u])
        self.assertEqual(u["order"], {"type": "MOVE", "path": []})

    def test_the_preserved_set_is_the_shared_one(self):
        """Both this and the player's 'cannot move while busy' check read the
        same constant, so they cannot drift apart."""
        for kind in c.MULTI_TURN_ORDER_TYPES:
            self.assertIn(kind, c.ORDERS_BLOCKING_MOVEMENT)


class BombardmentScreen(MapDouble):
    """Three tiles in a row: home - near - far."""

    def __init__(self, near_units=(), far_units=()):
        self.world.map_data = {
            "home": {"id": 1, "json_key": "home", "owner": "Avaria", "neighbors": [2],
                     "units": []},
            "near": {"id": 2, "json_key": "near", "owner": "Bruland", "neighbors": [1, 3],
                     "units": list(near_units)},
            "far": {"id": 3, "json_key": "far", "owner": "Bruland", "neighbors": [2],
                    "units": list(far_units)},
        }
        self.world.id_to_province = {p["id"]: p for p in self.world.map_data.values()}
        self.world.scenario_settings = {"fog_of_war": False}
        self.world.nation_data = {"Avaria": {"at_war_with": ["Bruland"]},
                            "Bruland": {"at_war_with": ["Avaria"]}}


def enemy(attack=500, health=2000):
    return {"type": "Infantry Type 1936", "owner": "Bruland",
            "attack": attack, "defense": 0, "health": health}


class BombardmentTests(unittest.TestCase):
    """The AI had no bombardment code at all -- it bought guns, priced them for
    a barrage, then walked them into melee to swing a much smaller melee attack.
    """

    def setUp(self):
        from unittest.mock import patch
        from data import queries
        base = {"health": 200, "attack": 10, "defense": 0, "speed": 1,
                "cost_materials": 10, "cost_manpower": 10, "cost_fuel": 0, "production_time": 1}
        library = {"Fixture Gun": dict(base, bombard_attack=30, bombard_range=1),
                   "Fixture Long Gun": dict(base, bombard_attack=30, bombard_range=2),
                   "Fixture Rifles": dict(base)}
        self.enterContext(patch.object(queries, "get_unit_library", return_value=library))

    def gun(self, screen, kind="Fixture Gun"):
        unit = {"type": kind, "owner": "Avaria", "health": 200,
                "order": {"type": "MOVE", "path": []}}
        screen.world.map_data["home"]["units"].append(unit)
        return unit

    def test_a_gun_shells_an_adjacent_enemy_instead_of_charging_it(self):
        screen = BombardmentScreen(near_units=[enemy()])
        gun = self.gun(screen)
        fired = ai_movement._try_bombard(screen, "Avaria", gun, screen.world.map_data["home"])
        self.assertTrue(fired)
        self.assertEqual(gun["order"], {"type": "BOMBARD", "target_id": 2})

    def test_a_gun_with_nothing_in_range_is_left_to_move(self):
        screen = BombardmentScreen()
        gun = self.gun(screen)
        self.assertFalse(ai_movement._try_bombard(screen, "Avaria", gun, screen.world.map_data["home"]))
        self.assertEqual(gun["order"], {"type": "MOVE", "path": []})

    def test_an_ordinary_unit_never_bombards(self):
        screen = BombardmentScreen(near_units=[enemy()])
        rifles = self.gun(screen, "Fixture Rifles")
        self.assertFalse(ai_movement._try_bombard(screen, "Avaria", rifles,
                                                  screen.world.map_data["home"]))

    def test_range_two_reaches_past_the_next_tile(self):
        """The artificial long-range gun can reach the farther tile."""
        screen = BombardmentScreen(far_units=[enemy()])
        short, long = self.gun(screen, "Fixture Gun"), self.gun(screen, "Fixture Long Gun")
        self.assertFalse(ai_movement._try_bombard(screen, "Avaria", short,
                                                  screen.world.map_data["home"]))
        self.assertTrue(ai_movement._try_bombard(screen, "Avaria", long,
                                                 screen.world.map_data["home"]))
        self.assertEqual(long["order"]["target_id"], 3)

    def test_the_heaviest_enemy_stack_is_picked(self):
        screen = BombardmentScreen(near_units=[enemy(attack=10, health=10)],
                                   far_units=[enemy(attack=900, health=5000)])
        gun = self.gun(screen, "Fixture Long Gun")
        ai_movement._try_bombard(screen, "Avaria", gun, screen.world.map_data["home"])
        self.assertEqual(gun["order"]["target_id"], 3)

    def test_a_tile_holding_only_non_enemies_is_not_shelled(self):
        neutral = dict(enemy(), owner="Cirenia")
        screen = BombardmentScreen(near_units=[neutral])
        gun = self.gun(screen)
        self.assertFalse(ai_movement._try_bombard(screen, "Avaria", gun,
                                                  screen.world.map_data["home"]))

    def test_a_gun_riding_a_convoy_cannot_fire(self):
        """The loaded name is not in the unit library and not in the table."""
        screen = BombardmentScreen(near_units=[enemy()])
        loaded = self.gun(screen, "Convoy (Fixture Gun)")
        self.assertFalse(ai_movement._try_bombard(screen, "Avaria", loaded,
                                                  screen.world.map_data["home"]))


#: Everything _build_target_assignments hands to _assign_unit_orders. Kept in
#: one place and checked against the real builder below, because a hand-rolled
#: double that quietly lacks a key the real one supplies is a test that passes
#: for the wrong reason -- or, as here, fails in a file about bombardment.
ASSIGNMENT_KEYS = ("target_destinations", "naval_destinations",
                   "target_assignments", "naval_assignments",
                   "target_stacks", "naval_stacks", "target_capacity")


def empty_ctx(**over):
    ctx = {"unsafe_waters": set(), "friendly_countries": {"Avaria"}, "war_borders": set(),
           "peace_borders": set(), "coastal_borders": set(), "unclaimed_targets": set(),
           "active_battles": set(), "lost_battles": {}, "at_war": True}
    ctx.update({key: [] if key.endswith("destinations") else {} for key in ASSIGNMENT_KEYS})
    ctx.update(over)
    return ctx


class CtxFixtureTests(unittest.TestCase):
    def test_the_fixture_carries_what_the_real_builder_produces(self):
        built = ai_movement._build_target_assignments(
            [], {"peace_borders": set(), "coastal_borders": set(), "war_borders": set(),
                 "unclaimed_targets": set(), "all_unclaimed_coasts": set(),
                 "enemy_targets": set(), "all_enemy_coasts": set(),
                 "enemy_coastal_waters": set(), "expedition_targets": set()},
            {"active_battles": set(), "lost_battles": set(), "friendly_convoys": set(), "convoy_in_combat": set(),
             "convoy_near_ship": set(), "convoy_near_coast": set()},
            at_war=True, water_ids=set(), context=None)
        self.assertEqual(set(built), set(ASSIGNMENT_KEYS))


class BombardmentPriorityTests(unittest.TestCase):
    """Where the barrage sits relative to the retreat decisions.

    A gun that can shell should shell rather than charge -- but a fleet that is
    losing should still withdraw rather than stand and fire, which is what putting
    the attempt ahead of the naval retreat check would have caused.
    """

    def screen_with_a_losing_fleet(self):
        screen = BombardmentScreen()
        home = screen.world.map_data["home"]
        home["neighbors"] = [2, 3]
        screen.world.map_data["far"]["neighbors"] = [1, 2]
        # A sea tile to run to, and an overwhelming enemy fleet in our own.
        for key in ("home", "near", "far"):
            screen.world.map_data[key]["terrain"] = "ocean"
        ship = {"type": "Aircraft Carrier III", "owner": "Avaria", "health": 500,
                "attack": 10, "defense": 0, "order": {"type": "MOVE", "path": []}}
        home["units"] = [ship, dict(enemy(attack=99999, health=99999))]
        screen.world.map_data["near"]["units"] = [enemy()]
        return screen, ship

    def test_a_losing_fleet_withdraws_instead_of_shelling(self):
        screen, ship = self.screen_with_a_losing_fleet()
        units_info = [(ship, screen.world.map_data["home"])]
        battles = ai_movement._track_battles_and_convoys(
            screen, "Avaria", units_info, {"Avaria"}, set(), set(), set())
        self.assertEqual(battles["lost_battles"], {1})
        ai_movement._assign_unit_orders(
            screen, "Avaria", units_info, empty_ctx(lost_battles=battles["lost_battles"]),
            {1, 2, 3}, {1, 2, 3}, {})
        self.assertNotEqual(ship["order"].get("type"), "BOMBARD")
        self.assertTrue(ship["order"].get("path"), "it should be running")

    def test_a_gun_holding_a_contested_tile_fires_while_it_holds(self):
        """Bombarding does not stop a unit fighting where it stands, so a gun
        pinned in a melee has no reason not to also shell the tile next door."""
        screen = BombardmentScreen(near_units=[enemy()])
        home = screen.world.map_data["home"]
        gun = {"type": "Artillery III", "owner": "Avaria", "health": 200,
               "attack": 100, "defense": 0, "order": {"type": "MOVE", "path": []}}
        home["units"] = [gun, dict(enemy(attack=1, health=1))]
        ai_movement._assign_unit_orders(
            screen, "Avaria", [(gun, home)], empty_ctx(), {1, 2, 3}, set(), {})
        self.assertEqual(gun["order"], {"type": "BOMBARD", "target_id": 2})


def plan_and_assign(screen, units_info, ctx, neighbor_ids):
    """The strike planner, then the per-unit pass, as _generate_unit_orders runs them."""
    reserved = set()
    ctx["reserved_units"] = reserved
    ground = set(neighbor_ids)
    ai_strike_orders.reserve_strike_orders(screen, "Avaria", units_info, ctx, reserved, ground)
    ai_movement._assign_unit_orders(screen, "Avaria", units_info, ctx, ground, set(), neighbor_ids)


class ImmediateLossAttackTests(unittest.TestCase):
    def context(self, target_id=2):
        ctx = empty_ctx(
            enemy_targets={target_id},
            target_destinations=[target_id],
            target_assignments={target_id: 0},
            target_stacks={target_id: 0},
            expedition_targets=set(),
        )
        return ctx

    def screen(self, defender):
        screen = BombardmentScreen(near_units=[defender])
        attacker_prov = screen.world.map_data["home"]
        attacker_prov["units"] = []
        attacker_prov["neighbors"] = [2]
        screen.world.map_data["near"]["neighbors"] = [1]
        return screen

    def attacker(self, attack=100, health=100):
        return {"type": "Infantry Type 1936", "owner": "Avaria",
                "attack": attack, "defense": 0, "health": health,
                "max_health": health, "speed": 1,
                "order": {"type": "MOVE", "path": []}}

    def defender(self, attack=100, health=100):
        return {"type": "Infantry Type 1936", "owner": "Bruland",
                "attack": attack, "defense": 0, "health": health,
                "max_health": health}

    def test_it_does_not_charge_when_the_first_exchange_wipes_the_attacker(self):
        screen = self.screen(self.defender(attack=1000, health=1000))
        attacker = self.attacker(attack=1, health=1)
        screen.world.map_data["home"]["units"] = [attacker]

        plan_and_assign(screen, [(attacker, screen.world.map_data["home"])], self.context(), {1: [2], 2: [1]})

        self.assertEqual(attacker["order"], {"type": "MOVE", "path": []})

    def test_it_still_charges_when_the_attacker_can_survive(self):
        screen = self.screen(self.defender(attack=1, health=1000))
        attacker = self.attacker(attack=100, health=100)
        screen.world.map_data["home"]["units"] = [attacker]

        plan_and_assign(screen, [(attacker, screen.world.map_data["home"])], self.context(), {1: [2], 2: [1]})

        self.assertEqual(attacker["order"]["path"], [2])


def fixture_unit(owner="Avaria", attack=100, health=100, max_health=None, defense=0):
    """A unit read entirely from its own fields; no library entry backs it."""
    return {"type": "Fixture Rifles", "owner": owner, "attack": attack,
            "defense": defense, "health": health,
            "max_health": max_health or health, "speed": 1,
            "order": {"type": "MOVE", "path": []}}


class GridScreen(MapDouble):
    """Provinces from {id: (owner, neighbors)}; Avaria and Bruland at war, without fog unless a test asks for it."""

    def __init__(self, layout, scenario_settings=None):
        self.world.map_data = {}
        for pid, (owner, neighbors) in layout.items():
            self.world.map_data[str(pid)] = {"id": pid, "json_key": str(pid), "owner": owner,
                                       "cores": [owner], "neighbors": list(neighbors),
                                       "units": [], "buildings": [], "terrain": "plains",
                                       "is_coastal": False}
        self.world.id_to_province = {p["id"]: p for p in self.world.map_data.values()}
        self.world.nation_data = {"Avaria": {"at_war_with": ["Bruland"]},
                            "Bruland": {"at_war_with": ["Avaria"]},
                            "Cirenia": {"at_war_with": []}}
        self.world.scenario_settings = {"fog_of_war": False, **(scenario_settings or {})}
        fill_state_defaults(self)

    def place(self, pid, *units):
        self.world.id_to_province[pid]["units"].extend(units)
        return [(unit, self.world.id_to_province[pid]) for unit in units]


class NavalReinforcementTests(unittest.TestCase):
    def setUp(self):
        library = {"Fixture Warship": {"naval_unit": True}, "Fixture Rifles": {"naval_unit": False}}
        self.enterContext(patch.object(ai_movement.queries, "get_unit_library", return_value=library))

    def board(self, layout):
        screen = GridScreen(layout)
        for province in screen.world.id_to_province.values():
            if province["owner"] == "Ocean":
                province["terrain"] = "coastal_sea"
            else:
                province["is_coastal"] = any(screen.world.id_to_province[n]["owner"] == "Ocean" for n in province["neighbors"])
        return screen

    def ship(self, owner="Avaria"):
        return dict(fixture_unit(owner, attack=10, health=200), type="Fixture Warship")

    def convoy(self):
        return dict(fixture_unit(attack=1), type="Convoy (Fixture Rifles)")

    def plan(self, screen):
        ai_movement.process_ai_unit_orders(screen, countries=["Avaria"])

    def test_combat_ship_reinforces_an_offshore_battle_without_land_targets(self):
        screen = self.board({1: ("Ocean", [2]), 2: ("Ocean", [1, 3]), 3: ("Ocean", [2])})
        reserve = self.ship()
        convoy = self.convoy()
        reinforcement = screen.place(1, reserve)
        screen.place(2, self.ship(), self.ship("Bruland"))
        reinforcement += screen.place(3, convoy)

        self.assertEqual(ai_retreat.available_reinforcements(screen, "Avaria", screen.world.id_to_province[2], reinforcement), [reserve])

        self.plan(screen)

        self.assertEqual(reserve["order"]["path"], [2])
        self.assertEqual(convoy["order"]["path"], [])

    def test_convoy_withdraws_to_shore_while_ships_reinforce(self):
        screen = self.board({1: ("Avaria", [2]), 2: ("Ocean", [1, 3]), 3: ("Ocean", [2])})
        guard = fixture_unit()
        convoy = self.convoy()
        reserve = self.ship()
        screen.place(1, guard)
        screen.place(2, convoy, self.ship(), self.ship("Bruland"))
        screen.place(3, reserve)

        self.plan(screen)

        self.assertEqual(convoy["order"]["path"], [1])
        self.assertEqual(reserve["order"]["path"], [2])
        self.assertEqual(guard["order"], {"type": "MOVE", "path": []})

    def test_ships_reinforce_allied_naval_battles_against_a_shared_enemy(self):
        for mutual_enemy in (True, False):
            with self.subTest(mutual_enemy=mutual_enemy):
                screen = self.board({1: ("Ocean", [2]), 2: ("Ocean", [1])})
                enemy_owner = "Bruland" if mutual_enemy else "Dornia"
                queries.set_country_faction(screen.world.nation_data, 'Avaria', 'Fixture Faction')
                screen.world.nation_data['Cirenia'].update(at_war_with=[enemy_owner])
                queries.set_country_faction(screen.world.nation_data, 'Cirenia', 'Fixture Faction')
                screen.world.nation_data.setdefault(enemy_owner, {"at_war_with": []})["at_war_with"].append("Cirenia")
                reserve = self.ship()
                screen.place(1, reserve)
                screen.place(2, self.ship("Cirenia"), self.ship(enemy_owner))

                self.plan(screen)

                self.assertEqual(reserve["order"]["path"], [2] if mutual_enemy else [])

    def test_amphibious_route_uses_clear_water_to_reinforce_coastal_land(self):
        screen = self.board({1: ("Avaria", [2, 3]), 2: ("Ocean", [1, 4]),
                             3: ("Ocean", [1, 5]), 4: ("Avaria", [2, 5, 6]),
                             5: ("Ocean", [3, 4]), 6: ("Bruland", [4])})
        division = fixture_unit()
        convoy = self.convoy()
        screen.place(1, division, convoy, fixture_unit())
        screen.place(2, self.ship(), self.ship("Bruland"))
        screen.place(4, fixture_unit(), fixture_unit("Bruland", attack=1))

        self.plan(screen)

        self.assertEqual(convoy["order"]["path"], [3, 5, 4], "the order holds the whole route, as a player's does")
        self.assertEqual(division["order"]["type"], "CONVERT")
        self.assertEqual(division["order"]["to"], "Convoy")

    # Empty enemy coasts 5 and 6: 5 is next to the port's sea, 6 is one sea tile further on, by 3 or by 4.
    COASTS = {1: ("Avaria", [2]), 2: ("Ocean", [1, 3, 4, 5]), 3: ("Ocean", [2, 6]), 4: ("Ocean", [2, 6]),
              5: ("Bruland", [2, 7]), 6: ("Bruland", [3, 4]), 7: ("Bruland", [5])}

    def test_a_convoy_keeps_the_goal_it_is_sailing_to(self):
        screen = self.board(self.COASTS)
        convoy = self.convoy()
        convoy["order"]["path"] = [3, 6]
        screen.place(2, convoy)

        self.plan(screen)

        self.assertEqual(convoy["order"]["path"][-1], 6, "a nearer coast is no reason to turn")

    def test_a_convoy_changes_course_around_an_enemy_fleet(self):
        for blocked, clear in ((3, 4), (4, 3)):
            with self.subTest(blocked=blocked):
                screen = self.board({**self.COASTS, 3: ("Ocean", [2, 6, 8]), 4: ("Ocean", [2, 6, 9]), 8: ("Ocean", [3]), 9: ("Ocean", [4])})
                convoy = self.convoy()
                convoy["order"]["path"] = [blocked, 6]
                screen.place(2, convoy)
                screen.place(blocked, self.ship("Bruland"))
                with patch.object(ai_movement_paths, "compute_unsafe_waters", return_value={blocked}):
                    self.plan(screen)
                self.assertEqual(convoy["order"]["path"], [clear, 6])

    def test_convoys_spread_over_undefended_coasts(self):
        screen = self.board(self.COASTS)
        convoys = [self.convoy(), self.convoy()]
        screen.place(2, *convoys)

        self.plan(screen)

        self.assertEqual({convoy["order"]["path"][-1] for convoy in convoys}, {5, 6})

    def test_a_landing_that_would_be_lost_is_refused(self):
        for enemy, goal in ((None, 5), (10 ** 6, 1)):
            with self.subTest(enemy=enemy):
                screen = self.board({tile: self.COASTS[tile] for tile in (1, 2, 5, 7)} | {2: ("Ocean", [1, 5])})
                convoy = self.convoy()
                screen.place(2, convoy)
                if enemy:
                    screen.place(7, fixture_unit("Bruland", attack=enemy, health=enemy))
                self.plan(screen)
                self.assertEqual(convoy["order"]["path"], [goal])

    # Bruland's 9 threatens home tile 8. The sea by 1 leads to both 8 and the empty enemy coast 6.
    HOME = {1: ("Avaria", [2]), 2: ("Ocean", [1, 3, 4]), 3: ("Ocean", [2, 6]), 6: ("Bruland", [3]),
            4: ("Ocean", [2, 8]), 8: ("Avaria", [4, 9]), 9: ("Bruland", [8])}

    def sail_past_home(self, enemy_attack, layout=None):
        screen = self.board(layout or self.HOME)
        convoys = [fixture_unit(attack=1000, health=10000) for _ in range(2)]
        for convoy in convoys:
            queries.load_transport(convoy, "Convoy", context=screen)
            convoy["order"]["path"] = [3, 6]
        screen.place(2, *convoys)
        if enemy_attack:
            screen.place(9, fixture_unit("Bruland", attack=enemy_attack, health=1000))
        self.plan(screen)
        return sorted(convoy["order"]["path"][-1] for convoy in convoys)

    def test_a_convoy_turns_around_only_to_save_home_land(self):
        self.assertEqual(self.sail_past_home(None), [6, 6], "quiet home land is no reason to turn")
        self.assertEqual(self.sail_past_home(100), [6, 8], "one enemy needs one unit, and the other sails on")

    def test_a_convoy_on_its_way_home_is_not_replaced_by_a_closer_one(self):
        screen = self.board({**self.HOME, 3: ("Ocean", [2, 5, 6]), 5: ("Ocean", [3, 8]), 8: ("Avaria", [4, 5, 9])})
        coming, closer = (fixture_unit(attack=1000, health=10000) for _ in range(2))
        for convoy, start, path in ((coming, 2, [4, 8]), (closer, 5, [3, 6])):
            queries.load_transport(convoy, "Convoy", context=screen)
            convoy["order"]["path"] = path
            screen.place(start, convoy)
        screen.place(9, fixture_unit("Bruland", attack=100, health=1000))
        self.plan(screen)
        self.assertEqual([convoy["order"]["path"][-1] for convoy in (coming, closer)], [8, 6])

    def test_a_convoy_too_far_from_home_keeps_its_goal(self):
        with patch.object(ai_tuning, "AI_RETREAT_NEARBY_TURNS", 1):
            self.assertEqual(self.sail_past_home(100), [6, 6])

    def test_a_convoy_lands_next_to_home_land_it_cannot_reach_by_sea(self):
        inland = {**self.HOME, 2: ("Ocean", [1, 3, 4, 7]), 4: ("Ocean", [2]), 7: ("Avaria", [2, 8]), 8: ("Avaria", [7, 9])}
        self.assertEqual(self.sail_past_home(100, inland), [6, 7])

    def test_a_landing_is_judged_by_the_units_the_convoys_carry(self):
        # The enemy beats any convoy at sea strength, and only the weaker of the two units once they are ashore.
        for strength, goal in ((10 ** 9, 5), (1, 1)):
            with self.subTest(strength=strength):
                screen = self.board({tile: self.COASTS[tile] for tile in (1, 2, 5, 7)} | {2: ("Ocean", [1, 5])})
                convoy = fixture_unit(attack=strength, health=strength)
                queries.load_transport(convoy, "Convoy", context=screen)
                screen.place(2, convoy)
                screen.place(7, fixture_unit("Bruland", attack=10 ** 6, health=10 ** 6))
                carried = convoy.copy()
                self.plan(screen)
                self.assertEqual(convoy["order"]["path"], [goal])
                self.assertEqual({**convoy, "order": None}, {**carried, "order": None}, "the check leaves the convoy as it is")

    # A coast (5) with a road inland: 7, 8, 9 are one, two and three tiles from it. 1 is the home port.
    INLAND = {1: ("Avaria", [2]), 2: ("Ocean", [1, 5]), 5: ("Bruland", [2, 7]), 7: ("Bruland", [5, 8]), 8: ("Bruland", [7, 9]),
              9: ("Bruland", [8, 10]), 10: ("Avaria", [9])}

    def giant(self):
        return dict(fixture_unit("Bruland", attack=10 ** 6, health=10 ** 6), speed=1)

    def test_a_landing_counts_the_enemies_that_can_march_to_it(self):
        for turns, goal in ((1, 5), (2, 1)):
            with self.subTest(turns=turns), patch.object(ai_tuning, "AI_LANDING_THREAT_TURNS", turns):
                screen = self.board(self.INLAND)
                convoy = self.convoy()
                screen.place(2, convoy)
                screen.place(8, self.giant())
                self.plan(screen)
                self.assertEqual(convoy["order"]["path"], [goal])

    def test_distant_enemies_that_face_a_friend_do_not_stop_a_landing(self):
        for friend_in_front, goal in ((False, 1), (True, 5)):
            with self.subTest(friend_in_front=friend_in_front), patch.object(ai_tuning, "AI_LANDING_THREAT_TURNS", 3):
                screen = self.board(self.INLAND)
                convoy = self.convoy()
                screen.place(2, convoy)
                screen.place(9, self.giant())
                if friend_in_front:
                    screen.place(10, fixture_unit())
                self.plan(screen)
                self.assertEqual(convoy["order"]["path"], [goal])

    def test_convoys_follow_the_first_ones_to_a_threatened_beachhead(self):
        """The site stops being enemy land when it is captured, which used to turn the rest around."""
        for enemy, goal in ((True, 5), (False, 6)):
            with self.subTest(enemy=enemy):
                screen = self.board({1: ("Avaria", [2]), 2: ("Ocean", [1, 3, 6]), 3: ("Ocean", [2, 4]), 4: ("Ocean", [3, 5]),
                                     5: ("Avaria", [4, 7]), 6: ("Bruland", [2]), 7: ("Bruland", [5])})
                convoy = self.convoy()
                convoy["order"]["path"] = [3, 4, 5]
                screen.place(2, convoy)
                screen.place(5, fixture_unit())
                if enemy:
                    screen.place(7, fixture_unit("Bruland", attack=1))
                self.plan(screen)
                self.assertEqual(convoy["order"]["path"][-1], goal)

    def test_of_two_equal_coasts_the_one_next_to_friendly_land_comes_first(self):
        for supported in (5, 6):
            with self.subTest(supported=supported):
                other = 11 - supported
                screen = self.board({1: ("Avaria", [2]), 2: ("Ocean", [1, 5, 6]), 5: ("Bruland", [2, 7]), 6: ("Bruland", [2, 8]),
                                     7: ("Bruland", [5]), 8: ("Bruland", [6]), supported + 2: ("Avaria", [supported]),
                                     other + 2: ("Bruland", [other])})
                convoy = self.convoy()
                screen.place(2, convoy)
                self.plan(screen)
                self.assertEqual(convoy["order"]["path"], [supported])

    def test_units_board_only_for_a_coast_they_would_hold(self):
        for enemy in (None, 10 ** 6):
            with self.subTest(enemy=enemy):
                screen = self.board({tile: self.COASTS[tile] for tile in (1, 2, 5, 7)} | {2: ("Ocean", [1, 5])})
                divisions, convoy = [fixture_unit(), fixture_unit()], self.convoy()
                screen.place(1, *divisions)
                if enemy:
                    screen.place(1, convoy)
                    screen.place(7, fixture_unit("Bruland", attack=enemy, health=enemy))
                self.plan(screen)
                self.assertEqual("Convoy" in [division["order"].get("to") for division in divisions], enemy is None)
                if enemy:
                    self.assertEqual(convoy["order"].get("to"), "Land Unit", "a convoy in port with no goal unloads")


class WoundedUnitsDoNotChargeTests(unittest.TestCase):
    """A routed stack used to walk straight back into the tile it fled."""

    context = ImmediateLossAttackTests.context
    screen = ImmediateLossAttackTests.screen
    attacker = ImmediateLossAttackTests.attacker
    defender = ImmediateLossAttackTests.defender

    def test_a_wounded_unit_does_not_charge_a_target_it_would_survive(self):
        screen = self.screen(self.defender(attack=1, health=1000))
        hurt = self.attacker(attack=100, health=100)
        hurt["health"] = int(hurt["max_health"] * ai_tuning.AI_REPAIR_HEALTH_FRACTION) - 1
        screen.world.map_data["home"]["units"] = [hurt]

        plan_and_assign(screen, [(hurt, screen.world.map_data["home"])], self.context(), {1: [2], 2: [1]})

        self.assertEqual(hurt["order"], {"type": "MOVE", "path": []})


class LoneGuardTests(unittest.TestCase):
    """One guard stays on each quiet border, war or no war, unless unclaimed land is next to it."""

    def test_a_lone_guard_leaves_a_rot_border_for_a_living_neighbor(self):
        screen = GridScreen({1: ("Avaria", [2, 3]), 2: ("The Rot", [1, 3]),
                             3: ("Avaria", [1, 2, 4]), 4: ("Cirenia", [3])})
        guard = fixture_unit()
        screen.place(1, guard)

        self.assertEqual(ai_world.build(screen).land_border_tiles["Avaria"], {3})
        ai_movement.process_ai_unit_orders(screen, countries=["Avaria"])
        self.assertEqual(guard["order"]["path"], [3])

    def test_a_lone_guard_leaves_a_quiet_border_for_unclaimed_land(self):
        for owner, path in (("Unclaimed", [3]), ("Avaria", [])):
            with self.subTest(owner=owner):
                screen = GridScreen({1: ("Avaria", [2, 3]), 2: ("Cirenia", [1]), 3: (owner, [1])})
                guard = fixture_unit()
                screen.place(1, guard)

                ai_movement.process_ai_unit_orders(screen, countries=["Avaria"])
                self.assertEqual((guard.get("order") or {}).get("path", []), path)

    def test_a_lone_guard_holds_its_peace_border_in_wartime(self):
        # 1 and 3 border neutral Cirenia; 4 joins them. A guard stands on 1.
        screen = GridScreen({1: ("Avaria", [2, 4]), 2: ("Cirenia", [1]),
                             3: ("Avaria", [4, 5]), 4: ("Avaria", [1, 3]),
                             5: ("Cirenia", [3])})
        units_info = screen.place(1, fixture_unit())
        borders = {"peace_borders": {1, 3}, "coastal_borders": set(), "war_borders": set(),
                   "unclaimed_targets": set(), "all_unclaimed_coasts": set(),
                   "enemy_targets": set(), "all_enemy_coasts": set(),
                   "enemy_coastal_waters": set(), "expedition_targets": set()}
        battles = {"active_battles": set(), "lost_battles": set(), "friendly_convoys": set(),
                   "convoy_in_combat": set(), "convoy_near_ship": set(),
                   "convoy_near_coast": set()}
        built = ai_movement._build_target_assignments(units_info, borders, battles, at_war=True, water_ids=set(), context=screen)
        # The weighted count carries the rear-guard penalty; the unit count does not.
        self.assertGreater(built["target_assignments"][1], 1)
        ctx = empty_ctx(**borders, **battles, **built)
        neighbors = {pid: list(p["neighbors"]) for pid, p in screen.world.id_to_province.items()}

        ai_movement._assign_unit_orders(screen, "Avaria", units_info, ctx,
                                        set(screen.world.id_to_province), set(), neighbors)

        self.assertEqual(units_info[0][0]["order"]["path"], [])


class SurpriseAttackSettingTests(unittest.TestCase):
    """The flag is read from this game's settings, not the global settings file."""

    def enemies(self, world_flag, global_flag):
        from unittest.mock import patch
        from data import queries
        screen = GridScreen({1: ("Avaria", [])}, {"surprise_attack": world_flag})
        screen.world.nation_data["Avaria"]["queued_ai_actions"] = [
            {"action": "WAR_DECLARATION", "target": "Cirenia"}]
        with patch.object(queries, "get_scenario_settings",
                          return_value={"surprise_attack": global_flag}):
            return ai_movement._gather_enemies(screen, "Avaria")

    def test_the_games_own_setting_wins(self):
        self.assertIn("Cirenia", self.enemies(True, False))
        self.assertNotIn("Cirenia", self.enemies(False, True))


class ForecastRetreatTests(unittest.TestCase):
    """A battle is lost when the shared forecast says so within a few exchanges."""

    def tile(self, ours, theirs, reinforcements=()):
        screen = GridScreen({1: ("Avaria", [2]), 2: ("Avaria", [1])})
        screen.place(1, *ours, *theirs)
        screen.place(2, *reinforcements)
        return screen, screen.world.id_to_province[1]

    def test_a_hopeless_fight_is_lost(self):
        screen, prov = self.tile([fixture_unit(attack=1)],
                                 [fixture_unit("Bruland", attack=1000, health=1000)])
        self.assertTrue(ai_retreat.tile_is_lost(screen, "Avaria", prov, {"Avaria"}))

    def test_a_slow_defeat_counts_before_the_last_turn(self):
        """The old check read one exchange: a stack that would die over a few
        turns was never 'lost', so it bled out a unit at a time."""
        enemy_attack = 100
        health = enemy_attack * (ai_tuning.AI_RETREAT_FORECAST_TURNS - 0.5)
        screen, prov = self.tile([fixture_unit(attack=1, health=health)],
                                 [fixture_unit("Bruland", attack=enemy_attack, health=100000)])
        self.assertTrue(ai_retreat.tile_is_lost(screen, "Avaria", prov, {"Avaria"}))

    def test_a_winning_fight_is_not(self):
        screen, prov = self.tile([fixture_unit(attack=1000, health=1000)],
                                 [fixture_unit("Bruland", attack=1)])
        self.assertFalse(ai_retreat.tile_is_lost(screen, "Avaria", prov, {"Avaria"}))

    def test_reinforcements_that_turn_it_keep_the_tile(self):
        help_ = [fixture_unit(attack=5000, health=5000)]
        screen, prov = self.tile([fixture_unit(attack=1)],
                                 [fixture_unit("Bruland", attack=1000, health=1000)], help_)
        self.assertFalse(ai_retreat.tile_is_lost(screen, "Avaria", prov, {"Avaria"}, help_))


class StrikePlannerTests(unittest.TestCase):
    """New fights are started by groups the retreat check would keep there.

    The per-unit pass sent each unit alone at whichever adjacent enemy tile had
    the fewest attackers, whenever that unit alone survived the first exchange.
    So an army spread along the front, and a unit could charge a tile the
    retreat forecast then had it abandon the next turn.
    """

    # Each of these loses to DEFENDER alone, over more than one exchange; two
    # together hold. The first two tests check that premise on the forecast.
    ATTACKER = {"attack": 100, "health": 200}
    DEFENDER = {"attack": 150, "health": 300}

    def ctx(self, *enemy_tiles):
        return empty_ctx(enemy_targets=set(enemy_tiles), target_destinations=list(enemy_tiles),
                         target_assignments={t: 0 for t in enemy_tiles},
                         target_stacks={t: 0 for t in enemy_tiles}, expedition_targets=set())

    def run_turn(self, layout, ours, theirs):
        """`ours` and `theirs` map a tile to the units standing on it."""
        screen = GridScreen(layout)
        units_info = []
        for tile, units in ours.items():
            units_info += screen.place(tile, *units)
        for tile, units in theirs.items():
            screen.place(tile, *units)
        enemy_tiles = sorted(theirs)
        plan_and_assign(screen, units_info, self.ctx(*enemy_tiles),
                        {pid: list(neighbors) for pid, (_owner, neighbors) in layout.items()})
        return [unit["order"]["path"] for unit, _ in units_info]

    def outcome(self, attackers):
        screen = GridScreen({1: ("Avaria", [2]), 2: ("Bruland", [1])})
        return combat_forecast.estimated_combat_outcome(
            [[fixture_unit(**self.ATTACKER) for _ in range(attackers)],
             [fixture_unit("Bruland", **self.DEFENDER)]],
            screen.world.nation_data, province=screen.world.id_to_province[2],
            max_turns=ai_movement_paths.strike_forecast_turns())

    def test_premise_one_attacker_loses_but_survives_the_first_exchange(self):
        self.assertEqual(self.outcome(1)["winner_side"], 1)
        self.assertGreater(self.outcome(1)["turns"], 1)

    def test_premise_two_attackers_hold(self):
        self.assertNotEqual(self.outcome(2)["winner_side"], 1)

    def test_a_lone_unit_does_not_start_a_fight_it_would_lose(self):
        paths = self.run_turn({1: ("Avaria", [2]), 2: ("Bruland", [1])},
                              {1: [fixture_unit(**self.ATTACKER)]},
                              {2: [fixture_unit("Bruland", **self.DEFENDER)]})
        self.assertEqual(paths, [[]])

    def test_a_fight_lost_just_past_the_retreat_horizon_is_not_started(self):
        """The attack's first exchange happens this turn, so next turn's retreat
        check sees one exchange further than a plan that stopped at its horizon."""
        defender = fixture_unit("Bruland", attack=100, health=100000)
        screen = GridScreen({1: ("Avaria", [2]), 2: ("Bruland", [1])})

        def lost_within(health, turns):
            outcome = combat_forecast.estimated_combat_outcome(
                [[fixture_unit(attack=1, health=health)], [dict(defender)]], screen.world.nation_data,
                province=screen.world.id_to_province[2], max_turns=turns)
            return outcome["winner_side"] == 1

        # The least health that outlasts the retreat horizon, found by asking
        # the forecast rather than assuming how much damage an exchange does.
        # More health never loses sooner, so a bisection finds it.
        low, high = 1, 100000
        while low < high:
            middle = (low + high) // 2
            if lost_within(middle, ai_tuning.AI_RETREAT_FORECAST_TURNS):
                low = middle + 1
            else:
                high = middle
        health = low
        self.assertTrue(lost_within(health, ai_movement_paths.strike_forecast_turns()),
                        "premise: it falls on the exchange after the horizon")
        attacker = fixture_unit(attack=1, health=health)
        paths = self.run_turn({1: ("Avaria", [2]), 2: ("Bruland", [1])}, {1: [attacker]}, {2: [defender]})
        self.assertEqual(paths, [[]])

    def test_two_units_that_lose_alone_attack_together(self):
        layout = {1: ("Avaria", [2]), 3: ("Avaria", [2]), 2: ("Bruland", [1, 3])}
        paths = self.run_turn(layout, {1: [fixture_unit(**self.ATTACKER)], 3: [fixture_unit(**self.ATTACKER)]},
                              {2: [fixture_unit("Bruland", **self.DEFENDER)]})
        self.assertEqual(paths, [[2], [2]])

    def test_they_mass_on_one_fight_instead_of_splitting_over_two(self):
        layout = {1: ("Avaria", [2, 4]), 3: ("Avaria", [2, 4]),
                  2: ("Bruland", [1, 3]), 4: ("Bruland", [1, 3])}
        paths = self.run_turn(layout, {1: [fixture_unit(**self.ATTACKER)], 3: [fixture_unit(**self.ATTACKER)]},
                              {2: [fixture_unit("Bruland", **self.DEFENDER)],
                               4: [fixture_unit("Bruland", **self.DEFENDER)]})
        self.assertEqual(len({tuple(path) for path in paths}), 1, paths)
        self.assertTrue(all(path for path in paths), paths)

    def test_routing_stops_short_of_a_fight_nobody_started(self):
        # Two tiles away: the route toward the enemy ends beside it, not in it.
        layout = {1: ("Avaria", [3]), 3: ("Avaria", [1, 2]), 2: ("Bruland", [3])}
        fast = dict(fixture_unit(**self.ATTACKER), speed=2)
        paths = self.run_turn(layout, {1: [fast]}, {2: [fixture_unit("Bruland", **self.DEFENDER)]})
        self.assertEqual(paths, [[3]])


class FrontGuardTests(unittest.TestCase):
    """Front tiles keep the units they need, and only the others attack.

    Avaria holds 1 and 3, with 4 behind them. Bruland holds 2, next to 1 and 3,
    and 5, next to 1.
    """

    LAYOUT = {1: ("Avaria", [2, 3, 4, 5]), 3: ("Avaria", [1, 2, 4]), 4: ("Avaria", [1, 3]),
              2: ("Bruland", [1, 3]), 5: ("Bruland", [1])}

    def setUp(self):
        self.use(self.LAYOUT)

    def use(self, layout):
        self.layout = layout
        self.screen = GridScreen(layout)
        self.units_info = []

    def ours(self, tile, **stats):
        unit = fixture_unit(**stats)
        self.units_info += self.screen.place(tile, unit)
        return unit

    def theirs(self, tile, **stats):
        unit = fixture_unit("Bruland", **stats)
        self.screen.place(tile, unit)
        return unit

    def plan(self):
        """The strike planner, the withdrawals, the requests for guards, then the per-unit pass."""
        targets = {tile for tile, (owner, _) in self.layout.items() if owner == "Bruland"}
        borders = {tile for tile, (owner, near) in self.layout.items() if owner == "Avaria" and targets.intersection(near)}
        ctx = empty_ctx(enemy_targets=targets, target_destinations=sorted(targets), target_assignments=dict.fromkeys(targets, 0),
                        target_stacks=dict.fromkeys(targets, 0), expedition_targets=set(), war_borders=borders, reserved_units=set(),
                        hostile_positions=ai_movement_paths.hostile_positions(self.screen, "Avaria", ()))
        ctx["front"] = ai_front_guard.FrontGuard(self.screen, "Avaria", self.units_info, ctx, set(self.layout))
        neighbors = {tile: list(near) for tile, (_, near) in self.layout.items()}
        ai_strike_orders.reserve_strike_orders(self.screen, "Avaria", self.units_info, ctx, ctx["reserved_units"], set(self.layout))
        ai_front_guard.fall_back(self.screen, "Avaria", self.units_info, ctx, ctx["reserved_units"])
        ai_front_guard.request_front_guards(self.screen, ctx)
        ai_movement._assign_unit_orders(self.screen, "Avaria", self.units_info, ctx, set(self.layout), set(), neighbors)
        return ctx["front"]

    def test_only_enemies_outside_the_fog_have_a_known_position(self):
        seen, hidden = self.theirs(2), self.theirs(5)
        self.ours(3)
        for fog, expected in ((False, [(seen, 2), (hidden, 5)]), (True, [(seen, 2)])):
            with self.subTest(fog=fog):
                self.screen.world.scenario_settings["fog_of_war"] = fog
                self.assertEqual(ai_movement_paths.hostile_positions(self.screen, "Avaria", ()), expected)

    def test_a_lone_guard_does_not_walk_off_a_threatened_tile(self):
        guard = self.ours(1, attack=100, health=1000)
        self.theirs(2, attack=100, health=1000)
        with patch.object(ai_strike_orders, "_strike_group", return_value=None):
            self.plan()
        self.assertEqual(guard["order"]["path"], [], "empty enemy land next door is no reason to leave")

    def test_it_takes_empty_land_when_nothing_threatens_its_tile(self):
        unit = self.ours(1, attack=100, health=1000)
        self.plan()
        self.assertIn(unit["order"]["path"], ([2], [5]))

    def test_the_weakest_unit_that_holds_stays_and_the_rest_advance(self):
        # The enemy hits hard enough to need a guard and is too tough to attack.
        weak = self.ours(1, attack=1, health=10 ** 6)
        strong = self.ours(1, attack=2, health=10 ** 6)
        self.theirs(2, attack=1, health=10 ** 9)
        with patch.object(ai_strike_orders, "_strike_group", return_value=None):
            front = self.plan()
        self.assertEqual(front.guards(1), {id(weak)})
        self.assertEqual((weak["order"]["path"], strong["order"]["path"]), ([], [5]))

    def test_an_attack_on_the_threat_frees_the_guard(self):
        guard = self.ours(1, attack=1000, health=10000)
        self.theirs(2, attack=1, health=10)
        front = self.plan()
        self.assertEqual(guard["order"]["path"], [2])
        self.assertEqual(front.threats_to(1), [])

    def test_a_unit_in_the_rear_fills_an_empty_threatened_tile(self):
        reserve = self.ours(4, attack=100, health=1000)
        self.ours(1, attack=100, health=1000)
        for _ in range(2):
            self.theirs(2, attack=100, health=1000)
        with patch.object(ai_strike_orders, "_strike_group", return_value=None):
            front = self.plan()
        self.assertEqual({tile: len(units) for tile, units in front.threats.items()}, {1: 1, 3: 1}, "each enemy counts once")
        self.assertEqual(reserve["order"]["path"], [3])

    def test_a_tile_no_force_can_hold_draws_and_keeps_nobody(self):
        self.ours(1, attack=1, health=1)
        self.theirs(2, attack=10 ** 6, health=10 ** 6)
        front = self.plan()
        self.assertEqual(front.guards(1), frozenset())
        self.assertIsNone(front.shortfall(1))

    def test_the_more_valuable_of_two_empty_tiles_is_filled_first(self):
        with patch.object(ai_front_guard.deal_mod, "tile_value", side_effect=lambda prov: 5 if prov["id"] == 3 else 1):
            reserve = self.ours(4, attack=100, health=1000)
            for _ in range(2):
                self.theirs(2, attack=100, health=1000)
            with patch.object(ai_strike_orders, "_strike_group", return_value=None):
                self.plan()
        self.assertEqual(reserve["order"]["path"], [3])

    def test_hidden_enemies_do_not_count(self):
        self.ours(1, attack=100, health=1000)
        self.theirs(2, attack=100, health=1000)
        with patch.object(queries, "is_unit_visible_to", return_value=False):
            self.assertFalse(self.plan().threats)

    # Enough of these beat any unit the tests below give Avaria, by any bar on the odds.
    OVERWHELMING = {"attack": 10 ** 6, "health": 10 ** 8}

    def test_tiles_that_must_fall_are_left_together_for_the_shorter_line_behind(self):
        first, second, reserve = (self.ours(tile, attack=100, health=1000) for tile in (1, 3, 4))
        for _ in range(2):
            self.theirs(2, **self.OVERWHELMING)
        front = self.plan()
        self.assertEqual(front.given_up, {1, 3})
        self.assertEqual([unit["order"]["path"] for unit in (first, second, reserve)], [[4], [4], []])
        self.assertEqual(set(front.threats), {4}, "the enemies now count against the land behind")

    def test_nobody_walks_back_onto_the_land_they_left(self):
        unit = self.ours(4, attack=100, health=1000)
        for _ in range(2):
            self.theirs(2, **self.OVERWHELMING)
        self.plan()
        self.assertEqual(unit["order"]["path"], [])

    def test_an_even_fight_is_not_left(self):
        unit = self.ours(1, attack=100, health=1000)
        self.theirs(5, attack=100, health=1000)
        with patch.object(ai_strike_orders, "_strike_group", return_value=None):
            front = self.plan()
        self.assertEqual((front.given_up, unit["order"]["path"]), (set(), []))

    def test_losing_the_forecast_is_not_enough_while_the_odds_are_below_the_bar(self):
        for bar, expected in ((10 ** 12, set()), (1, {1, 3})):
            with self.subTest(bar=bar), patch.object(ai_tuning, "AI_RETREAT_ODDS", bar), patch.object(ai_tuning, "AI_FACTORY_RETREAT_ODDS", bar):
                self.use(self.LAYOUT)
                for tile in (1, 3):
                    self.ours(tile, attack=100, health=1000)
                for _ in range(2):
                    self.theirs(2, **self.OVERWHELMING)
                self.assertEqual(self.plan().given_up, expected)

    def test_a_tile_that_units_nearby_could_hold_is_not_left(self):
        weak = self.ours(1, attack=1, health=1)
        self.theirs(5, attack=100, health=1000)
        self.ours(4, attack=1000, health=10 ** 6)
        with patch.object(ai_strike_orders, "_strike_group", return_value=None):
            front = self.plan()
        self.assertEqual((front.given_up, weak["order"]["path"]), (set(), []))

    def test_a_factory_is_held_against_worse_odds_than_other_land(self):
        for factory, expected in ((True, set()), (False, {1, 3})):
            with self.subTest(factory=factory), patch.object(ai_tuning, "AI_RETREAT_ODDS", 1), \
                    patch.object(ai_tuning, "AI_FACTORY_RETREAT_ODDS", 10 ** 12), patch.object(queries, "has_basic_factory", return_value=factory):
                self.use(self.LAYOUT)
                for tile in (1, 3):
                    self.ours(tile, attack=100, health=1000)
                for _ in range(2):
                    self.theirs(2, **self.OVERWHELMING)
                self.assertEqual(self.plan().given_up, expected)

    def test_a_tile_is_left_only_for_better_odds_when_the_line_is_no_shorter(self):
        # Bruland on 9 and Avaria in a chain behind 1. Units on 7 are near 4 but not near 1.
        turns = ai_tuning.AI_RETREAT_NEARBY_TURNS
        chain = [9, 1, *range(20, 20 + turns)]
        layout = {tile: ("Bruland" if tile == 9 else "Avaria", [near for near in (chain[at - 1] if at else None, chain[at + 1] if at + 1 < len(chain) else None) if near])
                  for at, tile in enumerate(chain)}
        last = chain[-1]
        layout[last][1].append(99)
        layout[99] = ("Avaria", [last])
        for friends_behind, expected in ((0, []), (3, [20])):
            with self.subTest(friends_behind=friends_behind):
                self.use(layout)
                unit = self.ours(1, attack=100, health=1000)
                self.theirs(9, **self.OVERWHELMING)
                for _ in range(friends_behind):
                    self.ours(99, attack=100, health=1000)
                self.plan()
                self.assertEqual(unit["order"]["path"], expected)

    def use_with_ally(self, layout):
        """Cirenia lets Avaria in, so its land is a legal way out."""
        self.use(layout)
        self.screen.world.nation_data["Cirenia"]["military_access"] = ["Avaria"]

    def test_the_last_land_is_defended_instead_of_left_for_an_ally(self):
        # Bruland's empty land is next to 1, or only reached through Cirenia.
        for near, expected in ((1, [5]), (6, [])):
            with self.subTest(empty_enemy_land_next_to=near):
                self.use_with_ally({1: ("Avaria", [2, 6]), 2: ("Bruland", [1]), 5: ("Bruland", [near]), 6: ("Cirenia", [1])})
                self.layout[near][1].append(5)
                self.screen.world.id_to_province[near]["neighbors"].append(5)
                unit = self.ours(1, attack=100, health=1000)
                self.theirs(2, **self.OVERWHELMING)
                front = self.plan()
                self.assertEqual((front.given_up, unit["order"]["path"]), (set(), expected))

    def test_the_last_land_is_defended_through_a_battle_that_is_being_lost(self):
        for more_land in (False, True):
            with self.subTest(more_land=more_land):
                self.use_with_ally({1: ("Avaria", [2, 6]), 2: ("Bruland", [1]), 6: ("Cirenia", [1]), **({7: ("Avaria", [])} if more_land else {})})
                unit = self.ours(1, attack=100, health=1000)
                self.theirs(1, **self.OVERWHELMING)
                tile = ai_retreat.retreat_tile(self.screen, "Avaria", unit, self.screen.world.id_to_province[1], {"Avaria", "Cirenia"}, set(), set())
                self.assertEqual(tile, 6 if more_land else None)

    def test_units_fall_back_to_their_own_land_before_an_ally_s(self):
        # 6 would win on its repair haven and its lower id.
        self.use_with_ally({1: ("Avaria", [2, 6, 7]), 2: ("Bruland", [1]), 6: ("Cirenia", [1]), 7: ("Avaria", [1]), 8: ("Avaria", [])})
        unit = self.ours(1, attack=100, health=1000)
        province = self.screen.world.id_to_province[1]
        for avoid, expected in ((set(), 7), ({7}, 6)):
            with self.subTest(avoid=avoid):
                self.assertEqual(ai_retreat.retreat_tile(self.screen, "Avaria", unit, province, {"Avaria", "Cirenia"}, set(), {6}, avoid=avoid), expected)

    def test_units_with_no_way_out_stand_and_keep_their_tile(self):
        self.use({1: ("Avaria", [2]), 2: ("Bruland", [1])})
        unit = self.ours(1, attack=100, health=1000)
        self.theirs(2, **self.OVERWHELMING)
        front = self.plan()
        self.assertEqual((front.given_up, unit["order"]["path"]), (set(), []))


class FactoryObjectiveTests(unittest.TestCase):
    def setUp(self):
        self.layout = {1: ("Avaria", [2, 3]), 2: ("Bruland", [1]), 3: ("Bruland", [1])}
        self.screen = GridScreen(self.layout)
        self.tiles = self.screen.world.id_to_province
        self.library = {
            "Basic Factory": {"group": "industry", "prod_materials": 20},
            "Factory Lvl 1": {"group": "industry", "prod_materials": 80},
        }
        self.enterContext(patch.object(queries, "get_building_library", return_value=self.library))

    def chosen_path(self, defended=False):
        unit = fixture_unit(attack=10, health=200)
        units = self.screen.place(1, unit)
        if defended:
            for tile in (2, 3):
                self.screen.place(tile, fixture_unit("Bruland", attack=0, health=100))
        factories = ai_air_orders.factory_objectives(self.screen, "Avaria", {2, 3}, {"Bruland": [self.tiles[2], self.tiles[3]]})
        best = max(value for value, _ in factories.values())
        ctx = empty_ctx(enemy_targets={2, 3}, target_destinations=[2, 3], target_assignments={2: 0, 3: 0},
                        target_stacks={2: 0, 3: 0}, expedition_targets=set(),
                        factory_bonuses={tile: value / best for tile, (value, _) in factories.items()})
        plan_and_assign(self.screen, units, ctx, {tile: neighbors for tile, (_, neighbors) in self.layout.items()})
        return unit["order"]["path"]

    def test_open_advance_prefers_factory(self):
        self.tiles[3]["buildings"] = ["Basic Factory"]
        self.assertEqual(self.chosen_path(), [3])

    def test_equally_viable_defended_targets_favor_higher_factory_output(self):
        self.tiles[2]["buildings"] = ["Basic Factory"]
        self.tiles[3]["buildings"] = ["Factory Lvl 1"]
        self.assertEqual(self.chosen_path(defended=True), [3])

    def test_unsafe_factory_loses_to_open_ground(self):
        self.tiles[3]["buildings"] = ["Factory Lvl 1"]
        self.screen.place(3, fixture_unit("Bruland", attack=100000, health=100000))
        self.assertEqual(self.chosen_path(), [2])

    def test_hidden_and_unfinished_factories_are_excluded(self):
        self.tiles[2]["building_queue"] = [{"item_name": "Basic Factory"}]
        self.tiles[3]["buildings"] = ["Factory Lvl 1"]
        self.assertEqual(ai_air_orders.factory_objectives(self.screen, "Avaria", {2},
                         {"Bruland": [self.tiles[2], self.tiles[3]]}), {})


class RetreatTileTests(unittest.TestCase):
    """Each unit falls back to its own best tile."""

    def setUp(self):
        # 1 is the battle; 2 is plain, 3 has an enemy on it, 4 has a factory.
        self.screen = GridScreen({1: ("Avaria", [2, 3, 4]), 2: ("Avaria", [1]),
                                  3: ("Avaria", [1]), 4: ("Avaria", [1])})
        self.screen.place(3, fixture_unit("Bruland"))
        self.unit = fixture_unit()
        self.screen.place(1, self.unit)

    def pick(self, havens):
        return ai_retreat.retreat_tile(self.screen, "Avaria", self.unit,
                                       self.screen.world.id_to_province[1], {"Avaria"},
                                       set(), havens)

    def test_a_repair_haven_comes_first(self):
        self.assertEqual(self.pick({4}), 4)

    def test_a_tile_with_a_visible_enemy_is_never_chosen(self):
        self.assertEqual(self.pick(set()), 2)


class CoastThreatTests(unittest.TestCase):
    """A quiet coast is guarded only when something could land on it.

    Tile 1 is Avaria's coast. Water 10 and 11 lie off it; across them is the
    shore at 20. saves/runv3 had more than half of some armies guarding beaches
    no enemy could reach.
    """

    def setUp(self):
        from unittest.mock import patch
        from data import queries
        library = dict(queries.get_unit_library())
        library["Fixture Warship"] = {"naval_unit": True, "attack": 500, "defense": 100,
                                      "health": 2000, "speed": 2, "cost_materials": 10,
                                      "cost_manpower": 10, "cost_fuel": 0}
        self.enterContext(patch.object(queries, "get_unit_library", return_value=library))

    def screen(self, shore_owner="Bruland", fog=False, rot_border=False):
        layout = {1: ("Avaria", [10]), 10: ("Ocean", [1, 11]),
                  11: ("Ocean", [10, 20]), 20: (shore_owner, [11])}
        if rot_border:
            layout[1][1].append(2)
            layout[2] = ("The Rot", [1])
        screen = GridScreen(layout, {"fog_of_war": fog})
        for pid in (10, 11):
            screen.world.id_to_province[pid]["terrain"] = "ocean"
        for pid in (1, 20):
            screen.world.id_to_province[pid]["is_coastal"] = True
        return screen

    def threatened(self, screen, enemies=("Bruland",)):
        return set(ai_movement_paths.threatened_coasts(screen, "Avaria", {1}, list(enemies)))

    def ship(self, owner, kind="Fixture Warship"):
        return {"type": kind, "owner": owner, "attack": 500, "defense": 100,
                "health": 2000, "max_health": 2000}

    def test_a_fleet_under_fog_does_not_mark_its_waters_as_patrolled(self):
        for fog in (False, True):
            with self.subTest(fog=fog):
                screen = self.screen(fog=fog)
                screen.place(11, self.ship("Bruland"))
                self.assertEqual(set(ai_movement_paths.compute_unsafe_waters(screen, "Avaria")), set() if fog else {11})
                screen.place(10, self.ship("Avaria"))
                self.assertEqual(set(ai_movement_paths.compute_unsafe_waters(screen, "Avaria")), {11},
                                 "our ship next to it sees it")

    def test_an_enemy_shore_across_the_water_is_a_threat(self):
        self.assertEqual(self.threatened(self.screen()), {1})

    def test_a_sea_with_only_friendly_shores_is_not(self):
        self.assertEqual(self.threatened(self.screen(shore_owner="Avaria")), set())

    def test_at_peace_no_coast_is_guarded(self):
        self.assertEqual(self.threatened(self.screen(), enemies=()), set())

    def test_a_nearby_warship_does_not_remove_the_threat(self):
        screen = self.screen()
        screen.place(10, self.ship("Avaria"))
        self.assertEqual(self.threatened(screen), {1})

    def test_but_not_against_an_equal_enemy_fleet(self):
        screen = self.screen()
        screen.place(10, self.ship("Avaria"))
        screen.place(11, self.ship("Bruland"))
        self.assertEqual(self.threatened(screen), {1})

    def test_a_visible_enemy_convoy_is_a_threat_even_with_no_enemy_shore(self):
        screen = self.screen(shore_owner="Cirenia")
        screen.place(11, fixture_unit("Bruland") | {"type": "Convoy (Fixture Rifles)"})
        self.assertEqual(self.threatened(screen), {1})

    def test_a_hidden_submarine_is_not(self):
        screen = self.screen(shore_owner="Cirenia", fog=True)
        screen.place(11, self.ship("Bruland", kind="Submarine Fixture"))
        self.assertEqual(self.threatened(screen), set())

    def test_only_threatened_quiet_coasts_are_destinations(self):
        screen = self.screen(shore_owner="Cirenia")
        borders = ai_movement._discover_borders_and_targets(
            screen, "Avaria", [screen.world.id_to_province[1]], ["Bruland"], {"Avaria"})
        self.assertEqual(borders["coastal_approaches"], {})

    def test_rot_border_uses_the_existing_coastal_threat_rule(self):
        for shore_owner, expected in (("Bruland", {1}), ("Cirenia", set())):
            with self.subTest(shore_owner=shore_owner):
                screen = self.screen(shore_owner=shore_owner, rot_border=True)
                borders = ai_movement._discover_borders_and_targets(
                    screen, "Avaria", [screen.world.id_to_province[1]], ["Bruland", "The Rot"], {"Avaria"})
                self.assertEqual(borders["war_borders"], set())
                self.assertEqual(borders["peace_borders"], set())
                self.assertEqual(borders["unclaimed_targets"], set())
                self.assertEqual(set(borders["coastal_approaches"]), expected)


if __name__ == "__main__":
    unittest.main()
