"""Diplomatic actions that two countries send to each other in the same turn."""

from data.state_access import world_for
from map_logic.ai import ai_prompts
from data import queries
from map_logic.diplomacy import diplomacy_lifecycle as lifecycle
from map_logic.diplomacy.diplomacy_events import log_global_event
from map_logic.diplomacy import deal as deal_mod, global_rules, peace_scope, treaty_effects, war_calls
from map_logic.diplomacy.diplomacy_messages import (
    send_message,
    forward_message,
    get_response,
    clear_response,
    send_system_notice,
    SHARED_OUTCOME_ACTION,
)
from map_logic.diplomacy.faction_actions import finalize_faction_join
from map_logic.diplomacy.action_definitions import WAR_CANCELLED_ACTIONS, action_offer_name


def _resolve_cross_action(context, country_a, country_b, a_data, b_data, msg_key):
    """Helper to cleanly resolve contradictory simultaneous requests and strip them from the queue."""
    msg = ai_prompts.AI_FALLBACK_RESPONSES[msg_key]
    send_system_notice(context, country_a, country_b, msg, SHARED_OUTCOME_ACTION)
    if a_data and country_b in a_data: lifecycle.remove_request(a_data, country_b)
    if b_data and country_a in b_data: lifecycle.remove_request(b_data, country_a)


def _crossing_forbidden(context, sender, target, action, sender_info, target_info):
    """Check both choices before settling crossed proposals."""
    choices = tuple(global_rules.Choice(global_rules.is_ai_controlled(context, country),
                                        scripted=info.get("scripted", False))
                    for country, info in ((sender, sender_info), (target, target_info)))
    if treaty_effects.faction_truce_refusal(context, action, sender, target, choices):
        return True
    return bool(global_rules.forbidden_reason(context, sender, target, action, choices=choices))


def _war_cancels_response(context, declarer, victim):
    """A declaration of war voids any answer the victim had queued for the declarer."""
    world_state = world_for(context)
    resp = get_response(world_state.nation_data, victim, declarer)
    if not resp or resp.get("action") not in WAR_CANCELLED_ACTIONS:
        return
    action_name = action_offer_name(resp["action"])
    msg = ai_prompts.AI_FALLBACK_RESPONSES["CROSS_WAR_DECLARATION"].format(action=action_name)
    send_message(context, declarer, victim, msg, "DIPLOMACY")
    clear_response(world_state.nation_data, victim, declarer)


def _pending_clash_pairs(nation_data):
    """Pairs with an action, in the original country-pair resolution order.

    Include one-way declarations: a war can cancel a response even if the
    recipient has no pending proposal. Dormant countries and delayed/legacy
    entries cannot clash this turn. Effects below can remove other proposals,
    so only snapshot the pairs and re-read each action when its pair is reached.
    """
    positions = {country: index for index, country in enumerate(nation_data)}
    pairs = set()
    for sender, data in nation_data.items():
        for target, info in data.get("pending_diplomacy", {}).items():
            if (target == sender or target not in positions
                    or info.get("turns", 0) != 0):
                continue
            pairs.add(tuple(sorted((positions[sender], positions[target]))))
    countries = list(nation_data)
    return [(countries[left], countries[right]) for left, right in sorted(pairs)]


