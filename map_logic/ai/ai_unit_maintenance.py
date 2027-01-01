"""Repair, rotation, and other orders that restore units away from the fight."""

from data.state_access import world_for
from map_logic.ai import ai_movement_paths, ai_retreat, ai_tuning, ai_world
from data import queries
from map_logic.actions import unit_actions
from map_logic.system32 import combat_rules


def repair_havens(context, ai_country, my_provs):
    """Factories where repairs can start, including factories on the front line."""
    return {province["id"] for province in my_provs
            if not unit_actions.repair_site_error(context, ai_country, province)}


def _march_havens(havens, ctx):
    """The subset of `havens` worth walking a wounded unit to.

    Marching is a choice about where to be, so here the war border does matter:
    arriving somewhere that is about to be attacked is the situation the unit
    was sent away from. Deciding this at the destination rather than in
    repair_havens is what keeps a unit already standing on a front-line factory
    free to repair where it is.
    """
    return havens - ctx["war_borders"]


def _port_havens(context, ai_country, march_targets):
    """The march targets a warship can sail into: friendly coastal factories."""
    world_state = world_for(context)
    return {p_id for p_id in march_targets
            if world_state.id_to_province[p_id].get("is_coastal", False)
            and queries.can_ships_enter(ai_country, world_state.id_to_province[p_id],
                                        world_state.nation_data)}


def start_repair(context, ai_country, province, unit):
    try:
        unit_actions.apply_action(context, ai_country, province, unit, {"type": "REPAIR"}, authority="ai")
    except ValueError:
        return False
    unit.pop("repair_trip", None)
    return True


def repair_docked_warships(context, ai_country, units_info):
    """Book affordable peacetime naval repairs before recruitment spends the stockpile."""
    candidates = [(unit, province) for unit, province in units_info
                  if province.get("owner") == ai_country and province.get("is_coastal", False)
                  and 0 < queries.unit_health_fraction(unit) < ai_tuning.AI_REPAIR_ON_SITE_FRACTION
                  and ai_movement_paths.is_combat_ship(unit.get("type", ""), context=context)
                  and ai_movement_paths.can_replan_unit(context, unit)]
    havens = repair_havens(context, ai_country, (province for _, province in candidates))
    for unit, province in candidates:
        if province["id"] in havens:
            start_repair(context, ai_country, province, unit)


def _may_leave_the_line(unit, prov, ctx):
    """Whether this wounded unit can be spared for the trip to a factory.

    The repair trip deliberately takes a unit away from the war, so it must
    never open a hole: the last unit on a tile is that tile's defence and
    stays. A unit in a battle is decided by _wounded_who_can_leave, which asks
    whether the front stays covered.

    A war border, or a tile next to a battle, used to keep every unit on it.
    That kept the wounded where they were most needed to be gone: a stack that
    fell back from a lost battle stood next to it, could not leave, and was
    sent straight back in.
    """
    if prov["id"] in ctx["active_battles"]:
        return False
    friendly_countries = ctx["friendly_countries"]
    return any(u.get("owner") in friendly_countries and u is not unit
               for u in prov.get("units", ()))


def _wounded_who_can_leave(context, ai_country, units_info):
    """Wounded units that may walk out of a battle without uncovering its front.

    Per battle tile: the country must keep enough units on the tile to fill the
    front slots it holds now (combat_rules.slots_held), and at least one of the
    units that stay must not be wounded. The most wounded leave first. Returns
    the leavers' ids.
    """
    world_state = world_for(context)
    nation_data = world_state.nation_data
    tiles = {}
    for unit, prov in units_info:
        if (ai_movement_paths.is_wounded(unit) and not unit.get("type", "").startswith("Convoy")
                and not queries.unit_is_air_drop_recovering(unit)
                and queries.is_country_in_combat_here(ai_country, prov, nation_data)):
            tiles.setdefault(prov["id"], (prov, []))[1].append(unit)

    leavers = set()
    for prov, wounded in tiles.values():
        everyone = [u for u in prov.get("units", ())
                    if queries.get_unit_combat_owner(u) == ai_country and u.get("health", 0) > 0]
        battle = combat_rules.build_battle([prov.get("units", ())], nation_data,
                                           terrain=prov.get("terrain"))
        spare = len(everyone) - combat_rules.slots_held(battle, ai_country)
        staying = list(everyone)
        for unit in sorted(wounded, key=queries.unit_health_fraction):
            if spare <= 0:
                break
            rest = [u for u in staying if u is not unit]
            if not any(not ai_movement_paths.is_wounded(u) for u in rest):
                break
            leavers.add(id(unit))
            staying = rest
            spare -= 1
    return leavers


