"""Plan aircraft missions and their support for the strategic order pass."""

from collections import defaultdict, deque
from math import ceil, inf

import data.constants as c
from data import queries
from data.state_access import world_for
from map_logic.actions import unit_actions
from map_logic.ai import ai_supply, ai_tuning, ai_unit_eval, ai_world
from map_logic.system32 import combat_rules
from map_logic.territory import ownership


def factory_objectives(context, country, visible, provinces_by_owner):
    """Visible completed factories, scored by lost and gained industrial output."""
    countries = world_for(context).nation_data
    own = queries.ProvinceProduction(countries, context)
    foreign = (queries.ProvinceProduction({name: {"at_war_with": queries.get_enemies(name, countries)} for name in countries}, context)
               if visible is not None else own)
    scores = {}
    for enemy in queries.get_enemies(country, countries):
        for province in provinces_by_owner.get(enemy, ()):
            tile = province["id"]
            if ((visible is not None and tile not in visible) or queries.is_water_province(province)
                    or not queries.has_basic_factory(province)):
                continue
            buildings = [name for name in province.get("buildings", ()) if own.library.get(name, {}).get("group") == "industry"]
            factory = dict(province, buildings=buildings, building_queue=())
            if visible is not None:
                factory["units"] = queries.filter_visible_units(province.get("units", ()), country, province, countries)
            recipient = ownership.conquest_owner(context, province, queries.get_faction_core_transfer_target(country, province, countries))
            loss = foreign.building_output(factory)
            producer = own if recipient == country else foreign
            gain = producer.building_output(dict(factory, owner=recipient, units=()))
            value = sum((loss[key] + gain[key]) * price for key, price in c.DEAL_VALUE_RESOURCE_PRICES.items())
            if value > 0:
                scores[tile] = (value, recipient)
    return scores


def legal_air_candidates(context, unit, base, *, range_cache=None, missions=None):
    """Enumerate canonical orders, optionally by mission and candidate province IDs."""
    world_state = world_for(context)
    candidates = []
    if not queries.air_unit_can_launch(context, unit, base):
        return candidates
    if missions is None:
        # The rule-based AI does not build transports, so it does not plan supply drops.
        missions = dict.fromkeys(kind for kind in ("AIR_PATROL", *queries.AIR_TARGET_MISSION_TYPES.values()) if kind != "SUPPLY_DROP")
    if "AIR_PATROL" in missions and queries.air_unit_can_patrol(unit, context=context):
        candidates.append(queries.canonical_air_order(context, unit, base,
            {"type": "AIR_PATROL", "priority": queries.AIR_DEFAULT_PRIORITY}))
    for kind, candidate_ids in missions.items():
        if kind == "AIR_PATROL":
            continue
        for target_id in sorted(queries.get_air_targets(context, unit, base, kind, cache=range_cache,
                                                        candidate_ids=candidate_ids)):
            target = world_state.id_to_province[target_id]
            if kind == "AIR_ATTACK" and not queries.air_target_is_hostile(
                    unit, target, world_state.nation_data, visible_only=True):
                continue
            if kind == "AIR_REPOSITION" and not queries.air_unit_can_land(unit, target, world_state.nation_data):
                continue
            if kind == "AIR_DROP" and not queries.air_drop_target_is_legal(unit, target, world_state.nation_data):
                continue
            # The launch, range and target checks above are those of canonical_air_order,
            # which checks the chosen order again when it is applied.
            candidates.append({"type": kind, "base_id": base["id"], "target_id": target_id})
    return candidates


