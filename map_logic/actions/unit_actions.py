"""Prepare and apply unit orders with shared payment and cancellation rules."""

import copy
from dataclasses import dataclass

import data.constants as c
from data import queries
from data.state_access import world_for, session_for
from map_logic.diplomacy import global_rules
from map_logic.system32 import combat_rules, unit_events

COST_KEYS = tuple("cost_" + resource for resource in c.ECON_RESOURCE_KEYS)
# Only local commands can ask the server-side rule to choose the conversion target.
AUTO_CONVERSION_TARGET = object()


@dataclass(frozen=True)
class UnitActionResult:
    order: object
    cost: dict
    refund: dict
    changed: bool


class IllegalRouteError(ValueError):
    """Units in one province have a path with a step that they cannot take."""

    def __init__(self, units, province):
        self.units = units
        self.province = province
        others = len(units) - 1
        subject = unit_events.unit_name(units[0])
        if others:
            subject += f" and {others} other unit{'s' if others > 1 else ''}"
        super().__init__(f"{subject} in Province {province['id']} cannot enter a province in "
                         f"{'their paths' if others else 'its path'}.")


def order_refund(unit):
    order = unit.get("order")
    return dict(order.get("refund", {})) if isinstance(order, dict) else {}


def clear_move_path(unit):
    """Stop a unit's march or flight, keeping any other order. A stopped route costs and refunds nothing."""
    order = unit.get("order")
    if isinstance(order, dict) and order.get("type") == "AIR_REPOSITION":
        unit["order"] = {"type": "MOVE", "path": []}
    elif isinstance(order, dict) and "path" in order:
        order["path"] = []


def place_units(context, province, country, unit_type, quantity=1, *, before_change=None):
    """Place units directly for an editor brush or an authored scenario reward."""
    world = world_for(context)
    library = queries.get_unit_library(context)
    if unit_type not in library:
        raise ValueError("This unit's family is disabled in the map's defaults.")
    if queries.is_water_province(province) and queries.is_air_unit({"type": unit_type}, context=context):
        raise ValueError("Aircraft need a land base.")
    units = [queries.create_unit_dict(unit_type, country, library, world.nation_data) for _ in range(quantity)]
    if units and before_change:
        before_change()
    province.setdefault("units", []).extend(units)


def unit_permission(context, country_id, unit, *, authority="player"):
    owner = unit.get("owner")
    if authority == "setup":
        return owner == country_id
    commander = queries.unit_command_country(unit, world_for(context).nation_data) if unit.get("puppet_commander") else owner
    if commander != country_id:
        return False
    if authority in ("ai", "server"):
        return True
    session = session_for(context)
    if session.tactical_mode:
        return owner == country_id and unit is session.player_unit
    return session.player_country == country_id


def validate_battle_choices(context, unit, stance, target):
    """Shared local-draft, tournament-host and real-time battle validation."""
    if stance not in (None, "RESERVE"):
        raise ValueError("Invalid combat stance.")
    nations = world_for(context).nation_data
    # Volunteers command as their donor, but fight their host's enemies.
    if target is not None and (
            not isinstance(target, str) or target not in nations
            or not queries.are_at_war(queries.get_unit_combat_owner(unit), target, nations)):
        raise ValueError("Invalid battle lane target.")


def apply_battle_orders(context, country_id, province, changes, *, authority="player"):
    """Validate a group of lane/reserve choices before changing any unit.

    These are the existing saved choices also carried by tournament moves and
    real-time unit_order commands. Client changes remain local turn drafts.
    """
    world = world_for(context)
    session = session_for(context)
    if authority == "player" and (
            not queries.realtime_turn_open(context) or session.selection_mode
            or session.is_editor or session.ai_is_thinking or session.viewing_ai_moves):
        raise ValueError("Battle orders are unavailable right now.")
    if world.id_to_province.get(province["id"]) is not province:
        raise ValueError("This battle has changed. Reopen it before editing.")
    changes = list(changes)
    for unit, target, reserve in changes:
        if not unit_permission(context, country_id, unit, authority=authority):
            raise ValueError("You cannot command that unit.")
        if not any(current is unit for current in province.get("units", [])):
            raise ValueError("The unit is no longer in that province.")
        if queries.unit_is_air_drop_recovering(unit):
            raise ValueError("Recovering units cannot receive battle orders.")
        if not isinstance(reserve, bool):
            raise ValueError("Invalid reserve choice.")
        validate_battle_choices(context, unit, "RESERVE" if reserve else None, target)
    for unit, target, reserve in changes:
        if target is None:
            unit.pop("lane_target", None)
        else:
            unit["lane_target"] = target
        if reserve:
            unit["combat_stance"] = "RESERVE"
        else:
            unit.pop("combat_stance", None)


