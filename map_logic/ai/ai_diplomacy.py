from data.session_state import TURN_PHASES
from data.state_access import world_for, session_for
from map_logic.diplomacy import diplomacy_lifecycle as lifecycle
from collections import namedtuple
from map_logic.ai import (ai_candidates, ai_director, ai_evaluation,
                          ai_foreign_support, ai_handler, ai_letters, ai_llm_runner, ai_opinion,
                          ai_personality, ai_politics, ai_prompts, ai_settings, ai_unit_eval, ai_world)
from map_logic import scenario_options
from map_logic.diplomacy import diplomacy_events, faction_leadership, war_actions, war_calls
from data import queries
import data.constants as c
from map_logic.ai import ai_tuning

from map_logic.diplomacy import (
    peace_scope,
    deal as deal_mod,
    military_attaches,
    volunteers,
    war_score,
)


def _longest_waiting_first(context, jobs):
    """Puts whoever has gone longest without the model at the front of the queue.

    The batch runs in list order, and that order was nation_data's -- the
    scenario file's -- so it never varied. Whenever the turn budget could not
    cover every country (one thread and a local model is enough to do that with
    a single call), the same country won every turn and the rest were never
    consulted once: the loading bar promised twelve, but the German Reich, the
    first major power in the file, took the whole budget on turn after turn.

    The stamp lives in nation_data, so it is saved and restored with everything
    else, and a country that has never been consulted sorts first.
    """
    world_state = world_for(context)
    turn = queries.get_total_turns(world_state.time_manager)

    def waited(choice):
        stamp = world_state.nation_data.get(choice["nation"], {}).get("llm_last_turn")
        return (0 if stamp is None else 1, stamp or 0, choice["nation"])

    ordered = sorted(jobs, key=waited)
    for choice in ordered:
        choice["_turn"] = turn
    return ordered


def start_proactive_llm_tasks(context):
    """Sends the director requests. Returns the batch, or None with none to send.

    Each country's leader chooses from the options its staff prepared: one
    request per country, carrying that country's whole menu, and the same reply
    supplies the wording. Everything on a menu was built by the ordinary rules,
    so a reply can only pick something the heuristic layer already judged legal.
    A country with nothing to choose between is not asked at all.

    prepare_turn calls this and finish_proactive_llm_tasks separately, with
    research, economy and movement between them.

    Every prompt is built here, on the turn's own thread, before any request
    goes out. The workers then only wait on the provider, so they never read
    nation_data while the rule-based passes after this change it.
    """
    world_state = world_for(context)
    session_state = session_for(context)
    pending_choices = session_state.proactive_choices or []

    if not pending_choices:
        session_state.progress["proactive_llm_tasks"].total = 0
        session_state.progress["proactive_llm_tasks"].completed = 0
        return None

    world = ai_world.for_screen(context)
    mode = ai_settings.get_ai_mode()

    def consulted(choice):
        # The immersion question comes first now: it is what decides whether
        # this country's words are meant to be written at all, and a forced
        # choice still wants them written.
        if mode == "OFF":
            return False
        wants_prose = not ai_evaluation._use_canned_reply(
            mode, ai_settings.get_ai_immersion_level(), is_ai_to_ai=True,
            has_custom_msg=False, country=choice["nation"], world=world)
        return wants_prose and ai_director.should_consult(choice["candidates"], wants_prose)

    jobs = [choice for choice in pending_choices if consulted(choice)]
    jobs = _longest_waiting_first(context, jobs)

    session_state.progress["proactive_llm_tasks"].total = len(jobs)
    session_state.progress["proactive_llm_tasks"].completed = 0
    ai_llm_runner.show_progress(session_state, "proactive_llm_tasks")

    my_turn_id = ai_handler.CURRENT_TURN_ID
    active_countries = set(queries.get_living_countries(world_state.map_data))
    current_date = world_state.time_manager.get_date_string()

    for choice in jobs:
        country = choice["nation"]
        note = (f"Your temperament: "
                f"{ai_personality.describe(world_state.nation_data, country, world_state.scenario_settings)}.\n")
        # What the leader wrote down at its desk this turn or before: its view
        # of the others and what it means to do. Proposals are where those
        # plans become real, so they are decided with it in view.
        plans = ai_letters.notebook(world_state.nation_data, country)
        if plans:
            note += f"Your private notebook, which only you read:\n{plans}\n"
        system, user = ai_director.build_prompt(
            world, country, choice["candidates"], ai_tuning.AI_MAX_ACTIONS_PER_TURN, note,
            nation_data=world_state.nation_data)
        world_context = ai_evaluation.get_world_context(
            world_state.nation_data, active_countries, country, current_date=current_date,
            world=world)
        choice["_prompt"] = (system, f"{world_context}\n{user}")
        choice["_schema"] = ai_director.reply_schema(choice["candidates"],
                                                     ai_tuning.AI_MAX_ACTIONS_PER_TURN)

    def call(choice):
        system, user = choice["_prompt"]
        return ai_handler._run_provider(mode, system, user, my_turn_id, None, raw=True,
                                        schema=choice["_schema"])

    def record(choice, reply):
        # Stamped whether or not the reply was usable: the country cost a call
        # and had its turn at the model, so it goes to the back of the queue
        # either way. Stamping only on success would let a country whose
        # provider keeps erroring monopolise the front of the line.
        world_state.nation_data.setdefault(choice["nation"], {})["llm_last_turn"] = choice["_turn"]
        if not isinstance(reply, dict) or reply.get("error"):
            return
        chosen, messages = ai_director.parse(reply, choice["candidates"],
                                             ai_tuning.AI_MAX_ACTIONS_PER_TURN,
                                             choice["nation"], world_state.nation_data)
        choice["chosen"] = chosen
        choice["messages"] = messages

    def record_fallback(choice):
        pass    # already holds the heuristic's own pick

    count = ai_llm_runner.make_progress_counter(context, "proactive_llm_tasks")

    if not jobs:
        return None
    return ai_llm_runner.start_llm_batch(
        jobs, call, record, record_fallback,
        on_progress=count,
        should_abort=lambda: session_state.force_skip_llm,
        max_workers=queries.get_ai_threads(),
        phase=TURN_PHASES["proactive_llm_tasks"],
        describe=lambda choice: queries.get_country_display_name(
            choice["nation"], world_state.nation_data))


async def finish_proactive_llm_tasks(context, batch):
    """Records the director's answers and carries out every country's choices.

    `batch` is what start_proactive_llm_tasks returned. A country whose answer
    did not come back keeps the heuristic's own pick.
    """
    session_state = session_for(context)
    pending_choices = session_state.proactive_choices or []

    if batch is not None:
        ai_llm_runner.show_progress(session_state, "proactive_llm_tasks")
        outcome = await batch.collect()
        ai_llm_runner.report_unserved(context, outcome, TURN_PHASES["proactive_llm_tasks"])

    for choice in pending_choices:
        _execute_candidates(context, choice["nation"], choice["pending"],
                            choice["chosen"], choice.get("messages"))

    session_state.proactive_choices = []

def process_basic_proactive_ai(context):
    """Hardcoded basic logic for AI to declare war for cores and join faction wars."""
    # This pass queues diplomacy and revokes lapsed military access, but never
    # moves a country between factions, alliances or imperial families -- so the
    # membership half of the diplomatic picture can be resolved once up front.
    # Access itself stays live, since section 0.5 below revokes it as it goes.
    world = world_for(context)
    # The proposal pass can change access and claims. Ownership, cores,
    # buildings and prewar records stay fixed until proposals resolve.
    with (queries.diplomacy_snapshot(freeze_access=False),
          deal_mod.index_deal_land(world.map_data, world.nation_data)):
        _run_basic_proactive_ai(context)


