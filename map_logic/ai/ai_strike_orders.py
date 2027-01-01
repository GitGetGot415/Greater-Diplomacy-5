"""Planned attacks: grouped strikes, predicted captures, and predicted encirclements."""

from data.state_access import world_for
from collections import defaultdict
from data import queries
from map_logic.ai import ai_front_guard, ai_movement_paths, ai_world
from map_logic.diplomacy import deal as deal_mod
from map_logic.system32 import combat_forecast, combat_processor


def _new_fights(context, ai_country, ctx):
    """{tile: visible hostiles} for each enemy tile a fight would start on, after our own air strikes.

    Enemy or expedition destinations holding visible hostiles that this country
    is not already fighting on. Only reserve_strike_orders starts these; a
    battle already under way is reinforced by the ordinary battle pull, which
    tile_is_lost has already judged worth holding.
    """
    world_state = world_for(context)
    world = ai_world.for_screen(context)
    fights = {}
    for tile in ctx["target_destinations"]:
        if tile not in ctx["enemy_targets"] and tile not in ctx["expedition_targets"]:
            continue
        if tile in ctx["active_battles"] or tile in ctx["lost_battles"]:
            continue
        prov = world_state.id_to_province.get(tile)
        hostiles = world.visible_hostile_units(ai_country, prov) if prov else []
        if hostiles:
            fights[tile] = ai_movement_paths.at_health(hostiles, ctx.get("expected_health", {}))
    return fights


def _may_strike(context, ai_country, unit, origin, ctx, reserved):
    """Whether `unit` would reach _assign_unit_orders' attack branch this turn.

    The checks that run ahead of that branch, in its order, so the strike
    planner takes only units the per-unit pass would have sent to attack:
    nothing busy, fighting, wounded, at sea or riding a convoy; no gun with
    something to shell; nobody with a supply move to make; and nobody about to
    walk into unclaimed land. Lone guards are held back by the caller's
    protected tiles, as in the supply pass.
    """
    world_state = world_for(context)
    nation_data = world_state.nation_data
    u_type = unit.get("type", "")
    if (id(unit) in reserved or not any(current is unit for current in origin.get("units", []))
            or u_type.startswith("Convoy") or ai_movement_paths.is_combat_ship(u_type, context=context)
            or ai_movement_paths.is_wounded(unit) or origin["id"] in ctx["lost_battles"]
            # A battle tile, including one a known player order attacks this turn.
            or origin["id"] in ctx["active_battles"]
            or queries.is_country_in_combat_here(ai_country, origin, nation_data)):
        return False
    bomb_range = queries.get_bombardment_range(u_type, context=context)
    if bomb_range > 0 and ai_movement_paths.bombardment_target(context, ai_country, origin, bomb_range) is not None:
        return False
    supply = ctx.get("supply")
    if supply is not None:
        relief = ctx.get("relief_targets", set())
        current = supply.current(unit)
        for tile in origin.get("neighbors", ()):
            prov = world_state.id_to_province.get(tile)
            if prov is None or queries.is_water_province(prov):
                continue
            if tile in relief or supply.quality(unit, tile) > current:
                return False
    return not any(tile in ctx["unclaimed_targets"] for tile in origin.get("neighbors", ()))


def short_of_new_fights(path, new_fights):
    """`path` up to, not into, the first tile where it would start a new fight."""
    for index, tile in enumerate(path):
        if tile in new_fights:
            return list(path[:index])
    return list(path)


def _strike_group(context, ai_country, tile, hostiles, routes, reserved, friendly_countries):
    """The fewest of `routes` that make a new fight on `tile` one we do not lose.

    "Not lost" is the bar tile_is_lost holds a fight by: the shared forecast
    does not have the enemy wipe us out within the horizon it will look at
    next turn (strike_forecast_turns). A fight the planner starts is therefore
    one the retreat check will not order abandoned next turn, unless the enemy
    reinforces it. Strongest units first, and no more than the tile can use
    (tile_depth). None when even that many would lose.
    """
    world_state = world_for(context)
    prov = world_state.id_to_province[tile]
    candidates = sorted((route for route in routes if id(route[0]) not in reserved),
                        key=lambda route: (-queries.calculate_unit_strength(route[0]), len(route[2]),
                                           str(route[1]["id"])))
    candidates = candidates[:ai_movement_paths.strike_depth(context, ai_country, tile)]
    allies = [unit for unit in prov.get("units", ())
              if unit.get("health", 0) > 0 and queries.get_unit_combat_owner(unit) in friendly_countries]
    for size in range(1, len(candidates) + 1):
        group = candidates[:size]
        outcome = combat_forecast.estimated_combat_outcome(
            [allies + [unit for unit, _, _ in group], hostiles], world_state.nation_data,
            province=prov, max_turns=ai_movement_paths.strike_forecast_turns())
        if outcome["winner_side"] != 1:
            return tuple(group)
    return None


