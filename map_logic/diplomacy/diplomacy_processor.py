from dataclasses import dataclass
from data.session_state import ANSWERING_PROPOSALS, REWRITING_REPLIES
from data.state_access import world_for, session_for
from map_logic.ai import ai_evaluation, ai_letters, ai_llm_runner, ai_prompts
import data.constants as c
from data import queries
from map_logic.diplomacy import diplomacy_lifecycle as lifecycle

# Import from our newly created submodules
from map_logic.diplomacy.diplomacy_events import log_global_event
from map_logic.diplomacy import (
    faction_actions, faction_leadership, global_rules, guarantees, military_attaches, peace_scope, puppet_actions, ratification, restrictions, treaty_effects, volunteers, war_actions, war_calls
)
from map_logic.diplomacy.diplomacy_messages import (
    ALREADY_PENDING,
    get_pending, get_pending_action, send_message, send_treaty_message, forward_message,
    get_response, get_response_map, set_response, clear_response, RESPONSE_ACCEPT,
    FORWARD_ACTION, has_queued_forward, cancel_queued_forward, automatic_decline_text,
    send_game_notice, send_system_notice, RELEASE_FAILED_ACTION, RELEASE_LOST_TERRITORY_ACTION, SHARED_OUTCOME_ACTION
)
from map_logic.diplomacy.war_actions import finalize_war
from map_logic.diplomacy.puppet_actions import finalize_annexation, finalize_release, finalize_take_puppets
from map_logic.diplomacy.faction_actions import (
    finalize_disband_faction,
    finalize_faction_join,
    finalize_faction_leave,
    finalize_faction_kick,
    why_an_ai_may_not_leave,
)

from map_logic.diplomacy.action_definitions import BILATERAL_ACTIONS, LITE_RESPONSE_KEYS, REFUSAL_RESPONSE_KEYS, UNILATERAL_ACTIONS, WAR_CANCELLED_ACTIONS, action_display_name, action_offer_name, availability, handlers_for
from map_logic.ai import ai_handler, ai_opinion, ai_settings, ai_world
from map_logic.diplomacy import deal as deal_mod, deal_effects
from map_logic.territory import ownership
from map_logic.diplomacy.puppet_actions import apply_puppet_release, plan_puppet_release


# A war that the model pushes for while answering a proposal is filed as a request,
# and reconsidered next turn against the ordinary rules.
AI_REQUEST_REASON_LENGTH = 120


def toggle_diplomacy_action(context, player_name, target_name, action_type, custom_msg="", timer=0, parameters=None):
    """Queues (or cancels) an OUTGOING proposal aimed at target_name.

    Answers to their proposals are a separate channel entirely -- see
    toggle_diplomatic_response -- so the two can never overwrite each other.
    """
    nation_data = context.world.nation_data
    pending = nation_data[player_name].setdefault("pending_diplomacy", {})
    current_action = get_pending_action(nation_data, player_name, target_name)

    if current_action == action_type:
        info = pending.get(target_name, {})
        if info.get("turns", 0) > 0:
            return "Cannot undo! The diplomat has already crossed their borders."

        # Nothing is escrowed until an offer is actually sent, so a cancelled
        # draft normally has none -- but a save from before that change can.
        _refund_offer_escrow(nation_data, player_name, info)

        lifecycle.remove_request(pending, target_name)
        return f"Undo {action_display_name(action_type)}"

    reason = draft_diplomacy_action(context, player_name, target_name, action_type, custom_msg, timer, parameters)
    return reason or "Message drafted. Will send at end of turn."


def draft_diplomacy_action(context, player_name, target_name, action_type, custom_msg="", timer=0, parameters=None):
    """Queue an outgoing action. Return a reason if the draft cannot be created."""
    return _submit_diplomacy_action(context, player_name, target_name, action_type, custom_msg, timer, parameters)


def send_diplomacy_action(context, sender, target, action, custom_msg="", *, allow_member_disband=False):
    """Deliver a focus reward now. Keep the normal answer window for proposals."""
    return _submit_diplomacy_action(context, sender, target, action, custom_msg, send_now=True,
                                    allow_member_disband=allow_member_disband)


def _submit_diplomacy_action(context, player_name, target_name, action_type, custom_msg, timer=0, parameters=None,
                            *, send_now=False, allow_member_disband=False):
    nation_data = world_for(context).nation_data
    pending = nation_data[player_name].get("pending_diplomacy", {})
    current_action = get_pending_action(nation_data, player_name, target_name)
    if current_action == action_type:
        return ALREADY_PENDING
    if current_action is not None:
        # NEW: Allow upgrading a drafted text message into a formal diplomatic action
        info = pending.get(target_name, {})
        is_unilateral = current_action in UNILATERAL_ACTIONS

        if info.get("action", "").startswith("MSG:") and info.get("turns", 0) == 0:
            if not custom_msg:
                # Inherit the text from the draft if the user didn't provide a new one
                custom_msg = info.get("action")[4:]
        elif is_unilateral and info.get("turns", 0) > 0:
            pass # Safe to overwrite an executed unilateral action
        else:
            # Prevents declaring war while an alliance request is pending, etc.
            return ALREADY_PENDING

    available = availability(context, player_name, target_name, action_type, phase="send" if send_now else "draft",
                             allow_member_disband=allow_member_disband)
    if not available.allowed:
        return available.reason
    promised = deal_mod.promised_elsewhere(parameters, target_name, pending, nation_data)
    if promised:
        return promised[0]
    if action_type in puppet_actions.PUPPET_ORDER_ACTIONS:
        try:
            puppet_actions.puppet_order_targets(context, player_name, target_name, action_type, parameters)
        except ValueError as error:
            return str(error)
    leadership_error = queries.faction_request_leadership_error(
        player_name, target_name, action_type, nation_data)
    if leadership_error:
        return leadership_error

    # --- THE FIX: Prevent multiple faction requests ---
    if action_type in c.FACTION_REQUEST_ACTIONS:
        if queries.get_country_faction(player_name, nation_data):
            return "Cannot do this while already in a faction!"

        for other_target, info in pending.items():
            act = info.get("action", "")
            if act in c.FACTION_REQUEST_ACTIONS and other_target != target_name:
                return "You already have a pending faction request!"
    # ------------------------------------------------

    request = {"action": action_type, "message": custom_msg}
    if parameters:
        request["parameters"] = parameters
    if (send_now and action_type in peace_scope.PEACE_ACTIONS
            and not _prepare_peace_request(nation_data, player_name, target_name, request)):
        return ai_prompts.AI_FALLBACK_RESPONSES["PEACE_TERMS_CHANGED"]
    entry = lifecycle.put_request(nation_data, player_name, target_name, request.pop("action"), timer=timer, **request)
    if send_now:
        # Focuses complete after the diplomacy passes. The next pass may
        # process replies to this delivery, but must never send it again.
        if _send_diplomatic_request(context, player_name, target_name, entry, {}):
            lifecycle.remove_request(nation_data[player_name]["pending_diplomacy"], target_name,
                                     request_id=entry["request_id"])
        else:
            lifecycle.advance_request(entry)
    return ""


def toggle_diplomatic_response(nation_data, player_name, sender_name, verdict, action, custom_msg="", parameters=None):
    """Queues (or undoes) an answer to sender_name's incoming proposal.

    Lives in nation_data[player]["diplo_responses"], never in pending_diplomacy,
    so answering someone leaves any offer we have travelling towards them intact.
    Re-queuing the same verdict clears it, which is how the Undo buttons work.
    """
    existing = get_response(nation_data, player_name, sender_name)
    verb = "Accept" if verdict == RESPONSE_ACCEPT else "Reject"
    noun = "Acceptance" if verdict == RESPONSE_ACCEPT else "Rejection"
    action_label = action_display_name(action)

    if existing.get("verdict") == verdict and existing.get("action") == action:
        # Undoing a rejection puts their offer back in play. Nothing to refund
        # here -- a trade's escrow belongs to the sender and was never touched.
        clear_response(nation_data, player_name, sender_name)
        if verdict != RESPONSE_ACCEPT and action in peace_scope.PEACE_ACTIONS:
            draft = get_pending(nation_data, player_name, sender_name)
            incoming = get_pending(nation_data, sender_name, player_name)
            if (draft.get("action") in peace_scope.PEACE_ACTIONS and draft.get("turns", 0) == 0
                    and lifecycle.response_matches_request(existing, incoming)):
                treaty_effects.withdraw_peace_offer(nation_data, player_name, sender_name, draft)
        return f"Undo {verb} {action_label}"

    if verdict == RESPONSE_ACCEPT:
        reason = restrictions.faction_request_block_reason(action, sender_name, player_name, nation_data)
        if reason:
            return reason

    extra = {"message": custom_msg}
    if parameters is not None:
        extra["parameters"] = parameters
    set_response(nation_data, player_name, sender_name, verdict, action, **extra)
    return f"{noun} queued: {action_label}"


# ============================================================================ #
#                    process_diplomacy_turn PHASE HELPERS                      #
# ============================================================================ #
# process_diplomacy_turn runs a fixed sequence of phases every turn (decay,
# clash resolution, gathering/running the LLM tasks, three resolution passes,
# then the claim/puppet-release queues). Each phase used to be an unbroken
# block of the one function; they're pulled out here, in the same order they
# run, so each can be read (and the diff for a future change to just one of
# them reviewed) on its own.

def _decay_modifiers_and_truces(context):
    """Ages down temporary relation modifiers, truces, and war-duration counters."""
    world_state = world_for(context)
    for country_name, data in list(world_state.nation_data.items()):
        if not isinstance(data, dict):
            continue

        temp_mods = data.get("temp_modifiers", {})
        for target, mods in temp_mods.items():
            for mod_name in list(mods.keys()):
                entry = mods[mod_name]
                value = queries.modifier_value(entry)
                decay = queries.modifier_decay(entry)
                turns = queries.modifier_turns(entry)

                # Fade toward zero by `decay` a turn. A decay of 0 is a grudge
                # that does not soften on its own -- it ends when its `turns`
                # run out, or never.
                if value > 0:
                    value = max(0, value - decay)
                elif value < 0:
                    value = min(0, value + decay)

                if turns is not None:
                    turns -= 1

                if value == 0 or (turns is not None and turns <= 0):
                    del mods[mod_name]
                elif isinstance(entry, dict):
                    entry["value"] = value
                    entry["turns"] = turns
                else:
                    mods[mod_name] = value

        # --- AGE TREATY RESTRICTIONS (demilitarization) ---
        restrictions.tick(data)

        # --- DECAY TRUCES ---
        truces = data.get("truces", {})
        for target in list(truces.keys()):
            if truces[target] > 0:
                truces[target] -= 1
            if truces[target] <= 0:
                del truces[target]

        # --- INCREMENT WAR DURATIONS ---
        war_durs = data.setdefault("war_durations", {})

        # 1. Safely increment durations for all currently active wars
        for enemy in data.get("at_war_with", []):
            war_durs[enemy] = war_durs.get(enemy, 0) + 1

        # 2. Clean up stale tracking data for ended wars
        for enemy in list(war_durs.keys()):
            if enemy not in data.get("at_war_with", []):
                del war_durs[enemy]


def action_is_legal(context, sender, target, action_type, *, scripted=False):
    """Preserve the AI follow-up policy around shared gameplay legality."""
    result = availability(context, sender, target, action_type, scripted=scripted)
    if result.allowed and action_type == "LEAVE_FACTION":
        blocked = why_an_ai_may_not_leave(sender, world_for(context).nation_data)
        if blocked:
            return False, blocked
    return result.allowed, result.reason


