"""Puppet-hierarchy mutations: assigning, releasing, annexing, and cascading
diplomatic state (wars, peace, factions) down a master's puppet tree.

Works alongside war_actions.py and faction_actions.py. These modules import
each other where the concerns interact.
"""

# Faction actions call subject actions. Keep imports of faction mutations local to avoid that reciprocal dependency.

import copy
from dataclasses import dataclass
import uuid

from data.state_access import world_for
from data.world_nations import WorldNations
from map_logic.territory import ownership
from data import queries
from map_logic.diplomacy.diplomacy_events import log_global_event
from map_logic.diplomacy.war_actions import finalize_neutral, link_war, remove_enemy, save_own_pre_war_map, sever_military_access
import data.constants as c

from data.io import country_io
from map_logic.territory.ownership import retire_landless_nation
from map_logic.diplomacy import volunteers, faction_leadership, faction_records, guarantees, military_attaches


TAKE_DIVISION_COMMAND = "TAKE_DIVISION_COMMAND"
RETURN_DIVISION_COMMAND = "RETURN_DIVISION_COMMAND"
DIVISION_COMMAND_ACTIONS = (TAKE_DIVISION_COMMAND, RETURN_DIVISION_COMMAND)
TAKE_PUPPET_TERRITORY = "TAKE_PUPPET_TERRITORY"
# Declarations a master sends an Integrated puppet, checked by puppet_order_targets.
PUPPET_ORDER_ACTIONS = DIVISION_COMMAND_ACTIONS + (TAKE_PUPPET_TERRITORY,)


def division_command_eligible(unit, master, subject, nation_data, action):
    if unit.get("owner") != subject or not unit.get("unit_id") or unit.get("health", 0) <= 0:
        return False
    commander = queries.unit_command_country(unit, nation_data)
    if action == RETURN_DIVISION_COMMAND:
        return commander == master
    return commander == subject and not unit.get("volunteer_host")


def division_command_targets(context, master, subject, action, terms, *, require_visible=True):
    """Resolve the complete declaration by stable division ID before changing command."""
    world = world_for(context)
    if not queries.controls_integrated_puppet(master, subject, world.nation_data):
        raise ValueError("You can only command divisions of your Integrated puppets.")
    if not isinstance(terms, dict) or terms.keys() != {"unit_ids"}:
        raise ValueError("Invalid division command declaration.")
    unit_ids = terms["unit_ids"]
    if not isinstance(unit_ids, list) or not unit_ids or any(not isinstance(key, str) or not key for key in unit_ids):
        raise ValueError("Select at least one division.")
    wanted = set(unit_ids)
    if len(wanted) != len(unit_ids):
        raise ValueError("A division can only be selected once.")
    visible = queries.viewer_visible_provinces(world, master) if require_visible else None
    result = {}
    for province in world.map_data.values():
        for unit in province.get("units", ()):
            key = unit.get("unit_id")
            if key in wanted and division_command_eligible(unit, master, subject, world.nation_data, action):
                if not require_visible or queries.is_unit_visible_on_map(unit, master, province, world.nation_data, visible):
                    result[key] = unit
    if result.keys() != wanted:
        raise ValueError("One or more divisions are no longer available.")
    return list(result.values())


def puppet_territory_eligible(province, subject):
    """Whether a master may take this province from its Integrated puppet."""
    return province.get("owner") == subject and not queries.is_water_province(province)


def puppet_territory_targets(context, master, subject, terms):
    """Resolve the complete territory declaration by province ID before land moves."""
    world = world_for(context)
    if not queries.controls_integrated_puppet(master, subject, world.nation_data):
        raise ValueError("You can only take territory from your Integrated puppets.")
    if not isinstance(terms, dict) or terms.keys() != {"province_ids"}:
        raise ValueError("Invalid territory declaration.")
    province_ids = terms["province_ids"]
    if (not isinstance(province_ids, list) or not province_ids
            or any(not isinstance(key, int) or isinstance(key, bool) for key in province_ids)):
        raise ValueError("Select at least one province.")
    if len(set(province_ids)) != len(province_ids):
        raise ValueError("A province can only be selected once.")
    by_id = world.id_to_province or {province["id"]: province for province in world.map_data.values()}
    provinces = [by_id.get(key) for key in province_ids]
    if any(province is None or not puppet_territory_eligible(province, subject) for province in provinces):
        raise ValueError("One or more provinces are no longer available.")
    return provinces


