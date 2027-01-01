"""Carrying out an accepted deal, one clause at a time.

Every clause is executed by a primitive that already existed and is already
used by some other path -- conquer_province, assign_puppet, finalize_neutral,
finalize_faction_leave. Nothing here invents a new way to change the world; it
only decides in what order, and what to do about the terms that have gone stale
between the offer being sent and the answer coming back.

That staleness is real and used to be unhandled. A treaty travels for at least
a turn, and a province promised in it can be captured by a third party, or by
the other signatory, before the ink is dry. execute_peace_treaty simply skipped
any province whose owner had changed, silently; now the deal is re-validated and
the dropped terms are reported back so the players can be told.
"""

from contextlib import contextmanager
from contextvars import ContextVar

from data.state_access import world_for
import data.constants as c
from map_logic.diplomacy import deal as deal_mod, faction_records
from map_logic.diplomacy.diplomacy_events import log_global_event
from map_logic.territory import ownership
from data import queries
from map_logic.system32 import movement_processor
from map_logic.diplomacy import reach as reach_mod
from map_logic.diplomacy.faction_actions import finalize_faction_leave
from map_logic.diplomacy.puppet_actions import assign_puppet
from map_logic.diplomacy.war_actions import finalize_neutral, remove_enemy


_TURN_ECONOMIES = ContextVar("turn_economies", default=None)


def _hand_over_the_land_only(context, prov, receiver):
    """Marches everyone else's army off a province that has just changed hands.

    A treaty moves ground. It does not move the men standing on it, and it never
    did -- conquer_province has never so much as read province["units"] -- but
    what happened instead was that they stayed put, owned by whoever they had
    always been owned by, until process_stranded_units swept the map at the end
    of the turn. Between those two moments a province could be bought and come
    with somebody else's garrison sitting on it, which is what a trade looks
    like from the outside whether or not any owner field changed.

    So the sweep happens here, for that tile, at the instant the land moves: the
    seller's armies go home the way an exiled army does, and nothing about who
    owns which unit is touched by a deal at all. Ships are left alone, as they
    are by the end-of-turn pass -- they answer to coastal access, not to who
    owns the shore.
    """

    for unit in list(prov.get("units", ())):
        owner = unit.get("owner")
        if not owner or owner == receiver or owner in c.UNPLAYABLE_COUNTRIES:
            continue
        if not movement_processor.is_land_unit(unit):
            continue
        movement_processor.send_unit_home(context, prov, unit)


def _provinces_by_id(context):
    world_state = world_for(context)
    if world_state.id_to_province:
        return world_state.id_to_province
    return {prov["id"]: prov for prov in world_state.map_data.values()}


@contextmanager
def turn_economies():
    """Share one economy sweep across every deal settled inside this block.

    process_diplomacy_turn holds every escrow and treaty of a turn's diplomacy
    to the first sweep any of them asks for, as combat_supply holds a combat
    phase to one supply snapshot. A deal settled later in the same pass reads
    income from before earlier deals moved provinces or subjects.
    """
    token = _TURN_ECONOMIES.set({})
    try:
        yield
    finally:
        _TURN_ECONOMIES.reset(token)


def economies_for(context):
    """This turn's economy snapshot, for deal.resource_cap.

    Four sources in order of how much they cost. One already computed and
    hung on the screen wins; then the AI's per-turn cache, because prepare_turn
    has usually already built it and a treaty executes inside that same turn;
    then the diplomacy pass's shared sweep (see turn_economies); then a fresh
    sweep for a deal executed on its own, outside a diplomacy pass.

    None when there is nothing to read. resource_cap takes that as "no ceiling"
    rather than a ceiling of zero, so a caller that cannot know what a country
    produces does not silently cancel every payment in the treaty.
    """
    world_state = world_for(context)

    supplied = getattr(context, "economies", None)
    if supplied:
        return supplied

    world = context.ai_world
    if world is not None:
        return world.economies

    map_data = world_state.map_data
    if not map_data:
        return None
    shared = _TURN_ECONOMIES.get()
    if shared is None:
        return queries.calculate_all_economies(map_data, world_state.nation_data, context=context)
    if "economies" not in shared:
        shared["economies"] = queries.calculate_all_economies(map_data, world_state.nation_data, context=context)
    return shared["economies"]