def reset_battle_orders(context, country_id, province, units):
    """Restore automatic lane assignment and the AI's wounded-unit rotation."""
    units = list(units)
    apply_battle_orders(context, country_id, province,
                        [(unit, None, False) for unit in units])
    battle = combat_rules.build_battle(
        [province.get("units", [])], world_for(context).nation_data,
        terrain=province.get("terrain"))
    for unit in combat_rules.rotation_reserves(battle, country_id, units):
        unit["combat_stance"] = "RESERVE"


def prepare_action(context, country_id, province, unit, order):
    """Derive an order and payment delta without modifying the unit or resources."""
    owner = unit.get("owner")
    if not unit_permission(context, country_id, unit, authority="server"):
        raise ValueError("You cannot command that unit.")
    existing = unit.get("order")
    if isinstance(existing, dict) and isinstance(order, dict) and order:
        kind = order.get("type")
        if not isinstance(kind, str):
            raise ValueError("Invalid unit order type.")
        identity_keys = {"UPGRADE": ("target_type",), "CONVERT": ("to",)}.get(kind, ())
        if (kind in ("REPAIR", "UPGRADE", "CONVERT", "DISBAND") and existing.get("type") == kind
                and all(existing.get(key) == order.get(key) for key in identity_keys)):
            # Progress and paid escrow belong to the existing order.
            return UnitActionResult(copy.deepcopy(existing), {}, {}, False)
    canonical = canonical_order(context, owner, province, unit, order)
    cost = canonical.pop("realtime_cost", {}) if isinstance(canonical, dict) else {}
    return UnitActionResult(canonical, cost, order_refund(unit), canonical != existing)


def _prepare_present_action(context, country_id, province, unit, order, authority, moved_reason):
    if not unit_permission(context, country_id, unit, authority=authority):
        raise ValueError("You cannot command that unit.")
    if not any(current is unit for current in queries.units_with_carrier_aircraft(province.get("units", []))):
        raise ValueError(moved_reason)
    return prepare_action(context, country_id, province, unit, order)


def _settle_orders(account, cost, refund, error):
    available = dict(account)
    queries.refund_resources(available, refund)
    if not queries.can_afford(available, cost):
        raise ValueError(error)
    queries.refund_resources(account, refund)
    queries.deduct_resources(account, cost)


def _install_order(unit, result):
    if result.changed:
        if result.order is None:
            unit.pop("order", None)
        else:
            unit["order"] = copy.deepcopy(result.order)


def apply_action(context, country_id, province, unit, order, *, authority="player", payment_settled=False):
    """Recheck authority, state, and affordability before replacing an order."""
    result = _prepare_present_action(context, country_id, province, unit, order, authority, "The unit is no longer in that province.")
    if not payment_settled and result.changed and (result.cost or result.refund):
        _settle_orders(world_for(context).nation_data[country_id], result.cost, result.refund, "Cannot afford this unit order.")
    _install_order(unit, result)
    return result


def cancel_action(context, country_id, province, unit, *, authority="player"):
    return apply_action(context, country_id, province, unit, None, authority=authority)


def apply_batch(context, country_id, choices, *, authority="player"):
    """Prepare all orders before settling their combined costs and refunds."""
    prepared = [(unit, _prepare_present_action(context, country_id, province, unit, order, authority, "The selected unit moved."))
                for unit, province, order in choices]
    if not prepared:
        return []
    cost = {key: sum(result.cost.get(key, 0) for _, result in prepared) for key in COST_KEYS}
    refund = {key: sum(result.refund.get(key, 0) for _, result in prepared) for key in COST_KEYS}
    _settle_orders(world_for(context).nation_data[country_id], cost, refund, "Cannot afford repairs for all selected units!")
    for unit, result in prepared:
        _install_order(unit, result)
    return [result for _, result in prepared]


