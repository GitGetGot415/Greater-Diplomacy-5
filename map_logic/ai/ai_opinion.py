"""How much a nation wants a thing, rather than whether it is merely allowed.

The AI's grand strategy ran on two booleans. `ai_thinks_it_can_win` returned
true when border strength was 1.2x and global power 0.8x, and that was the whole
of its reasoning about war; `will_ai_accept_peace` flipped on the same function.
Relations were computed, displayed on the map, and consulted by exactly one
branch of one function -- which OR'd them with a shared-enemy check that usually
bypassed them anyway. A nation you had been friendly with for a hundred turns
was exactly as likely to be invaded as a sworn enemy.

Everything here is a degree instead of a threshold, so the same position can
produce different choices from different nations, and relations and temperament
both count. It works with the LLM off; Phase 4 layers a model on top of these
numbers rather than replacing them.

Stdlib and `data` only.
"""

import collections
import math

import data.constants as c
from map_logic.ai import ai_prompts, ai_tuning
from data.number_utils import clamp01
from data import queries
from map_logic.ai import ai_personality
from map_logic.diplomacy import guarantees, war_calls

from map_logic.diplomacy import deal as deal_mod, peace_scope, war_score
from map_logic.ai import ai_unit_eval
from data.number_utils import count_label


def _sigmoid(value, midpoint, steepness):
    """0..1, crossing 0.5 at `midpoint`. The soft version of a threshold."""
    try:
        return 1.0 / (1.0 + math.exp(-steepness * (value - midpoint)))
    except OverflowError:
        return 0.0 if value < midpoint else 1.0


def traits(world, nation, scenario_settings=None):
    return ai_personality.get(world.nation_data, nation, scenario_settings)


def war_load(world, nation):
    """How stretched this nation already is, 0..1.

    A nation at war with three neighbours should be markedly less keen on a
    fourth, which nothing in the old logic expressed -- it evaluated every
    target in isolation.
    """
    enemies = [e for e in queries.get_enemies(nation, world.nation_data)
               if e in world.nation_data]
    if not enemies:
        return 0.0
    return clamp01(len(enemies) / float(ai_tuning.AI_WAR_LOAD_SATURATION))


def target_value(world, nation, target):
    """How much this nation stands to gain from taking the target's land, 0..1."""
    contested = world.claim_pressure.get((target, nation), 0)
    owned = max(1, len(world.provs_by_owner.get(target, ())))
    return clamp01(contested / float(owned))


def war_desire(world, nation, target, scenario_settings=None):
    """How much `nation` wants a war with `target`, 0..1.

    On land the two power terms are those of AIWorld.power_ratio. Across
    nearby water, overall power stands in for a nonexistent land front. The
    terms are read as degrees rather than as a pass/fail, with the crossover moved
    by how cautious this nation is, so a bold country gambles on odds a careful
    one turns down. The remaining terms are what the old logic had no way to
    say at all: that we like them, that their guarantors would join, that we
    are already fighting two wars.
    """
    person = traits(world, nation, scenario_settings)
    caution = person.get("caution", 0.5)

    border_ratio, global_ratio = world.war_power_ratio(nation, target)

    # Each of these is 0..1 in its own right and they are *averaged*, not added.
    # Summing them saturated the clamp at the top of the range -- any nation
    # with decent odds came out at 1.0 whatever it thought of the target -- and
    # in a full run that produced almost twice as many wars as the old boolean
    # it was supposed to be a more considered version of.
    odds = (ai_tuning.AI_WAR_BORDER_SHARE * _sigmoid(border_ratio,
                                             c.AI_WAR_STRENGTH_THRESHOLD * (0.7 + 0.6 * caution),
                                             ai_tuning.AI_ODDS_STEEPNESS)
            + (1.0 - ai_tuning.AI_WAR_BORDER_SHARE) * _sigmoid(global_ratio,
                                                      c.AI_GLOBAL_STRENGTH_THRESHOLD * (0.7 + 0.6 * caution),
                                                      ai_tuning.AI_ODDS_STEEPNESS))

    appetite = (ai_tuning.AI_W_CLAIM * target_value(world, nation, target)
                + ai_tuning.AI_W_AGGRO * person.get("aggression", 0.5)
                + ai_tuning.AI_W_AMBITION * person.get("ambition", 0.5))

    core = ai_tuning.AI_WAR_ODDS_SHARE * odds + (1.0 - ai_tuning.AI_WAR_ODDS_SHARE) * appetite

    # Relations now suppress war, which they have never done. Measured from
    # neutral upward only: being disliked does not by itself make a nation
    # attack you, that is what aggression is for, but being genuinely friendly
    # holds it back.
    goodwill = clamp01(max(0.0, world.relation(nation, target)) / 200.0)
    restraint = (ai_tuning.AI_W_RELATION * goodwill
                 + ai_tuning.AI_W_OVEREXTENSION * war_load(world, nation))

    # Declaring on a guaranteed country also declares on every guarantor. The
    # strongest promised response is enough to deter a weak attacker, while a
    # clear great-power advantage can still carry a war through this restraint.
    guarantors = [g for g in guarantees.guarantors_of(target, world.nation_data)
                  if g != nation]
    if guarantors:
        strongest_response = min(world.power_ratio(nation, guarantor)[1]
                                 for guarantor in guarantors)
        guarantee_risk = 1.0 - _sigmoid(strongest_response, 1.0,
                                         ai_tuning.AI_ODDS_STEEPNESS)
        restraint += ai_tuning.AI_GUARANTEE_RESTRAINT * (0.45 + 0.55 * guarantee_risk)

    return clamp01(core - restraint)


