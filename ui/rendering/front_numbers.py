"""Find the frontlines of the recorded turns, and draw the number of soldiers on each side at any time between them.

A front is a group of nearby borders between the land of two sides at war, or a
landing: troops in enemy land, away from the land of their own side. A small
beachhead near a larger front of its side has no numbers. A side is a faction,
or one country without a faction. The two numbers of a front share one angle and
keep their distance, so they turn with the front together. The size of the
larger number follows the length of the front. The side with fewer soldiers has
a smaller one. A side between two close fronts has one number for both. The
flags of the countries on a side can follow its number. The area of a flag
follows the share of the soldiers that its country has there.
"""

import math
from collections import defaultdict
from functools import lru_cache
from types import SimpleNamespace

import numpy as np
import pygame

import data.constants as c
from data import queries
from ui.rendering import capture_spread, country_names
from ui.rendering.font_manager import fonts
from ui.widgets import flag_icons

#: How many provinces behind the border a unit can be and still count.
FRONT_DEPTH = 2
#: Borders and landings of the same two sides are one front if they are this many provinces apart, on both sides.
JOIN_DISTANCE = 2
#: If a front breaks into parts, they stay one front while they are at most this many provinces apart, on both sides.
KEEP_DISTANCE = 4
#: Parts of a border that are this close on one side only are also one front if one has less than this share of the
#: soldiers of the other.
SMALL_PART = 0.1
#: A front has no numbers if it lasts at most this many turns, and its start and its end are both in the recording.
#: The player can change this value.
SHORT_TURNS = 1
#: A beachhead holds at most this many provinces. It has no numbers if a front between the same two sides, with more
#: soldiers of its side, is at most this many provinces away over land.
BEACHHEAD_LAND = 3
BEACHHEAD_DISTANCE = 4
#: A front with four times the length has numbers of twice the height. This is the height for a front as long as the map
#: is wide, and the smallest height, as shares of the map width.
HEIGHT_SCALE = 0.065
MIN_HEIGHT = 1 / 200
#: The smallest number of a side, as a share of the number of the other side.
SMALLEST_SIDE = 0.5
#: Two fronts of a side share one number for it if the space between their numbers is at most this many number heights.
#: They share it until the space is larger than the second value.
SHARE_GAP, SPLIT_GAP = 0.5, 1.5
#: Where the numbers of two fronts overlap, both get this much smaller in each step, down to this share of their full height.
SHRINK_STEP = 0.9
SHARED_SIZE = 0.6
#: A front does not get smaller for one with a height of less than this share of its own height.
SMALL_FRONT = 0.5
#: Then the front with fewer soldiers moves to the closest free place, up to this distance in smallest heights.
#: Without a free place it gets smaller again, down to MIN_HEIGHT.
MAX_MOVE = 7
#: The distance between the numbers of the two sides, in number heights.
SIDE_GAP = 1.5
#: The width of a character, as a share of its height.
CHARACTER_WIDTH = 0.5
#: The height of the flag of a country with all soldiers of a side, and the space around flags, in number heights.
FLAGS_HEIGHT = 0.8
FLAG_GAP = 0.1
#: The smallest flag, as a share of this height.
SMALLEST_FLAG = 0.35
#: How often to push the numbers of close fronts apart in one picture.
PUSH_ROUNDS = 8

# The values of a front: its middle, its direction in degrees, the height of its numbers, and for each
# side the place of the number along and across the front, and the soldiers.
# The first side is always at the larger place across the front.
X, Y, DIRECTION, HEIGHT = range(4)
SIDE_VALUES = ((4, 5, 6), (7, 8, 9))
SOLDIERS = [values[2] for values in SIDE_VALUES]


#: The borders of a war can move this many turns before its first recorded turn: a turn for a country that is attacked and
#: loses land in one turn, and the time that smooth borders are early.
MAX_LEAD = 1 + capture_spread.MAX_SHIFT


def fade_opacity(position, start, end, fade):
    """Return how visible something is, from 0 to 1. It starts to appear at its start, and to disappear at its end."""
    if position < start or position >= end + fade:
        return 0
    if not fade:
        return 1
    return max(0, min(1, (min(position, end) - start) / fade) - max(0, position - end) / fade)


def recorded_time(turn, _starts, _involves):
    """The border time without moving borders. See FrontNumbers.at."""
    return turn


def soldiers_text(soldiers):
    return f"{round(soldiers):,}"


def _flag_heights(countries, soldiers):
    """Return the height of the flag of each country, in number heights. soldiers is {country: soldiers} of a side."""
    total = sum(soldiers.values())
    return [FLAGS_HEIGHT * max(SMALLEST_FLAG, math.sqrt(soldiers.get(country, 0) / total if total else 1 / len(countries)))
            for country in countries]


def _flag_places(soldiers, soldiers_after, share):
    """Return the places of the flags beside a number, and the full width that they need, in number heights.

    soldiers is {country: soldiers} on the shown turn, and soldiers_after on the
    turn after it. share is the part of the time between them that is over. Each
    place is (left, top, width, height), from the right end and the top of the
    number.
    """
    sizes = list(zip(_flag_heights(soldiers, soldiers), _flag_heights(soldiers, soldiers_after)))
    # Small flags share a column. It has space for their largest sizes, so flags change their column only on a turn.
    columns = []
    for number, size in enumerate(sizes):
        column = next((column for column in columns
                       if sum(max(sizes[other]) + FLAG_GAP / 2 for other in column) + max(size) <= 1), None)
        if column is None:
            columns.append(column := [])
        column.append(number)
    places, left = {}, 0
    for column in columns:
        heights = [sizes[number][0] * (1 - share) + sizes[number][1] * share for number in column]
        widths = [height * c.FLAG_SIZE[0] / c.FLAG_SIZE[1] for height in heights]
        left += FLAG_GAP
        top = (1 - sum(heights) - FLAG_GAP / 2 * (len(column) - 1)) / 2
        for number, width, height in zip(column, widths, heights):
            places[number] = left + (max(widths) - width) / 2, top, width, height
            top += height + FLAG_GAP / 2
        left += max(widths)
    return [places[number] for number in range(len(sizes))], left


