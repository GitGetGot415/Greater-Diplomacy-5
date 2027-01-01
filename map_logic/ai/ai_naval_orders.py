"""Orders for warships, coastal guards, and convoys."""

from data.state_access import world_for
from collections import defaultdict
from math import ceil
import data.constants as c
from map_logic.ai import ai_front_guard, ai_movement_paths, ai_tuning, ai_world
from data import queries
from map_logic.actions import unit_actions
from map_logic.diplomacy import deal as deal_mod
from map_logic.system32 import combat_rules


def _naval_exchange_favors(context, ship, opponents, tile, *, landing_value=0):
    if not opponents:
        return True
    countries = world_for(context).nation_data
    battle = combat_rules.build_battle([[ship], opponents], countries, terrain=tile.get("terrain"), tiles=(tile, tile))
    incoming = combat_rules.projected_incoming_damage(battle, countries)
    own_loss = incoming.get(id(ship), 0) / ship["health"]
    enemy_loss = sum(min(unit["health"], incoming.get(id(unit), 0)) for unit in opponents)
    if own_loss >= 1:
        return False
    if enemy_loss > own_loss * sum(unit["health"] for unit in opponents):
        return True
    if not landing_value:
        return False
    damaged = dict(ship, health=ship["health"] - incoming.get(id(ship), 0))
    before = unit_actions.repair_costs(context, ship)
    after = unit_actions.repair_costs(context, damaged)
    repair_value = sum((after[f"cost_{key}"] - before[f"cost_{key}"]) * price
                       for key, price in c.DEAL_VALUE_RESOURCE_PRICES.items())
    return repair_value < landing_value


