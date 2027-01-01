"""Desktop real-time multiplayer setup and lobby screens."""

import copy
import os
import tempfile
import secrets
import threading
import webbrowser

import pygame

import data.constants as c
from data import queries
from data.io import starting_defaults
from map_logic import focus_trees
from ui.dialogs import pickers
from data.multiplayer.realtime.session import (
    DEFAULT_MAX_TURNS,
    DEFAULT_PORT,
    DEFAULT_TURN_MINUTES,
    MAX_MATCH_TURNS,
    MAX_PLAYER_CAPACITY,
    MAX_SERVER_PORT,
    MAX_TURN_MINUTES,
    MIN_MATCH_TURNS,
    MIN_PLAYER_CAPACITY,
    MIN_SERVER_PORT,
    MIN_TURN_MINUTES,
    MapRealtimeDriver,
    RealtimeClient,
    RealtimeConfig,
    RealtimeError,
    RealtimeServer,
    RealtimeSession,
    RemoteSessionView,
    default_advertised_address,
    load_reconnect_token,
    persist_reconnect_token,
    create_match_certificate,
    decode_invite,
    encode_invite,
    encode_relay_invite,
)
from data.multiplayer.realtime.networking import (
    AutomaticPortMappingTask,
    LanMatchAdvertiser,
    LanMatchBrowser,
    host_network_diagnostics,
    is_public_ipv4,
)
from data.multiplayer.realtime.relay import (
    DEFAULT_RELAY_REGION,
    DEFAULT_RELAY_SIZE,
    DigitalOceanRelayTask,
    RelayHostTransport,
    destroy_temporary_relay,
)
from data.platform import IS_WEB
from ui.navigation.screen import Screen, MenuListScreen
from screens.game import map_launch
from ui.rendering.font_manager import fonts
from ui import dialogs
from ui.widgets.ui_elements import Button, UI_ICONS, make_back_button
from ui.sound_effects import play_ui_sound
from ui.widgets.flag_icons import flag_surface

from data.map.load_map import load_backend_state, load_warnings
from screens.setup.scenario_settings import Scenario_Settings


def _delete_relay_quietly(token, droplet_id, firewall_id=None):
    """Best-effort background cleanup; a provider dashboard remains fallback."""
    try:
        destroy_temporary_relay(token, droplet_id, firewall_id)
    except RealtimeError:
        # The UI has already explained that a failed deletion can be retried
        # from the provider dashboard; never freeze map shutdown on the API.
        pass


def _ping_label(player, host_id):
    """Short, stable lobby text for server-measured round-trip latency."""
    if not getattr(player, "connected", True):
        return "offline"
    if player.player_id == host_id:
        return "local"
    ping = getattr(player, "ping_ms", None)
    return f"{ping} ms" if isinstance(ping, int) else "checking..."


def _lobby_config_summary(config):
    """Compact, shared wording for the configuration all guests receive."""
    scenario = os.path.basename(str(getattr(config, "scenario_id", "Unknown Scenario")))
    return (f"Scenario: {scenario}    Capacity: {getattr(config, 'max_players', '?')}    "
            f"Turns: {getattr(config, 'max_turns', '?')}    "
            f"Time: {getattr(config, 'turn_minutes', '?')} min/turn")


def _lobby_rules_text(config):
    settings = getattr(config, "scenario_settings", {})
    if not isinstance(settings, dict) or not settings:
        return "Scenario rules: defaults."
    lines = []
    for key, value in sorted(settings.items(), key=lambda item: str(item[0]).casefold()):
        label = str(key).replace("_", " ").title()
        if isinstance(value, bool):
            value = "On" if value else "Off"
        lines.append(f"{label}: {value}")
    return "Scenario Rules\n\n" + "\n".join(lines)


def _scenario_entries():
    entries = []
    for label, directory in (("Historical", c.SCENARIOS_HISTORICAL_DIR),
                             ("Alternate", c.SCENARIOS_ALTERNATE_DIR),
                             ("Custom", c.SCENARIOS_CUSTOM_DIR),
                             ("Base Map", c.BASE_MAPS_DIR)):
        if not os.path.isdir(directory):
            continue
        for name in sorted(os.listdir(directory)):
            path = os.path.join(directory, name)
            if os.path.isdir(path) and os.path.isfile(os.path.join(path, "map_data.json")):
                entries.append((f"{label}: {name}", path))
    return entries


def _client_nation_data(client):
    """The client-side snapshot used to label lobby country assignments."""
    bundle = getattr(client, "map_bundle", {}) if client else {}
    nation_data = bundle.get("snapshot", {}).get("nation_data", {}) if isinstance(bundle, dict) else {}
    return nation_data if isinstance(nation_data, dict) else {}


class _RealtimeScreen(Screen):
    """Background color and default title height of the real-time screens."""
    bg_color = (12, 28, 50)
    title_y = 35


