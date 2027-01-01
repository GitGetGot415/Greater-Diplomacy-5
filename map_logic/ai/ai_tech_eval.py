"""What researching a tech is actually worth to a particular country.

The AI used to order its research by `(years overdue, is it new, cost)`. Every
already-historical tech ties at zero on the first term, so in practice it
researched whichever brand-new tech was cheapest -- with no notion of whether
the thing it unlocked was any use. An island power researched armour, a country
being overrun by tanks researched recruitment buildings, and neither ever
noticed.

Value here is what the tech changes about the choices the country has:

  - a tech that unlocks a unit is worth how much better that unit is than the
    best thing already available for the same job, scored by ai_unit_eval and so
    priced against this country's own scarcity and the war it is actually in
  - a tech that unlocks a building is worth the yield it adds, priced the same way
  - a flat economic tech is worth its bonus, priced the same way

Which means the answer moves with the situation: the same tech is worth more to
a country whose fronts are collapsing than to one at peace, and armour research
is worth more when the enemy is armoured.

`get_tech_unlocks` in data/queries/tech.py cannot be used for this -- it returns display
strings like "+100 Base Fuel/Turn" for the research screen.
"""


import data.constants as c
from map_logic.ai import ai_tuning
from data import queries
from map_logic.ai import ai_unit_eval


#: Techs whose whole effect is a flat economic bonus per level, mapped to the
#: resource and the rule with the per-level amount. Building output upgrades use research data.
FLAT_ECONOMY_TECHS = {
    "general_recruitment": ("manpower", "GENERAL_RECRUITMENT_BONUS"),
    "bergius_process": ("fuel", "BERGIUS_FUEL_BONUS"),
}

#: Memo for "which units does one more level of this tech unlock", which depends
#: only on the research -- not on prices, wars or geography. Countries in a
#: scenario overwhelmingly share a research state, so this is asked once for a
#: whole map rather than once per country.
_UNLOCK_CACHE = {}
_UNLOCK_CACHE_LIBRARY = None


def _research_key(research):
    return tuple(sorted((tech, lvl) for tech, lvl in research.items() if lvl))


def units_unlocked_by(tech_key, research, unit_library, *, research_index=None):
    """The units one more level of `tech_key` would newly make buildable."""
    global _UNLOCK_CACHE, _UNLOCK_CACHE_LIBRARY

    # Use the same schema identity as buildable_units, including in-place
    # library/rule edits and JSON refreshes, rather than just the library id.
    index = (queries.get_unit_research_index(unit_library)
             if research_index is None else research_index)
    if _UNLOCK_CACHE_LIBRARY is not index:
        _UNLOCK_CACHE = {}
        _UNLOCK_CACHE_LIBRARY = index

    key = (_research_key(research), tech_key)
    cached = _UNLOCK_CACHE.get(key)
    if cached is not None:
        return cached

    before = set(ai_unit_eval.buildable_units(research, unit_library, research_index=index))
    ahead = dict(research)
    ahead[tech_key] = ahead.get(tech_key, 0) + 1
    after = set(ai_unit_eval.buildable_units(ahead, unit_library, research_index=index))

    # Anything newly available, plus anything whose tier improved -- both show up
    # as a name in `after` that was not in `before`.
    result = tuple(sorted(after - before))
    _UNLOCK_CACHE[key] = result
    return result


def buildings_unlocked_by(tech_key, level, building_library):
    """Buildings that one more level of `tech_key` would make available."""
    unlocked = []
    for name in building_library:
        req_tech, req_lvl = queries.get_building_required_tech(name)
        if req_tech == tech_key and req_lvl == level:
            unlocked.append(name)
    return unlocked


def _replaced_building(name, building_library):
    """The building in the same group this one supersedes, if any.

    An upgrade replaces the previous building in its group.
    The req field identifies the previous building.
    """
    req = (building_library.get(name) or {}).get("req")
    if not req or req == "null" or req not in building_library:
        return None
    return req


def building_net_value(gain, cost):
    """What a building is worth per turn: its priced output gain, net of its
    priced cost spread over the period a building is given to earn that back.

    It keeps producing long after the twenty turns a division is costed against.
    Research reads it to value the level that unlocks a building, construction
    to choose which building to put up, and coring to choose which province to
    core, so they agree.
    """
    return gain - cost / ai_tuning.AI_BUILDING_PAYBACK_TURNS


def _build_cost(name, building_library, prices, *, research=None, context=None):
    """Price the first build in a neutral economy with the given research."""
    stats = queries.get_building_cost(name, None, {}, building_library, {}, context=context, research=research)
    return sum(prices[res] * stats.get(f"cost_{res}", 0) for res in ai_unit_eval.RESOURCES)


