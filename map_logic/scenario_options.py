"""Definitions and validation for authored scenario conditions and effects."""

from collections.abc import Callable
from dataclasses import dataclass

import data.constants as c
from data import queries
from data.number_utils import count_label
from map_logic import politics, scenario_rules
from map_logic.actions import production_actions, unit_actions
from map_logic.diplomacy import (
    diplomacy_messages,
    diplomacy_processor,
    guarantees,
    military_attaches,
    puppet_actions,
    volunteers,
)
from map_logic.diplomacy.action_definitions import action_display_name, authored_war_target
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
    optional_fields: tuple[str, ...] = ()


# The editor uses the same field names, choices, and bounds as the validator.
FIELD_LABELS = {
    "technology": "Technology", "level": "Research Level", "points": "Research Points",
    "provinces": "Provinces", "country": "Country", "enemy": "Enemy", "building": "Building", "turns": "Construction Turns",
    "resource": "Resource", "amount": "Amount", "axis": "Political Axis", "position": "Political Position",
    "variable": "Scenario Variable", "value": "Value", "date": "Date", "turn": "Turn", "operator": "Operator",
    "quantity": "Amount", "must_control": "Must Control",
    "operation": "Operation", "request": "Diplomatic Action", "message": "Message",
    "require_leader": "Require Faction Leader", "unit_type": "Unit Type", "source_country": "Current Unit Owner",
    "become_puppet": "Terms", "new_master": "New Master", "released_country": "Released Country",
    "percentage": "Amount Type",
}
NUMBER_MINIMUMS = {"level": 1, "points": 1, "turns": 1, "amount": 0, "position": c.POLITICS_MIN,
                   "turn": 0, "quantity": 1}
DIPLOMATIC_ACTIONS = {action: action_display_name(action) for action in (
    "WAR_DECLARATION", "CEASEFIRE", "CREATE_FACTION", "JOIN_FACTION_REQ", "FACTION_INVITE",
    "GUARANTEE", "REQ_MILITARY_ACCESS", "SEND_MILITARY_ATTACHE",
)}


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


def _date_text(year, month, day):
    """Write YYYY-MM-DD, with a minus sign before a BC year."""
    return f"{'-' if year < 0 else ''}{abs(year):04d}-{month:02d}-{day:02d}"


def date_text(time_manager):
    return _date_text(time_manager.year, time_manager.month_index + 1, time_manager.day)


def parse_date(value):
    try:
        year, month, day = map(int, value.rsplit("-", 2))
    except ValueError:
        return None
    if (1 <= month <= MONTHS_PER_YEAR and 1 <= day <= DAYS_PER_MONTH
            and value == _date_text(year, month, day)):
        return year, month, day
    return None


def _date(world, _country, date, operator):
    time = world.time_manager
    return scenario_rules.compare_values((time.year, time.month_index + 1, time.day), operator, parse_date(date))


# The key in world.ai_war_waits for the wait that every country without its own one uses.
# No country has a blank ID.
ALL_COUNTRIES = ""


# AI war waits and global rules store when they end as an "until" record.
def parse_until(text):
    """Read {"turn": number} or {"date": "YYYY-MM-DD"} from the editor's text, or None when it is neither."""
    text = text.strip()
    if text.isdecimal():
        return {"turn": int(text)}
    return {"date": text} if parse_date(text) else None


def until_text(until):
    """The text that parse_until reads back."""
    return str(until["turn"] if "turn" in until else until["date"])


def until_label(until):
    return f"{'turn ' if 'turn' in until else ''}{until_text(until)}"


def until_is_over(world, country, until):
    return all(CONDITIONS[kind].apply(world, country, operator=">=", **{kind: value}) for kind, value in until.items())


def ai_war_wait_is_over(world, country):
    """Whether this AI country may start wars and fabricate claims for them.

    The country's own wait applies first, then the one for all countries, then
    the scenario setting. Like global rules, the waits apply only while the
    scenario's scripted events are enabled.
    """
    enabled = queries.get_scenario_flag("use_scripted_events", c.DEFAULT_USE_SCRIPTED_EVENTS, world.scenario_settings)
    waits = world.ai_war_waits if enabled else {}
    until = (waits.get(country) or waits.get(ALL_COUNTRIES)
             or {"turn": int(world.scenario_settings.get("turns_to_wait_before_war", c.TURNS_TO_WAIT_BEFORE_WAR))})
    return until_is_over(world, country, until)