class _RealtimeLobby(_RealtimeScreen):
    """The controls and status text that the host and guest lobbies share.

    The host changes its session directly and a guest sends requests to the
    server, so each subclass supplies the callbacks.
    """
    title = "Real-Time Lobby"
    title_y = 30

    COUNTRY_ROW_HEIGHT = 38
    COUNTRY_ROW_SIZE = (600, 32)
    COUNTRY_LIST_PAD = 8
    COUNTRY_LIST_WIDTH = 620
    COUNTRY_SCROLLBAR_GAP = 320
    COUNTRY_SCROLLBAR_WIDTH = 22
    READY_BUTTON_SIZE = (200, 36)
    PLAYER_LINES_MAX = 5
    PLAYER_LINES_POS = (30, 605)
    PLAYER_LINE_HEIGHT = 22
    #: Vertical layout that differs between the two lobbies.
    COUNTRY_LIST_TOP = 0
    COUNTRY_LIST_BOTTOM = 0
    READY_BUTTON_Y = 0
    SUMMARY_Y = 0

    def _personal_buttons(self):
        return [
            Button(20, 75, "left_ui_button", "pink", "Settings", lambda: self.go_to("SETTINGS"),
                   image=UI_ICONS.get("settings"), sound_kind="open_settings"),
            Button(20, 110, "left_ui_button", "pink", "Music", lambda: self.go_to("MUSIC_PLAYER"),
                   image=UI_ICONS.get("music"), sound_kind="open_music"),
        ]

    def _add_country_rows(self, countries, players, own_country, nation_data, on_pick):
        """Adds one scrolling row per country. A click passes the country id to on_pick."""
        top, bottom = self.COUNTRY_LIST_TOP, self.COUNTRY_LIST_BOTTOM
        pad = self.COUNTRY_LIST_PAD
        self.scroll.content_rect = pygame.Rect(c.SCREEN_WIDTH // 2 - self.COUNTRY_LIST_WIDTH // 2, top - pad,
                                               self.COUNTRY_LIST_WIDTH, bottom - top + pad)
        for index, button_y in self.layout_list_rows(
                len(countries), self.COUNTRY_ROW_HEIGHT, top, pad=pad, cull_top=top - pad,
                cull_bottom=bottom):
            country = countries[index]
            selected = next((p.name for p in players.values() if p.country_id == country), None)
            label = f"{queries.get_country_display_name(country, nation_data)}: {selected or 'Available'}"
            color = ("blue" if own_country == country
                     else "green" if not selected else "grey")
            try:
                flag = flag_surface(country, nation_data)
            except (KeyError, TypeError, ValueError, pygame.error):
                flag = None
            self.add_list_row(Button("centered", button_y, self.COUNTRY_ROW_SIZE, color, label,
                                     lambda country_id=country: on_pick(country_id), image=flag,
                                     sound_kind="select_sub_category"))

    def _ready_button(self, ready, ready_label, unready_label, on_click):
        return Button("centered", self.READY_BUTTON_Y, self.READY_BUTTON_SIZE, "green" if ready else "orange",
                      ready_label if ready else unready_label, on_click)

    def additional_events(self, event):
        self.handle_list_scroll(event, content=True)

    def _draw_lobby_status(self, surface, config, players, host_id, nation_data):
        """Draws the country scrollbar, the match summary, and the player lines."""
        pad = self.COUNTRY_LIST_PAD
        self.draw_list_scrollbar(surface, c.SCREEN_WIDTH // 2 + self.COUNTRY_SCROLLBAR_GAP,
                                 self.COUNTRY_LIST_TOP - pad,
                                 self.COUNTRY_LIST_BOTTOM - self.COUNTRY_LIST_TOP + pad,
                                 width=self.COUNTRY_SCROLLBAR_WIDTH)
        font = fonts.get("small")
        summary = font.render(_lobby_config_summary(config), True, (230, 230, 230))
        surface.blit(summary, summary.get_rect(center=(c.SCREEN_WIDTH // 2, self.SUMMARY_Y)))
        x, y = self.PLAYER_LINES_POS
        for index, player in enumerate(list(players.values())[:self.PLAYER_LINES_MAX]):
            country = (queries.get_country_display_name(player.country_id, nation_data)
                       if player.country_id else "No Country")
            text = (f"{player.name} — {_ping_label(player, host_id)} — "
                    f"{country} — {'READY' if player.ready else 'waiting'}")
            surface.blit(font.render(text, True, (230, 230, 230)), (x, y + index * self.PLAYER_LINE_HEIGHT))


class Realtime_Host_Setup(_RealtimeScreen):
    back_state = "REAL_TIME_MULTIPLAYER"
    title = "Host Real-Time Match"

    def __init__(self):
        super().__init__()
        self.scenario_path = os.path.join(c.SCENARIOS_HISTORICAL_DIR, "1939")
        self.settings = copy.deepcopy(queries.get_scenario_settings() or {})
        self.host_name = "Host"
        self.password = ""
        self.address = default_advertised_address()
        self.local_address = self.address
        self._address_is_detected = True
        self.port, self.capacity = DEFAULT_PORT, None
        self.max_turns, self.turn_minutes = DEFAULT_MAX_TURNS, DEFAULT_TURN_MINUTES
        # Tokens are intentionally session-memory only.  A player can create
        # a fresh personal-access token for a later match if they restart.
        self.relay_enabled = False
        self.relay_token = ""
        self.relay_region, self.relay_size = DEFAULT_RELAY_REGION, DEFAULT_RELAY_SIZE
        self.refresh_ui()

    def refresh_ui(self):
        # Match rules live in the lobby, where every connected player receives
        # the resulting authoritative update. This screen is only for opening
        # the local server and choosing its connection details.
        self.elements = [
            Button("centered-150", 150, "medium", "blue", f"Host Name: {self.host_name}", self.edit_name),
            Button("centered-150", 230, "medium", "blue", f"Advertised Address: {self.address}", self.edit_address),
            Button("centered-150", 310, "medium", "blue", f"Port: {self.port}", self.edit_port),
            Button("centered-150", 390, "medium", "blue", f"Lobby Password: {'SET' if self.password else 'None'}", self.edit_password),
            Button("centered+150", 230, "medium", "green", "Open Lobby", self.open_lobby),
            Button("centered-150", 500, "medium", "purple",
                   "Temporary Relay: ON" if self.relay_enabled else "Temporary Relay: Off",
                   lambda: self.go_to("REALTIME_RELAY_SETUP")),
            Button("centered+150", 500, "medium", "light_blue", "Networking Help", self.show_network_help, sound_kind=None),
            make_back_button(self.exit_screen),
        ]

    def show_network_help(self):
        dialogs.show_info(
            "Real-Time Multiplayer Help",
            "LAN (same router): hosts advertise open lobbies automatically. Players choose Find LAN Matches "
            "and click the lobby; no address, port, or copied invite is needed. A LAN invite remains available "
            "as a fallback. Guest Wi-Fi, VPNs, and Wi-Fi client isolation can block local connections.\n\n"
            "Temporary relay: choose Temporary Relay on the host setup screen to create a short-lived personal "
            "DigitalOcean relay. It needs a DigitalOcean account/API token but no router forwarding; delete it "
            "when the match ends to stop the Droplet allocation charge.\n\n"
            "Direct WAN hosting: after Open Lobby, the game automatically tries UPnP and NAT-PMP router mapping. "
            "Use Networking Status to see the result and copy the Internet Invite when mapping succeeds. "
            "Joining players never need port forwarding.\n\n"
            "If automatic mapping is unavailable, enter a public IP or DNS hostname as Advertised Address and "
            "use manual TCP forwarding to this computer's LAN IP and selected port. Double NAT or ISP CGNAT "
            "cannot be fixed by forwarding on this router alone.\n\n"
            "Do not test a public/WAN invite from another device on the same home network unless the router "
            "supports NAT loopback. Test the LAN address locally or use an external network, such as a phone "
            "hotspot. If LAN works but external WAN does not, check the forward target, a changing LAN IP, "
            "double NAT, or ISP CGNAT/inbound-port blocking.\n\n"
            "Keep the host lobby open. Changing address or port requires a new invite. A timeout means the "
            "address or port cannot be reached; connection refused means it was reached but no server is "
            "listening."
        )

    def _string(self, title, attr, prompt, allow_empty=False):
        def saved(value):
            if value is not None:
                setattr(self, attr, value.strip())
                self.refresh_ui()
        dialogs.ask_string(title, prompt, saved, initial=getattr(self, attr), allow_empty=allow_empty)

    def _integer(self, title, attr, prompt, low, high):
        def saved(value):
            if value is not None:
                setattr(self, attr, value); self.refresh_ui()
        dialogs.ask_integer(title, prompt, saved, low, high, getattr(self, attr))

    def edit_name(self): self._string("Host Display Name", "host_name", "Enter your display name:")

    def edit_address(self):
        def saved(value):
            if value is not None:
                self.address = value.strip()
                self._address_is_detected = False
                self.refresh_ui()
        dialogs.ask_string("Advertised Address", "Enter LAN IP, public IP, or hostname to share:",
                                  saved, initial=self.address)
    def edit_password(self): self._string("Lobby Password", "password", "Optional password (blank removes it):", True)
    def edit_port(self): self._integer("Server Port", "port", "Forward this TCP port for WAN play:", MIN_SERVER_PORT, MAX_SERVER_PORT)
    def edit_capacity(self):
        # Country count is checked authoritatively when opening the lobby.
        self._integer("Player Capacity", "capacity", f"Maximum connected players ({MIN_PLAYER_CAPACITY} to {MAX_PLAYER_CAPACITY}):", MIN_PLAYER_CAPACITY, MAX_PLAYER_CAPACITY)

    def open_lobby(self):
        if IS_WEB:
            dialogs.show_error("Desktop Only", "Real-time multiplayer is available on desktop builds only.")
            return
        server = advertiser = mapping = None
        try:
            # Re-detect just before hosting: a Wi-Fi or VPN change since this
            # screen opened must not make LAN discovery advertise a stale IP.
            self.local_address = default_advertised_address()
            if self._address_is_detected:
                self.address = self.local_address
            settings = copy.deepcopy(self.settings)
            settings.update(starting_defaults.get_starting_default("game_setup"))
            server_map = load_backend_state(self.scenario_path, is_scenario=True, scenario_settings=settings)
            countries = queries.get_active_playable_countries(server_map.world.map_data, server_map.world.nation_data)
            if self.capacity is None:
                self.capacity = min(MAX_PLAYER_CAPACITY, len(countries))
            config = RealtimeConfig(self.scenario_path, settings, self.capacity,
                                    self.max_turns, self.turn_minutes, self.address, self.port)
            session = RealtimeSession(config, countries, self.host_name,
                                      MapRealtimeDriver(server_map), self.password)
            certificate_dir = tempfile.mkdtemp(prefix="gd5-realtime-")
            certificate, key, fingerprint = create_match_certificate(certificate_dir)
            server = RealtimeServer(session, certificate, key)
            self.realtime_session = session
            self.realtime_server = server
            self.realtime_server_map = server_map
            self.realtime_fingerprint = fingerprint
            if self.relay_enabled:
                self.relay_host_key, self.relay_join_key = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                self.relay_task = DigitalOceanRelayTask(self.relay_token, session.session_id,
                                                         self.relay_host_key, self.relay_region, self.relay_size)
                self.relay_task.start()
                self.go_to("REALTIME_RELAY_PROVISION")
                return
            actual_port = server.start(self.port)
            session.config.port = actual_port
            self.realtime_invite = encode_invite(self.address, actual_port, session.session_id, fingerprint)
            self.realtime_lan_invite = encode_invite(self.local_address, actual_port,
                                                     session.session_id, fingerprint)
            advertiser = LanMatchAdvertiser(
                decode_invite(self.realtime_lan_invite), self.host_name,
                os.path.basename(self.scenario_path),
            )
            advertiser.start()
            self.realtime_lan_advertiser = advertiser
            # UPnP/NAT-PMP is a convenience attempt only.  It runs in a
            # worker so opening a lobby never freezes the game UI, and the
            # existing manual invite remains usable if the router declines it.
            self.realtime_port_mapping = None
            if self.local_address != "127.0.0.1":
                mapping = AutomaticPortMappingTask(self.local_address, actual_port)
                mapping.start()
                self.realtime_port_mapping = mapping
            self.go_to("REALTIME_LOBBY")
        except (OSError, RealtimeError, FileNotFoundError) as exc:
            if mapping: mapping.stop()
            if advertiser: advertiser.stop()
            if server: server.stop()
            dialogs.show_error("Could Not Open Lobby", str(exc))

    def finish_relay_provisioning(self, relay):
        """Attach the already-created server to the new relay room."""
        transport = RelayHostTransport(relay.address, self.realtime_session.session_id,
                                       self.relay_host_key, self.relay_join_key)
        self.realtime_server.start_relay(transport)
        self.realtime_temporary_relay = relay
        self.realtime_port_mapping = None
        self.realtime_lan_advertiser = None
        self.realtime_invite = encode_relay_invite(relay.address, 443, self.realtime_session.session_id,
                                                   self.realtime_fingerprint, self.relay_join_key)
        self.realtime_lan_invite = self.realtime_invite


class Realtime_Relay_Setup(_RealtimeScreen):
    """Memory-only credentials for the host's own temporary relay account."""
    back_state = "REALTIME_HOST_SETUP"
    title = "Temporary Internet Relay"

    def __init__(self):
        super().__init__()
        self.host_setup = None
        self.refresh_ui()

    def on_enter(self, app, previous):
        self.bind_host(app.states["REALTIME_HOST_SETUP"])

    def bind_host(self, host_setup):
        self.host_setup = host_setup
        self.refresh_ui()

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen)]
        if not self.host_setup:
            return
        token_set = bool(self.host_setup.relay_token)
        self.elements.extend([
            Button("centered", 130, "medium", "blue", "DigitalOcean Token: SET" if token_set else "DigitalOcean Token", self.edit_token),
            Button("centered", 210, "medium", "blue", f"Region: {self.host_setup.relay_region}", self.edit_region),
            Button("centered", 290, "medium", "blue", f"Droplet Size: {self.host_setup.relay_size}", self.edit_size),
            Button("centered", 370, "medium", "light_blue", "Open DigitalOcean Token Page", self.open_token_page, sound_kind=None),
            Button("centered-120", 460, "medium", "green" if token_set else "grey",
                   "Use Temporary Relay" if token_set else "Enter Token First", self.enable),
            Button("centered+120", 460, "medium", "orange", "Use Direct Hosting", self.disable),
        ])

    def edit_token(self):
        def saved(value):
            if value is not None:
                self.host_setup.relay_token = value.strip()
                self.refresh_ui()
        dialogs.ask_string("DigitalOcean API Token",
                                  "Paste a custom token with Droplet create/read/delete and Firewall create/delete:",
                                  saved, initial=self.host_setup.relay_token)

    def edit_region(self):
        def saved(value):
            if value is not None:
                self.host_setup.relay_region = value.strip().lower()
                self.refresh_ui()
        dialogs.ask_string("DigitalOcean Region", "Example: nyc3, sfo3, lon1:", saved,
                                  initial=self.host_setup.relay_region)

    def edit_size(self):
        def saved(value):
            if value is not None:
                self.host_setup.relay_size = value.strip()
                self.refresh_ui()
        dialogs.ask_string("Droplet Size", "Recommended: s-1vcpu-512mb-10gb:", saved,
                                  initial=self.host_setup.relay_size)

    def open_token_page(self):
        if IS_WEB:
            play_ui_sound("click")
            return
        try:
            webbrowser.open("https://cloud.digitalocean.com/account/api/tokens", new=2)
            play_ui_sound("click")
        except OSError:
            dialogs.show_info("DigitalOcean Token", "Open DigitalOcean, then go to API > Personal Access Tokens.")

    def enable(self):
        if not self.host_setup.relay_token:
            dialogs.show_error("Token Required", "Paste a DigitalOcean read/write personal access token first.")
            return
        self.host_setup.relay_enabled = True
        self.host_setup.refresh_ui()
        self.go_to("REALTIME_HOST_SETUP")

    def disable(self):
        self.host_setup.relay_enabled = False
        self.host_setup.refresh_ui()
        self.go_to("REALTIME_HOST_SETUP")


class Realtime_Relay_Provision(_RealtimeScreen):
    """Non-blocking provisioning screen while DigitalOcean starts the VPS."""
    back_state = "REALTIME_HOST_SETUP"
    title = "Creating Temporary Relay"
    title_y = 55

    def __init__(self):
        super().__init__()
        self.host_setup = None
        self._relay_transitioned = False
        self.elements = [Button("centered", 450, "medium", "red", "Cancel and Delete Relay", self.cancel)]

    def on_enter(self, app, previous):
        self.bind_host(app.states["REALTIME_HOST_SETUP"])

    def bind_host(self, host_setup):
        self.host_setup = host_setup
        self._relay_transitioned = False

    def cancel(self):
        if self.host_setup and getattr(self.host_setup, "relay_task", None):
            self.host_setup.relay_task.cancel_and_destroy()
        if self.host_setup and getattr(self.host_setup, "realtime_server", None):
            self.host_setup.realtime_server.stop()
        self.go_to("REALTIME_HOST_SETUP")

    def update(self):
        task = getattr(self.host_setup, "relay_task", None) if self.host_setup else None
        # The result remains available after the worker finishes.  Consume it
        # once: a relay transport can only be attached to a server once.
        if task and task.done() and not self._relay_transitioned:
            self._relay_transitioned = True
            if task.result:
                try:
                    self.host_setup.finish_relay_provisioning(task.result)
                    # This screen, rather than Host Setup, is active while
                    # provisioning.  It therefore owns the state transition.
                    self.go_to("REALTIME_LOBBY")
                except (OSError, RealtimeError) as exc:
                    task.cancel_and_destroy()
                    self.host_setup.realtime_server.stop()
                    dialogs.show_error("Relay Could Not Start", str(exc))
                    self.go_to("REALTIME_HOST_SETUP")
            else:
                dialogs.show_error("Relay Could Not Be Created", task.error or "Unknown provisioning error.")
                self.go_to("REALTIME_HOST_SETUP")
        super().update()

    def additional_draw(self, surface):
        font = fonts.get("normal")
        text = "DigitalOcean is creating a small relay. This can take a minute or two."
        surface.blit(font.render(text, True, (235, 235, 235)), (55, 180))
        task = getattr(self.host_setup, "relay_task", None) if self.host_setup else None
        text = task.status if task else "Preparing relay setup..."
        surface.blit(font.render(text, True, (235, 235, 235)), (85, 225))
        text = "You can cancel safely; GD5 will delete any Droplet it created."
        surface.blit(font.render(text, True, (235, 235, 235)), (85, 270))


class Realtime_Scenario_Select(MenuListScreen, _RealtimeScreen):
    host_setup = None

    back_state = "REALTIME_HOST_SETUP"
    title = "Select Real-Time Scenario"

    def __init__(self):
        super().__init__()
        self.lobby = None
        self.scroll.value = 0
        self.refresh_ui()

    def on_enter(self, app, previous):
        if previous == app.states["REALTIME_LOBBY"]:
            self.bind_lobby(previous)
        else:
            self.bind_host(app.states["REALTIME_HOST_SETUP"])
        self.refresh_ui()

    def bind_host(self, host_setup):
        self.lobby = None
        self.host_setup = host_setup
        self.back_state = "REALTIME_HOST_SETUP"

    def bind_lobby(self, lobby):
        self.lobby = lobby
        self.back_state = "REALTIME_LOBBY"

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen)]
        self.entries = sorted(_scenario_entries(), key=lambda entry: entry[0].casefold())
        self.add_menu_list(self.entries, self.select)

    def select(self, path):
        newer_version, _different_mods = load_warnings(path)
        map_launch.ask_about_newer_version(newer_version, "Scenario", lambda: self.use_scenario(path))

    def use_scenario(self, path):
        if self.lobby:
            if self.lobby.apply_scenario(path):
                self.go_to("REALTIME_LOBBY")
            return
        # The host setup is a persistent controller state; the controller gives
        # this selector its reference immediately before transition.
        if self.host_setup is not None:
            self.host_setup.scenario_path = path
            self.host_setup.refresh_ui()
        self.go_to("REALTIME_HOST_SETUP")


