from data.state_access import world_for
import data.constants as c
from map_logic.ai import ai_tuning
from data import queries
from map_logic.ai import ai_tech_eval, ai_unit_eval, ai_world

from map_logic.system32.research_processor import select_research


def process_ai_research(context, *, countries=None):
    """Automates research queueing for AI countries."""
    world_state = world_for(context)
    # REPLACED DISK I/O WITH CACHED QUERIES
    tech_tree = queries.get_tech_tree(context)
    if not tech_tree:
        return

    unit_library = queries.get_unit_library(context)
    building_library = queries.get_building_library(context)
    all_econ = queries.calculate_all_economies(world_state.map_data, world_state.nation_data, context=context)
    world = ai_world.for_screen(context)
    # Content stays fixed during this pass. Validate its index once for all countries.
    research_index = queries.get_unit_research_index(unit_library)

    ai_countries = queries.get_active_ai_countries(context) if countries is None else countries

    for ai_country in ai_countries:
        data = world_state.nation_data[ai_country]
        econ = all_econ.get(ai_country, {})

        if countries is None and econ:
            # Preserve manually set budgets when a human automates queue selection.
            has_reserve = data.get("materials", 0) >= econ["upkeep"]["materials"]
            # Judge the AI rate against income before this turn's funding, so the
            # current rate cannot switch funding off and back on every other turn.
            unfunded = queries.get_net_materials_income(econ) + queries.get_research_funding_spent(econ["breakdown"])
            has_surplus = unfunded - queries.get_research_funding_cost(ai_tuning.AI_RESEARCH_FUNDING_RATE, econ["gross_materials"]) > 0
            data["research_funding_slider"] = ai_tuning.AI_RESEARCH_FUNDING_RATE if has_reserve and has_surplus else c.DEFAULT_RESEARCH_FUNDING_RATE

        queue = data.setdefault("research_queue", [])
        if len(queue) >= c.RESEARCH_SLOTS:
            continue

        res_levels = data.setdefault("research", {})
        running = {project["tech_name"] for project in queue}

        available_techs = []
        for tech_key, t_data in tech_tree.items():
            if tech_key in running or queries.research_start_error(res_levels, tech_key, t_data):
                continue

            cur_lvl = res_levels.get(tech_key, 0)
            years = t_data.get("years", [1900] * t_data["max_lvl"])
            target_year = years[min(cur_lvl, len(years) - 1)]
            available_techs.append((tech_key, target_year, t_data["cost"], cur_lvl == 0))

        # Order by what each tech is actually worth to THIS country right now --
        # how much better the unit it unlocks is than what we already field, or
        # what the building or bonus adds, priced against our own scarcity.
        #
        # The old sort was (years overdue, is it new, cost). Every already
        # historical tech ties at zero on the first term, so it came down to
        # "cheapest brand-new tech", with no notion of whether the thing it
        # unlocked was any use: an island power researched armour and a country
        # being overrun researched recruitment buildings. The historical-pace
        # term survives, but as a multiplier on value rather than as the key.
        # Quality shifts the year the ahead-of-time penalty measures from.
        current_year = queries.get_research_year(world_state.nation_data, ai_country, world_state.time_manager.year)
        available_techs = _rank_for_country(
            available_techs, ai_country, data, econ, world,
            unit_library, building_library, current_year, research_index=research_index)

        _fill_queue(data, available_techs, unit_library, tech_tree, research_index=research_index)


def _fill_queue(country, ranked, unit_library, tech_tree, *, research_index=None):
    """Takes the best techs, but never leaves the army entirely unresearched.

    Economic techs are repeatable and compound, so on raw value they win every
    slot for the whole game -- which is a defensible read of this economy and a
    terrible way to play a war. At least one slot is reserved for the best tech
    that actually unlocks a unit, so armies keep modernising while industry
    grows. Which military tech that is still comes from the valuation, so a
    country facing armour and a country facing militia make different choices.
    """
    queue = country.get("research_queue", [])
    research = country.get("research", {})
    requested = [project["tech_name"] for project in queue]
    reserved = ai_tuning.AI_RESEARCH_MILITARY_SLOTS
    index = (queries.get_unit_research_index(unit_library)
             if research_index is None else research_index)
    military_taken = any(
        ai_tech_eval.units_unlocked_by(tech_name, research, unit_library, research_index=index)
        for tech_name in requested)

    while len(requested) < c.RESEARCH_SLOTS and ranked:
        slots_left = c.RESEARCH_SLOTS - len(requested)
        need_military = (not military_taken) and slots_left <= reserved

        pick = None
        if need_military:
            pick = next((t for t in ranked
                         if ai_tech_eval.units_unlocked_by(t[0], research, unit_library, research_index=index)), None)
        if pick is None:
            pick = ranked[0]

        ranked.remove(pick)
        if ai_tech_eval.units_unlocked_by(pick[0], research, unit_library, research_index=index):
            military_taken = True

        requested.append(pick[0])

    if len(requested) > len(queue):
        select_research(country, requested, tech_tree)


def _rank_for_country(available_techs, ai_country, data, econ, world,
                      unit_library, building_library, current_year, *, research_index=None):
    """Best-first order of the techs this country could start next."""
    if not available_techs:
        return available_techs

    research = data.get("research", {})
    index = (queries.get_unit_research_index(unit_library)
             if research_index is None else research_index)
    candidates = ai_unit_eval.buildable_units(research, unit_library, research_index=index)
    volley, enemy_def, enemy_stack = ai_unit_eval.threat_profile(
        world, ai_country, unit_library, candidates)
    air_pressure, air_enemy_def, air_enemy_stack = ai_unit_eval.air_threat_profile(
        world, ai_country, unit_library)
    prices = ai_unit_eval.resource_prices(econ, data)
    frontline = len(world.land_border_tiles.get(ai_country, ())) if world else 1

    ctx = ai_unit_eval.context(
        prices, volley=volley, stack=max(1.0, queries.typical_lane_slots()),
        enemy_def=enemy_def, enemy_stack=enemy_stack,
        frontline=max(1, frontline),
        air_pressure=air_pressure, air_enemy_def=air_enemy_def, air_enemy_stack=air_enemy_stack,
        coast=len(world.coast_tiles.get(ai_country, ())) if world else 0,
        budget=ai_unit_eval.spending_budget(econ, data, prices),
        training=queries.get_unit_training(research, context=unit_library),
        air_volley=ai_unit_eval.air_return_fire(world, ai_country, unit_library))

    provinces = world.provs_by_owner.get(ai_country, ()) if world else ()
    built = ai_tech_eval.built_levels(provinces, building_library)

    return ai_tech_eval.rank_available(
        available_techs, research, unit_library, building_library, ctx,
        set(candidates), current_year, econ.get("total_inc", {}), built, provinces=provinces, research_index=index,
        factory_multiplier=econ.get("factory_multiplier", 1.0),
        non_core_multiplier=econ.get("non_core_building_multiplier"))