def _add_soldiers(groups):
    """Add several {country: soldiers} together. The countries keep their order."""
    result = {}
    for countries in groups:
        for country, soldiers in countries.items():
            result[country] = result.get(country, 0) + soldiers
    return result


class _Turn:
    """The land, countries, and units of one turn."""

    def __init__(self, world, owners, units, nation_data, soldiers_per_manpower=None):
        self.world = world
        self.soldiers_per_manpower = soldiers_per_manpower
        self.nation_data = nation_data
        self.land = {province["id"]: province for province in world.map_data.values()
                     if not queries.is_water_province(province)}
        self.owners = {province["id"]: owners[color] for color, province in world.map_data.items()}
        self.units = {world.map_data[color]["id"]: placed for color, placed in units.items() if placed}
        self.sides = {}
        self.lands = {}

    def side(self, country):
        """The faction of a country, or the country itself."""
        if country not in self.sides:
            self.sides[country] = queries.get_country_faction_id(self.nation_data, country) or country
        return self.sides[country]

    def at_war(self, first, second):
        return any(two in self.nation_data.get(one, {}).get("at_war_with", ()) for one, two in ((first, second), (second, first)))

    def neighbors(self, province):
        """The land provinces next to a province."""
        return [near for near in self.land[province].get("neighbors", ()) if near in self.land]

    def own_land(self, province):
        """Return the land around a province that its side holds without a gap."""
        if province not in self.lands:
            side = self.side(self.owners[province])
            found = edge = {province}
            while edge:
                edge = {near for one in edge for near in self.neighbors(one) if self.side(self.owners[near]) == side} - found
                found = found | edge
            self.lands.update(dict.fromkeys(found, found))
        return self.lands[province]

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

    def soldiers(self, provinces, countries):
        """Return {country: soldiers} for those of these countries that have soldiers in these provinces."""
        soldiers = defaultdict(float)
        for province in provinces:
            for unit in self.units.get(province, ()):
                if unit.get("owner") in countries:
                    soldiers[unit["owner"]] += queries.get_unit_soldiers(unit, self.soldiers_per_manpower)
        return {country: number for country, number in soldiers.items() if number}


def _same_land(turn, one, other):
    """Return whether two provinces are in the same land of their side. A small piece of land does not count as another one."""
    lands = turn.own_land(one), turn.own_land(other)
    return lands[0] is lands[1] or min(map(len, lands)) <= BEACHHEAD_LAND


def _find_fronts(turn):
    """Return every front of a turn. Each list in a front has one entry for each side."""
    # The parts of a border are pairs of provinces, one of each side. A landing is one province for both sides.
    borders = defaultdict(set)
    landings = defaultdict(lambda: defaultdict(set))
    for province in turn.land:
        owner = turn.owners[province]
        for neighbor in turn.neighbors(province):
            other = turn.owners[neighbor]
            if (owner != other and turn.side(owner) != turn.side(other) and turn.at_war(owner, other)
                    and turn.side(owner) < turn.side(other)):
                borders[turn.side(owner), turn.side(other)].add((province, neighbor))
        for unit in turn.units.get(province, ()):
            other = unit.get("owner")
            if (other != owner and turn.side(owner) != turn.side(other) and turn.at_war(owner, other)
                    and queries.get_unit_soldiers(unit)):
                landings[tuple(sorted((turn.side(owner), turn.side(other))))][province].add(other)
    for sides, provinces in landings.items():
        at_border = turn.near(dict.fromkeys(set().union(*borders[sides])), JOIN_DISTANCE)
        borders[sides] |= {(province, province) for province in provinces.keys() - at_border.keys()}
    fronts = []
    for sides, waiting in borders.items():
        close = {province: turn.near({province: None}, JOIN_DISTANCE).keys() for province in set().union(*waiting)}
        while waiting:
            # A short gap does not split a front, but a country between two parts of a border does. A side that attacks
            # from two separate lands also has two fronts.
            group = edge = {min(waiting)}
            while edge:
                edge = {pair for pair in waiting - group if any(
                    all(place in close[other] and _same_land(turn, place, other) for place, other in zip(pair, before)) for before in edge)}
                group = group | edge
            waiting = waiting - group
            provinces = [set(own) for own in zip(*group)]
            # In a landing, the side without land has only units.
            owners = [{country for province in own for country in {turn.owners[province], *landings[sides][province]}
                       if turn.side(country) == side}
                      for side, own in zip(sides, provinces)]
            # A member of a faction can be neutral in this war.
            fighters = [{country for country in turn.nation_data if turn.side(country) == side
                         and any(turn.at_war(country, enemy) for enemy in enemies)}
                        for side, enemies in zip(sides, reversed(owners))]
            fronts.append(SimpleNamespace(sides=list(sides), provinces=provinces, owners=owners, fighters=fighters, before=None,
                                          joins=None, land=turn.near(dict.fromkeys(set().union(*group)), FRONT_DEPTH).keys()))
    return fronts


def _larger_beside(turn, front, others):
    """Return the front with the most soldiers of these that is between the same two sides, and close to a front on one side."""
    close = {side: turn.near(dict.fromkeys(provinces), JOIN_DISTANCE).keys() for side, provinces in zip(front.sides, front.provinces)}
    return max((other for other in others if set(other.sides) == set(front.sides)
                and any(close[side] & provinces for side, provinces in zip(other.sides, other.provinces))),
               key=lambda other: sum(other.soldiers), default=None)


