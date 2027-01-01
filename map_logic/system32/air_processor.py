"""Resolve pixel-range aircraft orders once at the turn boundary."""
from data.state_access import world_for
import random
from data import queries
from map_logic.system32 import combat_rules, combat_processor, unit_events


def _cleanup(context):
    world_state = world_for(context)
    for province in world_state.map_data.values():
        province["units"] = [u for u in province.get("units", []) if u.get("health", 0) > 0]
        for ship in province["units"]:
            if ship.get("carrier_aircraft"):
                ship["carrier_aircraft"] = [plane for plane in ship["carrier_aircraft"] if plane.get("health", 0) > 0]


def _accepted_landings(context, flights):
    """Keep the flights whose carrier is afloat with space, counted after all departures.

    A refused aircraft stays at its base. That can fill the carrier it was leaving,
    so repeat until every remaining flight fits.
    """
    world_state = world_for(context)
    while True:
        leaving = {id(unit) for unit, _base, _source, _order in flights}
        space, accepted = {}, []
        for flight in flights:
            unit, _base, _source, order = flight
            carrier_id = order.get("carrier_id")
            if carrier_id is not None:
                if carrier_id not in space:
                    ship = next((ship for ship in world_state.id_to_province[order["target_id"]].get("units", ())
                                 if ship.get("unit_id") == carrier_id), None)
                    space[carrier_id] = 0 if ship is None else queries.aircraft_capacity(ship, context=context) - sum(
                        id(plane) not in leaving for plane in ship.get("carrier_aircraft", ()))
                if space[carrier_id] <= 0:
                    unit["order"] = {"type": "MOVE", "path": []}
                    continue
                space[carrier_id] -= 1
            accepted.append(flight)
        if len(accepted) == len(flights):
            return accepted
        flights = accepted


def _collect_air_missions(context):
    """Read every valid air order. Returns ({mission: aircraft}, patrols, repositions)."""
    world_state = world_for(context)
    missions = {}
    patrols = []
    reposition = []
    for base in world_state.map_data.values():
        # A base already occupied by hostile troops cannot launch aircraft out
        # of an ongoing ground engagement to evade immediate destruction.
        queries.prepare_aircraft_for_ground_combat(base.get("units", []), world_state.nation_data,
                                                 on_land=not queries.is_water_province(base), context=context)
        for unit in queries.units_with_carrier_aircraft(base.get("units", [])):
            order = unit.get("order")
            if (not isinstance(order, dict) or not isinstance(order.get("type"), str)
                    or order["type"] not in queries.AIR_ORDER_TYPES):
                continue
            try:
                order = queries.canonical_air_order(context, unit, base, order, check_route=False)
            except ValueError:
                unit["order"] = {"type": "MOVE", "path": []}
                continue
            unit["order"] = order
            if order["type"] == "AIR_PATROL":
                patrols.append((unit, base, order))
            elif order["type"] == "AIR_REPOSITION":
                reposition.append((unit, base, queries.aircraft_carrier_of(unit, base), order))
            else:
                # All interceptable aircraft aiming at this target form one
                # battle, including multiple hostile powers (the shared lanes
                # decide their wars). V2s form a separate immune mission.
                immune = bool(queries.air_unit_stats(unit, context=context).get("air_interception_immune"))
                # Supply for a besieged tile does not fly in formation with the enemy strikes on it.
                missions.setdefault((order["target_id"], immune, order["type"] == "SUPPLY_DROP"), []).append(unit)
    return missions, patrols, reposition


def _mission_order(patrols, strengths, defender_ids):
    """Yield the missions in the order that the patrols intercept them."""
    # Each patrol contributes precedence constraints between covered missions.
    # Topological scheduling respects all compatible priorities even when
    # coverage overlaps. Contradictory priorities can form a cycle: only then
    # do patrol votes break it, followed by stable target/immune order.
    # Strength is measured on committed forces before interception losses.
    pending = set(strengths)
    ordered_patrols = sorted(patrols, key=lambda item: (
        str(item[0].get("owner", "")), item[1]["id"], str(item[0].get("unit_id", ""))))
    predecessors = {key: set() for key in pending}
    rankings = []
    for defender, _base, order in ordered_patrols:
        direction = -1 if order["priority"] == "STRONGEST" else 1
        covered = sorted((key for key in pending if id(defender) in defender_ids[key]),
                         key=lambda key: (direction * strengths[key], key))
        if order["priority"] == "RANDOM":
            random.shuffle(covered)
        rankings.append(covered)
        for before, after in zip(covered, covered[1:]):
            predecessors[after].add(before)
    while pending:
        ready = [key for key in pending if not predecessors[key].intersection(pending)]
        if ready:
            key = min(ready)
        else:
            votes = {key: 0 for key in pending}
            for ranking in rankings:
                choice = next((key for key in ranking if key in pending), None)
                if choice is not None:
                    votes[choice] += 1
            key = min(pending, key=lambda key: (-votes[key], key))
        pending.remove(key)
        yield key


def _intercept(context, force, defenders, target):
    world_state = world_for(context)
    with unit_events.record_phase("Interception"):
        # One side contains every participant: the standard coalition lanes
        # retain three-or-more-side fights. Aircraft have no width limit.
        battle = combat_rules.build_battle([force + defenders], world_state.nation_data,
                                           air_combat=True,
                                           tiles=(target,))
        for targets, attack, sources in combat_rules.exchange(battle, world_state.nation_data, with_sources=True):
            combat_processor.apply_group_damage(attack, targets, sources=sources, tile=target["id"], nation_data=world_state.nation_data)
        _cleanup(context)


