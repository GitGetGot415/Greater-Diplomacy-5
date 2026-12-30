"""Evaluate and perform scenario scripted events. The event editor reads its choices from this module."""

from dataclasses import dataclass
from functools import partial
from typing import Callable
import random

import data.constants as c
import modding
from data import mod_changes, queries
from data.state_access import world_for, session_for
from map_logic import scenario_options, scenario_rules
from map_logic.actions import unit_actions
from map_logic.ai import ai_evaluation, ai_handler, ai_llm_runner, ai_opinion, ai_prompts
from map_logic.diplomacy import diplomacy_lifecycle as lifecycle
from map_logic.diplomacy import deal as deal_mod
from map_logic.diplomacy import diplomacy_messages, global_rules, volunteers
from map_logic.diplomacy.diplomacy_processor import _withdraw_offer, action_is_legal
from map_logic.territory import ownership
from map_logic.diplomacy.action_definitions import BILATERAL_ACTIONS, authored_war_target


@dataclass(frozen=True)
class EventRun:
    """State shared by every condition and action in one pass over the scripted events."""
    context: object
    world: object
    active_nations: set
    human_players: list
    current_turn: int
    preview_request: tuple | None
    # The terms of a previewed trade. None when the caller does not know them yet.
    preview_agreement: dict | None = None


# --- Conditions ------------------------------------------------------------------------------

def _turn_number(run, _nation, condition):
    op = condition.get("operator", "==")
    return op != "!=" and scenario_rules.compare_number(run.current_turn, op, condition.get("value", ""), int)


def _random_value(run, _nation, condition):
    # A preview must not consume random numbers, so its result is unknown.
    if run.preview_request is not None:
        return None
    value = random.random()
    op = condition.get("operator", "==")
    return op != "!=" and scenario_rules.compare_number(value, op, condition.get("value", ""), float)


def _variable(run, _nation, condition):
    op, value = condition.get("operator", "=="), condition.get("value", "")
    record = scenario_rules.script_variable(run.world, condition.get("variable", ""))
    return scenario_rules.compare_script_variable(record, op, value)


def _volunteers_sent(run, nation, condition):
    # This count follows the volunteer picker. A division in an outstanding
    # offer, travelling, or deployed is committed capacity.
    return scenario_rules.compare_number(volunteers.committed_count(run.context, nation),
                              condition.get("operator", "=="), condition.get("value", ""), scenario_rules.int_value)


def _volunteer_capacity(run, nation, condition):
    return scenario_rules.compare_number(volunteers.remaining_capacity(run.context, nation),
                              condition.get("operator", "=="), condition.get("value", ""), scenario_rules.int_value)


def _claims_of(run, target):
    return run.world.nation_data.get(target, {}).get("claims", [])


def _owner_of(run, province_id):
    return run.world.id_to_province.get(province_id, {}).get("owner")


def _occupying_all_claims(run, nation, target):
    claims = _claims_of(run, target)
    return bool(claims) and all(_owner_of(run, province_id) == nation for province_id in claims)


def _living(condition):
    """Require a living target country and a true result for it."""
    return lambda run, nation, target: target in run.active_nations and condition(run, nation, target)


def _nation_rule(rule):
    """Adapt a query that takes (nation, target, nation_data)."""
    return lambda run, nation, target: rule(nation, target, run.world.nation_data)


def _relationship(kind, *, expected=True):
    rule = scenario_options.CONDITIONS[kind]
    return lambda run, nation, target: rule.apply(run.world, nation, target, living=run.active_nations, expected=expected)


def _country_status(kind):
    rule = scenario_options.CONDITIONS[kind]
    return lambda run, country: rule.apply(run.world, country)


def _negated(condition):
    return lambda run, nation, target: not condition(run, nation, target)


# These conditions take a comma-separated list of country IDs. Every country must pass.
def _all_targets(rule):
    """Require a matching result for every country in the list."""
    def evaluate(run, nation, condition):
        targets = [target.strip() for target in str(condition.get("value", "")).split(",") if target.strip()]
        return bool(targets) and all(rule(run, nation, target) for target in targets)
    return evaluate


def _target_or_self(rule):
    """Use the event owner when the country field is blank."""
    return lambda run, nation, condition: rule(run, condition.get("value", "") or nation)


def _received_action(run, nation, condition):
    op, value = condition.get("operator", "=="), condition.get("value", "")
    if run.preview_request is not None and value == run.preview_request[1]:
        return op == run.preview_request[2]
    pending_action, pending_turns = queries.get_diplomatic_status(value, nation, run.world.nation_data)
    return pending_action == op and pending_turns > 0


