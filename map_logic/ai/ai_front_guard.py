"""Holding the front: guards that stay in place, and their share of the land supply."""

from data.state_access import world_for
from collections import defaultdict
from itertools import combinations, product
import data.constants as c
from map_logic.ai import ai_movement_paths, ai_retreat, ai_tuning, ai_world
from data import queries
from map_logic.diplomacy import deal as deal_mod
from map_logic.system32 import combat_forecast, combat_rules


class FrontGuard:
    """Which of a country's units must stay to hold its land against visible enemies.

    A front tile is land this country owns next to enemy land, with no fight on
    it: tile_is_lost and the battle pull own the tiles that have one. Each
    visible enemy land unit that can reach the front next turn threatens one
    tile, the nearest, so a unit that could go to several is not counted
    several times. A threatened tile keeps the units the shared forecast needs
    to hold it (guards). Every other unit there is free to attack.

    An enemy stack under attack cannot advance (queries.move_is_pinned), so
    once commit_reserved_orders starts a fight on its tile (`engaged`), it
    threatens nothing. A strong army can therefore still attack with everything.

    A tile the strongest units this country has could not hold is not worth a
    stand (_can_be_held): it keeps no guards and draws none. A tile the units
    really near it could not hold is given up (fall_back), and the land behind
    it becomes the front. Units at sea count for both where their convoy can
    land in time (Crossings.arrivals).

    The planners that weigh their own losses (supply cuts, and the captures and
    encirclements of Predictive AI) may use any unit.

    Enemy units this country cannot see do not count.
    """

    def __init__(self, context, ai_country, units_info, ctx, land_ids):
        self.context = context
        self.ai_country = ai_country
        self.closed = ctx["active_battles"] | set(ctx["lost_battles"])
        self.tiles = ctx["war_borders"] - self.closed
        self.engaged = set(ctx["active_battles"])
        self.friendly_countries = ctx["friendly_countries"]
        self.earlier = ctx.get("earlier")
        self.stationed = defaultdict(list)
        self.threats = defaultdict(list)
        self.given_up = set()
        self.last_land = set()
        self.near = None
        self._guards = {}
        self._holdable = {}
        self._reach = {}
        self._land_ids = land_ids
        self._hostiles = [(unit, end) for unit, end in ctx["hostile_positions"] if ai_movement_paths.holds_land(context, unit)]
        army = [(unit, prov) for unit, prov in units_info if ai_movement_paths.holds_land(context, unit)]
        self.strongest = [unit for unit, _ in army if not ai_movement_paths.is_wounded(unit)]
        for unit, prov in army:
            self.stationed[prov["id"]].append(unit)
        if self.tiles:
            self._find_threats()
        convoys = [(unit, prov["id"]) for unit, prov in units_info if self.threats and unit.get("type", "").startswith("Convoy")]
        self.landing = [(ctx["crossings"].ashore(unit), tiles) for unit, start in convoys
                        if (tiles := ctx["crossings"].arrivals(unit, start, self.threats))]
        self.strongest += [unit for unit, _ in self.landing if not ai_movement_paths.is_wounded(unit)]
        self.strongest.sort(key=queries.calculate_unit_strength, reverse=True)

    def _free(self, unit, tile):
        """Whether `unit` can leave `tile`: no fight holds it there."""
        world_state = world_for(self.context)
        return tile not in self.engaged and not queries.is_country_in_combat_here(
            queries.get_unit_combat_owner(unit), world_state.id_to_province[tile], world_state.nation_data)

    def _find_threats(self):
        for unit, end in self._hostiles:
            if self._free(unit, end):
                self._add_threat(unit, end, end)

    def _add_threat(self, unit, end, start):
        """Counts `unit`, now on `end`, against the front tile nearest to `start` that it could reach from there in a turn."""
        speed = queries.unit_movement_speed(unit)
        key = (start, unit.get("type"), queries.get_unit_combat_owner(unit), speed)
        if key not in self._reach:
            paths = queries.operational_paths(self.context, unit, world_for(self.context).id_to_province[start], self._land_ids, speed, self.tiles)
            self._reach[key] = {tile: len(paths[tile]) for tile in self.tiles & paths.keys()}
        reach = self._reach[key]
        if reach:
            tile = min(reach, key=lambda tile: (reach[tile], len(self.threats[tile]), str(tile)))
            self.threats[tile].append((unit, end))

    def threats_to(self, tile, engaging=frozenset()):
        """The enemy units that threaten `tile` if fights also start on `engaging`."""
        return [unit for unit, end in self.threats.get(tile, ()) if end not in self.engaged and end not in engaging]

    def staying(self, tile):
        """This country's units on `tile` with no order that takes them off it, and those that fall back to it."""
        orders = ((unit, unit.get("order") or {}) for unit in self.stationed.get(tile, ()))
        return [unit for unit, order in orders
                if (order.get("path") or [tile])[-1] == tile and order.get("type") not in ("CONVERT", "DISBAND")]

    def holds(self, tile, units, threats):
        """Whether `units` keep `tile` against `threats` for as long as a new fight must last."""
        if not threats:
            return True
        if not units:
            return False
        world_state = world_for(self.context)
        return combat_forecast.estimated_combat_outcome(
            [units, threats], world_state.nation_data, province=world_state.id_to_province[tile],
            max_turns=ai_movement_paths.strike_forecast_turns())["winner_side"] != 1

    def _can_be_held(self, tile, threats):
        """Whether a full front and relief of this country's strongest units would hold `tile`, if it is not given up."""
        if tile in self.given_up:
            return False
        key = tile, tuple(id(unit) for unit in threats)
        if key not in self._holdable:
            best = self.strongest[:ai_movement_paths.strike_depth(self.context, self.ai_country, tile)]
            self._holdable[key] = self.holds(tile, best, threats)
        return self._holdable[key]

    def guards(self, tile, engaging=frozenset()):
        """The ids of the units that must stay on `tile`.

        Wounded units, which do not attack, then the weakest, so the strongest
        are free. All of them while the tile still needs reinforcement.
        """
        threats = self.threats_to(tile, engaging)
        if not threats or not self._can_be_held(tile, threats):
            return frozenset()
        staying = sorted(self.staying(tile), key=lambda unit: (not ai_movement_paths.is_wounded(unit), queries.calculate_unit_strength(unit)))
        key = tile, tuple(id(unit) for unit in staying), tuple(id(unit) for unit in threats)
        if key not in self._guards:
            size = next((size for size in range(1, len(staying)) if self.holds(tile, staying[:size], threats)), len(staying))
            self._guards[key] = frozenset(id(unit) for unit in staying[:size])
        return self._guards[key]

    def shortfall(self, tile):
        """(units wanted, units staying) for a tile worth holding that its own units would lose, else None."""
        threats = self.threats_to(tile)
        staying = self.staying(tile)
        if not threats or self.holds(tile, staying, threats) or not self._can_be_held(tile, threats):
            return None
        return max(len(staying) + 1, min(len(threats), ai_movement_paths.strike_depth(self.context, self.ai_country, tile))), len(staying)

    def _forces_near(self):
        """({tile: ours and friends'}, {tile: enemies}): the units that could fight for each tile within AI_RETREAT_NEARBY_TURNS."""
        world = ai_world.for_screen(self.context)
        if self.earlier is not None:
            self.earlier.wait_for_orders(self.friendly_countries)
        friends = [(unit, prov["id"]) for side in sorted({self.ai_country, *self.friendly_countries}) for unit, prov in world.units_by_side.get(side, ())
                   if unit.get("health", 0) > 0 and ai_movement_paths.holds_land(self.context, unit) and not (unit.get("order") or {}).get("path")]
        sides = []
        for units in (friends, self._hostiles):
            stacks = defaultdict(list)
            for unit, tile in units:
                if self._free(unit, tile):
                    stacks[tile, queries.unit_movement_speed(unit)].append(unit)
            near = defaultdict(list)
            for (tile, speed), stack in stacks.items():
                for front in ai_movement_paths.tiles_within(self.context, tile, speed * ai_tuning.AI_RETREAT_NEARBY_TURNS, self._land_ids):
                    near[front].extend(stack)
            sides.append(near)
        for unit, tiles in self.landing:
            for tile in tiles:
                sides[0][tile].append(unit)
        return sides

    def _odds_against(self, tile):
        """The visible enemies near `tile` over the friendly units near it, in strength."""
        ours, theirs = (sum(map(queries.calculate_unit_strength, near[tile])) for near in self.near)
        return theirs / max(1.0, ours)

    def hopeless_tiles(self):
        """The threatened tiles that must fall, whoever comes to help in time.

        Being outnumbered is not enough: the shared forecast must have the
        units on the tile lose it to what threatens it, and the best of all the
        units near it lose it to every visible enemy near it, and those enemies
        must be stronger by AI_RETREAT_ODDS (AI_FACTORY_RETREAT_ODDS where a
        factory stands). An enemy or a unit that a fight holds counts for
        neither side.
        """
        hopeless = set()
        for tile in sorted(self.threats, key=str):
            threats = self.threats_to(tile)
            if self.holds(tile, self.staying(tile), threats):
                continue
            if self.near is None:
                self.near = self._forces_near()
            factory = queries.has_basic_factory(world_for(self.context).id_to_province[tile])
            if self._odds_against(tile) <= (ai_tuning.AI_FACTORY_RETREAT_ODDS if factory else ai_tuning.AI_RETREAT_ODDS):
                continue
            ours, theirs = (near[tile] for near in self.near)
            best = sorted(ours, key=queries.calculate_unit_strength, reverse=True)
            if not self.holds(tile, best[:ai_movement_paths.strike_depth(self.context, self.ai_country, tile)], theirs):
                hopeless.add(tile)
        return hopeless

    def worse_exits(self, tile, hopeless):
        """The tiles next to `tile` that are no better a place to stand.

        The odds there are as bad, and the line behind is no shorter: it has as
        many tiles as the joined `hopeless` tiles it would replace, or this
        country has no land behind them to make a line on.
        """
        sector = ai_movement_paths.tiles_within(self.context, tile, len(hopeless), hopeless).keys()
        behind = self._behind(sector)
        if behind and len(behind - self.tiles) < len(sector):
            return set()
        odds = self._odds_against(tile)
        return {near for near in ai_world.for_screen(self.context).neighbor_ids.get(tile, ()) if self._odds_against(near) >= odds}

    def _behind(self, tiles):
        """This country's own land next to `tiles`, without what is given up or fought over."""
        world = ai_world.for_screen(self.context)
        near = {near for tile in tiles for near in world.neighbor_ids.get(tile, ())} & self._land_ids
        owned = {prov["id"] for prov in world.provs_by_owner.get(self.ai_country, ())}
        return (near & owned) - tiles - self.closed - self.given_up

    def give_up(self, tiles):
        """Makes the land behind `tiles` the front there, against the enemies that will come through them."""
        self.given_up |= tiles
        self.tiles = (self.tiles - tiles) | self._behind(tiles)
        self._reach.clear()
        for tile in sorted(tiles, key=str):
            for unit, end in self.threats.pop(tile, ()):
                self._add_threat(unit, end, tile)


