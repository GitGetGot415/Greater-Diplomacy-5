"""Volunteer division lifecycle and the rules shared by diplomacy and turns."""

from data.state_access import world_for
import math
import copy

from data import queries
from data.number_utils import count_label
from map_logic.system32 import movement_processor

from map_logic.diplomacy import military_attaches
from map_logic.diplomacy.action_definitions import turned_off_reason


ACTION = "SEND_VOLUNTEERS"
RECALL_ACTION = "RECALL_VOLUNTEERS"
SEND_HOME_ACTION = "SEND_HOME_VOLUNTEERS"
PENDING_SEND_HOME_KEY = "pending_volunteer_send_homes"
AWAITING = "AWAITING_ANSWER"
OUTBOUND = "OUTBOUND"
DEPLOYED = "DEPLOYED"
RETURNING = "RETURNING"


def missions(nation_data, donor, writable=False):
    data = nation_data.get(donor, {})
    if writable:
        return data.setdefault("volunteer_missions", {})
    return data.get("volunteer_missions", {})


def hosts_for(donor, nation_data):
    """Countries that the donor's volunteers fight for or travel to. An unanswered offer is private."""
    return [host for host, mission in missions(nation_data, donor).items()
            if isinstance(mission, dict) and mission.get("state") in (OUTBOUND, DEPLOYED)]


def volunteers_from(host, nation_data):
    """Countries whose volunteers fight for ``host`` or travel to it."""
    return [donor for donor in nation_data if host in hosts_for(donor, nation_data)]


def public_missions(nation_data, donor, viewer, visible_provinces):
    """What a viewer other than the donor may know about the donor's missions, for hidden-information filters.

    Offers and returns are private. The held unit records are private too, so
    `unit_count` replaces them for a viewer that may know how many units travel.
    """
    result = {}
    for host in hosts_for(donor, nation_data):
        mission = missions(nation_data, donor)[host]
        result[host] = {"state": mission["state"]}
        if mission["state"] == OUTBOUND and (visible_provinces is None or viewer == host):
            result[host]["unit_count"] = _held_count(mission)
    return result


def known_unit_count(context, donor, host, visible_provinces):
    """(count, exact) of the donor's volunteers for this host that the viewer knows about.

    The count is exact without fog and for a viewer of the donor's complete army.
    The offer tells the host how many units travel. Otherwise, the count has only
    the units that the viewer sees on the map.
    """
    world_state = world_for(context)
    nation_data = world_state.nation_data
    viewer = queries.get_viewing_country(context)
    exact = visible_provinces is None or queries.can_view_complete_army(context, donor)
    mission = missions(nation_data, donor)[host]
    if mission["state"] == OUTBOUND:
        exact = exact or viewer == host
        # A multiplayer view has the count from public_missions in place of the units.
        return (mission.get("unit_count", _held_count(mission)) if exact else 0), exact
    count = sum(1 for province in world_state.map_data.values()
                for unit in queries.units_with_air_cargo(province.get("units", []))
                if unit.get("owner") == donor and unit.get("volunteer_host") == host
                and (exact or queries.is_unit_visible_on_map(unit, viewer, province, nation_data, visible_provinces)))
    return count, exact


def is_eligible(donor, host, nation_data):
    if donor == host or donor not in nation_data or host not in nation_data:
        return False, "Choose another playable country."
    if queries.are_at_war(donor, host, nation_data):
        return False, "You cannot send volunteers to an enemy."
    if queries.get_enemies(donor, nation_data):
        return False, "Countries at war cannot send volunteers."
    if not queries.get_enemies(host, nation_data):
        return False, "Volunteers can only be sent to a country at war."
    return True, ""


def can_offer(context, donor, host, *, scripted=False):
    """Whether the donor may make a new offer. A rule does not recall volunteers that already left."""
    # Local import: avoids a circular import with map_logic.diplomacy.global_rules.
    from map_logic.diplomacy import global_rules
    world = world_for(context)
    reason = turned_off_reason(ACTION, world.scenario_settings) or is_eligible(donor, host, world.nation_data)[1]
    if not reason:
        reason = global_rules.country_rule_reason(context, donor, global_rules.SEND_VOLUNTEERS, scripted=scripted)
    return not reason, reason


def ai_can_accept(donor, host, nation_data):
    """AI-only acceptance rule for a volunteer offer."""
    return military_attaches.ai_can_accept(donor, host, nation_data, is_eligible)


def _is_land(unit, context=None):
    return movement_processor.is_land_unit(unit, queries.get_unit_library(context))


def unsent_offers(context, donor):
    world = world_for(context)
    pending = world.nation_data[donor].get("pending_diplomacy", {})
    return {host: mission for host, mission in missions(world.nation_data, donor).items()
            if mission.get("state") == AWAITING
            and isinstance(pending.get(host), dict)
            and pending[host].get("action") == ACTION and pending[host].get("turns", 0) <= 0}


