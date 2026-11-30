"""Definitions and validation for authored scenario conditions and effects."""

from collections.abc import Callable
from dataclasses import dataclass

import data.constants as c
from data import queries
from map_logic import politics, scenario_rules
from map_logic.actions import production_actions
from map_logic.diplomacy import diplomacy_processor, guarantees, military_attaches
from map_logic.system32 import research_processor
from map_logic.system32.time_handler import DAYS_PER_MONTH, MONTHS_PER_YEAR
from map_logic.territory import ownership


@dataclass(frozen=True)
class Rule:
    label: str
    fields: tuple[str, ...]
    description: str
    apply: Callable
    allow_any_owner: bool = False


# The editor uses the same field names, choices, and bounds as the validator.
FIELD_LABELS = {
    "technology": "Technology", "level": "Research Level", "points": "Research Points",
    "province": "Province", "country": "Country", "building": "Building", "turns": "Construction Turns",
    "resource": "Resource", "amount": "Amount", "axis": "Political Axis", "position": "Political Position",
    "variable": "Scenario Variable", "value": "Value", "date": "Date", "turn": "Turn", "operator": "Operator",
    "quantity": "Amount", "must_control": "Must Control",
    "operation": "Operation", "request": "Diplomatic Action", "message": "Message",
}
NUMBER_MINIMUMS = {"level": 1, "points": 1, "turns": 1, "amount": 0, "position": c.POLITICS_MIN,
                   "turn": 0, "quantity": 1}
DIPLOMATIC_ACTIONS = {
    "WAR_DECLARATION": "Declare War", "CEASEFIRE": "Send Ceasefire",
    "CREATE_FACTION": "Create Faction", "JOIN_FACTION_REQ": "Request to Join Faction",
    "FACTION_INVITE": "Invite to Faction", "GUARANTEE": "Guarantee Independence",
    "REQ_MILITARY_ACCESS": "Request Military Access", "SEND_MILITARY_ATTACHE": "Send Military Attaché",
}


def _research_level(world, country, technology, level, operator):
    current = world.nation_data[country].get("research", {}).get(technology, 0)
    return scenario_rules.compare_values(current, operator, level)


def _owns_province(world, country, province):
    return world.id_to_province.get(province, {}).get("owner") == country


def _has_claim(world, country, province):
    return province in world.nation_data[country].get("claims", [])


def _owns_building(world, country, building):
    return any(tile.get("owner") == country and building in tile.get("buildings", []) for tile in world.map_data.values())


def _resources(world, country, resource, amount, operator):
    return scenario_rules.compare_values(world.nation_data[country].get(resource, 0), operator, amount)


def _war_state(world, country_id, country, *, at_war):
    return (country != country_id and country in queries.get_politically_active_nations(world.map_data, world.nation_data)
            and (country in queries.get_enemies(country_id, world.nation_data)) == at_war)


def _country_relationship(label, description, check, *, require_living=True):
    def apply(world, actor, country, *, living=None, expected=True):
        if require_living:
            living = queries.get_living_nations(world.map_data) if living is None else living
            if country not in living:
                return False
        return bool(check(world, actor, country)) == expected

    return Rule(label, ("country",), description, apply)


def _political_position(world, country, axis, position, operator):
    actual = politics.axis_value(world.nation_data, country, axis)
    return scenario_rules.compare_values(actual, operator, position)


def _variable_matches(world, _country, variable, value, operator):
    record = scenario_rules.script_variable(world, variable)
    return record is not None and scenario_rules.compare_script_variable(record, operator, value)


def condition_operators(world, variable=None):
    if variable is None:
        return scenario_rules.COMPARISON_OPERATORS
    return scenario_rules.variable_operators(scenario_rules.script_variable(world, variable))


def date_text(time_manager):
    return f"{time_manager.year:04d}-{time_manager.month_index + 1:02d}-{time_manager.day:02d}"


def parse_date(value):
    try:
        year, month, day = map(int, value.split("-"))
    except ValueError:
        return None
    if (1 <= year and 1 <= month <= MONTHS_PER_YEAR and 1 <= day <= DAYS_PER_MONTH
            and value == f"{year:04d}-{month:02d}-{day:02d}"):
        return year, month, day
    return None


def _date(world, _country, date, operator):
    time = world.time_manager
    return scenario_rules.compare_values((time.year, time.month_index + 1, time.day), operator, parse_date(date))


def _queue_claim(context, country, province):
    return ownership.queue_scenario_claim(context.world, country, province, require_foreign=True)


def _grant_core(context, country, province):
    tile = context.world.id_to_province.get(province)
    if not tile or tile.get("owner") != country:
        return "Province is no longer owned by this country."
    if country in tile.get("cores", []):
        return "Province is already a core."
    ownership.add_core(context, tile, country, primary=False)
    return ""