def may_reopen_war(world, nation, enemy):
    """Require a fresh strategic reason while the last settlement is still recent."""
    from map_logic.ai import ai_evaluation  # Reuse the declaration reader without an import cycle.

    data = world.nation_data
    if not war_calls.recently_settled(nation, enemy, data):
        return True

    days = queries.get_days_per_turn(world.scenario_settings)
    for ally in queries.get_enemies(enemy, data):
        if war_calls.are_pledged(nation, ally, data):
            declaration = ai_evaluation.war_origin(
                data, ally, enemy, world.current_date, days, max_age=ai_tuning.AI_WAR_REENTRY_DEFENSIVE_TURNS)
            if declaration and declaration[0] == "they":
                return True

    if world.homeland_border_threatened(nation, enemy):
        return True
    return (world.perceived_power_ratio(nation, enemy)[1] >= ai_tuning.AI_WAR_REENTRY_POWER_RATIO
            and war_desire(world, nation, enemy, world.scenario_settings) >= ai_tuning.AI_WAR_DESIRE_THRESHOLD)


def wars_to_join(world, fighter, joiner):
    """Wars the AI has reason to enter after the shared legal checks."""
    return [enemy for enemy in war_calls.unshared_wars(fighter, joiner, world.nation_data)
            if may_reopen_war(world, joiner, enemy)]


def peace_appetite(world, nation, enemy, scenario_settings=None, *, agreement=None, scores=None):
    """How much this nation wants out of its war with `enemy`, 0..1.

    Losing and cautious push toward the table. There was a third term, war
    weariness -- how many turns the war had run, over a fixed twenty-five -- and
    it is gone. It was the second-heaviest weight here, which meant a nation
    winning a long war would sue for peace because of the calendar rather than
    because of anything happening on the map, and the same counter was reading
    as "leverage" on the war-score bar besides. What a nation wants out of a war
    is now decided by how the war is going.

    How the war is going has two halves: the military balance, and how much of
    the nation's homeland the enemy is standing on. Reading only the first, a
    nation with most of its land overrun but an army still comparable to the
    enemy's never wanted to talk. See AI_W_PEACE_OCCUPIED for how they combine.

    Military strength and occupation use the sides covered by the treaty.
    Under fog of war the AI estimates enemy power. When the front supplies no
    strength estimate, overall power provides the military balance.
    """
    person = traits(world, nation, scenario_settings)
    if scores is None:
        scores = (war_score.for_treaty(world, nation, agreement, world, viewer=nation) if agreement is not None
                  else war_score.between(world, nation, enemy, world, viewer=nation))
    ratio = scores["parts"]["strength"] / max(1e-9, scores["their_parts"]["strength"])
    our_front, their_front = world.treaty_front_strength(nation, *scores["sides"])
    if our_front or their_front:
        ratio = (ratio + our_front / max(1.0, their_front)) / 2.0
    outgunned = 1.0 - _sigmoid(ratio, 1.0, ai_tuning.AI_ODDS_STEEPNESS)
    occupied = scores["their_parts"]["occupation"]
    losing = 1.0 - (1.0 - outgunned) * (1.0 - clamp01(ai_tuning.AI_W_PEACE_OCCUPIED * occupied))

    return clamp01(ai_tuning.AI_PEACE_LOSING_SHARE * losing
                    + (1.0 - ai_tuning.AI_PEACE_LOSING_SHARE) * person.get("caution", 0.5))