def repair_costs(context, unit, unit_library=None):
    world = world_for(context)
    # The tactical division's repairs are free, and its host country does not pay for them.
    if (queries.get_scenario_flag("free_repairs", c.DEFAULT_FREE_REPAIRS, world.scenario_settings)
            or queries.is_tactical_player_unit(context, unit)):
        return dict.fromkeys(COST_KEYS, 0)
    library = queries.get_unit_library(context) if unit_library is None else unit_library
    stats = library.get(queries.get_base_unit_type(unit), {})
    maximum = unit.get("max_health", 1)
    missing = (maximum - unit.get("health", 0)) / max(1, maximum)
    return {key: int(stats.get(key, 0) * missing) for key in COST_KEYS}


def _in_combat(context, country_id, province, cache):
    key = (country_id, id(province))
    if cache is not None and key in cache:
        return cache[key]
    result = queries.is_nation_in_combat_here(country_id, province, world_for(context).nation_data)
    if cache is not None:
        cache[key] = result
    return result


def repair_site_error(context, country_id, province, *, combat_cache=None):
    if _in_combat(context, country_id, province, combat_cache):
        return "Repair: unavailable in combat"
    if not queries.has_industry(province):
        return "Repair: requires a factory"
    return ""


def disband_error(context, province, unit):
    """Return the reason that a unit cannot disband, or an empty string."""
    if reason := global_rules.country_rule_reason(context, unit.get("owner"), global_rules.DISBAND_UNITS):
        return f"Disband: {reason}"
    if unit.get("air_cargo"):
        return "Disband: release cargo first"
    if unit.get("carrier_aircraft"):
        return "Disband: unload aircraft first"
    if queries.aircraft_carrier_of(unit, province) is not None:
        return "Disband: unload from carrier first"
    return ""


def maintenance_order(context, country_id, province, unit, kind, *, combat_cache=None):
    """Return the new repair, upgrade, or conversion order offered at this location."""
    world = world_for(context)
    if queries.aircraft_carrier_of(unit, province) is not None:
        raise ValueError(f"{kind.capitalize()}: unload from carrier first")
    # A volunteer fights in its host's battles, not in its donor's.
    side = unit.get("volunteer_host") or country_id
    if kind == "REPAIR":
        if unit.get("health", 0) >= unit.get("max_health", 1):
            raise ValueError("Repair: unit is at full HP")
        if error := repair_site_error(context, side, province, combat_cache=combat_cache):
            raise ValueError(error)
        cost = repair_costs(context, unit)
        return {"type": kind, "turns_left": 1, "refund": cost, "realtime_cost": cost}

    source = unit.get("type", "")
    research = world.nation_data.get(country_id, {}).get("research", {})
    in_combat = _in_combat(context, side, province, combat_cache)
    if kind == "UPGRADE":
        library = queries.get_unit_library(context)
        target = queries.get_upgrade_target(source, research, library, queries.get_tech_tree(context), context=context)
        if not target or not queries.is_unit_unlocked(target, research, library, context=context):
            raise ValueError("Upgrade: maximum level reached")
        if in_combat:
            raise ValueError("Upgrade: unavailable in combat")
        if not queries.has_industry(province):
            raise ValueError("Upgrade: requires a factory")
        return {"type": kind, "turns_left": 1, "target_type": target, "refund": {}}

    if kind != "CONVERT":
        raise ValueError("Unknown maintenance order.")
    if unit.get("carrier_aircraft"):
        raise ValueError("Convert: unload aircraft first")
    if in_combat:
        raise ValueError("Convert: unavailable in combat")
    water = queries.is_water_province(province)
    coastal = province.get("is_coastal", False)
    if conversion := queries.air_conversion_order(unit, context=context):
        if water or (queries.is_air_unit(unit, context=context) and not coastal):
            raise ValueError("Aircraft Convoy conversion requires a coast; unloading requires land")
        return conversion

    if source.startswith("Convoy"):
        if water:
            raise ValueError("Convert: convoy needs land")
        return {"type": kind, "turns_left": 1, "to": "Land Unit"}
    if conversion := queries.truck_ship_conversion_order(unit, world.scenario_settings, context=context):
        packing_ship = conversion["to"] == "Truck"
        if packing_ship and research.get("trucks", 0) < 1:
            raise ValueError("Convert: requires Trucks research")
        if not coastal and (water if packing_ship else not water):
            raise ValueError("Convert: requires a coast")
        return conversion
    if not coastal and not water:
        raise ValueError("Convert: requires a coast")
    return {"type": kind, "turns_left": 1, "to": "Convoy"}