class Realtime_Lobby(_RealtimeLobby):
    host_setup = None
    advertiser = None
    _lobby_signature = None

    back_state = "REALTIME_HOST_SETUP"
    COUNTRY_LIST_TOP = 210
    COUNTRY_LIST_BOTTOM = 540
    READY_BUTTON_Y = 550
    SUMMARY_Y = 72
    FOCUS_TREES_Y = 450

    def __init__(self):
        super().__init__()
        self.session = None
        self.server = None
        self.server_map = None
        self.invite = ""
        self.lan_invite = ""
        self.port_mapping = None
        self.local_address = ""
        self.fingerprint = ""
        self.manual_advertised_address = False
        self.temporary_relay = None
        self.relay_token = ""
        self.scroll.value = 0
        self.refresh_ui()

    def on_enter(self, app, previous):
        self.bind_host(app.states["REALTIME_HOST_SETUP"])

    def prepare_map(self, app):
        map_launch.open_hosted_realtime_map(app, self)
        return True

    def prepare_map_steps(self, app):
        return map_launch.open_hosted_realtime_map_steps(app, self)

    def bind_host(self, host_setup):
        self.session = host_setup.realtime_session
        self.server = host_setup.realtime_server
        self.server_map = host_setup.realtime_server_map
        self.invite = host_setup.realtime_invite
        self.lan_invite = host_setup.realtime_lan_invite
        self.port_mapping = host_setup.realtime_port_mapping
        self.local_address = host_setup.local_address
        self.fingerprint = host_setup.realtime_fingerprint
        self.manual_advertised_address = not host_setup._address_is_detected
        self.advertiser = host_setup.realtime_lan_advertiser
        self.temporary_relay = getattr(host_setup, "realtime_temporary_relay", None)
        # Retained only in the running host process so it can delete its own
        # temporary Droplet.  It is never placed in an invite or save.
        self.relay_token = host_setup.relay_token if self.temporary_relay else ""
        self.host_setup = host_setup
        self._lobby_signature = None
        self.scroll.value = 0
        self.refresh_ui()

    def refresh_ui(self):
        # A running lobby is a shared session, not an ordinary menu.  Keep
        # its explicit End Lobby control as the visible way out so a host
        # cannot mistake Back for harmless navigation.
        self.elements = self._personal_buttons() + [
            Button(20, 145, "left_ui_button", "blue", "Rename", self.edit_host_name),
        ]
        if not self.session:
            return
        host = self.session.host_id
        scenario_name = os.path.basename(str(self.session.config.scenario_id))
        # Match setup gets its own wide panel, distinct from the personal
        # Settings/Music/Rename bar above it. The button labels include the
        # active values so the host sees exactly what guests receive.
        self.elements.extend([
            Button(20, 225, (270, 36), "purple", f"Map: {scenario_name}", self.edit_scenario,
                   font_preset="tiny"),
            Button(20, 270, (270, 36), "purple", f"Player Capacity: {self.session.config.max_players}",
                   self.edit_capacity, font_preset="tiny"),
            Button(20, 315, (270, 36), "purple", f"Maximum Turns: {self.session.config.max_turns}",
                   self.edit_turn_limit, font_preset="tiny"),
            Button(20, 360, (270, 36), "purple", f"Turn Time: {self.session.config.turn_minutes} minutes",
                   self.edit_turn_minutes, font_preset="tiny"),
            Button(20, 405, (270, 36), "purple", "Scenario Rules", self.edit_scenario_settings),
        ])
        has_trees = self.server_map is not None and focus_trees.has_trees(self.server_map.world)
        enabled = has_trees and focus_trees.enabled(self.server_map.world)
        text = f"Focus Trees: {'ON' if enabled else 'OFF'}" if has_trees else "No Focus Trees Detected"
        focus_option = Button(20, self.FOCUS_TREES_Y, (270, 36), "green" if enabled else "purple",
                              text, self.toggle_focus_trees)
        focus_option.apply_state(enabled=has_trees)
        self.elements.append(focus_option)
        self.elements.extend([
            Button("centered-220", 100, "medium", "blue",
                   "Copy Relay Invite" if self.temporary_relay else "Copy LAN Invite", self.show_lan_invite, sound_kind=None),
            Button("centered", 100, "medium", "green", "Start Match", self.start_match),
            Button("centered+220", 100, "medium", "red", "End Lobby", self.request_end_lobby),
            Button("centered-120", 150, "medium", self.internet_button_color(),
                   self.internet_button_label(), self.show_internet_invite, sound_kind=None),
            Button("centered+120", 150, "medium", "light_blue", "Networking Status", self.show_network_status, sound_kind=None),
        ])
        countries = sorted(self.session.countries, key=str.casefold)
        # Compact rows leave room for a genuinely useful viewport rather than
        # forcing a page-like experience on scenarios with many countries.
        self._add_country_rows(countries, self.session.players, self.session.players[host].country_id,
                               self._lobby_nation_data(), self.choose_host_country)
        self.elements.append(self._ready_button(self.session.players[host].ready, "Host Ready",
                                                "Mark Host Ready", self.toggle_ready))
        # Lobby administration ends at game start.  Until then, give the host
        # a direct control beside every guest rather than forcing them to
        # identify a player from an opaque connection ID.
        for index, player in enumerate(list(self.session.players.values())[:5]):
            if player.player_id == host:
                continue
            self.elements.append(Button(c.SCREEN_WIDTH - 105, 594 + index * 22, (80, 20), "red", "Kick",
                                        lambda target=player.player_id, name=player.name:
                                        self.request_kick(target, name)))

    def _lobby_nation_data(self):
        return self.server_map.world.nation_data if self.server_map is not None else {}

    def choose_host_country(self, country_id):
        try:
            self.session.select_country(self.session.host_id, country_id)
            self.refresh_ui()
        except RealtimeError as exc:
            dialogs.show_error("Country Unavailable", str(exc))

    def toggle_ready(self):
        try:
            player = self.session.players[self.session.host_id]
            self.session.set_ready(player.player_id, not player.ready)
            self.refresh_ui()
        except RealtimeError as exc:
            dialogs.show_error("Cannot Ready", str(exc))

    def edit_host_name(self):
        """Rename the host through the same authoritative lobby rule as guests."""
        if not self.session:
            return
        host_id = self.session.host_id
        player = self.session.players.get(host_id)
        if not player:
            return

        def saved(value):
            if value is None:
                return
            try:
                self.session.rename(host_id, value)
                accepted_name = self.session.players[host_id].name
                if self.host_setup:
                    self.host_setup.host_name = accepted_name
                if self.advertiser:
                    self.advertiser.set_host_name(accepted_name)
                self.refresh_ui()
            except RealtimeError as exc:
                dialogs.show_error("Name Rejected", str(exc))

        dialogs.ask_string("Host Display Name", "Enter your display name:", saved,
                                  initial=player.name, allow_empty=False)

    def edit_scenario(self):
        """Open the existing scenario picker while retaining this live lobby."""
        self.go_to("REALTIME_SCENARIO_SELECT")

    def apply_scenario(self, path):
        """Build and install a new authoritative pre-game map safely."""
        if not self.session:
            return
        try:
            settings = copy.deepcopy(self.session.config.scenario_settings)
            replacement_map = load_backend_state(path, is_scenario=True, scenario_settings=settings)
            countries = queries.get_active_playable_countries(replacement_map.world.map_data,
                                                               replacement_map.world.nation_data)
            default_capacity = min(MAX_PLAYER_CAPACITY, len(countries))
            self.session.reconfigure_lobby(
                self.session.host_id, path, settings, countries,
                MapRealtimeDriver(replacement_map), default_capacity)
            self.server_map = replacement_map
            self.host_setup.scenario_path = path
            self.host_setup.settings = copy.deepcopy(settings)
            self.host_setup.capacity = default_capacity
            self.host_setup.realtime_server_map = replacement_map
            if self.advertiser:
                self.advertiser.set_scenario_name(os.path.basename(path))
            self.server.broadcast_map_bundle()
            self.refresh_ui()
            return True
        except (OSError, RealtimeError, FileNotFoundError) as exc:
            dialogs.show_error("Could Not Change Scenario", str(exc))
            return False

    def edit_capacity(self):
        if not self.session:
            return
        limit = min(MAX_PLAYER_CAPACITY, len(self.session.countries))

        def saved(value):
            if value is None:
                return
            try:
                self.session.set_capacity(self.session.host_id, value)
                self.host_setup.capacity = value
                self.refresh_ui()
            except RealtimeError as exc:
                dialogs.show_error("Capacity Rejected", str(exc))

        dialogs.ask_integer("Player Capacity", f"{MIN_PLAYER_CAPACITY} to {limit}:", saved, MIN_PLAYER_CAPACITY, limit,
                                   self.session.config.max_players)

    def edit_turn_limit(self):
        if not self.session:
            return

        def saved(value):
            if value is None:
                return
            try:
                self.session.set_turn_limit(self.session.host_id, value)
                self.host_setup.max_turns = value
                self.refresh_ui()
            except RealtimeError as exc:
                dialogs.show_error("Turn Limit Rejected", str(exc))

        dialogs.ask_integer("Maximum Turns", f"{MIN_MATCH_TURNS} to {MAX_MATCH_TURNS}:", saved,
                                   MIN_MATCH_TURNS, MAX_MATCH_TURNS,
                                   self.session.config.max_turns)

    def edit_turn_minutes(self):
        if not self.session:
            return

        def saved(value):
            if value is None:
                return
            try:
                self.session.set_turn_minutes(self.session.host_id, value)
                self.host_setup.turn_minutes = value
                self.refresh_ui()
            except RealtimeError as exc:
                dialogs.show_error("Turn Time Rejected", str(exc))

        dialogs.ask_integer("Turn Time", f"Minutes per turn ({MIN_TURN_MINUTES} to {MAX_TURN_MINUTES}):", saved,
                                   MIN_TURN_MINUTES, MAX_TURN_MINUTES,
                                   self.session.config.turn_minutes)

    def edit_scenario_settings(self):
        if not self.session:
            return
        # Work on an isolated copy. Closing the shared screen atomically
        # applies and broadcasts the whole rules bundle rather than leaking a
        # partially edited dict into the live session between clicks.
        Scenario_Settings.configure_realtime_session(
            copy.deepcopy(self.session.config.scenario_settings), "REALTIME_LOBBY",
            on_close=self.apply_scenario_settings)
        self.go_to("SCENARIO_SETTINGS")

    def toggle_focus_trees(self):
        if self.session and self.server_map is not None and focus_trees.has_trees(self.server_map.world):
            settings = copy.deepcopy(self.session.config.scenario_settings)
            settings["use_focus_trees"] = not focus_trees.enabled(self.server_map.world)
            self.apply_scenario_settings(settings)

    def apply_scenario_settings(self, settings):
        try:
            self.session.set_scenario_settings(self.session.host_id, settings)
            self.host_setup.settings = copy.deepcopy(settings)
            self.refresh_ui()
        except RealtimeError as exc:
            dialogs.show_error("Scenario Rules Rejected", str(exc))

    def request_kick(self, player_id, player_name):
        """Ask before removing a named guest from the authoritative lobby."""
        def kicked(confirmed):
            if not confirmed:
                return
            try:
                # Going through the server also closes the guest's TLS stream
                # and gives their UI an immediate, explicit explanation.
                self.server.kick_player(self.session.host_id, player_id)
                self.refresh_ui()
            except RealtimeError as exc:
                dialogs.show_error("Cannot Kick Player", str(exc))

        dialogs.ask_yes_no(
            "Kick Player",
            f"Remove {player_name} from this lobby? They can join again with an invite while the lobby remains open.",
            kicked, yes_label="Kick Player", no_label="Keep Player")

    def internet_button_label(self):
        if self.temporary_relay:
            return "Copy Relay Invite"
        result = self.port_mapping.result() if self.port_mapping else None
        if result is None and self.port_mapping:
            return "Internet Mapping..."
        if result and result.succeeded and is_public_ipv4(result.external_address):
            return "Copy Internet Invite"
        if self.manual_advertised_address:
            return "Copy Manual Invite"
        return "Internet Invite Unavailable"

    def internet_button_color(self):
        if self.temporary_relay:
            return "purple"
        result = self.port_mapping.result() if self.port_mapping else None
        if result and result.succeeded and is_public_ipv4(result.external_address):
            return "purple"
        return "orange" if self.manual_advertised_address else "grey"

    def _show_copied_invite(self, title, invite, note):
        copied = pickers.copy_to_clipboard(invite)
        clipboard_note = ("The invite code has been copied to your clipboard."
                          if copied else
                          "Clipboard copy was unavailable; select the code below manually.")
        dialogs.show_info(
            title, invite + "\n\n" + clipboard_note + "\n\n" + note)

    def show_lan_invite(self):
        if self.temporary_relay:
            self._show_copied_invite(
                "Internet Relay Invite", self.invite,
                "Players can use this from any normal internet connection. No player needs port forwarding. "
                "Share any lobby password separately.")
            return
        self._show_copied_invite(
            "LAN Invite", self.lan_invite,
            "This works for players on the same local network. They can also use Find LAN Matches. "
            "Share any lobby password separately.")

    def show_internet_invite(self):
        if self.temporary_relay:
            self._show_copied_invite(
                "Internet Relay Invite", self.invite,
                "This match uses your temporary DigitalOcean relay. The host and players only make outbound "
                "connections. Share any lobby password separately.")
            return
        result = self.port_mapping.result() if self.port_mapping else None
        if result and result.succeeded and is_public_ipv4(result.external_address):
            invite = encode_invite(result.external_address, result.external_port,
                                   self.session.session_id, self.fingerprint)
            self._show_copied_invite(
                "Internet Invite", invite,
                "Your router accepted an automatic mapping. Share any lobby password separately. "
                "Ask a player on another network to test it; some ISPs block incoming connections.")
            return
        if self.manual_advertised_address:
            self._show_copied_invite(
                "Manual Internet Invite", self.invite,
                "This uses the public address or DNS hostname entered in host setup. Share any lobby password "
                "separately; it still requires a working manual port forward.")
            return
        dialogs.show_info(
            "Internet Invite Unavailable",
            "The router has not provided a usable public mapping yet. Open Networking Status for the exact "
            "result. Do not send the LAN/shared invite to an internet player: it contains a private local address."
        )

    def show_network_status(self):
        if self.temporary_relay:
            dialogs.show_info(
                "Temporary Relay Status",
                f"Relay is running at {self.temporary_relay.address}:443. No router forwarding is needed. "
                "The host's certificate-pinned game connection remains end-to-end through the relay. "
                "End the lobby, or return to the multiplayer menu after the match, to delete this temporary "
                "Droplet and stop its allocation charge.")
            return
        result = self.port_mapping.result() if self.port_mapping else None
        dialogs.show_info(
            "Real-Time Networking Status",
            host_network_diagnostics(self.local_address, self.session.config.port,
                                     bool(self.server and self.server.listening), result)
        )

    def start_match(self):
        try:
            self.session.start(self.session.host_id)
        except RealtimeError as exc:
            dialogs.show_error("Cannot Start", str(exc)); return
        if self.advertiser:
            self.advertiser.stop()
        self.go_to("MAP")

    def request_end_lobby(self):
        dialogs.ask_yes_no(
            "End Real-Time Lobby",
            "End this lobby for every connected player? The server and any temporary relay will stop.",
            lambda confirmed: self.end_lobby() if confirmed else None,
            yes_label="End Lobby", no_label="Keep Lobby")

    def end_lobby(self):
        if self.advertiser: self.advertiser.stop()
        if self.port_mapping: self.port_mapping.stop()
        if self.server:
            self.server.stop("The host ended the real-time lobby. You have been disconnected.")
        self._destroy_temporary_relay()
        self.session = self.server = self.server_map = None
        self.go_to("REALTIME_HOST_SETUP")

    def _destroy_temporary_relay(self):
        if not self.temporary_relay or not self.relay_token:
            return
        relay, token = self.temporary_relay, self.relay_token
        self.temporary_relay = None
        threading.Thread(target=lambda: _delete_relay_quietly(token, relay.droplet_id, relay.firewall_id), daemon=True).start()

    def handle_back_key(self):
        # Escape takes the same deliberate route as End Lobby, rather than
        # silently dismantling a session while the host is waiting for people.
        self.request_end_lobby()

    def update(self):
        if self.session:
            signature = tuple((p.player_id, p.country_id, p.ready, p.connected, p.ping_ms)
                              for p in self.session.players.values())
            mapping = self.port_mapping.result() if self.port_mapping else None
            signature += ((mapping.protocol, mapping.message, mapping.external_address, mapping.external_port)
                          if mapping else ("mapping",))
            if signature != self._lobby_signature:
                self._lobby_signature = signature
                self.refresh_ui()
        super().update()

    def additional_draw(self, surface):
        if not self.session: return
        # The host sees the same current configuration summary guests see,
        # rather than having to infer it from five edit controls. The host owns
        # the invite/start/network controls at y=100/150, so SUMMARY_Y places
        # this read-only summary in the clear title strip above them.
        self._draw_lobby_status(surface, self.session.config, self.session.players,
                                self.session.host_id, self._lobby_nation_data())
        panel = pygame.Rect(10, 200, 290, self.FOCUS_TREES_Y + 46 - 200)
        pygame.draw.rect(surface, (50, 35, 90), panel)
        pygame.draw.rect(surface, (150, 120, 220), panel, 2)
        heading = fonts.get("normal").render("Match Setup (Host)", True, (235, 235, 255))
        surface.blit(heading, heading.get_rect(center=(panel.centerx, panel.y + 12)))


