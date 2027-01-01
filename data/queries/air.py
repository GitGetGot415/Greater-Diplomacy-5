"""Aircraft rules: missions, ranges, transport cargo, air drops, and ground-combat interaction."""

import collections
import copy
from math import isfinite
import data.constants as c
import pygame
from data.state_access import session_for, world_for
from map_logic import politics
from map_logic.diplomacy import global_rules
from data.queries.geometry import is_water_province
from data.queries.diplomacy import are_at_war
from data.queries.factions import friendly_countries_view
from data.queries.unit_info import (
    AIR_CONVERT_TURNS,
    AIR_DEFAULT_PRIORITY,
    AIR_INTERCEPTION_PRIORITIES,
    AIR_ORDER_TYPES,
    air_unit_stats,
    is_air_transport,
    is_air_unit,
    province_for_order,
    unit_display_domain,
    unit_is_air_drop_recovering,
    units_with_air_cargo,
    units_with_carrier_aircraft,
)
from data.queries.combat_state import get_unit_combat_owner
from data.queries.movement_access import _can_enter_owned_tile
from data.queries.units import (
    apply_unit_health_loss,
    revert_transport,
    unit_target_damage_multiplier,
)
from data import queries
import numpy as np


class FlightStopError(ValueError):
    """A Move order has a stop that the aircraft cannot reach or land on."""


def is_tactical_player_unit(context, unit):
    session_state = session_for(context)
    return bool(session_state.tactical_mode and unit is session_state.player_unit)


def air_stack_attack_efficiency(aircraft_count):
    """Return the attack multiplier for one coalition's flying mission stack."""
    stack_root = max(0, aircraft_count - 1) ** 0.5
    if aircraft_count <= c.AIR_STACK_EFFICIENCY_BREAKPOINT:
        efficiency = 1.0 - c.AIR_STACK_EFFICIENCY_PENALTY * stack_root
    else:
        efficiency = c.AIR_STACK_LARGE_EFFICIENCY_BASE - c.AIR_STACK_LARGE_EFFICIENCY_PENALTY * stack_root
    return max(c.AIR_STACK_MIN_ATTACK_EFFICIENCY, efficiency)


def air_unit_can_patrol(unit, *, context=None):
    """Reusable combat aircraft can defend an area."""
    return (is_air_unit(unit, context=context) and not air_unit_stats(unit, context=context).get("air_consumable", False)
            and not air_unit_can_transport(unit, context=context))


def air_transport_capacity(unit, *, context=None):
    """Read cargo capacity from the current aircraft data."""
    stats = air_unit_stats(unit, context=context)
    return max(0, int(stats.get("air_transport_capacity", 0))) if stats.get("air_role") else 0


def air_unit_can_transport(unit, *, context=None):
    return air_transport_capacity(unit, context=context) > 0


def air_unit_can_strike(unit, *, context=None):
    return is_air_unit(unit, context=context) and not air_unit_can_transport(unit, context=context)


def air_cargo_is_eligible(plane, cargo, *, context=None):
    """A carrier accepts living ground units controlled by the same country."""
    return (cargo is not plane and cargo.get("health", 0) > 0
            and not unit_is_air_drop_recovering(cargo)
            and cargo.get("owner") == plane.get("owner")
            and get_unit_combat_owner(cargo) == get_unit_combat_owner(plane)
            and unit_display_domain(cargo, context=context) == "LAND" and not is_air_transport(cargo, context=context)
            and not cargo.get("air_cargo"))


def air_unit_can_air_drop(unit, *, context=None):
    """An air drop requires a transport with living, eligible ground cargo."""
    cargo = unit.get("air_cargo", [])
    return (air_unit_can_transport(unit, context=context) and 0 < len(cargo) <= air_transport_capacity(unit, context=context)
            and all(air_cargo_is_eligible(unit, member, context=context) for member in cargo))


def air_drop_target_is_legal(unit, target, nation_data):
    """Drop ground units only on land owned by a country at war with their carrier."""
    return (not is_water_province(target) and are_at_war(
        get_unit_combat_owner(unit), target.get("owner"), nation_data))


def air_unit_can_supply_drop(unit, base, *, context=None):
    """A supply drop moves the output of the aircraft's own land province, so the transport carries no troops."""
    return (air_unit_can_transport(unit, context=context) and not unit.get("air_cargo")
            and not is_water_province(base) and base.get("owner") == get_unit_combat_owner(unit))


def supply_drop_target_is_legal(unit, base, target, nation_data, *, context=None):
    """Supply your own land, where another transport can carry it onward, or land with your or allied ground units."""
    if target is base or is_water_province(target):
        return False
    country = get_unit_combat_owner(unit)
    if target.get("owner") == country:
        return True
    return any(other.get("health", 0) > 0 and unit_display_domain(other, context=context) == "LAND"
               and country in friendly_countries_view(get_unit_combat_owner(other), nation_data)
               and not are_at_war(country, get_unit_combat_owner(other), nation_data)
               for other in target.get("units", []))