def _take_in(main, front):
    """Make a front a part of another one between the same two sides."""
    order = 1 if main.sides == front.sides else -1
    for name in ("provinces", "owners", "fighters"):
        setattr(main, name, [own | others for own, others in zip(getattr(main, name), getattr(front, name)[::order])])
    main.land |= front.land


def _join_small_parts(turn, fronts):
    """Return the fronts, with each small part of a border joined to the larger front beside it. The soldiers are counted before."""
    smallest_first = sorted(fronts, key=lambda front: sum(front.soldiers))
    joined = set()
    for number, front in enumerate(smallest_first):
        main = _larger_beside(turn, front, smallest_first[number + 1:])
        if main and sum(front.soldiers) < SMALL_PART * sum(main.soldiers):
            joined.add(id(front))
            _take_in(main, front)
    return [front for front in fronts if id(front) not in joined]


def _origin(front, before, earlier):
    """Return the front of the turn before that this front was a part of, or None. earlier has the fronts of that turn.

    Its border was close to the border of that front then, in the same land of its two sides.
    """
    origins = [old for old in earlier if set(old.sides) == set(front.sides) and all(
        own & old.land & set().union(*(before.own_land(province) for province in set().union(*old.provinces))) for own in front.provinces)]
    return max(origins, key=lambda old: len(old.land & front.land), default=None)


def _keep_parts_together(turn, fronts, before, earlier):
    """Return the fronts, with the parts of one front of the turn before as one front while they are close.

    A pocket that is cut off stays a part of its front. Fronts that started
    separately stay separate, also if they are as close as these parts.
    """
    kept = []
    for front in fronts:
        front.origin = _origin(front, before, earlier)
        close = {side: turn.near(dict.fromkeys(provinces), KEEP_DISTANCE).keys() for side, provinces in zip(front.sides, front.provinces)}
        separate = []
        for other in kept:
            if front.origin and other.origin is front.origin and all(close[side] & provinces for side, provinces in zip(other.sides, other.provinces)):
                _take_in(front, other)
                front.beachhead = False
            else:
                separate.append(other)
        kept = [*separate, front]
    return kept


def _link_turns(turns, fronts):
    """Link the fronts of all turns, and count their soldiers."""
    earlier = []
    for turn, found in zip(turns, fronts):
        for front in found:
            front.before = front.joins = None
        _link_fronts(earlier, found)
        _count_soldiers(turn, found)
        earlier = found


def _short_fronts(fronts, short_turns):
    """Return the id of each front that starts and ends in the recording, and lasts at most this many turns."""
    short = set()
    for number, (found, after) in enumerate(zip(fronts, fronts[1:])):
        continued = {id(front.before) for front in after}
        for ended in found:
            if id(ended) not in continued:
                turns = [ended]
                while turns[-1].before:
                    turns.append(turns[-1].before)
                # A front of the first turn can be older than the recording.
                if len(turns) <= min(short_turns, number):
                    short.update(map(id, turns))
    return short


def _without_short_fronts(turn, fronts, short):
    """Return the fronts without the short ones. Each becomes a part of the front beside it, if there is one."""
    kept = [front for front in fronts if id(front) not in short]
    for front in fronts:
        main = _larger_beside(turn, front, kept) if id(front) in short else None
        if main:
            _take_in(main, front)
    return kept


def _link_fronts(old, new):
    """Find the front that each new one continues. They share the most land, and countries on both sides.

    The border of one is also in the land of the other. If only the land behind
    two borders is shared, they are different fronts, so a number does not move
    from one to the other. An old front that another one takes in joins the new
    front, if its border is still there on both sides.
    """
    close = []
    for new_index, front in enumerate(new):
        for old_index, before in enumerate(old):
            for step in (1, -1):
                if all(before_side == side or before_fighters & fighters for before_side, before_fighters, side, fighters in zip(
                        before.sides, before.fighters, front.sides[::step], front.fighters[::step])):
                    shared = len(front.land & before.land)
                    if any(one.land & provinces for one, two in ((before, front), (front, before)) for provinces in two.provinces):
                        close.append((-shared, old_index, new_index, step))
                    break
    used = set()
    for _shared, old_index, new_index, step in sorted(close):
        front = new[new_index]
        if front.before is None and old_index not in used:
            used.add(old_index)
            front.before, front.step = old[old_index], step
            for name in ("sides", "provinces", "owners", "fighters"):
                setattr(front, name, getattr(front, name)[::step])
    for _shared, old_index, new_index, step in sorted(close):
        before, front = old[old_index], new[new_index]
        # The sides of the two fronts can have a different order.
        order = step * front.step if front.before else 1
        if (front.before and old_index not in used and before.joins is None
                and all(mine & others for mine, others in zip(before.provinces, front.provinces[::order]))):
            before.joins = front, order


def _count_soldiers(turn, fronts):
    """Set the soldiers of each side, and of each country there. A unit counts for the closest front of its side only."""
    largest_first = sorted(fronts, key=lambda front: -sum(map(len, front.provinces)))
    for front in fronts:
        front.soldiers, front.countries = [0, 0], [{}, {}]
    for side in {side for front in fronts for side in front.sides}:
        own_fronts = [front for front in largest_first if side in front.sides]
        sources = {}
        for number, front in enumerate(own_fronts):
            for province in set().union(*front.provinces):
                sources.setdefault(province, number)
        areas = defaultdict(list)
        for province, number in turn.near(sources, FRONT_DEPTH).items():
            areas[number].append(province)
        for number, area in areas.items():
            front = own_fronts[number]
            place = front.sides.index(side)
            soldiers = turn.soldiers(area, front.fighters[place])
            front.soldiers[place] = sum(soldiers.values())
            # A country with land at the border is also there without soldiers. An integrated puppet has the flag of its master.
            flags = dict.fromkeys((queries.get_integrated_overlord(country, turn.nation_data) for country in front.owners[place]), 0)
            for country, number in soldiers.items():
                master = queries.get_integrated_overlord(country, turn.nation_data)
                flags[master] = flags.get(master, 0) + number
            # The flags keep their order, so they do not change places each turn.
            earlier = [country for country in front.before.countries[place] if country in flags] if front.before else []
            new = sorted(flags.keys() - set(earlier), key=lambda country: (-flags[country], country))
            front.countries[place] = {country: flags[country] for country in earlier + new}


