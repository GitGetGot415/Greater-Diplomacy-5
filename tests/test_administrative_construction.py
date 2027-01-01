"""Scenario administrative timers agree across UI, AI and host boundaries."""
import copy
import json
import unittest
from unittest import mock

from data import queries
import data.constants as c
from data.multiplayer.realtime.session import MapRealtimeDriver
from map_logic import politics
from map_logic.actions import production_actions
from map_logic.ai.ai_construction import _apply_coring_priority
from map_logic.ai.ai_unit_eval import RESOURCES
from tests.stub_map_screen import map_double, sample_map_screen


AMPLE_MANPOWER = 10 ** 9


class AdministrativeConstructionTests(unittest.TestCase):
    def setUp(self):
        # The Other category applies the player's values while its Use Defaults is off.
        self.settings = {"administrative_turn_overrides": {}, "administrative_disabled": [], "use_default_other": False}
        self.province = {"id": 1, "json_key": "home", "owner": "A", "cores": ["B"],
                         "is_coastal": True, "building_queue": [], "units": []}
        self.game = map_double(scenario_settings=self.settings,
                                     map_data={1: self.province},
                                     nation_data={"A": {"manpower": AMPLE_MANPOWER}},
                                     id_to_province={1: self.province})

    def test_defaults_and_malformed_override(self):
        for order, (name, constant) in queries.ADMINISTRATIVE_ACTIONS.items():
            self.assertEqual(queries.get_administrative_turns(order, {}), getattr(c, constant))
            for invalid in (None, "invalid", {}):
                self.settings["administrative_turn_overrides"][name] = invalid
                self.assertEqual(queries.get_administrative_turns(order, self.settings), getattr(c, constant))
            # Older scenarios can hold a value outside the slider's limits.
            low, high = queries.get_administrative_turn_limits(order)
            self.settings["administrative_turn_overrides"][name] = -3
            self.assertEqual(queries.get_administrative_turns(order, self.settings), low)
            self.settings["administrative_turn_overrides"][name] = high + 5
            self.assertEqual(queries.get_administrative_turns(order, self.settings), high)

    def test_independent_disabling_and_shared_cost_timers(self):
        for order, (name, constant) in queries.ADMINISTRATIVE_ACTIONS.items():
            duration = queries.get_administrative_turn_limits(order)[0] + 3
            self.settings["administrative_turn_overrides"][name] = duration
            cost_fn = queries.get_core_cost if order == "CORE" else queries.get_remove_core_cost
            self.assertEqual(cost_fn("A", self.game.world.map_data, self.settings, self.game.world.nation_data)["time"], duration)
            self.settings["administrative_disabled"] = [name]
            self.assertFalse(queries.is_administrative_action_enabled(order, self.settings))
            other = next(key for key in queries.ADMINISTRATIVE_ACTIONS if key != order)
            self.assertTrue(queries.is_administrative_action_enabled(other, self.settings))
        self.settings["disable_cores"] = True
        for order in queries.ADMINISTRATIVE_ACTIONS:
            self.assertFalse(queries.is_administrative_action_enabled(order, self.settings))

    def test_ai_uses_timer_and_does_not_spend_when_disabled(self):
        name = queries.ADMINISTRATIVE_ACTIONS["CORE"][0]
        duration = c.MIN_CORE_CONSTRUCTION_TURNS + 3
        self.settings["administrative_turn_overrides"][name] = duration
        country = self.game.world.nation_data["A"]
        before = copy.deepcopy(country)
        nothing = dict.fromkeys(RESOURCES, 0)
        # No recruitment site, so the AI cores whatever the payback.
        state = {"econ": {"total_inc": nothing, "upkeep": nothing}, "unit_values": {},
                 "inc_man": 0, "inc_mat": 0, "inc_fuel": 0, "upk_man": 0, "upk_mat": 0, "upk_fuel": 0}
        self.settings["administrative_disabled"] = [name]
        _apply_coring_priority(self.game, "A", country, [self.province], {}, state)
        self.assertEqual(country, before)
        self.assertFalse(self.province["building_queue"])
        self.settings["administrative_disabled"] = []
        _apply_coring_priority(self.game, "A", country, [self.province], {}, state)
        self.assertEqual(self.province["building_queue"][0]["turns_remaining"], duration)

    def test_realtime_rebuilds_timers_and_rejects_disabled_actions(self):
        driver = MapRealtimeDriver(self.game)
        self.province["units"] = [{"owner": "A"}]
        for order, (name, constant) in queries.ADMINISTRATIVE_ACTIONS.items():
            duration = queries.get_administrative_turn_limits(order)[0] + 3
            self.settings["administrative_turn_overrides"][name] = duration
            intent = {"order_type": order, "turns_remaining": 999}
            item = production_actions.prepare_production(driver.context, "A", self.province, "building_queue", intent).order
            self.assertEqual(item["turns_remaining"], duration)
            self.settings["administrative_disabled"] = [name]
            with self.assertRaises(ValueError):
                production_actions.prepare_production(driver.context, "A", self.province, "building_queue", intent)
            self.settings["administrative_disabled"] = []

    def test_settings_survive_save_dictionary_and_json_round_trip(self):
        screen = sample_map_screen()
        name = queries.ADMINISTRATIVE_ACTIONS["REMOVE_CORE"][0]
        self.settings["administrative_turn_overrides"][name] = c.REMOVE_CORE_TURNS + 3
        self.settings["administrative_disabled"] = [name]
        screen.world.scenario_settings = self.settings
        restored = json.loads(json.dumps(queries.build_save_dict(screen)))["scenario_settings"]
        self.assertEqual(restored, self.settings)
        self.assertEqual(queries.get_administrative_turns("REMOVE_CORE", restored), c.REMOVE_CORE_TURNS + 3)

    def test_production_permissions_and_disabled_callback_cannot_spend(self):
        from screens.game.production import Production_Screen
        screen = object.__new__(Production_Screen)
        screen.map_screen = self.game
        screen.target_province = self.province
        screen.can_edit_realtime = lambda: True
        self.game.session.player_country = "A"
        self.game.session.tactical_mode = False
        for order, (name, _constant) in queries.ADMINISTRATIVE_ACTIONS.items():
            self.assertTrue(screen._can_start_administrative_action(order))
            self.settings["administrative_disabled"] = [name]
            before = copy.deepcopy(self.game.world.nation_data)
            callback = screen.start_coring if order == "CORE" else screen.start_remove_cores
            callback()
            self.assertEqual(self.game.world.nation_data, before)
            self.assertFalse(self.province["building_queue"])
            self.settings["administrative_disabled"] = []
            for viewer, tactical in (("B", False), ("A", True)):
                self.game.session.player_country, self.game.session.tactical_mode = viewer, tactical
                self.assertFalse(screen._can_start_administrative_action(order))
            self.game.session.player_country, self.game.session.tactical_mode = "Spectator", False
            with mock.patch.object(c, "SPECTATOR_CAN_EDIT_PRODUCTION", False):
                self.assertFalse(screen._can_start_administrative_action(order))
            with mock.patch.object(c, "SPECTATOR_CAN_EDIT_PRODUCTION", True):
                self.assertTrue(screen._can_start_administrative_action(order))
            self.game.session.player_country = "A"

    def test_paid_core_order_finishes_after_its_configured_duration(self):
        from map_logic.system32.economy_processor import process_queues
        name = queries.ADMINISTRATIVE_ACTIONS["CORE"][0]
        self.settings["administrative_turn_overrides"][name] = c.MIN_CORE_CONSTRUCTION_TURNS  # The shortest scenario.
        duration = queries.get_administrative_turns("CORE", self.settings)
        self.province["building_queue"] = [{"order_type": "CORE", "turns_remaining": duration}]
        self.game.session.active_players = ["A"]
        self.game.session.player_country = "A"
        self.game.show_feedback = mock.Mock()
        self.settings["administrative_disabled"] = [name]  # Already paid work is preserved.
        with mock.patch.object(queries, "is_province_in_active_combat", return_value=False):
            for _ in range(duration - 1):
                process_queues(self.game)
                self.assertNotIn("A", self.province["cores"])
            process_queues(self.game)
        self.assertIn("A", self.province["cores"])
        self.assertFalse(self.province["building_queue"])


    def test_political_axis_shifts_coring_turns_and_prices_both_actions(self):
        core_name = queries.ADMINISTRATIVE_ACTIONS["CORE"][0]
        remove_name = queries.ADMINISTRATIVE_ACTIONS["REMOVE_CORE"][0]
        self.settings["administrative_turn_overrides"] = {core_name: c.MIN_CORE_CONSTRUCTION_TURNS, remove_name: 4}
        centre_core = queries.get_core_cost("A", self.game.world.map_data, self.settings, {})
        centre_remove = queries.get_remove_core_cost("A", self.game.world.map_data, self.settings, {})
        for position in (c.POLITICS_MIN, c.POLITICS_START, c.POLITICS_MAX):
            with self.subTest(position=position):
                nation_data = {"A": {politics.VALUE_KEY: position}}
                core = queries.get_core_cost("A", self.game.world.map_data, self.settings, nation_data)
                remove = queries.get_remove_core_cost("A", self.game.world.map_data, self.settings, nation_data)
                # Libertarian cores slower and authoritarian faster, never below two turns.
                self.assertEqual(core["time"], c.MIN_CORE_CONSTRUCTION_TURNS + round(politics.effect_at("coring_turns", position)))
                self.assertGreaterEqual(core["time"], 2)
                self.assertEqual(core["cost_manpower"], round(centre_core["cost_manpower"]
                                                              * politics.effect_at("coring_cost", position)))
                self.assertEqual(remove["time"], 4)
                for res in ("cost_manpower", "cost_materials"):
                    self.assertEqual(remove[res], round(centre_remove[res] * politics.effect_at("remove_core_cost", position)))

    def test_coring_order_keeps_its_turns_when_the_country_later_shifts(self):
        from map_logic.system32.economy_processor import process_queues
        self.province["cores"] = []
        country = self.game.world.nation_data["A"]
        politics.set_axis_value(self.game.world.nation_data, "A", politics.POLITICAL, c.POLITICS_MAX)
        result = production_actions.submit_production(self.game, "A", self.province, "building_queue",
                                                       {"order_type": "CORE"}, authority="ai")
        turns = result.order["turns_remaining"]
        self.assertEqual(turns, c.CORE_CONSTRUCTION_TURNS + round(politics.effect_at("coring_turns", c.POLITICS_MAX)))
        politics.set_axis_value(self.game.world.nation_data, "A", politics.POLITICAL, c.POLITICS_MIN)
        self.game.session.active_players = ["A"]
        self.game.session.player_country = "A"
        self.game.show_feedback = mock.Mock()
        with mock.patch.object(queries, "is_province_in_active_combat", return_value=False):
            process_queues(self.game)
        self.assertEqual(self.province["building_queue"][0]["turns_remaining"], turns - 1)
        self.assertLess(country["manpower"], AMPLE_MANPOWER)


