"""Resources, costs, production output, administrative actions, and economy projections."""

import data.constants as c
from math import fsum
import random
from data.mod_changes import read_library
from data.runtime_rules import ActiveLibrary
from data.state_access import session_for, world_for
from map_logic import politics
from data.queries.combat_state import is_province_in_active_combat
from data.queries.content import get_category_setting
from data.queries.geometry import is_water_province
from data.queries.tech import get_base_research_rates, get_normal_research_progress, get_unmodified_research_points, next_research_turn_year
from data.queries.unit_info import (base_item_name_from_text, get_base_item_name, is_naval_unit,
                                   units_with_air_cargo)
from data import queries


REBELLION_TERMS = [
    "Rebellion", "Uprising", "Revolt", "Unrest", "Riot",
    "Radicals", "Dissenters", "Revolutionaries", "Insurrection",
    "Mutiny", "Insurgency", "Resistance", "Liberation Front",
    "Movement", "Defiance", "Sedition", "Agitation",
    "Partisans", "Guerrillas", "Separatists", "Outcry",
]


# Every income breakdown entry in economy screen order:
# (key, label for a gain, label for a cost, shown on the economy screen at zero).
INCOME_BREAKDOWN_ENTRIES = (
    ("base", "Base", "Base", True),
    ("core", "Core", "Core", True),
    ("non_core", "Non-Core", "Non-Core", True),
    ("buildings", "Buildings", "Buildings", True),
    ("resources", "Resources", "Resources", True),
    ("conscription", "Unused Equipment Income", "Relaxed Conscription Cost", False),
    ("conversion", "Conversion Income", "Conversion Cost", False),
    ("policy", "Policy", "Policy", False),
    ("siphon", "Siphoned to Master", "Siphoned to Master", False),
    ("siphon_income", "Siphon Income", "Siphon Income", False),
    ("research_funding", "Research Funding", "Research Funding", False),
)


def empty_income_breakdown():
    """Return every breakdown entry at zero for each resource."""
    return {res: dict.fromkeys((entry[0] for entry in INCOME_BREAKDOWN_ENTRIES), 0) for res in c.ECON_RESOURCE_KEYS}


def has_turn_economy(name, economies):
    """Whether the turn applies this entry's income. Unplayable entries never receive any."""
    return name in economies and name not in c.UNPLAYABLE_NATIONS


def _add_province_income(breakdown, province_breakdown):
    for category, yields in province_breakdown.items():
        for resource, amount in yields.items():
            breakdown[resource][category] += amount


def get_unit_upkeep(stats, nation_data=None, owner=None, *, unit=None):
    """Calculates dynamically modified unit upkeep costs.

    Pass ``nation_data`` and ``owner`` to apply that country's Quality and land
    policy upkeep multipliers. Pass a live unit to scale upkeep by its remaining health.
    """
    multiplier = politics.axis_effect(nation_data, owner, "unit_upkeep") if nation_data is not None else 1.0
    if nation_data is not None and queries.is_land_unit_stats(stats):
        multiplier *= politics.effect_multiplier(nation_data, owner, "land_unit_upkeep")
    if unit is not None:
        maximum = unit.get("max_health") or stats.get("health") or c.DEFAULT_UNIT_HP
        multiplier *= min(1.0, max(0.0, unit.get("health", maximum) / maximum))
    return {res: stats.get(f"cost_{res}", 0) * c.UPKEEP_MODIFIERS[res] * multiplier
            for res in c.ECON_RESOURCE_KEYS}


def get_live_unit_upkeep(unit, unit_library, nation_data):
    """Charge the underlying type even while the unit is transported."""
    stats = unit_library.get(queries.get_base_unit_type(unit), {})
    return get_unit_upkeep(stats, nation_data, unit.get("owner"), unit=unit)


def get_max_fuel_conversion(nation_data_block):
    """Determines the maximum allowed Mat-to-Fuel conversion slider value based on tech."""
    res = nation_data_block.get("research", {})
    lvl = res.get("fuel_refining", 0)
    return min(c.MAX_CONVERSION_SLIDER_VAL, lvl * c.FUEL_REFINING_CONVERSION_PER_LVL)


def get_conscription_rate(country):
    return country.get("conscription_slider", c.DEFAULT_CONSCRIPTION_RATE)


def get_fuel_conversion_rate(country, *, max_conversion=None):
    """Read a saved selection or the configured rate, within the current research limit."""
    if max_conversion is None:
        max_conversion = queries.get_max_fuel_conversion(country)
    # A country that lost the research keeps its saved choice but cannot exceed the new limit.
    return min(country.get("mat_to_fuel_slider", c.DEFAULT_FUEL_CONVERSION_RATE), max_conversion)


def get_research_funding_rate(country):
    rate = country.get("research_funding_slider", c.DEFAULT_RESEARCH_FUNDING_RATE)
    return rate if valid_slider_rate(rate) else c.DEFAULT_RESEARCH_FUNDING_RATE


def valid_slider_rate(value, maximum=1.0):
    """Accept a numeric share of income for an economy slider, including both endpoints."""
    return type(value) in (int, float) and 0 <= value <= maximum


def get_research_funding_cost(rate, gross_materials):
    """Materials a funding rate takes from gross Materials income, like fuel conversion."""
    # Truncate like the other slider conversions in the economy breakdown.
    return int(max(0, gross_materials) * rate)