def puppet_order_targets(context, master, subject, action, terms, *, require_visible=True):
    """Check a declaration in PUPPET_ORDER_ACTIONS and return what it applies to."""
    if action == TAKE_PUPPET_TERRITORY:
        return puppet_territory_targets(context, master, subject, terms)
    return division_command_targets(context, master, subject, action, terms, require_visible=require_visible)


def reconcile_division_command(map_data, nation_data):
    """Remove command assignments after a division or its puppet changes hands."""
    for province in map_data.values():
        for unit in queries.units_with_air_cargo(province.get("units", ())):
            commander = unit.get("puppet_commander")
            if "puppet_commander" in unit and (not commander or queries.unit_command_country(unit, nation_data) != commander):
                unit.pop("puppet_commander")


# --- RECURSIVE PUPPET HELPERS ---
def break_puppet_link(nation_data, master, puppet, *, map_data=None):
    if puppet in nation_data.get(master, {}).get("puppets", []):
        nation_data[master]["puppets"].remove(puppet)
    if puppet in nation_data:
        if nation_data[puppet].get("master") and isinstance(nation_data, WorldNations):
            nation_data.world.diplomacy_revision += 1
        nation_data[puppet]["master"] = ""
        nation_data[puppet]["puppet_type"] = ""
        if "is_created_integrated_puppet" in nation_data[puppet]:
            del nation_data[puppet]["is_created_integrated_puppet"]
    if map_data is not None:
        reconcile_division_command(map_data, nation_data)

def apply_to_puppets_recursively(master, nation_data, action_func):
    """Apply a diplomatic state down a puppet tree."""
    for puppet in queries.iter_puppet_descendants(master, nation_data):
        action_func(puppet)


def would_create_puppet_cycle(master, puppet, nation_data):
    """Return whether assigning ``puppet`` beneath ``master`` creates a cycle."""
    if master == puppet:
        return True

    # Check the child links used by hierarchy propagation. The visited set
    # also makes this safe when the existing hierarchy is already malformed.
    visited = set()
    pending = [puppet]
    while pending:
        country = pending.pop()
        if country == master:
            return True
        if country in visited:
            continue
        visited.add(country)
        pending.extend(nation_data.get(country, {}).get("puppets", []))
    return False

def _settle_puppet_truce(nation_data, puppet, target, turns):
    for country, other in ((puppet, target), (target, puppet)):
        remove_enemy(nation_data, country, other)
        truces = nation_data.setdefault(country, {}).setdefault("truces", {})
        if turns > 0:
            truces[other] = turns
        else:
            truces.pop(other, None)


def _inherit_master_truces(nation_data, master, puppet):
    subjects = [puppet]
    apply_to_puppets_recursively(puppet, nation_data, subjects.append)
    master_truces = queries.get_active_truces(master, nation_data)
    for target, target_data in nation_data.items():
        if target in (master, puppet) or not isinstance(target_data, dict):
            continue
        target_truces = target_data.get("truces", {})
        # Older saves can record a truce on either side.
        turns = max(master_truces.get(target, 0), target_truces.get(master, 0))
        if turns <= 0 or queries.are_at_war(master, target, nation_data) or queries.are_at_war(target, master, nation_data):
            continue

        for subject in subjects:
            if subject == target or subject not in nation_data:
                continue
            existing = nation_data[subject].get("truces", {}).get(target, 0)
            remaining = max(turns, existing, target_truces.get(subject, 0))
            _settle_puppet_truce(nation_data, subject, target, remaining)


def pull_master_into_war(puppet, target, map_data, nation_data):
    """Bring in every master above a puppet with all of its puppets, up to one that is on the target's side."""
    for master in queries.iter_masters(puppet, nation_data):
        if master == target or queries.are_in_same_faction(master, target, nation_data):
            return

        if not queries.get_country_faction(master, nation_data):
            save_own_pre_war_map(map_data, nation_data, master)
        link_war(nation_data, master, target)

        # Recursively pull the master's OTHER puppets into the war too!
        pull_puppets_into_war(master, target, map_data, nation_data)

        log_global_event(nation_data, f"{master} has joined the war on the side of {puppet}!")

