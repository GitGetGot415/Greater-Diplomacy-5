"""Focused deterministic coverage for the real-time session state machine."""

import math
import os
import stat
import threading
import time
import unittest
import tempfile
import socket
import socketserver
import ssl
import struct
import pygame
import xml.etree.ElementTree as element_tree
from types import SimpleNamespace
from unittest import mock

from data.multiplayer.realtime.session import (
    RealtimeConfig,
    RealtimeError,
    RealtimeSession,
    RealtimeClient,
    RealtimeServer,
    create_match_certificate,
    decode_invite,
    encode_invite,
    encode_relay_invite,
    read_message,
    sanitize_display_name,
    MapRealtimeDriver,
    apply_authoritative_snapshot,
    apply_realtime_turn_snapshot,
    collect_map_commands,
    default_advertised_address,
    load_reconnect_token,
    persist_reconnect_token,
    encode_message,
    GameVersionError,
    MAX_JOIN_FRAME_BYTES,
    _tls_context,
)
import data.constants as c
from tests.diplomacy_fixtures import trade_terms
from tests.politics_fixtures import policy_fixtures
from tests.research_fixtures import research_lock_cases
import json
from data import migrations, queries
from data.runtime_rules import RuntimeRules
from data.multiplayer.realtime.relay import (
    RelayHostTransport,
    relay_cloud_init,
    validate_relay_invite,
    _api_request,
    _read_control,
    _relay_firewall_payload,
    DigitalOceanRelayTask,
)
from data.multiplayer.realtime.relay_service import Relay, host_key_digest, send_control
from data.map.load_map import _saved_player_view
from data.multiplayer.realtime.networking import (
    MAX_LAN_MATCHES,
    LanMatchAdvertiser,
    LanMatchBrowser,
    PortMappingResult,
    _is_router_url,
    _local_ipv4_addresses,
    _router_response,
    _soap_request,
    _upnp_service,
    automatic_tcp_port_mapping,
    host_network_diagnostics,
    is_public_ipv4,
    make_lan_announcement,
    parse_lan_announcement,
)
from screens.multiplayer.realtime_multiplayer import (
    Realtime_Join,
    Realtime_Lan_Browser,
    Realtime_Relay_Provision,
    Realtime_Remote_Lobby,
)
from screens.game.map import Map
from ui.widgets.ui_elements import Button
from tests.stub_map_screen import apply_drafts, map_double
from ui.dialogs import pickers
from data.session_state import REALTIME


class Clock:
    def __init__(self): self.value = 100.0
    def __call__(self): return self.value


class Driver:
    def __init__(self):
        self.processed = []
        self.eliminated = set()
        self.release = None

    def validate_draft(self, country, commands):
        if any(command.get("country") not in (None, country) for command in commands):
            raise RealtimeError("Foreign order.")
        return commands

    def process_turn(self, drafts):
        if self.release:
            self.release.wait(1)
        self.processed.append(drafts)

    def is_eliminated(self, country): return country in self.eliminated


class FakeAddressProbe:
    def __init__(self, address="192.168.1.42", error=None):
        self.address = address
        self.error = error
        self.closed = False

    def connect(self, _endpoint):
        if self.error:
            raise self.error

    def getsockname(self): return (self.address, 54321)
    def close(self): self.closed = True


class HostSnapshotTests(unittest.TestCase):
    def test_partial_province_snapshot_applies_state_and_keeps_map_geometry(self):
        province = {"id": 1, "json_key": "p", "owner": "A", "cores": ["A"], "is_coastal": True}
        client = map_double(player_country="A", nation_data={"A": {}}, map_data={1: province},
                            refresh_all_maps=mock.Mock())
        update = {"owner": "B", "resources": {"fixture": 3}, "is_coastal": False, "id": 2, "extra": "ignored"}
        apply_authoritative_snapshot(client, {"provinces": {"p": update}})

        self.assertEqual(province, {"id": 1, "json_key": "p", "owner": "B", "cores": ["A"],
                                    "is_coastal": True, "resources": {"fixture": 3}})
        self.assertIsNot(province["resources"], update["resources"])

    def test_a_province_captured_last_turn_can_be_entered_by_its_new_owner(self):
        province = {"id": 1, "json_key": "p", "owner": "A", "_turn_start_owner": "A", "terrain": "plains", "cores": []}
        client = map_double(player_country="B", nation_data={"A": {}, "B": {}}, map_data={1: province},
                            refresh_all_maps=mock.Mock())
        apply_authoritative_snapshot(client, {"provinces": {"p": {"owner": "B"}}})
        self.assertTrue(queries.can_land_units_enter("B", province, client.world.nation_data))

    def test_authoritative_snapshot_keeps_local_conversation_colors(self):
        client = map_double(player_country="A", nation_data={"A": {}}, map_data={},
                            conversation_colors={"B": [1, 2, 3]}, refresh_all_maps=mock.Mock())
        apply_authoritative_snapshot(client, {"nation_data": {"A": {}},
                                             "conversation_colors": {"B": [4, 5, 6]}})
        self.assertEqual(client.session.conversation_colors, {"B": [1, 2, 3]})
        apply_authoritative_snapshot(client, {"nation_data": {"A": {}}})
        self.assertEqual(client.session.conversation_colors, {"B": [1, 2, 3]})

    def test_shared_economy_totals_replace_cached_values_and_clear_on_older_snapshots(self):
        client = map_double(player_country="A", nation_data={"A": {}}, map_data={},
                                 refresh_all_maps=mock.Mock())
        totals = {"B": {"available": True, "resources": [{"income": 123}]}}
        snapshot = {"nation_data": {"A": {}, "B": {}}, "country_economy_summaries": totals}
        apply_authoritative_snapshot(client, snapshot)
        self.assertEqual(client.country_economy_summaries, totals)
        self.assertIsNot(client.country_economy_summaries, totals)
        apply_authoritative_snapshot(client, {"nation_data": {"A": {}}})
        self.assertEqual(client.country_economy_summaries, {})

    def test_messages_from_another_game_version_are_refused(self):
        # Snapshots are not version-converted, so every player needs the host's version.
        for version in (None, "v1", f"v{migrations.CURRENT_VERSION + 1}"):
            with self.subTest(version=version):
                body = {"version": 1, "type": "ping", "session_id": "s", "payload": {}}
                if version is not None:
                    body["game_version"] = version
                raw = json.dumps(body).encode("utf-8")
                left, right = socket.socketpair()
                try:
                    right.sendall(struct.pack("!I", len(raw)) + raw)
                    with self.assertRaisesRegex(GameVersionError, "same game version"):
                        read_message(left)
                finally:
                    left.close(); right.close()
        left, right = socket.socketpair()
        try:
            right.sendall(encode_message("ping", "s"))
            self.assertEqual(read_message(left)["game_version"], c.GAME_VERSION)
        finally:
            left.close(); right.close()

    def test_host_view_refreshes_from_server_before_the_next_turn_draft(self):
        """The host UI is a separate map and must not retain turn-one units."""
        province = {"id": 1, "json_key": "home", "owner": "A", "units": [],
                    "cores": [], "building_queue": [], "unit_queue": []}
        host_view = object.__new__(Map)
        host_view.selected_unit_ids = set()
        host_view.realtime_server_map = object()
        host_view.world.map_data = {"home": province}
        host_view.world.nation_data = {"A": {}}
        host_view.world.time_manager = SimpleNamespace(day=1, month_index=0, year=1939,
                                                  total_turns=0)
        host_view.refresh_all_maps = mock.Mock()
        snapshot = {
            "nation_data": {"A": {"name": "A"}},
            "provinces": {"home": {"units": [{"owner": "A", "type": "Infantry"}]}},
            "date": {"day": 1, "month": 0, "year": 1939, "total_turns": 1},
        }
        session = SimpleNamespace(phase="PROCESSING", turn_number=2, lock=threading.RLock(),
                                  public_state=mock.Mock(return_value={"game_state": snapshot}))
        host_view.realtime_session = session

        Map._apply_host_realtime_snapshot(host_view)
        session.public_state.assert_not_called()
        self.assertEqual(host_view.world.map_data["home"]["units"], [])

        session.phase = "TURN"
        Map._apply_host_realtime_snapshot(host_view)

        self.assertEqual(host_view.world.map_data["home"]["units"], snapshot["provinces"]["home"]["units"])
        self.assertEqual(host_view._realtime_snapshot_turn, 2)
        session.public_state.assert_called_once_with()

        with mock.patch.object(session, "lock") as lock:
            Map._apply_host_realtime_snapshot(host_view)
            lock.__enter__.assert_not_called()
        session.public_state.assert_called_once_with()

    def test_update_waits_for_the_current_turn_snapshot_before_syncing_a_draft(self):
        board = object.__new__(Map)
        board.session.mode = REALTIME
        board.realtime_player_id = "player"
        board.session.player_country = "A"
        board._unit_selection_turn = board.world.time_manager.total_turns
        board._unit_selection_player = board.session.player_country
        board.show_player_ready_screen = True
        board.pending_selection = None
        board.show_navigation_intro_when_ready = False
        board.centers_need_update = False
        board.elements, board.camera = [], mock.Mock()
        board.realtime_session = SimpleNamespace(
            phase="TURN", turn_number=2, sync_draft=mock.Mock(),
            players={"player": SimpleNamespace(submitted=False, eliminated=False)},
        )
        board._realtime_snapshot_turn = 1

        with mock.patch("data.multiplayer.realtime.session.collect_map_commands", return_value=[]) as collect, \
                mock.patch.object(pygame.mouse, "get_pressed", return_value=(False, False, False)):
            board.update()
            collect.assert_not_called()
            self.assertTrue(board._realtime_draft_dirty)

            board._realtime_snapshot_turn = 2
            board.update()

        collect.assert_called_once_with(board, "A")
        board.realtime_session.sync_draft.assert_called_once_with("player", 2, [])

    def test_submit_confirmation_stays_bound_to_the_turn_displayed_when_opened(self):
        from screens.game import map_buttons

        session = SimpleNamespace(turn_number=1, sync_draft=mock.Mock(), submit=mock.Mock())
        board = SimpleNamespace(realtime_session=session, _realtime_snapshot_turn=1, show_feedback=mock.Mock())
        with mock.patch.object(map_buttons.dialogs, "ask_yes_no") as dialog:
            map_buttons._submit_realtime_turn(board)
        session.turn_number = board._realtime_snapshot_turn = 2

        dialog.call_args.args[2](True)

        session.sync_draft.assert_not_called()
        session.submit.assert_not_called()
        board.show_feedback.assert_called_once()

    def test_snapshot_heartbeats_keep_drafts_and_final_result_replaces_them(self):
        board = object.__new__(Map)
        snapshot = {"nation_data": {"A": {}}}
        with mock.patch("data.multiplayer.realtime.session.apply_authoritative_snapshot") as apply:
            apply_realtime_turn_snapshot(board, snapshot, 1, "TURN")
            apply_realtime_turn_snapshot(board, snapshot, 1, "TURN")
            apply_realtime_turn_snapshot(board, snapshot, 1, "PROCESSING")
            apply.assert_called_once_with(board, snapshot)

            apply_realtime_turn_snapshot(board, snapshot, 2, "TURN")
            apply_realtime_turn_snapshot(board, snapshot, 2, "GAME_OVER")
            apply_realtime_turn_snapshot(board, snapshot, 2, "GAME_OVER")

        self.assertEqual(apply.call_count, 3)
        self.assertEqual((board._realtime_snapshot_turn, board._realtime_snapshot_phase), (2, "GAME_OVER"))

    def test_snapshot_retains_local_read_and_popup_state_for_the_same_message(self):
        client_map = object.__new__(Map)
        client_map.selected_unit_ids = set()
        client_map.session.player_country = "A"
        client_map.world.nation_data = {"A": {"inbox": [
            {"message_id": "handled", "read": True, "popup_shown": True},
        ]}}
        client_map.world.map_data = {}
        client_map.refresh_all_maps = mock.Mock()
        snapshot = {"nation_data": {"A": {"inbox": [
            {"message_id": "handled", "read": False, "popup_shown": False},
            {"message_id": "new", "read": False, "popup_shown": False},
        ]}}}

        apply_authoritative_snapshot(client_map, snapshot)

        handled, new = client_map.world.nation_data["A"]["inbox"]
        self.assertTrue(handled["read"])
        self.assertTrue(handled["popup_shown"])
        self.assertFalse(new["read"])
        self.assertFalse(new["popup_shown"])


class AddressDetectionTests(unittest.TestCase):
    def test_default_address_uses_the_local_outbound_ipv4(self):
        probe = FakeAddressProbe()
        with mock.patch("data.multiplayer.realtime.session.socket.socket", return_value=probe):
            self.assertEqual(default_advertised_address(), "192.168.1.42")
        self.assertTrue(probe.closed)


