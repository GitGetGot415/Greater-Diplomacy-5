"""Movement orders for AI countries: collecting the units, planning each country, and assigning the orders."""

from data.state_access import world_for, session_for
import data.constants as c
from map_logic.ai import (
    ai_air_orders,
    ai_front_guard,
    ai_movement_paths,
    ai_naval_orders,
    ai_order_workers,
    ai_redeployment,
    ai_retreat,
    ai_strike_orders,
    ai_supply,
    ai_tuning,
    ai_unit_maintenance,
    ai_world,
)
from data import queries
from map_logic.actions import unit_actions
from map_logic.system32 import combat_rules


def process_ai_unit_orders(context, *, countries=None):
    """Generates movement orders for AI-controlled units to balance borders, attack, or escort."""
    # Order generation only reads the diplomatic picture -- it writes unit orders
    # and nothing else -- so faction and alliance membership can be resolved once
    # for the whole pass instead of once per pathfinding edge.
    with queries.diplomacy_snapshot():
        _generate_unit_orders(context, countries=countries)


def _reset_orders_and_collect_units(context, ai_nations):
    """Clears every AI unit's movement order (so it rethinks its strategy every
    turn) and buckets units/provinces by owning nation.

    Standing multi-turn commitments survive. This pass runs a few lines after
    ai_construction in prepare_turn, and clearing unconditionally destroyed the
    DISBAND orders construction had just issued -- DISBAND is only executed
    later, in movement_processor, by which point the order was gone. The effect
    was that no AI unit had ever been disbanded: peacetime militia accumulated
    indefinitely and the obsolete-unit cull never ran once.

    A unit already committed is also skipped for order assignment, since it is
    busy; see _assign_unit_orders.

    An AI country's volunteers join their host's units, because the host has the
    enemies and the front. Their donor pays for repairs, so it books them here,
    before any country's plan can spend the same resources.
    """
    world = ai_world.for_screen(context)
    nation_units = {country: [] for country in ai_world.planning_countries(context, world, ai_nations)}
    nation_provs = {country: world.provs_by_owner.get(country, ()) for country in nation_units}

    for ai_name in ai_nations:
        # AIWorld already indexed both dimensions during the turn snapshot.
        # This avoids scanning every province once per AI nation, which becomes
        # the dominant cost when late-game unit counts are high.
        for unit, prov in world.units_by_owner.get(ai_name, ()):
            if (not ai_movement_paths.can_replan_unit(context, unit)
                    or not unit_actions.unit_permission(context, ai_name, unit, authority="ai")):
                continue

            # Clear old path so the AI can rethink its strategy every turn
            unit_actions.apply_action(context, ai_name, prov, unit,
                                      {"type": "MOVE", "path": []}, authority="ai")
            planner = queries.unit_planning_country(context, unit)
            if (planner != ai_name and prov.get("owner") == planner
                    and queries.unit_health_fraction(unit) < ai_tuning.AI_REPAIR_ON_SITE_FRACTION
                    and not unit_actions.repair_site_error(context, planner, prov)
                    and ai_unit_maintenance.start_repair(context, ai_name, prov, unit)):
                continue
            nation_units[planner].append((unit, prov))

    return nation_units, nation_provs


def _gather_enemies(context, ai_name):
    """This nation's current enemies, plus (if the scenario enables surprise
    attacks) anyone it has a war declaration queued or drafted against."""
    world_state = world_for(context)
    enemies = list(world_state.nation_data[ai_name].get("at_war_with", []))

    if queries.get_scenario_flag("surprise_attack", c.DEFAULT_SURPRISE_ATTACK,
                                 world_state.scenario_settings):
        queued = world_state.nation_data[ai_name].get("queued_ai_actions", [])
        pending_wars = [q["target"] for q in queued if q.get("action") == "WAR_DECLARATION"]

        pending = world_state.nation_data[ai_name].get("pending_diplomacy", {})
        for target, info in pending.items():
            if isinstance(info, dict) and info.get("action") == "WAR_DECLARATION":
                pending_wars.append(target)

        if pending_wars:
            enemies = list(set(enemies + pending_wars))

    return enemies


