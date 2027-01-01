"""AI answers to diplomacy: collecting the tasks, the answer without a model, and the moves that a reply starts."""

from dataclasses import dataclass
from data.session_state import ANSWERING_PROPOSALS, REWRITING_REPLIES
from data.state_access import world_for, session_for
from map_logic.ai import ai_evaluation, ai_handler, ai_letters, ai_llm_runner, ai_opinion, ai_prompts, ai_settings, ai_world
import data.constants as c
from data import queries
from map_logic.diplomacy import diplomacy_lifecycle as lifecycle
from map_logic.diplomacy.diplomacy_events import log_global_event
from map_logic.diplomacy import peace_scope, war_calls
from map_logic.diplomacy.faction_actions import why_an_ai_may_not_leave
from map_logic.diplomacy.action_definitions import BILATERAL_ACTIONS, LITE_RESPONSE_KEYS, UNILATERAL_ACTIONS, handlers_for


# A war that the model pushes for while answering a proposal is filed as a request,
# and reconsidered next turn against the ordinary rules.
AI_REQUEST_REASON_LENGTH = 120


def ai_faction_offer_refusal(context, sender, target, action):
    if action in ai_opinion.FACTION_PROPOSALS:
        return ai_opinion.faction_alignment_refusal(ai_world.for_screen(context), sender, target)
    return ""


def gather_ai_tasks(context):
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


def take_due_reactions(context, active_countries):
    """Reactions owed from the previous turn, without fallen countries or human recipients."""
    players = session_for(context).active_players
    return [task for task in lifecycle.take_reactions(world_for(context).nation_data)
            if task["sender"] in active_countries and task["target"] in active_countries and task["target"] not in players]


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
            action, world=world,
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


async def execute_ai_tasks(context, ai_tasks, active_countries_list):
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
                world_state.nation_data, active_countries_list, task["target"], task["sender"],
                task["content"], human_players, my_turn_id, current_date=current_date,
                world=verdict_world)
        return ai_handler.evaluate_diplomatic_proposal(
            world_state.nation_data, world_state.map_data, active_countries_list, task["target"],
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
    # local llama3 answering twelve countries left a hundred and eighty proposals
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
    return {"skipped": "LLM batch was skipped.",
            "budget": "LLM batch reached its time limit.",
            "unaffordable": "Too little time remained to start another LLM request."
            }.get(reason, "LLM task failed before producing a reply.")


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
        threw it away for a hardcoded constant, so a country the model had just
        driven into a peace offer announced it in the same words as one running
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
    # on a country the AI might not even be able to reach. Next turn's
    # candidate generation drains this and puts it through the same
    # legality and desirability checks as everything else, so a demand
    # that survives is one the country could legitimately have made.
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
        # into a declaration on every one of that country's enemies at once.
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


def _retaliate_peace(move):
    nation_data = move.world_state.nation_data
    # You cannot stop a war you are not fighting. This branch had none of
    # the checks its neighbours above have, and get_valid_target falls back
    # to `default_target` -- the country whose message is being answered --
    # so a model reply of {"action": "PEACE_TREATY", "target": "NONE"} to a
    # faction-mate's call to arms queued a peace offer at that
    # faction-mate, in peacetime. Accepting it ran finalize_neutral, which
    # wrote a 12-turn truce, and join_faction_wars skips a truced pair --
    # so an ally silently opted out of the bloc's wars for twelve turns.
    if not peace_scope.has_settleable_war(move.country, move.target, nation_data):
        print(f"[AI GUARDRAIL] Aborting PEACE_TREATY: {move.country} is not at war with {move.target}.")
    elif not peace_scope.negotiation_role(move.country, move.target, nation_data):
        print(f"[AI GUARDRAIL] Aborting PEACE_TREATY: {move.country} may not settle with {move.target}.")
    else:
        move.queue(peace_scope.PEACE_ACTION, move.target, move.worded("PROACTIVE_PEACE_TREATY"))


def _retaliate_call_to_arms(move):
    # The one branch in this chain that checked nothing at all. Its
    # neighbours test faction, war state and negotiating rights; this queued
    # whatever the model said, so a country in no faction and at war with
    # nobody could call the player to arms, and a puppet could call its own
    # master into wars that were the master's to begin with.
    #
    # war_calls decides which of the pair the two countries' war lists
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


def process_ai_retaliation(context, active_countries_list, delayed_responses, country_name, reply_dict, default_target=None):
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
        for n in active_countries_list:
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

    # A move a country makes about itself is rate-limited against itself.
    # get_valid_target falls back to whoever the AI was answering, so keying the
    # cooldown on `act_target` made LEAVE_FACTION's limit per-interlocutor: a
    # country blocked from leaving after talking to one neighbour could leave the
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
