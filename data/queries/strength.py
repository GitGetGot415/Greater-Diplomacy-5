"""Military and economic strength, attacker ranking, and combat predictions."""

import data.constants as c
from data.state_access import world_for, session_for
from data.queries.diplomacy import are_at_war
from data.queries.unit_info import is_air_unit, units_with_air_cargo
from data.queries.combat_state import get_unit_combat_owner
from data.queries.air import air_unit_can_move_on_ground
from data import queries

# Used in data/queries/strength.py to estimate a nation's total economic power
ECONOMY_WEIGHT_MANPOWER = 1
ECONOMY_WEIGHT_MATERIALS = 10
ECONOMY_WEIGHT_FUEL = 20

# Used in data/queries/strength.py to calculate military strength (Attack + Defense + (Health / DIVISOR))
MILITARY_STRENGTH_HEALTH_DIVISOR = 10.0

# Used in data/queries/strength.py to show a unit's manpower cost as soldiers on a frontline. The player can change it in a timelapse.
SOLDIERS_PER_MANPOWER = 10


def typical_lane_slots():
    """Slots per side in a typical lane: one lane, one enemy, which is what most fights are.

    The AI reasons with this number, since it cannot know in advance how many ways a tile will split.
    """
    return c.COMBAT_WIDTH // 2


def rank_combat_nations_by_health(units):
    """Rank combat nations by the same cascade used for land capture.

    Health is the primary result, followed by combined attack and then the
    highest speed. Callers must first select eligible units. Combat forecasts
    exclude bystanders. Land capture excludes units without capture permission.
    The returned list can still contain ties after all three rules.
    The live resolver handles these ties with its bounce/random setting.
    """
    health_totals = {}
    for unit in units:
        owner = get_unit_combat_owner(unit)
        health_totals[owner] = health_totals.get(owner, 0) + unit.get("health", 0)

    top_nations = _top_total_owners(health_totals)
    if len(top_nations) > 1:
        attack_totals = {
            owner: sum(unit.get("attack", 0) for unit in units
                       if get_unit_combat_owner(unit) == owner)
            for owner in top_nations
        }
        top_nations = _top_total_owners(attack_totals)

    if len(top_nations) > 1:
        speed_totals = {
            owner: max(
                (unit.get("speed", 0) for unit in units
                 if get_unit_combat_owner(unit) == owner),
                default=0)
            for owner in top_nations
        }
        top_nations = _top_total_owners(speed_totals)

    return top_nations


def _top_total_owners(totals):
    if not totals:
        return []
    highest = max(totals.values())
    return [owner for owner, total in totals.items() if total == highest]


def get_economic_power(nation, economies):
    """Estimates a nation's economic power from its income per turn.

    `economies` is a calculate_all_economies result. Income is its
    `total_inc`, the Income column of the economy screen: before upkeep, and
    never the stockpile, so spending a stockpile does not change strength.
    """
    return get_economic_power_breakdown(nation, economies)["total"]


def get_economic_power_breakdown(nation, economies):
    """The income per turn, the weights, each weighted value, and the total get_economic_power returns."""
    income = economies.get(nation, {}).get("total_inc", {})
    manpower, materials, fuel = income.get("manpower", 0), income.get("materials", 0), income.get("fuel", 0)
    parts = {"manpower": manpower, "materials": materials, "fuel": fuel,
             "manpower_weight": ECONOMY_WEIGHT_MANPOWER, "materials_weight": ECONOMY_WEIGHT_MATERIALS,
             "fuel_weight": ECONOMY_WEIGHT_FUEL,
             "manpower_value": manpower * ECONOMY_WEIGHT_MANPOWER,
             "materials_value": materials * ECONOMY_WEIGHT_MATERIALS,
             "fuel_value": fuel * ECONOMY_WEIGHT_FUEL}
    parts["total"] = parts["manpower_value"] + parts["materials_value"] + parts["fuel_value"]
    return parts


def get_military_strength(nation, map_data):
    """Calculates rough military strength of a nation based on unit stats."""
    return get_military_strength_breakdown(nation, map_data)["total"]


def get_military_strength_breakdown(nation, map_data):
    """Unit count, summed attack, defense and health, the health that counts, and the
    total get_military_strength returns."""
    parts = {"units": 0, "attack": 0, "defense": 0, "health": 0,
             "health_divisor": MILITARY_STRENGTH_HEALTH_DIVISOR, "total": 0}
    for prov in map_data.values():
        for u in units_with_air_cargo(prov.get("units", [])):
            if u.get("owner") == nation:
                parts["units"] += 1
                parts["attack"] += u.get("attack", 0)
                parts["defense"] += u.get("defense", 0)
                parts["health"] += u.get("health", 0)
                parts["total"] += calculate_unit_strength(u)
    parts["health_value"] = parts["health"] / MILITARY_STRENGTH_HEALTH_DIVISOR
    return parts


def calculate_unit_strength(unit):
    """Unified heuristic for a unit's military power."""
    return unit.get("attack", 0) + unit.get("defense", 0) + (unit.get("health", 0) / MILITARY_STRENGTH_HEALTH_DIVISOR)


def get_unit_soldiers(unit, soldiers_per_manpower=None):
    """The soldiers left in a land unit, from its manpower cost and its share of health. Ships and aircraft have none.

    soldiers_per_manpower is None for SOLDIERS_PER_MANPOWER.
    """
    # Recorded units can belong to a disabled family, so this reads the complete default library.
    stats = queries.get_unit_library().get(queries.get_base_unit_type(unit), {})
    if stats.get("naval_unit") or stats.get("air_role"):
        return 0
    if soldiers_per_manpower is None:
        soldiers_per_manpower = SOLDIERS_PER_MANPOWER
    return stats.get("cost_manpower", 0) * soldiers_per_manpower * queries.unit_health_fraction(unit)


