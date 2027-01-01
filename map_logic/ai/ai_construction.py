from data.state_access import world_for, session_for
from map_logic.actions import production_actions
from collections import Counter
import random
import data.constants as c
from map_logic.ai import ai_tuning
from data import queries
from map_logic.actions import unit_actions
from map_logic.ai import ai_movement_paths, ai_order_workers, ai_retreat, ai_tech_eval, ai_unit_eval, ai_unit_maintenance, ai_world
from map_logic.diplomacy import global_rules, restrictions
from map_logic.system32 import combat_forecast


# ============================================================================ #
#                  plan_country_economy PHASE HELPERS                          #
# ============================================================================ #
# One country's economy pass runs a fixed pipeline: work out its upkeep ratios
# and army-composition targets, tally what it already has (disbanding or
# panic-building along the way), spend down its budget on units, then on
# buildings, then on more units its stock can sustain, then on a core. Several
# of these phases share mutable running totals (upkeep, role counts, the unit
# valuation) that later phases both read and adjust, so they're threaded
# through as a single `state` dict rather than a long, easy-to-misorder
# parameter list.

def _deficit_list(upkeep, income, targets):
    """Which of the three resources this country is overspending on.

    `targets` is keyed the same way `upkeep` and `income` are, and the answer
    comes back keyed by the unit stat that costs the resource, since every
    caller wants to ask "does this unit cost something I am short of".
    """
    stat_for = {"manpower": "cost_manpower", "materials": "cost_materials",
                "fuel": "cost_fuel"}
    over = []
    for res, stat in stat_for.items():
        inc = income.get(res, 0)
        ratio = upkeep.get(res, 0) / inc if inc > 0 else 1.0
        if ratio > targets[res]:
            over.append(stat)
    return over


def _runway(stock, upkeep, income):
    """Turns until `stock` runs dry at this upkeep and income; infinite with no drain."""
    drain = upkeep - income
    return stock / drain if drain > 0 else float("inf")


def _short_of_runway(deficits, upkeep, income, stockpiles):
    """Narrows a deficit list to the resources actually about to run out.

    A ratio of upkeep to income says a country is overspending. It does not say
    it cannot pay, and those are different questions the moment a war starts:
    income is the thing an invader takes, so a country being overrun fails the
    ratio test by definition, exactly when it needs the army the test would have
    it scrap. Runway asks the other question -- at this rate of drain, how many
    turns until the warehouse is empty -- and only a short answer is a reason to
    give up a division.

    A resource with no drain at all has infinite runway, which is also the
    honest answer for the zero-income case _deficit_list has to flag as 1.0.
    """
    stat_for = {"cost_manpower": "manpower", "cost_materials": "materials",
                "cost_fuel": "fuel"}
    short = []
    for stat in deficits:
        res = stat_for.get(stat)
        if res is None:
            continue
        if _runway(stockpiles.get(res, 0), upkeep.get(res, 0), income.get(res, 0)) < ai_tuning.AI_DISBAND_RUNWAY_TURNS:
            short.append(stat)
    return short


def tactical_player_unit(context):
    """The division a tactical-mode player *is*, or None.

    Their host country is run by the AI on purpose -- get_active_ai_countries
    empties the human player list in tactical mode so the country still makes
    its own strategy -- which means the two passes below are the AI deciding
    what to do with the player's own unit. Standing down peacetime militia or
    culling for a deficit would delete the player out of their own game, and
    from their side it looks like the unit simply vanished.

    Both passes skip it at selection rather than refusing to disband at the end,
    so the host still balances its books; it just gives up the next unit along.
    """
    session_state = session_for(context)
    if not session_state.tactical_mode:
        return None
    return session_state.player_unit


def _is_militia(unit_type, *, context):
    return queries.get_original_name(queries.get_base_unit_name(unit_type, context=context)) == "Militia"


def _disband_peacetime_militia(ai_country, my_provs, at_war, protected=None, *, context):
    """Militia are for wars. At peace, stand them down.

    The purchase loop buys no militia at peace. This runs after it and skips any
    type on order, so militia ordered during a war that just ended are not
    scrapped the turn they are paid for.

    `protected` is the tactical player's own unit, which is never given up --
    playing as a militiaman at peace would otherwise end the game a turn in.
    """
    if at_war or global_rules.country_rule_reason(context, ai_country, global_rules.DISBAND_UNITS):
        return
    on_order = {q.get("unit_type") for prov in my_provs
                for q in prov.get("unit_queue", []) if q.get("unit_type")}
    for prov in my_provs:
        for u in prov.get("units", []):
            if (unit_actions.unit_permission(context, ai_country, u, authority="ai")
                    and u is not protected
                    and not queries.unit_is_air_drop_recovering(u)
                    and _is_militia(u.get("type", ""), context=context)
                    and u.get("type", "") not in on_order
                    and u.get("order", {}).get("type") != "DISBAND"):
                unit_actions.apply_action(context, ai_country, prov, u,
                                          {"type": "DISBAND"}, authority="ai")


def _compute_economy_ratios(context, ai_country, data, my_provs, econ, unit_library):
    """Section 1: upkeep-vs-income ratios (including the pending build queue,
    so the AI doesn't bankrupt itself on units that haven't spawned yet) and
    which resources are in deficit."""
    at_war = bool(queries.get_enemies(ai_country, world_for(context).nation_data))
    war_mult = ai_tuning.AI_WAR_UPKEEP_MULTIPLIER if at_war else 1.0

    target_man = c.AI_UPKEEP_TARGETS["manpower"] * war_mult
    target_mat = c.AI_UPKEEP_TARGETS["materials"] * war_mult
    target_fuel = c.AI_UPKEEP_TARGETS["fuel"] * war_mult

    inc_mat = econ["total_inc"]["materials"]
    upk_mat = econ["upkeep"]["materials"]
    inc_man = econ["total_inc"]["manpower"]
    upk_man = econ["upkeep"]["manpower"]
    inc_fuel = econ["total_inc"]["fuel"]
    upk_fuel = econ["upkeep"]["fuel"]
    # Manpower income before the conscription slider converts any of it, which
    # is what the slider's own floor is measured against.
    raw_man = sum(value for key, value in econ.get("breakdown", {}).get("manpower", {}).items()
                  if key not in ("conscription", "policy"))
    # Fuel income and materials income before the fuel conversion slider, for
    # the same reason: reading the converted income turned it off again.
    raw_fuel = inc_fuel - econ.get("breakdown", {}).get("fuel", {}).get("conversion", 0)

    income = {"manpower": inc_man, "materials": inc_mat, "fuel": inc_fuel}
    targets = {"manpower": target_man, "materials": target_mat, "fuel": target_fuel}

    # What the army standing on the map costs today, before anything on order.
    # The disband decision keys off this and only this: counting the queue there
    # made a country delete real units to fund units that had not arrived yet,
    # and then delete those too once they did.
    standing_upkeep = {"manpower": upk_man, "materials": upk_mat, "fuel": upk_fuel}
    standing_deficits = _deficit_list(standing_upkeep, income, targets)

    # ...and of those, the ones the warehouse cannot cover for much longer. Only
    # these are worth disbanding over; see _short_of_runway.
    stockpiles = {res: data.get(res, 0) for res in ("manpower", "materials", "fuel")}
    disband_deficits = _short_of_runway(standing_deficits, standing_upkeep, income, stockpiles)

    # --- THE FIX: Include Pending Queue in Upkeep Projections ---
    # Prevents the AI from bankupting itself on units that haven't spawned yet
    for prov in my_provs:
        for q in prov.get("unit_queue", []):
            q_type = q.get("unit_type")
            if q_type:
                q_upkeep = queries.get_unit_upkeep(unit_library.get(q_type, {}), world_for(context).nation_data, ai_country)
                upk_man += q_upkeep["manpower"]
                upk_mat += q_upkeep["materials"]
                upk_fuel += q_upkeep["fuel"]
    # ------------------------------------------------------------

    ratio_man = upk_man / inc_man if inc_man > 0 else 1.0
    ratio_mat = upk_mat / inc_mat if inc_mat > 0 else 1.0

    deficits = _deficit_list(
        {"manpower": upk_man, "materials": upk_mat, "fuel": upk_fuel}, income, targets)

    return {
        "at_war": at_war,
        "target_man": target_man, "target_mat": target_mat, "target_fuel": target_fuel,
        "inc_man": inc_man, "inc_mat": inc_mat, "inc_fuel": inc_fuel, "raw_man": raw_man,
        "raw_fuel": raw_fuel, "gross_mat": econ.get("gross_materials", inc_mat),
        "upk_man": upk_man, "upk_mat": upk_mat, "upk_fuel": upk_fuel,
        "ratio_man": ratio_man, "ratio_mat": ratio_mat,
        "deficits": deficits,
        "standing_deficits": standing_deficits,
        "disband_deficits": disband_deficits,
    }