def _provinces(count):
    return "province" if count == 1 else "provinces"


def _side_containing(deal, country):
    """Everyone fighting alongside `country` in this deal, including itself."""
    sides = deal.get("sides", {})
    for members in (sides.get("a") or [], sides.get("b") or []):
        if country in members:
            return set(members)
    return {country}


def prune(deal, context):
    """The deal minus any term the world has since made impossible.

    Returns (deal, dropped) where `dropped` is a list of sentences describing
    what fell away, for the message that reports the settlement.
    """
    world_state = world_for(context)

    by_id = _provinces_by_id(context)
    nation_data = world_state.nation_data
    prewar = deal_mod.prewar_index(nation_data)
    economies = economies_for(context)
    # Every treaty in the game funnels through here on its way to executing, so
    # this is where the reach rule actually binds -- on the AI's offers and on
    # scripted ones as much as on anything a player built in the deal screen.
    # It is also the only place that can be right about it: a province within
    # reach when the offer was written can be a province on the far side of a
    # collapsed front by the time it lands, a turn later.
    # The index sweeps the whole map, and most treaties move no land.
    moves_land = any(clause.get("type") == deal_mod.TILES for clause in deal_mod.clauses(deal))
    reachable = reach_mod.index(world_state.map_data) if moves_land else None
    receiver_ids = deal_mod.receiver_ids_by_recipient(deal)

    kept, dropped = [], []
    for clause in deal_mod.clauses(deal):
        kind = clause.get("type")

        if kind == deal_mod.RESOURCES:
            # A promise is capped at one turn's output when it is made, and the
            # offer then travels for a turn -- long enough to lose the provinces
            # that were producing it. Trimmed here rather than in the payment
            # loop so that staleness is handled in the one place that handles
            # staleness, and so the shortfall is reported instead of the treaty
            # quietly delivering less than it says.
            payer, resource = clause.get("from"), clause.get("resource")
            written = int(clause.get("amount", 0))
            payable = deal_mod.capped(written, payer, resource, economies)
            if payable < written:
                dropped.append(f"{payer} could only deliver {payable} of the "
                               f"{written} {resource} promised.")
                clause = dict(clause, amount=payable)
            kept.append(dict(clause))
            continue

        if kind == deal_mod.TILES:
            # Who currently holds a promised province decides almost nothing.
            # The old rule -- the named giver must still own it, or the term is
            # struck -- was wrong in both directions:
            #
            #  * A demand is usually for ground the *demander* is already
            #    standing on. That is what winning a war looks like, and the
            #    treaty is what makes it permanent now that unnamed occupied land
            #    goes home. Struck, it would have been handed straight back.
            #  * Combat resolves in phase 2 and diplomacy in phase 1 of the turn
            #    after, so a round of captures always sits between an offer being
            #    written and it executing, and what usually happens in it is that
            #    a co-belligerent takes the tile. Struck, that ally kept it.
            #
            # What matters is whether the giving side still has title to give:
            # somebody on that side holds it, or it was theirs before the war.
            giver = clause.get("from")
            giving_side = _side_containing(deal, giver)
            receiving_side = _side_containing(deal, clause.get("to"))

            receiver = clause.get("to")
            pending = receiver_ids.get(receiver, ())
            honoured, moved, gone, adrift = [], 0, 0, 0
            for pid in clause.get("ids", []):
                prov = by_id.get(int(pid))
                owner = prov.get("owner") if prov else None

                if prov is not None and not reachable.reachable(receiver, prov, pending=pending):
                    adrift += 1
                    continue

                if owner == giver:
                    honoured.append(pid)
                elif owner in giving_side:
                    honoured.append(pid)
                    moved += 1
                elif owner in receiving_side and deal_mod.original_owner(prov, prewar) in giving_side:
                    # Already ours by force; the treaty makes it ours by right.
                    honoured.append(pid)
                else:
                    gone += 1

            if moved:
                dropped.append(f"{moved} promised {_provinces(moved)} had passed to "
                               f"{giver}'s co-belligerents, and were handed over by them.")
            if gone:
                dropped.append(f"{gone} promised {_provinces(gone)} had already "
                               f"changed hands and could not be given.")
            if adrift:
                dropped.append(f"{adrift} promised {_provinces(adrift)} lay beyond "
                               f"anything {receiver} could reach, and stayed where "
                               f"they were.")
            if honoured or clause.get("plus_originals"):
                kept.append(deal_mod.tiles_clause(giver, clause.get("to"), honoured,
                                                  plus_originals=clause.get("plus_originals", False)))
            continue

        if kind == deal_mod.VASSALIZE:
            subject = clause.get("subject")
            if nation_data.get(subject, {}).get("master"):
                dropped.append(f"{subject} is already a puppet of another power.")
                continue

        if kind == deal_mod.MILITARY_ACCESS and not queries.needs_military_access_request(clause["grantee"], clause["grantor"], nation_data):
            dropped.append(deal_mod.access_already_available(clause, nation_data))
            continue

        kept.append(dict(clause))

    return deal_mod.with_clauses(deal, kept), dropped