def assign_puppet(map_data, nation_data, master, puppet, puppet_type=c.PUPPET_TYPE_AUTONOMOUS):
    if would_create_puppet_cycle(master, puppet, nation_data):
        return False

    p_data = nation_data.get(puppet, {})
    m_data = nation_data.get(master, {})

    # Remove from old master if exists so they don't have dual loyalties
    old_master = p_data.get("master", "")
    if old_master and old_master in nation_data:
        if puppet in nation_data[old_master].get("puppets", []):
            nation_data[old_master]["puppets"].remove(puppet)

    p_data["master"] = master
    p_data["puppet_type"] = puppet_type
    if old_master != master and isinstance(nation_data, WorldNations):
        nation_data.world.diplomacy_revision += 1

    if puppet_type == c.PUPPET_TYPE_INTEGRATED:
        if "spawned_territories" not in p_data:
            p_data["spawned_territories"] = []
            for prov in map_data.values():
                if prov.get("owner") == puppet:
                    p_data["spawned_territories"].append(prov["id"])

    if puppet not in m_data.get("puppets", []):
        m_data.setdefault("puppets", []).append(puppet)
    reconcile_division_command(map_data, nation_data)

    # Transfer leadership if puppet was a leader. A master with a faction of its own stays there instead.
    fac = queries.get_country_faction(puppet, nation_data)
    if queries.is_faction_leader(puppet, nation_data) and queries.get_country_faction(master, nation_data) not in ("", None, fac):
        # Local import: avoids a circular import with map_logic.diplomacy.faction_actions.
        from map_logic.diplomacy.faction_actions import leave_faction
        leave_faction(nation_data, puppet)
    elif queries.is_faction_leader(puppet, nation_data):
        queries.set_faction_leadership(nation_data, puppet, False)
        if fac:
            queries.set_country_faction(nation_data, master, fac)
            queries.set_faction_leadership(nation_data, master, True)

    # Auto-pull puppet into master's faction
    master_fac = queries.get_country_faction(master, nation_data)
    if master_fac:
        pull_puppets_into_faction(master, master_fac, map_data, nation_data)

    # Auto-pull puppet into master's wars
    for enemy in m_data.get("at_war_with", []):
        pull_puppets_into_war(master, enemy, map_data, nation_data)

    _inherit_master_truces(nation_data, master, puppet)

    # Force peace between them if they were at war
    if queries.are_at_war(master, puppet, nation_data) or queries.are_at_war(puppet, master, nation_data):
        finalize_neutral(nation_data, master, puppet)

    # Puppet and master already have free passage, so any grant or request is moot.
    sever_military_access(nation_data, master, puppet)
    guarantees.reconcile(nation_data)
    military_attaches.reconcile(nation_data)
    return True

def pull_puppets_into_war(master, target, map_data, nation_data):
    def _add_war(p):
        if p == target or queries.are_in_same_faction(p, target, nation_data):
            return
        if not queries.get_country_faction(p, nation_data):
            save_own_pre_war_map(map_data, nation_data, p)
        link_war(nation_data, p, target)
    apply_to_puppets_recursively(master, nation_data, _add_war)

def join_master_wars(nation_data, puppet):
    """Put a puppet that holds land again into every war of its master."""
    master = nation_data[puppet]["master"]
    joined = [enemy for enemy in queries.get_enemies(master, nation_data)
              if enemy != puppet and not queries.are_at_war(puppet, enemy, nation_data)
              and not queries.are_in_same_faction(puppet, enemy, nation_data)]
    for enemy in joined:
        link_war(nation_data, puppet, enemy)
    if joined:
        guarantees.reconcile(nation_data)
        military_attaches.reconcile(nation_data)

def pull_puppets_into_peace(master, target, nation_data):
    """A master's peace settles its puppets' half of the same war.

    The truce is written both ways, like the war it replaces. Writing it only on
    the puppet's side left the other party with no record of a peace it had just
    agreed to, so anything that reads a truce to decide whether a war may start
    -- a call to arms, an AI declaration -- saw nothing standing in its way.
    """
    turns = queries.world_truce_turns(nation_data)
    apply_to_puppets_recursively(master, nation_data, lambda puppet: _settle_puppet_truce(nation_data, puppet, target, turns))

def pull_puppets_into_faction(master, fac, map_data, nation_data):
    # Local import: avoids a circular import with map_logic.diplomacy.faction_actions.
    from map_logic.diplomacy.faction_actions import settle_with_faction

    def _set_fac(p):
        queries.set_country_faction(nation_data, p, fac)
        queries.set_faction_leadership(nation_data, p, False)
        settle_with_faction(nation_data, p, fac)

    apply_to_puppets_recursively(master, nation_data, _set_fac)

