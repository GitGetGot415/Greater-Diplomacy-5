"""Shared pygame-free stand-ins for the map screen.

map_double and fill_state_defaults give any double the world and session fields
of a live Map. StubMapScreen is just big enough to run a turn of diplomacy:
process_diplomacy_turn only reaches for a handful of attributes, so the whole
world can be a couple of provinces and a nation_data dict. force_skip_llm keeps
the AI's canned fallback answers in play instead of reaching for the network.
"""

import asyncio
import os
import sys
from dataclasses import fields
from types import FunctionType, SimpleNamespace
from unittest import mock

# Import the game package from the repo root regardless of where tests run from
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

from data import queries
import data.constants as c
from data.game_state import WorldState
from data.session_state import LOCAL_PLAY, SessionState
from data.state_access import StateAccess
from ui.camera.camera_handler import MapCamera
from ui.widgets.scroll_state import ScrollPaneOwner


# Presentation state of a live Map that shared draw and input helpers read.
UI_STATE = {
    "camera": None, "top_bar_rect": None, "bot_bar_rect": None, "raised_rect": None,
    "ui_background_rect": None, "hide_raised_rect": False, "hide_flag": False,
    "selected_province": None, "selected_unit_ids": (), "unit_stack_hitboxes": (),
    "unit_view_filter": queries.DEFAULT_UNIT_VIEW_FILTER, "partial_visible_provinces": None,
    "extreme_hidden_provinces": frozenset(), "bg_color": c.OCEAN_DARK_BLUE,
    "show_player_ready_screen": False,
    "multiplayer_host_mode": False, "multiplayer_player_key": "",
    "army_panel_visible_in_orders": False, "army_group_transition_states": None,
    "btn_realtime_details": None,
    "strategic_unit_fade_states": None, "_minimap_image_cache": None, "unit_view_buttons": {},
    "unit_view_bar_collapsed": False, "btn_unit_view_toggle": None,
    "_ignore_left_until_release": False, "_ignore_right_until_release": False,
    "_unit_render_index_cache": None, "_combat_unit_view_cache": None, "_area_unit_cluster_cache": None,
    "_combat_bubble_records_cache": None, "_midpoint_bounce_cache": None, "_unit_roster_cache": None, "_map_surface_cache": None,
    "_fog_surface_cache": None, "_relations_viewpoint": None, "_relations_scores": {},
    "_relations_hovered_province": None,
    "_viewport_scale_cache": None, "_unit_layer_cache": None, "_hover_glow_scale_cache": None,
    "_badge_state_cache": None, "is_unit_selected": lambda _unit: False,
    "tactical_combat_supply": (None, None), "queue_scroll_max": 0, "loaded_tournament_path": None,
    "pending_unit": None, "_orders_return_to_province_menu": True, "_orders_entered_from_combat_bubble": False,
    "_tooltip_conversions": (None, None), "ready_btn_rect": None, "force_skip_btn_rect": None,
    "multi_turn_abort_btn_rect": None, "confirm_rect": None, "cancel_rect": None,
    "map_mode": "POLITICAL", "secondary_mode": "BLANK",
    "hide_top_info": False, "unit_view_bar_offset": 0, "btn_setup_ironman_mode": None,
    "_relation_indicator_cache": None, "_volunteer_list_cache": None, "_tooltip_tile_yields": None, "_tooltip_tile_is_core": True,
    "_tooltip_building_stamp": None, "country_economy_summaries": {}, "navigation_intro_popup": None,
    "_tooltip_building_yields": (), "_tooltip_output_multiplier": 1.0, "hovered_province": None,
    "unit_selection_drag": None, "unassigned_army_card": None, "unassigned_army_country": None,
}