#: One row per proposal the AI opens on its own initiative.
#: fallback_key  -- entry in ai_prompts.AI_FALLBACK_RESPONSES
#: fallback      -- the same line again, so a mod that trims that table gets a
#:                  sensible message instead of a KeyError. Two of the seven
#:                  sections used to index the table directly and would crash.
#: queued_message-- overrides what is stored on the queued action itself; only
#:                  a war declaration uses it, to name the wargoal. The words
#:                  the leader says then ride on the entry's `prose` instead,
#:                  since `message` is taken -- see _queue_proactive_proposal
#: cooldown      -- whether queueing also starts a cooldown against the target
ProactiveProposal = namedtuple("ProactiveProposal",
                               "fallback_key fallback queued_message cooldown")

PROACTIVE_PROPOSALS = {
    "JOIN_FACTION_REQ": ProactiveProposal(
        "PROACTIVE_JOIN_FACTION",
        "Our enemies are aligned, let us join your faction to stand against them.",
        None, False),
    "CREATE_FACTION": ProactiveProposal(
        "PROACTIVE_CREATE_FACTION", "We propose establishing a new faction together.",
        None, False),
    "CALL_TO_ARMS": ProactiveProposal(
        "PROACTIVE_CALL_TO_ARMS", "We request your aid in our ongoing conflicts!",
        None, False),
    "REQ_MILITARY_ACCESS": ProactiveProposal(
        "PROACTIVE_REQ_MILITARY_ACCESS",
        "As we both fight against a common foe, we request military access through your territory.",
        None, False),
    "JOIN_WARS": ProactiveProposal(
        "PROACTIVE_JOIN_WAR", "May we join you in your war?", None, False),
    "WAR_DECLARATION": ProactiveProposal(
        "PROACTIVE_DECLARE_WAR", "Your occupation of our rightful territory ends now!",
        c.WARGOAL_TAKE_CLAIMS, True),
    # The three below are actions the AI could receive and answer but never
    # once send. It has never offered peace, never invited anyone into its own
    # faction, and never proposed a trade.
    "PEACE_TREATY": ProactiveProposal(
        "PROACTIVE_PEACE_TREATY", "This war has cost us both too much. We propose terms.",
        None, False),
    "FACTION_INVITE": ProactiveProposal(
        "PROACTIVE_FACTION_INVITE", "Our cause would be stronger with you in it. Join us.",
        None, False),
    # Cooldown on the way out, unlike the other proposals. An accepted trade
    # never records one -- cooldowns are stamped when a proposal is refused --
    # so a pair that gets on well would otherwise trade every single turn
    # forever, which in a 20-turn run came to 84 offers.
    "TRADE": ProactiveProposal(
        "PROACTIVE_TRADE", "We propose an exchange to the benefit of us both.",
        None, True),
    # Self-targeted, like LEAVE_FACTION and DISBAND_FACTION -- there is no one
    # to negotiate with, so this only exists so _queue_proactive_proposal has
    # a spec to look up. Its key is also the announcement key in
    # action_definitions.py so a claim reads the same whether the AI or the
    # player made it.
    "CLAIM_FACTION_LEADERSHIP": ProactiveProposal(
        "PROACTIVE_CLAIM_LEADERSHIP",
        "The pact needs a stronger hand at its head. It will be ours.",
        None, False),
    military_attaches.ACTION: ProactiveProposal(
        "PROACTIVE_SEND_MILITARY_ATTACHE", "We request to send a military attaché to observe your war.",
        None, False),
    volunteers.ACTION: ProactiveProposal(
        "PROACTIVE_SEND_VOLUNTEERS", "Some of our soldiers want to fight beside yours.",
        None, False),
    # The cooldown stops a new offer to a host just after a recall.
    volunteers.RECALL_ACTION: ProactiveProposal(
        "PROACTIVE_RECALL_VOLUNTEERS", "We are recalling our volunteer divisions.",
        None, True),
}


def proposal_line(world, nation_data, ai_country, target, action, enemy=None):
    """What ai_country says to target when it raises `action` and no model wrote the words.

    Formal proposals and the letters that discuss them (ai_letters) share these lines.
    """
    spec = PROACTIVE_PROPOSALS[action]
    # Who it is being said to decides how it is said: a country that knows it is
    # outmatched declares war differently from one that knows it is not.
    # An access request's {enemy} names the war it is for: a bare "we share an
    # enemy" left Italy to guess, and it guessed its own war. A line that needs
    # it and has none falls back to the spec's plain sentence.
    line = ai_prompts.resolve(spec.fallback_key, sender=ai_country, target=target, nation_data=nation_data,
                              world=world, default=spec.fallback, fmt={"enemy": enemy} if enemy else None)
    return spec.fallback if "{enemy}" in line else line


def _queue_proactive_proposal(context, pending, ai_country, target, action,
                              context_target=None, parameters=None, message=None, details=""):
    """Queues one AI-initiated proposal and books the job that writes its text.

    `details` follows the leader's words, for facts of the offer that they can leave out.

    Every section of the proactive pass builds the same three things -- the
    prompt context, the entry in pending_diplomacy, and the proactive_llm_tasks
    job -- and every difference between them that actually matters is a column
    of PROACTIVE_PROPOSALS.
    """
    world_state = world_for(context)
    spec = PROACTIVE_PROPOSALS[action]
    fallback = proposal_line(ai_world.for_screen(context), world_state.nation_data, ai_country, target, action,
                             enemy=context_target if action == "REQ_MILITARY_ACCESS" else None)

    # What the leader actually says. For every action but one this is also what
    # gets queued, so it was written straight into `message` and nowhere else.
    #
    # A war declaration is the exception: its queued `message` is the wargoal
    # the rules act on, so it takes that slot and the words had nowhere to go.
    # Both the model's line and the situational fallback computed just above
    # were therefore dropped on the floor for the one action a player is most
    # likely to be reading -- every declaration in the game arrived as the same
    # hardcoded sentence, and the nine PROACTIVE_DECLARE_WAR lines in
    # ai_responses.json had never been used once.
    words = message.strip() if message and message.strip() else fallback
    if details:
        words = f"{words} {details}"
    entry = {
        "action": action,
        "turns": 0,
        "message": spec.queued_message or words,
        "prose": words,
        # The model's line and the canned one used to land in `message`
        # indistinguishably, which is the whole reason nothing downstream could
        # tell a leader's own words from the table's.
        "llm": bool(message and message.strip()),
    }
    if parameters:
        entry["parameters"] = parameters
    lifecycle.put_request_in_channel(pending, target, **entry)

    if spec.cooldown:
        queries.set_ai_diplo_cooldown(ai_country, target, action, world_state.nation_data)


def _execute_candidates(context, ai_country, pending, candidates, messages=None):
    """Turns the chosen candidates into queued proposals.

    `messages` is the leader's own wording per candidate index, when one was
    generated; without it each proposal carries its canned line, which is what
    happens with the model off or after a Force Skip.
    """
    messages = messages or {}
    nation_data = world_for(context).nation_data
    for candidate in candidates:
        # A province may be in only one open offer, as for a player.
        if deal_mod.promised_elsewhere(candidate.payload.get("parameters"), candidate.target,
                                       pending, nation_data):
            continue
        parameters, details = candidate.payload.get("parameters"), ""
        if candidate.action == volunteers.ACTION:
            if ai_foreign_support.going_to_war(pending, candidates):
                continue
            parameters = ai_foreign_support.reserve_volunteers(context, ai_country, candidate.target)
            if parameters is None:
                continue
            details = volunteers.offer_summary(parameters)
        _queue_proactive_proposal(
            context, pending, ai_country, candidate.target, candidate.action,
            context_target=candidate.payload.get("context_target"),
            parameters=parameters,
            message=messages.get(candidate.cid), details=details)


def _decrement_diplo_cooldowns(data):
    """Section 0: ages down (and cleans up) this country's per-target action cooldowns."""
    if "diplo_cooldowns" in data:
        for target, actions in list(data["diplo_cooldowns"].items()):
            for act, cd in list(actions.items()):
                if cd > 0:
                    actions[act] -= 1
                elif cd == 0:
                    # Clean up finished cooldowns
                    del actions[act]
            if not actions:
                del data["diplo_cooldowns"][target]


def _may_settle(nation_data, ai_country, enemy):
    return (peace_scope.has_settleable_war(ai_country, enemy, nation_data)
            and queries.can_negotiate_peace(enemy, ai_country, nation_data))


