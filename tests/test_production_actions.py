"""Compare production adapters and reject drafts without partial payment."""

import copy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import data.constants as c
from data import queries
from data.state_access import BackendState
from data.multiplayer.realtime.session import MapRealtimeDriver, RealtimeError
from map_logic.actions import production_actions as actions
from map_logic.system32 import economy_processor, research_processor
from tests.research_fixtures import fixture_metadata


class ProductionActionTests(unittest.TestCase):
    def setUp(self):
        self.library = {"fixture model": {"metadata": fixture_metadata(level=0),
                                        "cost_materials": 11, "cost_manpower": 3, "cost_fuel": 2,
                                        "production_time": 4}}
        self.context = BackendState()
        self.context.session.player_country = "A"
        self.context.world.nation_data["A"] = {"materials": 20, "manpower": 20, "fuel": 20,
                                              "research": {}, "at_war_with": []}
        for number in (1, 2):
            province = {"id": number, "json_key": str(number), "owner": "A", "cores": ["A"],
                        "units": [], "building_queue": [], "unit_queue": [], "buildings": []}
            self.context.world.map_data[str(number)] = province
            self.context.world.id_to_province[number] = province
        self.enterContext(patch("data.queries.get_unit_library", return_value=self.library))
        self.province = self.context.world.id_to_province[1]
        self.intent = {"unit_type": "fixture model"}

    def test_player_ai_and_realtime_use_the_same_payment_and_queue(self):
        states = [copy.deepcopy(self.context) for _ in range(3)]
        for state, authority in zip(states[:2], ("player", "ai")):
            actions.submit_production(state, "A", state.world.id_to_province[1], "unit_queue",
                                      self.intent, authority=authority)
        driver = MapRealtimeDriver(states[2].world, states[2].session)
        command = driver.validate_draft("A", [{"type": "province_queue", "province_id": 1,
                                               "queue": "unit_queue", "items": [self.intent]}])[0]
        actions.apply_queue_change(states[2], "A", command)
        for state in states[1:]:
            self.assertEqual(state.world.map_data, states[0].world.map_data)
            self.assertEqual(state.world.nation_data, states[0].world.nation_data)
        self.assertEqual(command["items"][0]["turns_remaining"], self.library["fixture model"]["production_time"])

    def test_completed_training_sets_the_production_turns_of_new_orders(self):
        normal = self.library["fixture model"]["production_time"]
        country = self.context.world.nation_data["A"]
        family = queries.get_base_item_name("fixture model")
        for turns in (normal - 1, normal + 1):
            tree = {"cavalry": {"max_lvl": 2, "level_names": {"2": "Fixture Stage"}, "level_reqs": {"2": {"training": 1}}},
                    "training": {"max_lvl": 1, "unit_training": {"unit_families": [family], "turns": turns, "health": 7}},
                    "other": {"max_lvl": 1, "unit_training": {"unit_families": ["Other"], "turns": turns + 1, "health": 9}}}
            with self.subTest(turns=turns), patch("data.queries.get_tech_tree", return_value=tree):
                country["research"] = {"other": 1}
                old = actions.preview_production(self.context, "A", self.province, "unit_queue", self.intent)
                self.assertEqual(old.order["turns_remaining"], normal)
                country["research"]["training"] = 1
                new = actions.preview_production(self.context, "A", self.province, "unit_queue", self.intent)
                self.assertEqual(new.order["turns_remaining"], turns)
                self.assertEqual(new.cost, old.cost)
                # A paid order keeps the turns it started with.
                command = actions.reconstruct_queue(self.context, "A", self.province, "unit_queue", [old.order])
                self.assertEqual(command["items"][0]["turns_remaining"], turns)
                self.province["unit_queue"] = [old.order]
                command = actions.reconstruct_queue(self.context, "A", self.province, "unit_queue", [old.order])
                self.assertEqual(command["items"][0]["turns_remaining"], normal)
                self.province["unit_queue"] = []
                self.assertTrue(any(family in line and str(turns) in line
                                    for line in queries.get_tech_unlocks("training", 1)))
                self.assertTrue(any("Fixture Stage" in line for line in queries.get_tech_unlocks("training", 1)))
        self.assertEqual(self.library["fixture model"]["production_time"], normal)

    def test_training_adds_health_to_new_carried_and_existing_units_of_its_country(self):
        world = self.context.world
        world.nation_data["B"] = {"research": {}, "at_war_with": []}
        world.time_manager = SimpleNamespace(year=1900, month_index=0, day=1)
        self.library["fixture model"].update(health=40, attack=1, defense=0, speed=1)
        self.library["other model"] = {**self.library["fixture model"], "metadata": fixture_metadata(family="Other")}
        family = queries.get_base_item_name("fixture model")
        tree = {"training": {"category": "INFANTRY", "max_lvl": 1, "cost": 5, "req": {}, "years": [1900],
                             "unit_training": {"unit_families": [family], "turns": 1, "health": 60}}}
        self.enterContext(patch("data.queries.get_tech_tree", return_value=tree))
        create = lambda name, owner: queries.create_unit_dict(name, owner, self.library, world.nation_data)
        ours, carried, other, foreign = (create("fixture model", "A"), create("fixture model", "A"),
                                         create("other model", "A"), create("fixture model", "B"))
        ours["health"] /= 2
        queries.load_transport(carried, "Convoy", context=self.context)
        convoy_health = carried["max_health"]
        self.province["units"] = [ours, carried, other, foreign]

        world.nation_data["A"]["research_queue"] = [queries.build_research_project("training", 0)]
        research_processor.process_national_research(self.context)
        for _ in range(2):  # Repeated refreshes, as on load, must not add the health again.
            self.assertEqual((ours["max_health"], ours["health"]), (100, 50))
            self.assertEqual((carried["max_health"], carried["original_max_health"]), (convoy_health, 100))
            self.assertEqual((other["max_health"], foreign["max_health"]), (40, 40))
            queries.refresh_unit_stats(world.map_data, world.nation_data, self.library)
        self.assertEqual(create("fixture model", "A")["health"], 100)
        self.assertEqual(create("fixture model", "B")["health"], 40)
        self.assertEqual(self.library["fixture model"]["health"], 40)

        queries.set_unit_owner(foreign, "A", context=self.context)
        self.assertEqual(foreign["max_health"], 100)
        queries.set_unit_owner(foreign, "B", context=self.context)
        self.assertEqual(foreign["max_health"], 40)
        with patch("data.queries.tech.can_edit_country_research", return_value=True):
            queries.toggle_country_research(self.context, "A", "training", 1)
        self.assertEqual((ours["max_health"], ours["health"]), (40, 20))

    def test_affordability_rejection_and_stale_permissions_leave_state_unchanged(self):
        for change in ({"tactical_mode": True}, {"player_country": "B"}):
            context = copy.deepcopy(self.context)
            for key, value in change.items():
                setattr(context.session, key, value)
            before = copy.deepcopy((context.world.map_data, context.world.nation_data))
            with self.assertRaises(ValueError):
                actions.submit_production(context, "A", context.world.id_to_province[1], "unit_queue", self.intent)
            self.assertEqual((context.world.map_data, context.world.nation_data), before)
        self.context.world.nation_data["A"]["materials"] = 0
        before = copy.deepcopy((self.context.world.map_data, self.context.world.nation_data))
        with self.assertRaises(ValueError):
            actions.submit_production(self.context, "A", self.province, "unit_queue", self.intent)
        self.assertEqual((self.context.world.map_data, self.context.world.nation_data), before)

    def test_cancellation_returns_recorded_payment_after_library_edits(self):
        before = copy.deepcopy(self.context.world.nation_data["A"])
        actions.submit_production(self.context, "A", self.province, "unit_queue", self.intent)
        self.library["fixture model"]["cost_materials"] += 99
        actions.cancel_production(self.context, "A", self.province, "unit_queue", 0)
        self.assertEqual(self.context.world.nation_data["A"], before)
        self.assertEqual(self.province["unit_queue"], [])

    def test_only_started_orders_lose_progress(self):
        self.context.world.nation_data["A"]["materials"] = 2 * self.library["fixture model"]["cost_materials"]
        for _ in range(2):
            actions.submit_production(self.context, "A", self.province, "unit_queue", self.intent)
        first, second = self.province["unit_queue"]
        lost = lambda item: actions.lost_progress_turns(self.context, "A", self.province, "unit_queue", item)
        self.assertEqual((lost(first), lost(second)), (0, 0))
        economy_processor.process_queues(self.context)
        self.assertEqual((lost(first), lost(second)), (1, 0))

    def test_rushed_training_skips_a_turn_and_spawns_weaker_units(self):
        self.enterContext(patch.object(c, "RUSHED_TRAINING_HEALTH_PENALTY", 0.5))
        country = self.context.world.nation_data["A"]
        stats = self.library["fixture model"]
        stats["health"] = 80
        for normal, fraction in ((2, 0.25), (3, 0.5), (4, 0.625)):
            for trained in range(normal - 1):  # The player can rush the unit after its training starts.
                with self.subTest(normal=normal, trained=trained):
                    stats["production_time"] = normal
                    country.update(materials=20, manpower=20, fuel=20)
                    self.province["units"] = []
                    actions.submit_production(self.context, "A", self.province, "unit_queue", self.intent)
                    paid = copy.deepcopy(country)
                    for _ in range(trained):
                        economy_processor.process_queues(self.context)
                    actions.toggle_rush(self.context, "A", self.province, 0)
                    self.assertEqual(country, paid)
                    for _ in range(normal - 1 - trained):
                        self.assertEqual(self.province["units"], [])
                        economy_processor.process_queues(self.context)
                    unit, = self.province["units"]
                    self.assertEqual(unit["max_health"], stats["health"])
                    self.assertAlmostEqual(unit["health"], stats["health"] * fraction)

    def test_the_last_turn_cannot_be_rushed(self):
        country = self.context.world.nation_data["A"]
        for production_time in (0, 1):
            self.library["fixture model"]["production_time"] = production_time
            country.update(materials=20, manpower=20, fuel=20)
            self.province["unit_queue"] = []
            order = actions.submit_production(self.context, "A", self.province, "unit_queue", self.intent).order
            before = copy.deepcopy(order)
            self.assertFalse(actions.can_toggle_rush(order))
            with self.assertRaises(ValueError):
                actions.toggle_rush(self.context, "A", self.province, 0)
            self.assertEqual(self.province["unit_queue"], [before])

    def test_removing_a_rush_restores_the_order_and_its_progress(self):
        order = actions.submit_production(self.context, "A", self.province, "unit_queue", self.intent).order
        lost = lambda: actions.lost_progress_turns(self.context, "A", self.province, "unit_queue", self.province["unit_queue"][0])
        normal = copy.deepcopy(order)
        actions.toggle_rush(self.context, "A", self.province, 0)
        self.assertEqual(lost(), 0)
        economy_processor.process_queues(self.context)
        self.assertEqual(lost(), 1)
        actions.toggle_rush(self.context, "A", self.province, 0)
        self.assertEqual(self.province["unit_queue"], [{**normal, "turns_remaining": normal["turns_remaining"] - 1}])
        self.assertEqual(lost(), 1)
        self.context.session.player_country = "B"
        with self.assertRaises(ValueError):
            actions.toggle_rush(self.context, "A", self.province, 0)

    def test_multiplayer_host_applies_rush_choices(self):
        driver = MapRealtimeDriver(self.context)
        normal = self.library["fixture model"]["production_time"]

        def submit(*items):
            command = {"type": "province_queue", "province_id": 1, "queue": "unit_queue", "items": list(items)}
            draft = driver.validate_draft("A", [command])
            driver.apply_validated_drafts({"A": draft})
            return draft[0], self.context.world.id_to_province[1]["unit_queue"]

        # The host sets the times of a new rushed order.
        _, (order,) = submit({**self.intent, "turns_remaining": 0, "normal_turns": 99})
        self.assertEqual((order["turns_remaining"], order["normal_turns"]), (normal - 1, normal))
        stockpile = copy.deepcopy(self.context.world.nation_data["A"])
        economy_processor.process_queues(self.context)
        for _ in range(2):  # Remove the rush, then add it again.
            province = self.context.world.id_to_province[1]
            wanted = actions.with_rush_toggled(self.context, "A", province, province["unit_queue"][0])
            draft, items = submit(copy.deepcopy(wanted))
            self.assertEqual((items, draft["new_costs"], draft["cancelled"]), ([wanted], [], []))
        self.assertEqual(self.context.world.nation_data["A"], stockpile)
        # Forged progress on a paid order is a new order, not a change to its rush.
        draft = driver.validate_draft("A", [{"type": "province_queue", "province_id": 1, "queue": "unit_queue",
                                             "items": [{**items[0], "turns_remaining": 0}]}])[0]
        self.assertEqual(draft["items"][0]["turns_remaining"], normal - 1)
        self.assertEqual(len(draft["cancelled"]), 1)
        self.library["fixture model"]["production_time"] = 1
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [{"type": "province_queue", "province_id": 2, "queue": "unit_queue",
                                         "items": [{**self.intent, "normal_turns": 2}]}])

    def test_aggregate_budget_and_duplicate_projections_are_atomic(self):
        driver = MapRealtimeDriver(self.context)
        commands = [{"type": "province_queue", "province_id": number,
                     "queue": "unit_queue", "items": [self.intent]} for number in (1, 2)]
        before = copy.deepcopy((self.context.world.map_data, self.context.world.nation_data))
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", commands)
        self.assertEqual((self.context.world.map_data, self.context.world.nation_data), before)
        with self.assertRaisesRegex(RealtimeError, "one projection"):
            driver.validate_draft("A", [commands[0], commands[0]])
        self.assertEqual((self.context.world.map_data, self.context.world.nation_data), before)

    def test_paid_entries_keep_their_progress_and_are_not_charged_twice(self):
        result = actions.submit_production(self.context, "A", self.province, "unit_queue", self.intent)
        result.order["turns_remaining"] -= 1
        command = actions.reconstruct_queue(self.context, "A", self.province, "unit_queue", [result.order])
        self.assertEqual(command["items"], [result.order])
        self.assertEqual(command["new_costs"], [])
        self.assertEqual(command["cancelled"], [])

    def test_a_negative_stockpile_blocks_only_drafts_that_charge_it(self):
        country = {"materials": -50, "manpower": 10, "fuel": 10}
        actions.validate_queue_budget(country, [{"type": "unit_order", "order": {"type": "MOVE", "path": []}}])
        actions.validate_queue_budget(country, [{"type": "province_queue", "cancelled": [],
                                                 "new_costs": [{"cost_manpower": 5}]}])
        with self.assertRaises(ValueError):
            actions.validate_queue_budget(country, [{"type": "province_queue", "cancelled": [],
                                                     "new_costs": [{"cost_materials": 1}]}])

    def test_mixed_draft_keeps_recorded_refunds_and_debt_settlement(self):
        country = {"materials": -3, "manpower": 3, "fuel": 7}
        commands = [
            {"type": "province_queue", "cancelled": [{}, {"refund": {"cost_manpower": 5, "cost_fuel": -2}}],
             "new_costs": [{"cost_manpower": 2, "cost_fuel": 3}]},
            {"type": "unit_order", "unit_refund": {"cost_manpower": 1},
             "order": {"type": "REPAIR", "realtime_cost": {"cost_manpower": 7}}},
        ]
        self.assertEqual(actions.validate_queue_budget(country, commands),
                         {"cost_materials": -3, "cost_manpower": 0, "cost_fuel": 4})
        self.assertEqual(country, {"materials": -3, "manpower": 3, "fuel": 7})
        actions.settle_draft_budget(country, commands)
        self.assertEqual(country, {"materials": 0, "manpower": 0, "fuel": 2})

    def test_building_orders_charge_their_manpower(self):
        fixture = {"Fixture Building": {"group": "fixture", "time": 3,
                                        "cost_materials": 4, "cost_manpower": 5, "cost_fuel": 1}}
        intent = {"order_type": "BUILDING", "item_name": "Fixture Building"}
        with patch("data.queries.get_building_required_tech", return_value=(None, 0)):
            result = actions.prepare_production(self.context, "A", self.province, "building_queue", intent,
                                                building_library=fixture)
        self.assertEqual(result.cost["cost_manpower"], fixture["Fixture Building"]["cost_manpower"])

    def test_recruitment_building_requires_a_basic_factory_for_new_entries(self):
        fixture = {"Fixture Recruitment": {"group": "recruitment", "time": 2}}
        intent = {"order_type": "BUILDING", "item_name": "Fixture Recruitment"}
        with self.assertRaisesRegex(ValueError, "require a basic factory"):
            actions.prepare_production(self.context, "A", self.province, "building_queue", intent,
                                       building_library=fixture)
        self.province["buildings"] = ["Basic Factory"]
        result = actions.prepare_production(self.context, "A", self.province, "building_queue", intent,
                                            building_library=fixture)
        self.province["building_queue"] = [result.order]
        self.province["buildings"] = []
        draft = actions.reconstruct_queue(self.context, "A", self.province, "building_queue", [result.order])
        self.assertEqual(draft["items"], [result.order])
        self.assertEqual(draft["new_costs"], [])

    def test_a_finished_building_replaces_only_its_own_group(self):
        library = {"Old Mill": {"group": "industry"}, "New Mill": {"group": "industry"}, "Wall": {"group": "fortification"}}
        self.province["buildings"] = ["Old Mill", "Wall"]
        self.province["building_queue"] = [{"order_type": "BUILDING", "item_name": "New Mill", "turns_remaining": 1}]
        with patch("data.queries.get_building_library", return_value=library):
            economy_processor.process_queues(self.context)
        self.assertCountEqual(self.province["buildings"], ["New Mill", "Wall"])
        self.assertEqual(self.province["building_queue"], [])
        # A building without a group replaces only a copy of itself.
        self.assertEqual(queries.buildings_after_adding(["Shrine", "Wall"], "Shrine", library), ["Wall", "Shrine"])

    def test_ai_buildings_pay_manpower_and_wait_until_it_is_affordable(self):
        from map_logic.ai import ai_construction
        # Output worth far more than the cost, so affordability alone decides.
        stats = {"group": "industry", "time": 2, "cost_materials": 1, "cost_manpower": 5, "cost_fuel": 0,
                 "prod_materials": 1000}
        fixture = {"Fixture Works": stats}
        country = self.context.world.nation_data["A"]
        country.update(materials=100000, fuel=0)
        income = {"manpower": 1000, "materials": 1000, "fuel": 1000}
        state = {"econ": {"total_inc": income, "upkeep": {}},
                 "inc_man": 1000, "inc_mat": 1000, "inc_fuel": 1000,
                 "upk_man": 0, "upk_mat": 0, "upk_fuel": 0}
        with patch("data.queries.get_building_required_tech", return_value=(None, 0)):
            cost = actions.prepare_production(self.context, "A", self.province, "building_queue",
                                              {"order_type": "BUILDING", "item_name": "Fixture Works"},
                                              building_library=fixture).cost
            country["manpower"] = cost["cost_manpower"] - 1
            ai_construction._apply_construction_logic(self.context, "A", country, [self.province], fixture, state)
            self.assertEqual(self.province["building_queue"], [])
            country["manpower"] = cost["cost_manpower"]
            ai_construction._apply_construction_logic(self.context, "A", country, [self.province], fixture, state)
        self.assertEqual([entry["item_name"] for entry in self.province["building_queue"]], ["Fixture Works"])
        self.assertEqual(country["manpower"], 0)

    def test_every_building_queue_order_takes_at_least_one_turn(self):
        for order_type in ("BUILDING", "CORE"):
            with self.subTest(order_type=order_type):
                entry = actions.canonical_queue_entry("building_queue", name="Fixture", cost={"time": 0, "group": "fixture"},
                                                      order_type=order_type)
                self.assertEqual(entry["turns_remaining"], 1)


