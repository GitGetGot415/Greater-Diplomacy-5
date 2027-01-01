"""Check last-turn reports, private snapshots, read status, and map controls."""
import asyncio
import copy
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pygame
import data.constants as c
from data import queries
from data.migrations import conversions
from data.multiplayer.tournament import files as tournament_files
from data.multiplayer.realtime.session import apply_authoritative_snapshot, collect_map_commands
from map_logic.system32 import combat_processor, combat_rules, unit_events, turn_processor
from map_logic.system32.time_handler import TimeHandler
from tests import app_harness
from tests import test_tournament_moves as tournament_tests
from tests.stub_map_screen import map_double
from tests.tournament_fixtures import fast_tournament_crypto

from tests.combat_fixtures import install_neutral_territory
from data.session_state import LOCAL_PLAY, MAP_EDITOR

# Territory damage is a politics rule; these tests measure combat mechanics.
install_neutral_territory(globals())


def fixture():
    provinces = {pid: {"id": pid, "json_key": str(pid), "owner": owner, "terrain": "Plains",
        "units": [], "neighbors": [], "resources": {}, "buildings": [], "cores": [],
        "unit_queue": [], "building_queue": [], "orders": [], "center": (pid * 10, 10)}
        for pid, owner in ((1, "A"), (2, "B"))}
    countries = {owner: {"name": owner, "is_playable": True, "research": {},
        "at_war_with": [enemy]} for owner, enemy in (("A", "B"), ("B", "A"))}
    return map_double(map_data={str(pid): province for pid, province in provinces.items()},
        id_to_province=provinces, nation_data=countries, scenario_settings={"fog_of_war": False},
        player_country="A", tactical_mode=False, player_unit=None, mode=LOCAL_PLAY,
        time_manager=SimpleNamespace(total_turns=1, day=1, month_index=0, year=1939),
        unit_event_log={"turn": 1, "events": []}, unit_event_read_turns={},
        loop_map=False, active_players=["A", "B"], current_player_index=0,
        script_variables=[], default_research=None, viewing_ai_moves=True, ai_is_thinking=False)


def unit(game, owner, pid=1, health=10, attack=6, name="Test division"):
    # Artificial stats isolate report arithmetic from content tuning.
    result = {"owner": owner, "type": "Infantry", "custom_name": name, "health": health,
              "max_health": health, "attack": attack, "defense": 0,
              "order": {"type": "MOVE", "path": []}}
    game.world.id_to_province[pid]["units"].append(result)
    return result


def row(owner="A", unit_id="gone", event="DESTROYED"):
    return {"owner": owner, "unit_id": unit_id, "unit_name": "Lost division", "tile_id": 1,
            "event": event, "amount": 0, "details": "Ground combat"}


