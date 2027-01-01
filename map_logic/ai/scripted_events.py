"""Evaluate and perform scenario scripted events.

map_logic/scenario_options.py owns the rules that focus trees also have. This module adds the rules
that need the event pass, and its CONDITIONS and ACTIONS hold every rule of the event editor.
"""

from dataclasses import dataclass
import random

from data import queries
from data.number_utils import count_label
from data.session_state import WRITING_EVENT_MESSAGES
from data.state_access import world_for, session_for
from map_logic import scenario_options, scenario_rules
from map_logic.ai import ai_evaluation, ai_foreign_support, ai_handler, ai_llm_runner, ai_opinion, ai_prompts, ai_settings
from map_logic.diplomacy import diplomacy_lifecycle as lifecycle
from map_logic.diplomacy import deal as deal_mod
from map_logic.diplomacy import diplomacy_messages, global_rules, volunteers
from map_logic.diplomacy.diplomacy_processor import action_is_legal
from map_logic.diplomacy.proposal_sending import withdraw_offer as _withdraw_offer
from map_logic.diplomacy.action_definitions import BILATERAL_ACTIONS, authored_war_target


@dataclass(frozen=True)
class EventRun:
    """State shared by every condition and action in one pass over the scripted events."""
    context: object
    world: object
    active_countries: set
    human_players: list
    preview_request: tuple | None
    # The terms of a previewed trade. None when the caller does not know them yet.
    preview_agreement: dict | None = None


@dataclass(frozen=True)
class EventRule(scenario_options.Rule):
    """A rule that reads the event pass. Its apply takes the EventRun and every option as stored."""


# --- Conditions ------------------------------------------------------------------------------

def _random_chance(run, _country, percent):
    # A preview must not consume random numbers, so its result is unknown.
    return None if run.preview_request is not None else random.random() * 100 < percent


def _received_action(run, event_country, country, proposal):
    if run.preview_request is not None and country == run.preview_request[1]:
        return proposal == run.preview_request[2]
    pending_action, pending_turns = queries.get_diplomatic_status(country, event_country, run.world.nation_data)
    return pending_action == proposal and pending_turns > 0


def _received_land_request(run, event_country, country, provinces, become_puppet=False):
    """Whether this country's trade offer asks for these terms and nothing else."""
    if run.preview_request is not None and country == run.preview_request[1]:
        if run.preview_request[2] != "TRADE":
            return False
        if run.preview_agreement is None:
            return None
        agreement = run.preview_agreement
    else:
        pending_action, pending_turns = queries.get_diplomatic_status(country, event_country, run.world.nation_data)
        if pending_action != "TRADE" or pending_turns <= 0:
            return False
        request = diplomacy_messages.get_pending(run.world.nation_data, country, event_country)
        agreement = deal_mod.read_terms(request.get("parameters"), country, event_country, deal_mod.KIND_TRADE)
    return deal_mod.gives_only_provinces(agreement, event_country, provinces, becomes_puppet=become_puppet)


def _volunteer_rule(label, count, help_text):
    """A condition that compares a count of volunteer divisions. `count` takes (context, country)."""
    return EventRule(label, ("operator", "amount", "maximum"), f"{label} {{operator}} {{amount}}",
                     lambda run, event_country, operator, amount, maximum=None:
                         scenario_rules.compare_values(count(run.context, event_country), operator, amount, maximum),
                     optional_fields=("maximum",), help_text=help_text)