def _follow_up_is_legal(context, sender, target, action_type):
    """Compatibility wrapper for AI follow-ups using the shared legality gate."""
    return action_is_legal(context, sender, target, action_type)[0] and not _ai_faction_offer_refusal(context, sender, target, action_type)


def _ai_faction_offer_refusal(context, sender, target, action):
    if action in ai_opinion.FACTION_PROPOSALS:
        return ai_opinion.faction_alignment_refusal(ai_world.for_screen(context), sender, target)
    return ""


def _flush_queued_ai_actions(context):
    """Turns each nation's queued_ai_actions (from a follow-up action or a
    multi-turn AI plan) into a fresh pending_diplomacy entry for this turn."""
    world_state = world_for(context)
    for country_name, data in world_state.nation_data.items():
        if isinstance(data, dict) and "queued_ai_actions" in data and data["queued_ai_actions"]:
            pending = data.setdefault("pending_diplomacy", {})
            for q_action in data["queued_ai_actions"]:
                target = q_action["target"]
                action_type = q_action["action"]

                # Ensure self-targeting actions target the AI itself!
                # FIX: Removed CREATE_FACTION so it properly targets the intended partner
                if action_type in ["LEAVE_FACTION", "DISBAND_FACTION"]:
                    target = country_name

                if not _follow_up_is_legal(context, country_name, target, action_type):
                    print(f"[AI GUARDRAIL] Dropping follow-up {action_type} from {country_name} to {target}.")
                    continue

                # Inject it as a fresh action for this turn, bypassing the LLM
                if target not in pending or pending[target].get("turns", 0) == 0:
                    if action_type == "JOIN_FACTION_REQ":
                        msg = "We formally request to join your faction."
                    elif action_type == "CREATE_FACTION":
                        msg = "We propose establishing a new faction together."
                    else:
                        msg = ai_prompts.AI_FALLBACK_RESPONSES["FOLLOW_UP_DECLARATION"]

                    lifecycle.put_request(world_state.nation_data, country_name, target, action_type, message=msg)
            data["queued_ai_actions"] = []


def _resolve_cross_action(context, nation_a, nation_b, a_data, b_data, msg_key):
    """Helper to cleanly resolve contradictory simultaneous requests and strip them from the queue."""
    msg = ai_prompts.AI_FALLBACK_RESPONSES[msg_key]
    send_system_notice(context, nation_a, nation_b, msg, SHARED_OUTCOME_ACTION)
    if a_data and nation_b in a_data: lifecycle.remove_request(a_data, nation_b)
    if b_data and nation_a in b_data: lifecycle.remove_request(b_data, nation_a)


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
    """Pairs with an action, in the original nation-pair resolution order.

    Include one-way declarations: a war can cancel a response even if the
    recipient has no pending proposal. Dormant nations and delayed/legacy
    entries cannot clash this turn. Effects below can remove other proposals,
    so only snapshot the pairs and re-read each action when its pair is reached.
    """
    positions = {nation: index for index, nation in enumerate(nation_data)}
    pairs = set()
    for sender, data in nation_data.items():
        for target, info in data.get("pending_diplomacy", {}).items():
            if (target == sender or target not in positions
                    or info.get("turns", 0) != 0):
                continue
            pairs.add(tuple(sorted((positions[sender], positions[target]))))
    nations = list(nation_data)
    return [(nations[left], nations[right]) for left, right in sorted(pairs)]


def _resolve_simultaneous_clashes(context):
    """Settles every pair of nations that queued contradictory actions against
    each other this turn (e.g. both requesting to join each other's faction,
    or one declaring war while the other proposed something a war voids)."""
    world_state = world_for(context)
    for nation_a, nation_b in _pending_clash_pairs(world_state.nation_data):

        a_data = world_state.nation_data[nation_a].get("pending_diplomacy", {})
        b_data = world_state.nation_data[nation_b].get("pending_diplomacy", {})

        a_info = a_data.get(nation_b)
        b_info = b_data.get(nation_a)

        # A declaration of war also voids whatever answer the other side had
        # queued for us. Responses live outside pending_diplomacy now, so they
        # need checking even when only one side has a pending action.
        if a_info is not None and a_info.get("turns", 0) == 0 and a_info.get("action") == "WAR_DECLARATION":
            _war_cancels_response(context, nation_a, nation_b)
        if b_info is not None and b_info.get("turns", 0) == 0 and b_info.get("action") == "WAR_DECLARATION":
            _war_cancels_response(context, nation_b, nation_a)

        if a_info is not None and a_info.get("turns", 0) == 0 and \
           b_info is not None and b_info.get("turns", 0) == 0:

            a_action = a_info.get("action")
            b_action = b_info.get("action")

            # These crossings settle here, before Pass 1 checks availability. A crossing
            # that a global rule forbids is left alone. Pass 1 then drops each request that
            # the rule forbids its sender, and the normal answer process handles the rest.
            if (a_action == "JOIN_FACTION_REQ" and b_action == "FACTION_INVITE"
                    and queries.can_invite_to_faction(nation_b, world_state.nation_data)
                    and not _crossing_forbidden(context, nation_a, nation_b, a_action, a_info, b_info)):
                if finalize_faction_join(world_state.map_data, world_state.nation_data, nation_b, nation_a):
                    log_global_event(world_state.nation_data, f"{nation_a} and {nation_b} have united their factions!")
                    _resolve_cross_action(context, nation_a, nation_b, a_data, b_data, "CROSS_FACTION_JOIN")

            elif (b_action == "JOIN_FACTION_REQ" and a_action == "FACTION_INVITE"
                  and queries.can_invite_to_faction(nation_a, world_state.nation_data)
                  and not _crossing_forbidden(context, nation_b, nation_a, b_action, b_info, a_info)):
                if finalize_faction_join(world_state.map_data, world_state.nation_data, nation_a, nation_b):
                    log_global_event(world_state.nation_data, f"{nation_a} and {nation_b} have united their factions!")
                    _resolve_cross_action(context, nation_a, nation_b, a_data, b_data, "CROSS_FACTION_JOIN")

            elif a_action == "WAR_DECLARATION" and b_action in WAR_CANCELLED_ACTIONS:
                action_name = action_offer_name(b_action)
                msg = ai_prompts.AI_FALLBACK_RESPONSES["CROSS_WAR_DECLARATION"].format(action=action_name)
                send_message(context, nation_a, nation_b, msg, "DIPLOMACY")
                lifecycle.remove_request(b_data, nation_a)

            elif b_action == "WAR_DECLARATION" and a_action in WAR_CANCELLED_ACTIONS:
                action_name = action_offer_name(a_action)
                msg = ai_prompts.AI_FALLBACK_RESPONSES["CROSS_WAR_DECLARATION"].format(action=action_name)
                send_message(context, nation_b, nation_a, msg, "DIPLOMACY")
                lifecycle.remove_request(a_data, nation_b)

            elif (a_action == "CEASEFIRE" and b_action == "CEASEFIRE"
                  and not peace_scope.offer_block_reason(nation_a, nation_b, world_state.nation_data)
                  and not _crossing_forbidden(context, nation_a, nation_b, a_action, a_info, b_info)):
                # Separate peace must show the departure before either side accepts.
                if not peace_scope.departing_member(nation_a, nation_b, world_state.nation_data):
                    outcome = treaty_effects.apply_treaty_effect(context, "CEASEFIRE", nation_a, nation_b)
                    if outcome.status in ("applied", "awaiting_ratification"):
                        _resolve_cross_action(context, nation_a, nation_b, a_data, b_data, "CROSS_CEASEFIRE")

            elif {a_action, b_action} == set(war_calls.WAR_REQUESTS):
                if a_action == war_calls.CALL_TO_ARMS:
                    fighter, joiner, calling, joining = nation_a, nation_b, a_info, b_info
                else:
                    fighter, joiner, calling, joining = nation_b, nation_a, b_info, a_info
                if (_crossing_forbidden(context, fighter, joiner, war_calls.CALL_TO_ARMS, calling, joining)
                        or _crossing_forbidden(context, joiner, fighter, war_calls.JOIN_WARS, joining, calling)):
                    continue
                outcome = treaty_effects.apply_treaty_effect(
                    context, war_calls.JOIN_WARS, joiner, fighter,
                    scripted=calling.get("scripted", False), proposer_scripted=joining.get("scripted", False))
                if outcome.status == "applied":
                    _resolve_cross_action(context, nation_a, nation_b, a_data, b_data, "CROSS_CALL_TO_ARMS")