def fall_back(context, ai_country, units_info, ctx, reserved):
    """Withdraws together from the front tiles that must fall, before the fight for them starts.

    A lost battle is left once it has started (_track_battles_and_convoys), but
    by then most of the stack dies. These tiles are left first
    (FrontGuard.hopeless_tiles), by the same choice of tile to retreat to. A
    tile stays a front tile when nobody on it has a way out, or when it is the
    last land this country has: units that hold land defend it, and leave it
    only to take land next to it.

    The land behind becomes the front, so it keeps and draws guards, and
    nobody is sent back onto what was given up until the odds there improve.
    """
    front = ctx["front"]
    hopeless = front.hopeless_tiles()
    if not hopeless:
        return
    avoid = hopeless | ctx.get("predicted_occupied", frozenset())
    moves = defaultdict(list)
    for unit, prov in units_info:
        if prov["id"] not in hopeless or id(unit) in reserved:
            continue
        tile = ai_retreat.retreat_tile(context, ai_country, unit, prov, ctx["friendly_countries"], ctx["unsafe_waters"],
                                       ctx.get("repair_havens", set()), ctx.get("supply"), avoid | front.worse_exits(prov["id"], hopeless))
        if tile is not None:
            moves[prov["id"]].append((unit, prov, tile))
    front.last_land = {tile for tile in hopeless if ai_retreat.is_last_land(context, ai_country, tile, avoid)}
    front.give_up({tile for tile in hopeless - front.last_land if moves[tile] or not front.staying(tile)})
    for unit, prov, tile in (move for group in moves.values() for move in group):
        if ai_movement_paths.order_move(context, ai_country, prov, unit, [tile]):
            reserved.add(id(unit))
            front.stationed[tile].append(unit)
            book_reserved_land_order(ctx.get("supply"), ctx, unit, prov, [tile])


