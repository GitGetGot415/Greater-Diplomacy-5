"""Unit move steps, path-finding, and air move orders."""

import collections
from dataclasses import dataclass
import data.constants as c
from data.state_access import world_for
from data.queries.geometry import is_water_province
from data.queries.unit_info import (
    AIR_TARGET_MISSION_TYPES,
    air_unit_mission,
    canonical_unit_order,
    is_air_transport,
    is_air_unit,
    is_naval_unit,
    unit_is_air_drop_recovering,
)
from data.queries.combat_state import get_unit_combat_owner, is_hostile_territory, unit_command_country
from data.queries.diplomacy import are_at_war, get_enemies
from data.queries.factions import friendly_countries_view
from data.queries.movement_access import can_convoy_enter, can_land_units_enter, can_ships_enter
from map_logic.diplomacy import global_rules
from data.queries.air import (
    air_drop_target_is_legal,
    air_move_is_strike,
    air_target_in_range,
    air_unit_can_air_drop,
    air_unit_can_land,
    air_unit_can_move_on_ground,
    aircraft_carrier_of,
    available_air_missions,
    choose_landing_carrier,
    find_flight_route,
    flight_stops,
)
from data import queries


def plan_unit_move_orders(context, records, destination, append=False):
    """Prepare the same selected-unit routes for execution and input availability."""
    choices = []
    for unit, origin in records:
        if reason := global_rules.country_rule_reason(context, unit.get("owner"), global_rules.MOVE_UNITS):
            raise ValueError(reason)
        is_aircraft = queries.is_air_unit(unit, context=context)
        air_mission = queries.air_unit_mission(unit) if is_aircraft else None
        if air_mission in queries.AIR_INTERCEPTION_PRIORITIES:
            raise ValueError("Select Move or Strike, or cancel the aircraft's defense mission, before moving.")
        order = unit.get("order", {})
        if isinstance(order, dict) and order.get("type") in c.ORDERS_BLOCKING_MOVEMENT:
            raise ValueError("Cannot move units with a blocking order.")
        if is_aircraft and (not queries.air_unit_can_move_on_ground(unit, context=context)
                or air_mission == "STRIKE"
                or (air_mission != "MOVE" and queries.air_move_is_strike(context, unit, destination))):
            choices.append((unit, origin, queries.air_move_order(context, unit, origin, destination, planned=choices, append=append)))
            continue
        old_path = (list(order.get("path", [])) if append and isinstance(order, dict)
                    and order.get("type") == "MOVE" else [])
        start = context.world.id_to_province.get(old_path[-1]) if old_path else origin
        if start is None:
            raise ValueError("A selected unit has an invalid queued route.")
        if old_path and convoy_lands_at(unit, start) and destination["id"] != start["id"]:
            raise ValueError("No legal route exists for every selected unit.")
        segment = queries.find_unit_move_path(
            unit, start, destination["id"], context.world.id_to_province, context.world.nation_data, context=context)
        if segment is None:
            raise ValueError("No legal route exists for every selected unit.")
        path = old_path + segment
        choices.append((unit, origin, {"type": "MOVE", "path": path} if path else None))
    return choices


def convoy_lands_at(unit, province):
    """Whether entering ``province`` unloads this convoy, which ends its route."""
    return unit.get("type", "").startswith("Convoy") and not is_water_province(province)


def can_unit_move_step(unit, current_province, destination, nation_data, *, context=None):
    """Whether ``unit`` may take one currently legal map edge.

    This is deliberately a planning-time rule: combat can still stop a queued
    route during turn resolution, but UI route finding and real-time command
    validation must agree on terrain, convoy, naval, and access constraints.
    """
    return unit_move_step_check(unit, nation_data, context=context)(current_province, destination)


def unit_move_step_check(unit, nation_data, *, context=None):
    """Prepare the same move rule once for a search or a single step."""
    if context is None:
        context = nation_data
    aircraft = is_air_unit(unit, context=context)
    air_transport = is_air_transport(unit, context=context)
    # Reusable aircraft use flight orders. Missiles can use land edges.
    can_move = (not unit_is_air_drop_recovering(unit) and (not aircraft or air_unit_can_move_on_ground(unit, context=context))
                and not global_rules.country_rule_reason(context, unit.get("owner"), global_rules.MOVE_UNITS))
    combat_owner = get_unit_combat_owner(unit)
    unit_type = unit.get("type", "")
    convoy = unit_type.startswith("Convoy")
    naval = not convoy and is_naval_unit(unit_type, context=context)

    def check(current_province, destination):
        if not can_move or not current_province or not destination:
            return False
        if destination.get("id") not in current_province.get("neighbors", []):
            return False
        if (aircraft or (air_transport and not is_water_province(destination))) and not air_unit_can_land(unit, destination, nation_data):
            return False
        if convoy:
            return can_convoy_enter(current_province, destination) and (
                is_water_province(destination) or can_land_units_enter(combat_owner, destination, nation_data))
        if naval:
            return can_ships_enter(combat_owner, destination, nation_data)
        return can_land_units_enter(combat_owner, destination, nation_data)

    return check


