"""Who runs a faction, and how that can change hands.

A faction's leader was whoever created it, permanently. Everything leadership
carries -- negotiating for the whole bloc at the peace table, kicking members,
disbanding, renaming -- stayed with that nation however the war went, so a
member that outgrew its founder several times over still had to ask permission
to open talks, and still had its territory put on the table by somebody else.

Leadership is now taken rather than granted, and the rule for taking it lives
here alone: the tick that measures it, the screen that offers the button, the AI
that decides to press it and the pass that carries it out all ask this module
rather than each keeping their own copy of "stronger". Two definitions of
stronger would be two different answers to one question, which is how Round 3's
war calls came to disagree with themselves.

The rule: outweigh the leader by FACTION_CHALLENGE_MARGIN for
FACTION_CHALLENGE_TURNS consecutive turns. Both halves matter. Without the
margin, two comparable powers would pass the chair back and forth on the noise
of units being built and lost; without the streak, one good turn would be
enough.

Stdlib, `data` and war_score only.
"""

from data.state_access import world_for
import random

import data.constants as c
from data import queries
from map_logic.diplomacy import faction_records, war_score


def power_of(context, nation, world=None):
    """How heavy this nation is, on the same scale the peace table uses."""
    return war_score.nation_power(context, nation, world)


def _leader_of(nation, nation_data):
    faction = queries.get_country_faction(nation, nation_data)
    if not faction:
        return None
    leader = queries.get_faction_leader(faction, nation_data)
    return leader if leader and leader != nation else None


def eligible(nation, nation_data):
    """Whether this nation is even in a position to challenge.

    In a faction, not running it, and free to decide its own alignment -- a
    puppet follows its master in and out of factions and does not get to lead
    one out from under it.
    """
    if not _leader_of(nation, nation_data):
        return False
    return queries.can_choose_own_faction(nation, nation_data)


def outweighs(context, nation, world=None):
    """Whether `nation` is far enough ahead of its leader to be gaining ground.

    False for anyone with no leader to be ahead of, so a caller can ask this of
    any nation without checking first.
    """
    world_state = world_for(context)
    leader = _leader_of(nation, world_state.nation_data)
    if not leader:
        return False

    mine = power_of(context, nation, world)
    theirs = power_of(context, leader, world)
    if mine <= 0:
        return False
    return mine >= theirs * c.FACTION_CHALLENGE_MARGIN


def turns_held(nation, nation_data):
    """How many consecutive turns this nation has outweighed its leader."""
    return int(nation_data.get(nation, {}).get("faction_pressure", 0) or 0)


def can_claim(context, nation):
    """Whether the claim would succeed if it were made this turn."""
    world_state = world_for(context)
    return (eligible(nation, world_state.nation_data)
            and turns_held(nation, world_state.nation_data) >= c.FACTION_CHALLENGE_TURNS)


def strongest_claimants(context, nations, world=None):
    """Pick one winner per faction from claims resolving in the same turn.

    Only currently qualified members are considered. Power uses the same
    nation_power measure as the challenge rule. If powers tie exactly, choose
    randomly among the strongest members.
    """
    world_state = world_for(context)
    grouped = {}
    for nation in set(nations):
        if not can_claim(context, nation):
            continue
        faction = queries.get_country_faction(nation, world_state.nation_data)
        if faction:
            grouped.setdefault(faction, []).append(nation)

    winners = {}
    for faction, members in grouped.items():
        strongest_power = max(power_of(context, nation, world) for nation in members)
        strongest = [nation for nation in members
                     if power_of(context, nation, world) == strongest_power]
        winners[faction] = random.choice(strongest)
    return winners


def standing(context, nation, world=None):
    """(turns held, turns needed, ahead right now) for a member, or None.

    What the faction screen prints. None when the question does not apply --
    no faction, already leading it, or a puppet.
    """
    world_state = world_for(context)
    if not eligible(nation, world_state.nation_data):
        return None
    return (turns_held(nation, world_state.nation_data), c.FACTION_CHALLENGE_TURNS,
            outweighs(context, nation, world))


def strength_comparison(context, nation):
    """Both power breakdowns and the bar for the faction screen's help popup.

    None when `nation` has no leader to measure against. The totals are the
    public nation_power reading that tick() compares.
    """
    world_state = world_for(context)
    leader = _leader_of(nation, world_state.nation_data)
    if not leader:
        return None
    mine = war_score.nation_power_breakdown(context, nation)
    theirs = war_score.nation_power_breakdown(context, leader)
    return {"leader": leader, "mine": mine, "theirs": theirs,
            "margin": c.FACTION_CHALLENGE_MARGIN, "bar": theirs["total"] * c.FACTION_CHALLENGE_MARGIN,
            "turns_held": turns_held(nation, world_state.nation_data),
            "turns_needed": c.FACTION_CHALLENGE_TURNS}


def contenders(nation_data, faction):
    """Who is closing on this faction's leadership, strongest claim first.

    [(nation, turns held, turns needed), ...] for every member with a live
    claim. Reads the counter `tick` already wrote rather than re-weighing
    anybody, because the faction screen and the notification badge both ask this
    every frame and nation_power walks the whole map.
    """
    out = []
    for nation in queries.get_faction_members(faction, nation_data):
        held = turns_held(nation, nation_data)
        if held > 0:
            out.append((nation, held, c.FACTION_CHALLENGE_TURNS))
    out.sort(key=lambda entry: (-entry[1], entry[0]))
    return out


def _holds_land(context, nation):
    """Whether this nation is still on the map at all."""
    return any(prov.get("owner") == nation
               for prov in world_for(context).map_data.values())