def _white_peace_terms(context, ai_country, enemy):
    return _peace_deal(context, ai_country, enemy, [deal_mod.white_peace()])


def _victors_terms(context, ai_country, enemy, leverage):
    """What a country holding enemy ground asks for, sized to the hand it holds.

    Every province on the table is one this side is standing on, which is both
    the obvious demand and the one most likely to be agreed to, since occupied
    land is already discounted at the table.

    How much of it depends on leverage, and asking for *nothing* is no longer
    one of the answers while we hold anything. It used to be: below
    AI_PEACE_DEMAND_LEVERAGE this returned a bare white peace, and a white peace
    hands every unnamed occupied province back to its pre-war owner
    (deal_effects.restore_occupied). So a bloc leader signing on behalf of a
    member gave away that member's conquests without either of them asking for
    a thing -- France took Switzerland down to its last province and Russia
    handed all four back, which is saves/FRANCE JUST LET SWITZERLAND GO.

    At AI_PEACE_DEMAND_LEVERAGE and above it asks for everything it holds.
    Below, it asks for that share of it, most valuable tiles first, so a narrow
    winner comes away with something rather than gambling the lot on terms it
    would only be refused for. A side that is genuinely losing scales to nothing
    and offers the status quo, which is what suing for peace is supposed to be.
    """
    clauses = _victors_clauses(context, ai_country, enemy, leverage)
    if not clauses:
        return _white_peace_terms(context, ai_country, enemy)
    return _peace_deal(context, ai_country, enemy, clauses)


def _puppet_terms(context, ai_country, enemy):
    """Terms that end the war with `enemy` as this country's puppet, or None when it wants something else.

    All land that our side holds goes back to `enemy`, because a country that is
    asked for its independence gives up no land on top of it. So we ask only for
    a country that is nearly beaten and whose land we mostly do not claim, and
    only when nobody but the two of us loses anything that an army took.
    """
    world_state = world_for(context)
    data = world_state.nation_data
    if data[ai_country].get("master") or data[enemy].get("master") or peace_scope.departing_member(ai_country, enemy, data) == ai_country:
        return None
    terms = _peace_deal(context, ai_country, enemy, [deal_mod.puppet_clause(ai_country, enemy)])
    mine, theirs = terms["sides"]["a"], terms["sides"]["b"]
    if (peace_scope.war_age(terms, ai_country, enemy, data) < ai_tuning.MIN_TURNS_FOR_PEACE
            or deal_mod.occupied_fraction(terms, enemy, world_state.map_data, data, whole_side=False) < ai_tuning.AI_PUPPET_MIN_OCCUPATION
            or any(owner != enemy or holder != ai_country for owner, holder in _held_provinces(context, mine, theirs))):
        return None
    homelands = deal_mod.homelands(world_state.map_data, data).provinces.get(enemy, {})
    homeland = [province for provinces in homelands.values() for province in provinces]
    claims = set(data[ai_country].get("claims", []))
    claimed = sum(province["id"] in claims or ai_country in province.get("cores", []) for province in homeland)
    return terms if claimed <= ai_tuning.AI_PUPPET_MAX_CLAIMED_SHARE * len(homeland) else None


def _peace_deal(context, ai_country, enemy, clauses):
    """These clauses as a peace between the two blocs, membership cost included."""
    world_state = world_for(context)
    mine, theirs = peace_scope.deal_sides(ai_country, enemy, world_state.nation_data)
    agreement = deal_mod.new(deal_mod.KIND_PEACE, mine, theirs, clauses)
    return peace_scope.with_separate_peace_cost(agreement, ai_country, enemy, world_state.nation_data)


def _held_provinces(context, holder_side, original_side):
    """{(pre-war owner, holder): [province]} for land `holder_side` holds of `original_side`."""
    world_state = world_for(context)
    homelands = deal_mod.homelands(world_state.map_data, world_state.nation_data).provinces
    holders = set(holder_side)
    return {(was, holder): provinces for was in original_side
            for holder, provinces in homelands.get(was, {}).items() if holder in holders}


def _victors_clauses(context, ai_country, enemy, leverage):
    """The tile clauses _victors_terms asks for; empty when it asks for nothing."""
    world_state = world_for(context)

    mine, theirs = peace_scope.deal_sides(ai_country, enemy, world_state.nation_data)

    # Every province considered here is one we are standing on, so the reach
    # rule (deal_effects.prune, map_logic/diplomacy/reach.py) can never strike
    # one of these out -- you can always reach the ground your army is on. The
    # AI is held to that rule at execution like everybody else; it simply has no
    # way of proposing something that breaks it.
    holdings = _held_provinces(context, mine, theirs)
    if not holdings:
        return []

    share = min(1.0, max(0.0, leverage) / ai_tuning.AI_PEACE_DEMAND_LEVERAGE)
    # Ahead on the war and standing on their soil: whatever the arithmetic says,
    # at least one province is asked for. Handing the lot back is not a position.
    floor = 1 if leverage > 0.5 else 0

    clauses = []
    for (loser, winner), provs in sorted(holdings.items()):
        # Most valuable first, so a partial demand keeps the ground worth
        # keeping rather than whichever tiles happened to come out of map_data
        # in order. Sorted by id underneath so the ask is reproducible.
        ranked = sorted(provs, key=lambda p: (-deal_mod.tile_value(p), str(p["id"])))
        wanted = max(floor, int(share * len(ranked)))
        if wanted:
            clauses.append(deal_mod.tiles_clause(
                loser, winner, [p["id"] for p in ranked[:wanted]]))
    return clauses


def _seek_peace_if_unreachable(bag, context, ai_country, my_enemies, active_countries, world):
    """Consider settlement when none of the covered fronts can be reached."""
    world_state = world_for(context)
    data = world_state.nation_data
    for enemy in my_enemies:
        if enemy not in active_countries or not _may_settle(data, ai_country, enemy):
            continue
        mine, theirs = peace_scope.deal_sides(ai_country, enemy, data)
        if any(world.can_reach_enemy_front(ours, foe) for ours in mine for foe in theirs
               if queries.are_at_war(ours, foe, data)):
            continue
        scope = _white_peace_terms(context, ai_country, enemy)
        leverage = war_score.for_treaty(context, ai_country, scope, world, viewer=ai_country)["mine"]
        appetite = ai_opinion.peace_appetite(world, ai_country, enemy, world_state.scenario_settings, agreement=scope)
        _add_peace_offer(bag, context, ai_country, enemy,
                         _proactive_peace_terms(context, ai_country, enemy, appetite, leverage),
                         ai_tuning.AI_SCORE_PEACE_UNREACHABLE,
                         "none of the fronts covered by the treaty can be reached", world)


def _concession_terms(context, ai_country, enemy, appetite, leverage):
    """Offer occupied territory in ascending order of value."""
    world_state = world_for(context)
    mine, theirs = peace_scope.deal_sides(ai_country, enemy, world_state.nation_data)

    span = max(1e-9, 1.0 - ai_tuning.AI_PEACE_OFFER_THRESHOLD)
    share = min(1.0, max(0.0, (appetite - ai_tuning.AI_PEACE_OFFER_THRESHOLD) / span))

    lost = [(was, holder, prov)
            for (was, holder), provs in _held_provinces(context, theirs, mine).items()
            for prov in provs]
    lost.sort(key=lambda item: (deal_mod.tile_value(item[2]), str(item[2]["id"])))
    clearly_losing = leverage <= ai_tuning.AI_PEACE_CONCESSION_LEVERAGE
    if clearly_losing and share:
        share += (1.0 - share) * share * (1.0 - leverage)
    budget = share * sum(deal_mod.tile_value(prov) for _, _, prov in lost)
    conceded = {}
    for was, holder, prov in lost:
        value = deal_mod.tile_value(prov)
        if value > budget and (conceded or not clearly_losing):
            break
        conceded.setdefault((was, holder), []).append(prov["id"])
        budget -= value

    clauses = _victors_clauses(context, ai_country, enemy, leverage)
    clauses += [deal_mod.tiles_clause(was, holder, ids)
                for (was, holder), ids in sorted(conceded.items())]
    if not clauses:
        return _white_peace_terms(context, ai_country, enemy)
    return _peace_deal(context, ai_country, enemy, clauses)


