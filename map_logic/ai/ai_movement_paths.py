"""Path search, tile checks, and order helpers that every part of the AI movement plan uses."""

from data.state_access import world_for
import heapq
import data.constants as c
from map_logic.ai import ai_tuning, ai_world
from data import queries
from map_logic.actions import unit_actions
from map_logic.system32 import combat_rules


def is_wounded(unit):
    """Hurt badly enough to be sent to repair rather than into a fight."""
    return queries.unit_health_fraction(unit) < ai_tuning.AI_REPAIR_HEALTH_FRACTION


def is_combat_ship(unit_type, *, context):
    return queries.is_warship(unit_type, context=context)


def is_guest(ai_name, unit):
    """Whether this unit is another country's volunteer in `ai_name`'s army."""
    return unit.get("volunteer_host") == ai_name


def give_order(context, ai_name, prov, unit, order):
    """Issue an order that costs nothing through the shared order owner.

    A volunteer in its host's plan still takes its orders from its donor.
    """
    commander = queries.unit_command_country(unit, world_for(context).nation_data) if is_guest(ai_name, unit) else ai_name
    unit_actions.apply_action(context, commander, prov, unit, order, authority="ai")


def order_move(context, ai_name, prov, unit, path):
    """Issue a MOVE through the shared order owner. False if the rules refuse it.

    Every AI move goes through unit_actions, which checks each step with
    queries.can_unit_move_step. A refusal is an expected planning outcome --
    a pending war target that is not yet enemy land, for example -- so the
    caller tries something else instead of the turn failing.
    """
    try:
        give_order(context, ai_name, prov, unit, {"type": "MOVE", "path": list(path)})
    except ValueError:
        return False
    return True


def at_health(units, health):
    """`units`, with a copy at its expected health for each one `health` ({id(unit): health}) lists."""
    return [dict(unit, health=health[id(unit)]) if id(unit) in health else unit for unit in units]


def tile_depth(capacity, tile):
    """How many units `tile` can actually use: a front rank, and its relief.

    Under the lane model a tile's front slots depend on how many ways the fight
    there splits, so this is looked up per tile rather than read off a single
    constant -- `capacity` holds combat_rules.nation_front_capacity's answer for
    the nation doing the planning. A tile nobody measured (a quiet border, an
    empty target) falls back to a typical one-enemy lane, which is the fight
    that would open there if one started.

    The relief rank is counted because a body behind the front is not wasted the
    way it would be if it were surplus: it rotates in as the units ahead of it
    die. Bodies past that are the wasted ones, and under lanes they are wasted
    completely -- they absorb nothing at all while they wait.
    """
    slots = capacity.get(tile) if capacity else None
    if not slots:
        slots = queries.typical_lane_slots()
    return max(1.0, slots * c.AI_RESERVE_DEPTH)


def tile_pressure(assignments, stacks, tile, capacity=None, factory_bonus=0):
    """How reluctant we are to send one more unit to `tile`.

    A tile holding a full front rank and a full relief rank has nothing to gain
    from the next body, however much the weights want it there, so it sorts
    behind every tile with room and the existing weighted count decides among
    the rest exactly as before.

    This is the only thing in this file that reads combat width. Everything
    else the AI does already scaled with it -- what to buy, what a unit is
    worth, how strong a border is -- while movement spread units evenly across
    targets and never asked how many could fight once they arrived. Lower the
    width and it kept piling five onto a tile where three did nothing; raise it
    and it kept trickling one at a time and never massed anywhere.

    `stacks` is a true unit count, kept apart from `assignments` because that
    one carries preference weights (a battle pulls at -20, a quiet border pushes
    at +50) and so cannot answer "is this tile full?" on its own.
    """
    return (1 if stacks.get(tile, 0) >= tile_depth(capacity, tile) else 0,
            assignments.get(tile, 0) - factory_bonus)


# Bound retained candidate paths per nation. The cache is discarded before
# another nation plans (and always before units move or diplomacy resolves).
_PATH_SEARCH_CACHE_LIMIT = 128


