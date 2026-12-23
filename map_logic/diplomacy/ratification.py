"""The veto a faction member gets over terms its leader signed for it.

A leader negotiates for the whole bloc and may put a member's own provinces on
the table. Binding a nation to that without a word would be the worst version of
faction peace, so every member with something to lose in the deal gets one
chance to refuse -- and refusing means leaving the faction and fighting on
alone, which is a real price rather than a free veto.

Both blocs, not just the one that spoke first. A treaty has two negotiators and
either of them can be binding a bloc behind it, but the round used to be run
from the *proposer* alone -- so a bloc whose leader *accepted* somebody else's
terms had no veto at all. That is saves/oh my god germany italy wtf: the Soviet
Union proposed, Germany accepted for the Axis, four Finnish provinces changed
hands, and Finland was never asked. Which side happened to draft the paper is
not a fact about who it binds.

AI members answer on the spot. Only a human being asked needs a round trip, so
in an ordinary single-player game a bloc treaty still settles the turn it is
accepted, and the extra turn appears exactly when somebody has to read
something. That is why this does not use pending_diplomacy: that dict holds one
entry per target, and a leader asking four members at once would clobber four
unrelated offers. Its own channel cannot collide with anything.

    nation_data[member]["pending_ratification"]  -- the ask, and the answer
    nation_data[signatory]["pending_treaty"]     -- the deal, waiting on replies
"""

from data.state_access import world_for, session_for
import uuid
from map_logic.diplomacy import diplomacy_lifecycle as lifecycle
import data.constants as c
from map_logic.diplomacy import deal as deal_mod
from map_logic.diplomacy import deal_effects, peace_scope
from map_logic.diplomacy.diplomacy_events import log_global_event
from map_logic.diplomacy.diplomacy_messages import send_message

from data import queries
from map_logic.diplomacy import war_score
from map_logic.ai import ai_opinion, ai_world
from map_logic.diplomacy.faction_actions import finalize_faction_leave


RATIFY = "RATIFY"
REFUSE = "REFUSE"
#: The action stamped on the message that asks a member to ratify.
ACTION = "RATIFY_TREATY"


def _members_with_something_to_lose(context, deal, signatory):
    """Everyone on `signatory`'s side the deal takes something from.

    Puppets are left out. A subject state does not choose its own alignment --
    finalize_faction_leave refuses to move one -- so a puppet that refused would
    be struck out of the treaty, keep its faction anyway, and be left at war
    alone while its master was at peace. Its wars are its master's business, in
    this direction as in every other.

    Two ways to lose something, and only the first is written into a clause.

    The second is silence. Peace hands every occupied province the treaty does
    not name back to its pre-war owner (deal_effects.restore_occupied), so a
    member standing on enemy ground the deal says nothing about loses all of it
    -- and a bare white peace, which names nobody at all, used to make that
    unanimous and unaskable. France was never put the question about the four
    Swiss provinces its leader gave back on its behalf. What a treaty does not
    say is exactly what a member most needs a vote on.
    """
    world_state = world_for(context)

    nation_data = world_state.nation_data
    ours = set(deal["sides"][deal_mod.side_of(deal, signatory) or "a"])

    def may_refuse(nation):
        return (nation in ours and nation != signatory
                and queries.can_choose_own_faction(nation, nation_data))

    bound = [n for n in deal_mod.affected_nations(deal) if may_refuse(n)]

    if not deal_mod.ends_war(deal):
        return bound

    theirs = set(deal_mod.opponents_of(deal, signatory))
    prewar = war_score.prewar_index(nation_data)
    kept = deal_mod.tile_transfers(deal, world_state.map_data, nation_data)

    for prov in world_state.map_data.values():
        holder = prov.get("owner")
        if holder in bound or not may_refuse(holder):
            continue
        if kept.get(str(prov["id"])) == holder or kept.get(prov["id"]) == holder:
            continue
        if war_score.original_owner(prov, prewar) in theirs:
            bound.append(holder)

    return bound


def _ai_ratifies(context, member, deal):
    world_state = world_for(context)

    world = context.ai_world or ai_world.for_screen(context)
    return ai_opinion.ratifies(world, member, deal, world_state.map_data,
                               world_state.scenario_settings)


def open_round(context, signatory, opponent, deal, escrow=None):
    """Puts a bloc treaty to the members it binds.

    Returns True when the treaty settled immediately -- nobody had to be asked,
    or everyone who did was an AI. Returns False when a human member still owes
    an answer, in which case the deal waits in `pending_treaty` and
    process_ratifications finishes it.
    """
    world_state = world_for(context)
    session_state = session_for(context)
    nation_data = world_state.nation_data

    # Both negotiators, because either of them can be speaking for a bloc. The
    # message a member gets has to name the one that bound *it*, which is not
    # always the one that drafted the terms.
    bound, asked = [], set()
    for binder, other in ((signatory, opponent), (opponent, signatory)):
        for member in _members_with_something_to_lose(context, deal, binder):
            if member in asked or member in (signatory, opponent):
                continue
            asked.add(member)
            bound.append((member, binder, other))

    refused, awaiting = [], []
    treaty_id = uuid.uuid4().hex
    for member, binder, other in bound:
        if member in session_state.active_players:
            nation_data.setdefault(member, {})["pending_ratification"] = {
                "signatory": binder, "opponent": other, "deal": deal, "turns": 0, "treaty_id": treaty_id}
            send_message(context, binder, member,
                         ask_text(binder, other), "DIPLOMACY",
                         extra={"action": ACTION, "parameters": deal})
            awaiting.append(member)
        elif not _ai_ratifies(context, member, deal):
            refused.append(member)

    if awaiting:
        nation_data.setdefault(signatory, {})["pending_treaty"] = {
            "deal": deal, "opponent": opponent, "escrow": escrow,
            "awaiting": awaiting, "refused": refused, "turns": 0, "treaty_id": treaty_id}
        return False

    settle(context, signatory, deal, opponent, refused, escrow)
    return True


