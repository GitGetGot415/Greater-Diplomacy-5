"""Everything the AI passes need to know about this turn, computed once.

The strategy AI asks the same few questions over and over: how strong are these
two countries along the border they share, who borders whom, who is holding land
we have a claim on. Every one of those was a full sweep of map_data, and
`ai_thinks_it_can_win` alone was three of them plus one per friendly and one per
enemy country. On a large map `_run_basic_proactive_ai` was paying for those
thousands of times a turn, which is why the AI could not afford to think any
harder than it did.

AIWorld does the sweeps once and answers from the result. Its cached query
counterparts are identical to the `queries` functions they stand in for --
tests/test_ai_world.py asserts that pairwise. War targeting also uses a bounded
sea-neighbor index when no land front exists.

Why the cached versions live here rather than as `world=` arguments on
data/queries/: mod_loader replaces whole files by path, so a mod shipping its
own copy of a queries module would break the moment core code passed it an argument
its version had never heard of. The UI keeps calling queries.* exactly as
before; only the AI knows AIWorld exists.

Validity: one turn, and only for the AI phases. Those queue actions into
pending_diplomacy rather than moving units or transferring provinces, so
nothing cached here can go stale underneath them. process_scripted_events,
which *can* hand territory around, runs after every AI phase. The one thing
that does change mid-pass is relation modifiers. Relation scores are memoised
for the pass, so a modifier written during it counts from the next AIWorld.

No requests -- stdlib, `data`, and the pure-Python deal valuation -- so it
imports under Pyodide alongside the rest of the heuristic AI.

Perception: the perceived_* answers are one country's estimate of another, for
peace decisions. A country sees its own side exactly, sees enemy units on tiles
it can see, and guesses the rest from public land. See perceived_military.
"""

from data.state_access import world_for, session_for
from data.world_nations import WorldNations
import collections
import contextlib
import dataclasses
import heapq
import random

import data.constants as c
from map_logic.ai import ai_tuning
from data import queries
from data.queries import supply
from map_logic.system32 import movement_processor, unit_events
from map_logic.ai import ai_personality
from map_logic.diplomacy import deal as deal_mod


class QuietBorder:
    """This country's border with one neighbor that could attack it, and the strength on both sides."""

    def __init__(self, tiles, ours, theirs, ratio):
        self.tiles = tiles
        self.ours, self.theirs, self.ratio = ours, theirs, ratio

    def threatened(self, leaving=0.0):
        """Whether the neighbor is a threat once units of `leaving` strength have left."""
        return self.theirs > self.ratio * max(0.0, self.ours - leaving)

    @property
    def missing(self):
        """The strength that would end the threat."""
        return max(0.0, self.theirs / self.ratio - self.ours)

    def join(self, strength):
        """Books units of `strength` that are on their way."""
        self.ours += strength


