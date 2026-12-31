"""Autosave timing, replacement, failure handling, and incremental history encoding."""

import asyncio
import copy
import json
import os
import tempfile
import unittest
from unittest import mock

from tests.stub_map_screen import map_double
import data.constants as c
from data.map import history_io, save_map
from data.session_state import LOCAL_PLAY, MAP_EDITOR, REALTIME, TOURNAMENT


class AutosaveTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = temporary.name
        self.game = map_double(mode=LOCAL_PLAY)
        self.fail_with = None
        for patcher in (mock.patch.object(c, "SAVES_DIR", self.root),
                        mock.patch.object(c, "AUTOSAVE_INTERVAL_TURNS", 3),
                        mock.patch.object(save_map, "sync_persisted_dir"),
                        mock.patch.object(save_map, "_write_save_files", side_effect=self.write_files)):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def write_files(self, game, path, *, autosave):
        self.assertTrue(autosave)
        self.assertTrue(game.session.is_saving)
        with open(os.path.join(path, "turn.txt"), "w") as handle:
            handle.write(str(game.world.time_manager.total_turns))
        if self.fail_with:
            raise self.fail_with

    def play_to(self, turn):
        self.game.world.time_manager.total_turns = turn
        asyncio.run(save_map.autosave(self.game))

    def saves(self):
        """Turn stored in each folder of the saves directory."""
        result = {}
        for name in os.listdir(self.root):
            with open(os.path.join(self.root, name, "turn.txt")) as handle:
                result[name] = int(handle.read())
        return result

    def test_saves_when_the_interval_has_passed_since_the_load_or_last_autosave(self):
        self.game.session.last_autosave_turn = 10
        saved = []
        for turn in range(10, 20):
            self.play_to(turn)
            if self.game.session.last_autosave_turn == turn and turn != 10:
                saved.append(turn)
        self.assertEqual(saved, [13, 16, 19])
        self.assertFalse(self.game.session.is_saving)

    def test_a_new_autosave_replaces_the_previous_one(self):
        for turn in (3, 6):
            self.play_to(turn)
            self.assertEqual(self.saves(), {c.AUTOSAVE_NAME: turn})

    def test_a_renamed_autosave_is_kept(self):
        self.play_to(3)
        os.rename(os.path.join(self.root, c.AUTOSAVE_NAME), os.path.join(self.root, "Kept"))
        for turn in (6, 9):
            self.play_to(turn)
        self.assertEqual(self.saves(), {c.AUTOSAVE_NAME: 9, "Kept": 3})

    def test_a_failure_keeps_the_autosave_and_retries_next_turn(self):
        self.play_to(3)
        self.fail_with = OSError("disk full")
        self.play_to(6)
        self.assertIn("disk full", self.game.session.autosave_error)
        self.assertEqual(self.saves(), {c.AUTOSAVE_NAME: 3})
        self.assertFalse(self.game.session.is_saving)
        self.fail_with = None
        self.play_to(7)
        self.assertEqual(self.game.session.autosave_error, "")
        self.assertEqual(self.saves(), {c.AUTOSAVE_NAME: 7})

    def test_a_failed_replacement_puts_the_previous_autosave_back(self):
        self.play_to(3)
        replace = os.replace

        def fail_for_new_save(source, target):
            if os.path.basename(source) == "new":
                raise OSError("folder in use")
            replace(source, target)

        with mock.patch.object(save_map.os, "replace", side_effect=fail_for_new_save):
            self.play_to(6)
        self.assertIn("folder in use", self.game.session.autosave_error)
        self.assertEqual(self.saves(), {c.AUTOSAVE_NAME: 3})

    def test_cancelling_keeps_the_autosave(self):
        self.play_to(3)
        self.fail_with = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            self.play_to(6)
        self.assertEqual(self.saves(), {c.AUTOSAVE_NAME: 3})
        self.assertFalse(self.game.session.is_saving)

    def test_files_from_an_interrupted_autosave_are_discarded(self):
        leftover = os.path.join(self.root, c.AUTOSAVE_WORK_DIR, "new")
        os.makedirs(leftover)
        with open(os.path.join(leftover, "partial.json"), "w") as handle:
            handle.write("{")
        self.play_to(3)
        self.assertEqual(os.listdir(self.root), [c.AUTOSAVE_NAME])
        self.assertEqual(os.listdir(os.path.join(self.root, c.AUTOSAVE_NAME)), ["turn.txt"])

    def test_only_local_play_autosaves(self):
        for mode in (MAP_EDITOR, TOURNAMENT, REALTIME):
            with self.subTest(mode=mode):
                self.game.session.mode = mode
                self.play_to(50)
                self.assertEqual(os.listdir(self.root), [])


