"""Check shared action boundaries with artificial content and independent worlds."""

import asyncio
import copy
import json
import random
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, call, patch

from data import queries
import data.constants as c
from data.game_state import WorldState
from data.state_access import BackendState
from data.multiplayer.tournament import files as tournament_files
from data.multiplayer.realtime.session import MapRealtimeDriver, apply_authoritative_snapshot
from map_logic.actions import unit_actions
from map_logic.actions.player_actions import PlayerActionError, PlayerActions, collect_map_commands
from map_logic.ai import automation_logic
from map_logic.diplomacy import faction_actions, faction_leadership, faction_records
from map_logic.diplomacy.action_definitions import availability
from map_logic.system32 import movement_processor, turn_processor
from tests.research_fixtures import fixture_metadata
from tests.stub_map_screen import apply_drafts, synchronous_progress
from tests.tournament_fixtures import fast_tournament_crypto


def game():
    context = BackendState()
    context.session.player_country = "A"
    context.session.active_players = ["A"]
    context.world.scenario_settings = {"free_repairs": False, "fog_of_war": False}
    context.session.multiplayer_session_key = "fixture-session"
    for name in ("A", "B", "C"):
        context.world.nation_data[name] = {
            "name": name, "adjective": name, "leader_name": "", "leader_title": "",
            "color": [1, 2, 3], "flag_data": "DEFAULT", "portrait_data": "DEFAULT",
            "materials": 100, "manpower": 100, "fuel": 100,
            "research": {"fixture_track": 1}, "at_war_with": [], "puppets": []}
    defaults = {
        "unit_library": {"Fixture": {"health": 20, "attack": 2, "defense": 1, "speed": 1,
            "cost_materials": 40, "cost_manpower": 10, "cost_fuel": 4, "production_time": 2,
            "metadata": fixture_metadata(), "bombard_range": 1}},
        "building_library": {}, "tech_tree": {}}
    context.world.runtime_rules.rebuild(context.world.scenario_settings, defaults)
    unit = {"unit_id": "fixture-unit", "owner": "A", "type": "Fixture",
            "max_health": 20, "health": 10, "attack": 2, "defense": 1, "speed": 1}
    for number in (1, 2):
        province = {"id": number, "json_key": str(number), "owner": "A", "cores": ["A"],
                    "terrain": "plains", "buildings": ["Basic Factory"],
                    "neighbors": [3 - number], "units": [unit] if number == 1 else []}
        context.world.map_data[number] = context.world.id_to_province[number] = province
    return context


class PlayerAutomationTests(unittest.TestCase):
    def test_clear_movement_stops_only_commanded_routes(self):
        context = game()
        march = {"owner": "A", "order": {"type": "MOVE", "path": [2]}}
        repair = {"owner": "A", "order": {"type": "REPAIR", "refund": {"cost_materials": 12}}}
        foreign = {"owner": "B", "order": {"type": "MOVE", "path": [2]}}
        context.world.id_to_province[1]["units"] = [march, repair, foreign]

        self.assertTrue(automation_logic.clear_player_movement(context))
        self.assertEqual(march["order"], {"type": "MOVE", "path": []})
        self.assertEqual(repair["order"], {"type": "REPAIR", "refund": {"cost_materials": 12}})
        self.assertEqual(foreign["order"]["path"], [2])
        self.assertFalse(automation_logic.clear_player_movement(context))

    def test_clear_research_keeps_running_and_previously_paused_progress(self):
        context = game()
        country = context.world.nation_data["A"]
        country["research_queue"] = [{"tech_name": "active_project", "points_remaining": 15}]
        country["research_progress"] = {"paused_project": 30}

        automation_logic.clear_player_research(context)

        self.assertEqual(country["research_queue"], [])
        self.assertEqual(country["research_progress"], {"active_project": 15, "paused_project": 30})

    def test_offline_and_realtime_automate_only_enabled_countries_after_resolution(self):
        offline = BackendState()
        offline.session.player_country = "A"
        offline.world.nation_data["A"] = {"automation": {"construction": True, "research": True}}
        server = BackendState()
        server.session.player_country = "None"
        server.world.nation_data.update({"A": copy.deepcopy(offline.world.nation_data["A"]),
                                   "B": {"automation": {"movement": True}}})
        driver = MapRealtimeDriver(server)
        original_roster = queries.get_active_ai_countries
        passes = Mock()

        def check_turn(context, *, countries):
            self.assertEqual(context.world.time_manager.total_turns, 1)
            self.assertEqual(countries, [context.session.player_country])
            self.assertIs(queries.get_active_ai_countries, original_roster)

        def check_snapshot_turn(context, *, countries):
            check_turn(context, countries=countries)
            self.assertIsNotNone(context.ai_world, "every step of the pass shares one snapshot")

        for runner in (passes.construction, passes.movement, passes.research):
            runner.side_effect = check_turn if runner is passes.research else check_snapshot_turn

        with patch.object(automation_logic.ai_construction, "process_ai_economy_decisions", passes.construction), \
                patch.object(automation_logic.ai_movement, "process_ai_unit_orders", passes.movement), \
                patch.object(automation_logic.ai_research, "process_ai_research", passes.research), \
                patch.object(driver, "apply_validated_drafts"), patch.object(turn_processor, "prepare_turn"):
            asyncio.run(turn_processor.resolve_turn_logic(offline))
            driver.process_turn({"A": [], "B": []})

        self.assertEqual(passes.mock_calls, [
            call.construction(offline, countries=["A"]), call.research(offline, countries=["A"]),
            call.construction(server, countries=["A"]), call.research(server, countries=["A"]),
            call.movement(server, countries=["B"]),
        ])
        self.assertEqual(server.session.player_country, "None")
        self.assertIsNone(offline.ai_world)
        self.assertIsNone(server.ai_world)