def reserve_strike_orders(context, ai_country, units_info, ctx, reserved, ground_ids):
    """Starts new fights as concerted attacks, before the per-unit pass.

    The per-unit pass sent each unit alone at whichever adjacent enemy tile had
    the fewest attackers booked, so an army spread itself evenly along the
    front, and a unit went in whenever it alone survived the first exchange --
    a weaker bar than the one tile_is_lost then held the fight to, so a stack
    could charge a tile one turn and be ordered out of it the next.

    Here every new fight (_new_fights) is planned with every unit that could
    reach it this turn, and started only with a group the retreat check would
    keep there (_strike_group). The fights that need the fewest units go first,
    then productive factories and the land worth most at the peace table.
    The army masses on the fights it can win. Units left over join a
    fight already started, up to what its tile can use. Units that must hold
    their own tile (FrontGuard) stay, unless the fight engages what threatens it.

    `ctx["new_fights"]` tells the per-unit pass which tiles it must not start
    on its own. Patterned on reserve_land_supply_orders, whose
    commit_reserved_orders this shares.
    """
    world_state = world_for(context)
    fights = _new_fights(context, ai_country, ctx) if ctx["at_war"] else {}
    # A tile the player is leaving starts no fight. Only reserve_predicted_captures
    # enters it, so it also stays closed to the per-unit pass.
    vacated = ctx.get("predicted_vacated", set())
    fights = {tile: hostiles for tile, hostiles in fights.items() if tile not in vacated}
    ctx["new_fights"] = set(fights) | vacated
    if not fights:
        return
    supply = ctx.get("supply")
    friendly_countries = ctx["friendly_countries"]
    stops = set(ctx["enemy_targets"]) | set(ctx["expedition_targets"])
    allowed = set(ground_ids) | set(fights)
    protected = (ctx["peace_borders"] - ctx["war_borders"]) | (supply.critical if supply else set())

    available = defaultdict(int)
    for unit, origin in units_info:
        order = unit.get("order") or {}
        if not order.get("path") and order.get("type") not in ("CONVERT", "DISBAND"):
            available[origin["id"]] += 1

    routes = defaultdict(list)
    for unit, origin in units_info:
        if id(unit) in reserved:
            continue
        # Reach first: a few tiles of search, where _may_strike asks the supply
        # rules about every neighbour. Most of an army is nowhere near a fight.
        paths = queries.operational_paths(context, unit, origin, allowed, queries.unit_movement_speed(unit), stops)
        reachable = sorted(fights.keys() & paths.keys())
        if not reachable or not _may_strike(context, ai_country, unit, origin, ctx, reserved):
            continue
        for tile in reachable:
            path = paths[tile]
            if not path or (origin["id"] in protected and available.get(origin["id"], 0) <= 1):
                continue
            if supply is not None and not supply.improves_reinforcement(unit, world_state.id_to_province[tile]):
                continue
            routes[tile].append((unit, origin, path))

    front = ctx.get("front")

    def free_routes(tile):
        return [route for route in routes[tile] if front is None or id(route[0]) not in front.guards(route[1]["id"], {tile})]

    plans = {tile: _strike_group(context, ai_country, tile, fights[tile], free_routes(tile), reserved, friendly_countries)
             for tile in routes}
    factory_bonuses = ctx.get("factory_bonuses", {})
    # Under Predictive AI, a strike on a tile whose stack is about to attack us
    # pins that attack at home (queries.move_is_pinned), so those fights go first.
    attackers = {id(unit) for units in ctx.get("predicted_attacks", {}).values() for unit in units}
    pinning = {forecast.origin for forecast in ctx.get("predicted_hostile", ()) if id(forecast.unit) in attackers}
    started = {}
    while True:
        viable = [(tile not in pinning, len(group), -factory_bonuses.get(tile, 0),
                   -deal_mod.tile_value(world_state.id_to_province[tile]), str(tile), tile)
                  for tile, group in plans.items() if group]
        if not viable:
            break
        tile = min(viable)[-1]
        group = plans.pop(tile)
        if not ai_front_guard.commit_reserved_orders(context, ai_country, group, reserved, available, protected, supply, ctx):
            continue
        started[tile] = len(group)
        taken = {id(unit) for unit, _, _ in group}
        for other in list(plans):
            if any(id(unit) in taken for unit, _, _ in routes[other]):
                plans[other] = _strike_group(context, ai_country, other, fights[other], free_routes(other),
                                             reserved, friendly_countries)

    # Whoever could still reach a fight that is going ahead joins it, strongest
    # first, until its tile has a full front and relief.
    for tile, committed in sorted(started.items()):
        room = ai_movement_paths.strike_depth(context, ai_country, tile) - committed
        for route in sorted(free_routes(tile), key=lambda route: (-queries.calculate_unit_strength(route[0]),
                                                                  str(route[1]["id"]))):
            if room <= 0:
                break
            if id(route[0]) not in reserved and ai_front_guard.commit_reserved_orders(
                    context, ai_country, (route,), reserved, available, protected, supply, ctx):
                room -= 1