class _NavalOrders:
    """The warships of one country, and where they can meet the enemy this turn."""

    def __init__(self, context, ai_country, units_info, supply, beaches, factories):
        self.context = context
        self.ai_country = ai_country
        self.supply = supply
        self.beaches = beaches
        self.factories = factories
        self.world = world_for(context)
        self.provinces = self.world.id_to_province
        self.known = supply.known
        self.hostile = {tile: [u for u in units if queries.get_unit_combat_owner(u) in supply.enemies]
                        for tile, units in self.known.visible_units.items()}
        self.hostile = {tile: units for tile, units in self.hostile.items() if units}
        self.sea = self.known.water
        self.coastal_water = {tile for beach in beaches for tile in self.provinces[beach].get("neighbors", ()) if tile in self.sea}
        self.convoys = [(unit, self.provinces[tile]) for tile, units in self.hostile.items() for unit in units
                        if unit.get("type", "").startswith("Convoy") and (tile in self.sea or self.provinces[tile].get("is_coastal"))]
        self.fleet = {id(unit): (unit, origin) for unit, origin in units_info
                      if ai_movement_paths.is_combat_ship(unit.get("type", ""), context=context) and unit["health"] > 0 and not ai_movement_paths.is_wounded(unit)
                      and origin["id"] not in self.hostile}
        self.fleet_rank = {identity: rank for rank, identity in enumerate(self.fleet)}
        self.ship_routes = defaultdict(dict)  # {tile: {ship: path}}
        self.enemy_reach = defaultdict(list)  # {tile: [(steps, enemy warship)]}
        #: Ships that have their orders, and {tile: the ship that will be there this turn}.
        self.reserved = set()
        self.stations = {}

    def find_routes(self):
        if self.beaches or self.known.land_units:
            for identity, (ship, port) in self.fleet.items():
                for tile, path in queries.operational_paths(self.context, ship, port, self.sea, queries.unit_movement_speed(ship), self.hostile).items():
                    if tile in self.sea:
                        self.ship_routes[tile][identity] = path
        if self.ship_routes:
            for tile, units in self.hostile.items():
                for unit in units:
                    if not ai_movement_paths.is_combat_ship(unit.get("type", ""), context=self.context):
                        continue
                    paths = queries.operational_paths(self.context, unit, self.provinces[tile], self.sea, queries.unit_movement_speed(unit))
                    for target in paths.keys() & self.sea:
                        self.enemy_reach[target].append((len(paths[target]), unit))

    def commit(self, plan):
        ordered = []
        for identity, tile in plan:
            ship, port = self.fleet[identity]
            if not ai_movement_paths.order_move(self.context, self.ai_country, port, ship, self.ship_routes[tile][identity]):
                for prior in ordered:
                    ai_movement_paths.order_move(self.context, self.ai_country, self.fleet[prior][1], self.fleet[prior][0], ())
                return False
            ordered.append(identity)
        for identity, tile in plan:
            self.reserved.add(identity)
            self.stations[tile] = identity
        return True

    def options(self, tile):
        routes = self.ship_routes.get(tile, {})
        return sorted(routes.keys() - self.reserved, key=lambda identity: (len(routes[identity]), -self.fleet[identity][0]["health"], self.fleet_rank[identity]))

    def landings(self, convoy, port, additional=None):
        limit = queries.unit_movement_speed(convoy)
        cargo = [u for u in self.hostile[port["id"]] if u.get("type", "").startswith("Convoy")]

        def station(tile):
            return additional[1] if additional and tile == additional[0] else self.stations.get(tile)

        def intercepted(tile, step):
            identity = station(tile)
            if identity is None or len(self.ship_routes[tile][identity]) > step:
                return False
            escort = [u for arrival, u in self.enemy_reach.get(tile, ()) if arrival <= step]
            return _naval_exchange_favors(self.context, self.fleet[identity][0], cargo + escort, self.provinces[tile])

        paths = queries.operational_paths(self.context, convoy, port, self.sea, limit, intercepted=intercepted)
        routes = {}
        for tile, path in sorted(paths.items(), key=lambda item: len(item[1])):
            if tile not in self.coastal_water or len(path) >= limit:
                continue
            for beach in self.provinces[tile].get("neighbors", ()):
                if beach in self.beaches and beach not in routes and queries.can_unit_move_step(
                        convoy, self.provinces[tile], self.provinces[beach], self.world.nation_data, context=self.context):
                    identity = station(tile)
                    if not path and identity is not None and len(self.ship_routes[tile][identity]) == 1:
                        ship, origin = self.fleet[identity]
                        escort = [u for arrival, u in self.enemy_reach.get(tile, ()) if arrival <= 1]
                        if (queries.move_is_pinned(self.context, convoy, (beach,), ((ship, origin["id"]),))
                                and _naval_exchange_favors(self.context, ship, cargo + escort, port,
                                                           landing_value=deal_mod.tile_value(self.provinces[beach]))):
                            continue
                    routes[beach] = path
        return routes

    def intercept_landings(self):
        """Returns the beaches that the visible convoys could reach before any interception."""
        # A ship can meet a convoy en route or attack the water tile it would
        # land from this step. Recheck landings since another crossing may remain.
        initial_sites = {beach for convoy, port in self.convoys for beach in self.landings(convoy, port)}
        for convoy, port in self.convoys:
            routes = self.landings(convoy, port)
            candidates = {(tile, identity) for path in routes.values() for step, tile in enumerate(path, 1)
                          if tile not in self.stations for identity in self.options(tile) if len(self.ship_routes[tile][identity]) <= step}
            if () in routes.values() and port["id"] not in self.stations:
                candidates.update((port["id"], identity) for identity in self.options(port["id"])
                                  if len(self.ship_routes[port["id"]][identity]) == 1)
            ranked = []
            for tile, identity in candidates:
                remaining = self.landings(convoy, port, (tile, identity))
                prevented = routes.keys() - remaining.keys()
                if prevented:
                    coverage = len(prevented) + len(prevented & self.factories)
                    ranked.append((-coverage, len(self.ship_routes[tile][identity]), tile, identity))
            for _, _, tile, identity in sorted(ranked, key=lambda item: (*item[:3], self.fleet_rank[item[3]])):
                if self.commit(((identity, tile),)):
                    break
        return initial_sites

    def remaining_threats(self):
        """{beach: [turns until each landing]} after the interceptions."""
        threats = defaultdict(list)
        for convoy, port in self.convoys:
            for beach, path in self.landings(convoy, port).items():
                threats[beach].append(len(path) + 1)
        return threats

    def protect_supply(self):
        """Station ships on sea tiles that connect our supply or block the enemy's."""
        vacating = defaultdict(set)
        for identity, (_, port) in self.fleet.items():
            if self.stations.get(port["id"]) != identity:
                vacating[port["id"]].add(identity)
        reachable = {tile for tile in self.ship_routes if tile not in self.stations and self.ship_routes[tile].keys() - self.reserved}
        supply_reach = {tile: self.enemy_reach[tile] for tile in reachable & self.enemy_reach.keys()}
        objectives = self.supply.naval_supply_objectives(reachable, supply_reach, vacating, set(self.stations), len(self.fleet) - len(self.reserved))
        priorities = {"relief": 0, "guard": 1, "guard_one": 1, "blockade": 2, "scout": 3}
        blockaded = set()
        scouted = False
        restored = False
        for kind, _, tiles, country in sorted(objectives, key=lambda task: (priorities[task[0]], -task[1] / (len(task[2]) if task[0] == "blockade" else 1), task[2], task[3])):
            if set(tiles) & self.stations.keys() or country in blockaded or (kind == "scout" and (scouted or restored)):
                continue
            choices = []
            for tile in tiles:
                targets = self.hostile.get(tile, [])
                if kind in ("guard", "guard_one", "blockade"):
                    targets = list({id(u): u for u in [*targets, *(u for _, u in self.enemy_reach.get(tile, ()))]}.values())
                choices.append([identity for identity in self.options(tile)
                                if (kind != "scout" or self.ship_routes[tile][identity])
                                and _naval_exchange_favors(self.context, self.fleet[identity][0], targets, self.provinces[tile])])
            if len(tiles) == 1 or kind == "guard_one":
                best = min(((identity, tile) for tile, ships in zip(tiles, choices) for identity in ships),
                           key=lambda choice: (len(self.ship_routes[choice[1]][choice[0]]), self.fleet_rank[choice[0]], choice[1]), default=None)
                plan = (best,) if best is not None else ()
            else:
                plan = next((((first, tiles[0]), (second, tiles[1])) for first in choices[0] for second in choices[1] if first != second), ())
            if plan and self.commit(plan):
                if kind == "blockade":
                    blockaded.add(country)
                restored |= kind == "relief"
                scouted |= kind == "scout"

    def guard_approaches(self, warnings):
        """Send the other ships to the sea next to threatened beaches. Returns the tiles that a ship covers this turn."""
        covered = set(self.stations)
        approaches = defaultdict(set)
        distance_from_enemy = {}
        for beach, waters in warnings.items():
            for tile in waters.keys() - covered:
                approaches[tile].add(beach)
                distance_from_enemy[tile] = waters[tile]

        patrols = []
        for identity in self.fleet.keys() - self.reserved:
            ship, origin = self.fleet[identity]
            speed = queries.unit_movement_speed(ship)
            if not approaches or speed <= 0:
                continue
            paths = queries.operational_paths(self.context, ship, origin, self.sea, speed * ai_tuning.AI_COAST_GARRISON_TURNS, self.hostile)
            for tile in paths.keys() & approaches.keys():
                path = paths[tile]
                opposition = [u for _, u in self.enemy_reach.get(tile, ())]
                if not _naval_exchange_favors(self.context, ship, opposition, self.provinces[tile]):
                    continue
                sites = approaches[tile]
                turns = max(1, ceil(len(path) / speed))
                priority = (turns, distance_from_enemy[tile], -len(sites) - len(sites & self.factories), len(path), tile, self.fleet_rank[identity])
                patrols.append((priority, tile, identity, path[:speed], len(path) <= speed))

        assigned = set(covered)
        for _, tile, identity, path, arrives in sorted(patrols):
            if tile in assigned or identity in self.reserved:
                continue
            ship, origin = self.fleet[identity]
            if ai_movement_paths.order_move(self.context, self.ai_country, origin, ship, path):
                self.reserved.add(identity)
                assigned.add(tile)
                if arrives:
                    covered.add(tile)
        return covered