#: What peace_verdict answers with. `slack` is how far past the line the offer
#: landed -- positive accepted, negative refused, and the size of it is how
#: comfortably. `reason` names whichever constraint actually decided it, in the
#: second person, for the line under the leverage bar.
#: A verdict, and the sentence explaining it twice over.
#:
#: `reason` is what it has always been -- the nation's own words about its own
#: position, which is right for ai_evaluation, where it goes into the model's
#: system prompt as that leader's private reasoning.
#:
#: `detail` is the same sentence as a template, so the same facts can be said to
#: somebody else about them. The builder screen printed `reason` verbatim under a
#: leverage bar labelled "You 41% / Them 59%", so the player read "we are winning
#: this war; 59% of the leverage is ours" and took the 59% for their own. The
#: numbers agreed all along; only the pronouns did not.
#: `detail` defaults to empty so anything that built a three-field Peace -- a
#: test, a mod -- still can, and reason_about falls back to `reason` for it.
Peace = collections.namedtuple("Peace", "accepted slack reason detail",
                               defaults=("",))

#: The two ways of saying a reason. Only pronouns vary: every figure is already
#: formatted into the template, and nations take plural verbs in both voices, so
#: "we hold" and "they hold" are both correct with no conjugation table.
VOICE_SELF = {"we": "we", "us": "us", "our": "our", "ours": "ours"}
VOICE_OTHER = {"we": "they", "us": "them", "our": "their", "ours": "theirs"}


def _verdict(accepted, slack, detail):
    """A verdict from one reason template, said both ways."""
    return Peace(accepted, slack, detail.format(**VOICE_SELF), detail)


def reason_about(verdict):
    """The verdict's reason told to a third party about the nation that holds it.

    What a screen wants: "you hold 7% of their land and are asking for 36% of
    their country", rather than that same sentence in the first person, printed
    to the one person in the conversation who is not its author.
    """
    detail = getattr(verdict, "detail", "")
    return detail.format(**VOICE_OTHER) if detail else verdict.reason