def _legal_steps(context, unit, is_ship, allow_embark, water_ids, neighbor_ids, entry_cache):
    """The remembered steps by tile, and how to find them: ((neighbor, whether it is water), ...) from one tile.

    Units with the same owner and the same kind of movement may take the same
    steps, so `entry_cache` keeps them for one nation's order pass. Aircraft,
    transports, and units that recover from an air drop have their own rules.
    """
    world = world_for(context)
    provinces = world.id_to_province
    unit_type = unit.get("type", "")
    convoy = unit_type.startswith("Convoy")
    own_rule = (queries.is_air_unit(unit, context=context) or queries.is_air_transport(unit, context=context)
                or queries.unit_is_air_drop_recovering(unit))
    if entry_cache is None or own_rule:
        entry_cache = {}
    rule = unit.get("owner"), queries.get_unit_combat_owner(unit), convoy, queries.is_naval_unit(unit_type, context=context)
    # Ground units and warships may enter a tile or not, whichever neighbor they come from.
    entries = None if convoy or own_rule else entry_cache.setdefault(rule, {})
    can_step = queries.unit_move_step_check(unit, world.nation_data, context=context)
    # A land force can plan a sea crossing before it has a conversion order.
    # Test those edges as a convoy. The order service still validates conversion
    # at the coast, and normal land movement stops before embarkation.
    if allow_embark:
        embarked = unit.copy()
        queries.load_transport(embarked, "Convoy", context=context)
        can_sail = queries.unit_move_step_check(embarked, world.nation_data, context=context)

    def is_legal(current, tile, crosses_water):
        if is_ship and not crosses_water:
            return False  # The AI routes ships between ports through water.
        if allow_embark and crosses_water:
            return (current["id"] in water_ids or current.get("is_coastal", False)) and can_sail(current, provinces[tile])
        if entries is None:
            return can_step(current, provinces[tile])
        if tile not in entries:
            entries[tile] = can_step(current, provinces[tile])
        return entries[tile]

    def find(tile):
        on_water = tile in water_ids
        return tuple((near, near in water_ids) for near in neighbor_ids.get(tile, ())
                     if is_legal(provinces[tile], near, on_water or near in water_ids))

    return entry_cache.setdefault((*rule, is_ship, allow_embark), {}), find


def search_target_paths(context, unit, start_id, target_ids, allowed_prov_ids,
                        is_ship, allow_embark, speed, water_ids, neighbor_ids, entry_cache=None):
    """Discover candidate paths without consulting changing assignments."""
    steps, find_steps = _legal_steps(context, unit, is_ship, allow_embark, water_ids, neighbor_ids, entry_cache)
    # Partial paths are cons cells -- (tile_id, cell_it_came_from) -- rather than
    # lists. Extending one is a single tuple instead of copying the whole path,
    # and branches share their common prefix, which matters because this search
    # queues hundreds of thousands of candidates per turn.
    queue = [(0.0, 0, start_id, (start_id, None))]
    visited = {start_id: 0.0}
    reached = {}
    valid_paths = []
    found_cost = -1.0
    counter = 1

    # Costs and the depth limit only depend on the unit, so resolve them once.
    land_step = 1.0 if is_ship else 1.0 / speed
    sea_step = 1.0 * ai_tuning.AI_SEA_PATH_PENALTY_MULTIPLIER
    # DEPTH OF 10 SO AI CAN SEE FAR (Scaled by speed)
    depth_slack = 10.0 / speed

    # If already on a target, staying is evaluated as a valid option
    if start_id in target_ids:
        valid_paths.append((0.0, (start_id, None)))
        reached[start_id] = found_cost = 0.0

    while queue:
        current_cost, _, curr, path = heapq.heappop(queue)

        # Allow search a few tiles deeper than the first found target
        # so it can accurately discover empty borders further down the line.
        if found_cost != -1.0 and current_cost > found_cost + depth_slack:
            break

        if curr not in steps:
            steps[curr] = find_steps(curr)
        for n_id, dest_is_water in steps[curr]:
            allowed = n_id in allowed_prov_ids
            if not allowed and n_id not in target_ids:
                continue
            # Land unit over water (Convoy) pays the sea penalty; everything else
            # pays its own per-tile rate.
            new_cost = current_cost + (sea_step if (dest_is_water and not is_ship) else land_step)

            # Only a cheaper route can replace the first one to the same target.
            if n_id in target_ids and (n_id not in reached or new_cost < reached[n_id]):
                reached[n_id] = new_cost
                valid_paths.append((new_cost, (n_id, path)))
                if found_cost == -1.0:
                    found_cost = new_cost

            if allowed and (n_id not in visited or new_cost < visited[n_id]):
                visited[n_id] = new_cost
                heapq.heappush(queue, (new_cost, counter, n_id, (n_id, path)))
                counter += 1

    return tuple(valid_paths)


