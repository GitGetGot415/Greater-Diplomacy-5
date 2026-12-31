"""Repair, rotation, and other orders that restore units away from the fight."""

from data.state_access import world_for
from map_logic.ai import ai_movement_paths, ai_retreat, ai_tuning, ai_world
from data import queries
from map_logic.actions import unit_actions
from map_logic.system32 import combat_rules


def repair_havens(context, ai_name, my_provs):
    """Factories where repairs can start, including factories on the front line."""
    return {province["id"] for province in my_provs
            if not unit_actions.repair_site_error(context, ai_name, province)}


def _march_havens(havens, ctx):
    """The subset of `havens` worth walking a wounded unit to.

    Marching is a choice about where to be, so here the war border does matter:
    arriving somewhere that is about to be attacked is the situation the unit
    was sent away from. Deciding this at the destination rather than in
    repair_havens is what keeps a unit already standing on a front-line factory
    free to repair where it is.
    """
    return havens - ctx["war_borders"]


def _port_havens(context, ai_name, march_targets):
    """The march targets a warship can sail into: friendly coastal factories."""
    world_state = world_for(context)
    return {p_id for p_id in march_targets
            if world_state.id_to_province[p_id].get("is_coastal", False)
            and queries.can_ships_enter(ai_name, world_state.id_to_province[p_id],
                                        world_state.nation_data)}


def start_repair(context, ai_name, province, unit):
    try:
        unit_actions.apply_action(context, ai_name, province, unit, {"type": "REPAIR"}, authority="ai")
    except ValueError:
        return False
    unit.pop("repair_trip", None)
    return True


def repair_docked_warships(context, ai_name, units_info):
    """Book affordable peacetime naval repairs before recruitment spends the stockpile."""
    candidates = [(unit, province) for unit, province in units_info
                  if province.get("owner") == ai_name and province.get("is_coastal", False)
                  and 0 < queries.unit_health_fraction(unit) < ai_tuning.AI_REPAIR_ON_SITE_FRACTION
                  and ai_movement_paths.is_combat_ship(unit.get("type", ""), context=context)
                  and ai_movement_paths.can_replan_unit(context, unit)]
    havens = repair_havens(context, ai_name, (province for _, province in candidates))
    for unit, province in candidates:
        if province["id"] in havens:
            start_repair(context, ai_name, province, unit)


def _may_leave_the_line(context, ai_name, unit, prov, ctx):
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
    friendly_nations = ctx["friendly_nations"]
    return any(u.get("owner") in friendly_nations and u is not unit
               for u in prov.get("units", ()))


