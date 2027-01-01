"""Faction and alliance membership, leadership, friendly-country lookups, and pre-war snapshots."""

import contextlib
import data.constants as c
import threading
from map_logic.diplomacy import faction_records
from data.queries.diplomacy import get_enemies


# Faction and alliance membership are pure derived data, but resolving either
# means scanning every country -- and AI pathfinding asks for them hundreds of
# thousands of times per turn. diplomacy_snapshot() memoises those lookups for
# the length of a pass that only reads them. It is deliberately opt-in and
# thread-local: outside the block, and on every other thread, these queries
# recompute exactly as before, so no mutation can ever observe a stale answer.
_DIPLO_LOCAL = threading.local()


@contextlib.contextmanager
def diplomacy_snapshot(freeze_access=True):
    """Memoises faction/friendly lookups for the duration of a read-only pass.

    Only wrap code that leaves "faction", "master", and "puppets"
    alone -- a change to any of those inside the block would be invisible to the
    rest of it.

    freeze_access additionally memoises the "may I stand on this tile" rule,
    which also turns on military_access and on queued war declarations; pass
    False for a pass that edits either while it runs. Nesting is safe, and the
    inner block reuses the outer snapshot as-is.
    """
    if getattr(_DIPLO_LOCAL, "store", None) is not None:
        yield
        return

    _DIPLO_LOCAL.store = {
        "friendly": {},
        "entry": {} if freeze_access else None,
    }
    try:
        yield
    finally:
        _DIPLO_LOCAL.store = None


def iter_masters(country, nation_data):
    """Visit every master above a country once, from its own master up, even if old data contains a cycle."""
    visited = {country}
    while (country := nation_data.get(country, {}).get("master")) and country not in visited:
        visited.add(country)
        yield country


def get_imperial_family(country, nation_data):
    """Return the country, every master above it, and every puppet at any level below the highest master."""
    line = [country, *iter_masters(country, nation_data)]
    return {*line, *iter_puppet_descendants(line[-1], nation_data)}


def are_distant_family(country, other, nation_data):
    """Whether two countries share an imperial family but are not direct master and puppet.

    Only a war between a master and its own puppet ends a puppet link. Any other
    war inside a family would leave its members linked and at war.
    """
    return (country != other and other in get_imperial_family(country, nation_data)
            and nation_data.get(country, {}).get("master") != other and nation_data.get(other, {}).get("master") != country)


def iter_puppet_descendants(master, nation_data):
    """Visit every descendant once, even if old data contains a cycle."""
    visited = {master}
    pending = list(reversed(nation_data.get(master, {}).get("puppets", [])))
    while pending:
        puppet = pending.pop()
        if puppet in visited:
            continue
        visited.add(puppet)
        yield puppet
        pending.extend(reversed(nation_data.get(puppet, {}).get("puppets", [])))


def get_country_faction(country, nation_data):
    """Return the faction's display name for a country, or an empty string."""
    record = faction_records.country_record(nation_data, country)
    return record["name"] if record else ""


def _compute_friendly_countries(country, nation_data):
    friendly = get_imperial_family(country, nation_data)
    faction = get_country_faction(country, nation_data)
    if faction:
        friendly.update(get_faction_members(faction, nation_data))
    return friendly


def friendly_countries_view(country, nation_data):
    """Friendly-country lookup for membership tests only -- never mutate the result.

    Hands back the snapshot's shared frozenset when one is active, which is what
    makes the movement rules cheap enough to call once per pathfinding edge.
    Callers that need their own mutable copy want get_all_friendly_countries.
    """
    store = getattr(_DIPLO_LOCAL, "store", None)
    if store is None:
        return _compute_friendly_countries(country, nation_data)

    key = (id(nation_data), country)
    cached = store["friendly"].get(key)
    if cached is None:
        cached = frozenset(_compute_friendly_countries(country, nation_data))
        store["friendly"][key] = cached
    return cached


