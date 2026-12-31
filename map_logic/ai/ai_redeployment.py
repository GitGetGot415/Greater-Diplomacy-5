"""Moving units between fronts, quiet borders, and sea crossings."""

from data.state_access import world_for
from collections import defaultdict, deque
from math import ceil, inf
import data.constants as c
from map_logic.ai import ai_front_guard, ai_movement_paths, ai_tuning, ai_world
from data import queries
from map_logic.system32 import combat_forecast


class Crossings:
    """Matches one nation's convoys, and the units that want to board, to goals.

    Boarding and sailing share this, so a unit does not board for a goal its
    convoy would then refuse. A goal is a destination with room, weighed by the
    standing penalties of _build_target_assignments. The units assigned to it
    count only against its room, and pulls toward battles and gaps not at all:
    neither justifies turning around at sea. Only this nation's own land does,
    where it is about to fall and a convoy can help in time (rescues). Tiles
    that are not enemy land and can be walked to are no reason to cross.

    Convoys do not start fights, so enemy land with visible units on it is no
    goal. Empty enemy land is one only while the shared forecast has the units
    sent there hold it against every visible enemy that could attack it next
    turn or is free to march there within AI_LANDING_THREAT_TURNS. Counting
    only next turn's sent landings to coasts where a larger army stood a few
    tiles inland. Enemies that already face this nation or a friend are not
    free: counting them too refused a third of the landings.

    A site the first convoys captured stays a goal of the ones behind them while
    such enemies threaten it. Of two equally close goals, the one next to land
    that this nation or a friend holds comes first.
    """

    def __init__(self, context, ai_name, ctx, route_ids, water_ids, neighbor_ids):
        self.context, self.ai_name, self.ctx = context, ai_name, ctx
        self.world = world_for(context)
        self.route_ids, self.water_ids, self.neighbor_ids = route_ids, water_ids, neighbor_ids
        self.sea_ids = route_ids & water_ids
        self.battles = ctx["active_battles"] | set(ctx["lost_battles"])
        self.friends = {ai_name, *ctx["friendly_nations"]}
        self._marches = None
        self._held, self._routes, self._walkable, self._steps = {}, {}, {}, {}
        self.garrisons = defaultdict(list)
        sailing_to = set()
        for unit, prov in ai_world.for_screen(context).units_by_side.get(ai_name, ()):
            if ai_movement_paths.holds_land(self.context, unit):
                self.garrisons[prov["id"]].append(unit)
            elif (goal := ctx.get("convoy_goals", {}).get(id(unit))) is not None:
                sailing_to.add(goal)
        self.tiles = {tile for tile in ctx["target_destinations"] if tile not in ctx.get("new_fights", ())}
        self.tiles |= {tile for tile in sailing_to if self.world.id_to_province[tile].get("owner") == ai_name and self.threats(tile)}
        self.sent = defaultdict(list)
        assignments, stacks, bonuses = ctx["target_assignments"], ctx["target_stacks"], ctx.get("factory_bonuses", {})
        self.penalty = {tile: max(0, assignments.get(tile, 0) - stacks.get(tile, 0)) - bonuses.get(tile, 0)
                        - (ai_tuning.AI_LANDING_SUPPORT_BONUS if self.supported(tile) else 0) for tile in self.tiles}

    def hostile(self, tile):
        return queries.are_at_war(self.ai_name, self.world.id_to_province[tile].get("owner"), self.world.nation_data)

    def supported(self, tile):
        """Whether `tile`, or land next to it, belongs to this nation or a friend."""
        return any(near not in self.water_ids and self.world.id_to_province[near].get("owner") in self.friends
                   for near in (tile, *self.neighbor_ids.get(tile, ())))

    def _tied_down(self, tile):
        """Whether enemy land units on `tile` already fight, or face land units of this nation or a friend."""
        if tile in self.battles:
            return True
        return any(ai_movement_paths.holds_land(self.context, unit) and queries.get_unit_combat_owner(unit) in self.friends
                   for near in (tile, *self.neighbor_ids.get(tile, ())) for unit in self.world.id_to_province[near].get("units", ()))

    def threats(self, tile):
        """The visible enemies that could attack `tile` before long, if it is enemy land or this nation's own."""
        if self.world.id_to_province[tile].get("owner") != self.ai_name and not self.hostile(tile):
            return ()
        if self._marches is None:
            self._marches = defaultdict(list)
            stacks = defaultdict(list)
            for unit, end in ai_movement_paths.hostile_positions(self.context, self.ai_name, self.ctx.get("predicted_hostile", ())):
                if ai_movement_paths.holds_land(self.context, unit):
                    stacks[end, queries.unit_movement_speed(unit)].append(unit)
            land = self.neighbor_ids.keys() - self.water_ids
            for (end, speed), units in stacks.items():
                turns = 1 if self._tied_down(end) else ai_tuning.AI_LANDING_THREAT_TURNS
                for near in ai_movement_paths.tiles_within(self.context, end, speed * turns, land):
                    self._marches[near].extend(units)
        return self._marches.get(tile, ())

    def ashore(self, unit):
        """A copy of `unit` as it fights on land: a convoy unloads when it lands, so it counts as the unit it carries."""
        unit = unit.copy()
        if unit.get("type", "").startswith("Convoy"):
            queries.revert_transport(unit, context=self.context)
        return unit

    def holds(self, tile, units):
        """True unless the shared forecast has `units`, and any garrison, lose `tile` to the enemies that could attack it."""
        enemies = self.threats(tile)
        if not enemies:
            return True
        units = [*units, *self.garrisons.get(tile, ())]
        key = tile, tuple(sorted(id(unit) for unit in units))
        if key not in self._held:
            self._held[key] = combat_forecast.estimated_combat_outcome(
                [[self.ashore(unit) for unit in units], enemies], self.world.nation_data, province=self.world.id_to_province[tile],
                max_turns=ai_movement_paths.strike_forecast_turns())["winner_side"] != 1
        return self._held[key]

    def contested(self, tile):
        """True where more than one unit is needed: a battle, an ally's front, or enemy land in reach of its army."""
        return (tile in self.battles or bool(self.threats(tile))
                or (tile in self.ctx["expedition_targets"] and not self.hostile(tile)))

    def walkable(self, start):
        """The land joined to `start` without entering enemy land. Empty for a start at sea."""
        if start in self.water_ids:
            return frozenset()
        if start not in self._walkable:
            seen, queue = {start}, deque((start,))
            while queue:
                for tile in self.neighbor_ids.get(queue.popleft(), ()):
                    if tile not in seen and tile in self.route_ids and tile not in self.water_ids and not self.hostile(tile):
                        seen.add(tile)
                        queue.append(tile)
            self._walkable.update(dict.fromkeys(seen, frozenset(seen)))
        return self._walkable[start]

    def routes(self, unit, start, tiles):
        """{tile: (cost, path)} for `unit` as a convoy, by the shared search.

        The route touches land only at its goal, because a convoy unloads there.
        """
        tiles = frozenset(tiles) - self.walkable(start) - {start}
        if not unit.get("type", "").startswith("Convoy"):
            unit = unit.copy()
            queries.load_transport(unit, "Convoy", context=self.context)
        speed = max(1.0, float(queries.unit_movement_speed(unit)))
        key = start, speed, queries.get_unit_combat_owner(unit), tiles
        if tiles and key not in self._routes:
            found = self._routes[key] = {}
            for cost, cell in ai_movement_paths.search_target_paths(self.context, unit, start, tiles, self.sea_ids, False, False,
                                                                    speed, self.water_ids, self.neighbor_ids, self._steps):
                tile = cell[0]
                if tile in found and found[tile][0] <= cost:
                    continue
                path = []
                while cell is not None:
                    path.append(cell[0])
                    cell = cell[1]
                found[tile] = cost, path[-2::-1]
        return self._routes[key] if tiles else {}

    def arrivals(self, unit, start, tiles, avoid=frozenset()):
        """{tile: (turns, goal, path)} for the home `tiles` where `unit`, a convoy, can help within AI_RETREAT_NEARBY_TURNS.

        It lands on the tile, or on this nation's land next to it, outside
        `avoid`, and walks the last step.
        """
        sites = defaultdict(set)
        for tile in tiles:
            for near in (tile, *self.neighbor_ids.get(tile, ())):
                if (near not in self.water_ids and near not in self.battles and near not in avoid
                        and self.world.id_to_province[near].get("owner") == self.ai_name):
                    sites[near].add(tile)
        speed = max(1, queries.unit_movement_speed(unit))
        found = {}
        for goal, (_, path) in sorted(self.routes(unit, start, sites).items(), key=lambda item: str(item[0])):
            for tile in sites[goal]:
                turns = ceil(len(path) / speed) + (goal != tile)
                if turns <= ai_tuning.AI_RETREAT_NEARBY_TURNS and (tile not in found or turns < found[tile][0]):
                    found[tile] = turns, goal, path
        return found

    def rescues(self, convoys, front, busy):
        """{index: (goal, path)} for the (unit, province) convoys that can bring troops to a home tile in time.

        Such a tile is one its own units would lose (FrontGuard.shortfall). It
        gets as many convoys as it lacks units, first those not `busy` with
        another goal ({index: goal}), then the closest.
        """
        missing = {tile: shortfall[0] - shortfall[1] for tile in front.threats if (shortfall := front.shortfall(tile))}
        options = [(busy.get(index, goal) != goal, turns, index, str(tile), tile, goal, path)
                   for index, (unit, prov) in enumerate(convoys if missing else ())
                   for tile, (turns, goal, path) in self.arrivals(unit, prov["id"], missing, front.given_up).items()]
        plans = {}
        for _, _, index, _, tile, goal, path in sorted(options, key=lambda option: option[:4]):
            if index not in plans and missing[tile] > 0:
                plans[index] = goal, path
                missing[tile] -= 1
        return plans

    def match(self, travellers, kept=()):
        """{index: (goal, path)} for (unit, province) travellers, closest pairs first.

        `kept` holds the goals some convoys already sail to; those are filled
        first. A goal that is not contested gets one unit: a second would find
        it taken, and look for another at sea. A goal is judged with the units
        actually matched to it, when it is chosen and again on the turn they
        would land. Enemies near a distant goal will have moved by then, so a
        convoy between the two does not turn back.
        """
        supply = self.ctx.get("supply")
        kept = {index: goal for index, goal in dict(kept).items() if goal in self.tiles}
        room = {tile: int(ai_movement_paths.tile_depth(self.ctx["target_capacity"], tile))
                - self.ctx["target_stacks"].get(tile, len(self.garrisons.get(tile, ()))) for tile in self.tiles}
        limit = {}
        for tile in self.tiles:
            if room[tile] > 0 and self.penalty[tile] < ai_tuning.AI_REAR_GUARD_PENALTY:
                limit[tile] = room[tile] if self.contested(tile) else 0 if self.sent[tile] else 1
        while True:
            plans, left = {}, dict(room)
            for index, goal in kept.items():
                unit, prov = travellers[index]
                route = self.routes(unit, prov["id"], (goal,)).get(goal)
                if route and left[goal] > 0:
                    plans[index] = goal, route[1]
                    left[goal] -= 1
            groups = defaultdict(list)
            for index, (goal, _) in plans.items():
                groups[goal].append(travellers[index][0])
            options = []
            for index, (unit, prov) in enumerate(travellers):
                if index in plans:
                    continue
                for goal, (cost, path) in self.routes(unit, prov["id"], limit).items():
                    if goal not in self.battles or supply is None or supply.improves_reinforcement(unit, self.world.id_to_province[goal]):
                        options.append((cost + self.penalty[goal], index, str(goal), goal, path))
            for _, index, _, goal, path in sorted(options, key=lambda option: option[:3]):
                if index not in plans and len(groups[goal]) < limit[goal]:
                    plans[index] = goal, path
                    groups[goal].append(travellers[index][0])

            judged = set()
            for index, (goal, path) in plans.items():
                unit = travellers[index][0]
                if index not in kept or len(path) <= queries.unit_movement_speed(unit):
                    judged.add(goal)
            short = [goal for goal in judged if not self.holds(goal, self.sent[goal] + groups[goal])]
            if not short:
                return plans
            for goal in short:
                limit.pop(goal, None)
                kept = {index: tile for index, tile in kept.items() if tile != goal}