def bfs_nearest_target(context, unit, start_id, target_ids, allowed_prov_ids, target_assignments, *,
                       allow_embark=False, water_ids, neighbor_ids, target_stacks=None,
                       target_capacity=None, path_cache=None, entry_cache=None, factory_bonuses=None):
    """Use weighted paths to reach the target with the most room for another unit."""
    if queries.unit_is_air_drop_recovering(unit):
        return []
    if target_stacks is None:
        target_stacks = {}
    if target_capacity is None:
        target_capacity = {}
    speed = max(1.0, float(queries.unit_movement_speed(unit)))
    unit_type = unit.get("type", "")
    is_ship = is_combat_ship(unit_type, context=context)

    # Both caches are scoped to one nation's order pass, where graph, entry
    # permissions and waters are fixed. The complete target set matters: it
    # determines both which paths exist and where the depth cutoff starts.
    key = (start_id, frozenset(target_ids), unit_type, queries.get_base_unit_type(unit),
           queries.get_unit_combat_owner(unit), speed, allow_embark)
    valid_paths = path_cache.get(key) if path_cache is not None else None
    if valid_paths is None:
        valid_paths = search_target_paths(
            context, unit, start_id, target_ids, allowed_prov_ids,
            is_ship, allow_embark, speed, water_ids, neighbor_ids, entry_cache)
        if path_cache is not None:
            if len(path_cache) >= _PATH_SEARCH_CACHE_LIMIT:
                path_cache.clear()
            path_cache[key] = valid_paths

    # Pick the path pointing to the target with the LEAST assignments, tie-breaking by cost.
    if valid_paths:
        # A cell's head is the tile the path ends on.
        bonuses = factory_bonuses or {}
        best_cell = min(valid_paths,
                        key=lambda p: tile_pressure(target_assignments, target_stacks, p[1][0],
                                                    target_capacity, bonuses.get(p[1][0], 0)) + (p[0],))[1]

        # If the best path is just staying where we are, return an empty array so we don't move
        if best_cell[0] == start_id:
            return []

        # Unwind the cons chain, which runs destination-first.
        best_path = []
        while best_cell is not None:
            best_path.append(best_cell[0])
            best_cell = best_cell[1]
        best_path.reverse()

        return best_path[1:]

    return []


# ============================================================================ #
#                   _generate_unit_orders PHASE HELPERS                        #
# ============================================================================ #
# One nation's order pass runs a fixed pipeline: figure out who it's fighting
# and where its borders/targets/dangers are, tally how many units are already
# assigned to each one, then walk its units assigning orders against those
# tallies. Each phase reads/writes a shared `ctx` dict rather than a long
# parameter list, since the phases were originally one function's locals and
# the next phase often needs several of the previous one's results at once.

def build_shared_pathing_caches(context):
    """Water-tile lookup and neighbour index: identical for every nation this
    pass, so built once rather than per-nation."""
    world = ai_world.for_screen(context)
    # AIWorld builds these structural indexes once for the whole AI phase.
    # Keep returning the same three values so the pathing helpers remain
    # usable by isolated tests and older callers.
    allowed_prov_ids_cache = set(world.water_ids)
    water_ids = world.water_ids
    neighbor_ids = world.neighbor_ids
    return allowed_prov_ids_cache, water_ids, neighbor_ids