def _transfer_province(context, country_id, province, country):
    tile = context.world.id_to_province.get(province)
    return ownership.transfer_scenario_province(context, tile, country_id, settlement=True, expected_owner=country)


def _give_province(context, country_id, province, country, must_control):
    world = context.world
    if country not in queries.get_living_nations(world.map_data):
        return "The recipient no longer owns territory."
    return ownership.transfer_scenario_province(context, world.id_to_province.get(province), country,
                                                required_controller=country_id if must_control else None)


def grant_resources(context, country_id, resource, quantity):
    country = context.world.nation_data[country_id]
    country[resource] = country.get(resource, 0) + quantity
    return ""


def _send_diplomacy(context, actor, request, country, message):
    world = context.world
    if country == actor or country not in queries.get_politically_active_nations(world.map_data, world.nation_data):
        return "Choose another active country."
    return diplomacy_processor.send_diplomacy_action(context, actor, country, request, custom_msg=message)


def _grant_building(context, country, province, building):
    tile = context.world.id_to_province.get(province)
    if tile is None:
        return "Province is unavailable."
    try:
        production_actions.grant_building(context, country, tile, building)
    except ValueError as error:
        return str(error)
    return ""


def _advance_building(context, country, province, building, turns):
    if building not in queries.get_building_library(context):
        return "Building is unavailable."
    tile = context.world.id_to_province.get(province)
    if tile is None:
        return "Province is unavailable."
    return production_actions.advance_building(country, tile, building, turns)


CONDITIONS = {
    "research_level": Rule("Research Level", ("technology", "level", "operator"), "{technology} level {operator} {level}", _research_level),
    "owns_province": Rule("Owns Province", ("province",), "Own {province}", _owns_province),
    "has_claim": Rule("Has Claim", ("province",), "Hold a claim on {province}", _has_claim),
    "owns_building": Rule("Owns Building", ("building",), "Own a province with {building}", _owns_building),
    "resource_reserve": Rule("Resource Reserve", ("resource", "operator", "amount"), "{resource} {operator} {amount}", _resources),
    "at_war": Rule("At War", ("country",), "Be at war with {country}", lambda ctx, actor, **args: _war_state(ctx, actor, at_war=True, **args)),
    "at_peace": Rule("At Peace", ("country",), "Be at peace with {country}", lambda ctx, actor, **args: _war_state(ctx, actor, at_war=False, **args)),
    "political_position": Rule("Political Position", ("axis", "operator", "position"), "{axis} {operator} {position}", _political_position),
    "scenario_variable": Rule("Scenario Variable", ("variable", "operator", "value"), "{variable} {operator} {value}", _variable_matches),
    "date": Rule("Date", ("operator", "date"), "Date {operator} {date}", _date),
    "turn": Rule("Turn", ("operator", "turn"), "Turn {operator} {turn}",
                 lambda world, _, turn, operator: scenario_rules.compare_values(world.time_manager.total_turns, operator, turn)),
    "in_faction": Rule("Is In Faction", (), "Belong to a faction",
                       lambda world, actor: bool(queries.get_country_faction(actor, world.nation_data))),
    "faction_leader": Rule("Is Faction Leader", (), "Lead a faction",
                           lambda world, actor: bool(queries.is_faction_leader(actor, world.nation_data))),
    "in_faction_with": _country_relationship("In Faction With", "Share a faction with {country}",
                                            lambda world, actor, country: queries.are_in_same_faction(actor, country, world.nation_data)),
    "has_truce": _country_relationship("Has Truce With", "Have a truce with {country}",
                                       lambda world, actor, country: queries.has_active_truce(actor, country, world.nation_data)),
    "bordering": _country_relationship("Bordering", "Border {country}",
                                       lambda world, actor, country: country in queries.get_neighboring_nations(actor, world.map_data, world.id_to_province),
                                       require_living=False),
    "has_military_access": _country_relationship("Has Military Access Through", "Have military access through {country}",
                                                 lambda world, actor, country: queries.has_military_access(actor, country, world.nation_data)),
    "grants_military_access": _country_relationship("Grants Military Access To", "Grant military access to {country}",
                                                    lambda world, actor, country: queries.has_military_access(country, actor, world.nation_data)),
    "guaranteeing": _country_relationship("Guaranteeing", "Guarantee {country}",
                                          lambda world, actor, country: country in guarantees.guaranteed_targets(actor, world.nation_data)),
    "has_attache": _country_relationship("Has Military Attaché", "Have a military attaché in {country}",
                                         lambda world, actor, country: country in military_attaches.hosts_for(actor, world.nation_data)),
}
GRANT_RESOURCES = Rule("Grant Resources", ("resource", "quantity"), "Grant {quantity} {resource}", grant_resources)