def _slider_conversion(income, rate, ratio):
    divisor = max(1, int(1 / ratio) if ratio > 0 else 1)
    if rate <= 0 or income < divisor:
        return 0, 0
    spent = (int(income * rate) // divisor) * divisor
    return -spent, int(spent * ratio)


def _apply_income_conversions(breakdown, country):
    # Conscription contributes Materials before fuel conversion and research funding take their shares.
    gross_manpower = sum(breakdown["manpower"].values())
    manpower, materials = _slider_conversion(gross_manpower, 1.0 - get_conscription_rate(country), c.CONSCRIPTION_RATIO)
    breakdown["manpower"]["conscription"] = manpower
    breakdown["materials"]["conscription"] = materials
    gross_materials = sum(breakdown["materials"].values())
    materials, fuel = _slider_conversion(gross_materials, get_fuel_conversion_rate(country), c.FUEL_CONVERSION_RATIO)
    breakdown["materials"]["conversion"] = materials
    breakdown["fuel"]["conversion"] = fuel
    return gross_materials


def get_funded_research_points(country, materials_spent, days_per_turn):
    """Return the points that paid funding adds across the full queue."""
    if materials_spent <= 0:
        return 0
    rate = get_research_funding_rate(country)
    return get_unmodified_research_points(days_per_turn) * rate * (2.0 - 1.0 * rate)


def get_research_funding_awards(country, materials_spent, normal_progress, *, days_per_turn):
    """Return bonus points per project after normal progress. Unusable points are lost."""
    bonus = get_funded_research_points(country, materials_spent, days_per_turn)
    remaining = {}
    for project in country.get("research_queue", []):
        tech_name = project["tech_name"]
        points = project["points_remaining"] - normal_progress[tech_name]
        if points > 0:
            remaining[tech_name] = points
    if bonus <= 0 or not remaining:
        return {}

    # Projects close to completion use less than an equal share. Redistribute
    # the spare points across the rest of the queue.
    awards = {}
    ordered = sorted(remaining.items(), key=lambda entry: entry[1])
    for index, (tech_name, points) in enumerate(ordered):
        projects_left = len(ordered) - index
        award = min(points, bonus / projects_left)
        awards[tech_name] = award
        bonus -= award
    return awards


def is_factory(building):
    """Whether a building is the game's own factory at any level. Units need one, and each one raises the price of the next."""
    return building == "Basic Factory" or building.startswith("Factory Lvl ")


def get_industry(province):
    """Returns the highest level of industry in the province."""
    level = 0
    for b in province.get("buildings", []):
        if b == "Basic Factory":
            level = max(level, 6)
        elif is_factory(b):
            lvl = int(b.split()[-1])
            level = max(level, 6 + lvl)
    # The construction site itself counts as Level 1 industry so Militia can be built on it!
    for q in province.get("building_queue", []):
        if q.get("item_name") == "Basic Factory":
            level = max(level, 1)
    return level


def has_industry(province):
    """Returns True if the province contains a Factory."""
    return get_industry(province) > 0


def has_basic_factory(province):
    """Returns True if the province contains a Basic Factory or better."""
    return get_industry(province) >= 6


def is_training_troops(province, view_filter=None, *, context=None):
    """Return whether the deployment queue contains a matching unit category."""
    return any("unit_type" in item and (view_filter is None or queries.unit_matches_view_filter(
        {"type": item["unit_type"]}, view_filter, context=context)) for item in province.get("unit_queue", []))


def is_constructing_building(province):
    """Returns True if the province has any buildings in its deployment queue."""
    return any(q.get("order_type") == "BUILDING" for q in province.get("building_queue", []))


def get_factory_count(nation, map_data):
    """Counts a nation's existing factories and new Basic Factories in progress."""
    return count_factories(prov for prov in map_data.values() if prov.get("owner") == nation)


def count_factories(provinces):
    """Count factories in provinces already grouped by owner."""
    count = 0
    for prov in provinces:
        count += sum(is_factory(building) for building in prov.get("buildings", ()))
        # A queued upgrade improves an existing factory. A Basic Factory adds one.
        count += sum(order.get("item_name") == "Basic Factory" for order in prov.get("building_queue", ()))
    return count


def has_core(nation, province):
    """True if `nation` should be treated as cored on `province`.

    Under the "Disable Cores" scenario rule, every nation counts as cored on
    every tile it owns -- no non-core penalties, and nothing left to manually
    core or decore. This only affects that own-territory reading; it doesn't
    touch the underlying `cores` list on the province, which other systems
    (claims, puppet release, etc.) still rely on.
    """
    if c.DISABLE_CORES:
        return True
    return nation in province.get("cores", [])


ADMINISTRATIVE_ACTIONS = {
    "CORE": ("Core Territory", "CORE_CONSTRUCTION_TURNS"),
    "REMOVE_CORE": ("Remove Cores", "REMOVE_CORE_TURNS"),
}

#: The scenario's whole-turn range for each administrative timer.
ADMINISTRATIVE_TURN_LIMITS = {
    "CORE": ("MIN_CORE_CONSTRUCTION_TURNS", "MAX_CORE_CONSTRUCTION_TURNS"),
    "REMOVE_CORE": ("MIN_REMOVE_CORE_TURNS", "MAX_REMOVE_CORE_TURNS"),
}


def get_administrative_turn_limits(order_type):
    """The (minimum, maximum) turns a scenario may set for one administrative action. A mod can put the default outside them."""
    low, high = ADMINISTRATIVE_TURN_LIMITS[order_type]
    default = getattr(c, ADMINISTRATIVE_ACTIONS[order_type][1])
    return min(getattr(c, low), default), max(getattr(c, high), default)


def get_administrative_library():
    """Editor rows and historical durations from the canonical core constants."""
    return {name: {"time": getattr(c, constant)}
            for name, constant in ADMINISTRATIVE_ACTIONS.values()}


def get_administrative_turns(order_type, scenario_settings=None):
    """The scenario's turns for one administrative action, within its limits.

    Older scenarios can hold a value outside the limits; it is clamped here.
    """
    name, constant = ADMINISTRATIVE_ACTIONS[order_type]
    default = getattr(c, constant)
    raw = get_category_setting(scenario_settings, "administrative_turn_overrides", {}).get(name, default)
    try:
        turns = int(raw)
    except (TypeError, ValueError):
        turns = default
    low, high = get_administrative_turn_limits(order_type)
    return max(low, min(high, turns))


CONVERSION_ACTIONS = {
    "TRUCK_SHIP": ("Truck / Ship Conversion", "TRUCK_CONVERT_TURNS"),
    "AIR_DROP_RECOVERY": ("Air Drop Recovery", "AIR_DROP_RECOVERY_TURNS"),
}


def get_conversion_turn_limits(action):
    """The (minimum, maximum) turns a scenario may set for one conversion. A mod can put the default outside them."""
    default = getattr(c, CONVERSION_ACTIONS[action][1])
    return min(c.MIN_CONVERSION_TURNS, default), max(c.MAX_CONVERSION_TURNS, default)


def get_conversion_turns(action, scenario_settings=None):
    """Read a scenario timer within the editor's limits. Older saves use defaults."""
    name, constant = CONVERSION_ACTIONS[action]
    overrides = get_category_setting(scenario_settings, "conversion_turn_overrides", {})
    raw = overrides.get(name) if isinstance(overrides, dict) else None
    # Settings can come from older saves or manually edited scenario files.
    if type(raw) is not int:
        raw = getattr(c, constant)
    low, high = get_conversion_turn_limits(action)
    return max(low, min(high, raw))


def get_conversion_library():
    """Supply editor rows from the shared timing defaults."""
    return {name: {"time": get_conversion_turns(action)}
            for action, (name, _constant) in CONVERSION_ACTIONS.items()}


def truck_ship_conversion_order(unit, scenario_settings=None, *, context=None):
    """Use one timer for both directions. Aircraft and Convoys have separate rules."""
    source = unit.get("type", "")
    if source.startswith("Truck"):
        target = "Ship"
    elif not source.startswith("Convoy") and is_naval_unit(source, context=context):
        target = "Truck"
    else:
        return None
    return {"type": "CONVERT", "to": target,
            "turns_left": get_conversion_turns("TRUCK_SHIP", scenario_settings)}


def is_administrative_action_enabled(order_type, scenario_settings=None):
    """Disabling an action leaves existing cores and their penalties intact."""
    settings = scenario_settings or {}
    name, _constant = ADMINISTRATIVE_ACTIONS[order_type]
    default = c.DISABLE_CORES if scenario_settings is None else c.DEFAULT_DISABLE_CORES
    return (not queries.get_scenario_flag("disable_cores", default, settings)
            and name not in get_category_setting(settings, "administrative_disabled", []))


def nation_has_any_core(nation, map_data):
    return any(nation in province.get("cores", []) for province in map_data.values())


def province_can_be_cored(nation, province, id_to_province, has_any_core):
    """A nation's cores must grow from the coast or from its existing cores.

    A nation with no cores at all can start anywhere. has_any_core comes from
    nation_has_any_core, so a caller that checks many provinces scans the map once.
    """
    if not has_any_core or province.get("is_coastal", False):
        return True
    for neighbor_id in province.get("neighbors", []):
        neighbor = id_to_province.get(neighbor_id)
        if neighbor and nation in neighbor.get("cores", []):
            return True
    return False


def province_has_garrison(nation, province):
    return any(unit.get("owner") == nation for unit in province.get("units", []))


def _core_manpower_cost(nation, map_data):
    """Manpower to core one more territory, before politics."""
    core_count = sum(1 for p in map_data.values() if nation in p.get("cores", []))
    return c.CORE_BASE_COST_MANPOWER + (c.CORE_SCALING_COST_MANPOWER * core_count)


def get_core_cost(nation, map_data, scenario_settings, nation_data):
    """Calculates the cost to core a territory dynamically.

    The political axis scales the price and shifts the scenario's turns. The
    order records both when it is placed, so a later shift changes neither.
    """
    turns = get_administrative_turns("CORE", scenario_settings)
    return {
        "cost_manpower": int(round(_core_manpower_cost(nation, map_data)
                                   * politics.axis_effect(nation_data, nation, "coring_cost"))),
        "cost_materials": 0,
        "cost_fuel": 0,
        "time": max(1, turns + int(round(politics.axis_effect(nation_data, nation, "coring_turns")))),
        "group": "administration"
    }


def get_remove_core_cost(nation, map_data, scenario_settings, nation_data):
    """Returns the cost dictionary for removing foreign cores.

    The political axis scales the price. The scenario's turns apply unchanged.
    """
    manpower_cost = max(0, _core_manpower_cost(nation, map_data) // 2)
    multiplier = politics.axis_effect(nation_data, nation, "remove_core_cost")
    return {
        "cost_manpower": int(round(manpower_cost * multiplier)),
        "cost_materials": int(round(max(0, manpower_cost // 2) * multiplier)),
        "cost_fuel": 0,
        "time": get_administrative_turns("REMOVE_CORE", scenario_settings),
        "group": "administration"
    }


def find_nearby_matching_core_tiles(origin_id, core_nation, current_owner, map_data, id_to_province, max_distance):
    """BFS from origin province to find tiles within max_distance that have core_nation as a core and are owned by current_owner."""
    candidates = []
    visited = {origin_id}
    queue = [(origin_id, 0)]
    
    while queue:
        current_id, dist = queue.pop(0)
        if dist >= max_distance:
            continue
            
        current_prov = id_to_province.get(current_id)
        if not current_prov:
            continue
            
        for n_id in current_prov.get("neighbors", []):
            if n_id in visited:
                continue
            visited.add(n_id)
            
            n_prov = id_to_province.get(n_id)
            if not n_prov:
                continue
            
            # Skip water tiles
            if is_water_province(n_prov):
                continue
                
            next_dist = dist + 1
            
            # Check if this tile qualifies as a rebellion spread target
            if (n_id != origin_id 
                and core_nation in n_prov.get("cores", []) 
                and n_prov.get("owner") == current_owner
                and not n_prov.get("units", [])):
                candidates.append(n_prov)
            
            if next_dist < max_distance:
                queue.append((n_id, next_dist))
    
    random.shuffle(candidates)
    return candidates


def generate_rebellion_name(cores_on_tile, nation_data):
    """Generates a thematic rebellion name from core adjectives and a random term.
    Returns (rebel_id, rebel_display_name)."""
    
    # Build combined adjective from all cores on the tile
    adjectives = []
    for core in cores_on_tile:
        core_data = nation_data.get(core, {})
        if core_data.get("is_rebellion", False):
            continue
            
        adj = core_data.get("adjective", "")
        if not adj:
            # Fallback: try loading from disk
            from data.io import country_io
            disk_data = country_io.get_country_stats(core)
            adj = disk_data.get("adjective", core)
        if adj:
            adjectives.append(adj)
    
    combined_adj = "-".join(adjectives) if adjectives else "Unknown"
    
    # Pick a random term
    term = random.choice(REBELLION_TERMS)
    
    base_name = f"{combined_adj} {term}"
    
    final_name = queries.unique_country_name(base_name, nation_data)
    
    # Generate a safe ID (lowercase)
    rebel_id = final_name.lower()
    # Ensure ID uniqueness too
    if rebel_id in nation_data:
        suffix = 2
        while f"{rebel_id} {suffix}" in nation_data:
            suffix += 1
        rebel_id = f"{rebel_id} {suffix}"
    
    return rebel_id, final_name


def basic_factory_cost(count):
    """The price of a Basic Factory for a country that has `count` factories."""
    x = c.BASIC_FACTORY_BASE_COST_X + (c.BASIC_FACTORY_COST_MULTIPLIER * count)
    return {"cost_materials": x * 2, "cost_manpower": x, "cost_fuel": 0}


def get_building_cost(b_name, nation, map_data, bldg_lib, nation_data, *, context=None, research=None, factory_count=None):
    """Dynamically scales the building cost, bypassing the JSON for Basic Factories.

    Strategy and active policies scale fort prices. The Economic axis scales
    other building prices. Research adds building-specific increases.
    Pass a nation to include its political effects. An explicit research mapping
    prices hypothetical research levels. Orders record what they paid for refunds.
    A planning pass can pass its current factory count to reuse the same price rule.

    Time is left untouched -- it comes straight from bldg_lib, so it already
    reflects both the recipes.py default and any construction turns override from Edit Unit / Building Stats.
    """
    stats = bldg_lib.get(b_name, {}).copy()
    if b_name in DYNAMIC_COST_BUILDINGS:
        count = get_factory_count(nation, map_data) if factory_count is None else factory_count
        stats.update(basic_factory_cost(count))
    if nation is None:
        multiplier = 1.0
    elif stats.get("group") == "fortification":
        multiplier = politics.axis_policy_multiplier(nation_data, nation, "fort_cost")
    else:
        multiplier = politics.axis_effect(nation_data, nation, "building_cost")
    if research is None:
        research = (nation_data or {}).get(nation, {}).get("research", {})
    if stats and research:
        tree = queries.get_tech_tree(bldg_lib if context is None else context)
        family = base_item_name_from_text(b_name)
        levels = _research_effect_levels(research, tree, "building_cost_modifiers")
        increase = fsum(modifier["increase"] * level for tech, level in levels
                        for modifier in tree[tech]["building_cost_modifiers"]
                        if family in modifier["building_families"])
        multiplier *= 1.0 + increase
    for res in c.ECON_RESOURCE_KEYS:
        if f"cost_{res}" in stats:
            stats[f"cost_{res}"] = int(round(stats[f"cost_{res}"] * multiplier))
    return stats


def _modify_resources(nation_data_block, costs_dict, is_refund=False):
    """Unified helper to add or subtract resources from a nation."""
    modifier = 1 if is_refund else -1
    for res in c.ECON_RESOURCE_KEYS:
        new_val = nation_data_block.get(res, 0) + (costs_dict.get(f"cost_{res}", 0) * modifier)
        nation_data_block[res] = max(0, new_val) if not is_refund else new_val


def refund_resources(nation_data_block, costs_dict): _modify_resources(nation_data_block, costs_dict, is_refund=True)


def deduct_resources(nation_data_block, costs_dict): _modify_resources(nation_data_block, costs_dict, is_refund=False)


def refund_queue_item(nation_data_block, item, owner=None, map_data=None, *, context=None):
    """Refunds one cancelled production/construction queue entry.

    Entries carry a "refund" dict recording what was actually paid, which is
    what a cancellation should hand back -- the library price can have changed
    since (a discount, a tech, a different owner). Older saves predate that
    field, so fall back to pricing the item from the libraries.

    Callers used to spell this out themselves, and one of them
    (map_logic/ai/automation_logic.py) read a "building_type" key that queue
    entries never had, so cancelling a building queue refunded nothing at all.
    """
    if "refund" in item:
        refund_resources(nation_data_block, item["refund"])
        return

    stats = {}
    if item.get("order_type") == "BUILDING":
        # Queues without recorded payments predate research-based surcharges.
        stats = queries.get_building_cost(item.get("item_name"), owner, map_data, queries.get_building_library(context),
                                          world_for(context).nation_data, research={})
    elif "unit_type" in item:
        stats = queries.get_unit_library(context).get(item["unit_type"], {})
    refund_resources(nation_data_block, stats)


def can_afford(nation_data_block, costs_dict):
    """Returns True if the nation has enough resources to cover the costs."""
    return all(nation_data_block.get(res, 0) >= costs_dict.get(f"cost_{res}", 0) for res in c.ECON_RESOURCE_KEYS)


def get_conscription_damage_bonus(country_data):
    """Return the extra damage fraction from reduced conscription.

    Two exponential segments meet smoothly at half conscription.
    Full, half, quarter, and zero conscription give zero, quarter, half, and full bonus.
    Missing slider values use the configured conscription default.
    """
    conscription = max(0.0, min(1.0, get_conscription_rate(country_data)))
    bonus_at_half = c.CONSCRIPTION_MAX_DAMAGE_BONUS / 4.0
    if conscription <= 0.5:
        return c.CONSCRIPTION_MAX_DAMAGE_BONUS * 2.0 ** (-4.0 * conscription)
    return bonus_at_half * (2.0 ** (2.0 * (1.0 - conscription)) - 1.0)


def get_country_damage_multiplier(country_id, nation_data):
    """Return national damage modifiers without any unit health penalty."""
    country = nation_data.get(country_id, {})
    return (politics.damage_multiplier(nation_data, country_id)
            * (1.0 + queries.get_conscription_damage_bonus(country)))


def get_siphon_rates(nation_data_block):
    """Returns a puppet's per-resource siphon rates, creating the block if missing."""
    return nation_data_block.setdefault("siphon_rates", {res: 0.0 for res in c.ECON_RESOURCE_KEYS})


def get_new_puppet_siphon_rates(nation_data_block):
    """Returns a copy of the siphon rates a master gives each Integrated puppet it creates."""
    saved = nation_data_block.get("new_puppet_siphon_rates", {})
    return {res: min(c.MAX_PUPPET_SIPHON, saved.get(res, 0.0)) for res in c.ECON_RESOURCE_KEYS}


def _research_effect_levels(research, tree, effect):
    """Return (tech, capped level) for each completed research effect.

    Keep research order so output bonuses multiply in the same order for every caller.
    """
    return tuple((tech, min(level, tree[tech]["max_lvl"]))
                 for tech, level in research.items()
                 if level > 0 and tech in tree and tree[tech].get(effect))


def get_unit_training(research, *, context=None):
    """Return the completed training that changes each unit settings family."""
    tree = queries.get_tech_tree(context)
    return {family: tree[tech]["unit_training"]
            for tech, _level in _research_effect_levels(research, tree, "unit_training")
            for family in tree[tech]["unit_training"]["unit_families"]}


def get_trained_unit_stats(name, unit_library, training, *, context=None):
    """Return a unit's library stats with the production time and added health of one country's training.

    `training` is that country's get_unit_training result.
    """
    stats = unit_library[name]
    if not training:
        return stats
    effect = training.get(get_base_item_name(name, context=unit_library if context is None else context))
    if effect is None:
        return stats
    return {**stats, "production_time": effect["turns"],
            "health": stats.get("health", c.DEFAULT_UNIT_HP) + effect["health"]}


def get_rushed_health_fraction(order):
    """Return the share of maximum health that a completed unit order spawns with.

    A rushed order skips one turn and records its normal training turns. The unit has the
    share of training that it received, less a penalty on the share that it skipped.
    """
    normal = order.get("normal_turns")
    if not normal:
        return 1.0
    trained = (normal - 1) / normal
    return trained - (1.0 - trained) * c.RUSHED_TRAINING_HEALTH_PENALTY


def get_unit_research_turn_library():
    """Supply editor rows for each technology that sets a production time."""
    return {tech: {"time": data["unit_training"]["turns"]}
            for tech, data in queries.get_tech_tree().items() if "unit_training" in data}


def get_building_output_modifiers(research, building_library=None, *, context=None, cache=None):
    """Prepare percentage multipliers and flat additions for each building output.

    `cache` is an optional dict for one pass over one building library.
    Nations with the same output research then share one result, so do not change the result.
    """
    if context is None:
        context = building_library
    if building_library is None:
        building_library = queries.get_building_library(context)
    tree = queries.get_tech_tree(context)
    levels = _research_effect_levels(research, tree, "building_output_bonuses")
    if cache is not None and levels in cache:
        return cache[levels]
    bonuses = [(bonus, level) for tech, level in levels
               for bonus in tree[tech]["building_output_bonuses"]]
    multipliers = {}
    additions = {}
    modifiers = {"multipliers": multipliers, "additions": additions}
    if cache is not None:
        cache[levels] = modifiers
    if not bonuses:
        return modifiers
    for name, stats in building_library.items():
        values = {res: 1.0 for res in c.ECON_RESOURCE_KEYS}
        flat = {res: 0.0 for res in c.ECON_RESOURCE_KEYS}
        family = get_base_item_name(name, context=context)
        for bonus, level in bonuses:
            if (family in bonus.get("building_families", [])
                    or stats.get("group") in bonus.get("building_groups", [])):
                for resource, amount in bonus.get("outputs", {}).items():
                    values[resource] *= (1.0 + amount) ** level
                for resource, amount in bonus.get("flat_outputs", {}).items():
                    flat[resource] += amount * level
        multipliers[name] = values
        additions[name] = flat
    return modifiers


#: Building costs and outputs that Edit Unit / Building Stats and the map editor change.
BUILDING_STAT_FIELDS = tuple(f"{kind}_{resource}" for kind in ("cost", "prod") for resource in c.ECON_RESOURCE_KEYS)

#: The groups of the game's buildings, in the order of the Production screen.
BUILDING_GROUPS = ("industry", "fortification", "recruitment")

#: Buildings whose costs get_building_cost calculates. Their stored costs are not used or edited.
DYNAMIC_COST_BUILDINGS = frozenset({"Basic Factory"})


def get_building_level(name):
    """Return the numbered level of a building, or one for an unnumbered building."""
    _family, separator, level = name.rpartition(" Lvl ")
    try:
        return max(1, int(level)) if separator else 1
    except ValueError:
        return 1


def _whole(value):
    return int(value) if float(value).is_integer() else value


def get_building_stat_defaults(building_library=None):
    """Read each building family's level 1 values and per-level increases, as recipes.py builds them.

    Families keep library order.
    A family with more than one level also has a <field>_per_level increase for each field.
    """
    if building_library is None:
        # The live library can omit buildings disabled in the previous game.
        building_library = read_library(c.BUILDING_DATA_PATH, "building_library")
    families = {}
    for name, stats in building_library.items():
        families.setdefault(base_item_name_from_text(name), []).append((get_building_level(name), stats))
    defaults = {}
    for family, members in families.items():
        members.sort(key=lambda member: member[0])
        (first_level, first), (last_level, last) = members[0], members[-1]
        fields = {}
        for key in BUILDING_STAT_FIELDS:
            if family in DYNAMIC_COST_BUILDINGS and key.startswith("cost_"):
                continue
            step = ((last.get(key, 0) - first.get(key, 0)) / (last_level - first_level)
                    if last_level > first_level else 0)
            fields[key] = _whole(first.get(key, 0) - (first_level - 1) * step)
            if last_level > first_level:
                fields[f"{key}_per_level"] = _whole(step)
        defaults[family] = fields
    return defaults


def get_building_stat_overrides(raw, defaults):
    """Keep valid level 1 values and increases. Missing or malformed fields use library defaults."""
    if not isinstance(raw, dict):
        return {}
    overrides = {}
    for family, fields in defaults.items():
        values = raw.get(family)
        if not isinstance(values, dict):
            continue
        changed = {key: values[key] for key, default in fields.items()
                   if type(values.get(key)) is int and values[key] >= 0 and values[key] != default}
        if changed:
            overrides[family] = changed
    return overrides


def apply_building_stat_overrides(building_library, settings):
    """Apply scenario costs and outputs to a freshly loaded building library.

    `settings` holds the values that apply. See queries.effective_scenario_settings.
    A changed field uses value = level 1 value + (level - 1) x increase for every level of the family.
    Unchanged fields keep their library values.
    """
    defaults = get_building_stat_defaults(building_library)
    overrides = get_building_stat_overrides((settings or {}).get("building_stat_overrides"), defaults)
    for name, stats in building_library.items():
        family = base_item_name_from_text(name)
        changed = overrides.get(family)
        if not changed:
            continue
        level = get_building_level(name)
        for key in BUILDING_STAT_FIELDS:
            step_key = f"{key}_per_level"
            if key in changed or step_key in changed:
                start = changed.get(key, defaults[family][key])
                step = changed.get(step_key, defaults[family].get(step_key, 0))
                stats[key] = max(0, round(start + (level - 1) * step))


def get_building_output(building_name, research, building_library=None, *, context=None, multipliers=None, modifiers=None, factory_multiplier=1.0):
    """Return building yields with national modifiers before territory penalties."""
    if building_library is None:
        building_library = queries.get_building_library(context)
    if modifiers is None:
        modifiers = get_building_output_modifiers(research, building_library, context=context)
    if multipliers is None:
        multipliers = modifiers["multipliers"]
    stats = building_library.get(building_name, {})
    values = multipliers.get(building_name, {})
    additions = modifiers["additions"].get(building_name, {})
    output_multiplier = factory_multiplier if stats.get("group") == "industry" else 1.0
    return {res: (stats.get(f"prod_{res}", 0) + additions.get(res, 0)) * values.get(res, 1.0) * output_multiplier
            for res in c.ECON_RESOURCE_KEYS}


def basic_factory_stage(project, building_library):
    """The stage of a Basic Factory that is under construction, from 0. Its output and its picture grow with each stage."""
    stages = len(c.BASIC_FACTORY_CONSTRUCTION_OUTPUT_FRACTIONS)
    turns = building_library.get("Basic Factory", {}).get("time", stages)
    elapsed = turns - project.get("turns_remaining", turns)
    return int(max(0, min(stages - 1, elapsed // max(1, turns // stages))))


def get_province_building_output(province, research, building_library=None, *, context=None, multipliers=None, modifiers=None, factory_multiplier=1.0,
                                 non_core_multiplier=None):
    """Apply building bonuses and territory penalties, including factory construction yields.

    ``non_core_multiplier`` is the owner's economic non-core building output;
    callers pass it beside ``factory_multiplier``. Omitted, it is the centre of
    the axis.
    """
    if building_library is None:
        building_library = queries.get_building_library(context)
    if modifiers is None:
        modifiers = get_building_output_modifiers(research, building_library, context=context)
    if multipliers is None:
        multipliers = modifiers["multipliers"]
    if non_core_multiplier is None:
        non_core_multiplier = politics.effect_at("non_core_building_output", c.POLITICS_START)
    territory_mult = 1.0 if queries.has_core(province.get("owner"), province) else non_core_multiplier
    output = {res: 0 for res in c.ECON_RESOURCE_KEYS}
    for name in province.get("buildings", []):
        yields = queries.get_building_output(name, research, building_library, context=context,
                                    multipliers=multipliers, modifiers=modifiers, factory_multiplier=factory_multiplier)
        for res in c.ECON_RESOURCE_KEYS:
            output[res] += int(yields[res] * territory_mult)
    for project in province.get("building_queue", []):
        if project.get("item_name") == "Basic Factory":
            fraction = c.BASIC_FACTORY_CONSTRUCTION_OUTPUT_FRACTIONS[basic_factory_stage(project, building_library)]
            materials = queries.get_building_output("Basic Factory", research, building_library, context=context,
                                           multipliers=multipliers, modifiers=modifiers, factory_multiplier=factory_multiplier)["materials"]
            output["materials"] += int(materials * fraction * territory_mult)
    return output


def building_line(name, building_library):
    """The line of a building, or None. A province has one building of each line, and an upgrade replaces it.

    The game's buildings use their group as the line. A mod's new building has its own line, so it stands beside the
    others, while its group still selects the rules, such as fort costs.
    """
    stats = building_library.get(name, {})
    return stats.get("line") or stats.get("group")


def building_lines(building_library):
    """{line: its group} of every line of buildings. The game's own lines come first, in the order of the Production screen."""
    found = {building_line(name, building_library): stats.get("group") for name, stats in building_library.items()}
    order = [line for line in BUILDING_GROUPS if line in found]
    return {line: found[line] for line in dict.fromkeys(order + list(found))}


def _buildings_by_line(building_library):
    """{line: its buildings in library order}. A world keeps this until its rules are rebuilt."""
    indexes = building_library.runtime_rules.indexes if isinstance(building_library, ActiveLibrary) else {}
    lines = indexes.get("buildings_by_line")
    if lines is None:
        lines = indexes["buildings_by_line"] = {}
        for name in building_library:
            lines.setdefault(building_line(name, building_library), []).append(name)
    return lines


def next_building_in_group(group_id, current_buildings, building_library):
    """The building a province can queue next in the line `group_id`, or None at the top.

    The first building of the line when the province has none of it, otherwise
    the one after the highest it owns, in library order. The Production screen
    offers this and the AI builds it, so both read it here.
    """
    b_list = _buildings_by_line(building_library).get(group_id, ())
    owned_in_group = [b for b in current_buildings if building_line(b, building_library) == group_id]
    if not owned_in_group:
        return b_list[0] if b_list else None
    target = None
    for i, b_name in enumerate(b_list):
        if b_name in owned_in_group:
            if i + 1 < len(b_list):
                target = b_list[i+1]
    return target


def buildings_after_adding(current_buildings, name, building_library):
    """A province's buildings once `name` stands there: it replaces any other building of its line."""
    group_id = building_line(name, building_library)
    return [b for b in current_buildings
            if b != name and (not group_id or building_line(b, building_library) != group_id)] + [name]


def group_yields(province, target, research, building_library, *, context=None, factory_multiplier=1.0,
                 non_core_multiplier=None, modifiers=None):
    """(output with `target` built, output of its line today) for one province.

    "Today" counts what the province already has in `target`'s line, plus any
    of that line under construction. The Production screen shows the two side
    by side, and the AI values a building by their difference, so a building is
    worth to the AI exactly what the screen tells a player it adds.
    A caller evaluating several candidates can pass the same prepared research
    modifiers for all candidates with that research and building library.
    """
    if modifiers is None:
        modifiers = get_building_output_modifiers(research, building_library, context=context)
    group_id = building_line(target, building_library)
    owner, cores = province.get("owner"), province.get("cores", [])
    new = get_province_building_output(
        {"owner": owner, "cores": cores, "buildings": [target]},
        research, building_library, context=context, factory_multiplier=factory_multiplier,
        non_core_multiplier=non_core_multiplier, modifiers=modifiers)
    previous = get_province_building_output(
        {"owner": owner, "cores": cores,
         "buildings": [name for name in province.get("buildings", [])
                       if building_line(name, building_library) == group_id],
         "building_queue": [project for project in province.get("building_queue", [])
                            if building_line(project.get("item_name"), building_library) == group_id]},
        research, building_library, context=context, factory_multiplier=factory_multiplier,
        non_core_multiplier=non_core_multiplier, modifiers=modifiers)
    return new, previous


class ProvinceProduction:
    """Gross province output shared by national income and local supply."""

    def __init__(self, nation_data, context):
        self.nation_data = nation_data
        self.context = context
        self.library = queries.get_building_library(context)
        self.countries = {}
        self.buildings = {}
        self.country_buildings = {}
        self.province_breakdowns = {}
        self.totals = {}

    def country(self, owner):
        if owner not in self.countries:
            research = self.nation_data.get(owner, {}).get("research", {})
            self.countries[owner] = {
                "dynamic_yields": {**c.BASE_YIELDS, "manpower": c.BASE_YIELDS["manpower"] + research.get("general_recruitment", 0) * c.GENERAL_RECRUITMENT_BONUS},
                "resource_mult": 1.0 + research.get("resource_refining", 0) * c.RESOURCE_REFINING_BONUS_PER_LVL,
                "tile_manpower_multiplier": politics.axis_effect(self.nation_data, owner, "tile_manpower"),
                "non_core_province_multiplier": politics.axis_effect(self.nation_data, owner, "non_core_province_output"),
                "deposit_multiplier": politics.axis_effect(self.nation_data, owner, "deposit_output"),
                "non_core_building_multiplier": politics.axis_effect(self.nation_data, owner, "non_core_building_output"),
                "factory_multiplier": politics.factory_output_multiplier(self.nation_data, owner),
            }
        return self.countries[owner]

    def output_multiplier(self, province):
        if is_province_in_active_combat(province, self.nation_data):
            return c.CONTESTED_PROVINCE_OUTPUT_MULTIPLIER
        return 1.0

    def tile_yield(self, province):
        """Return (is_core, territory_multipliers, base_tile_yields) for one province."""
        owner = province.get("owner", "Unclaimed")
        economy = self.country(owner)
        is_core = queries.has_core(owner, province)
        output_multiplier = self.output_multiplier(province)
        territory = {resource: output_multiplier * (1.0 if is_core else c.NON_CORE_MULTIPLIERS[resource] * economy["non_core_province_multiplier"])
                     for resource in c.ECON_RESOURCE_KEYS}
        yields = {resource: territory[resource] * economy["dynamic_yields"][resource] for resource in c.ECON_RESOURCE_KEYS}
        yields["manpower"] *= economy["tile_manpower_multiplier"]
        return is_core, territory, yields

    def breakdown(self, province):
        owner = province["owner"]
        economy = self.country(owner)
        is_core, territory, yields = self.tile_yield(province)

        deposits = dict.fromkeys(c.ECON_RESOURCE_KEYS, 0)
        resources = province.get("resources", {})
        if isinstance(resources, dict):
            refining = economy["resource_mult"] * economy["deposit_multiplier"]
            for deposit, resource in c.NATURAL_RESOURCE_OUTPUTS.items():
                deposits[resource] += int(resources.get(deposit, 0)) * territory[resource] * refining

        return {"core" if is_core else "non_core": yields, "resources": deposits, "buildings": self.building_output(province)}

    def core_gain(self, province):
        """What a core of its owner adds to one province's output per turn."""
        cored = self.breakdown({**province, "cores": [*province.get("cores", []), province["owner"]]})
        current = self.breakdown(province)
        return {resource: sum(output[resource] for output in cored.values()) - sum(output[resource] for output in current.values())
                for resource in c.ECON_RESOURCE_KEYS}

    def _cached_breakdown(self, province):
        # A capture forecast can end combat even when ownership stays the same.
        key = province["id"], province["owner"], self.output_multiplier(province)
        if key not in self.province_breakdowns:
            self.province_breakdowns[key] = self.breakdown(province)
        return self.province_breakdowns[key]

    def total_output(self, province):
        key = province["id"], province["owner"], self.output_multiplier(province)
        if key not in self.totals:
            breakdown = self._cached_breakdown(province)
            self.totals[key] = {resource: sum(output[resource] for output in breakdown.values()) for resource in c.ECON_RESOURCE_KEYS}
        return self.totals[key]

    def income_conversions_by_province(self, owner, provinces):
        """Attribute national conscription and fuel conversions to owned land provinces."""
        country = self.nation_data.get(owner, {})
        if owner in c.UNPLAYABLE_NATIONS or (get_conscription_rate(country) >= 1.0 and get_fuel_conversion_rate(country) <= 0):
            return {}
        breakdown = empty_income_breakdown()
        for resource in ("manpower", "materials"):
            breakdown[resource]["base"] = c.COUNTRY_BASE_YIELDS[resource]
        land_manpower = {}
        land_materials = {}
        for province in provinces:
            output = self._cached_breakdown(province)
            _add_province_income(breakdown, output)
            if not is_water_province(province):
                total = self.total_output(province)
                land_manpower[province["id"]] = total["manpower"]
                land_materials[province["id"]] = total["materials"]
        if not land_materials:
            return {}
        gross_manpower = sum(breakdown["manpower"].values())
        gross_materials = _apply_income_conversions(breakdown, country)
        con_man = breakdown["manpower"]["conscription"]
        con_mat = breakdown["materials"]["conscription"]
        fuel_mat = breakdown["materials"]["conversion"]
        fuel_out = breakdown["fuel"]["conversion"]
        if not (con_man or con_mat or fuel_mat or fuel_out):
            return {}

        tile_count = len(land_materials)
        national_man_share = max(0, gross_manpower - fsum(land_manpower.values())) / tile_count if gross_manpower > 0 else 0
        # Attribute conscription materials to land tiles first so fuel conversion shares the same local sources.
        conscription = {}
        local_materials = {}
        for key in land_materials:
            man_amount = land_manpower[key]
            man_delta = con_man * man_amount / gross_manpower if gross_manpower > 0 and con_man else 0.0
            mat_delta = con_mat * (man_amount + national_man_share) / gross_manpower if gross_manpower > 0 and con_mat else 0.0
            conscription[key] = {"manpower": man_delta, "materials": mat_delta}
            local_materials[key] = land_materials[key] + mat_delta

        # National base materials have no local source; spread their fuel across owned land
        # and charge local supply only for local and conscription-attributed materials.
        national_mat_share = max(0, gross_materials - fsum(local_materials.values())) / tile_count if gross_materials > 0 else 0
        conversions = {}
        for key, mat_amount in local_materials.items():
            con_entry = conscription[key]
            mat_spent = fuel_mat * mat_amount / gross_materials if gross_materials > 0 and fuel_mat else 0.0
            fuel_gained = fuel_out * (mat_amount + national_mat_share) / gross_materials if gross_materials > 0 and fuel_out else 0.0
            fuel_entry = {"materials": mat_spent, "fuel": fuel_gained}
            conversions[key] = {
                "manpower": con_entry["manpower"],
                "materials": con_entry["materials"] + mat_spent,
                "fuel": fuel_gained,
                "conscription": con_entry,
                "conversion": fuel_entry,
            }
        return conversions

    def building_output(self, province):
        owner = province["owner"]
        economy = self.country(owner)
        research = self.nation_data.get(owner, {}).get("research", {})
        if owner not in self.country_buildings:
            self.country_buildings[owner] = get_building_output_modifiers(research, self.library, context=self.context, cache=self.buildings)
        output = queries.get_province_building_output(
            province, research, self.library, modifiers=self.country_buildings[owner], factory_multiplier=economy["factory_multiplier"],
            non_core_multiplier=economy["non_core_building_multiplier"])
        multiplier = self.output_multiplier(province)
        return {resource: amount * multiplier for resource, amount in output.items()} if multiplier != 1.0 else output


def calculate_all_economies(map_data, nation_data, *, context=None, countries=None):
    """Standardized economy calculator. Single source of truth for UI and Turn Processor.

    `countries` limits the work to those countries. Income moves between a
    master and its Integrated Puppets, so include both sides (_economy_group).
    """
    if context is None:
        context = nation_data
    unit_library = queries.get_unit_library(context)
    production = ProvinceProduction(nation_data, context)
    econ_data = {}
    for name, n_data in list(nation_data.items()):
        if countries is not None and name not in countries:
            continue
        research = n_data.get("research", {})
        bergius_bonus = c.BERGIUS_FUEL_BONUS if research.get("bergius_process", 0) > 0 else 0
        breakdown = empty_income_breakdown()
        for resource in c.ECON_RESOURCE_KEYS:
            breakdown[resource]["base"] = c.COUNTRY_BASE_YIELDS[resource] + (bergius_bonus if resource == "fuel" else 0)
        econ_data[name] = {**production.country(name), "breakdown": breakdown, "upkeep": dict.fromkeys(c.ECON_RESOURCE_KEYS, 0),
                           "total_inc": dict.fromkeys(c.ECON_RESOURCE_KEYS, 0)}

    for province in map_data.values():
        owner = province.get("owner")
        if owner in econ_data and owner not in c.UNPLAYABLE_NATIONS:
            _add_province_income(econ_data[owner]["breakdown"], production.breakdown(province))

        for unit in units_with_air_cargo(province.get("units", [])):
            owner = unit.get("owner")
            if owner in econ_data:
                for resource, amount in get_live_unit_upkeep(unit, unit_library, nation_data).items():
                    econ_data[owner]["upkeep"][resource] += amount

    # Finalize totals and calculate conversions
    for name, data in econ_data.items():
        n_data = nation_data.get(name, {})
        data["gross_materials"] = _apply_income_conversions(data["breakdown"], n_data)
        data["breakdown"]["materials"]["research_funding"] = -get_research_funding_cost(get_research_funding_rate(n_data), data["gross_materials"])

        for res in c.ECON_RESOURCE_KEYS:
            produced_income = sum(data["breakdown"][res].values())
            policy_multiplier = politics.resource_multiplier(nation_data, name, res)
            # A policy changes what the country produces, never standing-army
            # upkeep.  Store the difference in the same breakdown that powers
            # the economy panel, so its displayed total matches the turn result.
            data["breakdown"][res]["policy"] = produced_income * (policy_multiplier - 1.0)
            data["total_inc"][res] = sum(data["breakdown"][res].values())

        # --- PUPPET SIPHONING LOGIC ---
        master = n_data.get("master", "")
        if master and master in econ_data and n_data.get("puppet_type") == c.PUPPET_TYPE_INTEGRATED:
            siphon_rates = get_siphon_rates(n_data)

            for res in c.ECON_RESOURCE_KEYS:
                siphon_amt = int(max(0, data["total_inc"][res]) * min(c.MAX_PUPPET_SIPHON, siphon_rates.get(res, 0.0)))
                data["total_inc"][res] -= siphon_amt
                econ_data[master]["total_inc"][res] += siphon_amt
                data["breakdown"][res]["siphon"] = -siphon_amt
                econ_data[master]["breakdown"][res]["siphon_income"] += siphon_amt

    return econ_data


_NUMBER_ABBREV_TIERS = [
    (1_000_000_000_000, "T"),
    (1_000_000_000, "B"),
    (1_000_000, "M"),
    (1_000, "K"),
]


def format_number(value):
    """Abbreviates a number to at most 3 significant digits (e.g. 1543 -> '1.54K',
    1234567 -> '1.23M'). Used for in-game resource/unit displays; economy screens
    that need exact figures should format their own values instead of calling this."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)

    sign = "-" if num < 0 else ""
    num = abs(num)

    if num < 1000:
        return f"{sign}{int(round(num))}"

    divisor, suffix = next(d_s for d_s in _NUMBER_ABBREV_TIERS if num >= d_s[0])
    scaled = num / divisor
    decimals = 0 if scaled >= 100 else (1 if scaled >= 10 else 2)
    scaled = round(scaled, decimals)

    # Rounding can push into the next tier (e.g. 999.995K -> "1000K"); bump up
    # a tier when one exists. The top tier (T) has none, so it just grows digits,
    # e.g. "1000T", as intended once numbers run past the trillions.
    if scaled >= 1000 and suffix != "T":
        idx = next(i for i, d_s in enumerate(_NUMBER_ABBREV_TIERS) if d_s[1] == suffix)
        divisor, suffix = _NUMBER_ABBREV_TIERS[idx - 1]
        scaled = num / divisor
        decimals = 0 if scaled >= 100 else (1 if scaled >= 10 else 2)
        scaled = round(scaled, decimals)

    text = f"{scaled:.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")

    return f"{sign}{text}{suffix}"


def get_resource_hud_strings(context, include_net=False, target_nation=None):
    """Generates unified resource tracking strings and colors for all UI HUDs."""
    world_state = world_for(context)
    session_state = session_for(context)

    if target_nation is None:
        target_nation = session_state.player_country

    # A tactical division manages no resources, so its host country's stockpile is not shown.
    if session_state.tactical_mode and session_state.player_unit and target_nation == session_state.player_country:
        return []

    n_data = world_state.nation_data.get(target_nation, {})
    manpower = int(n_data.get("manpower", 0))
    materials = int(n_data.get("materials", 0))
    fuel = int(n_data.get("fuel", 0))

    res_order = [
        ("manpower", "Manpower", c.COLOR_RESOURCE_MANPOWER, manpower),
        ("materials", "Materials", c.COLOR_RESOURCE_MATERIALS, materials),
        ("fuel", "Fuel", c.COLOR_RESOURCE_FUEL, fuel)
    ]
    
    total_inc = {r: 0 for r in c.ECON_RESOURCE_KEYS}
    total_upkeep = {r: 0 for r in c.ECON_RESOURCE_KEYS}

    # Only the planning map asks for net income. It prepares the projection
    # when the economy or player changes, before drawing the resource HUD.
    if include_net and target_nation == session_state.player_country:
        cached = getattr(context, "econ_cache", None)
        if cached:
            total_inc, total_upkeep, _ = cached

    def fmt_net(inc, exp):
        net = round(inc - exp)
        return f" (+{format_number(net)})" if net >= 0 else f" ({format_number(net)})"

    hud_strings = []
    for res_key, name, color, p_val in res_order:
        net_str = fmt_net(total_inc.get(res_key, 0), total_upkeep.get(res_key, 0)) if include_net else ""
        hud_strings.append((f"{name}: {format_number(p_val)}{net_str}", color))
            
    return hud_strings


def _economy_group(country, nation_data):
    """The countries whose income decides one country's economy: itself, its Integrated Puppets, and its master."""
    group = [country]
    for member in group:
        group.extend(name for name, record in nation_data.items()
                     if record.get("master") == member and record.get("puppet_type") == c.PUPPET_TYPE_INTEGRATED and name not in group)
    return {*group, nation_data.get(country, {}).get("master", "")}


def get_economy_projections(target_nation, map_data, nation_data, *, context=None):
    """Pulls a specific nation's UI data from the unified calculator."""
    if context is None:
        context = nation_data
    all_econ = queries.calculate_all_economies(map_data, nation_data, context=context, countries=_economy_group(target_nation, nation_data))
    p_econ = all_econ.get(target_nation, {})
    
    if not p_econ:
        return (
            {r: 0 for r in c.ECON_RESOURCE_KEYS},
            {r: 0 for r in c.ECON_RESOURCE_KEYS},
            empty_income_breakdown()
        )
        
    return p_econ["total_inc"], p_econ["upkeep"], p_econ["breakdown"]


def get_net_materials_income(economy):
    """Materials left after existing conversions, transfers, and upkeep."""
    return economy["total_inc"]["materials"] - economy["upkeep"]["materials"]


def get_research_funding_spent(breakdown):
    """Materials the economy breakdown sends to research funding this turn."""
    return -breakdown["materials"]["research_funding"]


def get_projected_research_funding_awards(context, country_id):
    """Estimate next turn's funding points per project from the current planning state."""
    world = world_for(context)
    country = world.nation_data[country_id]
    if not country.get("research_queue") or not get_research_funding_rate(country):
        return {}
    economy = queries.calculate_all_economies(world.map_data, world.nation_data, context=context).get(country_id)
    if not economy:
        return {}
    days = queries.get_days_per_turn(world.scenario_settings)
    next_year = next_research_turn_year(world.time_manager, days)
    normal_progress = get_normal_research_progress(world.nation_data, country_id, queries.get_tech_tree(context), days, next_year)
    return get_research_funding_awards(country, get_research_funding_spent(economy["breakdown"]), normal_progress, days_per_turn=days)


def get_projected_research_breakdown(context, country_id):
    """Return the base rate for one slot plus the full funding bonus."""
    world = world_for(context)
    nation_data = world.nation_data
    country = nation_data[country_id]
    days = queries.get_days_per_turn(world.scenario_settings)
    base, political, modified = get_base_research_rates(nation_data, country_id, days)

    funding = 0
    if get_research_funding_rate(country):
        economy = queries.calculate_all_economies(world.map_data, nation_data, context=context).get(country_id)
        if economy:
            funding = get_funded_research_points(country, get_research_funding_spent(economy["breakdown"]), days)

    return {
        "base": base,
        "politics": political - base,
        "policies": modified - political,
        "funding": funding,
    }