class AdministrativeLegalityTests(unittest.TestCase):
    """Execution owns the coring rules, so no client can skip them."""

    def setUp(self):
        self.context = BackendState()
        self.context.world.nation_data["A"] = {"materials": 0, "manpower": 10 ** 6, "fuel": 0, "research": {}}
        for number, neighbors, cores in ((1, [2], ["A"]), (2, [1], []), (3, [], [])):
            province = {"id": number, "json_key": str(number), "owner": "A", "cores": cores, "neighbors": neighbors,
                        "units": [], "building_queue": [], "unit_queue": [], "buildings": []}
            self.context.world.map_data[str(number)] = province
            self.context.world.id_to_province[number] = province
        self.connected, self.isolated = (self.context.world.id_to_province[number] for number in (2, 3))

    def prepare(self, province, order_type):
        return actions.prepare_production(self.context, "A", province, "building_queue", {"order_type": order_type})

    def test_coring_requires_a_connected_or_coastal_tile(self):
        self.assertEqual(self.prepare(self.connected, "CORE").order["order_type"], "CORE")
        with self.assertRaisesRegex(ValueError, "coast"):
            self.prepare(self.isolated, "CORE")
        self.isolated["is_coastal"] = True
        self.assertEqual(self.prepare(self.isolated, "CORE").order["order_type"], "CORE")

    def test_a_country_with_no_cores_can_core_anywhere(self):
        self.context.world.id_to_province[1]["cores"] = []
        self.assertEqual(self.prepare(self.isolated, "CORE").order["order_type"], "CORE")

    def test_removing_cores_requires_a_garrison_and_a_connected_tile(self):
        for province in (self.connected, self.isolated):
            province["cores"] = ["B"]
        with self.assertRaisesRegex(ValueError, "units"):
            self.prepare(self.connected, "REMOVE_CORE")
        self.connected["units"] = [{"owner": "B"}]
        with self.assertRaisesRegex(ValueError, "units"):
            self.prepare(self.connected, "REMOVE_CORE")
        self.connected["units"] = [{"owner": "A"}]
        self.assertEqual(self.prepare(self.connected, "REMOVE_CORE").order["order_type"], "REMOVE_CORE")
        self.isolated["units"] = [{"owner": "A"}]
        with self.assertRaisesRegex(ValueError, "coast"):
            self.prepare(self.isolated, "REMOVE_CORE")

    def test_realtime_rejects_an_illegal_order_and_keeps_an_accepted_one(self):
        driver = MapRealtimeDriver(self.context)
        before = copy.deepcopy((self.context.world.map_data, self.context.world.nation_data))
        with self.assertRaisesRegex(RealtimeError, "coast"):
            driver.validate_draft("A", [{"type": "province_queue", "province_id": 3, "queue": "building_queue",
                                         "items": [{"order_type": "CORE"}]}])
        self.assertEqual((self.context.world.map_data, self.context.world.nation_data), before)
        # An order the server already accepted stays valid if the tile later loses its connection.
        accepted = self.prepare(self.connected, "CORE").order
        self.connected["building_queue"] = [accepted]
        self.context.world.id_to_province[1]["cores"] = ["B"]
        self.context.world.id_to_province[3]["cores"] = ["A"]
        command = driver.validate_draft("A", [{"type": "province_queue", "province_id": 2, "queue": "building_queue",
                                               "items": [copy.deepcopy(accepted)]}])[0]
        self.assertEqual(command["items"], [accepted])
        self.assertEqual(command["new_costs"], [])