_RATIO_KEYS = {"manpower": "man", "materials": "mat"}


def _can_spare_source(data, state, conversion):
    """Whether a conversion's source is inside its upkeep target, with a stock to spare.

    `conversion` names an AI_RESOURCE_CONVERSIONS entry.
    """
    rule = ai_tuning.AI_RESOURCE_CONVERSIONS[conversion]
    source = _RATIO_KEYS[rule["source"]]
    return state["ratio_" + source] < state["target_" + source] and data.get(rule["source"], 0) > rule["min"]


def _conversion_emergency(data, conversion):
    """Whether a conversion's source is piled up, or its product nearly gone, whatever the income."""
    rule = ai_tuning.AI_RESOURCE_CONVERSIONS[conversion]
    stock = data.get(rule["source"], 0)
    return (stock > rule["panic"] and data.get(rule["product"], 0) < rule["panic_product"]) or stock > rule["emergency"]


def _update_conscription_slider(data, state):
    """If AI has excess manpower but needs materials, convert manpower to
    materials. 1.0 = keep all, 0.0 = convert all.

    The first branch used to be "save up for a tank we are below quota on".
    There is no quota any more -- the purchase loop buys what is worth the most
    and stops when it stops being worth it -- so the slider keys purely off the
    upkeep ratios, which is what the remaining branches always did.
    """
    if state["ratio_mat"] > state["target_mat"] and _can_spare_source(data, state, "conscription"):
        slider = 0.5 # Convert 50%
    elif _conversion_emergency(data, "conscription"):
        slider = 0.25 # Emergency: Convert 75%
    else:
        slider = 1.0 # Normal (keep 100%)

    # Never convert away the manpower the army needs. The emergency branch
    # fired on a big stockpile alone, kept a quarter of the income, and left the
    # Soviet Union in saves/runv3 below its own manpower upkeep -- so the
    # purchase loop's upkeep cap stopped every purchase with 50,000 banked.
    # Kept income must cover upkeep inside the peacetime target, which leaves
    # the wartime target room to buy.
    raw_man = state.get("raw_man", 0)
    if raw_man > 0:
        needed = state["upk_man"] / (c.AI_UPKEEP_TARGETS["manpower"] * raw_man)
        slider = max(slider, min(1.0, needed))
    data["conscription_slider"] = slider


def _update_fuel_conversion_slider(data, state):
    """Fetches this AI's legal maximum materials->fuel conversion and decides
    how much of it to actually use this turn.

    With materials to spare it converts what the army's upkeep needs beyond
    fuel income and stock: the stock must last AI_UPKEEP_HORIZON turns, the
    same runway a purchase past the upkeep target needs (_can_sustain). It used
    to compare upkeep to an income that already included the conversion, so it
    turned on and off every turn whatever the stock was.

    In an emergency it uses all of the legal conversion. Half of it left armies
    fuel-starved while materials piled up (saves/runv3: Germany at 0.07 of
    0.14, materials upkeep at 40% of a 90% target, and no tank affordable).
    """
    max_conversion = queries.get_max_fuel_conversion(data)
    needed = state["upk_fuel"] - state["raw_fuel"] - data.get("fuel", 0) / ai_tuning.AI_UPKEEP_HORIZON
    if _conversion_emergency(data, "fuel"):
        rate = max_conversion
    elif needed > 0 and state["gross_mat"] > 0 and _can_spare_source(data, state, "fuel"):
        rate = min(max_conversion, needed / (state["gross_mat"] * c.FUEL_CONVERSION_RATIO))
    else:
        rate = 0.0
    data["mat_to_fuel_slider"] = rate


def _is_frontline(context, ai_country, prov):
    """Whether a province is in combat or has an enemy standing next door.

    A warship next door counts here, but not for the panic build: it can fight
    at sea and shell the coast, but it cannot take the province.
    """
    world_state = world_for(context)
    if queries.is_country_in_combat_here(ai_country, prov, world_state.nation_data):
        return True
    world = ai_world.for_screen(context)
    for n_id in prov.get("neighbors", []):
        n_prov = world_state.id_to_province.get(n_id)
        if not n_prov:
            continue
        for u in world.visible_units(ai_country, n_prov):
            if queries.are_at_war(ai_country, u.get("owner"), world_state.nation_data):
                return True
    return False