def promote(context, faction, world=None):
    """Puts the strongest surviving member at the head of a leaderless faction.

    A faction whose leader was annexed used to keep its roster and lose its
    head, and nothing ever gave it another one: peace is negotiated with a
    bloc's leader (peace_scope.negotiation_role), and a bloc with no leader is
    one nobody can make peace with, ever. saves/PORTUGAL IS GONE WHY UK CANT
    PEACE is the United Kingdom stuck alone in The Portugal Pact for exactly
    that reason.

    Strength is war_score.nation_power, the same scale a challenge is judged on,
    so the nation that inherits the chair is the one that would have taken it.
    Returns the new leader, or None if the faction had nobody left to lead it --
    in which case the empty faction is cleared away rather than left as a name
    on a dead nation's roster.
    """
    world_state = world_for(context)
    nation_data = world_state.nation_data
    if not faction or queries.get_faction_leader(faction, nation_data):
        return None

    roster = [n for n in queries.get_faction_members(faction, nation_data)
              if queries.can_choose_own_faction(n, nation_data) and _holds_land(context, n)]

    if not roster:
        # Nothing left to lead. Puppets in here follow their masters, who are
        # not in this faction either, so let go of the whole thing.
        for member in queries.get_faction_members(faction, nation_data):
            queries.set_country_faction(nation_data, member, "")
            queries.set_faction_leadership(nation_data, member, False)
            nation_data[member].pop("faction_pressure", None)
        faction_records.set_pre_war_map(nation_data, faction, None)
        return None

    heir = max(roster, key=lambda n: (power_of(context, n, world), n))
    transfer(nation_data, None, heir)
    return heir


def repair_leaderless_factions(context, world=None):
    """Give every surviving faction exactly one leader.

    A normal turn calls :func:`tick`, which repairs an orphaned chair before it
    measures challenges.  Saves, however, are playable before their first turn
    and older/edited saves can contain a faction with no leader at all.  Repair
    those immediately after loading as well, so the diplomacy UI never has to
    guess whether a member is a puppet merely because there is no chair to
    challenge.

    Returns the factions whose roster changed.  The deterministic order keeps
    load migration stable when several old factions need repair at once.
    """
    world_state = world_for(context)
    nation_data = world_state.nation_data
    factions = queries.get_faction_names(nation_data)
    repaired = []
    for faction in factions:
        if not queries.get_faction_leader(faction, nation_data):
            promote(context, faction, world)
            repaired.append(faction)
    return repaired


def tick(context, world=None):
    """Ages every member's claim on its faction's leadership by one turn.

    Walks factions rather than nations so each leader is weighed once instead of
    once per member. Runs before any action resolves, so the button a player
    sees, the number the AI decides on and the state the claim executes against
    are the same one.
    """
    world_state = world_for(context)
    nation_data = world_state.nation_data

    leaders = {}
    members = {}
    for nation, data in nation_data.items():
        if not isinstance(data, dict):
            continue
        faction = queries.get_country_faction(nation, nation_data)
        if not faction:
            data.pop("faction_pressure", None)
            data.pop("faction_tenure", None)
            continue
        # How long this nation has been in the faction it is in now. Ages here
        # rather than being stamped at the join because every path into a
        # faction would otherwise have to remember to stamp it -- and there are
        # nine of them, including puppets dragged in behind a master and a
        # crossed invitation that bypasses the treaty layer entirely. Unlike
        # faction_pressure it counts for the leader too.
        data["faction_tenure"] = int(data.get("faction_tenure", 0) or 0) + 1
        if queries.is_faction_leader(nation, nation_data):
            leaders[faction] = nation
        members.setdefault(faction, []).append(nation)

    for faction, roster in members.items():
        leader = leaders.get(faction)
        if not leader:
            # A faction with nobody at the head of it -- the leader was annexed,
            # or a save predates the succession rule. Give it one before
            # measuring, because the alternative is a bloc that can never make
            # peace with anybody. promote clears every counter on its way past,
            # so the new leader is a new bar and nobody is credited a turn they
            # spent outweighing somebody who is no longer there.
            leader = promote(context, faction, world)
            if not leader:
                continue

        bar = power_of(context, leader, world) * c.FACTION_CHALLENGE_MARGIN
        for nation in roster:
            data = nation_data[nation]
            if nation == leader or not queries.can_choose_own_faction(nation, nation_data):
                data.pop("faction_pressure", None)
                continue

            mine = power_of(context, nation, world)
            if mine > 0 and mine >= bar:
                data["faction_pressure"] = turns_held(nation, nation_data) + 1
            else:
                data.pop("faction_pressure", None)


def transfer(nation_data, old_leader, new_leader):
    """Moves the chair. Everything else about the faction stays where it is.

    Its name, its roster and its pre-war map are all keyed by the faction rather
    than by whoever leads it, so a handover touches two booleans and the grudge
    it leaves behind. Every member's count goes back to zero: the new leader is
    a new bar, and a nation that had been closing on the old one has not yet
    outweighed anybody.
    """
    faction = queries.get_country_faction(new_leader, nation_data)

    for member in queries.get_faction_members(faction, nation_data):
        queries.set_faction_leadership(nation_data, member, member == new_leader)
        nation_data[member].pop("faction_pressure", None)

    if old_leader in nation_data:
        queries.set_faction_leadership(nation_data, old_leader, False)
        queries.add_temporary_modifier(old_leader, new_leader, "deposed",
                                       c.REL_MOD_DEPOSED, nation_data)
    return faction
