"""Construction and unit orders planned in worker processes match the plans of one process.

Avaria and Cirenia are allies at war with Bruland. The isolated tests need no
processes: they plan each country in its own copy of the turn, which has only
the earlier results that the plan asks for.
"""

import copy
import pickle
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import data.constants as c
import mod_loader
from data import mod_changes, queries
from map_logic.ai import ai_construction, ai_movement, ai_order_workers, ai_retreat, ai_tuning, ai_world
from map_logic.system32 import combat_rules
from tests import app_harness
from tests.air_fixtures import TransportFixture
from tests.temp_mods import use_temp_mods
from tests.test_ai_orders import GridScreen, fixture_unit


class RecordedChannel:
    """Answers a plan's requests from the results of an earlier run, and keeps what the plan sends."""

    def __init__(self, results):
        self.results = results
        self.requests = []
        self.sent = {}

    def send(self, message):
        kind, country, value = message
        if kind in ("cargo", "reserves", "orders"):
            self.requests.append((kind, country, value))
        else:
            self.sent[kind] = value

    def recv(self):
        kind, _country, needed = self.requests[-1]
        return copy.deepcopy([(country, self.results[country][kind]) for country in needed])


class WorkerCountTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(ai_tuning, "AI_ORDER_WORKER_MIN_PROCESSORS", 4))
        self.enterContext(patch.object(ai_tuning, "AI_ORDER_WORKER_LIMIT", 6))
        self.enterContext(patch.object(ai_tuning, "AI_ORDER_WORKER_MEMORY", 100))
        self.enterContext(patch.object(ai_order_workers, "_workers", []))

    def count(self, processors, countries=20, memory=None):
        with patch.object(ai_order_workers.os, "cpu_count", return_value=processors), \
                patch.object(ai_order_workers, "available_memory", return_value=memory):
            return ai_order_workers._worker_count(countries)

    def test_small_pcs_use_two_workers_and_the_smallest_use_none(self):
        self.assertEqual([self.count(processors) for processors in (None, 2, 4, 6, 8, 12, 64)], [0, 0, 2, 2, 3, 5, 6])

    def test_countries_and_free_memory_limit_the_workers(self):
        self.assertEqual(self.count(12, countries=3), 3)
        self.assertEqual(self.count(4, countries=1), 1)
        self.assertEqual(self.count(4, memory=199), 1)
        self.assertEqual(self.count(12, memory=400), 4)


class IsolatedPlanTests(unittest.TestCase):
    COUNTRIES = ["Bruland", "Cirenia", "Avaria"]

    def setUp(self):
        library = {"Fixture Rifles": {"naval_unit": False}}
        self.enterContext(patch.object(queries, "get_unit_library", return_value=library))
        # One seat for each opponent, so each country has someone to rotate out.
        self.enterContext(patch.object(combat_rules, "lane_slots", side_effect=lambda lanes, width=None: int(lanes > 0)))
        # Every country stays and fights, whatever the balance is.
        self.enterContext(patch.object(ai_retreat, "tile_is_lost", return_value=False))
        self.addCleanup(setattr, combat_rules, "before_battle", None)
        self.screen = GridScreen({1: ("Bruland", [2, 4]), 2: ("Avaria", [1, 3, 4]), 3: ("Avaria", [2]), 4: ("Cirenia", [1, 2])},
                                 scenario_settings={"fog_of_war": False})
        countries = self.screen.world.nation_data
        countries["Bruland"]["at_war_with"] = ["Avaria", "Cirenia"]
        countries["Cirenia"]["at_war_with"] = ["Bruland"]
        self.place(2, "Bruland", 1000, 1000, 10, 10)
        self.place(2, "Avaria", 1000, 10, 1000)
        self.place(2, "Cirenia", 1000, 10)
        self.place(1, "Bruland", 1000)
        self.place(3, "Avaria", 1000, 1000)
        self.place(4, "Cirenia", 1000)

    def place(self, tile, owner, *healths):
        for health in healths:
            unit = fixture_unit(owner, health=health, max_health=1000)
            unit["unit_id"] = f"unit-{len(self.units())}"
            self.screen.place(tile, unit)

    def units(self):
        return [unit for province in self.screen.world.map_data.values() for unit in province["units"]]

    def plan_apart(self, results, country):
        channel = RecordedChannel(results)
        state = ai_order_workers._OrderState(channel, self.payload)
        plan, _released, contested = state.plan(country)
        combat_rules.before_battle = None
        return channel, plan, contested

    def test_a_country_planned_apart_gives_the_same_orders(self):
        with queries.diplomacy_snapshot():
            self.payload = ai_order_workers._pack_state(self.screen, self.COUNTRIES)
            index = ai_order_workers._UnitIndex(self.screen)
            order_pass = ai_movement.begin_order_pass(self.screen, self.COUNTRIES)
            expected, results, requests = {}, {}, []
            for country in self.COUNTRIES:
                tiles = ai_movement.plan_country_orders(self.screen, country, order_pass)
                expected[country] = index.plan(country, cargo_changed=False), tiles
                results[country] = {"orders": expected[country][0], "reserves": index.stances(country), "cargo": None}

        for country in self.COUNTRIES:
            with self.subTest(country=country):
                channel, plan, contested = self.plan_apart(results, country)
                self.assertEqual((plan, contested), expected[country])
                self.assertEqual(channel.sent["rotated"], index.stances(country))
                requests += channel.requests
        self.assertIn("RESERVE", index.stances("Bruland").values(), "the first country must rotate for this test to mean anything")
        self.assertIn(("reserves", "Cirenia", ["Bruland"]), requests)
        self.assertFalse([request for request in requests if request[1] == "Bruland"], "the first country waits for nobody")

    def test_changed_reserves_after_publishing_stop_the_plan(self):
        index = ai_order_workers._UnitIndex(self.screen)
        earlier = ai_order_workers._EarlierCountries(RecordedChannel({}), index, self.COUNTRIES)
        earlier.start("Bruland")
        earlier.publish_reserves(lambda: None)
        self.units()[0]["combat_stance"] = "RESERVE"
        with self.assertRaises(RuntimeError):
            earlier.finish()