def _air_base_arrivals(context, country, visible, turns):
    """{tile: the first turn, up to `turns`, in which a visible hostile ground unit could enter it}.

    Do not read enemy orders, except those Predictive AI reveals: such a unit
    enters only the tiles of its known order this turn, and may go anywhere it
    can reach from there afterwards. Aircraft die when hostile troops arrive,
    even when friendly defenders survive. Reach is therefore sufficient
    warning, and a garrison on the way does not stop it.
    """
    world_state = world_for(context)
    known = ai_world.for_screen(context).predicted_order_index(country)
    arrivals = {}
    searched = set()

    def arrive(tile, turn):
        arrivals[tile] = min(turn, arrivals.get(tile, turn))

    for province in world_state.map_data.values():
        if visible is not None and province["id"] not in visible:
            continue
        for unit in queries.filter_visible_units(province.get("units", []), country,
                                                 province, world_state.nation_data):
            if (unit.get("health", 0) <= 0 or queries.is_air_unit(unit, context=context)
                    or not queries.are_at_war(country, queries.get_unit_combat_owner(unit), world_state.nation_data)):
                continue
            start = province["id"]
            turns_used = 0
            if id(unit) in known:
                for tile in known[id(unit)].steps:
                    arrive(tile, 1)
                if turns == 1:
                    continue
                start = known[id(unit)].end
                turns_used = 1
            speed = queries.unit_movement_speed(unit)
            # Units that move alike from one tile share a search.
            search = (start, turns_used, speed, unit["type"], queries.get_unit_combat_owner(unit),
                      queries.unit_is_air_drop_recovering(unit))
            if search in searched:
                continue
            searched.add(search)
            can_step = queries.unit_move_step_check(unit, world_state.nation_data, context=context)
            reached = {start}
            frontier = [start]
            arrive(start, turns_used + 1)
            for step in range(speed * (turns - turns_used)):
                next_frontier = []
                for tile in frontier:
                    current = world_state.id_to_province[tile]
                    for target_id in current.get("neighbors", []):
                        if target_id in reached:
                            continue
                        if can_step(current, world_state.id_to_province.get(target_id)):
                            reached.add(target_id)
                            next_frontier.append(target_id)
                            arrive(target_id, turns_used + 1 + step // speed)
                frontier = next_frontier
                if not frontier:
                    break
    return arrivals


def _air_base_threats(context, country, visible):
    """The tiles a visible hostile ground unit could enter this turn."""
    return set(_air_base_arrivals(context, country, visible, 1))


def _projected_air_damage(context, wings, opponents, *, air_combat=False, target=None):
    """{id(unit): damage} from an air battle, or from a strike on `target`, by the shared combat rules."""
    world_state = world_for(context)
    sides = [wings + opponents] if air_combat else [wings, opponents]
    battle = combat_rules.build_battle(sides, world_state.nation_data,
        air_combat=air_combat, convert_aircraft=False,
        air_mission_sides=None if air_combat else {0},
        terrain=target.get("terrain") if target else None,
        tiles=(target,) * len(sides) if target else ())
    opponent_ids = {id(unit) for unit in opponents}

    def fort_bonus(unit):
        return (queries.get_fort_defense_bonus(target, unit, world_state.nation_data, combat_active=True)
                if target and id(unit) in opponent_ids else 0)
    return combat_rules.projected_incoming_damage(battle, world_state.nation_data, fort_bonus)


def _air_exchange_value(context, wings, opponents, *, air_combat=False, target=None):
    """Compare projected equipment losses through the shared combat rules."""
    world_state = world_for(context)
    if not wings:
        return 0.0
    damage = _projected_air_damage(context, wings, opponents, air_combat=air_combat, target=target)
    prices = dict.fromkeys(ai_unit_eval.RESOURCES, 1.0)

    def losses(units):
        return sum(min(unit.get("health", 0), damage.get(id(unit), 0))
                   / max(1, unit.get("max_health", c.DEFAULT_UNIT_HP))
                   * ai_unit_eval.unit_pain(queries.air_unit_stats(unit, context=context), prices) for unit in units)
    value = losses(opponents) - losses(wings)
    if target:
        hits = sum(queries.air_unit_can_damage_forts(unit, context=context) and queries.are_at_war(
            queries.get_unit_combat_owner(unit), target.get("owner"), world_state.nation_data) for unit in wings)
        fort = queries.strongest_fort(target)
        library = queries.get_building_library(context)
        for _hit in range(hits):
            if fort is None:
                break
            stats = queries.get_building_cost(fort, target.get("owner"), world_state.map_data, library, world_state.nation_data)
            fort = queries.fort_after_damage(fort)
            value += sum(stats.get(f"cost_{resource}", 0) for resource in ai_unit_eval.RESOURCES)
    return value


def _after_interception(context, wings, threats):
    """Copies of `threats` with the damage `wings` would deal them when intercepting."""
    world_state = world_for(context)
    if not wings:
        return list(threats)
    battle = combat_rules.build_battle([list(wings) + list(threats)], world_state.nation_data,
                                       air_combat=True, convert_aircraft=False)
    damage = combat_rules.projected_incoming_damage(battle, world_state.nation_data)
    survivors = []
    for unit in threats:
        health = unit.get("health", 0) - damage.get(id(unit), 0)
        if health > 0:
            survivors.append(dict(unit, health=health))
    return survivors


def health_after_strikes(context, country, units_info):
    """{id(unit): health}: visible hostile units our ordered strikes hit, at the health we expect afterward.

    Aircraft strike before anything on the ground moves or fights, so the ground
    planner can count on the damage. Visible enemy interceptors in range are
    taken to meet the strike first. A unit that should die keeps one health:
    the forecast can be wrong, so its tile never reads as empty.
    """
    strikes = defaultdict(list)
    for unit, _base in units_info:
        order = unit.get("order") or {}
        if order.get("type") == "AIR_ATTACK":
            strikes[order["target_id"]].append(unit)
    if not strikes:
        return {}
    world_state = world_for(context)
    world = ai_world.for_screen(context)
    visible = world.visible_provinces(country)
    interceptors = defaultdict(list)
    range_cache = {}
    for base in world_state.map_data.values():
        if visible is not None and base["id"] not in visible:
            continue
        for unit in world.visible_hostile_units(country, base):
            if (queries.air_unit_can_patrol(unit, context=context)
                    and queries.unit_target_damage_multiplier(unit, unit, air_to_air=True, context=context) > 1):
                for tile in queries.get_air_targets(context, unit, base, "AIR_PATROL", cache=range_cache,
                                                    candidate_ids=strikes.keys()):
                    interceptors[tile].append(unit)
    health = {}
    for tile, wings in strikes.items():
        target = world_state.id_to_province[tile]
        wings = _after_interception(context, interceptors[tile], wings)
        hostiles = world.visible_hostile_units(country, target)
        if wings and hostiles:
            damage = _projected_air_damage(context, wings, hostiles, target=target)
            health.update((id(unit), max(1, unit["health"] - damage[id(unit)]))
                          for unit in hostiles if damage.get(id(unit), 0) > 0)
    return health


def _patrol_protection_value(context, country, wings, threats, tile, unopposed_strikes):
    """What a patrol over `tile` is worth: the air battle plus the strike it blunts.

    Interception happens before a strike, and only the surviving attackers
    strike. So a patrol earns the
    equipment it trades in the air *and* the damage the enemy would otherwise
    have done to the garrison and forts below -- valued as the enemy's own
    strike, unopposed, minus the same strike flown by the survivors. Valuing
    the air battle alone is why AI aircraft almost never chose to defend.

    `unopposed_strikes` keeps the enemy's unopposed strike on each tile while
    one country plans its patrols, because every possible patrol faces the same one.
    """
    world_state = world_for(context)
    if not wings:
        return 0.0
    friendly = queries.get_all_friendly_countries(country, world_state.nation_data)
    garrison = [unit for unit in tile.get("units", ())
                if unit.get("health", 0) > 0
                and queries.get_unit_combat_owner(unit) in friendly]
    value = _air_exchange_value(context, wings, threats, air_combat=True)
    if garrison or tile.get("owner") == country:
        if tile["id"] not in unopposed_strikes:
            unopposed_strikes[tile["id"]] = _air_exchange_value(context, threats, garrison, target=tile)
        blunted = _air_exchange_value(context, _after_interception(context, wings, threats),
                                      garrison, target=tile)
        value += max(0.0, unopposed_strikes[tile["id"]] - blunted)
    return value


def _is_repair_base(context, country, province):
    """Whether an aircraft of `country` can repair on this tile."""
    return province.get("owner") == country and not unit_actions.repair_site_error(context, country, province)


def _best_air_base(context, country, unit, bases, toward, arrivals, targets, range_cache):
    """The best of `bases` for a reusable aircraft; evacuation, repair flights and forward moves share it.

    A flight costs the turn's mission, so a base must stay useful for several
    turns. Each test below narrows the bases that passed the ones before it,
    and a test that no base passes is skipped: no visible enemy could arrive
    soon (`arrivals`), a factory for a damaged aircraft, a target in strike
    range, no arrival for longer, then our own land. Ties go to the base
    nearest `toward`, then to the lowest id.
    """
    def safe_for(turns):
        return lambda province: arrivals.get(province["id"], inf) > turns

    tests = [safe_for(ai_tuning.AI_AIR_BASE_SAFE_TURNS)]
    if queries.unit_health_fraction(unit) < ai_tuning.AI_REPAIR_ON_SITE_FRACTION:
        tests.append(lambda province: _is_repair_base(context, country, province))
    if targets and queries.air_unit_can_strike(unit, context=context):
        tests.append(lambda province: queries.get_air_targets(
            context, unit, province, "AIR_ATTACK", cache=range_cache, candidate_ids=targets))
    tests.append(safe_for(ai_tuning.AI_AIR_BASE_LASTING_TURNS))
    tests.append(lambda province: province.get("owner") == country)
    for test in tests:
        bases = [province for province in bases if test(province)] or bases
    return min(bases, key=lambda province: (
        queries.air_distance_squared(context, province, toward["id"]), province["id"]))


def _aircraft_repair_order(context, country, unit, base, threatened, candidates, best_base):
    """A repair, or a flight to a safe factory base, for a wounded aircraft.

    The same rule the ground units follow: a unit below
    AI_REPAIR_ON_SITE_FRACTION standing on its own factory repairs. An aircraft
    elsewhere flies to a factory base of ours that no visible enemy can reach
    this turn, chosen by `best_base` (_best_air_base) so that it is still safe
    when the repair starts. Returns the order, or None to fly missions instead.
    """
    world_state = world_for(context)
    if queries.unit_health_fraction(unit) >= ai_tuning.AI_REPAIR_ON_SITE_FRACTION:
        return None
    if base["id"] not in threatened and _is_repair_base(context, country, base):
        repair = {"type": "REPAIR"}
        result = unit_actions.prepare_action(context, country, base, unit, repair)
        return repair if queries.can_afford(world_state.nation_data[country], result.cost) else None
    factories = {order["target_id"]: order for order in candidates
                 if order["type"] == "AIR_REPOSITION" and order["target_id"] not in threatened
                 and _is_repair_base(context, country, world_state.id_to_province[order["target_id"]])}
    if not factories:
        return None
    destination = best_base(unit, [world_state.id_to_province[tile] for tile in factories], base)
    return factories[destination["id"]]


def _shortest_move_path(context, unit, base, destinations):
    """The shortest legal route to any of these provinces, or None. Ties go to the lowest id."""
    world_state = world_for(context)
    paths = queries.find_unit_move_paths_to_destinations(
        unit, base, [p["id"] for p in destinations], world_state.id_to_province, world_state.nation_data, context=context)
    return min((path for path in paths.values() if path), key=lambda path: (len(path), path[-1]), default=None)


class _AirOrders:
    """The state and the steps of assign_air_orders for one country."""

    def __init__(self, context, country, units_info, all_units_info, factories, known_supply, actual_supply):
        self.context = context
        self.country = country
        self.world_state = world_for(context)
        self.units_info = units_info
        self.all_units_info = all_units_info
        self.factories = factories
        self.known_supply = known_supply
        self.actual_supply = actual_supply
        self.pool = []  # (unit, base, candidates) free for a mission
        self.world = ai_world.for_screen(context)
        # The turn's cached fog view. None when fog is off, where every use below
        # already skips its fog filter.
        self.visible = self.world.visible_provinces(country)
        self.enemies = [province for province in self.world_state.map_data.values()
                   if (self.visible is None or province["id"] in self.visible)
                   and queries.air_target_is_hostile({"owner": country}, province,
                       self.world_state.nation_data, visible_only=True)]
        self.threatened = _air_base_threats(context, country, self.visible)
        self.arrivals = None  # Searched only when an aircraft looks for a new base.
        self.logistics = None
        self.cargo_changed = False
        self.unit_library = queries.get_unit_library(context)
        self.tech_tree = queries.get_tech_tree(context)
        self.range_cache = {}
        self.patrol_threats = self.world.air_threats(country, allies=True)
        self.patrol_cover = {}
        self.strike_cover = {}
        # Land our ground units hold, fight on or can attack: a strike there helps them.
        self.supported = {tile for unit, base in all_units_info
                     if not queries.is_air_unit(unit, context=context) and not queries.is_water_province(base)
                     for tile in (base["id"], *base.get("neighbors", ()))}
        self.protection_scores = {}
        self.unopposed_strikes = {}
        self.strike_scores = {}
        for unit, base in units_info:
            if not queries.is_tactical_player_unit(context, unit):
                continue
            order = unit.get("order") or {}
            if order.get("type") == "AIR_PATROL":
                for target_id in queries.get_air_targets(context, unit, base, "AIR_PATROL", cache=self.range_cache):
                    self.patrol_cover.setdefault(target_id, []).append(unit)
            elif order.get("type") == "AIR_ATTACK":
                self.strike_cover.setdefault(order["target_id"], []).append(unit)

        self.enemy_ids = frozenset(province["id"] for province in self.enemies)
        self.home_ids = frozenset(province["id"] for province in self.world_state.map_data.values() if province.get("owner") == country)
        self.target_values = {province["id"]: sum(queries.calculate_unit_strength(unit) for unit in
                       queries.filter_visible_units(province.get("units", []), country,
                                                    province, self.world_state.nation_data)
                       if queries.are_at_war(country, queries.get_unit_combat_owner(unit), self.world_state.nation_data))
                       for province in self.enemies}

    def best_base(self, unit, bases, toward):
        if self.arrivals is None:
            self.arrivals = _air_base_arrivals(self.context, self.country, self.visible, ai_tuning.AI_AIR_BASE_LASTING_TURNS)
        return _best_air_base(self.context, self.country, unit, bases, toward, self.arrivals, self.enemy_ids, self.range_cache)

    def value(self, province):
        return self.target_values[province["id"]]

    def wing_key(self, wings):
        return tuple(sorted((wing["type"], combat_rules.single_attacker_signature(wing))
                            for wing in wings))

    def strike_value(self, wings, target_id):
        """Projected exchange of `wings` plus committed cover against a target."""
        target = self.world_state.id_to_province[target_id]
        wings = self.strike_cover.get(target_id, []) + list(wings)
        key = (self.wing_key(wings), target_id)
        if key not in self.strike_scores:
            opponents = self.world.visible_hostile_units(self.country, target)
            self.strike_scores[key] = _air_exchange_value(self.context, wings, opponents, target=target)
        return self.strike_scores[key]

    def protection(self, wings, target_id):
        key = (self.wing_key(wings), target_id)
        if key not in self.protection_scores:
            self.protection_scores[key] = _patrol_protection_value(
                self.context, self.country, wings, self.patrol_threats[target_id],
                self.world_state.id_to_province[target_id], self.unopposed_strikes)
        return self.protection_scores[key]

    def strength(self, unit):
        return (unit.get("attack", 0)
                * combat_rules.effective_damage_multiplier(unit, self.world_state.nation_data))

    def interception_bonus(self, unit):
        """How much harder this aircraft hits other aircraft than the ground; above 0 it is an interceptor."""
        return queries.unit_target_damage_multiplier(unit, unit, air_to_air=True, context=self.context) - 1

    # --- 1. Housekeeping ----------------------------------------------------
    def prepare_aircraft(self):
        # Plan stronger interceptors first. Unit names do not define the preference.
        self.units_info.sort(key=lambda item: item[0].get("attack", 0)
                        * combat_rules.effective_damage_multiplier(item[0], self.world_state.nation_data)
                        * max(0, self.interception_bonus(item[0])), reverse=True)
        for unit, base in self.units_info:
            if queries.is_tactical_player_unit(self.context, unit):
                continue
            if queries.is_air_transport(unit, context=self.context):
                self._unpack_or_cross(unit, base)
            else:
                self._prepare(unit, base)
        self.reaches = {id(unit): {order["target_id"]: order for order in candidates if order["type"] == "AIR_ATTACK"}
                        for unit, _base, candidates in self.pool}

    def _unpack_or_cross(self, unit, base):
        """Move a transported aircraft toward a launch tile, or unpack it."""
        if queries.is_country_in_combat_here(self.country, base, self.world_state.nation_data):
            return
        original = {"type": unit["original_type"]}
        radius = queries.air_order_radius(original, "AIR_ATTACK", context=self.context)
        target = max(self.enemies, key=lambda p: (self.value(p), -p["id"])) if self.enemies else None
        path = None
        if target and queries.air_unit_can_move_on_ground(original, context=self.context):
            # The same tiles a missile on land heads for, so a crossing ends where it was meant to.
            launch = self.world.launch_distances(self.country, original["type"])
            if launch.get(base["id"]) != 0:
                path = _shortest_move_path(self.context, unit, base, [
                    p for p in self.world.provs_by_owner[self.country] if launch.get(p["id"]) == 0])
        elif target and queries.air_distance_squared(self.context, base, target["id"]) > radius * radius:
            destinations = [p for p in self.world_state.map_data.values()
                if p.get("owner") == self.country and not queries.is_water_province(p)
                and queries.air_distance_squared(self.context, p, target["id"]) <= radius * radius]
            path = _shortest_move_path(self.context, unit, base, destinations)
        unit_actions.apply_action(self.context, self.country, base, unit, {"type": "MOVE", "path": path} if path else
            {"type": "MOVE", "path": []} if queries.is_water_province(base) else
            queries.air_conversion_order(unit, context=self.context), authority="ai")

    def _prepare(self, unit, base):
        """Evacuate, carry cargo, repair or upgrade one aircraft. Any other aircraft joins the pool."""
        if (not queries.is_air_unit(unit, context=self.context) or queries.is_water_province(base)
                or queries.is_country_in_combat_here(self.country, base, self.world_state.nation_data)):
            return
        can_transport = queries.air_unit_can_transport(unit, context=self.context)
        # Only evacuation and ferry flights consider landing outside this country.
        landing_ids = None if base["id"] in self.threatened or can_transport else self.home_ids
        repositions = legal_air_candidates(self.context, unit, base, range_cache=self.range_cache,
                                           missions={"AIR_REPOSITION": landing_ids})
        safe_repositions = [order for order in repositions
                            if order["target_id"] != base["id"] and order["target_id"] not in self.threatened]
        if base["id"] in self.threatened and safe_repositions:
            landings = {order["target_id"]: order for order in safe_repositions}
            destination = self.best_base(unit, [self.world_state.id_to_province[tile] for tile in landings], base)
            unit_actions.apply_action(self.context, self.country, base, unit, landings[destination["id"]], authority="ai")
            return
        if can_transport:
            if self.logistics is None:
                self.logistics = self._transport_logistics()
            if _assign_air_transport(self.context, self.country, unit, base, safe_repositions, self.all_units_info, self.logistics):
                self.cargo_changed = True
            return
        repair = _aircraft_repair_order(self.context, self.country, unit, base, self.threatened, repositions, self.best_base)
        if repair:
            unit_actions.apply_action(self.context, self.country, base, unit, repair, authority="ai")
            return
        # A wounded aircraft is not upgraded: an upgrade keeps the health
        # percentage, so it would spend the turn and still be wounded.
        if (base["id"] not in self.threatened and queries.has_industry(base)
                and queries.unit_health_fraction(unit) >= ai_tuning.AI_REPAIR_ON_SITE_FRACTION):
            target = self.world.upgrade_target(self.country, unit["type"], self.unit_library, self.tech_tree)
            if target:
                unit_actions.apply_action(self.context, self.country, base, unit, {"type": "UPGRADE", "target_type": target}, authority="ai")
                return
        missions = legal_air_candidates(self.context, unit, base, range_cache=self.range_cache,
                                        missions={"AIR_PATROL": None, "AIR_ATTACK": self.enemy_ids})
        self.pool.append((unit, base, missions + repositions))

    def _transport_logistics(self):
        if self.factories is None:
            self.factories = factory_objectives(self.context, self.country, self.visible, self.world.provs_by_owner)
        if self.known_supply is None:
            self.known_supply = queries.SupplySnapshot(self.context, visible_to=self.country, visible_provinces=self.visible)
        transport_ranges = [(base, queries.air_order_radius(plane, "AIR_DROP", context=self.context) ** 2)
                            for plane, base in self.units_info if queries.air_unit_can_transport(plane, context=self.context)]
        reachable_factories = {tile: score for tile, score in self.factories.items()
                               if any(queries.air_distance_squared(self.context, base, tile) <= radius
                                      for base, radius in transport_ranges)}
        return _air_transport_logistics(self.context, self.country, reachable_factories, self.known_supply, self.actual_supply)

    # --- 2. Patrols ---------------------------------------------------------
    def patrol(self):
        """Returns the aircraft that stay free to strike."""
        striking = list(self.pool)
        if not self.patrol_threats:
            return striking
        for unit, base, candidates in self.pool:
            patrol = next((order for order in candidates if order["type"] == "AIR_PATROL"), None)
            if not patrol:
                continue
            coverage = queries.get_air_targets(self.context, unit, base, "AIR_PATROL", cache=self.range_cache)
            gains = (self.protection(self.patrol_cover.get(target_id, []) + [unit], target_id)
                     - self.protection(self.patrol_cover.get(target_id, []), target_id)
                     for target_id in coverage.intersection(self.patrol_threats))
            if self.interception_bonus(unit) > 0:
                # An interceptor guards first, wherever it adds any protection.
                patrols = any(gain > 0 for gain in gains)
            else:
                defense_value = max(gains, default=0.0)
                if defense_value <= 0:
                    continue
                # What this aircraft adds to the full group that could strike each
                # of its targets. A lone plane can be worthless against a target a
                # group would break, so its solo value would undersell the strike.
                attack_value = 0.0
                for target_id in self.reaches[id(unit)]:
                    group = [other for other, _b, _c in striking if target_id in self.reaches[id(other)]]
                    without = [other for other in group if other is not unit]
                    attack_value = max(attack_value, self.strike_value(group, target_id)
                                       - self.strike_value(without, target_id))
                patrols = defense_value > attack_value
            if patrols:
                unit_actions.apply_action(self.context, self.country, base, unit, patrol, authority="ai")
                for target_id in coverage:
                    self.patrol_cover.setdefault(target_id, []).append(unit)
                striking = [entry for entry in striking if entry[0] is not unit]
        return striking

    # --- 3. Grouped strikes -------------------------------------------------
    def best_group(self, target_id, available):
        """The most valuable strongest-first group of `available` for a target."""
        ranked = sorted((entry for entry in available if target_id in self.reaches[id(entry[0])]),
                        key=lambda entry: self.strength(entry[0]), reverse=True)
        base_value = self.strike_value([], target_id)
        best, best_gain = [], 0.0
        for size in range(1, len(ranked) + 1):
            gain = self.strike_value([entry[0] for entry in ranked[:size]], target_id) - base_value
            if gain > best_gain:
                best, best_gain = ranked[:size], gain
        return best, best_gain

    def strike(self, striking):
        """Returns the aircraft that have no worthwhile strike."""
        while striking:
            choices = []
            for target_id in sorted({t for entry in striking for t in self.reaches[id(entry[0])]}):
                group, gain = self.best_group(target_id, striking)
                if group:
                    weight = ai_tuning.AI_STRIKE_SUPPORT_WEIGHT if target_id in self.supported else 1
                    choices.append((gain * weight, gain / len(group), -target_id, target_id, group))
            if not choices:
                break
            _gain, _per_plane, _tie, target_id, group = max(choices, key=lambda choice: choice[:3])
            for unit, base, _candidates in group:
                unit_actions.apply_action(self.context, self.country, base, unit,
                                          self.reaches[id(unit)][target_id], authority="ai")
                self.strike_cover.setdefault(target_id, []).append(unit)
            flown = {id(entry[0]) for entry in group}
            striking = [entry for entry in striking if id(entry[0]) not in flown]
        return striking

    # --- 4. Leftovers: move to a better base, or patrol ---------------------
    def use_leftovers(self, striking):
        for unit, base, candidates in striking:
            # Rebase on friendly land toward a known enemy; no hidden target stacks
            # influence the choice. One-use weapons travel at their land speed.
            if self.enemies:
                target = max(self.enemies, key=lambda p: (self.value(p), -p["id"]))
                radius = queries.air_order_radius(unit, "AIR_ATTACK", context=self.context)
                friendly = [p for p in self.world_state.map_data.values()
                            if not queries.is_water_province(p) and p.get("owner") == self.country
                            and p["id"] != base["id"] and p["id"] not in self.threatened]
                if queries.air_unit_stats(unit, context=self.context).get("air_consumable"):
                    if self.reaches[id(unit)]:
                        destinations = [p for p in friendly if queries.air_distance_squared(
                            self.context, p, target["id"]) <= radius * radius]
                    else:
                        # Out of range of everything: any tile it can strike from will do.
                        launch = self.world.launch_distances(self.country, unit["type"])
                        destinations = [p for p in friendly if launch.get(p["id"]) == 0]
                    path = _shortest_move_path(self.context, unit, base, destinations)
                    relocation = {"type": "MOVE", "path": path} if path else None
                    if relocation is None and base.get("is_coastal", False):
                        transport = dict(unit)
                        queries.load_transport(transport, "Convoy", context=self.context)
                        if any(queries.find_unit_move_path(transport, base, destination["id"],
                                self.world_state.id_to_province, self.world_state.nation_data, context=self.context) for destination in destinations):
                            relocation = queries.canonical_unit_order(self.context, self.country, base, unit,
                                                                     queries.air_conversion_order(unit, context=self.context))
                    if relocation:
                        unit_actions.apply_action(self.context, self.country, base, unit, relocation, authority="ai")
                elif not self.reaches[id(unit)]:
                    # Only an aircraft with nothing in range moves. One that has
                    # targets but no worthwhile strike stays to patrol below. The
                    # current base competes, so no move leaves a better one.
                    landings = {order["target_id"]: order for order in candidates
                                if order["type"] == "AIR_REPOSITION"}
                    destination = self.best_base(unit, [base] + [p for p in friendly if p["id"] in landings], target)
                    if destination is not base:
                        unit_actions.apply_action(self.context, self.country, base, unit, landings[destination["id"]], authority="ai")
                        continue
            if (unit.get("order") or {}).get("type") == "CONVERT":
                continue
            patrol = next((order for order in candidates if order["type"] == "AIR_PATROL"), None)
            if patrol:
                unit_actions.apply_action(self.context, self.country, base, unit, patrol, authority="ai")
                for target_id in queries.get_air_targets(self.context, unit, base, "AIR_PATROL", cache=self.range_cache):
                    self.patrol_cover.setdefault(target_id, []).append(unit)


def assign_air_orders(context, country, units_info, *, factories=None, known_supply=None, actual_supply=None):
    """Reusable aircraft fly; one-use weapons relocate through legal land paths.

    Three passes over the aircraft that are free for a mission:

    1. Housekeeping: leave threatened bases, carry cargo, repair the wounded,
       upgrade the rest at a factory.
    2. Patrols, strongest air-to-air first: an aircraft patrols when the
       protection it adds over a threatened tile (_patrol_protection_value)
       beats what it adds to the strike group it would otherwise join. An
       interceptor patrols whenever it adds any protection.
    3. Strikes, planned target-first in groups: for every reachable target the
       best group of in-range aircraft is found by projected exchange value,
       the best group overall flies, and the rest are planned again. A strike
       that would cost more than it destroys is never flown, so a warship that
       out-trades its attackers is left alone while a convoy is not. Targets
       within reach of our ground units go first (AI_STRIKE_SUPPORT_WEIGHT).

    Aircraft left over move to a better base (_best_air_base), or patrol.
    """
    aircraft = [(unit, base) for unit, base in units_info
                if queries.is_air_unit(unit, context=context) or queries.is_air_transport(unit, context=context)]
    if not aircraft:
        return
    orders = _AirOrders(context, country, aircraft, units_info, factories, known_supply, actual_supply)
    orders.prepare_aircraft()
    orders.use_leftovers(orders.strike(orders.patrol()))
    return orders.cargo_changed


def _safe_raid_targets(context, country, factories, known):
    if not factories:
        return {}
    provinces = known.provinces
    enemies = set(queries.get_enemies(country, known.countries))
    targets = {tile: value for tile, value in factories.items() if not known.occupants.get(tile, set()) & enemies}
    turns = 1 + queries.get_conversion_turns("AIR_DROP_RECOVERY", world_for(context).scenario_settings)
    land = provinces.keys() - known.water

    def threaten(mover, origin, budget, stops=frozenset()):
        reach = queries.operational_paths(context, mover, origin, provinces, budget, stops)
        for target in tuple(targets):
            if target in reach:
                targets.pop(target)
                continue
            # Another enemy may only be able to enter after ownership changes.
            recipient = targets[target][1]
            captured = dict(provinces[target], owner=recipient, _turn_start_owner=recipient)
            if any(near in reach and near not in stops and len(reach[near]) < budget
                   and queries.can_unit_move_step(mover, provinces[near], captured, known.countries, context=context)
                   for near in captured.get("neighbors", ())):
                targets.pop(target)
        return reach

    for tile, units in known.visible_units.items():
        base = provinces[tile]
        for unit in units:
            if not targets:
                return targets
            if queries.get_unit_combat_owner(unit) not in enemies:
                continue
            if queries.is_air_unit(unit, context=context):
                if (queries.air_unit_can_patrol(unit, context=context)
                        and queries.air_unit_can_launch(context, unit, dict(base, units=units))):
                    for target in tuple(targets):
                        if queries.air_target_in_range(context, unit, base, "AIR_PATROL", target):
                            targets.pop(target)
                continue
            # Use a visible division's full movement allowance. Current enemy
            # orders and supply shortfalls cannot be relied on through recovery.
            ground = dict(unit, order=None)
            if unit.get("type", "").startswith("Convoy"):
                queries.revert_transport(ground, context=context)
                if queries.unit_display_domain(ground, context=context) != "LAND":
                    continue
                sailing = queries.unit_movement_speed(unit, supply={})
                if sailing <= 0:
                    continue
                shores = threaten(dict(unit, order=None), base, sailing * turns, land)
                march = queries.unit_movement_speed(ground, supply={})
                for shore in shores.keys() & land:
                    if not targets:
                        break
                    if shores[shore]:
                        # Landing unpacks the division during movement. Allow
                        # the whole landing turn for its march in the forecast.
                        remaining = turns - (len(shores[shore]) - 1) // sailing
                        threaten(ground, provinces[shore], march * remaining)
            elif queries.unit_display_domain(ground, context=context) == "LAND":
                threaten(ground, base, queries.unit_movement_speed(ground, supply={}) * turns)
    return targets


def _air_transport_logistics(context, country, factories, known, actual_supply):
    """Share a country's raid candidates and friendly land routes across its transports."""
    supply = ai_supply.SupplyPlanner(actual_supply if actual_supply is not None else known, known, country)
    provinces = known.provinces
    allies = queries.get_all_friendly_countries(country, known.countries)
    visible = known.visible_provinces
    walkable = {tile: provinces[tile] for tile in known.for_country(country).province_area.keys() - known.water}
    guards = set(supply.critical)
    front = set()
    for tile, province in walkable.items():
        if province["owner"] not in allies:
            continue
        neighbors = [provinces[near] for near in province.get("neighbors", ()) if near in provinces and near not in known.water]
        if any(neighbor["owner"] in known.countries and neighbor["owner"] not in allies for neighbor in neighbors):
            guards.add(tile)
        if not any((visible is None or neighbor["id"] in visible)
                   and (neighbor["owner"] in supply.enemies or known.occupants.get(neighbor["id"], set()) & supply.enemies)
                   for neighbor in neighbors):
            continue
        garrison = sum(len(known.land_units.get(ally, {}).get(tile, ())) for ally in allies)
        capacity = combat_rules.country_front_capacity(country, dict(province, units=known.visible_units.get(tile, ())), known.countries)
        if garrison < max(1, capacity):
            front.add(tile)
    return known, _safe_raid_targets(context, country, factories, known), walkable, front, guards, {}


def _air_ferry_order(context, cargo, base, repositions, known, walkable, front):
    if not front or not repositions:
        return None
    speed = min(queries.unit_movement_speed(unit, supply=known) for unit in cargo)
    if speed <= 0:
        return None
    # Eligible ground cargo shares the same land entry rules. Use the whole
    # group's slowest movement allowance when comparing walking times.
    if base["id"] in front:
        return None
    walker = cargo[0]
    paths = (queries.find_unit_move_paths_to_destinations(walker, base, front, walkable, known.countries, context=context)
             if base["id"] in walkable else {})
    on_foot = {target: ceil(len(path) / speed) for target, path in paths.items()}
    current_best = min(on_foot.values(), default=inf)
    if current_best <= 1:
        return None

    # One reverse search gives each landing point its closest reachable front.
    incoming = defaultdict(list)
    for tile, province in walkable.items():
        for neighbor in province.get("neighbors", ()):
            if neighbor in walkable:
                incoming[neighbor].append(tile)
    nearest = {tile: (tile, 0) for tile in front}
    pending = deque(sorted(front))
    landings = {order["target_id"] for order in repositions} & walkable.keys()
    unseen = landings - nearest.keys()
    while pending and unseen:
        tile = pending.popleft()
        front_tile, distance = nearest[tile]
        if 1 + ceil((distance + 1) / speed) >= current_best:
            continue
        for earlier in incoming[tile]:
            if earlier in nearest or not queries.can_unit_move_step(walker, walkable[earlier], walkable[tile], known.countries, context=context):
                continue
            nearest[earlier] = front_tile, distance + 1
            unseen.discard(earlier)
            pending.append(earlier)

    options = []
    for order in repositions:
        landing_id = order["target_id"]
        if landing_id in nearest:
            target, distance = nearest[landing_id]
            total = 1 + ceil(distance / speed)
            options.append((total - on_foot.get(target, inf), total, landing_id, order))
    return min(options)[-1] if options else None


def _assign_air_transport(context, country, plane, base, repositions, units_info, logistics):
    """Commit a safe raid or a useful ferry flight, and release idle cargo."""
    known, raid_targets, walkable, front, guards, raids = logistics
    cargo = plane.get("air_cargo", [])
    selected = cargo
    if not cargo:
        ground = [unit for unit in base.get("units", ()) if unit_actions.unit_permission(context, country, unit, authority="ai")
                  and queries.air_cargo_is_eligible(plane, unit, context=context)]
        limit = queries.air_transport_capacity(plane, context=context)
        if base["id"] in guards:
            limit = min(limit, max(0, len(ground) - 1))
        selected = sorted((unit for unit in ground if not queries.is_tactical_player_unit(context, unit)
                           and not queries.unit_has_active_order(unit)),
                          key=queries.calculate_unit_strength, reverse=True)[:limit]
    if not selected:
        return False

    loaded = dict(plane, air_cargo=selected)
    order = None
    raid = sorted(raid_targets, key=lambda tile: (-raid_targets[tile][0],
                  queries.air_distance_squared(context, base, tile), tile))
    for tile in raid:
        target = known.provinces[tile]
        if (not queries.air_drop_target_is_legal(loaded, target, known.countries)
                or not queries.air_target_in_range(context, loaded, base, "AIR_DROP", tile)):
            continue
        recipient = raid_targets[tile][1]
        captures = {target_id: owner for target_id, (owner, _) in raids.items()}
        captures[tile] = recipient
        arrivals = [(target_id, unit) for target_id, (_, units) in raids.items() for unit in units]
        arrivals.extend((tile, unit) for unit in selected)
        statuses = known.land_supply_after_capture(country, captures, arrivals)
        if all(status.readiness >= 1 for status in statuses):
            order = queries.canonical_air_order(context, loaded, base, {"type": "AIR_DROP", "target_id": tile})
            break
    if order is None:
        order = _air_ferry_order(context, selected, base, repositions, known, walkable, front)
    if order is None:
        if cargo:
            queries.set_air_cargo(context, country, plane, base, [])
            units_info.extend((unit, base) for unit in cargo)
        return bool(cargo)

    if not cargo:
        queries.ensure_unit_ids(world_for(context).map_data)
        queries.set_air_cargo(context, country, plane, base, [unit["unit_id"] for unit in selected])
    unit_actions.apply_action(context, country, base, plane, order, authority="ai")
    if order["type"] == "AIR_DROP":
        tile = order["target_id"]
        raids[tile] = raid_targets.pop(tile)[1], selected
    return not cargo