class CoringReachTests(unittest.TestCase):
    """The UI and the AI share this rule, so it is tested with artificial tiles."""

    def setUp(self):
        self.inland = {"id": 1, "neighbors": [2], "cores": []}
        self.neighbor = {"id": 2, "neighbors": [1], "cores": []}
        self.tiles = {1: self.inland, 2: self.neighbor}

    def test_a_nation_with_no_cores_can_start_anywhere(self):
        self.assertFalse(queries.country_has_any_core("A", self.tiles))
        self.assertTrue(queries.province_can_be_cored("A", self.inland, self.tiles, False))

    def test_inland_tile_needs_a_neighboring_core(self):
        self.assertFalse(queries.province_can_be_cored("A", self.inland, self.tiles, True))
        self.neighbor["cores"] = ["A"]
        self.assertTrue(queries.country_has_any_core("A", self.tiles))
        self.assertTrue(queries.province_can_be_cored("A", self.inland, self.tiles, True))

    def test_another_nations_core_does_not_help(self):
        self.neighbor["cores"] = ["B"]
        self.assertFalse(queries.province_can_be_cored("A", self.inland, self.tiles, True))

    def test_coastal_tile_needs_no_neighboring_core(self):
        self.inland["is_coastal"] = True
        self.assertTrue(queries.province_can_be_cored("A", self.inland, self.tiles, True))