class _MaintenanceOrders:
    """Sends the units of one country to repair or upgrade. Each step returns True when the unit has its order."""

    def __init__(self, context, ai_country, units_info, ctx, allowed_prov_ids, water_ids, neighbor_ids):
        self.context = context
        self.ai_country = ai_country
        self.ctx = ctx
        self.water_ids = water_ids
        self.neighbor_ids = neighbor_ids
        self.world_state = world_for(context)
        self.world = ai_world.for_screen(context)
        self.unit_library = queries.get_unit_library(context)
        self.path_cache = {}
        self.entry_cache = {}
        self.tech_tree = queries.get_tech_tree(context)
        self.naval_repair_trip_cutoff = (ai_tuning.AI_REPAIR_HEALTH_FRACTION
                                         if queries.get_enemies(ai_country, self.world_state.nation_data)
                                         else ai_tuning.AI_REPAIR_ON_SITE_FRACTION)

        self.war_borders = ctx["war_borders"]
        self.active_battles = ctx["active_battles"]
        self.unsafe_waters = ctx["unsafe_waters"]
        self.target_assignments = ctx["target_assignments"]
        self.havens = ctx["repair_havens"]
        self.supply = ctx.get("supply")
        self.march_targets = _march_havens(self.havens, ctx)
        self.port_targets = _port_havens(context, ai_country, self.march_targets)
        self.leavers = _wounded_who_can_leave(context, ai_country, units_info)
        self.trip_tiles = set(allowed_prov_ids) - set(self.active_battles)
        self.ship_trip_tiles = self.trip_tiles.difference(self.unsafe_waters) if self.unsafe_waters else self.trip_tiles

        # Units already on a trip count against the cap, so a country cannot send
        # its whole army back one turn at a time. The cap scales with the army.
        self.trips = sum(1 for unit, _prov in units_info if unit.get("repair_trip") is not None)
        self.trip_cap = max(1, int(len(units_info) * ai_tuning.AI_MAX_REPAIR_TRIP_SHARE))

    def route(self, unit, curr_id, targets, is_ship):
        """A trip to the nearest of `targets`, or None.

        A land unit walks overland only: a land route over water needs the
        CONVERT-to-Convoy dance _assign_unit_orders does for an invasion, and
        none of that is worth it to fix one division. A warship sails around
        visible enemy fleets. A convoy is a land unit mid-crossing that should
        finish the crossing first, so it never starts a trip. No trip passes
        through an active battle.
        """
        if not targets:
            return None
        if self.supply and not is_ship:
            best_supply = max(self.supply.quality(unit, tile) for tile in targets)
            best_targets = {tile for tile in targets if self.supply.quality(unit, tile) == best_supply}
            if best_targets != targets:
                best_path = self.route(unit, curr_id, best_targets, is_ship)
                if best_path:
                    return best_path
        path = ai_movement_paths.bfs_nearest_target(
            self.context, unit, curr_id, set(targets), self.ship_trip_tiles if is_ship else self.trip_tiles, self.target_assignments,
            water_ids=self.water_ids, neighbor_ids=self.neighbor_ids, path_cache=self.path_cache, entry_cache=self.entry_cache)
        return path or None

    def _move(self, unit, prov, path):
        if not ai_movement_paths.order_move(self.context, self.ai_country, prov, unit, path):
            return False
        if self.supply:
            self.supply.book(unit, path)
        return True

    def order_unit(self, unit, prov):
        if self._continue_trip(unit, prov):
            return True
        if queries.is_country_in_combat_here(self.ai_country, prov, self.world_state.nation_data):
            return self._leave_battle(unit, prov)
        return self._repair(unit, prov) or self._upgrade(unit, prov)

    def _continue_trip(self, unit, prov):
        curr_id = prov["id"]
        speed = queries.unit_movement_speed(unit)
        is_naval_combatant = ai_movement_paths.is_combat_ship(unit.get("type", ""), context=self.context)
        trip = unit.get("repair_trip")
        if trip is None:
            return False
        if queries.unit_health_fraction(unit) >= ai_tuning.AI_REPAIR_ON_SITE_FRACTION or trip not in self.havens:
            # Healed on the way, or the destination was taken, overrun, or
            # lost its industry while the unit was still walking to it.
            unit.pop("repair_trip", None)
            self.trips -= 1
        elif curr_id == trip:
            if start_repair(self.context, self.ai_country, prov, unit):
                self.trips -= 1
                return True
        else:
            path = self.route(unit, curr_id, {trip}, is_naval_combatant)
            if path and self._move(unit, prov, path[:speed]):
                return True
            # The way home is cut. Fight where it stands.
            unit.pop("repair_trip", None)
            self.trips -= 1
        return False

    def _leave_battle(self, unit, prov):
        is_naval_combatant = ai_movement_paths.is_combat_ship(unit.get("type", ""), context=self.context)
        trip_targets = self.port_targets if is_naval_combatant else self.march_targets
        # Out of the fight first, then home from the retreat tile.
        if id(unit) in self.leavers and self.trips < self.trip_cap:
            tile = ai_retreat.retreat_tile(self.context, self.ai_country, unit, prov, self.ctx["friendly_countries"],
                                           self.unsafe_waters, self.havens, self.supply, self.ctx.get("predicted_occupied", frozenset()))
            if tile is not None and self._move(unit, prov, [tile]):
                home = self.route(unit, tile, trip_targets, is_naval_combatant)
                if home or tile in self.havens:
                    unit["repair_trip"] = tile if tile in self.havens else home[-1]
                    self.trips += 1
                return True
        return False

    def _repair(self, unit, prov):
        """Repair here or start a trip home."""
        curr_id = prov["id"]
        speed = queries.unit_movement_speed(unit)
        is_naval_combatant = ai_movement_paths.is_combat_ship(unit.get("type", ""), context=self.context)
        trip_targets = self.port_targets if is_naval_combatant else self.march_targets
        trip_cutoff = self.naval_repair_trip_cutoff if is_naval_combatant else ai_tuning.AI_REPAIR_HEALTH_FRACTION
        if curr_id in self.havens:
            if queries.unit_health_fraction(unit) < ai_tuning.AI_REPAIR_ON_SITE_FRACTION:
                return start_repair(self.context, self.ai_country, prov, unit)
        elif (not unit.get("type", "").startswith("Convoy")
                and trip_targets
                and self.trips < self.trip_cap
                and queries.unit_health_fraction(unit) < trip_cutoff
                and ((is_naval_combatant and curr_id in self.water_ids)
                     or _may_leave_the_line(unit, prov, self.ctx))):
            path = self.route(unit, curr_id, trip_targets, is_naval_combatant)
            if path and self._move(unit, prov, path[:speed]):
                unit["repair_trip"] = path[-1]
                self.trips += 1
                return True
        return False

    def _upgrade(self, unit, prov):
        """Upgrade a unit that has nothing better to do."""
        curr_id = prov["id"]
        is_naval_combatant = ai_movement_paths.is_combat_ship(unit.get("type", ""), context=self.context)
        # Quiet rear tiles as well as quiet borders. Reading this as "on a peace
        # or coastal border" excluded every interior province -- which is
        # exactly where a country's factories and their garrisons are, so the one
        # unit in the country with nothing to do all game could never upgrade.
        is_quiet = curr_id not in self.war_borders and curr_id not in self.active_battles
        is_near_battle = any(n in self.active_battles for n in prov.get("neighbors", ()))
        # A unit that wanted repairing and could not afford it must not be sent
        # to upgrade instead: a completed UPGRADE order carries health across as a
        # *percentage*, so it would spend the turn and still be wounded, only
        # now wounded as a more expensive type.
        #
        # A haven is a factory tile of ours with no enemy on it, which is
        # exactly the pair of conditions the player's orders panel spells out as
        # "Needs Factory" and "In Combat". The AI used to skip that half of the
        # rule entirely and upgrade wherever a unit happened to be idle -- which
        # is how two American divisions re-equipped themselves to Infantry Type
        # 1943 while adrift in the sea off Spain in saves/HOW DO YOU LAUNCH
        # ARTILLERY FROM THE OCEAN.
        # A volunteer upgrades with its donor's research, so its host's plan never offers one.
        is_idle = (not is_naval_combatant and curr_id in self.havens
                  and not ai_movement_paths.is_guest(self.ai_country, unit)
                  and is_quiet and not is_near_battle
                  and queries.unit_health_fraction(unit) >= ai_tuning.AI_REPAIR_ON_SITE_FRACTION
                  and self.target_assignments.get(curr_id, 0) <= 1)

        if is_idle:
            target = self.world.upgrade_target(self.ai_country, unit["type"], self.unit_library, self.tech_tree)
            if target:
                unit_actions.apply_action(self.context, self.ai_country, prov, unit, {"type": "UPGRADE", "turns_left": 1,
                                 "target_type": target, "refund": {}}, authority="ai")
                return True

        return False