def supply_drop_flights(context, viewer):
    """List (country, base, target) for each planned supply drop whose order this viewer can see."""
    world_state = world_for(context)
    viewing_ai_moves = session_for(context).viewing_ai_moves
    return [(get_unit_combat_owner(unit), base["id"], unit["order"]["target_id"])
            for base in world_state.map_data.values() for unit in units_with_carrier_aircraft(base.get("units", []))
            if (unit.get("order") or {}).get("type") == "SUPPLY_DROP"
            and queries.can_view_unit_orders(unit, viewer, viewing_ai_moves, nation_data=world_state.nation_data)]


def cancel_invalid_supply_drops(context):
    """End repeated supply drops that the turn made impossible, so the next draft holds only legal orders."""
    for base in world_for(context).map_data.values():
        for unit in units_with_carrier_aircraft(base.get("units", [])):
            order = unit.get("order")
            if isinstance(order, dict) and order.get("type") == "SUPPLY_DROP":
                try:
                    canonical_air_order(context, unit, base, order)
                except ValueError:
                    unit["order"] = {"type": "MOVE", "path": []}


def set_air_cargo(context, country_id, plane, base, cargo_ids):
    """Apply a validated cargo roster without using any client unit statistics."""
    world_state = world_for(context)
    if (world_state.id_to_province.get(base["id"]) is not base
            or not any(unit is plane for unit in base.get("units", []))
            or plane.get("owner") != country_id or queries.unit_command_country(plane, world_state.nation_data) != country_id
            or plane.get("health", 0) <= 0
            or not air_unit_can_transport(plane, context=context)):
        raise ValueError("Transport requires your aircraft at its current base.")
    if (not isinstance(cargo_ids, list) or any(not isinstance(uid, str) or not uid for uid in cargo_ids)
            or len(set(cargo_ids)) != len(cargo_ids)):
        raise ValueError("Invalid or duplicate cargo identities.")
    previous = plane.get("air_cargo", [])
    previous_ids = [unit["unit_id"] for unit in previous]
    if cargo_ids == previous_ids:
        return
    if len(cargo_ids) > air_transport_capacity(plane, context=context):
        raise ValueError("The transport aircraft has insufficient cargo capacity.")
    if not queries.air_unit_can_launch(context, plane, base):
        raise ValueError("Load or release cargo on land outside ground combat.")
    available = {unit["unit_id"]: unit for unit in base.get("units", []) + previous}
    selected = []
    for uid in cargo_ids:
        cargo = available.get(uid)
        if (cargo is None or queries.unit_command_country(cargo, world_state.nation_data) != country_id
                or not air_cargo_is_eligible(plane, cargo, context=context)):
            raise ValueError("Cargo must be your ground unit on the aircraft's province.")
        if is_tactical_player_unit(context, cargo):
            raise ValueError("The tactical player's division cannot be loaded by another unit.")
        selected.append(cargo)
    selected_ids = set(cargo_ids)
    for cargo in selected:
        if cargo["unit_id"] not in previous_ids:
            # A loaded unit cannot execute a ground order or retain a paid repair.
            order = cargo.get("order") or {}
            if order.get("refund"):
                raise ValueError("Cancel the cargo unit's paid order before loading it.")
    for cargo in previous:
        if cargo["unit_id"] not in selected_ids:
            cargo["order"] = {"type": "MOVE", "path": []}
            cargo.pop("_combat_locked", None)
            base["units"].append(cargo)
    base["units"][:] = [unit for unit in base["units"] if unit["unit_id"] not in selected_ids]
    for cargo in selected:
        cargo["order"] = {"type": "MOVE", "path": []}
        cargo.pop("combat_stance", None)
        cargo.pop("lane_target", None)
    plane["air_cargo"] = selected
    # An air drop needs troops aboard, and a supply drop needs an empty transport.
    if (plane.get("order") or {}).get("type") == ("SUPPLY_DROP" if selected else "AIR_DROP"):
        plane["order"] = {"type": "MOVE", "path": []}


def air_transport_commands(context, country_id):
    """Serialize cargo identities, including empty rosters that release cargo."""
    world_state = world_for(context)
    return [{"type": "air_transport", "plane_id": plane["unit_id"],
             "province_id": base["id"],
             "cargo_ids": [unit["unit_id"] for unit in plane.get("air_cargo", [])]}
            for base in world_state.map_data.values() for plane in base.get("units", [])
            if plane.get("owner") == country_id and queries.unit_command_country(plane, world_state.nation_data) == country_id
            and air_unit_can_transport(plane, context=context)]


def apply_air_transport_commands(context, country_id, commands):
    """Validate a complete transport draft before applying it to host state."""
    world_state = world_for(context)
    if not isinstance(commands, list):
        raise ValueError("Invalid transport commands.")
    if not commands:
        return []
    draft = copy.copy(context)
    draft.world.map_data = copy.deepcopy(world_state.map_data)
    draft.world.id_to_province = {p["id"]: p for p in draft.world.map_data.values()}
    seen, assigned, canonical = set(), set(), []
    for command in commands:
        if not isinstance(command, dict) or not isinstance(command.get("plane_id"), str):
            raise ValueError("Invalid transport aircraft identity.")
        uid = command["plane_id"]
        if uid in seen:
            raise ValueError("Duplicate transport aircraft command.")
        seen.add(uid)
        base = province_for_order(draft, command.get("province_id"))
        plane = next((u for u in base.get("units", []) if u.get("unit_id") == uid), None)
        if plane is None:
            raise ValueError("The transport aircraft is no longer at its base.")
        cargo_ids = command.get("cargo_ids")
        if (command.get("type") != "air_transport" or not isinstance(cargo_ids, list)
                or any(not isinstance(cargo_id, str) or not cargo_id for cargo_id in cargo_ids)
                or len(set(cargo_ids)) != len(cargo_ids) or assigned.intersection(cargo_ids)):
            raise ValueError("Invalid or duplicate cargo assignment.")
        assigned.update(cargo_ids)
        canonical.append({"type": "air_transport", "plane_id": uid, "province_id": base["id"],
                          "cargo_ids": list(cargo_ids)})
    # Release first, so a transfer between carriers is independent of row order.
    _apply_air_cargo_rosters(draft, country_id, canonical)
    # All checks completed on a copy. Apply the same changes to live identities.
    _apply_air_cargo_rosters(context, country_id, canonical)
    return canonical


