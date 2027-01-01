"""The help that the AI gives to countries outside its faction: attachés, volunteers and guarantees.

military_attaches, volunteers and guarantees own what is legal. This module
owns what the AI wants: whom to help, which units go, and when the help ends.
"""

from statistics import median

import data.constants as c
from data import queries
from map_logic.ai import ai_candidates, ai_movement_paths, ai_tuning, ai_world
from map_logic.diplomacy import guarantees, military_attaches, volunteers, war_calls, war_score
from map_logic.diplomacy.action_definitions import turned_off_reason


# ============================================================================ #
#                              FRIENDS AND RIVALS                              #
# ============================================================================ #

def is_rival(world, nation, other):
    """Whether `nation` wants to see `other` weakened: a land dispute, bad relations, or a stronger country that could attack it."""
    return bool(world.claim_pressure[(nation, other)] or world.claim_pressure[(other, nation)]
                or world.relation(nation, other) <= ai_tuning.AI_THREAT_BAD_RELATION
                or (other in world.neighbors[nation] and world.may_attack(other, nation)
                    and world.perceived_power_ratio(nation, other)[1] < 1.0))


def _turned_against_us(world, ai_name, country):
    """Whether a country lost our help: it claims our land, or relations with it are bad.

    This is narrower than is_rival. A host of our volunteers often takes land
    that we want from our common enemy, and that is no reason to leave its war.
    """
    return bool(world.claim_pressure[(ai_name, country)] or world.relation(ai_name, country) <= ai_tuning.AI_THREAT_BAD_RELATION)


# ============================================================================ #
#                                  ATTACHÉS                                    #
# ============================================================================ #

def offer_attache(bag, ai_name, my_enemies, active_nations, world):
    """Asks one country that fights an enemy of ours to let us see what it sees.

    A country whose view we already share has nothing to add. Neither has one
    on the side of a host that an attaché is at, or on the way to. A host
    against an enemy next door comes first, then one against the strongest enemy.
    """
    nation_data = world.nation_data
    if not queries.fog_of_war_enabled(world.scenario_settings) or turned_off_reason(military_attaches.ACTION, world.scenario_settings):
        return
    pending = nation_data[ai_name].get("pending_diplomacy", {})
    observed = set(military_attaches.hosts_for(ai_name, nation_data))
    observed.update(target for target, request in pending.items()
                    if isinstance(request, dict) and request.get("action") == military_attaches.ACTION)
    shared = set(queries.get_all_friendly_nations(ai_name, nation_data))
    for host in observed:
        shared.update(queries.get_all_friendly_nations(host, nation_data))

    best = None
    for enemy in sorted(set(my_enemies) & active_nations):
        value = (enemy in world.neighbors[ai_name], world.perceived_military(ai_name, enemy))
        for host in sorted(set(queries.get_enemies(enemy, nation_data)) & active_nations - shared - {ai_name}):
            if (best is None or value > best[0]) and _would_welcome(ai_name, host, military_attaches, nation_data):
                best = value, host, enemy
    if best is not None:
        _value, host, enemy = best
        bag.add(ai_candidates.make(military_attaches.ACTION, host, ai_tuning.AI_SCORE_MILITARY_ATTACHE,
                                   f"we both fight {enemy}, and an attaché would show us that front"))


def _would_welcome(ai_name, host, support, nation_data):
    """Whether `host` has no reason to refuse this kind of support and has not refused it lately."""
    return (ai_candidates.not_on_cooldown(nation_data, ai_name, host, support.ACTION)
            and support.ai_can_accept(ai_name, host, nation_data)[0])


# ============================================================================ #
#                                 VOLUNTEERS                                   #
# ============================================================================ #