def _queue_claim(context, country, province):
    return ownership.queue_scenario_claim(context.world, country, province, require_foreign=True)


def _grant_core(context, country, province, must_control=True):
    tile = context.world.id_to_province.get(province)
    if tile is None:
        return "Province is unavailable."
    if must_control and tile.get("owner") != country:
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


def _resource_change(stock, quantity, percentage):
    """A fixed amount, or a percentage of the resources that the country has now."""
    return round(max(0, stock) * quantity / 100) if percentage else quantity


def grant_resources(context, country_id, resource, quantity, percentage=False):
    country = context.world.nation_data[country_id]
    stock = country.get(resource, 0)
    country[resource] = stock + _resource_change(stock, quantity, percentage)
    return ""


def _remove_resources(context, country_id, resource, quantity, percentage=False):
    country = context.world.nation_data[country_id]
    stock = country.get(resource, 0)
    if stock <= 0:
        return f"This country has no {resource}."
    country[resource] = max(0, stock - _resource_change(stock, quantity, percentage))
    return ""


def _send_diplomacy(context, actor, request, country, message):
    world = context.world
    if country == actor or country not in queries.get_politically_active_nations(world.map_data, world.nation_data):
        return "Choose another active country."
    if request == "WAR_DECLARATION":
        country = authored_war_target(actor, country, world.nation_data)
    return diplomacy_processor.send_diplomacy_action(context, actor, country, request, custom_msg=message)


def _disband_faction(context, actor, require_leader=True):
    return diplomacy_processor.send_diplomacy_action(
        context, actor, actor, "DISBAND_FACTION", allow_member_disband=not require_leader)


NOT_A_PUPPET = "That country is not a puppet of this country."


def _release_as_neutral(context, actor, country):
    world = context.world
    if world.nation_data.get(country, {}).get("master") != actor:
        return NOT_A_PUPPET
    puppet_actions.finalize_neutral_release(world.map_data, world.nation_data, actor, country, context)
    return ""


def _release_country(context, actor, released_country):
    """Give a country all of its cores that the actor owns, also when it has no land yet."""
    world = context.world
    if released_country not in world.nation_data:
        return "That country is unavailable."
    release_type = c.PUPPET_RELEASE_INDEPENDENT
    plan = puppet_actions.plan_puppet_release(world.map_data, world.nation_data, actor, released_country, release_type)
    if not plan.action:
        return plan.reason
    puppet_actions.apply_puppet_release(world.map_data, world.nation_data, actor, released_country, context, release_type, plan)
    return ""


def _notify_players(context, _actor, message):
    for player in context.session.active_players:
        diplomacy_messages.send_game_notice(context, player, message, action=diplomacy_messages.SCENARIO_NOTICE_ACTION)
    return ""


def _transfer_puppet(context, actor, country, new_master):
    world = context.world
    if world.nation_data.get(country, {}).get("master") != actor:
        return NOT_A_PUPPET
    if new_master not in queries.get_living_nations(world.map_data):
        return "The new master no longer exists."
    transferred = puppet_actions.finalize_puppet_transfer(world.map_data, world.nation_data, actor, country, new_master)
    return "" if transferred else "That country cannot be the new master."


def _add_units(context, _actor, province, country, unit_type, quantity):
    world = context.world
    tile = world.id_to_province.get(province)
    if tile is None:
        return "Province is unavailable."
    if country not in queries.get_politically_active_nations(world.map_data, world.nation_data):
        return "The new unit owner is unavailable."
    try:
        unit_actions.place_units(context, tile, country, unit_type, quantity)
    except ValueError as error:
        return str(error)
    return ""