def _received_land_request(run, nation, country, provinces, become_puppet=False):
    """Whether this country's trade offer asks for these terms and nothing else."""
    if run.preview_request is not None and country == run.preview_request[1]:
        if run.preview_request[2] != "TRADE":
            return False
        if run.preview_agreement is None:
            return None
        agreement = run.preview_agreement
    else:
        pending_action, pending_turns = queries.get_diplomatic_status(country, nation, run.world.nation_data)
        if pending_action != "TRADE" or pending_turns <= 0:
            return False
        request = diplomacy_messages.get_pending(run.world.nation_data, country, nation)
        agreement = deal_mod.coerce(request.get("parameters", {}), country, nation, kind=deal_mod.KIND_TRADE)
    return deal_mod.gives_only_provinces(agreement, nation, provinces, becomes_puppet=become_puppet)


def _occupying_tiles(run, nation, condition):
    value = condition.get("value", "")
    owns_all = queries.is_occupying_tiles(nation, value, run.world.id_to_province)
    return bool(queries.parse_province_ids(value)) and owns_all == (condition.get("operator") != "!=")


def _occupying_all_cores_of(run, nation, condition):
    value = condition.get("value", "")
    owns_all = queries.is_occupying_all_cores(nation, value, run.world.map_data)
    return bool(value) and owns_all == (condition.get("operator") != "!=")


def _occupying_core_of(run, nation, condition):
    value = condition.get("value", "")
    return any(province.get("owner") == nation and value in province.get("cores", [])
               for province in run.world.map_data.values())


def _borders(run, nation, condition):
    return scenario_options.CONDITIONS["bordering"].apply(run.world, nation, condition.get("value", ""))


@dataclass(frozen=True)
class Condition:
    evaluate: Callable
    field: str
    help_text: str


@dataclass(frozen=True)
class EventRule(scenario_options.Rule):
    """A condition with picked options that reads the event pass. Focus trees do not have one."""


SHARED_CONDITION_IDS = ("research_level", "resource_reserve", "political_position", "date",
                        "owns_province", "country_owns_province", "has_claim", "owns_building", "countries_at_war")