def ground_move_records(context, records=None, *, step=0):
    """Living units able to take this movement step, paired with their current tiles."""
    if records is None:
        records = ((unit, province) for province in world_for(context).map_data.values()
                   for unit in province.get("units", []))
    return [(unit, province) for unit, province in records
            if unit.get("health", 0) > 0 and queries.unit_movement_speed(unit) > step
            and not unit.get("_combat_locked") and not unit.get("_skip_remaining_steps")
            and isinstance(unit.get("order"), dict) and unit["order"].get("type") == "MOVE"
            and unit["order"].get("path")
            and not (is_air_unit(unit, context=context)
                     and not air_unit_can_move_on_ground(unit, context=context))]


def move_route_enters_combat(context, unit, *, path=None, step=0, viewer=None):
    """Whether this turn's remaining route attacks outside friendly territory.

    A friendly first step cannot disguise an attack later in the same turn.
    Steps queued for a later turn do not prevent a withdrawal this turn.
    Fighting on friendly land does not turn a withdrawal into an offensive route.
    A preview viewer considers only hostile units the viewer can see.
    """
    world = world_for(context)
    side = get_unit_combat_owner(unit)
    friendly = friendly_countries_view(side, world.nation_data)
    if path is None:
        path = unit.get("order", {}).get("path", [])
    for province_id in path[:max(0, queries.unit_movement_speed(unit) - step)]:
        province = world.id_to_province.get(province_id)
        if province is None:
            continue
        owner = province.get("owner", "Unclaimed")
        if is_hostile_territory(side, owner, world.nation_data):
            return True
        if owner not in friendly and (viewer is None or queries.is_province_visible(context, province_id)) and any(
                other.get("health", 0) > 0 and are_at_war(side, get_unit_combat_owner(other), world.nation_data)
                and (viewer is None or queries.is_unit_visible_to(other, viewer, province, world.nation_data))
                for other in province.get("units", [])):
            return True
    return False


def warship_withdraws_to_sea(context, unit, province, *, viewer=None):
    """A warship with an executable first step from land into water."""
    if is_water_province(province) or not queries.is_warship(unit.get("type", ""), context=context):
        return False
    if not ground_move_records(context, [(unit, province)]):
        return False
    world = world_for(context)
    destination = world.id_to_province.get(unit["order"]["path"][0])
    return (destination is not None and is_water_province(destination)
            and can_unit_move_step(unit, province, destination, world.nation_data, context=context)
            and not move_route_enters_combat(context, unit, viewer=viewer))


def can_unit_leave_current_combat(context, unit, province, *, step=0):
    """Allow a first-step friendly withdrawal, but never an advance out of combat."""
    return (not queries.is_country_in_combat_here(get_unit_combat_owner(unit), province, world_for(context).nation_data)
            or (step == 0 and not move_route_enters_combat(context, unit, step=step)))


def move_is_pinned(context, unit, path, incoming, *, step=0):
    """Whether an attack into the mover's starting tile can pin this route."""
    nation_data = world_for(context).nation_data
    side = get_unit_combat_owner(unit)
    return (bool(path) and any(origin != path[0] and are_at_war(side, get_unit_combat_owner(attacker), nation_data)
                for attacker, origin in incoming)
            and move_route_enters_combat(context, unit, path=path, step=step))


def find_movement_pins(context, records=None, *, step=0):
    """Return provisional pins from this step's incoming hostile movers.

    Read all intentions before canceling any, so iteration order cannot change
    the result. Hostility belongs to units, regardless of who owns their tiles.
    Opposite moves on the same edge are left to meeting-engagement resolution;
    an attack from any other tile pins an offensive route before that crossing.
    Execution cancels a route only after a living hostile unit actually arrives.
    """
    records = ground_move_records(context, records, step=step)
    incoming = collections.defaultdict(list)
    for unit, province in records:
        if not can_unit_leave_current_combat(context, unit, province, step=step):
            continue
        incoming[unit["order"]["path"][0]].append((unit, province["id"]))
    return {id(unit) for unit, province in records
            if (attackers := incoming.get(province["id"]))
            and move_is_pinned(context, unit, unit["order"]["path"], attackers, step=step)}