def execute(context, deal, escrowed=None):
    """Applies an accepted deal. Returns the list of terms that had to be dropped.

    `escrowed` is {country: {resource: amount}} already taken out of a payer's
    hands when the offer was sent -- those payments are settled from the held
    pool rather than charged again. Everyone else pays out of their live
    stockpile, in full, into the negative if that is what it takes.

    Territory and payments settle before the war ends, because finalize_neutral
    writes the truce and the post-war relations penalty and reads as the closing
    act of the treaty -- which is the order execute_peace_treaty used, and the
    order the message the players receive describes.
    """
    world_state = world_for(context)

    if not deal_mod.is_deal(deal):
        return []

    deal, dropped = prune(deal, context)
    nation_data = world_state.nation_data
    by_id = _provinces_by_id(context)

    ends_war = deal_mod.ends_war(deal)
    baseline = deal_mod.baseline_owners(deal, world_state.map_data, nation_data) if ends_war else None

    # --- 1. Territory ---
    transfers = deal_mod.tile_transfers(deal, world_state.map_data, nation_data)
    for prov_id, receiver in transfers.items():
        prov = by_id.get(int(prov_id))
        if prov is not None and prov.get("owner") != receiver:
            ownership.conquer_province(context, prov, receiver)
            # The land, and only the land. See _hand_over_the_land_only.
            _hand_over_the_land_only(context, prov, prov.get("owner"))

    # --- 2. Payments ---
    # A payer who escrowed when the offer went out has already been charged, so
    # their side is delivered out of the held pool; anyone else pays now, and
    # pays in full.
    #
    # Both of those used to clamp to what the payer happened to hold, and that
    # made every number in a deal a suggestion: a term was *priced* at what it
    # said and *collected* at whatever was in the bank, so anything on the map
    # could be bought with money that did not exist. What bounds a promise now
    # is deal.resource_cap -- one turn of output -- and what a country cannot
    # cover out of stock it owes.
    #
    # The debt is safe to write because it is bounded on both sides. It can
    # never exceed the ceiling that allowed the term, and process_economy adds
    # next turn's income *before* it floors a stockpile at zero
    # (economy_processor.py), so the same figure that set the ceiling is the one
    # that clears the debt. A country cannot be driven under by a treaty; it can
    # only be made to spend the year's production on one.
    pools = {payer: dict(held) for payer, held in (escrowed or {}).items()}

    for clause in deal_mod.clauses(deal):
        if clause.get("type") != deal_mod.RESOURCES:
            continue
        resource = clause.get("resource")
        payer_name = clause["from"]
        # As written -- prune has already trimmed it to what the payer can
        # deliver, and capping it a second time here would be a second answer to
        # the same question with nobody told about the difference.
        paid = int(clause.get("amount", 0))
        pool = pools.get(payer_name)

        if pool is not None:
            # Escrow holds the same capped figure, so the pool covers this in
            # the ordinary case; a shortfall means the offer was written before
            # the ceiling existed, and the rest is charged live like anyone else.
            from_pool = min(paid, pool.get(resource, 0))
            pool[resource] = pool.get(resource, 0) - from_pool
            shortfall = paid - from_pool
        else:
            shortfall = paid

        if shortfall:
            payer = nation_data.setdefault(payer_name, {})
            payer[resource] = int(payer.get(resource, 0) or 0) - shortfall

        receiver = nation_data.setdefault(clause["to"], {})
        receiver[resource] = int(receiver.get(resource, 0) or 0) + paid

    # Escrow held for terms that were pruned away has no home; give it back.
    for payer_name, leftover in pools.items():
        release_escrow(nation_data, leftover, payer_name)

    # --- 3. Everything else the clauses say ---
    # A puppet cannot leave a faction, so a subject that also leaves one does that first.
    leavers = {clause.get("nation") for clause in deal_mod.clauses(deal) if clause.get("type") == deal_mod.FACTION_EXIT}
    subjects_that_leave = []
    for clause in deal_mod.clauses(deal):
        kind = clause.get("type")

        if kind == deal_mod.VASSALIZE:
            if ends_war and clause["subject"] in leavers:
                subjects_that_leave.append(clause)
            else:
                assign_puppet(world_state.map_data, nation_data, clause["master"], clause["subject"])

        elif kind == deal_mod.DEMILITARIZE:
            restrictions = nation_data.setdefault(clause["nation"], {}).setdefault("restrictions", {})
            restrictions["demilitarized"] = max(int(restrictions.get("demilitarized", 0)),
                                                int(clause.get("turns", 0)))

        elif kind == deal_mod.MILITARY_ACCESS:
            granted = nation_data.setdefault(clause["grantor"], {}).setdefault("military_access", [])
            if clause["grantee"] not in granted:
                granted.append(clause["grantee"])

        elif kind == deal_mod.WAR_EXIT:
            remove_enemy(nation_data, clause["nation"], clause["against"])
            remove_enemy(nation_data, clause["against"], clause["nation"])

    # --- 4. The war itself ---
    if ends_war:
        dropped.extend(restore_occupied(context, deal, set(transfers), baseline=baseline))
        faction_records.record_treaty_transfers(nation_data, {
            tile: receiver for tile, receiver in transfers.items()
            if tile in by_id and by_id[tile].get("owner") == receiver
        })
        for ours in deal["sides"]["a"]:
            for theirs in deal["sides"]["b"]:
                if queries.are_at_war(ours, theirs, nation_data):
                    _clear_wargoals(nation_data, ours, theirs)
                    finalize_neutral(nation_data, ours, theirs)
        # Settlement still needs the original faction's pre-war borders.
        for clause in deal_mod.clauses(deal):
            if clause["type"] == deal_mod.FACTION_EXIT and queries.get_country_faction(clause["nation"], nation_data):
                finalize_faction_leave(nation_data, clause["nation"],
                                       rejoin_block_turns=queries.world_truce_turns(nation_data))
        for clause in subjects_that_leave:
            assign_puppet(world_state.map_data, nation_data, clause["master"], clause["subject"])

    return dropped