def _disband_worst_unit_if_deficit(context, data, my_provs, ai_country, deficits,
                                   unit_library, values=None):
    """If any resource is in deficit, gives up the one unit worth least to this
    country that costs a resource it is short of.

    It used to rank by raw `attack`, which is not what the AI buys by: the
    purchase loop takes the argmax of ai_unit_eval's marginal score, so a country
    would pay for the unit its evaluator rated best and then delete that same
    unit as its "worst" -- Japan, the German Reich and France were each buying
    and disbanding one type in the same turn. Selling by the valuation it buys
    with is the whole of the fix; obsolescence stays the first key, because that
    part was always right.

    Two things it will not do, both of which it used to:

      - touch a unit that is fighting or has an enemy next door. Nothing here
        ever looked at where a unit was standing, which is why they went missing
        off the front line. If every candidate is at the front, give up nothing:
        losing the war costs more than the deficit does.
      - delete a type this country is currently producing. Whatever the scores
        say, paying for a unit and scrapping its twin in one turn is incoherent.
      - delete the unit a tactical-mode player is playing as. See
        tactical_player_unit.

    And a third, which is the same principle read one scale up. The clause above
    protects the unit standing at the front; this protects the whole army while
    there is an enemy standing on home soil. A country being overrun fails the
    upkeep ratio *because* it is being overrun -- the invader is sitting on the
    income -- so the worse the war goes the more units it decides it cannot
    afford, which is the one moment that answer is certainly wrong. France in
    saves/"france disbanding their tanks despite losing" went from 61 units to
    28 that way, one per turn, while holding 20,526 materials.

    Occupation rather than mere contact, so this is a shield for the invaded and
    not for everyone at war: a country whose war is entirely on somebody else's
    ground can still shed the obsolete units it is genuinely running out of
    money for. `deficits` is already narrowed to what is actually running out
    (see _short_of_runway); this narrows the other axis.
    """
    world_state = world_for(context)
    if not deficits or global_rules.country_rule_reason(context, ai_country, global_rules.DISBAND_UNITS):
        return

    values = values or {}
    protected = tactical_player_unit(context)
    on_order = {q.get("unit_type") for prov in my_provs
                for q in prov.get("unit_queue", []) if q.get("unit_type")}

    # Cheap on purpose: this is the first half of _is_frontline and needs no
    # neighbour walk, because the question is whether an enemy is *on* my
    # ground, not merely next to it.
    if any(queries.is_country_in_combat_here(ai_country, prov, world_state.nation_data)
           for prov in my_provs):
        return

    candidates = []
    for prov in my_provs:
        if _is_frontline(context, ai_country, prov):
            continue
        for u in prov.get("units", []):
            if not unit_actions.unit_permission(context, ai_country, u, authority="ai") or u.get("order", {}).get("type") == "DISBAND":
                continue
            if u.get("air_cargo") or u.get("carrier_aircraft"):
                continue
            if u is protected or queries.unit_is_air_drop_recovering(u):
                continue
            u_type = u.get("type", "")
            if u_type in on_order:
                continue
            stats = unit_library.get(u_type, {})
            if any(stats.get(res, 0) > 0 for res in deficits):
                candidates.append((u, u_type, stats))

    if not candidates:
        return

    res_levels = data.get("research", {})
    def sort_key(item):
        u, u_type, stats = item
        # Base name, not the full type: OBSOLESCENCE_RULES is keyed "Heavy Tank"
        # and this passed "Heavy Tank I", so the primary sort key never matched
        # a level-suffixed unit and ranking fell entirely to value.score.
        # ai_unit_eval asks the same question the same way.
        is_obs = queries.is_unit_obsolete(queries.get_base_unit_name(u_type, context=context), res_levels)
        value = values.get(u_type)
        # Outdated units (is_obs=True) have priority (0). Then the one the
        # country's own valuation rates lowest. An unscored type sorts first
        # among its peers, being one the evaluator would never have bought.
        return (0 if is_obs else 1, value.score if value else 0.0, u_type)

    candidates.sort(key=sort_key)

    # Disband the worst unit
    worst_unit = candidates[0][0]
    province = next(province for province in my_provs
                    if any(unit is worst_unit for unit in province.get("units", [])))
    unit_actions.apply_action(context, ai_country, province, worst_unit,
                              {"type": "DISBAND"}, authority="ai")


def _panic_unit(context, ai_country, prov, candidates, unit_library, turns=1):
    """The best land unit `prov` can raise in `turns` turns, or None.

    Chosen from data, not by name. It used to be the best tier of the Militia
    family whatever the rules said: with militia set to two turns no panic
    build ever happened, and a unit made to build in one turn never counted.
    Now every buildable land unit whose production time is `turns` under the
    active rules qualifies, if production_actions would accept it in this
    province, and the highest score from the purchase loop's own valuation
    (ai_unit_eval) wins. Ties go to the name, so the choice is reproducible.
    """
    best = None
    for value in candidates.values():
        if value.role not in ai_unit_eval.LAND_ROLES or value.stats.get("production_time", 1) != turns:
            continue
        try:
            production_actions.prepare_production(
                context, ai_country, prov, "unit_queue", {"unit_type": value.name},
                unit_library=unit_library)
        except ValueError:
            continue
        if best is None or (value.score, value.name) > (best.score, best.name):
            best = value
    return best.name if best else None


def _invaders(context, ai_country, prov):
    """The visible enemy units next door that can enter `prov` next turn, as they fight on land.

    A unit in a fight on its own tile cannot advance, so it does not count.
    """
    world_state = world_for(context)
    world = ai_world.for_screen(context)
    invaders = []
    for n_id in prov.get("neighbors", []):
        n_prov = world_state.id_to_province.get(n_id)
        if not n_prov:
            continue
        for unit in world.visible_hostile_units(ai_country, n_prov):
            if (queries.is_country_in_combat_here(queries.get_unit_combat_owner(unit), n_prov, world_state.nation_data)
                    or not queries.can_unit_move_step(unit, n_prov, prov, world_state.nation_data, context=context)):
                continue
            # A convoy unloads when it lands, so it fights as the unit it carries.
            ashore = unit.copy()
            queries.revert_transport(ashore, context=context)
            if ai_movement_paths.holds_land(context, ashore):
                invaders.append(ashore)
    return invaders


def _defense_result(context, ai_country, prov, invaders, unit_library, order=None):
    """How well the units on `prov` defend it, with the unit that `order` spawns. A better result compares higher.

    The first number is positive when the shared battle forecast has the
    defenders win, negative when the invaders win, and zero when neither does.
    The second makes a faster victory better than a slower one.
    """
    nation_data = world_for(context).nation_data
    friendly_countries = queries.get_all_friendly_countries(ai_country, nation_data)
    defenders = [unit for unit in prov.get("units", []) if queries.get_unit_combat_owner(unit) in friendly_countries]
    if order is not None:
        defenders.append(queries.create_trained_unit(order, ai_country, unit_library, nation_data))
    outcome = combat_forecast.estimated_combat_outcome([defenders, invaders], nation_data, province=prov)
    return {0: 1, 1: -1}.get(outcome["winner_side"], 0), -outcome["turns"] if outcome["winner_side"] == 0 else 0


def _rushed_order(context, ai_country, prov, order, roles):
    """A copy of `order`, rushed, if it is a land unit that a rush brings out next turn. Otherwise None."""
    if roles.get(order.get("unit_type")) not in ai_unit_eval.LAND_ROLES or production_actions.is_rushed(order) or not production_actions.can_toggle_rush(order):
        return None
    rushed = production_actions.with_rush_toggled(context, ai_country, prov, order)
    return rushed if rushed["turns_remaining"] <= 1 else None