def pull_puppets_out_of_faction(master, nation_data):
    def _clear_fac(p):
        queries.set_country_faction(nation_data, p, "")
        queries.set_faction_leadership(nation_data, p, False)
    apply_to_puppets_recursively(master, nation_data, _clear_fac)

def finalize_annexation(map_data, nation_data, master, puppet, context, *, force=False):
    if force and (not queries.can_use_spectator_country_actions(context)
                  or master == puppet or not queries.is_playable(master, nation_data)
                  or not queries.is_playable(puppet, nation_data)):
        return False
    # Read the names now. Annexation can delete the puppet's record.
    master_name = queries.get_country_display_name(master, nation_data)
    puppet_name = queries.get_country_display_name(puppet, nation_data)
    puppets_to_transfer = nation_data.get(puppet, {}).get("puppets", []).copy()
    for child in puppets_to_transfer:
        p_type = nation_data.get(child, {}).get("puppet_type", c.PUPPET_TYPE_AUTONOMOUS)
        assign_puppet(map_data, nation_data, master, child, p_type)

    # Transfer all territory and units
    for prov in map_data.values():
        if prov.get("owner") == puppet:
            ownership.conquer_province(
                context, prov, master, refresh_visuals=not force,
                check_landless=not force, apply_capture_rules=not force)
        for unit in prov.get("units", []):
            if unit.get("owner") == puppet:
                queries.set_unit_owner(unit, master, context=context)

    # The master inherits the puppet's pre-war borders. If they left the faction
    # with the puppet, a later peace would not return that land to the master.
    if not force and queries.are_in_same_faction(master, puppet, nation_data):
        queries.transfer_member_pre_war_map(
            puppet, master, queries.get_country_faction(puppet, nation_data), nation_data)

    # conquer_province leaves a landless faction member as a government in exile,
    # because an ally can restore a conquered country. Nobody restores an annexed
    # one, so force its retirement. This also covers a puppet that held no land.
    # Retire it before break_puppet_link, which removes the created-puppet mark
    # that decides whether the country and its cores are deleted.
    retire_landless_nation(context, puppet, force=True)

    break_puppet_link(nation_data, master, puppet)

    log_global_event(nation_data, f"{master_name} has fully annexed {puppet_name}.")


def _references_country(value, country):
    """Check structured orders and diplomacy for a country ID."""
    if isinstance(value, dict):
        return country in value or any(_references_country(item, country) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_references_country(item, country) for item in value)
    return value == country


def _clear_country_relationships(nation_data, country):
    """Remove live relations and pending actions. Preserve historical world events."""
    list_fields = ("at_war_with", "puppets", "guarantees", "military_attaches",
                   "military_access", "pending_military_attache_revocations", "pending_volunteer_send_homes",
                   "pending_reactions")
    table_fields = ("relations", "wargoals", "temp_modifiers", "pending_diplomacy", "diplo_responses",
                    "diplo_cooldowns", "truces", "draft_lists", "war_durations", "volunteer_missions")
    queue_fields = ("return_queue", "release_puppet_queue", "inbox", "outbox")
    for country_id, record in nation_data.items():
        if country_id in ("GLOBAL_EVENTS", "FACTION_WAR_MAPS", "WAR_PRE_MAPS"):
            continue
        if record.get("master") == country:
            record["master"] = ""
            record["puppet_type"] = ""
            record.pop("is_created_integrated_puppet", None)
        for field in list_fields + queue_fields:
            if field in record:
                record[field] = [item for item in record[field] if not _references_country(item, country)]
        for field in table_fields:
            if field in record:
                table = record[field]
                for key, value in list(table.items()):
                    if key == country or _references_country(value, country):
                        del table[key]
    faction_records.set_pre_war_map(nation_data, country, None)
    individual_maps = nation_data.get("WAR_PRE_MAPS", {})
    individual_maps.pop(country, None)
    for maps in (faction_records.pre_war_maps(nation_data), individual_maps):
        for borders in maps.values():
            # Older shared records can also contain ordinary country defaults.
            if not isinstance(borders, dict):
                continue
            for province_id, owner in list(borders.items()):
                if owner == country:
                    del borders[province_id]