def resolve_simultaneous_clashes(context):
    """Settles every pair of countries that queued contradictory actions against
    each other this turn (e.g. both requesting to join each other's faction,
    or one declaring war while the other proposed something a war voids)."""
    world_state = world_for(context)
    for country_a, country_b in _pending_clash_pairs(world_state.nation_data):

        a_data = world_state.nation_data[country_a].get("pending_diplomacy", {})
        b_data = world_state.nation_data[country_b].get("pending_diplomacy", {})

        a_info = a_data.get(country_b)
        b_info = b_data.get(country_a)

        # A declaration of war also voids whatever answer the other side had
        # queued for us. Responses live outside pending_diplomacy now, so they
        # need checking even when only one side has a pending action.
        if a_info is not None and a_info.get("turns", 0) == 0 and a_info.get("action") == "WAR_DECLARATION":
            _war_cancels_response(context, country_a, country_b)
        if b_info is not None and b_info.get("turns", 0) == 0 and b_info.get("action") == "WAR_DECLARATION":
            _war_cancels_response(context, country_b, country_a)

        if a_info is not None and a_info.get("turns", 0) == 0 and \
           b_info is not None and b_info.get("turns", 0) == 0:

            a_action = a_info.get("action")
            b_action = b_info.get("action")

            # These crossings settle here, before Pass 1 checks availability. A crossing
            # that a global rule forbids is left alone. Pass 1 then drops each request that
            # the rule forbids its sender, and the normal answer process handles the rest.
            if (a_action == "JOIN_FACTION_REQ" and b_action == "FACTION_INVITE"
                    and queries.can_invite_to_faction(country_b, world_state.nation_data)
                    and not _crossing_forbidden(context, country_a, country_b, a_action, a_info, b_info)):
                if finalize_faction_join(world_state.map_data, world_state.nation_data, country_b, country_a):
                    log_global_event(world_state.nation_data, f"{country_a} and {country_b} have united their factions!")
                    _resolve_cross_action(context, country_a, country_b, a_data, b_data, "CROSS_FACTION_JOIN")

            elif (b_action == "JOIN_FACTION_REQ" and a_action == "FACTION_INVITE"
                  and queries.can_invite_to_faction(country_a, world_state.nation_data)
                  and not _crossing_forbidden(context, country_b, country_a, b_action, b_info, a_info)):
                if finalize_faction_join(world_state.map_data, world_state.nation_data, country_a, country_b):
                    log_global_event(world_state.nation_data, f"{country_a} and {country_b} have united their factions!")
                    _resolve_cross_action(context, country_a, country_b, a_data, b_data, "CROSS_FACTION_JOIN")

            elif a_action == "WAR_DECLARATION" and b_action in WAR_CANCELLED_ACTIONS:
                action_name = action_offer_name(b_action)
                msg = ai_prompts.AI_FALLBACK_RESPONSES["CROSS_WAR_DECLARATION"].format(action=action_name)
                send_message(context, country_a, country_b, msg, "DIPLOMACY")
                lifecycle.remove_request(b_data, country_a)

            elif b_action == "WAR_DECLARATION" and a_action in WAR_CANCELLED_ACTIONS:
                action_name = action_offer_name(a_action)
                msg = ai_prompts.AI_FALLBACK_RESPONSES["CROSS_WAR_DECLARATION"].format(action=action_name)
                send_message(context, country_b, country_a, msg, "DIPLOMACY")
                lifecycle.remove_request(a_data, country_b)

            elif (a_action == b_action == peace_scope.PEACE_ACTION
                  and all(deal_mod.is_white_peace(peace_scope.recorded_offer(*offer, world_state.nation_data))
                          for offer in ((country_a, country_b, a_info), (country_b, country_a, b_info)))
                  and not peace_scope.offer_block_reason(country_a, country_b, world_state.nation_data)
                  and not _crossing_forbidden(context, country_a, country_b, a_action, a_info, b_info)):
                # Separate peace must show the departure before either side accepts.
                if not peace_scope.departing_member(country_a, country_b, world_state.nation_data):
                    outcome = treaty_effects.apply_treaty_effect(context, peace_scope.PEACE_ACTION, country_a, country_b)
                    if outcome.status in ("applied", "awaiting_ratification"):
                        _resolve_cross_action(context, country_a, country_b, a_data, b_data, "CROSS_WHITE_PEACE")

            elif {a_action, b_action} == set(war_calls.WAR_REQUESTS):
                if a_action == war_calls.CALL_TO_ARMS:
                    fighter, joiner, calling, joining = country_a, country_b, a_info, b_info
                else:
                    fighter, joiner, calling, joining = country_b, country_a, b_info, a_info
                if (_crossing_forbidden(context, fighter, joiner, war_calls.CALL_TO_ARMS, calling, joining)
                        or _crossing_forbidden(context, joiner, fighter, war_calls.JOIN_WARS, joining, calling)):
                    continue
                outcome = treaty_effects.apply_treaty_effect(
                    context, war_calls.JOIN_WARS, joiner, fighter,
                    scripted=calling.get("scripted", False), proposer_scripted=joining.get("scripted", False))
                if outcome.status == "applied":
                    _resolve_cross_action(context, country_a, country_b, a_data, b_data, "CROSS_CALL_TO_ARMS")


def forward_war_declaration_to_masters(context, declared_country, declarer,
                                       declaration_message):
    """Pass a declaration up the entire puppet chain before war state changes.

    The direct recipient gets the normal declaration first. Each master then
    receives an authenticated forward of that exact record, so an AI or player
    can distinguish the original declaration from a report supplied by its
    subject. Walking the chain also covers nested puppets without requiring a
    second event pass.
    """
    world_state = world_for(context)
    current_country = declared_country
    current_message = declaration_message
    visited = set()

    while isinstance(current_message, dict):
        master = world_state.nation_data.get(current_country, {}).get("master", "")
        if not master or master in visited or master == declarer:
            return
        visited.add(master)

        forwarded = forward_message(
            context, current_country, master, current_message,
            source_owner=declared_country)
        if forwarded is None:
            return
        current_country = master
        current_message = forwarded