def _edit_tile_units(context, _actor, province, source_country, unit_type, quantity, country=None):
    world = context.world
    tile = world.id_to_province.get(province)
    if tile is None:
        return "Province is unavailable."
    if country is not None and country not in queries.get_politically_active_nations(world.map_data, world.nation_data):
        return "The new unit owner is unavailable."
    units = tile.get("units", [])
    selected = [unit for unit in units if (source_country is None or unit.get("owner") == source_country)
                and (country is None or unit.get("owner") != country)
                and (unit_type is None or queries.get_base_unit_type(unit) == unit_type)][:quantity]
    if not selected:
        return "There are no matching units on this province."

    old_owners = {unit["owner"] for unit in selected}
    if country is None:
        removed = {id(unit) for unit in selected}
        units[:] = [unit for unit in units if id(unit) not in removed]
    else:
        for unit in selected:
            queries.set_unit_owner(unit, country, context=context)
            for member in queries.units_with_air_cargo([unit]):
                member["order"] = {}
                for field in ("lane_target", "combat_stance", "volunteer_host", "volunteer_origin_id"):
                    member.pop(field, None)
    queries.normalize_armies(world.nation_data, world.map_data)
    for owner in sorted(old_owners):
        volunteers.reconcile_deployed_missions(context, owner)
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
    "owns_province": Rule("Owns Province", ("provinces",), "Own {provinces}", _owns_province),
    "country_owns_province": Rule("Country Owns Province", ("country", "provinces"), "{country} owns {provinces}",
                                  lambda world, _, country, province: _owns_province(world, country, province)),
    "has_claim": Rule("Has Claim", ("provinces",), "Hold a claim on {provinces}", _has_claim),
    "owns_building": Rule("Owns Building", ("building",), "Own a province with {building}", _owns_building),
    "resource_reserve": Rule("Resource Reserve", ("resource", "operator", "amount"), "{resource} {operator} {amount}", _resources),
    "at_war": Rule("At War", ("country",), "Be at war with {country}", lambda ctx, actor, **args: _war_state(ctx, actor, at_war=True, **args)),
    "at_peace": Rule("At Peace", ("country",), "Be at peace with {country}", lambda ctx, actor, **args: _war_state(ctx, actor, at_war=False, **args)),
    "countries_at_war": Rule("Countries At War", ("country", "enemy"), "{country} is at war with {enemy}",
                             lambda world, _, country, enemy: _war_state(world, country, enemy, at_war=True)),
    "political_position": Rule("Political Position", ("axis", "operator", "position"), "{axis} {operator} {position}", _political_position),
    "scenario_variable": Rule("Scenario Variable", ("variable", "operator", "value"), "{variable} {operator} {value}", _variable_matches),
    "date": Rule("Date", ("operator", "date"), "Date {operator} {date}", _date),
    "turn": Rule("Turn", ("operator", "turn"), "Turn {operator} {turn}",
                 lambda world, _, turn, operator: scenario_rules.compare_values(world.time_manager.total_turns, operator, turn)),
    "in_faction": Rule("Is In Faction", (), "Belong to a faction",
                       lambda world, actor: bool(queries.get_country_faction(actor, world.nation_data))),
    "faction_leader": Rule("Is Faction Leader", (), "Lead a faction",
                           lambda world, actor: bool(queries.is_faction_leader(actor, world.nation_data))),
    "is_puppet": Rule("Is Puppet", (), "Be a puppet",
                      lambda world, actor: bool(world.nation_data.get(actor, {}).get("master"))),
    "in_faction_with": _country_relationship("In Faction With", "Share a faction with {country}",
                                            lambda world, actor, country: queries.are_in_same_faction(actor, country, world.nation_data)),
    "has_truce": _country_relationship("Has Truce With", "Have a truce with {country}",
                                       lambda world, actor, country: queries.has_active_truce(actor, country, world.nation_data)),
    "bordering": _country_relationship("Bordering", "Border {country}",
                                       lambda world, actor, country: country in queries.get_neighboring_nations(actor, world.map_data, world.id_to_province),
                                       require_living=False),
    "has_military_access": _country_relationship("Has Military Access Through", "Have military access through {country}",
                                                 lambda world, actor, country: queries.can_use_passage(actor, country, world.nation_data)),
    "grants_military_access": _country_relationship("Grants Military Access To", "Grant military access to {country}",
                                                    lambda world, actor, country: queries.has_military_access(country, actor, world.nation_data)),
    "guaranteeing": _country_relationship("Guaranteeing", "Guarantee {country}",
                                          lambda world, actor, country: country in guarantees.guaranteed_targets(actor, world.nation_data)),
    "has_attache": _country_relationship("Has Military Attaché", "Have a military attaché in {country}",
                                         lambda world, actor, country: country in military_attaches.hosts_for(actor, world.nation_data)),
}
RESOURCE_REWARDS = {
    "grant_resources": Rule("Grant Resources", ("resource", "percentage", "quantity"), "Grant {quantity} {resource}",
                            grant_resources, optional_fields=("percentage",)),
    "remove_resources": Rule("Remove Resources", ("resource", "percentage", "quantity"), "Remove {quantity} {resource}",
                             _remove_resources, optional_fields=("percentage",)),
}


