"""Who runs a faction, and how that can change hands.

A faction's leader was whoever created it, permanently. Everything leadership
carries -- negotiating for the whole bloc at the peace table, kicking members,
disbanding, renaming -- stayed with that country however the war went, so a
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


def power_of(context, country, world=None):
    """How heavy this country is, on the same scale the peace table uses."""
    return war_score.country_power(context, country, world)


def _leader_of(country, nation_data):
    faction = queries.get_country_faction(country, nation_data)
    if not faction:
        return None
    leader = queries.get_faction_leader(faction, nation_data)
    return leader if leader and leader != country else None


def eligible(country, nation_data):
    """Whether this country is even in a position to challenge.

    In a faction, not running it, and free to decide its own alignment -- a
    puppet follows its master in and out of factions and does not get to lead
    one out from under it.
    """
    if not _leader_of(country, nation_data):
        return False
    return queries.can_choose_own_faction(country, nation_data)


def clears_bar(power, leader_power):
    """Whether a member's power is far enough ahead of its leader's to be gaining ground."""
    return power > 0 and power >= leader_power * c.FACTION_CHALLENGE_MARGIN


def turns_held(country, nation_data):
    """How many consecutive turns this country has outweighed its leader."""
    return int(nation_data.get(country, {}).get("faction_pressure", 0) or 0)


def can_claim(context, country):
    """Whether the claim would succeed if it were made this turn."""
    world_state = world_for(context)
    return (eligible(country, world_state.nation_data)
            and turns_held(country, world_state.nation_data) >= c.FACTION_CHALLENGE_TURNS)


def strongest_claimants(context, countries, world=None):
    """Pick one winner per faction from claims resolving in the same turn.

    Only currently qualified members are considered. Power uses the same
    country_power measure as the challenge rule. If powers tie exactly, choose
    randomly among the strongest members.
    """
    world_state = world_for(context)
    grouped = {}
    for country in set(countries):
        if not can_claim(context, country):
            continue
        faction = queries.get_country_faction(country, world_state.nation_data)
        if faction:
            grouped.setdefault(faction, []).append(country)

    winners = {}
    for faction, members in grouped.items():
        strongest_power = max(power_of(context, country, world) for country in members)
        strongest = [country for country in members
                     if power_of(context, country, world) == strongest_power]
        winners[faction] = random.choice(strongest)
    return winners


def member_strengths(context, faction):
    """Every member's strength, share and claim for the faction screen, strongest first.

    Each row holds the country, its public country_power parts, its share of the
    faction's combined strength, and its claim on the leadership. The claim is
    None when the question does not apply: the leader, a puppet, or a faction
    with no leader. Its `held` count is from the last turn processing, and
    `ahead` is now.

    Call this when the screen opens, never each frame: it reads the whole map.
    """
    nation_data = world_for(context).nation_data
    leader = queries.get_faction_leader(faction, nation_data)
    powers = war_score.country_power_breakdowns(context, queries.get_faction_members(faction, nation_data))
    combined = sum(power["total"] for power in powers.values())
    rows = []
    for country, power in powers.items():
        claim = None
        if eligible(country, nation_data):
            leader_power = powers[leader]["total"]
            claim = {"held": turns_held(country, nation_data), "needed": c.FACTION_CHALLENGE_TURNS,
                     "ahead": clears_bar(power["total"], leader_power), "margin": c.FACTION_CHALLENGE_MARGIN,
                     "leader_power": leader_power, "bar": leader_power * c.FACTION_CHALLENGE_MARGIN}
        rows.append({"nation": country, "power": power, "claim": claim,
                     "share": power["total"] / combined if combined > 0 else 0.0})
    rows.sort(key=lambda row: (-row["power"]["total"],
                               queries.get_country_display_name(row["nation"], nation_data).casefold(), row["nation"]))
    return rows


def contenders(nation_data, faction):
    """Who is closing on this faction's leadership, strongest claim first.

    [(country, turns held, turns needed), ...] for every member with a live
    claim. Reads the counter `tick` already wrote rather than re-weighing
    anybody, because the notification badge asks this every frame and
    country_power walks the whole map.
    """
    out = []
    for country in queries.get_faction_members(faction, nation_data):
        held = turns_held(country, nation_data)
        if held > 0:
            out.append((country, held, c.FACTION_CHALLENGE_TURNS))
    out.sort(key=lambda entry: (-entry[1], entry[0]))
    return out


def _holds_land(context, country):
    """Whether this country is still on the map at all."""
    return any(prov.get("owner") == country
               for prov in world_for(context).map_data.values())


def promote(context, faction, world=None):
    """Puts the strongest surviving member at the head of a leaderless faction.

    A faction whose leader was annexed used to keep its roster and lose its
    head, and nothing ever gave it another one: peace is negotiated with a
    bloc's leader (peace_scope.negotiation_role), and a bloc with no leader is
    one nobody can make peace with, ever. saves/PORTUGAL IS GONE WHY UK CANT
    PEACE is the United Kingdom stuck alone in The Portugal Pact for exactly
    that reason.

    Strength is war_score.country_power, the same scale a challenge is judged on,
    so the country that inherits the chair is the one that would have taken it.
    Returns the new leader, or None if the faction had nobody left to lead it --
    in which case the empty faction is cleared away rather than left as a name
    on a dead country's roster.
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


def repair_leaderless_factions(context):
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
            promote(context, faction)
            repaired.append(faction)
    return repaired


def tick(context, world=None):
    """Ages every member's claim on its faction's leadership by one turn.

    Walks factions rather than countries so each leader is weighed once instead of
    once per member. Runs before any action resolves, so the button a player
    sees, the number the AI decides on and the state the claim executes against
    are the same one.
    """
    world_state = world_for(context)
    nation_data = world_state.nation_data

    leaders = {}
    members = {}
    for country, data in nation_data.items():
        if not isinstance(data, dict):
            continue
        faction = queries.get_country_faction(country, nation_data)
        if not faction:
            data.pop("faction_pressure", None)
            data.pop("faction_tenure", None)
            continue
        # How long this country has been in the faction it is in now. Ages here
        # rather than being stamped at the join because every path into a
        # faction would otherwise have to remember to stamp it -- and there are
        # nine of them, including puppets dragged in behind a master and a
        # crossed invitation that bypasses the treaty layer entirely. Unlike
        # faction_pressure it counts for the leader too.
        data["faction_tenure"] = int(data.get("faction_tenure", 0) or 0) + 1
        if queries.is_faction_leader(country, nation_data):
            leaders[faction] = country
        members.setdefault(faction, []).append(country)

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

        leader_power = power_of(context, leader, world)
        for country in roster:
            data = nation_data[country]
            if country == leader or not queries.can_choose_own_faction(country, nation_data):
                data.pop("faction_pressure", None)
                continue

            if clears_bar(power_of(context, country, world), leader_power):
                data["faction_pressure"] = turns_held(country, nation_data) + 1
            else:
                data.pop("faction_pressure", None)


def transfer(nation_data, old_leader, new_leader):
    """Moves the chair. Everything else about the faction stays where it is.

    Its name, its roster and its pre-war map are all keyed by the faction rather
    than by whoever leads it, so a handover touches two booleans and the grudge
    it leaves behind. Every member's count goes back to zero: the new leader is
    a new bar, and a country that had been closing on the old one has not yet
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