def _train_for_emergency(context, ai_country, data, prov, unit_library, state, roles, candidates):
    """Get the best defender for a threatened core out next turn.

    An order in training stays when the units on the tile win without help. An
    order that a rush brings out next turn is rushed if that keeps the tile and
    a new one-turn unit (_panic_unit) would do no better. Otherwise the one-turn
    unit replaces the queue. When no one-turn unit can be had, a new two-turn
    unit is rushed at once if the tile would fall without it and it keeps the tile.
    """
    queue = prov.get("unit_queue", [])
    invaders = _invaders(context, ai_country, prov)

    def defense(order=None):
        return _defense_result(context, ai_country, prov, invaders, unit_library, order)

    unaided = defense()[0]
    if queue:
        first_item = queue[0]
        u_type = first_item.get("unit_type", "")
        is_naval = queries.is_naval_unit(u_type, context=context) if u_type else False
        if not is_naval and first_item.get("turns_remaining", 999) <= 1:
            return  # Let the ground unit finish!
        if unaided > 0:
            return

    # Cancelling refunds the queue, and a queue is only worth
    # cancelling for a unit the country can then pay for.
    funds = {res: data.get(res, 0) + sum(item.get("refund", {}).get(f"cost_{res}", 0) for item in queue)
             for res in c.ECON_RESOURCE_KEYS}

    def recruit(turns):
        if restrictions.recruitment_block_reason(context, ai_country):
            return None  # not allowed to recruit; not even in a panic
        name = _panic_unit(context, ai_country, prov, candidates, unit_library, turns)
        return name if name and queries.can_afford(funds, unit_library.get(name, {})) else None

    def new_order(name):
        return production_actions.prepare_production(
            context, ai_country, prov, "unit_queue", {"unit_type": name}, unit_library=unit_library).order

    # Only units that build in one turn are candidates, so the
    # production-time test the Militia branch used to make here is
    # part of the choice itself.
    panic_name = recruit(1)

    rushed = _rushed_order(context, ai_country, prov, queue[0], roles) if queue else None
    if rushed is not None:
        result = defense(rushed)
        if result[0] >= 0 and (panic_name is None or result >= defense(new_order(panic_name))):
            production_actions.toggle_rush(context, ai_country, prov, 0, authority="ai")
            return

    rush_new = panic_name is None
    if rush_new:
        if unaided >= 0:
            return
        # A rush skips one turn.
        panic_name = recruit(2)
        rushed = _rushed_order(context, ai_country, prov, new_order(panic_name), roles) if panic_name else None
        if rushed is None or defense(rushed)[0] < 0:
            return

    panic_family = queries.get_base_unit_name(panic_name, context=context)
    if queue and queries.get_base_unit_name(queue[0].get("unit_type", ""), context=context) == panic_family:
        return

    # Cancel existing queue
    while queue:
        production_actions.cancel_production(
            context, ai_country, prov, "unit_queue", 0,
            authority="ai", recorded_refund_only=True)

    # Queue the panic unit. The caller's tally counts it with
    # everything else on order.
    production_actions.submit_production(
        context, ai_country, prov, "unit_queue", {"unit_type": panic_name},
        authority="ai", unit_library=unit_library)
    if rush_new:
        production_actions.toggle_rush(context, ai_country, prov, 0, authority="ai")

    # Adjust upkeep tracking
    panic_upkeep = queries.get_unit_upkeep(unit_library.get(panic_name, {}), world_for(context).nation_data, ai_country)
    state["upk_man"] += panic_upkeep["manpower"]
    state["upk_mat"] += panic_upkeep["materials"]
    state["upk_fuel"] += panic_upkeep["fuel"]


def _panic_build_and_tally_forces(context, ai_country, data, my_provs, unit_library, state, roles,
                                  weights=None, panic_candidates=None):
    """Section: per-province pass that clears losing tiles' build queues,
    gets a defender out next turn (_train_for_emergency) on any core threatened
    by an adjacent enemy that can enter it, and tallies current + queued forces (by
    role) and land/sea border counts.

    `weights` is how much of its role each unit type fills (one when absent);
    see ai_unit_eval._apply_slot_quality. `panic_candidates` is the country's
    buildable valuation, {name: UnitValue}, that the panic unit is chosen from."""
    world_state = world_for(context)
    weights = weights or {}
    panic_candidates = panic_candidates or {}
    role_counts = {}
    type_counts = Counter()
    land_border_count = 0
    sea_border_count = 0
    world = ai_world.for_screen(context)

    for prov in my_provs:
        in_combat = queries.is_country_in_combat_here(ai_country, prov, world_state.nation_data)
        has_factory = queries.has_industry(prov)

        # 1. Clear queues on a tile we are about to lose. A captured province
        # keeps its queues (only coring is dropped), and the captor finishes
        # them -- so this refunds what the enemy would otherwise be handed. A
        # tile that will hold keeps its queue: production only pauses in combat.
        # Asked of the same forecast movement retreats by, with the same
        # reinforcements, so the two passes agree about which tiles are lost.
        if in_combat:
            friendly_countries = queries.get_all_friendly_countries(ai_country, world_state.nation_data)
            reinforcements = ai_retreat.available_reinforcements(context, ai_country, prov, world.units_by_side.get(ai_country, ()))
            if ai_retreat.tile_is_lost(context, ai_country, prov, friendly_countries, reinforcements):
                for queue in ("unit_queue", "building_queue"):
                    while prov.get(queue):
                        production_actions.cancel_production(
                            context, ai_country, prov, queue, 0,
                            authority="ai", recorded_refund_only=True)

            continue # Skip the panic build since it's already in combat and can't build anyway

        # 2. Panic build
        if has_factory and queries.has_core(ai_country, prov):
            enemy_adjacent = False
            for n_id in prov.get("neighbors", []):
                n_prov = world_state.id_to_province.get(n_id)
                if not n_prov: continue
                # Are there enemy units here that could come in? A convoy could,
                # but no warship does, seen or hidden.
                for u in world.visible_units(ai_country, n_prov):
                    if queries.are_at_war(ai_country, u.get("owner"), world_state.nation_data) and not queries.is_warship(u.get("type", ""), context=context):
                        enemy_adjacent = True
                        break
                if enemy_adjacent: break

            if enemy_adjacent:
                _train_for_emergency(context, ai_country, data, prov, unit_library, state, roles, panic_candidates)

        # Count what we have and what is already on order, together --
        # the two loops applied the same rule and differed only in which
        # key holds the unit's name. Bucketed by the role the unit's own stats
        # put it in, rather than by ai_force_category's substring match on the
        # name, so a renamed or newly added unit counts as whatever it is.
        standing = [u.get("type", "") for u in queries.units_with_air_cargo(prov.get("units", []))
                    if u.get("owner") == ai_country]
        ordered = [q.get("unit_type", "") for q in prov.get("unit_queue", [])]
        type_counts.update(standing + ordered)
        for u_type in standing + ordered:
            role = roles.get(u_type)
            if role:
                role_counts[role] = role_counts.get(role, 0) + weights.get(u_type, 1.0)

        # Check neighbors to determine land/sea ratios
        is_land_border = False
        is_coast = False
        for n_id in prov.get("neighbors", []):
            n_prov = world_state.id_to_province.get(n_id)
            if n_prov:
                if n_prov.get("terrain") in c.OCEAN_TERRAINS:
                    is_coast = True
                elif n_prov.get("owner") != ai_country and n_prov.get("owner") not in c.WATER_COUNTRIES:
                    is_land_border = True

        if is_land_border:
            land_border_count += 1
        if is_coast:
            sea_border_count += 1

    return {
        "role_counts": role_counts,
        "type_counts": type_counts,
        "land_border_count": land_border_count,
        "sea_border_count": sea_border_count,
    }


def naval_need(land_border_count, sea_border_count):
    """How many warships this country's coastline justifies.

    A count, where this used to be a percentage of the whole army. The
    percentage had to be enforced by buying ships first whenever the fleet was
    below quota; a count is just another role target, so ships compete on value
    against everything else through the same marginal loop -- and an island
    country ends up with a fleet because its coastline is long, not because a
    ratio said so.

    The tiny-coast rule survives: two beach tiles and a land war on the other
    side is not a reason to build a navy.
    """
    if sea_border_count <= 0:
        return 0.0
    if sea_border_count < ai_tuning.AI_MIN_COAST_FOR_NAVY and land_border_count > 0:
        return 0.0
    return float(sea_border_count) * ai_tuning.AI_NAVY_PER_COAST_TILE