CONDITIONS = {
    'Turn Number': Condition(_turn_number, 'turn', 'Turn Number: Checks if the current game turn matches the specified value'),
    'Variable': Condition(_variable, 'variable', 'Variable: Compares a selected global variable against a static value (supports math operators for numerical variables)'),
    'At War With': Condition(_all_targets(_living(_nation_rule(queries.are_at_war))), 'countries', 'At War With: Checks if the country is at war with the specified target(s) (comma-separated)'),
    'Is At War': Condition(_target_or_self(lambda run, target: len(queries.get_enemies(target, run.world.nation_data)) > 0), 'country_or_self', 'Is At War: Checks if the target country (or self if blank) is currently in any war'),
    'In Faction With': Condition(_all_targets(_relationship("in_faction_with")), 'countries', 'In Faction With: Checks if the country shares a faction with the target(s)'),
    'Not In Faction With': Condition(_all_targets(_relationship("in_faction_with", expected=False)), 'countries', 'Not In Faction With: Checks if the country does NOT share a faction with the target(s)'),
    'Is In Faction': Condition(_target_or_self(_country_status("in_faction")), 'country_or_self', 'Is In Faction: Checks if the target country (or self if blank) is currently in any faction'),
    'Not In Faction': Condition(_target_or_self(lambda run, target: (target in run.active_nations and queries.get_country_faction(target, run.world.nation_data) == "")), 'country_or_self', 'Not In Faction: Checks if the target country (or self if blank) is currently outside every faction'),
    'Is Faction Leader': Condition(_target_or_self(_country_status("faction_leader")), 'country_or_self', 'Is Faction Leader: Checks if the target country (or self if blank) is the leader of their faction'),
    'Is Puppet': Condition(_target_or_self(_country_status("is_puppet")), 'country_or_self', 'Is Puppet: Checks if the target country (or self if blank) is currently a puppet'),
    'Has Truce With': Condition(_all_targets(_relationship("has_truce")), 'countries', 'Has Truce With: Checks if the country has an active truce with the specified target(s) (comma-separated)'),
    'At Peace With': Condition(_all_targets(_living(_negated(_nation_rule(queries.are_at_war)))), 'countries', 'At Peace With: Checks if the country is explicitly NOT at war with the target(s)'),
    'Is At Peace': Condition(_target_or_self(lambda run, target: len(queries.get_enemies(target, run.world.nation_data)) == 0), 'country_or_self', 'Is At Peace: Checks if the target country (or self if blank) is in ZERO wars'),
    'Random (0.00 - 1.00)': Condition(_random_value, 'random', 'Random (0.00 - 1.00): Returns a random value between 0.0 and 1.0'),
    'Received Action': Condition(_received_action, 'received_action', 'Received Action: Checks if a specific diplomatic action is pending from a specific sender'),
    'received_land_request': EventRule("Received Land Request", ("country", "provinces", "become_puppet"),
                                       "{country} asks for only {provinces} ({become_puppet})", _received_land_request,
                                       optional_fields=("become_puppet",)),
    'Country Exists': Condition(_all_targets(lambda run, _nation, target: target in run.active_nations), 'countries', 'Country Exists: Checks if the target(s) currently hold territory on the map'),
    "Country Doesn't Exist": Condition(_all_targets(lambda run, _nation, target: target not in run.active_nations), 'countries', "Country Doesn't Exist: Checks if the target(s) are completely wiped off the map"),
    'Occupying Core Of': Condition(_occupying_core_of, 'country', 'Occupying Core Of: Checks if the country occupies any core of the target'),
    'Occupying All Cores Of': Condition(_occupying_all_cores_of, 'compare_countries', 'Occupying All Cores Of: Checks if the country occupies EVERY core of the target'),
    'Occupying Claims Of': Condition(_all_targets(lambda run, nation, target: any(_owner_of(run, province_id) == nation for province_id in _claims_of(run, target))), 'countries', 'Occupying Claims Of: Checks if the country occupies any claim of the target'),
    'Occupying All Claims': Condition(_all_targets(_occupying_all_claims), 'countries', 'Occupying All Claims: Checks if the country occupies EVERY claim of the target'),
    'Occupying Tile': Condition(_occupying_tiles, 'compare_tiles', 'Occupying Tile: Checks if the country occupies all provinces selected on the map.'),
    'Is AI Controlled': Condition(_target_or_self(lambda run, target: target not in run.human_players and target in run.active_nations), 'country_or_self', 'Is AI Controlled: Checks if the target country (or self if blank) is controlled by AI'),
    'Is Player Controlled': Condition(_target_or_self(lambda run, target: target in run.human_players and target in run.active_nations), 'country_or_self', 'Is Player Controlled: Checks if the target country (or self if blank) is controlled by a human'),
    'Bordering': Condition(_borders, 'country', 'Bordering / Not Bordering: Checks physical adjacency to the target'),
    'Not Bordering': Condition(lambda run, nation, condition: not _borders(run, nation, condition), 'country', ''),
    'Guaranteeing': Condition(_all_targets(_relationship("guaranteeing")), 'countries', 'Guaranteeing / Not Guaranteeing: Checks whether this country guarantees each target country'),
    'Not Guaranteeing': Condition(_all_targets(_relationship("guaranteeing", expected=False)), 'countries', ''),
    'Has Military Attaché': Condition(_all_targets(_relationship("has_attache")), 'countries', "Has / Doesn't Have Military Attaché: Checks whether this country has an attaché at each target country"),
    "Doesn't Have Military Attaché": Condition(_all_targets(_relationship("has_attache", expected=False)), 'countries', ''),
    'Has Military Access Through': Condition(_all_targets(_relationship("has_military_access")), 'countries', "Has / Doesn't Have Military Access Through: Checks whether this country can move through each target country's territory"),
    "Doesn't Have Military Access Through": Condition(_all_targets(_relationship("has_military_access", expected=False)), 'countries', ''),
    'Grants Military Access To': Condition(_all_targets(_relationship("grants_military_access")), 'countries', "Grants / Doesn't Grant Military Access To: Checks whether each target country can move through this country's territory"),
    "Doesn't Grant Military Access To": Condition(_all_targets(_relationship("grants_military_access", expected=False)), 'countries', ''),
    'Volunteer Divisions Sent': Condition(_volunteers_sent, 'count', "Volunteer Divisions Sent: Compares this country's volunteer divisions currently reserved, travelling, or deployed"),
    'Volunteer Capacity Remaining': Condition(_volunteer_capacity, 'count', 'Volunteer Capacity Remaining: Compares how many more volunteer divisions this country may currently send'),
    'True': Condition(lambda _run, _nation, _condition: True, 'none', ''),
    'False': Condition(lambda _run, _nation, _condition: False, 'none', ''),
    **{key: scenario_options.CONDITIONS[key] for key in SHARED_CONDITION_IDS},
}


def _chain_condition_result(previous, current, chain):
    """Combine conditions with three-valued support for random previews."""
    if chain in ("AND", "NAND"):
        if previous is False or current is False:
            result = False
        elif previous is True and current is True:
            result = True
        else:
            result = None
        return not result if chain == "NAND" and result is not None else result
    if chain in ("OR", "NOR"):
        if previous is True or current is True:
            result = True
        elif previous is False and current is False:
            result = False
        else:
            result = None
        return not result if chain == "NOR" and result is not None else result
    if chain == "XOR":
        return (previous ^ current
                if previous is not None and current is not None else None)
    return previous