class ConvenienceNetworkingTests(unittest.TestCase):
    def test_lan_announcement_uses_the_observed_sender_address(self):
        invite = {"v": 1, "host": "public.example", "port": 38475,
                  "session": "session", "fingerprint": "ab" * 32}
        announcement = make_lan_announcement(invite, "Host", "1939")
        match = parse_lan_announcement(announcement, "192.168.1.41", now=10.0)
        self.assertIsNotNone(match)
        self.assertEqual(match.invite["host"], "192.168.1.41")
        self.assertEqual(match.host_name, "Host")
        self.assertEqual(match.scenario_name, "1939")

    def test_lan_discovery_rejects_malformed_and_loopback_announcements(self):
        self.assertIsNone(parse_lan_announcement(b"not json", "192.168.1.41"))
        invite = {"v": 1, "host": "host", "port": 38475,
                  "session": "session", "fingerprint": "ab" * 32}
        self.assertIsNone(parse_lan_announcement(make_lan_announcement(invite, "Host", "Map"),
                                                  "127.0.0.1"))

    @staticmethod
    def lan_match(sender, session="session", seen_at=10.0):
        invite = {"v": 1, "host": "host", "port": 38475, "session": session, "fingerprint": "ab" * 32}
        return parse_lan_announcement(make_lan_announcement(invite, "Host", "Map"), sender, now=seen_at)

    def test_lan_browser_keeps_one_lobby_per_sender_address(self):
        browser = LanMatchBrowser()
        for session in ("first", "second", "third"):
            browser._remember(self.lan_match("192.168.1.41", session))
        self.assertEqual([match.invite["session"] for match in browser._matches.values()], ["third"])

    def test_lan_browser_list_is_limited_until_entries_expire(self):
        browser = LanMatchBrowser(ttl=6.0)
        for number in range(MAX_LAN_MATCHES + 1):
            browser._remember(self.lan_match(f"192.168.1.{number + 1}"))
        self.assertEqual(len(browser._matches), MAX_LAN_MATCHES)
        self.assertNotIn(f"192.168.1.{MAX_LAN_MATCHES + 1}", browser._matches)
        # A listed host still refreshes its own lobby while the list is full.
        browser._remember(self.lan_match("192.168.1.1", "renamed", seen_at=12.0))
        self.assertEqual(browser._matches["192.168.1.1"].invite["session"], "renamed")
        # Hosts that stop announcing expire and free space for a new host.
        browser._remember(self.lan_match("192.168.1.200", seen_at=17.0))
        self.assertEqual(set(browser._matches), {"192.168.1.1", "192.168.1.200"})

    def test_lan_list_shows_each_lobby_address(self):
        pygame.font.init()
        browser = LanMatchBrowser()
        browser._remember(self.lan_match("192.168.1.41", seen_at=time.monotonic()))
        screen = object.__new__(Realtime_Lan_Browser)
        screen.join_screen = SimpleNamespace(lan_browser=browser)
        with mock.patch.object(browser, "start"):
            screen.refresh_ui()
        self.assertTrue(any("192.168.1.41" in str(getattr(element, "text", "")) for element in screen.elements))

    def test_lan_advertiser_broadcasts_from_every_local_address(self):
        invite = {"v": 1, "host": "192.168.1.41", "port": 38475, "session": "session", "fingerprint": "ab" * 32}
        for addresses, expected_sources in ((["192.168.1.41", "172.20.0.1"], ["192.168.1.41", "172.20.0.1"]),
                                            ([], [None])):
            with self.subTest(addresses=addresses):
                advertiser = LanMatchAdvertiser(invite, "Host", "Map")
                advertiser._stopped = mock.Mock(is_set=mock.Mock(side_effect=[False, True]))
                senders = {source: mock.Mock() for source in expected_sources}
                with mock.patch("data.multiplayer.realtime.networking._local_ipv4_addresses",
                                return_value=addresses) as local, \
                     mock.patch("data.multiplayer.realtime.networking._broadcast_socket",
                                side_effect=lambda source: senders[source]):
                    advertiser._run()
                local.assert_called_once_with("192.168.1.41")
                for sender in senders.values():
                    sender.sendto.assert_called_once_with(advertiser._announcement,
                                                          ("255.255.255.255", advertiser.port))
                    sender.close.assert_called_once_with()

    def test_local_addresses_skip_loopback_link_local_and_repeats(self):
        found = [(socket.AF_INET, socket.SOCK_DGRAM, 0, "", (address, 0))
                 for address in ("127.0.0.1", "169.254.10.2", "172.20.0.1", "192.168.1.41")]
        with mock.patch("data.multiplayer.realtime.networking.socket.getaddrinfo", return_value=found):
            self.assertEqual(_local_ipv4_addresses("192.168.1.41"), ["192.168.1.41", "172.20.0.1"])
        with mock.patch("data.multiplayer.realtime.networking.socket.getaddrinfo", side_effect=socket.gaierror):
            self.assertEqual(_local_ipv4_addresses("192.168.1.41"), ["192.168.1.41"])
            self.assertEqual(_local_ipv4_addresses("127.0.0.1"), [])

    def test_lan_list_reports_a_busy_port_and_tries_again(self):
        pygame.font.init()
        browser = LanMatchBrowser()
        screen = object.__new__(Realtime_Lan_Browser)
        screen.join_screen = SimpleNamespace(lan_browser=browser)
        receiver = mock.Mock()
        receiver.bind.side_effect = OSError("address in use")
        with mock.patch("data.multiplayer.realtime.networking.socket.socket", return_value=receiver):
            screen.refresh_ui()
            self.assertTrue(browser.error)
            self.assertTrue(any(getattr(element, "text", "") == browser.error for element in screen.elements))
            screen.refresh_ui()
        self.assertEqual(receiver.bind.call_count, 2)
        receiver.bind.side_effect = None
        with mock.patch("data.multiplayer.realtime.networking.socket.socket", return_value=receiver), \
             mock.patch("data.multiplayer.realtime.networking.threading.Thread") as thread:
            screen.refresh_ui()
        self.assertIsNone(browser.error)
        thread.return_value.start.assert_called_once_with()

    def test_lan_advertisement_reflects_a_renamed_host(self):
        invite = {"v": 1, "host": "192.168.1.41", "port": 38475,
                  "session": "session", "fingerprint": "ab" * 32}
        advertiser = LanMatchAdvertiser(invite, "Host", "Map")
        advertiser.set_host_name("Commander")

        match = parse_lan_announcement(advertiser._announcement, "192.168.1.41", now=10.0)
        self.assertEqual(match.host_name, "Commander")

    def test_lan_advertisement_reflects_a_changed_scenario(self):
        invite = {"v": 1, "host": "192.168.1.41", "port": 38475,
                  "session": "session", "fingerprint": "ab" * 32}
        advertiser = LanMatchAdvertiser(invite, "Host", "1939")
        advertiser.set_scenario_name("Custom Map")

        match = parse_lan_announcement(advertiser._announcement, "192.168.1.41", now=10.0)
        self.assertEqual(match.scenario_name, "Custom Map")

    def test_mapping_falls_back_from_upnp_to_natpmp_and_reports_diagnostics(self):
        failed = PortMappingResult("UPnP", "No UPnP gateway.")
        mapped = PortMappingResult("NAT-PMP", "Mapped", "203.0.113.20", 38475,
                                   _release=lambda: None)
        with mock.patch("data.multiplayer.realtime.networking.try_upnp_port_mapping", return_value=failed), \
             mock.patch("data.multiplayer.realtime.networking.try_natpmp_port_mapping", return_value=mapped):
            result = automatic_tcp_port_mapping("192.168.1.41", 38475)
        self.assertIs(result, mapped)
        self.assertFalse(is_public_ipv4("192.168.1.41"))
        # TEST-NET addresses are intentionally non-global, so use a real
        # routable shape only to exercise the public-address classification.
        self.assertTrue(is_public_ipv4("8.8.8.8"))
        text = host_network_diagnostics("192.168.1.41", 38475, True, result)
        self.assertIn("38475", text)
        self.assertNotEqual(text, host_network_diagnostics("192.168.1.41", 38475, False, result))

    def test_soap_request_escapes_values_and_service_type(self):
        value = 'A & B</NewPortMappingDescription><NewEnabled>0</NewEnabled> "quoted"'
        service_type = 'urn:test"><injected/>&'
        with mock.patch("data.multiplayer.realtime.networking._ROUTER_OPENER.open") as router_open:
            _soap_request("http://192.168.1.1/control", service_type, "AddPortMapping", {"NewPortMappingDescription": value}, 1.0)
        root = element_tree.fromstring(router_open.call_args.args[0].data)
        action = root.find("{*}Body")[0]
        self.assertEqual(action.tag, f"{{{service_type}}}AddPortMapping")
        self.assertEqual([(child.tag, child.text) for child in action], [("NewPortMappingDescription", value)])

    def discover_router(self, replies, descriptions):
        """Run UPnP discovery on fake SSDP replies and return the service and fetched URLs."""
        discovery = mock.MagicMock()
        discovery.__enter__.return_value = discovery
        discovery.recvfrom.side_effect = [
            (f"HTTP/1.1 200 OK\r\nLOCATION: {location}\r\n\r\n".encode("ascii"), (sender, 1900))
            for sender, location in replies] + [socket.timeout()]
        fetched = []

        def fetch(location, _limit, _timeout):
            fetched.append(location)
            description = descriptions[location]
            if isinstance(description, Exception):
                raise description
            return description

        with mock.patch("data.multiplayer.realtime.networking.socket.socket", return_value=discovery), \
             mock.patch("data.multiplayer.realtime.networking._router_response", side_effect=fetch):
            return _upnp_service(5.0), fetched

    @staticmethod
    def router_description(control_url):
        return (f"<root><service><serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType>"
                f"<controlURL>{control_url}</controlURL></service></root>").encode("ascii")

    def test_router_url_must_be_on_the_local_device_that_replied(self):
        self.assertTrue(_is_router_url("http://192.168.1.1:5000/root.xml", "192.168.1.1"))
        self.assertTrue(_is_router_url("http://169.254.10.2/root.xml", "169.254.10.2"))
        for url, sender in (("http://192.168.1.50/root.xml", "192.168.1.1"),
                            ("http://127.0.0.1/root.xml", "127.0.0.1"),
                            ("http://0.0.0.0/root.xml", "0.0.0.0"),
                            ("http://8.8.8.8/root.xml", "8.8.8.8"),
                            ("http://router.local/root.xml", "192.168.1.1"),
                            ("http://192.168.1.50@192.168.1.1/root.xml", "192.168.1.1"),
                            ("https://192.168.1.1/root.xml", "192.168.1.1"),
                            ("file://192.168.1.1/root.xml", "192.168.1.1"),
                            ("http://192.168.1.1:port/root.xml", "192.168.1.1"),
                            ("http://[bad/root.xml", "192.168.1.1")):
            with self.subTest(url=url, sender=sender):
                self.assertFalse(_is_router_url(url, sender))

    def test_upnp_discovery_skips_bad_replies_and_finds_the_router(self):
        router = "http://192.168.1.1:5000/root.xml"
        # The rejected replies outnumber the location limit, so they must not use its space.
        rejected = [("192.168.1.66", f"http://192.168.1.{number}/admin") for number in range(10, 16)]
        broken = {"http://192.168.1.70/root.xml": OSError("bad reply"),
                  "http://192.168.1.71/root.xml": b"<root>",
                  "http://192.168.1.72/root.xml": b'<?xml version="1.0" encoding="unknown"?><root/>'}
        replies = rejected + [(location.split("/")[2], location) for location in broken] + [("192.168.1.1", router)]
        service, fetched = self.discover_router(replies, {**broken, router: self.router_description("/control")})
        self.assertEqual(service, ("http://192.168.1.1:5000/control", "urn:schemas-upnp-org:service:WANIPConnection:1"))
        self.assertEqual(fetched, [*broken, router])

    def test_upnp_control_url_must_stay_on_the_router(self):
        router = "http://192.168.1.1:5000/root.xml"
        for control_url in ("http://192.168.1.50/admin", "//192.168.1.50/admin", "http://127.0.0.1/admin", "http://[bad/"):
            with self.subTest(control_url=control_url):
                service, _fetched = self.discover_router([("192.168.1.1", router)],
                                                         {router: self.router_description(control_url)})
                self.assertIsNone(service)

    def test_router_requests_reject_redirects_and_invalid_replies(self):
        requests = []
        replies = {b"/redirect": b"HTTP/1.1 302 Found\r\nLocation: /target\r\nContent-Length: 0\r\n\r\n",
                   b"/invalid": b"not http\r\n\r\n",
                   b"/valid": b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"}

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                path = self.rfile.readline().split()[1]
                requests.append(path)
                while self.rfile.readline().strip():
                    pass
                self.wfile.write(replies[path])

        with socketserver.TCPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_address[1]}"
            try:
                # A proxy setting must not change where router requests go.
                with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
                    self.assertEqual(_router_response(f"{base}/valid", 16, 5.0), b"ok")
                for path in ("/redirect", "/invalid"):
                    with self.subTest(path=path), self.assertRaises(OSError):
                        _router_response(f"{base}{path}", 16, 5.0)
            finally:
                server.shutdown()
                thread.join(5.0)
        self.assertEqual(requests, [b"/valid", b"/redirect", b"/invalid"])

    def test_default_address_falls_back_to_loopback_without_a_route(self):
        probe = FakeAddressProbe(error=OSError("no route"))
        with mock.patch("data.multiplayer.realtime.session.socket.socket", return_value=probe):
            self.assertEqual(default_advertised_address(), "127.0.0.1")
        self.assertTrue(probe.closed)