def _proactive_peace_terms(context, ai_country, enemy, appetite, leverage):
    if (appetite >= ai_tuning.AI_PEACE_OFFER_THRESHOLD
            or leverage <= ai_tuning.AI_PEACE_CONCESSION_LEVERAGE):
        return _concession_terms(context, ai_country, enemy, appetite, leverage)
    return _victors_terms(context, ai_country, enemy, leverage)


def _add_peace_offer(bag, context, ai_country, enemy, terms, score, reason, world, *, initiative=False):
    data = world_for(context).nation_data
    if not ai_candidates.not_on_cooldown(data, ai_country, enemy, peace_scope.PEACE_ACTION):
        return
    if not _offer_is_viable(context, ai_country, enemy, terms, world):
        # A losing side may still be able to afford the smallest concession.
        smaller = _proactive_peace_terms(context, ai_country, enemy, ai_tuning.AI_PEACE_OFFER_THRESHOLD,
                                        war_score.for_treaty(context, ai_country, terms, world, viewer=ai_country)["mine"])
        if smaller == terms or not _offer_is_viable(context, ai_country, enemy, smaller, world):
            return
        terms = smaller
    add = bag.add_initiative if initiative else bag.add
    add(ai_candidates.make(peace_scope.PEACE_ACTION, enemy, score, reason, parameters=terms))


def _offer_is_viable(context, ai_country, enemy, terms, world):
    """Whether this country would sign these peace terms itself.

    ai_opinion.peace_verdict from its own side, on its own reading of the war.
    The other side's verdict is that side's private business and is never
    read: each country decides from what it knows, so two countries at war
    rarely reach the same conclusion on the same turn.
    """
    settings = world_for(context).scenario_settings
    return ai_opinion.peace_verdict(world, ai_country, enemy, terms, settings).accepted


def _offer_peace_when_losing(bag, context, ai_country, my_enemies, active_countries, world):
    """Sue for peace when the AI wants out, or the member qualifies to leave its faction."""
    world_state = world_for(context)
    data = world_state.nation_data
    for enemy in my_enemies:
        if enemy not in active_countries or not _may_settle(data, ai_country, enemy):
            continue
        scope = _white_peace_terms(context, ai_country, enemy)
        appetite = ai_opinion.peace_appetite(world, ai_country, enemy, world_state.scenario_settings, agreement=scope)
        if (peace_scope.departing_member(ai_country, enemy, data) != ai_country
                and appetite < ai_tuning.AI_PEACE_OFFER_THRESHOLD):
            continue
        leverage = war_score.for_treaty(context, ai_country, scope, world, viewer=ai_country)["mine"]
        _add_peace_offer(bag, context, ai_country, enemy, _concession_terms(context, ai_country, enemy, appetite, leverage),
                         appetite, f"this war with {enemy} is going badly", world)


def _offer_terms_when_winning(bag, context, ai_country, my_enemies, active_countries, world):
    """Ask a nearly beaten enemy to become a puppet, or offer to secure occupied territory, when the AI is ahead."""
    world_state = world_for(context)
    data = world_state.nation_data
    for enemy in my_enemies:
        if enemy not in active_countries or not _may_settle(data, ai_country, enemy):
            continue
        scope = _white_peace_terms(context, ai_country, enemy)
        leverage = war_score.for_treaty(context, ai_country, scope, world, viewer=ai_country)["mine"]
        if leverage <= 0.5 or ai_opinion.peace_appetite(
                world, ai_country, enemy, world_state.scenario_settings, agreement=scope) >= ai_tuning.AI_PEACE_OFFER_THRESHOLD:
            continue
        puppet_terms = _puppet_terms(context, ai_country, enemy)
        # Not weighed by _offer_is_viable: that compares terms with the land a longer
        # war would win, and a winner never stops a small war by that measure.
        if puppet_terms is not None and ai_candidates.not_on_cooldown(data, ai_country, enemy, "PEACE_TREATY"):
            bag.add(ai_candidates.make("PEACE_TREATY", enemy, ai_tuning.AI_PEACE_OFFER_THRESHOLD,
                                       "they are nearly beaten, and a puppet is worth more to us than their ruins", parameters=puppet_terms))
            continue
        _add_peace_offer(bag, context, ai_country, enemy, _victors_terms(context, ai_country, enemy, leverage),
                         ai_tuning.AI_PEACE_OFFER_THRESHOLD, "these terms secure our gains", world)


def _prefer_bloc_peace(candidates, country, data):
    bloc_wars = set()
    for candidate in candidates:
        if (candidate.action == peace_scope.PEACE_ACTION
                and not ai_candidates.is_initiative(candidate)
                and peace_scope.negotiation_role(country, candidate.target, data) == peace_scope.BLOC_LEADER):
            bloc_wars.update(peace_scope.live_war_pairs(candidate.payload["parameters"], data))
    return [candidate for candidate in candidates
            if candidate.action != peace_scope.PEACE_ACTION
            or peace_scope.negotiation_role(country, candidate.target, data) != peace_scope.MEMBER_SEPARATE_PEACE
            or not (bloc_wars & peace_scope.live_war_pairs(candidate.payload["parameters"], data))]


def _seek_defensive_faction(bag, context, ai_country, pending, my_enemies, active_countries, world):
    """Section 1.5: an unaligned country at war looks for a faction to join, or
    else another unaligned co-belligerent to found one with."""
    world_state = world_for(context)
    # Prevent sending multiple faction requests
    has_pending_faction_req = False
    for target_country, info in pending.items():
        if isinstance(info, dict) and info.get("action") in ["CREATE_FACTION", "JOIN_FACTION_REQ"]:
            has_pending_faction_req = True
            break

    if has_pending_faction_req:
        return

    nation_data = world_state.nation_data
    # Somebody we are ALSO at war with is not a co-belligerent, whatever else
    # they are fighting. Without that test, a country would ask to join the
    # faction of a country it was currently fighting, and settle_with_faction
    # would white-peace the war on the way in.
    co_belligerents = {other for enemy in my_enemies for other in queries.get_enemies(enemy, nation_data)
                       if other != ai_country and other in active_countries and other not in my_enemies}
    # In a faction, its leader is who we talk to. Outside one, they could found a faction with us.
    potential_leaders, potential_partners = set(), set()
    for other in co_belligerents:
        faction = queries.get_country_faction(other, nation_data)
        contact = queries.get_faction_leader(faction, nation_data) if faction else other
        if contact in active_countries and not ai_opinion.faction_alignment_refusal(world, ai_country, contact):
            (potential_leaders if faction else potential_partners).add(contact)

    if potential_leaders:
        # Ask whichever leader we would most like to stand with, rather than
        # whichever happened to be found first.
        target_leader = max(potential_leaders,
                            key=lambda n: (ai_opinion.alliance_appetite(
                                world, ai_country, n, world_state.scenario_settings), n))
        # A puppet has no alignment to seek -- it holds whatever its master
        # holds. Founding one is a different act and stays available:
        # finalize_create_faction redirects to the master and makes it the
        # leader, so the result is a bloc the overlord is actually in, not a
        # subject aligned somewhere its master is not.
        if (queries.can_choose_own_faction(ai_country, world_state.nation_data)
                and ai_candidates.not_on_cooldown(world_state.nation_data, ai_country,
                                                  target_leader, "JOIN_FACTION_REQ")):
            bag.add(ai_candidates.make(
                "JOIN_FACTION_REQ", target_leader,
                max(ai_tuning.AI_SCORE_DEFENSIVE_FACTION,
                    ai_opinion.alliance_appetite(world, ai_country, target_leader,
                                                 world_state.scenario_settings)),
                "we are at war and alone, and they already fight our enemies"))
        return

    if potential_partners:
        target_partner = max(potential_partners,
                             key=lambda n: (ai_opinion.alliance_appetite(
                                 world, ai_country, n, world_state.scenario_settings), n))
        if ai_candidates.not_on_cooldown(world_state.nation_data, ai_country, target_partner, "CREATE_FACTION"):
            bag.add(ai_candidates.make(
                "CREATE_FACTION", target_partner,
                max(ai_tuning.AI_SCORE_DEFENSIVE_FACTION,
                    ai_opinion.alliance_appetite(world, ai_country, target_partner,
                                                 world_state.scenario_settings)),
                "neither of us has allies and we fight the same enemy"))


