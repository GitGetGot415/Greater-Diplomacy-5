"""Who is winning, as a number both the player and the AI can argue from.

There was no such thing before. `will_ai_accept_peace` flipped on
`ai_thinks_it_can_win`, a boolean about *future* prospects, so a nation sitting
on half its enemy's territory had no more claim at the table than one that had
taken nothing -- and the comment on that function said as much: "This query acts
as a centralized place to expand logic later (e.g. check war score)."

Leverage is advisory, not a budget. Nothing here forbids a demand; it decides
how absurd one looks. That is the difference between this and a Hearts of Iron
war-score bar, and it is deliberate: an outrageous offer should be *refused*,
with the AI saying so, rather than being unclickable.

Two things make up a hand:

  occupation  how much of the other side's pre-war homeland you are standing on
  strength    both blocs' armies and economies, as a share

There was a third, weariness: how long the other side had been at it, on the
theory that a tired enemy concedes sooner. It was a turn counter and nothing
else, so it credited a side with leverage for the passage of time rather than
for anything it had done, and at 0.15 it could tip a stalemate on the calendar
alone. The whole mechanic is gone; its weight went to occupation, which is the
thing it was standing in for.

Deliberately not in data/queries/: a mod can ship its own copy of one of those files
and shadow it wholesale, which would take a brand new function down with it.
See the note at the top of map_logic/ai/ai_world.py.
"""

from data.state_access import world_for
from data.number_utils import clamp01
import data.constants as c
from data import queries
from map_logic.diplomacy import deal as deal_mod

from map_logic.diplomacy import peace_scope
from map_logic.ai import ai_world

WAR_SCORE_W_OCCUPATION = 0.65   # how much of their homeland you are standing on
WAR_SCORE_W_STRENGTH = 0.35     # armies and economies, both blocs summed


# ==========================================
# WHOSE LAND IS IT REALLY
# ==========================================

#: Both of these live in deal.py, because valuation needs them as much as this
#: module does and deal.py is the one of the two that can be imported from the
#: other without a cycle. Re-exported under their original names: the deal screen
#: and the tests reach for war_score.prewar_index, and where a pre-war owner is
#: looked up is a detail of who is winning, not of who calls it.
prewar_index = deal_mod.prewar_index
original_owner = deal_mod.original_owner


def _map_and_countries(context):
    """War scores read only map_data and nation_data, which a game context and an AIWorld snapshot both hold."""
    return context if isinstance(context, ai_world.AIWorld) else world_for(context)


def _economies(context):
    """This turn's calculate_all_economies result, from the cheapest source that has it."""
    if isinstance(context, ai_world.AIWorld):
        return context.economies
    # Local import: deal_effects imports ownership, which imports this module
    # through faction_leadership while it is still loading.
    from map_logic.diplomacy import deal_effects
    return queries.with_shared_country_income(context, deal_effects.economies_for(context) or {})


def occupation(context, side_a, side_b):
    """How much of each side's homeland the other is sitting on, 0..1 each.

    Measured in the same currency deals are priced in, so taking one industrial
    heartland counts for more than taking five empty tiles -- which is also what
    stops a side that has overrun a wasteland from reading as the winner.
    """
    world_state = _map_and_countries(context)
    homelands = deal_mod.homelands(world_state.map_data, world_state.nation_data)
    a, b = set(side_a), set(side_b)

    homeland = {"a": 0.0, "b": 0.0}
    lost = {"a": 0.0, "b": 0.0}

    for side, countries, foes in (("a", a, b), ("b", b - a, a)):
        for country in countries:
            for holder, value in homelands.values(country).items():
                homeland[side] += value
                if holder != country and holder in foes:
                    lost[side] += value

    # "a" holds what side b lost, and vice versa.
    return (clamp01(lost["b"] / homeland["b"]) if homeland["b"] else 0.0,
            clamp01(lost["a"] / homeland["a"]) if homeland["a"] else 0.0)


# ==========================================
# STRENGTH
# ==========================================

def nation_power(context, nation, world=None, viewer=None):
    """One nation's weight: its army plus its weighted income / ECONOMY_POWER_DIVISOR.

    The game's answer to "how strong is this country", and the unit _bloc_power
    sums. Public because a faction leadership challenge weighs one member
    against another and must use the same scale the peace table does -- two
    definitions of strength would be two different answers to the same question.

    With a `viewer` (and an AIWorld), the answer is that country's estimate
    instead: exact for its own side, a fog-limited guess for everyone else.
    The war-score bar and every other public reading pass no viewer.
    """
    world_state = _map_and_countries(context)
    if world is not None and viewer is not None:
        return (world.perceived_military(viewer, nation)
                + world.perceived_econ(viewer, nation) / c.ECONOMY_POWER_DIVISOR)
    if world is not None:
        return world.military(nation) + world.econ_power(nation) / c.ECONOMY_POWER_DIVISOR
    return (queries.get_military_strength(nation, world_state.map_data)
            + queries.get_economic_power(nation, _economies(context)) / c.ECONOMY_POWER_DIVISOR)


