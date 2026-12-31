"""Tiles that a country cannot hold, and the retreat from them."""

from data.state_access import world_for
from map_logic.ai import ai_movement_paths, ai_tuning, ai_world
from data import queries
from map_logic.system32 import combat_forecast, combat_rules


def tile_is_lost(context, ai_name, prov, friendly_nations, reinforcements=(), incoming=(), health=None):
    """Whether staying on this tile means losing the fight on it.

    Asked of the shared battle forecast (combat_forecast), the same simulation
    the map's battle bubbles and Manage Battle's outlook use. It plays the lane
    model forward -- reserves stepping into empty slots, damage after defense --
    for up to AI_RETREAT_FORECAST_TURNS exchanges.

    The check this replaced looked at one exchange only and called the tile lost
    only when that single volley killed every front unit and nobody stood
    behind them. A battle lost over three turns was never "lost", so the stack
    bled out a unit at a time and only the last survivor ever ran.

    `reinforcements` are units that could step onto the tile this turn. When
    they would turn the result, the tile is worth holding: it stays an active
    battle, and the normal reinforcement pull sends them in.

    `incoming` are hostiles that player orders known in advance will bring onto
    the tile this turn (Predictive AI, _predicted_attacks). `health` gives the
    expected health of units hit before the fight: ours by known bombardments
    (_predicted_shelling), theirs by our air strikes (ai_air_orders.health_after_strikes).

    Only friendly units, visible hostile units, and `incoming` are counted.
    """
    world_state = world_for(context)
    nation_data = world_state.nation_data
    health = health or {}
    ours = ai_movement_paths.at_health((unit for unit in prov.get("units", ())
                                        if queries.get_unit_combat_owner(unit) in friendly_nations), health)
    ours = [unit for unit in ours if unit.get("health", 0) > 0]
    theirs = ai_movement_paths.at_health(queries.visible_hostile_units(context, ai_name, prov), health) + list(incoming)
    if not ours or not theirs:
        return False

    def loses(side):
        outcome = combat_forecast.estimated_combat_outcome(
            [side, theirs], nation_data, province=prov,
            max_turns=ai_tuning.AI_RETREAT_FORECAST_TURNS)
        return outcome["winner_side"] == 1

    if not loses(ours):
        return False
    return not reinforcements or loses(ours + list(reinforcements))


def available_reinforcements(context, ai_name, prov, units_info):
    """Healthy battle reinforcements that can reach `prov` this turn."""
    world_state = world_for(context)
    nation_data = world_state.nation_data
    neighbors = set(prov.get("neighbors", ()))
    naval_battle = queries.is_water_province(prov)
    return [unit for unit, here in units_info
            if here["id"] in neighbors
            and not ai_movement_paths.is_wounded(unit)
            and ai_movement_paths.is_combat_ship(unit.get("type", ""), context=context) == naval_battle
            and not queries.is_nation_in_combat_here(ai_name, here, nation_data)
            and queries.can_unit_move_step(unit, here, prov, nation_data, context=context)]


def is_last_land(context, ai_name, tile, avoid=frozenset()):
    """Whether `tile` is this nation's own, and all its other land is fought over or in `avoid`."""
    owned = ai_world.for_screen(context).provs_by_owner.get(ai_name, ())
    return any(prov["id"] == tile for prov in owned) and all(
        prov["id"] == tile or prov["id"] in avoid or queries.visible_hostile_units(context, ai_name, prov) for prov in owned)