class HistoryEncoderTests(unittest.TestCase):
    def history(self, turns):
        return {str(turn): {"date_str": f"Day {turn}",
                            "nation_data": {"A": {"materials": turn, "inbox": [{"id": i} for i in range(turn, 0, -1)]}}}
                for turn in range(1, turns + 1)}

    def written(self, history, encoder=None):
        with tempfile.TemporaryDirectory() as directory:
            path = history_io.write(directory, history, encoder=encoder)
            with open(path, "rb") as handle:
                data = handle.read()
            self.assertEqual(history_io.read(directory), history)
        return data

    def test_later_saves_encode_only_new_turns_and_match_a_full_write(self):
        history = self.history(6)
        encoder = history_io.HistoryEncoder()
        self.written(dict(list(history.items())[:4]), encoder)
        with mock.patch.object(history_io, "_snapshot_delta", wraps=history_io._snapshot_delta) as compare:
            incremental = self.written(history, encoder)
            compared = [call.args[1] for call in compare.call_args_list if "date_str" in str(call.args[1])[:20]]
        self.assertFalse(any(snapshot is history[turn] for snapshot in compared for turn in "1234"))
        self.assertEqual(json.loads(history_io.gzip.decompress(incremental)),
                         json.loads(history_io.gzip.decompress(self.written(history))))

    def test_replaced_or_removed_turns_restart_the_encoding(self):
        history = self.history(5)
        encoder = history_io.HistoryEncoder()
        self.written(history, encoder)
        replaced = dict(history)
        replaced["3"] = copy.deepcopy(history["3"])
        replaced["3"]["nation_data"]["A"]["materials"] = 999
        self.written(replaced, encoder)
        self.written({"1": history["1"]}, encoder)

    def loaded(self, history, encoder, **options):
        """Write this history as another game does, then load it for the encoder's game."""
        with tempfile.TemporaryDirectory() as directory:
            history_io.write(directory, history, **options)
            return history_io.read(directory, encoder)

    def test_the_first_save_after_a_load_encodes_only_new_turns(self):
        history = self.history(6)
        encoder = history_io.HistoryEncoder()
        loaded = self.loaded(dict(list(history.items())[:4]), encoder)
        loaded.update({turn: history[turn] for turn in "56"})
        with mock.patch.object(history_io, "_snapshot_delta", wraps=history_io._snapshot_delta) as compare:
            self.written(loaded, encoder)
        compared = [call.args[1] for call in compare.call_args_list]
        self.assertFalse(any(snapshot is loaded[turn] for snapshot in compared for turn in "1234"))
        self.assertTrue(all(any(snapshot is loaded[turn] for snapshot in compared) for turn in "56"))

    def test_a_changed_loaded_history_is_encoded_again(self):
        def remove_turns(history, _encoder):
            for turn in "34":
                del history[turn]

        def change_turn(history, encoder):
            history["2"]["nation_data"]["A"]["materials"] = 999
            encoder.forget(history["2"])

        for name, change in (("removed turns", remove_turns), ("changed turn", change_turn)):
            with self.subTest(change=name):
                encoder = history_io.HistoryEncoder()
                history = self.loaded(self.history(4), encoder)
                change(history, encoder)
                self.written(history, encoder)

    def test_older_history_files_are_encoded_again_after_a_load(self):
        history = self.history(4)
        with tempfile.TemporaryDirectory() as directory:
            for name, payload in (("full snapshots", history), ("other spacing", history_io.encode_history(history))):
                with self.subTest(file=name):
                    with history_io.gzip.open(os.path.join(directory, history_io.GZ_NAME), "wt") as handle:
                        json.dump(payload, handle)
                    encoder = history_io.HistoryEncoder()
                    self.written(history_io.read(directory, encoder), encoder)
        encoder = history_io.HistoryEncoder()
        self.written(self.loaded(history, encoder, compress=False), encoder)

    def test_a_failed_encoding_does_not_affect_the_next_save(self):
        history = self.history(4)
        encoder = history_io.HistoryEncoder()
        self.written({"1": history["1"]}, encoder)
        with mock.patch.object(history_io, "_snapshot_delta", side_effect=ValueError("fixture failure")):
            with self.assertRaisesRegex(ValueError, "fixture failure"):
                self.written(history, encoder)
        self.written(history, encoder)


if __name__ == "__main__":
    unittest.main()