def _drop_cargo(context, unit, target):
    """Cargo takes interception losses aboard the carrier before deployment."""
    world_state = world_for(context)
    cargo_units = unit.pop("air_cargo")
    for cargo in cargo_units:
        queries.begin_air_drop_recovery(cargo, world_state.scenario_settings)
        cargo.pop("_combat_locked", None)
        cargo["_previous_province_id"] = unit["order"]["base_id"]
        cargo["_current_province_id"] = target["id"]
        target.setdefault("units", []).append(cargo)
    unit_events.set_locations(target, cargo_units)
    unit["order"] = {"type": "MOVE", "path": []}


def _strike(context, survivors, target):
    """One exchange with the garrison, then the damage to the forts."""
    world_state = world_for(context)
    by_owner = {}
    for unit in survivors:
        by_owner.setdefault(queries.get_unit_combat_owner(unit), []).append(unit)
    # A strike is one normal, simultaneous lane exchange against the
    # garrison. Keep aircraft flying so tank immunity still applies, but
    # reserve fighter air-to-air bonuses for the interception above.
    # Separate sides prevent extra fights within the garrison or attacking
    # force; those belong to ground combat and interception respectively.
    garrison = [u for u in target.get("units", []) if any(queries.are_at_war(
        queries.get_unit_combat_owner(wing), queries.get_unit_combat_owner(u),
        world_state.nation_data) for wing in survivors)]
    if survivors and garrison:
        battle = combat_rules.build_battle(
            [survivors, garrison], world_state.nation_data,
            terrain=target.get("terrain"), convert_aircraft=False, air_mission_sides={0},
            tiles=(target, target))
        garrison_ids = {id(u) for u in garrison}
        for targets, attack, sources in combat_rules.exchange(battle, world_state.nation_data, with_sources=True):
            combat_processor.apply_group_damage(attack, targets, lambda unit:
                queries.get_fort_defense_bonus(target, unit, world_state.nation_data,
                                              combat_active=True)
                if id(unit) in garrison_ids else 0, sources=sources, tile=target["id"], nation_data=world_state.nation_data)

    # Preserve fort damage even on an empty tile: each capable wing that
    # reaches the target removes one level, after the fort protects this
    # exchange. Eligibility comes from unit data, including for fighters.
    fort_hits = 0
    for owner, wings in by_owner.items():
        if queries.are_at_war(owner, target.get("owner"), world_state.nation_data):
            fort_hits += sum(queries.air_unit_can_damage_forts(wing, context=context) for wing in wings)
    for _ in range(fort_hits):
        queries.damage_fort(target, world_state.nation_data, world_state.map_data, context=context)
    for unit in survivors:
        unit["order"] = {"type": "MOVE", "path": []}
        if queries.air_unit_stats(unit, context=context).get("air_consumable"):
            unit_events.record_expended(unit, target["id"])
            unit["health"] = 0
    _cleanup(context)


def _land_repositioned(context, reposition):
    world_state = world_for(context)
    # Reposition cannot capture or invoke adjacency/access rules. Aircraft on
    # either end can still be attacked there in the subsequent ground phase.
    # An aircraft that leaves a carrier sunk in this phase still lands.
    for unit, base, source, order in _accepted_landings(
            context, [flight for flight in reposition if flight[0].get("health", 0) > 0]):
        if source is None:
            base["units"] = [u for u in base["units"] if u is not unit]
        else:
            source["carrier_aircraft"] = [plane for plane in source["carrier_aircraft"] if plane is not unit]
        target = world_state.id_to_province[order["target_id"]]
        if order.get("carrier_id") is None:
            target.setdefault("units", []).append(unit)
        else:
            ship = next(ship for ship in target["units"] if ship.get("unit_id") == order["carrier_id"])
            ship.setdefault("carrier_aircraft", []).append(unit)
        unit["order"] = queries.next_flight_order(order)


def process_air_orders(context):
    """Resolve every air mission. Returns (country, base, target) for each supply drop that got through."""
    world_state = world_for(context)
    missions, patrols, reposition = _collect_air_missions(context)
    coverage = {id(unit): queries.get_air_targets(context, unit, base, "AIR_PATROL")
                for unit, base, _order in patrols}
    strengths = {key: sum(queries.calculate_unit_strength(u) for u in force)
                 for key, force in missions.items()}

    def defenders_for(key):
        target_id, immune, _supply = key
        if immune:
            return []
        return [unit for unit, _base, _order in patrols
                if unit.get("health", 0) > 0 and target_id in coverage[id(unit)]
                and any(queries.are_at_war(queries.get_unit_combat_owner(unit),
                         queries.get_unit_combat_owner(attacker), world_state.nation_data)
                        for attacker in missions[key] if attacker.get("health", 0) > 0)]

    supply_drops = []
    # No unit changes while the missions are ranked, so one list of defenders serves every patrol.
    defender_ids = {key: {id(unit) for unit in defenders_for(key)} for key in missions}
    for key in list(_mission_order(patrols, strengths, defender_ids)):
        target = world_state.id_to_province[key[0]]
        force = [unit for unit in missions[key] if unit.get("health", 0) > 0]
        defenders = defenders_for(key)
        if defenders and force:
            _intercept(context, force, defenders, target)

        # Surviving transports return to their exact base without attacking.
        strikers = []
        for unit in force:
            if unit.get("health", 0) <= 0:
                continue
            if unit["order"]["type"] == "AIR_DROP":
                _drop_cargo(context, unit, target)
            elif unit["order"]["type"] == "SUPPLY_DROP":
                supply_drops.append((queries.get_unit_combat_owner(unit), unit["order"]["base_id"], target["id"]))
            else:
                strikers.append(unit)
        _strike(context, strikers, target)

    _land_repositioned(context, reposition)
    # Patrols, supply drops, and queued flight stops persist; strikes and air drops resolve once.
    return supply_drops