def _conditions_met(run, nation, conditions):
    """Evaluate every condition. Do not stop early: each Random condition must draw its number."""
    met = False
    for index, condition in enumerate(conditions):
        definition = CONDITIONS.get(condition.get("type"))
        if isinstance(definition, scenario_options.Rule):
            parameters = condition.get("rule_parameters")
            try:
                scenario_options.validate_parameters(definition, parameters)
            except ValueError:
                result = False
            else:
                result = (definition.apply(run, nation, **parameters) if isinstance(definition, EventRule)
                          else scenario_options.condition_met(run.world, nation, definition, parameters))
        else:
            result = definition.evaluate(run, nation, condition) if definition else False
        met = result if index == 0 else _chain_condition_result(met, result, condition.get("chain", "AND"))
    return met


# --- Actions ---------------------------------------------------------------------------------

def _action_targets(act):
    return [target.strip() for target in str(act.get("target", "None")).split(",") if target.strip()]


def _message_province_ids(act):
    return queries.parse_province_ids(act.get("message", ""), digits_only=True)


def _edit_field(_run, _nation, data, _pending, act, *, field):
    value = act.get("message", "")
    if value:
        data[field] = value


def _edit_color(run, nation, data, _pending, act):
    value = act.get("message", "")
    if not value:
        return
    try:
        color = tuple(map(int, value.replace(" ", "").split(",")))
    except (ValueError, AttributeError):
        return
    if len(color) == 3:
        data["color"] = list(color)
        if hasattr(run.context, "nation_colors"):
            run.context.nation_colors[nation] = color
        run.context.centers_need_update = True


def _queue_claims(run, nation, _data, _pending, act):
    for province_id in _message_province_ids(act):
        ownership.queue_scenario_claim(run.world, nation, province_id)


def _revoke_claims(_run, _nation, data, _pending, act):
    province_ids = _message_province_ids(act)
    queue = data.setdefault("revoke_queue", [])
    for province_id in province_ids:
        if not any(item["prov_id"] == province_id for item in queue) and province_id in data.get("claims", []):
            queue.append({"prov_id": province_id, "turns_left": 1})


def _revoke_all_claims(run, _nation, _data, _pending, act):
    for target in _action_targets(act):
        if target == "None":
            continue
        target_data = run.world.nation_data.get(target, {})
        queue = target_data.setdefault("revoke_queue", [])
        for province_id in target_data.get("claims", []):
            if not any(item["prov_id"] == province_id for item in queue):
                queue.append({"prov_id": province_id, "turns_left": 1})


def _target_provinces(run, act):
    """Yield each living target with each listed province that exists."""
    tiles = _message_province_ids(act)
    for target in _action_targets(act):
        if target not in run.active_nations:
            continue
        for tile in tiles:
            province = run.world.id_to_province.get(tile)
            if province:
                yield target, province


def _give_territory(run, nation, _data, _pending, act):
    controller = nation if act.get("ai_generate", False) else None
    for target, province in _target_provinces(run, act):
        ownership.transfer_scenario_province(run.context, province, target, required_controller=controller)


def _spawn_unit(run, nation, _data, _pending, act):
    library = queries.get_unit_library(run.context)
    unit_type = act.get("unit_type") or queries.get_unit_for_family_year(
        library, "Infantry Type", c.DEFAULT_EQUIPMENT_YEAR, context=run.context)
    for target, province in _target_provinces(run, act):
        if act.get("ai_generate", False) and province.get("owner") != nation:
            continue
        try:
            unit_actions.place_units(run.context, province, target, unit_type)
        except ValueError as error:
            print(f"[SCRIPTED EVENT] Skipping Spawn Unit for {target}: {error}")


def _set_variable(run, _nation, _data, _pending, act):
    scenario_rules.update_script_variable(run.world, act.get("target"), act.get("unit_type", "Set"), act.get("message", "0"))


def _answer_request(run, nation, target, act, expected_action, verdict):
    pending_action, pending_turns = queries.get_diplomatic_status(target, nation, run.world.nation_data)
    if pending_turns > 0 and pending_action == expected_action:
        request = diplomacy_messages.get_pending(run.world.nation_data, target, nation)
        # Global rules read the scripted mark when the answer is settled.
        diplomacy_messages.set_response(run.world.nation_data, nation, target, verdict, expected_action,
                                        message=act.get("message", ""), parameters=request.get("parameters"),
                                        scripted=True)


def _answer_proposal(run, nation, target, act, verdict):
    # Answering a proposal is its own channel, not a pending action.
    pending_action, pending_turns = queries.get_diplomatic_status(target, nation, run.world.nation_data)
    if pending_turns > 0 and pending_action in BILATERAL_ACTIONS:
        _answer_request(run, nation, target, act, pending_action, verdict)