def _conversion_gain(level, prices, income):
    """What one more level of fuel_refining is worth.

    It raises the ceiling on how much of a country's materials income it may
    convert into fuel, at FUEL_CONVERSION_RATIO. So it is worth something only
    where fuel is scarcer than the ten materials it takes to make a unit of it
    -- which is precisely the trade the slider offers, and can be negative.

    No building carries this tech, so the building branch found nothing to score
    and a fifty-level tech was worth exactly zero to every AI in the game.
    """
    if level * c.FUEL_REFINING_CONVERSION_PER_LVL > c.MAX_CONVERSION_SLIDER_VAL:
        return 0.0   # Past the slider's ceiling; further levels do nothing.
    freed = max(0.0, float(income.get("materials", 0))) * c.FUEL_REFINING_CONVERSION_PER_LVL
    return prices["fuel"] * freed * c.FUEL_CONVERSION_RATIO - prices["materials"] * freed


def _best_by_role(values):
    """Return the highest unit score of each role."""
    best = {}
    for value in values:
        best[value.role] = max(best.get(value.role, 0.0), value.score)
    return best


def _best_improvement(values, best_now):
    """Return the largest score gain over the best current unit of the same role, or of any role when it has none."""
    fallback = max(best_now.values(), default=0.0)
    return max((value.score - (best_now.get(value.role) or fallback) for value in values), default=0.0)


class UnitGains:
    """Per-tech unit value, scored in one pass over every reachable unit.

    Every candidate tech has to be compared against the same baseline, so the
    whole set -- what the country can build now, plus everything any candidate
    tech would newly unlock -- is valued once and each tech then reads its
    answer off it. Scoring per tech instead meant one full valuation per tech
    per country, which on a 33-country map came to three seconds a turn.
    """

    def __init__(self, tech_keys, research, unit_library, ctx, current_names, *, research_index=None):
        index = (queries.get_unit_research_index(unit_library)
                 if research_index is None else research_index)
        self._unlocks = {t: units_unlocked_by(t, research, unit_library, research_index=index) for t in tech_keys}

        reachable = set(current_names)
        for names in self._unlocks.values():
            reachable.update(names)

        self._values = ai_unit_eval.purchasable(ai_unit_eval.evaluate(sorted(reachable), unit_library, ctx))
        self._current = set(current_names)

        self._best_now = _best_by_role(value for name, value in self._values.items() if name in self._current)

        tree = queries.get_tech_tree(unit_library)
        self._training_gains = {
            tech: self._training_gain(queries.get_unit_training({**research, tech: 1}, context=unit_library), unit_library, ctx)
            for tech in tech_keys if "unit_training" in tree.get(tech, {})}

    def _training_gain(self, training, unit_library, ctx):
        """Compare trained units with the units that the country builds now.

        Scores are relative to the average of the scored set, so both versions share one set.
        """
        current = {name: queries.get_trained_unit_stats(name, unit_library, ctx.training) for name in sorted(self._current)}
        trained = {f"{name} (Trained)": stats for name in current
                   if (stats := queries.get_trained_unit_stats(name, unit_library, training)) != current[name]}
        library = {**current, **trained}
        values = ai_unit_eval.evaluate(library, library, ctx._replace(training=None))
        return _best_improvement((value for name, value in values.items() if name in trained),
                                 _best_by_role(value for name, value in values.items() if name in current))

    def best_score(self):
        """Combat per unit of resource pain from the best thing we can build.

        The exchange rate between resources and fighting power, which is what
        makes an economic tech comparable to a military one.
        """
        return max((v.score for n, v in self._values.items() if n in self._current),
                   default=0.0)

    def gain(self, tech_key):
        """How much better the best unit this tech unlocks or improves is than what we field.

        Compared within the unit's own role, because a better tank does not make
        a better body redundant -- only a better tank does.

        When we have nothing in that role at all, the comparison falls back to
        the best unit we field of any kind. Otherwise the baseline is zero and
        every first-of-its-kind unlock scores a gain however bad it is: a
        one-attack, ten-health unit that costs a fortune counted as progress
        purely because it was the only thing in its column.
        """
        unlocked = [self._values[name] for name in self._unlocks.get(tech_key, ()) if name in self._values]
        return max(0.0, _best_improvement(unlocked, self._best_now), self._training_gains.get(tech_key, 0.0))