def _predicted_attacks(context, ai_country, hostile):
    """{tile: attackers}: this country's tiles that known player orders attack this turn.

    An attacking route stops at the first tile holding this country's units,
    where its fight starts. A withdrawal attacks nothing.
    """
    world_state = world_for(context)
    attacks = defaultdict(list)
    for forecast in hostile:
        if forecast.withdraws:
            continue
        for tile in forecast.steps:
            prov = world_state.id_to_province.get(tile)
            if prov and any(unit.get("health", 0) > 0 and queries.get_unit_combat_owner(unit) == ai_country
                            for unit in prov.get("units", ())):
                attacks[tile].append(forecast.fighting_unit)
                break
    return dict(attacks)


def _predicted_shelling(context, ai_country, hostile):
    """{id(unit): health after}: this country's units that known player bombardments hit this turn.

    Bombardment fires before anything moves, so these units fight whatever
    follows at that health. Forecast by the turn's own barrage rules
    (combat_processor.forecast_barrages).
    """
    world_state = world_for(context)
    barrages = defaultdict(lambda: defaultdict(list))
    for forecast in hostile:
        order = forecast.unit.get("order") or {}
        if (order.get("type") == "BOMBARD" and not forecast.removed
                and order.get("target_id") in world_state.id_to_province
                and combat_processor.barrage_can_fire(context, world_state.id_to_province[forecast.origin],
                                                      forecast.fighting_unit, order["target_id"])):
            barrages[order["target_id"]][forecast.unit["owner"]].append(forecast.fighting_unit)
    health = {}
    for tile, guns_by_owner in barrages.items():
        prov = world_state.id_to_province[tile]
        ours = {id(unit) for unit in prov.get("units", ()) if queries.get_unit_combat_owner(unit) == ai_country}
        after = combat_processor.forecast_barrages(prov, guns_by_owner, world_state.nation_data)
        health.update((key, value) for key, value in after.items() if key in ours)
    return health


def predicted_board(context, ai_country):
    """What the player orders this country knows in advance say about this turn (Predictive AI).

    predicted_hostile   the known orders of units at war with this country
    predicted_attacks   this country's tiles they attack (_predicted_attacks)
    predicted_occupied  every tile those hostiles end on or pass through
    predicted_health    this country's units after known bombardments (_predicted_shelling)
    hostile_positions   where each hostile this country knows of ends this turn (ai_movement_paths.hostile_positions)

    When the rule is off or no order is known, the predicted entries are empty
    and every visible hostile stays where it is.
    """
    world = ai_world.for_screen(context)
    nation_data = world_for(context).nation_data
    hostile = [forecast for forecast in world.predicted_orders(ai_country)
               if queries.are_at_war(ai_country, queries.get_unit_combat_owner(forecast.unit), nation_data)]
    positions = ai_movement_paths.hostile_positions(context, ai_country, hostile)
    if not hostile:
        return {"predicted_hostile": [], "predicted_attacks": {}, "hostile_positions": positions,
                "predicted_occupied": frozenset(), "predicted_health": {}}
    return {
        "predicted_hostile": hostile,
        "predicted_attacks": _predicted_attacks(context, ai_country, hostile),
        "hostile_positions": positions,
        "predicted_occupied": frozenset({end for _, end in positions}
                                        | {step for forecast in hostile for step in forecast.steps}),
        "predicted_health": _predicted_shelling(context, ai_country, hostile),
    }