def nation_power_breakdowns(context, nations):
    """The parts of each nation's public nation_power reading, for a screen that shows the sums.

    Every nation reads the same economy sweep.
    """
    world_state = _map_and_countries(context)
    economies = _economies(context)
    breakdowns = {}
    for nation in nations:
        military = queries.get_military_strength_breakdown(nation, world_state.map_data)
        economy = queries.get_economic_power_breakdown(nation, economies)
        economy_power = economy["total"] / c.ECONOMY_POWER_DIVISOR
        breakdowns[nation] = {"military": military, "economy": economy, "economy_divisor": c.ECONOMY_POWER_DIVISOR,
                              "economy_power": economy_power, "total": military["total"] + economy_power}
    return breakdowns


def _bloc_power(context, members, world=None, viewer=None):
    """Count each member's own army and economy once."""
    return sum(nation_power(context, nation, world, viewer) for nation in members)


def strength_share(context, side_a, side_b, world=None, viewer=None):
    """Side a's share of the two blocs' combined power, 0..1. See nation_power for `viewer`."""
    power_a = _bloc_power(context, side_a, world, viewer)
    power_b = _bloc_power(context, side_b, world, viewer)
    combined = power_a + power_b
    if combined <= 0:
        return 0.5
    return clamp01(power_a / combined)


# ==========================================
# THE HAND
# ==========================================

def leverage(context, side_a, side_b, world=None, viewer=None):
    """Each side's position at the table.

    Returns {"a": 0..1, "b": 0..1, "parts": {...}} where a and b sum to 1, so the
    UI can draw one bar and the AI can read the other side's number directly.
    `parts` carries the components for the breakdown line under the bar.

    Being a *share* is the one thing this number cannot express: two sides that
    have taken nothing from each other both read 0.5, and a side that has taken
    nothing at all still reads about a third once strength is counted. That is
    fine for "who is ahead", which is what the bar says, and useless as a limit
    on what may be demanded -- for which ai_opinion reads `occupation` directly.

    `world` is an AIWorld when one is in scope, purely to reuse its memoised
    strength figures; the answer is the same without it.

    `viewer` makes this one country's reading of the war: strength comes from
    its own estimate of the other side (see nation_power). Occupation is public
    map data and reads the same for everyone. A viewer needs a `world`.
    """
    side_a, side_b = list(side_a), list(side_b)
    occ_a, occ_b = occupation(context, side_a, side_b)
    share_a = strength_share(context, side_a, side_b, world, viewer)

    parts_a = {"occupation": occ_a, "strength": share_a}
    parts_b = {"occupation": occ_b, "strength": 1.0 - share_a}

    raw_a = _raw(parts_a)
    raw_b = _raw(parts_b)
    combined = raw_a + raw_b

    if combined <= 0:
        score_a = score_b = 0.5
    else:
        score_a = raw_a / combined
        score_b = raw_b / combined

    return {"a": score_a, "b": score_b, "parts": {"a": parts_a, "b": parts_b}}


def _raw(parts):
    """One side's weighted hand, before the two are normalised against each other."""
    return (WAR_SCORE_W_OCCUPATION * parts["occupation"]
            + WAR_SCORE_W_STRENGTH * parts["strength"])


def _assess_sides(context, mine, theirs, world, viewer):
    """Assess live belligerents. An inactive signatory represents the side."""
    data = _map_and_countries(context).nation_data
    pairs = [(a, b) for a in mine for b in theirs if queries.are_at_war(a, b, data)]
    if pairs:
        our_fighters, their_fighters = map(set, zip(*pairs))
        mine = [country for country in mine if country in our_fighters]
        theirs = [country for country in theirs if country in their_fighters]
    scores = leverage(context, mine, theirs, world, viewer)
    return {"mine": scores["a"], "theirs": scores["b"],
            "parts": scores["parts"]["a"], "their_parts": scores["parts"]["b"],
            "sides": (mine, theirs)}


def between(context, nation, opponent, world=None, viewer=None):
    """Leverage from `nation`'s point of view, sides resolved from the war itself.

    The convenience form: peace_scope decides who is actually bound by a
    settlement between these two, and this reports it as
    {"mine": 0..1, "theirs": 0..1, ...}. Pass `viewer` for one country's own
    reading of the war, as leverage describes.
    """
    world_state = _map_and_countries(context)

    side_mine, side_theirs = peace_scope.war_sides(nation, opponent, world_state.nation_data)
    return _assess_sides(context, side_mine, side_theirs, world, viewer)


def for_treaty(context, nation, agreement, world=None, viewer=None):
    """Leverage for the countries named by this agreement."""
    side = deal_mod.side_of(agreement, nation)
    mine = agreement["sides"][side] if side else [nation]
    theirs = deal_mod.opponents_of(agreement, nation)
    return _assess_sides(context, mine, theirs, world, viewer)


def summary_line(parts):
    """The breakdown printed under the leverage bar."""
    return "  ".join(f"{name} {int(round(value * 100))}%"
                     for name, value in (("occupation", parts["occupation"]),
                                         ("strength", parts["strength"])))