class RelayTransportTests(unittest.TestCase):
    def test_macos_clipboard_fallback_uses_pbcopy_when_sdl_clipboard_is_unavailable(self):
        with mock.patch("data.queries.pygame.scrap.get_init", side_effect=RuntimeError("no SDL clipboard")), \
             mock.patch("data.queries.sys.platform", "darwin"), \
             mock.patch("data.queries.subprocess.run") as run:
            self.assertTrue(pickers.copy_to_clipboard("reconnect-code"))
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["/usr/bin/pbcopy"])
        self.assertEqual(run.call_args.kwargs["input"], b"reconnect-code")

    def test_relay_invite_validation_and_cloud_init_exclude_provider_credentials(self):
        invite = decode_invite(encode_relay_invite("203.0.113.7", 443, "a" * 32, "b" * 64, "c" * 32))
        self.assertEqual(validate_relay_invite(invite)["relay_host"], "203.0.113.7")
        cloud_init = relay_cloud_init("h" * 32)
        self.assertIn("gd5-relay.service", cloud_init)
        self.assertIn("ssh_pwauth: false", cloud_init)
        self.assertNotIn("DigitalOcean", cloud_init)
        self.assertIn("realtime_relay_service.py " + host_key_digest("h" * 32), cloud_init)
        self.assertNotIn("h" * 32, cloud_init)
        firewall = _relay_firewall_payload(42)
        self.assertEqual(firewall["droplet_ids"], [42])
        self.assertEqual(firewall["inbound_rules"],
                         [{"protocol": "tcp", "ports": "443", "sources": {"addresses": ["0.0.0.0/0"]}}])
        with self.assertRaises(RealtimeError):
            validate_relay_invite({"v": 1, "transport": "relay"})

    def test_digitalocean_requests_use_the_verified_https_context(self):
        context = ssl.create_default_context()
        with mock.patch("data.multiplayer.realtime.relay.verified_https_context", return_value=context), \
             mock.patch("data.multiplayer.realtime.relay.urllib.request.urlopen") as open_url:
            open_url.return_value.__enter__.return_value.read.return_value = b'{"account": {}}'
            self.assertEqual(_api_request("token", "GET", "/account"), {"account": {}})
        self.assertIs(open_url.call_args.kwargs["context"], context)

    def test_relay_task_exposes_a_nonempty_progress_status(self):
        task = DigitalOceanRelayTask("x" * 24, "a" * 32, "h" * 32)
        self.assertIn("Ready", task.status)

    def test_client_send_reports_a_broken_pipe_without_blocking_the_ui(self):
        class BrokenSocket:
            def __init__(self): self.closed = False
            def sendall(self, _data): raise BrokenPipeError("connection closed")
            def close(self): self.closed = True

        client = RealtimeClient({"session": "test"})
        connection = BrokenSocket()
        client.socket = connection

        # Queuing succeeds immediately; the sender thread reports the actual
        # broken pipe asynchronously instead of freezing a confirmation modal.
        self.assertTrue(client.send("select_country", {"country_id": "A"}))
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and client.socket is not None:
            time.sleep(.01)
        self.assertTrue(connection.closed)
        self.assertIsNone(client.socket)
        self.assertEqual(client.poll(), [{"type": "disconnected", "payload": {
            "message": "connection closed"}}])

    def test_reconnect_token_is_recovered_only_for_the_same_pinned_invite(self):
        invite = decode_invite(encode_invite("example.test", 38475, "s" * 32, "a" * 64))
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(c, "SAVES_DIR", directory):
            persist_reconnect_token(invite, "reconnect-secret", "Guest")
            self.assertEqual(load_reconnect_token(invite), "reconnect-secret")
            other_invite = dict(invite, fingerprint="b" * 64)
            self.assertEqual(load_reconnect_token(other_invite), "")

    @unittest.skipIf(os.name == "nt", "Windows file modes do not control read access")
    def test_reconnect_token_file_is_readable_only_by_this_user(self):
        invite = decode_invite(encode_invite("example.test", 38475, "s" * 32, "a" * 64))
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(c, "SAVES_DIR", directory):
            path = persist_reconnect_token(invite, "reconnect-secret", "Guest")
            os.chmod(path, 0o644)  # A file that an older version wrote.
            persist_reconnect_token(invite, "reconnect-secret-2", "Guest")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual(os.listdir(directory), [os.path.basename(path)])

    def test_join_uses_entered_name_even_when_an_old_reconnect_code_exists(self):
        """A reconnect token restores a prior identity only when the player
        explicitly chooses Reconnect; it must not silently discard a new name.
        """
        invite = encode_invite("example.test", 38475, "s" * 32, "a" * 64)
        screen = object.__new__(Realtime_Join)
        screen.invite_text, screen.name = invite, "New Guest"
        screen.password, screen.reconnect_token = "", "old-reconnect-code"
        client = mock.Mock()
        with mock.patch("screens.multiplayer.realtime_multiplayer.RealtimeClient", return_value=client):
            Realtime_Join.connect(screen)

        client.connect.assert_called_once_with()
        client.send.assert_called_once_with("join", {"name": "New Guest", "password": ""})

    def test_reconnect_is_an_explicit_separate_request(self):
        invite = encode_invite("example.test", 38475, "s" * 32, "a" * 64)
        screen = object.__new__(Realtime_Join)
        screen.invite_text, screen.name = invite, "New Guest"
        screen.password, screen.reconnect_token = "", "old-reconnect-code"
        client = mock.Mock()
        with mock.patch("screens.multiplayer.realtime_multiplayer.RealtimeClient", return_value=client):
            Realtime_Join.reconnect(screen)

        client.send.assert_called_once_with("reconnect", {"reconnect_token": "old-reconnect-code"})

    def test_remote_lobby_rename_sends_a_server_validated_request(self):
        screen = object.__new__(Realtime_Remote_Lobby)
        screen.client = mock.Mock()
        screen.view = SimpleNamespace(player_id="guest", players={
            "guest": SimpleNamespace(name="Player"),
        })

        def answer(_title, _message, callback, **_kwargs):
            callback("New Guest")

        with mock.patch("ui.dialogs.ask_string", side_effect=answer):
            Realtime_Remote_Lobby.edit_name(screen)

        screen.client.send.assert_called_once_with("rename", {"name": "New Guest"})

    def test_idle_read_timeout_is_ignored_until_the_connection_actually_closes(self):
        class Socket:
            def close(self): pass

        client = RealtimeClient({"session": "test"})
        client.socket = Socket()
        with mock.patch("data.multiplayer.realtime.session.read_message",
                        side_effect=[TimeoutError("idle"), ConnectionError("closed")]) as read:
            client._receive_loop()

        self.assertEqual(read.call_count, 2)
        self.assertEqual(client.poll(), [{"type": "disconnected", "payload": {"message": "closed"}}])

    def test_explicit_host_shutdown_is_not_replaced_by_a_disconnect_alert(self):
        class Socket:
            def __init__(self): self.closed = False
            def close(self): self.closed = True

        client = RealtimeClient({"session": "test"})
        connection = Socket()
        client.socket = connection
        shutdown = {"session_id": "test", "type": "shutdown",
                    "payload": {"message": "The host ended the match."}}
        with mock.patch("data.multiplayer.realtime.session.read_message", return_value=shutdown):
            client._receive_loop()

        self.assertTrue(connection.closed)
        self.assertIsNone(client.socket)
        self.assertEqual(client.poll(), [shutdown])
        client._mark_disconnected("connection closed")
        self.assertEqual(client.poll(), [])

    def test_explicit_lobby_kick_is_not_replaced_by_a_disconnect_alert(self):
        class Socket:
            def __init__(self): self.closed = False
            def close(self): self.closed = True

        client = RealtimeClient({"session": "test"})
        connection = Socket()
        client.socket = connection
        kicked = {"session_id": "test", "type": "kicked",
                  "payload": {"message": "The host removed you from the real-time lobby."}}
        with mock.patch("data.multiplayer.realtime.session.read_message", return_value=kicked):
            client._receive_loop()

        self.assertTrue(connection.closed)
        self.assertIsNone(client.socket)
        self.assertEqual(client.poll(), [kicked])

    def test_finished_relay_task_is_attached_and_transitioned_once(self):
        """A completed worker stays completed, so the screen must consume it once."""
        relay = object()
        finish = mock.Mock()
        task = SimpleNamespace(done=lambda: True, result=relay)
        screen = Realtime_Relay_Provision.__new__(Realtime_Relay_Provision)
        screen.host_setup = SimpleNamespace(relay_task=task, finish_relay_provisioning=finish)
        screen._relay_transitioned = False
        screen.go_to = mock.Mock()

        screen.update()
        screen.update()

        finish.assert_called_once_with(relay)
        screen.go_to.assert_called_once_with("REALTIME_LOBBY")

    def _start_relay(self):
        relay, stopped = Relay(host_key_digest("h" * 32)), threading.Event()
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0)); listener.listen(); listener.settimeout(.05)
        def accept_loop():
            while not stopped.is_set():
                try: connection, _ = listener.accept()
                except socket.timeout: continue
                except OSError: break
                threading.Thread(target=relay.serve, args=(connection,), daemon=True).start()
        threading.Thread(target=accept_loop, daemon=True).start()
        return listener, stopped

    def test_relay_invite_connects_to_the_existing_tls_server(self):
        listener, stopped = self._start_relay()
        session = RealtimeSession(RealtimeConfig("test", {}, max_players=2), ["A", "B"], "Host", Driver())
        with tempfile.TemporaryDirectory() as directory:
            certificate, key, fingerprint = create_match_certificate(directory)
            server = RealtimeServer(session, certificate, key)
            transport = RelayHostTransport("127.0.0.1", session.session_id, "h" * 32, "j" * 32,
                                           listener.getsockname()[1])
            try:
                server.start_relay(transport)
                invite = decode_invite(encode_relay_invite("127.0.0.1", listener.getsockname()[1],
                                                           session.session_id, fingerprint, "j" * 32))
                self.assertEqual(invite["transport"], "relay")
                client = RealtimeClient(invite)
                client.connect()
                self.assertIsNone(client.socket.gettimeout())
                client.send("join", {"name": "Relay Guest", "password": ""})
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not client.player_id:
                    client.poll(); time.sleep(.01)
                self.assertIsNotNone(client.player_id)
                self.assertTrue(server.listening)
                client.close()
            finally:
                server.stop()
                stopped.set(); listener.close()

    def _relay_stream(self, relay):
        """Return the caller's end of a stream that the relay serves."""
        served, stream = socket.socketpair()
        self.addCleanup(stream.close)
        stream.settimeout(5)
        threading.Thread(target=relay.serve, args=(served,), daemon=True).start()
        return stream

    def _relay_request(self, relay, **request):
        stream = self._relay_stream(relay)
        send_control(stream, request)
        return stream, _read_control(stream)

    def _relay_with_room(self):
        relay = Relay(host_key_digest("h" * 32))
        control, reply = self._relay_request(relay, kind="host_register", session="s" * 32,
                                             host_key="h" * 32, join_key="j" * 32)
        self.assertTrue(reply["ok"])
        return relay, control

    def _assert_relay_closed(self, stream):
        try:
            self.assertEqual(stream.recv(1), b"")
        except ConnectionError:
            pass

    def _wait_until(self, condition):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(condition())

    def test_relay_refuses_a_room_from_any_other_host(self):
        relay = Relay(host_key_digest("h" * 32))
        stream, reply = self._relay_request(relay, kind="host_register", session="s" * 32,
                                            host_key="x" * 32, join_key="j" * 32)
        self.assertFalse(reply["ok"])
        self._assert_relay_closed(stream)
        self.assertEqual(relay.rooms, {})

    def test_relay_ends_a_request_that_arrives_too_slowly(self):
        relay = Relay(host_key_digest("h" * 32))
        with mock.patch("data.multiplayer.realtime.relay_service.IDENTIFY_SECONDS", 0.3):
            stream = self._relay_stream(relay)
            self._wait_until(lambda: relay.unidentified == 1)
            # Each byte arrives well within the limit, but the full request does not.
            started = time.monotonic()
            try:
                stream.sendall(struct.pack("!I", 1000))
                while time.monotonic() - started < 5:
                    stream.sendall(b"x")
                    time.sleep(.05)
            except ConnectionError:
                pass
            self.assertLess(time.monotonic() - started, 5)
            self._wait_until(lambda: relay.unidentified == 0)

    def test_relay_refuses_connections_while_too_many_are_unidentified(self):
        relay, control = self._relay_with_room()
        with mock.patch("data.multiplayer.realtime.relay_service.MAX_UNIDENTIFIED_CONNECTIONS", 1):
            idle = self._relay_stream(relay)
            self._wait_until(lambda: relay.unidentified == 1)
            self._assert_relay_closed(self._relay_stream(relay))
            # The registered host is not affected.
            send_control(control, {"kind": "heartbeat"})
            self.assertEqual(_read_control(control)["type"], "heartbeat")
            # The slot opens again when the idle stream ends.
            idle.close()
            self._wait_until(lambda: relay.unidentified == 0)
            _stream, reply = self._relay_request(relay, kind="client_connect", session="s" * 32, join_key="j" * 32)
            self.assertTrue(reply["ok"])

    def test_relay_limits_players_that_wait_for_the_host(self):
        relay, _control = self._relay_with_room()
        join = {"kind": "client_connect", "session": "s" * 32, "join_key": "j" * 32}
        with mock.patch("data.multiplayer.realtime.relay_service.MAX_PENDING_CLIENTS", 1), \
             mock.patch("data.multiplayer.realtime.relay_service.PENDING_SECONDS", 0.5):
            waiting, reply = self._relay_request(relay, **join)
            self.assertTrue(reply["ok"])
            _refused, reply = self._relay_request(relay, **join)
            self.assertFalse(reply["ok"])
            # The host never answers, so the wait ends.
            self._assert_relay_closed(waiting)
            self.assertEqual(relay.pending, {})

    def test_relay_ends_waiting_players_when_the_host_leaves(self):
        relay, control = self._relay_with_room()
        waiting, reply = self._relay_request(relay, kind="client_connect", session="s" * 32, join_key="j" * 32)
        self.assertTrue(reply["ok"])
        control.close()
        self._assert_relay_closed(waiting)
        self.assertEqual((relay.rooms, relay.pending), ({}, {}))

    def test_relay_pairs_a_waiting_player_only_with_the_host(self):
        relay, control = self._relay_with_room()
        with mock.patch("data.multiplayer.realtime.relay_service.PENDING_SECONDS", 0.5):
            player, _reply = self._relay_request(relay, kind="client_connect", session="s" * 32, join_key="j" * 32)
            peer = {"kind": "host_peer", "session": "s" * 32, "peer_id": _read_control(control)["peer_id"]}
            _stranger, reply = self._relay_request(relay, host_key="x" * 32, **peer)
            self.assertFalse(reply["ok"])
            host, reply = self._relay_request(relay, host_key="h" * 32, **peer)
            self.assertTrue(reply["ok"])
            # A paired player stays connected after the wait limit passes.
            time.sleep(.7)
            player.sendall(b"hello")
            self.assertEqual(host.recv(5), b"hello")

    def test_relay_keeps_accepting_after_the_machine_runs_out_of_resources(self):
        relay, connection = Relay(host_key_digest("h" * 32)), mock.Mock()
        listener = mock.Mock()
        listener.accept.side_effect = [OSError("Too many open files"), (connection, None), (connection, None)]
        listener.fileno.side_effect = [3, 3, 3, -1]
        served = mock.Mock()
        with mock.patch("data.multiplayer.realtime.relay_service.ACCEPT_RETRY_SECONDS", 0), \
             mock.patch("data.multiplayer.realtime.relay_service.threading.Thread",
                        side_effect=[RuntimeError("can't start new thread"), served]):
            relay.accept_connections(listener)
        connection.close.assert_called_once_with()
        served.start.assert_called_once_with()


class RealtimeExitTests(unittest.TestCase):
    def test_guest_leaving_does_not_call_host_end_match(self):
        """A remote player may disconnect, but cannot shut down the host match."""
        client = SimpleNamespace(close=mock.Mock())
        session = SimpleNamespace(phase="TURN", host_id="host", end_match=mock.Mock())
        map_ref = map_double(
            mode=REALTIME,
            realtime_session=session,
            realtime_player_id="guest",
            realtime_client=client,
            show_feedback=mock.Mock(),
            change_state=mock.Mock(),
        )

        def confirm(_title, _message, callback, **_labels):
            callback(True)

        with mock.patch("ui.dialogs.ask_yes_no", side_effect=confirm) as ask:
            Map.exit_to_menu(map_ref)

        ask.assert_called_once()
        client.close.assert_called_once()
        session.end_match.assert_not_called()
        map_ref.change_state.assert_called_once_with("MULTIPLAYER_MENU")

    def test_host_exit_notifies_guests_before_stopping_server(self):
        server = SimpleNamespace(stop=mock.Mock())
        session = SimpleNamespace(phase="TURN", host_id="host")

        def end_match(_player):
            session.phase = "GAME_OVER"

        session.end_match = end_match
        map_ref = map_double(
            mode=REALTIME,
            realtime_session=session,
            realtime_player_id="host",
            realtime_server=server,
            realtime_port_mapping=None,
            _destroy_temporary_relay=mock.Mock(),
            show_feedback=mock.Mock(),
        )

        def confirm(_title, _message, callback, **_labels):
            callback(True)

        with mock.patch("ui.dialogs.ask_yes_no", side_effect=confirm):
            Map.exit_to_menu(map_ref)

        server.stop.assert_called_once_with(
            "The host ended the real-time match. You have been disconnected.")

    def test_map_hud_button_click_does_not_fall_through_to_a_tile(self):
        pygame.font.init()
        button = Button(100, 100, "small", "blue", "Details", lambda: None)
        map_ref = map_double(thread_error=None, elements=[button], unit_view_buttons={})
        event = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=(110, 110))
        with mock.patch("screens.game.map.map_input.handle_map_events") as handle:
            Map.additional_events(map_ref, event)
        handle.assert_not_called()