def _landing_land(turn, front, main, place):
    """Return the land of a small landing of one side of a front, or nothing if it is not one.

    There is no way over its own land to the main front, where its side has more
    soldiers.
    """
    side = front.sides[place]
    if side not in main.sides:
        return set()
    main_place = main.sides.index(side)
    if front.soldiers[place] >= main.soldiers[main_place]:
        return set()
    # Troops that hold no land yet are in the provinces of the front.
    held = set().union(*(turn.own_land(province) for province in front.provinces[place]
                         if turn.side(turn.owners[province]) == side)) or front.provinces[place]
    return set() if len(held) > BEACHHEAD_LAND or held & main.provinces[main_place] else held


def _is_beachhead(turn, front, main, place):
    """Return whether one side of a front only has a landing at the coast, near a larger front between the same sides."""
    return (set(front.sides) == set(main.sides)
            and any(near not in turn.land for province in _landing_land(turn, front, main, place)
                    for near in turn.land[province].get("neighbors", ()))
            and not set().union(*main.provinces).isdisjoint(
                turn.near(dict.fromkeys(set().union(*front.provinces)), BEACHHEAD_DISTANCE)))


def _mark_beachheads(turn, fronts):
    """Set which fronts are beachheads near a front that stays. The soldiers are counted before."""
    mains = [[number for number, main in enumerate(fronts) if main is not front
              and any(_is_beachhead(turn, front, main, place) for place in (0, 1))] for front in fronts]
    for front, near in zip(fronts, mains):
        # A beachhead with only other beachheads near it stays.
        front.beachhead = not all(mains[number] for number in near)


def _place_numbers(turn, front):
    """Find the place of a front and the full height of its numbers."""
    world = turn.world
    near_x = front.before.values[X] if front.before else turn.land[min(front.provinces[0])]["center"][0]

    def center(province):
        x, y = turn.land[province]["center"]
        if world.loop_map:
            # Put the front together where it crosses the edge of the map, close to its place on the turn before.
            x = (x - near_x + world.map_w / 2) % world.map_w - world.map_w / 2 + near_x
        return x, y

    def middle_of(points):
        return np.mean(points, axis=0)

    borders = [np.array([center(province) for province in sorted(provinces)], dtype=float) for provinces in front.provinces]
    middle = middle_of(np.concatenate(borders))
    # Each side forms a row along the front, so the distance between the two rows does not count.
    shape = country_names.label_shape(np.concatenate([border - middle_of(border) for border in borders]).tolist())
    front.height = max(MIN_HEIGHT * world.map_w, HEIGHT_SCALE * math.sqrt(shape["length"] * world.map_w))
    places = []
    for side, provinces in zip(front.sides, front.provinces):
        # The border and the land behind it.
        own = [center(province) for province in turn.near(dict.fromkeys(provinces), 1) if turn.side(turn.owners[province]) == side]
        places.append(middle_of(own or [center(province) for province in provinces]) - middle)
    direction = -shape["angle"]
    apart = np.dot(places[0] - places[1], _axes(direction)[1])
    turned = apart < 0
    if front.before is not None:
        def change(angle):
            return (angle - front.before.values[DIRECTION] + 180) % 360 - 180

        if abs(apart) < front.height * SIDE_GAP / 2:
            # The land of the sides surrounds each other, so there is no clear direction. Keep the earlier one.
            turned = abs(change(direction)) > 90
        direction = front.before.values[DIRECTION] + change(direction + 180 * turned)
    else:
        direction += 180 * turned
    front.middle, front.places, front.direction = middle, places, direction
    front.angle = country_names.readable_angle(_text_angle(direction), front.before.angle if front.before else 0)


def _set_values(world, front, height):
    """Set the values of a front for numbers of this height, and the labels that change with it."""
    along, across = _axes(front.direction)
    front.values = np.array([*front.middle, front.direction, height, *(
        value for place, soldiers, sign in zip(front.places, front.soldiers, (1, -1))
        for value in (np.dot(place, along), sign * max(sign * np.dot(place, across), height * SIDE_GAP / 2), soldiers))])
    _set_shapes(world, [front])


def _share_space(world, fronts):
    """Set the values of the fronts, and make the numbers smaller where two fronts overlap."""
    lowest = {id(front): max(front.height * SHARED_SIZE, MIN_HEIGHT * world.map_w) for front in fronts}
    for front in fronts:
        _set_values(world, front, front.height)
    while True:
        smaller = {}
        for index, first in enumerate(fronts):
            for second in fronts[:index]:
                if _too_close(world, first, second):
                    for front, other in ((first, second), (second, first)):
                        if (front.values[HEIGHT] > lowest[id(front)]
                                and other.values[HEIGHT] >= front.values[HEIGHT] * SMALL_FRONT):
                            smaller[id(front)] = front
        if not smaller:
            break
        for front in smaller.values():
            _set_values(world, front, max(lowest[id(front)], front.values[HEIGHT] * SHRINK_STEP))