def _unit_queue_turns(prov):
    """Turns of work in this province's unit queue, which it builds one at a time."""
    return sum(order["turns_remaining"] for order in prov.get("unit_queue", []))


def _recruit_sites(context, ai_country, my_provs, unit_names, unit_library):
    """Group eligible sites by recruitment requirements for this purchase pass.

    A province whose unit queue is full (AI_MAX_UNIT_QUEUE_TURNS) is not eligible.
    """
    world = world_for(context)
    usable = [p for p in my_provs if queries.has_core(ai_country, p)
              and _unit_queue_turns(p) < ai_tuning.AI_MAX_UNIT_QUEUE_TURNS
              and not queries.is_country_in_combat_here(ai_country, p, world.nation_data)]
    by_requirements = {}
    sites = {}
    for name in unit_names:
        requirements = production_actions.recruitment_requirements(context, name, unit_library)
        needs_ocean = queries.is_naval_unit(name, context=context)
        key = (*requirements, needs_ocean)
        if key not in by_requirements:
            by_requirements[key] = [
                p for p in usable if not production_actions.recruitment_site_error(p, *requirements)
                and (not needs_ocean or queries.borders_ocean(p, world.id_to_province))]
        sites[name] = by_requirements[key]
    return sites


def _missile_distances(ai_country, values, world):
    """Land steps to a launch tile for each one-use weapon, {unit name: {tile: steps}}.

    Empty at peace, when `world` is None and there is nothing to strike.
    """
    return {name: world.launch_distances(ai_country, name) if world else {}
            for name, value in values.items() if value.stats.get("air_consumable")}


def _march_saving(value):
    """March turns saved per build turn for each tile a factory is closer to the front.

    A factory builds one unit at a time, so a slow build near the front keeps
    several quick ones from starting there. Ships do not march, and aircraft
    that can fly to a new base gain nothing from a close factory.
    """
    stats = value.stats
    if value.naval or (stats.get("air_role") and not stats.get("air_consumable")):
        return 0.0
    return 1.0 / (max(1, stats.get("speed", 1)) * max(1, stats.get("production_time", 1)))


def _place_unit_orders(context, ai_country, picks, deployable, unit_library, front, launch):
    """Queue this pass's purchases, giving the closest free factories to those that gain most.

    The shortest queue comes first, so orders still spread over all factories.
    `front` and `launch` are land steps by tile (AIWorld.front_distances and
    _missile_distances). A missile that can fire from several tiles takes the
    one farthest from the front.
    """
    unreachable = float("inf")
    for value in sorted(picks, key=_march_saving, reverse=True):
        def preference(prov, value=value):
            queued, tile = len(prov.get("unit_queue", [])), prov["id"]
            if value.name in launch:
                return queued, launch[value.name].get(tile, unreachable), -front.get(tile, 0)
            return queued, front.get(tile, unreachable) if _march_saving(value) else 0, 0

        production_actions.submit_production(
            context, ai_country, min(deployable[value.name], key=preference), "unit_queue",
            {"unit_type": value.name}, authority="ai", unit_library=unit_library)


def _recruitment_reserve(stats, data, net_income, turns):
    """Stock to protect if the unit will be affordable within the waiting window."""
    costs = {res: stats.get(f"cost_{res}", 0) for res in ai_unit_eval.RESOURCES}
    costs = {res: cost for res, cost in costs.items() if cost > 0}
    for turn in range(1, turns + 1):
        if all(data.get(res, 0) + net_income[res] * turn >= cost for res, cost in costs.items()):
            # Also protect enough to cover any upkeep deficit before the purchase.
            return {res: min(data.get(res, 0), cost + max(0, -net_income[res] * turn))
                    for res, cost in costs.items()}
    return None


def _can_afford_with_reserve(data, cost, reserve):
    if reserve:
        cost = {f"cost_{res}": cost.get(f"cost_{res}", 0) + reserve.get(res, 0)
                for res in ai_unit_eval.RESOURCES}
    return queries.can_afford(data, cost)


def _can_sustain(stats, unit_upkeep, data, income, upkeep, targets):
    """Whether a country can run one more of this unit.

    Yes while each resource the unit uses stays inside its upkeep target. Past
    the target, only if the stock left after buying it covers the drain for
    AI_UPKEEP_HORIZON turns. Other resources do not matter: a country out of
    fuel can still raise infantry.
    """
    for res in ai_unit_eval.RESOURCES:
        cost = stats.get(f"cost_{res}", 0)
        if cost <= 0 and unit_upkeep[res] <= 0:
            continue
        total = upkeep[res] + unit_upkeep[res]
        if income[res] > 0 and total < income[res] * targets[res]:
            continue
        if _runway(data.get(res, 0) - cost, total, income[res]) < ai_tuning.AI_UPKEEP_HORIZON:
            return False
    return True