def release_draft_reservations(context, donor):
    """Release unsent reservations before installing a complete replacement draft."""
    pending = world_for(context).nation_data[donor].get("pending_diplomacy", {})
    for host in list(unsent_offers(context, donor)):
        request = pending[host]
        cancel_offer(context, donor, host)
        # The lifecycle owner decides whether the request changes or is cancelled.
        pending[host] = request


def draft_context(context, donor, *, always_copy=False):
    """Restore unsent held units on an isolated world for intent validation."""
    if not always_copy and not unsent_offers(context, donor):
        return context
    world = world_for(context)
    # Copying a context copies its country data. The map is deep-copied here.
    draft = copy.copy(context)
    draft.world.map_data = copy.deepcopy(world.map_data)
    draft.world.id_to_province = {province["id"]: province for province in draft.world.map_data.values()}
    release_draft_reservations(draft, donor)
    return draft


def _held_count(mission):
    return len(mission.get("held_units", [])) if isinstance(mission, dict) else 0


def reconcile_deployed_missions(context, donor=None):
    """Discard deployed missions whose last volunteer was destroyed.

    Deployed divisions live only on the map, deliberately avoiding duplicate
    unit records in the mission save data.  That means combat can destroy the
    last one without touching the mission dict.  Reconcile at every
    player-facing capacity/state lookup so the diplomacy button and picker do
    not wait for the next turn to catch up.
    """
    world_state = world_for(context)
    donors = [donor] if donor is not None else list(world_state.nation_data)
    for mission_donor in donors:
        deployed_hosts = [
            host for host, mission in missions(
                world_state.nation_data, mission_donor).items()
            if mission.get("state") == DEPLOYED]
        for host in deployed_hosts:
            still_deployed = any(
                unit.get("owner") == mission_donor
                and unit.get("volunteer_host") == host
                for province in world_state.map_data.values()
                for unit in province.get("units", []))
            if not still_deployed:
                missions(world_state.nation_data, mission_donor, writable=True).pop(host, None)


def committed_count(context, donor):
    """All of a donor's divisions unavailable as volunteers, across hosts."""
    world_state = world_for(context)
    reconcile_deployed_missions(context, donor)
    count = 0
    for mission in missions(world_state.nation_data, donor).values():
        count += _held_count(mission)
    for province in world_state.map_data.values():
        count += sum(1 for unit in province.get("units", [])
                     if unit.get("owner") == donor and unit.get("volunteer_host"))
    return count


def total_divisions(context, donor):
    """The donor's land divisions, including those temporarily off-map."""
    world_state = world_for(context)
    count = 0
    for province in world_state.map_data.values():
        count += sum(1 for unit in queries.units_with_air_cargo(province.get("units", []))
                     if unit.get("owner") == donor and _is_land(unit, context))
    for mission in missions(world_state.nation_data, donor).values():
        count += sum(1 for entry in mission.get("held_units", [])
                     if _is_land(entry.get("unit", {}), context))
    return count


def cap(context, donor):
    total = total_divisions(context, donor)
    return min(6, max(1, int(math.ceil(total * 0.10)))) if total else 0


def remaining_capacity(context, donor):
    return max(0, cap(context, donor) - committed_count(context, donor))


def send_block_reason(context, donor, host):
    """Why the donor cannot choose divisions for this host now, or "" when it can."""
    _legal, reason = can_offer(context, donor, host)
    if reason:
        return reason
    if not cap(context, donor):
        return "You have no land divisions to send."
    if not remaining_capacity(context, donor):
        return "Your volunteer division limit is already in use."
    return ""


def available_units(context, donor):
    """(province, unit) pairs that may be placed in a new volunteer offer."""
    world_state = world_for(context)
    result = []
    for province in world_state.map_data.values():
        for unit in province.get("units", []):
            if (unit.get("owner") == donor and queries.unit_command_country(unit, world_state.nation_data) == donor and _is_land(unit, context)
                    and not unit.get("volunteer_host") and not queries.unit_is_air_drop_recovering(unit)):
                result.append((province, unit))
    return result


def travel_turns(context, donor, host):
    """0 for a border, 1 within five graph steps, otherwise 2."""
    world_state = world_for(context)
    starts = [p["id"] for p in world_state.map_data.values() if p.get("owner") == donor]
    if not starts:
        return 2
    for tile, steps in queries.tiles_in_reach(starts, queries.map_neighbors(world_state.id_to_province), 5):
        if world_state.id_to_province.get(tile, {}).get("owner") == host:
            return 0 if steps == 1 else 1
    return 2