class UnitEventRulesTests(unittest.TestCase):
    def setUp(self):
        from tests.air_fixtures import install_air_fixture
        install_air_fixture(self)

    def test_combat_preserves_execution_and_reports_capped_losses_and_sources(self):
        game = fixture()
        victim = unit(game, "A", health=2)
        unit(game, "B", attack=100, name="Enemy division")
        baseline = copy.deepcopy(game)
        combat_processor.process_combat(baseline)
        with unit_events.record_turn(game):
            unit_events.run_step(game, "Ground combat", combat_processor.process_combat)
        actual = copy.deepcopy(game.world.map_data)
        for province in actual.values():
            for item in province["units"]:
                item.pop("unit_id", None)
        self.assertEqual(actual, baseline.world.map_data)
        events = game.world.unit_event_log["events"]
        received = [entry for entry in events if entry["owner"] == "A" and entry["event"] == "DAMAGE_RECEIVED"]
        self.assertEqual(sum(entry["amount"] for entry in received), 2)
        self.assertTrue(all(entry["tile_id"] == 1 and "Enemy division" in entry["details"] for entry in received))
        self.assertTrue(any(entry["unit_id"] == victim["unit_id"] and entry["event"] == "DESTROYED" for entry in events))
        self.assertEqual(sum(entry["amount"] for entry in events if entry["owner"] == "B" and entry["event"] == "DAMAGE_DEALT"), 2)

    def test_pooled_damage_credit_uses_the_shared_source_contributions(self):
        game = fixture()
        victim = unit(game, "A")
        first = unit(game, "B", attack=4)
        second = unit(game, "B", attack=8)
        shots = combat_rules.damage_shots([first, second], [victim], nation_data=game.world.nation_data, with_sources=True)
        with unit_events.record_turn(game):
            for targets, attack, sources in shots:
                combat_processor.apply_group_damage(attack, targets, sources=sources, tile=1)
        entries = game.world.unit_event_log["events"]
        received = sum(entry["amount"] for entry in entries if entry["event"] == "DAMAGE_RECEIVED")
        credits = {entry["unit_id"]: entry["amount"] for entry in entries if entry["event"] == "DAMAGE_DEALT"}
        weights = dict((source["unit_id"], weight) for source, weight in shots[0][2])
        self.assertAlmostEqual(sum(credits.values()), received)
        for identity, weight in weights.items():
            self.assertAlmostEqual(credits[identity], received * weight / sum(weights.values()))

    def test_state_changes_and_casualties_survive_removal(self):
        game = fixture()
        moving = unit(game, "A")
        repaired = unit(game, "A", health=3)
        disbanded = unit(game, "A")
        with unit_events.record_turn(game):
            def move(_game):
                game.world.id_to_province[1]["units"].remove(moving)
                game.world.id_to_province[2]["units"].append(moving)
            unit_events.run_step(game, "Movement", move)
            unit_events.run_step(game, "Repairs", lambda _game: repaired.update(health=7))
            unit_events.run_step(game, "Disbanding", lambda _game: game.world.id_to_province[1]["units"].remove(disbanded))
            unit_events.run_step(game, "Deployments", lambda _game: unit(game, "A"))
            unit_events.run_step(game, "Upgrades", lambda _game: moving.update(type="Test upgrade"))
        entries = game.world.unit_event_log["events"]
        self.assertEqual({entry["event"] for entry in entries}, {"MOVED", "REPAIRED", "DISBANDED", "DEPLOYED", "UPGRADED"})
        self.assertEqual(next(entry["tile_id"] for entry in entries if entry["event"] == "MOVED"), 2)
        self.assertEqual(next(entry["amount"] for entry in entries if entry["event"] == "REPAIRED"), 4)
        self.assertTrue(all(entry["unit_id"] for entry in entries))

    def test_forecasts_and_combat_outside_resolution_do_not_write_reports(self):
        game = fixture()
        target = unit(game, "A")
        original = copy.deepcopy(game.world.unit_event_log)
        combat_processor.apply_group_damage(1, [target])
        self.assertEqual(game.world.unit_event_log, original)
        with unit_events.record_turn(game):
            combat_processor.apply_group_damage(2, [copy.deepcopy(target)])
        self.assertEqual(game.world.unit_event_log["events"], [])

    def test_new_turn_replaces_events_and_clears_old_read_preferences(self):
        game = fixture()
        game.world.unit_event_log["events"] = [row()]
        unit_events.mark_read(game)
        unit_events.set_event_filter(game, "DESTROYED")
        game.world.time_manager.total_turns += 1
        with unit_events.record_turn(game):
            pass
        self.assertEqual(game.world.unit_event_log, {"turn": 2, "events": []})
        self.assertEqual(game.session.unit_event_read_turns, {})
        self.assertIsNone(unit_events.event_filter_for(game))

    def test_failed_resolution_does_not_publish_partial_events(self):
        game = fixture()
        target = unit(game, "A")
        unit_events.set_event_filter(game, "DESTROYED")
        with self.assertRaises(RuntimeError), unit_events.record_turn(game):
            combat_processor.apply_group_damage(2, [target])
            raise RuntimeError("Interrupted resolution")
        self.assertEqual(game.world.unit_event_log["events"], [])
        self.assertEqual(unit_events.event_filter_for(game), "DESTROYED")
        combat_processor.apply_group_damage(2, [target])
        self.assertEqual(game.world.unit_event_log["events"], [])

    def test_fogged_attacker_name_is_revealed_and_location_is_private(self):
        game = fixture()
        game.world.scenario_settings["fog_of_war"] = True
        target = unit(game, "A")
        source = unit(game, "B", pid=2, name="Secret weapon")
        with unit_events.record_turn(game):
            combat_processor.apply_group_damage(1, [target], sources=[(source, 1)], tile=1)
        projected = queries.player_snapshot_projection(game, queries.build_save_dict(game), "A")
        self.assertEqual(len(projected["unit_event_log"]["events"]), 1)
        self.assertIn("Secret weapon (province ???)", json.dumps(projected["unit_event_log"]))
        self.assertNotIn("province 2", json.dumps(projected["unit_event_log"]))
        parts = projected["unit_event_log"]["events"][0]["detail_parts"]
        self.assertEqual([part["owner"] for part in parts if "owner" in part], ["B"])
        loaded = fixture()
        unit_events.restore(loaded, json.loads(json.dumps(projected)))
        self.assertEqual(loaded.world.unit_event_log, projected["unit_event_log"])
        loaded.refresh_all_maps = lambda: unit_events.refresh_presentation(loaded)
        apply_authoritative_snapshot(loaded, projected)
        self.assertEqual(loaded.world.unit_event_log, projected["unit_event_log"])

    def test_detail_flags_use_recorded_owners_even_with_duplicate_names_and_removed_units(self):
        game = fixture()
        victim = unit(game, "A", name="Same name")
        first = unit(game, "B", name="Same name")
        second = unit(game, "A", name="Same name")
        with unit_events.record_turn(game):
            combat_processor.apply_group_damage(2, [victim], sources=[(first, 1), (second, 1)], tile=1)
        received = next(entry for entry in game.world.unit_event_log["events"] if entry["event"] == "DAMAGE_RECEIVED")
        self.assertEqual([part["owner"] for part in received["detail_parts"] if "owner" in part], ["B", "A"])
        self.assertEqual("".join(part["text"] for part in received["detail_parts"]), received["details"])
        game.world.id_to_province[1]["units"].clear()
        self.assertEqual(unit_events.entries_for(game)[0]["detail_parts"], received["detail_parts"])

    def test_grounded_air_loss_has_sources_and_destroyed_entry(self):
        game = fixture()
        plane = unit(game, "A")
        plane["type"] = "Monoplane Bomber I"
        unit(game, "B", name="Ground attacker")
        with unit_events.record_turn(game):
            unit_events.run_step(game, "Ground combat", combat_processor.process_combat)
        entries = [entry for entry in game.world.unit_event_log["events"] if entry["owner"] == "A"]
        self.assertEqual({entry["event"] for entry in entries}, {"DAMAGE_RECEIVED", "DESTROYED"})
        self.assertTrue(any("Ground attacker" in entry["details"] for entry in entries))

    def test_tactical_sources_use_the_selected_divisions_visibility(self):
        game = fixture()
        game.world.scenario_settings["fog_of_war"] = True
        game.session.tactical_mode = True
        game.session.player_unit = unit(game, "A")
        source = unit(game, "B", pid=2, name="Hidden source")
        with patch.object(queries, "get_visible_provinces", return_value=({1}, set())) as visibility:
            with unit_events.record_turn(game):
                combat_processor.apply_group_damage(1, [game.session.player_unit], sources=[(source, 1)], tile=1)
        view = visibility.call_args_list[0].args[0]
        self.assertTrue(view.session.tactical_mode)
        self.assertIs(view.session.player_unit, game.session.player_unit)
        self.assertIn("Hidden source (province ???)", unit_events.entries_for(game)[0]["details"])
        self.assertNotIn("province 2", json.dumps(unit_events.entries_for(game)))

    def test_visible_attacker_positions_and_hidden_unit_positions_follow_shared_visibility(self):
        for fog, visible, unit_visible, expected in (
                (True, {1, 2}, True, "2"), (True, {1}, True, "???"),
                (False, {1}, True, "2"), (False, {1, 2}, False, "???")):
            with self.subTest(fog=fog, visible=visible, unit_visible=unit_visible):
                game = fixture()
                game.world.scenario_settings["fog_of_war"] = fog
                victim = unit(game, "A")
                attacker = unit(game, "B", pid=2, name="Attacker")
                with patch.object(queries, "get_visible_provinces", return_value=(visible, set())), \
                        patch.object(queries, "is_unit_visible_to", return_value=unit_visible):
                    with unit_events.record_turn(game):
                        combat_processor.apply_group_damage(1, [victim], sources=[(attacker, 1)], tile=1)
                entry = unit_events.entries_for(game)[0]
                self.assertIn(f"Attacker (province {expected})", entry["details"])
                self.assertEqual(entry["tile_id"], 1)

    def test_hidden_targets_are_identified_in_damage_dealt_reports_without_their_positions(self):
        game = fixture()
        game.world.scenario_settings["fog_of_war"] = True
        victim = unit(game, "A", name="Hidden target")
        attacker = unit(game, "B", pid=2)
        with patch.object(queries, "get_visible_provinces", return_value=({2}, set())):
            with unit_events.record_turn(game):
                combat_processor.apply_group_damage(1, [victim], sources=[(attacker, 1)], tile=1)
        game.session.player_country = "B"
        entry = unit_events.entries_for(game)[0]
        self.assertEqual(entry["event"], "DAMAGE_DEALT")
        self.assertIn("Hidden target (province ???)", entry["details"])
        self.assertNotIn("Unknown unit", json.dumps(game.world.unit_event_log))
        self.assertEqual([part["owner"] for part in entry["detail_parts"] if "owner" in part], ["A"])
        projected = queries.player_snapshot_projection(game, queries.build_save_dict(game), "B")
        self.assertIn("Hidden target (province ???)", json.dumps(projected["unit_event_log"]))
        self.assertNotIn("province 1", json.dumps(projected["unit_event_log"]))

    def test_air_strikes_record_incident_tile_and_expended_weapon(self):
        from tests.air_fixtures import tile, wing, world
        from map_logic.system32 import air_processor
        game = world()
        game.session.mode = LOCAL_PLAY
        base = tile(game, 1, 8)
        target = tile(game, 2, 25, owner="B")
        missile = wing(base, "V2 Rocket I", order={"type": "AIR_ATTACK", "target_id": target["id"]})
        wing(target, "Infantry", owner="B")
        with unit_events.record_turn(game):
            unit_events.run_step(game, "Air missions", air_processor.process_air_orders)
        entries = game.world.unit_event_log["events"]
        dealt = [entry for entry in entries if entry["unit_id"] == missile["unit_id"] and entry["event"] == "DAMAGE_DEALT"]
        self.assertTrue(dealt)
        self.assertTrue(all(entry["tile_id"] == target["id"] for entry in dealt))
        self.assertTrue(any(entry["unit_id"] == missile["unit_id"] and entry["event"] == "EXPENDED" for entry in entries))

    def air_report_fixture(self):
        from tests.air_fixtures import tile, wing, world
        game = world()
        game.session.mode = LOCAL_PLAY
        game.world.scenario_settings["fog_of_war"] = False
        base = tile(game, 1, 8)
        target = tile(game, 2, 25, owner="B")
        patrol_base = tile(game, 3, 40, owner="B")
        attacker = wing(base, "Monoplane Bomber I", order={"type": "AIR_ATTACK", "target_id": target["id"]})
        patrol = wing(patrol_base, "Monoplane Fighter I", owner="B", order={"type": "AIR_PATROL"})
        garrison = wing(target, "Infantry", owner="B")
        # Artificial combat stats keep both exchanges independent of unit tuning.
        for participant in (attacker, patrol, garrison):
            participant.update(health=10000, max_health=10000, attack=100, defense=0)
        return game, attacker, patrol, garrison, target

    def test_interception_and_strikes_have_distinct_details_and_survive_projection(self):
        from map_logic.system32 import air_processor
        game, attacker, patrol, garrison, target = self.air_report_fixture()
        with unit_events.record_turn(game):
            unit_events.run_step(game, "Air missions", air_processor.process_air_orders)
        entries = game.world.unit_event_log["events"]
        interceptions = [entry for entry in entries if entry["details"].startswith("Interception:")]
        strikes = [entry for entry in entries if entry["details"].startswith("Air missions:")]
        self.assertEqual({entry["unit_id"] for entry in interceptions},
                         {attacker["unit_id"], patrol["unit_id"]})
        self.assertEqual({entry["unit_id"] for entry in strikes},
                         {attacker["unit_id"], garrison["unit_id"]})
        for exchange in (interceptions, strikes):
            self.assertEqual({entry["event"] for entry in exchange}, {"DAMAGE_DEALT", "DAMAGE_RECEIVED"})
            self.assertTrue(all(entry["tile_id"] == target["id"] for entry in exchange))
            self.assertTrue(all("".join(part["text"] for part in entry["detail_parts"]) == entry["details"]
                                for entry in exchange))
        snapshot = json.loads(json.dumps(queries.build_save_dict(game, include_provinces=False)))
        loaded = fixture()
        loaded.world.time_manager.total_turns = game.world.time_manager.total_turns
        unit_events.restore(loaded, snapshot)
        self.assertEqual(loaded.world.unit_event_log, game.world.unit_event_log)
        projected = queries.player_snapshot_projection(game, snapshot, "A")
        self.assertEqual(projected["unit_event_log"]["events"],
                         [entry for entry in entries if entry["owner"] == "A"])

    def test_large_air_stack_reports_credit_reduced_damage_to_every_aircraft(self):
        from tests.air_fixtures import wing
        from map_logic.system32 import air_processor
        game, attacker, patrol, garrison, target = self.air_report_fixture()
        base = game.world.id_to_province[1]
        game.world.id_to_province[3]["units"].remove(patrol)
        wings = [attacker] + [wing(base, attacker["type"], order=attacker["order"])
                             for _ in range(c.COMBAT_WIDTH * 2 - 1)]
        for index, unit in enumerate(wings):
            unit.update(attack=10 * (index + 1), health=100000, max_health=100000, defense=0)
        garrison.update(attack=0, health=100000, max_health=100000, defense=17)
        reduced_attack = sum(unit["attack"] for unit in wings) * queries.air_stack_attack_efficiency(len(wings))
        with unit_events.record_turn(game):
            unit_events.run_step(game, "Air missions", air_processor.process_air_orders)
        dealt = [entry for entry in game.world.unit_event_log["events"] if entry["event"] == "DAMAGE_DEALT"]
        self.assertEqual({entry["unit_id"] for entry in dealt}, {unit["unit_id"] for unit in wings})
        self.assertAlmostEqual(sum(entry["amount"] for entry in dealt), reduced_attack - garrison["defense"])
        for unit in wings:
            entry = next(entry for entry in dealt if entry["unit_id"] == unit["unit_id"])
            expected = (reduced_attack - garrison["defense"]) * unit["attack"] / sum(wing["attack"] for wing in wings)
            self.assertAlmostEqual(entry["amount"], expected)
            self.assertEqual(entry["tile_id"], target["id"])

    def test_air_destruction_retains_the_phase_of_the_fatal_exchange(self):
        from map_logic.system32 import air_processor
        for casualty, expected_phase in (("attacker", "Interception"),
                                         ("patrol", "Interception"),
                                         ("garrison", "Air missions")):
            with self.subTest(casualty=casualty):
                game, attacker, patrol, garrison, target = self.air_report_fixture()
                lost = {"attacker": attacker, "patrol": patrol, "garrison": garrison}[casualty]
                lost["health"] = 1
                with unit_events.record_turn(game):
                    unit_events.run_step(game, "Air missions", air_processor.process_air_orders)
                losses = [entry for entry in game.world.unit_event_log["events"]
                          if entry["unit_id"] == lost["unit_id"] and entry["event"] == "DESTROYED"]
                self.assertEqual(len(losses), 1)
                self.assertEqual(losses[0]["details"], expected_phase)
                self.assertEqual(losses[0]["tile_id"], target["id"])

    def test_authoritative_resolver_records_and_replaces_each_turn(self):
        game = fixture()
        game.world.time_manager = TimeHandler(start_year=1939)
        game.world.history = {}
        game.session.progress["multi_turns"].total = 0
        victim = unit(game, "A", health=2)
        unit(game, "B", attack=100)
        with ExitStack() as stack:
            stack.enter_context(patch.object(c, "RECORD_HISTORY", False))
            stack.enter_context(patch.object(queries, "get_live_unit_upkeep", return_value=dict.fromkeys(c.ECON_RESOURCE_KEYS, 0)))
            stack.enter_context(patch.object(turn_processor.politics, "tick"))
            stack.enter_context(patch.object(turn_processor.economy_processor, "process_economy"))
            stack.enter_context(patch.object(turn_processor.research_processor, "process_national_research"))
            asyncio.run(turn_processor.resolve_turn_logic(game))
            self.assertTrue(any(entry["unit_id"] == victim["unit_id"] for entry in game.world.unit_event_log["events"]))
            self.assertEqual(game.world.unit_event_log["turn"], game.world.time_manager.total_turns)
            asyncio.run(turn_processor.resolve_turn_logic(game))
        self.assertEqual(game.world.unit_event_log["events"], [])

    def test_air_strike_reveals_attacker_without_revealing_hidden_base(self):
        from tests.air_fixtures import tile, wing, world
        from map_logic.system32 import air_processor
        game = world()
        game.session.mode = LOCAL_PLAY
        game.session.player_country = "B"
        game.world.scenario_settings["fog_of_war"] = True
        base = tile(game, 1, 8)
        target = tile(game, 2, 25, owner="B")
        attacker = wing(base, "Monoplane Bomber I", order={"type": "AIR_ATTACK", "target_id": target["id"]})
        wing(target, "Infantry", owner="B")
        with patch.object(queries, "get_visible_provinces", return_value=({target["id"]}, set())):
            with unit_events.record_turn(game):
                unit_events.run_step(game, "Air missions", air_processor.process_air_orders)
        received = next(entry for entry in unit_events.entries_for(game) if entry["event"] == "DAMAGE_RECEIVED")
        self.assertIn(f"{unit_events.unit_name(attacker)} (province ???)", received["details"])
        self.assertNotIn(f"tile {base['id']}", json.dumps(received))
        self.assertEqual(received["tile_id"], target["id"])
        self.assertEqual([part["owner"] for part in received["detail_parts"] if "owner" in part], [attacker["owner"]])


