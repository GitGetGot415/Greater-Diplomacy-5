"""Load repairs. They compare saved data with the active libraries and run on every load.

They are not conversion rules for older formats. A changed library changes their result.
"""

import re

from map_logic.diplomacy.diplomacy_events import log_global_event


_BUILDING_LEVEL_NAME = re.compile(r"(.+) Lvl (-?\d+)")
_UNIT_LEVEL_NAME = re.compile(r"(.+) ([IVXLCDM]+)")


def clamp_building_level(name, building_library):
    """Return the building a saved name means in the active library, or None.

    A numbered building whose level is not in the library moves to the nearest
    existing level of its family. A name with no family in the library gives None.
    """
    if not isinstance(name, str):
        return None
    if name in building_library:
        return name
    match = _BUILDING_LEVEL_NAME.fullmatch(name) if isinstance(name, str) else None
    if not match:
        return None
    family, level = match.group(1), int(match.group(2))
    levels = [int(other.group(2)) for other in map(_BUILDING_LEVEL_NAME.fullmatch, building_library)
              if other and other.group(1) == family]
    if not levels:
        return None
    nearest = min(levels, key=lambda candidate: (abs(candidate - level), candidate))
    return f"{family} Lvl {nearest}"


def clamp_building_queue(queue, building_library):
    """Move queued numbered buildings to the nearest level in the active library.

    Orders without a level, such as core orders, and names with no family stay as they are.
    """
    for entry in queue:
        if isinstance(entry, dict):
            clamped = clamp_building_level(entry.get("item_name"), building_library)
            if clamped:
                entry["item_name"] = clamped


def clamp_unit_level(name, unit_library):
    """Return the unit a saved name means in the active library.

    A numbered unit whose level is not in the library moves to the nearest
    existing level of its family. A name with no family in the library stays.
    """
    # Local import: avoids a circular import with data.queries.
    from data import queries

    if name in unit_library:
        return name
    match = _UNIT_LEVEL_NAME.fullmatch(name)
    if not match:
        return name
    family, level = match.group(1), queries.roman_to_int(match.group(2))
    levels = {queries.roman_to_int(other.group(2)): other.group(0)
              for other in map(_UNIT_LEVEL_NAME.fullmatch, unit_library)
              if other and other.group(1) == family}
    if not levels:
        return name
    return levels[min(levels, key=lambda candidate: (abs(candidate - level), candidate))]


def repair_puppet_links(nation_data):
    """Restores the master's side of every puppet link, and removes wars of a country with itself.

    The game now prevents both states, but older saves can hold them. A puppet
    that lost its land kept naming a master that no longer listed it, and a war
    inside an imperial family could put a country on its own war list. The
    puppet's record decides. A link that cannot exist is removed instead.
    """
    # Local import: avoids a circular import with map_logic.diplomacy.puppet_actions.
    from map_logic.diplomacy.puppet_actions import would_create_puppet_cycle

    for name, data in list(nation_data.items()):
        if not isinstance(data, dict):
            continue
        if name in data.get("at_war_with", ()):
            data["at_war_with"] = [enemy for enemy in data["at_war_with"] if enemy != name]
            log_global_event(nation_data, f"{name} is no longer at war with itself.")

        master = data.get("master")
        if not master:
            continue
        master_data = nation_data.get(master)
        known = isinstance(master_data, dict)
        if known and name in master_data.get("puppets", ()):
            continue
        if known and not would_create_puppet_cycle(master, name, nation_data):
            master_data.setdefault("puppets", []).append(name)
            log_global_event(nation_data, f"{name} is counted among the puppets of {master} again.")
        else:
            data["master"] = data["puppet_type"] = ""
            log_global_event(nation_data, f"{name} is no longer a puppet: {master} cannot be its master.")


def repair_faction_rosters(nation_data, map_data):
    """Drops from every faction roster the members who should never have been on it.

    Two states the engine now prevents but older saves are already in, because
    nothing checked them:

      - a puppet in a faction its master is not in. A subject holds whatever its
        master holds; it does not sign its own pacts. saves/Madagascar but not
        France has French Madagascar in the Axis while Vichy France, its master,
        is in nothing at all.
      - two members of the same faction at war. This was possible when a master
        attacked its own puppet: the puppet became independent, but the normal
        faction-leave guard had refused to move it first.

    Membership is cleared; nothing else about the nation is touched, and no
    nation is deleted. Each repair is logged, so a roster changing between one
    session and the next is traceable rather than mysterious.
    """
    # Local import: avoids a circular import with data.queries.
    from data import queries

    for name, data in list(nation_data.items()):
        if not isinstance(data, dict) or not data.get("faction"):
            continue

        master = data.get("master", "")
        if master and nation_data.get(master, {}).get("faction", "") != data["faction"]:
            reason = f"its master {master} is not in it"
        else:
            continue

        log_global_event(nation_data,
                         f"{name} is no longer counted among {data['faction']}: {reason}.")
        data["faction"] = ""
        data["is_faction_leader"] = False

    # A repaired save can still contain a historical internal war. Keep the
    # war intact, but remove the least-established side from the faction so the
    # game never loads two allies as enemies. Prefer a non-leader and then a
    # puppet; the alphabetical tie-break makes this recovery deterministic.
    seen_pairs = set()
    for name, data in sorted(nation_data.items()):
        if not isinstance(data, dict):
            continue
        for enemy in data.get("at_war_with", []):
            if not isinstance(enemy, str) or enemy not in nation_data:
                continue
            pair = tuple(sorted((name, enemy)))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)

            other = nation_data.get(enemy, {})
            if not (isinstance(other, dict)
                    and queries.are_in_same_faction(name, enemy, nation_data)):
                continue

            def removal_priority(member):
                member_data = nation_data[member]
                try:
                    tenure = int(member_data.get("faction_tenure", 0) or 0)
                except (TypeError, ValueError):
                    tenure = 0
                return (bool(member_data.get("is_faction_leader")),
                        not bool(member_data.get("master", "")), tenure, member)

            leaver = min((name, enemy), key=removal_priority)
            faction = nation_data[leaver]["faction"]
            log_global_event(
                nation_data,
                f"{leaver} is no longer counted among {faction}: it is at war with "
                f"fellow member {enemy if leaver == name else name}.")
            nation_data[leaver]["faction"] = ""
            nation_data[leaver]["is_faction_leader"] = False