def get_all_friendly_countries(country, nation_data):
    """Fetch a country, its faction members, and its imperial family."""
    return set(friendly_countries_view(country, nation_data))


def are_in_same_faction(country_a, country_b, nation_data):
    """Return whether both countries belong to the same faction."""
    faction = faction_records.country_identity(nation_data, country_a)
    return faction is not None and faction == faction_records.country_identity(nation_data, country_b)


def get_country_side(country, nation_data):
    """Fetch a country's friendly countries and all their direct subjects."""
    friendly = get_all_friendly_countries(country, nation_data)
    return friendly | {subject for member in friendly
                       for subject in nation_data.get(member, {}).get("puppets", ())}


def allied_war_conflicts(country, other, nation_data):
    """Return other's enemies on country's side, then country's enemies on other's side."""
    return (get_country_side(country, nation_data).intersection(get_enemies(other, nation_data)),
            get_country_side(other, nation_data).intersection(get_enemies(country, nation_data)))


def get_faction_names(nation_data):
    return sorted(record["name"] for record in faction_records.records_for(nation_data).values())


def get_faction_members(faction_name, nation_data):
    """Returns a list of all countries currently in the specified faction."""
    record = faction_records.find(nation_data, faction_name) if faction_name else None
    return list(record["members"]) if record else []


def get_faction_research_bonus(country, tech_key, target_level, nation_data):
    """Return this faction's research-sharing bonus for one tech level.

    Only *other* members of the country's current faction count, and a member
    must have completed at least the level the country is pursuing.  That makes
    a faction member with Infantry III useful for an ally researching Infantry
    I or II, but not for an ally moving on to Infantry IV.
    """
    faction = get_country_faction(country, nation_data)
    if not faction:
        return 0.0

    try:
        target_level = int(target_level)
    except (TypeError, ValueError):
        return 0.0

    if target_level < 1:
        return 0.0

    completed_by_partners = sum(
        1 for member in get_faction_members(faction, nation_data)
        if member != country
        and nation_data.get(member, {}).get("research", {}).get(tech_key, 0) >= target_level
    )
    return min(completed_by_partners * c.FACTION_RESEARCH_BONUS_PER_MEMBER,
               c.FACTION_RESEARCH_BONUS_CAP)


def get_faction_leader(faction_name, nation_data):
    """Returns the leader of the specified faction."""
    record = faction_records.find(nation_data, faction_name) if faction_name else None
    return record["leader"] if record else None


def set_country_faction(nation_data, country, faction):
    faction_records.set_membership(nation_data, country, faction)


def get_country_faction_id(context, country):
    return faction_records.country_identity(context, country)


def set_faction_leadership(nation_data, country, is_leader):
    faction_records.set_leadership(nation_data, country, is_leader)


def is_faction_leader(country, nation_data):
    """Returns True if the country is currently a faction leader."""
    record = faction_records.country_record(nation_data, country)
    return record is not None and record["leader"] == country


def can_invite_to_faction(country, nation_data):
    """Only the leader of an existing faction can invite new members."""
    return bool(get_country_faction(country, nation_data) and is_faction_leader(country, nation_data))


def faction_request_leadership_error(sender, target, action, nation_data):
    """Return feedback when a membership request lacks the leader's authority."""
    if action == "FACTION_INVITE" and not can_invite_to_faction(sender, nation_data):
        return "Only a faction leader may invite members."
    if action == "JOIN_FACTION_REQ" and not can_invite_to_faction(target, nation_data):
        return "You must ask the faction leader to let you join."
    return None


def get_integrated_overlord(country, nation_data, keeps=lambda record: False):
    """Return the country that an integrated puppet belongs to, or the country itself.

    keeps(record) stops at an integrated puppet that acts for itself.
    """
    visited = set()
    while country in nation_data and country not in visited:
        visited.add(country)
        record = nation_data[country]
        master = record.get("master")
        if record.get("puppet_type") != c.PUPPET_TYPE_INTEGRATED or keeps(record) or not master or master not in nation_data:
            break
        country = master
    return country


