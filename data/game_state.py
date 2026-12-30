"""Own world data without presentation or transports."""

import copy


from dataclasses import dataclass, field
from data.constants import DEFAULT_IRONMAN_MODE
from data.map.history_io import HistoryEncoder
from data.runtime_rules import RuntimeRules
from map_logic.system32.time_handler import TimeHandler

from data.world_nations import WorldNations


@dataclass
class WorldState:
    map_data: dict = field(default_factory=dict)
    id_to_province: dict = field(default_factory=dict)
    nation_data: dict = field(default_factory=dict)
    raw_json_data: dict = field(default_factory=dict)
    history: dict = field(default_factory=dict)
    # Compressed copy of history that later saves extend. Saves do not store it.
    history_encoder: HistoryEncoder = field(default_factory=HistoryEncoder, repr=False, compare=False)
    ironman_mode: bool = DEFAULT_IRONMAN_MODE
    scenario_settings: dict = field(default_factory=dict)
    scenario_metadata: dict = field(default_factory=dict)
    # Map editor choices for a standalone game export. See queries.normalized_standalone_export_settings.
    standalone_export_settings: dict = field(default_factory=dict)
    runtime_rules: RuntimeRules = field(default_factory=RuntimeRules)
    factions: dict | None = None
    faction_membership: dict = field(default_factory=dict)
    diplomacy_revision: int = 0
    script_variables: list = field(default_factory=list)
    global_rules: list = field(default_factory=list)
    # The map maker's waits before AI countries may declare war. map_logic/scenario_options.py owns the shape.
    ai_war_waits: dict = field(default_factory=dict)
    # {mod ID: what a Python mod stored with modding.saved_data}. Kept while the mod is missing or off.
    mod_data: dict = field(default_factory=dict)
    # {mod ID: {event ID: [countries that ran it]}} for the mod events of map_logic/ai/scripted_events.py.
    fired_mod_events: dict = field(default_factory=dict)
    default_research: object = None
    default_focus_tree: dict = field(default_factory=dict)
    time_manager: TimeHandler = field(default_factory=TimeHandler)
    loop_map: bool = False
    map_w: int = 0
    map_h: int = 0
    unit_event_log: dict = field(default_factory=lambda: {"turn": 0, "events": []})

    def __post_init__(self):
        if not self.nation_data and self.factions is None:
            self.factions = {}
            return
        # Faction services use WorldState through state_access.
        from map_logic.diplomacy import faction_records

        faction_records.restore(self, self.factions)

    def __setattr__(self, name, value):
        if name != "nation_data":
            object.__setattr__(self, name, value)
            return
        replace = "nation_data" in self.__dict__
        object.__setattr__(self, name, WorldNations(self, value))
        if replace:
            # A whole country snapshot may come from an older caller or scenario.
            from map_logic.diplomacy import faction_records

            faction_records.restore(self, value.world.factions if isinstance(value, WorldNations) else None)

    def __copy__(self):
        result = object.__new__(type(self))
        for name, value in self.__dict__.items():
            if name in ("scenario_settings", "scenario_metadata", "standalone_export_settings", "runtime_rules", "default_focus_tree",
                        "factions", "faction_membership"):
                value = copy.deepcopy(value)
            elif isinstance(value, (dict, list)):
                value = value.copy()
            object.__setattr__(result, name, value)
        object.__setattr__(result, "nation_data", WorldNations(result, copy.deepcopy(self.nation_data)))
        return result

    def __deepcopy__(self, memo):
        result = object.__new__(type(self))
        memo[id(self)] = result
        for name, value in self.__dict__.items():
            object.__setattr__(result, name, copy.deepcopy(value, memo))
        object.__setattr__(result, "nation_data", WorldNations(result, result.nation_data))
        return result