def _fit(world, front, chosen):
    """Move a front so that its numbers do not overlap those of the chosen fronts. Return whether they fit."""
    smallest = MIN_HEIGHT * world.map_w
    before = front.before.move if front.before else (0, 0)
    # Of two places that are equally close, the one near the place on the turn before is better.
    moves = sorted(_moves(MAX_MOVE), key=lambda move: math.hypot(*move) + math.dist(move, before) / 2)
    while True:
        for front.move in moves:
            front.values[[X, Y]] = front.middle + np.multiply(front.move, smallest)
            if not any(_too_close(world, front, other) for other in chosen):
                return True
        if front.values[HEIGHT] <= smallest:
            return False
        _set_values(world, front, max(smallest, front.values[HEIGHT] * SHRINK_STEP))


@lru_cache(maxsize=None)
def _moves(longest):
    """The ways to move the numbers of a front, in smallest heights: not at all, or some steps in one of 16 directions."""
    return [(0, 0)] + [(step * math.cos(math.tau * part / 16), step * math.sin(math.tau * part / 16))
                       for step in range(1, longest + 1) for part in range(16)]


def _away(world, front, other):
    """The direction from the middle of another front to the middle of this one."""
    away = _shortest(world, front.values[[X, Y]] - other.values[[X, Y]])
    return away / max(math.hypot(*away), 1)


def _shortest(world, ways):
    """Return each way between two places, or the shorter one across the edge of a looping map."""
    if world.loop_map:
        ways[..., 0] = (ways[..., 0] + world.map_w / 2) % world.map_w - world.map_w / 2
    return ways


def _axes(direction):
    """The directions along and across a front."""
    angle = math.radians(direction)
    return np.array([(math.cos(angle), math.sin(angle)), (-math.sin(angle), math.cos(angle))])


def _text_angle(direction):
    """The angle of text along a front. Pygame turns counter-clockwise."""
    return (90 - direction) % 180 - 90


def _numbers(values):
    """Return the place of the number of each side."""
    along, across = _axes(values[DIRECTION])
    return [values[[X, Y]] + along * values[place_along] + across * values[place_across]
            for place_along, place_across, _soldiers in SIDE_VALUES]


def _side_soldiers(front, place):
    """Return the soldiers of a side, together with those of the fronts that share its number."""
    if front.totals is not None:
        return front.totals[place]
    return sum(member.values[SOLDIERS[side]] for member, side in front.groups[place])


def _set_shapes(world, fronts):
    """Set the labels of these fronts, and of the fronts that share a number with them. The values are set before."""
    for front in {id(member): member for front in fronts for group in front.groups for member, _side in group}.values():
        _set_shape(world, front)


def _set_shape(world, front):
    """Set the labels of a front, the lines that they cover, and how far they can be from its middle.

    A label is a number with its flags. A side without a label has the height 0.
    The first front of a group has the label of the group, between the numbers
    of its members, closer to those with more soldiers. Each label is a line with
    a round end, as wide as the number is high. A line is (x, y, direction x,
    direction y, length, width). Labels and lines start from the middle of the
    front.
    """
    front.labels, front.lines, front.heights = [], [], [0, 0]
    for place, group in enumerate(front.groups):
        soldiers = _side_soldiers(front, place)
        if group[0][0] is not front or front.hide_empty and round(soldiers) == 0 or not any(
                member.shown[side] for member, side in group):
            continue
        # The larger of the two sides has the full height. A hidden side does not count.
        others = [_side_soldiers(member, 1 - side) for member, side in group if member.shown[1 - side]]
        share = math.sqrt(soldiers / max([soldiers, *others])) if soldiers else SMALLEST_SIDE if any(others) else 1
        height = float(max(max(member.values[HEIGHT] for member, _side in group) * max(SMALLEST_SIDE, share), MIN_HEIGHT * world.map_w))
        middle = front.values[[X, Y]]
        # A small front does not move or turn the number of a large one.
        weights = np.array([member.values[SOLDIERS[side]] + 1 for member, side in group])
        offset = weights @ [_shortest(world, _numbers(member.values)[side] - middle) for member, side in group] / weights.sum()
        angle = front.angle
        if len(group) > 1:
            # Text has the same direction after half a turn, so the mean uses the double angles.
            angles = np.radians([2 * member.angle for member, _side in group])
            angle = country_names.readable_angle(math.degrees(math.atan2(weights @ np.sin(angles), weights @ np.cos(angles))) / 2, front.angle)
        front.heights[place] = height
        countries = _add_soldiers(member.countries[side] for member, side in group)
        flags, flags_width = _flag_places(countries, _add_soldiers(member.countries_after[side] for member, side in group), front.turn_share)
        front.labels.append(SimpleNamespace(place=place, offset=offset, soldiers=soldiers, countries=list(countries), height=height,
                                            flags=flags, flags_width=flags_width, angle=angle,
                                            opacity=max(member.opacity for member, _side in group)))
        # The flags are at the end of the text, which can read against the direction of the front.
        along = _axes(-angle)[0]
        half = max(0, len(soldiers_text(soldiers)) * CHARACTER_WIDTH - 1) * height / 2
        front.lines.append((*(offset - along * half).tolist(), *along.tolist(),
                            float(2 * half + flags_width * height), height))
    front.reach = max((math.hypot(x, y) + length + width / 2 for x, y, _along_x, _along_y, length, width in front.lines), default=0)


def _own_groups(front):
    """Return the groups of a front that shares no number: one for each side. A group has pairs of a front and the place of the side."""
    return [[(front, 0)], [(front, 1)]]