def _call_faction_to_arms(bag, context, ai_country, my_faction, active_countries, world):
    """Section 2: asks a faction-mate to join a war of ours they aren't already in."""
    world_state = world_for(context)
    faction_members = queries.get_faction_members(my_faction, world_state.nation_data)
    for member in faction_members:
        if member == ai_country or member not in active_countries or world_state.nation_data[member].get("master"):
            continue

        # war_calls owns this question, so the pass that *sends* the message,
        # the guardrail that vets one from a model, and join_faction_wars, which
        # actually carries it out, all agree about what counts. They did not: a
        # truce recorded on only one of the two countries passed the test here and
        # failed it in join_faction_wars, so the call was made, answered, and
        # then quietly did nothing.
        unshared_wars = [e for e in war_calls.unshared_wars(ai_country, member,
                                                            world_state.nation_data)
                         if e in active_countries]

        if unshared_wars:
            if ai_candidates.not_on_cooldown(world_state.nation_data, ai_country, member, "CALL_TO_ARMS"):
                # More urgent the worse the war is going.
                urgency = ai_opinion.peace_appetite(world, ai_country, unshared_wars[0],
                                                    world_state.scenario_settings)
                bag.add(ai_candidates.make(
                    "CALL_TO_ARMS", member,
                    ai_tuning.AI_SCORE_CALL_TO_ARMS + (1.0 - ai_tuning.AI_SCORE_CALL_TO_ARMS) * urgency,
                    f"they are sworn to our faction and we are fighting {unshared_wars[0]} alone",
                    context_target=unshared_wars[0]))


def _request_access_from_co_belligerents(bag, context, ai_country, my_enemies, active_countries, world):
    """Section 2.5: even countries in different factions ask each other for
    passage if they're both fighting the same enemy, so allied fronts can
    actually link up."""
    world_state = world_for(context)
    # Each co-belligerent with the enemy we share, which the proposal names.
    co_belligerents = {}
    for enemy in sorted(my_enemies):
        if enemy not in active_countries: continue
        for co in sorted(queries.get_enemies(enemy, world_state.nation_data)):
            if co == ai_country or co not in active_countries: continue
            if co in co_belligerents: continue
            if co in my_enemies: continue
            if not queries.needs_military_access_request(ai_country, co, world_state.nation_data): continue
            common, _ = war_actions.shared_war_access(ai_country, co, world_state.nation_data)
            if enemy in common and world.access_improves_route(ai_country, co, enemy):
                co_belligerents[co] = enemy

    for co, enemy in co_belligerents.items():
        if not ai_candidates.not_on_cooldown(world_state.nation_data, ai_country, co, "REQ_MILITARY_ACCESS"):
            continue
        bag.add(ai_candidates.make(
            "REQ_MILITARY_ACCESS", co, ai_tuning.AI_SCORE_MILITARY_ACCESS,
            "we fight the same enemy and our fronts cannot link up without passage",
            context_target=enemy))


def _join_faction_wars_proactively(bag, context, ai_country, my_faction,
                                   active_countries, world):
    """Section 3: offers to join a faction-mate's war we aren't already in."""
    world_state = world_for(context)
    faction_members = queries.get_faction_members(my_faction, world_state.nation_data)
    loyalty = ai_personality.trait(world_state.nation_data, ai_country, "loyalty",
                                   world_state.scenario_settings)
    if world_state.nation_data[ai_country].get("master"):
        return

    options = []
    covered = set()
    for member in faction_members:
        if member == ai_country or member not in active_countries:
            continue
        wars = {enemy for enemy in ai_opinion.wars_to_join(world, member, ai_country)
                if enemy in active_countries}
        if not wars:
            continue
        existing = world_state.nation_data[ai_country].get("pending_diplomacy", {}).get(member, {})
        if existing.get("action") == war_calls.JOIN_WARS and existing.get("turns", 0) > 0:
            covered.update(wars)
        elif ai_candidates.not_on_cooldown(world_state.nation_data, ai_country, member, war_calls.JOIN_WARS):
            options.append((member, wars))

    for member, wars in sorted(options, key=lambda option: (-len(option[1]), option[0])):
        additional = wars - covered
        if additional:
            enemy = min(additional)
            if bag.add(ai_candidates.make(
                    war_calls.JOIN_WARS, member, ai_tuning.AI_SCORE_JOIN_WARS * (0.4 + 1.2 * loyalty),
                    f"our faction-mate is fighting {enemy} without us", context_target=enemy)):
                covered.update(wars)


def _declare_war_for_cores_and_claims(bag, context, ai_country, my_enemies, my_master, my_type, is_already_at_war, active_countries, world):
    """Section 4: declares war on a nearby country holding our cores/claims
    once we think we can win, or fabricates a claim on them first if we lack a wargoal."""
    world_state = world_for(context)
    if my_master and my_type == c.PUPPET_TYPE_INTEGRATED:
        return

    if not scenario_options.ai_war_wait_is_over(world_state, ai_country):
        return

    current_turn = queries.get_total_turns(world_state.time_manager)
    valid_war_targets = world.core_claim_targets(ai_country)
    if not valid_war_targets:
        return

    # Only consider a land border or a short navigable sea crossing. Sorted for
    # a stable order -- iterating the raw set meant which neighbour got invaded
    # came down to string hash order, randomised per process, so the same save
    # could start a different war on different launches. Every one that passes
    # is now offered as a candidate carrying its own desire, and the arbiter
    # picks; this loop no longer breaks on the first.
    valid_border_targets = sorted(valid_war_targets & world.war_targets(ai_country))

    for target in valid_border_targets:
        if target not in active_countries: continue
        if target in my_enemies: continue
        if queries.are_in_same_faction(ai_country, target, world_state.nation_data): continue
        if queries.has_active_truce(ai_country, target, world_state.nation_data): continue

        # --- NEW: Skip Integrated Puppets ---
        t_master = world_state.nation_data.get(target, {}).get("master", "")
        t_type = world_state.nation_data.get(target, {}).get("puppet_type", "")
        if t_master and t_type == c.PUPPET_TYPE_INTEGRATED:
            continue
        if queries.are_distant_family(ai_country, target, world_state.nation_data): continue

        # Avoid arbitrary attacks on masters
        if my_master and my_type == c.PUPPET_TYPE_AUTONOMOUS and target != my_master:
            continue

        # Land-front superiority (or overall power across nearby water),
        # alliance/economic power and how distracted the target already is
        # all inform war desire; this
        # block used to recompute every one of them and throw the result
        # away, which cost several full map scans per candidate target.
        # Not "could I win" but "do I want this": the odds still dominate, but a
        # country we are on good terms with, a promise we made, and the two wars
        # we are already losing all count now -- and an aggressive country will
        # gamble on odds a cautious one turns down.
        desire = ai_opinion.war_desire(world, ai_country, target, world_state.scenario_settings)
        if (desire >= ai_tuning.AI_WAR_DESIRE_THRESHOLD
                and ai_opinion.may_reopen_war(world, ai_country, target)):

            # The chance to actually declare war, rolled so the same save makes
            # the same declarations whatever order the countries are processed in.
            war_chance = float(world_state.scenario_settings.get("ai_war_declaration_chance", c.AI_WAR_DECLARATION_CHANCE))
            roll = ai_candidates.stable_fraction(ai_personality.scenario_seed(world_state.scenario_settings),
                                                 ai_country, target, current_turn, "WAR_DECLARATION")
            if roll < war_chance:
                has_wargoal = queries.has_wargoal(ai_country, target, world_state.nation_data, world_state.map_data)
                if has_wargoal:
                    if ai_candidates.not_on_cooldown(world_state.nation_data, ai_country, target, "WAR_DECLARATION"):
                        bag.add(ai_candidates.make(
                            "WAR_DECLARATION", target, desire,
                            f"{target} holds territory that is ours by right and we have the strength to take it",
                            context_target=target))
                else:
                    # Make a claim! (assuming no war is happening). Not a
                    # proposal -- it goes straight into our own claim queue --
                    # so it is done here rather than offered as a candidate.
                    if not is_already_at_war and not queries.is_ai_diplo_on_cooldown(ai_country, target, "MAKE_CLAIM", world_state.nation_data):
                        core_ids = []
                        for prov in world_state.map_data.values():
                            if prov.get("owner") == target and ai_country in prov.get("cores", []):
                                core_ids.append(prov["id"])

                        if core_ids:
                            queue = world_state.nation_data[ai_country].setdefault("claim_queue", [])
                            claims = world_state.nation_data[ai_country].setdefault("claims", [])
                            for cid in core_ids:
                                if cid not in claims and not any(q["prov_id"] == cid for q in queue):
                                    queue.append({"prov_id": cid, "turns_left": c.CLAIM_TURN_CORE})

                            queries.set_ai_diplo_cooldown(ai_country, target, "MAKE_CLAIM", world_state.nation_data, duration=ai_tuning.AI_CLAIM_COOLDOWN)
                            break