def _apply_air_cargo_rosters(context, country_id, canonical):
    world_state = world_for(context)
    for command in canonical:
        base = world_state.id_to_province[command["province_id"]]
        plane = next(u for u in base["units"] if u["unit_id"] == command["plane_id"])
        retained = [u["unit_id"] for u in plane.get("air_cargo", []) if u["unit_id"] in command["cargo_ids"]]
        set_air_cargo(context, country_id, plane, base, retained)
    for command in canonical:
        base = world_state.id_to_province[command["province_id"]]
        plane = next(u for u in base["units"] if u["unit_id"] == command["plane_id"])
        set_air_cargo(context, country_id, plane, base, command["cargo_ids"])


def air_transport_draft(context, country_id, commands):
    """Create a transport projection for order validation without changing state."""
    world_state = world_for(context)
    draft = copy.copy(context)
    draft.world.map_data = copy.deepcopy(world_state.map_data)
    draft.world.id_to_province = {p["id"]: p for p in draft.world.map_data.values()}
    canonical = apply_air_transport_commands(draft, country_id, commands)
    return draft, canonical


def aircraft_capacity(ship, *, context=None):
    """Read how many aircraft a ship's current form can hold. A ship packed into a Truck holds none."""
    return max(0, int(air_unit_stats(ship, context=context).get("aircraft_capacity", 0)))


def aircraft_carrier_of(unit, base):
    """The ship in `base` that has this aircraft aboard, or None."""
    return next((ship for ship in base.get("units", ())
                 if any(plane is unit for plane in ship.get("carrier_aircraft", ()))), None)


def carriers_for_landing(context, unit, target):
    """Ships in `target` that can take this aircraft aboard, before counting their free space."""
    nation_data = world_for(context).nation_data
    if not is_air_unit(unit, context=context) or air_unit_can_move_on_ground(unit, context=context):
        return []
    return [ship for ship in target.get("units", ())
            if ship.get("health", 0) > 0 and aircraft_capacity(ship, context=context) > 0
            and ship.get("owner") == unit.get("owner")
            and get_unit_combat_owner(ship) == get_unit_combat_owner(unit)
            and queries.unit_command_country(ship, nation_data) == queries.unit_command_country(unit, nation_data)]


def carrier_free_space(context, ship, unit, planned=()):
    """Free space for `unit` on a ship after this turn's orders. Departures make room.

    `planned` holds (aircraft, base, order) choices that will replace the current orders.
    """
    replacements = {id(other): order for other, _base, order in planned}

    def flight(other):
        order = replacements.get(id(other), other.get("order"))
        return order if isinstance(order, dict) and order.get("type") == "AIR_REPOSITION" else None

    staying = sum(other is not unit and flight(other) is None for other in ship.get("carrier_aircraft", ()))
    arriving = sum(other is not unit and (flight(other) or {}).get("carrier_id") == ship["unit_id"]
                   for province in world_for(context).map_data.values()
                   for other in units_with_carrier_aircraft(province.get("units", ())))
    return aircraft_capacity(ship, context=context) - staying - arriving


def choose_landing_carrier(context, unit, base, target, planned=()):
    """The first ship in `target` with free space for this aircraft."""
    current = aircraft_carrier_of(unit, base)
    ships = carriers_for_landing(context, unit, target)
    if not ships:
        # An integrated puppet's aircraft and carriers share a commander with their master's, but not an owner.
        # Check only ships of that commander, so the message cannot reveal a hidden foreign carrier.
        nation_data = world_for(context).nation_data
        commander = queries.unit_command_country(unit, nation_data)
        if any(ship.get("health", 0) > 0 and aircraft_capacity(ship, context=context) > 0
               and ship.get("owner") != unit.get("owner")
               and queries.unit_command_country(ship, nation_data) == commander for ship in target.get("units", ())):
            raise ValueError("Aircraft can land only on carriers of their own country.")
        raise ValueError("Aircraft can land only on one of your aircraft carriers there.")
    if ships == [current]:
        raise ValueError("This aircraft is already aboard that carrier.")
    for ship in ships:
        if (ship is not current and (ship.get("order") or {}).get("type") not in ("CONVERT", "DISBAND")
                and carrier_free_space(context, ship, unit, planned) > 0):
            return ship
    raise ValueError("No aircraft carrier there has space for this aircraft.")


