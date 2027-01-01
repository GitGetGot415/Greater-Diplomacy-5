"""Tournament archive size, compatibility, and recipient state coverage."""

import base64
import copy
import gzip
import hashlib
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest import mock

import pygame
from cryptography.fernet import Fernet

from data import constants as c, migrations, queries
from data.multiplayer.tournament import files as io
from data.map import history_io
from tests.test_tournament_moves import Host, country
from tests.stub_map_screen import synchronous_progress
from tests.tournament_fixtures import fast_tournament_crypto


class TournamentArchiveTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        for patcher in (
                mock.patch.object(c, "TOURNAMENT_SAVES_DIR", str(self.root)),
                mock.patch.object(io, "run_with_progress", synchronous_progress),
                mock.patch.object(queries, "datetime")):
            patcher.start()
            self.addCleanup(patcher.stop)
        queries.datetime.now.return_value.isoformat.return_value = "fixture-export-time"
        self.host = Host()
        self.keys = {f"Country{index}": f"player-key-{index}" for index in range(8)}
        self.host.world.nation_data = {country_id: country(name=country_id) for country_id in self.keys}
        self.host.session.player_country = next(iter(self.keys))
        self.host.session.active_players = list(self.keys)
        self.host.session.current_player_index = 0
        self.host.world.loop_map = False
        self.host.world.scenario_settings = {"fog_of_war": True}
        self.host.world.script_variables = []
        self.host.world.default_research = None
        self.host.world.map_data = {
            (index, 0, 0): {
                "id": index, "json_key": str(index), "owner": country_id,
                "neighbors": [], "center": [index, 0], "units": [],
                "building_queue": [{"fixture": country_id}], "unit_queue": [],
                "orders": [], "resources": {"fixture": index}, "buildings": [],
            }
            for index, country_id in enumerate(self.keys, start=1)
        }
        self.host.world.raw_json_data = {
            row["json_key"]: copy.deepcopy(row) for row in self.host.world.map_data.values()}
        # Random pixels resist compression and expose repeated image payloads.
        rng = random.Random(1923)
        pixels = rng.randbytes(128 * 128 * 3)
        self.host.terrain_map = pygame.image.frombytes(pixels, (128, 128), "RGB")
        self.host.id_map = self.host.terrain_map.copy()
        self.host.political_map = self.host.terrain_map.copy()
        self.host.cores_map = self.host.terrain_map.copy()
        self.host.world.history = {"0": {"nation_data": {"private_old_turn": True}}}
        for index, data in enumerate(self.host.world.nation_data.values()):
            data["inbox"] = [{"private": index}]
            data["research"] = {"fixture": index}
            data["custom_field"] = {"nested": [None, True, "retained"]}

    def export(self, name="turn.gd5tour", keys=None):
        path = self.root / name
        io.export_tournament(self.host, str(path), "host-key", self.keys if keys is None else keys)
        return path, json.loads(path.read_text())

    def entry(self, payload, key):
        return payload["verification_table"][io.key_index(key, io.read_key_salt(payload))]

    def reseal(self, path, payload):
        """Write a payload the host changed on purpose, with a new host MAC."""
        payload[io.HOST_MAC_FIELD] = io.host_mac(payload, "host-key", self.host.session.multiplayer_session_key)
        path.write_text(json.dumps(payload))

    def load_snapshot(self, path, key):
        loaded = io.load_tournament(str(path), key)
        self.assertTrue(loaded[0], loaded[-1])
        directory = Path(loaded[3])
        result = json.loads((directory / "meta.json").read_text())
        result["_raw_map_data"] = json.loads((directory / "map_data.json").read_text())
        result["_images"] = {
            name: base64.b64encode((directory / name).read_bytes()).decode()
            for name in ("terrain.png", "id_map.png")}
        return loaded, result

    @fast_tournament_crypto()
    def test_hosts_and_country_players_load_one_shared_snapshot(self):
        original_raw = copy.deepcopy(self.host.world.raw_json_data)
        path, payload = self.export()
        self.assertEqual(set(payload), {
            io.KEY_SALT_FIELD, "verification_table", "game_data", "spectator_game_data", "history", io.HOST_MAC_FIELD})
        canonical = io.decrypt_dict(payload["game_data"], self.host.session.multiplayer_session_key)
        _, restored = self.load_snapshot(path, "host-key")
        self.assertEqual(restored, canonical)
        _, restored = self.load_snapshot(path, c.TOURNAMENT_SPECTATOR_KEY)
        self.assertEqual(restored, io.build_tournament_spectator_save(self.host, canonical))
        for country_id, key in self.keys.items():
            with self.subTest(country=country_id):
                loaded, restored = self.load_snapshot(path, key)
                self.assertEqual(restored, canonical)
                self.assertEqual(loaded[1:3], ("PLAYER", country_id))
                self.assertEqual(loaded[6], self.host.session.multiplayer_session_key)
                self.assertEqual(loaded[4], {})
                session = io.decrypt_dict(self.entry(payload, key)["enc_session"], key)
                self.assertEqual(session, {"sk": self.host.session.multiplayer_session_key})
        self.assertEqual(self.host.world.raw_json_data, original_raw)
        self.assertFalse(io.load_tournament(str(path), "invalid-key")[0])

    def test_spectator_and_player_views_strip_the_same_private_fields(self):
        country_id = self.host.session.player_country
        country = self.host.world.nation_data[country_id]
        country.update(materials=7, research={"fixture": 1}, inbox=["private"], peace_choices={"private": True},
                       draft_lists={"Country1": ["private"]}, armies=[{"name": "private"}],
                       automation={"private": True}, queued_ai_actions=["private"])
        saved = queries.build_save_dict(self.host)
        before = copy.deepcopy(saved)

        projected = io.build_tournament_spectator_save(self.host, saved)
        player_view = queries.player_snapshot_projection(self.host, saved, "Country1")

        self.assertEqual(saved, before)
        self.assertEqual(projected["player_country"], c.TOURNAMENT_SPECTATOR)
        for view in (projected, player_view):
            private = {field for field in queries.PRIVATE_COUNTRY_FIELDS
                       if field in view["nation_data"][country_id]}
            self.assertEqual(private, set())
        # Fog hides every province from a viewer without a country.
        for record in projected["provinces"].values():
            self.assertEqual((record["units"], record["building_queue"], record["resources"]), ([], [], {}))

        self.host.presentation_enabled = False  # The double has no map layers to refresh.
        io.strip_sensitive_data_for_viewer(self.host, c.TOURNAMENT_SPECTATOR)

        self.assertEqual(self.host.session.player_country, c.TOURNAMENT_SPECTATOR)
        for loaded_country in self.host.world.nation_data.values():
            self.assertEqual({field for field in queries.PRIVATE_COUNTRY_FIELDS if field in loaded_country}, set())

    @fast_tournament_crypto()
    def test_host_supply_is_delivered_for_units_visible_to_each_player(self):
        owner, other = list(self.keys)[:2]
        province = next(row for row in self.host.world.map_data.values() if row["owner"] == owner)
        deployment = next(row for row in self.host.world.map_data.values() if row["owner"] == other)
        unit = {"type": "Supply fixture", "owner": owner, "unit_id": "supply-fixture", "health": 100, "max_health": 100}
        deployed = dict(unit, unit_id="deployed-fixture")
        province["units"].append(unit)
        deployment["units"].append(deployed)
        with mock.patch.object(queries, "get_live_unit_upkeep", return_value=dict.fromkeys(c.ECON_RESOURCE_KEYS, 100)):
            supply = queries.SupplySnapshot(self.host)
            expected = {record["unit_id"]: supply.fractions(record) for record in (unit, deployed)}
            path, payload = self.export()
        entry = self.entry(payload, self.keys[owner])
        self.assertEqual(queries.normalize_supply_projection(io.decrypt_dict(entry["enc_player_supply"], self.keys[owner])), expected)
        self.assertIsNone(io.decrypt_dict(entry["enc_player_supply"], self.keys[other]))
        _, restored = self.load_snapshot(path, self.keys[owner])
        self.assertEqual(queries.normalize_supply_projection(restored["player_supply"]), expected)
        _, restored = self.load_snapshot(path, self.keys[other])
        self.assertEqual(queries.normalize_supply_projection(restored["player_supply"]),
                         {deployed["unit_id"]: expected[deployed["unit_id"]]})
        _, restored = self.load_snapshot(path, "host-key")
        self.assertNotIn("player_supply", restored)

    @fast_tournament_crypto()
    def test_public_unfogged_archive_shows_supply_and_visible_cargo(self):
        owner = next(iter(self.keys))
        province = next(row for row in self.host.world.map_data.values() if row["owner"] == owner)
        unit = {"type": "Supply fixture", "owner": owner, "unit_id": "supply-fixture", "health": 100, "max_health": 100}
        cargo = dict(unit, unit_id="cargo-fixture", order={"type": "MOVE", "path": []})
        plane = dict(unit, type="Transport fixture", unit_id="transport-fixture", air_cargo=[cargo])
        province["units"] = [unit, plane]
        self.host.world.scenario_settings["fog_of_war"] = False

        with (mock.patch.object(queries, "get_live_unit_upkeep", return_value=dict.fromkeys(c.ECON_RESOURCE_KEYS, 100)),
              mock.patch.object(queries, "get_unit_library", return_value={"Transport fixture": {"air_role": "transport"}})):
            expected = queries.SupplySnapshot(self.host).fractions(unit)
            path, _ = self.export()

        _, restored = self.load_snapshot(path, c.TOURNAMENT_SPECTATOR_KEY)
        self.assertEqual(queries.normalize_supply_projection(restored["player_supply"]), {unit["unit_id"]: expected})
        public_plane = restored["provinces"][province["json_key"]]["units"][1]
        public_cargo, = public_plane["air_cargo"]
        self.assertEqual(public_cargo["unit_id"], cargo["unit_id"])
        self.assertNotIn("order", public_cargo)

    @fast_tournament_crypto()
    def test_snapshot_stores_current_provinces_once_and_regenerates_overlays(self):
        path, payload = self.export()
        snapshot = io.decrypt_dict(payload["game_data"], self.host.session.multiplayer_session_key)
        self.assertIsNone(payload["history"])
        self.assertEqual(set(snapshot["_images"]), {"terrain.png", "id_map.png"})
        for key, province in snapshot["provinces"].items():
            self.assertFalse(set(province) & set(snapshot["_raw_map_data"][key]))
        expected = queries.map_data_with_saved_provinces(self.host.world.raw_json_data, snapshot["provinces"])
        self.assertEqual(queries.map_data_with_saved_provinces(
            snapshot["_raw_map_data"], snapshot["provinces"]), expected)
        loaded, _ = self.load_snapshot(path, "host-key")
        for name in ("terrain.png", "id_map.png"):
            self.assertEqual((Path(loaded[3]) / name).read_bytes()[:8], b'\x89PNG\r\n\x1a\n')

    @fast_tournament_crypto()
    def test_load_ignores_legacy_history_and_uses_a_new_folder_for_each_load(self):
        path, payload = self.export()
        payload["history"] = io.encrypt_dict(self.host.world.history, self.host.session.multiplayer_session_key)
        self.reseal(path, payload)
        # A folder from an earlier load, as older releases left it.
        stale = self.root / "temp_load"
        stale.mkdir()
        for name in (history_io.GZ_NAME, history_io.PLAIN_NAME, "political.png", "cores.png"):
            (stale / name).write_bytes(b"stale data")
        directories = set()
        for key in ("host-key", next(iter(self.keys.values())), c.TOURNAMENT_SPECTATOR_KEY):
            loaded, _ = self.load_snapshot(path, key)
            directory = Path(loaded[3])
            self.assertEqual(directory.parent, self.root)
            self.assertNotIn(directory, directories | {stale})
            directories.add(directory)
            self.assertEqual(history_io.read(directory), {})
            for name in (history_io.GZ_NAME, history_io.PLAIN_NAME, "political.png", "cores.png"):
                self.assertFalse((directory / name).exists())

    @fast_tournament_crypto()
    def test_archive_has_no_fast_key_hashes_and_older_archives_still_load(self):
        path, payload = self.export()
        keys = ["host-key", c.TOURNAMENT_SPECTATOR_KEY, *self.keys.values()]
        for key in keys:
            self.assertNotIn(migrations.legacy_key_index(key), payload["verification_table"])
        # An archive from an older release has SHA-256 indexes, no key salt, and no host MAC.
        legacy = {name: value for name, value in payload.items() if name not in (io.KEY_SALT_FIELD, io.HOST_MAC_FIELD)}
        legacy["verification_table"] = {migrations.legacy_key_index(key): self.entry(payload, key) for key in keys}
        path.write_text(json.dumps(legacy))
        for key in keys:
            with self.subTest(key=key):
                loaded, _ = self.load_snapshot(path, key)
                # Its SHA-256 indexes are not cached, so the next export indexes every key again.
                self.assertEqual(loaded[7], {})

    @fast_tournament_crypto()
    def test_host_rejects_an_archive_changed_after_export(self):
        _, older = self.export("older.gd5tour")
        path, current = self.export()
        first_country = next(iter(self.keys))
        changes = {
            "older game data": dict(current, game_data=older["game_data"]),
            "older spectator data": dict(current, spectator_game_data=older["spectator_game_data"]),
            "removed player": dict(current, verification_table={
                index: entry for index, entry in current["verification_table"].items()
                if entry.get("country_id") != first_country}),
            "no MAC": {name: value for name, value in current.items() if name != io.HOST_MAC_FIELD},
            "wrong MAC": dict(current, host_mac="\u00e9" + current[io.HOST_MAC_FIELD][1:]),
        }
        for label, changed in changes.items():
            with self.subTest(change=label):
                path.write_text(json.dumps(changed))
                loaded = io.load_tournament(str(path), "host-key")
                self.assertFalse(loaded[0])
                self.assertIn("changed", loaded[-1])
        path.write_text(json.dumps(current))
        self.load_snapshot(path, "host-key")

    def test_nested_archive_is_rejected_and_oversized_archive_needs_approval(self):
        path = self.root / "bad.gd5tour"
        path.write_text("[" * 100_000 + "]" * 100_000)
        self.assertEqual(io.load_tournament(str(path), "host-key")[-1], "Invalid file format")
        path.write_text(json.dumps({"verification_table": {}}))
        within_limit = io.load_tournament(str(path), "host-key")
        with mock.patch.object(io, "MAX_TOURNAMENT_FILE_BYTES", path.stat().st_size - 1):
            with self.assertRaises(migrations.PayloadTooLargeError):
                io.load_tournament(str(path), "host-key")
            # After the player confirms, the file gets the same checks as a file within the limit.
            self.assertEqual(io.load_tournament(str(path), "host-key", allow_large=True), within_limit)
        # A failed load leaves no folder behind.
        self.assertEqual([item.name for item in self.root.iterdir()], ["bad.gd5tour"])

    @fast_tournament_crypto()
    def test_oversized_record_loads_only_after_approval(self):
        path, _payload = self.export()
        with mock.patch.object(io, "MAX_TOURNAMENT_RECORD_BYTES", 1024):
            with self.assertRaises(migrations.PayloadTooLargeError):
                io.load_tournament(str(path), "host-key")
            loaded = io.load_tournament(str(path), "host-key", allow_large=True)
        self.assertTrue(loaded[0], loaded[-1])

    def test_compression_is_lossless_and_legacy_ciphertext_remains_supported(self):
        data = {"fixture": [{"text": "repeated message " * 100, "values": [None, True, 1, 1.5]}] * 50}
        compressed = io.encrypt_dict(data, "fixture-key", compress=True)
        plain = io.encrypt_dict(data, "fixture-key")
        self.assertLess(len(compressed) * 5, len(plain))
        self.assertEqual(io.decrypt_dict(compressed, "fixture-key"), data)
        self.assertEqual(io.decrypt_dict(plain, "fixture-key"), data)
        self.assertIsNone(io.decrypt_dict(compressed, "wrong-key"))
        salt_text, token = compressed.split(":", 1)
        salt = base64.urlsafe_b64decode(salt_text)
        cipher = Fernet(io.generate_fernet_key_from_password("fixture-key", salt))
        plaintext = cipher.decrypt(token.encode())
        self.assertEqual(json.loads(gzip.decompress(plaintext)), data)
        corrupt = salt_text + ":" + cipher.encrypt(b'\x1f\x8bcorrupt gzip').decode()
        self.assertIsNone(io.decrypt_dict(corrupt, "fixture-key"))

    def test_production_password_derivation_keeps_its_work_factor(self):
        password, salt = "fixture-key", b"fixture-salt"
        expected = base64.urlsafe_b64encode(hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, 200_000))
        self.assertEqual(io.generate_fernet_key_from_password(password, salt), expected)

    def test_rule_crypto_fixture_checks_keys_and_restores_production_derivation(self):
        production_derivation = io.generate_fernet_key_from_password
        with fast_tournament_crypto():
            self.assertIsNot(io.generate_fernet_key_from_password, production_derivation)
            token = io.encrypt_dict({"fixture": True}, "right-key")
            self.assertEqual(io.decrypt_dict(token, "right-key"), {"fixture": True})
            self.assertIsNone(io.decrypt_dict(token, "wrong-key"))
            self.assertNotEqual(io.generate_fernet_key_from_password("right-key", b"first-salt"),
                                io.generate_fernet_key_from_password("right-key", b"other-salt"))
        self.assertIs(io.generate_fernet_key_from_password, production_derivation)

    def test_compression_does_not_expand_small_tournament_payloads(self):
        data = {"a": 1}
        plain = io.encrypt_dict(data, "fixture-key")
        compressed = io.encrypt_dict(data, "fixture-key", compress=True)
        self.assertEqual(len(compressed), len(plain))
        self.assertEqual(io.decrypt_dict(compressed, "fixture-key"), data)

    @fast_tournament_crypto()
    def test_legacy_uncompressed_snapshot_loads_for_all_recipients(self):
        path, payload = self.export()
        for field, key in (("game_data", self.host.session.multiplayer_session_key),
                           ("spectator_game_data", c.TOURNAMENT_SPECTATOR_KEY)):
            payload[field] = io.encrypt_dict(io.decrypt_dict(payload[field], key), key)
        self.reseal(path, payload)
        for key in ("host-key", next(iter(self.keys.values())), c.TOURNAMENT_SPECTATOR_KEY):
            loaded, snapshot = self.load_snapshot(path, key)
            self.assertTrue(loaded[0])
            self.assertEqual(snapshot["date"]["total_turns"], self.host.world.time_manager.total_turns)

    @fast_tournament_crypto()
    def test_more_players_and_repeated_exports_add_only_key_records(self):
        first_country = next(iter(self.keys))
        single_path, single = self.export("single.gd5tour", {first_country: self.keys[first_country]})
        full_path, full = self.export()
        next_path, repeated = self.export("again.gd5tour")
        # These fields contain the whole map. Their size must not depend on
        # the number of country keys or earlier exports.
        for field in ("game_data", "spectator_game_data"):
            self.assertEqual(len(single[field]), len(full[field]))
            self.assertEqual(len(full[field]), len(repeated[field]))
        compact = lambda value: len(json.dumps(value, separators=(",", ":")).encode())
        expected_growth = compact(full["verification_table"]) - compact(single["verification_table"])
        self.assertEqual(full_path.stat().st_size - single_path.stat().st_size, expected_growth)
        self.assertEqual(full_path.stat().st_size, next_path.stat().st_size)
        self.assertEqual(full["verification_table"].keys(), repeated["verification_table"].keys())
        for country_id, key in self.keys.items():
            self.assertEqual(self.entry(full, key), self.entry(repeated, key))
            loaded, restored = self.load_snapshot(next_path, key)
            self.assertEqual(loaded[6], self.host.session.multiplayer_session_key)
            self.assertEqual(restored["nation_data"][country_id]["inbox"], self.host.world.nation_data[country_id]["inbox"])

    @fast_tournament_crypto()
    def test_regenerated_key_still_opens_the_shared_snapshot(self):
        self.export()
        country_id = next(iter(self.keys))
        previous_key = self.keys[country_id]
        self.host.session.multiplayer_pending_key_regen = {country_id}
        path, payload = self.export("regenerated.gd5tour")
        self.assertNotIn(io.key_index(previous_key, io.read_key_salt(payload)), payload["verification_table"])
        self.assertEqual(len(bytes.fromhex(self.keys[country_id])), io.PLAYER_KEY_BYTES)
        self.assertFalse(io.load_tournament(str(path), previous_key)[0])
        loaded, restored = self.load_snapshot(path, self.keys[country_id])
        self.assertEqual(loaded[6], self.host.session.multiplayer_session_key)
        self.assertEqual(restored, io.decrypt_dict(payload["game_data"], loaded[6]))

    @fast_tournament_crypto()
    def test_move_session_uses_the_shared_key(self):
        context = {"tournament_session": self.host.session.multiplayer_session_key,
                   "tournament_turn": self.host.world.time_manager.total_turns}
        country_id = next(iter(self.keys))
        self.assertIsNone(io._move_context_error(self.host, context, country_id))
        self.assertIsNone(io._move_context_error(self.host, dict(context, country_id=country_id), country_id))
        self.assertIsNone(io._move_context_error(self.host, {}, country_id))
        self.assertIsNotNone(io._move_context_error(self.host, dict(context, tournament_session="wrong-session"), country_id))
        self.assertIsNotNone(io._move_context_error(self.host, dict(context, tournament_turn=-1), country_id))
        self.assertIsNotNone(io._move_context_error(self.host, dict(context, country_id="Other"), country_id))


if __name__ == "__main__":
    unittest.main()