def canonical_order(context, country_id, province, unit, order):
    """Host/server validation shared with tournament aircraft commands."""
    world_state = world_for(context)
    if queries.unit_is_air_drop_recovering(unit):
        queries.validate_air_drop_recovery_draft(unit, {"order": order})
        return copy.deepcopy(unit["order"])
    if order is not None and not isinstance(order, dict):
        raise ValueError("Invalid unit order.")
    if order is None or order == {}:
        return None
    kind = order.get("type")
    if not isinstance(kind, str):
        raise ValueError("Invalid unit order type.")
    if kind in queries.AIR_ORDER_TYPES:
        try:
            return queries.canonical_air_order(context, unit, province, order)
        except queries.FlightStopError as error:
            raise IllegalRouteError([unit], province) from error
    if kind == "MOVE":
        path = order.get("path", [])
        if (not isinstance(path, list) or len(path) > queries.MAX_UNIT_ORDER_PATH
                or any(isinstance(province_id, bool) or not isinstance(province_id, int)
                       for province_id in path)):
            raise ValueError("Invalid movement path.")
        previous = province
        route = []
        for province_id in path:
            destination = queries.province_for_order(context, province_id)
            if not queries.can_unit_move_step(
                    unit, previous, destination, world_state.nation_data, context=context):
                raise IllegalRouteError([unit], province)
            route.append(province_id)
            if queries.convoy_lands_at(unit, destination):
                # Older saves and moves can hold steps after the landing.
                break
            previous = destination
        return {"type": "MOVE", "path": route}
    if kind == "BOMBARD":
        if queries.is_air_unit(unit, context=context):
            raise ValueError("Aircraft must use a supported air mission.")
        target = queries.province_for_order(context, order.get("target_id"))
        unit_type = unit.get("type", "")
        if (queries.is_water_province(province)
                and not (unit.get("naval_unit") or queries.is_naval_unit(unit_type, context=context))):
            raise ValueError("This unit cannot bombard from water.")
        targets = queries.get_bombardment_targets(
            province, world_state.id_to_province, queries.get_bombardment_range(unit_type, context=context))
        if target["id"] not in targets:
            raise ValueError("Bombardment target is out of range.")
        return {"type": "BOMBARD", "target_id": target["id"]}
    if kind == "DISBAND":
        if error := disband_error(context, province, unit):
            raise ValueError(error)
        return {"type": "DISBAND", "turns_left": 1}
    if kind in ("REPAIR", "UPGRADE", "CONVERT"):
        proposed = maintenance_order(context, country_id, province, unit, kind)
        if kind == "UPGRADE" and order.get("target_type") != proposed["target_type"]:
            raise ValueError("Invalid unit upgrade.")
        if kind == "CONVERT":
            target = order.get("to")
            if target is not AUTO_CONVERSION_TARGET and target != proposed["to"]:
                raise ValueError("Invalid unit conversion.")
            existing = unit.get("order")
            if (proposed["to"] in ("Truck", "Ship") and isinstance(existing, dict)
                    and existing.get("type") == kind and existing.get("to") == proposed["to"]
                    and type(existing.get("turns_left")) is int and existing["turns_left"] > 0):
                return copy.deepcopy(existing)
        return proposed
    raise ValueError("Unknown unit order.")
