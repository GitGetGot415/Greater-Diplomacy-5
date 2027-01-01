"""Connected province production and land division supply."""

from collections import defaultdict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass, field, replace
from math import isclose

import data.constants as c
from data import queries
from data.queries.combat_state import is_unit_visible_on_map
from data.queries.geometry import tiles_in_reach
from data.state_access import session_for, world_for


_COMBAT_SUPPLY = ContextVar("combat_supply", default=None)
_ROUTE_PROJECTION_LIMIT = 24
# Forecasts test many blockades of the same few areas, and an area map is small.
_AREA_MAP_LIMIT = 512


def _resources():
    return dict.fromkeys(c.ECON_RESOURCE_KEYS, 0.0)


def _add_resources(total, amounts, scale=1):
    for resource in c.ECON_RESOURCE_KEYS:
        total[resource] += amounts[resource] * scale


def supply_fractions(production, demand, unit_demand):
    # Summing proportional conversion output can land just below a full allotment.
    return tuple(
        1.0 if isclose(fraction, 1.0, rel_tol=1e-12) else fraction
        for fraction in (min(1.0, max(0.0, production[resource] / demand[resource]))
                         if unit_demand[resource] > 0 and demand[resource] > 0 else 1.0
                         for resource in c.ECON_RESOURCE_KEYS)
    )


def supply_fraction(fractions, unit_demand):
    """Share of the unit's Manpower and Materials upkeep covered by supply."""
    manpower, materials, _fuel = fractions
    manpower_demand = unit_demand["manpower"]
    materials_demand = unit_demand["materials"]
    total = manpower_demand + materials_demand
    return (manpower * manpower_demand + materials * materials_demand) / total if total else 1.0


@dataclass(frozen=True)
class SupplyStatus:
    fractions: tuple
    readiness: float

    @classmethod
    def from_fractions(cls, fractions, unit_demand):
        return cls(fractions, supply_fraction(fractions, unit_demand))


def fuel_movement_speed(speed, fuel):
    """Partial fuel unlocks higher speeds only above each exact threshold."""
    if speed <= 1 or fuel >= 1.0:
        return speed
    return 1 + sum(fuel > step / (speed - 1) for step in range(1, speed - 1))


def supply_unit_key(unit):
    return unit.get("unit_id") or id(unit)


@dataclass
class SupplyArea:
    production: dict = field(default_factory=_resources)
    demand: dict = field(default_factory=_resources)


@dataclass
class SupplyNetwork:
    province_area: dict = field(default_factory=dict)
    unit_area: dict = field(default_factory=dict)
    areas: dict = field(default_factory=dict)
    production_tiles: dict = field(default_factory=dict)
    contested: dict = field(default_factory=dict)
    allied_supply: dict = field(default_factory=dict)

    def available(self, area_id):
        production = self.areas[area_id].production
        support = self.allied_supply.get(area_id)
        return ({resource: production[resource] + support[resource] for resource in c.ECON_RESOURCE_KEYS}
                if support else production)


@dataclass(eq=False)
class SupplyAreaMap:
    """The supply areas of one passable tile set. The lowest land tile ID in an area is its name."""
    province_area: dict
    names: frozenset
    moved: frozenset = frozenset()  # Tiles whose area a forecast changed, or that gained or lost an area.
    cuts: set | None = None  # Filled by SupplySnapshot.cut_tiles.


def _articulation_tiles(neighbors, areas):
    """Find provinces whose loss splits a route, including alternate sea routes."""
    depth = {}
    low = {}
    cuts = set()
    for root in areas:
        if root in depth:
            continue
        depth[root] = low[root] = 0
        stack = [(root, None, iter(neighbors[root]))]
        children = 0
        while stack:
            tile, parent, edges = stack[-1]
            neighbor = next(edges, None)
            if neighbor is None:
                stack.pop()
                if parent is not None:
                    low[parent] = min(low[parent], low[tile])
                    if parent != root and low[tile] >= depth[parent]:
                        cuts.add(parent)
                continue
            if neighbor == parent or areas.get(neighbor) != areas[tile]:
                continue
            if neighbor in depth:
                low[tile] = min(low[tile], depth[neighbor])
                continue
            if tile == root:
                children += 1
            depth[neighbor] = low[neighbor] = depth[tile] + 1
            stack.append((neighbor, tile, iter(neighbors[neighbor])))
        if children > 1:
            cuts.add(root)
    return cuts


def _divide_surplus(pools, remaining):
    """Allocate one resource by unmet demand, redirecting any excess offers.

    Returns {recipient: amount received} and {pool: {recipient: amount it sent}}.
    """
    capacity = pools
    assigned = defaultdict(dict)
    received = defaultdict(float)
    while pools:
        offers = []
        totals = defaultdict(float)
        for recipients, stock in pools.items():
            demand = sum(remaining[recipient] for recipient in recipients)
            if not demand:
                continue
            budget = min(stock, demand)
            amounts = {recipient: amount for recipient in recipients if (amount := budget * (remaining[recipient] / demand)) > 0}
            for recipient, amount in amounts.items():
                totals[recipient] += amount
            offers.append((recipients, stock, demand, amounts))
        if not totals:
            break
        acceptance = {recipient: min(1.0, remaining[recipient] / amount) for recipient, amount in totals.items()}
        pools = {}
        for recipients, stock, demand, amounts in offers:
            capped = any(acceptance[recipient] < 1.0 for recipient in amounts)
            for recipient, amount in amounts.items():
                used = amount * acceptance[recipient]
                assigned[recipients][recipient] = assigned[recipients].get(recipient, 0.0) + used
            if capped or stock > demand:
                leftover = stock - sum(amount * acceptance[recipient] for recipient, amount in amounts.items())
                if leftover > 0:
                    pools[recipients] = leftover
        for recipient, amount in totals.items():
            used = min(amount, remaining[recipient])
            received[recipient] += used
            remaining[recipient] -= used
    if any(remaining.values()):
        _use_remaining_surplus(capacity, assigned, remaining, received)
    return received, assigned


