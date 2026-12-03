"""Adapt supported faction interfaces to world-owned records."""

import copy
import hashlib
import uuid

from data.state_access import world_for
from data.world_nations import WorldNations


def legacy_identity(name):
    """Return the canonical ID used for a name-only faction record."""
    return "faction-" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:24]


def canonical_records(nation_data, records=None):
    """Read canonical factions or convert repaired country projections once."""
    if records is not None:
        if not isinstance(records, dict):
            raise ValueError("Faction records must be a mapping.")
        result = copy.deepcopy(records)
        assigned = set()
        for identity, record in result.items():
            if (not isinstance(identity, str) or not identity or not isinstance(record, dict)
                    or not isinstance(record.get("name"), str) or not record["name"]
                    or not isinstance(record.get("members"), list)
                    or not record["members"] or (record.get("leader") is not None
                                                and record["leader"] not in record["members"])
                    or not isinstance(record.get("pre_war_borders", {}), dict)):
                raise ValueError("Invalid faction record.")
            for member in record["members"]:
                if not isinstance(member, str) or member not in nation_data or member in assigned:
                    raise ValueError("Faction members must be distinct existing countries.")
                assigned.add(member)
            record.setdefault("pre_war_borders", {})
        return result
    groups = {}
    for country, data in nation_data.items():
        if isinstance(data, dict) and data.get("faction"):
            groups.setdefault(data["faction"], []).append(country)
    result = {}
    for name, members in groups.items():
        leader = next((member for member in members
                       if nation_data[member].get("is_faction_leader")), None)
        # Existing leadership repair selects a successor after loading land and units.
        identity = legacy_identity(name)
        result[identity] = {"name": name, "leader": leader, "members": members,
                            "pre_war_borders": copy.deepcopy(
                                nation_data.get("FACTION_WAR_MAPS", {}).get(name, {}))}
    return result


def _is_legacy_mapping(context):
    return isinstance(context, dict) and not isinstance(context, WorldNations)


def records_for(context):
    """Use live world records, or adapt a standalone country snapshot for queries."""
    return canonical_records(context) if _is_legacy_mapping(context) else world_for(context).factions


def find(context, identity_or_name):
    records = records_for(context)
    if identity_or_name in records:
        return records[identity_or_name]
    return next((record for record in records.values() if record["name"] == identity_or_name), None)


def country_identity(context, country):
    if _is_legacy_mapping(context):
        name = context.get(country, {}).get("faction")
        return legacy_identity(name) if name else None
    return world_for(context).faction_membership.get(country)


def country_record(context, country):
    identity = country_identity(context, country)
    return records_for(context).get(identity) if identity else None


def pre_war_map(nation_data, faction):
    if not faction:
        return None
    if _is_legacy_mapping(nation_data):
        return nation_data.get("FACTION_WAR_MAPS", {}).get(faction)
    record = find(nation_data, faction)
    return (record.get("pre_war_borders") or None) if record else None


def set_pre_war_map(nation_data, faction, borders):
    if _is_legacy_mapping(nation_data):
        if borders is None:
            nation_data.get("FACTION_WAR_MAPS", {}).pop(faction, None)
        else:
            nation_data.setdefault("FACTION_WAR_MAPS", {})[faction] = borders
    elif record := find(nation_data, faction):
        record["pre_war_borders"] = {} if borders is None else borders


def pre_war_maps(nation_data):
    if _is_legacy_mapping(nation_data):
        return nation_data.get("FACTION_WAR_MAPS", {})
    return _project_borders(records_for(nation_data))


def _project_borders(records):
    return {record["name"]: record["pre_war_borders"] for record in records.values()
            if record.get("pre_war_borders")}


def _war_border_maps(nation_data):
    return (*pre_war_maps(nation_data).values(), *(nation_data.get("WAR_PRE_MAPS") or {}).values())


def pre_war_index(nation_data):
    """Resolve overlapping snapshots in the same order for every border reader."""
    owners = {}
    for borders in _war_border_maps(nation_data):
        if isinstance(borders, dict):
            owners.update((str(tile), owner) for tile, owner in borders.items())
    return owners