def peace_verdict(world, nation, proposer, agreement, scenario_settings=None):
    """What this nation makes of the offered terms, and by how much.

    It reads the terms rather than the first two words of the sentence they were
    written in -- the version before the rework tested `peace_type.startswith`
    against three constants and fell through to `return True`, so every AI peace
    was agreed unconditionally. That is long fixed. What this rewrite adds is a
    price on *stopping*.

    Four quantities, all as fractions of what this nation is worth to itself:

      demand      what the deal takes from us
      sweetener   what it hands us, with cash capped (see AI_PEACE_CASH_OFFSET_CAP)
      willingness their leverage plus how badly we want out
      war_prize   what we still expect to win by fighting on

    accept  <=>  the war is old enough
            and  demand fits inside what their occupation entitles them to ask
            and  willingness + sweetener >= demand + war_prize + margin

    The two gates in the middle are the ones that were missing, and each maps to
    a save that went wrong. Without `war_prize`, peace was free: a nation being
    handed anything at all -- one material, in `ITS THAT SIMPLE` -- came out
    ahead by arithmetic and signed, one turn into a war it was winning, because
    the old shortcut read `demand <= 0` and returned `gain > 0`. Without the
    occupation ceiling, a demand was weighed only against a *share* of leverage,
    which never approaches zero, so Germany could be handed the British Isles
    without a soldier on them.

    The ceiling is _land_cap_breach, and both sides of its comparison are shares
    of the same nation priced the same way. They were not, which made it far too
    strict in exactly the situation it was written for -- see the note there.
    """

    nation_data = world.nation_data
    if not deal_mod.is_deal(agreement):
        agreement = peace_scope.offered_peace(proposer, nation, "PEACE_TREATY", agreement, nation_data)
        agreement = peace_scope.with_separate_peace_cost(agreement, proposer, nation, nation_data)

    map_data = world.map_data
    departing = (peace_scope.departing_member(nation, proposer, nation_data)
                 or peace_scope.departing_member(proposer, nation, nation_data))
    duration = peace_scope.war_age(agreement, nation, proposer, nation_data)
    if departing == nation:
        held = deal_mod.occupied_fraction(agreement, nation, map_data, nation_data,
                                          whole_side=False, prewar_only=True)
        if held < ai_tuning.AI_SEPARATE_PEACE_OCCUPATION:
            return _verdict(False, _REFUSED_FLAT,
                            f"{{we}} will consider leaving {{our}} faction when at least "
                            f"{_pct(ai_tuning.AI_SEPARATE_PEACE_OCCUPATION)} of {{our}} homeland is occupied")

    # Stopping a war we have barely started is its own decision. This used to be
    # waived for anyone offering us something, which is precisely how a war two
    # turns old was settled for a single material.
    if not departing and duration < ai_tuning.MIN_TURNS_FOR_CEASEFIRE:
        return _verdict(False, _REFUSED_FLAT,
                        f"{{we}} have been at war {count_label(duration, 'turn')}; "
                        f"there is nothing to settle yet")

    book = deal_mod.ledger(agreement, nation, map_data, nation_data)
    worth = deal_mod.side_worth(agreement, nation, map_data, nation_data)

    # A bloc leader may put a member's territory on the table, so a treaty costs
    # whichever is worse: what the coalition gives up as a share of the
    # coalition, or what its hardest-hit member gives up as a share of itself.
    # Only the first of those existed, and "a fraction of the Allies" is exactly
    # how handing over the whole United Kingdom read as a modest request.
    bloc_demand = (book["given_land"] + book["given_other"]) / worth
    demand = max(bloc_demand, _worst_hit_member(agreement, nation, map_data, nation_data))
    sweetener = book["got_land"] / worth
    cash = book["got_other"] / worth
    # Goods may soften a territorial demand but never buy one outright.
    sweetener += min(cash, demand * ai_tuning.AI_PEACE_CASH_OFFSET_CAP) if demand > 0 else cash

    # The coalition's own demand here, not `demand` -- that is the worse of two
    # figures on two different scales, and pairing it with the coalition's
    # occupation reintroduces exactly the mismatch _land_cap_breach exists to
    # avoid: a member-sized loss weighed against a bloc-sized grip. Each level
    # is checked against itself inside.
    # Membership has a political cost in the verdict and never uses land allowance.
    land_agreement = deal_mod.with_clauses(agreement, [
        clause for clause in deal_mod.clauses(agreement) if clause["type"] != deal_mod.FACTION_EXIT
    ]) if departing else agreement
    exit_value = (sum(deal_mod.clause_value(clause, map_data, nation_data)
                      for clause in deal_mod.clauses(agreement)
                      if clause["type"] == deal_mod.FACTION_EXIT and clause.get("nation") == nation)
                  if departing == nation else 0.0)
    breach = _land_cap_breach(land_agreement, nation, map_data, nation_data,
                              max(0.0, bloc_demand - exit_value / worth - sweetener))
    if breach:
        whose, asked, occupied = breach
        land = "{our} land" if whose is None else f"{whose}'s land"
        country = "{our} country" if whose is None else "it"
        return _verdict(False, _REFUSED_FLAT,
                        f"you hold {_pct(occupied)} of {land} and are asking "
                        f"for {_pct(asked)} of {country}")

    # This nation's own reading of the war, not the exact figures: see
    # war_score.leverage on `viewer`.
    scores = war_score.for_treaty(world, nation, agreement, world, viewer=nation)
    occupied = deal_mod.occupied_fraction(agreement, nation, map_data, nation_data)
    appetite = peace_appetite(world, nation, proposer, scenario_settings, scores=scores)
    willingness = (ai_tuning.AI_PEACE_LEVERAGE_SHARE * scores["theirs"]
                   + (1.0 - ai_tuning.AI_PEACE_LEVERAGE_SHARE) * appetite)
    war_prize = ai_tuning.AI_PEACE_PRIZE_W * scores["mine"]
    restored, allied_relief = _peace_continuation_value(world, nation, agreement, departing, worth)
    war_prize = max(war_prize, restored) + allied_relief

    caution = traits(world, nation, scenario_settings).get("caution", 0.5)
    margin = ai_tuning.AI_PEACE_MARGIN_BASE + ai_tuning.AI_PEACE_MARGIN_CAUTION * caution

    slack = (willingness + sweetener) - (demand + war_prize + margin)
    # The sentence quotes the exact share, which the leverage bar also draws.
    exact_share = war_score.for_treaty(world, nation, agreement, world)["mine"]
    detail = ("{our} allies could help {us} recover the land this treaty would cede"
              if slack < 0 <= slack + allied_relief
              else _peace_reason(slack, demand, war_prize, exact_share, occupied))
    return _verdict(slack >= 0, slack, detail)