def _use_remaining_surplus(capacity, assigned, remaining, received):
    """Swap equivalent deliveries if a flexible donor can cover another pocket."""
    donors = defaultdict(list)
    for pool in capacity:
        for recipient in pool:
            donors[recipient].append(pool)
    for start, stock in capacity.items():
        free = stock - sum(assigned[start].values())
        while free > 0:
            previous = {start: ()}
            pending = deque([start])
            destination = None
            while pending and destination is None:
                pool = pending.popleft()
                for recipient in pool:
                    if remaining[recipient] > 0:
                        destination = pool, recipient
                        break
                    for donor in donors[recipient]:
                        used = assigned[donor].get(recipient, 0)
                        if used > 0 and donor not in previous:
                            previous[donor] = pool, recipient, used
                            pending.append(donor)
            if destination is None:
                break
            pool, recipient = destination
            swaps = []
            amount = min(free, remaining[recipient])
            while pool != start:
                earlier, exchange, used = previous[pool]
                swaps.append((earlier, exchange, pool, used))
                amount = min(amount, used)
                pool = earlier
            pool, recipient = destination
            assigned[pool][recipient] = assigned[pool].get(recipient, 0.0) + amount
            received[recipient] += amount
            remaining[recipient] -= amount
            free -= amount
            for earlier, exchange, later, used in swaps:
                assigned[earlier][exchange] = assigned[earlier].get(exchange, 0.0) + amount
                assigned[later][exchange] = used - amount


@dataclass
class SupplyUnit:
    unit: dict
    country: str
    owner: str
    province: int
    demand: dict