def _discover_borders_and_targets(context, ai_name, my_provs, enemies, friendly_nations):
    """Locates coastal/enemy/unclaimed tiles globally (for naval targeting and
    island hopping and distant-ally expeditions) and classifies each of this
    nation's own border provinces as a war, peace, or coastal border."""
    world_state = world_for(context)
    enemies = set(enemies).difference(c.UNPLAYABLE_NATIONS)
    war_borders = set()
    peace_borders = set()
    coastal_tiles = set()
    enemy_targets = set()
    all_enemy_coasts = set()
    enemy_coastal_waters = set()
    unclaimed_targets = set()
    all_unclaimed_coasts = set()
    expedition_targets = set()

    world = ai_world.for_screen(context)

    # Locate coastal provinces globally for naval targeting and island hopping.
    # The structural coastal index avoids revisiting inland provinces for each
    # AI nation; the legality and diplomacy decisions remain live queries.
    for prov in world.coastal_provinces:
        owner = prov.get("owner", "Unclaimed")

        if prov.get("is_coastal", False):
            if enemies and owner in enemies:
                all_enemy_coasts.add(prov["id"])

                # Patrol waters off the enemy coast. Supply blockades are scored separately.
                for n_id in prov.get("neighbors", []):
                    n_prov = world_state.id_to_province.get(n_id)
                    if n_prov and queries.is_water_province(n_prov):
                        enemy_coastal_waters.add(n_id)

            # Identify unclaimed islands globally
            elif owner in c.UNOWNED_LAND_OWNERS:
                all_unclaimed_coasts.add(prov["id"])

    if enemies:
        # 1. Reinforce allied battles.  Only combat provinces can satisfy this
        # condition, so avoid checking every map tile.
        for prov in world.combat_provinces:
            units_here = prov.get("units", [])
            if any(u.get("owner") in friendly_nations for u in units_here):
                # Ships join allies at sea only where they share an active enemy.
                if queries.is_water_province(prov) and not any(queries.are_at_war(ai_name, queries.get_unit_combat_owner(u), world_state.nation_data) for u in units_here):
                    continue
                expedition_targets.add(prov["id"])

        # 2. Reinforce allied borders touching mutual enemies.  The owner
        # index narrows this to provinces actually held by an enemy nation.
        # Sorted, because the order decides ties later and each worker process
        # would otherwise go through these names in its own order.
        for enemy in sorted(enemies):
            for prov in world.provs_by_owner.get(enemy, ()):
                for n_id in prov.get("neighbors", []):
                    n_prov = world_state.id_to_province.get(n_id)
                    if (n_prov and n_prov.get("owner") in friendly_nations
                            and n_prov.get("owner") != ai_name):
                        expedition_targets.add(prov["id"])
                        break

    for prov in my_provs:
        is_war_border = False
        is_peace_border = False
        if prov.get("is_coastal", False):
            coastal_tiles.add(prov["id"])

        for n_id in prov.get("neighbors", []):
            n_prov = world_state.id_to_province.get(n_id)
            if not n_prov: continue
            if queries.is_water_province(n_prov): continue

            n_owner = n_prov.get("owner", "Unclaimed")
            if n_owner in enemies:
                is_war_border = True
                enemy_targets.add(n_id)
            elif n_owner in c.UNOWNED_LAND_OWNERS:
                unclaimed_targets.add(n_id)
            elif n_owner != ai_name and n_owner not in c.UNPLAYABLE_NATIONS and not queries.are_in_same_faction(ai_name, n_owner, world_state.nation_data):
                is_peace_border = True

        if is_war_border:
            war_borders.add(prov["id"])
        elif is_peace_border:
            peace_borders.add(prov["id"])

    # A coast with no land border needs a guard only if something could land
    # on it. Guarding every one of them kept half of some armies on beaches no
    # enemy could reach (saves/runv3: 47 of the United States' 61 land units,
    # at war with nobody).
    naval_approaches = ai_movement_paths.threatened_coasts(context, ai_name, coastal_tiles, enemies)
    coastal_approaches = {tile: waters for tile, waters in naval_approaches.items()
                          if tile not in war_borders and tile not in peace_borders}

    return {
        "war_borders": war_borders,
        "peace_borders": peace_borders,
        "coastal_approaches": coastal_approaches,
        "naval_approaches": naval_approaches,
        "enemy_targets": enemy_targets,
        "all_enemy_coasts": all_enemy_coasts,
        "enemy_coastal_waters": enemy_coastal_waters,
        "unclaimed_targets": unclaimed_targets,
        "all_unclaimed_coasts": all_unclaimed_coasts,
        "expedition_targets": expedition_targets,
    }


def _track_battles_and_convoys(context, ai_name, units_info, friendly_nations, unsafe_waters,
                               all_enemy_coasts, enemy_coastal_waters, havens=frozenset(), supply=None,
                               attacks=None, avoid=frozenset(), health=None):
    """Finds active battles (and whether this nation is about to lose them, in
    which case its units fall back -- see retreat_tile), plus which convoys are
    in combat or near danger so the escort-priority weighting can protect them.

    Under Predictive AI, `attacks` are this turn's predicted attacks
    (_predicted_attacks). Such a tile is judged as a battle already: its units
    withdraw before a fight they would lose, or hold and draw reinforcements.
    `avoid` keeps retreats off the tiles known player orders reach. `health`
    is the expected health of units hit before the fight (see tile_is_lost).
    """
    attacks = attacks or {}
    world_state = world_for(context)
    friendly_convoys = set()
    convoy_in_combat = set()
    convoy_near_ship = set()
    convoy_near_coast = set()

    active_battles = set()
    lost_battles = set()

    for unit, prov in units_info:
        p_id = prov["id"]
        incoming = attacks.get(p_id, ())
        if incoming or queries.is_nation_in_combat_here(ai_name, prov, world_state.nation_data):
            if p_id not in active_battles and p_id not in lost_battles:
                reinforcements = ai_retreat.available_reinforcements(context, ai_name, prov, units_info)
                # A lost tile is only abandoned when somebody on it can get out;
                # with nowhere to run, the units fight it out as a battle.
                if ai_retreat.tile_is_lost(context, ai_name, prov, friendly_nations, reinforcements, incoming, health) and any(
                        ai_retreat.retreat_tile(context, ai_name, mine, prov, friendly_nations,
                                                unsafe_waters, havens, supply, avoid) is not None
                        for mine, here in units_info if here is prov):
                    lost_battles.add(p_id)
                else:
                    active_battles.add(p_id)

        if unit.get("type", "").startswith("Convoy"):
            friendly_convoys.add(p_id)
            # Escort AI: Determine how much danger the convoy is in
            if queries.is_nation_in_combat_here(ai_name, prov, world_state.nation_data):
                convoy_in_combat.add(p_id)
            else:
                near_ship = False
                near_coast = False
                for n_id in prov.get("neighbors", []):
                    if n_id in unsafe_waters:
                        near_ship = True
                    elif n_id in all_enemy_coasts or n_id in enemy_coastal_waters:
                        near_coast = True

                if near_ship:
                    convoy_near_ship.add(p_id)
                elif near_coast:
                    convoy_near_coast.add(p_id)

    return {
        "active_battles": active_battles,
        "lost_battles": lost_battles,
        "friendly_convoys": friendly_convoys,
        "convoy_in_combat": convoy_in_combat,
        "convoy_near_ship": convoy_near_ship,
        "convoy_near_coast": convoy_near_coast,
    }