def built_levels(provinces, building_library):
    """The highest level of each building chain this country has actually put up.

    Researching a building level does not make it buildable: a province can only
    ever queue the next item in its chain, so a country whose factories are all at
    Lvl 1 cannot touch Lvl 9 until it has built seven upgrades at twelve turns
    each. Without this, research runs off ahead of construction and never comes
    back -- which is how a country ends up holding factory level 8 with nothing
    above Lvl 1 anywhere on the map.

    A chain nobody has started is simply absent, which reads as level 0 -- so
    the first level of a ladder is always allowed and the second is not until
    the first is standing somewhere.
    """
    best = {}
    for prov in provinces or ():
        for name in prov.get("buildings", ()):
            if name not in building_library:
                continue
            tech_key, level = queries.get_building_required_tech(name)
            if tech_key:
                best[tech_key] = max(best.get(tech_key, 0), level)
    return best


def economy_gain(tech_key, level, prices, building_library, income, built=None, *,
                 research=None, provinces=(), context=None, factory_multiplier=1.0, non_core_multiplier=None):
    """Per-turn economic value of a tech that unlocks a building or a flat bonus.

    Priced with the same scarcity vector as units, so a refinery is worth more
    to a country that has run dry than to one sitting on a fuel mountain.

    Value only the output added by this level.
    Building upgrades subtract the replaced building's output and include completed research bonuses.
    Output research uses the country's existing buildings and construction projects.
    """
    if context is None:
        context = building_library
    research = research or {}
    if queries.get_tech_tree(context).get(tech_key, {}).get("building_output_bonuses"):
        ahead = dict(research, **{tech_key: level})
        before_modifiers = queries.get_building_output_modifiers(research, building_library, context=context)
        after_modifiers = queries.get_building_output_modifiers(ahead, building_library, context=context)
        gain = 0.0
        for province in provinces:
            before = queries.get_province_building_output(province, research, building_library,
                                                         context=context, modifiers=before_modifiers, factory_multiplier=factory_multiplier,
                                                         non_core_multiplier=non_core_multiplier)
            after = queries.get_province_building_output(province, ahead, building_library,
                                                        context=context, modifiers=after_modifiers, factory_multiplier=factory_multiplier,
                                                        non_core_multiplier=non_core_multiplier)
            gain += sum(prices[res] * (after[res] - before[res]) for res in ai_unit_eval.RESOURCES)
        return max(0.0, gain)

    flat = FLAT_ECONOMY_TECHS.get(tech_key)
    if flat:
        resource, rule = flat
        return max(0.0, prices[resource] * getattr(c, rule))

    if tech_key == "resource_refining":
        # A percentage multiplier, so its worth scales with what is already
        # coming in rather than being a fixed amount.
        return max(0.0, c.RESOURCE_REFINING_BONUS_PER_LVL * sum(
            prices[res] * max(0.0, float(income.get(res, 0))) for res in ai_unit_eval.RESOURCES))

    if tech_key == "fuel_refining":
        return max(0.0, _conversion_gain(level, prices, income))

    # A level the country could not start building for decades is not worth
    # researching now, however good it would eventually be. This is what stops
    # research running away from construction -- the USA in the save that
    # prompted this held factory level 8 with nothing above Lvl 1 on the map,
    # seven twelve-turn upgrades away from being able to use any of it.
    if built is not None and level > built.get(tech_key, 0) + ai_tuning.AI_MAX_BUILDING_RESEARCH_LEAD:
        return 0.0

    best = 0.0
    for name in buildings_unlocked_by(tech_key, level, building_library):
        # What the province gains, net of what the level below it stops
        # producing the moment this one is built on top.
        output = queries.get_building_output(name, research, building_library, context=context, factory_multiplier=factory_multiplier)
        gain = sum(prices[res] * output[res] for res in ai_unit_eval.RESOURCES)
        replaced = _replaced_building(name, building_library)
        if replaced:
            old_output = queries.get_building_output(replaced, research, building_library, context=context, factory_multiplier=factory_multiplier)
            gain -= sum(prices[res] * old_output[res] for res in ai_unit_eval.RESOURCES)

        cost = _build_cost(name, building_library, prices, research=research, context=context)
        best = max(best, building_net_value(gain, cost))

    # A gate has value when it enables the next reachable building research.
    tree = queries.get_tech_tree(context)
    ahead = dict(research, **{tech_key: level})
    for target, target_level in queries.get_tech_level_gate_unlocks(tech_key, level, context=context):
        if target_level != research.get(target, 0) + 1:
            continue
        requirements = queries.get_tech_requirements(tree[target], target_level)
        if (queries.check_tech_requirements(research, requirements, target_level)
                or not queries.check_tech_requirements(ahead, requirements, target_level)):
            continue
        gain = economy_gain(target, target_level, prices, building_library, income, built,
                            research=ahead, provinces=provinces, context=context, factory_multiplier=factory_multiplier,
                            non_core_multiplier=non_core_multiplier)
        # Include both research projects when comparing value per point.
        gate_cost = tree[tech_key]["cost"]
        best = max(best, gain * gate_cost / (gate_cost + tree[target]["cost"]))
    return max(0.0, best)