def manage_volunteers(bag, context, ai_name, active_nations, world):
    """Recalls volunteers from a host that turned against us, and offers some to one country at war.

    Volunteers bring their donor nothing directly, so the reason to send them
    is an enemy of the host that is the donor's rival too.
    """
    nation_data = world.nation_data
    data = nation_data[ai_name]
    if data.get("master") and data.get("puppet_type") == c.PUPPET_TYPE_INTEGRATED:
        return
    missions = volunteers.missions(nation_data, ai_name)
    hosts = [host for host in sorted(active_nations - missions.keys() - {ai_name})
             if queries.get_enemies(host, nation_data) and _may_offer(context, ai_name, host, nation_data)]
    if not missions and not hosts:
        return

    for host, mission in sorted(missions.items()):
        if mission.get("state") in (volunteers.OUTBOUND, volunteers.DEPLOYED) and _turned_against_us(world, ai_name, host):
            bag.add(ai_candidates.make(volunteers.RECALL_ACTION, host, ai_tuning.AI_SCORE_RECALL_VOLUNTEERS,
                                       "we no longer wish to help them"))
    if any(border.threatened() for border in world.quiet_borders(ai_name)):
        return

    options = []
    for host in hosts:
        friendship = world.relation(ai_name, host)
        if friendship < 0 or is_rival(world, ai_name, host):
            continue
        for enemy in sorted(set(queries.get_enemies(host, nation_data)) & active_nations):
            if world.relation(ai_name, enemy) < friendship and is_rival(world, ai_name, enemy):
                options.append((world.relation(ai_name, enemy), -friendship, host, enemy))
    if not options or volunteers.total_divisions(context, ai_name) < ai_tuning.AI_VOLUNTEER_MIN_DIVISIONS or not volunteers.remaining_capacity(context, ai_name):
        return
    for _hostility, _friendship, host, enemy in sorted(options):
        # Help changes nothing in a war that is as good as decided.
        standing = war_score.between(context, host, enemy, world, viewer=ai_name)["mine"]
        if ai_tuning.AI_VOLUNTEER_MIN_WAR_SCORE <= standing <= ai_tuning.AI_VOLUNTEER_MAX_WAR_SCORE and rank_volunteers(context, ai_name, host)[0]:
            bag.add(ai_candidates.make(volunteers.ACTION, host, ai_tuning.AI_SCORE_VOLUNTEERS,
                                       f"they fight {enemy}, and our volunteers would help to weaken it"))
            return


def _may_offer(context, ai_name, host, nation_data):
    """Whether the rules allow an offer that `host` has no reason to refuse, and none failed or was recalled lately."""
    return (volunteers.can_offer(context, ai_name, host)[0]
            and ai_candidates.not_on_cooldown(nation_data, ai_name, host, volunteers.RECALL_ACTION)
            and _would_welcome(ai_name, host, volunteers, nation_data))


def rank_volunteers(context, donor, host):
    """([(province, unit)] fit to send, [the others]), each with the best volunteers first.

    Fit units are healthy, are not much weaker than the donor's usual unit,
    have no order but to move, and guard no border with a country that could
    attack. The fastest go first, then the strongest. Without fuel a vehicle
    slows down, so its speed counts as that when the host is short of fuel.
    """
    world = ai_world.for_screen(context)
    library = queries.get_unit_library(context)
    guarded = {tile for border in world.quiet_borders(donor) for tile in border.tiles}
    host_lacks_fuel = ai_candidates.resource_surplus(world, host, "fuel") < 0
    units = volunteers.available_units(context, donor)
    usual = median(queries.calculate_unit_strength(unit) for _, unit in units) if units else 0

    def fit(province, unit):
        return (queries.unit_health_fraction(unit) >= ai_tuning.AI_REPAIR_ON_SITE_FRACTION
                and queries.calculate_unit_strength(unit) >= usual * ai_tuning.AI_VOLUNTEER_STRENGTH_SHARE
                and not queries.is_in_transport(unit) and ai_movement_paths.holds_land(context, unit)
                and (unit.get("order") or {}).get("type", "MOVE") == "MOVE"
                and province["id"] not in guarded)

    def order(entry):
        _province, unit = entry
        speed = unit.get("speed", c.DEFAULT_UNIT_SPD)
        if host_lacks_fuel and library.get(unit.get("type"), {}).get("cost_fuel", 0) > 0:
            speed = queries.fuel_movement_speed(speed, 0)
        return -speed, -queries.calculate_unit_strength(unit)

    ranked = sorted(units, key=order)
    chosen = [entry for entry in ranked if fit(*entry)]
    kept = {id(unit) for _, unit in chosen}
    return chosen, [entry for entry in ranked if id(entry[1]) not in kept]