def _restore_to_origin(context, donor, entry):
    world_state = world_for(context)
    unit = entry.get("unit")
    origin = world_state.id_to_province.get(entry.get("origin_id"))
    if not unit:
        return False
    _clear_unit_metadata(unit)
    if origin and origin.get("owner") == donor:
        origin.setdefault("units", []).append(unit)
        return True
    start = origin or next(iter(world_state.map_data.values()), None)
    if start is None:
        return False
    start.setdefault("units", []).append(unit)
    return movement_processor.send_unit_home(context, start, unit)


def _clear_unit_metadata(unit):
    for key in ("volunteer_host", "volunteer_origin_id"):
        unit.pop(key, None)


def end_country_missions(context, country, successor=None):
    """End a removed country's missions. Restore foreign divisions to their owners."""
    world_state = world_for(context)
    for donor, data in world_state.nation_data.items():
        donor_missions = data.get("volunteer_missions", {})
        for host, mission in list(donor_missions.items()):
            if donor != country and host != country:
                continue
            if donor != country and mission.get("state") == DEPLOYED:
                _recall_deployed(context, donor, host, mission)
            for entry in mission.get("held_units", []):
                if donor == country:
                    if successor is None:
                        continue
                    queries.set_unit_owner(entry["unit"], successor, context=context)
                    _restore_to_origin(context, successor, entry)
                else:
                    _restore_to_origin(context, donor, entry)
            del donor_missions[host]


def end_all_missions(context):
    """Return all volunteer divisions immediately during a map editor diplomacy reset."""
    for donor, data in world_for(context).nation_data.items():
        donor_missions = data.get("volunteer_missions", {})
        for host, mission in list(donor_missions.items()):
            if mission.get("state") == DEPLOYED:
                _recall_deployed(context, donor, host, mission)
            for entry in mission.get("held_units", []):
                _restore_to_origin(context, donor, entry)
            del donor_missions[host]


def create_offer(context, donor, host, chosen, *, scripted=False):
    """Remove selected units and create the off-map offer mission.

    `chosen` contains the exact (province, unit) objects displayed in the
    checkbox picker, so an index cannot become stale after earlier removals.
    """
    world_state = world_for(context)
    reconcile_deployed_missions(context, donor)
    legal, reason = can_offer(context, donor, host, scripted=scripted)
    if not legal:
        return None, reason
    if host in missions(world_state.nation_data, donor):
        return None, "You already have volunteers assigned to this country."
    capacity = remaining_capacity(context, donor)
    valid = [(province, unit) for province, unit in chosen
             if unit in province.get("units", []) and unit.get("owner") == donor
             and queries.unit_command_country(unit, world_state.nation_data) == donor
             and _is_land(unit, context) and not unit.get("volunteer_host")
             and not queries.unit_is_air_drop_recovering(unit)]
    if not valid:
        return None, "Select at least one land division."
    if len(valid) > capacity:
        return None, f"You may send at most {capacity} more volunteer divisions."

    held = []
    for province, unit in valid:
        province["units"].remove(unit)
        held.append({"unit": unit, "origin_id": province["id"]})
    turns = travel_turns(context, donor, host)
    missions(world_state.nation_data, donor, writable=True)[host] = {
        "state": AWAITING,
        "travel_turns": turns,
        "held_units": held,
    }
    return {"count": len(held), "travel_turns": turns}, ""


def offer_summary(details):
    """What an offer tells its host about the divisions."""
    return (f"We offer {count_label(details['count'], 'volunteer division')}. "
            f"They are estimated to arrive {count_label(details['travel_turns'], 'turn')} after acceptance.")


def cancel_offer(context, donor, host):
    world_state = world_for(context)
    mission = missions(world_state.nation_data, donor).get(host)
    if not mission or mission.get("state") != AWAITING:
        return
    for entry in mission.get("held_units", []):
        _restore_to_origin(context, donor, entry)
    missions(world_state.nation_data, donor, writable=True).pop(host, None)
    pending = world_state.nation_data.get(donor, {}).get("pending_diplomacy", {})
    info = pending.get(host)
    if isinstance(info, dict) and info.get("action") == ACTION:
        del pending[host]


def accept_offer(context, donor, host):
    world_state = world_for(context)
    mission = missions(world_state.nation_data, donor).get(host)
    legal, reason = is_eligible(donor, host, world_state.nation_data)
    if not mission or mission.get("state") != AWAITING:
        return False, "The volunteer offer is no longer available."
    if not legal:
        cancel_offer(context, donor, host)
        return False, reason
    mission["state"] = OUTBOUND
    mission["turns_left"] = mission.get("travel_turns", 2)
    if mission["turns_left"] == 0:
        _deploy(context, donor, host, mission)
    return True, ""