def _run_purchase_loop(context, ai_country, data, my_provs, unit_library, state, *, surplus=False):
    """Spends this country's budget on whatever is worth the most to it right now.

    Every purchase is the argmax of ai_unit_eval's marginal score over what the
    country can currently afford and deploy, with prices recomputed as the
    stockpile drains. Nothing in here picks a unit by name or a ratio.

    The first pass stops at the upkeep targets and sets
    `state["upkeep_limited"]` when they are what held it back. The `surplus`
    pass then runs after construction and may pass them with any unit the stock
    can sustain (_can_sustain). The targets alone left the Soviet Union in
    saves/NormalGermanyRunForOnce with 75,000 materials and nothing on order
    two turns before it was invaded.

    What this replaces, and why none of it is missed:
      - the force-tank quota (one tank per 2000 materials of income), including
        the branch where a country below quota stopped buying anything at all and
        hoarded for a tank it could not afford
      - AI_INFANTRY_TO_TANK_RATIO, which resolved to 1:1 in almost every game
      - the naval ratio branch, so a navy now competes on merit against a target
        derived from actual coastline
      - the fuel_shortage boolean and both of its fallback branches, subsumed by
        pricing fuel against the country's own income and reserves
    """
    world_state = world_for(context)
    target_man, target_mat = state["target_man"], state["target_mat"]
    target_fuel = state["target_fuel"]
    inc_man, inc_mat, inc_fuel = state["inc_man"], state["inc_mat"], state["inc_fuel"]
    upk_man, upk_mat, upk_fuel = state["upk_man"], state["upk_mat"], state["upk_fuel"]

    values = state["unit_values"]
    targets = state["role_targets"]
    have = dict(state["role_counts"])

    # _disband_peacetime_militia would scrap them as soon as they arrive.
    if not state["at_war"]:
        values = {n: v for n, v in values.items() if not _is_militia(n, context=context)}
    if not values:
        return

    # A treaty can bar this country from raising anything at all. Checked before
    # the budget is worked out rather than at the queue, so a demilitarized
    # country banks its income instead of computing a shopping list it cannot use.
    if restrictions.recruitment_block_reason(context, ai_country):
        return

    best_overall = max((v.score for v in values.values()), default=0.0)
    floor = best_overall * ai_tuning.AI_MARGINAL_FLOOR

    world = ai_world.for_screen(context) if state["at_war"] else None
    deployable = _recruit_sites(context, ai_country, my_provs, values, unit_library)
    launch = _missile_distances(ai_country, values, world)
    for name, steps in launch.items():
        reach = ai_tuning.AI_MISSILE_STAGING_TURNS * max(1, values[name].stats.get("speed", 1))
        deployable[name] = [p for p in deployable[name] if steps.get(p["id"], reach + 1) <= reach]
    values = {n: v for n, v in values.items() if deployable[n]}
    if not values:
        return

    save_up_turns = ai_tuning.AI_WAR_SAVE_UP_TURNS if state["at_war"] else ai_tuning.AI_SAVE_UP_TURNS
    recruitment_reserve = None
    income = {"manpower": inc_man, "materials": inc_mat, "fuel": inc_fuel}
    upkeep_targets = {"manpower": target_man, "materials": target_mat, "fuel": target_fuel}
    unit_upkeep = {n: queries.get_unit_upkeep(v.stats, world_state.nation_data, ai_country) for n, v in values.items()}
    # Purchases are placed together after the loop, so the loop spends from this copy.
    funds = {res: data.get(res, 0) for res in ai_unit_eval.RESOURCES}
    picks = []
    # Work in each province's queue, counting this pass's picks. A unit with no
    # open queue left can be neither bought nor saved up for.
    queue_turns = {p["id"]: _unit_queue_turns(p) for sites in deployable.values() for p in sites}
    failsafe = 0
    while failsafe < 50:
        failsafe += 1

        values = {n: v for n, v in values.items()
                  if any(queue_turns[p["id"]] < ai_tuning.AI_MAX_UNIT_QUEUE_TURNS for p in deployable[n])}

        ratio_man = upk_man / inc_man if inc_man > 0 else 1.0
        ratio_mat = upk_mat / inc_mat if inc_mat > 0 else 1.0
        if not surplus and (ratio_mat >= target_mat or ratio_man >= target_man):
            state["upkeep_limited"] = True
            break

        # Fuel was accumulated below and never once read, so the loop bought
        # tanks and ships until materials ran out no matter what they cost to
        # run -- and the disband pass then deleted a unit every turn to pay for
        # them. It cannot join the break above, though: most units burn no fuel
        # at all, and stopping outright would leave a country unable to afford
        # armour and therefore unable to raise infantry either. So an army it
        # cannot fuel stops it buying more of what needs fuel, and nothing else.
        ratio_fuel = upk_fuel / inc_fuel if inc_fuel > 0 else 1.0
        out_of_fuel = not surplus and ratio_fuel >= target_fuel
        if out_of_fuel:
            state["upkeep_limited"] = True
        if surplus:
            upkeep_now = {"manpower": upk_man, "materials": upk_mat, "fuel": upk_fuel}
            allowed = {n: v for n, v in values.items()
                       if _can_sustain(v.stats, unit_upkeep[n], funds, income, upkeep_now, upkeep_targets)}
        else:
            allowed = values

        # Of the units it can deploy, which can it pay for right now?
        affordable = {
            name for name, value in allowed.items()
            if queries.can_afford(funds, value.stats)
            and not (out_of_fuel and value.stats.get("cost_fuel", 0) > 0)
        }

        pick, marginal = ai_unit_eval.pick_next(values, have, targets, affordable=affordable)

        # Would something it cannot pay for today be markedly better? Then bank
        # the money instead of spending it on the cheapest thing available.
        #
        # The old loop got this right for the wrong reason: a hardcoded quota of
        # one tank per 2000 materials of income, which made it stop buying
        # entirely until the tank was paid for -- and hang forever if it never
        # could be. Without any equivalent the AI simply never bought anything
        # expensive, because there was always an affordable infantryman and the
        # budget was gone by the time armour came up. The rule here is general:
        # save only for something genuinely better, and only if income actually
        # closes the gap in a few turns.
        # Saving up for something it cannot run is the same mistake as buying
        # it, so a country over its fuel target does not bank money for a tank.
        savable = {n: v for n, v in allowed.items()
                   if not (out_of_fuel and v.stats.get("cost_fuel", 0) > 0)}
        best_any, best_any_marginal = ai_unit_eval.pick_next(savable, have, targets)
        if (best_any and best_any_marginal >= floor
                and (not pick or marginal < best_any_marginal * ai_tuning.AI_SAVE_UP_THRESHOLD)):
            net_income = {"manpower": inc_man - upk_man, "materials": inc_mat - upk_mat, "fuel": inc_fuel - upk_fuel}
            recruitment_reserve = _recruitment_reserve(best_any.stats, funds, net_income, save_up_turns)
            if recruitment_reserve is not None:
                break

        if not pick or marginal < floor:
            break

        upkeep = unit_upkeep[pick.name]
        upk_man += upkeep["manpower"]
        upk_mat += upkeep["materials"]
        upk_fuel += upkeep["fuel"]
        have[pick.role] = have.get(pick.role, 0) + pick.weight

        picks.append(pick)
        site = min((p["id"] for p in deployable[pick.name]), key=queue_turns.get)
        queue_turns[site] += max(1, pick.stats.get("production_time", 1))
        queries.deduct_resources(funds, pick.stats)

        # The stockpile just shrank, so what is scarce may have changed. Only
        # the prices moved, so this rescores rather than re-deriving.
        values = ai_unit_eval.reprice(
            values, ai_unit_eval.resource_prices(state["econ"], funds))

    _place_unit_orders(context, ai_country, picks, deployable, unit_library,
                       world.front_distances(ai_country) if world else {}, launch)
    state["upk_man"], state["upk_mat"], state["upk_fuel"] = upk_man, upk_mat, upk_fuel
    state["role_counts"] = have
    return recruitment_reserve


def _can_recruit_somewhere(context, ai_country, my_provs, unit_names, unit_library):
    """Whether any cored province has a site for any of these units, fighting there or not."""
    requirements = {production_actions.recruitment_requirements(context, name, unit_library) for name in unit_names}
    return any(queries.has_core(ai_country, prov)
               and any(not production_actions.recruitment_site_error(prov, *needs) for needs in requirements)
               for prov in my_provs)