def reserve_naval_orders(context, ai_country, units_info, supply, beaches, warnings, factories):
    """Intercept landings, protect supply, then station ships on threatened approaches."""
    if not supply.enemies:
        return set(), {}, set(), set()
    orders = _NavalOrders(context, ai_country, units_info, supply, beaches, factories)
    if not orders.convoys and not orders.fleet:
        return set(), {}, set(), set()
    orders.find_routes()
    initial_sites = orders.intercept_landings()
    threats = orders.remaining_threats()
    orders.protect_supply()
    covered = orders.guard_approaches(warnings)
    return orders.reserved, threats, initial_sites, covered


def reserve_coastal_guards(context, ai_country, units_info, supply, warnings, threats, factories, ctx):
    """Cover immediate landings first, then keep a guard per exposed coast.

    Volunteers help against a landing, but the host's own army keeps the watch.
    """
    provinces = world_for(context).id_to_province
    known = supply.known
    owned_land = {tile for tile, province in provinces.items() if province.get("owner") == ai_country and tile not in known.water}
    stops = {tile for tile in owned_land if known.occupants.get(tile, set()) & supply.enemies}
    warning_risk = {beach: len(entries - known.visible_provinces) if known.visible_provinces is not None else 0
                    for beach, entries in warnings.items()}
    divisions = known.land_units.get(ai_country, {})
    committed = set()
    candidates = []
    for unit, origin in units_info:
        tile = origin["id"]
        if (tile not in owned_land or tile in stops or unit.get("health", 0) <= 0
                or queries.supply_unit_key(unit) not in divisions.get(tile, ())
                or (tile in supply.critical and ctx["target_stacks"].get(tile, 0) <= 1)):
            continue
        speed = queries.unit_movement_speed(unit)
        paths = queries.operational_paths(context, unit, origin, owned_land, speed * ai_tuning.AI_COAST_GARRISON_TURNS, stops)
        candidates.append((unit, origin, speed, paths))

    def guard(sites, *, arrival=None, on_time=False):
        orders = []
        for unit, origin, speed, paths in candidates:
            if id(unit) in committed or (arrival is None and ai_movement_paths.is_guest(ai_country, unit)):
                continue
            for site in (sites & paths.keys()) - stops:
                path = paths[site]
                if path and speed <= 0:
                    continue
                distance = len(path)
                if arrival is not None:
                    late = distance > min(speed, arrival)
                    if late and on_time:
                        continue
                    priority = late, distance, -unit["health"]
                else:
                    # Preserve combat strength for the front when guards can
                    # cover the coast on the same turn.
                    turns_late = (distance - 1) // speed if distance > speed else 0
                    priority = turns_late, site not in factories, queries.calculate_unit_strength(unit), distance
                rank = (-warning_risk.get(site, 0), *priority, site)
                orders.append((rank, unit, origin, path[:speed]))
        for _, unit, origin, path in sorted(orders, key=lambda order: order[0]):
            if ai_movement_paths.order_move(context, ai_country, origin, unit, path):
                committed.add(id(unit))
                ai_front_guard.book_reserved_land_order(supply, ctx, unit, origin, path)
                return True
        return False

    landings = [(step, beach not in factories, -len(arrivals), beach)
                for beach, arrivals in threats.items() for step in arrivals]
    unguarded = [(step, beach) for step, _, _, beach in sorted(landings)
                 if not guard({beach}, arrival=step, on_time=True)]
    for step, beach in unguarded:
        guard({beach}, arrival=step)

    pending = warnings.keys() | threats.keys()
    while pending:
        start = min(pending, key=lambda tile: (-warning_risk.get(tile, 0), tile not in factories, tile))
        blind = bool(warning_risk.get(start, 0))
        alike = {tile for tile in pending if bool(warning_risk.get(tile, 0)) == blind}
        sector = {tile for tile, _steps in queries.tiles_in_reach([start], queries.map_neighbors(provinces), can_enter=alike.__contains__)}
        pending.difference_update(sector)
        if not sector & threats.keys():
            guard(sector)
    return committed