CONDITIONS = {
    **scenario_options.CONDITIONS,
    "received_action": EventRule("Received Action", ("country", "proposal"), "{country} sent: {proposal}", _received_action,
                                 help_text="Checks whether the country's diplomatic action waits for an answer."),
    "received_land_request": EventRule("Received Land Request", ("country", "provinces", "become_puppet"),
                                       "{country} asks for only {provinces} ({become_puppet})", _received_land_request,
                                       optional_fields=("become_puppet",)),
    "player_controlled": EventRule("Is Player Controlled", ("country",), "{country} is controlled by a player",
                                   lambda run, event_country, country=None: (country or event_country) in run.human_players,
                                   optional_fields=("country",), living_fields=("country",),
                                   reversed_description="{country} is controlled by the AI"),
    # Volunteers that are offered, travelling, or deployed use capacity.
    "volunteers_sent": _volunteer_rule("Volunteer Divisions Sent", volunteers.committed_count,
                                       "Counts this country's volunteer divisions that are offered, travelling, or deployed."),
    "volunteer_capacity": _volunteer_rule("Volunteer Capacity Remaining", volunteers.remaining_capacity,
                                          "Counts the volunteer divisions that this country can still send."),
    "random_chance": EventRule("Random Chance", ("percent",), "{percent}% chance", _random_chance,
                               help_text="Passes at random. The event makes a new draw each turn."),
    "always": EventRule("Always", (), "Always", lambda _run, _country: True, reversed_description="Never"),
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


def _conditions_met(run, country, conditions):
    """Evaluate every condition. Do not stop early: each Random Chance condition must draw its number."""
    met = False
    for index, condition in enumerate(conditions):
        rule = CONDITIONS.get(condition.get("kind"))
        parameters = scenario_options.entry_parameters(condition)
        try:
            if rule is None:
                raise ValueError("Unknown condition.")
            scenario_options.validate_parameters(rule, parameters)
        except ValueError:
            result = False
        else:
            result = scenario_options.condition_met(run if isinstance(rule, EventRule) else run.world, country, rule, parameters,
                                                    negate=condition.get("negate", False), living=run.active_countries)
        met = result if index == 0 else _chain_condition_result(met, result, condition.get("chain", "AND"))
    return met


# --- Actions ---------------------------------------------------------------------------------

def _answer_proposal(run, event_country, country, accept, proposal=None, message=""):
    """Answer the waiting proposal of a country. Without `proposal`, answer every type."""
    nation_data = run.world.nation_data
    pending_action, pending_turns = queries.get_diplomatic_status(country, event_country, nation_data)
    if pending_turns > 0 and _answers(proposal, pending_action):
        request = diplomacy_messages.get_pending(nation_data, country, event_country)
        verdict = diplomacy_messages.RESPONSE_ACCEPT if accept else diplomacy_messages.RESPONSE_REJECT
        # Global rules read the scripted mark when the answer is settled.
        diplomacy_messages.set_response(nation_data, event_country, country, verdict, pending_action,
                                        message=message, parameters=request.get("parameters"), scripted=True)
    return ""


def _answers(proposal, request_action):
    return request_action in BILATERAL_ACTIONS if proposal is None else request_action == proposal


def _offer_volunteers(run, event_country, country, quantity, up_to_capacity=False):
    # Scripted events cannot open the player's unit picker. Instead, reserve the
    # requested number of eligible divisions, in the order that the AI prefers. This
    # creates the same reversible offer and travel state as the normal picker.
    nation_data = run.world.nation_data
    if country in nation_data[event_country].get("pending_diplomacy", {}):
        return "Another action for this country is waiting."
    if up_to_capacity:
        quantity = min(quantity, volunteers.remaining_capacity(run.context, event_country))
    fit, others = ai_foreign_support.rank_volunteers(run.context, event_country, country)
    chosen = (fit + others)[:quantity]
    details, error = volunteers.create_offer(run.context, event_country, country, chosen, scripted=True)
    if error:
        return error
    lifecycle.put_request(nation_data, event_country, country, action=volunteers.ACTION, turns=0, timer=0,
                          message=f"We offer {count_label(details['count'], 'volunteer division')}.", parameters=details)
    return ""


def _offer_land(run, event_country, country, provinces):
    return _send_land_deal(run, event_country, country, provinces, event_country, country)


def _request_land(run, event_country, country, provinces, become_puppet=False):
    puppet = [deal_mod.puppet_clause(event_country, country)] if become_puppet else []
    return _send_land_deal(run, event_country, country, provinces, country, event_country, puppet)


def _send_land_deal(run, event_country, target, provinces, giver, receiver, other_terms=()):
    # Name only the land that the giver still owns.
    world = run.world
    ids = [province for province in provinces if world.id_to_province.get(province, {}).get("owner") == giver]
    agreement = deal_mod.new(deal_mod.KIND_TRADE, [event_country], [target], [deal_mod.tiles_clause(giver, receiver, ids), *other_terms])
    pending = world.nation_data[event_country].get("pending_diplomacy", {})
    problems = (deal_mod.validate(agreement, world.map_data, world.nation_data)
                + deal_mod.promised_elsewhere(agreement, target, pending, world.nation_data))
    return " ".join(problems) if problems else _send_request(run, event_country, "TRADE", target, parameters=agreement)


def _send_message(run, event_country, country, message, ai_message=False):
    return _send_request(run, event_country, f"MSG:{message}", country, message, ai_message)


def _send_request(run, event_country, request, country, message="", ai_message=False, parameters=None):
    nation_data = run.world.nation_data
    if request == "WAR_DECLARATION":
        country = authored_war_target(event_country, country, nation_data)
    # An offer with its own terms replaces an offer of the same type, unless that is
    # an earlier event's offer that still waits for its answer.
    existing = nation_data[event_country].get("pending_diplomacy", {}).get(country, {})
    replaces = existing.get("action") == request
    if replaces and (parameters is None or (existing.get("turns", 0) > 0 and existing.get("scripted"))):
        return ""
    # Scripted events bypass the player UI, so they must ask the shared diplomacy
    # guard before entering pending_diplomacy. This keeps an authored event from
    # starting an illegal war, faction change, or diplomatic request merely
    # because the board changed since it was made.
    legal, reason = action_is_legal(run.context, event_country, country, request, scripted=True)
    if not legal:
        return reason
    if replaces:
        _withdraw_offer(run.context, event_country, country, request, existing)
    # Global rules read the scripted mark again when the request is sent.
    lifecycle.put_request(nation_data, event_country, country, **{
        "action": request,
        "turns": 0,
        "timer": 0,
        "message": message,
        "scripted": True,
        **({"parameters": parameters} if parameters is not None else {}),
    })
    if ai_message:
        # The model writes the message right after this pass (see
        # write_event_messages). Until then, and if it does not answer, the
        # request keeps the event's own wording.
        entry = nation_data[event_country]["pending_diplomacy"][country]
        entry["message"] = message or "We have sent a diplomatic missive."
        session_for(run.context).scripted_messages.append({
            "nation": event_country, "target": country, "action": request, "request": entry,
            "active_nations": run.active_countries, "human_players": run.human_players})
    return ""


ACTIONS = {
    **scenario_options.REWARDS,
    # A focus delivers its action at once. An event queues it with the country's other actions of the turn.
    "draft_diplomacy": EventRule("Take Diplomatic Action", ("request", "country", "message", "ai_message"), "{request} ({country})", _send_request,
                                 optional_fields=("ai_message",),
                                 help_text="A war against an Integrated puppet goes to its master. "
                                           "If the AI cannot write the message, the event's own message goes out."),
    "answer_proposal": EventRule("Answer Proposal", ("country", "proposal", "accept", "message"), "{accept}: {proposal} ({country})",
                                 _answer_proposal, optional_fields=("proposal", "message"),
                                 help_text="Answers a proposal that waits for this country's answer."),
    "send_message": EventRule("Send Message", ("country", "message", "ai_message"), "Tell {country}: {message}", _send_message,
                              optional_fields=("ai_message",)),
    "offer_land": EventRule("Offer Land", ("country", "provinces"), "Offer {provinces} to {country}", _offer_land,
                            help_text="Offers provinces in a trade deal. The country can accept or reject it."),
    "request_land": EventRule("Request Land", ("country", "provinces", "become_puppet"), "Ask {country} for {provinces} ({become_puppet})",
                              _request_land, optional_fields=("become_puppet",),
                              help_text="Asks for provinces in a trade deal. The country can accept or reject it."),
    "offer_volunteers": EventRule("Offer Volunteer Divisions", ("country", "quantity", "up_to_capacity"),
                                  "Offer {quantity} volunteer divisions to {country}", _offer_volunteers, optional_fields=("up_to_capacity",),
                                  help_text="Offers land divisions that are available. The country must accept them."),
}


def _run_action(run, country, action):
    rule = ACTIONS.get(action.get("kind"))
    if rule is None:
        return
    parameters = scenario_options.entry_parameters(action)
    try:
        scenario_options.validate_parameters(rule, parameters)
    except ValueError as error:
        print(f"[SCRIPTED EVENT] Skipping {rule.label} for {country}: {error}")
        return
    if isinstance(rule, EventRule):
        reason = rule.apply(run, country, **parameters)
        failures = [(parameters, reason)] if reason else []
    else:
        failures = scenario_options.reward_failures(run.context, country, rule, parameters)
    for target, reason in failures:
        print(f"[SCRIPTED EVENT] Skipping {scenario_options.describe_parameters(run.world, rule, target)} for {country}: {reason}")


CHAIN_OPS = ["AND", "OR", "XOR", "NOR", "NAND"]


# --- Event processing ------------------------------------------------------------------------

def _scripted_event_response(actions, sender_country, request_action):
    """Return whether an action answers this hypothetical request, and the last answer."""
    answers = [action.get("accept") for action in actions if action.get("kind") == "answer_proposal"
               and action.get("country") == sender_country and _answers(action.get("proposal"), request_action)]
    return bool(answers), answers[-1] if answers else None


def scripted_event_response_preview(context, country, sender, action, agreement=None):
    """Predict a scripted response without mutating state or consuming RNG."""
    response, _reason = scripted_event_response_forecast(context, country, sender, action, agreement)
    return response


def scripted_event_response_forecast(context, country, sender, action, agreement=None):
    """Return the scripted response and the rule that determined it.

    Pass the `agreement` of a trade whose terms are known, for conditions that read them.
    """
    responses = ai_prompts.AI_FALLBACK_RESPONSES
    if (action == "TRADE" and country not in session_for(context).active_players
            and queries.are_at_war(country, sender, world_for(context).nation_data)
            and not ai_opinion.naive_verdict(world_for(context).scenario_settings)):
        return "NO", responses["TRADE_AT_WAR"]
    response = process_scripted_events(context, preview_request=(country, sender, action), preview_agreement=agreement)
    # An accepting event cannot break a global rule that binds scripted events.
    if response in ("YES", "MAYBE"):
        choice = global_rules.Choice(global_rules.is_ai_controlled(context, country), accepting=True, scripted=True)
        reason = global_rules.forbidden_reason(context, sender, country, action, choices=(choice,))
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
    mode = ai_settings.get_ai_mode()
    immersion = ai_settings.get_ai_immersion_level()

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
        phase=WRITING_EVENT_MESSAGES,
        describe=lambda job: queries.get_country_display_name(job["nation"], world_state.nation_data))
    ai_llm_runner.report_unserved(context, outcome, WRITING_EVENT_MESSAGES,
                                  fallback="sent their event's own message")


