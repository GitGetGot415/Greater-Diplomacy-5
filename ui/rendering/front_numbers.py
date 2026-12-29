"""Find the frontlines of the recorded turns, and draw the number of soldiers on each side at any time between them.

A front is a group of nearby borders between the land of two sides at war. A
side is a faction, or one country without a faction. The two numbers of a front
share one angle and keep their distance, so they turn with the front together.
"""

import math
from collections import defaultdict
from types import SimpleNamespace

import numpy as np
import pygame

import data.constants as c
from data import queries
from ui.rendering import country_names
from ui.rendering.font_manager import fonts

#: How many provinces behind the border a unit can be and still count.
FRONT_DEPTH = 2
#: A front with fewer provinces, counting both sides, gets no numbers. A front that already has numbers keeps them.
MIN_FRONT_PROVINCES = 4
#: Where the numbers of two fronts overlap, the front with more soldiers wins. One that already has numbers counts this many times.
KEEP_WEIGHT = 2
#: The height of a number, as a share of the length of its front.
HEIGHT_SHARE = 1 / 7
#: The smallest and largest height, as shares of the map width.
MIN_HEIGHT, MAX_HEIGHT = 1 / 110, 1 / 45
#: The distance between the numbers of the two sides, in number heights.
SIDE_GAP = 1.5
#: The width of a character, as a share of its height.
CHARACTER_WIDTH = 0.5
#: How often to push the numbers of close fronts apart in one picture.
PUSH_ROUNDS = 4

# The values of a front: its middle, its direction in degrees, the height of its numbers, and for each
# side the place of the number along and across the front, and the soldiers.
# The first side is always at the larger place across the front.
X, Y, DIRECTION, HEIGHT = range(4)
SIDE_VALUES = ((4, 5, 6), (7, 8, 9))
SOLDIERS = [values[2] for values in SIDE_VALUES]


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

    def soldiers(self, provinces, countries):
        """Count the soldiers of some countries in these provinces."""
        return sum(queries.get_unit_soldiers(unit) for province in provinces
                   for unit in self.units.get(province, ()) if unit.get("owner") in countries)


def _find_fronts(turn):
    """Return every front of a turn. Each list in a front has one entry for each side."""
    borders = defaultdict(lambda: defaultdict(set))
    for province in turn.land:
        owner = turn.owners[province]
        for neighbor in turn.neighbors(province):
            other = turn.owners[neighbor]
            if owner != other and turn.side(owner) != turn.side(other) and turn.at_war(owner, other):
                borders[frozenset((turn.side(owner), turn.side(other)))][turn.side(owner)].add(province)
    fronts = []
    for border in borders.values():
        sides = sorted(border)
        waiting = set().union(*border.values())
        while waiting:
            # One province between two parts of a border does not split the front.
            group = edge = {min(waiting)}
            while edge:
                edge = turn.near(dict.fromkeys(edge), 2).keys() & waiting - group
                group = group | edge
            waiting -= group
            provinces = [border[side] & group for side in sides]
            owners = [{turn.owners[province] for province in own} for own in provinces]
            # A member of a faction can be neutral in this war.
            fighters = [{country for country in turn.nations if turn.side(country) == side
                         and any(turn.at_war(country, enemy) for enemy in enemies)}
                        for side, enemies in zip(sides, reversed(owners))]
            if all(provinces):
                fronts.append(SimpleNamespace(sides=sides, provinces=provinces, fighters=fighters, before=None,
                                              land=turn.near(dict.fromkeys(group), FRONT_DEPTH).keys()))
    return fronts


def _link_fronts(old, new):
    """Find the front that each new one continues. They share the most land, and countries on both sides."""
    close = []
    for new_index, front in enumerate(new):
        for old_index, before in enumerate(old):
            for step in (1, -1):
                if all(before_side == side or before_fighters & fighters for before_side, before_fighters, side, fighters in zip(
                        before.sides, before.fighters, front.sides[::step], front.fighters[::step])):
                    shared = len(front.land & before.land)
                    if shared:
                        close.append((-shared, old_index, new_index, step))
                    break
    used = set()
    for _shared, old_index, new_index, step in sorted(close):
        front = new[new_index]
        if front.before is None and old_index not in used:
            used.add(old_index)
            front.before = old[old_index]
            for name in ("sides", "provinces", "fighters"):
                setattr(front, name, getattr(front, name)[::step])


def _count_soldiers(turn, fronts):
    """Set the soldiers of each side. A unit counts for the closest front of its side only."""
    largest_first = sorted(fronts, key=lambda front: -sum(map(len, front.provinces)))
    for front in fronts:
        front.soldiers = [0, 0]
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
            front.soldiers[place] = turn.soldiers(area, front.fighters[place])