def _wounded_who_can_leave(context, ai_name, units_info):
    """Wounded units that may walk out of a battle without uncovering its front.

    Per battle tile: the nation must keep enough units on the tile to fill the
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
                and queries.is_nation_in_combat_here(ai_name, prov, nation_data)):
            tiles.setdefault(prov["id"], (prov, []))[1].append(unit)

    leavers = set()
    for prov, wounded in tiles.values():
        everyone = [u for u in prov.get("units", ())
                    if queries.get_unit_combat_owner(u) == ai_name and u.get("health", 0) > 0]
        battle = combat_rules.build_battle([prov.get("units", ())], nation_data,
                                           terrain=prov.get("terrain"))
        spare = len(everyone) - combat_rules.slots_held(battle, ai_name)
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


def assign_maintenance_orders(context, ai_name, units_info, ctx,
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
    world_state = world_for(context)
    world = ai_world.for_screen(context)
    unit_library = queries.get_unit_library(context)
    path_cache = {}
    entry_cache = {}
    tech_tree = queries.get_tech_tree(context)
    naval_repair_trip_cutoff = (ai_tuning.AI_REPAIR_HEALTH_FRACTION
                                if queries.get_enemies(ai_name, world_state.nation_data)
                                else ai_tuning.AI_REPAIR_ON_SITE_FRACTION)

    war_borders = ctx["war_borders"]
    active_battles = ctx["active_battles"]
    unsafe_waters = ctx["unsafe_waters"]
    target_assignments = ctx["target_assignments"]
    havens = ctx["repair_havens"]
    supply = ctx.get("supply")
    march_targets = _march_havens(havens, ctx)
    port_targets = _port_havens(context, ai_name, march_targets)
    leavers = _wounded_who_can_leave(context, ai_name, units_info)
    trip_tiles = set(allowed_prov_ids) - set(active_battles)
    ship_trip_tiles = trip_tiles.difference(unsafe_waters) if unsafe_waters else trip_tiles

    def route(unit, curr_id, targets, is_ship):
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
        if supply and not is_ship:
            best_supply = max(supply.quality(unit, tile) for tile in targets)
            best_targets = {tile for tile in targets if supply.quality(unit, tile) == best_supply}
            if best_targets != targets:
                best_path = route(unit, curr_id, best_targets, is_ship)
                if best_path:
                    return best_path
        path = ai_movement_paths.bfs_nearest_target(
            context, unit, curr_id, set(targets), ship_trip_tiles if is_ship else trip_tiles, target_assignments,
            water_ids=water_ids, neighbor_ids=neighbor_ids, path_cache=path_cache, entry_cache=entry_cache)
        return path or None

    # Units already on a trip count against the cap, so a nation cannot send
    # its whole army back one turn at a time. The cap scales with the army.
    trips = sum(1 for unit, _prov in units_info if unit.get("repair_trip") is not None)
    trip_cap = max(1, int(len(units_info) * ai_tuning.AI_MAX_REPAIR_TRIP_SHARE))

    remaining = []
    reserved = ctx.get("reserved_units", set())
    for unit, prov in units_info:
        if id(unit) in reserved:
            remaining.append((unit, prov))
            continue
        curr_id = prov["id"]
        in_combat = queries.is_nation_in_combat_here(ai_name, prov, world_state.nation_data)
        speed = queries.unit_movement_speed(unit)
        u_type = unit.get("type", "")
        is_convoy = u_type.startswith("Convoy")
        is_naval_combatant = ai_movement_paths.is_combat_ship(u_type, context=context)
        travels = not is_convoy
        trip_targets = port_targets if is_naval_combatant else march_targets
        trip_cutoff = naval_repair_trip_cutoff if is_naval_combatant else ai_tuning.AI_REPAIR_HEALTH_FRACTION

        # --- a trip already under way ---------------------------------------
        trip = unit.get("repair_trip")
        if trip is not None:
            if queries.unit_health_fraction(unit) >= ai_tuning.AI_REPAIR_ON_SITE_FRACTION or trip not in havens:
                # Healed on the way, or the destination was taken, overrun, or
                # lost its industry while the unit was still walking to it.
                unit.pop("repair_trip", None)
                trips -= 1
            elif curr_id == trip:
                if start_repair(context, ai_name, prov, unit):
                    trips -= 1
                    continue
            else:
                path = route(unit, curr_id, {trip}, is_naval_combatant)
                if path and ai_movement_paths.order_move(context, ai_name, prov, unit, path[:speed]):
                    if supply:
                        supply.book(unit, path[:speed])
                    continue
                # The way home is cut. Fight where it stands.
                unit.pop("repair_trip", None)
                trips -= 1

        if in_combat:
            # Out of the fight first, then home from the retreat tile.
            if id(unit) in leavers and trips < trip_cap:
                tile = ai_retreat.retreat_tile(context, ai_name, unit, prov, ctx["friendly_nations"],
                                               unsafe_waters, havens, supply, ctx.get("predicted_occupied", frozenset()))
                if tile is not None and ai_movement_paths.order_move(context, ai_name, prov, unit, [tile]):
                    if supply:
                        supply.book(unit, [tile])
                    home = route(unit, tile, trip_targets, is_naval_combatant)
                    if home or tile in havens:
                        unit["repair_trip"] = tile if tile in havens else home[-1]
                        trips += 1
                    continue
            remaining.append((unit, prov))
            continue

        # --- repair, here or at home -----------------------------------------
        wants_repair = False
        if curr_id in havens:
            if queries.unit_health_fraction(unit) < ai_tuning.AI_REPAIR_ON_SITE_FRACTION:
                wants_repair = True
                if start_repair(context, ai_name, prov, unit):
                    continue
        elif (travels
                and trip_targets
                and trips < trip_cap
                and queries.unit_health_fraction(unit) < trip_cutoff
                and ((is_naval_combatant and curr_id in water_ids)
                     or _may_leave_the_line(context, ai_name, unit, prov, ctx))):
            path = route(unit, curr_id, trip_targets, is_naval_combatant)
            if path and ai_movement_paths.order_move(context, ai_name, prov, unit, path[:speed]):
                if supply:
                    supply.book(unit, path[:speed])
                unit["repair_trip"] = path[-1]
                trips += 1
                continue

        # --- upgrade, if it has nothing better to do -------------------------
        # Quiet rear tiles as well as quiet borders. Reading this as "on a peace
        # or coastal border" excluded every interior province -- which is
        # exactly where a nation's factories and their garrisons are, so the one
        # unit in the country with nothing to do all game could never upgrade.
        is_quiet = curr_id not in war_borders and curr_id not in active_battles
        is_near_battle = any(n in active_battles for n in prov.get("neighbors", ()))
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
        is_idle = (not is_naval_combatant and curr_id in havens
                  and not ai_movement_paths.is_guest(ai_name, unit)
                  and is_quiet and not is_near_battle
                  and not wants_repair
                  and target_assignments.get(curr_id, 0) <= 1)

        if is_idle:
            target = world.upgrade_target(ai_name, u_type, unit_library, tech_tree)
            if target:
                unit_actions.apply_action(context, ai_name, prov, unit, {"type": "UPGRADE", "turns_left": 1,
                                 "target_type": target, "refund": {}}, authority="ai")
                continue

        remaining.append((unit, prov))

    units_info[:] = remaining


def rotate_damaged_units(context, ai_name, active_battles, commanders=None):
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
    commanders = (ai_name,) if commanders is None else commanders
    for prov_id in active_battles:
        province = world_state.id_to_province.get(prov_id)
        if not province:
            continue

        mine = [u for u in province.get("units", ())
                if queries.unit_command_country(u, world_state.nation_data) in commanders
                and queries.unit_planning_country(context, u) == ai_name
                and not queries.is_tactical_player_unit(context, u)
                and not queries.unit_is_air_drop_recovering(u)]
        if len(mine) < 2:
            continue

        # Last turn's stances go before the measurement, not after it. Read the
        # other way round this ratcheted: build_battle saw the units already
        # held back, slots_held answered with the allowance that left, spare was
        # recomputed from that smaller number, and the reserve could only ever
        # grow. A nation pushed down once never climbed back -- three of the
        # four short fronts in saves/province 907 are stuck there.
        for unit in mine:
            unit.pop("combat_stance", None)

        battle = combat_rules.build_battle(
            [province.get("units", ())], world_state.nation_data,
            terrain=province.get("terrain"))
        # Anything past the slots is standing in reserve regardless, so that is
        # exactly how many units can be held back without leaving one empty.
        # The worst-hurt go first.
        for unit in combat_rules.rotation_reserves(battle, ai_name, mine):
            unit["combat_stance"] = "RESERVE"