class RuntimeOwnerTests(unittest.TestCase):
    def test_library_based_ai_interfaces_retain_their_worlds_research_tree(self):
        from map_logic.ai.ai_unit_eval import buildable_units
        first, second = game(), game()
        for context, year in ((first, 2000), (second, 1900)):
            library = queries.get_unit_library(context)
            library["Fixture"]["metadata"]["requirements"] = [{"tech": "fixture_years", "minimum_year": 2000}]
            queries.get_tech_tree(context)["fixture_years"] = {"years": [year]}
        research = {"fixture_years": 1}
        for _ in range(2):
            self.assertTrue(queries.is_unit_unlocked("Fixture", research, queries.get_unit_library(first)))
            self.assertFalse(queries.is_unit_unlocked("Fixture", research, queries.get_unit_library(second)))
            self.assertEqual(buildable_units(research, queries.get_unit_library(first)), ["Fixture"])
            self.assertEqual(buildable_units(research, queries.get_unit_library(second)), [])
    def test_planning_frames_reuse_forecasts_until_state_changes(self):
        from screens.game.map_buttons import cached_bilateral_response_forecast
        context = game()
        context._presentation_cache_revision = 0
        result = ("YES", "Fixture acceptance reason")
        with patch("screens.game.map_buttons.bilateral_response_forecast", return_value=result) as forecast:
            for _ in range(3):
                self.assertEqual(cached_bilateral_response_forecast(context, "B", "TRADE"), result)
            self.assertEqual(forecast.call_count, 1)
            queries.set_country_faction(context.world.nation_data, "A", "Pact")
            cached_bilateral_response_forecast(context, "B", "TRADE")
            self.assertEqual(forecast.call_count, 2)

    def test_world_libraries_indexes_and_draft_copies_are_independent(self):
        first, second = game(), game()
        library = queries.get_unit_library(first)
        first.world.scenario_settings.update(unit_range_overrides={"Fixture": {"bombard_range": 3}},
                                       use_default_range=False)
        defaults = {key: copy.deepcopy(value) for key, value in second.world.runtime_rules.libraries.items()}
        first.world.runtime_rules.rebuild(first.world.scenario_settings, defaults)
        self.assertIs(queries.get_unit_library(first), library)
        self.assertEqual(queries.get_bombardment_range("Fixture", context=first), 3)
        self.assertEqual(queries.get_bombardment_range("Fixture", context=second), 1)
        queries.get_unit_research_index(library, context=first)
        second_index = queries.get_unit_research_index(queries.get_unit_library(second), context=second)
        draft = copy.copy(first)
        queries.get_unit_library(draft)["Fixture"]["cost_materials"] = 999
        draft.world.scenario_settings["free_repairs"] = True
        self.assertEqual(library["Fixture"]["cost_materials"], 40)
        self.assertFalse(first.world.scenario_settings["free_repairs"])
        first.world.runtime_rules.rebuild({}, defaults)
        self.assertEqual(first.world.runtime_rules.indexes, {})
        self.assertIs(queries.get_unit_research_index(queries.get_unit_library(second), context=second), second_index)

    def test_world_combat_settings_and_diplomacy_caches_do_not_cross(self):
        from map_logic.system32 import combat_rules
        first, second = game(), game()
        unit = first.world.map_data[1]["units"][0]
        first.world.scenario_settings["damage_at_zero_health"] = 0
        second.world.scenario_settings["damage_at_zero_health"] = 1
        self.assertEqual(combat_rules.health_damage_multiplier(unit, first.world.nation_data), .5)
        self.assertEqual(combat_rules.health_damage_multiplier(unit, second.world.nation_data), 1)
        queries.set_country_faction(first.world.nation_data, "A", "Fixture Pact")
        queries.set_country_faction(first.world.nation_data, "B", "Fixture Pact")
        with queries.diplomacy_snapshot():
            self.assertIn("B", queries.friendly_countries_view("A", first.world.nation_data))
            self.assertNotIn("B", queries.friendly_countries_view("A", second.world.nation_data))


