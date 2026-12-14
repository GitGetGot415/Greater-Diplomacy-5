"""Regression coverage for creating and loading turn-history snapshots."""

import copy
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from data import queries
from data.map import history_io, load_map
from map_logic.ai import ai_personality
from map_logic.system32.turn_processor import snapshot_history
from screens.menus import load_game
from tests.stub_map_screen import map_double


class HistoryMechanicTests(unittest.TestCase):
    def setUp(self):
        self.map_screen = map_double(
            history={},
            time_manager=SimpleNamespace(
                total_turns=7,
                day=15,
                month_index=4,
                year=1939,
                get_date_string=lambda: "15 May, 1939 AD",
            ),
            nation_data={
                "Avaria": {
                    "materials": 200,
                    "research": {"infantry_type": 3},
                    "pending_deals": [{"clauses": [{"resource": "fuel", "amount": 4}]}],
                }
            },
            map_data={
                (7, 0, 0): {
                    "json_key": "(7, 0, 0)",
                    "owner": "Avaria",
                    "cores": ["Avaria"],
                    "is_coastal": True,
                    "units": [{"type": "Infantry", "owner": "Avaria"}],
                    "building_queue": [],
                    "unit_queue": [],
                    "orders": [],
                    "resources": {"Iron": 30, "Oil": 12},
                    "buildings": ["Factory"],
                }
            },
        )

    def test_snapshot_preserves_resource_mapping_and_nested_state(self):
        snapshot_history(self.map_screen)
        snapshot = self.map_screen.world.history["7"]

        self.assertEqual(snapshot["provinces"]["(7, 0, 0)"]["resources"],
                         {"Iron": 30, "Oil": 12})
        self.assertEqual(snapshot["nation_data"], self.map_screen.world.nation_data)

        # A later live-state mutation must not edit the historical turn.
        self.map_screen.world.map_data[(7, 0, 0)]["resources"]["Iron"] = 0
        self.map_screen.world.nation_data["Avaria"]["research"]["infantry_type"] = 9
        self.map_screen.world.nation_data["Avaria"]["pending_deals"][0]["clauses"][0]["amount"] = 99

        self.assertEqual(snapshot["provinces"]["(7, 0, 0)"]["resources"]["Iron"], 30)
        self.assertEqual(snapshot["nation_data"]["Avaria"]["research"]["infantry_type"], 3)
        self.assertEqual(
            snapshot["nation_data"]["Avaria"]["pending_deals"][0]["clauses"][0]["amount"],
            4,
        )

    def test_ironman_skips_snapshot_creation(self):
        self.map_screen.world.ironman_mode = True
        with mock.patch.object(queries, "build_saved_world_fields") as build:
            snapshot_history(self.map_screen)
        build.assert_not_called()
        self.assertEqual(self.map_screen.world.history, {})

    def test_history_round_trip_and_selected_turn_preserve_resources(self):
        snapshot_history(self.map_screen)
        history_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, history_dir, True)
        history_io.write(history_dir, self.map_screen.world.history)
        loaded_history = history_io.read(history_dir)

        save_meta = {
            "nation_data": {"Avaria": {"materials": 1}},
            "date": {"day": 1, "month": 0, "year": 1940, "total_turns": 8},
        }
        self.assertTrue(load_map._apply_history_snapshot(save_meta, loaded_history, 7))
        raw_map = {"(7, 0, 0)": {"id": 7, "terrain": "plains", "resources": {"Coal": 5}}}
        queries.overlay_saved_province_data(raw_map, save_meta["provinces"])

        self.assertEqual(raw_map["(7, 0, 0)"]["resources"], {"Iron": 30, "Oil": 12})

    def test_applying_history_does_not_alias_the_loaded_timeline(self):
        snapshot_history(self.map_screen)
        history = copy.deepcopy(self.map_screen.world.history)
        save_meta = {"date": {}}

        self.assertTrue(load_map._apply_history_snapshot(save_meta, history, 7))
        save_meta["nation_data"]["Avaria"]["research"]["infantry_type"] = 99
        save_meta["provinces"]["(7, 0, 0)"]["resources"]["Oil"] = 0

        self.assertEqual(history["7"]["nation_data"]["Avaria"]["research"]["infantry_type"], 3)
        self.assertEqual(history["7"]["provinces"]["(7, 0, 0)"]["resources"]["Oil"], 12)

    def test_selected_history_uses_its_own_llm_behavior(self):
        country = self.map_screen.world.nation_data
        self.assertEqual(ai_personality.llm_behavior(country, "Avaria"), "")
        ai_personality.set_llm_behavior(country, "Avaria", "Speak in rhyme.")
        snapshot_history(self.map_screen)
        ai_personality.set_llm_behavior(country, "Avaria", "Speak in binary.")
        save_meta = {"nation_data": country, "date": {}}

        self.assertTrue(load_map._apply_history_snapshot(save_meta, self.map_screen.world.history, 7))
        self.assertEqual(ai_personality.llm_behavior(save_meta["nation_data"], "Avaria"), "Speak in rhyme.")
        self.assertEqual(ai_personality.llm_behavior(country, "Avaria"), "Speak in binary.")

    def test_malformed_old_history_resources_do_not_erase_current_mapping(self):
        current = {"(7, 0, 0)": {"resources": {"Iron": 30}}}
        old_history = {"(7, 0, 0)": {"resources": ["Iron"]}}

        queries.overlay_saved_province_data(current, old_history)

        self.assertEqual(current["(7, 0, 0)"]["resources"], {"Iron": 30})

    def test_history_menu_uses_turn_dates_and_loads_the_selected_turn(self):
        menu = SimpleNamespace(managed_dir="fixture-saves", load_specific_save=mock.Mock())
        with mock.patch.object(history_io, "read_turn_dates", return_value={
                "10": "Later date", "2": "Earlier date"}) as read_dates, \
                mock.patch.object(history_io, "read", side_effect=AssertionError(
                    "The menu must not load the full timeline")), \
                mock.patch.object(load_game.pickers, "open_listbox_selector") as picker, \
                mock.patch.object(load_game.screen_runner, "run_loading") as loading:
            load_game.Load_Game.open_history_menu(menu, "fixture")
            read_dates.assert_not_called()
            steps = loading.call_args.args[0]
            next(steps)
            with self.assertRaises(StopIteration) as completed:
                next(steps)
            loading.call_args.kwargs["on_done"](completed.exception.value)
        read_dates.assert_called_once_with(load_game.os.path.join("fixture-saves", "fixture"))
        args = picker.call_args.args
        self.assertEqual(args[3], ["Turn 2: Earlier date", "Turn 10: Later date"])
        args[4]("Turn 10: Later date")
        menu.load_specific_save.assert_called_once_with("fixture", history_turn=10)


if __name__ == "__main__":
    unittest.main()