def assign_maintenance_orders(context, ai_country, units_info, ctx,
                              allowed_prov_ids, water_ids, neighbor_ids):
    """Sends wounded or idle units to repair or upgrade instead of a move order.

    Mirrors what a human player would click in the orders panel. Four triggers:

    - Wounded, and already standing somewhere it can be fixed: below
      ai_tuning.AI_REPAIR_ON_SITE_FRACTION health, on a haven (see repair_havens). A
      unit this hurt deals reduced damage now (see
      combat_rules.health_damage_multiplier), so it is worth less in the next
      fight than the same unit at full health -- fixing it is worth the turn.
    - Wounded, and not: below the harder ai_tuning.AI_REPAIR_HEALTH_FRACTION line it is
      worth the trip as well, so it is sent home. Land units march overland;
      warships sail to their own coastal factories (_port_havens), even when
      they are alone on a water tile. At peace warships use the on-site cutoff
      to start a repair trip.
    - Wounded, in a battle the rest of the stack can hold: it steps out to its
      best retreat tile and starts the trip from there (_wounded_who_can_leave).
    - Idle: on a quiet tile with no battle nearby and nothing else routed
      through it, with research holding a better version of its type. A unit
      that was going to do nothing this turn anyway loses nothing by upgrading.

    Chosen units are dropped from `units_info` in place, so _assign_unit_orders
    never reassigns them a move order this turn. Repairing and upgrading only
    block movement (c.ORDERS_BLOCKING_MOVEMENT) -- the unit is still standing on
    its tile and still fights if it is attacked -- so this never actually leaves
    a front unmanned, only unmoving for a turn.

    **The trip.** Repair requires industry on the tile a unit is standing on,
    so the AI walks wounded units to one. A unit that commits to the trip
    carries `unit["repair_trip"]`, which is a plain key rather than an order
    because _reset_orders_and_collect_units wipes orders every turn and the walk
    home takes several -- the unit would be re-tasked back to the front at the
    first junction. It is handled before anything else here, and dropped the
    moment it stops making sense.
    """
    orders = _MaintenanceOrders(context, ai_country, units_info, ctx, allowed_prov_ids, water_ids, neighbor_ids)
    reserved = ctx.get("reserved_units", set())
    units_info[:] = [(unit, prov) for unit, prov in units_info
                     if id(unit) in reserved or not orders.order_unit(unit, prov)]


