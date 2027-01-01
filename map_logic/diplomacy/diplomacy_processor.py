"""Diplomacy each turn: what a player may queue, the order of every step, and how each answer settles."""

from data.state_access import world_for, session_for
from map_logic.ai import ai_letters, ai_prompts
import data.constants as c
from data import queries
from map_logic.diplomacy import diplomacy_lifecycle as lifecycle
from map_logic.diplomacy import (
    ai_reply_handling,
    diplomacy_upkeep,
    faction_leadership,
    guarantees,
    military_attaches,
    order_clashes,
    peace_offer_choices,
    peace_scope,
    proposal_sending,
    puppet_actions,
    ratification,
    restrictions,
    treaty_effects,
    volunteers,
    war_actions,
    war_calls,
)
from map_logic.diplomacy.diplomacy_messages import (
    ALREADY_PENDING,
    get_pending,
    get_pending_action,
    send_message,
    forward_message,
    get_response,
    get_response_map,
    set_response,
    clear_response,
    RESPONSE_ACCEPT,
    FORWARD_ACTION,
    has_queued_forward,
    cancel_queued_forward,
    automatic_decline_text,
    send_system_notice,
    SHARED_OUTCOME_ACTION,
)
from map_logic.diplomacy.faction_actions import why_an_ai_may_not_leave
from map_logic.diplomacy.action_definitions import (
    BILATERAL_ACTIONS,
    LITE_RESPONSE_KEYS,
    REFUSAL_RESPONSE_KEYS,
    UNILATERAL_ACTIONS,
    action_display_name,
    action_offer_name,
    availability,
)
from map_logic.diplomacy import deal as deal_mod, deal_effects


def toggle_diplomacy_action(context, player_name, target_name, action_type, custom_msg="", parameters=None):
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
        proposal_sending.refund_offer_escrow(nation_data, player_name, info)

        lifecycle.remove_request(pending, target_name)
        return f"Undo {action_display_name(action_type)}"

    reason = draft_diplomacy_action(context, player_name, target_name, action_type, custom_msg, parameters=parameters)
    return reason or "Message drafted. Will send at end of turn."


def draft_diplomacy_action(context, player_name, target_name, action_type, custom_msg="", parameters=None):
    """Queue an outgoing action. Return a reason if the draft cannot be created."""
    return _submit_diplomacy_action(context, player_name, target_name, action_type, custom_msg, parameters)


def send_diplomacy_action(context, sender, target, action, custom_msg="", *, allow_member_disband=False):
    """Deliver a focus reward now. Keep the normal answer window for proposals."""
    return _submit_diplomacy_action(context, sender, target, action, custom_msg, send_now=True,
                                    allow_member_disband=allow_member_disband)