def air_unit_can_launch(context, unit, base):
    """A mission needs an unpacked aircraft on a carrier, or at a land base outside ground combat."""
    world_state = world_for(context)
    if (not is_air_unit(unit, context=context)
            or global_rules.country_rule_reason(context, unit.get("owner"), global_rules.MOVE_UNITS)):
        return False
    if aircraft_carrier_of(unit, base) is not None:
        return True
    return (not is_water_province(base)
            and not queries.is_country_in_combat_here(get_unit_combat_owner(unit), base, world_state.nation_data))


def air_target_is_hostile(unit, target, nation_data, visible_only=False):
    """Enemy territory or hostile units make a destination a strike target."""
    country = get_unit_combat_owner(unit)
    if are_at_war(country, target.get("owner"), nation_data):
        return True
    units = target.get("units", [])
    if visible_only:
        units = queries.filter_visible_units(units, country, target, nation_data)
    return any(other.get("health", 0) > 0 and are_at_war(
        country, get_unit_combat_owner(other), nation_data) for other in units)


def air_unit_can_base(unit, target, nation_data):
    """Accessible land with an owner can be a base. Enemy troops matter only when the aircraft lands."""
    owner = target.get("owner", "Unclaimed")
    country = get_unit_combat_owner(unit)
    return (not is_water_province(target) and owner not in c.OWNERLESS_OWNERS
            and not are_at_war(country, owner, nation_data)
            and _can_enter_owned_tile(country, owner, nation_data))


def air_unit_can_land(unit, target, nation_data):
    """Landing needs accessible land without enemy troops or ownerless territory."""
    return air_unit_can_base(unit, target, nation_data) and not air_target_is_hostile(unit, target, nation_data)


def air_move_is_strike(context, unit, destination):
    """Route clicks using known ownership and visible units, without revealing fogged troops."""
    world_state = world_for(context)
    return (are_at_war(get_unit_combat_owner(unit), destination.get("owner"), world_state.nation_data)
            or queries.is_province_visible(context, destination["id"]) and air_target_is_hostile(
                unit, destination, world_state.nation_data, visible_only=True))


def available_air_missions(context, unit, base):
    """Read mission capabilities and launch legality for a mission selector."""
    missions = {"NONE"}
    if is_air_unit(unit, context=context) and queries.air_unit_can_launch(context, unit, base):
        missions.add("MOVE")
        if not air_unit_can_move_on_ground(unit, context=context):
            missions.add("CARRIER")
        # Ground units board at the aircraft's own tile, so a transport unloads from its carrier first.
        if air_unit_can_transport(unit, context=context) and aircraft_carrier_of(unit, base) is None:
            missions.add("TRANSPORT")
        if air_unit_can_air_drop(unit, context=context):
            missions.add("AIR_DROP")
        if air_unit_can_supply_drop(unit, base, context=context):
            missions.add("SUPPLY_DROP")
        if air_unit_can_strike(unit, context=context):
            missions.add("STRIKE")
        if air_unit_can_patrol(unit, context=context):
            missions.update(AIR_INTERCEPTION_PRIORITIES)
    return missions


def air_unit_can_move_on_ground(unit, *, context=None):
    """One-use air weapons relocate along land edges at their listed speed."""
    return is_air_unit(unit, context=context) and bool(air_unit_stats(unit, context=context).get("air_consumable"))


def air_unit_can_damage_forts(unit, *, context=None):
    """Current unit-library capability; missing flags and transports cannot strike forts."""
    stats = air_unit_stats(unit, context=context)
    return bool(stats.get("air_role") and stats.get("air_damages_forts", False))


def air_range_preview_kind(context, unit, destination=None):
    """Show the current mission's reach, or the pending move click's reach."""
    world_state = world_for(context)
    order = unit.get("order")
    if isinstance(order, dict) and order.get("type") in AIR_ORDER_TYPES:
        return order["type"]
    if (air_unit_can_air_drop(unit, context=context) and destination is not None
            and air_drop_target_is_legal(unit, destination, world_state.nation_data)):
        return "AIR_DROP"
    if air_unit_can_strike(unit, context=context) and (air_unit_can_move_on_ground(unit, context=context) or (
            destination is not None and air_move_is_strike(context, unit, destination))):
        return "AIR_ATTACK"
    return "AIR_REPOSITION"


def air_order_radius(unit, kind, *, context=None):
    """Air drops and supply drops reserve half the transport's listed movement range for the return.

    Strategy and active policies scale the listed range before mission rules.
    """
    stats = air_unit_stats(unit, context=context)
    # Type-level callers pass a library context or none, and read the type's
    # listed range; a game context carries the countries.
    nation_data = queries.context_nation_data(context)
    radius = stats.get("air_range_px", 0)
    if nation_data is not None and unit.get("owner"):
        radius *= politics.axis_policy_multiplier(nation_data, unit["owner"], "aircraft_range")
    if kind in ("AIR_DROP", "SUPPLY_DROP"):
        return radius / 2
    if kind == "AIR_REPOSITION" and not air_unit_can_transport(unit, context=context):
        return radius * 2
    return radius