def _place_numbers(turn, front):
    """Set the values of a front."""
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
    height = max(MIN_HEIGHT * world.map_w, min(shape["length"] * HEIGHT_SHARE, MAX_HEIGHT * world.map_w))
    places = []
    for side, provinces in zip(front.sides, front.provinces):
        # The border and the land behind it.
        own = [center(province) for province in turn.near(dict.fromkeys(provinces), 1) if turn.side(turn.owners[province]) == side]
        places.append(middle_of(own) - middle)
    direction = -shape["angle"]
    apart = np.dot(places[0] - places[1], _axes(direction)[1])
    turned = apart < 0
    if front.before is not None:
        def change(angle):
            return (angle - front.before.values[DIRECTION] + 180) % 360 - 180

        if abs(apart) < height * SIDE_GAP / 2:
            # The land of the sides surrounds each other, so there is no clear direction. Keep the earlier one.
            turned = abs(change(direction)) > 90
        direction = front.before.values[DIRECTION] + change(direction + 180 * turned)
    else:
        direction += 180 * turned
    along, across = _axes(direction)
    front.values = np.array([*middle, direction, height, *(
        value for place, soldiers, sign in zip(places, front.soldiers, (1, -1))
        for value in (np.dot(place, along), sign * max(sign * np.dot(place, across), height * SIDE_GAP / 2), soldiers))])
    front.reading = country_names.readable_angle(_text_angle(direction), front.before.reading if front.before else 0)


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


def _reach(values):
    """How far the numbers of a front can be from its middle."""
    text = max(len(soldiers_text(soldiers)) for soldiers in values[SOLDIERS])
    return max(math.hypot(values[along], values[across]) for along, across, _soldiers in SIDE_VALUES) + text * values[HEIGHT]


def _too_close(world, first, second):
    """Return how much the numbers of two fronts overlap, or 0. Each number is a line with a round end, as wide as its height."""
    most = 0
    shift = world.map_w * round((first[X] - second[X]) / world.map_w) if world.loop_map else 0
    if math.hypot(first[X] - second[X] - shift, first[Y] - second[Y]) > _reach(first) + _reach(second):
        return 0
    lines = []
    for values, move in ((first, 0), (second, shift)):
        along = _axes(values[DIRECTION])[0]
        lines.append([])
        for place, soldiers in zip(_numbers(values), values[SOLDIERS]):
            half = max(0, len(soldiers_text(soldiers)) * CHARACTER_WIDTH - 1) * values[HEIGHT] / 2
            start = place + (move, 0) - along * half
            lines[-1].append((start, along, 2 * half))
    for one in lines[0]:
        for two in lines[1]:
            most = max(most, (first[HEIGHT] + second[HEIGHT]) / 2 - _line_distance(one, two))
    return most


def _line_distance(one, two):
    """Return the shortest distance between two lines. Each is (start, direction, length)."""
    (start, along, length), (other_start, other_along, other_length) = one, two
    between = other_start - start
    turn = along[0] * other_along[1] - along[1] * other_along[0]
    if abs(turn) > 1e-6:
        place = (between[0] * other_along[1] - between[1] * other_along[0]) / turn
        other_place = (between[0] * along[1] - between[1] * along[0]) / turn
        if 0 <= place <= length and 0 <= other_place <= other_length:
            return 0
    distances = []
    for (origin, direction, reach), (end, other, far) in ((one, two), (two, one)):
        for point in (end, end + other * far):
            closest = origin + direction * min(max(np.dot(point - origin, direction), 0), reach)
            distances.append(math.hypot(*(point - closest)))
    return min(distances)