def recorded_pre_war_owner(nation_data, province_id):
    """Look up one province without rebuilding the whole pre-war map."""
    tile = str(province_id)
    for borders in reversed(_war_border_maps(nation_data)):
        if isinstance(borders, dict):
            owner = borders.get(tile) or borders.get(province_id)
            if owner:
                return owner
    return None


def record_treaty_transfers(nation_data, transfers):
    """Replace wartime claims to ceded tiles with their new settled ownership."""
    if not transfers:
        return
    for borders in _war_border_maps(nation_data):
        if not isinstance(borders, dict):
            continue
        for province_id, owner in transfers.items():
            tile = str(province_id)
            if tile in borders or province_id in borders:
                borders.pop(province_id, None)
                borders[tile] = owner

    for province_id, owner in transfers.items():
        record = country_record(nation_data, owner)
        faction = record["name"] if record else ""
        if faction:
            borders = pre_war_map(nation_data, faction)
            if borders is None:
                borders = {}
                set_pre_war_map(nation_data, faction, borders)
        else:
            borders = nation_data.setdefault("WAR_PRE_MAPS", {}).setdefault(owner, {})
        borders[str(province_id)] = owner


def _write_country_fields(nation_data, records):
    members = {member: record for record in records.values() for member in record["members"]}
    for country, data in nation_data.items():
        if not isinstance(data, dict):
            continue
        record = members.get(country)
        if record:
            data.update(faction=record["name"], is_faction_leader=country == record["leader"])
        elif "faction" in data or "is_faction_leader" in data:
            data.update(faction="", is_faction_leader=False)


def saved_country_projection(nation_data):
    """Write compatibility fields without putting them back on the live map."""
    if _is_legacy_mapping(nation_data):
        return dict(nation_data)
    records = records_for(nation_data)
    result = {name: dict(country) if isinstance(country, dict) else country
              for name, country in nation_data.items()}
    _write_country_fields(result, records)
    if borders := _project_borders(records):
        result["FACTION_WAR_MAPS"] = copy.deepcopy(borders)
    return result


def _finish_edit(context, records):
    if _is_legacy_mapping(context):
        _write_country_fields(context, records)
        return
    world = world_for(context)
    world.faction_membership.clear()
    world.faction_membership.update((member, identity) for identity, record in records.items()
                                    for member in record["members"])
    world.diplomacy_revision += 1


def set_membership(nation_data, country, name):
    records = records_for(nation_data)
    identity = country_identity(nation_data, country)
    current = records.get(identity)
    if current is not None and current["name"] == name:
        return
    if current is not None:
        current["members"].remove(country)
        if current["leader"] == country:
            current["leader"] = None
        if not current["members"]:
            del records[identity]
    if name:
        record = next((record for record in records.values() if record["name"] == name), None)
        if record is None:
            record = {"name": name, "leader": None, "members": [], "pre_war_borders": {}}
            records["faction-" + uuid.uuid4().hex] = record
        record["members"].append(country)
        # Preserve the previous country-order processing policy when members join.
        order = {member: index for index, member in enumerate(nation_data)}
        record["members"].sort(key=order.__getitem__)
    _finish_edit(nation_data, records)


def set_leadership(nation_data, country, is_leader):
    records = records_for(nation_data)
    record = records.get(country_identity(nation_data, country))
    if record is None:
        return
    if is_leader:
        record["leader"] = country
    elif record["leader"] == country:
        record["leader"] = None
    _finish_edit(nation_data, records)


def rename(nation_data, identity, name):
    records = records_for(nation_data)
    record = records[identity]
    old_name = record["name"]
    record["name"] = name
    if _is_legacy_mapping(nation_data):
        borders = pre_war_map(nation_data, old_name)
        if borders is not None:
            set_pre_war_map(nation_data, old_name, None)
            set_pre_war_map(nation_data, name, borders)
    _finish_edit(nation_data, records)


def restore(context, records=None):
    world = world_for(context)
    world.factions = canonical_records(world.nation_data, records)
    world.nation_data.pop("FACTION_WAR_MAPS", None)
    for name, country in world.nation_data.items():
        if isinstance(country, dict) and ("faction" in country or "is_faction_leader" in country):
            world.nation_data[name] = {key: value for key, value in country.items()
                                       if key not in ("faction", "is_faction_leader")}
    _finish_edit(world, world.factions)
