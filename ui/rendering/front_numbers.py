"""Find the frontlines of a recorded turn and the number of soldiers on each side.

A front is a group of nearby borders between the land of two sides at war. A
side is a faction, or one country without a faction.
"""

import math
from collections import defaultdict

from data import queries
from ui.rendering import country_names

#: How many provinces behind the border a unit can be and still count.
FRONT_DEPTH = 2
#: A front with fewer provinces, counting both sides, has no numbers.
MIN_FRONT_PROVINCES = 4
#: The height of a number, as a share of the length of its front.
HEIGHT_SHARE = 1 / 7
#: The smallest and largest height, as shares of the map width.
MIN_HEIGHT, MAX_HEIGHT = 1 / 110, 1 / 45
#: The distance between the numbers of the two sides, in number heights.
SIDE_GAP = 1.5
#: The width of a character, as a share of its height.
CHARACTER_WIDTH = 0.5


def soldiers_text(soldiers):
    return f"{round(soldiers):,}"


class _Turn:
    """The land, countries, and units of one turn."""

    def __init__(self, world, owners, units, nations):
        self.world = world
        self.nations = nations
        self.land = {province["id"]: province for province in world.map_data.values()
                     if not queries.is_water_province(province)}
        self.owners = {province["id"]: owners[color] for color, province in world.map_data.items()}
        self.units = {world.map_data[color]["id"]: placed for color, placed in units.items() if placed}
        self.sides = {}

    def side(self, country):
        """The faction of a country, or the country itself."""
        if country not in self.sides:
            self.sides[country] = queries.get_country_faction_id(self.nations, country) or country
        return self.sides[country]

    def at_war(self, first, second):
        return any(two in self.nations.get(one, {}).get("at_war_with", ()) for one, two in ((first, second), (second, first)))

    def neighbors(self, province):
        """The land provinces next to a province."""
        return [near for near in self.land[province].get("neighbors", ()) if near in self.land]

    def near(self, sources, steps):
        """Return {province: number} for the land within some steps. sources is {province: number}."""
        found, edge = dict(sources), list(sources)
        for _step in range(steps):
            reached = []
            for province in edge:
                for neighbor in self.neighbors(province):
                    if neighbor not in found:
                        found[neighbor] = found[province]
                        reached.append(neighbor)
            edge = reached
        return found


def _fronts(turn):
    """Return each front as {side: its border provinces}, largest first."""
    borders = defaultdict(lambda: defaultdict(set))
    for province in turn.land:
        owner = turn.owners[province]
        for neighbor in turn.neighbors(province):
            other = turn.owners[neighbor]
            if owner != other and turn.side(owner) != turn.side(other) and turn.at_war(owner, other):
                borders[frozenset((turn.side(owner), turn.side(other)))][turn.side(owner)].add(province)
    fronts = []
    for border in borders.values():
        waiting = set().union(*border.values())
        while waiting:
            # One province between two parts of a border does not split the front.
            group = edge = {min(waiting)}
            while edge:
                edge = turn.near(dict.fromkeys(edge), 2).keys() & waiting - group
                group = group | edge
            waiting -= group
            if len(group) >= MIN_FRONT_PROVINCES:
                fronts.append({side: provinces & group for side, provinces in border.items()})
    return sorted(fronts, key=lambda front: (-sum(map(len, front.values())), sorted(map(sorted, front.values()))))


def _soldiers(turn, fronts):
    """Return the soldiers of each side on each front as {(front number, side): soldiers}.

    A unit counts for the closest front of its side only.
    """
    soldiers = defaultdict(float)
    for side in {side for front in fronts for side in front}:
        sources = {}
        for number, front in enumerate(fronts):
            if side in front:
                for province in set().union(*front.values()):
                    sources.setdefault(province, number)
        for province, number in turn.near(sources, FRONT_DEPTH).items():
            for unit in turn.units.get(province, ()):
                owner = unit.get("owner")
                enemies = {turn.owners[border] for other, provinces in fronts[number].items() if other != side for border in provinces}
                if turn.side(owner) == side and any(turn.at_war(owner, enemy) for enemy in enemies):
                    soldiers[number, side] += queries.get_unit_soldiers(unit)
    return soldiers