def request_front_guards(context, ctx):
    """Makes each front tile its own units cannot hold a destination.

    It pulls as a battle does (_build_target_assignments), until it holds as
    many units as threaten it or a full front and relief. Supply routes add
    their own pull. Among tiles that are equally short, factories and the land
    worth most at the peace table come first.
    """
    front = ctx["front"]
    world_state = world_for(context)
    short = {tile: shortfall for tile in sorted(front.threats, key=str) if (shortfall := front.shortfall(tile))}
    values = {tile: deal_mod.tile_value(world_state.id_to_province[tile]) for tile in short}
    best = max(values.values(), default=0) or 1
    for tile, (wanted, staying) in short.items():
        if tile not in ctx["target_assignments"]:
            ctx["target_destinations"].append(tile)
            ctx["target_assignments"][tile] = ctx["target_stacks"][tile] = staying
        ctx["target_capacity"][tile] = wanted / c.AI_RESERVE_DEPTH
        ctx["target_assignments"][tile] -= ai_tuning.AI_REINFORCE_COMBAT_WEIGHT * (wanted - staying) / wanted + values[tile] / best


def book_reserved_land_order(supply, ctx, unit, origin, path):
    if not path:
        return
    # Optional as in _assign_unit_orders' assign(): a planner without supply
    # rules still books the move against the target counts.
    if supply is not None:
        supply.book(unit, path)
    for tile, delta in ((origin["id"], -1), (path[-1], 1)):
        if tile in ctx["target_assignments"]:
            ctx["target_stacks"][tile] += delta
            ctx["target_assignments"][tile] += delta


