"""The rule list for scripted events and focus trees: conditions, actions, and their validation.

Both store a rule as an entry: {"kind": rule ID, **options}. An entry of a condition can have
"negate", which reverses it. The conditions of an event also have "chain".
map_logic/ai/scripted_events.py adds the few rules that only an event can use.
"""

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
    #: Fields that an entry may omit. An omitted country is the country that has the event or focus.
    optional_fields: tuple[str, ...] = ()
    #: Country fields whose countries must own land. Without them the condition fails, also when it is reversed.
    living_fields: tuple[str, ...] = ()
    reversed_description: str = ""
    help_text: str = ""
    #: Whether the province picker offers sea provinces.
    includes_water: bool = False


# The keys of an entry that are not options of its rule.
ENTRY_KEYS = ("kind", "chain", "negate")
# A rule applies once for each item of these list fields. It reads the item under this name.
LIST_FIELDS = {"provinces": "province", "countries": "target"}

# The editor uses the same field names, choices, and bounds as the validator.
FIELD_LABELS = {
    "technology": "Technology", "level": "Research Level", "points": "Research Points",
    "provinces": "Provinces", "country": "Country", "countries": "Countries", "building": "Building", "turns": "Construction Turns",
    "resource": "Resource", "amount": "Amount", "axis": "Political Axis", "position": "Political Position",
    "variable": "Scenario Variable", "value": "Value", "date": "Date", "turn": "Turn", "operator": "Operator",
    "maximum": "Upper Limit", "percent": "Chance in Percent", "every": "How Many Must Match",
    "quantity": "Amount", "must_control": "Must Control",
    "operation": "Operation", "request": "Diplomatic Action", "proposal": "Received Action", "message": "Message",
    "accept": "Answer", "ai_message": "Message Writer", "up_to_capacity": "If the Amount Exceeds the Capacity",
    "require_leader": "Require Faction Leader", "unit_type": "Unit Type", "source_country": "Current Unit Owner",
    "become_puppet": "Terms", "new_master": "New Master", "released_country": "Released Country",
    "percentage": "Amount Type", "name_type": "Name to Change", "color": "Color", "flag": "Flag", "portrait": "Portrait",
}
NUMBER_LIMITS = {"level": (1, None), "points": (1, None), "turns": (1, None), "amount": (0, None), "turn": (0, None),
                 "maximum": (0, None), "quantity": (1, None), "position": (c.POLITICS_MIN, c.POLITICS_MAX), "percent": (0, 100)}
# The first choice of each option applies when an entry omits the option.
SWITCH_LABELS = {
    "must_control": {True: "Must Control", False: "Any Owner"},
    "require_leader": {True: "Leader Only", False: "Any Member"},
    "become_puppet": {False: "Land Only", True: "Land and Puppet"},
    "percentage": {False: "Fixed Amount", True: "Percentage"},
    "every": {True: "Every One", False: "At Least One"},
    "accept": {True: "Accept", False: "Reject"},
    "ai_message": {False: "Event Message", True: "AI Writes the Message"},
    "up_to_capacity": {False: "Send Nothing", True: "Send What the Capacity Allows"},
}
DIPLOMATIC_ACTIONS = {action: action_display_name(action) for action in (
    "WAR_DECLARATION", "PEACE_TREATY", "CREATE_FACTION", "JOIN_FACTION_REQ", "FACTION_INVITE",
    "GUARANTEE", "REQ_MILITARY_ACCESS", "SEND_MILITARY_ATTACHE",
)}
# An event or focus gives its peace offer no terms.
DIPLOMATIC_ACTIONS["PEACE_TREATY"] = c.PEACE_WHITE_PEACE
RECEIVED_ACTIONS = {action: action_display_name(action) for action in (
    "WAR_DECLARATION", "JOIN_WARS", "CALL_TO_ARMS", "CREATE_FACTION", "FACTION_INVITE", "JOIN_FACTION_REQ", "TRADE",
    "PEACE_TREATY", "REQ_MILITARY_ACCESS", "SEND_MILITARY_ATTACHE", "SEND_VOLUNTEERS",
)}
NAME_FIELDS = {"name": "Country Name", "leader_name": "Leader Name", "leader_title": "Leader Title"}
# The stored values of each field that has a fixed set of choices.
FIELD_CHOICES = {
    "resource": c.ECON_RESOURCE_KEYS, "axis": politics.AXES_BY_ID, "operation": scenario_rules.VARIABLE_MATH_OPERATORS,
    "request": DIPLOMATIC_ACTIONS, "proposal": RECEIVED_ACTIONS, "name_type": NAME_FIELDS,
}