def retreat_tile(context, ai_name, unit, prov, friendly_nations, unsafe_waters, havens, supply=None,
                 avoid=frozenset()):
    """The best neighbouring tile for `unit` to fall back to, or None.

    Chosen per unit, because a ship, a convoy and a division standing on the
    same tile cannot all use the same neighbour. A tile qualifies when the unit
    may legally step there, it is not hostile land, nothing visible is fighting
    there, no visible enemy fleet patrols it, and it is not in `avoid` (tiles
    known player orders reach this turn, under Predictive AI). Prefer better combat supply
    and movement speed, then repair havens, friendly land, and fewer visible
    threats. Ties go to the lowest id so the choice is reproducible.

    A unit that holds its own nation's land falls back to more of it before any
    other land, and does not leave the last of it (is_last_land).
    """
    world_state = world_for(context)
    nation_data = world_state.nation_data
    combat_owner = queries.get_unit_combat_owner(unit)
    holds_own_land = prov.get("owner") == ai_name and ai_movement_paths.holds_land(context, unit)
    if holds_own_land and is_last_land(context, ai_name, prov["id"], avoid):
        return None
    choices = []
    for n_id in sorted(prov.get("neighbors", ())):
        n_prov = world_state.id_to_province.get(n_id)
        if not n_prov or n_id in unsafe_waters or n_id in avoid:
            continue
        # Sea tiles are not anyone's territory to be hostile; their danger is
        # the visible fleet in them, checked below and through unsafe_waters.
        if (not queries.is_water_province(n_prov) and queries.is_hostile_territory(
                combat_owner, n_prov.get("owner", "Unclaimed"), nation_data)):
            continue
        if not queries.can_unit_move_step(unit, prov, n_prov, nation_data, context=context):
            continue
        if queries.visible_hostile_units(context, ai_name, n_prov):
            continue
        danger = 0
        for far_id in n_prov.get("neighbors", ()):
            far = world_state.id_to_province.get(far_id)
            if far and far_id != prov["id"] and (
                    queries.visible_hostile_units(context, ai_name, far)
                    or queries.are_at_war(ai_name, far.get("owner"), nation_data)):
                danger += 1
        readiness, speed = supply.quality(unit, n_id) if supply else (1.0, 1)
        choices.append((holds_own_land and n_prov.get("owner") != ai_name, -readiness, -speed, n_id not in havens, n_prov.get("owner") not in friendly_nations,
                        danger, n_id))
    return min(choices)[-1] if choices else None


def _shots_at_attacker(context, ai_name, target_prov, unit):
    """The attack of each shot that hits `unit` in the first exchange if it enters a target alone.

    Ask the same battle builder and exchange that combat_processor uses. Enemy
    seats and fire depend on the side a lone ground unit or ship fights for,
    not on its own strength, so every such unit of one side meets the same shots.

    Only defenders this nation can see count, by the rule its map uses.
    """
    nation_data = world_for(context).nation_data
    visible = ai_world.for_screen(context).visible_provinces(ai_name)
    defenders = [unit for unit in target_prov.get("units", ())
                 if queries.is_unit_visible_on_map(unit, ai_name, target_prov, nation_data, visible)]
    if not any(queries.are_at_war(ai_name, defender.get("owner"), nation_data) for defender in defenders):
        return ()
    battle = combat_rules.build_battle([defenders, [unit]], nation_data,
                                       terrain=target_prov.get("terrain"), tiles=(target_prov, target_prov))
    return [attack / len(targets) for targets, attack in combat_rules.exchange(battle, nation_data)
            if any(target is unit for target in targets)]


def attack_target_is_immediate_loss(context, ai_name, target_id, unit, cache):
    """Whether the first exchange kills a living ground unit or ship that moves into `target_id` alone.

    A charge that kills every incoming unit is resolved immediately by
    ``combat_processor.process_pinning``, so the AI must not order one.

    `cache` keeps the enemy shots for one nation's order assignment. No
    defender stats, politics or diplomatic state change during that pass; the
    following nation's reserve rotation must not inherit this nation's shots.
    """
    world_state = world_for(context)
    target_prov = world_state.id_to_province.get(target_id)
    if not target_prov:
        return False
    key = target_id, unit.get("owner"), unit.get("volunteer_host")
    if key not in cache:
        cache[key] = _shots_at_attacker(context, ai_name, target_prov, unit)
    damage = sum(combat_rules.damage_after_defense(unit, shot, world_state.nation_data) for shot in cache[key])
    return damage >= unit.get("health", 1)