class Realtime_Join(_RealtimeScreen):
    client = None

    back_state = "REAL_TIME_MULTIPLAYER"
    title = "Join Real-Time Match"
    title_y = 40

    def __init__(self):
        super().__init__()
        self.invite_text = ""
        self.name, self.password, self.reconnect_token = "Player", "", ""
        self._shown_reconnect_session = None
        self.lan_browser = LanMatchBrowser()
        self.lan_browser.start()
        self.refresh_ui()

    def _lobby_nation_data(self):
        return _client_nation_data(self.client)

    def refresh_ui(self):
        invite_set = bool(self.invite_text)
        self.elements = [
            Button("centered", 120, "large", "light_blue", "Find LAN Matches", self.find_lan_matches),
            Button("centered", 210, "large", "blue",
                   "Replace Invite Code" if invite_set else "Paste Invite Code", self.edit_invite),
            Button("centered", 300, "medium", "blue", f"Name: {self.name}", self.edit_name),
            Button("centered", 360, "medium", "blue", f"Password: {'SET' if self.password else 'None'}", self.edit_password),
            Button("centered", 420, "medium", "purple", "Reconnect Token" if not self.reconnect_token else "Reconnect Token: SET", self.edit_reconnect_token),
        ]
        # A recovered reconnect code identifies an *existing* player.  Do not
        # silently prefer it over the name the user just entered: joining as a
        # new player and reconnecting are deliberately separate choices.
        if self.reconnect_token:
            self.elements.extend([
                Button("centered-130", 500, "medium", "green", "Join as New Player", self.connect),
                Button("centered+130", 500, "medium", "purple", "Reconnect", self.reconnect),
            ])
        else:
            self.elements.append(Button("centered", 500, "medium", "green", "Join Match", self.connect))
        self.elements.append(make_back_button(self.exit_screen))

    def _edit(self, attr, title, allow_empty=False):
        def saved(value):
            if value is not None: setattr(self, attr, value); self.refresh_ui()
        dialogs.ask_string(title, "Enter value:", saved, initial=getattr(self, attr), allow_empty=allow_empty)

    def edit_invite(self):
        def saved(value):
            if value is None:
                return
            self.invite_text = value
            try:
                self.reconnect_token = load_reconnect_token(decode_invite(value))
            except RealtimeError:
                # The normal Connect action gives the player the fuller
                # malformed-invite explanation; do not retain a code for an
                # unrelated match meanwhile.
                self.reconnect_token = ""
            self.refresh_ui()
        dialogs.ask_string("Real-Time Invite", "Enter value:", saved, initial=self.invite_text)
    def edit_name(self): self._edit("name", "Display Name")
    def edit_password(self): self._edit("password", "Lobby Password", True)
    def edit_reconnect_token(self): self._edit("reconnect_token", "Reconnect Token", True)

    def find_lan_matches(self):
        if IS_WEB:
            dialogs.show_error("Desktop Only", "Real-time multiplayer is available on desktop builds only.")
            return
        self.go_to("REALTIME_LAN_BROWSER")

    def connect(self, reconnect=False):
        if IS_WEB:
            dialogs.show_error("Desktop Only", "Real-time multiplayer is available on desktop builds only.")
            return
        if reconnect and not self.reconnect_token:
            dialogs.show_error("Reconnect Code Required", "Enter the reconnect code for this match first.")
            return
        try:
            invite = decode_invite(self.invite_text)
            client = RealtimeClient(invite)
            client.connect()
            if reconnect:
                client.send("reconnect", {"reconnect_token": self.reconnect_token})
            else:
                client.send("join", {"name": self.name, "password": self.password})
            self.client = client
        except TimeoutError:
            dialogs.show_error(
                "Could Not Connect",
                "The host did not answer in time. For a local match, use Find LAN Matches and make sure both "
                "devices are on the same non-guest network. For an internet match, ask the host to check "
                "Networking Status."
            )
        except (OSError, RealtimeError) as exc:
            dialogs.show_error("Could Not Connect", str(exc))

    def reconnect(self):
        self.connect(reconnect=True)

    def update(self):
        client = self.client
        if client:
            for event in client.poll():
                if event.get("type") == "ok" and event.get("payload", {}).get("state"):
                    self.realtime_client = client
                    self.realtime_view = RemoteSessionView(client, event["payload"]["state"], client.player_id)
                    # Store and display the name actually accepted by the
                    # authoritative server (not merely whatever used to be in
                    # the local input box).
                    if isinstance(client.display_name, str):
                        self.name = client.display_name
                    if client.reconnect_token:
                        persist_reconnect_token(client.invite, client.reconnect_token,
                                                client.display_name or self.name)
                        self.reconnect_token = client.reconnect_token
                        if self._shown_reconnect_session != client.invite["session"]:
                            self._shown_reconnect_session = client.invite["session"]
                            self.show_reconnect_code(client.reconnect_token)
                    self.go_to("REALTIME_REMOTE_LOBBY")
                elif event.get("type") == "error":
                    # A rejected first join leaves an otherwise idle TLS
                    # connection open on the server. Close this attempt so a
                    # corrected name/password always starts from a clean,
                    # unsurprising connection.
                    self.client.close()
                    self.client = None
                    dialogs.show_error("Join Rejected", event.get("payload", {}).get("message", "Unknown error"))
                elif event.get("type") == "disconnected":
                    self.client = None
                    dialogs.show_error("Connection Lost", event.get("payload", {}).get(
                        "message", "The host closed the connection."))
        super().update()

    def show_reconnect_code(self, token):
        copied = pickers.copy_to_clipboard(token)
        copy_note = "It has been copied to your clipboard." if copied else "Copy it from this dialog and keep it private."
        dialogs.show_info(
            "Your Reconnect Code",
            f"{token}\n\nThis code restores your player identity if you disconnect. {copy_note} "
            "Anyone with it can rejoin as you for this match.")