def _drain_llm_requests(bag, context, ai_country, data, my_enemies, active_countries, world):
    """Section 5.5: reconsiders what the leader asked for last turn.

    The model can push for an action while answering a proposal. That used to be
    executed on the spot, which meant a war declaration skipped the waiting
    period, the border requirement and the need for a wargoal, and went ahead
    with WARGOAL_NO_CB against a country the AI might not be able to reach.

    Requests are now offered here instead, and only if they clear exactly the
    same checks as anything the staff proposed. A legal one carries a bonus,
    because the leader wanting it is real information -- an illegal one is
    dropped, with a rumour in the log so the pressure is still visible.
    """
    world_state = world_for(context)
    requests = data.get("ai_requests") or []
    if not requests:
        return
    data["ai_requests"] = []

    current_turn = queries.get_total_turns(world_state.time_manager)
    war_wait_is_over = scenario_options.ai_war_wait_is_over(world_state, ai_country)

    for request in requests:
        target = request.get("target")
        action = request.get("action")
        if action != "WAR_DECLARATION" or target not in active_countries or target == ai_country:
            continue
        if current_turn - request.get("turn", 0) > ai_tuning.AI_REQUEST_LIFETIME:
            continue

        legal = (war_wait_is_over
                 and target not in my_enemies
                 and target in world.war_targets(ai_country)
                 and not queries.are_in_same_faction(ai_country, target, world_state.nation_data)
                 and not queries.has_active_truce(ai_country, target, world_state.nation_data)
                 and queries.has_wargoal(ai_country, target, world_state.nation_data, world_state.map_data)
                 and ai_candidates.not_on_cooldown(world_state.nation_data, ai_country, target,
                                                   "WAR_DECLARATION"))
        if not legal or not ai_opinion.may_reopen_war(world, ai_country, target):
            diplomacy_events.log_global_event(
                world_state.nation_data,
                f"RUMOR: {ai_country} weighed war with {target} and thought better of it.")
            continue

        desire = ai_opinion.war_desire(world, ai_country, target, world_state.scenario_settings)
        bag.add(ai_candidates.make(
            "WAR_DECLARATION", target, min(1.0, desire + ai_tuning.AI_LLM_REQUEST_BONUS),
            f"our own government has pressed for this war since {request.get('reason') or 'last season'}",
            context_target=target))


def _invite_friends_to_faction(bag, context, ai_country, active_countries, world):
    """Section 6: a faction leader recruits countries it gets on with.

    New. FACTION_INVITE existed as an action a player could send and an AI could
    accept, but no AI ever sent one -- factions only ever grew by outsiders
    asking to be let in, so a strong bloc never courted anyone.
    """
    world_state = world_for(context)
    if not queries.can_invite_to_faction(ai_country, world_state.nation_data) or queries.get_scenario_flag("disable_factions", world_state.scenario_settings):
        return

    for other in sorted(active_countries):
        if other == ai_country:
            continue
        if queries.get_country_faction(other, world_state.nation_data):
            continue
        # Courting somebody else's subject is courting their overlord's answer.
        if not queries.can_choose_own_faction(other, world_state.nation_data):
            continue
        if ai_opinion.faction_alignment_refusal(world, ai_country, other):
            continue
        if not ai_candidates.not_on_cooldown(world_state.nation_data, ai_country, other, "FACTION_INVITE"):
            continue

        appetite = ai_opinion.alliance_appetite(world, ai_country, other,
                                                world_state.scenario_settings)
        if appetite >= ai_tuning.AI_ALLIANCE_DESIRE_THRESHOLD:
            bag.add(ai_candidates.make(
                "FACTION_INVITE", other, appetite,
                "they are unaligned, we are on good terms, and they would strengthen the bloc"))


def _trade_partners(ai_country, world, nation_data):
    """Countries this country deals with: across a border or a short sea
    crossing, in its faction, or its master or subjects.

    Trade has no reach rule of its own, and it used to be land neighbours only,
    so an island country or a bloc split by water never traded with its own side.
    """
    data = nation_data.get(ai_country, {})
    partners = set(world.war_targets(ai_country))
    faction = queries.get_country_faction(ai_country, nation_data)
    if faction:
        partners.update(queries.get_faction_members(faction, nation_data))
    partners.update(data.get("puppets", ()))
    if data.get("master"):
        partners.add(data["master"])
    partners.discard(ai_country)
    return sorted(partners)


def _offer_trades(bag, context, ai_country, active_countries, world):
    """Section 7: offers a swap to a partner whose shortages mirror ours.

    New. The AI could not propose a trade at all, and would accept one only if
    it gave away literally nothing -- so the entire trade system was inert
    between AI countries.

    One offer a turn, to whichever partner's offer brings in the most at this
    country's own prices: with every partner eligible at once, a country would
    otherwise write to all of them every time its cooldowns ran out.
    """
    world_state = world_for(context)
    prices = ai_unit_eval.resource_prices(world.economies.get(ai_country, {}),
                                          world_state.nation_data.get(ai_country, {}))
    best = None
    for other in _trade_partners(ai_country, world, world_state.nation_data):
        if other not in active_countries:
            continue
        if queries.are_at_war(ai_country, other, world_state.nation_data):
            continue
        # Neutral is fine. Relations sit at exactly 0 for almost every pair on
        # a fresh map -- requiring better than that meant trade never happened
        # anywhere. Only active dislike rules it out.
        if world.relation(ai_country, other) < 0:
            continue
        if not ai_candidates.not_on_cooldown(world_state.nation_data, ai_country, other, "TRADE"):
            continue

        offer = ai_candidates.resource_offer(world, ai_country, other,
                                             world_state.scenario_settings)
        if not offer:
            continue

        received, _paid = deal_mod.resource_flows(offer, ai_country)
        incoming = sum(prices.get(resource, 1.0) * amount for resource, amount in received.items())
        # Partners arrive sorted, so a tie keeps the first name.
        if best is None or incoming > best[0]:
            best = (incoming, other, offer)

    if best is not None:
        _incoming, other, offer = best
        bag.add(ai_candidates.make(
            "TRADE", other, ai_tuning.AI_SCORE_TRADE,
            "our spare resources for what we lack",
            parameters=offer))


def _claim_faction_leadership(bag, context, ai_country, scenario_settings=None):
    """Section 8: takes the chair when it has outgrown the country in it.

    Aimed at itself, like leaving or disbanding -- there is nobody to ask. The
    six turns of holding a 1.5x lead are already behind it by the time can_claim
    is true; what is left is whether this particular country wants the job. A
    content one does not, however heavy it has become, which is what keeps the
    strongest army in every bloc from mechanically ending up at its head.
    """
    world_state = world_for(context)
    if queries.get_scenario_flag("disable_factions", world_state.scenario_settings):
        return
    if not faction_leadership.can_claim(context, ai_country):
        return

    person = ai_personality.get(world_state.nation_data, ai_country, scenario_settings)
    if person.get("ambition", 0.5) < ai_tuning.AI_CLAIM_LEADERSHIP_AMBITION:
        return

    bag.add(ai_candidates.make(
        "CLAIM_FACTION_LEADERSHIP", ai_country, ai_tuning.AI_SCORE_CLAIM_LEADERSHIP,
        "we have outweighed the leader of this faction for six turns running"))