REWARDS = {
    "grant_resources": GRANT_RESOURCES,
    "research_progress": Rule("Research Progress", ("technology", "level", "points"), "Add {points} research points to {technology} level {level}",
                              lambda ctx, actor, technology, level, points: research_processor.grant_research(ctx, actor, technology, level, points)),
    "research_level": Rule("Grant Research Level", ("technology", "level"), "Complete {technology} level {level}",
                           lambda ctx, actor, technology, level: research_processor.grant_research(ctx, actor, technology, level)),
    "queue_claim": Rule("Start Claim", ("province",), "Start a claim on {province}", _queue_claim),
    "grant_core": Rule("Grant Core", ("province",), "Grant a core on {province}", _grant_core),
    "transfer_province": Rule("Transfer Province", ("province", "country"), "Receive {province} from {country}", _transfer_province,
                              allow_any_owner=True),
    "give_province": Rule("Give Territory", ("province", "country", "must_control"), "Give {province} to {country} ({must_control})", _give_province),
    "queue_building": Rule("Queue Construction", ("province", "building"), "Queue {building} in {province} at no cost", _grant_building),
    "advance_building": Rule("Advance Construction", ("province", "building", "turns"), "Advance {building} in {province} by {turns} turns", _advance_building),
    "set_variable": Rule("Set Scenario Variable", ("variable", "value"), "Set {variable} to {value}",
                         lambda ctx, _, variable, value: scenario_rules.update_script_variable(ctx.world, variable, "Set", value)),
    "modify_variable": Rule("Modify Scenario Variable", ("variable", "operation", "value"), "{operation} {variable} with {value}",
                            lambda ctx, _, variable, operation, value: scenario_rules.update_script_variable(ctx.world, variable, operation, value)),
    # Keep the stored reward identifier used by existing trees.
    "draft_diplomacy": Rule("Take Diplomatic Action", ("request", "country", "message"), "{request} ({country})", _send_diplomacy),
    "leave_faction": Rule("Leave Faction", (), "Leave the faction",
                          lambda ctx, actor: diplomacy_processor.send_diplomacy_action(ctx, actor, actor, "LEAVE_FACTION")),
    "disband_faction": Rule("Disband Faction", (), "Disband the faction",
                            lambda ctx, actor: diplomacy_processor.send_diplomacy_action(ctx, actor, actor, "DISBAND_FACTION")),
}

def validate_parameters(rule, parameters):
    if not isinstance(parameters, dict) or set(parameters) != set(rule.fields):
        raise ValueError(f"{rule.label} has missing or invalid fields.")
    for field in rule.fields:
        value = parameters[field]
        if field in NUMBER_MINIMUMS:
            valid = type(value) is int and value >= NUMBER_MINIMUMS[field]
            if field == "position":
                valid = valid and value <= c.POLITICS_MAX
        elif field == "province":
            valid = type(value) is int and value >= 0
        elif field == "must_control":
            valid = type(value) is bool
        elif field == "country" and rule.allow_any_owner and value is None:
            valid = True
        else:
            valid = isinstance(value, str) and (field in ("value", "message") or bool(value.strip()))
            if field == "resource":
                valid = valid and value in c.ECON_RESOURCE_KEYS
            if field == "axis":
                valid = valid and value in politics.AXES_BY_ID
            if field == "operator":
                valid = valid and value in scenario_rules.COMPARISON_OPERATORS
            if field == "date":
                valid = valid and parse_date(value) is not None
            if field == "operation":
                valid = valid and value in scenario_rules.VARIABLE_MATH_OPERATORS
            if field == "request":
                valid = valid and value in DIPLOMATIC_ACTIONS
        if not valid:
            raise ValueError(f"{rule.label} has an invalid {FIELD_LABELS[field]}.")


def province_label(world, province_id):
    province = world.id_to_province.get(province_id, {})
    return province.get("name") or f"Province {province_id}"


def describe(world, entry, rules):
    return describe_parameters(world, rules[entry["kind"]], entry)


def describe_parameters(world, rule, parameters):
    fields = dict(parameters)
    if "technology" in fields:
        fields["technology"] = queries.get_tech_display_name(fields["technology"], context=world)
    if "province" in fields:
        fields["province"] = province_label(world, fields["province"])
    if "country" in fields:
        fields["country"] = ("Any Owner" if rule.allow_any_owner and fields["country"] is None
                             else queries.get_country_display_name(fields["country"], world.nation_data))
    if "resource" in fields:
        fields["resource"] = fields["resource"].title()
    if "axis" in fields:
        fields["axis"] = fields["axis"].replace("_", " ").title()
    if "must_control" in fields:
        fields["must_control"] = "Must Control" if fields["must_control"] else "Any Owner"
    if "request" in fields:
        fields["request"] = DIPLOMATIC_ACTIONS[fields["request"]]
    return rule.description.format(**fields)