class Realtime_Lan_Browser(_RealtimeScreen):
    """A no-address, no-port join path for matches announced on the LAN."""

    back_state = "REALTIME_JOIN"
    title = "Find LAN Matches"

    def __init__(self):
        super().__init__()
        self.join_screen = None
        self.matches = []
        self._signature = None
        self.refresh_ui()

    def on_enter(self, app, previous):
        self.bind_join(app.states["REALTIME_JOIN"])

    def bind_join(self, join_screen):
        self.join_screen = join_screen
        self._signature = None
        self.refresh_ui()

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen)]
        if not self.join_screen:
            return
        # Opening the screen or Refresh tries the port again: it may have been busy before.
        self.join_screen.lan_browser.start()
        self.matches = self.join_screen.lan_browser.matches()
        self.elements.append(Button("centered", 85, "small", "light_blue", "Refresh Local List", self.refresh_ui))
        if not self.matches:
            status = Button("centered", 180, "medium", "grey",
                            self.join_screen.lan_browser.error or "Searching for open local lobbies...", lambda: None)
            status.fit_text = True
            self.elements.append(status)
            return
        # LanMatchBrowser keeps no more than MAX_LAN_MATCHES, which fills these two columns.
        for index, match in enumerate(self.matches):
            column, row = index % 2, index // 2
            x = "centered-200" if column == 0 else "centered+200"
            # The address tells a real host from a lookalike: announcements are unauthenticated.
            label = f"{match.host_name}: {match.scenario_name} ({match.invite['host']})"
            button = Button(x, 150 + row * 80, "medium", "green", label,
                            lambda selected=match: self.join_match(selected))
            button.fit_text = True
            self.elements.append(button)

    def join_match(self, match):
        self.join_screen.invite_text = encode_invite(match.invite["host"], match.invite["port"],
                                                     match.invite["session"], match.invite["fingerprint"])
        self.join_screen.reconnect_token = load_reconnect_token(decode_invite(self.join_screen.invite_text))
        self.join_screen.refresh_ui()
        self.join_screen.connect()
        # Reuse the normal join screen's response/error handling once the
        # selected local invite has opened its TLS connection.
        self.go_to("REALTIME_JOIN")

    def update(self):
        if self.join_screen:
            matches = self.join_screen.lan_browser.matches()
            signature = tuple((match.invite["session"], match.host_name, match.scenario_name,
                               match.invite["host"], match.invite["port"]) for match in matches)
            if signature != self._signature:
                self._signature = signature
                self.refresh_ui()
        super().update()