def _research_level(world, country, technology, level, operator):
    current = world.nation_data[country].get("research", {}).get(technology, 0)
    return scenario_rules.compare_values(current, operator, level)


def _owns_province(world, actor, province, country=None):
    return world.id_to_province.get(province, {}).get("owner") == (country or actor)


def _has_claim(world, country, province):
    return province in world.nation_data[country].get("claims", [])


def _owns_building(world, country, building):
    return any(tile.get("owner") == country and building in tile.get("buildings", []) for tile in world.map_data.values())


def _resources(world, country, resource, amount, operator):
    return scenario_rules.compare_values(world.nation_data[country].get(resource, 0), operator, amount)


def _at_war(world, actor, target, country=None):
    return queries.are_at_war(country or actor, target, world.nation_data)


def _in_any_war(world, actor, country=None):
    return bool(queries.get_enemies(country or actor, world.nation_data))


def _in_faction(world, actor, country=None):
    return bool(queries.get_country_faction(country or actor, world.nation_data))


def _leads_faction(world, actor, country=None):
    return queries.is_faction_leader(country or actor, world.nation_data)


def _is_puppet(world, actor, country=None):
    return bool(world.nation_data.get(country or actor, {}).get("master"))


def _borders(world, actor, target):
    return target in queries.get_neighboring_nations(actor, world.map_data, world.id_to_province)


def _owns_core_of(world, actor, target):
    return any(tile.get("owner") == actor and target in tile.get("cores", []) for tile in world.map_data.values())


def _claim_owners(world, target):
    return [world.id_to_province.get(province, {}).get("owner") for province in world.nation_data.get(target, {}).get("claims", [])]


def _owns_all_claims_of(world, actor, target):
    owners = _claim_owners(world, target)
    return bool(owners) and all(owner == actor for owner in owners)


def _relation(label, description, check, *, living=True, reversed_description="", help_text=""):
    """A condition about this country and each country in a list. `check` takes (world, this country, that country)."""
    return Rule(label, ("countries", "every"), description, check, optional_fields=("every",),
                living_fields=("countries",) if living else (), reversed_description=reversed_description, help_text=help_text)


def _political_position(world, country, axis, position, operator):
    actual = politics.axis_value(world.nation_data, country, axis)
    return scenario_rules.compare_values(actual, operator, position)


def _variable_matches(world, _country, variable, value, operator):
    record = scenario_rules.script_variable(world, variable)
    return record is not None and scenario_rules.compare_script_variable(record, operator, value)


def condition_operators(world, rule, variable=None):
    if variable is not None:
        return scenario_rules.variable_operators(scenario_rules.script_variable(world, variable))
    return (*scenario_rules.COMPARISON_OPERATORS, scenario_rules.BETWEEN) if "maximum" in rule.fields else scenario_rules.COMPARISON_OPERATORS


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


def _turn(world, _country, turn, operator, maximum=None):
    return scenario_rules.compare_values(world.time_manager.total_turns, operator, turn, maximum)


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
    return ownership.queue_scenario_claim(context.world, country, province)


def _revoke_claims(context, country, province):
    data = context.world.nation_data[country]
    queue = data.setdefault("revoke_queue", [])
    if province not in data.get("claims", []):
        return "This country has no claim on the province."
    if any(item["prov_id"] == province for item in queue):
        return "This claim is already being removed."
    queue.append({"prov_id": province, "turns_left": 1})
    return ""


def _revoke_all_claims(context, _actor, country):
    for province in context.world.nation_data.get(country, {}).get("claims", []):
        _revoke_claims(context, country, province)
    return ""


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
        return "Select another active country."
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
        return "This country is unavailable."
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


def _add_units(context, actor, province, country, unit_type, quantity, must_control):
    world = context.world
    tile = world.id_to_province.get(province)
    if tile is None:
        return "Province is unavailable."
    if must_control and tile.get("owner") != actor:
        return "Province is no longer owned by this country."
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


def _set_country_text(context, country, field, value):
    if not value:
        return "The new text is empty."
    context.world.nation_data[country][field] = value
    return ""


def _edit_color(context, country, color):
    context.world.nation_data[country]["color"] = list(color)
    if hasattr(context, "nation_colors"):
        context.nation_colors[country] = tuple(color)
    context.centers_need_update = True
    return ""