REWARDS = {
    **RESOURCE_REWARDS,
    "research_progress": Rule("Research Progress", ("technology", "level", "points"), "Add {points} research points to {technology} level {level}",
                              lambda ctx, actor, technology, level, points: research_processor.grant_research(ctx, actor, technology, level, points)),
    "research_level": Rule("Grant Research Level", ("technology", "level"), "Complete {technology} level {level}",
                           lambda ctx, actor, technology, level: research_processor.grant_research(ctx, actor, technology, level)),
    "queue_claim": Rule("Start Claim", ("provinces",), "Start a claim on {provinces}", _queue_claim),
    "grant_core": Rule("Grant Core", ("provinces", "must_control"), "Grant a core on {provinces} ({must_control})",
                       _grant_core, optional_fields=("must_control",)),
    "transfer_province": Rule("Transfer Province", ("provinces", "country"), "Receive {provinces} from {country}", _transfer_province,
                              allow_any_owner=True),
    "give_province": Rule("Give Territory", ("provinces", "country", "must_control"), "Give {provinces} to {country} ({must_control})", _give_province),
    "queue_building": Rule("Queue Construction", ("provinces", "building"), "Queue {building} in {provinces} at no cost", _grant_building),
    "advance_building": Rule("Advance Construction", ("provinces", "building", "turns"), "Advance {building} in {provinces} by {turns}", _advance_building),
    "add_units": Rule("Add Units", ("provinces", "country", "unit_type", "quantity"),
                      "Add {quantity} × {unit_type} for {country} in {provinces}", _add_units),
    "remove_units": Rule("Remove Units", ("provinces", "source_country", "unit_type", "quantity"),
                         "Remove up to {quantity} × {unit_type} ({source_country}) from {provinces}", _edit_tile_units),
    "transfer_units": Rule("Transfer Units", ("provinces", "source_country", "unit_type", "country", "quantity"),
                           "Transfer up to {quantity} × {unit_type} ({source_country}) in {provinces} to {country}", _edit_tile_units),
    "set_variable": Rule("Set Scenario Variable", ("variable", "value"), "Set {variable} to {value}",
                         lambda ctx, _, variable, value: scenario_rules.update_script_variable(ctx.world, variable, "Set", value)),
    "modify_variable": Rule("Modify Scenario Variable", ("variable", "operation", "value"), "{operation} {variable} with {value}",
                            lambda ctx, _, variable, operation, value: scenario_rules.update_script_variable(ctx.world, variable, operation, value)),
    # Keep the stored reward identifier used by existing trees.
    "draft_diplomacy": Rule("Take Diplomatic Action", ("request", "country", "message"), "{request} ({country})", _send_diplomacy),
    "leave_faction": Rule("Leave Faction", (), "Leave the faction",
                          lambda ctx, actor: diplomacy_processor.send_diplomacy_action(ctx, actor, actor, "LEAVE_FACTION")),
    "disband_faction": Rule("Disband Faction", ("require_leader",), "Disband the faction ({require_leader})",
                            _disband_faction, optional_fields=("require_leader",)),
    "release_as_neutral": Rule("Release as Neutral", ("country",), "Release {country} as a neutral country", _release_as_neutral),
    "release_country": Rule("Release Country", ("released_country",), "Release {released_country} on its cores", _release_country),
    "notify_players": Rule("Notify Players", ("message",), "Notify players: {message}", _notify_players),
    "transfer_puppet": Rule("Transfer Puppet", ("country", "new_master"), "Make {country} a puppet of {new_master}", _transfer_puppet),
}


def allows_any(rule, field):
    return ((field == "country" and rule.allow_any_owner)
            or (field in ("source_country", "unit_type") and "source_country" in rule.fields))