def can_replan_unit(context, unit):
    order = unit.get("order")
    return (not queries.is_tactical_player_unit(context, unit)
            and not (isinstance(order, dict) and order.get("type") in c.MULTI_TURN_ORDER_TYPES))


def compute_unsafe_waters(context, ai_name):
    """Pre-calculates areas heavily patrolled by enemies so Convoys and weak
    ships don't suicide into them."""
    world_state = world_for(context)
    unsafe_waters = {}
    world = ai_world.for_screen(context)
    for p in world.water_provinces:
        # Hidden enemy submarines don't make a water tile read as patrolled --
        # an AI that routed convoys around them would be reacting to a fleet
        # it has no way of knowing is there.
        visible_units = queries.filter_visible_units(p.get("units", []), ai_name, p, world_state.nation_data)
        enemy_str = sum(u.get("attack", c.DEFAULT_UNIT_ATK) + u.get("defense", 0) for u in visible_units
                        if queries.are_at_war(ai_name, u.get("owner"), world_state.nation_data)
                        and queries.is_naval_unit(u.get("type", ""), context=context))
        if enemy_str > 0:
            unsafe_waters[p["id"]] = enemy_str
    # Predictive AI: a fleet whose order is known also patrols every water
    # tile its route enters this turn.
    for forecast in ai_world.for_screen(context).predicted_order_index(ai_name).values():
        ship = forecast.fighting_unit
        if (forecast.removed or not queries.are_at_war(ai_name, ship.get("owner"), world_state.nation_data)
                or not queries.is_naval_unit(ship.get("type", ""), context=context)):
            continue
        for tile in forecast.steps:
            prov = world_state.id_to_province.get(tile)
            if prov is not None and queries.is_water_province(prov):
                unsafe_waters[tile] = (unsafe_waters.get(tile, 0)
                                       + ship.get("attack", c.DEFAULT_UNIT_ATK) + ship.get("defense", 0))
    return unsafe_waters


def threatened_coasts(context, ai_name, prov_ids, enemies):
    """Map landing sites to their approaches and distance from known threats."""
    world_state = world_for(context)
    world = ai_world.for_screen(context)
    if not enemies or not prov_ids:
        return {}
    enemies = set(enemies)
    visible = world.visible_provinces(ai_name)
    approaches = {tile for tile in world.water_ids
                  if any(world_state.id_to_province[near].get("owner") in enemies
                         for near in world.neighbor_ids.get(tile, ()) if near not in world.water_ids)
                  or ((visible is None or tile in visible)
                      and any(unit.get("type", "").startswith("Convoy")
                              for unit in queries.visible_hostile_units(context, ai_name, world_state.id_to_province[tile])))}
    distances = dict(queries.tiles_in_reach(approaches, world.neighbor_ids.get, c.AI_NEARBY_SEA_TILES - 1, world.water_ids.__contains__))
    return {beach: entries for beach in prov_ids
            if (entries := {tile: distances[tile] for tile in world.neighbor_ids.get(beach, ()) if tile in distances})}


def holds_land(context, unit):
    """Whether `unit` fights on land: no convoy, warship or aircraft."""
    u_type = unit.get("type", "")
    return not (u_type.startswith("Convoy") or queries.is_naval_unit(u_type, context=context) or queries.is_air_unit(unit, context=context))


def strike_depth(context, ai_name, tile):
    """How many units a new fight on `tile` can use: a front rank and its relief."""
    world_state = world_for(context)
    prov = world_state.id_to_province[tile]
    capacity = {tile: combat_rules.nation_front_capacity(ai_name, prov, world_state.nation_data)}
    return int(tile_depth(capacity, tile))


def strike_forecast_turns():
    """How many exchanges ahead a new fight must hold: the retreat horizon, plus one.

    The attack's first exchange is fought in the turn it is ordered, and the
    next turn's tile_is_lost looks AI_RETREAT_FORECAST_TURNS further on from
    there. Holding only that many from the start let a fight lost on the
    exchange after pass here and be abandoned a turn later.
    """
    return ai_tuning.AI_RETREAT_FORECAST_TURNS + 1


