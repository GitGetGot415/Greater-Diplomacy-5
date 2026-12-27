"""Timed limits on armies, recruitment, and return to a faction after forced removal.

Each restriction stores a turn countdown. Faction rejoin keys include the
faction ID so each former faction can have its own expiry.

Deliberately not in data/queries/: a mod may ship its own copy of one of those files
and shadow it wholesale, which would take a brand new function with it. See the
note in map_logic/ai/ai_world.py.
"""

from data import queries
from data.number_utils import count_label

_FACTION_REJOIN_PREFIX = "faction_rejoin:"
ARMY_LOCK = "army_locked"


def get(nation, nation_data):
    """This nation's restriction block, or an empty one. Never creates it."""
    entry = nation_data.get(nation, {}).get("restrictions")
    return entry if isinstance(entry, dict) else {}


def turns_left(nation, nation_data, restriction):
    return int(get(nation, nation_data).get(restriction, 0) or 0)


def army_lock_reason(nation, nation_data):
    """Why this nation's army cannot act, or an empty string. The lock has no effect in a war."""
    turns = turns_left(nation, nation_data, ARMY_LOCK)
    if turns <= 0 or queries.get_enemies(nation, nation_data):
        return ""
    return f"The army cannot act for {count_label(turns, 'turn')}."


def can_raise_units(nation, nation_data):
    """Whether this nation may put anything new in a unit queue."""
    return turns_left(nation, nation_data, "demilitarized") <= 0 and not army_lock_reason(nation, nation_data)


def block_faction_rejoin(nation, nation_data, turns):
    """Record the country's current faction before removing its membership."""
    if turns <= 0:
        return
    faction_id = queries.get_country_faction_id(nation_data, nation)
    if faction_id:
        key = _FACTION_REJOIN_PREFIX + faction_id
        entry = nation_data[nation].setdefault("restrictions", {})
        entry[key] = max(turns_left(nation, nation_data, key), turns)


def faction_rejoin_block_reason(host, joiner, nation_data):
    if not get(joiner, nation_data):
        return ""
    faction_id = queries.get_country_faction_id(nation_data, host)
    turns = turns_left(joiner, nation_data, _FACTION_REJOIN_PREFIX + faction_id) if faction_id else 0
    if turns <= 0:
        return ""
    return f"That country can rejoin this faction in {count_label(turns, 'turn')}."


def faction_request_block_reason(action, sender, target, nation_data):
    if action == "FACTION_INVITE":
        return faction_rejoin_block_reason(sender, target, nation_data)
    if action == "JOIN_FACTION_REQ":
        return faction_rejoin_block_reason(target, sender, nation_data)
    return ""


def tick(data):
    """Ages one nation's restrictions down a turn, clearing the spent ones.

    Takes the nation's own dict rather than the whole map, to sit alongside the
    truce and modifier decay in diplomacy_processor that does the same.
    """
    entry = data.get("restrictions")
    if not isinstance(entry, dict):
        return
    for name in list(entry.keys()):
        entry[name] = int(entry[name] or 0) - 1
        if entry[name] <= 0:
            del entry[name]
    if not entry:
        data.pop("restrictions", None)
