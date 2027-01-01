"""The legal diplomatic moves a country could make this turn, each with a price.

The proactive pass used to write straight into pending_diplomacy, which holds
one action per target. Eight sections ran in a fixed order competing for that
slot, so a Call to Arms queued by section 2 silently starved the war
declaration section 4 wanted to send to the same country -- the earliest-numbered
section won, not the most important one, and nothing anywhere compared them.

Sections now emit candidates and an arbiter picks. With the model switched off
that arbiter is `sorted(by score)`, which on its own fixes the starvation. With
it on (phase 4) the same list becomes the menu the model chooses from -- and
because every candidate was built by the ordinary rules, complete with its
cooldowns, truces and wargoal checks, there is nothing illegal on it for the
model to pick. That invariant is what makes handing a language model the
diplomacy of a whole map safe.

Stdlib and `data` only.
"""

import collections
import hashlib

import data.constants as c
from map_logic.ai import ai_tuning
from data import queries
from data.state_access import world_for

from map_logic.diplomacy.action_definitions import availability
from map_logic.ai import ai_personality, ai_unit_eval
from map_logic.diplomacy import deal as deal_mod


#: One legal, executable action.
#:
#: cid       -- index within this country's list; what the model answers with,
#:              so it cannot name an action or a country that does not exist
#: score     -- 0..1 desirability, from ai_opinion where there is a real
#:              appetite to measure
#: rationale -- one sentence of why, for the prompt and the event log
#: payload   -- everything _queue_proactive_proposal needs: context_target for
#:              the wording, parameters for trades and peace terms
Candidate = collections.namedtuple(
    "Candidate", "cid action target score rationale payload")


def make(action, target, score, rationale, **payload):
    """A candidate with its index left blank; the collector assigns those."""
    return Candidate(cid="", action=action, target=target,
                     score=max(0.0, min(1.0, float(score))),
                     rationale=rationale, payload=payload)


def is_initiative(candidate):
    """Whether only the leader may choose this candidate. See Collector.add_initiative."""
    return bool(candidate.payload.get("initiative"))


def mirrors_waiting_proposal(nation_data, country, target, action):
    """Whether `target` has already proposed the mirror of `action` to `country`.

    Only a delivered proposal counts (turns >= 1): one still being drafted this
    turn has not reached `country`, and must not warn it. The answer to the
    delivered one comes later in the same turn, from a separate call, so
    France refused the Soviet Union's request for access and asked it for
    access in one turn, and the Reich accepted Italy's offer to join its wars
    while calling Italy to arms.
    """
    mirrors = ai_tuning.AI_MIRRORED_PROPOSALS.get(action)
    if not mirrors:
        return False
    request = ((nation_data.get(target) or {}).get("pending_diplomacy") or {}).get(country)
    return (isinstance(request, dict) and request.get("turns", 0) >= 1
            and request.get("action") in mirrors)


class Collector:
    """Gathers one country's options for the turn.

    Deliberately dumb about legality: a section decides whether an action is
    allowed, exactly as it always did, and this only refuses to hold two
    proposals aimed at the same country, or one that mirrors a proposal waiting
    for this country's answer (mirrors_waiting_proposal).
    """

    def __init__(self, country, pending, *, context=None):
        self.country = country
        self.context = context
        self.pending = pending
        self._by_target = {}
        self._initiatives = {}

    def _can_send(self, candidate):
        if candidate is None:
            return False
        if self.context is not None:
            if not availability(self.context, self.country, candidate.target, candidate.action).allowed:
                return False
            world = world_for(self.context)
            nation_data = world if isinstance(world, dict) else world.nation_data
            if mirrors_waiting_proposal(nation_data, self.country, candidate.target, candidate.action):
                return False
        return self._target_is_free(candidate.target)

    def add(self, candidate):
        """Offers a candidate. The better of two aimed at the same target wins."""
        if not self._can_send(candidate):
            return False

        existing = self._by_target.get(candidate.target)
        if existing is not None and existing.score >= candidate.score:
            return False

        self._by_target[candidate.target] = candidate
        return True

    def add_initiative(self, candidate):
        """Offers a move that no staff rule asked for, for the leader alone.

        Several can share a target, so the leader can choose which proposal to
        make to a country; ai_director.validate keeps one per target. The same
        legality checks apply as for any other candidate.
        """
        if not self._can_send(candidate):
            return False
        key = (candidate.target, candidate.action)
        staff = self._by_target.get(candidate.target)
        if key in self._initiatives or (staff is not None and staff.action == candidate.action):
            return False
        self._initiatives[key] = candidate._replace(
            payload={**candidate.payload, "initiative": True})
        return True

    def _target_is_free(self, target):
        """pending_diplomacy holds one action per target, and a proposal already
        travelling must not be overwritten under the recipient."""
        existing = self.pending.get(target)
        if existing is None:
            return True
        turns = existing.get("turns", 0) if isinstance(existing, dict) else 0
        return turns == 0

    def ranked(self, limit=None):
        """Best first, indexed. Ties break on target name so runs agree.

        The staff's candidates come first and `limit` applies to them only.
        Initiatives follow, ordered by target, so a menu reads country by country.
        """
        def order(cand):
            return (-cand.score, cand.action, cand.target)

        ordered = sorted(self._by_target.values(), key=order)
        if limit is not None:
            ordered = ordered[:limit]
        ordered += sorted(self._initiatives.values(),
                          key=lambda cand: (cand.target,) + order(cand))
        return [cand._replace(cid=str(i)) for i, cand in enumerate(ordered)]

    def __len__(self):
        return len(self._by_target) + len(self._initiatives)


