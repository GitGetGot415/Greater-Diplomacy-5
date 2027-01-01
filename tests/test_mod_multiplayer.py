"""Players in one multiplayer game need the same gameplay mods, or the tournament host's approval."""

import json
import os
import tempfile
import unittest
from unittest import mock

from tests import app_harness
from tests.temp_mods import use_temp_mods, write_mod_file
from tests import test_realtime_multiplayer, test_tournament_moves

import data.constants as c
import mod_loader
from data.map import load_map, save_mods
from data.multiplayer.realtime.session import RealtimeClient, RealtimeConfig, RealtimeError, RealtimeServer, RealtimeSession
from data.multiplayer.tournament import files as tournament_files
from tests.tournament_fixtures import fast_tournament_crypto
from ui import dialogs
from ui.dialogs import pickers
from ui.panels import multiplayer_host_panel


def mod(mod_id="rules_mod", **data):
    return mod_loader.Mod(mod_id, "", data=data or {"rules": {"TRUCK_ATK": 9}})


def play_with(*mods):
    return mock.patch.object(mod_loader, "active_mods", return_value=list(mods))


class GameplayModTests(unittest.TestCase):
    def test_copies_differ_when_their_rules_or_code_differ(self):
        app_harness.boot()
        use_temp_mods(self)

        def copy_of(rules=5, text="Hello.", code="VALUE = 1\n"):
            mod_id = mod_loader.create_mod(f"Copy {len(mod_loader.mod_folders())}")
            path = mod_loader.mod_path(mod_id)
            write_mod_file(mod_id, "data/rules.json", {"TRUCK_ATK": rules})
            write_mod_file(mod_id, "data/text.json", {"TIMEOUT": text})
            os.makedirs(os.path.join(path, "code"))
            with open(os.path.join(path, "code", "main.py"), "wb") as f:
                f.write(code.encode())
            read = mod_loader.read_mod(path)
            self.assertIsNone(read.error)
            return read.gameplay_hash

        first = copy_of()
        self.assertEqual(copy_of(text="Goodbye."), first)
        self.assertEqual(copy_of(code="VALUE = 1\r\n"), first)
        self.assertNotEqual(copy_of(rules=6), first)
        self.assertNotEqual(copy_of(code="VALUE = 2\n"), first)

    def test_names_from_another_player_cannot_break_the_message(self):
        for mods in (None, "text", {}, 5):
            self.assertEqual(mod_loader.mod_names(mods), "unknown mods")
        self.assertEqual(mod_loader.mod_names([]), "no mods")
        self.assertEqual(mod_loader.mod_names([{"id": "Tanks"}, 5]), "Tanks, unknown mod")
        self.assertLess(len(mod_loader.mod_names([{"id": "x" * 10000}] * 1000)), 1000)


class RealtimeModTests(unittest.TestCase):
    def setUp(self):
        session = RealtimeSession(RealtimeConfig("test", {}, max_players=4), ["A", "B", "C", "D"], "Host", test_realtime_multiplayer.Driver())
        self.server = RealtimeServer(session, "unused-cert", "unused-key")

    def join(self, action="join", **payload):
        return self.server._handle_message(None, {"type": action, "payload": {"name": "Guest", "password": "", **payload}})

    @staticmethod
    def first_message(action, payload):
        """What a guest's game sends for a join or a reconnect."""
        client = RealtimeClient({"session": "s"})
        client.socket = object()
        with mock.patch.object(client, "_start_sender"):
            client.send(action, payload)
        return client._outbound.get()[1]

    def test_a_guest_needs_the_hosts_gameplay_mods(self):
        guests = {"same": ([mod()], True), "none": ([], False), "changed": ([mod(rules={"TRUCK_ATK": 1})], False),
                  "extra": ([mod(), mod("second")], False),
                  "cosmetic": ([mod(), mod("looks", text={"TIMEOUT": "Bye."})], True)}
        for name, (mods, accepted) in guests.items():
            with self.subTest(guest=name):
                with play_with(*mods):
                    payload = self.first_message("join", {"name": name})
                with play_with(mod()):
                    if accepted:
                        result, player_id = self.join(**payload)
                        self.server.session.disconnect(player_id)
                        self.join("reconnect", reconnect_token=result["reconnect_token"], **payload)
                        with self.assertRaisesRegex(RealtimeError, "host plays with rules_mod"):
                            self.join("reconnect", reconnect_token=result["reconnect_token"], mods=[])
                    else:
                        with self.assertRaisesRegex(RealtimeError, "host plays with rules_mod"):
                            self.join(**payload)

    def test_a_modded_guest_cannot_join_a_host_without_mods(self):
        for mods in ([{"id": "x"}], "text", None):
            with self.subTest(mods=mods), self.assertRaisesRegex(RealtimeError, "host plays with no mods"):
                self.join(mods=mods)


