"""The choice between several peace offers from the same war."""

from data.state_access import world_for, session_for
from map_logic.ai import ai_opinion, ai_prompts, ai_world
from map_logic.diplomacy import diplomacy_lifecycle as lifecycle
from map_logic.diplomacy import peace_scope, treaty_effects
from map_logic.diplomacy.diplomacy_messages import (
    get_pending,
    send_message,
    get_response,
    get_response_map,
    RESPONSE_ACCEPT,
    send_system_notice,
)


def _accepts_delivered_peace(nation_data, active_players, ai_results, sender, target, request):
    if request.get("action") not in peace_scope.PEACE_ACTIONS or request.get("turns", 0) <= 0:
        return False
    reply = get_response(nation_data, target, sender)
    if lifecycle.response_matches_request(reply, request):
        return reply.get("verdict") == RESPONSE_ACCEPT
    return (target not in active_players and request["turns"] == 1
            and ai_results.get((sender, target, request["action"]), {}).get("accepted", False))


def open_peace_choices(context, ai_results):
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


def resolve_peace_choices(context):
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