def _predicted_vacated_tiles(context, ai_country, ctx, hostile):
    """Enemy tiles that player orders known to this country leave empty this turn.

    Every visible hostile on the tile withdraws, which an arriving unit cannot
    pin (queries.move_is_pinned), or is disbanded before anything moves, and
    no hostile route this turn enters it.
    An advance out of the tile is pinned by our arrival, so it leaves nothing.
    """
    world_state = world_for(context)
    leaving = defaultdict(set)
    entering = set()
    for forecast in hostile:
        entering.update(forecast.steps)
        if (forecast.steps and forecast.withdraws) or forecast.removed:
            leaving[forecast.origin].add(id(forecast.unit))
    vacated = set()
    for tile in set(ctx["enemy_targets"]) | set(ctx["expedition_targets"]):
        if tile in entering or tile in ctx["active_battles"] or tile in ctx["lost_battles"]:
            continue
        prov = world_state.id_to_province.get(tile)
        hostiles = ai_world.for_screen(context).visible_hostile_units(ai_country, prov) if prov else []
        if hostiles and all(id(unit) in leaving[tile] for unit in hostiles):
            vacated.add(tile)
    return vacated


def _next_turn_reach(context, tile, positions):
    """The hostiles in `positions` that could step onto `tile` next turn.

    Adjacency alone, ignoring terrain and access, so this overstates the
    danger rather than missing any of it.
    """
    radius = max((queries.unit_movement_speed(unit) for unit, _ in positions), default=0)
    distance = ai_movement_paths.tiles_within(context, tile, radius)
    return [unit for unit, end in positions
            if end in distance and distance[end] <= queries.unit_movement_speed(unit)]


def _capture_has_sure_escape(context, ai_country, tile, positions, occupied, friendly_countries):
    """Whether a friendly tile next to `tile` stays out of every known hostile's reach next turn.

    A predictive AI reads next turn's orders too, so a unit with such a tile
    can always withdraw before a trap closes. A tile with unseen ground within
    a hostile's reach of it does not count: hidden units could be waiting there.
    """
    world_state = world_for(context)
    visible = ai_world.for_screen(context).visible_provinces(ai_country)
    radius = max((queries.unit_movement_speed(unit) for unit, _ in positions), default=1)
    for exit_tile in world_state.id_to_province[tile].get("neighbors", ()):
        prov = world_state.id_to_province.get(exit_tile)
        if (prov is None or queries.is_water_province(prov) or exit_tile in occupied
                or prov.get("owner") not in friendly_countries):
            continue
        if visible is not None and not visible.issuperset(ai_movement_paths.tiles_within(context, exit_tile, radius)):
            continue
        if not _next_turn_reach(context, exit_tile, positions):
            return True
    return False


def _capture_group(context, ai_country, tile, routes, reserved, threats, sure_escape):
    """The fewest of `routes` that may take `tile`, or None.

    One unit when nothing can reach the tile next turn or it has a sure
    escape. Otherwise the fewest that the shared forecast does not have
    wiped out by `threats` within the horizon a new fight must hold
    (strike_forecast_turns), strongest first, as _strike_group picks.
    """
    world_state = world_for(context)
    prov = world_state.id_to_province[tile]
    candidates = sorted((route for route in routes if id(route[0]) not in reserved),
                        key=lambda route: (-queries.calculate_unit_strength(route[0]), len(route[2]),
                                           str(route[1]["id"])))
    candidates = candidates[:ai_movement_paths.strike_depth(context, ai_country, tile)]
    if not candidates:
        return None
    if not threats or sure_escape:
        return tuple(candidates[:1])
    for size in range(1, len(candidates) + 1):
        group = candidates[:size]
        outcome = combat_forecast.estimated_combat_outcome(
            [[unit for unit, _, _ in group], threats], world_state.nation_data,
            province=prov, max_turns=ai_movement_paths.strike_forecast_turns())
        if outcome["winner_side"] != 1:
            return tuple(group)
    return None