def _build_target_assignments(units_info, borders, battles, at_war, capacity=None, *, water_ids, context):
    """Picks the destination sets (land and naval) this nation's units can be
    routed to, and tallies + weights how many units are already assigned to
    each one so orders spread out rather than piling onto one tile."""
    peace_borders = borders["peace_borders"]
    war_borders = borders["war_borders"]
    unclaimed_targets = borders["unclaimed_targets"]
    all_unclaimed_coasts = borders["all_unclaimed_coasts"]
    enemy_targets = borders["enemy_targets"]
    all_enemy_coasts = borders["all_enemy_coasts"]
    enemy_coastal_waters = borders["enemy_coastal_waters"]
    expedition_targets = borders["expedition_targets"]

    active_battles = battles["active_battles"]
    land_battles = active_battles - water_ids
    naval_expeditions = expedition_targets.intersection(water_ids).difference(active_battles, battles["lost_battles"]) if at_war else set()
    naval_battles = (active_battles & water_ids) | naval_expeditions
    friendly_convoys = battles["friendly_convoys"]
    convoy_in_combat = battles["convoy_in_combat"]
    convoy_near_ship = battles["convoy_near_ship"]
    convoy_near_coast = battles["convoy_near_coast"]

    # Ground units and convoys aim for land. Allied battles can also enter
    # through expedition_targets, so apply the restriction after combining them.
    ground_targets = unclaimed_targets | all_unclaimed_coasts | peace_borders | land_battles
    if at_war:
        ground_targets |= enemy_targets | all_enemy_coasts | expedition_targets
    target_destinations = list(ground_targets - water_ids)

    # Keep track of how many units are assigned to each target so we can spread them evenly
    target_assignments = {t_id: 0 for t_id in target_destinations}

    naval_destinations = list((enemy_coastal_waters | friendly_convoys | naval_battles) - land_battles)
    naval_assignments = {t_id: 0 for t_id in naval_destinations}

    # Convoy Escort Priority
    # Apply massive negative weights so warships heavily prioritize covering active convoys
    for c_id in friendly_convoys:
        if c_id in naval_assignments:
            naval_assignments[c_id] -= ai_tuning.AI_CONVOY_ESCORT_WEIGHT
            if c_id in convoy_in_combat:
                naval_assignments[c_id] -= ai_tuning.AI_CONVOY_COMBAT_WEIGHT
            elif c_id in convoy_near_ship:
                naval_assignments[c_id] -= ai_tuning.AI_CONVOY_DANGER_SHIP_WEIGHT
            elif c_id in convoy_near_coast:
                naval_assignments[c_id] -= ai_tuning.AI_CONVOY_DANGER_COAST_WEIGHT

    # How many units are really on each target, kept clear of the weights
    # below so tile_pressure can ask whether a tile is full of fighters rather
    # than merely unpopular. Counted before the battle pull, which now needs to
    # know how full a tile already is.
    target_stacks = {t_id: 0 for t_id in target_destinations}
    naval_stacks = {t_id: 0 for t_id in naval_destinations}

    # Pre-count units already AT the targets
    for unit, prov in units_info:
        if prov["id"] in target_assignments:
            target_assignments[prov["id"]] += 1
            target_stacks[prov["id"]] += 1
        if prov["id"] in naval_assignments and ai_movement_paths.is_combat_ship(unit.get("type", ""), context=context):
            naval_assignments[prov["id"]] += 1
            naval_stacks[prov["id"]] += 1

    # Active Battle Reinforcement Priority, fading as the front and its relief
    # fill up.
    #
    # A flat pull said "this battle is worth 20 units" whatever the combat width
    # was, so a wider front drew no more men than a narrow one -- capping the
    # stack stopped the AI wasting bodies but never made it mass any. Scaling by
    # the share still empty means the pull runs out exactly where the tile stops
    # being able to use another body: at a front rank plus one relief rank. Same
    # strength as before on an empty tile, so a battle still outranks a quiet
    # border by the same margin it always did.
    for b_id in land_battles | naval_battles:
        assignments, stacks = (naval_assignments, naval_stacks) if b_id in naval_battles else (target_assignments, target_stacks)
        depth = ai_movement_paths.tile_depth(capacity, b_id)
        room = max(0, depth - stacks[b_id]) / depth
        assignments[b_id] -= ai_tuning.AI_REINFORCE_COMBAT_WEIGHT * room

    # Push the main army to the frontlines. Only keep 1 guard per peace
    # border during war or expansion. The guard stays at one whatever the combat
    # width is: a quiet border is a garrison, not a firing line.
    if at_war or unclaimed_targets:
        for p_id in peace_borders:
            if target_assignments.get(p_id, 0) >= 1:
                target_assignments[p_id] += ai_tuning.AI_REAR_GUARD_PENALTY

    # Penalize expedition targets so the AI defends its fronts first.
    for e_id in expedition_targets:
        if e_id in naval_expeditions:
            naval_assignments[e_id] += ai_tuning.AI_EXPEDITION_WEIGHT
        elif e_id in target_assignments and e_id not in enemy_targets and e_id not in war_borders:
            target_assignments[e_id] += ai_tuning.AI_EXPEDITION_WEIGHT

    return {
        "target_destinations": target_destinations,
        "naval_destinations": naval_destinations,
        "target_assignments": target_assignments,
        "naval_assignments": naval_assignments,
        "target_stacks": target_stacks,
        "naval_stacks": naval_stacks,
        "target_capacity": capacity or {},
    }


def _try_bombard(context, ai_name, unit, prov):
    """Orders a barrage if this unit has a gun and anything to point it at.

    Bombardment costs nothing, draws no return fire, and sits outside the lane
    system entirely -- it is the only thing in the game that reaches a unit
    waiting in reserve, which under the lane model is most of a deep stack. A
    bombarding unit still fights on its own tile, so the shot is pure profit. The AI had no
    bombardment code at all: it bought artillery, valued it for a barrage, and
    then walked it into melee to swing a melee attack a fraction the size.

    The order is reissued every turn, because process_bombardments clears it
    after firing and the best target moves.
    """
    bomb_range = queries.get_bombardment_range(unit.get("type", ""), context=context)
    if bomb_range <= 0:
        return False

    target_id = ai_movement_paths.bombardment_target(context, ai_name, prov, bomb_range)
    if target_id is None:
        return False

    ai_movement_paths.give_order(context, ai_name, prov, unit, {"type": "BOMBARD", "target_id": target_id})
    return True