class SupplySnapshot:
    """Lazy country networks sharing one indexed view of a phase's world."""

    def __init__(self, context, *, visible_to=None, visible_provinces=None, source=None):
        world = world_for(context)
        self.countries = world.nation_data
        self.visible_to = visible_to
        self.visible_provinces = visible_provinces
        if source is None:
            self.provinces = {province["id"]: province for province in world.map_data.values() if "id" in province}
            self.water = {key for key, province in self.provinces.items() if queries.is_water_province(province)}
            self.sea = {key for key in self.water if self.provinces[key].get("terrain") in c.OCEAN_TERRAINS}
            self.owned_provinces = defaultdict(list)
            self.owned_land = defaultdict(list)
            for key, province in self.provinces.items():
                owner = province.get("owner")
                self.owned_provinces[owner].append(key)
                if key not in self.water:
                    self.owned_land[owner].append(key)
            self.neighbors = {
                key: tuple(neighbor for neighbor in province.get("neighbors", ()) if neighbor in self.provinces
                           and ((key in self.water) == (neighbor in self.water)
                                or self.provinces[neighbor if key in self.water else key].get("is_coastal", False)))
                for key, province in self.provinces.items()
            }
            self.occupied = tuple(key for key, province in self.provinces.items() if province.get("units"))
            self.production = queries.ProvinceProduction(self.countries, context)
            self.income_conversions = {}
            self.access_grantors = defaultdict(set)
            self.land_access = {}
            self.country_enemies = {}
            self.allies = {}
            self.members = {}
            self.open_tiles = {}
            self.unit_facts = {}
            self.area_maps = {}
            self.area_changes = {}
        else:
            self.provinces = source.provinces
            self.water = source.water
            self.sea = source.sea
            self.owned_provinces = source.owned_provinces
            self.owned_land = source.owned_land
            self.neighbors = source.neighbors
            self.occupied = source.occupied
            self.production = source.production
            self.income_conversions = source.income_conversions
            # Access, enemies and supply-sharing groups read only diplomacy,
            # which fog does not hide, so every view of one phase shares them.
            self.access_grantors = source.access_grantors
            self.land_access = source.land_access
            self.country_enemies = source.country_enemies
            self.allies = source.allies
            self.members = source.members
            self.open_tiles = source.open_tiles
            # Owners, types and health do not depend on the viewer either.
            self.unit_facts = source.unit_facts
            # The exact passable tile set is the key. Each view still finds its
            # own blockades and calculates its own production and demand.
            self.area_maps = source.area_maps
            self.area_changes = source.area_changes
        self.occupants = {}
        self.visible_units = {}
        self.estimated_output = {}
        self.estimated_production = None
        self.land_units = defaultdict(lambda: defaultdict(list))
        self.unit_data = {}
        self.networks = {}
        self.domestic_networks = {}
        self.accessible = {}
        self.country_areas = {}
        self.outputs = {}
        self.supply_tiles = {}
        self.donor_sources = {}
        self.share_sources = {}
        self.route_projections = {}
        library = queries.get_unit_library(context)
        for key in self.occupied:
            province = self.provinces[key]
            facts, display_owners = self._unit_facts(context, key, province, library)
            # Every unit here would fail the hidden-tile check below.
            if (visible_to is not None and visible_provinces is not None
                    and key not in visible_provinces and visible_to not in display_owners):
                continue
            occupants = set()
            for unit, owner, display_owner, draws_supply, base_stats in facts:
                if display_owner != visible_to and visible_to is not None:
                    if visible_provinces is not None and key not in visible_provinces:
                        continue
                    if not queries.is_unit_visible_to(unit, visible_to, province, self.countries):
                        continue
                occupants.add(owner)
                self.visible_units.setdefault(key, []).append(unit)
                if not draws_supply:
                    continue
                identity = supply_unit_key(unit)
                existing = source.unit_data.get(identity) if source is not None else None
                if visible_provinces is not None and display_owner != visible_to:
                    demand = queries.get_unit_upkeep(base_stats, unit=unit)
                else:
                    demand = existing.demand if existing else queries.get_live_unit_upkeep(unit, library, self.countries)
                self.land_units[owner][key].append(identity)
                self.unit_data[identity] = SupplyUnit(unit, owner, display_owner, key, demand)
            if occupants:
                self.occupants[key] = occupants

    def _unit_facts(self, context, key, province, library):
        """Viewer-independent facts for a tile's living units, and their display owners.

        Each fact is (unit, combat owner, display owner, draws land supply,
        base stats). Views of one phase share them. Each view still reads the
        tile's current roster, because loading air cargo takes ground units
        off a tile partway through the AI's movement pass, so a changed roster
        rebuilds the tile's facts. A unit's owner, type and health do not
        change during the pass.
        """
        units = province.get("units", ())
        roster = tuple(map(id, units))
        cached = self.unit_facts.get(key)
        if cached is not None and cached[0] == roster:
            return cached[1], cached[2]
        session = session_for(context)
        player_unit = session.player_unit
        facts = []
        for unit in units:
            if unit.get("health", 0) <= 0:
                continue
            owner = queries.get_unit_combat_owner(unit)
            display_owner = unit.get("owner")
            if owner == "TACTICAL_HIDDEN" and unit is player_unit:
                owner = display_owner = session.player_country
            unit_type = unit.get("type", "")
            stats = library.get(unit_type, {})
            base_stats = library.get(queries.get_base_unit_type(unit), stats)
            draws_supply = not (owner not in self.countries or key in self.water or stats.get("air_role")
                                or base_stats.get("air_role") or base_stats.get("naval_unit") or unit.get("naval_unit")
                                or unit_type.startswith("Convoy"))
            facts.append((unit, owner, display_owner, draws_supply, base_stats))
        # The roster's ids stay valid while the cached facts hold the units.
        entry = roster, tuple(facts), frozenset(fact[2] for fact in facts)
        self.unit_facts[key] = entry
        return entry[1], entry[2]

    def income_conversions_for(self, country, recaptured=None):
        owned = self.owned_provinces.get(country, ())
        if recaptured and any(owner == country or self.provinces[key]["owner"] == country for key, owner in recaptured.items()):
            provinces = [self.provinces[key] for key in owned if key not in recaptured]
            provinces.extend(dict(self.provinces[key], owner=owner, units=()) for key, owner in recaptured.items() if owner == country)
            return self.production.income_conversions_by_province(country, provinces)
        if country not in self.income_conversions:
            self.income_conversions[country] = self.production.income_conversions_by_province(country, (self.provinces[key] for key in owned))
        return self.income_conversions[country]

    def _permitted_land_owners(self, country):
        if country not in self.land_access:
            if not self.access_grantors:
                for owner, record in self.countries.items():
                    for grantee in record.get("military_access", ()) if isinstance(record, dict) else ():
                        self.access_grantors[grantee].add(owner)
            with queries.diplomacy_snapshot(freeze_access=False):
                owners = queries.passage_owners(country, self.countries, self.access_grantors)
            self.land_access[country] = {owner for owner in owners.difference(c.OWNERLESS_OWNERS) if isinstance(self.countries.get(owner), dict)}
        return self.land_access[country]

    def _traversable(self, country):
        if country in self.accessible:
            return self.accessible[country]
        enemies = self._enemies(country)
        open_tiles = self._open_tiles(country)
        blocked = set()
        for key, occupants in self.occupants.items():
            hostiles = enemies & occupants
            if not hostiles or key not in open_tiles:
                continue
            if key not in self.water:
                owner = self.provinces[key]["owner"]
                # The owner's side must still oppose every hostile blocker on land.
                defenders = [member for member in occupants & queries.friendly_countries_view(owner, self.countries)
                             if key in self.land_units.get(member, {})]
                if all(any(hostile in self._enemies(member) for member in defenders) for hostile in hostiles):
                    continue
            blocked.add(key)
        self.accessible[country] = open_tiles - blocked
        return self.accessible[country]

    def _open_tiles(self, country):
        """Land the country may enter and every sea tile, before visible blockers.

        Reads only diplomacy and ownership, so the views of one phase share it.
        """
        if country not in self.open_tiles:
            land = {key for owner in self._permitted_land_owners(country) for key in self.owned_land.get(owner, ())}
            self.open_tiles[country] = frozenset(land | self.sea)
        return self.open_tiles[country]

    def _enemies(self, country):
        if country not in self.country_enemies:
            self.country_enemies[country] = set(queries.get_enemies(country, self.countries))
        return self.country_enemies[country]

    def _sharing_members(self, country):
        if not self.allies:
            links = {member: set() for member in self.countries}
            for recipient in self.countries:
                friendly = queries.friendly_countries_view(recipient, self.countries) & self.countries.keys()
                donors = {donor for donor in friendly - self._enemies(recipient) - {recipient}
                          if recipient not in self._enemies(donor)}
                self.allies[recipient] = donors
                for donor in donors:
                    links[recipient].add(donor)
                    links[donor].add(recipient)
            for start in links:
                if start in self.members:
                    continue
                group = {start}
                pending = [start]
                while pending:
                    new = links[pending.pop()] - group
                    group.update(new)
                    pending.extend(new)
                for member in group:
                    self.members[member] = tuple(sorted(group))
        return self.members.get(country, (country,))

    def _domestic_network(self, country):
        if country not in self.domestic_networks:
            self.domestic_networks[country] = self._build_network(country)
        return self.domestic_networks[country]

    def for_country(self, country):
        if country not in self.networks:
            members = self._sharing_members(country)
            networks = {member: self._domestic_network(member) for member in members}
            if len(members) > 1:
                self.share_sources[members] = self._sharing_sources(networks, changed=())
                networks = self._settle_supply(networks, self.share_sources[members])
            self.networks.update(networks)
        return self.networks[country]

    def _sharing_sources(self, networks, changed=None):
        """Group donor output by the areas that can reach its producing tiles.

        `changed` names the donors whose output or reach differs from the live
        networks. The other donors keep their live groups.
        """
        sources = {}
        if len(networks) > 1:
            for donor in networks:
                if changed is None or donor in changed:
                    sources.update(self._donor_sources(donor, networks))
                    continue
                if donor not in self.donor_sources:
                    self.donor_sources[donor] = self._donor_sources(donor, {member: self._domestic_network(member) for member in networks})
                sources.update(self.donor_sources[donor])
        return sources

    def _donor_sources(self, donor, networks):
        sources = defaultdict(_resources)
        network = networks[donor]
        recipients = [(member, recipient.province_area) for member, recipient in networks.items()
                      if donor in self.allies[member]]
        if not recipients:
            return sources
        own = network.province_area
        # Countries with the same access share one area map. Tiles in the same
        # areas of every map have the same recipients, so resolve those once.
        maps = list({id(areas): areas for _, areas in recipients}.values())
        totals = {}
        for tile, output in network.production_tiles.items():
            signature = (own[tile], *[areas.get(tile) for areas in maps])
            if signature not in totals:
                reachable = tuple((member, areas[tile]) for member, areas in recipients if tile in areas)
                totals[signature] = sources[donor, own[tile], reachable] if reachable else None
            total = totals[signature]
            if total is not None:
                _add_resources(total, output)
        return sources

    def _allocate_allied_supply(self, networks, sources):
        additions = {member: defaultdict(_resources) for member in networks}
        for resource in c.ECON_RESOURCE_KEYS:
            remaining = {(member, area_id): area.demand[resource] - area.production[resource]
                         for member, network in networks.items() for area_id, area in network.areas.items()
                         if area.demand[resource] > area.production[resource]}
            if not remaining:
                continue
            pools = defaultdict(float)
            for (donor, area_id, reachable), output in sources.items():
                area = networks[donor].areas[area_id]
                gross = area.production[resource]
                spare = gross - area.demand[resource]
                if spare > 0 and output[resource] > 0:
                    recipients = tuple(recipient for recipient in reachable if recipient in remaining)
                    if recipients:
                        # Domestic upkeep reserves the same share of production at each source.
                        pools[recipients] += spare * (output[resource] / gross)
            received, _assigned = _divide_surplus(pools, remaining)
            for (member, area_id), amount in received.items():
                additions[member][area_id][resource] = amount
        return {member: replace(network, allied_supply=additions[member]) for member, network in networks.items()}

    def _settle_supply(self, networks, sources):
        if not sources:
            return networks
        settled = self._allocate_allied_supply(networks, sources)
        receiving = {recipient for _, _, recipients in sources for recipient in recipients}
        for member, network in networks.items():
            for group, choices in network.contested.values():
                if not any((member, area_id) in receiving for area_id in choices):
                    continue
                current = settled[member]
                origin = current.unit_area[group[0]]
                best = settled
                best_score = self._group_supply_score(group, current.available(origin), current.areas[origin].demand)
                for destination in choices:
                    if destination == origin:
                        continue
                    moved = self._move_supply_group(current, group, origin, destination)
                    candidate = self._allocate_allied_supply({**settled, member: moved}, sources)
                    projected = candidate[member]
                    score = self._group_supply_score(group, projected.available(destination), projected.areas[destination].demand)
                    if score > best_score:
                        best = candidate
                        best_score = score
                settled = best
        return settled

    def with_supply_drops(self, flights):
        """A view of this snapshot after transports move their base provinces' output.

        Each flight is (country, base province, target province). Output travels
        along connected flights of one country, so a stop passes it onward. The
        stops share it by unmet demand. The base area loses exactly what the
        target areas receive.
        """
        if not flights:
            return self
        view = copy(self)
        view.networks = self.networks.copy()
        for members in {self._sharing_members(country) for country, _base, _target in flights}:
            view.networks.update(self._deliver_supply_drops(members, [flight for flight in flights if flight[0] in members]))
        return view

    def _deliver_supply_drops(self, members, flights):
        routes = defaultdict(set)
        for country, base, target in flights:
            routes[country, base].add(target)
        landings = sorted({target for _country, _base, target in flights})
        networks = {member: self._with_landing_areas(member, self._domestic_network(member), landings) for member in members}
        networks = self._settle_supply(networks, self._sharing_sources(networks))
        recipients = {(country, base): self._supply_drop_recipients(networks, routes, country, base) for country, base in routes}

        sent = defaultdict(_resources)
        delivered = defaultdict(_resources)
        for resource in c.ECON_RESOURCE_KEYS:
            # Allied supply that already arrives by land or sea lowers the need.
            remaining = {(member, area_id): area.demand[resource] - available
                         for member, network in networks.items() for area_id, area in network.areas.items()
                         if area.demand[resource] > (available := network.available(area_id)[resource])}
            pools = defaultdict(float)
            stocks = defaultdict(list)
            for (country, base), areas in recipients.items():
                stock = networks[country].production_tiles.get(base, {}).get(resource, 0)
                needy = tuple(area for area in areas if area in remaining)
                if stock > 0 and needy:
                    pools[needy] += stock
                    stocks[needy].append((country, base, stock))
            received, assigned = _divide_surplus(pools, remaining)
            for area, amount in received.items():
                delivered[area][resource] = amount
            for needy, amounts in assigned.items():
                share = min(1.0, sum(amounts.values()) / pools[needy])
                for country, base, stock in stocks[needy]:
                    sent[country, base][resource] = stock * share

        for (country, base), amounts in sent.items():
            network = networks[country]
            tiles = {**network.production_tiles, base: network.production_tiles[base].copy()}
            _add_resources(tiles[base], amounts, -1)
            networks[country] = replace(self._with_production(network, network.province_area[base], amounts, -1), production_tiles=tiles)
        for (member, area_id), amounts in delivered.items():
            networks[member] = self._with_production(networks[member], area_id, amounts)
        # Allies share again, because a base may no longer have the surplus it gave them.
        return self._settle_supply(networks, self._sharing_sources(networks))

    def _supply_drop_recipients(self, networks, routes, country, base):
        """Supply areas that one base's output can reach, except areas that already hold the base."""
        stops = {tile for tile, _steps in tiles_in_reach([base], lambda tile: routes.get((country, tile), ()))} - {base}
        areas = set()
        for member, network in networks.items():
            if member != country and country not in self.allies[member]:
                continue
            for stop in stops:
                divisions = self.land_units.get(member, {}).get(stop)
                area_id = network.province_area.get(stop, network.unit_area.get(divisions[0]) if divisions else None)
                if area_id is not None and area_id != network.province_area.get(base):
                    areas.add((member, area_id))
        return tuple(sorted(areas))

    def _with_landing_areas(self, member, network, landings):
        """Add a separate area for each landing tile whose divisions have no supply area."""
        for tile in landings:
            divisions = self.land_units.get(member, {}).get(tile)
            if not divisions or tile in network.province_area or divisions[0] in network.unit_area:
                continue
            area = SupplyArea()
            for identity in divisions:
                _add_resources(area.demand, self.unit_data[identity].demand)
            network = replace(network, province_area={**network.province_area, tile: tile}, areas={**network.areas, tile: area},
                              unit_area={**network.unit_area, **dict.fromkeys(divisions, tile)})
        return network

    @staticmethod
    def _with_production(network, area_id, amounts, scale=1):
        production = network.areas[area_id].production.copy()
        _add_resources(production, amounts, scale)
        return replace(network, areas={**network.areas, area_id: replace(network.areas[area_id], production=production)})

    def _move_supply_group(self, network, group, origin, destination):
        areas = network.areas.copy()
        for area_id, direction in ((origin, -1), (destination, 1)):
            area = areas[area_id]
            demand = area.demand.copy()
            for identity in group:
                _add_resources(demand, self.unit_data[identity].demand, direction)
            areas[area_id] = replace(area, demand=demand)
        return replace(network, areas=areas, unit_area={**network.unit_area, **dict.fromkeys(group, destination)})

    def demand_projection(self, country, demand):
        """Forecast booked demand changes with the same allied allocation as the live network."""
        network = self.for_country(country)
        if all(area.demand == demand[area_id] for area_id, area in network.areas.items()):
            return network
        areas = {area_id: replace(area, demand=demand[area_id]) if area.demand != demand[area_id] else area
                 for area_id, area in network.areas.items()}
        members = self._sharing_members(country)
        sources = self.share_sources.get(members)
        if not sources:
            return replace(network, areas=areas)
        networks = {member: self.networks[member] for member in members}
        networks[country] = replace(network, areas=areas)
        return self._allocate_allied_supply(networks, sources)[country]

    def _route_projection(self, country, closed, opened, recaptured=None):
        members = self._sharing_members(country)
        recaptured = recaptured or {}
        affected_owners = set(recaptured.values()) | {self.provinces[tile]["owner"] for tile in recaptured}
        changes = {}
        for member in members:
            accessible = self._traversable(member)
            unavailable = closed.get(member, set())
            removed = unavailable & accessible
            added = opened.get(member, set()) - accessible - unavailable
            if removed or added or member in affected_owners:
                changes[member] = frozenset(removed), frozenset(added)
        if not changes:
            return self.for_country(country)
        key = members, tuple(changes.items()), tuple(sorted(recaptured.items()))
        if key not in self.route_projections:
            settled = self._project_routes(country, members, changes, recaptured, affected_owners)
            if len(self.route_projections) >= _ROUTE_PROJECTION_LIMIT:
                del self.route_projections[next(iter(self.route_projections))]
            self.route_projections[key] = settled
        return self.route_projections[key][country]

    def _project_routes(self, country, members, changes, recaptured, affected_owners):
        """Settle the group's supply again, and rebuild only the networks that the changed routes affect."""
        networks = {member: self._domestic_network(member) for member in members}
        areas = {member: self._changed_areas(member, removed, added) for member, (removed, added) in changes.items()}
        moved = frozenset().union(*{change.moved for change in areas.values()})
        rebuilt = {member for member, change in areas.items()
                   if member in affected_owners or not self._supply_tiles(member).isdisjoint(change.moved)}
        donors = {member for member in members if member in rebuilt or not moved.isdisjoint(self.owned_land.get(member, ()))}
        if not donors:
            # Every division and every producing tile keeps its area, so the settled supply stays the same.
            self.for_country(country)
            return {member: self._with_changed_areas(self.networks[member], areas.get(member)) for member in members}
        for member, change in areas.items():
            networks[member] = (self._build_network(member, change, recaptured=recaptured) if member in rebuilt
                                else self._with_changed_areas(networks[member], change))
        return self._settle_supply(networks, self._sharing_sources(networks, donors))

    def _supply_tiles(self, member):
        """Tiles whose supply area decides a country's own production and demand."""
        if member not in self.supply_tiles:
            divisions = self.land_units.get(member, {})
            areas = self._domestic_network(member).province_area
            # A division without its own area chooses one next to it.
            beside = {near for tile in divisions if tile not in areas for near in self.neighbors[tile]}
            self.supply_tiles[member] = beside.union(divisions, self.owned_land.get(member, ()))
        return self.supply_tiles[member]

    @staticmethod
    def _with_changed_areas(network, change):
        if change is None or not change.moved:
            return network
        areas = {name: network.areas[name] if name in network.areas else SupplyArea() for name in change.names}
        return replace(network, province_area=change.province_area, areas=areas)

    def _occupation_closures(self, country, tiles, occupier):
        return {member: tiles for member in self._sharing_members(country)
                if member == country or occupier in self._enemies(member)}

    def land_projection(self, country, *, block=(), occupier=None, reopen=None):
        """Forecast hostile occupation and hypothetical recapture of land."""
        blocked = self.provinces.keys() & (set(block) - self.water)
        closed = self._occupation_closures(country, blocked, occupier)
        opened = {}
        recaptured = {tile: owner for tile, owner in (reopen or {}).items() if tile in self.provinces and tile not in self.water}
        if recaptured:
            for member in self._sharing_members(country):
                permitted = self._permitted_land_owners(member)
                opened[member] = {tile for tile, owner in recaptured.items() if owner in permitted}
                closed[member] = closed.get(member, set()) | (recaptured.keys() - opened[member])
        return self._route_projection(country, closed, opened, recaptured)

    def land_supply_after_capture(self, country, captures, arrivals, *, block=()):
        """Project supply for ground units at their proposed landing provinces.

        `block` is land that hostile units will occupy meanwhile, as in land_projection.
        """
        arrivals = tuple(arrivals)
        view = copy(self)
        view.unit_data = self.unit_data.copy()
        view.land_units = self.land_units.copy()
        locations = defaultdict(list, self.land_units.get(country, {}))
        view.land_units[country] = locations
        view.networks = {}
        view.route_projections = {}
        view.share_sources = {}
        view.domestic_networks = self.domestic_networks.copy()
        view.domestic_networks.pop(country, None)
        view.supply_tiles = self.supply_tiles.copy()
        view.supply_tiles.pop(country, None)

        library = queries.get_unit_library(self.production.context)
        for tile, unit in arrivals:
            identity = supply_unit_key(unit)
            previous_identity = identity if identity in self.unit_data else id(unit)
            current = self.unit_data.get(previous_identity)
            if current is not None:
                remaining = [key for key in locations[current.province] if key != previous_identity]
                if remaining:
                    locations[current.province] = remaining
                else:
                    del locations[current.province]
                data = replace(current, province=tile)
            else:
                demand = queries.get_live_unit_upkeep(unit, library, self.countries)
                data = SupplyUnit(unit, country, unit["owner"], tile, demand)
            locations[tile] = [*locations[tile], identity]
            view.unit_data[identity] = data

        network = view.land_projection(country, block=block, reopen=captures)
        return tuple(view.status(unit, network=network) for _, unit in arrivals)

    def sea_projection(self, country, *, block=(), reopen=(), blocker=None, departing=None):
        """Recalculate supply under hypothetical sea occupations or clearances."""
        blocked = self.sea.intersection(block)
        cleared = self.sea.intersection(reopen)
        if not blocked and not cleared and not departing:
            return self.for_country(country)
        members = self._sharing_members(country)
        closed = self._occupation_closures(country, blocked, blocker)
        opened = defaultdict(set)
        departing = departing or {}
        changes = cleared | (self.sea & departing.keys())
        enemies = self._enemies(country)
        for tile in changes:
            leaving = departing.get(tile, ())
            remaining = {queries.get_unit_combat_owner(unit) for unit in self.visible_units.get(tile, ()) if id(unit) not in leaving}
            if tile in cleared:
                remaining.difference_update(enemies)
            for member in members:
                if not remaining & self._enemies(member):
                    opened[member].add(tile)
        return self._route_projection(country, closed, opened)

    def _estimate_province_output(self, key):
        if key not in self.visible_provinces:
            return c.BASE_YIELDS
        if key not in self.estimated_output:
            province = dict(self.provinces[key], units=self.visible_units.get(key, ()))
            self.estimated_output[key] = self._foreign_production().total_output(province)
        return self.estimated_output[key]

    def _foreign_production(self):
        if self.estimated_production is None:
            # Use visible province contents and public wars with default national multipliers.
            self.estimated_production = queries.ProvinceProduction(
                {owner: {"at_war_with": queries.get_enemies(owner, self.countries)} for owner in self.countries}, self.production.context)
        return self.estimated_production

    def neighboring_areas(self, network, tile):
        """Supply areas reachable by one land or sea edge."""
        return {network.province_area[neighbor] for neighbor in self.neighbors.get(tile, ()) if neighbor in network.province_area}

    def _area_map(self, country):
        """The areas of a country's passable tiles. Countries with the same access share one map."""
        if country in self.country_areas:
            return self.country_areas[country]
        passable = self._traversable(country)
        if passable not in self.area_maps:
            province_area = {}
            names = []
            # Traverse each component once. A deterministic tile ID names the component.
            for start in sorted(passable - self.sea):
                if start in province_area:
                    continue
                names.append(start)
                for tile, _steps in tiles_in_reach([start], self.neighbors.get, can_enter=passable.__contains__):
                    province_area[tile] = start
            self.area_maps[passable] = SupplyAreaMap(province_area, frozenset(names))
        self.country_areas[country] = self.area_maps[passable]
        return self.country_areas[country]

    def cut_tiles(self, country):
        """The tiles whose loss splits one of a country's supply areas. Countries that share an area map share the search."""
        area_map = self._area_map(country)
        if area_map.cuts is None:
            area_map.cuts = _articulation_tiles(self.neighbors, area_map.province_area)
        return area_map.cuts

    def _changed_areas(self, country, removed, added):
        """A country's areas after tiles close or open, found from the tiles around the change.

        Links between tiles must work in both directions.
        """
        current = self._area_map(country)
        key = current, removed, added
        if key not in self.area_changes:
            areas = current.province_area.copy()
            before = {}
            self._close_tiles(areas, removed, before)
            if added:
                self._join_opened_tiles(areas, self._traversable(country) - removed, added, before)
            moved = frozenset(tile for tile, name in before.items() if areas.get(tile) != name)
            # The tile that names an area is always in that area.
            names = {name for tile in moved for name in (before[tile], areas.get(tile)) if name is not None}
            names = (current.names - names).union(name for name in names if areas.get(name) == name)
            if len(self.area_changes) >= _AREA_MAP_LIMIT:
                del self.area_changes[next(iter(self.area_changes))]
            self.area_changes[key] = SupplyAreaMap(areas, names, moved)
        return self.area_changes[key]

    def _close_tiles(self, areas, removed, before):
        """Take tiles out of their areas and name the parts that remain."""
        edges = defaultdict(set)
        for tile in removed:
            if tile in areas:
                before[tile] = areas.pop(tile)
                edges[before[tile]].add(tile)
        for area_id, closed in edges.items():
            starts = sorted({near for tile in closed for near in self.neighbors[tile] if near in areas})
            parts = self._separated_parts(areas, starts)
            if area_id not in areas or any(area_id in part for part in parts):
                # The rest of the area lost the tile that named it.
                separated = set().union(*parts)
                parts.append({tile for tile, name in areas.items() if name == area_id and tile not in separated})
            for part in parts:
                if area_id not in part:
                    self._name_area(areas, part, min(part - self.sea, default=None), before)

    def _separated_parts(self, areas, starts):
        """Search from every start in turn until one search remains. Return the parts of the searches that ended."""
        parts = {start: [start] for start in starts}
        waiting = {start: deque((start,)) for start in starts}
        found = {start: start for start in starts}  # {tile: the search that found it}
        joined = {}
        ended = set()
        while len(waiting) > 1:
            for search in tuple(waiting):
                if search not in waiting or len(waiting) < 2:
                    continue
                if not waiting[search]:
                    del waiting[search]
                    ended.add(search)
                    continue
                for near in self.neighbors[waiting[search].popleft()]:
                    if near not in areas:
                        continue
                    if near not in found:
                        found[near] = search
                        parts[search].append(near)
                        waiting[search].append(near)
                        continue
                    other = found[near]
                    while other in joined:
                        other = joined[other]
                    if other != search:
                        joined[other] = search
                        ended.discard(other)
                        parts[search].extend(parts[other])
                        waiting[search].extend(waiting.pop(other, ()))
        return [set(parts[search]) for search in ended]

    def _join_opened_tiles(self, areas, passable, added, before):
        """Join opened tiles to every area they touch."""
        for start in sorted(added):
            if start in areas:
                continue
            part = {start}
            touched = set()
            pending = [start]
            while pending:
                for near in self.neighbors[pending.pop()]:
                    if near in areas:
                        touched.add(areas[near])
                    # Sea that touches no land has no area until an opened tile connects it.
                    elif near not in part and (near in added or near in passable):
                        part.add(near)
                        pending.append(near)
            name = min(touched.union(part - self.sea), default=None)
            touched.discard(name)
            if touched:
                part.update(tile for tile, area_id in areas.items() if area_id in touched)
            self._name_area(areas, part, name, before)

    @staticmethod
    def _name_area(areas, tiles, name, before):
        """Name one area. Tiles without a name have no area, because they touch no land."""
        for tile in tiles:
            before.setdefault(tile, areas.get(tile))
            if name is None:
                areas.pop(tile, None)
            else:
                areas[tile] = name

    def _recaptured_output(self, country, key, estimated):
        if estimated and key not in self.visible_provinces:
            return c.BASE_YIELDS
        producer = self._foreign_production() if estimated else self.production
        return producer.total_output(dict(self.provinces[key], owner=country, units=()))

    def _build_network(self, country, area_map=None, *, recaptured=None):
        if area_map is None:
            area_map = self._area_map(country)
        province_area = area_map.province_area
        network = SupplyNetwork(province_area=province_area, areas={name: SupplyArea() for name in area_map.names})
        estimated = self.visible_provinces is not None and country != self.visible_to
        # A fog-limited view estimates foreign production without private conversion rates.
        conversions = {} if estimated else self.income_conversions_for(country, recaptured)
        # A recapture can change every conversion of its owner. Other forecasts keep each province's output.
        shared = estimated or conversions is self.income_conversions.get(country)
        outputs = self.outputs.setdefault(country, {}) if shared else {}
        land_units = self.land_units.get(country, {})
        recaptured = recaptured or {}
        producing = [key for key in self.owned_land.get(country, ()) if key not in recaptured]
        producing.extend(key for key, owner in recaptured.items() if owner == country)
        for key in producing:
            if (area_id := province_area.get(key)) is None:
                continue
            production = None if key in recaptured else outputs.get(key)
            if production is None:
                if key in recaptured:
                    production = self._recaptured_output(country, key, estimated)
                else:
                    production = self._estimate_province_output(key) if estimated else self.production.total_output(self.provinces[key])
                if (conversion := conversions.get(key)) is not None:
                    production = {resource: production[resource] + conversion[resource] for resource in c.ECON_RESOURCE_KEYS}
                if key not in recaptured:
                    outputs[key] = production
            network.production_tiles[key] = production
            _add_resources(network.areas[area_id].production, production)
        for key, identities in land_units.items():
            if (area_id := province_area.get(key)) is not None:
                for identity in identities:
                    network.unit_area[identity] = area_id
                    _add_resources(network.areas[area_id].demand, self.unit_data[identity].demand)

        # Units on blocked or hostile land may draw from one neighboring area.
        # Their presence alone does not connect the areas.
        for key in sorted(land_units):
            if key in network.province_area:
                continue
            choices = self.neighboring_areas(network, key)
            if not choices:
                continue
            group = land_units[key]
            if len(choices) > 1:
                network.contested[key] = group, tuple(sorted(choices))
            extra = _resources()
            for identity in group:
                _add_resources(extra, self.unit_data[identity].demand)

            def score(area_id):
                area = network.areas[area_id]
                demand = {resource: area.demand[resource] + extra[resource] for resource in c.ECON_RESOURCE_KEYS}
                return self._group_supply_score(group, area.production, demand)

            best = max(sorted(choices), key=score)
            _add_resources(network.areas[best].demand, extra)
            network.unit_area.update(dict.fromkeys(group, best))
        return network

    def _group_supply_score(self, group, production, demand):
        readiness = 0.0
        speed = 0
        for identity in group:
            data = self.unit_data[identity]
            fractions = supply_fractions(production, demand, data.demand)
            readiness += supply_fraction(fractions, data.demand)
            speed += fuel_movement_speed(data.unit.get("speed", 1), fractions[2])
        return readiness, speed

    def fractions(self, unit, *, network=None):
        identity = supply_unit_key(unit)
        data = self.unit_data.get(identity)
        if data is None:
            return None
        demand = data.demand
        if network is None:
            network = self.for_country(data.country)
        area_id = network.unit_area.get(identity)
        return supply_fractions(network.available(area_id), network.areas[area_id].demand, demand) if area_id is not None else tuple(
            0.0 if demand[resource] else 1.0 for resource in c.ECON_RESOURCE_KEYS)

    def status(self, unit, *, network=None):
        fractions = self.fractions(unit, network=network)
        if fractions is None:
            return None
        return SupplyStatus.from_fractions(fractions, self.unit_data[supply_unit_key(unit)].demand)

    def visible_supply_units(self, viewer, visible_provinces):
        return {identity: data.unit for identity, data in self.unit_data.items()
                if is_unit_visible_on_map(data.unit, viewer, self.provinces[data.province], self.countries, visible_provinces)}

    def player_summary(self, player, visible_provinces, previous=None):
        """Share authoritative coverage for visible units, filling older owner-only projections."""
        previous = previous or {}
        return {identity: previous[identity] if identity in previous else self.fractions(unit)
                for identity, unit in self.visible_supply_units(player, visible_provinces).items()
                if isinstance(identity, str)}