def _offer_volunteers(run, nation, pending, target, act):
    # Scripted events cannot open the player's unit picker. Instead, reserve the
    # requested number of eligible divisions in the stable map order. This creates
    # the same reversible offer and travel state as the normal picker.
    if target in pending:
        return
    try:
        count = int(str(act.get("message", "1")).strip() or "1")
    except ValueError:
        count = 1
    count = max(1, count)
    if act.get("send_up_to", False):
        count = min(count, volunteers.remaining_capacity(run.context, nation))
    chosen = volunteers.available_units(run.context, nation)[:count]
    details, error = volunteers.create_offer(run.context, nation, target, chosen, scripted=True)
    if not error:
        lifecycle.put_request(run.world.nation_data, nation, target, **{
            "action": volunteers.ACTION,
            "turns": 0,
            "timer": 0,
            "message": (f"We offer {details['count']} volunteer "
                        f"{'division' if details['count'] == 1 else 'divisions'}."),
            "parameters": details,
        })


def _send_trade_deal(run, nation, pending, target, act):
    _send_land_deal(run, nation, pending, target, act, nation, target)


def _request_land(run, nation, pending, target, act):
    # The checkbox of this action holds whether the target also becomes a puppet.
    puppet = [deal_mod.puppet_clause(nation, target)] if act.get("ai_generate", False) else []
    _send_land_deal(run, nation, pending, target, act, target, nation, puppet)


def _send_land_deal(run, nation, pending, target, act, giver, receiver, other_terms=()):
    # The message field holds the province IDs. Name only the land the giver still owns.
    ids = [province_id for province_id in _message_province_ids(act) if _owner_of(run, province_id) == giver]
    agreement = deal_mod.new(deal_mod.KIND_TRADE, [nation], [target], [deal_mod.tiles_clause(giver, receiver, ids), *other_terms])
    nation_data = run.world.nation_data
    problems = (deal_mod.validate(agreement, run.world.map_data, nation_data)
                + deal_mod.promised_elsewhere(agreement, target, pending, nation_data))
    if problems:
        print(f"[SCRIPTED EVENT] Skipping TRADE from {nation} to {target}: {' '.join(problems)}")
        return
    _send_request(run, nation, pending, target, {}, "TRADE", parameters=agreement)


def _send_request(run, nation, pending, target, act, action, parameters=None):
    # An offer with its own terms replaces an offer of the same type, unless that is
    # an earlier event's offer that still waits for its answer.
    existing = pending.get(target, {})
    replaces = existing.get("action") == action
    if replaces and (parameters is None or (existing.get("turns", 0) > 0 and existing.get("scripted"))):
        return
    # Scripted events bypass the player UI, so they must ask the shared diplomacy
    # guard before entering pending_diplomacy. This keeps an authored event from
    # starting an illegal war, faction change, or diplomatic request merely
    # because the board changed since it was made.
    legal, reason = action_is_legal(run.context, nation, target, action, scripted=True)
    if not legal:
        print(f"[SCRIPTED EVENT] Skipping {action} from {nation} to {target}: {reason}.")
        return
    if replaces:
        _withdraw_offer(run.context, nation, target, action, existing)
    custom_message = act.get("message", "")
    # Global rules read the scripted mark again when the request is sent.
    lifecycle.put_request(run.world.nation_data, nation, target, **{
        "action": action,
        "turns": 0,
        "timer": 0,
        "message": custom_message,
        "scripted": True,
        **({"parameters": parameters} if parameters is not None else {}),
    })
    if act.get("ai_generate", False):
        # The model writes the message right after this pass (see
        # write_event_messages). Until then, and if it does not answer, the
        # request keeps the event's own wording.
        pending[target]["message"] = custom_message or "We have sent a diplomatic missive."
        session_for(run.context).scripted_messages.append({
            "nation": nation, "target": target, "action": action, "request": pending[target],
            "active_nations": run.active_nations, "human_players": run.human_players})


@dataclass(frozen=True)
class Action:
    run: Callable
    field: str
    help_text: str = ""
    response: tuple | None = None
    edits_identity: bool = False


def _run_shared_action(run, nation, rule, parameters):
    try:
        scenario_options.validate_parameters(rule, parameters)
    except ValueError as error:
        print(f"[SCRIPTED EVENT] Skipping {rule.label} for {nation}: {error}")
        return
    for target, reason in scenario_options.reward_failures(run.context, nation, rule, parameters):
        label = (scenario_options.describe_parameters(run.world, rule, target)
                 if len(parameters.get("provinces", ())) > 1 else rule.label)
        print(f"[SCRIPTED EVENT] Skipping {label} for {nation}: {reason}")


def _for_each_target(handler):
    def perform(run, nation, _data, pending, act):
        for target in _action_targets(act):
            if target != "None":
                handler(run, nation, pending, target, act)
    return perform