class FactionOwnerTests(unittest.TestCase):
    def test_identity_survives_rename_succession_snapshot_and_unknown_fields(self):
        context = game()
        before_random = random.getstate()
        queries.set_country_faction(context.world.nation_data, "A", "Fixture Pact")
        queries.set_country_faction(context.world.nation_data, "B", "Fixture Pact")
        queries.set_faction_leadership(context.world.nation_data, "A", True)
        identity = queries.get_country_faction_id(context, "A")
        record = context.world.factions[identity]
        record["future"] = {"retained": True}
        queries.save_faction_pre_war_map("Fixture Pact", context.world.map_data, context.world.nation_data)
        self.assertTrue(faction_actions.rename_faction(context.world.nation_data, "A", "Fixture Pact", "Renamed Pact"))
        faction_leadership.transfer(context.world.nation_data, "A", "B")
        self.assertEqual(queries.get_country_faction_id(context, "B"), identity)
        self.assertEqual(record["members"], ["A", "B"])
        self.assertEqual(record["pre_war_borders"], {"1": "A", "2": "A"})
        self.assertNotIn("FACTION_WAR_MAPS", context.world.nation_data)
        self.assertEqual(faction_records.recorded_pre_war_owner(context.world.nation_data, 1), "A")
        snapshot = json.loads(json.dumps(queries.build_save_dict(context)))
        self.assertEqual(snapshot["nation_data"]["FACTION_WAR_MAPS"], {"Renamed Pact": {"1": "A", "2": "A"}})
        # Canonical records take precedence over stale country projections.
        snapshot["nation_data"]["A"]["faction"] = "Stale"
        snapshot["nation_data"]["FACTION_WAR_MAPS"]["Renamed Pact"]["1"] = "B"
        restored = BackendState()
        apply_authoritative_snapshot(restored, snapshot)
        self.assertEqual(restored.world.factions, context.world.factions)
        self.assertEqual(queries.get_country_faction('A', restored.world.nation_data), "Renamed Pact")
        self.assertEqual(random.getstate(), before_random)

    def test_legacy_conversion_is_reproducible_and_keeps_country_border_history_separate(self):
        countries = {"A": {"faction": "Pact", "is_faction_leader": True},
                     "B": {"faction": "Pact"}, "FACTION_WAR_MAPS": {"Pact": {"1": "A"}},
                     "WAR_PRE_MAPS": {"A": {"2": "A"}}}
        self.assertEqual(faction_records.canonical_records(countries), faction_records.canonical_records(copy.deepcopy(countries)))
        context = BackendState(WorldState(nation_data=countries))
        self.assertIn("faction", countries["A"])
        self.assertNotIn("faction", context.world.nation_data["A"])
        self.assertNotIn("FACTION_WAR_MAPS", context.world.nation_data)
        identity = queries.get_country_faction_id(context, "A")
        self.assertEqual(context.world.factions[identity]["pre_war_borders"], {"1": "A"})
        self.assertEqual(context.world.nation_data["WAR_PRE_MAPS"], {"A": {"2": "A"}})
        faction_actions.disband_faction(context.world.nation_data, "Pact")
        self.assertEqual(context.world.factions, {})
        self.assertEqual(context.world.nation_data["WAR_PRE_MAPS"], {"A": {"2": "A"}})

    def test_construction_converts_legacy_factions_before_country_iteration(self):
        world = WorldState(nation_data={"A": {"faction": "Pact"}, "FACTION_WAR_MAPS": {"Pact": {"1": "A"}}})
        self.assertEqual(queries.get_politically_active_countries({}, world.nation_data), {"A"})
        self.assertEqual(faction_records.pre_war_map(world.nation_data, "Pact"), {"1": "A"})

    def test_explicit_empty_factions_take_precedence_over_old_fields(self):
        context = BackendState()
        snapshot = {"nation_data": {"A": {"faction": "Stale", "is_faction_leader": True}}, "factions": {}}
        apply_authoritative_snapshot(context, snapshot)
        self.assertEqual(context.world.factions, {})
        self.assertIsNone(queries.get_country_faction_id(context, "A"))
        self.assertNotIn("faction", context.world.nation_data["A"])

    def test_fog_projection_uses_the_world_faction_index(self):
        context = game()
        world = context.world
        world.scenario_settings["fog_of_war"] = True
        world.map_data[1]["units"] = []
        world.map_data[2]["owner"] = "B"
        for country in ("A", "B"):
            queries.set_country_faction(world.nation_data, country, "Pact")
        self.assertEqual(queries.viewer_visible_provinces(world, "A"), {1, 2})
        queries.set_country_faction(world.nation_data, "B", "")
        self.assertEqual(queries.viewer_visible_provinces(world, "A"), {1})

    def test_projection_filters_unknown_private_faction_data(self):
        context = game()
        queries.set_country_faction(context.world.nation_data, "A", "Pact")
        queries.set_faction_leadership(context.world.nation_data, "A", True)
        identity = queries.get_country_faction_id(context, "A")
        context.world.factions[identity]["private_plan"] = "hidden"
        snapshot = queries.player_snapshot_projection(context, queries.build_save_dict(context), "B")
        self.assertNotIn("private_plan", snapshot["factions"][identity])