def _peace_continuation_value(world, nation, agreement, departing, worth):
    """Value of holdings being returned and recoverable homeland being conceded."""
    map_data, data = world.map_data, world.nation_data
    prewar = deal_mod.prewar_index(data)
    transfers = deal_mod.tile_transfers(agreement, map_data, data)
    baseline = deal_mod.baseline_owners(agreement, map_data, data)
    opponents = set(deal_mod.opponents_of(agreement, nation))
    side = deal_mod.side_of(agreement, nation)
    ours = set(agreement["sides"][side]) if side else {nation}
    restored = 0.0
    at_risk = {}
    for province in map_data.values():
        tile, holder = province["id"], province.get("owner")
        settled_owner = transfers.get(tile, baseline.get(tile, holder))
        if holder in ours and settled_owner in opponents and baseline.get(tile) == settled_owner:
            restored += deal_mod.tile_value(province)
        if (departing == nation and holder in opponents and settled_owner != nation
                and deal_mod.original_owner(province, prewar) == nation):
            at_risk[tile] = province
    return restored / worth, world.allied_relief_value(nation, at_risk) / worth if at_risk else 0.0


#: Slack reported for a refusal that no amount of sweetening fixes -- the war is
#: too young, or the demand is past what occupation entitles them to. Well below
#: the worst verdict band so it always reads as flat refusal.
_REFUSED_FLAT = -1.0
#: Slack for an acceptance that no term can change, the mirror of _REFUSED_FLAT.
_ACCEPTED_FLAT = 1.0


def _pct(fraction):
    return f"{int(round(max(0.0, min(1.0, fraction)) * 100))}%"


def _worst_hit_member(deal, nation, map_data, nation_data):
    """The heaviest loss any one nation on our side is being asked to take."""

    side = deal_mod.side_of(deal, nation)
    if not side:
        return 0.0
    return max((deal_mod.demand_fraction(deal, member, map_data, nation_data,
                                         whole_side=False)
                for member in deal["sides"][side]), default=0.0)


def _land_cap_breach(deal, nation, map_data, nation_data, net_demand):
    """The worst place this deal asks for more land than occupation entitles.

    Returns (whose, asked, occupied) or None. `whose` is None for the coalition
    as a whole and a member's name otherwise.

    The rule -- you may demand at most AI_PEACE_LAND_ALLOWANCE times the share of
    a country you are actually holding -- is the one that stops an army which has
    not landed in Britain being handed Britain. Both halves have to be shares of
    the *same* thing for that comparison to mean anything, and they were not:
    the demand was measured against the hardest-hit member, and the occupation
    against the whole coalition in a different price table. Twenty-two British
    provinces read as 7% of the Allied homeland against a demand of 36% of the
    United Kingdom, so asking for two of the twenty-two was refused outright.

    Checked at both levels, each against itself: a coalition cannot be stripped
    beyond what is held of it, and neither can any one member of it.
    """

    side = deal_mod.side_of(deal, nation)
    if not side:
        return None

    def over(subject, asked, whole_side):
        occupied = deal_mod.occupied_fraction(deal, subject, map_data, nation_data,
                                              whole_side=whole_side)
        allowance = max(ai_tuning.AI_PEACE_MIN_ALLOWANCE,
                        min(1.0, occupied * ai_tuning.AI_PEACE_LAND_ALLOWANCE))
        return (asked, occupied) if asked > allowance else None

    worst = None
    coalition = over(nation, net_demand, True)
    if coalition:
        worst = (None, *coalition)

    for member in deal["sides"][side]:
        asked = deal_mod.demand_fraction(deal, member, map_data, nation_data,
                                         whole_side=False)
        hit = over(member, asked, False)
        if hit and (worst is None or hit[0] - hit[1] > worst[1] - worst[2]):
            worst = (None if member == nation else member, *hit)
    return worst


def _peace_reason(slack, demand, war_prize, leverage_share, occupied):
    """One sentence naming whichever term is actually driving the answer.

    A template over VOICE_SELF / VOICE_OTHER -- see the note on Peace. Every
    figure is formatted in here; only the pronouns are left to the reader.
    """
    if slack >= 0:
        if demand <= 0:
            return "the fighting has gone on long enough"
        return f"{_pct(demand)} of {{our}} country is a price {{we}} can live with"
    if war_prize > demand + 0.05:
        return (f"{{we}} are winning this war; {_pct(leverage_share)} "
                f"of the leverage is {{ours}}")
    if demand > 0:
        return (f"you hold {_pct(occupied)} of {{our}} land and are asking for "
                f"{_pct(demand)} of {{our}} country")
    return "{we} are not ready to stop"


def verdict_band(slack):
    """(filled dots, out of, sentence) for a slack figure. See AI_VERDICT_BANDS."""
    total = len(ai_tuning.AI_VERDICT_BANDS)
    for threshold, dots, text in ai_tuning.AI_VERDICT_BANDS:
        if slack >= threshold:
            return dots, total, text
    _threshold, dots, text = ai_tuning.AI_VERDICT_BANDS[-1]
    return dots, total, text