def commit_reserved_orders(context, ai_country, orders, reserved, available, protected, supply, ctx):
    """Issues a group of (unit, origin, path) land orders together, or none.

    Refused when a unit is already reserved or appears twice, or when the group
    would empty a protected tile (`available` counts the free units on each).
    A move the order owner refuses rolls back the ones already issued. On
    success the units join `reserved` and their moves are booked against
    supply and the target counts.
    """
    units = {id(unit) for unit, _, _ in orders}
    if len(units) != len(orders) or units & reserved:
        return False
    leaving = defaultdict(int)
    for _, origin, path in orders:
        if path:
            leaving[origin["id"]] += 1
    if any(available.get(origin, 0) <= count for origin, count in leaving.items() if origin in protected):
        return False
    issued = []
    for unit, origin, path in orders:
        if not ai_movement_paths.order_move(context, ai_country, origin, unit, path):
            for prior, start in issued:
                ai_movement_paths.order_move(context, ai_country, start, prior, ())
            return False
        issued.append((unit, origin))
    reserved.update(units)
    front = ctx.get("front")
    if front is not None:
        front.engaged.update(path[-1] for _, _, path in orders if path)
    for origin, count in leaving.items():
        available[origin] -= count
    for unit, origin, path in orders:
        book_reserved_land_order(supply, ctx, unit, origin, path)
    return True


def _land_cut_cost(context, supply, tile, orders, defenders, counter):
    """Price a reachable occupation with the shared combat forecast and supply rules."""
    countries = world_for(context).nation_data
    units = [unit for unit, _, _ in orders]
    health = sum(unit["health"] for unit in units)
    cost = health * ai_tuning.AI_SUPPLY_CUT_COMMITMENT_COST
    for unit, _, path in orders:
        if not path:
            continue
        current, _ = supply.current(unit)
        readiness, _ = supply.quality(unit, tile["id"])
        if readiness <= 0:
            return None
        cost += unit["health"] * max(0, current - readiness)
    survivors = units
    if defenders:
        forecast = combat_forecast.simulate_combat(
            [units, defenders], countries, province=tile, max_turns=ai_tuning.AI_SUPPLY_CUT_MAX_VOLLEYS)
        if forecast["winner_side"] != 0:
            return None
        survivors = forecast["sides"][0]
        cost += health - sum(unit["health"] for unit in survivors)
    if counter is not None:
        battle = combat_rules.build_battle([survivors, [counter]], countries,
                                           terrain=tile.get("terrain"), tiles=(tile, tile))
        incoming = combat_rules.projected_incoming_damage(battle, countries, defense_bonus_fn=lambda unit:
                                                           queries.get_fort_defense_bonus(tile, unit, countries, combat_active=True))
        losses = sum(min(unit["health"], incoming.get(id(unit), 0)) for unit in survivors)
        if losses >= sum(unit["health"] for unit in survivors):
            return None
        cost += losses
    return cost