def reserve_predicted_captures(context, ai_country, units_info, ctx, reserved, ground_ids):
    """Takes enemy tiles the player is leaving this turn, when that is safe (Predictive AI).

    The player orders this country knows (AIWorld.predicted_orders) say which
    occupied enemy tiles will be empty when the turn's movement ends
    (_predicted_vacated_tiles). Units step in as the player's units step out.
    Each capture is judged on the board as it will stand after this turn
    (_safe_capture_group), so a retreat cannot bait a unit into a trap.

    Runs ahead of reserve_strike_orders, which then treats these tiles as no
    fight, and like it commits through commit_reserved_orders.
    """
    world_state = world_for(context)
    hostile = ctx["predicted_hostile"]
    vacated = _predicted_vacated_tiles(context, ai_country, ctx, hostile) if hostile and ctx["at_war"] else set()
    ctx["predicted_vacated"] = vacated
    if not vacated:
        return
    routes, available, protected = _predicted_routes(context, ai_country, units_info, ctx, reserved,
                                                     dict.fromkeys(vacated, 0), set(ground_ids) | vacated)
    factory_bonuses = ctx.get("factory_bonuses", {})
    for tile in sorted(routes, key=lambda tile: (-factory_bonuses.get(tile, 0),
                                                 -deal_mod.tile_value(world_state.id_to_province[tile]), str(tile))):
        group = _safe_capture_group(context, ai_country, tile, routes[tile], reserved, ctx)
        if group is not None:
            ai_front_guard.commit_reserved_orders(context, ai_country, group, reserved, available, protected, ctx.get("supply"), ctx)


def _predicted_routes(context, ai_country, units_info, ctx, reserved, earliest, allowed):
    """(routes, available, protected) for moving free units onto the tiles in `earliest`.

    `earliest` maps each destination to the first movement step a unit may
    arrive there; a route arriving sooner is dropped. Units qualify as they do
    for a strike (_may_strike), and a lone guard keeps its protected tile, as
    in reserve_strike_orders.
    """
    supply = ctx.get("supply")
    stops = set(ctx["enemy_targets"]) | set(ctx["expedition_targets"])
    protected = (ctx["peace_borders"] - ctx["war_borders"]) | (supply.critical if supply else set())
    available = defaultdict(int)
    for unit, origin in units_info:
        order = unit.get("order") or {}
        if not order.get("path") and order.get("type") not in ("CONVERT", "DISBAND"):
            available[origin["id"]] += 1

    routes = defaultdict(list)
    for unit, origin in units_info:
        if id(unit) in reserved:
            continue
        paths = queries.operational_paths(context, unit, origin, allowed, queries.unit_movement_speed(unit), stops)
        reachable = sorted(earliest.keys() & paths.keys())
        if not reachable or not _may_strike(context, ai_country, unit, origin, ctx, reserved):
            continue
        for tile in reachable:
            path = paths[tile]
            if (path and len(path) - 1 >= earliest[tile]
                    and not (origin["id"] in protected and available.get(origin["id"], 0) <= 1)):
                routes[tile].append((unit, origin, path))
    return routes, available, protected


def _safe_capture_group(context, ai_country, tile, routes, reserved, ctx):
    """The group that may take empty `tile` this turn without being trapped, or None.

    The Predictive AI checks, on the board as known player orders leave it:

      1. Supply: full supply on the tile, with the player's units standing
         where their orders take them.
      2. Hold, or 3. sure escape: the group survives everything that could
         reach the tile next turn (_next_turn_reach), or it has a friendly exit
         no known hostile can reach next turn (_capture_has_sure_escape).
      4. Fog: an exit near unseen ground is not a sure escape.
    """
    positions = ctx["hostile_positions"]
    occupied = ctx["predicted_occupied"]
    threats = _next_turn_reach(context, tile, positions)
    sure_escape = _capture_has_sure_escape(context, ai_country, tile, positions, occupied, ctx["friendly_countries"])
    group = _capture_group(context, ai_country, tile, routes, reserved, threats, sure_escape)
    supply = ctx.get("supply")
    if group is None or supply is None:
        return group
    statuses = supply.known.land_supply_after_capture(
        ai_country, {tile: ai_country}, [(tile, unit) for unit, _, _ in group], block=occupied - {tile})
    if not all(status is not None and status.readiness >= 1 for status in statuses):
        return None
    return group