def _forward_war_declaration_to_masters(context, declared_country, declarer,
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


def _gather_ai_tasks(context):
    """Collects every pending action (turn 1, not aimed at a human) that needs
    an AI reply this turn, as a flat list the LLM batch runner can chew through."""
    world_state = world_for(context)
    session_state = session_for(context)
    ai_tasks = []
    for country_name, data in list(world_state.nation_data.items()):
        if not isinstance(data, dict):
            continue

        pending = data.get("pending_diplomacy", {})
        for target, info in pending.items():
            action = info.get("action", "")
            turns = info.get("turns", 0)
            custom_msg = info.get("message", "")

            # EVERY ACTION NOW EVALUATES ON TURN 1
            if turns == 1:
                is_human_target = target in session_state.active_players
                # A self-aimed action (a leadership claim, leaving or disbanding a
                # faction) has nobody to answer it but its own sender. Asking
                # anyway is how Turkey wrote "No. Our answer is no." to itself.
                if not is_human_target and target != country_name:
                    if action in UNILATERAL_ACTIONS or action in BILATERAL_ACTIONS:
                        # `content` is what the offer *is*; `note` is what its
                        # sender said about it. Kept apart so neither can be
                        # read as the other -- see get_bilateral_receive_context.
                        ai_tasks.append({"sender": country_name, "target": target,
                                         "action": action, "content": custom_msg,
                                         "note": info.get("note", "")})
                    elif (action.startswith("MSG:")
                          and not ai_letters.answered_by_letter(context, country_name, target)):
                        ai_tasks.append({"sender": country_name, "target": target, "action": "CUSTOM_MSG", "content": action[4:]})

                # Reply as the members who received the notice at departure.
                if action in ["LEAVE_FACTION", "DISBAND_FACTION"]:
                    if "cached_members" not in info:
                        fac = queries.get_country_faction(country_name, world_state.nation_data)
                        info["cached_members"] = queries.get_faction_members(fac, world_state.nation_data) if fac else []
                    for m in info["cached_members"]:
                        if m != country_name and m not in session_state.active_players:
                            ai_tasks.append({"sender": country_name, "target": m, "action": action, "content": custom_msg})

    return ai_tasks


def _take_due_reactions(context, active_nations):
    """Reactions owed from the previous turn, without fallen countries or human recipients."""
    players = session_for(context).active_players
    return [task for task in lifecycle.take_reactions(world_for(context).nation_data)
            if task["sender"] in active_nations and task["target"] in active_nations and task["target"] not in players]


def _get_fallback_ai_result(task, nation_data=None, world=None, map_data=None,
                            scenario_settings=None):
    """The answer for a job the model never got to -- skipped, timed out, or offline.

    A proposal is answered by the rules, not agreed to. This used to return a
    flat `"accepted": True` for every bilateral action, so a batch that ran out
    of the turn's LLM budget signed every treaty on the table on its way out --
    including ones the very same rules had already refused. See
    ai_evaluation.canned_verdict_reply, which is the whole argument and the
    shared implementation; this wrapper exists because the batch runner hands
    back a task dict rather than the eight arguments that function takes.

    A unilateral action and a plain message are not proposals -- nobody is being
    asked anything, so `accepted` is meaningless for them and they keep the flat
    answer they always had.
    """

    action = task["action"]
    if action == "CUSTOM_MSG":
        key, default = "GENERIC_MESSAGE", "Message received."
    elif action in UNILATERAL_ACTIONS:
        key, default = LITE_RESPONSE_KEYS.get(action, "GENERIC_MESSAGE"), "Message received."
    else:
        return ai_evaluation.canned_verdict_reply(
            nation_data or {}, map_data or {}, task.get("target"), task.get("sender"),
            action, task.get("content", ""), world=world,
            scenario_settings=scenario_settings)

    # The task's target answers its sender, so the target is the one who speaks.
    # The line can then suit the weaker or the stronger side.
    msg = ai_prompts.resolve(key, sender=task.get("target"), target=task.get("sender"),
                             nation_data=nation_data, world=world, map_data=map_data,
                             default=default)

    return {
        "accepted": True, "message": msg, "action": "NONE", "action_target": "NONE",
        "follow_up_action": "NONE", "follow_up_target": "NONE", "opinion_change": 0
    }


async def _execute_ai_tasks(context, ai_tasks, active_nations_list):
    """Runs every gathered AI task through the LLM batch runner (or straight to
    its canned fallback) and returns the {(sender, target, action): reply} map
    Passes 1/2 read back from."""
    world_state = world_for(context)
    session_state = session_for(context)
    ai_results = {}

    if not ai_tasks:
        session_state.progress["responsive_tasks"].total = 0
        session_state.progress["responsive_tasks"].completed = 0
        return ai_results

    # Import this to safely check the mode

    human_players = session_state.active_players

    mode = ai_settings.get_ai_mode()
    immersion = ai_settings.get_ai_immersion_level()

    session_state.progress["responsive_tasks"].completed = 0
    my_turn_id = ai_handler.CURRENT_TURN_ID

    # Diplomacy resolves after the AI phases have cleared their snapshot.
    # This pass builds its own for current relations, war odds, and prices.
    verdict_world = ai_world.for_screen(context)
    scenario_settings = world_state.scenario_settings
    current_date = world_state.time_manager.get_date_string()

    def call(task):
        if task["action"] == "CUSTOM_MSG":
            return ai_handler.process_custom_message(
                world_state.nation_data, active_nations_list, task["target"], task["sender"],
                task["content"], human_players, my_turn_id, current_date=current_date,
                world=verdict_world)
        return ai_handler.evaluate_diplomatic_proposal(
            world_state.nation_data, world_state.map_data, active_nations_list, task["target"],
            task["sender"], task["action"], task.get("content", ""),
            human_players, my_turn_id, world=verdict_world,
            scenario_settings=scenario_settings, note=task.get("note", ""),
            current_date=current_date)

    def key_of(task):
        return (task["sender"], task["target"], task["action"])

    def record(task, result):
        ai_results[key_of(task)] = result

    unanswered = []

    def record_fallback(task):
        unanswered.append(task)
        ai_results[key_of(task)] = _get_fallback_ai_result(
            task, world_state.nation_data, verdict_world, world_state.map_data,
            scenario_settings)

    # One tick per task the model was actually asked about.
    #
    # This used to restate the immersion rules to decide which tasks the bar had
    # been sized for -- a fourth copy of them, and it had drifted: there was no
    # MAJOR branch at all, so the whole phase ran with the bar reading 0/0 at the
    # level the game recommends. The queue below is now the same list the bar is
    # sized from, so there is nothing left to keep in step.
    count = ai_llm_runner.make_progress_counter(context, "responsive_tasks")

    # Filtered once, up front. The three paths used to disagree about an
    # action that is neither a known proposal nor a custom message: two
    # skipped it, the Force Skip path gave it a canned acceptance.
    answerable = [t for t in ai_tasks
                  if t["action"] in UNILATERAL_ACTIONS
                  or t["action"] in BILATERAL_ACTIONS
                  or t["action"] == "CUSTOM_MSG"]

    # The player's own correspondence goes to the front. This batch is the whole
    # map's diplomacy -- 192 proposals on the 1941 scenario -- and it runs in the
    # order pending_diplomacy happens to be in, so when the budget ran out it was
    # arbitrary who got a real verdict. A human waiting on an answer to something
    # they sent should never be the one who gets a fallback because forty AI
    # trade offers happened to sort ahead of them.
    def _player_first(task):
        return 0 if (task["sender"] in human_players
                     or task["target"] in human_players) else 1

    answerable.sort(key=_player_first)

    # Only the ones that will actually ask the model are put under the model's
    # budget. At MAJOR immersion 177 of those 192 proposals are answered from
    # the rules in microseconds without a network call anywhere -- and they were
    # being abandoned by a deadline that exists to bound *model* time, so a slow
    # local llama3 answering twelve nations left a hundred and eighty proposals
    # resolved by a fallback verdict instead of the evaluation they were owed.
    #
    # This only decides which queue a task joins. Both queues run the same
    # `call`, which asks _use_canned_reply again for itself, so a task sorted
    # into the wrong one still gets exactly the answer it would have got.
    def _needs_model(task):
        is_ai_to_ai = (task["sender"] not in human_players
                       and task["target"] not in human_players)
        wrote_something = bool(task.get("content", "").strip()
                               or task.get("note", "").strip())
        return not ai_evaluation._use_canned_reply(
            mode, immersion, is_ai_to_ai, wrote_something,
            task["target"], verdict_world)

    asking = [t for t in answerable if _needs_model(t)]

    # Sized from the queue itself, so the bar counts the work the player is
    # actually waiting on rather than a separately-maintained guess at it.
    session_state.progress["responsive_tasks"].total = len(asking)
    ai_llm_runner.show_progress(session_state, "responsive_tasks")

    for task in [t for t in answerable if not _needs_model(t)]:
        record(task, await call(task))

    outcome = await ai_llm_runner.run_llm_batch(
        asking, call, record, record_fallback,
        on_progress=count,
        should_abort=lambda: session_state.force_skip_llm,
        max_workers=queries.get_ai_threads(),
        phase=ANSWERING_PROPOSALS,
        describe=lambda task: (
            f"{queries.get_country_display_name(task['target'], world_state.nation_data)} "
            f"answering {queries.get_country_display_name(task['sender'], world_state.nation_data)}"))
    ai_llm_runner.report_unserved(context, outcome, ANSWERING_PROPOSALS)

    for task in unanswered:
        ai_results[key_of(task)]["llm_diagnostic"] = _llm_reply_batch_reason(outcome)

    repairs = [(reply, reply.pop("_repair_llm_text")) for reply in ai_results.values()
               if "_repair_llm_text" in reply]
    if repairs:
        missed = []
        progress = session_state.progress["responsive_tasks"]
        progress.total += len(repairs)
        ai_llm_runner.show_progress(session_state, "responsive_tasks", REWRITING_REPLIES)
        count_repair = ai_llm_runner.make_progress_counter(context, "responsive_tasks", REWRITING_REPLIES)

        def record_repair(job, result):
            reply, _ = job
            text, reason = result
            if reason:
                reply["llm_diagnostic"] += " Rewrite failed. " + reason
            else:
                reply.update(message=text, llm=True)
                reply.pop("llm_diagnostic", None)
                count_repair()

        repair_outcome = await ai_llm_runner.run_llm_batch(
            repairs, lambda job: job[1](), record_repair, missed.append,
            should_abort=lambda: session_state.force_skip_llm or ai_handler._aborted(my_turn_id),
            max_workers=queries.get_ai_threads(), phase=REWRITING_REPLIES)
        for reply, _ in missed:
            reply["llm_diagnostic"] += " Rewrite unavailable. " + _llm_reply_batch_reason(repair_outcome)

    return ai_results


def _llm_reply_batch_reason(outcome):
    reason = outcome.reason if outcome else ""
    return {"skipped": "Model batch was skipped.",
            "budget": "Model batch reached its time limit.",
            "unaffordable": "Too little time remained to start another model request."
            }.get(reason, "Model task failed before producing a reply.")


@dataclass
class _Retaliation:
    """One reactive move an AI decided on in its reply to a message."""
    world_state: object
    country: str
    target: str
    reply: dict
    delayed_responses: list

    def queue(self, action, target, message):
        self.delayed_responses.append((self.country, target, action, 0, message))

    def worded(self, fallback_key):
        """The leader's own line for the move it just decided to make.

        Every handler had the reply in hand as reply["message"] and
        threw it away for a hardcoded constant, so a nation the model had just
        driven into a ceasefire announced it in the same words as one running
        off the canned table. A war declaration is the exception: its message
        field carries the wargoal rather than prose, which is the same exception
        PROACTIVE_PROPOSALS.queued_message already makes.
        """
        # Canned verdict lines suit only the original reply.
        own_words = self.reply.get("message") if self.reply.get("llm") else None
        if ai_prompts.usable_message_text(own_words):
            return own_words
        return ai_prompts.AI_FALLBACK_RESPONSES[fallback_key]


def _retaliate_war_declaration(move):
    # Filed as a request rather than executed. Declaring here skipped
    # every prerequisite the proactive pass enforces -- the waiting
    # period at the start of a game, the requirement to share a border,
    # the need for a wargoal at all -- and went to war with WARGOAL_NO_CB
    # on a nation the AI might not even be able to reach. Next turn's
    # candidate generation drains this and puts it through the same
    # legality and desirability checks as everything else, so a demand
    # that survives is one the nation could legitimately have made.
    nation_data = move.world_state.nation_data
    requests = nation_data[move.country].setdefault("ai_requests", [])
    requests.append({
        "action": "WAR_DECLARATION", "target": move.target,
        "reason": move.reply.get("message", "")[:AI_REQUEST_REASON_LENGTH],
        "turn": queries.get_total_turns(move.world_state.time_manager),
    })
    log_global_event(
        nation_data,
        f"RUMOR: Hawks in {move.country} are pressing for war with {move.target}.")


def _retaliate_join_wars(move):
    nation_data = move.world_state.nation_data
    if queries.are_in_same_faction(move.country, move.target, nation_data):
        move.queue("JOIN_WARS", move.target, move.worded("PROACTIVE_JOIN_WAR"))
    elif war_calls.are_pledged(move.country, move.target, nation_data):
        # A puppet is bound to its master without necessarily sharing its
        # faction, and offering to join the wars it is already being dragged
        # into is the one diplomatic move it has. It used to fall through to
        # the branch below and file a war declaration on every enemy of its
        # own overlord.
        move.queue("JOIN_WARS", move.target, move.worded("PROACTIVE_JOIN_WAR"))
    else:
        # Asking to join a non-faction-mate's war used to silently expand
        # into a declaration on every one of that nation's enemies at once.
        # Filed as requests, one per enemy, each judged on its own merits.
        requests = nation_data[move.country].setdefault("ai_requests", [])
        for enemy in queries.get_enemies(move.target, nation_data):
            requests.append({
                "action": "WAR_DECLARATION", "target": enemy,
                "reason": f"to stand with {move.target}",
                "turn": queries.get_total_turns(move.world_state.time_manager),
            })


def _retaliate_leave_faction(move):
    # Vetted like every other move in this chain, which this one alone was
    # not. See why_an_ai_may_not_leave for the rules and for
    # what an unvetted LEAVE_FACTION did to the Allies.
    blocked = why_an_ai_may_not_leave(move.country, move.world_state.nation_data)
    if blocked:
        print(f"[AI GUARDRAIL] Aborting LEAVE_FACTION: {move.country} may not leave -- {blocked}.")
    else:
        move.queue("LEAVE_FACTION", move.country, "")


def _retaliate_join_faction_request(move):
    if not queries.get_country_faction(move.country, move.world_state.nation_data):
        move.queue("JOIN_FACTION_REQ", move.target, move.worded("PROACTIVE_JOIN_FACTION"))


def _retaliate_ceasefire(move):
    nation_data = move.world_state.nation_data
    # You cannot stop a war you are not fighting. This branch had none of
    # the checks its neighbours above have, and get_valid_target falls back
    # to `default_target` -- the nation whose message is being answered --
    # so a model reply of {"action": "CEASEFIRE", "target": "NONE"} to a
    # faction-mate's call to arms queued a ceasefire offer at that
    # faction-mate, in peacetime. Accepting it ran finalize_neutral, which
    # wrote a 12-turn truce, and join_faction_wars skips a truced pair --
    # so an ally silently opted out of the bloc's wars for twelve turns.
    if not peace_scope.has_settleable_war(move.country, move.target, nation_data):
        print(f"[AI GUARDRAIL] Aborting CEASEFIRE: {move.country} is not at war with {move.target}.")
    elif not peace_scope.negotiation_role(move.country, move.target, nation_data):
        print(f"[AI GUARDRAIL] Aborting CEASEFIRE: {move.country} may not settle with {move.target}.")
    else:
        move.queue("CEASEFIRE", move.target, move.worded("PROACTIVE_PEACE_TREATY"))


def _retaliate_call_to_arms(move):
    # The one branch in this chain that checked nothing at all. Its
    # neighbours test faction, war state and negotiating rights; this queued
    # whatever the model said, so a nation in no faction and at war with
    # nobody could call the player to arms, and a puppet could call its own
    # master into wars that were the master's to begin with.
    #
    # war_calls decides which of the pair the two nations' war lists
    # actually support. A puppet asking for aid it cannot need is a puppet
    # that meant "let us join you", so that is what it sends -- with the
    # wording that goes with it, rather than "we request your aid" arriving
    # from somebody offering theirs.
    honest = war_calls.intended_action(move.country, move.target, move.world_state.nation_data)
    if honest == war_calls.CALL_TO_ARMS:
        move.queue("CALL_TO_ARMS", move.target, move.worded("PROACTIVE_CALL_TO_ARMS"))
    elif honest == war_calls.JOIN_WARS:
        print(f"[AI GUARDRAIL] Rewriting CALL_TO_ARMS from {move.country} as JOIN_WARS: "
              f"{move.target} is the one at war.")
        move.queue("JOIN_WARS", move.target, move.worded("PROACTIVE_JOIN_WAR"))
    else:
        print(f"[AI GUARDRAIL] Aborting CALL_TO_ARMS: {move.country} has no war "
              f"{move.target} could be called into.")


def _retaliate_create_faction(move):
    move.queue("CREATE_FACTION", move.target, move.worded("PROACTIVE_CREATE_FACTION"))


def _retaliate_kick_member(move):
    move.queue("KICK_FACTION_MEMBER", move.target, move.worded("FACTION_KICK_NOTICE"))


def _retaliate_disband_faction(move):
    move.queue("DISBAND_FACTION", move.country, "")


_RETALIATION_HANDLERS = handlers_for("retaliation_handler", globals())


def _process_ai_retaliation(context, active_nations_list, delayed_responses, country_name, reply_dict, default_target=None):
    """Processes reactive diplomatic actions appended by the LLM.

    New proposals it decides to send land in `delayed_responses` for
    _apply_delayed_responses to queue onto next turn, since a reply generated
    while resolving this turn can't also inject a fresh pending action into a
    dict Pass 2 is still iterating.
    """
    world_state = world_for(context)
    ai_action = reply_dict.get("action", "NONE")
    follow_up = reply_dict.get("follow_up_action", "NONE")
    raw_act_target = reply_dict.get("action_target", "NONE")
    raw_f_up_target = reply_dict.get("follow_up_target", "NONE")

    def get_valid_target(raw_target):
        if not raw_target or raw_target == "NONE": return default_target if default_target else "NONE"
        clean_target = raw_target.strip().lower()
        for n in active_nations_list:
            if n.lower() == clean_target: return n
            if world_state.nation_data.get(n, {}).get("name", "").lower() == clean_target: return n
        return default_target if default_target else "NONE"

    act_target = get_valid_target(raw_act_target)
    f_up_target = get_valid_target(raw_f_up_target)

    # Modify the original dictionary so calling functions know if the action was aborted
    if ai_action != "NONE" and act_target == "NONE":
        print(f"[AI GUARDRAIL] Aborting {ai_action}: Target '{raw_act_target}' not found.")
        ai_action = "NONE"
        reply_dict["action"] = "NONE"

    if follow_up != "NONE" and f_up_target == "NONE":
        print(f"[AI GUARDRAIL] Aborting follow-up {follow_up}: Target '{raw_f_up_target}' not found.")
        follow_up = "NONE"
        reply_dict["follow_up_action"] = "NONE"

    # A move a nation makes about itself is rate-limited against itself.
    # get_valid_target falls back to whoever the AI was answering, so keying the
    # cooldown on `act_target` made LEAVE_FACTION's limit per-interlocutor: a
    # nation blocked from leaving after talking to one neighbour could leave the
    # next turn by answering a different one, which is no limit at all.
    if ai_action in c.SELF_TARGETED_ACTIONS:
        act_target = country_name

    # Check cooldown and truces
    if ai_action != "NONE":
        if queries.is_ai_diplo_on_cooldown(country_name, act_target, ai_action, world_state.nation_data):
            print(f"[AI GUARDRAIL] Aborting {ai_action}: Cooldown active.")
            ai_action = "NONE"
        elif ai_action == "WAR_DECLARATION" and queries.has_active_truce(country_name, act_target, world_state.nation_data):
            print(f"[AI GUARDRAIL] Aborting {ai_action}: Truce active.")
            ai_action = "NONE"
        elif ai_action not in BILATERAL_ACTIONS and ai_action != "WAR_DECLARATION":
            # Unilateral moves have no answer to wait for, so they still rate-limit
            # on the way out. Proposals are rate-limited when they get turned down.
            # A war is only filed here. Its cooldown starts when it is sent, because
            # _drain_llm_requests refuses a request that is on cooldown.
            queries.set_ai_diplo_cooldown(country_name, act_target, ai_action, world_state.nation_data)

    handler = _RETALIATION_HANDLERS.get(ai_action)
    if handler:
        handler(_Retaliation(world_state, country_name, act_target, reply_dict, delayed_responses))

    if follow_up == "WAR_DECLARATION":
        # Filed like a war in `action`. Queued as a follow-up, it skipped the
        # border, wargoal and waiting period checks.
        _retaliate_war_declaration(_Retaliation(world_state, country_name, f_up_target, reply_dict, delayed_responses))
    elif follow_up and follow_up != "NONE":
        final_f_up_target = country_name if follow_up in ["LEAVE_FACTION", "DISBAND_FACTION"] else f_up_target
        ai_queue = world_state.nation_data[country_name].setdefault("queued_ai_actions", [])
        ai_queue.append({"target": final_f_up_target, "action": follow_up})
        log_global_event(world_state.nation_data, f"RUMOR: Internal shuffling suggests {country_name} is preparing further diplomatic moves regarding {f_up_target}...")


def _decline_cooldown(context, sender, target, action):
    """Records that `target` said no, so the AI waits before asking again.

    Stamped when a proposal actually fails rather than when it is sent, so a
    nation keeps offering help every turn until it is genuinely turned down.
    """
    world_state = world_for(context)
    if action in BILATERAL_ACTIONS:
        queries.set_ai_diplo_cooldown(sender, target, action, world_state.nation_data)


def _offer_kind(action):
    return deal_mod.KIND_PEACE if action in ("PEACE_TREATY", "CEASEFIRE") else deal_mod.KIND_TRADE


def _hold_offer_escrow(context, sender, target, info):
    """Takes what an offer promises out of the sender's hands as it leaves.

    Held on the entry itself as `escrow`, so the refund knows what was actually
    taken rather than re-reading what was promised -- a nation that promised
    more than it had escrowed less, and refunding the promise would have minted
    the difference.

    This used to happen in the trade screen, which meant only the player ever
    paid: an AI's offer cost it nothing, an accepted AI trade created materials
    from thin air, and the old refund helper then handed the AI a refund for an
    offer it had never funded. Both sides go through here now.
    """
    world_state = world_for(context)

    params = info.get("parameters")
    if not params:
        return
    agreement = deal_mod.coerce(params, sender, target, kind=_offer_kind(info.get("action")))
    held = deal_effects.hold_escrow(world_state.nation_data, agreement, sender,
                                    deal_effects.economies_for(context))
    if any(held.values()):
        info["escrow"] = held


def _refund_offer_escrow(nation_data, sender, info):
    """Gives back an offer's escrow. Safe to call on an offer that never held any."""

    held = info.pop("escrow", None)
    if held:
        deal_effects.release_escrow(nation_data, held, sender)


def _process_queued_responses(context):
    """PASS 0.5: settles every queued answer to an incoming proposal (turns == 0).

    Runs ahead of Pass 1 so a deal we accepted is settled before our own fresh
    offers go out this turn. Each side's answer resolves on its own -- two
    nations answering each other never share a slot, so nothing is clobbered
    and one-way agreements (military access) stay one-way.
    """
    world_state = world_for(context)
    lifecycle.normalize_diplomatic_records(world_state.nation_data)
    for country_name, data in list(world_state.nation_data.items()):
        if not isinstance(data, dict):
            continue

        responses = get_response_map(world_state.nation_data, country_name)
        for sender, resp in list(responses.items()):
            _resolve_queued_response(context, country_name, sender, resp)


def _resolve_queued_response(context, country_name, sender, resp):
    world_state = world_for(context)
    responses = get_response_map(world_state.nation_data, country_name)
    if not isinstance(resp, dict):
        lifecycle.remove_response(responses, sender)
        return None

    verdict = resp.get("verdict", "")
    orig_action = resp.get("action", "")
    custom_msg = resp.get("message", "")
    # True only while custom_msg is what actually goes out: a blocked
    # or canned outcome below replaces the text, and a replaced line
    # is not the model's however it was answered.
    wrote_it = bool(custom_msg) and bool(resp.get("llm"))
    answered = {"action": orig_action}

    # The terms being agreed to belong to whoever made the offer.
    their_request = world_state.nation_data.get(sender, {}).get("pending_diplomacy", {}).get(country_name, {})
    if not lifecycle.response_matches_request(resp, their_request):
        lifecycle.remove_response(responses, sender)
        return None
    if _close_obsolete_request(context, sender, country_name, their_request):
        return None
    params = (peace_scope.recorded_offer(sender, country_name, their_request, world_state.nation_data)
              if orig_action in peace_scope.PEACE_ACTIONS else their_request.get("parameters", resp.get("parameters")))

    outcome = None
    if verdict == RESPONSE_ACCEPT:
        fallback_msg = ai_prompts.AI_FALLBACK_RESPONSES.get("ACCEPT_GENERIC").format(action=action_offer_name(orig_action))
        msg_text = custom_msg if custom_msg else fallback_msg

        # `sender` proposed and `country_name` accepted. The AI-accepted
        # pass below runs the same rules -- see treaty_effects.
        outcome = treaty_effects.apply_treaty_effect(
            context, orig_action, sender, country_name, params,
            escrow=their_request.pop("escrow", None), scripted=resp.get("scripted", False),
            proposer_scripted=their_request.get("scripted", False))
        if outcome.blocked:
            msg_text = outcome.blocked
            wrote_it = False
        elif not custom_msg and outcome.canned:
            msg_text = outcome.canned

        send_message(context, country_name, sender, msg_text, "DIPLOMACY",
                     extra=answered, llm=wrote_it)
    else:
        refusal_key = REFUSAL_RESPONSE_KEYS.get(orig_action, "REJECT_GENERIC")
        fallback_msg = ai_prompts.AI_FALLBACK_RESPONSES.get(refusal_key).format(action=action_offer_name(orig_action))
        msg_text = custom_msg if custom_msg else fallback_msg

        # Whatever the proposer put up for this offer goes home.
        _refund_offer_escrow(world_state.nation_data, sender, their_request)
        if orig_action == volunteers.ACTION:
            volunteers.reject_offer(context, sender, country_name)

        send_message(context, country_name, sender, msg_text, "DIPLOMACY",
                     extra=answered, llm=wrote_it)
        _decline_cooldown(context, sender, country_name, orig_action)

    # Their request has now been answered either way.
    their_pending = world_state.nation_data.get(sender, {}).get("pending_diplomacy", {})
    their_entry = their_pending.get(country_name)
    if their_entry is not None and their_entry.get("action") == orig_action:
        lifecycle.remove_request(their_pending, country_name, request_id=their_entry.get("request_id"))

    # A treaty can eliminate its proposer (for example, by ceding its
    # final province).  The landless-nation cleanup then removes that
    # proposer from every response map, including this one, before the
    # response pass reaches its ordinary cleanup.
    lifecycle.remove_response(responses, sender)
    return outcome


@dataclass(frozen=True)
class _OutgoingAction:
    """One pending action that is due this turn, as Pass 1 hands it to its handler."""
    context: object
    world: object
    session: object
    country: str
    target: str
    action: str
    info: dict
    custom_msg: str
    wrote_it: bool
    leadership_winners: dict


def _announce(send, recipient=None, **details):
    send_treaty_message(send.context, send.country, recipient or send.target, send.action,
                        send.custom_msg, llm=send.wrote_it, **details)


def _await_reaction(send):
    """Let an AI recipient react next turn, although the action itself is finished."""
    if send.target not in send.session.active_players:
        lifecycle.await_reaction(send.world.nation_data, send.country, send.target, send.action, send.custom_msg)


def _announced_change(send, changed, event, message, failure):
    """Report a one-sided change that the action's owner has already tried to apply."""
    if changed:
        log_global_event(send.world.nation_data, event)
        send_message(send.context, send.country, send.target, message, "DIPLOMACY",
                     extra={"action": send.action}, llm=send.wrote_it)
    elif send.country == send.session.player_country:
        send.context.show_feedback(failure)
    return True


def _send_justify_wargoal(send):
    world = send.world
    prov_ids = [int(x) for x in send.custom_msg.split(",") if x]

    # Remove old claims that are currently owned by the target to allow unclaiming
    current_claims = world.nation_data[send.country].get("claims", [])
    new_claims = []
    for cid in current_claims:
        prov = world.id_to_province.get(cid)
        if prov and prov.get("owner") == send.target:
            continue # Drop it so it can be overwritten
        new_claims.append(cid)

    new_claims.extend(prov_ids)
    world.nation_data[send.country]["claims"] = list(set(new_claims))

    world.nation_data[send.country].setdefault("wargoals", {})[send.target] = {"type": c.WARGOAL_TAKE_CLAIMS}
    log_global_event(world.nation_data, f"{send.country} has justified a wargoal against {send.target}.")
    if send.country == send.session.player_country:
        send.context.show_feedback(f"Wargoal justified against {queries.get_country_display_name(send.target, world.nation_data)}.")
    return True


def _send_war_declaration(send):
    world = send.world
    if (global_rules.is_ai_controlled(send.context, send.country) and not send.info.get("scripted", False)
            and war_calls.recently_settled(send.country, send.target, world.nation_data)
            and not ai_opinion.may_reopen_war(ai_world.for_screen(send.context), send.country, send.target)):
        return True
    # Store active wargoal in war data
    world.nation_data[send.country].setdefault("wargoals", {})[send.target] = {"type": send.custom_msg}
    log_global_event(world.nation_data, f"WAR DECLARED: {send.country} has declared war on {send.target}!")
    # `custom_msg` is the wargoal here, not anything anyone said,
    # so the words come off `prose` -- which is where they had to
    # go once the wargoal took the message field. This line used
    # to be a hardcoded sentence that ignored the model and the
    # canned table alike, so at ABSOLUTE every war in the game
    # was declared in exactly the same words.
    words = send.info.get("prose") or "We have declared war!"
    goal = f" Goal: {send.custom_msg}" if send.custom_msg else ""
    declaration_message = send_message(
        send.context, send.country, send.target, f"{words}{goal}",
        "DIPLOMACY", extra={"action": send.action}, llm=send.wrote_it)
    _forward_war_declaration_to_masters(
        send.context, send.target, send.country, declaration_message)
    finalize_war(world.map_data, world.nation_data, send.country, send.target)
    _await_reaction(send)
    return True


def _send_announcement(send):
    # A war request only travels here. The other side's answer decides whether the war join happens.
    _announce(send)
    return False


def _send_volunteer_offer(send):
    # The mission was validated and escrowed by the picker;
    # tick() cancels a stale mission before this pass. Keep the
    # normal bilateral delivery fallback for old saves/tests
    # containing an action without its mission record.
    _announce(send, parameters=send.info.get("parameters"))
    return False


def _send_volunteer_recall(send):
    # A recall is unilateral, but still announced to the host.
    # It runs at turn resolution, not on the click, so the
    # player can undo it while it remains a same-turn draft.
    if volunteers.recall(send.context, send.country, send.target):
        _announce(send)
        _await_reaction(send)
    return True


def _send_volunteers_home(send):
    # The host controls whether foreign volunteers may remain
    # in its war, while the donor still owns the divisions.
    return _announced_change(
        send, volunteers.send_home_by_host(send.context, send.country, send.target),
        f"{send.country} has sent {send.target}'s volunteer divisions home.",
        "Your volunteer divisions are being sent home.",
        "That country has no volunteers assigned to you.")


def _send_guarantee(send):
    changed, reason = guarantees.grant(send.country, send.target, send.world.nation_data)
    if changed:
        _await_reaction(send)
    return _announced_change(send, changed,
                             f"{send.country} now guarantees the independence of {send.target}.",
                             "We guarantee your independence.", reason)


def _send_guarantee_revoke(send):
    return _announced_change(
        send, guarantees.revoke(send.country, send.target, send.world.nation_data),
        f"{send.country} has revoked its guarantee of {send.target}.",
        "We are revoking our guarantee of your independence.",
        "You do not guarantee that country.")


def _send_attache_withdrawal(send):
    return _announced_change(
        send, military_attaches.withdraw(send.country, send.target, send.world.nation_data),
        f"{send.country} has withdrawn its military attaché from {send.target}.",
        "We are withdrawing our military attaché.",
        "You have no military attaché there.")


def _send_attache_revoke(send):
    return _announced_change(
        send, military_attaches.revoke_by_host(send.country, send.target, send.world.nation_data),
        f"{send.country} has revoked {send.target}'s military attaché.",
        "Your military attaché has been revoked.",
        "That country has no military attaché with you.")


def _send_annex_puppet(send):
    finalize_annexation(send.world.map_data, send.world.nation_data, send.country, send.target, send.context)
    return True


def _send_release_puppet(send):
    finalize_release(send.world.map_data, send.world.nation_data, send.country, send.target, send.context)
    return True


def _send_take_puppets(send):
    finalize_take_puppets(send.world.map_data, send.world.nation_data, send.country, send.target)
    send.context.show_feedback(f"Assumed control of {send.target}'s puppets.")
    return True


def _send_division_command(send):
    try:
        units = puppet_actions.division_command_targets(
            send.context, send.country, send.target, send.action, send.info.get("parameters"), require_visible=False)
    except ValueError as error:
        if send.country == send.session.player_country:
            send.context.show_feedback(str(error))
        return True
    taking = send.action == puppet_actions.TAKE_DIVISION_COMMAND
    # Aircraft aboard a carrier follow its command.
    for unit in queries.units_with_carrier_aircraft(units):
        if taking:
            unit["puppet_commander"] = send.country
        else:
            unit.pop("puppet_commander", None)
    _announce(send)
    return True


def _send_take_puppet_territory(send):
    try:
        provinces = puppet_actions.puppet_territory_targets(
            send.context, send.country, send.target, send.info.get("parameters"))
    except ValueError as error:
        if send.country == send.session.player_country:
            send.context.show_feedback(str(error))
        return True
    # An exact transfer: capture rules would hand an Integrated subject's cores back to it.
    for province in provinces:
        ownership.transfer_scenario_province(send.context, province, send.country, expected_owner=send.target)
    _announce(send)
    return True


def _send_cancel_military_access(send):
    # We are cancelling our access to their country (target's list)
    war_actions.revoke_military_access(send.world.nation_data, send.target, send.country)
    log_global_event(send.world.nation_data, f"{send.country} cancelled their military access to {send.target}.")
    _announce(send)
    return True


def _send_revoke_military_access(send):
    # We are revoking their access to our country (our list)
    war_actions.revoke_military_access(send.world.nation_data, send.country, send.target)
    log_global_event(send.world.nation_data, f"{send.country} revoked {send.target}'s military access.")
    _announce(send)
    _await_reaction(send)
    return True


def _send_forward(send):
    forward_message(send.context, send.country, send.target, send.info.get("forwarded_message"),
                    source_owner=send.info.get("forwarded_source", send.country))
    return True


def _send_offer(send):
    # Nothing happens on the sender's side; the offer just travels.
    # A trade's terms travel with it, so both sides can still
    # read what was agreed after the offer itself is cleared.
    # Peace reparations are promised the moment the offer leaves, the
    # same as a trade's goods.
    _hold_offer_escrow(send.context, send.country, send.target, send.info)
    if send.action in peace_scope.PEACE_ACTIONS:
        send.info["delivered_turn"] = send.world.time_manager.total_turns
    _announce(send, parameters=send.info.get("parameters"), note=send.info.get("note", ""))
    return False


def _announce_to_former_faction(send, event):
    nation_data = send.world.nation_data
    faction = queries.get_country_faction(send.country, nation_data)
    send.info["cached_members"] = send.info.get(
        "cached_members", queries.get_faction_members(faction, nation_data) if faction else [])
    log_global_event(nation_data, event)
    for member in send.info["cached_members"]:
        if member != send.country:
            _announce(send, recipient=member)


def _send_disband_faction(send):
    nation_data = send.world.nation_data
    faction = queries.get_country_faction(send.country, nation_data)
    leader = queries.get_faction_leader(faction, nation_data)
    event = f"The faction led by {leader} has been disbanded." if leader else f"{faction} has been disbanded."
    _announce_to_former_faction(send, event)
    finalize_disband_faction(nation_data, leader or send.country)
    return False


def _send_kick_member(send):
    log_global_event(send.world.nation_data,
                     f"FACTION EXPULSION: {send.country} has kicked {send.target} from the faction!")
    _announce(send)
    finalize_faction_kick(send.world.nation_data, send.country, send.target)
    _await_reaction(send)
    return True


def _send_leave_faction(send):
    _announce_to_former_faction(send, f"{send.country} has abandoned their faction.")
    finalize_faction_leave(send.world.nation_data, send.country)
    return False


def _send_leadership_claim(send):
    # Re-checked here rather than trusted from when the button
    # was pressed. A claim is queued a turn ahead, and a turn is
    # long enough to lose the army that justified it -- or the
    # faction, if the leader disbanded it in the meantime.
    nation_data = send.world.nation_data
    fac = queries.get_country_faction(send.country, nation_data)
    old = queries.get_faction_leader(fac, nation_data) if fac else ""
    if not faction_leadership.can_claim(send.context, send.country):
        print(f"[GUARDRAIL] {send.country} no longer has a claim on "
              f"{fac or 'any faction'}'s leadership.")
        return True
    if send.leadership_winners.get(fac) != send.country:
        print(f"[GUARDRAIL] {send.country} lost the simultaneous "
              f"leadership contest for {fac}.")
        return True
    members = queries.get_faction_members(fac, nation_data)
    log_global_event(nation_data,
                     f"FACTION LEADERSHIP: {send.country} has taken "
                     f"command of {fac} from {old}.")
    faction_leadership.transfer(nation_data, old, send.country)
    if (send.country not in send.session.active_players
            and send.country != send.session.player_country):
        faction_actions.rename_generic_faction_for_leader(nation_data, send.country, fac)
    for member in members:
        if member != send.country:
            _announce(send, recipient=member)
    return False


#: Pass 1 handlers. Each returns True when its action finishes on this turn.
_SEND_HANDLERS = handlers_for("send_handler", globals())


def _prepare_peace_request(nation_data, sender, target, request):
    agreement = peace_scope.prepare_offer(sender, target, request, nation_data)
    if agreement is None:
        return False
    if request["action"] == "CEASEFIRE":
        request["action"] = peace_scope.action_for(agreement)
    request["parameters"] = agreement
    return True


def _send_diplomatic_request(context, country, target, request, leadership_winners):
    action = request["action"]
    # Bilateral actions without a send handler still need to reach the inbox.
    handler = _SEND_HANDLERS.get(action, _send_announcement if action in BILATERAL_ACTIONS else None)
    return bool(handler and handler(_OutgoingAction(
        context, world_for(context), session_for(context), country, target, action, request,
        request.get("message", ""), bool(request.get("llm")), leadership_winners)))


def _leadership_contest_winners(context):
    # Leadership claims that execute in this pass are a single contest. Choose
    # winners before iterating nations so dictionary order cannot hand the
    # faction to a weaker claimant first.
    leadership_claimants = []
    for nation, data in world_for(context).nation_data.items():
        if not isinstance(data, dict):
            continue
        for info in data.get("pending_diplomacy", {}).values():
            if info.get("action") != "CLAIM_FACTION_LEADERSHIP":
                continue
            timer = info.get("timer", 0)
            if (0 < timer <= 1
                    or (timer <= 0 and info.get("turns", 0) == 0)):
                leadership_claimants.append(nation)
                break
    return faction_leadership.strongest_claimants(
        context, leadership_claimants, context.ai_world)


def _process_pass1_immediate_actions(context):
    """PASS 1: executes every action that fires the instant it's queued (turns == 0),
    and advances everything else to turns == 1 for Pass 2 to pick up.

    Return sent follow-ups whose reply must wait until the previous text resolves.
    """
    world_state = world_for(context)
    session_state = session_for(context)
    leadership_winners = _leadership_contest_winners(context)
    sent_followups = {}

    for country_name, data in list(world_state.nation_data.items()):
        if not isinstance(data, dict):
            continue

        pending = data.get("pending_diplomacy", {})
        actions_to_clear = []
        # Targets whose drafted text already went out via the MSG: branch below.
        # The draft_lists flush at the end of this loop would otherwise deliver
        # the very same text a second time.
        msg_delivered = set()
        forwards_sent = set()

        for target, info in list(pending.items()):
            action = info.get("action", "")
            turns = info.get("turns", 0)
            timer = info.get("timer", 0)
            if turns > 0 and action.startswith("MSG:") and has_queued_forward(info):
                if availability(context, country_name, target, FORWARD_ACTION, phase="send").allowed:
                    forward_message(context, country_name, target, info["forwarded_message"],
                                    source_owner=info["forwarded_source"])
                cancel_queued_forward(world_state.nation_data, country_name, target)

            # --- NEW: COUNTDOWN TIMERS ---
            if timer > 0:
                if not lifecycle.tick_schedule(info):
                    continue
                else:
                    turns = 0 # Force execution this turn

            if turns == 0:
                if action in peace_scope.PEACE_ACTIONS:
                    if not _prepare_peace_request(world_state.nation_data, country_name, target, info):
                        treaty_effects.withdraw_peace_offer(world_state.nation_data, country_name, target, info)
                        continue
                    action = info["action"]
                available = availability(context, country_name, target, action, phase="send",
                                         scripted=info.get("scripted", False))
                if not available.allowed:
                    if action in peace_scope.PEACE_ACTIONS:
                        treaty_effects.withdraw_peace_offer(world_state.nation_data, country_name, target, info)
                    else:
                        actions_to_clear.append(target)
                    continue
                # Recheck imported drafts and leadership changes before delivery.
                leadership_error = queries.faction_request_leadership_error(
                    country_name, target, action, world_state.nation_data)
                if leadership_error:
                    actions_to_clear.append(target)
                    if country_name == session_state.player_country:
                        context.show_feedback(leadership_error)
                    continue
                info["_processed_this_turn"] = True
                # DELIVER messages to inbox on Turn 0
                if action.startswith("MSG:"):
                    send_message(context, country_name, target, action[4:], "TEXT")
                    msg_delivered.add(target)
                elif _send_diplomatic_request(context, country_name, target, info, leadership_winners):
                    actions_to_clear.append(target)
                    if action == FORWARD_ACTION:
                        forwards_sent.add(target)

                # Cleanup or increment
                if target in actions_to_clear:
                    pass # It was executed entirely on turn 0, so we skip the increment
                elif country_name not in session_state.active_players and action.startswith("MSG:"):
                    # If an AI sent a pure message, it's delivered instantly on turn 0, so clear it.
                    actions_to_clear.append(target)
                else:
                    lifecycle.advance_request(info)

        for t in actions_to_clear:
            if t in pending:
                lifecycle.remove_request(pending, t)

        # DELIVER and clear text drafts stored in draft_lists for Turn 0.
        # Drafts can accompany a formal action or a message awaiting a reply.
        # Exclude text that the MSG: branch above already sent.
        draft_lists = data.get("draft_lists", {})
        if draft_lists:
            for d_target, d_messages in list(draft_lists.items()):
                if d_messages and d_target not in msg_delivered:
                    combined_msg = "\n".join(d_messages)
                    send_message(context, country_name, d_target, combined_msg, "TEXT")
                    previous = pending.get(d_target, {})
                    if (country_name in session_state.active_players
                            and (d_target in forwards_sent or
                                 (previous.get("action", "").startswith("MSG:") and previous.get("turns", 0) > 0))):
                        sent_followups[country_name, d_target] = combined_msg
            data["draft_lists"] = {}

    # AI letters written this turn go out in the same send phase as players' text.
    ai_letters.send_queued_letters(context)
    return sent_followups


def _react_to_reply(context, active_nations_list, delayed_responses, replier, sender, reply_dict):
    """Apply the opinion change and reactive move in one AI reply."""
    queries.add_opinion_change(replier, sender, reply_dict.get("opinion_change", 0),
                               world_for(context).nation_data)
    _process_ai_retaliation(context, active_nations_list, delayed_responses, replier, reply_dict, default_target=sender)


def _withdraw_offer(context, sender, target, action, info):
    """Return what an unaccepted offer held from its sender."""
    _refund_offer_escrow(world_for(context).nation_data, sender, info)
    if action == volunteers.ACTION:
        volunteers.reject_offer(context, sender, target)


def _close_obsolete_request(context, sender, target, request):
    action = request.get("action")
    delivered = request.get("turns", 0) > 0
    nation_data = world_for(context).nation_data
    if action in war_calls.WAR_REQUESTS:
        reason = war_calls.request_block_reason(action, sender, target, nation_data) if delivered else ""
        if not reason:
            return False
        text = war_calls.closed_request_text(action, sender, target, reason, nation_data)
    else:
        if not restrictions.faction_request_block_reason(action, sender, target, nation_data):
            return False
        text = ai_prompts.AI_FALLBACK_RESPONSES["FACTION_REJOIN_REQUEST_CLOSED"]

    pending = nation_data[sender]["pending_diplomacy"]
    if not lifecycle.remove_request(pending, target, request_id=request.get("request_id")):
        return False
    if lifecycle.response_matches_request(get_response(nation_data, target, sender), request):
        clear_response(nation_data, target, sender)
    _withdraw_offer(context, sender, target, action, request)
    if delivered:
        send_system_notice(context, sender, target, text, SHARED_OUTCOME_ACTION, related_action=action)
    return True


def _close_obsolete_requests(context):
    nation_data = world_for(context).nation_data
    for sender, data in nation_data.items():
        for target, request in list(data.get("pending_diplomacy", {}).items()):
            _close_obsolete_request(context, sender, target, request)
        queued = data.get("queued_ai_actions")
        if queued:
            data["queued_ai_actions"] = [entry for entry in queued if not restrictions.faction_request_block_reason(
                entry["action"], sender, entry["target"], nation_data)]


def _auto_decline(context, sender, target, action, info):
    _withdraw_offer(context, sender, target, action, info)
    text = automatic_decline_text(sender, target, world_for(context).nation_data)
    send_system_notice(context, sender, target, text, SHARED_OUTCOME_ACTION, related_action=action)
    _decline_cooldown(context, sender, target, action)


def _resolve_unilateral_replies(context, ai_results, active_nations_list, delayed_responses, sender, target, action, info):
    session_state = session_for(context)
    if action in ("DISBAND_FACTION", "LEAVE_FACTION"):
        fallback = ai_prompts.AI_FALLBACK_RESPONSES[LITE_RESPONSE_KEYS[action]]
        for member in info.get("cached_members", []):
            if member != sender and member not in session_state.active_players:
                reply_dict = ai_results.get((sender, member, action), {})
                msg_text = reply_dict.get("message", fallback)
                _react_to_reply(context, active_nations_list, delayed_responses, member, sender, reply_dict)
                send_message(context, member, sender, msg_text, "DIPLOMACY",
                             extra={"action": action, "reaction": True},
                             llm=bool(reply_dict.get("llm")), llm_diagnostic=reply_dict.get("llm_diagnostic", ""))

    elif target != sender and target not in session_state.active_players:
        reply_dict = ai_results.get((sender, target, action), {})
        message = reply_dict.get("message", ai_prompts.AI_FALLBACK_RESPONSES["GENERIC_MESSAGE"])
        _react_to_reply(context, active_nations_list, delayed_responses, target, sender, reply_dict)
        send_message(context, target, sender, message, "DIPLOMACY",
                     extra={"action": action, "reaction": True},
                     llm=bool(reply_dict.get("llm")), llm_diagnostic=reply_dict.get("llm_diagnostic", ""))


def _resolve_ai_message_reply(context, ai_results, active_nations_list, delayed_responses, sender, target):
    reply_dict = ai_results.get((sender, target, "CUSTOM_MSG"), {})
    message = reply_dict.get("message", "Message received.")
    _react_to_reply(context, active_nations_list, delayed_responses, target, sender, reply_dict)
    msg_type = "TEXT" if reply_dict.get("action", "NONE") == "NONE" else "DIPLOMACY"
    send_message(context, target, sender, message, msg_type,
                 llm=bool(reply_dict.get("llm")), llm_diagnostic=reply_dict.get("llm_diagnostic", ""))


def _resolve_human_answer(context, sender, target, action, info):
    """Return whether an offer to a human player is finished."""
    # A queued answer is resolved by Pass 0.5, which also deletes
    # this entry -- so if we still see it here, they answered
    # something else or nothing at all.
    target_resp = get_response(world_for(context).nation_data, target, sender)
    if target_resp.get("action") == action:
        # Answer is in hand, let Pass 0.5 settle it next tick
        lifecycle.advance_request(info)
        return False
    # Auto-decline since the human player did not respond immediately on their turn
    _auto_decline(context, sender, target, action, info)
    return True


def _resolve_ai_answer(context, ai_results, active_nations_list, delayed_responses, sender, target, action, info):
    reply_dict = ai_results.get((sender, target, action), {})
    accepted = reply_dict.get("accepted", False)
    message = reply_dict.get("message", ai_prompts.AI_FALLBACK_RESPONSES["TIMEOUT"])
    wrote_it = bool(reply_dict.get("llm"))

    _react_to_reply(context, active_nations_list, delayed_responses, target, sender, reply_dict)

    outcome = None
    if accepted:
        # `sender` proposed and `target` accepted,
        # mirroring the player-accepted pass above. The AI
        # wrote its own reply, so only a blocked agreement
        # replaces it.
        outcome = treaty_effects.apply_treaty_effect(
            context, action, sender, target,
            peace_scope.recorded_offer(sender, target, info, context.world.nation_data)
            if action in peace_scope.PEACE_ACTIONS else info.get("parameters"),
            escrow=info.pop("escrow", None), proposer_scripted=info.get("scripted", False))
        if outcome.blocked:
            message = outcome.blocked
            wrote_it = False
    else:
        _withdraw_offer(context, sender, target, action, info)
        _decline_cooldown(context, sender, target, action)

    send_message(context, target, sender, message, "DIPLOMACY",
                 extra={"action": action}, llm=wrote_it, llm_diagnostic=reply_dict.get("llm_diagnostic", ""))
    return outcome


def _accepts_delivered_peace(nation_data, active_players, ai_results, sender, target, request):
    if request.get("action") not in peace_scope.PEACE_ACTIONS or request.get("turns", 0) <= 0:
        return False
    reply = get_response(nation_data, target, sender)
    if lifecycle.response_matches_request(reply, request):
        return reply.get("verdict") == RESPONSE_ACCEPT
    return (target not in active_players and request["turns"] == 1
            and ai_results.get((sender, target, request["action"]), {}).get("accepted", False))


def _open_peace_choices(context, ai_results):
    """Turn two acceptances of different terms into one planning turn of choice."""
    nation_data = world_for(context).nation_data
    players = session_for(context).active_players
    for sender, country in list(nation_data.items()):
        if not isinstance(country, dict):
            continue
        for target, request in list(country.get("pending_diplomacy", {}).items()):
            if sender >= target or get_pending(nation_data, sender, target) is not request:
                continue
            reverse = get_pending(nation_data, target, sender)
            if not (_accepts_delivered_peace(nation_data, players, ai_results, sender, target, request)
                    and _accepts_delivered_peace(nation_data, players, ai_results, target, sender, reverse)):
                continue

            first = peace_scope.recorded_offer(sender, target, request, nation_data)
            second = peace_scope.recorded_offer(target, sender, reverse, nation_data)
            if (not peace_scope.has_current_terms(first, sender, target, nation_data)
                    or not peace_scope.has_current_terms(second, target, sender, nation_data)):
                continue
            wars = peace_scope.live_war_pairs(first, nation_data) & peace_scope.live_war_pairs(second, nation_data)
            if not wars or peace_scope.ratification_covers(wars, nation_data):
                continue
            offers = {
                sender: {"action": request["action"], "deal": first},
                target: {"action": reverse["action"], "deal": second},
            }
            if _same_peace_terms(*(offer["deal"] for offer in offers.values())):
                # Both accepted the same terms. The existing reply pass settles
                # the first acceptance and the live-war rule prevents a second.
                continue
            round_id = request["request_id"]
            for proposer, accepter, offer in ((sender, target, request), (target, sender, reverse)):
                reply = get_response(nation_data, accepter, proposer)
                nation_data[proposer].setdefault("peace_choices", {})[accepter] = {
                    "round_id": round_id, "offers": offers, "escrow": offer.pop("escrow", None),
                    "scripted": lifecycle.response_matches_request(reply, offer) and reply.get("scripted", False),
                }
                lifecycle.remove_request(nation_data[proposer]["pending_diplomacy"], accepter, request_id=offer["request_id"])
                lifecycle.remove_response(get_response_map(nation_data, accepter), proposer)


def _same_peace_terms(first, second):
    first_sides = {frozenset(side) for side in first["sides"].values()}
    second_sides = {frozenset(side) for side in second["sides"].values()}
    return first["clauses"] == second["clauses"] and first_sides == second_sides


def _ai_peace_choice(context, country, offers):
    def score(proposer):
        verdict = ai_opinion.peace_verdict(world, country, proposer, offers[proposer]["deal"], settings)
        return verdict.accepted, verdict.slack

    world = context.ai_world or ai_world.for_screen(context)
    settings = world_for(context).scenario_settings
    # A naive AI takes the terms a player offered rather than its own. Two AIs
    # keep scoring both offers, or each would pick the other's and never agree.
    players = session_for(context).active_players
    theirs = [proposer for proposer in sorted(offers) if proposer != country and proposer in players]
    if theirs and ai_opinion.naive_verdict(settings):
        return theirs[0]
    return max(sorted(offers), key=score)


def _resolve_peace_choices(context):
    """Resolve the choices collected in the preceding planning turn."""
    nation_data = world_for(context).nation_data
    players = session_for(context).active_players
    for country, data in list(nation_data.items()):
        if not isinstance(data, dict):
            continue
        for opponent, round_ in list(data.get("peace_choices", {}).items()):
            other = peace_scope.pending_choice(nation_data, opponent, country)
            if not other or other.get("round_id") != round_["round_id"] or other.get("offers") != round_["offers"]:
                treaty_effects.close_peace_choice(nation_data, country, opponent)
                continue
            offers = round_["offers"]
            selected = round_.get("selected") if country in players else _ai_peace_choice(context, country, offers)
            other_selected = other.get("selected") if opponent in players else _ai_peace_choice(context, opponent, offers)
            if selected in offers and selected == other_selected:
                accepter = opponent if selected == country else country
                winner = round_ if selected == country else other
                offer = offers[selected]
                outcome = treaty_effects.apply_treaty_effect(
                    context, offer["action"], selected, accepter, chosen_deal=offer["deal"],
                    escrow=winner.pop("escrow", None), scripted=winner.get("scripted", False))
                if outcome.blocked:
                    send_message(context, accepter, selected, outcome.blocked, "DIPLOMACY", extra={"action": offer["action"]})
                else:
                    key = "PEACE_CHOICE_RATIFICATION" if outcome.status == "awaiting_ratification" else "PEACE_CHOICE_AGREED"
                    send_system_notice(context, country, opponent, ai_prompts.AI_FALLBACK_RESPONSES[key], peace_scope.CHOICE_ACTION)
            else:
                text = ai_prompts.AI_FALLBACK_RESPONSES["PEACE_CHOICE_EXPIRED"]
                send_system_notice(context, country, opponent, text, peace_scope.CHOICE_ACTION)
            treaty_effects.close_peace_choice(nation_data, country, opponent)
            treaty_effects.close_peace_choice(nation_data, opponent, country)


def _resolve_awaited_action(context, ai_results, active_nations_list, delayed_responses, sender, target, action, info):
    """Settle an action in its answer turn. Return whether its request is finished."""
    is_human_target = target in session_for(context).active_players
    if action in UNILATERAL_ACTIONS:
        _resolve_unilateral_replies(context, ai_results, active_nations_list, delayed_responses,
                                    sender, target, action, info)
        return True
    if action.startswith("MSG:"):
        # The target's letter sitting may already have answered it this turn.
        if not is_human_target and not ai_letters.answered_by_letter(context, sender, target):
            _resolve_ai_message_reply(context, ai_results, active_nations_list, delayed_responses, sender, target)
        return True
    if action in BILATERAL_ACTIONS:
        if is_human_target:
            return _resolve_human_answer(context, sender, target, action, info)
        _resolve_ai_answer(context, ai_results, active_nations_list, delayed_responses, sender, target, action, info)
        return True
    return False


def _process_pass2_delayed_actions(context, ai_results, active_nations_list, delayed_responses, sent_followups=None):
    """PASS 2: resolves everything that had to wait a turn for an answer
    (turns >= 1) -- LLM-evaluated proposals/messages, and human replies picked
    up via Pass 0.5. Anything that outlives its response window auto-declines."""
    world_state = world_for(context)
    for country_name, data in list(world_state.nation_data.items()):
        if not isinstance(data, dict):
            continue

        pending = data.get("pending_diplomacy", {})
        actions_to_clear = []

        for target, info in list(pending.items()):
            action = info.get("action", "")
            turns = info.get("turns", 0)

            # Skip actions that were already handled in Pass 1
            if info.pop("_processed_this_turn", False):
                continue
            if _close_obsolete_request(context, country_name, target, info):
                continue

            if turns == 1:
                if _resolve_awaited_action(context, ai_results, active_nations_list, delayed_responses,
                                           country_name, target, action, info):
                    actions_to_clear.append(target)

            elif turns > 1:
                # Auto-decline anything that outlived its response window
                if action in BILATERAL_ACTIONS:
                    _auto_decline(context, country_name, target, action, info)
                    actions_to_clear.append(target)
                else:
                    lifecycle.advance_request(info)

        for t in actions_to_clear:
            if t in pending:
                lifecycle.remove_request(pending, t)

    # The earlier message receives its reply first. The follow-up was already
    # delivered in Pass 1 and becomes eligible for its own reply next turn.
    for (sender, target), content in (sent_followups or {}).items():
        if sender not in world_state.nation_data or target not in world_state.nation_data:
            continue
        if target not in world_state.nation_data[sender].get("pending_diplomacy", {}):
            lifecycle.put_request(world_state.nation_data, sender, target,
                                  f"MSG:{content}", turns=1, message=content)


def _apply_delayed_responses(context, delayed_responses):
    """Converts the proposals _process_ai_retaliation queued up (like war
    declarations) into normal pending_diplomacy actions for next turn."""
    world_state = world_for(context)
    for sender, receiver, act, tns, msg in delayed_responses:
        if (restrictions.faction_request_block_reason(act, sender, receiver, world_state.nation_data)
                or _ai_faction_offer_refusal(context, sender, receiver, act)):
            continue
        pd = world_state.nation_data.get(sender, {}).setdefault("pending_diplomacy", {})
        if receiver not in pd or pd[receiver].get("turns", 0) == 0:
            lifecycle.put_request(world_state.nation_data, sender, receiver, act, turns=tns, message=msg)


def _process_claim_queues(context):
    """Ticks down every nation's claim/revoke/return/puppet-release queues by
    one turn, applying whichever entries finish this turn."""
    world_state = world_for(context)
    session_state = session_for(context)
    for country_name, data in list(world_state.nation_data.items()):
        if not isinstance(data, dict):
            continue

        claim_queue = data.get("claim_queue", [])
        if claim_queue:
            current_claim = claim_queue[0]
            current_claim["turns_left"] -= 1

            if current_claim["turns_left"] <= 0:
                prov_id = current_claim["prov_id"]
                data.setdefault("claims", []).append(prov_id)
                claim_queue.pop(0)

                if country_name == session_state.player_country:
                    context.show_feedback(f"Claim on province {prov_id} complete.")

        # --- PROCESS REVOKE QUEUE (Simultaneous) ---
        revoke_queue = data.get("revoke_queue", [])
        if revoke_queue:
            # Iterate backwards so we can safely pop elements as they complete
            for i in range(len(revoke_queue) - 1, -1, -1):
                rq = revoke_queue[i]
                rq["turns_left"] -= 1

                if rq["turns_left"] <= 0:
                    prov_id = rq["prov_id"]
                    claims = data.get("claims", [])
                    if prov_id in claims:
                        claims.remove(prov_id)

                    # --- NEW: Strip the core from the province map data! ---
                    prov = world_state.id_to_province.get(prov_id)
                    if prov and country_name in prov.get("cores", []):
                        prov["cores"].remove(country_name)

                    revoke_queue.pop(i)

                    if country_name == session_state.player_country:
                        context.show_feedback(f"Claim on province {prov_id} revoked.")
        # --- PROCESS RETURN QUEUE (Simultaneous) ---
        return_queue = data.get("return_queue", [])
        if return_queue:
            for i in range(len(return_queue) - 1, -1, -1):
                rq = return_queue[i]
                rq["turns_left"] -= 1

                if rq["turns_left"] <= 0:
                    prov_id = rq["prov_id"]
                    recipient = rq["recipient"]

                    prov = world_state.id_to_province.get(prov_id)
                    if prov and prov.get("owner") == country_name:
                        # Return the province to the intended recipient!
                        ownership.conquer_province(context, prov, recipient)

                        if country_name == session_state.player_country:
                            context.show_feedback(f"Returned province {prov_id} to {queries.get_country_display_name(recipient, world_state.nation_data)}.")

                    return_queue.pop(i)

        # --- PROCESS PUPPET RELEASE QUEUE ---
        release_queue = data.get("release_puppet_queue", [])
        if release_queue:
            ready_to_release = []
            for i in range(len(release_queue) - 1, -1, -1):
                release_queue[i]["turns_left"] -= 1
                if release_queue[i]["turns_left"] <= 0:
                    ready_to_release.insert(0, release_queue.pop(i))

            for rq in ready_to_release:
                core_nation = rq["core_nation"]
                release_type = rq["release_type"]
                plan = plan_puppet_release(world_state.map_data, world_state.nation_data, country_name, core_nation,
                                           release_type, rq.get("keep_cores", False), destination=rq.get("destination"))
                if plan.action:
                    country = apply_puppet_release(world_state.map_data, world_state.nation_data,
                                                   country_name, core_nation, context, release_type, plan)
                    name = queries.get_country_display_name(country, world_state.nation_data)
                    session_state.releases_this_turn[country, country_name] = name
                    if country_name == session_state.player_country:
                        count = len(plan.provinces)
                        context.show_feedback(f"Transferred {count} {'province' if count == 1 else 'provinces'} to {name}.")
                else:
                    core_name = queries.get_country_display_name(core_nation, world_state.nation_data, use_library=True)
                    text = ai_prompts.AI_FALLBACK_RESPONSES["RELEASE_FAILED"].format(country=core_name, reason=plan.reason)
                    send_game_notice(context, country_name, text, action=RELEASE_FAILED_ACTION)


def report_release_territory_losses(context):
    """Tell the ordering country when its release ends the turn without land."""
    session_state = session_for(context)
    releases = session_state.releases_this_turn
    if not releases:
        return
    session_state.releases_this_turn = {}
    world = world_for(context)
    living = queries.get_living_nations(world.map_data)
    for (country, receiver), name in releases.items():
        if country in living:
            continue
        content = ai_prompts.AI_FALLBACK_RESPONSES["RELEASE_LOST_TERRITORY"].format(country=name)
        send_game_notice(context, receiver, content, action=RELEASE_LOST_TERRITORY_ACTION)


def _process_scheduled_ai_attache_revocations(context):
    """Apply the AI hosts' attaché revocations from the previous turn."""
    world_state = world_for(context)
    for sender, host in military_attaches.process_scheduled_revocations(
            world_state.nation_data):
        cause = "for supporting its enemy"
        content = "Your military attaché has been revoked because you are supporting a country we are fighting."
        reason = military_attaches.allied_conflict_reason(sender, host, world_state.nation_data)
        if reason:
            cause = "because their sides are at war"
            content = ai_prompts.AI_FALLBACK_RESPONSES["ALLIED_CONFLICT_ATTACHE_REVOKED"].format(reason=reason)
        log_global_event(world_state.nation_data, f"{host} has revoked {sender}'s military attaché {cause}.")
        send_message(context, host, sender, content,
                     "DIPLOMACY", extra={"action": military_attaches.REVOKE_ACTION})


def _process_scheduled_ai_volunteer_send_homes(context):
    """Apply the AI hosts' volunteer return orders from the previous turn."""
    world_state = world_for(context)
    for donor, host in volunteers.process_scheduled_send_homes(context):
        cause = "for supporting its enemy"
        content = "Your volunteer divisions are being sent home because you are supporting a country we are fighting."
        reason = military_attaches.allied_conflict_reason(donor, host, world_state.nation_data)
        if reason:
            cause = "because their sides are at war"
            content = ai_prompts.AI_FALLBACK_RESPONSES["ALLIED_CONFLICT_VOLUNTEERS_SENT_HOME"].format(reason=reason)
        log_global_event(world_state.nation_data, f"{host} has sent {donor}'s volunteer divisions home {cause}.")
        send_message(context, host, donor, content,
                     "DIPLOMACY", extra={"action": volunteers.SEND_HOME_ACTION})


def reconcile_ai_wartime_access(context):
    """Review automatic grants against the wars and alliances that now exist."""
    nation_data = world_for(context).nation_data
    for grantor, data in nation_data.items():
        if not global_rules.is_ai_controlled(context, grantor):
            continue
        reasons = data.get("military_access_reasons")
        if not isinstance(reasons, dict):
            continue
        for grantee, source in list(reasons.items()):
            if source != "war":
                continue
            _, reason = war_actions.shared_war_access(grantee, grantor, nation_data)
            if reason and war_actions.revoke_military_access(nation_data, grantor, grantee):
                log_global_event(nation_data, f"{grantor} revoked {grantee}'s military access.")
                send_message(context, grantor, grantee, ai_prompts.AI_FALLBACK_RESPONSES[reason],
                             "DIPLOMACY", extra={"action": "REVOKE_MILITARY_ACCESS"})


def _schedule_conflicting_ai_attache_revocations(context):
    """Record new AI attaché conflicts for processing on the next turn."""
    world_state = world_for(context)
    human_hosts = set(session_for(context).active_players)
    human_hosts.add(session_for(context).player_country)
    military_attaches.schedule_conflict_revocations_for_ai_hosts(
        world_state.nation_data, human_hosts)


def _schedule_conflicting_ai_volunteer_send_homes(context):
    """Record AI volunteer conflicts for processing on the next turn."""
    world_state = world_for(context)
    human_hosts = set(session_for(context).active_players)
    human_hosts.add(session_for(context).player_country)
    volunteers.schedule_conflict_send_homes_for_ai_hosts(
        world_state.nation_data, human_hosts)


async def process_diplomacy_turn(context):
    with deal_effects.turn_economies():
        await _process_diplomacy_turn(context)


async def _process_diplomacy_turn(context):
    world_state = world_for(context)
    lifecycle.normalize_diplomacy_channels(world_state.nation_data)
    treaty_effects.expire_obsolete_peace(world_state.nation_data)
    # Close blocked offers before the turn changes truce and restriction lengths.
    _close_obsolete_requests(context)
    _decay_modifiers_and_truces(context)
    volunteers.tick(context)
    _process_scheduled_ai_attache_revocations(context)
    _process_scheduled_ai_volunteer_send_homes(context)
    # Ages every faction member's claim on the leadership. Before anything acts,
    # so the button a player sees, the number an AI decides on and the state a
    # claim executes against are one measurement rather than three.
    faction_leadership.tick(context, context.ai_world)
    _flush_queued_ai_actions(context)

    # --- 0. FIND ALIVE NATIONS ---
    active_nations = queries.get_politically_active_nations(
        world_state.map_data, world_state.nation_data)
    active_nations_list = sorted(list(active_nations))

    # --- 1. SIMULTANEOUS ACTION CLASH RESOLUTION ---
    _resolve_simultaneous_clashes(context)
    _close_obsolete_requests(context)

    # --- 2. GATHER AI TASKS ---
    reactions = _take_due_reactions(context, active_nations)
    ai_tasks = _gather_ai_tasks(context) + reactions

    # --- 3. EXECUTE AI THREADS ---
    ai_results = await _execute_ai_tasks(context, ai_tasks, active_nations_list)

    # --- 4. STANDARD RESOLUTION (APPLY AI RESULTS) ---
    delayed_responses = [] # Store AI actions here to queue them for the next turn

    # A bloc treaty accepted last turn may still be waiting on a human member's
    # answer. Settled before this turn's offers go out, for the same reason
    # Pass 0.5 runs before Pass 1.
    ratification.process_ratifications(context)

    treaty_effects.expire_obsolete_peace(world_state.nation_data)
    _resolve_peace_choices(context)
    _open_peace_choices(context, ai_results)
    _process_queued_responses(context)
    treaty_effects.expire_obsolete_peace(world_state.nation_data)
    sent_followups = _process_pass1_immediate_actions(context)
    for task in reactions:
        _resolve_unilateral_replies(context, ai_results, active_nations_list, delayed_responses,
                                    task["sender"], task["target"], task["action"], {})
    _process_pass2_delayed_actions(context, ai_results, active_nations_list, delayed_responses, sent_followups)
    # Pass 2 has settled the messages the letter sitting answered.
    session_for(context).letter_answers = []
    _apply_delayed_responses(context, delayed_responses)
    treaty_effects.expire_obsolete_peace(world_state.nation_data)

    # --- PROCESS CLAIM QUEUES ---
    _process_claim_queues(context)
    # Direct editor/multiplayer state changes can bypass their normal mutation
    # helpers. Keep temporary diplomatic state valid even on those paths.
    guarantees.reconcile(world_state.nation_data)
    war_actions.reconcile_military_access(world_state.nation_data)
    reconcile_ai_wartime_access(context)
    military_attaches.reconcile(world_state.nation_data)
    _schedule_conflicting_ai_attache_revocations(context)
    _schedule_conflicting_ai_volunteer_send_homes(context)