def schedule_pressure(current_year, target_year):
    """How much this country's own calendar wants this tech, 1.0 on schedule.

    Two halves, and only the first existed. Ahead of its time a tech is
    genuinely several times its sticker price, because research_processor halves
    progress for every year early -- that is get_research_multiplier, and it is
    read straight through so preference and the actual rate agree.

    Behind, it charged nothing and rewarded nothing: every historical tech
    returned a flat 1.0, whether the world had had it for one year or fifty. So
    an AI that had fallen behind had no reason to notice, and its research went
    wherever raw value pointed -- which for repeatable lines is the same place
    forever. A tech the world has had for a decade should be pulling harder than
    one that is only just due, which is what the overdue term says.

    Note what this does NOT change: the rate research_processor charges. This is
    what the AI wants, not what it gets.
    """
    if target_year > current_year:
        return queries.get_research_multiplier(current_year, target_year)
    overdue = min(current_year - target_year, ai_tuning.AI_TECH_OVERDUE_CAP)
    return 1.0 + ai_tuning.AI_TECH_OVERDUE_WEIGHT * overdue


def rank_available(available, research, unit_library, building_library, ctx,
                   current_names, current_year, income, built=None, *, provinces=(), research_index=None, factory_multiplier=1.0,
                   non_core_multiplier=None):
    """Orders candidate techs best-first.

    `available` is (tech_key, target_year, cost, is_new). Value per point of
    research, weighted by schedule_pressure: discounted for a tech ahead of its
    historical year, and pulled up for one the world has already had. That term
    used to be the primary sort key, which is why the AI's research order was
    essentially "whatever is cheapest and historical".

    Ties break on schedule. Two techs of equal value are not equally sensible
    picks, and a valuation of exactly zero -- a tech level that unlocks nothing
    better than what we already field -- used to hand the slot to whichever
    worthless tech had the larger epsilon, which in practice meant one fifty
    years early.
    """
    if not available:
        return available

    gains = UnitGains([entry[0] for entry in available], research, unit_library,
                      ctx, current_names, research_index=research_index)

    # Unit gain and economy gain are not natively comparable: one is an
    # improvement in combat-per-cost, the other is resources per turn. Bridging
    # them through the value of what those resources would buy puts both in the
    # same units -- combat this country ends up fielding -- so the weight below
    # is a genuine preference dial rather than a number that silently makes one
    # side always win. Without this the economy side was larger by ~10^7 and no
    # military tech was ever researched by anyone.
    buy_rate = gains.best_score()          # combat per unit of resource pain
    horizon = float(ai_tuning.AI_TECH_ECONOMY_HORIZON)

    def priority(entry):
        tech_key, target_year, cost, _is_new = entry
        level = research.get(tech_key, 0) + 1

        # Applied across the army this country can afford, not to one unit.
        military = gains.gain(tech_key) * max(1.0, ctx.budget)
        economic = (economy_gain(tech_key, level, ctx.prices, building_library, income, built,
                                 research=research, provinces=provinces, context=building_library, factory_multiplier=factory_multiplier,
                                 non_core_multiplier=non_core_multiplier)
                    * buy_rate * horizon * ai_tuning.AI_TECH_ECONOMY_WEIGHT)

        pace = schedule_pressure(current_year, target_year)
        worth = (military + economic) * pace / max(1.0, float(cost))
        # Anything further ahead than the early horizon sorts behind everything
        # that is actually reachable, however the arithmetic came out. It is
        # still ranked rather than dropped, so a country with nothing else on
        # offer picks it -- see AI_TECH_EARLY_HORIZON.
        reachable = 0 if target_year - current_year > ai_tuning.AI_TECH_EARLY_HORIZON else 1
        # Whole families evaluate at exactly zero at any given moment, because
        # level 1 of a line unlocks a unit no better than what we already field
        # -- the marginal read is right about today and blind to the fact that
        # it is also the gate on every level above it. Among techs the valuation
        # cannot separate, take the one the world has had longest: that is the
        # one furthest behind, and opening its gate is how the tree gets broad
        # instead of two columns and thirty zeroes.
        return (reachable, worth, max(0, current_year - target_year), pace)

    # Sorted by name first so equal-value techs resolve the same way every run
    # rather than by dict order.
    return sorted(sorted(available, key=lambda e: e[0]), key=priority, reverse=True)