def _request(action, *, field="message", help_text=""):
    def send(run, nation, pending, target, act):
        _send_request(run, nation, pending, target, act, action)
    return Action(_for_each_target(send), field, help_text)


def _declare_war(run, nation, pending, target, act):
    _send_request(run, nation, pending, authored_war_target(nation, target, run.world.nation_data), act, "WAR_DECLARATION")


def _response(action, verdict, *, help_text=""):
    def answer(run, nation, _pending, target, act):
        if action is None:
            _answer_proposal(run, nation, target, act, verdict)
        else:
            _answer_request(run, nation, target, act, action, verdict)
    field = "message" if action is None else "target"
    return Action(_for_each_target(answer), field, help_text, (action, verdict))


def _send_custom_message(run, nation, pending, target, act):
    _send_request(run, nation, pending, target, act, f"MSG:{act.get('message', '')}")


def _edit(key, field, *, help_text=""):
    return Action(partial(_edit_field, field=key), field, help_text, edits_identity=True)


SHARED_ACTION_IDS = ("research_progress", "research_level", "grant_core", "transfer_province",
                     "queue_building", "advance_building", "add_units", "remove_units", "transfer_units", "grant_resources", "remove_resources",
                     "leave_faction", "release_as_neutral", "release_country", "notify_players", "transfer_puppet")


ACTIONS = {
    'Declare War': Action(_for_each_target(_declare_war), 'message', help_text='Declare War: Declares war on the target, or on its master if the target is an Integrated puppet'),
    'Join Faction': _request("JOIN_FACTION_REQ", help_text='Join Faction / Create Faction / Invite to Faction: Modifies faction alignments'),
    'Create Faction': _request("CREATE_FACTION"),
    'Invite to Faction': _request("FACTION_INVITE"),
    'Accept Proposal': _response(None, diplomacy_messages.RESPONSE_ACCEPT, help_text='Accept / Reject Proposal: Responds to a pending diplomatic request'),
    'Reject Proposal': _response(None, diplomacy_messages.RESPONSE_REJECT),
    'Send Ceasefire': _request("CEASEFIRE", help_text='Send Ceasefire: Offers peace to the target'),
    'Send Custom Message': Action(_for_each_target(_send_custom_message), "message", help_text='Send Custom Message: Sends a text message to the target'),
    'Queue Claims': Action(_queue_claims, 'provinces', help_text='Queue Claims: Begins fabricating claims on the selected provinces.'),
    'Revoke Claims': Action(_revoke_claims, 'provinces', help_text='Revoke Claims: Removes claims on the selected provinces.'),
    'Revoke All Claims': Action(_revoke_all_claims, 'target', help_text='Revoke All Claims: Removes ALL claims held by the target country'),
    'Give Territory': Action(_give_territory, 'territory', help_text="Give Territory: Transfers the selected provinces to the target country. Check 'Must Control' if they must currently control the tiles to transfer them."),
    'Send Trade Deal': Action(_for_each_target(_send_trade_deal), 'land_offer', help_text='Send Trade Deal: Offers the selected provinces to the target country in a trade deal. The target can accept or reject it.'),
    'Request Land': Action(_for_each_target(_request_land), 'land_request', help_text="Request Land: Asks the target country for the selected provinces in a trade deal. Check 'Vassalize Them' to also ask it to become a puppet. The target can accept or reject it."),
    'Spawn Unit': Action(_spawn_unit, 'unit', help_text="Spawn Unit: Spawns the specified unit type for the target country on the selected provinces. Check 'Must Control' if they must currently control the tiles to spawn the unit on them."),
    'Set Variable': Action(_set_variable, 'variable', help_text='Set Variable: Modifies a selected global variable by setting, adding, subtracting, multiplying, or dividing it by a static value.'),
    'Guarantee Independence': _request("GUARANTEE", field="target", help_text="Guarantee Independence: Queues a unilateral guarantee of the selected country's independence."),
    'Send Military Attaché': _request("SEND_MILITARY_ATTACHE", help_text='Send Military Attaché / Request Military Access: Sends the normal diplomatic request to the selected country.'),
    'Request Military Access': _request("REQ_MILITARY_ACCESS"),
    'Offer Volunteer Divisions': Action(_for_each_target(_offer_volunteers), "volunteers", help_text="Offer Volunteer Divisions: Sends the selected country the number of available land divisions entered in the message box (default: 1). Enable 'Use Available Capacity' to send fewer if the requested number exceeds the remaining cap. The host must accept the offer."),
    'Accept Military Attaché': _response("SEND_MILITARY_ATTACHE", diplomacy_messages.RESPONSE_ACCEPT, help_text='Accept / Reject Military Attaché, Military Access, or Volunteer Divisions: Responds only to that matching pending request from the selected country.'),
    'Reject Military Attaché': _response("SEND_MILITARY_ATTACHE", diplomacy_messages.RESPONSE_REJECT),
    'Accept Military Access': _response("REQ_MILITARY_ACCESS", diplomacy_messages.RESPONSE_ACCEPT),
    'Reject Military Access': _response("REQ_MILITARY_ACCESS", diplomacy_messages.RESPONSE_REJECT),
    'Accept Volunteer Divisions': _response("SEND_VOLUNTEERS", diplomacy_messages.RESPONSE_ACCEPT),
    'Reject Volunteer Divisions': _response("SEND_VOLUNTEERS", diplomacy_messages.RESPONSE_REJECT),
    'Edit Name': _edit("name", 'text', help_text='Edit Name / Leader / Title: Changes cosmetic names for the event owner'),
    'Edit Leader Name': _edit("leader_name", 'text'),
    'Edit Leader Title': _edit("leader_title", 'text'),
    'Edit Color': Action(_edit_color, 'color', help_text='Edit Color / Flag / Portrait: Modifies cosmetic visual aspects', edits_identity=True),
    'Edit Flag': _edit("flag_data", 'flag'),
    'Edit Portrait': _edit("portrait_data", 'portrait'),
    **{key: scenario_options.REWARDS[key] for key in SHARED_ACTION_IDS},
}