class EconomyTransferTests(unittest.TestCase):
    def test_changed_stockpiles_queues_and_units_reach_the_game(self):
        screen = GridScreen({1: ("Avaria", [2]), 2: ("Avaria", [1]), 3: ("Bruland", [])})
        dismissed, repaired, kept = (fixture_unit() for _ in range(3))
        repaired["repair_trip"] = {"tile": 1}
        screen.place(1, kept, dismissed)
        screen.place(2, repaired)
        home, second, _foreign = screen.world.map_data.values()
        home["unit_queue"] = [{"unit_type": "Cancelled"}]
        avaria = screen.world.nation_data["Avaria"]
        avaria.update(materials=100, research={"fixture": 1})
        before = copy.deepcopy((screen.world.map_data, screen.world.nation_data))

        def plan(context, country, economy_pass):
            first, other = economy_pass.provinces[country]
            first["unit_queue"].clear()
            first["building_queue"] = [{"item_name": "Fixture Works"}]
            first["units"][1]["order"] = {"type": "DISBAND"}
            other["units"][0]["order"] = {"type": "REPAIR"}
            del other["units"][0]["repair_trip"]
            context.world.nation_data[country].update(materials=40, conscription_slider=0.5)

        economy_pass = SimpleNamespace(provinces={"Avaria": [home, second]})
        with patch.object(ai_construction, "plan_country_economy", side_effect=plan):
            state = ai_order_workers._EconomyState(None, ai_order_workers._pack_state(screen, economy_pass))
            plans = pickle.loads(pickle.dumps({"Avaria": state.plan("Avaria")}))
        self.assertEqual((screen.world.map_data, screen.world.nation_data), before, "planning must not change the game")

        ai_order_workers.apply_economies(screen, plans)
        self.assertEqual((home["unit_queue"], home["building_queue"]), ([], [{"item_name": "Fixture Works"}]))
        self.assertEqual((dismissed["order"], repaired["order"]), ({"type": "DISBAND"}, {"type": "REPAIR"}))
        self.assertNotIn("repair_trip", repaired)
        self.assertEqual(kept, before[0]["1"]["units"][0])
        self.assertEqual(avaria, {**before[1]["Avaria"], "materials": 40, "conscription_slider": 0.5})
        self.assertEqual(screen.world.map_data["3"], before[0]["3"])

    def test_a_copy_of_the_game_decides_the_same_construction(self):
        app_harness.boot()
        import main
        game = main.Map(load_path=app_harness.SCENARIO_PATH, is_scenario=True)
        game.session.player_country = "Spectator"
        game.ai_world = ai_world.build(game)
        economy_pass = ai_construction.EconomyPass(game, queries.get_active_ai_countries(game), prioritize_naval_repairs=True)
        payload = ai_order_workers._pack_state(game, economy_pass)
        state = ai_order_workers._EconomyState(None, payload)
        applied, _ = ai_order_workers._unpack_state(payload)
        # The other way around, because a worker does not know what earlier countries decided.
        ai_order_workers.apply_economies(applied, {country: state.plan(country) for country in reversed(economy_pass.provinces)})
        for country in economy_pass.provinces:
            ai_construction.plan_country_economy(game, country, economy_pass)
        self.assertEqual(applied.world.map_data, game.world.map_data)
        self.assertEqual(applied.world.nation_data, game.world.nation_data)

    def test_a_small_game_plans_construction_in_one_process(self):
        economy_pass = SimpleNamespace(provinces=dict.fromkeys(("Avaria", "Bruland"), []))
        context = SimpleNamespace(ai_world=object())
        with patch.object(ai_order_workers, "_enabled", True), patch.object(mod_loader, "active_mods", return_value=[]), \
                patch.object(ai_order_workers, "_plan_in_workers", return_value={}) as workers:
            for least, planned in ((3, None), (2, {})):
                with patch.object(ai_tuning, "AI_ECONOMY_WORKER_MIN_COUNTRIES", least):
                    self.assertEqual(ai_order_workers.plan_economies(context, economy_pass), planned)
        self.assertEqual(workers.call_count, 1)


