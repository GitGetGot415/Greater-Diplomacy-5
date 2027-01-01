"""Shared combat fixtures: a battle map stand-in, combat units, and damage totals."""

from unittest import mock

import data.constants as c
from data import queries
from tests.stub_map_screen import MapDouble, fill_state_defaults
from data.session_state import LOCAL_PLAY


def neutral_territory():
    """Patch Strategy's territory damage to 1.0 on every tile.

    For tests about lanes, volleys, stacks and conscription rather than
    politics. Otherwise even a country at the centre of the Strategy axis deals
    its core and non-core territory modifiers. tests/test_politics.py covers
    those modifiers.
    """
    strategy = dict(c.POLITICS_AXIS_EFFECTS["strategy"],
                    core_territory_damage=(1.0, 1.0), non_core_territory_damage=(1.0, 1.0))
    return mock.patch.dict(c.POLITICS_AXIS_EFFECTS, {"strategy": strategy})


def install_neutral_territory(module_globals):
    """Give a test module setUpModule/tearDownModule hooks that hold neutral_territory()."""
    patcher = neutral_territory()
    module_globals["setUpModule"] = patcher.start
    module_globals["tearDownModule"] = patcher.stop


class StubBattleMap(MapDouble):
    """Just enough of map_screen to run movement, combat, and capture passes standalone."""

    def __init__(self, terrain="hills"):
        self.default_terrain = terrain
        self.world.map_data = {}
        self.world.id_to_province = {}
        self.world.nation_data = {}
        self.world.scenario_settings = {}
        # conquer_province repaints a pygame surface unless one of these says a
        # repaint would be pointless. There is no surface here, so it always is.
        self.session.mode = LOCAL_PLAY
        self.session.viewing_ai_moves = True
        self.session.ai_is_thinking = False
        self.centers_need_update = False
        fill_state_defaults(self)

    def add_country(self, name, at_war_with=(), faction=""):
        self.world.nation_data[name] = {"name": name, "at_war_with": list(at_war_with), "claims": []}
        if faction:
            queries.set_country_faction(self.world.nation_data, name, faction)
        return self.world.nation_data[name]

    def add_province(self, pid, owner, units=(), terrain=None, cores=None, neighbors=(),
                     turn_start_owner=None):
        prov = {
            "id": pid,
            "owner": owner,
            "_turn_start_owner": owner if turn_start_owner is None else turn_start_owner,
            "terrain": terrain or self.default_terrain,
            "is_coastal": False,
            "cores": [owner] if cores is None else list(cores),
            "neighbors": list(neighbors),
            "units": list(units),
            "building_queue": [],
        }
        self.world.map_data[pid] = prov
        self.world.id_to_province[pid] = prov
        return prov


def unit(owner, attack=100, health=100000, defense=0, path=(), kind="Infantry", speed=1):
    """A unit with enough health to survive the fight, so damage is readable.

    Defense defaults to 0 because apply_group_damage subtracts it flat from each
    defender's share -- with defense in play, "how much did A deal" stops being
    a single number and starts depending on who it landed on.
    """
    return {
        "type": kind,
        "owner": owner,
        "order": {"type": "MOVE", "path": list(path)},
        "speed": speed,
        "health": health,
        "max_health": health,
        "attack": attack,
        "defense": defense,
    }


def damage_taken(units):
    return sum(u["max_health"] - u["health"] for u in units)