def finalize_spectator_country_removal(context, country, annexer=None):
    """Annex a country immediately, or delete its live state and preserve history."""
    world_state = world_for(context)
    nation_data, map_data = world_state.nation_data, world_state.map_data
    if (not queries.can_use_spectator_country_actions(context)
            or not queries.is_playable(country, nation_data)):
        return False
    if annexer is not None and (annexer == country or not queries.is_playable(annexer, nation_data)
                               or annexer not in queries.get_living_nations(map_data)):
        return False
    # Local import: avoids a circular import with map_logic.diplomacy.faction_actions.
    from map_logic.diplomacy import faction_actions
    country_name = queries.get_country_display_name(country, nation_data)
    volunteers.end_country_missions(context, country, annexer)
    for province in map_data.values():
        for unit in queries.units_with_air_cargo(province.get("units", [])):
            if unit.get("owner") == country:
                unit.pop("volunteer_host", None)
                unit.pop("volunteer_origin_id", None)
    if annexer is not None:
        # A subject can annex its own ancestor without creating a puppet cycle.
        if would_create_puppet_cycle(annexer, country, nation_data):
            break_puppet_link(nation_data, nation_data[annexer].get("master", ""), annexer)
        if nation_data[annexer].get("puppet_type") == c.PUPPET_TYPE_INTEGRATED:
            spawned = nation_data[annexer].setdefault("spawned_territories", [])
            spawned.extend(p["id"] for p in map_data.values()
                           if p.get("owner") == country and p["id"] not in spawned)
        finalize_annexation(map_data, nation_data, annexer, country, context, force=True)
    else:
        for province in map_data.values():
            if province.get("owner") == country:
                ownership.conquer_province(
                    context, province, "Unclaimed", refresh_visuals=False,
                    check_landless=False, apply_capture_rules=False)
                province["unit_queue"] = []
                province["building_queue"] = []
                province["orders"] = []
            province["cores"] = [core for core in province.get("cores", []) if core != country]
        faction = faction_actions.leave_faction(nation_data, country)
        del nation_data[country]
        # The loader must not restore a deleted catalog country from its template.
        log_global_event(nation_data, f"{country_name} was deleted by the spectator.")
        deleted = nation_data["GLOBAL_EVENTS"].setdefault("deleted_countries", [])
        if country not in deleted:
            deleted.append(country)
        faction_leadership.promote(context, faction)
        if hasattr(context, "nation_colors"):
            context.nation_colors.pop(country, None)
    for province in map_data.values():
        survivors = []
        for unit in province.get("units", []):
            if unit.get("owner") == country:
                if annexer is None:
                    continue
                queries.set_unit_owner(unit, annexer, context=context)
            queries.filter_carried_units([unit], lambda carried: annexer is not None or carried.get("owner") != country)
            for member in queries.units_with_air_cargo([unit]):
                if member.get("owner") == country and annexer is not None:
                    queries.set_unit_owner(member, annexer, context=context)
                if member.get("volunteer_host") == country:
                    member.pop("volunteer_host", None)
                    member.pop("volunteer_origin_id", None)
            survivors.append(unit)
        province["units"] = survivors
        for field in ("unit_queue", "building_queue", "orders"):
            if field in province:
                province[field] = [entry for entry in province[field]
                                    if not _references_country(entry, country)]
    _clear_country_relationships(nation_data, country)
    if country in nation_data:
        data = nation_data[country]
        queries.set_country_faction(nation_data, country, "")
        data.update(master="", puppet_type="", puppets=[],
                    at_war_with=[], pending_diplomacy={}, diplo_responses={},
                    volunteer_missions={}, scripted_events=[], armies=[], claim_queue=[],
                    revoke_queue=[], return_queue=[], release_puppet_queue=[])
    queries.normalize_armies(nation_data, map_data)
    context.centers_need_update = True
    return True

def finalize_release(map_data, nation_data, master, puppet, context):
    break_puppet_link(nation_data, master, puppet, map_data=map_data)

    master_name = queries.get_country_display_name(master, nation_data)
    puppet_name = queries.get_country_display_name(puppet, nation_data)
    log_global_event(nation_data, f"{master_name} has released {puppet_name} as an independent country.")