def ratifies(world, member, deal, map_data, scenario_settings=None):
    """Whether a bound faction member swallows terms its leader signed for it.

    A leader negotiates for the whole bloc and may put a member's own territory
    on the table. The member's only recourse is to refuse -- which leaves the
    faction and leaves it at war alone -- so this weighs exactly what the deal
    costs *it*, not what the bloc as a whole came out with.
    """

    if naive_verdict(scenario_settings, world):
        return True
    loss = deal_mod.demand_fraction(deal, member, map_data, world.nation_data,
                                    whole_side=False)
    if loss <= 0:
        return True

    enemies = deal_mod.opponents_of(deal, member)
    if not enemies:
        return False
    appetite = peace_appetite(world, member, enemies[0], scenario_settings, agreement=deal)
    return appetite >= loss * ai_tuning.AI_RATIFY_STRICTNESS


def _goods_worth(goods, prices):
    return sum(prices.get(res, 1.0) * float(amount) for res, amount in goods.items())


def _goods_flow(world, nation, sender, receive, give, prices, scenario_settings=None):
    """(what the goods on the table are worth to us, what ours are worth), gross.

    Kept as two figures rather than one net. Netting is right for the decision
    and wrong for saying what is happening: a nation being offered 424 fuel for
    25,770 materials comes out negative overall, and reporting that as "they are
    being offered nothing for it" is exactly the class of sentence this round
    exists to remove.
    """
    person = traits(world, nation, scenario_settings)
    gained = _goods_worth(receive, prices)
    lost = _goods_worth(give, prices)

    goodwill = (world.relation(nation, sender) / 200.0) * person.get("trust", 0.5)
    return gained, lost * (1.0 - ai_tuning.AI_TRADE_GOODWILL_DISCOUNT * goodwill)


def _trade_prices(world, nation):
    """What this nation's own scarcity says its goods are worth."""

    return ai_unit_eval.resource_prices(world.economies.get(nation, {}),
                                        world.nation_data.get(nation, {}))


def _as_goods(deal_value, prices):
    """A deal-table value in one nation's own price terms.

    DEAL_VALUE_RESOURCE_PRICES is the game's exchange rate between ground and
    goods -- set so that a bare province costs about 12,500 materials. Dividing
    by it turns a province back into the pile of materials it is priced as,
    which this nation can then value by its own scarcity alongside everything
    else on the table. Two pricing systems meet here and neither is discarded.
    """
    per_material = c.DEAL_VALUE_RESOURCE_PRICES.get("materials") or 0.02
    return (deal_value / per_material) * prices.get("materials", 1.0)


def trade_balance(world, nation, sender, agreement, scenario_settings=None,
                  prices=None):
    """(what this nation gains, what it gives up) for a trade, both >= 0.

    In the nation's own currency, with land and goods in the same units, so the
    two figures can be compared and shown. trade_verdict is written on top of
    this and the builder screen reads it directly, which is the point: the
    balance line the player is shown and the number the engine decides on are
    one computation.

    Land was simply absent before. resource_flows walks the clause list and
    skips everything that is not RESOURCES, so a TILES term was worth nothing at
    all to a trade -- which is how the whole of Bulgaria was bought for one
    material, and why the AI's own explanation of it read "they are asking
    nothing of us": it was telling the truth about what it could see.
    """

    map_data = world.map_data
    nation_data = world.nation_data
    prices = _trade_prices(world, nation) if prices is None else prices

    receive, give = deal_mod.resource_flows(agreement, nation)
    gained, lost = _goods_flow(world, nation, sender, receive, give, prices,
                               scenario_settings)

    # Only the land columns of the ledger: the other two are the same resource
    # clauses _goods_flow has already priced, and at the peace table's flat rate
    # rather than this nation's own.
    book = deal_mod.ledger(agreement, nation, map_data, nation_data)
    gained += _as_goods(book["got_land"], prices)
    lost += _as_goods(book["given_land"], prices)

    return max(0.0, gained), max(0.0, lost)