def resolve_integrated_puppet_owner(province, new_owner, nation_data):
    """Route an integrated subject's non-starting conquest to its overlord."""
    return get_integrated_overlord(new_owner, nation_data,
                                   lambda record: province["id"] in record.get("spawned_territories", ()))


def get_faction_core_transfer_target(capturer, province, nation_data):
    """
    Determines if a captured territory should be transferred to a faction member
    who has a core on it, OR who originally owned it before the war began.
    Returns the true owner to assign the province to.
    """
    if capturer in c.UNPLAYABLE_COUNTRIES:
        return capturer

    # Integrated puppets pass non-starting conquests to their master before faction transfer runs.
    capturer = resolve_integrated_puppet_owner(province, capturer, nation_data)

    faction_name = get_country_faction(capturer, nation_data)
    if not faction_name:
        return capturer

    faction_members = get_faction_members(faction_name, nation_data)
    pre_war = faction_records.pre_war_map(nation_data, faction_name)
    if isinstance(pre_war, dict):
        recorded = pre_war.get(str(province["id"])) or pre_war.get(province["id"])
        if recorded:
            return recorded if recorded in faction_members else capturer

    tile_cores = province.get("cores", [])
    if capturer in tile_cores:
        return capturer
    faction_cores_on_tile = [m for m in faction_members if m in tile_cores]

    if len(faction_cores_on_tile) == 1:
        return faction_cores_on_tile[0]

    return capturer


# --- NEW FACTION WAR BORDER TRACKING QUERIES ---
def is_faction_at_war(faction_name, nation_data):
    """Returns True if any member of the given faction is actively at war."""
    members = get_faction_members(faction_name, nation_data)
    return any(len(get_enemies(m, nation_data)) > 0 for m in members)


def save_faction_pre_war_map(faction_name, map_data, nation_data):
    """Snapshots the faction's borders right before entering a war."""
    members = get_faction_members(faction_name, nation_data)
    pre_war_map = {}
    for prov in map_data.values():
        owner = prov.get("owner")
        if owner in members:
            pre_war_map[str(prov["id"])] = owner

    faction_records.set_pre_war_map(nation_data, faction_name, pre_war_map)


def _modify_pre_war_map(faction_name, nation_data, modify_func):
    """Helper to safely access and modify the pre-war map."""
    pre_war = faction_records.pre_war_map(nation_data, faction_name)
    if pre_war is not None:
        modify_func(pre_war)


def add_member_to_pre_war_map(member_name, faction_name, map_data, nation_data):
    """Adds a newly joined member's territory to the active pre-war map."""
    def _add(pre_war_map):
        for prov in map_data.values():
            if prov.get("owner") == member_name:
                pre_war_map[str(prov["id"])] = member_name
    _modify_pre_war_map(faction_name, nation_data, _add)


def remove_member_from_pre_war_map(member_name, faction_name, nation_data):
    """Removes a leaving member's territory from the active pre-war map."""
    def _remove(pre_war_map):
        keys_to_remove = [prov_id for prov_id, owner in pre_war_map.items() if owner == member_name]
        for k in keys_to_remove:
            del pre_war_map[k]
    _modify_pre_war_map(faction_name, nation_data, _remove)


def transfer_member_pre_war_map(member_name, recipient, faction_name, nation_data):
    """Gives a member's share of the active pre-war map to another member."""
    def _transfer(pre_war_map):
        for prov_id, owner in pre_war_map.items():
            if owner == member_name:
                pre_war_map[prov_id] = recipient
    _modify_pre_war_map(faction_name, nation_data, _transfer)


def clear_faction_pre_war_map_if_peace(faction_name, nation_data):
    """Clears the pre-war map if the faction is no longer at war."""
    if not is_faction_at_war(faction_name, nation_data):
        faction_records.set_pre_war_map(nation_data, faction_name, None)