class RealtimeSessionTests(unittest.TestCase):
    def setUp(self):
        self.clock, self.driver = Clock(), Driver()
        self.session = RealtimeSession(RealtimeConfig("test", {}, max_players=3,
                                                       max_turns=2, turn_minutes=1),
                                       ["A", "B", "C"], "Host", self.driver, clock=self.clock)
        self.host = self.session.host_id
        self.other = self.session.join("Guest")

    def start(self):
        self.session.select_country(self.host, "A")
        self.session.select_country(self.other.player_id, "B")
        self.session.set_ready(self.host, True)
        self.session.set_ready(self.other.player_id, True)
        self.session.start(self.host)

    def wait_for_turn(self):
        for _ in range(100):
            if self.session.phase in ("TURN", "GAME_OVER"):
                return
            time.sleep(.01)
        self.fail("turn did not finish")

    def test_name_validation_and_duplicate_rejection(self):
        self.assertEqual(sanitize_display_name("  Alice  "), "Alice")
        with self.assertRaises(RealtimeError): sanitize_display_name("\nAlice")
        with self.assertRaises(RealtimeError): self.session.join("guest")

    def test_host_can_rename_in_the_lobby_and_must_ready_again(self):
        self.session.select_country(self.host, "A")
        self.session.set_ready(self.host, True)

        self.session.rename(self.host, "Commander")

        self.assertEqual(self.session.players[self.host].name, "Commander")
        self.assertFalse(self.session.players[self.host].ready)

    def test_host_lobby_settings_are_broadcast_and_locked_to_the_host(self):
        self.session.set_turn_limit(self.host, 12)
        self.session.set_turn_minutes(self.host, 25)
        self.session.set_scenario_settings(self.host, {"fog_of_war": True})

        state = self.session.public_state()
        self.assertEqual((state["max_turns"], state["turn_minutes"]), (12, 25))
        self.assertEqual(state["config"]["scenario_settings"], {"fog_of_war": True})
        with self.assertRaises(RealtimeError):
            self.session.set_turn_limit(self.other.player_id, 8)

    def test_map_change_resets_every_lobby_country_and_ready_state(self):
        self.session.select_country(self.host, "A")
        self.session.select_country(self.other.player_id, "B")
        self.session.set_ready(self.host, True)
        self.session.set_ready(self.other.player_id, True)
        replacement_driver = Driver()

        self.session.reconfigure_lobby(
            self.host, "alternate-map", {"fog_of_war": False},
            ["X", "Y", "Z"], replacement_driver, max_players=3)

        self.assertEqual(self.session.countries, ["X", "Y", "Z"])
        self.assertIs(self.session.driver, replacement_driver)
        self.assertEqual(self.session.config.max_players, 3)
        self.assertEqual(self.session.config.scenario_id, "alternate-map")
        self.assertTrue(all(player.country_id is None and not player.ready
                            for player in self.session.players.values()))

    def test_server_acknowledges_the_authoritative_join_name(self):
        server = RealtimeServer(self.session, "unused-cert", "unused-key")
        result, player_id = server._handle_message(None, {
            "type": "join", "payload": {"name": "  Network Guest  ", "password": ""},
        })

        self.assertEqual(result["display_name"], "Network Guest")
        self.assertEqual(self.session.players[player_id].name, "Network Guest")

    def test_country_selection_is_exclusive_under_race(self):
        outcomes = []
        barrier = threading.Barrier(2)
        def choose(player):
            barrier.wait()
            try:
                self.session.select_country(player, "A")
                outcomes.append("accepted")
            except RealtimeError:
                outcomes.append("rejected")
        a = threading.Thread(target=choose, args=(self.host,))
        b = threading.Thread(target=choose, args=(self.other.player_id,))
        a.start(); b.start(); a.join(); b.join()
        self.assertEqual(sorted(outcomes), ["accepted", "rejected"])

    def test_lobby_readiness_and_host_normal_player(self):
        self.session.select_country(self.host, "A")
        self.session.select_country(self.other.player_id, "B")
        self.session.set_ready(self.host, True)
        self.assertFalse(self.session.can_start()[0])
        self.session.set_ready(self.other.player_id, True)
        self.session.start(self.host)
        self.assertEqual(self.session.players[self.host].country_id, "A")
        self.assertFalse(hasattr(self.session.players[self.host], "admin_gameplay"))
        self.assertEqual(self.session.public_state()["host_id"], self.host)

    def test_public_state_reports_server_measured_player_ping(self):
        self.session.set_ping(self.other.player_id, 47)
        players = {player["player_id"]: player for player in self.session.public_state()["players"]}
        self.assertEqual(players[self.host]["ping_ms"], 0)
        self.assertEqual(players[self.other.player_id]["ping_ms"], 47)
        self.session.disconnect(self.other.player_id)
        players = {player["player_id"]: player for player in self.session.public_state()["players"]}
        self.assertNotIn(self.other.player_id, players)

    def test_lobby_disconnect_removes_the_player_and_releases_their_country(self):
        self.session.select_country(self.other.player_id, "B")
        self.session.set_ready(self.other.player_id, True)

        self.session.disconnect(self.other.player_id)

        self.assertNotIn(self.other.player_id, self.session.players)
        self.assertNotIn("B", [p.country_id for p in self.session.players.values()])

    def test_server_kick_removes_guest_and_sends_a_specific_notice(self):
        server = RealtimeServer(self.session, "unused-cert", "unused-key")
        guest_connection = mock.Mock()
        server._clients[self.other.player_id] = guest_connection

        with mock.patch.object(server, "_send_message") as send:
            server.kick_player(self.host, self.other.player_id)

        self.assertNotIn(self.other.player_id, self.session.players)
        self.assertNotIn(self.other.player_id, server._clients)
        send.assert_called_once_with(guest_connection, "kicked", {
            "message": "The host removed you from the real-time lobby.",
        })
        # A half-close delivers the notice. The stream's reader closes the socket once the guest has gone.
        guest_connection.shutdown.assert_called_once_with(socket.SHUT_WR)
        guest_connection.close.assert_not_called()

    def test_server_stop_sends_an_explicit_shutdown_to_each_guest(self):
        server = RealtimeServer(self.session, "unused-cert", "unused-key")
        guest_connection = mock.Mock()
        server._clients[self.other.player_id] = guest_connection
        with mock.patch.object(server, "_send_message") as send:
            server.stop("The host ended the match.")
        send.assert_called_once_with(
            guest_connection, "shutdown", {"message": "The host ended the match."})

    def test_completed_realtime_save_loads_as_an_offline_spectator(self):
        metadata = self.session.completed_metadata()
        self.assertEqual(metadata["offline_view"], "spectator")
        player, active_players = _saved_player_view({
            "player_country": "None", "active_players": ["A", "B"],
            "realtime_match": metadata,
        })
        self.assertEqual((player, active_players), ("Spectator", []))

        # The first real-time format already existed before offline_view was
        # stored. The conversion rules keep those completed saves usable too.
        legacy = {"player_country": "None", "realtime_match": {"format": "gd5-realtime-v1"}}
        migrations.upgrade_save(legacy, {})
        legacy_player, legacy_active = _saved_player_view(legacy)
        self.assertEqual((legacy_player, legacy_active), ("Spectator", []))

    def test_timer_uses_server_clock_and_latest_draft(self):
        self.start()
        self.session.sync_draft(self.host, 1, [{"type": "hold", "country": "A"}])
        self.clock.value += 61
        self.session.tick()
        self.wait_for_turn()
        self.assertEqual(self.driver.processed[0]["A"][0]["type"], "hold")

    def test_submit_lock_unsubmit_and_processing_race(self):
        self.start()
        self.session.submit(self.host, 1)
        with self.assertRaises(RealtimeError): self.session.sync_draft(self.host, 1, [])
        self.session.unsubmit(self.host, 1)
        self.assertFalse(self.session.players[self.host].submitted)
        self.driver.release = threading.Event()
        self.session.submit(self.host, 1)
        self.session.submit(self.other.player_id, 1)
        self.assertEqual(self.session.phase, "PROCESSING")
        with self.assertRaises(RealtimeError): self.session.unsubmit(self.host, 1)
        self.driver.release.set()
        self.wait_for_turn()

    def test_end_match_waits_for_inflight_processing(self):
        self.start()
        self.driver.release = threading.Event()
        self.session.submit(self.host, 1)
        self.session.submit(self.other.player_id, 1)
        self.session.end_match(self.host)
        self.assertEqual(self.session.phase, "PROCESSING")
        self.driver.release.set()
        self.wait_for_turn()
        self.assertEqual(self.session.phase, "GAME_OVER")
        self.assertEqual(self.session.game_over_reason, "host_aborted")

    def test_stale_orders_duplicate_processing_and_turn_limit(self):
        self.start()
        with self.assertRaises(RealtimeError): self.session.sync_draft(self.host, 2, [])
        self.session.submit(self.host, 1); self.session.submit(self.other.player_id, 1)
        self.wait_for_turn()
        self.session.submit(self.host, 2); self.session.submit(self.other.player_id, 2)
        self.wait_for_turn()
        self.assertEqual(self.session.phase, "GAME_OVER")
        self.assertEqual(self.session.game_over_reason, "turn_limit")
        self.assertEqual(len(self.driver.processed), 2)
        with self.assertRaises(RealtimeError): self.session.submit(self.host, 2)

    def test_reconnect_and_invite_round_trip(self):
        token = self.other.reconnect_token
        self.session.disconnect(self.other.player_id)
        restored = self.session.reconnect(token)
        self.assertEqual(restored.player_id, self.other.player_id)
        invite = encode_invite("example.test", 38475, self.session.session_id, "ab" * 32)
        self.assertEqual(decode_invite(invite)["session"], self.session.session_id)

    def test_research_draft_uses_server_progress_not_client_progress(self):
        map_ref = map_double(
            nation_data={"A": {"research": {"test_tech": 0}, "research_queue": [],
                               "research_progress": {}}},
            map_data={}, id_to_province={})
        driver = MapRealtimeDriver(map_ref)
        tech_tree = {"test_tech": {"max_lvl": 1, "cost": 250, "req": {}}}
        with mock.patch("data.queries.get_tech_tree", return_value=tech_tree):
            canonical = driver.validate_draft("A", [{"type": "research_queue",
                                                       "tech_names": ["test_tech"],
                                                       "points_remaining": 0}])
            self.assertEqual(canonical[0]["projects"],
                             [{"tech_name": "test_tech", "points_remaining": 250}])

            map_ref.world.nation_data["A"]["research_queue"] = canonical[0]["projects"]
            map_ref.world.nation_data["A"]["research_queue"][0]["points_remaining"] = 125
            paused = driver.validate_draft("A", [{"type": "research_queue", "tech_names": []}])
        self.assertEqual(paused[0]["research_progress"], {"test_tech": 125})

    def test_factory_output_research_uses_server_prerequisites_and_costs(self):
        from data import queries
        tree = queries.get_tech_tree()
        cases = research_lock_cases(tree)
        rules = RuntimeRules()
        for tech, locked, unlocked in cases:
            map_ref = map_double(nation_data={"A": {"research": dict(locked), "research_queue": []}},
                                 map_data={}, id_to_province={}, runtime_rules=rules)
            driver = MapRealtimeDriver(map_ref)
            command = {"type": "research_queue", "tech_names": [tech], "points_remaining": 0,
                       "research": unlocked}
            with self.subTest(tech=tech):
                with self.assertRaises(RealtimeError):
                    driver.validate_draft("A", [command])
                map_ref.world.nation_data["A"]["research"].update(unlocked)
                canonical = driver.validate_draft("A", [command])
                self.assertEqual(canonical[0]["projects"],
                                 [{"tech_name": tech, "points_remaining": tree[tech]["cost"]}])
                with self.assertRaises(RealtimeError):
                    driver.validate_draft("A", [dict(command, tech_names=tech)])
                with self.assertRaises(RealtimeError):
                    driver.validate_draft("Unknown country", [command])
                self.assertEqual(map_ref.world.nation_data["A"]["research_queue"], [])

    def test_collects_empty_and_nonempty_research_selection(self):
        map_ref = map_double(
            map_data={},
            nation_data={"A": {"name": "A", "color": [1, 2, 3],
                               "research_queue": [{"tech_name": "test_tech", "points_remaining": 10}]}})
        commands = collect_map_commands(map_ref, "A")
        self.assertIn({"type": "research_queue", "tech_names": ["test_tech"]}, commands)
        map_ref.world.nation_data["A"]["research_queue"] = []
        self.assertIn({"type": "research_queue", "tech_names": []},
                      collect_map_commands(map_ref, "A"))

    def test_economy_conversions_and_claim_drafts_are_server_validated(self):
        province = {"id": 7, "owner": "B", "units": []}
        map_ref = map_double(
            map_data={"target": province}, id_to_province={7: province},
            nation_data={
                "A": {"claims": [], "claim_queue": [], "research": {}},
                "B": {},
            })
        driver = MapRealtimeDriver(map_ref)
        preferences = {
            "type": "country_preferences", "political_drift": 0,
            "automation": {}, "conscription_slider": .4,
            "mat_to_fuel_slider": .25,
        }
        with mock.patch("data.queries.get_max_fuel_conversion", return_value=.5):
            canonical = driver.validate_draft("A", [
                preferences, {"type": "claim_draft", "province_ids": [7]},
            ])
            self.assertEqual(canonical[0]["conscription_slider"], .4)
            self.assertEqual(canonical[0]["mat_to_fuel_slider"], .25)
            self.assertEqual(canonical[1]["queue"], [
                {"prov_id": 7, "turns_left": c.CLAIM_TURN_NON_CORE}])
            with self.assertRaises(RealtimeError):
                driver.validate_draft("A", [{**preferences, "mat_to_fuel_slider": .6}])

        # A follow-up draft can retain an accepted claim but cannot forge a
        # shorter countdown to make it complete early.
        map_ref.world.nation_data["A"]["claim_queue"] = [{"prov_id": 7, "turns_left": 3}]
        retained = driver.validate_draft("A", [{"type": "claim_draft", "province_ids": [7]}])
        self.assertEqual(retained[0]["queue"], [{"prov_id": 7, "turns_left": 3}])

    def test_collects_economy_conversion_and_claim_choices(self):
        map_ref = map_double(
            map_data={}, nation_data={"A": {
                "conscription_slider": .6, "mat_to_fuel_slider": .2,
                # Research the fuel conversion limit so the saved rate is in effect.
                "research": {"fuel_refining": math.ceil(.2 / c.FUEL_REFINING_CONVERSION_PER_LVL)},
                "claim_queue": [{"prov_id": 4, "turns_left": 5}],
                "research_queue": [],
            }})
        commands = collect_map_commands(map_ref, "A")
        preferences = next(command for command in commands
                           if command["type"] == "country_preferences")
        claim_draft = next(command for command in commands if command["type"] == "claim_draft")
        self.assertEqual((preferences["conscription_slider"], preferences["mat_to_fuel_slider"]), (.6, .2))
        self.assertEqual(claim_draft["province_ids"], [4])

    def test_missing_economy_choices_use_country_defaults_and_respect_fuel_research(self):
        map_ref = map_double(map_data={}, nation_data={"A": {}})
        driver = MapRealtimeDriver(map_ref)
        with mock.patch.object(c, "DEFAULT_CONSCRIPTION_RATE", 0.35), \
                mock.patch.object(c, "DEFAULT_FUEL_CONVERSION_RATE", 0.30), \
                mock.patch("data.queries.get_max_fuel_conversion", return_value=0.20):
            preferences = next(command for command in collect_map_commands(map_ref, "A")
                               if command["type"] == "country_preferences")
            legacy = {"type": "country_preferences"}
            for draft in (preferences, legacy):
                canonical = driver.validate_draft("A", [draft])[0]
                self.assertEqual(canonical["conscription_slider"], 0.35)
                self.assertEqual(canonical["mat_to_fuel_slider"], 0.20)
            with self.assertRaises(RealtimeError):
                driver.validate_draft("A", [{**legacy, "mat_to_fuel_slider": 0.30}])

    def test_conscription_damage_uses_server_applied_preferences_before_combat(self):
        from data import queries

        map_ref = map_double(
            map_data={}, id_to_province={}, player_country="None",
            nation_data={"A": {"conscription_slider": 0.25, "research": {}},
                         "B": {"conscription_slider": 1.0}})
        preferences = next(command for command in collect_map_commands(map_ref, "A")
                           if command["type"] == "country_preferences")
        map_ref.world.nation_data["A"]["conscription_slider"] = 1.0
        driver = MapRealtimeDriver(map_ref)
        canonical = driver.validate_draft("A", [preferences])
        self.assertEqual(queries.get_conscription_damage_bonus(map_ref.world.nation_data["A"]), 0.0)
        for invalid in (-0.1, 1.1, True, "0.25", None, float("nan"), float("inf")):
            with self.subTest(invalid=invalid), self.assertRaises(RealtimeError):
                driver.validate_draft("A", [{**preferences, "conscription_slider": invalid}])

        resolved_bonuses = {}

        async def prepare(_map_ref):
            pass

        async def resolve(server_map):
            resolved_bonuses.update({country: queries.get_conscription_damage_bonus(data)
                                     for country, data in server_map.world.nation_data.items()})

        with mock.patch("map_logic.system32.turn_processor.prepare_turn", new=prepare), \
                mock.patch("map_logic.system32.turn_processor.resolve_turn_logic", new=resolve):
            driver.process_turn({"A": canonical})
        self.assertEqual(resolved_bonuses["A"], queries.get_conscription_damage_bonus(
            {"conscription_slider": 0.25}))
        self.assertEqual(resolved_bonuses["B"], 0.0)

    def test_research_funding_is_validated_applied_and_kept_private(self):
        from data import queries

        map_ref = map_double(map_data={}, player_country="A", nation_data={
            "A": {"research_funding_slider": 0.25}, "B": {"research_funding_slider": 0.75}})
        preferences = next(command for command in collect_map_commands(map_ref, "A")
                           if command["type"] == "country_preferences")
        map_ref.world.nation_data["A"]["research_funding_slider"] = 0.0
        driver = MapRealtimeDriver(map_ref)
        for invalid in (-0.01, 1.01, True, "0.25", None, float("nan"), float("inf"), 10 ** 400):
            with self.subTest(invalid=invalid), self.assertRaises(RealtimeError):
                driver.validate_draft("A", [{**preferences, "research_funding_slider": invalid}])
        canonical = driver.validate_draft("A", [preferences])
        self.assertEqual(map_ref.world.nation_data["A"]["research_funding_slider"], 0.0)

        async def no_op(*_args, **_kwargs):
            pass

        with mock.patch("map_logic.system32.turn_processor.prepare_turn", new=no_op), \
                mock.patch("map_logic.system32.turn_processor.resolve_turn_logic", new=no_op):
            driver.process_turn({"A": canonical})

        projected = queries.player_snapshot_projection(map_ref, queries.build_save_dict(map_ref), "A")
        self.assertEqual(projected["nation_data"]["A"]["research_funding_slider"], 0.25)
        self.assertEqual(map_ref.world.nation_data["B"]["research_funding_slider"], 0.75)
        self.assertNotIn("research_funding_slider", projected["nation_data"]["B"])

    def test_wartime_trade_draft_is_validated_and_applied_by_server(self):
        game = map_double(map_data={}, id_to_province={}, nation_data={
            "A": {"at_war_with": ["B"]}, "B": {"at_war_with": ["A"]}})
        command = {"type": "country_diplomacy", "pending": {
            "B": {"action": "TRADE", "message": "", "parameters": trade_terms("A", "B", give_materials=30)}}}
        driver = MapRealtimeDriver(game)
        canonical = driver.validate_draft("A", [command])
        self.assertNotIn("pending_diplomacy", game.world.nation_data["A"])
        driver.apply_validated_drafts({"A": canonical})
        request = game.world.nation_data["A"]["pending_diplomacy"]["B"]
        self.assertEqual(request["action"], "TRADE")
        self.assertEqual(request["parameters"], trade_terms("A", "B", give_materials=30))
        self.assertEqual(game.world.nation_data["A"]["at_war_with"], ["B"])

    def test_faction_leadership_claim_can_target_the_claimant(self):
        game = map_double(map_data={}, id_to_province={}, nation_data={"A": {}, "B": {}})
        queries.set_country_faction(game.world.nation_data, "B", "Pact")
        queries.set_faction_leadership(game.world.nation_data, "B", True)
        queries.set_country_faction(game.world.nation_data, "A", "Pact")
        driver = MapRealtimeDriver(game)
        command = {"type": "country_diplomacy", "pending": {"A": {"action": "CLAIM_FACTION_LEADERSHIP"}}}

        canonical = driver.validate_draft("A", [command])
        driver.apply_validated_drafts({"A": canonical})
        request = game.world.nation_data["A"]["pending_diplomacy"]["A"]
        self.assertEqual(request["action"], "CLAIM_FACTION_LEADERSHIP")
        self.assertEqual(queries.get_faction_leader("Pact", game.world.nation_data), "B")

        command["pending"]["A"]["action"] = "WAR_DECLARATION"
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [command])

    def test_diplomacy_draft_is_collected_and_cannot_replace_inflight_offer(self):
        map_ref = map_double(
            map_data={}, id_to_province={}, nation_colors={},
            nation_data={
                "A": {"name": "A", "color": [1, 2, 3], "research_queue": [],
                      "pending_diplomacy": {
                          "B": {"action": "REQ_MILITARY_ACCESS", "turns": 0,
                                "timer": 0, "message": "Please allow passage."},
                          "C": {"action": "TRADE", "turns": 2, "timer": 0,
                                "message": "Already sent."},
                      }, "diplo_responses": {}, "draft_lists": {}},
                "B": {}, "C": {},
            })
        commands = collect_map_commands(map_ref, "A")
        diplomacy = next(command for command in commands if command["type"] == "country_diplomacy")
        self.assertEqual(set(diplomacy["pending"]), {"B"})
        driver = MapRealtimeDriver(map_ref)
        canonical = driver.validate_draft("A", [diplomacy])[0]
        # The current request is canonicalized for end-of-turn processing;
        # the already-sent proposal was omitted from the client command.
        self.assertEqual(canonical["pending"]["B"]["action"], "REQ_MILITARY_ACCESS")
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [{"type": "country_diplomacy", "pending": {
                "B": {"action": "NOT_A_REAL_ACTION", "timer": 0, "message": ""}},
                "responses": {}, "draft_lists": {}}])

    def test_forward_and_text_draft_keep_host_owned_message_in_realtime(self):
        import copy
        from map_logic.diplomacy import diplomacy_messages as dm

        long_text = "Ordinary text " * 320
        source = {"message_id": "received-id", "sender": "B", "content": "Original text", "read": False}
        game = map_double(map_data={}, id_to_province={}, nation_colors={}, nation_data={
            "A": {"inbox": [source], "pending_diplomacy": {}}, "B": {}, "C": {}})
        dm.save_text_drafts(game.world.nation_data, "A", "C", [long_text])
        dm.queue_forwarded_message(game.world.nation_data, "A", "C", "A", source)
        command = next(item for item in collect_map_commands(game, "A") if item["type"] == "country_diplomacy")
        driver = MapRealtimeDriver(game)
        submitted = command["pending"]["C"]
        submitted["forwarded_message"]["content"] = "Forged text"
        submitted["forwarded_source"] = "B"
        canonical = driver.validate_draft("A", [command])[0]
        self.assertEqual(canonical["pending"]["C"]["forwarded_message"], source)
        self.assertEqual(canonical["pending"]["C"]["forwarded_source"], "A")
        self.assertEqual(canonical["draft_lists"], {"C": [long_text]})
        driver.apply_validated_drafts({"A": [canonical]})
        self.assertEqual(dm.get_pending(game.world.nation_data, "A", "C")["forwarded_message"], source)
        for invalid in (None, {}, {"message_id": "not-received"}):
            with self.subTest(invalid=invalid):
                bad = copy.deepcopy(command)
                bad["pending"]["C"]["forwarded_message"] = invalid
                with self.assertRaises(RealtimeError):
                    driver.validate_draft("A", [bad])

    def test_forward_after_previous_turn_preserves_and_cancels_only_the_forward_in_realtime(self):
        import copy
        from map_logic.diplomacy import diplomacy_messages as dm

        source = {"message_id": "received-id", "sender": "B", "content": "Original text", "read": False}
        game = map_double(map_data={}, id_to_province={}, nation_colors={}, nation_data={
            "A": {"inbox": [source], "pending_diplomacy": {}}, "B": {}, "C": {}})
        previous = copy.deepcopy(dm.set_pending(game.world.nation_data, "A", "C", "MSG:Previous turn", turns=1))
        local = map_double(map_data={}, id_to_province={}, nation_colors={}, nation_data=copy.deepcopy(game.world.nation_data))
        dm.queue_forwarded_message(local.world.nation_data, "A", "C", "A", source)
        command = next(item for item in collect_map_commands(local, "A") if item["type"] == "country_diplomacy")
        driver = MapRealtimeDriver(game)
        bad = copy.deepcopy(command)
        bad["pending"]["C"]["request_id"] = "expired-request"
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [bad])
        self.assertEqual(dm.get_pending(game.world.nation_data, "A", "C"), previous)
        canonical = driver.validate_draft("A", [command])[0]
        driver.apply_validated_drafts({"A": [canonical]})
        combined = dm.get_pending(game.world.nation_data, "A", "C")
        self.assertEqual(combined, dict(previous, forwarded_message=source, forwarded_source="A"))
        dm.cancel_queued_forward(local.world.nation_data, "A", "C")
        command = next(item for item in collect_map_commands(local, "A") if item["type"] == "country_diplomacy")
        driver.apply_validated_drafts({"A": driver.validate_draft("A", [command])})
        self.assertEqual(dm.get_pending(game.world.nation_data, "A", "C"), previous)

    def test_text_follow_up_keeps_sent_message_and_forward_in_realtime(self):
        import copy
        from map_logic.diplomacy import diplomacy_messages as dm

        source = {"message_id": "source-id", "sender": "B", "content": "Forward this", "read": False}
        game = map_double(map_data={}, id_to_province={}, nation_colors={}, nation_data={
            "A": {"inbox": [source], "pending_diplomacy": {}}, "B": {}, "C": {}})
        previous = copy.deepcopy(dm.set_pending(game.world.nation_data, "A", "C", "MSG:Previous turn", turns=1))
        local = map_double(map_data={}, id_to_province={}, nation_colors={}, nation_data=copy.deepcopy(game.world.nation_data))
        dm.queue_forwarded_message(local.world.nation_data, "A", "C", "A", source)
        dm.save_text_drafts(local.world.nation_data, "A", "C", ["Follow-up"])
        command = next(item for item in collect_map_commands(local, "A") if item["type"] == "country_diplomacy")
        driver = MapRealtimeDriver(game)
        before = copy.deepcopy(game.world.nation_data)
        bad = copy.deepcopy(command)
        bad["draft_lists"]["C"] = {"message": "Invalid shape"}
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [bad])
        self.assertEqual(game.world.nation_data, before)
        canonical = driver.validate_draft("A", [command])
        driver.apply_validated_drafts({"A": canonical})
        combined = dict(previous, forwarded_message=source, forwarded_source="A")
        self.assertEqual(dm.get_pending(game.world.nation_data, "A", "C"), combined)
        self.assertEqual(game.world.nation_data["A"]["draft_lists"], {"C": ["Follow-up"]})
        dm.save_text_drafts(local.world.nation_data, "A", "C", [])
        command = next(item for item in collect_map_commands(local, "A") if item["type"] == "country_diplomacy")
        driver.apply_validated_drafts({"A": driver.validate_draft("A", [command])})
        self.assertEqual(game.world.nation_data["A"]["draft_lists"], {})
        self.assertEqual(dm.get_pending(game.world.nation_data, "A", "C"), combined)

    def test_host_ending_a_match_reaches_a_guest_that_is_still_sending(self):
        """The host's close must not reset a busy guest's stream: a reset drops the shutdown message."""
        with tempfile.TemporaryDirectory() as directory:
            certificate, key, fingerprint = create_match_certificate(directory)
            server = RealtimeServer(self.session, certificate, key)
            port = server.start(0)
            client = RealtimeClient(decode_invite(encode_invite("127.0.0.1", port,
                                                                self.session.session_id, fingerprint)))
            try:
                client.connect()
                client.send("join", {"name": "Network Guest", "password": ""})
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not client.player_id:
                    client.poll()
                    time.sleep(.01)
                self.session.select_country(client.player_id, "C")
                self.session.set_ready(client.player_id, True)
                self.start()
                # Unread guest data at close is what made the host reset the stream.
                for _ in range(200):
                    client.send("sync_draft", {"turn": self.session.turn_number, "commands": []})
                self.session.end_match(self.host)
                server.stop("The host ended the real-time match.")
                events = []
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline and not any(
                        event.get("type") in ("shutdown", "disconnected") for event in events):
                    events.extend(client.poll())
                    time.sleep(.01)
                self.assertIn("shutdown", [event.get("type") for event in events], client.disconnect_message)
            finally:
                client.close()

    def test_stop_ends_a_guest_gently_when_its_reader_notices_first(self):
        """A stream's reader removes its guest as soon as the server is stopped."""
        server = RealtimeServer(self.session, "unused-cert", "unused-key")
        guest_connection = mock.Mock()
        server._clients[self.other.player_id] = guest_connection
        server._open_connections.add(guest_connection)
        stopped = server._stopped = mock.Mock(wraps=threading.Event())
        stopped.set.side_effect = lambda: server._clients.clear()
        with mock.patch.object(server, "_end_connection") as end_connection:
            server.stop()
        end_connection.assert_called_once_with(guest_connection)
        guest_connection.close.assert_not_called()

    def test_second_lobby_cannot_share_a_port_but_a_new_lobby_can_reuse_it(self):
        with tempfile.TemporaryDirectory() as directory:
            certificate, key, fingerprint = create_match_certificate(directory)
            server = RealtimeServer(self.session, certificate, key)
            port = server.start(0)
            try:
                with self.assertRaises(RealtimeError) as refused:
                    RealtimeServer(self.session, certificate, key).start(port)
                self.assertIn(str(port), str(refused.exception))
                # A guest that was connected when the lobby ended must not hold the port.
                client = RealtimeClient(decode_invite(encode_invite("127.0.0.1", port,
                                                                    self.session.session_id, fingerprint)))
                client.connect()
                client.send("join", {"name": "Guest", "password": ""})
                time.sleep(0.2)
            finally:
                server.stop("Lobby ended.")
            client.close()
            replacement = RealtimeServer(self.session, certificate, key)
            try:
                self.assertEqual(replacement.start(port), port)
            finally:
                replacement.stop()

    def test_tls_server_client_join_and_malformed_frame_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            certificate, key, fingerprint = create_match_certificate(directory)
            server = RealtimeServer(self.session, certificate, key)
            port = server.start(0)
            try:
                invite = decode_invite(encode_invite("127.0.0.1", port,
                                                     self.session.session_id, fingerprint))
                client = RealtimeClient(invite)
                client.connect()
                self.assertIsNone(client.socket.gettimeout())
                client.send("join", {"name": "Network Guest", "password": ""})
                deadline = time.monotonic() + 5.0
                events = []
                while time.monotonic() < deadline:
                    events.extend(client.poll())
                    if client.player_id:
                        break
                    time.sleep(.01)
                self.assertIsNotNone(client.player_id, (events, client.disconnect_message))
                # The host makes this change locally rather than through a
                # client request. A joined remote player must still receive
                # the authoritative broadcast immediately.
                client.poll()
                self.session.select_country(self.host, "A")
                state_events = []
                while time.monotonic() < deadline:
                    state_events.extend(client.poll())
                    if any(event.get("type") == "state" and any(
                            player.get("player_id") == self.host and player.get("country_id") == "A"
                            for player in event.get("payload", {}).get("players", []))
                           for event in state_events):
                        break
                    time.sleep(.01)
                self.assertTrue(any(event.get("type") == "state" and any(
                                player.get("player_id") == self.host and player.get("country_id") == "A"
                                for player in event.get("payload", {}).get("players", []))
                            for event in state_events), (state_events, client.disconnect_message))
                # A concurrent selection race must reject the losing request
                # without treating the player as a malformed/disconnected client.
                client.send("select_country", {"country_id": "A"})
                rejected = []
                while time.monotonic() < deadline:
                    rejected.extend(client.poll())
                    if any(event.get("type") == "error" for event in rejected):
                        break
                    time.sleep(.01)
                self.assertTrue(any(event.get("type") == "error" and
                                    "selected by another player" in event.get("payload", {}).get("message", "")
                                    for event in rejected), (rejected, client.disconnect_message))
                self.assertIsNotNone(client.socket)
                client.send("select_country", {"country_id": "B"})
                chosen = []
                while time.monotonic() < deadline:
                    chosen.extend(client.poll())
                    if any(event.get("payload", {}).get("state") for event in chosen):
                        break
                    time.sleep(.01)
                self.assertTrue(any(any(player.get("player_id") == client.player_id and
                                        player.get("country_id") == "B"
                                        for player in event.get("payload", {}).get("state", {}).get("players", []))
                                    for event in chosen), (chosen, client.disconnect_message))
                client.close()
            finally:
                server.stop()
        left, right = socket.socketpair()
        try:
            right.sendall(struct.pack("!I", 1) + b"{")
            with self.assertRaises(RealtimeError):
                read_message(left)
        finally:
            left.close(); right.close()

    def test_every_match_tls_context_refuses_tls_1_0_and_1_1(self):
        with tempfile.TemporaryDirectory() as directory:
            certificate, key, fingerprint = create_match_certificate(directory)
            relay_server = RealtimeServer(self.session, certificate, key)
            relay_server.start_relay(SimpleNamespace(start=lambda serve: None, stop=lambda: None))
            server = RealtimeServer(self.session, certificate, key)
            port = server.start(0)
            try:
                client = RealtimeClient(decode_invite(encode_invite("127.0.0.1", port,
                                                                    self.session.session_id, fingerprint)))
                client.connect()
                for context in (relay_server._tls_context, server._tls_context, client.socket.context):
                    self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
                client.close()
            finally:
                server.stop()
                relay_server.stop()

    def test_plain_tcp_probe_does_not_stop_tls_listener(self):
        with tempfile.TemporaryDirectory() as directory:
            certificate, key, fingerprint = create_match_certificate(directory)
            server = RealtimeServer(self.session, certificate, key)
            port = server.start(0)
            try:
                # A port check has no TLS handshake.  It must be contained in
                # its own worker rather than ending the authoritative accept
                # loop for future real clients.
                probe = socket.create_connection(("127.0.0.1", port), 1)
                probe.close()
                time.sleep(.03)
                self.assertTrue(server.listening)
                invite = decode_invite(encode_invite("127.0.0.1", port,
                                                     self.session.session_id, fingerprint))
                client = RealtimeClient(invite)
                client.connect()
                client.close()
            finally:
                server.stop()

    @staticmethod
    def _host_closed(stream, seconds=3.0):
        """Whether the host ends ``stream`` within ``seconds`` (a clean close or a reset)."""
        stream.settimeout(seconds)
        try:
            while stream.recv(65536):
                pass
        except (ConnectionResetError, ConnectionAbortedError, ssl.SSLError):
            pass
        except TimeoutError:
            return False
        return True

    def test_oversized_frame_is_refused_before_its_payload_arrives(self):
        left, right = socket.socketpair()
        try:
            # Only the length prefix is sent. A reader that waited for the payload would block here.
            right.sendall(struct.pack("!I", MAX_JOIN_FRAME_BYTES + 1))
            left.settimeout(2.0)
            with self.assertRaisesRegex(RealtimeError, "too large"):
                read_message(left, MAX_JOIN_FRAME_BYTES)
        finally:
            left.close(); right.close()

    def test_host_refuses_a_large_message_from_a_stream_that_has_not_joined(self):
        with tempfile.TemporaryDirectory() as directory:
            certificate, key, _fingerprint = create_match_certificate(directory)
            server = RealtimeServer(self.session, certificate, key)
            port = server.start(0)
            try:
                context = _tls_context(ssl.PROTOCOL_TLS_CLIENT)
                context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
                with context.wrap_socket(socket.create_connection(("127.0.0.1", port), 3)) as stream:
                    stream.sendall(struct.pack("!I", MAX_JOIN_FRAME_BYTES + 1))
                    reply = read_message(stream)
                    self.assertEqual(reply["type"], "error")
                    self.assertIn("too large", reply["payload"]["message"])
                    self.assertTrue(self._host_closed(stream))
                self.assertTrue(server.listening)
            finally:
                server.stop()

    def test_host_ends_a_stream_that_does_not_join_in_time(self):
        with tempfile.TemporaryDirectory() as directory:
            certificate, key, _fingerprint = create_match_certificate(directory)
            server = RealtimeServer(self.session, certificate, key)
            port = server.start(0)
            try:
                with mock.patch("data.multiplayer.realtime.session.JOIN_SECONDS", 0.2):
                    # No TLS handshake and no join: the stream only holds a host worker.
                    with socket.create_connection(("127.0.0.1", port), 3) as idle:
                        self.assertTrue(self._host_closed(idle))
                # The host worker clears its record just after the stream closes.
                deadline = time.monotonic() + 3.0
                while server._unjoined_connections and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertEqual(server._unjoined_connections, {})
            finally:
                server.stop()

    def test_host_refuses_new_streams_while_too_many_have_not_joined(self):
        with tempfile.TemporaryDirectory() as directory:
            certificate, key, fingerprint = create_match_certificate(directory)
            server = RealtimeServer(self.session, certificate, key)
            port = server.start(0)
            try:
                with mock.patch("data.multiplayer.realtime.session.MAX_UNJOINED_CONNECTIONS", 1):
                    idle = socket.create_connection(("127.0.0.1", port), 3)
                    deadline = time.monotonic() + 3.0
                    while not server._unjoined_connections and time.monotonic() < deadline:
                        time.sleep(.01)
                    with socket.create_connection(("127.0.0.1", port), 3) as refused:
                        self.assertTrue(self._host_closed(refused))
                    # The slot opens again when the idle stream ends.
                    idle.close()
                    while server._unjoined_connections and time.monotonic() < deadline:
                        time.sleep(.01)
                    client = RealtimeClient(decode_invite(encode_invite("127.0.0.1", port,
                                                                        self.session.session_id, fingerprint)))
                    client.connect()
                    client.send("join", {"name": "Network Guest", "password": ""})
                    while time.monotonic() < deadline and not client.player_id:
                        client.poll()
                        time.sleep(.01)
                    self.assertIsNotNone(client.player_id, client.disconnect_message)
                    client.close()
            finally:
                server.stop()

    def test_host_lobby_shutdown_reaches_a_joined_guest_immediately(self):
        """Ending a lobby must be a visible protocol event, not something the
        guest discovers only by attempting its next action."""
        with tempfile.TemporaryDirectory() as directory:
            certificate, key, fingerprint = create_match_certificate(directory)
            server = RealtimeServer(self.session, certificate, key)
            port = server.start(0)
            client = None
            try:
                invite = decode_invite(encode_invite("127.0.0.1", port,
                                                     self.session.session_id, fingerprint))
                client = RealtimeClient(invite)
                client.connect()
                client.send("join", {"name": "Network Guest", "password": ""})
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not client.player_id:
                    client.poll()
                    time.sleep(.01)
                self.assertIsNotNone(client.player_id, client.disconnect_message)

                server.stop("The host ended the real-time lobby. You have been disconnected.")
                events = []
                while time.monotonic() < deadline:
                    events.extend(client.poll())
                    if any(event.get("type") == "shutdown" for event in events):
                        break
                    time.sleep(.01)
                self.assertTrue(any(event.get("type") == "shutdown" for event in events),
                                (events, client.disconnect_message))
            finally:
                if client:
                    client.close()
                server.stop()