def rotate_damaged_units(context, ai_country, active_battles, commanders=None):
    """Pulls shot-up units out of the front rank when a fresh one can take the slot.

    The only thing the lane model asks of a commander that movement cannot
    express. A reserve takes no damage, so a unit down to a
    fraction of its health is worth more waiting than standing -- but only if
    somebody healthier is behind it, since an empty slot is worse than a hurt one
    and an uncovered lane dissolves entirely.

    Without this the AI would field its casualties until they died while a human
    rotated theirs, which is a real edge and an invisible one.

    `commanders` are the countries whose units this pass may order. A human host
    is not one of them: its plan covers the volunteers and leaves its own units.
    """
    world_state = world_for(context)
    commanders = (ai_country,) if commanders is None else commanders
    for prov_id in active_battles:
        province = world_state.id_to_province.get(prov_id)
        if not province:
            continue

        mine = [u for u in province.get("units", ())
                if queries.unit_command_country(u, world_state.nation_data) in commanders
                and queries.unit_planning_country(context, u) == ai_country
                and not queries.is_tactical_player_unit(context, u)
                and not queries.unit_is_air_drop_recovering(u)]
        if len(mine) < 2:
            continue

        # Last turn's stances go before the measurement, not after it. Read the
        # other way round this ratcheted: build_battle saw the units already
        # held back, slots_held answered with the allowance that left, spare was
        # recomputed from that smaller number, and the reserve could only ever
        # grow. A country pushed down once never climbed back -- three of the
        # four short fronts in saves/province 907 are stuck there.
        for unit in mine:
            unit.pop("combat_stance", None)

        battle = combat_rules.build_battle(
            [province.get("units", ())], world_state.nation_data,
            terrain=province.get("terrain"))
        # Anything past the slots is standing in reserve regardless, so that is
        # exactly how many units can be held back without leaving one empty.
        # The worst-hurt go first.
        for unit in combat_rules.rotation_reserves(battle, ai_country, mine):
            unit["combat_stance"] = "RESERVE"
