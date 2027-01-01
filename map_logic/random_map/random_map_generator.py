"""Starting countries, buildings, and armies for a random scenario."""

import random

from data.state_access import world_for
import data.constants as c
from data import queries
from map_logic.ai import ai_construction


def randomize_all_provinces(context, settings):
    world_state = world_for(context)
    playable_countries = [name for name in world_state.nation_data if queries.is_playable(name, world_state.nation_data)]
    land_provinces = [p for p in world_state.map_data.values() if not queries.is_water_province(p)]
    if not land_provinces or not playable_countries: return

    # Wipe existing map data clean
    for prov in land_provinces:
        prov.update({"owner": "Unclaimed", "cores": [], "resources": {}, "buildings": [], "units": []})

    provinces = _large_landmasses(world_state, land_provinces, settings.get("island_filter_size", c.RANDOM_SCENARIO_DEFAULT_ISLAND_FILTER))
    if not provinces: return

    random.shuffle(playable_countries)
    countries = playable_countries[:min(settings["countries"], len(provinces))]
    _assign_land(world_state, provinces, countries, expand=not settings.get("single_tile_start", c.RANDOM_SCENARIO_SINGLE_TILE_START))
    _add_bordering_cores(world_state, provinces, countries)

    # Every country starts with the technology of the start year.
    research = queries.get_time_appropriate_research(settings["year"], context=context)
    for country in countries:
        world_state.nation_data[country]["research"] = research.copy()

    buildings = _StartingBuildings(context, research)
    buildings.scatter(provinces, settings.get("resource_chance", c.RANDOM_SCENARIO_DEFAULT_RESOURCE_CHANCE))
    owned = {country: [p for p in provinces if p["owner"] == country] for country in countries}
    for country in countries:
        if owned[country]:
            buildings.guarantee_minimum(owned[country])

    if c.RANDOM_SCENARIO_SPAWN_UNITS:
        economies = queries.calculate_all_economies(world_state.map_data, world_state.nation_data, context=context)
        for country in countries:
            if owned[country] and economies.get(country):
                _spawn_army(context, country, owned[country], economies[country]["total_inc"], buildings)

    context.show_feedback(f"Randomized {settings['countries']} countries for {settings['year']}.")


def _large_landmasses(world_state, land_provinces, minimum_size):
    """The provinces of every landmass that has at least this many connected provinces."""
    kept = []
    visited = set()
    land_ids = set(p["id"] for p in land_provinces)
    for prov in land_provinces:
        if prov["id"] in visited: continue
        landmass = [world_state.id_to_province[tile] for tile, _steps in queries.tiles_in_reach(
            [prov["id"]], queries.map_neighbors(world_state.id_to_province), can_enter=land_ids.__contains__)]
        visited.update(p["id"] for p in landmass)
        if len(landmass) >= minimum_size:
            kept.extend(landmass)
    return kept


def _assign_land(world_state, provinces, countries, *, expand):
    """Give each country one random province. With `expand`, the countries then grow in turns until no land is left."""
    unassigned = set(p["id"] for p in provinces)
    frontiers = {country: [] for country in countries}

    def claim(country, tile):
        province = world_state.id_to_province[tile]
        province["owner"] = country
        province["cores"] = [country]
        unassigned.remove(tile)
        frontiers[country].extend(neighbor for neighbor in province.get("neighbors", []) if neighbor in unassigned)

    for country in countries:
        claim(country, random.choice(list(unassigned)))

    while expand and unassigned:
        expanded = False
        for country in countries:
            frontiers[country] = frontier = [tile for tile in frontiers[country] if tile in unassigned]
            if frontier:
                claim(country, frontier.pop(random.randint(0, len(frontier) - 1)))
                expanded = True

        # No country can walk to the land that is left.
        if not expanded:
            tile = random.choice(list(unassigned))
            claim(random.choice(countries), tile)


def _add_bordering_cores(world_state, provinces, countries):
    """Each country also gets cores on the foreign and unclaimed land next to it."""
    for country in countries:
        for prov in [p for p in provinces if p.get("owner") == country]:
            for neighbor in _foreign_land_neighbors(world_state, prov, country):
                if country not in neighbor.setdefault("cores", []):
                    neighbor["cores"].append(country)


def _foreign_land_neighbors(world_state, province, country):
    for tile in province.get("neighbors", []):
        neighbor = world_state.id_to_province.get(tile)
        if neighbor and neighbor.get("owner") != country and not queries.is_water_province(neighbor):
            yield neighbor