class _Front:
    """One stretch of a nation's border with its enemies, and the strength it needs."""

    def __init__(self, tiles):
        self.tiles = tiles
        self.marches = {}  # {tile: land steps to the front} without entering enemy land
        self.held = 0.0  # Strength of this nation's and its friends' units near the front
        self.missing = 0.0  # Strength still wanted, less what is already on its way
        self.spare = 0.0  # Strength near the front beyond what it needs

    def join(self, strength):
        """Books units of `strength` that are on their way."""
        self.missing -= strength


class _QuietBorder:
    """This nation's border with one neighbor that could attack it, and the strength on both sides."""

    def __init__(self, tiles, ours, theirs, ratio):
        self.tiles = tiles
        self.ours, self.theirs, self.ratio = ours, theirs, ratio

    def threatened(self, leaving=0.0):
        """Whether the neighbor is a threat once units of `leaving` strength have left."""
        return self.theirs > self.ratio * max(0.0, self.ours - leaving)

    @property
    def missing(self):
        """The strength that would end the threat."""
        return max(0.0, self.theirs / self.ratio - self.ours)

    def join(self, strength):
        """Books units of `strength` that are on their way."""
        self.ours += strength


class Redeployment:
    """Which fronts are short of units, and the units elsewhere that can go there.

    Front tiles within AI_RETREAT_NEARBY_TURNS steps of each other are one
    front. It needs AI_FRONT_STRENGTH_MARGIN times the strength of the visible
    enemies that could reach it within AI_FRONT_REACH_TURNS, aircraft included.

    FrontGuard answers the same question for each tile and the next turn. This
    looks further, so units leave for a front many turns away in time.

    A quiet border keeps its guards only against neighbors that are a threat
    (_QuietBorder): those that could declare war (_may_attack) and are strong
    enough at the border. That uses only what a player could see.
    """

    def __init__(self, context, ai_name, units_info, ctx, reserved, water_ids, neighbor_ids):
        self.context, self.ai_name, self.units_info = context, ai_name, units_info
        self.ctx, self.reserved = ctx, reserved
        self.water_ids, self.neighbor_ids = water_ids, neighbor_ids
        self.world = world_for(context)
        self.land_ids = neighbor_ids.keys() - water_ids
        self.crossings = ctx["crossings"]
        self.fronts = self._find_fronts()
        self.borders = []
        self.hostiles = ai_movement_paths.hostile_positions(context, ai_name, ctx.get("predicted_hostile", ())) if self.fronts else []
        if self.fronts:
            self._measure()
            self.borders = self._quiet_borders()

    def _find_fronts(self):
        guard = self.ctx["front"]
        left = (self.ctx["war_borders"] | guard.tiles) - guard.given_up
        fronts = []
        while left:
            joined = edge = {min(left, key=str)}
            while edge:
                near = {tile for tile, _ in queries.tiles_in_reach(edge, self.neighbor_ids.get, ai_tuning.AI_RETREAT_NEARBY_TURNS,
                                                                   self.land_ids.__contains__)}
                edge = (near & left) - joined
                joined = joined | edge
            left = left - joined
            fronts.append(_Front(frozenset(joined)))
        return fronts

    def _measure(self):
        world = ai_world.for_screen(self.context)
        turns = ai_tuning.AI_FRONT_REACH_TURNS
        friends = [(unit, prov["id"]) for side in sorted({self.ai_name, *self.ctx["friendly_nations"]})
                   for unit, prov in world.units_by_side.get(side, ()) if unit.get("health", 0) > 0 and ai_movement_paths.holds_land(self.context, unit)]
        for front in self.fronts:
            reach = dict(queries.tiles_in_reach(front.tiles, self.neighbor_ids.get, None, self.land_ids.__contains__))
            front.marches = dict(queries.tiles_in_reach(
                front.tiles, self.neighbor_ids.get, None,
                lambda tile: tile in self.crossings.route_ids and tile not in self.water_ids and not self.crossings.hostile(tile)))
            threat = 0.0
            for unit, tile in self.hostiles:
                if ai_movement_paths.holds_land(self.context, unit) and reach.get(tile, inf) <= queries.unit_movement_speed(unit) * turns:
                    threat += queries.calculate_unit_strength(unit)
            threat += self._aircraft_over(front.tiles)
            front.held = sum(queries.calculate_unit_strength(unit) for unit, tile in friends
                             if reach.get(tile, inf) <= queries.unit_movement_speed(unit) * turns)
            front.missing = max(0.0, threat * ai_tuning.AI_FRONT_STRENGTH_MARGIN - front.held)
            if not front.missing and self._secure(front):
                front.spare = front.held - (threat + self._unseen(front)) * ai_tuning.AI_FRONT_STRENGTH_MARGIN

    def _aircraft_over(self, tiles):
        """The strength of the visible enemy aircraft that could strike any of `tiles`."""
        return sum(queries.calculate_unit_strength(unit) for unit, base in self.hostiles
                   if queries.is_air_unit(unit, context=self.context) and any(
                       queries.air_target_in_range(self.context, unit, self.world.id_to_province[base], "AIR_ATTACK", tile) for tile in tiles))

    def _secure(self, front):
        """Whether this nation is losing no fight and lacks no guard on `front`."""
        guard = self.ctx["front"]
        beside = {near for tile in front.tiles for near in self.neighbor_ids.get(tile, ())}
        return not (front.tiles & set(self.ctx["lost_battles"]) or beside & guard.given_up or any(guard.shortfall(tile) for tile in front.tiles))

    def _unseen(self, front):
        """The strength this nation believes the enemies at `front` have out of its sight. All of it could be near."""
        world, nations = ai_world.for_screen(self.context), self.world.nation_data
        enemies = {self.world.id_to_province[near].get("owner") for tile in front.tiles for near in self.neighbor_ids.get(tile, ())
                   if near not in self.water_ids and self.crossings.hostile(near)}
        return sum(world.unseen_military(self.ai_name, enemy) for enemy in sorted(enemies & nations.keys()))

    def _may_attack(self, neighbor):
        """Whether `neighbor` could declare war on this nation. A puppet's wars are its master's."""
        world, nations = ai_world.for_screen(self.context), self.world.nation_data
        rival = nations.get(neighbor, {}).get("master") or neighbor
        if rival in self.crossings.friends or rival not in nations or queries.has_active_truce(rival, self.ai_name, nations):
            return False
        if not queries.get_scenario_flag("casus_belli_required", c.DEFAULT_CASUS_BELLI, self.world.scenario_settings):
            return True
        return (world.claim_pressure[(self.ai_name, rival)] > 0
                or any(queries.are_in_same_faction(rival, enemy, nations) for enemy in queries.get_enemies(self.ai_name, nations)))

    def _quiet_borders(self):
        world, nations = ai_world.for_screen(self.context), self.world.nation_data
        borders = []
        for neighbor in sorted(world.neighbors[self.ai_name]):
            if queries.are_at_war(self.ai_name, neighbor, nations) or not self._may_attack(neighbor):
                continue
            ours, theirs = world.perceived_border_strength(self.ai_name, neighbor)
            hostile = (world.claim_pressure[(self.ai_name, neighbor)] > 0
                       or world.relation(neighbor, self.ai_name) <= ai_tuning.AI_THREAT_BAD_RELATION)
            tiles = {tile for tile in world.border_tiles[frozenset((self.ai_name, neighbor))]
                     if self.world.id_to_province[tile].get("owner") == self.ai_name}
            borders.append(_QuietBorder(tiles, ours, theirs, ai_tuning.AI_THREAT_HOSTILE_RATIO if hostile else c.AI_WAR_STRENGTH_THRESHOLD))
        return borders

    def short(self):
        return [front for front in self.fronts if front.missing > 0]

    def _near(self, unit, tile):
        """Whether `unit` on `tile` already counts as held by a front."""
        reach = queries.unit_movement_speed(unit) * ai_tuning.AI_FRONT_REACH_TURNS
        return any(front.marches.get(tile, inf) <= reach for front in self.fronts)

    def _free(self, unit, prov):
        """Whether no fight, order, wound or supply route keeps `unit` where it is."""
        order = unit.get("order") or {}
        supply = self.ctx.get("supply")
        return (id(unit) not in self.reserved and ai_movement_paths.holds_land(self.context, unit) and not ai_movement_paths.is_wounded(unit)
                and order.get("type") in (None, "MOVE") and not order.get("path") and queries.unit_movement_speed(unit) > 0
                and prov["id"] not in self.crossings.battles and (supply is None or prov["id"] not in supply.critical)
                and not queries.unit_is_air_drop_recovering(unit)
                and not queries.is_nation_in_combat_here(self.ai_name, prov, self.world.nation_data))

    def _march(self, unit, prov, distances):
        """Orders this turn's steps down `distances`. False if no legal step gets closer."""
        can_step = queries.unit_move_step_check(unit, self.world.nation_data, context=self.context)
        here, path = prov["id"], []
        while len(path) < queries.unit_movement_speed(unit):
            closer = [tile for tile in self.neighbor_ids.get(here, ()) if distances.get(tile, inf) < distances.get(here, inf)
                      and can_step(self.world.id_to_province[here], self.world.id_to_province[tile])]
            if not closer:
                break
            here = min(closer, key=lambda tile: (distances[tile], self.ctx["target_stacks"].get(tile, 0), str(tile)))
            path.append(here)
        if not path or not ai_movement_paths.order_move(self.context, self.ai_name, prov, unit, path):
            return False
        self.reserved.add(id(unit))
        ai_front_guard.book_reserved_land_order(self.ctx.get("supply"), self.ctx, unit, prov, path)
        return True

    def fill_fronts(self):
        """Sends units from the rear and from quiet borders to the fronts that are short, the soonest there first.

        A guard goes only if no neighbor becomes a threat without it. A quiet
        border that nobody could attack then stops drawing new guards.
        """
        short = self.short()
        if not short:
            return
        quiet = self.ctx["peace_borders"] - self.ctx["war_borders"]
        options = []
        for index, (unit, prov) in enumerate(self.units_info):
            tile = prov["id"]
            if not self._free(unit, prov) or self._near(unit, tile):
                continue
            for order, front in enumerate(short):
                if tile in front.marches:
                    options.append((ceil(front.marches[tile] / queries.unit_movement_speed(unit)), index, order))
        for _, index, order in sorted(options):
            front = short[order]
            unit, prov = self.units_info[index]
            if front.missing <= 0 or id(unit) in self.reserved:
                continue
            strength = queries.calculate_unit_strength(unit)
            guarded = [border for border in self.borders if prov["id"] in border.tiles]
            if any(border.threatened(strength) for border in guarded):
                continue
            if self._march(unit, prov, front.marches):
                front.missing -= strength
                for border in guarded:
                    border.ours -= strength
        exposed = {tile for border in self.borders if border.theirs > 0 for tile in border.tiles}
        dropped = quiet - exposed
        self.ctx["target_destinations"][:] = [tile for tile in self.ctx["target_destinations"] if tile not in dropped]
        self.crossings.tiles -= dropped

    def send_spares(self):
        """Sends what secure fronts do not need to those that are short, then to the borders under threat.

        A long march starts before the other war is won, or the units arrive too
        late. While no front is short, units on a threatened border stay there,
        and idle units in the rear also go to one.
        """
        spare = {}
        idle = []
        guard = self.ctx["front"]
        staying = defaultdict(int)
        for unit, prov in self.units_info:
            if ai_movement_paths.holds_land(self.context, unit) and not (unit.get("order") or {}).get("path"):
                staying[prov["id"]] += 1
        for unit, prov in self.units_info:
            tile = prov["id"]
            if not self._free(unit, prov) or id(unit) in guard.guards(tile):
                continue
            if self._near(unit, tile):
                front = min(self.fronts, key=lambda front: front.marches.get(tile, inf))
                if front.spare > 0:
                    spare[id(unit)] = front
                    idle.append((unit, prov))
            elif tile not in self.ctx["peace_borders"]:
                idle.append((unit, prov))
        goals = [(front, front.marches) for front in self.short()]
        if not goals:
            for unit, prov in self.units_info:
                if self._free(unit, prov) and prov["id"] in self.ctx["peace_borders"] and any(
                        prov["id"] in border.tiles and border.threatened(queries.calculate_unit_strength(unit)) for border in self.borders):
                    self.reserved.add(id(unit))
            threats = sorted((border for border in self.borders if border.threatened()), key=lambda border: border.ours / border.theirs)
            for border in threats:
                goals.append((border, dict(queries.tiles_in_reach(
                    border.tiles, self.neighbor_ids.get, None,
                    lambda tile: tile in self.crossings.route_ids and tile not in self.water_ids and not self.crossings.hostile(tile)))))
        for goal, marches in goals:
            options = sorted((ceil(marches[prov["id"]] / queries.unit_movement_speed(unit)), index)
                             for index, (unit, prov) in enumerate(idle) if prov["id"] in marches)
            for _, index in options:
                if goal.missing <= 0:
                    break
                unit, prov = idle[index]
                strength = queries.calculate_unit_strength(unit)
                front = spare.get(id(unit))
                if id(unit) in self.reserved or (front is not None and (front.spare < strength or staying[prov["id"]] <= 1)):
                    continue
                if self._march(unit, prov, marches):
                    staying[prov["id"]] -= 1
                    goal.join(strength)
                    if front is not None:
                        front.spare -= strength

    def way_home(self, unit, start):
        """(front, landing tile, path) to the front that is short and soonest reached by sea, or None.

        `unit` is a land unit or a convoy at `start`. It lands on this nation's
        own land and walks on from there. Time at sea counts
        AI_SEA_PATH_PENALTY_MULTIPLIER times, as in every other choice between
        land and sea.
        """
        ashore = self.crossings.ashore(unit)
        convoy = unit
        if not unit.get("type", "").startswith("Convoy"):
            convoy = unit.copy()
            queries.load_transport(convoy, "Convoy", context=self.context)
        sailing = max(1, queries.unit_movement_speed(convoy))
        marching = max(1, queries.unit_movement_speed(ashore))
        options = []
        if short := self.short():
            sea = dict(queries.tiles_in_reach((start,), self.neighbor_ids.get, None, self.crossings.sea_ids.__contains__))
            for prov in ai_world.for_screen(self.context).provs_by_owner.get(self.ai_name, ()):
                tile = prov["id"]
                if not prov.get("is_coastal") or tile in self.crossings.battles or tile == start:
                    continue
                crossing = min((sea[near] for near in self.neighbor_ids.get(tile, ()) if near in sea and near in self.water_ids), default=None)
                if crossing is None:
                    continue
                for index, front in enumerate(short):
                    if tile in front.marches:
                        time = ceil((crossing + 1) / sailing) * ai_tuning.AI_SEA_PATH_PENALTY_MULTIPLIER + ceil(front.marches[tile] / marching)
                        options.append((time, str(tile), index, tile))
        for _, _, index, tile in sorted(options):
            route = self.crossings.routes(convoy, start, (tile,)).get(tile)
            if route:
                return short[index], tile, route[1]
        return None

    def unneeded(self, travellers, plans):
        """The indices in `plans` ({index: (goal, path)}) that landings on enemy land can do without while a front is short.

        A landing keeps a full front rank, and AI_FRONT_STRENGTH_MARGIN times
        the strength of the visible enemies that could attack it, aircraft
        included, because fire support and hidden enemies are not in the
        forecast. A fight that has started keeps everyone.
        """
        extra = []
        if not self.short():
            return extra
        groups = defaultdict(list)
        for index, (goal, path) in plans.items():
            if self.crossings.hostile(goal) and goal not in self.crossings.battles:
                groups[goal].append((len(path), index))
        for goal, group in groups.items():
            enemies = sum(map(queries.calculate_unit_strength, self.crossings.threats(goal))) + self._aircraft_over((goal,))
            units = list(self.crossings.sent[goal])
            for _, index in sorted(group):
                strength = sum(queries.calculate_unit_strength(self.crossings.ashore(unit)) for unit in units)
                if (len(units) >= queries.typical_lane_slots() and strength >= enemies * ai_tuning.AI_FRONT_STRENGTH_MARGIN
                        and self.crossings.holds(goal, units)):
                    extra.append(index)
                else:
                    units.append(travellers[index][0])
        return extra

    def recall_stranded(self):
        """Sends idle units home that cannot walk to any front or enemy land.

        They board on a coast, or walk to one. At least one unit stays on each
        tile. Coasts in danger already have their guards (reserve_coastal_guards).
        """
        if not self.short():
            return
        ashore = defaultdict(int)
        for unit, prov in self.units_info:
            if ai_movement_paths.holds_land(self.context, unit) and not (unit.get("order") or {}).get("path"):
                ashore[prov["id"]] += 1
        shores = {}
        for unit, prov in self.units_info:
            start = prov["id"]
            if not self._free(unit, prov) or ashore[start] <= 1 or any(start in front.marches for front in self.fronts):
                continue
            joined = self.crossings.walkable(start)
            if any(near not in self.water_ids and self.crossings.hostile(near) for tile in joined for near in self.neighbor_ids.get(tile, ())):
                continue
            strength = queries.calculate_unit_strength(unit)
            if prov.get("is_coastal"):
                home = self.way_home(unit, start)
                if home is None:
                    continue
                try:
                    ai_movement_paths.give_order(self.context, self.ai_name, prov, unit, {"type": "CONVERT", "turns_left": 1, "to": "Convoy"})
                except ValueError:
                    continue
                self.reserved.add(id(unit))
                home[0].missing -= strength
            else:
                if joined not in shores:
                    coast = [tile for tile in joined if self.world.id_to_province[tile].get("is_coastal")]
                    shores[joined] = dict(queries.tiles_in_reach(coast, self.neighbor_ids.get, None, joined.__contains__))
                if not self._march(unit, prov, shores[joined]):
                    continue
            ashore[start] -= 1