@fast_tournament_crypto()
class UnitEventPersistenceTests(unittest.TestCase):
    def test_mark_unread_preserves_other_players_and_survives_save_and_broadcast(self):
        game = fixture()
        game.world.unit_event_log["events"] = [row(), row("B")]
        game.session.unit_event_read_turns = {"A": 1, "B": 1}
        authoritative = queries.build_save_dict(game)
        before = copy.deepcopy(game.world.unit_event_log)
        unit_events.mark_unread(game)
        self.assertEqual(game._unit_event_unread, 1)
        self.assertEqual(game.session.unit_event_read_turns, {"B": 1})
        self.assertEqual(game.world.unit_event_log, before)
        loaded = fixture()
        unit_events.restore(loaded, json.loads(json.dumps(queries.build_save_dict(game))))
        unit_events.refresh_presentation(loaded)
        self.assertEqual(loaded._unit_event_unread, 1)
        self.assertEqual(loaded.session.unit_event_read_turns, {"B": 1})
        game.refresh_all_maps = lambda: unit_events.refresh_presentation(game)
        apply_authoritative_snapshot(game, authoritative)
        self.assertEqual(game._unit_event_unread, 1)
        self.assertEqual(game.session.unit_event_read_turns, {"B": 1})

    def test_json_round_trip_and_legacy_defaults(self):
        game = fixture()
        entry = row()
        entry["detail_parts"] = [{"text": entry["details"], "owner": "B"}]
        game.world.unit_event_log["events"] = [entry]
        unit_events.mark_read(game)
        snapshot = json.loads(json.dumps(queries.build_save_dict(game, include_provinces=False)))
        loaded = fixture()
        unit_events.restore(loaded, snapshot)
        self.assertEqual(loaded.world.unit_event_log, game.world.unit_event_log)
        unit_events.refresh_presentation(loaded)
        self.assertEqual(loaded._unit_event_unread, 0)
        unit_events.restore(loaded, {})
        self.assertEqual(loaded.world.unit_event_log["events"], [])
        self.assertEqual(loaded.session.unit_event_read_turns, {})

    def test_legacy_details_and_malformed_optional_parts_keep_the_original_text(self):
        game = fixture()
        entry = row()
        for parts in (None, [], [None], [{"text": entry["details"], "owner": []}],
                      [{"text": "Different text", "owner": "B"}]):
            with self.subTest(parts=parts):
                unit_events.restore(game, {"unit_event_log": {"turn": 1, "events": [entry | {"detail_parts": parts}]}})
                self.assertEqual(game.world.unit_event_log["events"], [entry])

    def test_an_older_report_still_shows_the_ai_its_hidden_raiders(self):
        game = fixture()
        parts = [{"text": "Interception: "}, {"text": "Bomber at tile 9 (tile ???)", "owner": "B"}]
        entry = row(event="DAMAGE_RECEIVED") | {"details": "".join(part["text"] for part in parts), "detail_parts": parts}
        saved = {"unit_event_log": {"turn": 1, "events": [entry, row(event="MOVED") | {"details": "Movement: from tile 12"}]}}
        conversions.convert_save(saved, {})
        current = copy.deepcopy(saved)
        conversions.convert_save(current, {})
        self.assertEqual(current["unit_event_log"], saved["unit_event_log"])
        unit_events.restore(game, saved)
        # The name of the unit keeps its own words.
        self.assertEqual(unit_events.hidden_raiders(game), {"A": {1: {("B", "Bomber at tile 9")}}})
        self.assertEqual(game.world.unit_event_log["events"][1]["details"], "Movement: from province 12")
        for report in (None, [], {"events": None}, {"events": [None, {"details": 3, "detail_parts": [None, {"text": []}]}]}):
            with self.subTest(report=report):
                conversions.convert_save({"unit_event_log": report}, {})

    def test_stale_and_malformed_reports_are_discarded(self):
        game = fixture()
        bad_rows = [None, {}, row() | {"event": []}, row() | {"amount": float("nan")},
                    row() | {"amount": -1}, row() | {"tile_id": "1"}, row() | {"owner": []}]
        for value in (None, [], {"turn": 0, "events": [row()]}, {"turn": 1, "events": bad_rows}):
            with self.subTest(value=value):
                unit_events.restore(game, {"unit_event_log": value, "unit_event_read_turns": []})
                self.assertEqual(game.world.unit_event_log["events"], [])

    def test_player_projection_and_tournament_spectator_do_not_leak_other_reports(self):
        game = fixture()
        game.world.unit_event_log["events"] = [row(), row("B")]
        for entry in game.world.unit_event_log["events"]:
            entry["detail_parts"] = [{"text": entry["details"], "owner": entry["owner"]}]
        game.session.unit_event_read_turns = {"A": 1, "B": 1}
        saved = queries.build_save_dict(game)
        for viewer in ("A", "B", c.TOURNAMENT_SPECTATOR):
            projected = queries.player_snapshot_projection(game, saved, viewer)
            self.assertTrue(all(entry["owner"] == viewer for entry in projected["unit_event_log"]["events"]))
            self.assertLessEqual(set(projected["unit_event_read_turns"]), {viewer})
            self.assertTrue(all(entry["detail_parts"] == [{"text": entry["details"], "owner": viewer}]
                                for entry in projected["unit_event_log"]["events"]))
        spectator = tournament_files.build_tournament_spectator_save(game, saved)
        self.assertEqual(spectator["unit_event_log"]["events"], [])
        self.assertEqual(spectator["unit_event_read_turns"], {})
        self.assertEqual(len(saved["unit_event_log"]["events"]), 2)

    def test_realtime_broadcast_keeps_local_reads_until_the_next_turn(self):
        game = fixture()
        game.refresh_all_maps = lambda: unit_events.refresh_presentation(game)
        game.world.unit_event_log["events"] = [row()]
        game.world.unit_event_log["events"][0]["detail_parts"] = [{"text": "Ground combat", "owner": "B"}]
        snapshot = queries.build_save_dict(game)
        unit_events.mark_read(game)
        unit_events.set_event_filter(game, "DESTROYED")
        apply_authoritative_snapshot(game, snapshot)
        self.assertEqual(game._unit_event_unread, 0)
        self.assertEqual(game.world.unit_event_log["events"][0]["detail_parts"], snapshot["unit_event_log"]["events"][0]["detail_parts"])
        self.assertEqual(unit_events.event_filter_for(game), "DESTROYED")
        snapshot["date"]["total_turns"] += 1
        snapshot["unit_event_log"]["turn"] += 1
        apply_authoritative_snapshot(game, snapshot)
        self.assertEqual(game._unit_event_unread, 1)
        self.assertEqual(game.session.unit_event_read_turns, {})
        self.assertIsNone(unit_events.event_filter_for(game))

    def test_reports_and_reads_are_not_realtime_commands(self):
        game = fixture()
        game.world.unit_event_log["events"] = [row()]
        before = collect_map_commands(game, "A")
        unit_events.mark_read(game)
        unit_events.set_event_filter(game, "DESTROYED")
        self.assertEqual(collect_map_commands(game, "A"), before)
        self.assertNotIn("unit_event_filter", queries.build_save_dict(game))

    def test_tournament_move_cannot_replace_host_reports(self):
        helper = tournament_tests.TournamentMoveTests()
        host = tournament_tests.Host()
        host.world.unit_event_log = {"turn": host.world.time_manager.total_turns, "events": [row("Leader")]}
        host.session.unit_event_read_turns = {}
        before = copy.deepcopy(host.world.unit_event_log)
        forged = helper.player_data(host, unit_event_log={"turn": 4, "events": [row("Member")]},
                                    unit_event_read_turns={"Member": 4})
        with tempfile.TemporaryDirectory() as temporary:
            path = helper.write_move(temporary, "forged.gd5move", "Leader", forged)
            self.assertEqual(helper.import_moves(host, [path])["loaded"], 1)
        self.assertEqual(host.world.unit_event_log, before)
        self.assertEqual(host.session.unit_event_read_turns, {})