def get_air_unit_traits(unit_type, *, context=None):
    """Research details derived from the same capabilities as aircraft orders."""
    unit = {"type": unit_type}
    stats = air_unit_stats(unit, context=context)
    if not stats.get("air_role"):
        return []
    if air_unit_can_transport(unit, context=context):
        reposition = queries.air_order_radius(unit, "AIR_REPOSITION", context=context)
        return [f"Move range: {reposition:g} map pixels.",
                f"Air Drop and Supply Drop range: {queries.air_order_radius(unit, 'AIR_DROP', context=context):g} map pixels; returns to base.",
                f"Transport capacity: {air_transport_capacity(unit, context=context)} ground units.",
                "Move, Transport, Air Drop, and Supply Drop missions; no strikes or area defense.",
                "Load and release your ground units in the same province.",
                "Cargo shares the carrier's proportional HP loss.",
                "Destroyed immediately when caught in ground combat."]
    strike = queries.air_order_radius(unit, "AIR_ATTACK", context=context)
    if stats.get("air_consumable"):
        traits = [f"Strike range: {strike:g} map pixels; consumed after impact.",
                  "No patrol or air reposition; relocate on land at listed ground speed.",
                  "Immune to interception." if stats.get("air_interception_immune")
                  else "Can be intercepted by enemy fighters."]
    else:
        reposition = queries.air_order_radius(unit, "AIR_REPOSITION", context=context)
        traits = [f"Strike / Patrol range: {strike:g} map px; reposition: {reposition:g} px."]
        multiplier = unit_target_damage_multiplier(unit, unit, air_to_air=True, context=context)
        if stats["air_role"] == "fighter" or multiplier != 1:
            traits.append(f"Air-to-air damage x{multiplier:g}.")
    traits.append("Strikes damage forts." if air_unit_can_damage_forts(unit, context=context)
                  else "Strikes do not damage forts.")
    return traits


def get_air_combat_rules():
    """Rules shared by all aircraft, for the research screen. Traits describe single types."""
    # Write out air_stack_attack_efficiency with its current settings.
    small, large = (f"{base * 100:g}% - {penalty * 100:g}% × √(n - 1)" for base, penalty in (
        (1, c.AIR_STACK_EFFICIENCY_PENALTY), (c.AIR_STACK_LARGE_EFFICIENCY_BASE, c.AIR_STACK_LARGE_EFFICIENCY_PENALTY)))
    indent = "\u00a0" * 6  # Text wrapping removes ordinary leading spaces.
    return ["Aircraft act before ground units and ships move.",
            "Strikes hit without landing and do not capture land. Surviving aircraft return to their base.",
            "Tanks, armored cars, railroad guns, and submarines cannot damage aircraft that attack them. Other units can fire back.",
            "Aircraft that defend an area intercept enemy strikes, air drops, and supply drops in range. They do not stop aircraft that only move.",
            "Fighters get their bonus damage only against other aircraft in the air.",
            "Combat width does not limit aircraft.",
            "\n".join(("Attack efficiency of n allied aircraft:",
                       f"{indent}- Up to {c.AIR_STACK_EFFICIENCY_BREAKPOINT} aircraft: {small}",
                       f"{indent}- Above {c.AIR_STACK_EFFICIENCY_BREAKPOINT} aircraft: {large}",
                       f"{indent}- Minimum: {c.AIR_STACK_MIN_ATTACK_EFFICIENCY * 100:g}%")),
            "\n".join(["Example attack efficiency by number of aircraft:"] + [
                f"{indent}- {count} aircraft: {round(air_stack_attack_efficiency(count) * 100, 1):g}%" for count in (1, 2, 3, 4, 5, 10, 15, 20)]),
            "Aircraft based on land are destroyed immediately when caught in ground combat.",
            "Aircraft aboard a carrier take no damage, but are lost if the carrier sinks.",
            "Missiles are used up when they strike."]


def build_air_geometry(context, id_surface=None):
    """Index exact province pixel rectangles once at a map geometry boundary.

    Horizontal runs keep large map images compact. Range measures the nearest
    point of a tile rectangle to the base center, including boundary pixels;
    disconnected parts of a province participate too. No camera data is read.
    Rebuild after loading/repainting ID geometry; distances are discarded with it.
    """
    world_state = world_for(context)
    surface = context.id_map if id_surface is None else id_surface
    pixels = pygame.surfarray.array2d(surface)
    colors = {surface.map_rgb(p["map_color"]): p["id"]
              for p in world_state.map_data.values()}
    runs = collections.defaultdict(list)
    for y in range(pixels.shape[1]):
        row = pixels[:, y]
        starts = np.r_[0, np.flatnonzero(row[1:] != row[:-1]) + 1]
        ends = np.r_[starts[1:], len(row)]
        for start, end in zip(starts, ends):
            province_id = colors.get(int(row[start]))
            if province_id is not None:
                runs[province_id].append((int(start), int(end), y))
    geometry = {key: np.asarray(value, dtype=float) for key, value in runs.items()}
    # Keep both edges of the same pixel rectangles used by air_distance_squared.
    context._air_geometry = geometry
    context._air_bounds = (tuple(geometry), np.array([
        (rows[:, 0].min(), rows[:, 1].max(), rows[:, 2].min(), rows[:, 2].max() + 1)
        for rows in geometry.values()], dtype=float).reshape(-1, 4).T)
    context._air_distances = {}


def _air_x_gap(context, x, left, right):
    """Horizontal distance from x to the span, the shorter way around on a looping map."""
    gap = np.maximum(np.maximum(left - x, x - right), 0)
    world_state = world_for(context)
    if world_state.loop_map:
        gap = np.minimum(gap, np.minimum(left + world_state.map_w - x, x + world_state.map_w - right))
    return gap