def trade_goodwill(nation, agreement, economies, nation_data):
    """How much a completed trade improves this nation's opinion of its partner, 0 or more.

    The net materials and fuel gained, at this nation's own scarcity prices, as
    a share of one turn of its income. Land and subjects are not counted. The
    goodwill discount in _goods_flow is left out, or a good opinion would make
    every later trade raise the opinion further.
    """
    if not economies:
        return 0
    econ = economies.get(nation, {})
    prices = ai_unit_eval.resource_prices(econ, nation_data.get(nation, {}))
    receive, give = deal_mod.resource_flows(agreement, nation)
    net = _goods_worth(receive, prices) - _goods_worth(give, prices)
    income = _goods_worth({res: econ.get("total_inc", {}).get(res, 0) for res in c.TRADE_RESOURCE_KEYS}, prices)
    return round(c.REL_MOD_TRADE_GAIN * clamp01(net / max(1.0, income)))


def _trade_reason(gained, lost, home_ground):
    """One sentence saying what is actually on the table, as a voice template.

    The line it replaces said "they are asking nothing of {us}" whenever the
    other side's resource column was empty, which for a land-for-cash offer was
    always -- so a player buying a country read "they are asking nothing of
    them" under the accept button.
    """
    if home_ground:
        count = len(home_ground)
        part = ("that province is part of it" if count == 1
                else f"{count} of those provinces are part of it")
        return f"{{our}} own country is not for sale, and {part}"
    if gained <= 0 and lost <= 0:
        return "there is nothing here to agree to"
    if lost <= 0:
        return "this costs {us} nothing"
    if gained <= 0:
        return "{we} would be giving this away for nothing"
    if gained >= lost:
        return (f"what is offered is worth {times_phrase(gained / lost)} "
                f"what {{we}} would give up")
    return (f"{{we}} would be giving up {times_phrase(lost / gained)} "
            f"what is offered for it")


def times_phrase(ratio):
    """A multiplier as somebody would say it out loud.

    Both ends are named rather than printed, because a lopsided trade produces
    lopsided numbers: 424 fuel against a province and 25,770 materials is 0.006,
    and "about 0.0x what it would give up" reads as a broken screen rather than
    as a terrible offer. Public so the builder's balance line says it the same
    way the verdict under it does.
    """
    if ratio >= 10:
        return "many times"
    if ratio < 0.1:
        return "a fraction of"
    return "about " + f"{ratio:.1f}x".replace(".0x", "x")


def naive_verdict(scenario_settings, world=None):
    """Acceptance of any trade or peace offered, under the Comically Naive AI rule; else None.

    Only an answer to another nation's offer uses it. The AI still weighs the
    peace terms it proposes itself with peace_verdict. Without settings it reads
    the world's, never the global settings file, which describes no game.
    """
    if scenario_settings is None:
        scenario_settings = world.scenario_settings if world is not None else {}
    if not queries.get_scenario_flag("comically_naive_ai", c.DEFAULT_COMICALLY_NAIVE_AI, scenario_settings):
        return None
    return _verdict(True, _ACCEPTED_FLAT, ai_prompts.AI_FALLBACK_RESPONSES["AI_NAIVE_DEAL_REASON"])


def peace_answer(world, nation, proposer, agreement, scenario_settings=None):
    """This nation's answer to peace terms that `proposer` offers it."""
    return (naive_verdict(scenario_settings, world)
            or peace_verdict(world, nation, proposer, agreement, scenario_settings))


def trade_verdict(world, nation, sender, agreement, scenario_settings=None):
    """What this nation makes of a proposed trade, in the same shape as peace.

    One function so the line under the player's offer and the answer the engine
    gives come from the same arithmetic -- and so a trade gets a graded reading
    at all. The screen showed nothing whatsoever for a trade, and the engine's
    own answer was a bare `net > 0`, which is a coin-flip presented as a fact
    when the net is one material either way.

    Enemy offers are always refused. Being handed over as a
    subject is not this nation's to agree to; and its own core ground is not for
    sale at any price, which is the one rule keeping a rich power from buying a
    poor one province by province in peacetime. Neither applies to a peace
    treaty, where losing the country is what losing means. The Comically Naive
    AI scenario rule sets all three aside and accepts any terms from anyone.
    """

    naive = naive_verdict(scenario_settings, world)
    if naive:
        return naive

    if queries.are_at_war(nation, sender, world.nation_data):
        return _verdict(False, _REFUSED_FLAT, "{we} do not trade with an enemy")

    if not deal_mod.is_deal(agreement):
        agreement = deal_mod.coerce(agreement, sender, nation, kind=deal_mod.KIND_TRADE)

    if deal_mod.vassalizes(agreement, nation):
        return _verdict(False, _REFUSED_FLAT, "the terms are not {ours} to agree to")

    map_data = world.map_data
    home_ground = deal_mod.homeland_losses(agreement, nation, map_data,
                                           world.nation_data)
    if home_ground:
        return _verdict(False, _REFUSED_FLAT, _trade_reason(0.0, 0.0, home_ground))

    prices = _trade_prices(world, nation)
    gained, lost = trade_balance(world, nation, sender, agreement,
                                 scenario_settings, prices)
    net = gained - lost

    # Scaled against the size of the exchange, so "a hundred materials to the
    # good" reads as decisive on a small trade and marginal on a huge one.
    scale = max(1.0, abs(net) + prices.get("materials", 1.0) * ai_tuning.AI_TRADE_MIN_AMOUNT)
    slack = max(-1.0, min(1.0, net / scale))

    return _verdict(net > 0, slack, _trade_reason(gained, lost, home_ground))