def ask_text(binder, other):
    """The request's wording. The Messages screen reuses it when the request's message is gone."""
    return (f"{binder} has agreed terms with {other} on our bloc's behalf. "
            f"These terms bind you. Refusing them means leaving the faction and "
            f"fighting on alone.")


def answer(nation_data, member, verdict):
    """Records a human member's reply. Returns what to tell them, or ""."""
    entry = nation_data.get(member, {}).get("pending_ratification")
    if not isinstance(entry, dict):
        return ""
    lifecycle.answer_ratification(nation_data, member, verdict)
    return ("Terms ratified." if verdict == RATIFY
            else "Terms refused -- you will leave the faction and fight on alone.")


def pending_for(nation_data, member):
    """The treaty `member` has been asked to ratify, as a dict ({} if none)."""
    entry = nation_data.get(member, {}).get("pending_ratification")
    return entry if isinstance(entry, dict) else {}


def _cancel_round(nation_data, signatory, treaty):
    del nation_data[signatory]["pending_treaty"]
    for member in treaty.get("awaiting", []):
        if pending_for(nation_data, member).get("treaty_id") == treaty.get("treaty_id"):
            nation_data.get(member, {}).pop("pending_ratification", None)
    if treaty.get("escrow"):
        deal_effects.release_escrow(nation_data, treaty["escrow"], signatory)


def expire_obsolete_rounds(nation_data):
    """Close stale or overlapping rounds left by earlier versions or other settlements."""
    rounds = [(name, treaty) for name, data in nation_data.items() if isinstance(data, dict)
              if isinstance(treaty := data.get("pending_treaty"), dict)]
    reserved_wars = set()
    for signatory, treaty in sorted(rounds, key=lambda entry: entry[1].get("turns", 0), reverse=True):
        wars = peace_scope.live_war_pairs(treaty.get("deal", {}), nation_data)
        if (not wars or wars & reserved_wars
                or not peace_scope.has_current_terms(treaty.get("deal"), signatory, treaty.get("opponent"), nation_data)):
            _cancel_round(nation_data, signatory, treaty)
        else:
            reserved_wars.update(wars)


def process_ratifications(context):
    """Collects replies and settles any treaty that has all of them.

    A human member that says nothing is taken to consent after
    RATIFICATION_TURNS: a leader's authority is the whole point of bloc peace,
    and silence should not be able to hold a settlement open forever.
    """
    world_state = world_for(context)
    nation_data = world_state.nation_data

    for signatory, data in list(nation_data.items()):
        if not isinstance(data, dict):
            continue
        treaty = data.get("pending_treaty")
        if not isinstance(treaty, dict):
            continue
        if not peace_scope.has_current_terms(treaty.get("deal"), signatory, treaty.get("opponent"), nation_data):
            _cancel_round(nation_data, signatory, treaty)
            continue

        treaty["turns"] = treaty.get("turns", 0) + 1
        still_waiting = []

        for member in list(treaty.get("awaiting", [])):
            entry = pending_for(nation_data, member)
            matches = entry.get("treaty_id") == treaty.get("treaty_id")
            verdict = entry.get("verdict") if matches else None

            if verdict is None and treaty["turns"] <= c.RATIFICATION_TURNS:
                still_waiting.append(member)
                continue

            if verdict == REFUSE:
                treaty.setdefault("refused", []).append(member)
            if matches:
                nation_data.get(member, {}).pop("pending_ratification", None)

        treaty["awaiting"] = still_waiting
        if still_waiting:
            continue

        del data["pending_treaty"]
        settle(context, signatory, treaty["deal"], treaty.get("opponent", ""),
               treaty.get("refused", []), treaty.get("escrow"))


def settle(context, signatory, deal, opponent, refused, escrow=None):
    """Executes a bloc treaty, minus whoever would not sign it.

    A refusing member's terms come out of the deal and it comes off the roster,
    so finalize_neutral never runs for it: it keeps its land, loses its faction,
    and is still at war with the other side in the morning.
    """
    world_state = world_for(context)

    nation_data = world_state.nation_data

    for member in refused or []:
        side = deal_mod.side_of(deal, member)
        if side is None:
            continue
        roster = set(deal["sides"][side])
        for country in (member, *queries.iter_puppet_descendants(member, nation_data)):
            if country in roster:
                deal = deal_mod.without_nation(deal, country)
        if queries.get_country_faction(member, nation_data):
            finalize_faction_leave(nation_data, member)
        log_global_event(nation_data,
                         f"{member} refused the terms {signatory} agreed with {opponent}, "
                         f"broke with the faction, and fights on.")
        send_message(context, member, signatory,
                     "We will not be signed away. We leave your faction and fight on.",
                     "DIPLOMACY")

    dropped = deal_effects.execute(context, deal,
                                   escrowed={signatory: escrow} if escrow else None)
    deal_effects.announce(context, deal, dropped)
    return deal