@fast_tournament_crypto()
class SharedActionTests(unittest.TestCase):
    def test_previews_repeated_repairs_and_cancellation_do_not_duplicate_payment(self):
        context = game()
        province = context.world.map_data[1]
        unit = province["units"][0]
        before = copy.deepcopy(context.world.nation_data["A"])
        result = unit_actions.prepare_action(context, "A", province, unit, {"type": "REPAIR"})
        self.assertEqual(context.world.nation_data["A"], before)
        self.assertEqual(result.cost["cost_materials"], 20)
        unit_actions.apply_action(context, "A", province, unit, {"type": "REPAIR"})
        paid = copy.deepcopy(context.world.nation_data["A"])
        unit["order"]["turns_left"] = 3
        unit_actions.apply_action(context, "A", province, unit, {"type": "REPAIR"})
        self.assertEqual(context.world.nation_data["A"], paid)
        self.assertEqual(unit["order"]["turns_left"], 3)
        unit_actions.cancel_action(context, "A", province, unit)
        self.assertEqual(context.world.nation_data["A"], before)
        unit_actions.cancel_action(context, "A", province, unit)
        self.assertEqual(context.world.nation_data["A"], before)

    def test_new_repairs_need_industry_but_an_existing_repair_can_be_kept(self):
        context = game()
        province = context.world.map_data[1]
        unit = province["units"][0]
        order = {"type": "REPAIR"}
        command = {"type": "unit_order", "province_id": 1, "unit_id": unit["unit_id"], "order": order}
        province["buildings"] = []
        with self.assertRaisesRegex(ValueError, "requires a factory"):
            unit_actions.apply_action(context, "A", province, unit, order)
        with self.assertRaisesRegex(ValueError, "requires a factory"):
            MapRealtimeDriver(context).validate_draft("A", [command])
        client = copy.deepcopy(context)
        client.world.map_data[1]["units"][0]["order"] = order
        with tempfile.TemporaryDirectory() as directory:
            move = str(Path(directory, "fixture.gd5move"))
            tournament_files.export_move_file(client, move, "fixture-key")
            with patch.object(tournament_files, "run_with_progress", synchronous_progress):
                result = tournament_files.load_move_files(context, [move], {"A": "fixture-key"})
        self.assertEqual(result["rejected"], 1)
        self.assertIn("requires a factory", result["rejections"][0]["reason"])
        unit["order"] = {"type": "REPAIR", "turns_left": 2, "refund": {"cost_materials": 10}}
        result = unit_actions.prepare_action(context, "A", province, unit, order)
        self.assertEqual(result.order, unit["order"])
        self.assertFalse(result.changed)

    def test_tactical_division_repairs_cost_nothing_for_any_country(self):
        context = game()
        province = context.world.map_data[1]
        unit = province["units"][0]
        self.assertGreater(unit_actions.repair_costs(context, unit)["cost_materials"], 0)
        context.session.tactical_mode = True
        context.session.player_unit = unit
        before = copy.deepcopy(context.world.nation_data)
        result = unit_actions.prepare_action(context, "A", province, unit, {"type": "REPAIR"})
        self.assertEqual(set(result.cost.values()), {0})
        unit_actions.apply_action(context, "A", province, unit, {"type": "REPAIR"})
        self.assertEqual(unit["order"]["type"], "REPAIR")
        self.assertEqual(context.world.nation_data, before)
        unit_actions.cancel_action(context, "A", province, unit)
        self.assertEqual(context.world.nation_data, before)

    def test_local_tournament_and_realtime_apply_the_same_choices(self):
        local, realtime, tournament = game(), game(), game()
        province = local.world.map_data[1]
        unit_actions.apply_action(local, "A", province, province["units"][0], {"type": "REPAIR"})
        commands = collect_map_commands(local, "A")
        apply_drafts(PlayerActions(realtime), {"A": commands})
        with tempfile.TemporaryDirectory() as directory:
            move = str(Path(directory, "fixture.gd5move"))
            tournament_files.export_move_file(local, move, "fixture-key")
            with patch.object(tournament_files, "run_with_progress", synchronous_progress):
                for _ in range(2):
                    summary = tournament_files.load_move_files(tournament, [move], {"A": "fixture-key"})
                    self.assertEqual(summary["loaded"], 1, summary)
        for other in (realtime, tournament):
            for key in ("materials", "manpower", "fuel"):
                self.assertEqual(other.world.nation_data["A"][key], local.world.nation_data["A"][key])
            self.assertEqual(other.world.map_data[1]["units"][0]["order"], local.world.map_data[1]["units"][0]["order"])

    def test_puppet_division_repair_and_name_travel_through_both_multiplayer_modes(self):
        local, realtime, tournament = game(), game(), game()
        for context in (local, realtime, tournament):
            context.world.nation_data["A"]["puppets"] = ["B"]
            context.world.nation_data["B"].update(master="A", puppet_type=c.PUPPET_TYPE_INTEGRATED)
            context.world.map_data[1]["units"][0].update(owner="B", puppet_commander="A")

        province = local.world.map_data[1]
        unit = province["units"][0]
        unit_actions.apply_action(local, "A", province, unit, {"type": "REPAIR"})
        unit["custom_name"] = "First Division"
        commands = collect_map_commands(local, "A")
        order = next(command for command in commands if command["type"] == "unit_order")
        driver = MapRealtimeDriver(realtime)
        for country, draft in (("B", order), ("A", dict(order, custom_name=[])),
                               ("A", dict(order, unit_id="missing"))):
            with self.subTest(country=country, draft=draft), self.assertRaises(PlayerActionError):
                driver.validate_draft(country, [draft])
        apply_drafts(driver, {"A": commands})
        with tempfile.TemporaryDirectory() as directory:
            move = str(Path(directory, "fixture.gd5move"))
            tournament_files.export_move_file(local, move, "fixture-key")
            with patch.object(tournament_files, "run_with_progress", synchronous_progress):
                result = tournament_files.load_move_files(tournament, [move], {"A": "fixture-key"})
                self.assertEqual(result["loaded"], 1, result)

        for context in (local, realtime, tournament):
            with self.subTest(context=context):
                countries = context.world.nation_data
                repaired = context.world.map_data[1]["units"][0]
                self.assertEqual(countries["A"]["materials"], 80)
                self.assertEqual(countries["B"]["materials"], 100)
                self.assertEqual(repaired["custom_name"], "First Division")
                self.assertEqual(repaired["order"]["type"], "REPAIR")
                movement_processor.process_unit_maintenance_orders(context)
                self.assertEqual(repaired["health"], repaired["max_health"])
                self.assertEqual(repaired["owner"], "B")

    def test_invalid_complete_draft_and_combined_budget_leave_state_unchanged(self):
        context = game()
        context.world.nation_data["A"]["materials"] = 50
        commands = [{"type": "unit_order", "province_id": 1, "unit_id": "fixture-unit",
                     "order": {"type": "REPAIR"}},
                    {"type": "province_queue", "province_id": 1, "queue": "unit_queue",
                     "items": [{"unit_type": "Fixture"}]}]
        before = copy.deepcopy((context.world.map_data, context.world.nation_data))
        with self.assertRaises(ValueError):
            apply_drafts(PlayerActions(context), {"A": commands})
        self.assertEqual((context.world.map_data, context.world.nation_data), before)
        with self.assertRaises(ValueError):
            MapRealtimeDriver(context).validate_draft("B", commands[:1])
        self.assertEqual((context.world.map_data, context.world.nation_data), before)

    def test_cancelling_an_unsent_request_does_not_require_current_legality(self):
        from map_logic.diplomacy import diplomacy_processor
        context = game()
        queries.set_country_faction(context.world.nation_data, "A", "Pact")
        queries.set_faction_leadership(context.world.nation_data, "A", True)
        diplomacy_processor.toggle_diplomacy_action(context, "A", "B", "FACTION_INVITE")
        queries.set_faction_leadership(context.world.nation_data, "A", False)
        self.assertFalse(availability(context, "A", "B", "FACTION_INVITE").allowed)
        diplomacy_processor.toggle_diplomacy_action(context, "A", "B", "FACTION_INVITE")
        self.assertNotIn("B", context.world.nation_data["A"]["pending_diplomacy"])

    def test_queue_refund_can_pay_for_repair_before_domain_application(self):
        context = game()
        context.world.nation_data["A"]["materials"] = 0
        context.world.map_data[1]["unit_queue"] = [{"unit_type": "Fixture", "turns_remaining": 2,
                                              "refund": {"cost_materials": 20}}]
        commands = [{"type": "unit_order", "province_id": 1, "unit_id": "fixture-unit",
                     "order": {"type": "REPAIR"}},
                    {"type": "province_queue", "province_id": 1, "queue": "unit_queue", "items": []}]
        for _ in range(2):
            apply_drafts(PlayerActions(context), {"A": commands})
            self.assertEqual(context.world.nation_data["A"]["materials"], 0)
            self.assertEqual(context.world.map_data[1]["unit_queue"], [])
            self.assertEqual(context.world.map_data[1]["units"][0]["order"]["type"], "REPAIR")

    def test_complete_drafts_preserve_repeat_and_cancel_volunteer_reservations(self):
        from map_logic.diplomacy import diplomacy_lifecycle, volunteers
        local, host = game(), game()
        for context in (local, host):
            context.world.nation_data["B"]["at_war_with"] = ["C"]
            context.world.nation_data["C"]["at_war_with"] = ["B"]
            context.world.nation_data["A"]["armies"] = [{"id": "fixture-army", "name": "Fixture army",
                                                       "unit_ids": ["fixture-unit"]}]
            queries.normalize_armies(context.world.nation_data, context.world.map_data)
        unit = host.world.map_data[1]["units"][0]
        diplomacy_lifecycle.put_request(local.world.nation_data, "A", "B", volunteers.ACTION)
        _, error = volunteers.create_offer(local, "A", "B", [(local.world.map_data[1], local.world.map_data[1]["units"][0])])
        self.assertFalse(error)
        commands = collect_map_commands(local, "A")
        for _ in range(2):
            apply_drafts(PlayerActions(host), {"A": commands})
            queries.normalize_armies(host.world.nation_data, host.world.map_data)
            mission = volunteers.missions(host.world.nation_data, "A")["B"]
            self.assertIs(mission["held_units"][0]["unit"], unit)
            self.assertEqual(host.world.nation_data["A"]["armies"][0]["unit_ids"], [unit["unit_id"]])
            self.assertNotIn(unit, host.world.map_data[1]["units"])
        cancelled = copy.deepcopy(host)
        volunteers.cancel_offer(cancelled, "A", "B")
        apply_drafts(PlayerActions(host), {"A": collect_map_commands(cancelled, "A")})
        self.assertIn(unit, host.world.map_data[1]["units"])
        self.assertEqual(volunteers.missions(host.world.nation_data, "A"), {})

    def test_shared_diplomacy_checks_subject_control_and_self_targeted_actions(self):
        context = game()
        command = {"type": "country_diplomacy", "pending": {"B": {"action": "ANNEX_PUPPET"}}}
        before = copy.deepcopy(context.world.nation_data)
        with self.assertRaises(ValueError):
            apply_drafts(PlayerActions(context), {"A": [command]})
        self.assertEqual(context.world.nation_data, before)
        queries.set_country_faction(context.world.nation_data, "A", "Pact")
        queries.set_country_faction(context.world.nation_data, "B", "Pact")
        queries.set_faction_leadership(context.world.nation_data, "A", True)
        command["pending"] = {"A": {"action": "DISBAND_FACTION"}}
        self.assertEqual(PlayerActions(context).validate_draft("A", [command])[0]["pending"]["A"]["action"],
                         "DISBAND_FACTION")