class Realtime_Remote_Lobby(_RealtimeLobby):
    back_state = "REAL_TIME_MULTIPLAYER"
    COUNTRY_LIST_TOP = 175
    COUNTRY_LIST_BOTTOM = 545
    READY_BUTTON_Y = 555
    SUMMARY_Y = 70

    def __init__(self):
        super().__init__()
        self.client = self.view = None
        self.reconnect_token = ""
        self.scroll.value = 0
        self.refresh_ui()

    def on_enter(self, app, previous):
        self.bind_join(app.states["REALTIME_JOIN"])

    def prepare_map(self, app):
        map_launch.open_joined_realtime_map(app, self)
        return True

    def prepare_map_steps(self, app):
        return map_launch.open_joined_realtime_map_steps(app, self)

    def bind_join(self, join_screen):
        self.client, self.view = join_screen.realtime_client, join_screen.realtime_view
        self.reconnect_token = join_screen.reconnect_token
        self.scroll.value = 0
        self.refresh_ui()

    def _lobby_nation_data(self):
        return _client_nation_data(self.client)

    def refresh_ui(self):
        self.elements = self._personal_buttons() + [
            Button(20, 145, "left_ui_button", "purple", "Copy Reconnect Code", self.copy_reconnect_code, sound_kind=None,
                   font_preset="tiny"),
            Button(20, 180, "left_ui_button", "blue", "Rename", self.edit_name),
            Button(20, 215, "left_ui_button", "purple", "Match Rules", self.show_match_rules, sound_kind=None),
            Button("centered+280", 100, "medium", "red", "Leave Lobby", self.request_leave),
        ]
        if not self.view:
            return
        me = self.view.players.get(self.view.player_id)
        countries = sorted(getattr(self.view, "available_countries", ()), key=str.casefold)
        self._add_country_rows(countries, self.view.players, me.country_id if me else None,
                               self._lobby_nation_data(),
                               lambda picked: self.client.send("select_country", {"country_id": picked}))
        if me:
            self.elements.append(self._ready_button(me.ready, "Ready", "Mark Ready",
                                                    lambda: self.client.send("ready", {"ready": not me.ready})))

    def update(self):
        if self.client:
            for event in self.client.poll():
                payload = event.get("payload", {})
                state = payload.get("state") if event.get("type") == "ok" else payload if event.get("type") == "state" else None
                if state:
                    self.view.update(state)
                    # Country names are available from the initial state only
                    # after the host chooses a scenario; preserve the list.
                    self.view.available_countries = getattr(self.view, "available_countries", [])
                    self.refresh_ui()
                    if self.view.phase in ("TURN", "PROCESSING", "GAME_OVER"):
                        self.go_to("MAP")
                elif event.get("type") == "map_bundle":
                    # The matching state update carries country names/config;
                    # redraw the rows now their new map assets are available.
                    self.refresh_ui()
                elif event.get("type") == "error":
                    dialogs.show_error("Server Rejected Request", payload.get("message", "Unknown error"))
                elif event.get("type") == "shutdown":
                    self.client.close()
                    self.client = None
                    dialogs.show_info("Match Ended by Host", payload.get(
                        "message", "The host ended the real-time match and disconnected all players."))
                    self.go_to("REAL_TIME_MULTIPLAYER")
                elif event.get("type") == "kicked":
                    self.client.close()
                    self.client = None
                    dialogs.show_info("Removed From Lobby", payload.get(
                        "message", "The host removed you from the real-time lobby."))
                    self.go_to("REAL_TIME_MULTIPLAYER")
                elif event.get("type") == "disconnected":
                    self.client = None
                    dialogs.show_error("Connection Lost", payload.get(
                        "message", "The host closed the connection."))
                    self.go_to("REAL_TIME_MULTIPLAYER")
        super().update()

    def request_leave(self):
        dialogs.ask_yes_no(
            "Leave Real-Time Lobby",
            "Leave this lobby? You can rejoin with your reconnect code while the host keeps it open.",
            lambda confirmed: self.leave() if confirmed else None,
            yes_label="Leave Lobby", no_label="Stay")

    def show_match_rules(self):
        if self.view:
            dialogs.show_info("Real-Time Match Rules", _lobby_rules_text(self.view.config))

    def edit_name(self):
        """Request a server-validated lobby rename for this connected player."""
        if not self.client or not self.view:
            return
        player = self.view.players.get(self.view.player_id)
        if not player:
            return

        def saved(value):
            if value is not None:
                self.client.send("rename", {"name": value})

        dialogs.ask_string("Display Name", "Enter your display name:", saved,
                                  initial=player.name, allow_empty=False)

    def copy_reconnect_code(self):
        if not self.reconnect_token:
            dialogs.show_info("Reconnect Code", "No reconnect code is available for this connection.")
            return
        copied = pickers.copy_to_clipboard(self.reconnect_token)
        copy_note = "Copied to your clipboard." if copied else "Clipboard copy was unavailable; copy the code below."
        dialogs.show_info(
            "Your Reconnect Code",
            f"{self.reconnect_token}\n\n{copy_note} Keep it private: it can restore your identity in this match.")

    def leave(self):
        if self.client: self.client.close()
        self.exit_screen()

    def handle_back_key(self):
        self.request_leave()

    def additional_draw(self, surface):
        if self.view:
            self._draw_lobby_status(surface, self.view.config, self.view.players,
                                    self.view.host_id, self._lobby_nation_data())