def _apply_coring_priority(context, ai_country, data, my_provs, unit_library, state, *, recruitment_reserve=None):
    """Section: CORING -- cores the one province worth the most to this country.

    A core is valued as a building is: what it adds to the province's output
    (ProvinceProduction.core_gain) net of its cost, with the same payback rule
    and the same reserves (see _apply_construction_logic). Its price grows with
    every core, so a large country stops coring when that no longer pays.

    A country with nowhere to recruit cores whatever the payback, provinces with
    industry first, unless a core is already on the way.

    Runs last, so it spends only manpower the army and the buildings left.
    """
    world_state = world_for(context)
    # Nothing to core when cores are disabled -- every tile already counts
    # as cored, so skip straight past this without spending resources.
    if not queries.is_administrative_action_enabled("CORE", world_state.scenario_settings):
        return

    upkeep = {"manpower": state["upk_man"], "materials": state["upk_mat"], "fuel": state["upk_fuel"]}
    income = {"manpower": state["inc_man"], "materials": state["inc_mat"], "fuel": state["inc_fuel"]}
    prices = ai_unit_eval.resource_prices(state["econ"], data)
    production = queries.ProvinceProduction(world_state.nation_data, context)
    has_any_core = queries.country_has_any_core(ai_country, world_state.map_data)
    needs_site = (not any(q.get("order_type") == "CORE" for prov in my_provs for q in prov.get("building_queue", []))
                  and not _can_recruit_somewhere(context, ai_country, my_provs, state["unit_values"], unit_library))
    intent = {"order_type": "CORE"}
    costs = {}
    options = []
    for province in my_provs:
        quote = production_actions.preview_production(
            context, ai_country, province, "building_queue", intent, has_any_core=has_any_core, cost_cache=costs, price_blocked=False)
        if quote.blocker:
            continue
        # Every core costs a country the same this turn, so one it cannot pay for rules out all of them.
        if not _can_afford_with_reserve(data, quote.cost, recruitment_reserve) or not all(
                _runway(data.get(res, 0) - quote.cost.get(f"cost_{res}", 0), upkeep[res], income[res])
                >= ai_tuning.AI_CONSTRUCTION_RESERVE_TURNS
                for res in ai_unit_eval.RESOURCES if quote.cost.get(f"cost_{res}", 0) > 0):
            return
        gain = production.core_gain(province)
        value = ai_tech_eval.building_net_value(
            sum(prices[res] * gain[res] for res in ai_unit_eval.RESOURCES),
            sum(prices[res] * quote.cost.get(f"cost_{res}", 0) for res in ai_unit_eval.RESOURCES))
        if value > 0 or needs_site:
            options.append((needs_site and queries.has_industry(province), value, province))
    if options:
        # Ties go to the province id, so a re-run cores the same thing.
        _, _, province = min(options, key=lambda option: (not option[0], -option[1], str(option[2]["id"])))
        production_actions.submit_production(context, ai_country, province, "building_queue", intent,
                                             authority="ai", has_any_core=has_any_core)


#: The groups the AI builds in. Fortifications are intentionally
#: player-directed; the AI only puts up economic and recruitment buildings.
_AI_BUILDING_GROUPS = ("industry", "recruitment")


def _building_slot_free(prov):
    """A province with a building on order is busy: one building at a time each. Coring does not count."""
    return not any(q.get("group") not in (None, "administration") for q in prov.get("building_queue", []))


def _construction_options(context, ai_country, data, my_provs, building_library, econ, prices, *, factory_count=None,
                          modifier_cache=None):
    """Every building this country could put up now that is worth having, best first.

    One option per province and line of buildings: the next building in the line
    (queries.next_building_in_group, which the Production screen offers too),
    valued by what it adds to that province (queries.group_yields, the same
    yields the screen shows) net of its real cost, with ai_tech_eval's payback
    rule -- the one research uses to value the level that unlocks it. Both
    sides are priced in this country's own scarcity, so a recruitment centre
    outranks a factory upgrade for a country short of manpower.

    Provinces at the front are skipped: a captured province keeps its queue,
    and the captor finishes it. Countries of one pass can share `modifier_cache`
    (queries.get_building_output_modifiers).
    """
    research = data.get("research", {})
    modifiers = None
    costs = {}
    options = []
    lines = [line for line, group in queries.building_lines(building_library).items() if group in _AI_BUILDING_GROUPS]
    for prov in my_provs:
        if not _building_slot_free(prov) or _is_frontline(context, ai_country, prov):
            continue
        for group_id in lines:
            target = queries.next_building_in_group(group_id, prov.get("buildings", []), building_library)
            if not target:
                continue
            quote = production_actions.preview_production(
                context, ai_country, prov, "building_queue", {"item_name": target},
                building_library=building_library, cost_cache=costs, price_blocked=False, factory_count=factory_count)
            if quote.blocker:
                continue
            if modifiers is None:
                modifiers = queries.get_building_output_modifiers(
                    research, building_library, context=context, cache=modifier_cache)
            new, previous = queries.group_yields(
                prov, target, research, building_library, context=context,
                factory_multiplier=econ.get("factory_multiplier", 1.0),
                non_core_multiplier=econ.get("non_core_building_multiplier"), modifiers=modifiers)
            gain = sum(prices[res] * (new.get(res, 0) - previous.get(res, 0)) for res in ai_unit_eval.RESOURCES)
            value = ai_tech_eval.building_net_value(
                gain, sum(prices[res] * quote.cost.get(f"cost_{res}", 0) for res in ai_unit_eval.RESOURCES))
            if value > 0:
                options.append((value, prov, target))
    # Ties go to the province id, then the name, so a re-run builds the same thing.
    options.sort(key=lambda option: (-option[0], str(option[1]["id"]), option[2]))
    return options


def _apply_construction_logic(context, ai_country, data, my_provs, building_library, state, *, recruitment_reserve=None,
                              factory_count=None, modifier_cache=None):
    """Section: EVALUATE CONSTRUCTION LOGIC -- puts up the buildings worth the
    most to this country (_construction_options), at most
    AI_MAX_BUILDINGS_PER_TURN a turn and one per province.

    Runs after the purchase loop, so the army is paid for first. A building is
    only bought if it leaves the recruitment reserve intact and every resource
    keeps AI_CONSTRUCTION_RESERVE_TURNS of runway at the projected upkeep.
    """
    upkeep = {"manpower": state["upk_man"], "materials": state["upk_mat"], "fuel": state["upk_fuel"]}
    income = {"manpower": state["inc_man"], "materials": state["inc_mat"], "fuel": state["inc_fuel"]}
    prices = ai_unit_eval.resource_prices(state["econ"], data)

    built = 0
    for _value, prov, target in _construction_options(context, ai_country, data, my_provs,
                                                      building_library, state["econ"], prices, factory_count=factory_count,
                                                      modifier_cache=modifier_cache):
        if built >= ai_tuning.AI_MAX_BUILDINGS_PER_TURN:
            break
        if not _building_slot_free(prov):
            continue
        # Priced again here, since a building bought a moment ago can change
        # it: a Basic Factory costs more for every factory the country has.
        intent = {"item_name": target}
        quote = production_actions.preview_production(
            context, ai_country, prov, "building_queue", intent, building_library=building_library,
            price_blocked=False, factory_count=factory_count)
        if quote.blocker:
            continue
        cost = quote.cost
        if not _can_afford_with_reserve(data, cost, recruitment_reserve):
            continue
        if not all(_runway(data.get(res, 0) - cost.get(f"cost_{res}", 0), upkeep[res], income[res])
                   >= ai_tuning.AI_CONSTRUCTION_RESERVE_TURNS
                   for res in ai_unit_eval.RESOURCES):
            continue
        previous_count = queries.count_factories((prov,)) if factory_count is not None else 0
        production_actions.submit_production(
            context, ai_country, prov, "building_queue",
            intent,
            authority="ai", building_library=building_library, factory_count=factory_count)
        if factory_count is not None:
            factory_count += queries.count_factories((prov,)) - previous_count
        built += 1