@fast_tournament_crypto()
class TournamentModTests(unittest.TestCase):
    keys = test_tournament_moves.TournamentMoveTests.keys
    write_move = test_tournament_moves.TournamentMoveTests.write_move
    import_moves = test_tournament_moves.TournamentMoveTests.import_moves
    player_data = test_tournament_moves.TournamentMoveTests.player_data

    def move(self, directory, host, *mods):
        with play_with(*mods):
            data = self.player_data(host, mods=mod_loader.gameplay_mods(),
                                    player_intents=[{"type": "country_preferences", "conscription_slider": 0.25}])
        return self.write_move(directory, "move.gd5move", "Leader", data)

    def test_the_host_approves_a_move_made_with_other_mods(self):
        for name, player, host_mods in (("player", [mod()], []), ("host", [], [mod()]), ("copy", [mod(rules={"TRUCK_ATK": 5})], [mod()])):
            with self.subTest(modded=name), tempfile.TemporaryDirectory() as directory, play_with(*host_mods):
                host = test_tournament_moves.Host()
                path = self.move(directory, host, *player)
                held = self.import_moves(host, [path])
                self.assertEqual((held["loaded"], held["rejections"][0]["override"]), (0, "mods"))
                self.assertEqual(host.session.submitted_moves, set())
                accepted = self.import_moves(host, [path], accept_other_mods=True)
                self.assertEqual(accepted["loaded"], 1, accepted["rejections"])

    def test_the_same_mods_need_no_approval(self):
        with tempfile.TemporaryDirectory() as directory, play_with(mod()):
            host = test_tournament_moves.Host()
            summary = self.import_moves(host, [self.move(directory, host, mod())])
        self.assertEqual(summary["loaded"], 1, summary["rejections"])

    def test_mod_data_goes_only_to_the_host(self):
        host = test_tournament_moves.Host()
        host.world.mod_data = {"rules_mod": {"secret": 1}}
        with tempfile.TemporaryDirectory() as directory, play_with(mod()), \
                mock.patch.object(c, "TOURNAMENT_SAVES_DIR", directory), \
                mock.patch.object(tournament_files, "run_with_progress", test_tournament_moves.synchronous_progress):
            path = os.path.join(directory, "turn.gd5tour")
            tournament_files.export_tournament(host, path, "host-key", self.keys)
            for key, wanted in (("host-key", host.world.mod_data), (self.keys["Leader"], None), (c.TOURNAMENT_SPECTATOR_KEY, None)):
                with self.subTest(key=key):
                    loaded = tournament_files.load_tournament(path, key)
                    self.assertTrue(loaded[0], loaded[-1])
                    with open(os.path.join(loaded[3], "meta.json"), encoding="utf-8") as f:
                        self.assertEqual(json.load(f).get("mod_data"), wanted)
                    with play_with():
                        self.assertEqual(load_map.load_warnings(loaded[3]), (None, save_mods.DifferentMods([{"id": "rules_mod", "note": "not installed, no copy in this save"}], [])))

    def test_the_host_panel_asks_before_it_loads_the_move(self):
        for choice in (False, True):
            with self.subTest(choice=choice), tempfile.TemporaryDirectory() as directory, \
                    mock.patch.object(tournament_files, "run_with_progress",
                                      lambda items, work, _title, record: [record(work(item)) for item in items]):
                host = test_tournament_moves.Host()
                host.multiplayer_host_mode = True
                host.session.multiplayer_keys_dict = self.keys
                host.show_feedback = mock.Mock()
                host.refresh_all_maps = mock.Mock()
                path = self.move(directory, host, mod())
                with mock.patch.object(pickers, "open_file_browser",
                                       lambda *args, **options: options["on_result"]([path])), \
                        mock.patch.object(dialogs, "show_message", lambda *args, **options: options["on_result"]()), \
                        mock.patch.object(dialogs, "ask_yes_no") as ask:
                    multiplayer_host_panel.load_multiplayer_moves(host, mock.Mock())
                    self.assertIn("rules_mod", ask.call_args.args[1])
                    ask.call_args.kwargs["on_result"](choice)
                self.assertEqual(bool(host.session.submitted_moves), choice)


if __name__ == "__main__":
    unittest.main()