@contextmanager
def combat_supply(supply):
    """Keep each phase's supply inputs scoped to that combat or forecast."""
    token = _COMBAT_SUPPLY.set(supply)
    try:
        yield
    finally:
        _COMBAT_SUPPLY.reset(token)


def unit_supply_multiplier(unit):
    # Tactical sub-units and simulated combat copies carry their parent's value.
    if "_supply_multiplier" in unit:
        return unit["_supply_multiplier"]
    supply = _COMBAT_SUPPLY.get()
    status = unit_supply_status(supply, unit)
    return status.readiness if status is not None else 1.0


def unit_movement_speed(unit, *, supply=None):
    """Campaign movement allowance from the same supply ratios as combat."""
    speed = unit.get("speed", c.DEFAULT_UNIT_SPD)
    if speed <= 1:
        return speed
    if supply is None:
        supply = _COMBAT_SUPPLY.get()
    status = unit_supply_status(supply, unit)
    return fuel_movement_speed(speed, status.fractions[2]) if status is not None else speed


def supply_combat_profile(unit):
    return dict(unit, _supply_multiplier=unit_supply_multiplier(unit))


def freeze_combat_supply(context, *, snapshot=None):
    """Fix every division's supply for the coming phases. A snapshot from earlier in the turn keeps its own world."""
    if snapshot is None:
        snapshot = SupplySnapshot(context)
    return {identity: snapshot.status(data.unit) for identity, data in snapshot.unit_data.items()}