class RealtimeStrategicCommandCoverageTests(unittest.TestCase):
    """Regression coverage for strategic controls that used to be local-only."""

    def make_map(self):
        home = {"id": 1, "json_key": "home", "owner": "A", "terrain": "plains",
                "neighbors": [2], "cores": ["A", "P"], "units": [{"owner": "A", "type": "Infantry"}],
                "building_queue": [], "unit_queue": [], "is_coastal": False}
        foreign = {"id": 2, "json_key": "foreign", "owner": "B", "terrain": "plains",
                   "neighbors": [1], "cores": ["B"], "units": [], "building_queue": [],
                   "unit_queue": [], "is_coastal": False}
        nations = {
            "A": {"name": "A", "color": [1, 2, 3], "materials": 1000, "manpower": 1000,
                  "fuel": 1000, "research": {}, "claims": [1], "claim_queue": [],
                  "revoke_queue": [], "return_queue": [], "puppets": ["P"],
                  "release_puppet_queue": [], "faction": "Old Pact", "is_faction_leader": True,
                  "pending_ratification": {"terms": {}}, "research_queue": []},
            "B": {"name": "B", "color": [4, 5, 6], "claims": [1], "faction": "Old Pact", "is_faction_leader": False},
            "P": {"name": "P", "color": [7, 8, 9], "puppet_type": c.PUPPET_TYPE_INTEGRATED,
                  "siphon_rates": {"manpower": 0, "materials": 0, "fuel": 0}},
        }
        return map_double(map_data={"home": home, "foreign": foreign},
                               id_to_province={1: home, 2: foreign}, nation_data=nations,
                               nation_colors={"A": (1, 2, 3), "B": (4, 5, 6), "P": (7, 8, 9)},
                               scenario_settings={})

    def test_collects_empty_queues_and_unit_identity_combat_intents(self):
        map_ref = self.make_map()
        unit = map_ref.world.map_data["home"]["units"][0]
        unit.update({"custom_name": "First Division", "combat_stance": "RESERVE", "lane_target": "B"})
        commands = collect_map_commands(map_ref, "A")
        unit_command = next(command for command in commands if command["type"] == "unit_order")
        self.assertEqual(unit_command["custom_name"], "First Division")
        self.assertEqual(unit_command["combat_stance"], "RESERVE")
        self.assertEqual(unit_command["lane_target"], "B")
        queues = [command for command in commands if command["type"] == "province_queue"]
        self.assertEqual({command["queue"] for command in queues}, {"building_queue", "unit_queue"})
        self.assertTrue(all(command["items"] == [] for command in queues))

    def test_server_collects_orders_for_a_commanded_puppet_division(self):
        map_ref = self.make_map()
        world = map_ref.world
        world.nation_data["P"]["master"] = "A"
        unit = {"owner": "P", "unit_id": "delegated", "type": "Fixture", "puppet_commander": "A", "health": 10}
        world.id_to_province[1]["units"].append(unit)
        world.nation_data["A"]["armies"] = [{"id": "army", "name": "Army", "unit_ids": ["delegated"]}]
        choices = collect_map_commands(map_ref, "A")
        command = next(choice for choice in choices if choice.get("unit_id") == "delegated")
        roster = next(choice for choice in choices if choice["type"] == "army_roster")
        command["order"] = {"type": "MOVE", "path": []}
        driver = MapRealtimeDriver(map_ref)
        with self.assertRaises(ValueError):
            driver.validate_draft("P", [command])
        with self.assertRaises(ValueError):
            driver.validate_draft("P", [roster])
        self.assertNotIn("order", unit)
        apply_drafts(driver, {"A": [command, roster]})
        self.assertEqual(unit["order"], command["order"])
        self.assertEqual(unit["owner"], "P")
        self.assertEqual(world.nation_data["A"]["armies"][0]["unit_ids"], ["delegated"])
        valid = driver.validate_draft("A", [roster])
        world.nation_data["P"]["puppet_type"] = c.PUPPET_TYPE_AUTONOMOUS
        with self.assertRaises(ValueError):
            driver.validate_draft("A", [command])
        with self.assertRaises(ValueError):
            driver.apply_validated_drafts({"A": valid})

    def test_visible_enemy_hold_preferences_survive_projection_without_private_orders(self):
        from data import queries
        map_ref = self.make_map()
        map_ref.world.scenario_settings = {'fog_of_war': True}
        enemy = {'unit_id': 'visible', 'owner': 'B', 'type': 'Infantry',
                 'combat_stance': 'RESERVE', 'lane_target': 'A',
                 'order': {'type': 'MOVE', 'path': [2]}, 'repair_trip': 2, 'air_cargo': []}
        map_ref.world.map_data['home']['units'].extend([enemy, dict(enemy, unit_id='hidden')])
        map_ref.world.map_data['foreign']['units'] = [dict(enemy, unit_id='fogged')]
        snapshot = {'nation_data': map_ref.world.nation_data, 'provinces': map_ref.world.map_data,
                    '_raw_map_data': dict(map_ref.world.map_data),
                    'scenario_metadata': {'author': 'Creator', 'interesting_countries': [
                        {'country': 'B', 'rank': 'major', 'description': 'Scenario setup details'}]},
                    'standalone_export_settings': {'background_image': 'editor only'}}
        before = json.dumps(snapshot, sort_keys=True)
        with (mock.patch.object(queries, 'get_visible_provinces', return_value=({1}, set())),
              mock.patch.object(queries, 'is_unit_visible_to', side_effect=lambda unit, *args: unit['unit_id'] != 'hidden'),
              mock.patch.object(queries, 'get_shared_country_economy_summaries', return_value={})):
            projected = queries.player_snapshot_projection(map_ref, snapshot, 'A')
        for records in (projected['provinces'], projected['_raw_map_data']):
            units = records['home']['units']
            self.assertEqual(len(units), 2)
            visible_enemy = next(unit for unit in units if unit.get('unit_id') == 'visible')
            self.assertEqual(visible_enemy['combat_stance'], 'RESERVE')
            self.assertFalse(set(visible_enemy) & {'order', 'lane_target', 'repair_trip'})
            self.assertEqual(records['foreign']['units'], [])
        # Only the map editor uses these settings.
        self.assertNotIn('standalone_export_settings', projected)
        self.assertEqual(projected['scenario_metadata'], {'author': 'Creator'})
        self.assertEqual(json.dumps(snapshot, sort_keys=True), before)

    def test_projection_omits_llm_behavior_even_for_the_countrys_player(self):
        from data import queries
        from map_logic.ai import ai_personality
        from map_logic.diplomacy import diplomacy_messages
        map_ref = self.make_map()
        country = map_ref.world.nation_data
        ai_personality.set_llm_behavior(country, "A", "Private scenario guidance.")
        field = diplomacy_messages.LLM_REPLY_DIAGNOSTICS_FIELD
        country["A"][field] = {"reply-id": {"turn": 4, "reason": "Model provider timed out."}}
        snapshot = {"nation_data": country}
        with (mock.patch.object(queries.SupplySnapshot, "player_summary", return_value={}),
              mock.patch.object(queries, "get_shared_country_economy_summaries", return_value={})):
            for viewer in ("A", "B", ""):
                with self.subTest(viewer=viewer):
                    projected = queries.player_snapshot_projection(map_ref, snapshot, viewer)
                    self.assertNotIn(ai_personality.LLM_BEHAVIOR_FIELD, projected["nation_data"]["A"])
                    self.assertNotIn(field, projected["nation_data"]["A"])
        self.assertEqual(ai_personality.llm_behavior(country, "A"), "Private scenario guidance.")
        self.assertIn(field, country["A"])

    def test_battle_editor_draft_is_validated_then_applied_only_by_the_server(self):
        map_ref = self.make_map()
        map_ref.world.nation_data["A"]["at_war_with"] = ["B"]
        map_ref.world.nation_data["B"]["at_war_with"] = ["A"]
        units = map_ref.world.map_data["home"]["units"]
        units[:] = [{"unit_id": identity, "owner": owner, "type": "Battle Fixture"}
                    for identity, owner in (("reserve", "A"), ("front", "A"), ("enemy", "B"))]
        units[0]["lane_target"] = "B"
        units[1]["combat_stance"] = "RESERVE"
        commands = [command for command in collect_map_commands(map_ref, "A")
                    if command["type"] == "unit_order"]
        units[0].pop("lane_target")
        units[1].pop("combat_stance")
        driver = MapRealtimeDriver(map_ref)
        validated = driver.validate_draft("A", commands)
        self.assertNotIn("lane_target", units[0])
        self.assertNotIn("combat_stance", units[1])
        for invalid in (dict(commands[0], unit_id="enemy"),
                        dict(commands[0], combat_stance="invalid"),
                        dict(commands[0], lane_target=["B"]),
                        dict(commands[0], province_id=999)):
            with self.assertRaises(ValueError):
                driver.validate_draft("A", [invalid])
        driver.apply_validated_drafts({"A": validated})
        self.assertEqual(units[0]["lane_target"], "B")
        self.assertEqual(units[1]["combat_stance"], "RESERVE")
        self.assertNotIn("lane_target", units[2])

    def test_volunteer_battle_lane_validation_uses_the_host_enemies(self):
        map_ref = self.make_map()
        map_ref.world.nation_data["P"]["at_war_with"] = ["B"]
        unit = map_ref.world.map_data["home"]["units"][0]
        unit.update(unit_id="volunteer", volunteer_host="P")
        command = {"type": "unit_order", "province_id": 1, "unit_id": "volunteer",
                   "order": None, "lane_target": "B", "combat_stance": None}
        validated = MapRealtimeDriver(map_ref).validate_draft("A", [command])
        self.assertEqual(validated[0]["lane_target"], "B")

    def test_a_faction_exile_is_not_eliminated_from_a_realtime_match(self):
        map_ref = self.make_map()
        map_ref.world.map_data["home"]["owner"] = "B"
        driver = MapRealtimeDriver(map_ref)

        self.assertFalse(driver.is_eliminated("A"))
        queries.set_country_faction(map_ref.world.nation_data, "A", "")
        self.assertTrue(driver.is_eliminated("A"))

    def test_army_roster_is_collected_and_server_validated(self):
        map_ref = self.make_map()
        commands = collect_map_commands(map_ref, "A")
        roster = next(command for command in commands if command["type"] == "army_roster")
        unit_id = map_ref.world.map_data["home"]["units"][0]["unit_id"]
        custom_symbol = ([c.ARMY_CUSTOM_SYMBOL_RED + c.ARMY_CUSTOM_SYMBOL_EMPTY * 19]
                         + [c.ARMY_CUSTOM_SYMBOL_EMPTY * 20] * 19)
        roster["armies"] = [{"id": "army-a", "name": "Army 1", "unit_ids": [unit_id],
                              "symbol": "", "symbol_color": [20, 120, 220],
                              "symbol_rotation": 90, "symbol_flipped": True,
                              "custom_symbol": custom_symbol,
                              "defense_area": [map_ref.world.map_data["home"]["id"]]}]
        validated = MapRealtimeDriver(map_ref).validate_draft("A", [roster])
        self.assertEqual(validated, [{"type": "army_roster", "armies": roster["armies"]}])
        with self.assertRaises(RealtimeError):
            MapRealtimeDriver(map_ref).validate_draft("A", [{
                "type": "army_roster", "armies": [
                    {"id": "army-a", "name": "Army 1", "unit_ids": ["foreign"]}]}])
        with self.assertRaises(RealtimeError):
            MapRealtimeDriver(map_ref).validate_draft("A", [{
                "type": "army_roster", "armies": [
                    {"id": "army-a", "name": "Army 1", "unit_ids": [unit_id],
                     "symbol": "Diamond", "symbol_color": [300, 0, 0]}]}])
        with self.assertRaises(RealtimeError):
            MapRealtimeDriver(map_ref).validate_draft("A", [{
                "type": "army_roster", "armies": [
                    {"id": "army-a", "name": "Army 1", "unit_ids": [unit_id],
                     "symbol": "Diamond", "symbol_color": [20, 120, 220],
                     "symbol_rotation": 45}]}])
        with self.assertRaises(RealtimeError):
            MapRealtimeDriver(map_ref).validate_draft("A", [{
                "type": "army_roster", "armies": [
                    {"id": "army-a", "name": "Army 1", "unit_ids": [unit_id],
                     "symbol": "Diamond", "symbol_color": [20, 120, 220],
                     "symbol_flipped": "yes"}]}])
        with self.assertRaises(RealtimeError):
            MapRealtimeDriver(map_ref).validate_draft("A", [{
                "type": "army_roster", "armies": [
                    {"id": "army-a", "name": "Army 1", "unit_ids": [unit_id],
                     "defense_area": [999999]}]}])
        legacy_roster = {"type": "army_roster", "armies": [
            {"id": "army-a", "name": "Army 1", "unit_ids": [unit_id],
             "frontline_country": "P", "offensive_area": [],
             "order_mode": "FRONTLINE"}]}
        validated = MapRealtimeDriver(map_ref).validate_draft("A", [legacy_roster])
        self.assertNotIn("frontline_country", validated[0]["armies"][0])
        self.assertNotIn("offensive_area", validated[0]["armies"][0])
        self.assertNotIn("order_mode", validated[0]["armies"][0])

    def test_army_general_is_validated_with_its_roster(self):
        map_ref = self.make_map()
        size = (2, 2)
        general = {"name": "Mira Hale", "portrait_name": "Ren Ward",
                   "portrait_data": queries.encode_rgba_to_b64(bytes((2, 4, 6, 255)) * 4, size)}
        driver = MapRealtimeDriver(map_ref)
        collect_map_commands(map_ref, "A")
        unit_id = map_ref.world.map_data["home"]["units"][0]["unit_id"]
        army = {"id": "army-a", "name": "First Army", "unit_ids": [unit_id], "general": general}
        draft = [{"type": "army_roster", "armies": [army]}]
        with mock.patch.object(c, "PORTRAIT_SIZE", size):
            self.assertEqual(driver.validate_draft("A", draft)[0]["armies"][0]["general"], general)
            with self.assertRaises(RealtimeError):
                driver.validate_draft("B", draft)
            for invalid in ({"name": ""}, {"name": "Mira\nHale"}, general | {"portrait_data": "invalid"},
                            general | {"portrait_name": "Ren\nWard"}, {"name": "Mira Hale", "portrait_name": "Ren Ward"},
                            general | {"portrait_data": queries.encode_rgba_to_b64(bytes(4), (1, 1))}):
                with self.subTest(invalid=invalid), self.assertRaises(RealtimeError):
                    army["general"] = invalid
                    driver.validate_draft("A", draft)

    def test_unassigned_is_local_presentation_and_cannot_be_submitted_as_an_army(self):
        map_ref = self.make_map()
        map_ref.session.player_country = "A"
        from ui.panels import army_panel
        army_panel.prepare(map_ref)
        self.assertTrue(map_ref.unassigned_army_card["unit_ids"])
        commands = collect_map_commands(map_ref, "A")
        roster = next(command for command in commands if command["type"] == "army_roster")
        self.assertEqual(roster["armies"], [])
        with self.assertRaises(RealtimeError):
            MapRealtimeDriver(map_ref).validate_draft("A", [{
                "type": "army_roster", "armies": [map_ref.unassigned_army_card]}])
        self.assertEqual(map_ref.world.nation_data["A"]["armies"], [])

    def test_an_idle_complete_draft_is_accepted(self):
        map_ref = self.make_map()
        # An ordinary player has many units with no order.  This regression
        # catches validators that treat an explicit no-order intent as a dict.
        MapRealtimeDriver(map_ref).validate_draft("A", collect_map_commands(map_ref, "A"))

    def test_claim_puppet_faction_and_ratification_drafts_are_server_validated(self):
        map_ref = self.make_map()
        driver = MapRealtimeDriver(map_ref)
        appearance = {"name": "Subject", "adjective": "Subject", "leader_name": "Leader",
                      "leader_title": "Chief", "flag_data": "DEFAULT", "portrait_data": "DEFAULT",
                      "color": [9, 8, 7]}
        commands = driver.validate_draft("A", [
            {"type": "claim_draft", "province_ids": [], "revoke_ids": [1],
             "returns": [{"prov_id": 1, "recipient": "B"}]},
            {"type": "puppet_draft", "puppet_order": ["P"],
             "siphons": {"P": {"manpower": .25, "materials": .20, "fuel": .15}},
             "release_subjects": [{"core_nation": "P", "keep_cores": False}],
             "appearances": {"P": appearance}},
            {"type": "faction_rename", "name": "New Pact"},
            {"type": "ratification_response", "verdict": "RATIFY"},
        ])
        claim = next(command for command in commands if command["type"] == "claim_draft")
        self.assertEqual(claim["revokes"], [{"prov_id": 1, "turns_left": 1}])
        self.assertEqual(claim["returns"], [{"prov_id": 1, "recipient": "B", "turns_left": 1}])
        self.assertEqual(next(command for command in commands if command["type"] == "faction_rename")["name"], "New Pact")
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [{"type": "puppet_draft", "puppet_order": ["P"],
                                          "siphons": {"B": {"manpower": 1, "materials": 1, "fuel": 1}},
                                          "release_subjects": [], "appearances": {}}])

    def test_starting_siphon_rates_are_server_validated(self):
        map_ref = self.make_map()
        driver = MapRealtimeDriver(map_ref)
        command = {"type": "puppet_draft", "puppet_order": ["P"], "siphons": {}, "release_subjects": [], "appearances": {}}
        rates = dict.fromkeys(c.ECON_RESOURCE_KEYS, c.MAX_PUPPET_SIPHON)
        validated = driver.validate_draft("A", [dict(command, new_puppet_siphons=rates)])[0]
        self.assertEqual(validated["new_puppet_siphons"], rates)
        resource = c.ECON_RESOURCE_KEYS[0]
        for invalid in (None, [], {resource: c.MAX_PUPPET_SIPHON + 0.1}, {resource: -0.1}, {resource: True}, {resource: "1"}):
            with self.subTest(invalid=invalid), self.assertRaises(RealtimeError):
                driver.validate_draft("A", [dict(command, new_puppet_siphons=invalid)])

    def test_puppet_release_choices_are_collected_and_server_validated(self):
        for release_type in c.PUPPET_RELEASE_TYPES:
            with self.subTest(release_type=release_type):
                map_ref = self.make_map()
                map_ref.world.nation_data["A"]["release_puppet_queue"] = [
                    {"core_nation": "P", "keep_cores": False, "release_type": release_type, "turns_left": 1}]
                command = next(command for command in collect_map_commands(map_ref, "A")
                               if command["type"] == "puppet_draft")
                self.assertEqual(command["release_subjects"][0]["release_type"], release_type)
                validated = MapRealtimeDriver(map_ref).validate_draft("A", [command])[0]
                self.assertEqual(validated["release_subjects"][0]["release_type"], release_type)

    def test_release_destination_uses_host_state_and_is_sent_with_the_draft(self):
        map_ref = self.make_map()
        driver = MapRealtimeDriver(map_ref)
        command = {"type": "puppet_draft", "puppet_order": ["P"], "release_subjects": [{"core_nation": "P"}]}
        orders = driver.validate_draft("A", [command])[0]["release_subjects"]
        destination = orders[0]["destination"]
        for forged in (None, {"action": "restore", "country": "B"}, dict(destination, country=[])):
            entry = {"core_nation": "P", "destination": forged}
            with self.subTest(forged=forged), self.assertRaises(RealtimeError):
                driver.validate_draft("A", [dict(command, release_subjects=[entry])])
        map_ref.world.nation_data["A"]["release_puppet_queue"] = orders
        saved_command = next(cmd for cmd in collect_map_commands(map_ref, "A") if cmd["type"] == "puppet_draft")
        self.assertEqual(saved_command["release_subjects"][0]["destination"], destination)

    def test_puppet_release_rejects_invalid_foreign_and_changed_requests(self):
        map_ref = self.make_map()
        driver = MapRealtimeDriver(map_ref)
        command = {"type": "puppet_draft", "puppet_order": ["P"], "siphons": {}, "appearances": {}}
        for entries in ([None], [{"core_nation": "P", "release_type": "Unknown"}],
                        [{"core_nation": "P", "keep_cores": True}],
                        [{"core_nation": "P"}, {"core_nation": "P"}], [{"core_nation": "B"}]):
            with self.subTest(entries=entries), self.assertRaises(RealtimeError):
                driver.validate_draft("A", [dict(command, release_subjects=entries)])
        with self.assertRaises(RealtimeError):
            driver.validate_draft("B", [dict(command, puppet_order=[], release_subjects=[{"core_nation": "P"}])])
        map_ref.world.nation_data["A"]["release_puppet_queue"] = [
            {"core_nation": "P", "keep_cores": False, "release_type": c.PUPPET_TYPE_INTEGRATED,
             "turns_left": 1}]
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [dict(command, release_subjects=[
                {"core_nation": "P", "release_type": c.PUPPET_TYPE_AUTONOMOUS}])])
        old_command = dict(command, release_subjects=[{"core_nation": "P"}])
        validated = driver.validate_draft("A", [old_command])[0]
        self.assertEqual(validated["release_subjects"][0]["release_type"], c.PUPPET_TYPE_INTEGRATED)

    def test_host_accepts_an_explicit_matching_subject_and_checks_its_current_master(self):
        map_ref = self.make_map()
        nations = map_ref.world.nation_data
        nations["P"].update(master="A", is_playable=True)
        nations["Second Subject"] = dict(nations["P"], name="Second Subject", release_source="P")
        nations["A"]["puppets"].append("Second Subject")
        driver = MapRealtimeDriver(map_ref)
        command = {"type": "puppet_draft", "puppet_order": ["P", "Second Subject"]}
        for destination in ({"action": "create", "country": None}, {"action": "add_land", "country": "Second Subject"}):
            with self.subTest(destination=destination):
                command["release_subjects"] = [{"core_nation": "P", "destination": destination}]
                order, = driver.validate_draft("A", [command])[0]["release_subjects"]
                self.assertEqual(order["destination"], destination)
        nations["Second Subject"]["master"] = "B"
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [command])

    def test_queue_items_are_rebuilt_from_server_costs_not_client_refunds(self):
        map_ref = self.make_map()
        driver = MapRealtimeDriver(map_ref)
        forged = {"order_type": "BUILDING", "item_name": "Factory", "turns_remaining": 0,
                  "refund": {"cost_materials": -999999, "cost_manpower": -999999, "cost_fuel": -999999}}
        with mock.patch("data.queries.get_building_library", return_value={"Factory": {"group": "industry"}}), \
             mock.patch("data.queries.get_building_required_tech", return_value=("", 0)), \
             mock.patch("data.queries.get_building_cost", return_value={"time": 3, "group": "industry",
                                                                           "cost_materials": 25,
                                                                           "cost_manpower": 5,
                                                                           "cost_fuel": 2}), \
             mock.patch("data.queries.has_core", return_value=True):
            command = driver.validate_draft("A", [{"type": "province_queue", "province_id": 1,
                                                     "queue": "building_queue", "items": [forged]}])[0]
        item = command["items"][0]
        self.assertEqual(item["turns_remaining"], 3)
        self.assertEqual(item["refund"], {"cost_materials": 25, "cost_manpower": 5, "cost_fuel": 2})

    def test_repair_cost_is_deducted_by_the_server_not_the_client_order(self):
        map_ref = self.make_map()
        map_ref.session.player_country = "None"
        home = map_ref.world.map_data["home"]
        home["buildings"] = ["Basic Factory"]
        home["units"][0].update({"health": 5, "max_health": 10})
        driver = MapRealtimeDriver(map_ref)
        with mock.patch("data.queries.get_unit_library", return_value={"Infantry": {
                "cost_materials": 20, "cost_manpower": 10, "cost_fuel": 4}}), \
             mock.patch("data.queries.get_scenario_flag", return_value=False), \
             mock.patch("data.queries.is_nation_in_combat_here", return_value=False):
            command = driver.validate_draft("A", [{"type": "unit_order", "province_id": 1,
                                                     "unit_index": 0,
                                                     "order": {"type": "REPAIR", "refund": {"cost_materials": 0}},
                                                     "custom_name": None, "combat_stance": None,
                                                     "lane_target": None}])
        async def no_op(_map_ref):
            return None
        before = map_ref.world.nation_data["A"]["materials"]
        with mock.patch("map_logic.system32.turn_processor.prepare_turn", new=no_op), \
             mock.patch("map_logic.system32.turn_processor.resolve_turn_logic", new=no_op), \
             mock.patch("data.queries.get_unit_library", return_value={"Infantry": {
                 "cost_materials": 20, "cost_manpower": 10, "cost_fuel": 4}}), \
             mock.patch("data.queries.get_scenario_flag", return_value=False):
            driver.process_turn({"A": command})
        self.assertEqual(map_ref.world.nation_data["A"]["materials"], before - 10)
        self.assertNotIn("realtime_cost", map_ref.world.map_data["home"]["units"][0]["order"])

    def test_volunteer_reservations_require_a_matching_authoritative_offer(self):
        map_ref = self.make_map()
        map_ref.world.nation_data["B"]["at_war_with"] = ["C"]
        map_ref.world.nation_data["C"] = {"name": "C", "at_war_with": ["B"]}
        driver = MapRealtimeDriver(map_ref)
        offer = {"type": "country_diplomacy", "pending": {
            "B": {"action": "SEND_VOLUNTEERS", "timer": 0, "message": "We can help."}},
            "responses": {}, "draft_lists": {}}
        reservation = {"type": "volunteer_draft", "target": "B",
                       "units": [{"province_id": 1, "unit_index": 0}]}
        commands = driver.validate_draft("A", [offer, reservation])
        self.assertEqual(next(command for command in commands if command["type"] == "volunteer_draft")["units"],
                         [{"province_id": 1, "unit_index": 0}])
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [offer])

    @policy_fixtures({"id": "political_fixture", "max_politics": -2, "effects": {}})
    def test_policy_drafts_are_authoritative_and_keep_same_turn_cancels_empty(self):
        from map_logic import politics

        policy_id = "political_fixture"
        map_ref = map_double(
            map_data={}, id_to_province={}, player_country="None",
            nation_data={"A": {"political_value": -3, "economic_value": c.POLITICS_MIN, "research": {}}})
        driver = MapRealtimeDriver(map_ref)
        preferences = {
            "type": "country_preferences", "political_drift": 0,
            "automation": {}, "conscription_slider": 1.0,
            "mat_to_fuel_slider": 0.0, "custom_production_units": [],
            politics.POLICY_KEY: {policy_id: {"status": politics.POLICY_ACTIVATING}},
        }
        canonical = driver.validate_draft("A", [preferences])[0]
        self.assertEqual(canonical[politics.POLICY_KEY][policy_id]["turns_remaining"],
                         c.POLICY_ACTIVATION_TURNS)

        async def no_op(*_args, **_kwargs):
            pass

        with mock.patch("map_logic.system32.turn_processor.prepare_turn", new=no_op), \
                mock.patch("map_logic.system32.turn_processor.resolve_turn_logic", new=no_op):
            driver.process_turn({"A": [canonical]})

        self.assertEqual(politics.policy_state(map_ref.world.nation_data, "A", policy_id)["status"],
                         politics.POLICY_ACTIVATING)
        with self.assertRaises(RealtimeError):
            driver.validate_draft("A", [{**preferences, politics.POLICY_KEY: {
                policy_id: {"status": politics.POLICY_ACTIVE}}}])

        # Activating and cancelling before submission serializes as no policy
        # choice, so the authoritative server creates no countdown at all.
        map_ref.world.nation_data["A"].pop(politics.POLICY_KEY)
        empty = driver.validate_draft("A", [{**preferences, politics.POLICY_KEY: {}}])[0]
        with mock.patch("map_logic.system32.turn_processor.prepare_turn", new=no_op), \
                mock.patch("map_logic.system32.turn_processor.resolve_turn_logic", new=no_op):
            driver.process_turn({"A": [empty]})
        self.assertNotIn(politics.POLICY_KEY, map_ref.world.nation_data["A"])

    def test_economic_draft_moves_server_position_at_resolution(self):
        from map_logic import politics

        async def prepare(_context):
            pass

        async def resolve(context):
            politics.tick(context)

        for axis in politics.AXES:
            with self.subTest(axis=axis["id"]):
                map_ref = self.make_map()
                politics.set_axis_value(map_ref.world.nation_data, "A", axis["id"], 4)
                driver = MapRealtimeDriver(map_ref)
                preferences = {"type": "country_preferences", axis["drift_key"]: -1}
                canonical = driver.validate_draft("A", [preferences])
                self.assertEqual(politics.axis_drift(map_ref.world.nation_data, "A", axis["id"]), 0)

                with mock.patch("map_logic.system32.turn_processor.prepare_turn", new=prepare), \
                        mock.patch("map_logic.system32.turn_processor.resolve_turn_logic", new=resolve):
                    driver.process_turn({"A": canonical})

                self.assertEqual(politics.axis_value(map_ref.world.nation_data, "A", axis["id"]), 4 - c.POLITICS_STEP)
                self.assertEqual(politics.axis_drift(map_ref.world.nation_data, "A", axis["id"]), -1)
                self.assertEqual(politics.axis_value(map_ref.world.nation_data, "B", axis["id"]), c.POLITICS_START)
                self.assertEqual(politics.axis_drift(map_ref.world.nation_data, "B", axis["id"]), 0)

                for extra_fields in ({axis["drift_key"]: True}, {axis["drift_key"]: 2},
                                     {axis["value_key"]: 8}):
                    with self.assertRaises(RealtimeError):
                        driver.validate_draft("A", [{**preferences, **extra_fields}])
                with self.assertRaises(RealtimeError):
                    driver.validate_draft("Unknown", [preferences])
                politics.set_axis_value(map_ref.world.nation_data, "A", axis["id"], c.POLITICS_MIN)
                with self.assertRaises(RealtimeError):
                    driver.validate_draft("A", [preferences])

    def test_foreign_economic_position_is_visible_and_drift_is_private(self):
        from data import queries
        from map_logic import politics

        map_ref = self.make_map()
        for axis in politics.AXES:
            politics.set_axis_drift(map_ref.world.nation_data, "A", axis["id"], 1)
            politics.set_axis_value(map_ref.world.nation_data, "B", axis["id"], -4)
            politics.set_axis_drift(map_ref.world.nation_data, "B", axis["id"], -1)
        snapshot = {"nation_data": map_ref.world.nation_data}
        nations = queries.player_snapshot_projection(map_ref, snapshot, "A")["nation_data"]
        for axis in politics.AXES:
            with self.subTest(axis=axis["id"]):
                self.assertEqual(nations["A"][axis["drift_key"]], 1)
                self.assertEqual(nations["B"][axis["value_key"]], -4)
                self.assertNotIn(axis["drift_key"], nations["B"])
                self.assertEqual(map_ref.world.nation_data["B"][axis["drift_key"]], -1)


if __name__ == "__main__":
    unittest.main()