def _plans_for_itself(ai_country, world):
    """Whether a leader, not only its staff, chooses this country's proposals."""
    return (ai_settings.get_ai_mode() != "OFF"
            and ai_evaluation.llm_enabled_for(ai_country, world) is True)


def letter_agreements(context, ai_country, recipients, world):
    """Faction and peace candidates the letter writer may discuss this turn."""
    state = world_for(context)
    if queries.get_scenario_flag("battle_royale", state.scenario_settings):
        return []
    pending = state.nation_data[ai_country].get("pending_diplomacy", {})
    bag = ai_candidates.Collector(ai_country, pending, context=context)
    _add_agreement_initiatives(bag, context, ai_country, pending, recipients, world)
    return bag.ranked()


def _add_agreement_initiatives(bag, context, ai_country, pending, targets, world):
    state = world_for(context)
    data = state.nation_data
    settings = state.scenario_settings
    asking_already = any(isinstance(info, dict) and info.get("action") in c.FACTION_REQUEST_ACTIONS
                         for info in pending.values())
    for other in targets:
        if not ai_opinion.faction_alignment_refusal(world, ai_country, other):
            alliance = ai_opinion.alliance_appetite(world, ai_country, other, settings)
            reason = f"our staff rate a bloc with them at {alliance:.2f}"
            actions = ("FACTION_INVITE",) if asking_already else ("FACTION_INVITE", *c.FACTION_REQUEST_ACTIONS)
            for action in actions:
                if ai_candidates.not_on_cooldown(data, ai_country, other, action):
                    bag.add_initiative(ai_candidates.make(action, other, alliance, reason))

        if _may_settle(data, ai_country, other):
            scope = _white_peace_terms(context, ai_country, other)
            leverage = war_score.for_treaty(context, ai_country, scope, world, viewer=ai_country)["mine"]
            appetite = ai_opinion.peace_appetite(world, ai_country, other, settings, agreement=scope)
            _add_peace_offer(bag, context, ai_country, other,
                             _proactive_peace_terms(context, ai_country, other, appetite, leverage), appetite,
                             f"our staff rate our wish for peace at {appetite:.2f}", world, initiative=True)


def _offer_own_initiatives(bag, context, ai_country, pending, active_countries, world):
    """Section 9: proposals no staff rule asked for, to the countries we write to.

    Every section above offers a move only when its own trigger fires, so a
    leader whose letters had agreed an alliance had no way to propose one
    unless a rule happened to want it as well. These are the ordinary actions
    any player could send to the same country, legal under the same checks
    (Collector.add_initiative). Only the leader picks them: the staff fallback
    never does (ai_director.top_scored).
    """
    world_state = world_for(context)
    nation_data = world_state.nation_data
    settings = world_state.scenario_settings
    enemies = sorted(e for e in queries.get_enemies(ai_country, nation_data) if e in active_countries)

    correspondents = ai_letters.correspondents(nation_data, ai_country, active_countries)
    _add_agreement_initiatives(bag, context, ai_country, pending, correspondents, world)
    for other in correspondents:
        offers = []

        # Access only where it leads to a war. Offered to every correspondent,
        # it was the free pick on every menu: in the extensive testing save
        # about half of all access requests went between countries with no
        # enemy to reach, one "to discuss Germany's aggressive wars".
        common, _ = war_actions.shared_war_access(ai_country, other, nation_data)
        reachable = next((e for e in enemies if e in common
                          and queries.needs_military_access_request(ai_country, other, nation_data)
                          and world.access_improves_route(ai_country, other, e)), None)
        if reachable:
            offers.append(("REQ_MILITARY_ACCESS", 0.0, f"they border {reachable}, our enemy",
                           {"context_target": reachable}))

        trade = ai_candidates.resource_offer(world, ai_country, other, settings)
        if trade and not queries.are_at_war(ai_country, other, nation_data):
            offers.append(("TRADE", 0.0, "an exchange of what each of us lacks",
                           {"parameters": trade}))

        ours = [e for e in war_calls.unshared_wars(ai_country, other, nation_data) if e in active_countries]
        if ours:
            offers.append(("CALL_TO_ARMS", 0.0, f"their help against {ours[0]}",
                           {"context_target": ours[0]}))
        theirs = [e for e in ai_opinion.wars_to_join(world, other, ai_country) if e in active_countries]
        if theirs:
            offers.append(("JOIN_WARS", 0.0, f"our help against {theirs[0]}",
                           {"context_target": theirs[0]}))

        for action, score, rationale, payload in offers:
            if ai_candidates.not_on_cooldown(nation_data, ai_country, other, action):
                bag.add_initiative(ai_candidates.make(action, other, score, rationale, **payload))


def _claim_rank(prov):
    """Sort key putting the province most worth claiming first.

    A claim is what makes land cheaper to take at the peace table (see
    deal.tile_value_between), so it goes on the land worth the most there,
    valued as the peace terms value it. Ties go to the lowest id so a re-run
    claims the same province.
    """
    return (-deal_mod.tile_value(prov), str(prov["id"]))


def _fabricate_claims_during_war(context, ai_country, data, my_enemies, active_countries):
    """Section 4.5: while at war and with no claim queued, picks one enemy
    province (preferring one bordering territory we already hold or claim) to fabricate a claim on."""
    world_state = world_for(context)
    claim_queue = data.get("claim_queue", [])
    if claim_queue:
        return

    my_claims = set(data.get("claims", []))
    owned_and_claimed = set(my_claims)
    for prov in world_state.map_data.values():
        if prov.get("owner") == ai_country:
            owned_and_claimed.add(prov["id"])

    potential_targets_adjacent = []
    potential_targets_any = []

    for enemy in my_enemies:
        if enemy not in active_countries: continue
        if queries.is_ai_diplo_on_cooldown(ai_country, enemy, "FABRICATE_CLAIM", world_state.nation_data):
            continue

        for prov in world_state.map_data.values():
            if prov.get("owner") == enemy and prov["id"] not in my_claims:
                potential_targets_any.append((enemy, prov))
                if any(n_id in owned_and_claimed for n_id in prov.get("neighbors", [])):
                    potential_targets_adjacent.append((enemy, prov))

    chosen_target = None
    if potential_targets_adjacent:
        chosen_target = min(potential_targets_adjacent, key=lambda item: _claim_rank(item[1]))
    elif potential_targets_any:
        chosen_target = min(potential_targets_any, key=lambda item: _claim_rank(item[1]))

    if chosen_target:
        target_enemy, target_prov = chosen_target
        data.setdefault("claim_queue", []).append({"prov_id": target_prov["id"], "turns_left": c.CLAIM_TURN_NON_CORE})
        queries.set_ai_diplo_cooldown(ai_country, target_enemy, "FABRICATE_CLAIM", world_state.nation_data, duration=ai_tuning.AI_CLAIM_COOLDOWN)