def apply_supply_attrition(context, supply_drops=()):
    snapshot = SupplySnapshot(context).with_supply_drops(supply_drops)
    # Resolve all rates before changing upkeep demand through HP loss.
    losses = [(data, data.unit["health"] * c.SUPPLY_ATTRITION_RATE * (1.0 - snapshot.status(data.unit).readiness))
              for data in snapshot.unit_data.values()]
    for data, loss in losses:
        if loss > 0:
            queries.apply_unit_health_loss(data.unit, loss, tile=data.province)


def _planned_supply_projection(context, projection, viewer, visible, flights):
    """Add the viewer's planned supply drops to the host's coverage.

    The host's values already read hidden blockades and foreign production. Apply
    only the change that the drops make in the viewer's own estimate.
    """
    before = SupplySnapshot(context, visible_to=viewer, visible_provinces=visible)
    after = before.with_supply_drops(flights)
    planned = dict(projection)
    for identity, data in before.unit_data.items():
        if identity in planned:
            changes = zip(planned[identity], before.fractions(data.unit), after.fractions(data.unit))
            planned[identity] = tuple(min(1.0, max(0.0, known + new - old)) for known, old, new in changes)
    return planned


def prepare_presentation_supply(context, *, orders_only=False):
    """Resolve supply at a presentation boundary so drawing only reads values.

    The values include the supply drops the viewer has planned, before any
    interception. If only orders changed, the values stay valid while the
    planned drops stay the same.
    """
    projection = getattr(context, "player_supply_projection", None)
    viewer = queries.get_viewing_country(context)
    flights = [] if context.session.is_editor else queries.supply_drop_flights(context, viewer)
    if orders_only and context._supply_presentation_drops == (viewer, flights):
        return
    context._supply_presentation_drops = viewer, flights
    context._supply_presentation = {}
    context._movement_speed_presentation = {}
    if context.session.is_editor:
        return
    if projection is not None:
        if flights:
            visible, _ = queries.get_map_fog_visibility(context)
            projection = _planned_supply_projection(context, projection, viewer, visible, flights)
        # The host sends per-resource coverage. The local upkeep rules supply the weights.
        world = world_for(context)
        library = queries.get_unit_library(context)
        units = {identity: unit for province in world.map_data.values() for unit in province.get("units", ())
                 if (identity := supply_unit_key(unit)) in projection}
        statuses = {identity: SupplyStatus.from_fractions(projection[identity], queries.get_live_unit_upkeep(unit, library, world.nation_data))
                    for identity, unit in units.items()}
    else:
        snapshot = SupplySnapshot(context).with_supply_drops(flights)
        visible, _ = queries.get_map_fog_visibility(context)
        units = snapshot.visible_supply_units(viewer, visible)
        statuses = {identity: snapshot.status(unit) for identity, unit in units.items()}
    context._supply_presentation = statuses
    context._movement_speed_presentation = {identity: unit_movement_speed(unit, supply=statuses) for identity, unit in units.items()}


def presentation_supply(context):
    """The cached supply view for units visible to the player."""
    return getattr(context, "_supply_presentation", None) or {}


def presentation_move_speed(context, unit):
    speeds = getattr(context, "_movement_speed_presentation", {})
    return speeds.get(supply_unit_key(unit), unit.get("speed", c.DEFAULT_UNIT_SPD))


def unit_supply_status(supply, unit):
    if supply is None:
        return None
    return supply.get(supply_unit_key(unit)) if isinstance(supply, dict) else supply.status(unit)


def normalize_supply_projection(value):
    """Read only complete unit ratios from a player snapshot."""
    if not isinstance(value, dict):
        return {}
    return {identity: tuple(ratios) for identity, ratios in value.items()
            if isinstance(identity, str) and isinstance(ratios, (list, tuple))
            and len(ratios) == len(c.ECON_RESOURCE_KEYS)
            and all(isinstance(ratio, (float, int)) and 0 <= ratio <= 1 for ratio in ratios)}