def air_distance_squared(context, base, target_id):
    """Exact tile-intersection distance, cached per base/geometry pair."""
    # Lightweight/headless maps can provide geometry directly. Missing geometry
    # fails closed rather than silently falling back to a center-only rule.
    if not hasattr(context, "_air_geometry"):
        if not hasattr(context, "id_map"):
            return float("inf")
        queries.build_air_geometry(context)
    key = (tuple(base["center"]), target_id)
    cached = context._air_distances.get(key)
    if cached is not None:
        return cached
    runs = context._air_geometry.get(target_id)
    if runs is None or not len(runs):
        return float("inf")
    x, y = base["center"]
    dx = _air_x_gap(context, x, runs[:, 0], runs[:, 1])
    dy = np.maximum(np.maximum(runs[:, 2] - y, y - runs[:, 2] - 1), 0)
    distance = float(np.min(dx * dx + dy * dy))
    context._air_distances[key] = distance
    return distance


def air_mission_radius_squared(context, unit, base, kind):
    """The part of an air mission's legality no target can change, and the
    squared radius every target is then measured against. None when the unit,
    its base or the order kind rules out every tile.

    air_target_in_range and get_air_targets share it, so one sweep resolves the
    mission once instead of re-deriving it for each of a thousand provinces.
    """
    if (kind not in AIR_ORDER_TYPES or not is_air_unit(unit, context=context)
            or is_water_province(base) and aircraft_carrier_of(unit, base) is None):
        return None
    stats = air_unit_stats(unit, context=context)
    if (kind == "AIR_PATROL" and not air_unit_can_patrol(unit, context=context)
            or kind == "AIR_ATTACK" and not air_unit_can_strike(unit, context=context)
            or kind == "AIR_DROP" and not air_unit_can_air_drop(unit, context=context)
            or kind == "SUPPLY_DROP" and not air_unit_can_supply_drop(unit, base, context=context)
            or kind == "AIR_REPOSITION" and stats.get("air_consumable", False)):
        return None
    radius = queries.air_order_radius(unit, kind, context=context)
    return radius * radius


_LAND_TARGET_MISSIONS = frozenset({"AIR_REPOSITION", "AIR_DROP", "SUPPLY_DROP"})


def _air_target_within(context, base, target_id, target, radius_squared, land_only):
    """One tile against an already-resolved mission radius."""
    if target is None or land_only and is_water_province(target):
        return False
    return queries.air_distance_squared(context, base, target_id) <= radius_squared


def air_target_in_range(context, unit, base, kind, target_id, *, to_carrier=False):
    """One tile's mission reach; validating a command never sweeps the map. A carrier can be at sea."""
    radius_squared = air_mission_radius_squared(context, unit, base, kind)
    if radius_squared is None:
        return False
    target = world_for(context).id_to_province.get(target_id)
    return _air_target_within(context, base, target_id, target, radius_squared,
                              kind in _LAND_TARGET_MISSIONS and not to_carrier)


def get_air_targets(context, unit, base, kind, *, cache=None, candidate_ids=None):
    """Geometry-only preview: never reads fogged units or private orders.

    A caller may reuse sweeps within one world while geometry and terrain are fixed.
    An optional set limits the sweep and its cached result to those provinces.
    """
    if candidate_ids is not None:
        candidate_ids = frozenset(candidate_ids)
        if not candidate_ids:
            return set()
    radius_squared = air_mission_radius_squared(context, unit, base, kind)
    if radius_squared is None:
        return set()
    land_only = kind in _LAND_TARGET_MISSIONS
    if cache is not None:
        key = (tuple(base["center"]), radius_squared, land_only, candidate_ids)
        if key in cache:
            return {pid for pid in cache[key]}

    provinces = world_for(context).id_to_province
    targets = provinces.items() if candidate_ids is None else ((pid, provinces.get(pid)) for pid in candidate_ids)
    # The distance to the bounding rectangle is a lower bound. Check exact
    # pixel geometry for every survivor, including disconnected provinces.
    if not hasattr(context, "_air_geometry") and hasattr(context, "id_map"):
        queries.build_air_geometry(context)
    bounds = getattr(context, "_air_bounds", None)  # Headless fixtures can supply just pixel runs.
    if bounds is not None and isfinite(radius_squared):
        ids, (left, right, bottom, top) = bounds
        x, y = base["center"]
        dx = _air_x_gap(context, x, left, right)
        dy = np.maximum(np.maximum(bottom - y, y - top), 0)
        nearby = {ids[index] for index in np.flatnonzero(dx * dx + dy * dy <= radius_squared)}
        targets = ((pid, target) for pid, target in targets if pid in nearby)
    target_ids = (pid for pid, target in targets
                  if _air_target_within(context, base, pid, target, radius_squared, land_only))
    if cache is not None:
        target_ids = tuple(target_ids)
        cache[key] = target_ids
    return {pid for pid in target_ids}


def flight_stops(order):
    """Every stop of a flight: this turn's target, then the stops queued for later turns."""
    return [order["target_id"], *order.get("route", ())]