def fill_state_defaults(target):
    """Give a map double the presentation defaults of a live Map.

    World and session state belongs to the double's own owners (see MapDouble).
    Attributes that the double already has are kept.
    """
    for name, value in vars(StateAccess).items():
        if not name.startswith("__") and not isinstance(value, (property, FunctionType)):
            if not hasattr(target, name):
                setattr(target, name, value)
    for name, value in UI_STATE.items():
        if not hasattr(target, name):
            setattr(target, name, value)
    if target.camera is None:
        # A live map always has a camera. This one shows single units, not army icons.
        target.camera = MapCamera(c.MAX_CAMERA_ZOOM)
    return target


WORLD_FIELDS = frozenset(item.name for item in fields(WorldState))
SESSION_FIELDS = frozenset(item.name for item in fields(SessionState))


def state_owner(double, name):
    """The object that owns `name` on a map double: its world, its session, or the double itself."""
    if name in WORLD_FIELDS:
        return double.world
    if name in SESSION_FIELDS:
        return double.session
    return double


class MapDouble(ScrollPaneOwner, StateAccess):
    """A pygame-free map double that owns world and session state like a live Map.

    Keyword arguments and class attributes named after world or session fields
    are stored on the double's world or session, where game code reads them.
    """
    _state_defaults = {}

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        defaults = dict(cls._state_defaults)
        for name in [name for name in vars(cls) if name in WORLD_FIELDS or name in SESSION_FIELDS]:
            defaults[name] = vars(cls)[name]
            delattr(cls, name)
        cls._state_defaults = defaults

    def __new__(cls, *args, **kwargs):
        double = super().__new__(cls)
        for name, value in cls._state_defaults.items():
            setattr(state_owner(double, name), name, value)
        return double

    def __init__(self, **attributes):
        for name, value in attributes.items():
            setattr(state_owner(self, name), name, value)

    def can_select_map_units(self):
        return True

    def invalidate_map_presentation_cache(self, *, orders_only=False):
        """Prepare the army cards again, as the live Map does after a unit or roster change."""
        # The panel loads pygame modules, which the other stand-ins here do not need.
        from ui.panels import army_panel
        self._presentation_cache_revision += 1
        army_panel.prepare(self)


def map_double(**attributes):
    """Return a map double with live Map field defaults."""
    return fill_state_defaults(MapDouble(**attributes))


def mock_map(**attributes):
    """A Mock map screen with real world and session state, for screens that call arbitrary map methods."""
    double = mock.Mock()
    double.world, double.session = WorldState(), SessionState()
    for name, value in attributes.items():
        setattr(state_owner(double, name), name, value)
    return double


def bare_orders_screen():
    """An Orders_Screen without layout, holding the order state that __init__ sets."""
    # Orders loads pygame screen modules, which the other stand-ins here do not need.
    from screens.game.orders import Orders_Screen
    screen = object.__new__(Orders_Screen)
    screen.read_only = False
    screen.target_province = None
    screen.bombarding_unit_index = None
    screen._consume_bombard_target_release = False
    screen._air_target_records = []
    screen._air_target_mission = None
    screen._air_range_input_key = None
    screen._air_range_records = []
    screen.battle_screen = None
    return screen


def sample_map_screen():
    """A one-province map double with every saved world and session field set."""
    province = {
        "id": 7,
        "terrain": "plains",
        "center": [12, 34],
        "neighbors": [6, 8],
        "json_key": "(7, 0, 0)",
        "map_color": [7, 0, 0],
        "owner": "Avaria",
        "cores": ["Avaria"],
        "is_coastal": True,
        "units": [{"type": "Infantry", "owner": "Avaria"}],
        "building_queue": [],
        "unit_queue": [{"type": "Infantry", "turns_left": 2}],
        "orders": [],
        "resources": {"Oil": 20},
        "buildings": ["Factory"],
    }
    return map_double(
        map_data={(7, 0, 0): province},
        raw_json_data={"(7, 0, 0)": {"id": 7, "terrain": "plains"}},
        time_manager=SimpleNamespace(day=15, month_index=5, year=1939, total_turns=12),
        loop_map=True,
        player_country="Avaria",
        active_players=["Avaria"],
        current_player_index=0,
        scenario_settings={"days_per_turn": 30},
        script_variables=[{"name": "event_flag", "value": True}],
        default_research={"infantry_type": 3},
        nation_data={"Avaria": {"name": "Avaria", "materials": 200}},
    )


