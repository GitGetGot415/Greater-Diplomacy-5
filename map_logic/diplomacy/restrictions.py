"""Timed limits on recruitment and return to a faction after forced removal.

Each restriction stores a turn countdown. Faction rejoin keys include the
faction ID so each former faction can have its own expiry.

Deliberately not in data/queries/: a mod may ship its own copy of one of those files
and shadow it wholesale, which would take a brand new function with it. See the
note in map_logic/ai/ai_world.py.
"""

from data import queries
from data.state_access import world_for
from data.number_utils import count_label
from map_logic.diplomacy import global_rules

_FACTION_REJOIN_PREFIX = "faction_rejoin:"


def get(country, nation_data):
    """This country's restriction block, or an empty one. Never creates it."""
    entry = nation_data.get(country, {}).get("restrictions")
    return entry if isinstance(entry, dict) else {}


def turns_left(country, nation_data, restriction):
    return int(get(country, nation_data).get(restriction, 0) or 0)


def recruitment_block_reason(context, country):
    """Why this country may not put anything new in a unit queue, or an empty string."""
    if turns_left(country, world_for(context).nation_data, "demilitarized") > 0:
        return "That country cannot recruit units under its treaty restrictions."
    return global_rules.country_rule_reason(context, country, global_rules.RECRUIT_UNITS)


def block_faction_rejoin(country, nation_data, turns):
    """Record the country's current faction before removing its membership."""
    if turns <= 0:
        return
    faction_id = queries.get_country_faction_id(nation_data, country)
    if faction_id:
        key = _FACTION_REJOIN_PREFIX + faction_id
        entry = nation_data[country].setdefault("restrictions", {})
        entry[key] = max(turns_left(country, nation_data, key), turns)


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
    """Ages one country's restrictions down a turn, clearing the spent ones.

    Takes the country's own dict rather than the whole map, to sit alongside the
    truce and modifier decay in diplomacy_upkeep that does the same.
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