def next_flight_order(order):
    """The order of an aircraft that landed: its remaining stops, or no order."""
    route = order.get("route")
    if not route:
        return {"type": "MOVE", "path": []}
    following = {"type": "AIR_REPOSITION", "base_id": order["target_id"], "target_id": route[0]}
    if len(route) > 1:
        following["route"] = route[1:]
    return following


def find_flight_route(context, unit, start, destination):
    """The stops from `start` to `destination` in the fewest turns, or None when no route exists.

    Routes with equal turns use the shorter flight. Only enemies that the country can see rule out a stop.
    """
    if destination is start:
        return []
    world_state = world_for(context)

    def is_open(province):
        return (air_unit_can_base(unit, province, world_state.nation_data)
                and not (province.get("units") and air_move_is_strike(context, unit, province)))

    if not is_open(destination):
        return None
    radius_squared = queries.air_order_radius(unit, "AIR_REPOSITION", context=context) ** 2
    unvisited = {pid: province for pid, province in sorted(world_state.id_to_province.items())
                 if province is not start and is_open(province)}
    if not hasattr(context, "_air_geometry") and hasattr(context, "id_map"):
        queries.build_air_geometry(context)
    bounds = getattr(context, "_air_bounds", None)  # Headless fixtures can supply just pixel runs.
    boxes = {} if bounds is None else dict(zip(bounds[0], bounds[1].T))
    frontier = [(start, 0.0, [])]  # The provinces first reached this turn, the distance flown, and the stops.
    while frontier:
        x, y = np.array([province["center"] for province, _flown, _stops in frontier], dtype=float).T
        flown = np.array([distance for _province, distance, _stops in frontier])

        def reach(pid, province):
            """This province's frontier entry through the shortest flight in range, or None."""
            sources = np.arange(len(frontier))
            if pid in boxes:
                left, right, bottom, top = boxes[pid]
                dx = _air_x_gap(context, x, left, right)
                dy = np.maximum(np.maximum(bottom - y, y - top), 0)
                sources = np.flatnonzero(dx * dx + dy * dy <= radius_squared)
            if not len(sources):
                return None
            center_x, center_y = province["center"]
            total = flown[sources] + np.hypot(_air_x_gap(context, x[sources], center_x, center_x), y[sources] - center_y)
            for index in np.argsort(total, kind="stable"):
                source, _flown, stops = frontier[sources[index]]
                if queries.air_distance_squared(context, source, pid) <= radius_squared:
                    return province, float(total[index]), [*stops, pid]
            return None

        if arrival := reach(destination["id"], destination):
            return arrival[2]
        frontier = [entry for pid, province in unvisited.items() if (entry := reach(pid, province))]
        for province, _flown, _stops in frontier:
            del unvisited[province["id"]]
    return None


def _check_flight_route(context, unit, target, route):
    """Later stops need range from the stop before and landing rights. Enemy troops there can still leave."""
    world_state = world_for(context)
    if (not isinstance(route, list) or len(route) >= queries.MAX_UNIT_ORDER_PATH
            or any(type(stop_id) is not int for stop_id in route)):
        raise ValueError("Invalid flight route.")
    radius_squared = queries.air_order_radius(unit, "AIR_REPOSITION", context=context) ** 2
    previous = target
    for stop_id in route:
        stop = world_state.id_to_province.get(stop_id)
        if (stop is None or stop is previous or not air_unit_can_base(unit, stop, world_state.nation_data)
                or queries.air_distance_squared(context, previous, stop_id) > radius_squared):
            raise FlightStopError("The aircraft cannot land at a stop in its route.")
        previous = stop