def _leave_side_of_master(nation_data, master, puppet, keep_enemies=()):
    """Take a former puppet out of the faction and the wars that it shares with its old master."""
    # Local import: avoids a circular import with map_logic.diplomacy.faction_actions.
    from map_logic.diplomacy.faction_actions import leave_faction

    if queries.are_in_same_faction(master, puppet, nation_data):
        leave_faction(nation_data, puppet)
    master_enemies = queries.get_enemies(master, nation_data)
    for enemy in list(queries.get_enemies(puppet, nation_data)):
        if enemy in master_enemies and enemy not in keep_enemies:
            finalize_neutral(nation_data, puppet, enemy)

def finalize_neutral_release(map_data, nation_data, master, puppet, context):
    """Release a puppet and take it out of the wars and the faction that it shares with its master."""
    finalize_release(map_data, nation_data, master, puppet, context)
    _leave_side_of_master(nation_data, master, puppet)

def finalize_puppet_transfer(map_data, nation_data, master, puppet, new_master):
    """Give a puppet to a new master. It leaves the old master's side and joins the new master's."""
    if new_master == master or would_create_puppet_cycle(new_master, puppet, nation_data):
        return False
    puppet_type = nation_data[puppet].get("puppet_type") or c.PUPPET_TYPE_AUTONOMOUS
    break_puppet_link(nation_data, master, puppet, map_data=map_data)
    # Peace here would leave a truce with a country that the new master still fights.
    # assign_puppet makes the peace with the new master itself.
    _leave_side_of_master(nation_data, master, puppet, (new_master, *queries.get_enemies(new_master, nation_data)))
    assign_puppet(map_data, nation_data, new_master, puppet, puppet_type)

    old_name, puppet_name, new_name = (queries.get_country_display_name(country, nation_data)
                                       for country in (master, puppet, new_master))
    log_global_event(nation_data, f"{puppet_name} is now a puppet of {new_name} instead of {old_name}.")
    return True

def finalize_take_puppets(map_data, nation_data, master, target_puppet):
    puppets_to_take = nation_data.get(target_puppet, {}).get("puppets", []).copy()
    for p in puppets_to_take:
        p_type = nation_data.get(p, {}).get("puppet_type", c.PUPPET_TYPE_AUTONOMOUS)
        assign_puppet(map_data, nation_data, master, p, p_type)


RELEASE_RESTORE = "restore"
RELEASE_ADD_LAND = "add_land"
RELEASE_RETURN_LAND = "return_land"
RELEASE_CREATE = "create"
RELEASE_ACTIONS = (RELEASE_RESTORE, RELEASE_ADD_LAND, RELEASE_RETURN_LAND, RELEASE_CREATE)


@dataclass
class PuppetReleasePlan:
    action: str | None
    country: str | None
    provinces: list[dict]
    reason: str = ""
    matching_subjects: tuple[str, ...] = ()
    blocked_action: str | None = None

    def destination(self):
        return {"action": self.action, "country": self.country}

    def separate_destination(self):
        if self.provinces and self.action != RELEASE_RESTORE:
            return {"action": RELEASE_CREATE, "country": None}
        return None


