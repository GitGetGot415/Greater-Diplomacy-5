"""Shared authored conditions and completion rewards for national focuses."""

from collections.abc import Callable
from dataclasses import dataclass

import data.constants as c
from data import queries
from map_logic import politics
from map_logic.actions import production_actions
from map_logic.ai import scripted_events
from map_logic.system32 import research_processor
from map_logic.system32.time_handler import DAYS_PER_MONTH, MONTHS_PER_YEAR
from map_logic.territory import ownership


@dataclass(frozen=True)
class Rule:
    label: str
    fields: tuple[str, ...]
    description: str
    apply: Callable


# The editor uses the same field names, choices, and bounds as the validator.
FIELD_LABELS = {
    "technology": "Technology", "level": "Research Level", "points": "Research Points",
    "province": "Province", "country": "Country", "building": "Building", "turns": "Construction Turns",
    "resource": "Resource", "amount": "Amount", "axis": "Political Axis", "position": "Political Position",
    "variable": "Scenario Variable", "value": "Value", "date": "Date", "turn": "Turn", "operator": "Operator",
}
NUMBER_MINIMUMS = {"level": 1, "points": 1, "turns": 1, "amount": 0, "position": c.POLITICS_MIN,
                   "turn": 0}


def _research_level(world, country, technology, level, operator):
    current = world.nation_data[country].get("research", {}).get(technology, 0)
    return scripted_events.compare_values(current, operator, level)


def _owns_province(world, country, province):
    return world.id_to_province.get(province, {}).get("owner") == country


def _has_claim(world, country, province):
    return province in world.nation_data[country].get("claims", [])


def _owns_building(world, country, building):
    return any(tile.get("owner") == country and building in tile.get("buildings", []) for tile in world.map_data.values())


def _resources(world, country, resource, amount, operator):
    return scripted_events.compare_values(world.nation_data[country].get(resource, 0), operator, amount)


def _war_state(world, country_id, country, *, at_war):
    return (country != country_id and country in queries.get_politically_active_nations(world.map_data, world.nation_data)
            and (country in queries.get_enemies(country_id, world.nation_data)) == at_war)


def _political_position(world, country, axis, position, operator):
    actual = politics.axis_value(world.nation_data, country, axis)
    return scripted_events.compare_values(actual, operator, position)


def _variable_matches(world, _country, variable, value, operator):
    record = scripted_events.script_variable(world, variable)
    return record is not None and scripted_events.compare_script_variable(record, operator, value)


def condition_operators(world, variable=None):
    if variable is not None:
        record = scripted_events.script_variable(world, variable)
        if record is None or record["type"] not in ("int", "double"):
            return scripted_events.TEXT_COMPARISON_OPERATORS
    return scripted_events.COMPARISON_OPERATORS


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
    return scripted_events.compare_values((time.year, time.month_index + 1, time.day), operator, parse_date(date))


def _queue_claim(context, country, province):
    world = context.world
    tile = world.id_to_province.get(province)
    if not tile or queries.is_water_province(tile) or tile.get("owner") in c.UNPLAYABLE_NATIONS:
        return "Province is unavailable."
    if tile.get("owner") == country:
        return "Province is already owned by this country."
    return scripted_events.queue_scripted_claim(world, world.nation_data[country], province)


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
    if not tile or queries.is_water_province(tile):
        return "Province is unavailable."
    if tile.get("owner") == country_id:
        return "Province is already owned by this country."
    if tile.get("owner") != country:
        return "Province changed owners before completion."
    ownership.conquer_province(context, tile, country_id, apply_capture_rules=False)
    tile["_turn_start_owner"] = country_id
    return ""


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
                 lambda world, _, turn, operator: scripted_events.compare_values(world.time_manager.total_turns, operator, turn)),
}
REWARDS = {
    "research_progress": Rule("Research Progress", ("technology", "level", "points"), "Add {points} research points to {technology} level {level}",
                              lambda ctx, actor, technology, level, points: research_processor.grant_research(ctx, actor, technology, level, points)),
    "research_level": Rule("Grant Research Level", ("technology", "level"), "Complete {technology} level {level}",
                           lambda ctx, actor, technology, level: research_processor.grant_research(ctx, actor, technology, level)),
    "queue_claim": Rule("Start Claim", ("province",), "Start a claim on {province}", _queue_claim),
    "grant_core": Rule("Grant Core", ("province",), "Grant a core on {province}", _grant_core),
    "transfer_province": Rule("Transfer Province", ("province", "country"), "Receive {province} from {country}", _transfer_province),
    "queue_building": Rule("Queue Construction", ("province", "building"), "Queue {building} in {province} at no cost", _grant_building),
    "advance_building": Rule("Advance Construction", ("province", "building", "turns"), "Advance {building} in {province} by {turns} turns", _advance_building),
    "set_variable": Rule("Set Scenario Variable", ("variable", "value"), "Set {variable} to {value}",
                         lambda ctx, _, variable, value: scripted_events.update_script_variable(ctx.world, variable, "Set", value)),
}


def validate_entries(entries, rules):
    if not isinstance(entries, list):
        raise ValueError("Focus rules must be a list.")
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("kind"), str) or entry["kind"] not in rules:
            raise ValueError("Unknown focus rule.")
        rule = rules[entry["kind"]]
        if set(entry) != {"kind", *rule.fields}:
            raise ValueError(f"{rule.label} has missing or invalid fields.")
        for field in rule.fields:
            value = entry[field]
            if field in NUMBER_MINIMUMS:
                valid = type(value) is int and value >= NUMBER_MINIMUMS[field]
                if field == "position":
                    valid = valid and value <= c.POLITICS_MAX
            elif field == "province":
                valid = type(value) is int and value >= 0
            else:
                valid = isinstance(value, str) and (field == "value" or bool(value.strip()))
                if field == "resource":
                    valid = valid and value in c.ECON_RESOURCE_KEYS
                if field == "axis":
                    valid = valid and value in politics.AXES_BY_ID
                if field == "operator":
                    valid = valid and value in scripted_events.COMPARISON_OPERATORS
                if field == "date":
                    valid = valid and parse_date(value) is not None
            if not valid:
                raise ValueError(f"{rule.label} has an invalid {FIELD_LABELS[field]}.")


def province_label(world, province_id):
    province = world.id_to_province.get(province_id, {})
    return province.get("name") or f"Province {province_id}"


def describe(world, entry, rules):
    fields = dict(entry)
    if "technology" in fields:
        fields["technology"] = queries.get_tech_display_name(fields["technology"], context=world)
    if "province" in fields:
        fields["province"] = province_label(world, fields["province"])
    if "country" in fields:
        fields["country"] = queries.get_country_display_name(fields["country"], world.nation_data)
    if "resource" in fields:
        fields["resource"] = fields["resource"].title()
    if "axis" in fields:
        fields["axis"] = fields["axis"].replace("_", " ").title()
    return rules[entry["kind"]].description.format(**fields)


def first_unmet(world, country, conditions):
    for entry in conditions:
        rule = CONDITIONS[entry["kind"]]
        if not rule.apply(world, country, **{field: entry[field] for field in rule.fields}):
            return describe(world, entry, CONDITIONS)
    return ""


def apply_rewards(context, country, rewards):
    for entry in rewards:
        rule = REWARDS[entry["kind"]]
        reason = rule.apply(context, country, **{field: entry[field] for field in rule.fields})
        if reason:
            yield f"{describe(context.world, entry, REWARDS)}. {reason}"