@dataclass(frozen=True)
class OrderForecast:
    """One player-commanded unit's order as it will play out this turn.

    `steps` are the tiles a MOVE enters this turn, in order; empty for a unit
    that stays. `withdraws` is true when the route attacks nothing, so an
    arriving enemy cannot pin it (move_is_pinned) and the unit really leaves.
    `removed` is true for a unit this turn's maintenance step disbands before
    anything moves. `ready` is the unit as that step leaves it (repaired,
    upgraded, converted) when the step changes it.
    """
    unit: dict
    origin: int
    steps: tuple
    withdraws: bool
    removed: bool = False
    ready: dict = None

    @property
    def end(self):
        """The tile the unit stands on when this turn's movement ends."""
        return self.steps[-1] if self.steps else self.origin

    @property
    def fighting_unit(self):
        """The unit as it will fight this turn."""
        return self.unit if self.ready is None else self.ready


def player_order_forecasts(context, players):
    """This turn's unit orders of every unit that `players` command.

    Movement uses the same rules as process_movement: this turn's speed, and
    no exit from a fight except a first-step withdrawal. order_forecast_is_known
    says which of them a viewer knows.
    """
    world = world_for(context)
    players = set(players)
    forecasts = []
    for province in world.map_data.values():
        for unit in province.get("units", ()):
            order = unit.get("order")
            if (not isinstance(order, dict) or unit.get("health", 0) <= 0
                    or (order.get("type") == "MOVE" and not order.get("path"))
                    or unit_command_country(unit, world.nation_data) not in players):
                continue
            moving = (bool(ground_move_records(context, [(unit, province)]))
                      and can_unit_leave_current_combat(context, unit, province))
            steps = tuple(order["path"][:queries.unit_movement_speed(unit)]) if moving else ()
            forecasts.append(OrderForecast(unit, province["id"], steps,
                                           not steps or not move_route_enters_combat(context, unit)))
    return forecasts


def order_forecast_is_known(forecast, visible_provinces):
    """Whether a viewer knows this order: the unit starts on, or this turn's
    movement enters, a province in `visible_provinces`. None means no fog."""
    return (visible_provinces is None or forecast.origin in visible_provinces
            or not visible_provinces.isdisjoint(forecast.steps))


def operational_paths(context, unit, origin, tiles, limit, stops=frozenset(), intercepted=None):
    """Shortest legal paths within a movement budget, stopping at visible fights."""
    world = world_for(context)
    start = origin["id"]
    paths = {start: ()}
    pending = collections.deque([start])
    can_step = unit_move_step_check(unit, world.nation_data, context=context)
    while pending:
        here = pending.popleft()
        path = paths[here]
        if len(path) >= limit or (path and here in stops):
            continue
        for tile in sorted(world.id_to_province[here].get("neighbors", ())):
            if tile in paths or tile not in tiles:
                continue
            if intercepted and intercepted(tile, len(path) + 1):
                continue
            if can_step(world.id_to_province[here], world.id_to_province[tile]):
                paths[tile] = (*path, tile)
                pending.append(tile)
    return paths


def find_unit_move_path(unit, start_province, destination_id, id_to_province, nation_data, *, context=None):
    """Return a deterministic shortest legal route, or ``None`` if blocked.

    Paths contain destination province IDs only, matching the persisted MOVE
    order contract.  Neighbours are sorted so identical maps produce identical
    routes on every client and server.
    """
    return find_unit_move_paths_to_destinations(
        unit, start_province, (destination_id,), id_to_province, nation_data,
        context=context).get(destination_id)


def find_unit_move_paths_to_destinations(unit, start_province, destination_ids,
                                         id_to_province, nation_data, *, context=None, max_steps=None):
    """Find all requested legal routes in one breadth-first search."""
    if context is None:
        context = nation_data
    if not start_province:
        return {}
    destinations = dict.fromkeys(destination_id for destination_id in destination_ids or ()
                                if destination_id in id_to_province)
    remaining = set(destinations)
    start_id = start_province.get("id")
    remaining.discard(start_id)

    frontier = collections.deque([start_id])
    can_step = unit_move_step_check(unit, nation_data, context=context)
    previous = {start_id: None}
    steps = {start_id: 0} if max_steps is not None else None
    while frontier and remaining:
        current_id = frontier.popleft()
        if steps is not None and steps[current_id] >= max_steps:
            continue
        current = id_to_province.get(current_id)
        if not current:
            continue
        # A convoy can leave a port, but it cannot sail on after it lands.
        if current_id != start_id and convoy_lands_at(unit, current):
            continue
        for neighbor_id in sorted(current.get("neighbors", []), key=str):
            if neighbor_id in previous:
                continue
            neighbor = id_to_province.get(neighbor_id)
            if not can_step(current, neighbor):
                continue
            previous[neighbor_id] = current_id
            if steps is not None:
                steps[neighbor_id] = steps[current_id] + 1
            remaining.discard(neighbor_id)
            if not remaining:
                break
            frontier.append(neighbor_id)

    paths = {}
    for destination_id in destinations:
        if destination_id not in previous:
            continue
        path = []
        cursor = destination_id
        while cursor != start_id:
            path.append(cursor)
            cursor = previous[cursor]
        paths[destination_id] = path[::-1]
    return paths