def plan_puppet_release(map_data, nation_data, master, core_nation, release_type, keep_cores=False,
                        *, reserved=(), destination=None):
    """Resolve a release's recipient and eligible provinces. Never change world state."""
    if (release_type not in c.PUPPET_RELEASE_TYPES or master not in nation_data
            or master == core_nation or core_nation in c.UNPLAYABLE_NATIONS or master in c.UNPLAYABLE_NATIONS):
        return PuppetReleasePlan(None, None, [], "Invalid country release.")
    provinces = [province for province in queries.get_puppet_release_provinces(
        master, core_nation, map_data, keep_cores, nation_data=nation_data) if province["id"] not in reserved]

    source = nation_data.get(core_nation, {})
    active = bool(queries.get_country_faction(core_nation, nation_data)) or any(
        province.get("owner") == core_nation for province in map_data.values())
    # A defeated puppet keeps its link to its master, but its own release restores it.
    subjects = [subject for subject in nation_data[master].get("puppets", [])
                if nation_data.get(subject, {}).get("master") == master and queries.is_playable(subject, nation_data)
                and (active if subject == core_nation else nation_data[subject].get("release_source") == core_nation)]
    matching = tuple(subject for subject in subjects if nation_data[subject].get("puppet_type") == release_type)
    plan = PuppetReleasePlan(None, None, provinces, matching_subjects=matching)
    if matching:
        plan.action, plan.country = RELEASE_ADD_LAND, matching[0]
    elif subjects and (release_type != c.PUPPET_RELEASE_INDEPENDENT or core_nation in subjects):
        subject = subjects[0]
        name = queries.get_country_display_name(subject, nation_data)
        plan.blocked_action = RELEASE_ADD_LAND
        plan.reason = f"{name} is {nation_data[subject]['puppet_type']}."
    elif active and release_type == c.PUPPET_RELEASE_INDEPENDENT and source.get("is_playable"):
        plan.action, plan.country = RELEASE_RETURN_LAND, core_nation
    elif active:
        name = queries.get_country_display_name(core_nation, nation_data)
        plan.blocked_action = RELEASE_RETURN_LAND
        plan.reason = f"{name} still exists."
    elif release_type != c.PUPPET_RELEASE_INDEPENDENT and would_create_puppet_cycle(master, core_nation, nation_data):
        plan.blocked_action = RELEASE_RESTORE
        plan.reason = "Restoring this country as a subject would create a subject cycle."
    else:
        plan.action, plan.country = RELEASE_RESTORE, core_nation

    if not provinces:
        return PuppetReleasePlan(None, plan.country, [], "No eligible provinces.",
                                 blocked_action=plan.action or plan.blocked_action)
    if destination is None:
        return plan
    if destination == plan.separate_destination():
        return PuppetReleasePlan(RELEASE_CREATE, None, provinces, blocked_action=plan.action or plan.blocked_action)
    if isinstance(destination, dict) and destination.get("action") == RELEASE_ADD_LAND and destination.get("country") in matching:
        plan.country = destination["country"]
    if not plan.action or destination != plan.destination():
        return PuppetReleasePlan(None, None, [], "The planned destination has changed.",
                                 blocked_action=plan.action or plan.blocked_action)
    return plan


def queued_puppet_release_plans(map_data, nation_data, master, queue):
    """Preview all entries in the order that they first become due."""
    plans, reserved = {}, set()
    for entry in sorted(queue, key=lambda item: max(1, item.get("turns_left", 1))):
        core_nation = entry["core_nation"]
        plan = plan_puppet_release(map_data, nation_data, master, core_nation, entry["release_type"],
                                   entry.get("keep_cores", False), reserved=reserved, destination=entry.get("destination"))
        plans[core_nation] = plan
        if plan.action:
            reserved.update(province["id"] for province in plan.provinces)
    return plans, reserved


def canonical_puppet_release_queue(map_data, nation_data, master, entries, old_queue=()):
    """Validate player choices, keep existing countdowns and bind new orders to their destinations."""
    if master not in nation_data or master in c.UNPLAYABLE_NATIONS or not isinstance(entries, list):
        raise ValueError("Invalid source country or country release queue.")
    previous = {entry["core_nation"]: entry for entry in old_queue}
    result, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Invalid country release entry.")
        subject = entry.get("core_nation")
        keep_cores = entry.get("keep_cores", False)
        release_type = entry.get("release_type", c.PUPPET_TYPE_INTEGRATED)
        destination = entry.get("destination")
        if (not isinstance(subject, str) or subject == master or subject in c.UNPLAYABLE_NATIONS
                or subject in seen or not isinstance(keep_cores, bool)
                or release_type not in c.PUPPET_RELEASE_TYPES
                or ("destination" in entry and (not isinstance(destination, dict)
                    or set(destination) != {"action", "country"} or destination["action"] not in RELEASE_ACTIONS
                    or (destination["country"] is not None and not isinstance(destination["country"], str))))):
            raise ValueError("Invalid country release choice.")
        old = previous.get(subject)
        order = {"core_nation": subject, "keep_cores": keep_cores, "release_type": release_type,
                 "turns_left": old.get("turns_left", 1) if old else 1}
        if old:
            if (old.get("keep_cores", False) != keep_cores or old["release_type"] != release_type
                    or (destination is not None and destination != old.get("destination"))):
                raise ValueError("Cancel the existing country release before changing its options.")
            if "destination" in old:
                order["destination"] = copy.deepcopy(old["destination"])
        elif destination is not None:
            order["destination"] = destination.copy()
        result.append(order)
        seen.add(subject)

    plans, _ = queued_puppet_release_plans(map_data, nation_data, master, result)
    for order in result:
        subject = order["core_nation"]
        if subject not in previous:
            plan = plans[subject]
            if not plan.action:
                raise ValueError(plan.reason)
            order["destination"] = plan.destination()
    return result