def _assign_unit_orders(context, ai_name, units_info, ctx, allowed_prov_ids, water_ids, neighbor_ids):
    """Walks every one of this nation's units and assigns it a MOVE/CONVERT
    order: retreat from a lost battle, hold a defensive line, push into
    unclaimed or enemy territory next door, or path to the nearest tile that
    still needs reinforcing."""
    world_state = world_for(context)
    unsafe_waters = ctx["unsafe_waters"]
    friendly_nations = ctx["friendly_nations"]
    war_borders = ctx["war_borders"]
    peace_borders = ctx["peace_borders"]
    unclaimed_targets = ctx["unclaimed_targets"]
    active_battles = ctx["active_battles"]
    land_battles = active_battles - water_ids
    lost_battles = ctx["lost_battles"]
    at_war = ctx["at_war"]
    target_destinations = ctx["target_destinations"]
    naval_destinations = ctx["naval_destinations"]
    target_assignments = ctx["target_assignments"]
    naval_assignments = ctx["naval_assignments"]
    target_stacks = ctx["target_stacks"]
    naval_stacks = ctx["naval_stacks"]
    target_capacity = ctx["target_capacity"]
    havens = ctx.get("repair_havens", set())
    supply = ctx.get("supply")
    reserved = ctx.get("reserved_units", set())
    relief = ctx.get("relief_targets", set())
    front = ctx.get("front")
    factory_bonuses = ctx.get("factory_bonuses", {})
    boarding = []
    # Enemy tiles where a fight would start. Only reserve_strike_orders starts
    # one, with a group it has forecast; no unit here walks into one alone.
    new_fights = ctx.get("new_fights", set())
    # Where a wounded unit must not be routed: anywhere the fighting is.
    combat_destinations = (set(active_battles) | set(ctx.get("enemy_targets", ()))
                           | set(ctx.get("expedition_targets", ()))
                           | set(ctx.get("all_enemy_coasts", ())))
    # Amphibious routes can cross open water, but transports avoid visible
    # hostile fleets on the way to a landing.
    ground_route_ids = allowed_prov_ids.difference(unsafe_waters, front.given_up if front is not None else ())
    path_cache = {}
    entry_cache = {}
    survival_cache = {}

    def claim(tile, from_tile=None):
        """Books one unit onto `tile`, freeing the tile it left.

        The counts have to move as orders are issued, not only reflect where
        everyone started, or the second unit this turn would see the same empty
        battle tile the first one did.
        """
        target_assignments[tile] = target_assignments.get(tile, 0) + 1
        target_stacks[tile] = target_stacks.get(tile, 0) + 1
        if from_tile is not None and from_tile in target_assignments:
            target_assignments[from_tile] -= 1
            target_stacks[from_tile] = max(0, target_stacks.get(from_tile, 0) - 1)

    def pressure(tile):
        return ai_movement_paths.tile_pressure(target_assignments, target_stacks, tile, target_capacity, factory_bonuses.get(tile, 0))

    def supplied_pressure(unit, tile):
        readiness, speed = supply.quality(unit, tile) if supply else (1.0, 1)
        return -readiness, -speed, pressure(tile)

    def retreat(unit, prov):
        """Falls back one step to the unit's own best tile. True if ordered."""
        tile = ai_retreat.retreat_tile(context, ai_name, unit, prov, friendly_nations,
                                       unsafe_waters, havens, supply, ctx.get("predicted_occupied", frozenset()))
        if tile is None or not assign(unit, prov, [tile]):
            return False
        if tile not in water_ids:
            claim(tile, from_tile=prov["id"])
        return True

    def assign(unit, prov, path):
        if not ai_movement_paths.order_move(context, ai_name, prov, unit, path):
            return False
        if supply:
            supply.book(unit, path)
        return True

    def route(unit, curr_id, tiles, is_ship, allow_embark):
        return ai_movement_paths.bfs_nearest_target(
            context, unit, curr_id,
            set(tiles),
            allowed_prov_ids if is_ship else ground_route_ids,
            naval_assignments if is_ship else target_assignments,
            allow_embark=allow_embark,
            water_ids=water_ids,
            neighbor_ids=neighbor_ids,
            target_stacks=naval_stacks if is_ship else target_stacks,
            target_capacity=target_capacity,
            path_cache=path_cache,
            entry_cache=entry_cache,
            factory_bonuses=None if is_ship else factory_bonuses,
        )

    def march(unit, prov, path, assignments, stacks):
        """Orders this turn's part of `path` and books the unit onto the tile it ends on."""
        crosses_water = assignments is naval_assignments or unit.get("type", "").startswith("Convoy")
        # Truncate the AI's path to match its actual movement speed
        final_path = []
        for step_id in ai_strike_orders.short_of_new_fights(path[:queries.unit_movement_speed(unit)], new_fights):
            # PREVENT LAND UNITS QUEUEING INTO OCEAN MID-MOVE
            if step_id in water_ids and not crosses_water:
                break
            final_path.append(step_id)
        if not assign(unit, prov, final_path):
            return

        # Tell the system this unit is taking this target, reducing its
        # priority -- and filling a slot on it, so the next unit to look
        # sees a tile one body closer to full rather than the same one this
        # unit just claimed.
        if prov["id"] in assignments:
            assignments[prov["id"]] -= 1
            stacks[prov["id"]] = max(0, stacks.get(prov["id"], 0) - 1)
        if path[-1] in assignments:
            assignments[path[-1]] += 1
            stacks[path[-1]] = stacks.get(path[-1], 0) + 1

    def restore_supply(unit, prov, signature, wounded):
        current = supply.current(unit)
        candidates = [(tile, supply.quality(unit, tile)) for tile in prov.get("neighbors", ())
                      if tile in world_state.id_to_province and tile not in water_ids]
        candidates = [(tile, quality) for tile, quality in candidates
                      if quality > current or (not wounded and tile in relief)]
        for tile, _ in sorted(candidates, key=lambda choice: (-choice[1][0], -choice[1][1], choice[0] not in havens, pressure(choice[0]), choice[0])):
            visible_enemy = supply.known.occupants.get(tile, set()) & supply.enemies
            if visible_enemy and ai_retreat.attack_target_is_immediate_loss(context, ai_name, tile, unit, survival_cache, signature):
                continue
            if assign(unit, prov, [tile]):
                claim(tile, from_tile=prov["id"])
                return True
        return False

    for unit, prov in units_info:
        if id(unit) in reserved or not any(current is unit for current in prov.get("units", [])):
            continue
        attacker_signature = combat_rules.single_attacker_signature(unit)
        u_type = unit.get("type", "")
        is_convoy = u_type.startswith("Convoy")
        is_naval_combatant = ai_movement_paths.is_combat_ship(u_type, context=context)
        wounded = ai_movement_paths.is_wounded(unit)

        curr_id = prov["id"]

        # --- RETREAT FROM LOST BATTLES ---
        # Each unit picks its own tile; a unit with nowhere legal to go stays
        # and fights below.
        if curr_id in lost_battles and retreat(unit, prov):
            continue

        # A battle tile holds its line. Under Predictive AI that includes a tile
        # a known player order attacks this turn, before the fight has started.
        in_combat = (queries.is_nation_in_combat_here(ai_name, prov, world_state.nation_data)
                     or curr_id in active_battles)

        if supply and not in_combat and not (is_convoy or is_naval_combatant):
            if curr_id in supply.critical and target_stacks.get(curr_id, 0) <= 1:
                _try_bombard(context, ai_name, unit, prov)
                continue
            if restore_supply(unit, prov, attacker_signature, wounded):
                continue

        if in_combat:
            # A convoy is a land unit mid-crossing with no business in a sea
            # fight, so it leaves any fight it is caught in. Warships decide
            # with the lane forecast above, like every other unit.
            if is_convoy and queries.visible_hostile_units(context, ai_name, prov) and retreat(unit, prov):
                continue

            # Holding the line does not preclude firing: a bombarding unit still
            # fights on its own tile, so the barrage is pure profit. Tried only
            # after the retreat decisions above, so a unit that should be
            # withdrawing does not stand and shell instead.
            _try_bombard(context, ai_name, unit, prov)
            continue # Otherwise, hold the line and fight!

        # --- BOMBARDMENT ---
        # Free, draws no return fire, and the one thing not capped by combat
        # width, so a gun with anything in range has nothing better to do. An
        # adjacent enemy is inside range 1, which is what stops artillery
        # walking into a melee to swing a melee attack a fraction the size.
        if _try_bombard(context, ai_name, unit, prov):
            continue
        # -------------------

        # A unit its front tile needs stays on it, whatever there is to take next door.
        if front is not None and id(unit) in front.guards(curr_id):
            continue

        adjacent_unclaimed = [n for n in prov.get("neighbors", []) if n in unclaimed_targets]

        # PREVENT ILLEGAL CONVOY MOVES
        if is_convoy:
            adjacent_unclaimed = [n for n in adjacent_unclaimed if queries.can_convoy_enter(prov, world_state.id_to_province.get(n)) and n not in unsafe_waters]

        if adjacent_unclaimed and not is_naval_combatant:
            best_adj = min(adjacent_unclaimed, key=lambda tile: supplied_pressure(unit, tile))

            # Let fast units pathfind deeper into unclaimed territory!
            path = [best_adj] + ai_movement_paths.extend_fast_unit_path(
                context, unit, best_adj, curr_id, is_convoy, unsafe_waters, pressure,
                lambda owner: owner in c.UNOWNED_LAND_OWNERS)

            if supply and not is_convoy:
                path = supply.advance(unit, path)
            if assign(unit, prov, path):
                claim(path[-1], from_tile=curr_id)
                continue

        # If we are the only unit on a peace border, hold the line. This comes after
        # the unclaimed step, because empty land next door is worth leaving the border for.
        # Do not apply this to war_borders because we WANT to push forward into enemy_targets.
        # Volunteers came to fight, so the host's own army guards its quiet borders.
        guest = ai_movement_paths.is_guest(ai_name, unit)
        is_defensive_hold = curr_id in peace_borders and curr_id not in war_borders and not guest

        # Break the hold if there's an active battle literally 1 tile away!
        # A wounded unit is not going to that battle, so it keeps the hold.
        is_near_battle = any(n in land_battles for n in prov.get("neighbors", []))
        if is_near_battle and not wounded:
            is_defensive_hold = False

        # The real number of units here, not the weighted assignment: the
        # rear-guard penalty adds AI_REAR_GUARD_PENALTY to a guarded quiet
        # border, which made every lone guard read as surplus and walk away.
        if not is_naval_combatant and is_defensive_hold:
            if target_stacks.get(curr_id, 0) <= 1:
                continue # Stay put!

        # A wounded unit does not charge: it would be the weakest body in the
        # fight, and this branch is what used to send a routed stack straight
        # back into the tile it had just fled.
        if at_war and not is_naval_combatant and not wounded:
            # Include expedition targets in the adjacent strike check so they can push off allied territory.
            # Empty enemy ground and fights already under way only: a new fight is the strike planner's.
            adjacent_targets = [n for n in prov.get("neighbors", []) if n in target_destinations and (n in ctx["enemy_targets"] or n in ctx["expedition_targets"])
                                and n not in new_fights]

            # PREVENT ILLEGAL CONVOY ATTACKS
            if is_convoy:
                adjacent_targets = [n for n in adjacent_targets if queries.can_convoy_enter(prov, world_state.id_to_province.get(n)) and n not in unsafe_waters]

            if adjacent_targets:
                adjacent_targets = [
                    target_id for target_id in adjacent_targets
                    if not ai_retreat.attack_target_is_immediate_loss(
                        context, ai_name, target_id, unit,
                        survival_cache, attacker_signature)
                    and (supply is None or supply.improves_reinforcement(unit, world_state.id_to_province[target_id]))
                ]
            if adjacent_targets:
                # Pick the adjacent enemy with the least attackers currently assigned
                best_adj = min(adjacent_targets, key=lambda tile: supplied_pressure(unit, tile))

                # Let fast units pathfind deeper from the border!
                path = [best_adj] + ai_movement_paths.extend_fast_unit_path(
                    context, unit, best_adj, curr_id, is_convoy, unsafe_waters, pressure,
                    lambda owner: (queries.is_hostile_territory(ai_name, owner, world_state.nation_data)
                                   or owner in c.UNOWNED_LAND_OWNERS))
                path = ai_strike_orders.short_of_new_fights(path, new_fights)

                if supply and not is_convoy:
                    path = supply.advance(unit, path)
                if assign(unit, prov, path):
                    claim(path[-1], from_tile=curr_id)
                    continue

        # The last land this nation has is not left for a front elsewhere.
        if front is not None and curr_id in front.last_land and ai_movement_paths.holds_land(context, unit):
            continue

        # Branch routing logic between ground forces and naval forces
        if is_naval_combatant:
            targets = naval_destinations
            assignments = naval_assignments
            stacks = naval_stacks
        else:
            targets = target_destinations
            assignments = target_assignments
            stacks = target_stacks

        # A wounded unit garrisons quiet tiles while it waits for a repair trip;
        # it is not routed toward any fight.
        if wounded:
            targets = [target_id for target_id in targets
                       if target_id not in combat_destinations]
        elif guest:
            targets = [target_id for target_id in targets if target_id in combat_destinations]

        # Do not route a unit toward an occupied hostile tile if the first
        # exchange is guaranteed to kill that unit. Empty targets and fights
        # where the unit is not at war with anyone remain valid destinations.
        targets = [
            target_id for target_id in targets
            if not ai_retreat.attack_target_is_immediate_loss(
                context, ai_name, target_id, unit,
                survival_cache, attacker_signature)
            and (supply is None or target_id not in land_battles
                 or supply.improves_reinforcement(unit, world_state.id_to_province[target_id]))
        ]

        if not targets:
            continue

        # Bypass the depth limiter for fully garrisoned borders: drop anything
        # carrying the rear-guard penalty, and anything already holding a full
        # front and relief, since neither has anything to gain from one more body.
        priority_targets = [t for t in targets
                            if assignments.get(t, 0) < ai_tuning.AI_REAR_GUARD_PENALTY
                            and stacks.get(t, 0) < ai_movement_paths.tile_depth(target_capacity, t)]
        search_targets = priority_targets if priority_targets else targets

        # Route to the nearest border/enemy/coast/convoy that needs reinforcements
        may_embark = not (is_convoy or is_naval_combatant)
        path = route(unit, curr_id, search_targets, is_naval_combatant, may_embark)
        if path and may_embark and path[0] in water_ids:
            boarding.append((unit, prov, search_targets))
        elif path:
            march(unit, prov, path, assignments, stacks)

    # Units board together, for a goal their group would hold. The rest go where they can walk.
    travellers = [(unit, prov) for unit, prov, _ in boarding]
    plans = ctx["crossings"].match(travellers) if boarding else {}
    if plans and "redeployment" in ctx:
        for index in ctx["redeployment"].unneeded(travellers, plans):
            del plans[index]
    for index, (unit, prov, search_targets) in enumerate(boarding):
        if index in plans:
            ai_movement_paths.give_order(context, ai_name, prov, unit, {"type": "CONVERT", "turns_left": 1, "to": "Convoy"})
            claim(plans[index][0], from_tile=prov["id"])
        elif path := route(unit, prov["id"], search_targets, False, False):
            march(unit, prov, path, target_assignments, target_stacks)