def hostile_positions(context, ai_name, hostile):
    """[(unit, tile)]: where each hostile this nation knows of stands when this turn's movement ends.

    A unit whose order is known ends where the order takes it, as it will
    fight (repaired, upgraded), and is gone if it disbands. Any other visible
    hostile is taken to stay where it is.
    """
    world_state = world_for(context)
    world = ai_world.for_screen(context)
    known = {id(forecast.unit) for forecast in hostile}
    positions = [(forecast.fighting_unit, forecast.end) for forecast in hostile if not forecast.removed]
    # Read the enemies once, because this visits every unit on the map.
    enemies = set(queries.get_enemies(ai_name, world_state.nation_data))
    for units in world.units_by_owner.values() if enemies else ():
        for unit, prov in units:
            if (queries.get_unit_combat_owner(unit) in enemies and id(unit) not in known and unit.get("health", 0) > 0
                    and queries.is_unit_visible_to(unit, ai_name, prov, world_state.nation_data)):
                positions.append((unit, prov["id"]))
    return positions


def tiles_within(context, start, radius, allowed=None):
    """{tile: steps} for tiles within `radius` map steps of `start`, by adjacency alone or through `allowed` tiles only."""
    world = ai_world.for_screen(context)
    return dict(queries.tiles_in_reach([start], world.neighbor_ids.get, radius,
                                       None if allowed is None else allowed.__contains__))


def bombardment_target(context, ai_name, prov, bomb_range):
    """The in-range tile whose enemy stack is worth shelling most, or None."""
    world_state = world_for(context)
    best_id, best_value = None, 0.0
    in_range = queries.get_bombardment_targets(prov, world_state.id_to_province, bomb_range)

    for target_id in sorted(in_range):
        target = world_state.id_to_province.get(target_id)
        if not target:
            continue
        visible_units = queries.filter_visible_units(target.get("units", ()), ai_name, target, world_state.nation_data)
        value = sum(queries.calculate_unit_strength(u) for u in visible_units
                    if queries.are_at_war(ai_name, u.get("owner"), world_state.nation_data))
        if value > best_value:
            best_id, best_value = target_id, value

    return best_id


def extend_fast_unit_path(context, unit, first_step, start_id, is_convoy, unsafe_waters, pressure, can_push_into):
    """Further steps for a unit faster than one tile, after its first step.

    Each step must pass queries.can_unit_move_step, the same rule the order
    owner applies, as well as the caller's `can_push_into` owner test. Returns
    the extra steps only; the caller issues the whole path and claims its end.
    """
    world_state = world_for(context)
    speed = queries.unit_movement_speed(unit)
    steps = []
    if speed <= 1:
        return steps
    curr_node = first_step
    for _ in range(speed - 1):
        curr_prov_data = world_state.id_to_province.get(curr_node)
        if not curr_prov_data: break

        next_options = []
        for n_id in curr_prov_data.get("neighbors", []):
            n_prov = world_state.id_to_province.get(n_id)
            if not n_prov: continue

            # Prevent backtracking
            if n_id == first_step or n_id in steps or n_id == start_id:
                continue

            # Obey movement rules using constants
            if is_convoy:
                if not queries.can_convoy_enter(curr_prov_data, n_prov) or n_id in unsafe_waters:
                    continue
            else:
                if queries.is_water_province(n_prov):
                    continue
            if not queries.can_unit_move_step(unit, curr_prov_data, n_prov,
                                              world_state.nation_data, context=context):
                continue

            # Check if it's a valid tile to push into
            if can_push_into(n_prov.get("owner", "Unclaimed")):
                next_options.append(n_id)

        if next_options:
            # Pick the adjacent tile with the least attackers to spread the advance
            next_step = min(next_options, key=pressure)
            steps.append(next_step)
            curr_node = next_step
        else:
            # Reached a dead end (e.g. hit an ocean or a claimed or friendly border)
            break
    return steps