def _prepare_released_country(nation_data, master, core_nation, release_type, *, separate):
    source = nation_data.get(core_nation)
    template = country_io.get_country_stats(core_nation)
    appearance = source if source is not None else template
    master_data = nation_data[master]
    integrated = release_type == c.PUPPET_TYPE_INTEGRATED
    name = appearance.get("name", core_nation)

    if separate:
        if integrated:
            adjective = master_data.get("adjective")
            master_name = queries.get_country_display_name(master, nation_data)
            name = f"{adjective} {name}" if adjective else f"{master_name}'s Protectorate of {name}"
        name = queries.unique_country_name(name, nation_data)
        country = "country-" + uuid.uuid4().hex
    else:
        country = core_nation

    color = (master_data.get("color", country_io.DEFAULT_NATION_COLOR) if integrated
             else appearance.get("color", country_io.DEFAULT_NATION_COLOR))
    research = master_data.get("research", {})
    if not separate and source is not None:
        break_puppet_link(nation_data, source.get("master", ""), country)
        data = source
        data.update(name=name, color=list(color), research=copy.deepcopy(research), is_playable=True,
                    **queries.blank_country_state())
    else:
        looks = {key: copy.deepcopy(appearance[key]) for key in c.COUNTRY_APPEARANCE_FIELDS
                 if key in appearance and key not in ("name", "color")}
        data = queries.new_country_record(name, color, research, **looks,
                                          **{key: template.get(key, 0) for key in c.ECON_RESOURCE_KEYS})
        if separate:
            data["release_source"] = core_nation
            if integrated:
                data["is_created_integrated_puppet"] = True

    # A split country needs its own copy of images resolved by the source ID.
    if separate and data.get("flag_data") in (None, "", "DEFAULT"):
        flag = queries.decode_b64_to_surf("DEFAULT", c.FLAG_SIZE, country_name=core_nation)
        data["flag_data"] = queries.encode_surf_to_b64(flag)
    if separate and data.get("portrait_data") in (None, "", "DEFAULT"):
        portrait = queries.decode_b64_to_surf("DEFAULT", c.PORTRAIT_SIZE, is_portrait=True, country_name=core_nation)
        data["portrait_data"] = queries.encode_surf_to_b64(portrait)
    data.setdefault("flag_data", "DEFAULT")
    nation_data[country] = data
    return country


def apply_puppet_release(map_data, nation_data, master, core_nation, context, release_type, plan):
    """Apply a plan calculated against the current turn's world state."""
    country = plan.country
    if plan.action in (RELEASE_RESTORE, RELEASE_CREATE):
        country = _prepare_released_country(nation_data, master, core_nation, release_type,
                                            separate=plan.action == RELEASE_CREATE)
        if release_type != c.PUPPET_RELEASE_INDEPENDENT:
            assign_puppet(map_data, nation_data, master, country, release_type)
        if release_type == c.PUPPET_TYPE_INTEGRATED:
            # A restored country can still hold the rates of an earlier master.
            nation_data[country]["siphon_rates"] = queries.get_new_puppet_siphon_rates(nation_data[master])
        if hasattr(context, "nation_colors"):
            context.nation_colors[country] = tuple(nation_data[country]["color"])

    recipient = nation_data[country]
    if plan.action == RELEASE_CREATE:
        for province in map_data.values():
            cores = province.get("cores", [])
            if core_nation in cores and country not in cores:
                cores.append(country)
    if recipient.get("puppet_type") == c.PUPPET_TYPE_INTEGRATED:
        spawned = recipient.setdefault("spawned_territories", [])
        spawned.extend(province["id"] for province in plan.provinces if province["id"] not in spawned)
    for province in plan.provinces:
        if country not in province.get("cores", []) and plan.action == RELEASE_ADD_LAND:
            province.setdefault("cores", []).append(country)
        ownership.conquer_province(context, province, country)

    master_name = queries.get_country_display_name(master, nation_data)
    name = queries.get_country_display_name(country, nation_data)
    event = {
        RELEASE_RESTORE: f"{master_name} has restored {name}.",
        RELEASE_ADD_LAND: f"{master_name} has transferred territory to its subject {name}.",
        RELEASE_RETURN_LAND: f"{master_name} has returned territory to {name}.",
        RELEASE_CREATE: f"{master_name} has formed {name}.",
    }
    log_global_event(nation_data, event[plan.action])
    return country