class UnitEventViewTests(unittest.TestCase):
    def test_hotseat_tactical_spectator_and_editor_views(self):
        game = fixture()
        game.world.unit_event_log["events"] = [row(unit_id="mine"), row(unit_id="other"), row("B")]
        unit_events.refresh_presentation(game)
        self.assertEqual(game._unit_event_unread, 2)
        unit_events.mark_read(game)
        game.session.player_country = "B"
        unit_events.refresh_presentation(game)
        self.assertEqual(game._unit_event_unread, 1)
        game.session.player_country = "A"
        game.session.tactical_mode = True
        game.session.player_unit = {"unit_id": "mine"}
        self.assertEqual([entry["unit_id"] for entry in unit_events.entries_for(game)], ["mine"])
        game.session.player_country = "Spectator"
        self.assertEqual(len(unit_events.entries_for(game)), 3)
        game.session.player_country = c.TOURNAMENT_SPECTATOR
        self.assertEqual(unit_events.entries_for(game), [])
        game.session.mode = MAP_EDITOR
        self.assertEqual(unit_events.entries_for(game), [])


class UnitEventScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app_harness.boot()
        from screens.game.map import Map
        cls.game = Map(load_path=app_harness.SCENARIO_PATH, is_scenario=True)
        cls.game.session.selection_mode = False
        cls.game.session.player_country = sorted(queries.get_living_countries(cls.game.world.map_data))[0]

    def setUp(self):
        self.game.world.unit_event_log = {"turn": self.game.world.time_manager.total_turns,
                                    "events": [row(self.game.session.player_country)]}
        self.game.session.unit_event_read_turns = {}
        unit_events.set_event_filter(self.game, None)
        unit_events.refresh_presentation(self.game)

    def test_report_button_updates_unread_count_and_opens_reports(self):
        from screens.game.map_buttons import update_button_states
        from ui.navigation import modal_stack
        game = self.game
        update_button_states(game)
        button = game.btn_unit_events
        self.assertTrue(button.visible)
        self.assertEqual(button.notification_count, 1)
        with patch.object(modal_stack, "push") as push:
            button.callback()
        screen = push.call_args.args[0].screen
        self.assertEqual(len(screen.rows), 1)
        self.assertEqual(button.notification_count, 0)
        self.assertTrue(any(element.callback == screen.exit_screen for element in screen.elements))

    def test_table_uses_cached_rows_and_opens_complete_details(self):
        from screens.game.unit_events_screen import UnitEventsScreen
        game = self.game
        game.world.unit_event_log["events"][0]["details"] = "Long incident details " * 80
        screen = UnitEventsScreen(game)
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        with patch.object(unit_events, "entries_for", side_effect=AssertionError("Frame queried reports")):
            screen.draw(surface)
            screen.draw(surface)
        with patch("ui.dialogs.show_info") as details:
            screen.show_event(screen.rows[0])
        self.assertIn(game.world.unit_event_log["events"][0]["details"], details.call_args.args[1])
    def test_owner_flags_follow_destroyed_units_after_sorting_and_filtering(self):
        from screens.game.unit_events_screen import UnitEventsScreen
        from ui.widgets import flag_icons
        game = self.game
        events = [row(game.session.player_country) | {"unit_name": "Z destroyed unit"},
                  row("Historic country", event="MOVED") | {"unit_name": "A moving unit"}]
        game.world.unit_event_log["events"] = events
        flags = {owner: pygame.Surface(flag_icons.ROW_FLAG_SIZE) for owner in {entry["owner"] for entry in events}}
        with patch.object(game.session, "player_country", "Spectator"), \
                patch.object(flag_icons, "flag_surface", side_effect=lambda owner, _data: flags[owner]) as prepare:
            screen = UnitEventsScreen(game)
        self.assertEqual({call.args[0] for call in prepare.call_args_list}, set(flags))

        class RecordingSurface(pygame.Surface):
            def blit(self, source, dest, *args, **kwargs):
                rect = super().blit(source, dest, *args, **kwargs)
                self.blits.append((source, rect))
                return rect

        surface = RecordingSurface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))

        def check_draw():
            surface.blits = []
            with patch.object(flag_icons, "flag_surface", side_effect=AssertionError("Frame prepared flags")), \
                    patch.object(queries, "decode_b64_to_surf", side_effect=AssertionError("Frame decoded flags")):
                screen.draw(surface)
            drawn = [(index, source, rect) for index, (source, rect) in enumerate(surface.blits)
                     if any(source is flag for flag in flags.values())]
            self.assertEqual(len(drawn), len(screen.rows))
            for entry, (index, flag, flag_rect) in zip(screen.rows, drawn):
                self.assertIs(flag, flags[entry["owner"]])

        check_draw()
        screen.sort_by(screen.columns[0])
        self.assertEqual(screen.rows[0]["owner"], "Historic country")
        check_draw()
        screen.set_event_filter("DESTROYED")
        self.assertEqual(len(screen.rows), 1)
        check_draw()

    def test_detail_content_is_cached_before_table_and_popup_draw(self):
        from screens.game.unit_events_screen import UnitEventsScreen
        from ui.widgets import flag_icons, text_utils
        from ui.navigation import modal_stack
        game = self.game
        parts = [{"text": "Ground combat: "}, {"text": "Same name (province 1)", "owner": "B"},
                 {"text": "; "}, {"text": "Same name (province 2)", "owner": "C"},
                 {"text": "; Unknown unit"}]
        entry = game.world.unit_event_log["events"][0]
        entry.update(details="".join(part["text"] for part in parts), detail_parts=parts)
        colors = {game.session.player_country: (20, 120, 20), "B": (120, 20, 20), "C": (20, 20, 120)}
        flags = {}
        for owner, color in colors.items():
            flags[owner] = pygame.Surface(flag_icons.ROW_FLAG_SIZE)
            flags[owner].fill(color)
        with patch.object(flag_icons, "flag_surface", side_effect=lambda owner, _data: flags[owner]):
            screen = UnitEventsScreen(game)
        detail_column = screen.columns[-1]
        detail_column.render(screen.rows[0])
        with patch.object(modal_stack, "push") as push:
            screen.show_event(screen.rows[0])
        popup = push.call_args.args[0]
        with patch.object(flag_icons, "flag_surface", side_effect=AssertionError("Frame prepared flags")), \
                patch.object(text_utils, "render_inline_text", side_effect=AssertionError("Frame prepared details")):
            surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
            screen.draw(surface)
            popup.draw(surface)

    def test_long_details_popup_scrolls_and_closes(self):
        from screens.game.unit_events_screen import UnitEventsScreen
        from ui.navigation import modal_stack
        from ui.widgets import flag_icons
        game = self.game
        parts = [{"text": "Ground combat: "}]
        for index in range(30):
            parts.append({"text": "LongUnitName" * 10 + f" (province {index})", "owner": "B"})
            parts.append({"text": "; "})
        entry = game.world.unit_event_log["events"][0]
        entry.update(details="".join(part["text"] for part in parts), detail_parts=parts)
        flag = pygame.Surface(flag_icons.ROW_FLAG_SIZE)
        flag.fill((123, 45, 67))
        with patch.object(flag_icons, "flag_surface", return_value=flag):
            screen = UnitEventsScreen(game)
        for size in ((640, 480), (c.SCREEN_WIDTH, c.SCREEN_HEIGHT)):
            with self.subTest(size=size), patch("pygame.display.get_surface", return_value=pygame.Surface(size)), \
                    patch.object(modal_stack, "push") as push:
                screen.show_event(screen.rows[0])
                popup = push.call_args.args[0].screen
                popup.handle_events([pygame.event.Event(pygame.MOUSEWHEEL, y=-1000)])
                self.assertLess(popup.scroll.value, 0)
                self.assertEqual(popup.scroll.value, popup.scroll.limit)
                popup.draw(pygame.Surface(size))
                popup.handle_events([pygame.event.Event(pygame.MOUSEWHEEL, y=1000)])
                self.assertEqual(popup.scroll.value, 0)
                popup.handle_events([pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE)])
                self.assertTrue(popup.done)

    def test_mark_all_unread_restores_badge_after_closing_until_reopened(self):
        from screens.game.unit_events_screen import UnitEventsScreen
        game = self.game
        before = copy.deepcopy(game.world.unit_event_log)
        screen = UnitEventsScreen(game)
        self.assertEqual(game.btn_unit_events.notification_count, 0)
        button = screen.btn_mark_all_unread
        self.assertIn(button, screen.elements)
        self.assertFalse(button.disabled)
        button.callback()
        screen.refresh_ui()
        screen.exit_screen()
        self.assertEqual(game.btn_unit_events.notification_count, len(screen.rows))
        self.assertEqual(game.world.unit_event_log, before)
        UnitEventsScreen(game)
        self.assertEqual(game.btn_unit_events.notification_count, 0)

    def test_empty_log_disables_mark_all_unread(self):
        from screens.game.unit_events_screen import UnitEventsScreen
        from ui.navigation import modal_stack
        self.game.world.unit_event_log["events"] = []
        screen = UnitEventsScreen(self.game)
        self.assertTrue(screen.btn_mark_all_unread.disabled)
        self.assertEqual(self.game.btn_unit_events.notification_count, 0)
        with patch.object(modal_stack, "push") as push:
            screen.btn_filter_events.callback()
        picker = push.call_args.args[0].screen
        self.assertTrue(all(not picker._item_enabled(item) for item in picker.items))

    def test_filter_picker_shows_only_the_selected_event_and_can_clear_it(self):
        from screens.game.unit_events_screen import UnitEventsScreen
        from ui.navigation import modal_stack
        game = self.game
        game.world.unit_event_log["events"] += [row(game.session.player_country, event="MOVED"), row("Other country")]
        before = copy.deepcopy(game.world.unit_event_log)
        screen = UnitEventsScreen(game)
        self.assertEqual(len(screen.rows), 2)
        with patch.object(modal_stack, "push") as push:
            screen.btn_filter_events.callback()
        picker = push.call_args.args[0].screen
        self.assertEqual({event for _label, event in picker.items}, {None, *unit_events.EVENT_LABELS})
        picker.select(next(item for item in picker.items if item[1] == "MOVED"))
        self.assertEqual([entry["event"] for entry in screen.rows], ["MOVED"])
        reopened = UnitEventsScreen(game)
        self.assertEqual([entry["event"] for entry in reopened.rows], ["MOVED"])
        with patch.object(modal_stack, "push") as push:
            reopened.btn_filter_events.callback()
        picker = push.call_args.args[0].screen
        picker.select(next(item for item in picker.items if item[1] is None))
        self.assertEqual(len(reopened.rows), 2)
        self.assertEqual(game.world.unit_event_log, before)

    def test_filter_picker_disables_empty_choices_during_search_and_keyboard_selection(self):
        from screens.game.unit_events_screen import UnitEventsScreen
        from ui.navigation import modal_stack
        game = self.game
        game.world.unit_event_log["events"] += [row(game.session.player_country, event="MOVED"),
                                          row("Other country", event="REPAIRED")]
        screen = UnitEventsScreen(game)
        screen.set_event_filter("MOVED")
        with patch.object(modal_stack, "push") as push:
            screen.btn_filter_events.callback()
        picker = push.call_args.args[0].screen
        for _label, event in picker.items:
            self.assertEqual(picker._item_enabled((_label, event)), event in (None, "MOVED", "DESTROYED"))
        # Availability uses the viewer's complete report, including events outside the active filter.
        picker.search_text = "repair"
        picker.refresh_ui()
        self.assertEqual(len(picker.visible_items), 1)
        self.assertTrue(picker.elements[-1].disabled)
        picker.elements[-1].callback()
        picker.handle_events([pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN)])
        self.assertFalse(picker.done)
        self.assertEqual(screen.event_filter, "MOVED")
        picker.search_text = "d"
        picker.refresh_ui()
        self.assertFalse(picker._item_enabled(picker.visible_items[0]))
        self.assertTrue(any(not button.disabled for button in picker.elements[-len(picker.visible_items):]))
        picker.handle_events([pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN)])
        self.assertTrue(picker.done)
        self.assertEqual(screen.event_filter, "DESTROYED")

    def test_empty_filter_clears_click_targets_and_keeps_mark_all_unread_available(self):
        from screens.game.unit_events_screen import UnitEventsScreen
        game = self.game
        screen = UnitEventsScreen(game)
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        screen.draw(surface)
        old_rect = screen.row_hitboxes[0][0]
        screen.scroll.value = -screen.ROW_HEIGHT
        screen.set_event_filter("MOVED")
        self.assertEqual(screen.rows, [])
        self.assertEqual(screen.row_hitboxes, [])
        self.assertEqual(screen.scroll.value, 0)
        with patch.object(unit_events, "entries_for", side_effect=AssertionError("Frame queried reports")):
            screen.draw(surface)
        with patch("ui.dialogs.show_info") as details:
            screen.additional_events(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=old_rect.center))
        details.assert_not_called()
        self.assertFalse(screen.btn_mark_all_unread.disabled)
        screen.btn_mark_all_unread.callback()
        self.assertEqual(game.btn_unit_events.notification_count, len(screen.all_rows))
        with unit_events.record_turn(game):
            pass
        reopened = UnitEventsScreen(game)
        self.assertIsNone(reopened.event_filter)
        self.assertTrue(reopened.btn_mark_all_unread.disabled)

    def test_filter_respects_tactical_and_spectator_permissions(self):
        from screens.game.unit_events_screen import UnitEventsScreen
        game = self.game
        game.world.unit_event_log["events"] += [row(game.session.player_country, "other"), row("Other country")]
        for viewer, tactical, editor, expected in (
                (game.session.player_country, True, False, 1), ("Spectator", False, False, 3),
                (c.TOURNAMENT_SPECTATOR, False, False, 0), (game.session.player_country, False, True, 0)):
            with self.subTest(viewer=viewer, tactical=tactical, editor=editor), \
                    patch.object(game.session, "player_country", viewer), patch.object(game.session, "tactical_mode", tactical), \
                    patch.object(game.session, "mode", MAP_EDITOR if editor else LOCAL_PLAY), patch.object(game.session, "player_unit", {"unit_id": "gone"}):
                screen = UnitEventsScreen(game)
                screen.set_event_filter("DESTROYED")
                self.assertEqual(len(screen.rows), expected)

    def test_normal_save_loader_preserves_reports_and_legacy_has_empty_log(self):
        from data.map import save_map
        from screens.game.map import Map
        game = self.game
        entry = game.world.unit_event_log["events"][0]
        entry["detail_parts"] = [{"text": entry["details"], "owner": "B"}]
        unit_events.mark_read(game)
        unit_events.set_event_filter(game, "DESTROYED")
        with tempfile.TemporaryDirectory() as temporary, patch.object(c, "SAVES_DIR", temporary):
            asyncio.run(save_map.save_map_data(game, "reports"))
            path = Path(temporary, "reports")
            loaded = Map(load_path=str(path), skip_initial_income=True)
            self.assertEqual(loaded.world.unit_event_log, game.world.unit_event_log)
            self.assertEqual(loaded._unit_event_unread, 0)
            self.assertIsNone(unit_events.event_filter_for(loaded))
            metadata_path = path / "meta.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            del metadata["unit_event_log"]
            del metadata["unit_event_read_turns"]
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            legacy = Map(load_path=str(path), skip_initial_income=True)
            self.assertEqual(legacy.world.unit_event_log["events"], [])


if __name__ == "__main__":
    unittest.main()