def _place_numbers(turn, front):
    """Return {side: the label fields of its number}. The two numbers are parallel, one on each side of the border."""
    world = turn.world
    first_x = turn.land[min(set().union(*front.values()))]["center"][0]

    def center(province):
        x, y = turn.land[province]["center"]
        if world.loop_map:
            # Put the front together where it crosses the edge of the map.
            x = (x - first_x + world.map_w / 2) % world.map_w - world.map_w / 2 + first_x
        return x, y

    shape = country_names.label_shape([center(province) for provinces in front.values() for province in provinces])
    height = max(MIN_HEIGHT * world.map_w, min(shape["length"] * HEIGHT_SHARE, MAX_HEIGHT * world.map_w))
    middles = {}
    for side, provinces in front.items():
        # The border and the land behind it.
        own = [center(province) for province in turn.near(dict.fromkeys(provinces), 1) if turn.side(turn.owners[province]) == side]
        middles[side] = [sum(values) / len(own) for values in zip(*own)]
    angle = math.radians(-shape["angle"])
    along, across = (math.cos(angle), math.sin(angle)), (-math.sin(angle), math.cos(angle))

    def distance(side, direction):
        return sum((middle - start) * part for middle, start, part in zip(middles[side], (shape["cx"], shape["cy"]), direction))

    lower, upper = sorted(front, key=lambda side: distance(side, across))
    places = {}
    for side, sign in ((lower, -1), (upper, 1)):
        off = sign * max(sign * distance(side, across), height * SIDE_GAP / 2)
        x, y = (start + along_part * distance(side, along) + across_part * off
                for start, along_part, across_part in zip((shape["cx"], shape["cy"]), along, across))
        places[side] = {**shape, "cx": x % world.map_w if world.loop_map else x, "cy": y, "thickness": height}
    return places


def _overlap(world, first, second):
    """Tell if two numbers are on top of each other. A row of points stands for each number."""
    def points(blob):
        length = len(soldiers_text(blob["soldiers"])) * CHARACTER_WIDTH * blob["thickness"]
        angle, count = math.radians(-blob["angle"]), math.ceil(length / blob["thickness"]) + 1
        for number in range(count):
            place = (number / (count - 1) - 0.5) * length
            yield blob["cx"] + place * math.cos(angle), blob["cy"] + place * math.sin(angle)

    others = list(points(second))
    for x, y in points(first):
        for other_x, other_y in others:
            dx = abs(x - other_x)
            if world.loop_map:
                dx = min(dx % world.map_w, -dx % world.map_w)
            if math.hypot(dx, y - other_y) < (first["thickness"] + second["thickness"]) / 2:
                return True
    return False


def front_blobs(world, owners, units, nations):
    """Return a label for each side of each front, with the fields of country_names.landmass_blobs and soldiers.

    owners and units have the owner and the units of each province color. owner in
    a label is the side and its enemy, so a number moves only along its own front.
    A front without soldiers has no labels. If the numbers of two fronts would
    overlap, only the front with more soldiers has labels.
    """
    turn = _Turn(world, owners, units, nations)
    fronts = _fronts(turn)
    soldiers = _soldiers(turn, fronts)
    totals = [sum(soldiers[number, side] for side in front) for number, front in enumerate(fronts)]
    blobs = []
    # The sort keeps the largest front first where the totals are equal.
    for number in sorted(range(len(fronts)), key=lambda number: -totals[number]):
        if totals[number] < 1:
            break
        front, labels = fronts[number], []
        for side, place in _place_numbers(turn, front).items():
            enemy = next(other for other in front if other != side)
            labels.append({"owner": (side, enemy), **place, "count": len(front[side]), "soldiers": soldiers[number, side]})
        if not any(_overlap(world, label, blob) for label in labels for blob in blobs):
            blobs.extend(labels)
    return blobs