def _submit_diplomacy_action(context, player_name, target_name, action_type, custom_msg, parameters=None,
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
    if (send_now and action_type == peace_scope.PEACE_ACTION
            and not proposal_sending.prepare_peace_request(nation_data, player_name, target_name, request)):
        return ai_prompts.AI_FALLBACK_RESPONSES["PEACE_TERMS_CHANGED"]
    entry = lifecycle.put_request(nation_data, player_name, target_name, request.pop("action"), **request)
    if send_now:
        # Focuses complete after the diplomacy passes. The next pass may
        # process replies to this delivery, but must never send it again.
        if proposal_sending.send_diplomatic_request(context, player_name, target_name, entry, {}):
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
        if verdict != RESPONSE_ACCEPT and action == peace_scope.PEACE_ACTION:
            draft = get_pending(nation_data, player_name, sender_name)
            incoming = get_pending(nation_data, sender_name, player_name)
            if (draft.get("action") == peace_scope.PEACE_ACTION and draft.get("turns", 0) == 0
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
    return action_is_legal(context, sender, target, action_type)[0] and not ai_reply_handling.ai_faction_offer_refusal(context, sender, target, action_type)


def _flush_queued_ai_actions(context):
    """Turns each country's queued_ai_actions (from a follow-up action or a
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


def _process_queued_responses(context):
    """PASS 0.5: settles every queued answer to an incoming proposal (turns == 0).

    Runs ahead of Pass 1 so a deal we accepted is settled before our own fresh
    offers go out this turn. Each side's answer resolves on its own -- two
    countries answering each other never share a slot, so nothing is clobbered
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
              if orig_action == peace_scope.PEACE_ACTION else their_request.get("parameters", resp.get("parameters")))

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
        proposal_sending.refund_offer_escrow(world_state.nation_data, sender, their_request)
        if orig_action == volunteers.ACTION:
            volunteers.reject_offer(context, sender, country_name)

        send_message(context, country_name, sender, msg_text, "DIPLOMACY",
                     extra=answered, llm=wrote_it)
        proposal_sending.decline_cooldown(context, sender, country_name, orig_action)

    # Their request has now been answered either way.
    their_pending = world_state.nation_data.get(sender, {}).get("pending_diplomacy", {})
    their_entry = their_pending.get(country_name)
    if their_entry is not None and their_entry.get("action") == orig_action:
        lifecycle.remove_request(their_pending, country_name, request_id=their_entry.get("request_id"))

    # A treaty can eliminate its proposer (for example, by ceding its
    # final province).  The landless-country cleanup then removes that
    # proposer from every response map, including this one, before the
    # response pass reaches its ordinary cleanup.
    lifecycle.remove_response(responses, sender)
    return outcome


def _leadership_contest_winners(context):
    # Leadership claims that execute in this pass are a single contest. Choose
    # winners before iterating countries so dictionary order cannot hand the
    # faction to a weaker claimant first.
    leadership_claimants = []
    for country, data in world_for(context).nation_data.items():
        if not isinstance(data, dict):
            continue
        for info in data.get("pending_diplomacy", {}).values():
            if info.get("action") != "CLAIM_FACTION_LEADERSHIP":
                continue
            timer = info.get("timer", 0)
            if (0 < timer <= 1
                    or (timer <= 0 and info.get("turns", 0) == 0)):
                leadership_claimants.append(country)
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
                if action == peace_scope.PEACE_ACTION:
                    if not proposal_sending.prepare_peace_request(world_state.nation_data, country_name, target, info):
                        treaty_effects.withdraw_peace_offer(world_state.nation_data, country_name, target, info)
                        continue
                    action = info["action"]
                available = availability(context, country_name, target, action, phase="send",
                                         scripted=info.get("scripted", False))
                if not available.allowed:
                    if action == peace_scope.PEACE_ACTION:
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
                elif proposal_sending.send_diplomatic_request(context, country_name, target, info, leadership_winners):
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


def _react_to_reply(context, active_countries_list, delayed_responses, replier, sender, reply_dict):
    """Apply the opinion change and reactive move in one AI reply."""
    queries.add_opinion_change(replier, sender, reply_dict.get("opinion_change", 0),
                               world_for(context).nation_data)
    ai_reply_handling.process_ai_retaliation(context, active_countries_list, delayed_responses, replier, reply_dict, default_target=sender)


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
    proposal_sending.withdraw_offer(context, sender, target, action, request)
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
    proposal_sending.withdraw_offer(context, sender, target, action, info)
    text = automatic_decline_text(sender, target, world_for(context).nation_data)
    send_system_notice(context, sender, target, text, SHARED_OUTCOME_ACTION, related_action=action)
    proposal_sending.decline_cooldown(context, sender, target, action)


def _resolve_unilateral_replies(context, ai_results, active_countries_list, delayed_responses, sender, target, action, info):
    session_state = session_for(context)
    if action in ("DISBAND_FACTION", "LEAVE_FACTION"):
        fallback = ai_prompts.AI_FALLBACK_RESPONSES[LITE_RESPONSE_KEYS[action]]
        for member in info.get("cached_members", []):
            if member != sender and member not in session_state.active_players:
                reply_dict = ai_results.get((sender, member, action), {})
                msg_text = reply_dict.get("message", fallback)
                _react_to_reply(context, active_countries_list, delayed_responses, member, sender, reply_dict)
                send_message(context, member, sender, msg_text, "DIPLOMACY",
                             extra={"action": action, "reaction": True},
                             llm=bool(reply_dict.get("llm")), llm_diagnostic=reply_dict.get("llm_diagnostic", ""))

    elif target != sender and target not in session_state.active_players:
        reply_dict = ai_results.get((sender, target, action), {})
        message = reply_dict.get("message", ai_prompts.AI_FALLBACK_RESPONSES["GENERIC_MESSAGE"])
        _react_to_reply(context, active_countries_list, delayed_responses, target, sender, reply_dict)
        send_message(context, target, sender, message, "DIPLOMACY",
                     extra={"action": action, "reaction": True},
                     llm=bool(reply_dict.get("llm")), llm_diagnostic=reply_dict.get("llm_diagnostic", ""))


def _resolve_ai_message_reply(context, ai_results, active_countries_list, delayed_responses, sender, target):
    reply_dict = ai_results.get((sender, target, "CUSTOM_MSG"), {})
    message = reply_dict.get("message", "Message received.")
    _react_to_reply(context, active_countries_list, delayed_responses, target, sender, reply_dict)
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


def _resolve_ai_answer(context, ai_results, active_countries_list, delayed_responses, sender, target, action, info):
    reply_dict = ai_results.get((sender, target, action), {})
    accepted = reply_dict.get("accepted", False)
    message = reply_dict.get("message", ai_prompts.AI_FALLBACK_RESPONSES["TIMEOUT"])
    wrote_it = bool(reply_dict.get("llm"))

    _react_to_reply(context, active_countries_list, delayed_responses, target, sender, reply_dict)

    outcome = None
    if accepted:
        # `sender` proposed and `target` accepted,
        # mirroring the player-accepted pass above. The AI
        # wrote its own reply, so only a blocked agreement
        # replaces it.
        outcome = treaty_effects.apply_treaty_effect(
            context, action, sender, target,
            peace_scope.recorded_offer(sender, target, info, context.world.nation_data)
            if action == peace_scope.PEACE_ACTION else info.get("parameters"),
            escrow=info.pop("escrow", None), proposer_scripted=info.get("scripted", False))
        if outcome.blocked:
            message = outcome.blocked
            wrote_it = False
    else:
        proposal_sending.withdraw_offer(context, sender, target, action, info)
        proposal_sending.decline_cooldown(context, sender, target, action)

    send_message(context, target, sender, message, "DIPLOMACY",
                 extra={"action": action}, llm=wrote_it, llm_diagnostic=reply_dict.get("llm_diagnostic", ""))
    return outcome


def _resolve_awaited_action(context, ai_results, active_countries_list, delayed_responses, sender, target, action, info):
    """Settle an action in its answer turn. Return whether its request is finished."""
    is_human_target = target in session_for(context).active_players
    if action in UNILATERAL_ACTIONS:
        _resolve_unilateral_replies(context, ai_results, active_countries_list, delayed_responses,
                                    sender, target, action, info)
        return True
    if action.startswith("MSG:"):
        # The target's letter sitting may already have answered it this turn.
        if not is_human_target and not ai_letters.answered_by_letter(context, sender, target):
            _resolve_ai_message_reply(context, ai_results, active_countries_list, delayed_responses, sender, target)
        return True
    if action in BILATERAL_ACTIONS:
        if is_human_target:
            return _resolve_human_answer(context, sender, target, action, info)
        _resolve_ai_answer(context, ai_results, active_countries_list, delayed_responses, sender, target, action, info)
        return True
    return False


def _process_pass2_delayed_actions(context, ai_results, active_countries_list, delayed_responses, sent_followups=None):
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
                if _resolve_awaited_action(context, ai_results, active_countries_list, delayed_responses,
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
    """Converts the proposals process_ai_retaliation queued up (like war
    declarations) into normal pending_diplomacy actions for next turn."""
    world_state = world_for(context)
    for sender, receiver, act, tns, msg in delayed_responses:
        if (restrictions.faction_request_block_reason(act, sender, receiver, world_state.nation_data)
                or ai_reply_handling.ai_faction_offer_refusal(context, sender, receiver, act)):
            continue
        pd = world_state.nation_data.get(sender, {}).setdefault("pending_diplomacy", {})
        if receiver not in pd or pd[receiver].get("turns", 0) == 0:
            lifecycle.put_request(world_state.nation_data, sender, receiver, act, turns=tns, message=msg)


async def process_diplomacy_turn(context):
    with deal_effects.turn_economies():
        await _process_diplomacy_turn(context)


async def _process_diplomacy_turn(context):
    world_state = world_for(context)
    lifecycle.normalize_diplomacy_channels(world_state.nation_data)
    treaty_effects.expire_obsolete_peace(world_state.nation_data)
    # Close blocked offers before the turn changes truce and restriction lengths.
    _close_obsolete_requests(context)
    diplomacy_upkeep.decay_modifiers_and_truces(context)
    volunteers.tick(context)
    diplomacy_upkeep.end_conflicting_support(context)
    # Ages every faction member's claim on the leadership. Before anything acts,
    # so the button a player sees, the number an AI decides on and the state a
    # claim executes against are one measurement rather than three.
    faction_leadership.tick(context, context.ai_world)
    _flush_queued_ai_actions(context)

    # --- 0. FIND ALIVE COUNTRIES ---
    active_countries = queries.get_politically_active_countries(
        world_state.map_data, world_state.nation_data)
    active_countries_list = sorted(list(active_countries))

    # --- 1. SIMULTANEOUS ACTION CLASH RESOLUTION ---
    order_clashes.resolve_simultaneous_clashes(context)
    _close_obsolete_requests(context)

    # --- 2. GATHER AI TASKS ---
    reactions = ai_reply_handling.take_due_reactions(context, active_countries)
    ai_tasks = ai_reply_handling.gather_ai_tasks(context) + reactions

    # --- 3. EXECUTE AI THREADS ---
    ai_results = await ai_reply_handling.execute_ai_tasks(context, ai_tasks, active_countries_list)

    # --- 4. STANDARD RESOLUTION (APPLY AI RESULTS) ---
    delayed_responses = [] # Store AI actions here to queue them for the next turn

    # A bloc treaty accepted last turn may still be waiting on a human member's
    # answer. Settled before this turn's offers go out, for the same reason
    # Pass 0.5 runs before Pass 1.
    ratification.process_ratifications(context)

    treaty_effects.expire_obsolete_peace(world_state.nation_data)
    peace_offer_choices.resolve_peace_choices(context)
    peace_offer_choices.open_peace_choices(context, ai_results)
    _process_queued_responses(context)
    treaty_effects.expire_obsolete_peace(world_state.nation_data)
    sent_followups = _process_pass1_immediate_actions(context)
    for task in reactions:
        _resolve_unilateral_replies(context, ai_results, active_countries_list, delayed_responses,
                                    task["sender"], task["target"], task["action"], {})
    _process_pass2_delayed_actions(context, ai_results, active_countries_list, delayed_responses, sent_followups)
    # Pass 2 has settled the messages the letter sitting answered.
    session_for(context).letter_answers = []
    _apply_delayed_responses(context, delayed_responses)
    treaty_effects.expire_obsolete_peace(world_state.nation_data)

    # --- PROCESS CLAIM QUEUES ---
    diplomacy_upkeep.process_claim_queues(context)
    # Direct editor/multiplayer state changes can bypass their normal mutation
    # helpers. Keep temporary diplomatic state valid even on those paths.
    guarantees.reconcile(world_state.nation_data)
    war_actions.reconcile_military_access(world_state.nation_data)
    diplomacy_upkeep.reconcile_ai_wartime_access(context)
    military_attaches.reconcile(world_state.nation_data)
    diplomacy_upkeep.schedule_conflicting_support_ends(context)