CHAIN_OPS = ["AND", "OR", "XOR", "NOR", "NAND"]
NUMERIC_OPS = [*scenario_rules.COMPARISON_OPERATORS, *scenario_rules.RANGE_OPERATORS]
TURN_OPS = [op for op in NUMERIC_OPS if op != "!="]


# --- Event processing ------------------------------------------------------------------------

def _scripted_event_response(actions, sender_nation, request_action):
    """Return the last scripted answer matching this hypothetical request."""
    response = None
    matched = False
    for action in actions:
        definition = ACTIONS.get(action.get("type"))
        if not isinstance(definition, Action) or definition.response is None:
            continue
        expected_action, verdict = definition.response
        if expected_action is None:
            if request_action not in BILATERAL_ACTIONS:
                continue
            expected_action = request_action
        if expected_action != request_action:
            continue
        if sender_nation in _action_targets(action):
            response = verdict
            matched = True
    return matched, response


def scripted_event_response_preview(context, nation, sender, action, agreement=None):
    """Predict a scripted response without mutating state or consuming RNG."""
    response, _reason = scripted_event_response_forecast(context, nation, sender, action, agreement)
    return response


def scripted_event_response_forecast(context, nation, sender, action, agreement=None):
    """Return the scripted response and the rule that determined it.

    Pass the `agreement` of a trade whose terms are known, for conditions that read them.
    """
    responses = ai_prompts.AI_FALLBACK_RESPONSES
    if (action == "TRADE" and nation not in session_for(context).active_players
            and queries.are_at_war(nation, sender, world_for(context).nation_data)
            and not ai_opinion.naive_verdict(world_for(context).scenario_settings)):
        return "NO", responses["TRADE_AT_WAR"]
    response = process_scripted_events(context, preview_request=(nation, sender, action), preview_agreement=agreement)
    # An accepting event cannot break a global rule that binds scripted events.
    if response in ("YES", "MAYBE"):
        choice = global_rules.Choice(global_rules.is_ai_controlled(context, nation), accepting=True, scripted=True)
        reason = global_rules.forbidden_reason(context, sender, nation, action, choices=(choice,))
        if reason:
            return "NO", reason
    return response, responses["SCRIPTED_RESPONSE_REASON"] if response in ("YES", "NO") else ""


async def write_event_messages(context):
    """Writes this turn's scripted request messages that are marked "AI generate".

    process_scripted_events queues them, because it must stay synchronous: the
    AI and the UI also run it to forecast scripted answers. One batch then
    writes them, with the same Force Skip and threads as the other model
    phases. A request the model does not answer keeps its event's own message.
    """
    world_state = world_for(context)
    session_state = session_for(context)
    requests, session_state.scripted_messages = session_state.scripted_messages, []
    mode = ai_handler.get_ai_mode()
    immersion = ai_handler.get_ai_immersion_level()

    # Only the requests that will ask the model join the batch, as in the
    # proposal-response phase. generate_proactive_text applies the same rule.
    def needs_model(job):
        is_ai_to_ai = (job["nation"] not in job["human_players"]
                       and job["target"] not in job["human_players"])
        return not ai_evaluation._use_canned_reply(mode, immersion, is_ai_to_ai, has_custom_msg=False)

    jobs = [job for job in requests if needs_model(job)]
    if not jobs:
        return
    turn_id = ai_handler.CURRENT_TURN_ID
    current_date = world_state.time_manager.get_date_string()

    def call(job):
        return ai_handler.generate_proactive_text(
            world_state.nation_data, job["active_nations"], job["nation"], job["target"],
            ai_prompts.get_proactive_action_context(job["action"], job["target"]),
            job["human_players"], turn_id, current_date=current_date)

    def record(job, text):
        if text:
            job["request"]["message"] = text

    outcome = await ai_llm_runner.run_llm_batch(
        jobs, call, record, lambda job: None,
        should_abort=lambda: session_state.force_skip_llm,
        max_workers=queries.get_ai_threads(),
        phase="Writing event messages",
        describe=lambda job: queries.get_country_display_name(job["nation"], world_state.nation_data))
    ai_llm_runner.report_unserved(context, outcome, "Writing event messages",
                                  fallback="sent their event's own message")