class StubTimeManager:
    def __init__(self):
        self.total_turns = 0

    def get_date_string(self):
        return f"Turn {self.total_turns}"


class StubMapScreen(MapDouble):
    """Minimal map_screen for the diplomacy engine."""

    def __init__(self, nations, human_players=("A",)):
        self.world.nation_data = {}
        self.world.map_data = {}
        self.world.id_to_province = {}
        self.world.time_manager = StubTimeManager()
        self.session.active_players = list(human_players)
        self.session.player_country = self.session.active_players[0] if self.session.active_players else ""
        self.session.tactical_mode = False

        # LLM plumbing -- skipped entirely, answers come from the fallback table
        self.session.force_skip_llm = True
        self.session.loading_status_text = ""
        self.session.progress["responsive_tasks"].total = 0
        self.session.progress["responsive_tasks"].completed = 0
        # Each AI nation's menu of legal moves, held between the proactive
        # pass that builds it and the director pass that picks from it.
        self.session.proactive_choices = []
        self.session.progress["proactive_tasks"].total = 0
        self.session.progress["proactive_tasks"].completed = 0
        # The turn loading screen's model threads panel, closed.
        self.llm_threads_open = False
        self.llm_threads_selected = None
        self.llm_threads_scroll = 0
        # Set only while prepare_turn's AI passes run; the diplomacy engine
        # these tests drive never has one, and must not need one.
        self.ai_world = None

        self.feedback = []
        self.world.scenario_settings = {}
        self.world.script_variables = []

        # conquer_province repaints the political map surface unless one of
        # these says a repaint would be pointless. There is no surface here at
        # all, so it always is -- which is what lets a deal that moves territory
        # be tested without pygame.
        self.session.mode = LOCAL_PLAY
        self.session.viewing_ai_moves = False
        self.session.ai_is_thinking = True
        self.centers_need_update = False
        self.map_mode = "POLITICAL"
        self.political_map = None
        self.id_map = None

        # What each nation produces a turn, which is what caps a treaty's
        # payments (deal.resource_cap). A stub nation owns one province and
        # would really earn about a hundred materials, which would put every
        # round number a test wants to move over the ceiling; the default here
        # is deliberately generous so that only a test which sets it low is
        # testing the cap. deal_effects.economies_for reads this attribute.
        self.economies = {}

        self._next_prov_id = 1
        for name in nations:
            self._add_nation(name)
        fill_state_defaults(self)

    def _add_nation(self, name):
        self.world.nation_data[name] = {
            "name": name,
            "is_playable": True,
            "at_war_with": [],
            "pending_diplomacy": {},
            "diplo_responses": {},
            "draft_lists": {},
            "inbox": [],
            "claims": [],
            "puppets": [],
            "master": "",
            "puppet_type": "",
            "faction": "",
            "is_faction_leader": False,
            "military_access": [],
            "materials": 1000,
            "fuel": 1000,
        }
        self.set_income(name)
        # One province each, so get_living_nations sees everyone as alive
        self.add_province(name, cores=[name])

    def set_income(self, nation, materials=5000, fuel=5000, manpower=5000):
        """What `nation` produces a turn, before upkeep. See `economies`."""
        self.economies[nation] = {
            "total_inc": {"materials": materials, "fuel": fuel, "manpower": manpower}
        }

    def add_province(self, owner, cores=None, **fields):
        """Another tile on the map. Returns it, so a test can dirty it further."""
        prov_id = self._next_prov_id
        self._next_prov_id += 1
        prov = {"id": prov_id, "owner": owner, "cores": list(cores or []),
                "neighbors": [], "units": [], "buildings": [],
                "map_color": (prov_id, 0, 0)}
        prov.update(fields)
        self.world.map_data[str(prov_id)] = prov
        self.world.id_to_province[prov_id] = prov
        return prov

    def border(self, *prov_ids):
        """Makes these provinces neighbours, each of every other.

        A stub province is an island by default, which was fine while nothing in
        diplomacy asked where anything was. Territory terms do now -- land has
        to be within reach of whoever receives it, see
        map_logic/diplomacy/reach.py -- so a fixture that moves a province has
        to say who is next door to it.
        """
        for prov_id in prov_ids:
            mine = self.world.id_to_province[int(prov_id)].setdefault("neighbors", [])
            for other in prov_ids:
                if other != prov_id and int(other) not in mine:
                    mine.append(int(other))

    def home_of(self, nation):
        """The first province this nation was given. See _add_nation."""
        return next(p for p in self.world.map_data.values() if p["owner"] == nation)

    def owner_of(self, prov_id):
        return self.world.id_to_province[prov_id]["owner"]

    def show_feedback(self, text):
        self.feedback.append(text)

    def refresh_diplomacy_maps(self):
        pass

    def refresh_map_layers(self, *layers):
        """Test-double counterpart of Map.refresh_map_layers.

        Rendering is outside this lightweight diplomacy fixture's scope, but
        recording requests lets callers share the real Map API without six
        no-op refresh methods.
        """
        self.refreshed_map_layers = getattr(self, "refreshed_map_layers", []) + list(layers)

    # --- helpers used by the tests -------------------------------------------------

    def run_turn(self):
        """Advances one diplomatic turn."""
        from map_logic.diplomacy import diplomacy_processor
        self.world.time_manager.total_turns += 1
        asyncio.run(diplomacy_processor.process_diplomacy_turn(self))

    def thread(self, owner, other):
        """The conversation `owner` can see with `other`, oldest first.

        Returns (direction, content) pairs where direction is "in" or "out".
        """
        out = []
        for msg in reversed(self.world.nation_data[owner]["inbox"]):
            sender = msg.get("sender", "")
            if sender == other:
                out.append(("in", msg.get("content", "")))
            elif sender == f"To: {other}":
                out.append(("out", msg.get("content", "")))
        return out

    def inbound(self, owner, other):
        """Just the messages `owner` received from `other`."""
        return [content for direction, content in self.thread(owner, other) if direction == "in"]

    def pending(self, sender, target):
        from map_logic.diplomacy import diplomacy_messages
        return diplomacy_messages.get_pending(self.world.nation_data, sender, target)

    def pending_action(self, sender, target):
        return self.pending(sender, target).get("action", "")

    def set_war(self, a, b):
        self.world.nation_data[a]["at_war_with"].append(b)
        self.world.nation_data[b]["at_war_with"].append(a)

    def set_faction(self, faction_name, leader, *members):
        queries.set_country_faction(self.world.nation_data, leader, faction_name)
        queries.set_faction_leadership(self.world.nation_data, leader, True)
        for m in members:
            queries.set_country_faction(self.world.nation_data, m, faction_name)
            queries.set_faction_leadership(self.world.nation_data, m, False)

    def propose(self, sender, target, action, message="", parameters=None):
        """Queues an outgoing proposal exactly as the player's buttons would."""
        from map_logic.diplomacy import diplomacy_processor
        return diplomacy_processor.toggle_diplomacy_action(
            self, sender, target, action, message, parameters=parameters)

    def answer(self, responder, sender, verdict, action, message=""):
        """Queues an answer to an incoming proposal."""
        from map_logic.diplomacy import diplomacy_processor
        return diplomacy_processor.toggle_diplomatic_response(
            self.world.nation_data, responder, sender, verdict, action, message)


def apply_drafts(actions, drafts):
    """Validate every country's commands, then apply them, as tournament and real-time hosts do."""
    actions.apply_validated_drafts({country: actions.validate_draft(country, commands)
                                    for country, commands in drafts.items()})


def synchronous_progress(jobs, worker, _caption, on_result):
    """Stand in for run_with_progress by running each job inline, in order."""
    for job in jobs:
        result = worker(job)
        if result:
            on_result(result)