def find_retreat_routes(unit, province, id_to_province, nation_data, *, context=None):
    """One-step routes, keyed by tile id, from ``province`` to neighbors the unit may enter
    that are not hostile land and hold no units hostile to the unit's side (the AI's retreat rule)."""
    if context is None:
        context = nation_data
    enemies = get_enemies(get_unit_combat_owner(unit), nation_data)
    routes = {}
    for neighbor_id in sorted(province.get("neighbors", []), key=str):
        destination = id_to_province.get(neighbor_id)
        if destination is None or any(get_unit_combat_owner(other) in enemies
                                      for other in destination.get("units", [])):
            continue
        if not is_water_province(destination) and is_hostile_territory(
                get_unit_combat_owner(unit), destination.get("owner", "Unclaimed"), nation_data):
            continue
        if can_unit_move_step(unit, province, destination, nation_data, context=context):
            routes[neighbor_id] = [neighbor_id]
    return routes


def air_move_order(context, unit, base, destination, mission=None, *, planned=(), append=False):
    """Retarget flights; idle aircraft choose a mission from the visible destination.

    A move to a water tile lands on a carrier. The CARRIER mission also lands on a
    docked carrier, and unloads an aircraft aboard one onto its port. `planned` holds
    the group's earlier (unit, base, order) choices. A move beyond the range queues
    stops for later turns, and `append` adds stops to the current flight.
    """
    world_state = world_for(context)
    if mission is None:
        current = air_unit_mission(unit)
        mission = current if current in AIR_TARGET_MISSION_TYPES else (
            "AIR_DROP" if air_unit_can_air_drop(unit, context=context) and air_drop_target_is_legal(
                unit, destination, world_state.nation_data) else
            "STRIKE" if air_move_is_strike(context, unit, destination) else "MOVE")
    if mission not in AIR_TARGET_MISSION_TYPES:
        raise ValueError("Select Move, Carrier, Strike, Air Drop, or Supply Drop before selecting an air target.")
    if mission not in available_air_missions(context, unit, base):
        raise ValueError("Air missions require a carrier or a land base outside ground combat.")
    if mission == "STRIKE" and not air_move_is_strike(context, unit, destination):
        raise ValueError("Air strikes require enemy territory or visible enemy units.")
    if mission == "MOVE" and air_unit_can_move_on_ground(unit, context=context):
        path = find_unit_move_path(unit, base, destination["id"],
                                   world_state.id_to_province, world_state.nation_data, context=context)
        if path is None:
            raise ValueError("No legal ground route exists for this aircraft.")
        return canonical_unit_order(context, unit["owner"], base, unit,
                                    {"type": "MOVE", "path": path})
    order = {"type": AIR_TARGET_MISSION_TYPES[mission], "target_id": destination["id"]}
    current_order = unit.get("order") or {}
    queued = flight_stops(current_order) if append and current_order.get("type") == "AIR_REPOSITION" else []
    unloads = destination is base and not is_water_province(base) and aircraft_carrier_of(unit, base) is not None
    if mission == "CARRIER" and not unloads or mission == "MOVE" and is_water_province(destination):
        if queued:
            raise ValueError("Queued flights cannot include a carrier landing.")
        order["carrier_id"] = choose_landing_carrier(context, unit, base, destination, planned)["unit_id"]
    elif mission == "MOVE" and (queued or not air_target_in_range(context, unit, base, order["type"], destination["id"])):
        if queued and current_order.get("carrier_id"):
            raise ValueError("Queued flights cannot include a carrier landing.")
        start = world_state.id_to_province.get(queued[-1]) if queued else base
        segment = None if start is None else find_flight_route(context, unit, start, destination)
        if segment is None:
            raise ValueError("No legal flight route exists for this aircraft.")
        order["target_id"], *order["route"] = queued + segment
    return queries.canonical_air_order(context, unit, base, order)