class EconomyPass:
    """What the countries of one economy pass share. It does not change while they decide, except for the cache."""

    def __init__(self, context, countries, *, prioritize_naval_repairs=False):
        world_state = world_for(context)
        self.prioritize_naval_repairs = prioritize_naval_repairs
        # Parsed once for the pass, as process_ai_research does. The library does
        # not change while countries decide, so each one need not re-check it.
        self.research_index = queries.get_unit_research_index(queries.get_unit_library(context))
        self.economies = queries.calculate_all_economies(world_state.map_data, world_state.nation_data, context=context)
        self.modifier_cache = {}

        # Pre-group provinces by owner for efficiency
        country_provs = {}
        for prov in world_state.map_data.values():
            owner = prov.get("owner")
            # Prevent AI from treating bugged water tiles as valid build sites
            if owner and not queries.is_water_province(prov):
                country_provs.setdefault(owner, []).append(prov)
        #: The countries that decide, in turn order, with their provinces.
        self.provinces = {country: country_provs[country] for country in countries
                          if self.economies.get(country) and country_provs.get(country)}

        # --- Randomize Tile Selection ---
        # By shuffling the array before doing any queue length sorting,
        # the AI will organically distribute its units to random valid tiles
        # instead of always hard-focusing the first province id it owns.
        # Buildings go where they are worth most (_construction_options).
        # All shuffles are done here, so they do not depend on where a country is planned.
        for my_provs in self.provinces.values():
            random.shuffle(my_provs)


def process_ai_economy_decisions(context, *, countries=None, prioritize_naval_repairs=False):
    """Handles AI unit recruitment and building construction based on economy."""
    ai_countries = queries.get_active_ai_countries(context) if countries is None else countries
    economy_pass = EconomyPass(context, ai_countries, prioritize_naval_repairs=prioritize_naval_repairs)
    plans = ai_order_workers.plan_economies(context, economy_pass) if countries is None else None
    if plans is not None:
        ai_order_workers.apply_economies(context, plans)
        return
    for ai_country in economy_pass.provinces:
        plan_country_economy(context, ai_country, economy_pass)


def plan_country_economy(context, ai_country, economy_pass):
    """Decide one country's sliders, recruitment, construction, and coring.

    Changes only that country's stockpiles and sliders, the queues of its
    provinces, and the orders of its units there, and draws no random numbers.
    ai_order_workers relies on both.
    """
    world_state = world_for(context)
    unit_library = queries.get_unit_library(context)
    building_library = queries.get_building_library(context)
    # Border and coast counts, and the enemy stacks each country is facing, all
    # come off this turn's snapshot rather than being re-derived per country.
    world = ai_world.for_screen(context)
    data = world_state.nation_data[ai_country]
    econ = economy_pass.economies[ai_country]
    my_provs = economy_pass.provinces[ai_country]

    # --- 1. EVALUATE RECRUITMENT RATIOS ---
    state = _compute_economy_ratios(context, ai_country, data, my_provs, econ, unit_library)

    # --- 1b. VALUE EVERY UNIT THIS COUNTRY COULD FIELD ---
    # Scored against the war it is actually in: what its fronts are being
    # hit with, and how well armoured the things it is shooting at are.
    # Existing unit types are valued alongside the buildable ones purely so
    # the tally below can bucket them by the same rule; only the buildable
    # set is ever purchased from.
    candidates = ai_unit_eval.buildable_units(data.get("research", {}), unit_library, research_index=economy_pass.research_index)
    owned_types = {u.get("type", "") for p in my_provs
                   for u in queries.units_with_air_cargo(p.get("units", []))
                   if u.get("owner") == ai_country}
    owned_types |= {q.get("unit_type", "") for p in my_provs
                    for q in p.get("unit_queue", [])}

    volley, enemy_def, enemy_stack = ai_unit_eval.threat_profile(
        world, ai_country, unit_library, candidates)
    air_pressure, air_enemy_def, air_enemy_stack = ai_unit_eval.air_threat_profile(
        world, ai_country, unit_library)
    frontline = len(world.land_border_tiles.get(ai_country, ())) if world else len(my_provs)
    coast = len(world.coast_tiles.get(ai_country, ())) if world else 0

    unit_prices = ai_unit_eval.resource_prices(econ, data)
    unit_ctx = ai_unit_eval.context(
        unit_prices,
        volley=volley, stack=max(1.0, queries.typical_lane_slots()),
        enemy_def=enemy_def, enemy_stack=enemy_stack,
        frontline=max(1, frontline), coast=coast,
        air_pressure=air_pressure, air_enemy_def=air_enemy_def, air_enemy_stack=air_enemy_stack,
        budget=ai_unit_eval.spending_budget(econ, data, unit_prices),
        training=queries.get_unit_training(data.get("research", {}), context=context),
        air_volley=ai_unit_eval.air_return_fire(world, ai_country, unit_library))

    all_values = ai_unit_eval.evaluate(
        sorted(set(candidates) | {t for t in owned_types if t}), unit_library, unit_ctx)
    roles = {name: value.role for name, value in all_values.items()}
    # How much of its role each unit fills. One per unit, except assault,
    # which counts firepower; see ai_unit_eval._apply_slot_quality.
    weights = {name: value.weight for name, value in all_values.items()}
    buildable_values = ai_unit_eval.purchasable({n: v for n, v in all_values.items() if n in set(candidates)})

    # Sliders no longer have a tank quota to save up for; they key off the
    # same upkeep ratios they always did.
    _update_conscription_slider(data, state)
    _update_fuel_conversion_slider(data, state)

    _disband_worst_unit_if_deficit(context, data, my_provs, ai_country,
                                   state["disband_deficits"], unit_library, all_values)

    if economy_pass.prioritize_naval_repairs and not state["at_war"]:
        ai_unit_maintenance.repair_docked_warships(context, ai_country, world.units_by_owner.get(ai_country, ()))

    # --- Panic Builds & Combat Queue Clearing ---
    force_tally = _panic_build_and_tally_forces(
        context, ai_country, data, my_provs, unit_library, state, roles, weights,
        panic_candidates=buildable_values)

    state.update(force_tally)
    state["econ"] = econ
    state["unit_values"] = buildable_values
    state["unit_context"] = unit_ctx
    state["role_targets"] = ai_unit_eval.role_targets(
        unit_ctx,
        naval_need=naval_need(force_tally["land_border_count"],
                               force_tally["sea_border_count"]),
        values=buildable_values,
        owned_pain=sum(all_values[name].pain * count for name, count in force_tally["type_counts"].items()
                       if name in all_values and not all_values[name].naval))

    # Allow the AI to purchase multiple units per turn until its budget maxes out
    recruitment_reserve = _run_purchase_loop(context, ai_country, data, my_provs, unit_library, state)

    # Count after panic orders can cancel construction. Use all owned
    # provinces for pricing, including those excluded as build sites.
    factory_count = queries.count_factories(world.provs_by_owner.get(ai_country, ()))
    _apply_construction_logic(context, ai_country, data, my_provs, building_library, state,
                              recruitment_reserve=recruitment_reserve, factory_count=factory_count,
                              modifier_cache=economy_pass.modifier_cache)

    # Past the upkeep targets only now, so a bigger army does not stop construction.
    if state.get("upkeep_limited") and recruitment_reserve is None:
        recruitment_reserve = _run_purchase_loop(context, ai_country, data, my_provs, unit_library, state,
                                                 surplus=True)

    # After the purchases, so it can see what was actually ordered.
    _disband_peacetime_militia(ai_country, my_provs, state["at_war"],
                               protected=tactical_player_unit(context), context=context)

    _apply_coring_priority(context, ai_country, data, my_provs, unit_library, state,
                           recruitment_reserve=recruitment_reserve)