def _fabricate_claims_on_weaker_neighbors(context, ai_country, data, my_master, my_enemies, active_countries, world):
    """Section 5: while at peace, fabricates a claim on a weaker nearby
    neighbor we don't already have a wargoal or claim against."""
    world_state = world_for(context)
    if not scenario_options.ai_war_wait_is_over(world_state, ai_country):
        return

    # Sorted for the same reason as the war-target loop above: this one also
    # breaks after the first neighbour it successfully queues a claim against.
    my_neighbors = sorted(world.war_targets(ai_country))

    for neighbor in my_neighbors:
        if neighbor not in active_countries: continue
        if neighbor in my_enemies: continue
        if queries.are_in_same_faction(ai_country, neighbor, world_state.nation_data): continue
        if queries.has_active_truce(ai_country, neighbor, world_state.nation_data): continue

        # Avoid attacking masters or puppets
        n_master = world_state.nation_data.get(neighbor, {}).get("master", "")
        if my_master and my_master == neighbor: continue
        if n_master and n_master == ai_country: continue
        if queries.are_distant_family(ai_country, neighbor, world_state.nation_data): continue

        # Check if we already have claims on them or an active wargoal
        has_wg = queries.has_wargoal(ai_country, neighbor, world_state.nation_data, world_state.map_data)
        claims = data.get("claims", [])
        has_claims_on_them = any(world_state.id_to_province.get(cid, {}).get("owner") == neighbor for cid in claims)

        if not has_wg and not has_claims_on_them:
            # Fabricating a claim is how a war becomes legal later, so it wants
            # the same appetite the war itself will need -- minus the wargoal
            # requirement it exists to satisfy. An unambitious country on good
            # terms with a weak neighbour now simply leaves them alone.
            if (world.is_weaker_neighbor(ai_country, neighbor)
                    and ai_opinion.war_desire(world, ai_country, neighbor,
                                              world_state.scenario_settings)
                    >= ai_tuning.AI_CLAIM_DESIRE_THRESHOLD):
                if not queries.is_ai_diplo_on_cooldown(ai_country, neighbor, "FABRICATE_CLAIM", world_state.nation_data):

                    valid_targets = queries.get_valid_claim_targets(neighbor, world_state.map_data)
                    if neighbor not in world.neighbors[ai_country]:
                        coastal_ids = world.sea_targets.get(ai_country, {}).get(neighbor, set())
                        valid_targets = [p for p in valid_targets if p["id"] in coastal_ids]
                    if valid_targets:
                        target_prov = min(valid_targets, key=_claim_rank)
                        queue = data.setdefault("claim_queue", [])

                        # Ensure it's not already in the queue
                        if not any(q["prov_id"] == target_prov["id"] for q in queue):
                            queue.append({"prov_id": target_prov["id"], "turns_left": c.CLAIM_TURN_NON_CORE})
                            queries.set_ai_diplo_cooldown(ai_country, neighbor, "FABRICATE_CLAIM", world_state.nation_data, duration=ai_tuning.AI_CLAIM_COOLDOWN)
                            break  # Limit to queueing one claim per cycle


def _run_basic_proactive_ai(context):
    world_state = world_for(context)
    session_state = session_for(context)
    active_countries = set(queries.get_living_countries(world_state.map_data))
    ai_countries = queries.get_active_ai_countries(context)

    # --- Trigger the UI Progress Bar ---
    session_state.progress["proactive_tasks"].total = len(ai_countries)
    session_state.progress["proactive_tasks"].completed = 0
    ai_llm_runner.show_progress(session_state, "proactive_tasks")

    # Nothing below redraws the map, so every border, strength and relation
    # this pass asks about is the same for every country in it. The snapshot
    # holds the reachability graph that used to be built here, plus the
    # per-pair answers each section below would otherwise sweep the map for.
    world = ai_world.for_screen(context)
    session_state.proactive_choices = []

    for ai_country in ai_countries:
        if ai_country not in active_countries:
            session_state.progress["proactive_tasks"].completed += 1
            continue

        data = world_state.nation_data[ai_country]
        pending = data.setdefault("pending_diplomacy", {})
        my_faction = queries.get_country_faction(ai_country, world_state.nation_data)
        my_enemies = data.get("at_war_with", [])
        my_master = data.get("master", "")
        my_type = data.get("puppet_type", "")

        _decrement_diplo_cooldowns(data)

        # Domestic policy, above the Battle Royale early-out below: a country
        # still has an army to arm and factories to run in a world with no
        # diplomacy in it. The player's own country is never in ai_countries, so
        # this needs no gate of its own.
        ai_politics.decide(world, ai_country, world_state.nation_data)

        # Battle Royale has no diplomacy to run, but the cooldown/access
        # upkeep above still applies to every country -- this used to `return`
        # from inside the loop, which skipped that upkeep for every country
        # after the first and left the loading bar stuck below its total.
        if queries.get_scenario_flag("battle_royale", context.world.scenario_settings):
            session_state.progress["proactive_tasks"].completed += 1
            continue

        is_already_at_war = len(my_enemies) > 0

        # Every section offers what it would like to do and the arbiter picks.
        # They used to write straight into pending_diplomacy, which holds one
        # action per target, so whichever section ran first won the slot and the
        # rest were silently discarded -- a Call to Arms from section 2 starved
        # the war declaration section 4 wanted to send to the same country, and
        # nothing anywhere compared the two.
        bag = ai_candidates.Collector(ai_country, pending, context=context)

        peace_targets = set(my_enemies)
        if my_faction and queries.is_faction_leader(ai_country, world_state.nation_data):
            for member in queries.get_faction_members(my_faction, world_state.nation_data):
                for foe in queries.get_enemies(member, world_state.nation_data):
                    peace_targets.add(foe)
                    faction = queries.get_country_faction(foe, world_state.nation_data)
                    leader = queries.get_faction_leader(faction, world_state.nation_data) if faction else None
                    if leader:
                        peace_targets.add(leader)
        if peace_targets:
            targets = sorted(peace_targets)
            _seek_peace_if_unreachable(bag, context, ai_country, targets, active_countries, world)
            _offer_peace_when_losing(bag, context, ai_country, targets, active_countries, world)
            _offer_terms_when_winning(bag, context, ai_country, targets, active_countries, world)

        if is_already_at_war and not my_faction and not queries.get_scenario_flag("disable_factions", world_state.scenario_settings):
            _seek_defensive_faction(bag, context, ai_country, pending, my_enemies, active_countries, world)

        if is_already_at_war and my_faction:
            _call_faction_to_arms(bag, context, ai_country, my_faction, active_countries, world)

        if is_already_at_war:
            _request_access_from_co_belligerents(bag, context, ai_country, my_enemies, active_countries, world)
            ai_foreign_support.offer_attache(bag, ai_country, my_enemies, active_countries, world)
        else:
            ai_foreign_support.manage_volunteers(bag, context, ai_country, active_countries, world)

        if my_faction:
            _join_faction_wars_proactively(bag, context, ai_country, my_faction, active_countries, world)

        _declare_war_for_cores_and_claims(bag, context, ai_country, my_enemies, my_master, my_type, is_already_at_war, active_countries, world)

        _drain_llm_requests(bag, context, ai_country, data, my_enemies, active_countries, world)

        if not queries.get_scenario_flag("disable_factions", world_state.scenario_settings):
            _invite_friends_to_faction(bag, context, ai_country, active_countries, world)

        _offer_trades(bag, context, ai_country, active_countries, world)

        if my_faction:
            _claim_faction_leadership(bag, context, ai_country,
                                      world_state.scenario_settings)

        if _plans_for_itself(ai_country, world):
            _offer_own_initiatives(bag, context, ai_country, pending, active_countries, world)

        # Held rather than executed. The director pass runs next and gives each
        # country's leader the chance to pick differently from its staff; without
        # a model, or after a Force Skip, `chosen` is what actually happens.
        ranked = _prefer_bloc_peace(bag.ranked(), ai_country, world_state.nation_data)
        if ranked:
            session_state.proactive_choices.append({
                "nation": ai_country,
                "pending": pending,
                "candidates": ranked,
                "chosen": ai_director.top_scored(ranked, ai_tuning.AI_MAX_ACTIONS_PER_TURN),
                "messages": {},
            })

        if is_already_at_war and not (my_master and my_type == c.PUPPET_TYPE_INTEGRATED):
            _fabricate_claims_during_war(context, ai_country, data, my_enemies, active_countries)

        if not is_already_at_war and not (my_master and my_type == c.PUPPET_TYPE_INTEGRATED):
            _fabricate_claims_on_weaker_neighbors(context, ai_country, data, my_master, my_enemies, active_countries, world)

        # --- Update Progress Bar ---
        session_state.progress["proactive_tasks"].completed += 1
        ai_llm_runner.show_progress(session_state, "proactive_tasks")