def going_to_war(pending, candidates):
    """Whether these choices, or the country's open requests, start a war of its own.

    Such a country has no divisions or protection to spare: a war ends any volunteer offer.
    """
    actions = {request.get("action") for request in pending.values() if isinstance(request, dict)}
    return not actions.union(candidate.action for candidate in candidates).isdisjoint(("WAR_DECLARATION", war_calls.JOIN_WARS))


def reserve_volunteers(context, ai_name, host):
    """Takes the chosen units off the map for an offer that goes out now. Returns its details, or None without one.

    Called when the country's choices are carried out, so an offer that its
    leader passes over costs nothing. Units can also get new orders until then.
    """
    chosen = rank_volunteers(context, ai_name, host)[0][:volunteers.remaining_capacity(context, ai_name)]
    return volunteers.create_offer(context, ai_name, host, chosen)[0]


# ============================================================================ #
#                                 GUARANTEES                                   #
# ============================================================================ #

def manage_guarantees(bag, context, ai_name, active_nations, world):
    """Ends promises to countries that turned against us, and offers protection to one friend that a rival may attack.

    A promise never ends because the danger grew: that is what it is for.
    """
    nation_data = world.nation_data
    protected = guarantees.guaranteed_targets(ai_name, nation_data)
    for friend in protected:
        if _turned_against_us(world, ai_name, friend):
            bag.add(ai_candidates.make(guarantees.REVOKE_ACTION, friend, ai_tuning.AI_SCORE_REVOKE_GUARANTEE,
                                       "we no longer wish to protect them"))
    # A puppet that enters a war takes its master with it, so the promise is not its own to make.
    if (len(protected) >= ai_tuning.AI_MAX_GUARANTEES or nation_data[ai_name].get("master")
            or queries.get_enemies(ai_name, nation_data) or turned_off_reason(guarantees.ACTION, world.scenario_settings)):
        return

    options = []
    for friend in sorted(active_nations - set(protected) - {ai_name}):
        friendship = world.relation(ai_name, friend)
        if (friendship < 0 or nation_data[friend].get("master") or not guarantees.is_eligible(ai_name, friend, nation_data)[0]
                or not ai_candidates.not_on_cooldown(nation_data, ai_name, friend, guarantees.REVOKE_ACTION) or is_rival(world, ai_name, friend)):
            continue
        rivals = _rivals_to_deter(context, ai_name, friend, active_nations, world)
        if rivals:
            hostility, rival = min((world.relation(ai_name, rival), rival) for rival in rivals)
            options.append((hostility, -friendship, friend, rival))
    for _hostility, _friendship, friend, rival in sorted(options):
        if bag.add(ai_candidates.make(guarantees.ACTION, friend, ai_tuning.AI_SCORE_GUARANTEE,
                                      f"{rival} claims their land, and our promise may keep it from attacking")):
            return


def _rivals_to_deter(context, ai_name, friend, active_nations, world):
    """Our rivals among the countries that may attack `friend` and would beat it. Empty when our promise would be unwise.

    The promise holds against every attacker, so each of these countries must
    be one that we can reach, that the promise can stop, and that we like less
    than `friend`. Countries that already protect `friend` count on its side.
    """
    nation_data = world.nation_data

    def side(*countries):
        return set().union(*(queries.get_all_friendly_nations(country, nation_data) for country in countries))

    defenders = side(friend, *guarantees.guarantors_of(friend, nation_data))
    rivals = []
    for threat in sorted(active_nations - defenders):
        if not (world.claim_pressure[(friend, threat)] and friend in world.war_targets(threat) and world.may_attack(threat, friend)):
            continue
        attackers = side(threat)
        if war_score.strength_share(context, defenders, attackers, world, ai_name) >= 0.5:
            continue
        if (ai_name in attackers or world.relation(ai_name, threat) >= world.relation(ai_name, friend) or not world.reachable(ai_name, threat)
                or war_score.strength_share(context, defenders | side(ai_name), attackers, world, ai_name) < 0.5):
            return []
        if is_rival(world, ai_name, threat):
            rivals.append(threat)
    return rivals