class AIWorld:
    """Per-turn snapshot of the map, with memoised strength/relation queries."""

    def __init__(self, map_data, nation_data, id_to_province, total_turns=0,
                 human_players=(), scenario_settings=None, *, current_date=None, context=None):
        self.map_data = map_data
        self.nation_data = nation_data
        if scenario_settings is None:
            # Plain country dictionaries carry no scenario.
            scenario_settings = nation_data.world.scenario_settings if isinstance(nation_data, WorldNations) else {}
        self.scenario_settings = scenario_settings
        self.id_to_province = id_to_province
        self.context = context if context is not None else (nation_data.world if isinstance(nation_data, WorldNations) else None)
        self._relief_supply = None
        self._allied_relief = {}
        self.total_turns = total_turns
        time_manager = nation_data.world.time_manager if isinstance(nation_data, WorldNations) else None
        self.current_date = current_date or (time_manager.get_date_string() if time_manager is not None else None)

        # Deterministic per-turn randomness for AI decisions. Module-level
        # `random` stays where it is -- get_active_ai_countries shuffles with it
        # and other callers depend on that -- so this only covers choices made
        # through the world.
        self.rng = random.Random(total_turns * 2654435761 + 1013904223)

        #: country -> [province]. Every province with a truthy owner, including
        #: the unplayable pseudo-owners; callers filter as their query does.
        self.provs_by_owner = collections.defaultdict(list)
        #: country -> [(unit, province)]. Keep the live dictionaries here,
        #: rather than copying units, so order writes made later in the AI phase
        #: remain authoritative.
        self.units_by_owner = collections.defaultdict(list)
        #: The same pairs by the side each unit fights for: a volunteer is under its host.
        self.units_by_side = collections.defaultdict(list)
        #: A stable view of the map for passes that only need to inspect a
        #: subset of provinces.  The tuple is cheap to reuse and avoids
        #: repeatedly materialising equivalent filtered lists.
        self.all_provinces = tuple(map_data.values())
        self.water_provinces = []
        self.coastal_provinces = []
        self.combat_provinces = []
        self.water_ids = set()
        self.ocean_ids = set()
        self.coastal_ids = set()
        #: Dropping the dangling ids up front lets the pathfinder walk an edge
        #: without looking the destination province up to confirm it is real.
        self.neighbor_ids = {
            prov_id: [neighbor_id for neighbor_id in prov.get("neighbors", ())
                      if neighbor_id in id_to_province]
            for prov_id, prov in id_to_province.items()
        }
        self._land_entry_ids = {}
        self._entry_groups = None
        self._upgrade_targets = {}
        #: country -> set of bordering countries, unplayable owners excluded
        #: (get_neighboring_countries drops them, so this must too).
        self.neighbors = collections.defaultdict(set)
        #: frozenset({a, b}) -> set of province ids forming their shared front.
        #: Both sides of a shared border.
        self.border_tiles = collections.defaultdict(set)
        #: (holder, claimant) -> how many of holder's provinces claimant cores
        #: or claims. Unfiltered: get_relation_score's claim penalty counts
        #: every owner, while core_claim_targets drops the unplayable ones.
        self.claim_pressure = collections.Counter()
        #: country -> province ids that touch water / touch another living country
        self.coast_tiles = collections.defaultdict(set)
        self.land_border_tiles = collections.defaultdict(set)
        #: province ids where mutually hostile units are stacked
        self.combat_tiles = set()

        # Memo tables. _military is filled by the sweep itself rather than on
        # demand -- every country's total costs the same one pass -- so it has
        # to exist before _sweep runs; the rest fill in lazily.
        self._military = {}
        self._alliance = {}
        self._econ_power = {}
        self._distraction = {}
        self._border_strength = {}
        self._relation = {}
        self._reachable = {}
        self._transit_land = {}
        self._transit_distances = {}
        self._enemy_perimeters = {}
        self._passage_distances = {}
        self._front_distances = {}
        self._launch_distances = {}
        self._core_claim_targets = {}
        self._economies = None
        self._major_powers = None
        self._visible = {}
        self._player_orders = None
        self._predicted_orders = {}
        self._aircraft_bases = None
        self._air_threats = {}
        self._air_ranges = {}
        self._hidden_raiders = None
        self._unit_types_by_name = None
        self._land_value = {}
        self._perceived_military = {}
        self._perceived_econ = {}
        self._perceived_ratio = {}
        self._treaty_fronts = {}
        #: Who is playing, so "a country the player would notice" can be
        #: answered. Empty is fine -- a spectator notices everyone equally.
        self.human_players = list(human_players or ())

        self._sweep()
        self.border_graph = queries.build_national_border_graph(map_data, id_to_province)
        self.sea_targets = queries.get_nearby_countries_across_water(map_data, id_to_province)

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    def _sweep(self):
        """The one pass over map_data that fills every index above."""
        nation_data = self.nation_data
        id_to_province = self.id_to_province

        for prov in self.all_provinces:
            owner = prov.get("owner")
            prov_id = prov["id"]

            if queries.is_water_province(prov):
                self.water_provinces.append(prov)
                self.water_ids.add(prov_id)
                if prov.get("terrain") in c.OCEAN_TERRAINS:
                    self.ocean_ids.add(prov_id)
            if prov.get("is_coastal", False):
                self.coastal_provinces.append(prov)
                self.coastal_ids.add(prov_id)

            for u in prov.get("units", []):
                u_owner = u.get("owner")
                if u_owner:
                    self.units_by_owner[u_owner].append((u, prov))
                    self.units_by_side[queries.get_unit_combat_owner(u)].append((u, prov))
                    self._military[u_owner] = (self._military.get(u_owner, 0)
                                               + sum(queries.calculate_unit_strength(member)
                                                     for member in queries.units_with_air_cargo([u])))

            if queries.is_province_in_active_combat(prov, nation_data):
                self.combat_tiles.add(prov_id)
                self.combat_provinces.append(prov)

            for cored_by in prov.get("cores", []):
                if owner and cored_by != owner:
                    self.claim_pressure[(owner, cored_by)] += 1

            if not owner:
                continue

            self.provs_by_owner[owner].append(prov)

            for n_id in prov.get("neighbors", []):
                n_prov = id_to_province.get(n_id)
                if not n_prov:
                    continue

                if queries.is_water_province(n_prov):
                    self.coast_tiles[owner].add(prov_id)
                    continue

                n_owner = n_prov.get("owner")
                if not n_owner or n_owner == owner:
                    continue

                # Include both sides even if the neighbor list is asymmetric.
                pair = frozenset((owner, n_owner))
                self.border_tiles[pair].add(prov_id)
                self.border_tiles[pair].add(n_id)

                if n_owner not in c.UNPLAYABLE_COUNTRIES:
                    self.land_border_tiles[owner].add(prov_id)
                    self.neighbors[owner].add(n_owner)

        # Claims are stored per country as province id lists, so they are
        # cheaper to fold in from the other direction than to look up per tile.
        for country, data in nation_data.items():
            if not isinstance(data, dict):
                continue
            for prov_id in data.get("claims", []):
                prov = id_to_province.get(prov_id)
                if not prov:
                    continue
                owner = prov.get("owner")
                # A core on the same tile already counted this pair, and
                # get_relation_score counts a tile once however it qualifies.
                if owner and owner != country and country not in prov.get("cores", []):
                    self.claim_pressure[(owner, country)] += 1

    # ------------------------------------------------------------------
    # Strength
    # ------------------------------------------------------------------

    def military(self, country):
        """queries.get_military_strength, totalled for every country in one sweep.

        The query scans the whole map per country asked about, and
        alliance_strength asks about every friendly country in turn, so a single
        can-we-win check would cost a sweep per member of both alliances.
        Summing per owner as the sweep goes makes all of them one pass.
        """
        return self._military.get(country, 0)

    def alliance_strength(self, country):
        """Combined military strength of a country, its faction, and its subjects."""
        cached = self._alliance.get(country)
        if cached is None:
            cached = sum(self.military(member)
                         for member in queries.get_all_friendly_countries(country, self.nation_data))
            self._alliance[country] = cached
        return cached

    def econ_power(self, country):
        """queries.get_economic_power (weighted income, never the stockpile)."""
        cached = self._econ_power.get(country)
        if cached is None:
            cached = queries.get_economic_power(country, self.economies)
            self._econ_power[country] = cached
        return cached

    def enemy_distraction(self, country):
        """Combined military strength of this country's enemies."""
        cached = self._distraction.get(country)
        if cached is None:
            cached = sum(self.military(enemy)
                         for enemy in queries.get_enemies(country, self.nation_data)
                         if enemy in self.nation_data and enemy not in c.UNPLAYABLE_COUNTRIES)
            self._distraction[country] = cached
        return cached

    def border_strength(self, country_a, country_b):
        """Return each country's strength on their shared front.

        Both sides are measured over the same tile set, friendlies included,
        capped at combat width per tile, with anyone already fighting a third
        party counting for less.
        """
        key = (country_a, country_b)
        cached = self._border_strength.get(key)
        if cached is not None:
            return cached

        tiles = self.border_tiles.get(frozenset((country_a, country_b)), ())
        result = (self._front_strength(tiles, country_a, country_b),
                  self._front_strength(tiles, country_b, country_a))
        self._border_strength[key] = result
        self._border_strength[(country_b, country_a)] = (result[1], result[0])
        return result

    def _front_strength(self, prov_ids, evaluating_country, opposing_country, viewer=None):
        friendly = queries.get_all_friendly_countries(evaluating_country, self.nation_data)
        return self._strength_on_front(prov_ids, friendly, {opposing_country}, viewer=viewer)

    def treaty_front_strength(self, viewer, mine, theirs):
        """Perceived strength where the actual sides of a treaty face each other."""
        friendly, opposing = frozenset(mine), frozenset(theirs)
        key = (viewer, friendly, opposing)
        if key not in self._treaty_fronts:
            tiles = set()
            for ours in friendly:
                for foe in opposing:
                    if queries.are_at_war(ours, foe, self.nation_data):
                        tiles.update(self.border_tiles.get(frozenset((ours, foe)), ()))
            self._treaty_fronts[key] = (
                self._strength_on_front(tiles, friendly, opposing, viewer=viewer),
                self._strength_on_front(tiles, opposing, friendly, viewer=viewer),
            )
        return self._treaty_fronts[key]

    def _strength_on_front(self, prov_ids, friendly, opposing, *, viewer=None):
        """Count the combat front and relief from the specified countries."""
        nation_data = self.nation_data
        visible = self.visible_provinces(viewer) if viewer is not None else None
        strength = 0

        for prov_id in prov_ids:
            prov = self.id_to_province.get(prov_id)
            if not prov:
                continue
            if visible is not None and prov_id not in visible:
                continue

            units = prov.get("units", [])
            friendly_units = [u for u in units if u.get("owner") in friendly
                              and (visible is None
                                   or queries.is_unit_visible_to(u, viewer, prov, nation_data))]
            top_units = queries.get_front_and_relief(
                friendly_units, terrain=prov.get("terrain"))

            for u in top_units:
                base_str = queries.calculate_unit_strength(u)
                owner = u.get("owner")
                for other_u in units:
                    other_owner = other_u.get("owner")
                    if (other_owner not in opposing and queries.are_at_war(owner, other_owner, nation_data)
                            and (visible is None or queries.is_unit_visible_to(other_u, viewer, prov, nation_data))):
                        base_str *= ai_tuning.AI_BORDER_DISTRACTION_MULTIPLIER
                        break
                strength += base_str

        return strength

    def power_ratio(self, ai_country, target_country):
        """The two quantities the war strength thresholds compare, as numbers.

        Returns (border_ratio, global_ratio). The booleans that gate war today
        are just these two against AI_WAR_STRENGTH_THRESHOLD and
        AI_GLOBAL_STRENGTH_THRESHOLD; exposing the ratios lets a caller reason
        in degrees instead of a yes/no. Phase 3's war_desire is the first
        caller that needs that.
        """
        my_border, target_border = self.border_strength(ai_country, target_country)
        target_border = max(1, target_border)

        my_total = (self.alliance_strength(ai_country)
                    + self.econ_power(ai_country) / c.ECONOMY_POWER_DIVISOR
                    + self.enemy_distraction(target_country) * ai_tuning.AI_ENEMY_DISTRACTION_WEIGHT)
        target_total = max(1.0, self.alliance_strength(target_country)
                           + self.econ_power(target_country) / c.ECONOMY_POWER_DIVISOR)

        return my_border / target_border, my_total / target_total

    # ------------------------------------------------------------------
    # Perception: one country's view of another, for peace decisions
    # ------------------------------------------------------------------

    def visible_provinces(self, viewer):
        """Province ids `viewer` sees this turn, or None when it sees everything."""
        if viewer not in self._visible:
            # This builds the same view a player's map uses, so the AI sees no more and no less.
            self._visible[viewer] = queries.viewer_visible_provinces(self, viewer)
        return self._visible[viewer]

    def visible_units(self, viewer, province):
        """The units on `province` that `viewer` sees on its own map: not under fog, and no hidden submarines."""
        visible = self.visible_provinces(viewer)
        return [unit for unit in province.get("units", ())
                if queries.is_unit_visible_on_map(unit, viewer, province, self.nation_data, visible)]

    def visible_hostile_units(self, viewer, province):
        """Living units that `viewer` sees and is at war with."""
        return [unit for unit in self.visible_units(viewer, province)
                if unit.get("health", 0) > 0
                and queries.are_at_war(viewer, queries.get_unit_combat_owner(unit), self.nation_data)]

    def predicted_order_index(self, viewer):
        """Player orders known in advance, indexed by the unit in the current view."""
        return {id(forecast.unit): forecast for forecast in self.predicted_orders(viewer)}

    def predicted_orders(self, viewer):
        """Player unit orders an AI `viewer` knows in advance under the Predictive AI rule.

        Empty unless the rule is on, `viewer` is not a player (Automate This
        Turn plans for a player and never reads another player's orders), and
        the game is not tactical. Every player order is forecast in one sweep;
        each viewer keeps the ones its own view reveals.
        """
        if viewer not in self._predicted_orders:
            enabled = (self.context is not None and viewer not in self.human_players
                       and not session_for(self.context).tactical_mode
                       and queries.get_scenario_flag("predictive_ai", self.scenario_settings))
            known = ()
            if enabled:
                if self._player_orders is None:
                    self._player_orders = tuple(
                        self._after_maintenance(forecast)
                        for forecast in queries.player_order_forecasts(self.context, self.human_players))
                visible = self.visible_provinces(viewer)
                known = tuple(forecast for forecast in self._player_orders
                              if queries.order_forecast_is_known(forecast, visible))
            self._predicted_orders[viewer] = known
        return self._predicted_orders[viewer]

    def air_threats(self, country, *, allies=False):
        """{tile: [aircraft]}: enemy aircraft that could strike this country's land or troops.

        With `allies`, also the ones it sees that could strike an ally's land.

        A patrol could meet every one of them. They are the ones it sees, plus
        those from hidden bases that struck it last turn (_returning_raiders).
        Enemy orders are not read, except those Predictive AI reveals: an
        aircraft whose order is known threatens only the target of its strike or
        air drop, and nothing at all under any other order.
        """
        key = (country, allies)
        if key in self._air_threats:
            return self._air_threats[key]
        threats = self._air_threats[key] = {}
        if self.context is None or not queries.get_enemies(country, self.nation_data):
            return threats
        if self._aircraft_bases is None:
            self._aircraft_bases = [province for province in self.all_provinces if any(
                queries.is_air_unit(unit, context=self.context) for unit in province.get("units", ()))]
        visible = self.visible_provinces(country)
        known = {id(forecast.unit): forecast for forecast in self.predicted_orders(country)}
        protected = {province["id"] for province in self.provs_by_owner.get(country, ())}
        protected.update(province["id"] for unit, province in self.units_by_side.get(country, ())
                         if unit.get("health", 0) > 0)
        friends = queries.get_all_friendly_countries(country, self.nation_data) - {country} if allies else ()
        guarded = {}  # {enemy: the tiles to guard against it}; it cannot strike an ally it is not at war with
        seen = set()
        for base in self._aircraft_bases:
            if visible is not None and base["id"] not in visible:
                continue
            for unit in queries.filter_visible_units(base.get("units", ()), country, base, self.nation_data):
                if (unit.get("health", 0) <= 0 or not queries.is_air_unit(unit, context=self.context)
                        or queries.air_unit_stats(unit, context=self.context).get("air_interception_immune")
                        or not queries.are_at_war(country, queries.get_unit_combat_owner(unit), self.nation_data)
                        or not queries.air_unit_can_launch(self.context, unit, base)):
                    continue
                seen.add((unit.get("owner"), unit_events.unit_name(unit)))
                if id(unit) in known:
                    order = known[id(unit)].unit.get("order") or {}
                    if order.get("type") in ("AIR_ATTACK", "AIR_DROP") and order.get("target_id") in protected:
                        threats.setdefault(order["target_id"], []).append(unit)
                    continue
                enemy = queries.get_unit_combat_owner(unit)
                if enemy not in guarded:
                    guarded[enemy] = protected.union(
                        province["id"] for friend in friends if queries.are_at_war(friend, enemy, self.nation_data)
                        for province in self.provs_by_owner.get(friend, ()))
                for target_id in guarded[enemy].intersection(
                        queries.get_air_targets(self.context, unit, base, "AIR_ATTACK", cache=self._air_ranges)):
                    threats.setdefault(target_id, []).append(unit)
        for tile, raiders in self._returning_raiders(country, seen).items():
            if tile in protected:
                threats.setdefault(tile, []).extend(raiders)
        return threats

    def _returning_raiders(self, country, seen):
        """{tile: [aircraft]}: raiders from hidden bases, expected back over the tiles they struck last turn.

        The country's own report names them (unit_events.hidden_raiders), and a
        name tells the type. A name that a player made up counts as a middling
        aircraft. Each is a fresh unit of its type: its real health and place
        stay unknown. `seen` holds the (owner, name) of the aircraft this country
        already sees.
        """
        if self._hidden_raiders is None:
            self._hidden_raiders = unit_events.hidden_raiders(self.context)
        library = queries.get_unit_library(self.context)
        returning = {}
        for tile, raiders in self._hidden_raiders.get(country, {}).items():
            for owner, name in sorted(raiders - seen):
                if not queries.are_at_war(country, owner, self.nation_data):
                    continue
                kind = self._unit_type_named(name)
                stats = library.get(kind, {})
                # A one-use weapon does not come back, and a patrol cannot meet an immune one.
                if (stats.get("air_role") and not stats.get("air_consumable")
                        and not stats.get("air_interception_immune")):
                    returning.setdefault(tile, []).append(queries.create_unit_dict(kind, owner, library, self.nation_data))
        return returning

    def _unit_type_named(self, name):
        """The unit type behind a report's unit name, or a middling reusable aircraft for a name a player chose."""
        if self._unit_types_by_name is None:
            library = queries.get_unit_library(self.context)
            self._unit_types_by_name = {
                queries.generate_unit_custom_name({"type": kind}, {}, context=self.context).partition(" ")[2]: kind
                for kind in library}
            self._unit_types_by_name.update(
                (queries.get_unit_display_name(kind, library, context=self.context), kind) for kind in library)
            aircraft = sorted((stats.get("attack", 0), kind) for kind, stats in library.items()
                              if stats.get("air_role") and stats.get("attack", 0) > 0 and not stats.get("air_consumable"))
            self._unit_types_by_name[None] = aircraft[len(aircraft) // 2][1] if aircraft else None
        types = self._unit_types_by_name
        # Automatic names start with a number, as in "3rd Monoplane Bomber Division (II)".
        return types.get(name) or types.get(name.partition(" ")[2]) or types[None]

    def _after_maintenance(self, forecast):
        """The forecast with this turn's maintenance step applied, which runs before anything moves."""
        ready = movement_processor.unit_after_maintenance(self.context, forecast.unit)
        if ready is None:
            return dataclasses.replace(forecast, removed=True)
        return forecast if ready is forecast.unit else dataclasses.replace(forecast, ready=ready)

    def land_value(self, country):
        """What a country's territory is worth, from the public map alone."""
        cached = self._land_value.get(country)
        if cached is None:
            cached = sum(deal_mod.tile_value(prov) for prov in self.provs_by_owner.get(country, ()))
            self._land_value[country] = cached
        return cached

    def _knows_exactly(self, viewer, country):
        """A country sees its own side; with fog off it sees everyone."""
        return (country == viewer
                or country in queries.friendly_countries_view(viewer, self.nation_data)
                or self.visible_provinces(viewer) is None)

    def _guess_scale(self, viewer):
        """How far the viewer's temperament bends a guess about what it cannot see.

        Cautious countries assume the worst about hidden armies and aggressive
        ones assume the best, by AI_PERCEPTION_SKEW per unit of difference.
        """
        person = ai_personality.get(self.nation_data, viewer, self.scenario_settings)
        return max(0.0, 1.0 + ai_tuning.AI_PERCEPTION_SKEW
                   * (person.get("caution", 0.5) - person.get("aggression", 0.5)))

    def _hidden_land_share(self, viewer, country):
        """The share of `country`'s land value the viewer cannot see."""
        total = self.land_value(country)
        if total <= 0:
            return 0.0
        visible = self.visible_provinces(viewer)
        hidden = sum(deal_mod.tile_value(prov) for prov in self.provs_by_owner.get(country, ())
                     if prov["id"] not in visible)
        return hidden / total

    def perceived_military(self, viewer, country):
        """`viewer`'s estimate of `country`'s army.

        Exact for the viewer's own side, and for everyone when fog of war is off.
        Otherwise: the strength of the units the viewer can actually see, plus a
        guess for the land it cannot. The guess assumes the other country is as
        militarized, per unit of land value, as the viewer is itself, scaled by
        the viewer's temperament (_guess_scale). No randomness: two countries
        disagree because they see different things and think differently.
        """
        if self._knows_exactly(viewer, country):
            return self.military(country)
        key = (viewer, country)
        cached = self._perceived_military.get(key)
        if cached is None:
            visible = self.visible_provinces(viewer)
            seen = sum(queries.calculate_unit_strength(member)
                       for unit, prov in self.units_by_owner.get(country, ())
                       if prov["id"] in visible
                       and queries.is_unit_visible_to(unit, viewer, prov, self.nation_data)
                       for member in queries.units_with_air_cargo([unit]))
            cached = seen + self.unseen_military(viewer, country)
            self._perceived_military[key] = cached
        return cached

    def unseen_military(self, viewer, country):
        """The guess in perceived_military: what `viewer` thinks `country` has on land it cannot see."""
        if self._knows_exactly(viewer, country):
            return 0.0
        per_land = self.military(viewer) / max(1.0, self.land_value(viewer))
        return (self.land_value(country) * per_land * self._guess_scale(viewer)
                * self._hidden_land_share(viewer, country))

    def perceived_econ(self, viewer, country):
        """`viewer`'s estimate of `country`'s economic power. Income is private.

        Exact where perceived_military is exact. Otherwise the viewer assumes
        the other country's economy matches its own per unit of land value.
        """
        if self._knows_exactly(viewer, country):
            return self.econ_power(country)
        key = (viewer, country)
        cached = self._perceived_econ.get(key)
        if cached is None:
            cached = (self.land_value(country) * self.econ_power(viewer)
                      / max(1.0, self.land_value(viewer)))
            self._perceived_econ[key] = cached
        return cached

    def perceived_border_strength(self, viewer, other):
        """(viewer's strength, other's strength) on their shared border, counting only the other's units the viewer can see."""
        tiles = self.border_tiles.get(frozenset((viewer, other)), ())
        return self.border_strength(viewer, other)[0], self._front_strength(tiles, other, viewer, viewer=viewer)

    def may_attack(self, neighbor, country):
        """Whether `neighbor` could declare war on `country`. A puppet's wars are its master's."""
        countries = self.nation_data
        rival = countries.get(neighbor, {}).get("master") or neighbor
        if rival in queries.get_all_friendly_countries(country, countries) or rival not in countries or queries.has_active_truce(rival, country, countries):
            return False
        if not queries.get_scenario_flag("casus_belli_required", self.scenario_settings):
            return True
        return (self.claim_pressure[(country, rival)] > 0
                or any(queries.are_in_same_faction(rival, enemy, countries) for enemy in queries.get_enemies(country, countries)))

    def quiet_borders(self, country):
        """`country`'s borders with the neighbors that could attack it but are not at war with it."""
        borders = []
        for neighbor in sorted(self.neighbors[country]):
            if queries.are_at_war(country, neighbor, self.nation_data) or not self.may_attack(neighbor, country):
                continue
            ours, theirs = self.perceived_border_strength(country, neighbor)
            hostile = (self.claim_pressure[(country, neighbor)] > 0
                       or self.relation(neighbor, country) <= ai_tuning.AI_THREAT_BAD_RELATION)
            tiles = {tile for tile in self.border_tiles[frozenset((country, neighbor))]
                     if self.id_to_province[tile].get("owner") == country}
            borders.append(QuietBorder(tiles, ours, theirs, ai_tuning.AI_THREAT_HOSTILE_RATIO if hostile else c.AI_WAR_STRENGTH_THRESHOLD))
        return borders

    def perceived_power_ratio(self, viewer, enemy):
        """power_ratio as `viewer` sees it: (border_ratio, global_ratio).

        The viewer's own side is exact. Every other country's army and economy
        is the viewer's estimate, and the enemy's front counts only the units
        the viewer can see on it. power_ratio itself stays exact, because war
        declarations and other strategy still read it.
        """
        key = (viewer, enemy)
        cached = self._perceived_ratio.get(key)
        if cached is not None:
            return cached

        my_border, target_border = self.perceived_border_strength(viewer, enemy)
        target_border = max(1, target_border)

        enemy_side = queries.get_all_friendly_countries(enemy, self.nation_data)
        enemy_distraction = sum(self.perceived_military(viewer, other)
                                for other in queries.get_enemies(enemy, self.nation_data)
                                if other in self.nation_data and other not in c.UNPLAYABLE_COUNTRIES)
        my_total = (self.alliance_strength(viewer)
                    + self.econ_power(viewer) / c.ECONOMY_POWER_DIVISOR
                    + enemy_distraction * ai_tuning.AI_ENEMY_DISTRACTION_WEIGHT)
        target_total = max(1.0, sum(self.perceived_military(viewer, member) for member in enemy_side)
                           + self.perceived_econ(viewer, enemy) / c.ECONOMY_POWER_DIVISOR)

        cached = (my_border / target_border, my_total / target_total)
        self._perceived_ratio[key] = cached
        return cached

    def war_power_ratio(self, ai_country, target_country):
        """Use overall power when a nearby sea target has no shared land front."""
        border_ratio, global_ratio = self.power_ratio(ai_country, target_country)
        if (target_country not in self.neighbors[ai_country]
                and target_country in self.sea_targets.get(ai_country, {})):
            return global_ratio, global_ratio
        return border_ratio, global_ratio

    def war_targets(self, country):
        """Countries next door by land or a short navigable sea crossing."""
        return self.neighbors[country] | self.sea_targets.get(country, {}).keys()

    def is_weaker_neighbor(self, ai_country, target_country):
        """Compare total alliance and economic strength, independent of the border."""
        my_total = self.alliance_strength(ai_country) + self.econ_power(ai_country) / c.ECONOMY_POWER_DIVISOR
        target_total = max(1.0, self.alliance_strength(target_country)
                           + self.econ_power(target_country) / c.ECONOMY_POWER_DIVISOR)
        return target_total < (my_total * c.AI_WEAK_NEIGHBOR_STRENGTH_RATIO)

    # ------------------------------------------------------------------
    # Diplomacy
    # ------------------------------------------------------------------

    def relation(self, country_a, country_b):
        """Use the shared score with the world snapshot's indexed claim count."""
        if country_a == country_b:
            return 0

        key = (country_a, country_b)
        cached = self._relation.get(key)
        if cached is not None:
            return cached

        contested = self.claim_pressure[(country_b, country_a)] + self.claim_pressure[(country_a, country_b)]
        score = queries.get_relation_score(country_a, country_b, self.nation_data, claim_count=contested)

        self._relation[key] = score
        return score

    def core_claim_targets(self, country):
        """Foreign playable countries that own land where `country` has a core or a claim."""
        cached = self._core_claim_targets.get(country)
        if cached is None:
            cached = {holder for (holder, claimant), count in self.claim_pressure.items()
                      if claimant == country and count > 0
                      and holder != country and holder not in c.UNPLAYABLE_COUNTRIES}
            self._core_claim_targets[country] = cached
        return cached

    def reachable(self, country_a, target_country):
        """queries.is_country_reachable, reusing the prebuilt border graph."""
        key = (country_a, target_country)
        cached = self._reachable.get(key)
        if cached is None:
            cached = queries.is_country_reachable(country_a, target_country, self.map_data,
                                                  self.id_to_province, self.nation_data,
                                                  borders=self.border_graph)
            self._reachable[key] = cached
        return cached

    def allied_relief_value(self, country, contested):
        """Estimate the value of homeland nearby, supplied faction forces can retake."""
        if self.context is None:
            return 0.0
        key = (country, frozenset(contested))
        if key in self._allied_relief:
            return self._allied_relief[key]

        data = self.nation_data
        faction = queries.get_country_faction(country, data)
        allies = set(queries.get_faction_members(faction, data)) - {country}
        visible = self.visible_provinces(country)
        if visible is not None:
            contested = {tile: prov for tile, prov in contested.items() if tile in visible}
        attackers = collections.defaultdict(list)
        library = queries.get_unit_library(self.context)
        if allies and contested and self._relief_supply is None:
            self._relief_supply = supply.SupplySnapshot(self.context)

        for ally in sorted(allies):
            targets = {tile for tile, prov in contested.items()
                       if queries.are_at_war(ally, prov["owner"], data)
                       and queries.get_faction_core_transfer_target(ally, prov, data) == country}
            if not targets:
                continue
            for unit, origin in self.units_by_owner.get(ally, ()):
                if ((visible is not None and origin["id"] not in visible)
                        or unit.get("health", 0) <= 0
                        or unit.get("type", "").startswith("Convoy")
                        or not movement_processor.is_land_unit(unit, library)):
                    continue
                status = self._relief_supply.status(unit)
                if status is None or status.readiness <= 0:
                    continue
                max_steps = int(supply.unit_movement_speed(unit, supply=self._relief_supply)
                                * ai_tuning.AI_PEACE_ALLIED_RELIEF_TURNS)
                routes = queries.find_unit_move_paths_to_destinations(
                    unit, origin, targets, self.id_to_province, data, context=self.context, max_steps=max_steps)
                if routes:
                    tile = min(routes, key=lambda candidate: (len(routes[candidate]), candidate))
                    attackers[tile].append((unit, status.readiness))

        recovered = 0.0
        for tile, forces in attackers.items():
            province = contested[tile]
            readiness = {id(unit): fraction for unit, fraction in forces}
            front = queries.get_front_and_relief([unit for unit, _ in forces], terrain=province.get("terrain"))
            attack = sum(queries.calculate_unit_strength(unit) * readiness[id(unit)] for unit in front)
            defenders = [unit for unit in province.get("units", ())
                         if unit.get("health", 0) > 0 and queries.are_at_war(country, unit.get("owner"), data)
                         and queries.is_unit_visible_to(unit, country, province, data)]
            defense = sum(queries.calculate_unit_strength(unit)
                          for unit in queries.get_front_and_relief(defenders, terrain=province.get("terrain")))
            if attack > defense:
                recovered += (deal_mod.tile_value_between(province, country, None, data)
                              * attack / (attack + defense))
        self._allied_relief[key] = recovered
        return recovered

    def homeland_border_threatened(self, country, enemy):
        """Visible ground combat strength across a border with our core land."""
        visible = self.visible_provinces(country)
        data = self.nation_data
        library = queries.get_unit_library(data)
        defenders = queries.get_all_friendly_countries(country, data)
        own_tiles, enemy_tiles = set(), set()
        for province in self.provs_by_owner[country]:
            if province["id"] in self.water_ids or country not in province.get("cores", ()):
                continue
            adjacent = [tile for tile in self.neighbor_ids[province["id"]]
                        if tile in visible and tile not in self.water_ids
                        and self.id_to_province[tile].get("owner") == enemy]
            if adjacent:
                own_tiles.add(province["id"])
                enemy_tiles.update(adjacent)

        def strength(tiles, owners):
            return sum(queries.calculate_unit_strength(unit)
                       for tile in tiles for unit in self.id_to_province[tile].get("units", ())
                       if unit.get("owner") in owners and unit.get("health", 0) > 0
                       and not unit.get("naval_unit") and not unit.get("type", "").startswith("Convoy")
                       and not any(library.get(unit.get("type"), {}).get(tag) for tag in ("air_role", "naval_unit"))
                       and queries.is_unit_visible_to(unit, country, self.id_to_province[tile], data))

        return strength(enemy_tiles, {enemy}) > strength(own_tiles, defenders)

    def _enemy_perimeter(self, enemy):
        """The tiles that touch the enemy's land. Do not change the result."""
        if enemy not in self._enemy_perimeters:
            self._enemy_perimeters[enemy] = {neighbor for province in self.provs_by_owner.get(enemy, ())
                                             for neighbor in self.neighbor_ids[province["id"]]
                                             if self.id_to_province[neighbor].get("owner") != enemy}
        return self._enemy_perimeters[enemy]

    def can_reach_enemy_front(self, country, enemy):
        return any(tile in self._transit_routes(country) for tile in self._enemy_perimeter(enemy))

    def access_improves_route(self, country, grantor, enemy):
        """Whether passage through the grantor's land gives a shorter route to the enemy's perimeter."""
        closer = self._passage_routes(country, grantor)
        if not closer:
            return False
        targets = self._enemy_perimeter(enemy)
        existing = self._transit_routes(country)
        old_distance = min((existing[tile] for tile in targets if tile in existing), default=float("inf"))
        return any(closer[tile] < old_distance for tile in targets if tile in closer)

    def _passage_routes(self, country, grantor):
        """Distances to the tiles that become closer when the grantor gives passage.

        Passage opens only the grantor's land, so a shorter route enters that land
        from a tile the country already reaches. The search starts at those entries
        and follows only the tiles that become closer. One search answers for every enemy.
        """
        key = (country, grantor, self._diplomacy_revision())
        if key in self._passage_distances:
            return self._passage_distances[key]
        existing = self._transit_routes(country)
        land = self._transit_land_ids(country)
        if grantor in queries.get_enemies(country, self.nation_data):
            grantor = None
        closer = {}
        frontier = []

        def extend(current, tile, distance):
            if (distance < closer.get(tile, existing.get(tile, float("inf")))
                    and self._transit_step_is_legal(current, tile, land, grantor)):
                closer[tile] = distance
                heapq.heappush(frontier, (distance, tile))

        for province in self.provs_by_owner.get(grantor, ()):
            for current in self.neighbor_ids[province["id"]]:
                if current in existing and province["id"] not in self.water_ids:
                    extend(current, province["id"], existing[current] + 1)
        while frontier:
            distance, current = heapq.heappop(frontier)
            if distance > closer[current]:
                continue
            for tile in self.neighbor_ids[current]:
                extend(current, tile, distance + 1)
        self._passage_distances[key] = closer
        return closer

    def _diplomacy_revision(self):
        """Changes when access or relations change. Plain country dictionaries have no revision."""
        return getattr(getattr(self.nation_data, "world", None), "diplomacy_revision", 0)

    def _transit_step_is_legal(self, current, tile, land, grantor=None):
        """Whether an overland or coastal route over this open `land` may step between these neighbors.

        The land of a `grantor` counts as open, as if it had given passage.
        """
        if tile in self.water_ids:
            return tile in self.ocean_ids and (current in self.water_ids or current in self.coastal_ids)
        return ((tile in land or grantor is not None and self.id_to_province[tile].get("owner") == grantor)
                and (current not in self.water_ids or tile in self.coastal_ids))

    def _transit_land_ids(self, country):
        """Land this country may cross without a fight."""
        key = (country, self._diplomacy_revision())
        if key not in self._transit_land:
            enemies = set(queries.get_enemies(country, self.nation_data))
            self._transit_land[key] = {
                tile for representative, ids in self._land_entry_groups()
                if representative.get("owner") not in enemies and queries.can_land_units_enter(country, representative, self.nation_data)
                for tile in ids}
        return self._transit_land[key]

    def _transit_routes(self, country):
        """Distances from our land through permitted land and connected coastal water."""
        key = (country, self._diplomacy_revision())
        if key in self._transit_distances:
            return self._transit_distances[key]
        land = self._transit_land_ids(country)
        starts = [province["id"] for province in self.provs_by_owner[country]
                  if province["id"] not in self.water_ids]
        distances = dict.fromkeys(starts, 0)
        frontier = collections.deque(starts)
        while frontier:
            current = frontier.popleft()
            for tile in self.neighbor_ids[current]:
                if tile not in distances and self._transit_step_is_legal(current, tile, land):
                    distances[tile] = distances[current] + 1
                    frontier.append(tile)
        self._transit_distances[key] = distances
        return distances

    def _land_distances(self, country, starts):
        """Land steps to the nearest of `starts` over tiles this country may cross."""
        enemies = set(queries.get_enemies(country, self.nation_data))
        passable = self.land_entry_ids(country)
        distances = dict.fromkeys(starts, 0)
        frontier = collections.deque(distances)
        while frontier:
            current = frontier.popleft()
            for tile in self.neighbor_ids[current]:
                if (tile in distances or tile in self.water_ids or tile not in passable
                        or self.id_to_province[tile].get("owner") in enemies):
                    continue
                distances[tile] = distances[current] + 1
                frontier.append(tile)
        return distances

    def _enemy_land(self, country):
        return [province["id"] for enemy in queries.get_enemies(country, self.nation_data)
                for province in self.provs_by_owner.get(enemy, ()) if province["id"] not in self.water_ids]

    def front_distances(self, country):
        """Land steps from each tile to the nearest enemy land. Tiles with no land route are absent."""
        if country not in self._front_distances:
            self._front_distances[country] = self._land_distances(country, self._enemy_land(country))
        return self._front_distances[country]

    def launch_distances(self, country, unit_type):
        """Land steps from each tile to the nearest own tile this one-use weapon can strike from.

        Only enemy land the country sees counts, because the AI strikes nothing else.
        """
        key = (country, unit_type)
        if key not in self._launch_distances:
            visible = self.visible_provinces(country)
            targets = frozenset(tile for tile in self._enemy_land(country) if visible is None or tile in visible)
            weapon = {"type": unit_type, "owner": country}
            starts = [province["id"] for province in self.provs_by_owner.get(country, ())
                      if queries.get_air_targets(self.context, weapon, province, "AIR_ATTACK", candidate_ids=targets)]
            self._launch_distances[key] = self._land_distances(country, starts)
        return self._launch_distances[key]

    def land_entry_ids(self, country):
        """Return land provinces currently legal for this country's pathing.

        Entry depends on the diplomatic snapshot and on the turn-start owner
        marker, both of which stay fixed throughout the AI movement pass.  A
        cached set therefore replaces the same full-map eligibility sweep in
        every movement-planning entry point without changing the canonical
        ``queries.can_land_units_enter`` rule.
        """
        cached = self._land_entry_ids.get(country)
        if cached is None:
            cached = set()
            for representative, ids in self._land_entry_groups():
                if queries.can_land_units_enter(country, representative, self.nation_data):
                    cached.update(ids)
            self._land_entry_ids[country] = cached
        return cached

    def upgrade_target(self, country, unit_type, unit_library, tech_tree):
        """queries.get_upgrade_target for one country's unit type, kept for the turn.

        The answer depends on the country's research levels and the active unit
        library. Neither changes while the AI prepares a turn: research levels
        rise only in turn resolution. Callers pass the active library and tree.
        """
        key = (country, unit_type)
        if key not in self._upgrade_targets:
            research = self.nation_data.get(country, {}).get("research", {})
            self._upgrade_targets[key] = queries.get_upgrade_target(unit_type, research, unit_library, tech_tree)
        return self._upgrade_targets[key]

    def _land_entry_groups(self):
        """Provinces grouped by the three fields can_land_units_enter reads.

        The rule reads only whether a tile is water, its owner and its
        turn-start owner; everything else it consults is about the two
        countries. Every province in a group therefore gets the same answer,
        so land_entry_ids asks the rule once per group, of its first member.
        """
        if self._entry_groups is None:
            groups = {}
            for prov in self.all_provinces:
                owner = prov.get("owner", "Unclaimed")
                key = (queries.is_water_province(prov), owner, prov.get("_turn_start_owner", owner))
                if key not in groups:
                    groups[key] = (prov, [])
                groups[key][1].append(prov["id"])
            self._entry_groups = tuple(groups.values())
        return self._entry_groups

    # ------------------------------------------------------------------
    # Standing
    # ------------------------------------------------------------------

    @property
    def major_powers(self):
        """The countries worth spending a model call on.

        The strongest handful by army, economy and size -- plus everyone whose
        doings a player would see anyway: who they are fighting, who they
        border, and whoever leads a bloc. A great power the player will never
        meet matters less here than the small neighbour they are at war with.
        """
        if self._major_powers is None:
            living = [n for n in self.provs_by_owner
                      if n not in c.UNPLAYABLE_COUNTRIES
                      and isinstance(self.nation_data.get(n), dict)]

            count = int(len(living) * ai_tuning.AI_MAJOR_POWER_FRACTION) + 1
            count = max(ai_tuning.AI_MAJOR_POWER_MIN, min(ai_tuning.AI_MAJOR_POWER_MAX, count))

            ranked = sorted(living, key=lambda n: (
                -(self.military(n) + self.econ_power(n) / c.ECONOMY_POWER_DIVISOR
                  + len(self.provs_by_owner.get(n, ())) * ai_tuning.AI_MAJOR_POWER_PROVINCE_WEIGHT), n))

            notable = set(ranked[:count])
            for name in living:
                if queries.is_faction_leader(name, self.nation_data):
                    notable.add(name)
                for human in self.human_players:
                    if human in queries.get_enemies(name, self.nation_data):
                        notable.add(name)
                    elif human in self.neighbors.get(name, ()):
                        notable.add(name)
            self._major_powers = notable
        return self._major_powers

    # ------------------------------------------------------------------
    # Economy
    # ------------------------------------------------------------------

    @property
    def economies(self):
        """Share one economy sweep across diplomacy and strategic decisions."""
        if self._economies is None:
            self._economies = queries.calculate_all_economies(self.map_data, self.nation_data)
        return self._economies


def build(context):
    """Snapshots the map for this turn's AI passes."""
    world_state = world_for(context)
    total_turns = 0
    time_manager = world_state.time_manager
    if time_manager is not None:
        total_turns = queries.get_total_turns(time_manager)

    return AIWorld(world_state.map_data, world_state.nation_data,
                   world_state.id_to_province, total_turns,
                   human_players=session_for(context).active_players,
                   scenario_settings=world_state.scenario_settings,
                   current_date=time_manager.get_date_string() if time_manager is not None else None,
                   context=context)


def planning_countries(context, world, commanders):
    """The countries to plan orders for: `commanders`, then any other host of their volunteers."""
    countries = dict.fromkeys(commanders)
    for commander in commanders:
        for unit, _ in world.units_by_owner.get(commander, ()):
            if unit.get("volunteer_host"):
                countries.setdefault(queries.unit_planning_country(context, unit))
    return list(countries)


@contextlib.contextmanager
def shared_snapshot(context):
    """Give every AI step of one pass outside a turn the same snapshot, as prepare_turn does in a turn."""
    context.ai_world = build(context)
    try:
        yield
    finally:
        context.ai_world = None


def for_screen(context):
    """This turn's snapshot, or a throwaway one if the caller is outside a turn.

    prepare_turn builds the shared snapshot and clears it again afterwards, so
    an AI pass invoked from anywhere else -- Automate This Turn runs three of
    them straight off a button -- would otherwise find nothing there. Building
    one on the spot costs a sweep, which is still what the code did before the
    cache existed, and keeps every AI entry point callable on its own.
    """
    world = context.ai_world
    return world if world is not None else build(context)