def validate_parameters(rule, parameters):
    fields = set(rule.fields)
    if not isinstance(parameters, dict) or not fields.difference(rule.optional_fields) <= parameters.keys() <= fields:
        raise ValueError(f"{rule.label} has missing or invalid fields.")
    for field, value in parameters.items():
        if field in NUMBER_MINIMUMS:
            valid = type(value) is int and value >= NUMBER_MINIMUMS[field]
            if field == "position":
                valid = valid and value <= c.POLITICS_MAX
        elif field == "provinces":
            valid = bool(province_ids(parameters))
        elif field in ("must_control", "require_leader", "become_puppet", "percentage"):
            valid = type(value) is bool
        elif value is None and allows_any(rule, field):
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


def province_ids(parameters):
    """Read the non-empty list of unique province IDs for a rule."""
    ids = parameters.get("provinces")
    if not isinstance(ids, list) or not ids:
        return ()
    if any(type(province_id) is not int or province_id < 0 for province_id in ids) or len(set(ids)) != len(ids):
        return ()
    return tuple(ids)


def _target_parameters(parameters):
    if "provinces" not in parameters:
        yield parameters
        return
    single = dict(parameters)
    for province in single.pop("provinces"):
        yield single | {"provinces": [province]}


def _apply_target(rule, context_or_world, country, target):
    if "provinces" not in target:
        return rule.apply(context_or_world, country, **target)
    args = dict(target)
    args["province"] = args.pop("provinces")[0]
    return rule.apply(context_or_world, country, **args)


def condition_met(world, country, rule, parameters):
    return all(_apply_target(rule, world, country, target) for target in _target_parameters(parameters))


def reward_failures(context, country, rule, parameters):
    for target in _target_parameters(parameters):
        reason = (_apply_target(rule, context, country, target)
                  if country in context.world.nation_data else "This country is unavailable.")
        if reason:
            yield target, reason


def province_label(world, province_id):
    province = world.id_to_province.get(province_id, {})
    return province.get("name") or f"Province {province_id}"


def _province_list_label(world, province_ids):
    labels = []
    after_unnamed = False
    for province_id in province_ids:
        name = world.id_to_province.get(province_id, {}).get("name")
        if name:
            labels.append(name)
            after_unnamed = False
        else:
            labels.append(str(province_id) if after_unnamed else province_label(world, province_id))
            after_unnamed = True
    return ", ".join(labels)


def describe(world, entry, rules):
    return describe_parameters(world, rules[entry["kind"]], entry)


def describe_parameters(world, rule, parameters):
    fields = dict(parameters)
    if "technology" in fields:
        fields["technology"] = queries.get_tech_display_name(fields["technology"], context=world)
    if "provinces" in fields:
        fields["provinces"] = _province_list_label(world, fields["provinces"])
    if "country" in fields:
        fields["country"] = ("Any Owner" if rule.allow_any_owner and fields["country"] is None
                             else queries.get_country_display_name(fields["country"], world.nation_data))
    if "source_country" in fields:
        fields["source_country"] = ("Any Owner" if fields["source_country"] is None
                                    else queries.get_country_display_name(fields["source_country"], world.nation_data))
    for field in ("enemy", "new_master", "released_country"):
        if field in fields:
            fields[field] = queries.get_country_display_name(fields[field], world.nation_data)
    if "unit_type" in fields:
        fields["unit_type"] = ("Any Unit Type" if fields["unit_type"] is None
                               else queries.get_unit_display_name(fields["unit_type"], context=world))
    if "resource" in fields:
        fields["resource"] = fields["resource"].title()
    if fields.get("percentage"):
        fields["quantity"] = f"{fields['quantity']}% of current"
    if "turns" in fields:
        fields["turns"] = count_label(fields["turns"], "turn")
    if "axis" in fields:
        fields["axis"] = fields["axis"].replace("_", " ").title()
    if "must_control" in rule.fields:
        fields["must_control"] = "Must Control" if fields.get("must_control", True) else "Any Owner"
    if "require_leader" in rule.fields:
        fields["require_leader"] = "Leader Only" if fields.get("require_leader", True) else "Any Member"
    if "become_puppet" in rule.fields:
        fields["become_puppet"] = "Land and Puppet" if fields.get("become_puppet", False) else "Land Only"
    if "request" in fields:
        fields["request"] = DIPLOMATIC_ACTIONS[fields["request"]]
    return rule.description.format(**fields)