def _predicted_advances(context, hostile):
    """Known player land units that advance this turn, as forecasts."""
    return [forecast for forecast in hostile
            if forecast.steps and not forecast.withdraws
            and not queries.is_naval_unit(forecast.unit.get("type", ""), context=context)
            and not queries.is_air_unit(forecast.unit, context=context)]


def _tiles_behind_advances(advances):
    """{tile: first step a unit may arrive without pinning the advance} for tiles advances leave.

    An advance leaves its start at step 0 and each tile it passes at the step
    after it arrived. A unit arriving at or before that step meets the advance
    there and pins it (queries.move_is_pinned); one step later it is behind it.
    """
    behind = {}
    for forecast in advances:
        for leave, tile in enumerate((forecast.origin, *forecast.steps[:-1])):
            behind[tile] = max(behind.get(tile, 0), leave + 1)
    return behind


def _encirclement_losses(context, ctx, advances, tiles):
    """{tile: projected supply loss} that holding each tile inflicts on the advances.

    Measured where the advances end this turn, with the land they take on the
    way, through land_supply_after_capture: what each advancing unit's health
    is worth in lost readiness when the tile is blocked, against when it is not.
    """
    world_state = world_for(context)
    known = ctx["supply"].known
    by_country = defaultdict(list)
    for forecast in advances:
        by_country[forecast.unit["owner"]].append(forecast)
    losses = defaultdict(float)
    for country, forecasts in sorted(by_country.items()):
        arrivals = [(forecast.end, forecast.unit) for forecast in forecasts]
        captures = {step: country for forecast in forecasts for step in forecast.steps
                    if world_state.id_to_province[step].get("owner") != country
                    and not queries.is_water_province(world_state.id_to_province[step])}
        before = known.land_supply_after_capture(country, captures, arrivals)
        for tile in tiles:
            reopened = {step: owner for step, owner in captures.items() if step != tile}
            after = known.land_supply_after_capture(country, reopened, arrivals, block=(tile,))
            for (_, unit), was, now in zip(arrivals, before, after):
                if was is not None and now is not None and now.readiness < was.readiness:
                    losses[tile] += unit["health"] * (was.readiness - now.readiness)
    return losses


def reserve_predicted_encirclements(context, ai_country, units_info, ctx, reserved, ground_ids):
    """Cuts off player advances a predictive AI knows of, from behind or beside them.

    Candidates are the tiles an advance leaves behind it (_tiles_behind_advances),
    reached only after the advance has gone, and the empty player land next to
    where an advance ends. A tile is taken when holding it costs the advances
    supply where they end (_encirclement_losses), the biggest cut first, and the
    group passes the Predictive AI safety checks (_safe_capture_group).
    """
    world_state = world_for(context)
    advances = _predicted_advances(context, ctx["predicted_hostile"])
    if not advances or not ctx["at_war"] or ctx.get("supply") is None:
        return
    ends = {end for _, end in ctx["hostile_positions"]}
    nation_data = world_state.nation_data
    earliest = {tile: step for tile, step in _tiles_behind_advances(advances).items() if tile not in ends}
    for forecast in advances:
        for tile in world_state.id_to_province[forecast.end].get("neighbors", ()):
            prov = world_state.id_to_province.get(tile)
            if (prov is not None and tile not in ctx["predicted_occupied"] and tile not in earliest
                    and not queries.is_water_province(prov)
                    and queries.are_at_war(ai_country, prov.get("owner"), nation_data)):
                earliest[tile] = 0
    for tile in ctx.get("predicted_vacated", ()):
        earliest.pop(tile, None)
    if not earliest:
        return
    allowed = (set(ground_ids) - ctx["predicted_occupied"]) | earliest.keys()
    routes, available, protected = _predicted_routes(context, ai_country, units_info, ctx, reserved, earliest, allowed)
    losses = _encirclement_losses(context, ctx, advances, routes.keys())
    for tile in sorted((tile for tile in routes if losses.get(tile, 0) > 0), key=lambda tile: (-losses[tile], str(tile))):
        group = _safe_capture_group(context, ai_country, tile, routes[tile], reserved, ctx)
        if group is not None:
            ai_front_guard.commit_reserved_orders(context, ai_country, group, reserved, available, protected, ctx["supply"], ctx)