def _cancel_opposing_transitions(ai_nations, nation_units, contested=None):
    """Anti-swap cleanup: if a unit is ordered A->B and another (identical
    type and health) is ordered B->A, cancel both -- otherwise they'd cross
    paths and swap tiles instead of actually contesting either one.

    A tile with a fight on it is exempt in both directions. Two units passing
    each other between quiet tiles have achieved nothing and may as well stay
    put; a garrison pulling out of a battle while a reserve marches in is the
    relief working exactly as intended, and cancelling it left the wounded unit
    standing in the fight AND the fresh one standing behind it -- the same pair,
    every turn, forever.
    """
    contested = contested or set()
    for ai_name in ai_nations:
        units_info = nation_units[ai_name]

        # Track where every unit is trying to go for this specific nation
        transitions = {}
        for unit, prov in units_info:
            path = unit.get("order", {}).get("path", [])
            if path:
                src_id = prov["id"]
                dest_id = path[0]
                if src_id in contested or dest_id in contested:
                    continue
                transitions.setdefault((src_id, dest_id), []).append(unit)

        # Check for opposing traffic
        processed = set()
        for (src, dest), fwd_units in transitions.items():
            if (src, dest) in processed: continue

            bwd_units = transitions.get((dest, src), [])
            if bwd_units:
                # Match up identical unit types AND health
                fwd_types = {}
                for u in fwd_units:
                    # Using int() on health prevents floating point mismatch errors
                    key = (u.get("type", ""), int(u.get("health", 0)))
                    fwd_types.setdefault(key, []).append(u)

                bwd_types = {}
                for u in bwd_units:
                    key = (u.get("type", ""), int(u.get("health", 0)))
                    bwd_types.setdefault(key, []).append(u)

                # Cancel pairs of identical units
                for u_key, f_list in fwd_types.items():
                    b_list = bwd_types.get(u_key, [])
                    cancel_count = min(len(f_list), len(b_list))

                    for i in range(cancel_count):
                        f_list[i]["order"]["path"] = []
                        b_list[i]["order"]["path"] = []

            processed.add((src, dest))
            processed.add((dest, src))