def _event_can_fire(event, index, fired_events, nation, human_players):
    if index in fired_events and event.get("fire_once", True):
        return False
    trigger = event.get("trigger_type", "AI Only")
    if trigger == "AI Only" and nation in human_players:
        return False
    if trigger == "Player Only" and nation not in human_players:
        return False
    return bool(event.get("conditions", []))


def has_events(world, nation):
    """Whether any scenario event or mod event can run for this country."""
    return (bool(world.nation_data[nation].get("scripted_events"))
            or any(event.get("country", "") in ("", nation) for _mod, _id, event in mod_changes.events()))


def _country_events(world, nation, data, preview):
    """(event, its key, the list of keys that fired, mod ID or None) for one country.

    A scenario event's key is its position in the country's list. A mod event has one list for all countries,
    and its key is the country.
    """
    events = data.get("scripted_events", [])
    if events:
        fired = data.get("fired_scripted_events", []) if preview else data.setdefault("fired_scripted_events", [])
        for index, event in enumerate(events):
            yield event, index, fired, None
    for mod_id, event_id, event in tuple(mod_changes.events()):
        if event.get("country", "") in ("", nation):
            fired = (world.fired_mod_events.get(mod_id, {}).get(event_id, []) if preview
                     else world.fired_mod_events.setdefault(mod_id, {}).setdefault(event_id, []))
            yield event, nation, fired, mod_id


def _run_actions(run, nation, data, event):
    pending = data.setdefault("pending_diplomacy", {})
    for act in event.get("actions", []):
        definition = ACTIONS.get(act.get("type"))
        if isinstance(definition, scenario_options.Rule):
            _run_shared_action(run, nation, definition, act.get("rule_parameters"))
        elif definition is not None:
            definition.run(run, nation, data, pending, act)


def process_scripted_events(context, preview_request=None, preview_agreement=None):
    """Run the scripted events of the scenario and of the active mods.

    With preview_request, change nothing and return "YES", "NO", "MAYBE", or None for the answer that the events give.
    """
    world_state = world_for(context)
    session_state = session_for(context)
    if not queries.get_scenario_flag("use_scripted_events", c.DEFAULT_USE_SCRIPTED_EVENTS, world_state.scenario_settings):
        return None

    run = EventRun(context, world_state, set(queries.get_living_nations(world_state.map_data)),
                   session_state.active_players, queries.get_total_turns(world_state.time_manager), preview_request, preview_agreement)
    preview = preview_request is not None
    if not preview:
        # Requests left by a turn that failed before its messages were written.
        session_state.scripted_messages = []
    preview_response = None
    preview_unknown = False
    failed_mods = set()

    for nation in run.active_nations:
        if preview and nation != preview_request[0]:
            continue
        data = world_state.nation_data.get(nation, {})
        for event, key, fired, mod_id in _country_events(world_state, nation, data, preview):
            try:
                if mod_id in failed_mods or not _event_can_fire(event, key, fired, nation, run.human_players):
                    continue
                met = _conditions_met(run, nation, event["conditions"])
                if preview:
                    matched, response = _scripted_event_response(
                        event.get("actions", []), preview_request[1], preview_request[2])
                    if matched and met is None:
                        preview_response = None
                        preview_unknown = True
                    elif matched and met:
                        preview_response = response
                        preview_unknown = False
                elif met:
                    _run_actions(run, nation, data, event)
                    if event.get("fire_once", True) and key not in fired:
                        fired.append(key)
            except Exception as error:
                if mod_id is None:
                    raise
                # Mod boundary: a mod's file can hold any values. The turn continues without that mod's events.
                failed_mods.add(mod_id)
                mod_changes.drop_events(mod_id)
                modding.fail(mod_id, error)

    if preview:
        if preview_unknown:
            return "MAYBE"
        if preview_response == diplomacy_messages.RESPONSE_ACCEPT:
            return "YES"
        if preview_response == diplomacy_messages.RESPONSE_REJECT:
            return "NO"
    return None