FACTION_PROPOSALS = ("FACTION_INVITE", "JOIN_FACTION_REQ", "CREATE_FACTION")


def faction_truce_active(nation, other, nation_data):
    return (queries.has_active_truce(nation, other, nation_data)
            or queries.has_active_truce(other, nation, nation_data))


def faction_alignment_refusal(world, nation, other):
    """Why this country would decline to align with the other country."""
    accepted, reason = faction_alignment(world, nation, other)
    return "" if accepted else reason


def faction_alignment(world, nation, other):
    """Decide whether this country would align and return the reason."""
    responses = ai_prompts.AI_FALLBACK_RESPONSES
    nation_data = world.nation_data
    if queries.are_at_war(nation, other, nation_data):
        return False, responses["AI_FACTION_AT_WAR"]
    if faction_truce_active(nation, other, nation_data):
        return False, responses["AI_FACTION_TRUCE"]
    shared_enemy = set(queries.get_enemies(nation, nation_data)).intersection(queries.get_enemies(other, nation_data))
    if not shared_enemy and world.relation(nation, other) < ai_tuning.AI_RELATION_FACTION_THRESHOLD:
        return False, responses["AI_FACTION_NO_COMMON_INTEREST"].format(
            relations=ai_tuning.AI_RELATION_FACTION_THRESHOLD)
    costly = _costly_new_wars(world, nation, other)
    if costly:
        return False, responses["AI_FACTION_COSTLY_WARS"].format(enemies=_name_list(costly, nation_data))
    return True, responses["AI_FACTION_SHARED_ENEMY" if shared_enemy else "AI_FACTION_GOOD_RELATIONS"]


def _costly_new_wars(world, nation, other):
    """The wars an alliance with `other` would bring, strongest enemy first, or [] if they are worth it.

    Faction members call each other to arms and the AI agrees, so every war on
    the other side soon becomes ours. They are worth it when the two sides
    together would be stronger than all the enemies, or at least no worse
    matched than this side is now. Strength is this country's own estimate, so
    fog of war applies.
    """
    data = world.nation_data
    ours, theirs = (queries.get_all_friendly_nations(country, data) for country in (nation, other))
    allies = ours | theirs
    new = {enemy for ally in theirs for enemy in war_calls.unshared_wars(ally, nation, data)} - allies
    if not new:
        return []

    def power(countries):
        return sum(war_score.nation_power(world, country, world, viewer=nation)
                   for country in countries if country in data and country not in c.UNPLAYABLE_NATIONS)

    current = set(queries.get_enemies(nation, data)) - allies
    joint, facing = power(allies), power(current | new)
    # The second test is joint / facing >= ours / current, without dividing by zero at peace.
    if joint > facing or (current and joint * power(current) >= power(ours) * facing):
        return []
    return sorted(new, key=lambda enemy: (-power([enemy]), enemy))


def _name_list(countries, nation_data):
    """The first few countries by display name, then how many more there are."""
    names = [queries.get_country_display_name(country, nation_data) for country in countries[:ai_tuning.AI_REASON_MAX_NAMES]]
    if len(countries) > len(names):
        names.append(count_label(len(countries) - len(names), "other"))
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def alliance_appetite(world, nation, other, scenario_settings=None):
    """How much this nation wants a formal bloc with `other`, 0..1."""
    person = traits(world, nation, scenario_settings)
    relation = clamp01((world.relation(nation, other) + 200.0) / 400.0)

    mine = set(queries.get_enemies(nation, world.nation_data))
    theirs = set(queries.get_enemies(other, world.nation_data))
    shared = 1.0 if (mine & theirs) else 0.0

    return clamp01(ai_tuning.AI_ALLY_RELATION_SHARE * relation * (0.5 + person.get("trust", 0.5))
                    + (1.0 - ai_tuning.AI_ALLY_RELATION_SHARE) * shared)