class _OrderPass:
    """What every country's plan shares in one turn's order pass.

    `earlier` is ai_order_workers' link to the countries planned in other
    processes. None means this process plans every country in turn order.
    """

    def __init__(self, context, ai_nations, earlier=None):
        self.earlier = earlier
        self.commanders = frozenset(ai_nations)
        self.world = ai_world.for_screen(context)
        # --- NEW: Pre-calculate allowed pathing IDs to include water for convoys ---
        # Doubles as the water lookup the pathfinder uses per tile.
        self.allowed_prov_ids, self.water_ids, self.neighbor_ids = ai_movement_paths.build_shared_pathing_caches(context)
        self.convoy_goals = ai_naval_orders.convoy_goals(context, ai_nations)
        self.nation_units, self.nation_provs = _reset_orders_and_collect_units(context, ai_nations)
        self.actual_supply = queries.SupplySnapshot(context)

    def refresh_supply(self, context):
        """Read the map again after air cargo moved."""
        self.actual_supply = queries.SupplySnapshot(context, source=self.actual_supply)


def begin_order_pass(context, ai_nations, *, earlier=None):
    """Clear the last orders and build what the countries' plans share. Worker processes use this too."""
    return _OrderPass(context, ai_nations, earlier)


def plan_country_orders(context, ai_name, order_pass):
    """Plan one country's units. Returns the tiles it fights over. Worker processes use this too."""
    world_state = world_for(context)
    world = order_pass.world
    water_ids = order_pass.water_ids
    neighbor_ids = order_pass.neighbor_ids
    actual_supply = order_pass.actual_supply
    units_info = order_pass.nation_units[ai_name]
    if not units_info:
        return set()

    visible = world.visible_provinces(ai_name)
    factories = ai_air_orders.factory_objectives(context, ai_name, visible, world.provs_by_owner)
    best_factory = max((value for value, _ in factories.values()), default=1)
    known_supply = queries.SupplySnapshot(context, visible_to=ai_name, visible_provinces=visible, source=actual_supply)
    with queries.combat_supply(known_supply if visible is None else None):
        cargo_changed = ai_air_orders.assign_air_orders(context, ai_name, units_info, factories=factories,
                                          known_supply=known_supply, actual_supply=actual_supply)
        struck_health = ai_air_orders.health_after_strikes(context, ai_name, units_info)
    if order_pass.earlier is not None:
        order_pass.earlier.confirm_air_cargo(cargo_changed)
    if cargo_changed:
        order_pass.refresh_supply(context)
        actual_supply = order_pass.actual_supply
        known_supply = queries.SupplySnapshot(context, visible_to=ai_name, visible_provinces=visible, source=actual_supply)
    units_info = [(unit, base) for unit, base in units_info
                  if not queries.is_air_unit(unit, context=context) and not queries.is_air_transport(unit, context=context)
                  and any(current is unit for current in base.get("units", []))]
    if not units_info:
        return set()

    my_provs = order_pass.nation_provs[ai_name]

    supply = ai_supply.SupplyPlanner(actual_supply, known_supply, ai_name)
    with queries.combat_supply(supply):
        # Combine land and water IDs so BFS can route overseas
        # Include ALL legally passable tiles so the AI isn't blind!
        allowed_prov_ids = set(order_pass.allowed_prov_ids)
        allowed_prov_ids.update(world.land_entry_ids(ai_name))

        enemies = _gather_enemies(context, ai_name)

        # --- NEW: IDENTIFY UNSAFE WATERS FOR NAVAL SURVIVAL ---
        unsafe_waters = ai_movement_paths.compute_unsafe_waters(context, ai_name)

        # --- Identify Friendly Nations for Expedition Logic ---
        friendly_nations = queries.get_all_friendly_nations(ai_name, world_state.nation_data)

        borders = _discover_borders_and_targets(context, ai_name, my_provs, enemies, friendly_nations)

        at_war = len(enemies) > 0 and (len(borders["enemy_targets"]) > 0 or len(borders["all_enemy_coasts"]) > 0 or len(borders["expedition_targets"]) > 0)

        # Factory tiles this nation could repair on. Retreats prefer them, so
        # they are known before the battles are read.
        havens = ai_unit_maintenance.repair_havens(context, ai_name, my_provs)

        # Player orders known in advance under Predictive AI; all empty otherwise.
        predicted = ai_strike_orders.predicted_board(context, ai_name)
        expected_health = {**predicted["predicted_health"], **struck_health}

        # --- FIND ACTIVE BATTLES, RETREATS & CONVOY STATUS ---
        battles = _track_battles_and_convoys(context, ai_name, units_info, friendly_nations,
                                             unsafe_waters, borders["all_enemy_coasts"],
                                             borders["enemy_coastal_waters"], havens, supply,
                                             predicted["predicted_attacks"], predicted["predicted_occupied"],
                                             expected_health)

        if order_pass.earlier is not None:
            # The stances wait until this plan ends, but later countries' forecasts can use them now.
            order_pass.earlier.publish_reserves(lambda: ai_unit_maintenance.rotate_damaged_units(context, ai_name, battles["active_battles"], order_pass.commanders))

        # What each destination's fight can actually seat for us, asked of the
        # combat rules rather than restated here. A tile splitting three ways
        # gives us fewer slots than one where we face a single enemy.
        capacity = {
            t_id: combat_rules.nation_front_capacity(
                ai_name, world_state.id_to_province[t_id], world_state.nation_data)
            for t_id in battles["active_battles"]
            if t_id in world_state.id_to_province
        }

        assignments = _build_target_assignments(units_info, borders, battles, at_war, capacity, water_ids=water_ids, context=context)

        relief = supply.relief_targets(borders["enemy_targets"] | borders["unclaimed_targets"])
        for tile in supply.critical | relief:
            if tile not in assignments["target_destinations"]:
                assignments["target_destinations"].append(tile)
            counts = assignments["target_assignments"]
            stacks = assignments["target_stacks"]
            stacks.setdefault(tile, sum(1 for unit, province in units_info if province["id"] == tile))
            counts.setdefault(tile, stacks[tile])
            if not stacks[tile]:
                counts[tile] -= ai_tuning.AI_REINFORCE_COMBAT_WEIGHT

        ctx = {
            "supply": supply,
            "factory_bonuses": {tile: value / best_factory for tile, (value, _) in factories.items()},
            "relief_targets": relief,
            "unsafe_waters": unsafe_waters,
            "friendly_nations": friendly_nations,
            "at_war": at_war,
            "expected_health": expected_health,
            **borders,
            **battles,
            **assignments,
            **predicted,
        }
        ctx["repair_havens"] = havens
        ctx["convoy_goals"] = order_pass.convoy_goals
        ctx["earlier"] = order_pass.earlier
        ctx["crossings"] = ai_redeployment.Crossings(context, ai_name, ctx, allowed_prov_ids.difference(unsafe_waters), water_ids, neighbor_ids)
        beaches = {province["id"] for province in my_provs if province.get("is_coastal")}
        coastal_factories = {tile for tile in beaches if queries.has_basic_factory(world_state.id_to_province[tile])}
        reserved, threats, convoy_sites, covered = ai_naval_orders.reserve_naval_orders(
            context, ai_name, units_info, supply, beaches, borders["naval_approaches"], coastal_factories)
        for unit, origin in units_info:
            if id(unit) not in reserved or not (path := unit["order"]["path"]):
                continue
            for tile, delta in ((origin["id"], -1), (path[-1], 1)):
                if tile in assignments["naval_assignments"]:
                    assignments["naval_assignments"][tile] += delta
                    assignments["naval_stacks"][tile] += delta
        warnings = {beach: unguarded for beach, approaches in borders["coastal_approaches"].items()
                    if beach not in convoy_sites and (unguarded := approaches.keys() - covered)}
        if warnings or threats:
            reserved.update(ai_naval_orders.reserve_coastal_guards(context, ai_name, units_info, supply, warnings, threats, coastal_factories, ctx))
        ctx["reserved_units"] = reserved

        ai_unit_maintenance.assign_maintenance_orders(context, ai_name, units_info, ctx,
                                                      allowed_prov_ids, water_ids, neighbor_ids)
        ctx["front"] = ai_front_guard.FrontGuard(context, ai_name, units_info, ctx, neighbor_ids.keys() - water_ids)
        ai_front_guard.reserve_land_supply_orders(context, ai_name, units_info, supply, ctx, reserved)
        ai_strike_orders.reserve_predicted_captures(context, ai_name, units_info, ctx, reserved, allowed_prov_ids - water_ids)
        ai_strike_orders.reserve_predicted_encirclements(context, ai_name, units_info, ctx, reserved, allowed_prov_ids - water_ids)
        ai_strike_orders.reserve_strike_orders(context, ai_name, units_info, ctx, reserved, allowed_prov_ids - water_ids)
        ai_front_guard.fall_back(context, ai_name, units_info, ctx, reserved)
        ai_front_guard.request_front_guards(context, ctx)
        ctx["redeployment"] = ai_redeployment.Redeployment(context, ai_name, units_info, ctx, reserved, water_ids, neighbor_ids)
        ctx["redeployment"].fill_fronts()
        ctx["redeployment"].send_spares()
        ai_naval_orders.reserve_convoy_orders(context, ai_name, units_info, ctx, reserved, water_ids)

        # Units can need to retreat or restore supply without an offensive target.
        if not (assignments["target_destinations"] or assignments["naval_destinations"] or battles["lost_battles"]
                or ai_name in known_supply.land_units):
            return set()

        _assign_unit_orders(context, ai_name, units_info, ctx, allowed_prov_ids, water_ids, neighbor_ids)
        ctx["redeployment"].recall_stranded()
        ai_unit_maintenance.rotate_damaged_units(context, ai_name, battles["active_battles"], order_pass.commanders)

        return set(battles["active_battles"]) | set(battles["lost_battles"])