#: How the director's menu marks an own-initiative option. ai_director drops a
#: message that quotes it back.
INITIATIVE_NOTE = "your own initiative, not a staff proposal"


def effect(candidate):
    """What the option does, in a few words (ai_tuning.AI_ACTION_EFFECTS), or ""."""
    text = ai_tuning.AI_ACTION_EFFECTS.get(candidate.action, "")
    if "{enemy}" in text:
        enemy = (candidate.payload.get("context_target")
                 or ai_tuning.AI_ACTION_EFFECT_ENEMY.get(candidate.action, "your enemies"))
        text = text.replace("{enemy}", enemy)
    return text


def describe(candidate):
    """One line for a prompt or a log entry."""
    verb = ai_tuning.AI_ACTION_PHRASES.get(candidate.action, candidate.action.replace("_", " ").lower())
    does = effect(candidate)
    head = f"{verb} {candidate.target}" + (f" ({does})" if does else "")
    if is_initiative(candidate):
        return f"{head} -- {INITIATIVE_NOTE} -- {candidate.rationale}"
    return f"{head} -- staff rating {candidate.score:.2f} -- {candidate.rationale}"


def stable_fraction(*parts):
    """A number in [0, 1), like random.random(), fixed by `parts`.

    For AI choices a re-run must repeat. `stable_fraction(...) < chance` is
    never true at chance 0 and always true at chance 1.

    Not `random`: the same save re-run has to make the same choices, whatever
    order the countries happen to be processed in, and ai_personality already
    establishes hashing the names as how this codebase gets determinism it can
    reproduce.
    """
    key = "|".join(str(part) for part in parts)
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") / float(1 << 32)


def _haggle(country, partner, turn):
    """A stable per-pair, per-turn wobble in 1±AI_TRADE_JITTER.

    Without it every country on the map sizes its offer with the same arithmetic
    and arrives at the same round number, which is what made the AI's proposals
    read as one copy-pasted message.
    """
    return 1.0 + ai_tuning.AI_TRADE_JITTER * (stable_fraction(country, partner, turn) * 2.0 - 1.0)