class CargoTransferTests(TransportFixture, unittest.TestCase):
    def setUp(self):
        self.set_up_transport()

    def test_a_loaded_transport_reaches_another_copy_and_makes_its_plan_stale(self):
        other = pickle.loads(ai_order_workers._pack_state(self.game, ["A", "B"]))[0]
        index, other_index = ai_order_workers._UnitIndex(self.game), ai_order_workers._UnitIndex(other)
        self.load()
        moved = index.plan("A", cargo_changed=True)
        later = ai_order_workers._EarlierCountries(RecordedChannel({"A": {"cargo": moved}}), other_index, ["A", "B"])
        later.start("B")
        with self.assertRaises(ai_order_workers.StaleAirCargo):
            later.confirm_air_cargo(False)
        later.apply_cargo()
        plane, = other.world.id_to_province[1]["units"]
        self.assertEqual(plane, self.plane)
        later.confirm_air_cargo(False)


class WorkerProcessTests(unittest.TestCase):
    def test_worker_processes_give_the_plans_of_one_process(self):
        app_harness.boot()
        import main
        game = main.Map(load_path=app_harness.SCENARIO_PATH, is_scenario=True)
        game.session.player_country = "Spectator"
        game.ai_world = ai_world.build(game)
        countries = queries.get_active_ai_countries(game)
        self.enterContext(patch.object(ai_order_workers, "_enabled", True))
        self.enterContext(patch.object(ai_order_workers, "_worker_count", return_value=2))
        self.enterContext(patch.object(ai_order_workers.ai_tuning, "AI_ORDER_WORKER_MIN_UNITS", 0))
        self.addCleanup(ai_order_workers.stop_workers)
        # A data mod must reach the workers. This one changes no order, so both plans still have to match.
        changed = mod_loader.Mod("probe", "", {"name": "Probe"}, data={"text": {"TIMEOUT": "Late."}})
        self.enterContext(patch.object(mod_loader, "active_mods", return_value=[changed]))
        self.enterContext(patch.object(ai_tuning, "AI_ECONOMY_WORKER_MIN_COUNTRIES", 0))
        economy_pass = ai_construction.EconomyPass(game, countries)
        plans = ai_order_workers.plan_economies(game, economy_pass)
        self.assertIsNotNone(plans, "the workers must plan construction")
        self.assertEqual(plans.keys(), economy_pass.provinces.keys())

        with queries.diplomacy_snapshot():
            plans = ai_order_workers.plan_countries(game, countries)
            self.assertIsNotNone(plans, "the workers must plan this turn")
            index = ai_order_workers._UnitIndex(game)
            order_pass = ai_movement.begin_order_pass(game, countries)
            for country, plan, _released, contested in plans:
                tiles = ai_movement.plan_country_orders(game, country, order_pass)
                self.assertEqual((plan, contested), (index.plan(country, cargo_changed=bool(plan["rosters"])), tiles), country)


class WorkerModTests(unittest.TestCase):
    def test_a_worker_uses_the_mods_of_the_game(self):
        app_harness.boot()
        self.addCleanup(mod_changes.reload_content)
        use_temp_mods(self)
        family = mod_changes.content_family("unit_library", *next(iter(queries.get_unit_library().items())))
        changed = mod_loader.Mod("probe", "", {"name": "Probe"},
                                 data={"rules": {"TRUCK_ATK": {"add": 5}}, "units": {family: {"health": {"add": 50}}}})
        seen = []

        def values(*_args):
            seen.append((c.TRUCK_ATK, next(iter(queries.get_unit_library().values()))["health"]))

        channel = Mock()
        channel.recv.side_effect = [("orders", []), ("orders", [changed]), ("orders", [changed]), ("orders", []), EOFError]
        with patch.dict(ai_order_workers._STATES, orders=values), patch.object(ai_order_workers.gc, "disable"), \
                patch.object(ai_order_workers.signal, "signal"):
            ai_order_workers._run_worker(channel)
        channel.send.assert_not_called()
        (attack, health), changed_values, again, last = seen
        self.assertEqual(changed_values, (attack + 5, health + 50))
        self.assertEqual((again, last), (changed_values, (attack, health)))

    def test_a_mod_with_code_keeps_planning_in_one_process(self):
        code_mod = mod_loader.Mod("probe", "", {"name": "Probe"}, code_files=["main.py"])
        with patch.object(ai_order_workers, "_enabled", True), \
                patch.object(mod_loader, "active_mods", return_value=[code_mod]):
            self.assertIsNone(ai_order_workers.plan_countries(None, []))
            self.assertIsNone(ai_order_workers.plan_economies(None, SimpleNamespace(provinces={})))


if __name__ == "__main__":
    unittest.main()