def restore_occupied(context, deal, ceded, *, baseline=None):
    """Hands back every province one side holds of the other's and did not win
    in the treaty. Returns notes for the settlement message.

    Peace used to leave the map exactly as the armies had left it, so a white
    peace -- which described itself as "the fighting stops, the map stands", and
    now says the pre-war borders are restored, because they are -- froze every
    conquest permanently and made the tile clauses in a treaty decorative: you
    kept what you held either way. It also made a treaty impossible to read.
    A player who took twenty-two British provinces at the table could not tell
    which of the changes on the map afterwards were the treaty's doing and which
    were the previous turn's fighting, and reasonably assumed the treaty had done
    something strange.

    Only land taken *from the other side of this war* goes home, and only to
    whoever held it when the war began. Conquests from a third party are not this
    treaty's business, and land the treaty names has just been transferred on
    purpose -- `ceded` is that set.

    That rule is deal.baseline_owners now rather than a second copy of itself
    here. It was written in this function and known nowhere else, so valuation,
    the builder screen and the preview map all went on measuring against the
    live map while execution measured against the pre-war one -- the game
    priced, drew and explained a different treaty from the one it carried out.
    """
    world_state = world_for(context)
    if baseline is None:
        baseline = deal_mod.baseline_owners(deal, world_state.map_data, world_state.nation_data)

    returned = 0
    for prov in world_state.map_data.values():
        if prov["id"] in ceded:
            continue
        was = baseline.get(int(prov["id"]))
        if was is None or was == prov.get("owner"):
            continue

        ownership.conquer_province(context, prov, was)
        returned += 1

    if returned:
        return [f"{returned} occupied {_provinces(returned)} not named in the treaty "
                f"returned to their pre-war owners."]
    return []