def reserve_land_supply_orders(context, ai_country, units_info, supply, ctx, reserved):
    """Reserve legal forces for a supply cut before ordinary frontier movement."""
    known = supply.known
    if not supply.enemies.intersection(known.land_units) or not supply.network.unit_area:
        return
    provinces = known.provinces
    ground = supply.network.province_area.keys() - known.water
    hostile_land = {tile for owner in supply.enemies for tile in known.owned_land.get(owner, ())}
    hostile_units = {tile: [u for u in units if queries.get_unit_combat_owner(u) in supply.enemies]
                     for tile, units in known.visible_units.items() if known.occupants[tile] & supply.enemies}
    claims = {enemy: set(known.countries[enemy].get("claims", ())) for enemy in supply.enemies if enemy in known.countries}
    threatened = {}
    targets = set()
    for tile in ground:
        enemy_neighbors = {near for near in provinces[tile].get("neighbors", ()) if near in hostile_land}
        if enemy_neighbors:
            targets.update(enemy_neighbors)
            # Capture gives the former owner a claim. Use claims and cores to
            # recognize territory that could restore a recently cut route.
            retakers = {provinces[near]["owner"] for near in enemy_neighbors}
            retakers = {owner for owner in retakers if tile in claims.get(owner, ()) or owner in provinces[tile].get("cores", ())}
            if retakers:
                threatened[tile] = tuple(sorted(retakers))
    if not targets:
        return

    protected = supply.critical | (ctx["peace_borders"] - ctx["war_borders"])
    available = {}
    for tile, group in known.land_units[ai_country].items():
        orders = (known.unit_data[key].unit.get("order") or {} for key in group)
        available[tile] = sum(not order.get("path") and order.get("type") not in ("CONVERT", "DISBAND") for order in orders)
    stops = hostile_land | hostile_units.keys()
    allowed = ground | targets
    destinations = targets | threatened.keys()
    routes = defaultdict(list)
    for unit, origin in units_info:
        tile = origin["id"]
        if (id(unit) in reserved or queries.supply_unit_key(unit) not in supply.network.unit_area or tile not in ground
                or tile in stops or tile in ctx["lost_battles"] or tile in ctx["active_battles"] or ai_movement_paths.is_wounded(unit)):
            continue
        speed = queries.unit_movement_speed(unit)
        paths = queries.operational_paths(context, unit, origin, allowed, speed, stops)
        for target in destinations & paths.keys():
            path = paths[target]
            if path and tile in protected and available.get(tile, 0) <= 1:
                continue
            routes[target].append((unit, origin, path))
    if not routes:
        return

    cuts, holds = supply.land_supply_objectives(
        targets & routes.keys(), {tile: owners for tile, owners in threatened.items() if tile in routes},
        can_coordinate=sum(len(group) for group in known.land_units[ai_country].values()) >= 2)
    if not cuts and not holds:
        return
    land_enemies = {id(known.unit_data[key].unit) for enemy in supply.enemies
                    for group in known.land_units.get(enemy, {}).values() for key in group}
    options = {}
    for tile in sorted(holds.keys() | {tile for cut in cuts for tile in cut}):
        candidates = sorted(routes[tile], key=lambda order: (bool(order[2]), -queries.calculate_unit_strength(order[0]), len(order[2])))
        candidates = candidates[:ai_tuning.AI_SUPPLY_CUT_CANDIDATES_PER_TILE]
        counter = max((unit for near in provinces[tile].get("neighbors", ()) for unit in hostile_units.get(near, ())
                       if id(unit) in land_enemies and queries.unit_movement_speed(unit) > 0
                       and queries.can_unit_move_step(unit, provinces[near], provinces[tile], known.countries, context=context)),
                      key=queries.calculate_unit_strength, default=None)
        options[tile] = []
        for size in range(1, len(candidates) + 1):
            for orders in combinations(candidates, size):
                cost = _land_cut_cost(context, supply, provinces[tile], orders, hostile_units.get(tile, ()), counter)
                if cost is not None:
                    options[tile].append((cost, orders))
        options[tile].sort(key=lambda option: option[0])

    def commit(orders):
        return commit_reserved_orders(context, ai_country, orders, reserved, available, protected, supply, ctx)

    followup = set()
    for tile, (value, exposed) in sorted(holds.items(), key=lambda row: (-row[1][0], row[0])):
        for cost, orders in options[tile]:
            if cost >= value:
                break
            if commit(orders):
                followup.update(exposed)
                break
    for target in followup & ctx["target_assignments"].keys():
        ctx["target_assignments"][target] -= ai_tuning.AI_SUPPLY_CUT_FOLLOWUP_WEIGHT

    plans = []
    for tiles, losses in cuts.items():
        value = sum(losses.values())
        for choices in product(*(options[tile] for tile in tiles)):
            cost = sum(option[0] for option in choices)
            if value > cost:
                orders = tuple(order for _, group in choices for order in group)
                plans.append((value - cost, cost, tiles, orders))
    disrupted = set()
    taken = set()
    for _, cost, tiles, orders in sorted(plans, key=lambda plan: (-plan[0], plan[2])):
        losses = cuts[tiles]
        if not taken.intersection(tiles) and sum(loss for enemy, loss in losses.items() if enemy not in disrupted) > cost and commit(orders):
            disrupted.update(losses)
            taken.update(tiles)