def convoy_goals(context, ai_countries):
    """{id(convoy): goal} from the routes these countries' convoys are still sailing.

    A convoy's order holds its whole route, as a player's does, and movement
    takes off the steps already sailed, so the last step left is its goal.
    """
    world = ai_world.for_screen(context)
    goals = {}
    for country in ai_countries:
        for unit, _ in world.units_by_owner.get(country, ()):
            order = unit.get("order") or {}
            if unit.get("type", "").startswith("Convoy") and order.get("type") == "MOVE" and order.get("path"):
                goals[id(unit)] = order["path"][-1]
    return goals


def _unload(context, ai_country, prov, unit):
    """Turns a convoy in port back into a land unit. False if the rules refuse it."""
    try:
        ai_movement_paths.give_order(context, ai_country, prov, unit, unit_actions.maintenance_order(context, ai_country, prov, unit, "CONVERT"))
    except ValueError:
        return False
    return True


def reserve_convoy_orders(context, ai_country, units_info, ctx, reserved, water_ids):
    """Gives each free convoy a goal, and keeps it until the goal stops being useful.

    The per-unit pass picks the goal with the fewest units, which changes as
    other units move, so a convoy that used it could turn around every turn.
    Here a convoy keeps the goal it is sailing to (convoy_goals) while that is
    still a destination with room and a safe route, and the others are matched
    by Crossings. Convoys that can save this country's own land do that first
    (Crossings.rescues). A convoy at sea with no goal makes for the nearest
    land it may enter that is not the enemy's; one in port unloads. Convoys
    that would reach a landing before the rest of their group wait at sea for
    it, except where they come to save this country's own land.

    A convoy with no such goal sails home where a front is short of units
    (Redeployment.way_home). One already sailing to its country's own land
    lands there even if that need is met on the way. While a front is short,
    convoys that a landing does not need (Redeployment.unneeded) sail home too.

    Convoys in a battle are left to the per-unit pass.
    """
    world_state = world_for(context)
    supply = ctx.get("supply")
    crossings = ctx["crossings"]
    convoys = [(unit, prov) for unit, prov in units_info
               if unit.get("type", "").startswith("Convoy") and id(unit) not in reserved and prov["id"] not in crossings.battles
               and not queries.is_country_in_combat_here(ai_country, prov, world_state.nation_data) and queries.unit_movement_speed(unit) > 0]
    if not convoys:
        return
    goals = {index: goal for index, (unit, _) in enumerate(convoys)
             if (goal := ctx.get("convoy_goals", {}).get(id(unit))) is not None}
    rescues = crossings.rescues(convoys, ctx["front"], goals)
    others = [index for index in range(len(convoys)) if index not in rescues]
    matched = crossings.match([convoys[index] for index in others],
                              {at: goals[index] for at, index in enumerate(others) if index in goals})
    plans = {**rescues, **{others[at]: plan for at, plan in matched.items()}}
    redeployment = ctx["redeployment"]
    for index in redeployment.unneeded(convoys, {index: plan for index, plan in plans.items() if index not in rescues}):
        unit, prov = convoys[index]
        if (home := redeployment.way_home(unit, prov["id"])) is not None:
            front, goal, path = home
            front.join(queries.calculate_unit_strength(crossings.ashore(unit)))
            plans[index] = goal, path
    landing = defaultdict(list)
    for index, (goal, path) in plans.items():
        crossings.sent[goal].append(convoys[index][0])
        if len(path) <= queries.unit_movement_speed(convoys[index][0]):
            landing[goal].append(convoys[index][0])

    shelter = frozenset(tile for tile in crossings.route_ids - water_ids if not crossings.hostile(tile))
    provinces = world_state.id_to_province
    for index, (unit, prov) in enumerate(convoys):
        if index not in plans and not any(prov["id"] in front.marches for front in redeployment.fronts):
            home = redeployment.way_home(unit, prov["id"])
            if home is not None:
                front, goal, path = home
                front.join(queries.calculate_unit_strength(crossings.ashore(unit)))
                plans[index] = goal, path
        if index not in plans:
            if prov["id"] not in water_ids:
                if _unload(context, ai_country, prov, unit):
                    reserved.add(id(unit))
                continue
            choices = crossings.routes(unit, prov["id"], shelter)
            if not choices:
                continue
            goal = goals.get(index)
            if goal not in choices or provinces[goal].get("owner") != ai_country:
                goal = min(choices, key=lambda tile: (choices[tile][0], str(tile)))
            plans[index] = goal, choices[goal][1]
        goal, path = plans[index]
        if index not in rescues and any(unit is other for other in landing[goal]) and not crossings.holds(goal, landing[goal]):
            path = path[:-1]
        if ai_movement_paths.order_move(context, ai_country, prov, unit, path):
            reserved.add(id(unit))
            if supply is not None and path:
                supply.book(unit, path[:queries.unit_movement_speed(unit)])
            if goal in ctx["target_stacks"]:
                ctx["target_assignments"][goal] += 1
                ctx["target_stacks"][goal] += 1