def _clear_wargoals(nation_data, a, b):
    for side, other in ((a, b), (b, a)):
        wargoals = nation_data.get(side, {}).get("wargoals", {})
        wargoals.pop(other, None)


def announce(context, deal, dropped=()):
    """Files a settlement in the global log, so the world hears about it.

    Wars only. The acceptance dispatcher records other bilateral agreements.
    """
    world_state = world_for(context)
    if not deal_mod.ends_war(deal):
        return

    sides = deal.get("sides", {})
    a = ", ".join(sides.get("a", [])) or "?"
    b = ", ".join(sides.get("b", [])) or "?"

    if deal_mod.is_white_peace(deal):
        log_global_event(world_state.nation_data, f"PEACE: {a} and {b} have agreed to a white peace.")
    else:
        log_global_event(world_state.nation_data, f"PEACE: {a} and {b} have signed a peace treaty.")

    for note in dropped:
        log_global_event(world_state.nation_data, f"Treaty note: {note}")


# ==========================================
# ESCROW
# ==========================================
# What a proposer promises is taken out of their hands when the offer is *sent*
# and given back if it is refused or lapses. This used to live in the trade
# screen, which meant it applied to the player and to nobody else: an AI's offer
# cost it nothing, so an accepted AI trade created materials out of thin air,
# and the old refund helper then *refunded* the AI for a rejected offer it had
# never paid for. One place, both sides, no minting.

def escrow_holdings(deal, country, economies=None):
    """{resource: amount} this country has promised away in `deal`.

    Capped at what it produces, so what is escrowed, what is delivered and what
    the other side was told are one figure. See deal.resource_cap.
    """
    holdings = {}
    for clause in deal_mod.clauses(deal):
        if clause.get("type") == deal_mod.RESOURCES and clause.get("from") == country:
            resource = clause.get("resource")
            amount = deal_mod.capped(int(clause.get("amount", 0)), country, resource,
                                     economies)
            holdings[resource] = holdings.get(resource, 0) + amount
    return holdings


def hold_escrow(nation_data, deal, country, economies=None):
    """Takes the promised resources out of circulation. Returns what was held.

    Takes the whole promise, into the negative if the stockpile does not cover
    it. It used to clamp, which sounds prudent and was the mechanism of the
    exploit: escrowing the stockpile against a promise of any size meant a
    country could offer a number it had never had, be believed, and pay what was
    in the till. Promising is spending now, and what a country may promise is
    bounded instead -- one turn's output, which is also the income that arrives
    to clear the debt.
    """
    held = {}
    stock = nation_data.setdefault(country, {})
    for resource, amount in escrow_holdings(deal, country, economies).items():
        stock[resource] = int(stock.get(resource, 0) or 0) - int(amount)
        held[resource] = int(amount)
    return held


def release_escrow(nation_data, held, country):
    """Gives back what hold_escrow took. Pass the dict it returned, not the deal --
    the deal says what was promised, this says what was actually taken."""
    stock = nation_data.setdefault(country, {})
    for resource, amount in (held or {}).items():
        if int(amount) > 0:
            stock[resource] = int(stock.get(resource, 0) or 0) + int(amount)