def reject_offer(context, donor, host):
    cancel_offer(context, donor, host)


def _deploy(context, donor, host, mission):
    world_state = world_for(context)
    legal, _reason = is_eligible(donor, host, world_state.nation_data)
    if not legal:
        for entry in mission.get("held_units", []):
            _restore_to_origin(context, donor, entry)
        missions(world_state.nation_data, donor, writable=True).pop(host, None)
        return
    for entry in mission.get("held_units", []):
        unit = entry.get("unit")
        destination = movement_processor.nearest_owned_province(entry.get("origin_id"), host, world_state.id_to_province)
        if not unit or not destination:
            _restore_to_origin(context, donor, entry)
            continue
        unit["volunteer_host"] = host
        unit["volunteer_origin_id"] = entry.get("origin_id")
        unit.setdefault("order", {"type": "MOVE", "path": []})["path"] = []
        destination.setdefault("units", []).append(unit)
    mission["held_units"] = []
    mission["state"] = DEPLOYED


def _recall_deployed(context, donor, host, mission):
    world_state = world_for(context)
    held = []
    for province in world_state.map_data.values():
        survivors = []
        for unit in province.get("units", []):
            if unit.get("owner") == donor and unit.get("volunteer_host") == host:
                held.append({"unit": unit, "origin_id": unit.get("volunteer_origin_id"),
                             "return_from_id": province["id"]})
            else:
                survivors.append(unit)
        province["units"] = survivors
    mission["held_units"] = held


def recall(context, donor, host):
    world_state = world_for(context)
    mission = missions(world_state.nation_data, donor).get(host)
    if not mission or mission.get("state") == RETURNING:
        return False
    if mission.get("state") == AWAITING:
        cancel_offer(context, donor, host)
        return True
    if mission.get("state") == DEPLOYED:
        _recall_deployed(context, donor, host, mission)
    mission["state"] = RETURNING
    mission["turns_left"] = mission.get("travel_turns", 2)
    if mission["turns_left"] == 0:
        _finish_return(context, donor, host, mission)
    return True


def send_home_by_host(context, host, donor):
    """Have a volunteer host send the donor's divisions back home."""
    return recall(context, donor, host)


def schedule_conflict_send_homes_for_ai_hosts(nation_data, human_hosts=()):
    """Schedule AI hosts to return volunteers of donors that aid their enemies or are on their side."""
    supports = [(donor, host) for donor in nation_data for host in hosts_for(donor, nation_data)]
    return military_attaches.schedule_conflict_ends(nation_data, PENDING_SEND_HOME_KEY, supports, human_hosts)


def process_scheduled_send_homes(context):
    """Begin returns that AI hosts scheduled on the previous turn."""
    return military_attaches.process_scheduled_ends(world_for(context).nation_data, PENDING_SEND_HOME_KEY,
                                                    lambda host, donor: send_home_by_host(context, host, donor))


def _finish_return(context, donor, host, mission):
    world_state = world_for(context)
    for entry in mission.get("held_units", []):
        unit = entry.get("unit")
        if not unit:
            continue
        start = world_state.id_to_province.get(entry.get("return_from_id"))
        if start is None:
            start = world_state.id_to_province.get(entry.get("origin_id"))
        if start is None:
            continue
        _clear_unit_metadata(unit)
        start.setdefault("units", []).append(unit)
        movement_processor.send_unit_home(context, start, unit)
    missions(world_state.nation_data, donor, writable=True).pop(host, None)


def mission_state(nation_data, donor, host):
    mission = missions(nation_data, donor).get(host, {})
    return mission.get("state", "")


def tick(context):
    """Advance travel and enforce automatic recall once per diplomacy turn."""
    world_state = world_for(context)
    for donor, data in list(world_state.nation_data.items()):
        if not isinstance(data, dict):
            continue
        for host, mission in list(missions(world_state.nation_data, donor).items()):
            state = mission.get("state")
            legal, _reason = is_eligible(donor, host, world_state.nation_data)
            if state == AWAITING and not legal:
                cancel_offer(context, donor, host)
                continue
            if state in (OUTBOUND, DEPLOYED) and not legal:
                recall(context, donor, host)
                # Recall travel starts now; it must not lose its first turn by
                # also being ticked in this same automatic-recall pass.
                continue
            if state == DEPLOYED:
                reconcile_deployed_missions(context, donor)
                continue
            if state in (OUTBOUND, RETURNING):
                mission["turns_left"] = mission.get("turns_left", mission.get("travel_turns", 2)) - 1
                if mission["turns_left"] <= 0:
                    if state == OUTBOUND:
                        _deploy(context, donor, host, mission)
                    else:
                        _finish_return(context, donor, host, mission)