def _share_numbers(world, fronts):
    """Find the fronts of the same side that are so close that the side shows one number for them."""
    for front in fronts:
        _set_values(world, front, front.height)
    lines = [(front, label.place, line) for front in fronts for label, line in zip(front.labels, front.lines)]
    close = {}
    for index, (front, place, line) in enumerate(lines):
        for other, other_place, other_line in lines[:index]:
            if front is other or front.sides[place] != other.sides[other_place]:
                continue
            x, y = _shortest(world, other.values[[X, Y]] - front.values[[X, Y]]).tolist()
            gap = _line_distance(line[:5], (other_line[0] + x, other_line[1] + y, *other_line[2:5])) - (line[5] + other_line[5]) / 2
            shared = front.before and other.before and any(member is other.before for member, _side in front.before.groups[place])
            if gap <= (SPLIT_GAP if shared else SHARE_GAP) * (line[5] + other_line[5]) / 2:
                close[frozenset(((id(front), place), (id(other), other_place)))] = gap, front, place, other, other_place
    for _gap, front, place, other, other_place in sorted(close.values(), key=lambda pair: pair[0]):
        first, second = other.groups[other_place], front.groups[place]
        # Each front of a group is close to all others, so a row of fronts does not become one group.
        if first is not second and all(frozenset(((id(one), side), (id(two), other_side))) in close
                                       for one, side in first for two, other_side in second):
            group = first + second
            for member, side in group:
                member.groups[side] = group


def _too_close(world, first, second):
    """Return how much the numbers of two fronts overlap, or 0."""
    x, y = _shortest(world, second.values[[X, Y]] - first.values[[X, Y]]).tolist()
    if math.hypot(x, y) > first.reach + second.reach:
        return 0
    return max([0, *((one[5] + two[5]) / 2 - _line_distance(one[:5], (two[0] + x, two[1] + y, *two[2:5]))
                     for one in first.lines for two in second.lines)])


def _line_distance(one, two):
    """Return the shortest distance between two lines."""
    (x, y, along_x, along_y, length), (other_x, other_y, other_along_x, other_along_y, other_length) = one, two
    between_x, between_y = other_x - x, other_y - y
    turn = along_x * other_along_y - along_y * other_along_x
    if abs(turn) > 1e-6:
        place = (between_x * other_along_y - between_y * other_along_x) / turn
        other_place = (between_x * along_y - between_y * along_x) / turn
        if 0 <= place <= length and 0 <= other_place <= other_length:
            return 0
    distances = []
    for (x, y, along_x, along_y, length), (end_x, end_y, end_along_x, end_along_y, end_length) in ((one, two), (two, one)):
        for far in (0, end_length):
            point_x, point_y = end_x + end_along_x * far - x, end_y + end_along_y * far - y
            closest = min(max(point_x * along_x + point_y * along_y, 0), length)
            distances.append(math.hypot(point_x - along_x * closest, point_y - along_y * closest))
    return min(distances)