def _event_can_fire(event, index, fired_events, country, human_players):
    if index in fired_events and event.get("fire_once", True):
        return False
    trigger = event.get("trigger_type", "AI Only")
    if trigger == "AI Only" and country in human_players:
        return False
    if trigger == "Player Only" and country not in human_players:
        return False
    return bool(event.get("conditions", []))


def process_scripted_events(context, preview_request=None, preview_agreement=None):
    """Processes scenario-specific scripted events for AI countries."""
    world_state = world_for(context)
    session_state = session_for(context)
    if not queries.get_scenario_flag("use_scripted_events", world_state.scenario_settings):
        return None

    run = EventRun(context, world_state, set(queries.get_living_countries(world_state.map_data)),
                   session_state.active_players, preview_request, preview_agreement)
    if preview_request is None:
        # Requests left by a turn that failed before its messages were written.
        session_state.scripted_messages = []
    preview_response = None
    preview_unknown = False

    for country in run.active_countries:
        if preview_request is not None and country != preview_request[0]:
            continue
        data = world_state.nation_data.get(country, {})
        events = data.get("scripted_events", [])
        if not events:
            continue
        fired_events = (data.get("fired_scripted_events", [])
                        if preview_request is not None
                        else data.setdefault("fired_scripted_events", []))

        for index, event in enumerate(events):
            if not _event_can_fire(event, index, fired_events, country, run.human_players):
                continue
            met = _conditions_met(run, country, event["conditions"])

            if preview_request is not None:
                matched, response = _scripted_event_response(
                    event.get("actions", []), preview_request[1], preview_request[2])
                if matched and met is None:
                    preview_response = None
                    preview_unknown = True
                elif matched and met:
                    preview_response = response
                    preview_unknown = False
                continue

            if met:
                data.setdefault("pending_diplomacy", {})
                for action in event.get("actions", []):
                    _run_action(run, country, action)
                if event.get("fire_once", True) and index not in fired_events:
                    fired_events.append(index)

    if preview_request is not None:
        if preview_unknown:
            return "MAYBE"
        if preview_response is not None:
            return "YES" if preview_response else "NO"
    return None