def _generate_unit_orders(context, *, countries=None):
    session_state = session_for(context)
    ai_nations = queries.get_active_ai_nations(context) if countries is None else countries
    session_state.progress["movement_tasks"].total = len(ai_nations)
    session_state.progress["movement_tasks"].completed = 0

    # Workers read the state before begin_order_pass clears the last orders.
    plans = ai_order_workers.plan_countries(context, ai_nations) if countries is None else None
    order_pass = begin_order_pass(context, ai_nations)
    planned = list(order_pass.nation_provs)
    session_state.progress["movement_tasks"].total = len(planned)

    # Every tile somebody is fighting over this turn, pooled across nations so
    # the anti-swap pass at the end can leave relief traffic alone.
    contested = set()
    if plans is not None:
        contested = ai_order_workers.apply_plans(context, plans, order_pass.nation_units)
    else:
        for completed, ai_name in enumerate(planned):
            # The previous country's pass finished, including any no-order early exit.
            session_state.progress["movement_tasks"].completed = completed
            contested |= plan_country_orders(context, ai_name, order_pass)

    # --- Anti-Swap Cleanup ---
    _cancel_opposing_transitions(planned, order_pass.nation_units, contested)
    # Keep the final country pending until shared order cleanup also finishes.
    session_state.progress["movement_tasks"].completed = session_state.progress["movement_tasks"].total
