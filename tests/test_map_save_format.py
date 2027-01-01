"""Coverage for map save province state and backwards-compatible overlays."""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from unittest import mock

import pygame
from data import migrations, queries
from ui.dialogs import file_exchange
from data.map import history_io, load_map, save_map
import data.constants as c
from tests.stub_map_screen import state_owner, map_double, sample_map_screen
from map_logic import politics
from map_logic.diplomacy import faction_actions, faction_records, restrictions
from map_logic.system32.turn_processor import snapshot_history
from data.session_state import LOCAL_PLAY, MAP_EDITOR, REALTIME, TOURNAMENT


class MapSaveFormatTests(unittest.TestCase):
    def test_puppet_command_survives_save_and_uses_the_selected_history_turn(self):
        context = sample_map_screen()
        world = context.world
        nation_data = world.nation_data
        nation_data["Avaria"].update(is_playable=True, puppets=["Borland"])
        nation_data["Borland"] = {"name": "Borland", "is_playable": True, "master": "Avaria", "puppet_type": c.PUPPET_TYPE_INTEGRATED}
        home = next(iter(world.map_data.values()))
        home.update(units=[], unit_queue=[])
        info = {"unit_id": "fixture-division", "type": "Fixture Infantry I", "owner": "Borland",
                "health": 9, "max_health": 10, "speed": 1, "attack": 2, "defense": 3, "custom_name": "Fixture Division"}
        subject = dict(home, id=8, json_key="(8, 0, 0)", map_color=[8, 0, 0], owner="Borland", cores=["Borland"], units=[info])
        world.map_data[(8, 0, 0)] = subject
        world.time_manager.get_date_string = lambda: "Fixture date"
        before = world.time_manager.total_turns
        snapshot_history(context)
        world.time_manager.total_turns += 1
        info["puppet_commander"] = "Avaria"
        army = queries.create_army("Avaria", [info["unit_id"]], nation_data, world.map_data)
        snapshot_history(context)

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(queries, "get_settings", return_value={}):
            with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                json.dump(queries.build_save_dict(context, include_provinces=False), handle)
            with open(os.path.join(directory, "map_data.json"), "w", encoding="utf-8") as handle:
                json.dump(queries.build_map_data_save(context), handle)
            shutil.copyfile(os.path.join(c.BACKGROUNDS_DIR, "Province.png"), os.path.join(directory, "id_map.png"))
            history_io.write(directory, world.history)
            for turn, commander in ((None, "Avaria"), (before + 1, "Avaria"), (before, "Borland")):
                with self.subTest(turn=turn):
                    loaded = load_map.load_backend_state(directory, history_turn=turn, skip_initial_income=True)
                    unit = loaded.world.id_to_province[8]["units"][0]
                    self.assertEqual(unit["owner"], "Borland")
                    self.assertEqual(queries.unit_command_country(unit, loaded.world.nation_data), commander)
                    roster = queries.army_for_unit(unit, loaded.world.nation_data)
                    if commander == "Avaria":
                        self.assertEqual(roster["id"], army["id"])
                    else:
                        self.assertIsNone(roster)

    def test_a_selected_past_turn_does_not_keep_the_latest_owners(self):
        context = sample_map_screen()
        world = context.world
        world.nation_data["Avaria"]["is_playable"] = True
        world.nation_data["Borland"] = {"name": "Borland", "is_playable": True}
        home = next(iter(world.map_data.values()))
        home.update(units=[], unit_queue=[])
        lost = dict(home, id=8, json_key="(8, 0, 0)", map_color=[8, 0, 0], owner="Avaria", cores=["Avaria"])
        kept = dict(home, id=9, json_key="(9, 0, 0)", map_color=[9, 0, 0], owner="Borland", cores=["Borland"])
        world.map_data.update({(8, 0, 0): lost, (9, 0, 0): kept})
        world.time_manager.get_date_string = lambda: "Fixture date"
        before = world.time_manager.total_turns
        snapshot_history(context)
        world.time_manager.total_turns += 1
        lost["owner"] = lost["_turn_start_owner"] = "Borland"
        snapshot_history(context)

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(queries, "get_settings", return_value={}):
            with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                json.dump(queries.build_save_dict(context, include_provinces=False), handle)
            with open(os.path.join(directory, "map_data.json"), "w", encoding="utf-8") as handle:
                json.dump(queries.build_map_data_save(context), handle)
            shutil.copyfile(os.path.join(c.BACKGROUNDS_DIR, "Province.png"), os.path.join(directory, "id_map.png"))
            history_io.write(directory, world.history)
            for turn, owner, other in ((before, "Avaria", "Borland"), (before + 1, "Borland", "Avaria")):
                with self.subTest(turn=turn):
                    loaded = load_map.load_backend_state(directory, history_turn=turn, skip_initial_income=True)
                    province = loaded.world.id_to_province[8]
                    self.assertEqual(province["owner"], owner)
                    self.assertTrue(queries.can_land_units_enter(owner, province, loaded.world.nation_data))
                    self.assertFalse(queries.can_land_units_enter(other, province, loaded.world.nation_data))

    def test_faction_rejoin_block_survives_disk_save_and_selected_history(self):
        context = sample_map_screen()
        world = context.world
        data = world.nation_data
        home = next(iter(world.map_data.values()))
        home.update(units=[], unit_queue=[])
        other = dict(home, id=8, json_key="(8, 0, 0)", map_color=[8, 0, 0], owner="Borland", cores=["Borland"])
        world.map_data[(8, 0, 0)] = other
        data["Avaria"]["is_playable"] = True
        data["Borland"] = {"name": "Borland", "is_playable": True}
        for country in ("Avaria", "Borland"):
            queries.set_country_faction(data, country, "Pact")
        queries.set_faction_leadership(data, "Avaria", True)
        world.time_manager.get_date_string = lambda: "Fixture date"
        before = world.time_manager.total_turns
        snapshot_history(context)
        world.time_manager.total_turns += 1
        faction_actions.finalize_faction_kick(data, "Avaria", "Borland")
        snapshot_history(context)

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(queries, "get_settings", return_value={}):
            with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                json.dump(queries.build_save_dict(context, include_provinces=False), handle)
            with open(os.path.join(directory, "map_data.json"), "w", encoding="utf-8") as handle:
                json.dump(queries.build_map_data_save(context), handle)
            shutil.copyfile(os.path.join(c.BACKGROUNDS_DIR, "Province.png"), os.path.join(directory, "id_map.png"))
            history_io.write(directory, world.history)
            for turn, blocked in ((None, True), (before + 1, True), (before, False)):
                with self.subTest(turn=turn):
                    loaded = load_map.load_backend_state(directory, history_turn=turn, skip_initial_income=True)
                    reason = restrictions.faction_rejoin_block_reason("Avaria", "Borland", loaded.world.nation_data)
                    self.assertEqual(bool(reason), blocked)

    def test_compass_coordinates_survive_disk_load_and_selected_history(self):
        context = sample_map_screen()
        next(iter(context.world.map_data.values())).update(units=[], unit_queue=[])
        context.world.time_manager.get_date_string = lambda: "Fixture date"
        country = context.session.player_country
        politics.set_axis_value(context.world.nation_data, country, politics.POLITICAL, 6)
        politics.set_axis_drift(context.world.nation_data, country, politics.POLITICAL, -1)
        snapshot_history(context)
        context.world.time_manager.total_turns += 1
        politics.set_axis_value(context.world.nation_data, country, politics.ECONOMIC, -4)
        politics.set_axis_drift(context.world.nation_data, country, politics.ECONOMIC, 1)
        snapshot_history(context)
        history_turn = context.world.time_manager.total_turns
        context.world.time_manager.total_turns += 1
        politics.set_axis_value(context.world.nation_data, country, politics.ECONOMIC, 3)
        politics.set_axis_drift(context.world.nation_data, country, politics.ECONOMIC, -1)
        metadata = queries.build_save_dict(context, include_provinces=False)

        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(queries, "get_settings", return_value={}):
            with open(os.path.join(directory, "map_data.json"), "w", encoding="utf-8") as handle:
                json.dump(queries.build_map_data_save(context), handle)
            shutil.copyfile(os.path.join(c.BACKGROUNDS_DIR, "Province.png"), os.path.join(directory, "id_map.png"))
            history_io.write(directory, context.world.history)
            for turn, expected in ((None, (3, -1)), (history_turn, (-4, 1)), (history_turn - 1, (0, 0))):
                with self.subTest(turn=turn):
                    with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                        json.dump(metadata, handle)
                    loaded = load_map.load_backend_state(directory, history_turn=turn, skip_initial_income=True)
                    self.assertEqual(politics.value(loaded.world.nation_data, country), 6)
                    self.assertEqual(politics.drift(loaded.world.nation_data, country), -1)
                    self.assertEqual((politics.economic_value(loaded.world.nation_data, country),
                                      politics.axis_drift(loaded.world.nation_data, country, politics.ECONOMIC)), expected)

            metadata["version"] = f"v{migrations.CURRENT_VERSION - 1}"
            metadata["nation_data"][country].pop(politics.ECONOMIC_VALUE_KEY)
            metadata["nation_data"][country].pop(politics.ECONOMIC_DRIFT_KEY)
            with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                json.dump(metadata, handle)
            older = load_map.load_backend_state(directory, skip_initial_income=True)
            self.assertEqual(politics.value(older.world.nation_data, country), 6)
            self.assertEqual(politics.drift(older.world.nation_data, country), -1)
            self.assertEqual(politics.economic_value(older.world.nation_data, country), c.POLITICS_START)
            self.assertEqual(politics.axis_drift(older.world.nation_data, country, politics.ECONOMIC), 0)

    def test_treaty_border_correction_survives_save_and_selected_history(self):
        context = sample_map_screen()
        world = context.world
        home = next(iter(world.map_data.values()))
        home.update(units=[], unit_queue=[])
        for tile, owner in ((8, "Borland"), (9, "Carrow")):
            province = dict(home, id=tile, json_key=f"({tile}, 0, 0)", map_color=[tile, 0, 0],
                            owner=owner, cores=[owner])
            world.map_data[(tile, 0, 0)] = province
            world.id_to_province[tile] = province
            world.nation_data[owner] = {"name": owner}

        world.nation_data["Avaria"]["at_war_with"] = ["Carrow"]
        world.nation_data["Borland"]["at_war_with"] = ["Carrow"]
        world.nation_data["Carrow"]["at_war_with"] = ["Avaria", "Borland"]
        world.nation_data["WAR_PRE_MAPS"] = {"Avaria": {str(home["id"]): "Avaria"}}
        world.time_manager.get_date_string = lambda: "Fixture date"
        before = world.time_manager.total_turns
        snapshot_history(context)
        world.time_manager.total_turns += 1
        home["owner"] = "Borland"
        faction_records.record_treaty_transfers(world.nation_data, {home["id"]: "Borland"})
        snapshot_history(context)

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(queries, "get_settings", return_value={}):
            with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                json.dump(queries.build_save_dict(context, include_provinces=False), handle)
            with open(os.path.join(directory, "map_data.json"), "w", encoding="utf-8") as handle:
                json.dump(queries.build_map_data_save(context), handle)
            shutil.copyfile(os.path.join(c.BACKGROUNDS_DIR, "Province.png"), os.path.join(directory, "id_map.png"))
            history_io.write(directory, world.history)
            for turn, expected in ((None, "Borland"), (before + 1, "Borland"), (before, "Avaria")):
                with self.subTest(turn=turn):
                    loaded = load_map.load_backend_state(directory, history_turn=turn, skip_initial_income=True)
                    self.assertEqual(faction_records.recorded_pre_war_owner(loaded.world.nation_data, home["id"]), expected)

    def test_save_and_selected_history_repair_retired_military_access(self):
        context = sample_map_screen()
        world = context.world
        home = next(iter(world.map_data.values()))
        home.update(units=[], unit_queue=[])
        other = dict(home, id=8, json_key="(8, 0, 0)", map_color=[8, 0, 0], owner="Borland", cores=["Borland"])
        world.map_data[(8, 0, 0)] = other
        world.nation_data["Avaria"].update(military_access=["Borland"], military_access_reasons={"Borland": "war"})
        world.nation_data["Borland"] = {"name": "Borland", "military_access": ["Avaria"],
                                        "military_access_reasons": {"Avaria": "war"}}
        world.time_manager.get_date_string = lambda: "Fixture date"
        active_turn = world.time_manager.total_turns
        snapshot_history(context)
        world.time_manager.total_turns += 1
        other["owner"] = "Avaria"
        retired_turn = world.time_manager.total_turns
        snapshot_history(context)

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(queries, "get_settings", return_value={}):
            with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                json.dump(queries.build_save_dict(context, include_provinces=False), handle)
            with open(os.path.join(directory, "map_data.json"), "w", encoding="utf-8") as handle:
                json.dump(queries.build_map_data_save(context), handle)
            shutil.copyfile(os.path.join(c.BACKGROUNDS_DIR, "Province.png"), os.path.join(directory, "id_map.png"))
            history_io.write(directory, world.history)
            for turn, expected in ((None, []), (retired_turn, []), (active_turn, ["Borland"])):
                with self.subTest(turn=turn):
                    loaded = load_map.load_backend_state(directory, history_turn=turn, skip_initial_income=True)
                    countries = loaded.world.nation_data
                    self.assertEqual(queries.get_military_access_granted_to("Avaria", countries), expected)
                    self.assertEqual(queries.get_military_access_granted_by("Avaria", countries), expected)
                    self.assertEqual(list(countries["Avaria"].get("military_access_reasons", {})), expected)

    def tactical_context(self):
        context = sample_map_screen()
        library = {"Fixture Infantry I": {"health": 100, "speed": 2, "attack": 10, "defense": 3,
                                          "naval_unit": False, "air_role": None, "bombard_range": 0}}
        self.enterContext(mock.patch.object(queries, "get_unit_library", return_value=library))
        player = {"unit_id": "controlled-division", "type": "Fixture Infantry I",
                  "owner": "Avaria", "health": 70, "max_health": 100,
                  "speed": 2, "attack": 10, "defense": 3, "custom_name": "Controlled division",
                  "order": {"type": "MOVE", "path": []}}
        other = dict(player, unit_id="other-division", custom_name="Other division")
        province = next(iter(context.world.map_data.values()))
        province.update(units=[other, player], buildings=[], unit_queue=[])
        context.session.tactical_mode, context.session.player_unit = True, player
        return context, province, player

    def test_tactical_control_survives_disk_load_as_the_same_live_division(self):
        from map_logic.actions import unit_actions
        context, _province, player = self.tactical_context()
        metadata = queries.build_save_dict(context, include_provinces=False)
        self.assertEqual(metadata["tactical_player_unit_id"], player["unit_id"])
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(queries, "get_country_data", return_value={}), \
                mock.patch.object(queries, "get_settings", return_value={}):
            with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                json.dump(metadata, handle)
            with open(os.path.join(directory, "map_data.json"), "w", encoding="utf-8") as handle:
                json.dump(queries.build_map_data_save(context), handle)
            shutil.copyfile(os.path.join(c.BACKGROUNDS_DIR, "Province.png"), os.path.join(directory, "id_map.png"))
            loaded = load_map.load_backend_state(directory, skip_initial_income=True)
            units = next(iter(loaded.world.map_data.values()))["units"]
            self.assertTrue(loaded.session.tactical_mode)
            self.assertIs(loaded.session.player_unit, units[1])
            self.assertEqual(loaded.session.player_unit["unit_id"], player["unit_id"])
            self.assertTrue(unit_actions.unit_permission(loaded, "Avaria", units[1]))
            self.assertFalse(unit_actions.unit_permission(loaded, "Avaria", units[0]))
            self.assertEqual(queries.build_save_dict(loaded)["tactical_player_unit_id"], player["unit_id"])
            # A historical selection takes its own control reference, rather than the latest save's.
            context.world.time_manager.get_date_string = lambda: "Fixture date"
            snapshot_history(context)
            history_io.write(directory, context.world.history)
            metadata["tactical_player_unit_id"] = "other-division"
            with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                json.dump(metadata, handle)
            historical = load_map.load_backend_state(
                directory, history_turn=context.world.time_manager.total_turns, skip_initial_income=True)
            historical_units = next(iter(historical.world.map_data.values()))["units"]
            self.assertTrue(historical.session.tactical_mode)
            self.assertIs(historical.session.player_unit, historical_units[1])
            metadata.pop("tactical_player_unit_id")
            with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                json.dump(metadata, handle)
            older = load_map.load_backend_state(directory, skip_initial_income=True)
            self.assertFalse(older.session.tactical_mode)
            self.assertIsNone(older.session.player_unit)
            self.assertEqual(older.session.player_country, "Avaria")

    def test_tactical_load_clears_stale_control_and_rejects_missing_dead_or_foreign_units(self):
        for problem in ("missing", "dead", "foreign"):
            with self.subTest(problem=problem):
                context, province, player = self.tactical_context()
                metadata = queries.build_save_dict(context)
                if problem == "missing":
                    province["units"].remove(player)
                elif problem == "dead":
                    player["health"] = 0
                else:
                    player["owner"] = "Other country"
                load_map._restore_tactical_player(context, metadata)
                self.assertFalse(context.session.tactical_mode)
                self.assertIsNone(context.session.player_unit)
                self.assertEqual(context.session.player_country, "Spectator")
                self.assertEqual(context.session.active_players, ["Spectator"])
        context, _province, _player = self.tactical_context()
        load_map._restore_tactical_player(context, {})
        self.assertFalse(context.session.tactical_mode)
        self.assertIsNone(context.session.player_unit)
        self.assertEqual(context.session.player_country, "Avaria")

    def test_tactical_metadata_cannot_enable_control_in_editors_scenarios_or_multiplayer(self):
        for field, value in (("mode", MAP_EDITOR), ("selection_mode", True), ("mode", TOURNAMENT), ("mode", REALTIME)):
            with self.subTest(field=field, value=value):
                context, _province, player = self.tactical_context()
                metadata = queries.build_save_dict(context)
                setattr(state_owner(context, field), field, value)
                self.assertIsNone(queries.build_save_dict(context)["tactical_player_unit_id"])
                load_map._restore_tactical_player(context, metadata)
                self.assertFalse(context.session.tactical_mode)
                self.assertIsNone(context.session.player_unit)
                self.assertEqual(context.session.player_country, "Avaria")

    def test_tactical_load_keeps_control_of_a_warship(self):
        context, _province, player = self.tactical_context()
        metadata = queries.build_save_dict(context)
        player["type"] = "Fixture Warship I"
        queries.get_unit_library(context)[player["type"]] = {"naval_unit": True}
        load_map._restore_tactical_player(context, metadata)
        self.assertTrue(context.session.tactical_mode)
        self.assertIs(context.session.player_unit, player)

    def test_tactical_load_rejects_air_artillery_and_unknown_types_without_removing_units(self):
        for stats in ({"air_role": "fighter"}, {"bombard_range": 2}, None):
            with self.subTest(stats=stats):
                context, province, player = self.tactical_context()
                metadata = queries.build_save_dict(context)
                player["type"] = "Fixture Ineligible I"
                library = queries.get_unit_library(context)
                if stats is not None:
                    library[player["type"]] = stats
                load_map._restore_tactical_player(context, metadata)
                self.assertFalse(context.session.tactical_mode)
                self.assertIsNone(context.session.player_unit)
                self.assertEqual(context.session.player_country, "Spectator")
                self.assertTrue(any(unit is player for unit in province["units"]))

    def test_tactical_control_does_not_follow_a_leftover_player_reference_after_independence(self):
        context, _province, _player = self.tactical_context()
        context.session.tactical_mode = False
        self.assertIsNone(queries.build_save_dict(context)["tactical_player_unit_id"])

    def test_tactical_load_keeps_control_of_an_eligible_division_in_a_convoy(self):
        context, _province, player = self.tactical_context()
        metadata = queries.build_save_dict(context)
        player["original_type"] = player["type"]
        player["type"] = f"Convoy ({player['type']})"
        load_map._restore_tactical_player(context, metadata)
        self.assertTrue(context.session.tactical_mode)
        self.assertIs(context.session.player_unit, player)

    def test_packed_ship_tactical_control_and_health_survive_disk_load(self):
        context, _province, player = self.tactical_context()
        library = queries.get_unit_library(context)
        library["Fixture Ship I"] = dict(health=600, attack=80, defense=4, speed=3, naval_unit=True)
        player.update(queries.create_unit_dict("Fixture Ship I", player["owner"], library))
        queries.load_transport(player, "Truck")
        player["health"] = player["max_health"] / 2
        metadata = queries.build_save_dict(context, include_provinces=False)
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(queries, "get_country_data", return_value={}), \
                mock.patch.object(queries, "get_settings", return_value={}):
            with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                json.dump(metadata, handle)
            with open(os.path.join(directory, "map_data.json"), "w", encoding="utf-8") as handle:
                json.dump(queries.build_map_data_save(context), handle)
            shutil.copyfile(os.path.join(c.BACKGROUNDS_DIR, "Province.png"), os.path.join(directory, "id_map.png"))
            loaded = load_map.load_backend_state(directory, skip_initial_income=True)
        self.assertTrue(loaded.session.tactical_mode)
        self.assertEqual(loaded.session.player_unit["unit_id"], player["unit_id"])
        self.assertEqual(loaded.session.player_unit["type"], player["type"])
        self.assertEqual(loaded.session.player_unit["health"] / loaded.session.player_unit["max_health"], 0.5)
        self.assertEqual(queries.build_save_dict(loaded)["tactical_player_unit_id"], player["unit_id"])

    def test_realtime_player_projection_omits_tactical_control(self):
        context, _province, player = self.tactical_context()
        context.world.scenario_settings["fog_of_war"] = False
        snapshot = queries.build_save_dict(context)
        projected = queries.player_snapshot_projection(context, snapshot, "Avaria")
        self.assertNotIn("tactical_player_unit_id", projected)
        self.assertEqual(snapshot["tactical_player_unit_id"], player["unit_id"])

    def test_selected_history_uses_its_tactical_division_reference(self):
        from map_logic.system32.turn_processor import snapshot_history
        context, _province, player = self.tactical_context()
        context.world.time_manager.get_date_string = lambda: "Fixture date"
        snapshot_history(context)
        turn = str(context.world.time_manager.total_turns)
        self.assertEqual(context.world.history[turn]["tactical_player_unit_id"], player["unit_id"])
        metadata = queries.build_save_dict(context)
        metadata["tactical_player_unit_id"] = None
        load_map._apply_history_snapshot(metadata, context.world.history, turn)
        load_map._restore_tactical_player(context, metadata)
        self.assertIs(context.session.player_unit, player)
        self.assertTrue(context.session.tactical_mode)
        # Older snapshots do not inherit a later turn's tactical selection.
        context.world.history[turn].pop("tactical_player_unit_id")
        load_map._apply_history_snapshot(metadata, context.world.history, turn)
        load_map._restore_tactical_player(context, metadata)
        self.assertIsNone(context.session.player_unit)
        self.assertFalse(context.session.tactical_mode)
        context.session.tactical_mode = False
        snapshot_history(context)
        load_map._apply_history_snapshot(metadata, context.world.history, turn)
        load_map._restore_tactical_player(context, metadata)
        self.assertIsNone(context.session.player_unit)
        self.assertFalse(context.session.tactical_mode)

    def test_conversation_colors_normalize_only_at_the_save_boundary(self):
        raw = {"A": [1, 2, 3], "B": [True, 2, 3], "C": [-1, 2, 3],
               "D": [256, 2, 3], "E": [1, 2], "F": "123", "": [1, 2, 3]}
        self.assertEqual(queries.normalized_conversation_colors(raw), {"A": [1, 2, 3]})
        copied = queries.normalized_conversation_colors(raw)
        copied["A"][0] = 20
        self.assertEqual(raw["A"], [1, 2, 3])
        for invalid in (None, [], "invalid"):
            with self.subTest(value=invalid):
                self.assertEqual(queries.normalized_conversation_colors(invalid), {})

    def test_older_saves_new_scenarios_and_procedural_loads_clear_previous_colors(self):
        context = sample_map_screen()
        metadata = queries.build_save_dict(context)
        for saved, selection, editor in ((metadata, False, False), (None, False, False),
                                          (dict(metadata, conversation_colors={"A": [1, 2, 3]}), True, False),
                                          (dict(metadata, conversation_colors={"A": [1, 2, 3]}), False, True)):
            with self.subTest(saved=saved is not None, selection=selection, editor=editor):
                context.session.conversation_colors = {"Previous game": [4, 5, 6]}
                context.session.selection_mode = selection
                context.session.mode = MAP_EDITOR if editor else LOCAL_PLAY
                load_map._restore_session_properties(context, saved)
                self.assertEqual(context.session.conversation_colors, {})
        context.session.conversation_colors = {"Previous game": [4, 5, 6]}
        load_map._clear_loaded_world(context)
        self.assertEqual(context.session.conversation_colors, {})

    def test_local_conversation_colors_are_not_in_multiplayer_snapshots(self):
        context = sample_map_screen()
        context.session.conversation_colors = {"Avaria": [1, 2, 3]}
        self.assertNotIn("conversation_colors", queries.build_save_dict(context))
        self.assertEqual(queries.build_save_dict(context, include_local_preferences=True)["conversation_colors"],
                         {"Avaria": [1, 2, 3]})

    def test_base_maps_start_at_the_timeline_start_and_other_maps_keep_their_date(self):
        context = map_double()
        metadata = queries.build_save_dict(context, include_provinces=False)
        metadata["date"]["year"] = c.START_YEAR + 110
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(queries, "get_country_data", return_value={}), \
                mock.patch.object(queries, "get_settings", return_value={}):
            base_dir, custom_dir = os.path.join(root, "base"), os.path.join(root, "custom")
            for parent in (base_dir, custom_dir):
                directory = os.path.join(parent, "Fixture Map")
                os.makedirs(directory)
                with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                    json.dump(metadata, handle)
                with open(os.path.join(directory, "map_data.json"), "w", encoding="utf-8") as handle:
                    json.dump({}, handle)
                shutil.copyfile(os.path.join(c.BACKGROUNDS_DIR, "Province.png"), os.path.join(directory, "id_map.png"))
            with mock.patch.object(c, "BASE_MAPS_DIR", base_dir):
                base = load_map.load_backend_state(os.path.join(base_dir, "Fixture Map"), skip_initial_income=True)
                custom = load_map.load_backend_state(os.path.join(custom_dir, "Fixture Map"), skip_initial_income=True)
        self.assertEqual(base.world.time_manager.year, c.START_YEAR)
        self.assertEqual(custom.world.time_manager.year, c.START_YEAR + 110)

    def test_conversation_colors_survive_backend_disk_load_and_ignore_old_global_preferences(self):
        context = map_double(conversation_colors={"A": [12, 34, 56]})
        metadata = queries.build_save_dict(context, include_provinces=False, include_local_preferences=True)
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(queries, "get_country_data", return_value={}), \
                mock.patch.object(queries, "get_settings", return_value={"conversation_colors": {"B": [1, 2, 3]}}):
            meta_path = os.path.join(directory, "meta.json")
            with open(meta_path, "w", encoding="utf-8") as handle:
                json.dump(metadata, handle)
            with open(os.path.join(directory, "map_data.json"), "w", encoding="utf-8") as handle:
                json.dump({}, handle)
            # The backend reads dimensions from an existing PNG without drawing it.
            shutil.copyfile(os.path.join(c.BACKGROUNDS_DIR, "Province.png"), os.path.join(directory, "id_map.png"))
            loaded = load_map.load_backend_state(directory, skip_initial_income=True)
            self.assertEqual(loaded.session.conversation_colors, {"A": [12, 34, 56]})
            metadata.pop("conversation_colors")
            with open(meta_path, "w", encoding="utf-8") as handle:
                json.dump(metadata, handle)
            older = load_map.load_backend_state(directory, skip_initial_income=True)
            self.assertEqual(older.session.conversation_colors, {})

    def test_a_new_game_starts_with_no_world_events(self):
        """A scenario's leftover events reached every LLM prompt as current news.
        Loading a save in progress keeps its events."""
        log = ["WAR DECLARED: Atlantis has declared war on Lemuria!"]
        events = {"is_playable": False, "log": list(log), "news_flash": list(log)}
        context = map_double(nation_data={"GLOBAL_EVENTS": events})
        metadata = queries.build_save_dict(context, include_provinces=False)
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(queries, "get_country_data", return_value={}), \
                mock.patch.object(queries, "get_settings", return_value={}):
            with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                json.dump(metadata, handle)
            with open(os.path.join(directory, "map_data.json"), "w", encoding="utf-8") as handle:
                json.dump({}, handle)
            shutil.copyfile(os.path.join(c.BACKGROUNDS_DIR, "Province.png"), os.path.join(directory, "id_map.png"))
            for is_scenario, expected in ((True, []), (False, log)):
                with self.subTest(is_scenario=is_scenario):
                    loaded = load_map.load_backend_state(
                        directory, is_scenario=is_scenario, skip_initial_income=True,
                        scenario_settings=queries.get_default_scenario_settings())
                    record = loaded.world.nation_data["GLOBAL_EVENTS"]
                    self.assertEqual((record["log"], record["news_flash"]), (expected, expected))
                    self.assertFalse(record["is_playable"])

    def test_geometry_omits_only_fields_with_a_separate_state_record(self):
        raw = {"p": {"terrain": "fixture", "owner": "old", "unknown": {"keep": [1]}},
               "extra": {"owner": "preserved", "units": [{"fixture": True}]}}
        saved = {"p": {"owner": "new", "units": []}}
        geometry = queries.build_map_geometry_save(raw, saved)
        self.assertEqual(geometry, {
            "p": {"terrain": "fixture", "unknown": {"keep": [1]}}, "extra": raw["extra"]})
        self.assertEqual(queries.map_data_with_saved_provinces(geometry, saved),
                         queries.map_data_with_saved_provinces(raw, saved))
        geometry["p"]["unknown"]["keep"].append(2)
        self.assertEqual(raw["p"]["unknown"]["keep"], [1])

    def test_unassigned_is_rebuilt_from_saved_units_without_a_new_saved_field(self):
        from ui.panels import army_panel
        map_screen = sample_map_screen()
        army_panel.prepare(map_screen)
        before = map_screen.unassigned_army_card
        self.assertTrue(before["unit_ids"])
        snapshot = json.loads(history_io.dump_text(queries.build_save_dict(map_screen)))
        self.assertNotIn("unassigned_army_card", snapshot)
        self.assertEqual(snapshot["nation_data"]["Avaria"].get("armies", []), [])
        loaded = map_double(player_country=snapshot["player_country"],
                                 nation_data=snapshot["nation_data"],
                                 map_data=snapshot["provinces"])
        queries.normalize_armies(loaded.world.nation_data, loaded.world.map_data)
        army_panel.prepare(loaded)
        self.assertEqual(loaded.unassigned_army_card, before)

    def test_map_data_holds_current_province_state_and_meta_can_omit_duplicate(self):
        map_screen = sample_map_screen()

        network_snapshot = queries.build_save_dict(map_screen)
        disk_meta = queries.build_save_dict(map_screen, include_provinces=False)
        map_data = queries.build_map_data_save(map_screen)

        key = "(7, 0, 0)"
        self.assertEqual(map_data[key]["owner"], network_snapshot["provinces"][key]["owner"])
        self.assertEqual(map_data[key]["units"], network_snapshot["provinces"][key]["units"])
        self.assertEqual(map_data[key]["resources"], network_snapshot["provinces"][key]["resources"])
        self.assertEqual(map_data[key]["terrain"], "plains")
        self.assertNotIn("provinces", disk_meta)
        self.assertEqual(disk_meta["nation_data"], map_screen.world.nation_data)
        self.assertEqual(disk_meta["date"], {
            "day": 15, "month": 5, "year": 1939, "total_turns": 12,
        })
        self.assertEqual(disk_meta["scenario_settings"]["days_per_turn"], 30)

        # These are the actual text forms written by map save paths.
        self.assertEqual(json.loads(history_io.dump_save_text(disk_meta)), disk_meta)
        self.assertEqual(json.loads(history_io.dump_save_text(map_data)), map_data)
        self.assertEqual(map_screen.world.raw_json_data, {key: {"id": 7, "terrain": "plains"}})

    def test_full_save_dictionary_still_carries_multiplayer_province_snapshot(self):
        snapshot = queries.build_save_dict(sample_map_screen())
        self.assertEqual(snapshot["provinces"]["(7, 0, 0)"], {
            "owner": "Avaria",
            "cores": ["Avaria"],
            "is_coastal": True,
            "units": [{"type": "Infantry", "owner": "Avaria"}],
            "building_queue": [],
            "unit_queue": [{"type": "Infantry", "turns_left": 2}],
            "orders": [],
            "resources": {"Oil": 20},
            "buildings": ["Factory"],
        })

    def test_autosaves_hold_the_same_data_as_a_save_and_encode_each_map_picture_once(self):
        map_screen = sample_map_screen()
        map_screen.session.mode = LOCAL_PLAY
        map_screen.world.history = {"1": {"nation_data": {}, "provinces": {}}}
        map_screen.terrain_map = pygame.Surface((3, 2))
        map_screen.id_map = pygame.Surface((3, 2))
        map_screen.id_map.set_at((1, 1), (7, 0, 0))

        def written(**options):
            with tempfile.TemporaryDirectory() as directory:
                asyncio.run(save_map._write_save_files(map_screen, directory, **options))
                contents = {}
                for name in sorted(os.listdir(directory)):
                    path = os.path.join(directory, name)
                    if name.endswith(".png"):
                        contents[name] = pygame.image.tobytes(pygame.image.load(path), "RGB")
                    elif name == history_io.GZ_NAME:
                        contents[name] = history_io.read(directory)
                    else:
                        with open(path, encoding="utf-8") as handle:
                            contents[name] = json.load(handle)
                # Each save records its own time.
                del contents["meta.json"]["generated_at"]
                return contents

        manual = written()
        self.assertEqual(set(manual), {"meta.json", "map_data.json", history_io.GZ_NAME, "terrain.png", "id_map.png"})
        with mock.patch.object(save_map.pygame.image, "save", wraps=pygame.image.save) as encode:
            self.assertEqual(written(autosave=True), manual)
            self.assertEqual(written(autosave=True), manual)
            self.assertEqual(encode.call_count, 2)
            # Another map has its own pictures.
            map_screen.id_map = pygame.Surface((3, 2))
            self.assertNotEqual(written(autosave=True)["id_map.png"], manual["id_map.png"])

    def test_disk_save_writes_current_state_readably_without_meta_overlay(self):
        map_screen = sample_map_screen()
        map_screen.session.conversation_colors = {"Avaria": [12, 34, 56]}
        map_screen.session.mode = LOCAL_PLAY
        map_screen.world.history = {"1": {"nation_data": {}, "provinces": {}}}
        map_screen.political_map = object()
        map_screen.terrain_map = object()
        map_screen.id_map = object()
        map_screen.cores_map = object()
        map_screen.show_feedback = lambda _message: None

        with tempfile.TemporaryDirectory() as temporary:
            save_dir = os.path.join(temporary, "compact-save")
            os.makedirs(save_dir)
            for filename in ("political.png", "cores.png"):
                with open(os.path.join(save_dir, filename), "wb") as handle:
                    handle.write(b"stale cached overlay")
            with mock.patch.object(c, "SAVES_DIR", temporary), \
                 mock.patch.object(save_map.queries, "scrub_default_images"), \
                 mock.patch.object(save_map.pygame.image, "save") as image_save, \
                 mock.patch.object(save_map, "sync_persisted_dir"):
                asyncio.run(save_map.save_map_data(map_screen, "compact-save"))

            with open(os.path.join(save_dir, "meta.json"), encoding="utf-8") as handle:
                meta_text = handle.read()
            with open(os.path.join(save_dir, "map_data.json"), encoding="utf-8") as handle:
                map_data_text = handle.read()
            meta = json.loads(meta_text)
            map_data = json.loads(map_data_text)
            saved_history = history_io.read(save_dir)
            has_political_cache = os.path.exists(os.path.join(save_dir, "political.png"))
            has_cores_cache = os.path.exists(os.path.join(save_dir, "cores.png"))

        self.assertNotIn("provinces", meta)
        self.assertEqual(meta["conversation_colors"], {"Avaria": [12, 34, 56]})
        loaded = sample_map_screen()
        load_map._restore_session_properties(loaded, meta)
        self.assertEqual(loaded.session.conversation_colors, map_screen.session.conversation_colors)
        loaded.session.conversation_colors["Avaria"][0] = 99
        self.assertEqual(map_screen.session.conversation_colors, {"Avaria": [12, 34, 56]})
        self.assertEqual(meta["nation_data"], map_screen.world.nation_data)
        self.assertEqual(meta["date"], {
            "day": 15, "month": 5, "year": 1939, "total_turns": 12,
        })
        self.assertEqual(map_data["(7, 0, 0)"], map_screen.world.map_data[(7, 0, 0)])
        self.assertEqual(meta_text, history_io.dump_save_text(meta))
        self.assertEqual(map_data_text, history_io.dump_save_text(map_data))
        self.assertGreater(meta_text.count("\n"), 1)
        self.assertGreater(map_data_text.count("\n"), 1)
        self.assertEqual(saved_history, map_screen.world.history)
        self.assertFalse(has_political_cache)
        self.assertFalse(has_cores_cache)
        self.assertCountEqual(
            [os.path.basename(call.args[1]) for call in image_save.call_args_list],
            ["terrain.png", "id_map.png"],
        )
        self.assertFalse(map_screen.session.is_saving)

    def test_ironman_survives_disk_save_and_prevents_loading_stale_history(self):
        context = map_double()
        context.session.mode = LOCAL_PLAY
        context.world.ironman_mode = True
        context.world.time_manager.total_turns = 9
        context.terrain_map = context.id_map = save_map.pygame.Surface((2, 2))
        context.show_feedback = mock.Mock()
        history = {"3": {"date_str": "Past turn"}}
        context.world.history = history.copy()

        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(queries, "get_country_data", return_value={}), \
                mock.patch.object(queries, "get_settings", return_value={}), \
                mock.patch.object(save_map, "sync_persisted_dir"):
            for filename in (history_io.PLAIN_NAME, history_io.GZ_NAME):
                with open(os.path.join(directory, filename), "wb") as handle:
                    handle.write(b"stale")
            self.assertEqual(asyncio.run(save_map.save_map_data(context, overwrite=True, save_path=directory)), directory)
            for filename in (history_io.PLAIN_NAME, history_io.GZ_NAME):
                self.assertFalse(os.path.exists(os.path.join(directory, filename)))

            self.assertTrue(queries.read_saved_content_summary(directory)["ironman_mode"])
            history_io.write(directory, history)
            with mock.patch.object(history_io, "read", side_effect=AssertionError("Ironman skips reading history")):
                loaded = load_map.load_backend_state(directory, scenario_settings={}, skip_initial_income=True)
                self.assertTrue(loaded.world.ironman_mode)
                self.assertEqual(loaded.world.time_manager.total_turns, 9)
                self.assertEqual(loaded.world.history, {})
                with self.assertRaisesRegex(ValueError, "Ironman"):
                    load_map.load_backend_state(directory, scenario_settings={}, history_turn=3, skip_initial_income=True)
            with self.assertRaisesRegex(ValueError, "Ironman"):
                load_map.read_save_map_turns(directory)

            scenario = load_map.load_backend_state(directory, scenario_settings={}, is_scenario=True, skip_initial_income=True)
            self.assertFalse(scenario.world.ironman_mode)
            metadata, _map, _history = load_map.read_save_files(directory)
            del metadata["ironman_mode"]
            with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as handle:
                json.dump(metadata, handle)
            older = load_map.load_backend_state(directory, scenario_settings={}, history_turn=3, skip_initial_income=True)
            self.assertFalse(older.world.ironman_mode)
            self.assertEqual(older.world.time_manager.total_turns, 3)

    def test_built_in_maps_omit_regenerable_layers_and_empty_histories(self):
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for map_root in (os.path.join(project_root, "base_maps"),
                         os.path.join(project_root, "scenarios")):
            for current, dirnames, filenames in os.walk(map_root):
                # Custom editor maps are gitignored user data, outside this cleanup.
                dirnames[:] = [name for name in dirnames if name != "map_editor"]
                self.assertFalse(
                    {"political.png", "cores.png", "history.json", "history.json.gz"}
                    & set(filenames),
                    f"unexpected generated map artifact in {current}",
                )

    def test_zip_export_pretty_prints_existing_compact_json_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            source_dir = os.path.join(temporary, "source")
            os.makedirs(source_dir)
            meta = {"nation_data": {"Avaria": {"materials": 200}}, "date": {"year": 1939},
                    "values": list(range(100))}
            with open(os.path.join(source_dir, "meta.json"), "w", encoding="utf-8") as handle:
                handle.write(history_io.dump_compact_text(meta))
            with open(os.path.join(source_dir, "terrain.png"), "wb") as handle:
                handle.write(b"not json")

            archive_path = os.path.join(temporary, "export.zip")

            def export_without_ui(_name, produce, _parent=None, **_kwargs):
                produce(archive_path)
                return archive_path

            with mock.patch.object(file_exchange, "export_file", export_without_ui):
                file_exchange.export_dir_as_zip(source_dir, "export", (".zip",))

            with zipfile.ZipFile(archive_path) as archive:
                payload = archive.read("meta.json").decode("utf-8")
                binary_payload = archive.read("terrain.png")

        self.assertEqual(json.loads(payload), meta)
        self.assertEqual(payload, history_io.dump_save_text(meta))
        self.assertGreater(payload.count("\n"), 1)
        self.assertEqual(binary_payload, b"not json")

    def test_legacy_meta_and_history_province_overlays_still_apply(self):
        map_data = {
            "(7, 0, 0)": {"id": 7, "terrain": "plains", "owner": "Avaria", "units": []},
        }
        legacy_overlay = {
            "(7, 0, 0)": {"owner": "Borland", "units": [{"type": "Infantry"}]},
            "(99, 0, 0)": {"owner": "Ignored missing province"},
        }

        result = queries.map_data_with_saved_provinces(map_data, legacy_overlay)

        self.assertEqual(result["(7, 0, 0)"], {
            "id": 7, "terrain": "plains", "owner": "Borland",
            "units": [{"type": "Infantry"}],
        })
        self.assertEqual(map_data["(7, 0, 0)"], {
            "id": 7, "terrain": "plains", "owner": "Avaria", "units": [],
        })

    def test_selected_history_turn_supplies_provinces_without_current_meta_overlay(self):
        save_meta = {
            "nation_data": {"Current": {"materials": 5}},
            "date": {"day": 1, "month": 0, "year": 1940, "total_turns": 8},
        }
        history = {
            "3": {
                "nation_data": {"Historical": {"materials": 12}},
                "provinces": {"(7, 0, 0)": {"owner": "Historical"}},
                "day": 15,
                "month": 4,
                "year": 1939,
            },
            "9": {"nation_data": {}, "provinces": {}},
        }

        self.assertTrue(load_map._apply_history_snapshot(save_meta, history, 3))
        raw_map = {"(7, 0, 0)": {"id": 7, "terrain": "plains", "owner": "Current"}}
        queries.overlay_saved_province_data(raw_map, save_meta["provinces"])

        self.assertEqual(raw_map["(7, 0, 0)"], {
            "id": 7, "terrain": "plains", "owner": "Historical",
        })
        self.assertEqual(save_meta["nation_data"], {"Historical": {"materials": 12}})
        self.assertEqual(save_meta["date"], {
            "day": 15, "month": 4, "year": 1939, "total_turns": 3,
        })
        self.assertEqual(set(history), {"3"})


if __name__ == "__main__":
    unittest.main()
