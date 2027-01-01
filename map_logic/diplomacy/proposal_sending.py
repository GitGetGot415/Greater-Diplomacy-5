"""Sending diplomatic actions and proposals, and returning or refusing an offer."""

from dataclasses import dataclass
from data.state_access import world_for, session_for
import data.constants as c
from data import queries
from map_logic.diplomacy import diplomacy_lifecycle as lifecycle
from map_logic.diplomacy.diplomacy_events import log_global_event
from map_logic.diplomacy import (
    faction_actions,
    faction_leadership,
    global_rules,
    guarantees,
    military_attaches,
    order_clashes,
    peace_scope,
    puppet_actions,
    volunteers,
    war_actions,
    war_calls,
)
from map_logic.diplomacy.diplomacy_messages import send_message, send_treaty_message, forward_message
from map_logic.diplomacy.war_actions import finalize_war
from map_logic.diplomacy.puppet_actions import finalize_annexation, finalize_release, finalize_take_puppets
from map_logic.diplomacy.faction_actions import finalize_disband_faction, finalize_faction_leave, finalize_faction_kick
from map_logic.diplomacy.action_definitions import BILATERAL_ACTIONS, handlers_for
from map_logic.ai import ai_opinion, ai_world
from map_logic.diplomacy import deal as deal_mod, deal_effects
from map_logic.territory import ownership


def decline_cooldown(context, sender, target, action):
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
    agreement = deal_mod.read_terms(params, sender, target, _offer_kind(info.get("action")))
    held = deal_effects.hold_escrow(world_state.nation_data, agreement, sender,
                                    deal_effects.economies_for(context))
    if any(held.values()):
        info["escrow"] = held


def refund_offer_escrow(nation_data, sender, info):
    """Gives back an offer's escrow. Safe to call on an offer that never held any."""

    held = info.pop("escrow", None)
    if held:
        deal_effects.release_escrow(nation_data, held, sender)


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
    log_global_event(world.nation_data, f"{send.country} has justified a war goal against {send.target}.")
    if send.country == send.session.player_country:
        send.context.show_feedback(f"War goal justified against {queries.get_country_display_name(send.target, world.nation_data)}.")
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
    goal = f" ({c.WARGOAL_LABELS.get(send.custom_msg, send.custom_msg)})" if send.custom_msg else ""
    declaration_message = send_message(
        send.context, send.country, send.target, f"{words}{goal}",
        "DIPLOMACY", extra={"action": send.action}, llm=send.wrote_it)
    order_clashes.forward_war_declaration_to_masters(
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
                             send.custom_msg or "We guarantee your independence.", reason)


def _send_guarantee_revoke(send):
    return _announced_change(
        send, guarantees.revoke(send.country, send.target, send.world.nation_data),
        f"{send.country} has revoked its guarantee of {send.target}.",
        send.custom_msg or "We are revoking our guarantee of your independence.",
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


def prepare_peace_request(nation_data, sender, target, request):
    agreement = peace_scope.prepare_offer(sender, target, request, nation_data)
    if agreement is None:
        return False
    if request["action"] == "CEASEFIRE":
        request["action"] = peace_scope.action_for(agreement)
    request["parameters"] = agreement
    return True


def send_diplomatic_request(context, country, target, request, leadership_winners):
    action = request["action"]
    # Bilateral actions without a send handler still need to reach the inbox.
    handler = _SEND_HANDLERS.get(action, _send_announcement if action in BILATERAL_ACTIONS else None)
    return bool(handler and handler(_OutgoingAction(
        context, world_for(context), session_for(context), country, target, action, request,
        request.get("message", ""), bool(request.get("llm")), leadership_winners)))


def withdraw_offer(context, sender, target, action, info):
    """Return what an unaccepted offer held from its sender."""
    refund_offer_escrow(world_for(context).nation_data, sender, info)
    if action == volunteers.ACTION:
        volunteers.reject_offer(context, sender, target)