def canonical_air_order(context, unit, base, order, *, check_route=True):
    """Validate planning/resolution/network air orders against one rule.

    Callers enforce controller identity/phase; this validates capabilities, original
    launch base, target, radius, and priority. Old patrols default to WEAKEST.
    Free space on a carrier depends on every order of the turn, so planning checks
    it for the player and the air phase enforces it. The air phase flies to the next
    stop even when a later one is lost, so it does not check the queued route.
    """
    world_state = world_for(context)
    if (not isinstance(order, dict) or not isinstance(order.get("type"), str)
            or order["type"] not in AIR_ORDER_TYPES):
        raise ValueError("Invalid air order.")
    if not queries.air_unit_can_launch(context, unit, base):
        raise ValueError(global_rules.country_rule_reason(context, unit.get("owner"), global_rules.MOVE_UNITS)
                         or "Air missions require a carrier or a land base outside ground combat.")
    kind = order["type"]
    if kind == "AIR_ATTACK" and not air_unit_can_strike(unit, context=context):
        raise ValueError("Transport aircraft cannot strike.")
    if kind == "AIR_DROP" and not air_unit_can_air_drop(unit, context=context):
        raise ValueError("Air drops require a transport aircraft carrying ground units.")
    if kind == "SUPPLY_DROP" and not air_unit_can_supply_drop(unit, base, context=context):
        raise ValueError("Supply drops require an empty transport aircraft on your own land.")
    # A patrol from a carrier follows its ship to the next tile.
    follows_carrier = kind == "AIR_PATROL" and aircraft_carrier_of(unit, base) is not None
    base_id = base["id"] if follows_carrier else order.get("base_id", base["id"])
    if type(base_id) is not int or base_id != base["id"]:
        raise ValueError("The aircraft is no longer at its launch base.")
    result = {"type": kind, "base_id": base_id}
    if kind == "AIR_PATROL":
        priority = order.get("priority", AIR_DEFAULT_PRIORITY)
        if not air_unit_can_patrol(unit, context=context) or priority not in AIR_INTERCEPTION_PRIORITIES:
            raise ValueError("Only reusable aircraft can patrol with a valid interception priority.")
        result["priority"] = priority
    else:
        target_id = order.get("target_id")
        if type(target_id) is not int or target_id not in world_state.id_to_province:
            raise ValueError("Unknown air target.")
        carrier_id = order.get("carrier_id") if kind == "AIR_REPOSITION" else None
        if not air_target_in_range(context, unit, base, kind, target_id, to_carrier=carrier_id is not None):
            error = FlightStopError if kind == "AIR_REPOSITION" and carrier_id is None else ValueError
            raise error("Air target is out of range or cannot be landed on.")
        target = world_state.id_to_province[target_id]
        if carrier_id is not None:
            ship = next((ship for ship in carriers_for_landing(context, unit, target)
                         if ship.get("unit_id") == carrier_id), None)
            if ship is None or ship is aircraft_carrier_of(unit, base):
                raise ValueError("Aircraft can land only on another of your aircraft carriers there.")
            result["carrier_id"] = carrier_id
        elif kind == "AIR_REPOSITION" and not air_unit_can_land(unit, target, world_state.nation_data):
            raise FlightStopError("Aircraft must land on accessible land without enemy units.")
        if kind == "AIR_ATTACK" and not air_target_is_hostile(unit, target, world_state.nation_data):
            raise ValueError("Air strikes require enemy territory or enemy units.")
        if kind == "AIR_DROP" and not air_drop_target_is_legal(unit, target, world_state.nation_data):
            raise ValueError("Air drops require enemy land territory.")
        if kind == "SUPPLY_DROP" and not supply_drop_target_is_legal(unit, base, target, world_state.nation_data, context=context):
            raise ValueError("Supply drops require another of your land provinces, or land with your or allied ground units.")
        result["target_id"] = target_id
        route = order.get("route") if kind == "AIR_REPOSITION" else None
        if route:
            if carrier_id is not None:
                raise ValueError("Queued flights cannot include a carrier landing.")
            if check_route:
                _check_flight_route(context, unit, target, route)
            result["route"] = list(route)
    return result


def air_conversion_order(unit, *, context=None):
    if is_air_unit(unit, context=context):
        return {"type": "CONVERT", "to": "Convoy", "turns_left": AIR_CONVERT_TURNS}
    if is_air_transport(unit, context=context):
        return {"type": "CONVERT", "to": "Air Unit", "turns_left": AIR_CONVERT_TURNS}
    return None


def aircraft_caught_in_ground_combat(unit, opponents, nation_data, *, context=None):
    """A based aircraft sharing a ground battle with its enemy is a casualty."""
    # Recovery blocks normal attacks, but troops still occupy the aircraft's base.
    if context is None:
        context = nation_data
    return is_air_unit(unit, context=context) and any(
        other is not unit
        and are_at_war(get_unit_combat_owner(unit), get_unit_combat_owner(other), nation_data)
        for other in opponents)


def prepare_aircraft_for_ground_combat(units, nation_data, opponents=None, on_land=True, *, context=None):
    """Destroy based aircraft before assembling a ground battle or launching."""
    if context is None:
        context = nation_data
    enemies = units if opponents is None else opponents
    if not on_land:
        return
    for unit in units:
        if is_air_transport(unit, context=context) and any(
                other is not unit and other.get("health", 0) > 0
                and are_at_war(get_unit_combat_owner(unit), get_unit_combat_owner(other), nation_data)
                for other in enemies):
            revert_transport(unit, context=context)
    for unit in units:
        if queries.aircraft_caught_in_ground_combat(unit, enemies, nation_data, context=context):
            sources = [(enemy, 1) for enemy in enemies if enemy is not unit
                       and are_at_war(
                get_unit_combat_owner(unit), get_unit_combat_owner(enemy), nation_data)]
            apply_unit_health_loss(unit, unit.get("health", 0), sources=sources)
            unit["order"] = {"type": "MOVE", "path": []}


def normalize_air_orders(map_data):
    """Repair saved recovery timers and aircraft orders. Old units need no recovery."""
    for province in map_data.values():
        for unit in units_with_air_cargo(province.get("units", [])):
            order = unit.get("order")
            if isinstance(order, dict) and order.get("type") == "AIR_DROP_RECOVERY":
                if not unit_is_air_drop_recovering(unit):
                    unit["order"] = {"type": "MOVE", "path": []}
                continue
            if not is_air_unit(unit) or not isinstance(order, dict):
                continue
            if isinstance(order.get("type"), str) and order["type"] in AIR_ORDER_TYPES:
                order.setdefault("base_id", province["id"])
                if order["type"] == "AIR_PATROL":
                    order.setdefault("priority", AIR_DEFAULT_PRIORITY)
            elif order.get("type") == "MOVE" and not air_unit_can_move_on_ground(unit):
                order["path"] = []
            elif order.get("type") == "CONVERT" and order.get("to") == "Truck":
                unit["order"] = (air_conversion_order(unit) if province.get("is_coastal", False)
                                 else {"type": "MOVE", "path": []})