class _StartingBuildings:
    """The factories and recruitment centers that the starting research allows, from worst to best.

    An empty list means that the scenario disabled them, so the countries start without any.
    """

    def __init__(self, context, research):
        self.library = queries.get_building_library(context)
        self.factories = [c.DEFAULT_STARTING_FACTORY] if research.get("basic_factory", 0) > 0 else []
        self.factories += [f"Factory Lvl {level}" for level in range(1, research.get("factory", 0) + 1)]
        self.recruitment = ["Basic Recruitment Center"] if research.get("basic_recruitment", 0) > 0 else []
        self.recruitment += [f"Recruitment Building Lvl {level}" for level in range(1, research.get("recruitment_buildings", 0) + 1)]

    def add_factory(self, province):
        """Add a random factory. Every factory gets a recruitment center if the country can build one."""
        province.setdefault("buildings", []).append(random.choice(self.factories))
        if self.recruitment:
            province["buildings"].append(random.choice(self.recruitment))

    def scatter(self, provinces, resource_chance):
        """Give out random resources and factories."""
        for prov in provinces:
            if random.random() < resource_chance:
                resource = random.choice(list(c.NATURAL_RESOURCE_OUTPUTS))
                prov["resources"] = {resource: random.randint(20, 200)}
            if self.factories and random.random() < 0.10:
                self.add_factory(prov)

    def guarantee_minimum(self, owned_provs):
        """Give one country its minimum number of factories, and one of the best of each building."""
        with_factory = [prov for prov in owned_provs if any("Factory" in b for b in prov["buildings"])]
        target_count = min(c.RANDOM_SCENARIO_MIN_FACTORIES, len(owned_provs)) if self.factories else 0
        while len(with_factory) < target_count:
            prov = random.choice([p for p in owned_provs if p not in with_factory])
            self.add_factory(prov)
            with_factory.append(prov)

        for choices in (self.factories, self.recruitment):
            if choices and with_factory and not any(choices[-1] in p["buildings"] for p in with_factory):
                prov = random.choice(with_factory)
                prov["buildings"] = queries.buildings_after_adding(prov["buildings"], choices[-1], self.library)


def _choose_army(context, country, income, navy_target):
    """Returns (unit names that the country can sustain, number of ships)."""
    countries = world_for(context).nation_data
    library = queries.get_unit_library(context)
    research = countries[country].get("research", {})
    infantry = queries.get_highest_infantry(countries[country], queries.get_tech_tree(context), library, context=context)
    tank = queries.get_best_offensive_unit(research, library, context=context)
    ship = queries.get_best_naval_unit(research, library, context=context)
    infantry_per_tank = max(1, int(income["manpower"] / max(1.0, income["materials"]) * c.RANDOM_SCENARIO_INFANTRY_PER_TANK))

    budget = {resource: income[resource] * c.AI_UPKEEP_TARGETS[resource] for resource in c.ECON_RESOURCE_KEYS}
    used = dict.fromkeys(budget, 0)
    army = []
    counts = {"infantry": 0, "tank": 0, "ship": 0}

    def buy(name):
        upkeep = queries.get_unit_upkeep(library.get(name, {}))
        if any(used[resource] + upkeep[resource] > budget[resource] for resource in budget):
            return False
        for resource in used:
            used[resource] += upkeep[resource]
        army.append(name)
        counts["ship" if name == ship else "tank" if name == tank else "infantry"] += 1
        return True

    for _ in range(500):
        # Ground troops come first. A scenario can disable a type of unit, so each step needs the unit to exist.
        if counts["infantry"] < c.RANDOM_SCENARIO_MIN_INFANTRY and infantry:
            choice = infantry
        elif counts["ship"] < navy_target and ship:
            choice = ship
        elif tank and counts["infantry"] / max(1, counts["tank"]) > infantry_per_tank:
            choice = tank
        else:
            choice = infantry or tank or ship
        # Infantry takes the place of a tank or a ship that costs too much.
        if not choice or not (buy(choice) or choice != infantry and infantry and buy(infantry)):
            break

    # Every country gets at least one unit, if there is a unit that it can build.
    fallback = infantry or tank or ship
    if not army and fallback:
        army.append(fallback)
    return army, counts["ship"]


def _spawn_army(context, country, owned_provs, income, buildings):
    """Buy one country's army within its upkeep limits and spread it over the borders."""
    world_state = world_for(context)
    library = queries.get_unit_library(context)
    borders = [prov for prov in owned_provs if any(_foreign_land_neighbors(world_state, prov, country))]
    coasts = [prov for prov in owned_provs
              if prov.get("is_coastal", False) and queries.borders_ocean(prov, world_state.id_to_province)]

    # The starting fleet uses the rule-based AI's warship target for this coastline.
    army, ship_count = _choose_army(context, country, income, ai_construction.naval_need(len(borders), len(coasts)))

    # Ships need a factory on a coast.
    if ship_count > 0 and coasts and buildings.factories and not any(queries.has_basic_factory(p) for p in coasts):
        buildings.add_factory(coasts[0])

    # A country on an isolated island has no land borders.
    borders = borders or owned_provs
    random.shuffle(borders)
    random.shuffle(coasts)
    placed = {True: 0, False: 0}
    for name in army:
        is_naval = library.get(name, {}).get("naval_unit", False)
        sites = coasts if is_naval else borders
        # A ship without an ocean coast does not spawn.
        if sites:
            province = sites[placed[is_naval] % len(sites)]
            placed[is_naval] += 1
            province.setdefault("units", []).append(queries.create_unit_dict(name, country, library, world_state.nation_data))