class FrontNumbers:
    """The frontline numbers of all turns.

    turns has (owners, units, nation_data) for each turn. owners and units have the
    owner and the units of each province color. show_flags adds the flags of the
    countries on each side. hide_empty hides the number of a side with 0
    soldiers. A front that lasts at most short_turns has no numbers.
    soldiers_per_manpower is None for the default of get_unit_soldiers.
    """

    def __init__(self, world, turns, show_flags=False, hide_empty=True, short_turns=SHORT_TURNS, soldiers_per_manpower=None):
        self.world = world
        self.show_flags = show_flags
        self.hide_empty = hide_empty
        self.short_turns = short_turns
        self.nation_data = [nation_data for _owners, _units, nation_data in turns]
        self.last_turn = len(turns) - 1
        #: Each front as its first turn, last turn, text angles, countries, and rows of values. The rows also
        #: have the turn before the front and the turn after it, with the soldiers who were there.
        self.tracks = []
        turns = [_Turn(world, *turn, soldiers_per_manpower) for turn in turns]
        open_tracks = {}
        for number, chosen in enumerate(self._choose(turns)):
            earlier, open_tracks = open_tracks, {}
            for front in chosen:
                track = earlier.pop(id(front.before), None)
                if track is None:
                    self.tracks.append(track := [])
                track.append((number, front))
                open_tracks[id(front)] = track
        tracks_of = {id(front): number for number, track in enumerate(self.tracks) for _turn, front in track}
        joins = [track[-1][1].joins for track in self.tracks]
        self.tracks = [self._finished(track, turns, tracks_of) for track in self.tracks]
        self._follow_numbers()
        for number, (track, joined) in enumerate(zip(self.tracks, joins)):
            main = self.tracks[tracks_of[id(joined[0])]] if joined and id(joined[0]) in tracks_of else None
            if main and main.first <= track.last:
                track.joins = main
                # A side that shared its number with the main front on the last turn is already in that number.
                shared = [any(other == number for other, _side in group) for group in main.groups[track.last - main.first]]
                main.joined.append((track, joined[1], shared))
        for number, track in enumerate(self.tracks):
            for later in self.tracks[number + 1:]:
                if (track.first < later.first <= track.last + 1 + 2 * MAX_LEAD and track.land & later.land
                        and any(all(mine & others for mine, others in zip(track.fighters, later.fighters[::step])) for step in (1, -1))):
                    track.later.append(later)
                    later.earlier.append(track)

    def _choose(self, turns):
        """Return the fronts of each turn that have numbers. The numbers of two fronts do not overlap."""
        found = []
        for before, turn in zip([None, *turns], turns):
            fronts = _find_fronts(turn)
            _count_soldiers(turn, fronts)
            fronts = _join_small_parts(turn, fronts)
            _count_soldiers(turn, fronts)
            _mark_beachheads(turn, fronts)
            if found:
                fronts = _keep_parts_together(turn, fronts, before, found[-1])
            fronts = [front for front in fronts if not front.beachhead]
            _count_soldiers(turn, fronts)
            found.append([front for front in fronts if sum(front.soldiers) >= 1])
        _link_turns(turns, found)
        while short := _short_fronts(found, self.short_turns):
            found = [_without_short_fronts(turn, fronts, short) for turn, fronts in zip(turns, found)]
            _link_turns(turns, found)
        for front in (front for fronts in found for front in fronts):
            front.shown, front.hide_empty, front.opacity, front.groups = [True, True], self.hide_empty, 1, _own_groups(front)
            if not self.show_flags:
                front.countries = [{}, {}]
            front.countries_after, front.turn_share, front.totals = front.countries, 0, None
        result = []
        for turn, fronts in zip(turns, found):
            for front in fronts:
                if front.before and not any(front.before is before for before in result[-1]):
                    front.before = None
                _place_numbers(turn, front)
            _share_numbers(self.world, fronts)
            _share_space(self.world, fronts)
            chosen = []
            for front in sorted(fronts, key=lambda front: -sum(front.soldiers)):
                if _fit(self.world, front, chosen):
                    chosen.append(front)
            result.append(chosen)
        return result

    def _finished(self, track, turns, tracks_of):
        (first, first_front), (last, last_front) = track[0], track[-1]
        rows = [front.values for _number, front in track]
        for front, number, place in ((first_front, first - 1, 0), (last_front, last + 1, len(rows) + 1)):
            values = front.values.copy()
            if 0 <= number <= self.last_turn:
                values[SOLDIERS] = [sum(turns[number].soldiers(front.land, fighters).values()) for fighters in front.fighters]
            rows.insert(place, values)
        return SimpleNamespace(first=first, last=last, rows=np.array(rows), angles=[front.angle for _number, front in track],
                               countries=[front.countries for _number, front in track],
                               # For each turn and side, the numbers of the tracks that share its number, with the place of the side.
                               groups=[[[(tracks_of[id(member)], side) for member, side in group if id(member) in tracks_of]
                                        for group in front.groups] for _number, front in track],
                               # For each turn, the number of each side. See _follow_numbers.
                               numbers=[[None, None] for _turn in track],
                               land=set().union(*(front.land for _number, front in track)),
                               fighters=[set().union(*(front.fighters[place] for _number, front in track)) for place in (0, 1)],
                               earlier=[], later=[],
                               # The track that takes this one in, and those that this one takes in, with the order of their sides.
                               joins=None, joined=[])

    def _follow_numbers(self):
        """Follow each number from turn to turn, and find its soldiers on each of these turns.

        A number goes from one recorded value to the next. So it does not jump
        when fronts start or stop to share it. It stays with the fronts that have
        the most soldiers, and the others get a new number. Like the rows of a
        track, a number also has the turn before it and the turn after it.
        """
        def soldiers(group, turn):
            return sum(self.tracks[track].rows[turn - self.tracks[track].first + 1, SOLDIERS[side]] for track, side in group)

        earlier = []
        for turn in range(self.last_turn + 2):
            groups = list(dict.fromkeys(frozenset(group) for track in self.tracks if track.first <= turn <= track.last
                                        for group in track.groups[turn - track.first]))
            shared = sorted((-soldiers(group & before, turn - 1) - soldiers(group & before, turn), place, other)
                            for place, group in enumerate(groups) for other, (before, _number) in enumerate(earlier) if group & before)
            continued = {}
            for _soldiers, place, other in shared:
                if place not in continued and other not in continued.values():
                    continued[place] = other
            for other, (group, number) in enumerate(earlier):
                if other not in continued.values():
                    number.soldiers.append(soldiers(group, turn))
            numbers = [earlier[continued[place]][1] if place in continued else SimpleNamespace(first=turn, soldiers=[soldiers(group, turn - 1)])
                       for place, group in enumerate(groups)]
            for group, number in zip(groups, numbers):
                number.soldiers.append(soldiers(group, turn))
                for track, side in group:
                    self.tracks[track].numbers[turn - self.tracks[track].first][side] = number
            earlier = list(zip(groups, numbers))

    @staticmethod
    def _border_time(track, turn, starts, border_time):
        first, second = track.fighters
        return border_time(turn, starts, lambda province, winner, loser: province in track.land and (
            winner in first and loser in second or winner in second and loser in first))

    def _end(self, track, border_time):
        """Return when a front starts to disappear. A front that takes its place appears at that time.

        A front that is part of another one on the next turn joins it at once, so no soldiers show twice.
        """
        if track.joins:
            return track.last
        end = track.last + 1
        if track.last == self.last_turn:
            return math.inf
        return max(end, min([self._border_time(track, end, False, border_time), *(later.first for later in track.later)]))

    def _start(self, track, border_time):
        """Return when a front starts to appear."""
        if not track.first:
            return -math.inf
        start = self._border_time(track, track.first, True, border_time)
        return min(track.first, max([start, *(self._end(earlier, border_time) for earlier in track.earlier)]))

    @staticmethod
    def _mixed(first, rows, turns, weights):
        """Mix the rows of these turns. The first row is for the turn before the first one."""
        return np.array(weights) @ np.array(rows)[np.clip(np.array(turns) - first + 1, 0, len(rows) - 1)]

    def _opacity(self, track, position, fade, border_time):
        """Return how visible a front is, from 0 to 1.

        A front that is there at the start of the recording does not appear, and one at its end does not disappear.
        """
        end = track.last + (not track.joins)
        if position < track.first - MAX_LEAD or position >= end + MAX_LEAD + fade:
            return 0
        # Look for moving borders only when they can change the result.
        return fade_opacity(position, self._start(track, border_time) if position < track.first + fade else -math.inf,
                            self._end(track, border_time) if position >= end else math.inf, fade)

    def at(self, position, turns, weights, fade, border_time=recorded_time):
        """Return each visible front with its values, labels, opacity, and country records.

        weights mix the values of these turns. fade is the time that a number
        takes to appear or disappear, in turns. border_time(turn, starts,
        involves) returns when the borders of a front that starts or ends on
        this turn start or stop to move. involves(province, winner, loser)
        selects the captures.
        """
        fronts, groups, left = {}, [], set()
        for number, track in enumerate(self.tracks):
            opacity = self._opacity(track, position, fade, border_time)
            if opacity > 0:
                values = self._mixed(track.first, track.rows, turns, weights)
                shown = max(track.first, min(int(position), track.last)) - track.first
                countries = track.countries[shown]
                totals = np.array([self._mixed(followed.first, followed.soldiers, turns, weights) for followed in track.numbers[shown]])
                # The flags change their size between two turns of the front.
                between = track.first <= position < track.last
                countries_after = track.countries[shown + 1] if between else countries
                for joined, order, shared in track.joined:
                    if position >= joined.last:
                        before = [weight * (turn <= joined.last) for turn, weight in zip(turns, weights)]
                        soldiers = self._mixed(joined.first, joined.rows, turns, before)[SOLDIERS][::order]
                        values[SOLDIERS] += soldiers
                        totals += np.where(shared, 0, soldiers)
                        if position < joined.last + 1:
                            countries = [_add_soldiers(both) for both in zip(countries, joined.countries[-1][::order])]
                # Smooth weights can be negative close to the first and the last turn.
                values[SOLDIERS], totals = np.maximum(values[SOLDIERS], 0), np.maximum(totals, 0)
                for (_along, across, _soldiers), sign in zip(SIDE_VALUES, (1, -1)):
                    values[across] = sign * max(sign * values[across], values[HEIGHT] * SIDE_GAP / 2)
                fronts[number] = front = SimpleNamespace(
                    values=values, angle=country_names.readable_angle(_text_angle(values[DIRECTION]), track.angles[shown]),
                    opacity=opacity, countries=countries, countries_after=countries_after,
                    turn_share=position % 1, nation_data=self.nation_data[track.first + shown],
                    shown=[True, True], hide_empty=self.hide_empty, totals=totals, now=track.first <= position < track.last + 1)
                front.groups = _own_groups(front)
                if track.joins and position >= track.last:
                    # The other front already has these soldiers. A number that both shared does not fade beside it.
                    front.shown = [len(group) == 1 for group in track.groups[shown]]
                    left.add(number)
                groups += [group for group in track.groups[shown] if len(group) > 1]
        for group in groups:
            # A front can stay longer than the others, so the groups of two turns can be mixed here.
            members = [member for number, side in group if number in fronts and number not in left for member in fronts[number].groups[side]]
            members = list({(id(member), side): (member, side) for member, side in members}.values())
            total = next((member.totals[side] for member, side in sorted(members, key=lambda pair: not pair[0].now)), 0)
            for member, side in members:
                member.groups[side], member.totals[side] = members, total
        fronts = list(fronts.values())
        _set_shapes(self.world, fronts)
        self._push_apart(fronts)
        return fronts

    def _push_apart(self, fronts):
        """Move the numbers of fronts that come too close to each other between turns."""
        if len(fronts) < 2:
            return
        reach = np.array([front.reach for front in fronts])
        for _round in range(PUSH_ROUNDS):
            places = np.array([front.values[[X, Y]] for front in fronts])
            ways = _shortest(self.world, places[:, None] - places[None])
            near = np.hypot(ways[..., 0], ways[..., 1]) <= reach[:, None] + reach[None]
            moved = False
            for first, second in np.argwhere(np.tril(near, -1)):
                first, second = fronts[first], fronts[second]
                overlap = _too_close(self.world, first, second)
                if overlap > 0:
                    away = _away(self.world, first, second) * overlap / 2
                    first.values[[X, Y]] += away
                    second.values[[X, Y]] -= away
                    moved = True
            if not moved:
                break

    def draw(self, picture, area, fronts):
        """Draw the result of at. area is the shown map area as (left, top, width)."""
        left, top, width = area
        zoom = picture.get_width() / width
        font = fonts.get("country_name_display")
        offsets = (0, -self.world.map_w, self.world.map_w) if self.world.loop_map else (0,)
        for front in fronts:
            for label_of_side in front.labels:
                place = front.values[[X, Y]] + label_of_side.offset
                scale = label_of_side.height * zoom / font.get_height()
                text = soldiers_text(label_of_side.soldiers)
                size = [round(length * scale) for length in font.size(text)]
                space = math.ceil(label_of_side.flags_width * size[1])
                reach = size[0] + space
                x = place[0] % self.world.map_w if self.world.loop_map else place[0]
                places = [((x + offset - left) * zoom, (place[1] - top) * zoom) for offset in offsets]
                places = [point for point in places if picture.get_rect().inflate(2 * reach, 2 * reach).collidepoint(point)]
                if not places or min(size) <= 0:
                    continue
                # The same space on both sides keeps the number in the middle, so flags do not move it.
                label = pygame.Surface((size[0] + 2 * space, size[1]), pygame.SRCALPHA)
                label.blit(pygame.transform.smoothscale(font.render(text, True, c.COLOR_WHITE).convert_alpha(), size), (space, 0))
                shadow = label.copy()
                shadow.fill(country_names.SHADOW_COLOR, special_flags=pygame.BLEND_RGB_MULT)
                for country, flag in zip(label_of_side.countries, label_of_side.flags):
                    left_edge, top_edge, width, height = (round(length * size[1]) for length in flag)
                    if width and height:
                        flag_icons.draw_flag(label, country, front.nation_data, space + size[0] + left_edge, top_edge, (width, height))
                for surface, shift in ((shadow, 2), (label, 0)):
                    surface = pygame.transform.rotozoom(surface, label_of_side.angle, 1)
                    surface.set_alpha(round(255 * label_of_side.opacity))
                    for point_x, point_y in places:
                        picture.blit(surface, surface.get_rect(center=(int(point_x) + shift, int(point_y) + shift)))