def format_health_percent(unit):
    """Current health as a rounded percent of max, e.g. '(50%)' -- shown beside
    a unit's name so its reduced damage output (see combat_rules.
    health_damage_multiplier) has a visible cause."""
    max_hp = unit.get("max_health") or c.DEFAULT_UNIT_HP
    pct = max(0, round(unit.get("health", 0) / max_hp * 100))
    return f"({pct}%)"


def get_top_attackers(units, count=None):
    """The highest-attack units in a list, capped at a typical lane's front rank.

    An ESTIMATE, for the AI and the UI. It is not what the resolver does and
    must never be used to decide a fight: how many of these units actually fire
    depends on how many ways the tile splits into lanes, which only
    combat_rules.build_battle can answer. This used to be the one place combat
    width was applied, which is why the drift is worth naming here.
    """
    if count is None: count = typical_lane_slots()
    return sorted(units, key=lambda x: x.get("attack", c.DEFAULT_UNIT_ATK), reverse=True)[:count]


def get_group_attack_sum(units, count=None):
    """Combined attack of a typical front rank. An estimate -- see get_top_attackers."""
    return sum(u.get("attack", c.DEFAULT_UNIT_ATK) for u in get_top_attackers(units, count))


def get_front_and_relief(units, count=None, terrain=None):
    """The front rank plus one relief wave: what a tile is worth reinforcing to.

    Measuring a tile by its front rank alone undercounts it, since
    the units behind the front are what replace it as it dies. Measuring by the
    whole stack overcounts it, since everything past the relief wave will not
    reach a slot before the tile resolves.
    """
    if count is None:
        # Local import: avoids a circular import with map_logic.system32.combat_rules.
        from map_logic.system32 import combat_rules

        slots = combat_rules.lane_slots(
            1, combat_rules.combat_width_for_terrain(terrain))
        count = int(slots * c.AI_RESERVE_DEPTH)
    return sorted(units, key=calculate_unit_strength, reverse=True)[:count]


def get_combat_predictions(context):
    """Generates predictions for meeting engagements and province clashes."""
    world_state = world_for(context)
    session_state = session_for(context)
    map_data = world_state.map_data
    nation_data = world_state.nation_data

    player_country = session_state.player_country
    is_spectator = player_country == "Spectator" or session_state.is_editor
    
    predictions = []

    # 1. Meeting engagements: use the same rule as the turn resolver, but only
    #    with movement orders the player is allowed to know. Faction and
    #    alliance membership does not disclose another nation's plans.
    from map_logic.system32 import combat_rules
    visible_to = None if is_spectator else {player_country}
    viewer = None if is_spectator else player_country

    # Layers hidden submarines out of the bubble the same way the map/sidebar
    # do. Spectators and the editor keep the full, unfiltered truth.
    def sub_visible(units, prov):
        if is_spectator:
            return units
        return queries.filter_visible_units(units, player_country, prov, nation_data)

    meeting_unit_ids = set()
    for pair in combat_rules.find_meeting_pairs(map_data, nation_data, visible_to):
        prov_a, prov_b, side1, side2 = combat_rules.meeting_sides(
            world_state.id_to_province, pair, visible_to)
        # A head-on swap is resolved between its two origin tiles, so it has no
        # province bubble of its own. Keep those movers out of the ordinary
        # incoming/static pass below to avoid duplicate endpoint bubbles.
        meeting_unit_ids.update(id(unit) for unit in side1 + side2)
        predictions.append({
            "type": "meeting",
            "loc": pair,
            "side1": sub_visible(side1, prov_a),
            "side2": sub_visible(side2, prov_b)
        })

    # 2. Incoming movements, for the province clashes below.
    incoming = {}
    for prov in map_data.values():
        for u in prov.get("units", []):
            if (is_air_unit(u, context=context) and not air_unit_can_move_on_ground(u, context=context)) or id(u) in meeting_unit_ids:
                continue
            order = u.get("order")
            if order and order.get("type") == "MOVE" and order.get("path"):
                if visible_to is not None and u.get("owner") not in visible_to:
                    continue
                if not is_spectator and not queries.is_unit_visible_to(u, player_country, prov, nation_data):
                    continue
                incoming.setdefault(order["path"][0], []).append((u, prov["id"]))

    # 3. Find Province Clashes (Static Defenders vs Incoming Attackers)
    for prov in map_data.values():
        prov_id = prov["id"]
        defenders = sub_visible([unit for unit in prov.get("units", [])
                                 if id(unit) not in meeting_unit_ids
                                 and not ((visible_to is None or unit.get("owner") in visible_to)
                                          and queries.warship_withdraws_to_sea(context, unit, prov, viewer=viewer))], prov)
        attackers = [u for u, o in incoming.get(prov_id, [])]
        
        forces_by_owner = {}
        for u in defenders + attackers:
            forces_by_owner.setdefault(u["owner"], []).append(u)
            
        # A donor may volunteer to more than one host.  Do not reduce the
        # conflict test to the actual owner here: two divisions with the same
        # donor can have different effective military allegiances.
        all_forces = defenders + attackers
        clash = any(
            are_at_war(get_unit_combat_owner(first),
                       get_unit_combat_owner(second), nation_data)
            for index, first in enumerate(all_forces)
            for second in all_forces[index + 1:])
        if clash:
            predictions.append({
                "type": "province",
                "loc": prov_id,
                "forces": forces_by_owner
            })
            
    return predictions