CONDITIONS = {
    "turn": Rule("Turn", ("operator", "turn", "maximum"), "Turn {operator} {turn}", _turn, optional_fields=("maximum",)),
    "date": Rule("Date", ("operator", "date"), "Date {operator} {date}", _date),
    "scenario_variable": Rule("Scenario Variable", ("variable", "operator", "value"), "{variable} {operator} {value}", _variable_matches,
                              help_text="Compares a variable that all countries share. Number variables support every operator."),
    "at_war": Rule("At War With", ("country", "countries", "every"), "{country} is at war with {countries}", _at_war,
                   optional_fields=("country", "every"), living_fields=("countries",),
                   reversed_description="{country} is at peace with {countries}",
                   help_text="Checks for a war with the countries. With NOT, checks for peace. "
                             "Both fail when a country owns no land."),
    "in_any_war": Rule("Is At War", ("country",), "{country} is at war", _in_any_war, optional_fields=("country",),
                       reversed_description="{country} is at peace", help_text="Checks for any war of the country."),
    "in_faction": Rule("Is In Faction", ("country",), "{country} is in a faction", _in_faction,
                       optional_fields=("country",), living_fields=("country",), reversed_description="{country} is in no faction"),
    "faction_leader": Rule("Is Faction Leader", ("country",), "{country} leads a faction", _leads_faction, optional_fields=("country",),
                           reversed_description="{country} leads no faction"),
    "is_puppet": Rule("Is Puppet", ("country",), "{country} is a puppet", _is_puppet, optional_fields=("country",),
                      reversed_description="{country} is not a puppet"),
    "in_faction_with": _relation("In Faction With", "Share a faction with {countries}",
                                 lambda world, actor, target: queries.are_in_same_faction(actor, target, world.nation_data)),
    "has_truce": _relation("Has Truce With", "Have a truce with {countries}",
                           lambda world, actor, target: queries.has_active_truce(actor, target, world.nation_data)),
    "bordering": _relation("Bordering", "Border {countries}", _borders, living=False),
    "guaranteeing": _relation("Guaranteeing", "Guarantee {countries}",
                              lambda world, actor, target: target in guarantees.guaranteed_targets(actor, world.nation_data)),
    "has_attache": _relation("Has Military Attaché", "Have a military attaché in {countries}",
                             lambda world, actor, target: target in military_attaches.hosts_for(actor, world.nation_data)),
    "has_military_access": _relation("Has Military Access Through", "Have military access through {countries}",
                                     lambda world, actor, target: queries.can_use_passage(actor, target, world.nation_data)),
    "grants_military_access": _relation("Grants Military Access To", "Grant military access to {countries}",
                                        lambda world, actor, target: queries.has_military_access(target, actor, world.nation_data)),
    "country_exists": _relation("Country Exists", "Land is owned by {countries}",
                                lambda world, _, target: any(tile.get("owner") == target for tile in world.map_data.values()),
                                living=False, reversed_description="No land is owned by {countries}",
                                help_text="Checks whether the countries own land on the map."),
    "owns_province": Rule("Owns Province", ("country", "provinces", "every"), "{country} owns {provinces}", _owns_province,
                          optional_fields=("country", "every"), includes_water=True),
    "has_claim": Rule("Has Claim", ("provinces", "every"), "Hold a claim on {provinces}", _has_claim, optional_fields=("every",)),
    "owns_core_of": _relation("Owns a Core Of", "Own a core of {countries}", _owns_core_of, living=False),
    "owns_all_cores_of": _relation("Owns All Cores Of", "Own all cores of {countries}",
                                   lambda world, actor, target: queries.is_occupying_all_cores(actor, target, world.map_data), living=False),
    "owns_claim_of": _relation("Owns a Claim Of", "Own a claim of {countries}",
                               lambda world, actor, target: actor in _claim_owners(world, target), living=False),
    "owns_all_claims_of": _relation("Owns All Claims Of", "Own all claims of {countries}", _owns_all_claims_of, living=False),
    "owns_building": Rule("Owns Building", ("building",), "Own a province with {building}", _owns_building),
    "resource_reserve": Rule("Resource Reserve", ("resource", "operator", "amount"), "{resource} {operator} {amount}", _resources),
    "research_level": Rule("Research Level", ("technology", "level", "operator"), "{technology} level {operator} {level}", _research_level),
    "political_position": Rule("Political Position", ("axis", "operator", "position"), "{axis} {operator} {position}", _political_position),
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
    "revoke_claims": Rule("Remove Claim", ("provinces",), "Remove the claim on {provinces}", _revoke_claims),
    "revoke_all_claims": Rule("Remove All Claims", ("country",), "Remove all claims of {country}", _revoke_all_claims),
    "grant_core": Rule("Grant Core", ("provinces", "must_control"), "Grant a core on {provinces} ({must_control})",
                       _grant_core, optional_fields=("must_control",)),
    "transfer_province": Rule("Transfer Province", ("provinces", "country"), "Receive {provinces} from {country}", _transfer_province,
                              allow_any_owner=True),
    "give_province": Rule("Give Territory", ("provinces", "country", "must_control"), "Give {provinces} to {country} ({must_control})", _give_province,
                          includes_water=True,
                          help_text="Gives the provinces to the country. With Must Control, only provinces that this country controls."),
    "queue_building": Rule("Queue Construction", ("provinces", "building"), "Queue {building} in {provinces} at no cost", _grant_building),
    "advance_building": Rule("Advance Construction", ("provinces", "building", "turns"), "Advance {building} in {provinces} by {turns}", _advance_building),
    "add_units": Rule("Add Units", ("provinces", "country", "unit_type", "quantity", "must_control"),
                      "Add {quantity} × {unit_type} for {country} in {provinces} ({must_control})", _add_units, includes_water=True,
                      help_text="Adds units for the country. With Must Control, only in provinces that this country owns."),
    "remove_units": Rule("Remove Units", ("provinces", "source_country", "unit_type", "quantity"),
                         "Remove up to {quantity} × {unit_type} ({source_country}) from {provinces}", _edit_tile_units, includes_water=True),
    "transfer_units": Rule("Transfer Units", ("provinces", "source_country", "unit_type", "country", "quantity"),
                           "Transfer up to {quantity} × {unit_type} ({source_country}) in {provinces} to {country}", _edit_tile_units, includes_water=True),
    "modify_variable": Rule("Change Scenario Variable", ("variable", "operation", "value"), "{variable}: {operation} {value}",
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
    "edit_name": Rule("Change Name", ("name_type", "value"), "Change the {name_type} to {value}",
                      lambda ctx, actor, name_type, value: _set_country_text(ctx, actor, name_type, value),
                      help_text="Changes the name of this country, its leader, or its leader's title."),
    "edit_color": Rule("Change Color", ("color",), "Change the color to {color}", _edit_color),
    "edit_flag": Rule("Change Flag", ("flag",), "Change the flag",
                      lambda ctx, actor, flag: _set_country_text(ctx, actor, "flag_data", flag)),
    "edit_portrait": Rule("Change Portrait", ("portrait",), "Change the leader portrait",
                          lambda ctx, actor, portrait: _set_country_text(ctx, actor, "portrait_data", portrait)),
}


def entry_parameters(entry):
    """The options that an entry gives its rule."""
    return {field: value for field, value in entry.items() if field not in ENTRY_KEYS}


def entry_header(entry):
    """The part of an entry that does not change with the options of its rule."""
    return {key: entry[key] for key in ENTRY_KEYS if key in entry}


def allows_any(rule, field):
    return ((field == "country" and rule.allow_any_owner)
            or (field in ("source_country", "unit_type") and "source_country" in rule.fields))


def empty_choice(rule, field):
    """The label for no specific value, or "" when the rule needs one."""
    if allows_any(rule, field):
        return "Any"
    return {"country": "This Country", "proposal": "Any Proposal"}.get(field, "") if field in rule.optional_fields else ""


def _valid_value(rule, field, value):
    if field in NUMBER_LIMITS:
        minimum, maximum = NUMBER_LIMITS[field]
        whole = type(value) is int or (field == "percent" and type(value) is float)
        return whole and value >= minimum and (maximum is None or value <= maximum)
    if field in SWITCH_LABELS:
        return type(value) is bool
    if field == "provinces":
        return bool(province_ids({field: value}))
    if field == "countries":
        return (isinstance(value, list) and bool(value) and all(isinstance(country, str) and country.strip() for country in value)
                and len(set(value)) == len(value))
    if field == "color":
        return isinstance(value, list) and len(value) == 3 and all(type(part) is int and 0 <= part <= 255 for part in value)
    if value is None:
        return allows_any(rule, field)
    if not isinstance(value, str) or (field not in ("value", "message") and not value.strip()):
        return False
    if field == "operator":
        return value in scenario_rules.COMPARISON_OPERATORS or (value == scenario_rules.BETWEEN and "maximum" in rule.fields)
    if field == "date":
        return parse_date(value) is not None
    return field not in FIELD_CHOICES or value in FIELD_CHOICES[field]


def validate_parameters(rule, parameters):
    fields = set(rule.fields)
    if not isinstance(parameters, dict) or not fields.difference(rule.optional_fields) <= parameters.keys() <= fields:
        raise ValueError(f"{rule.label} has missing or invalid fields.")
    for field, value in parameters.items():
        if not _valid_value(rule, field, value):
            raise ValueError(f"{rule.label} has an invalid {FIELD_LABELS[field]}.")
    if ("maximum" in parameters) != (parameters.get("operator") == scenario_rules.BETWEEN):
        raise ValueError(f"{rule.label} has missing or invalid fields.")


def province_ids(parameters):
    """Read the non-empty list of unique province IDs for a rule."""
    ids = parameters.get("provinces")
    if not isinstance(ids, list) or not ids:
        return ()
    if any(type(province_id) is not int or province_id < 0 for province_id in ids) or len(set(ids)) != len(ids):
        return ()
    return tuple(ids)


def _named_countries(country, parameters, fields):
    for field in fields:
        value = parameters.get(field) or country
        yield from value if isinstance(value, list) else (value,)


def condition_met(source, country, rule, parameters, *, negate=False, living=None):
    """Whether the condition holds. None means that a forecast cannot know it.

    `source` is what the rule reads: the world, or the event pass for a rule that only events have.
    `living` has the countries that own land, when the caller already knows them.
    """
    if rule.living_fields:
        living = queries.get_living_nations(source.map_data) if living is None else living
        if not living.issuperset(_named_countries(country, parameters, rule.living_fields)):
            return False
    if "every" in rule.fields:
        options = dict(parameters)
        match = all if options.pop("every", True) else any
        field = next(field for field in LIST_FIELDS if field in options)
        items = options.pop(field)
        met = match(rule.apply(source, country, **options, **{LIST_FIELDS[field]: item}) for item in items)
    else:
        met = rule.apply(source, country, **parameters)
    return None if met is None else bool(met) != negate


def reward_failures(context, country, rule, parameters):
    """Apply a reward to each of its provinces. Yield the options and the reason of each one that fails."""
    targets = [parameters]
    if "provinces" in parameters:
        targets = [{**parameters, "provinces": [province]} for province in parameters["provinces"]]
    for target in targets:
        options = dict(target)
        if "provinces" in options:
            options["province"], = options.pop("provinces")
        reason = rule.apply(context, country, **options) if country in context.world.nation_data else "This country is unavailable."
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
    return describe_parameters(world, rules[entry["kind"]], entry_parameters(entry), negate=entry.get("negate", False))


def describe_parameters(world, rule, parameters, *, negate=False):
    fields = dict(parameters)
    reverse = negate and bool(rule.reversed_description)
    # "Not at war with any of them" reads as "at peace with all of them", so a reversed text swaps the two.
    group = "{}" if parameters.get("every", True) != reverse or "every" not in rule.fields else "any of {}"

    def country_name(country):
        return queries.get_country_display_name(country, world.nation_data)

    if "technology" in fields:
        fields["technology"] = queries.get_tech_display_name(fields["technology"], context=world)
    if "provinces" in fields:
        fields["provinces"] = _province_list_label(world, fields["provinces"])
    if "countries" in fields:
        fields["countries"] = ", ".join(map(country_name, fields["countries"]))
    for field in LIST_FIELDS:
        if len(parameters.get(field, ())) > 1:
            fields[field] = group.format(fields[field])
    for field in ("country", "source_country", "new_master", "released_country"):
        if fields.get(field) is not None:
            fields[field] = country_name(fields[field])
        elif field in rule.fields:
            fields[field] = "Any Owner" if allows_any(rule, field) else "This country"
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
    if fields.get("operator") == scenario_rules.BETWEEN:
        fields["operator"], number = "from", "turn" if "turn" in fields else "amount"
        fields[number] = f"{fields[number]} to {fields['maximum']}"
    if "color" in fields:
        fields["color"] = ", ".join(map(str, fields["color"]))
    for field, labels in SWITCH_LABELS.items():
        if field in rule.fields:
            fields[field] = labels[fields.get(field, next(iter(labels)))]
    for field, labels in (("request", DIPLOMATIC_ACTIONS), ("proposal", RECEIVED_ACTIONS), ("name_type", NAME_FIELDS)):
        if field in fields:
            fields[field] = labels[fields[field]]
        elif field in rule.fields:
            fields[field] = "Any Proposal"
    text = (rule.reversed_description if reverse else rule.description).format(**fields)
    return f"Not: {text}" if negate and not reverse else text