def _negotiators_number(amount, ceiling=None):
    """Rounds to something a person would say. 1,175 is a spreadsheet; 1,200 is
    an offer.

    The step comes down for small amounts -- rounding a 40-ton offer to the
    nearest hundred would either double it or wipe it out -- but off a fixed
    ladder rather than by halving, which produced steps of 12 and 3 and put the
    game back to quoting numbers no negotiator would ever say.

    `ceiling` rounds down instead of to nearest where the caller has a limit it
    has to hold. Rounding 320 up to 350 is the nicer number and a broken promise:
    it is how offers came out at 1.44x the generosity band that had just been
    applied to them.
    """
    if amount <= 0:
        return 0
    for step in ai_tuning.AI_TRADE_ROUNDING_LADDER:
        if amount >= step * 4:
            rounded = int(round(amount / float(step)) * step)
            if ceiling is not None and rounded > ceiling:
                rounded = int(amount // step) * step
            return rounded if rounded > 0 else max(1, int(amount))

    value = max(1, int(round(amount)))
    return min(value, max(1, int(ceiling))) if ceiling is not None else value


def resource_surplus(world, country, resource):
    """What `country` has spare of `resource` each turn. Negative when it is short."""
    economy = world.economies.get(country, {})
    income = float(economy.get("total_inc", {}).get(resource, 0))
    upkeep = float(economy.get("upkeep", {}).get(resource, 0))
    return (income - upkeep) + float(world.nation_data.get(country, {}).get(resource, 0)) / ai_tuning.AI_TRADE_STOCK_TURNS


def resource_offer(world, country, partner, scenario_settings=None):
    """A trade worth proposing, or None.

    Looks for a genuine complementarity: something we have spare that they are
    short of, against something they have spare that we are short of.

    The asking price used to be `int(their_surplus * 0.5)` -- computed entirely
    from the *recipient's* economy with a flat constant and no variation of any
    kind. Every country on the map therefore asked the same player for the
    identical number, and it only moved when the player's own income did, so a
    dozen different countries would open with a request for exactly 3,140 fuel.

    What a country asks for is now what it is short of, scaled by how pushy it is
    and how much it likes you, wobbled per pair and rounded to a number somebody
    would actually say out loud -- and what it offers in return is priced against
    that ask rather than against its own bank balance.
    """

    econ_a = world.economies.get(country, {})
    econ_b = world.economies.get(partner, {})
    if not econ_a or not econ_b:
        return None

    tradeable = c.TRADE_RESOURCE_KEYS
    mine = {r: resource_surplus(world, country, r) for r in tradeable}
    theirs = {r: resource_surplus(world, partner, r) for r in tradeable}

    # What I can spare against what I am shortest of -- NOT my best surplus
    # against theirs. Nearly every country is longest on materials and shortest
    # on fuel, so comparing the two bests picked the same resource on both sides
    # and the function returned None for every pair on the map.
    give = max(tradeable, key=lambda r: (mine[r], r))
    take = min(tradeable, key=lambda r: (mine[r], r))
    if give == take or mine[give] <= 0 or theirs[take] <= 0:
        return None

    person = ai_personality.get(world.nation_data, country, scenario_settings)
    turn = world.total_turns

    # How hard this particular country pushes this particular partner, this turn.
    # An ambitious one asks for more, one that likes you asks for less, one that
    # is genuinely short asks harder. None of that existed: a warm neighbour and
    # a cold one made you the same offer, in the same words, every time.
    goodwill = max(-1.0, min(1.0, world.relation(country, partner) / 200.0))
    share = (ai_tuning.AI_TRADE_ASK_BASE_SHARE
             + ai_tuning.AI_TRADE_ASK_SWING * (person.get("ambition", 0.5) - 0.5)
             - ai_tuning.AI_TRADE_ASK_SWING * goodwill)

    need = min(1.0, max(0.0, -mine[take]) / theirs[take]) if theirs[take] else 0.0
    share += ai_tuning.AI_TRADE_ASK_SWING * need

    share = max(ai_tuning.AI_TRADE_ASK_MIN_SHARE,
                min(ai_tuning.AI_TRADE_MAX_SHARE, share * _haggle(country, partner, turn)))

    take_amount = _negotiators_number(theirs[take] * share)
    if take_amount <= 0:
        return None

    # What we are prepared to pay for that, priced in our own scarcity terms.
    #
    # The two halves of an offer used to be computed from entirely separate
    # quantities -- what we could spare against what they could spare -- and were
    # never compared. Since a great power's materials surplus runs to five
    # figures while a small neighbour's spare fuel runs to two, the AI would
    # cheerfully offer 12,000 materials for 40 fuel and mean it. The comment here
    # used to say the recipient would price it properly, which was true and no
    # help at all: the goods valuation only ever runs on the receiving side, so an
    # absurdly generous offer was generated and then trivially accepted.
    prices = ai_unit_eval.resource_prices(econ_a, world.nation_data.get(country, {}))
    max_generosity = ai_tuning.AI_TRADE_EXCHANGE_BASE + ai_tuning.AI_TRADE_EXCHANGE_NEED
    exchange = min(max_generosity,
                   (ai_tuning.AI_TRADE_EXCHANGE_BASE + ai_tuning.AI_TRADE_EXCHANGE_NEED * need)
                   * _haggle(partner, country, turn))

    take_price = prices.get(take, 1.0)
    give_price = max(prices.get(give, 1.0), 1e-6)
    asked_for = take_price * take_amount
    give_amount = _negotiators_number(asked_for * exchange / give_price,
                                      ceiling=asked_for * max_generosity / give_price)

    # And never more than we can actually spare. Scaling the ask to match keeps
    # the exchange rate we just settled on rather than quietly overpaying.
    spare = mine[give] * ai_tuning.AI_TRADE_OFFER_FRACTION
    if give_amount > spare > 0:
        take_amount = _negotiators_number(take_amount * spare / give_amount,
                                          ceiling=take_amount)
        give_amount = _negotiators_number(spare, ceiling=spare)

    # Neither half may exceed one turn of the payer's output. `surplus` above
    # counts a slice of the stockpile as well as the income, so a country sitting
    # on a hoard could ask for -- or promise -- more than either side is able to
    # hand over in a turn, and the answer would be priced on a number that could
    # never be paid. Same ceiling the player's offers get; see deal.resource_cap.
    give_amount = deal_mod.capped(give_amount, country, give, world.economies)
    take_amount = deal_mod.capped(take_amount, partner, take, world.economies)

    # The floor is a value, not a count: 250 fuel and 250 materials are nothing
    # like the same offer, and the old unit floor quietly barred fuel-rich
    # countries from trading at all.
    floor = ai_tuning.AI_TRADE_MIN_AMOUNT * prices.get("materials", 1.0)
    if give_amount * give_price < floor or take_amount <= 0:
        return None

    return deal_mod.new(deal_mod.KIND_TRADE, [country], [partner], [
        deal_mod.resources_clause(country, partner, give, give_amount),
        deal_mod.resources_clause(partner, country, take, take_amount)])


def not_on_cooldown(nation_data, country, target, action):
    return not queries.is_ai_diplo_on_cooldown(country, target, action, nation_data)