class FrontNumbers:
    """The frontline numbers of all turns.

    turns has (owners, units, nations) for each turn. owners and units have the
    owner and the units of each province color.
    """

    def __init__(self, world, turns):
        self.world = world
        self.last_turn = len(turns) - 1
        #: Each front as its first turn, last turn, reading angles, and rows of values. The rows also
        #: have the turn before the front and the turn after it, with the soldiers who were there.
        self.tracks = []
        turns = [_Turn(world, *turn) for turn in turns]
        shown, open_tracks = [], {}
        for number, turn in enumerate(turns):
            fronts = _find_fronts(turn)
            _link_fronts(shown, fronts)
            shown = self._choose(turn, fronts)
            earlier, open_tracks = open_tracks, {}
            for front in shown:
                track = earlier.pop(id(front.before), None)
                if track is None:
                    self.tracks.append(track := [])
                track.append((number, front))
                open_tracks[id(front)] = track
        self.tracks = [self._finished(track, turns) for track in self.tracks]

    def _choose(self, turn, fronts):
        """Return the fronts of a turn that have numbers. The numbers of two fronts do not overlap."""
        fronts = [front for front in fronts if front.before or sum(map(len, front.provinces)) >= MIN_FRONT_PROVINCES]
        _count_soldiers(turn, fronts)
        chosen = []
        for front in sorted(fronts, key=lambda front: -sum(front.soldiers) * (KEEP_WEIGHT if front.before else 1)):
            if sum(front.soldiers) >= 1:
                _place_numbers(turn, front)
                if not any(_too_close(self.world, front.values, other.values) for other in chosen):
                    chosen.append(front)
        return chosen

    def _finished(self, track, turns):
        (first, first_front), (last, last_front) = track[0], track[-1]
        rows = [front.values for _number, front in track]
        for front, number, place in ((first_front, first - 1, 0), (last_front, last + 1, len(rows) + 1)):
            values = front.values.copy()
            if 0 <= number <= self.last_turn:
                values[SOLDIERS] = [turns[number].soldiers(front.land, fighters) for fighters in front.fighters]
            rows.insert(place, values)
        return SimpleNamespace(first=first, last=last, rows=np.array(rows), readings=[front.reading for _number, front in track])

    def _opacity(self, track, position, fade):
        """Return how visible a front is, from 0 to 1. It starts to appear on its first turn, and to disappear after its last one."""
        end = track.last + 1
        if position < track.first or position >= end + fade:
            return 0
        if not fade:
            return 1
        # A front that is there at the start of the recording does not appear, and one at its end does not disappear.
        opacity = 1 if not track.first else min(1, (min(position, end) - track.first) / fade)
        return opacity if track.last == self.last_turn else max(0, opacity - max(0, position - end) / fade)

    def at(self, position, turns, weights, fade):
        """Return each visible front as (values, text angle, opacity).

        weights mix the values of these turns. fade is the time that a number
        takes to appear or disappear, in turns.
        """
        fronts = []
        for track in self.tracks:
            opacity = self._opacity(track, position, fade)
            if opacity > 0:
                rows = track.rows[np.clip(np.array(turns) - track.first + 1, 0, len(track.rows) - 1)]
                values = np.array(weights) @ rows
                # Smooth weights can be negative close to the first and the last turn.
                values[SOLDIERS] = np.maximum(values[SOLDIERS], 0)
                for (_along, across, _soldiers), sign in zip(SIDE_VALUES, (1, -1)):
                    values[across] = sign * max(sign * values[across], values[HEIGHT] * SIDE_GAP / 2)
                reading = track.readings[min(int(position) - track.first, len(track.readings) - 1)]
                fronts.append((values, country_names.readable_angle(_text_angle(values[DIRECTION]), reading), opacity))
        self._push_apart([values for values, _angle, _opacity in fronts])
        return fronts

    def _push_apart(self, fronts):
        """Move the numbers of fronts that come too close to each other between turns."""
        for _round in range(PUSH_ROUNDS):
            moved = False
            for index, first in enumerate(fronts):
                for second in fronts[:index]:
                    overlap = _too_close(self.world, first, second)
                    if overlap > 0:
                        away = first[[X, Y]] - second[[X, Y]]
                        if self.world.loop_map:
                            away[0] = (away[0] + self.world.map_w / 2) % self.world.map_w - self.world.map_w / 2
                        away *= overlap / 2 / max(math.hypot(*away), 1)
                        first[[X, Y]] += away
                        second[[X, Y]] -= away
                        moved = True
            if not moved:
                break

    def draw(self, picture, area, fronts):
        """Draw the result of at. area is the shown map area as (left, top, width)."""
        left, top, width = area
        zoom = picture.get_width() / width
        font = fonts.get("country_name_display")
        offsets = (0, -self.world.map_w, self.world.map_w) if self.world.loop_map else (0,)
        for values, angle, opacity in fronts:
            scale = values[HEIGHT] * zoom / font.get_height()
            for place, soldiers in zip(_numbers(values), values[SOLDIERS]):
                text = soldiers_text(soldiers)
                size = [round(length * scale) for length in font.size(text)]
                x = place[0] % self.world.map_w if self.world.loop_map else place[0]
                places = [((x + offset - left) * zoom, (place[1] - top) * zoom) for offset in offsets]
                places = [point for point in places if picture.get_rect().inflate(2 * size[0], 2 * size[0]).collidepoint(point)]
                if not places or min(size) <= 0:
                    continue
                label = pygame.transform.smoothscale(font.render(text, True, c.COLOR_WHITE).convert_alpha(), size)
                label = pygame.transform.rotozoom(label, angle, 1)
                shadow = label.copy()
                shadow.fill(country_names.SHADOW_COLOR, special_flags=pygame.BLEND_RGB_MULT)
                for surface, shift in ((shadow, 2), (label, 0)):
                    surface.set_alpha(round(255 * opacity))
                    for point_x, point_y in places:
                        picture.blit(surface, surface.get_rect(center=(int(point_x) + shift, int(point_y) + shift)))
