"""Frontline numbers count the soldiers of both sides of a recorded border at war."""

import unittest
from types import SimpleNamespace
from unittest import mock

import data.constants as c
from data import queries
from data.queries import strength
from ui.rendering import capture_spread, front_numbers

LIBRARY = {"Infantry": {"cost_manpower": 1000}, "Ship": {"cost_manpower": 1000, "naval_unit": True},
           "Plane": {"cost_manpower": 1000, "air_role": "fighter"}}
PEACE = "      "
CELL = 32
ROWS = 4
#: With this value, close fronts do not share a number.
NEVER = -1000


def unit(owner, health=100, **fields):
    return {"type": "Infantry", "owner": owner, "health": health, "max_health": 100, **fields}


class FrontNumberTests(unittest.TestCase):
    def setUp(self):
        # With one soldier for each manpower, the expected numbers are easy to read.
        for patcher in (mock.patch.object(queries, "get_unit_library", return_value=LIBRARY),
                        mock.patch.object(strength, "SOLDIERS_PER_MANPOWER", 1)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def world(self, columns, loop_map=False, water=()):
        """A grid of provinces. The color (column, row, 0) names each one."""
        def number(column, row):
            return column * ROWS + row

        provinces = {}
        for column in range(columns):
            for row in range(ROWS):
                near = [(column + 1, row), (column - 1, row), (column, row + 1), (column, row - 1)]
                if loop_map:
                    near = [(x % columns, y) for x, y in near]
                provinces[column, row, 0] = {
                    "id": number(column, row), "terrain": "ocean" if column in water else "plains",
                    "center": (column * CELL + CELL // 2, row * CELL + CELL // 2),
                    "neighbors": [number(x, y) for x, y in near if 0 <= x < columns and 0 <= y < ROWS]}
        return SimpleNamespace(map_data=provinces, loop_map=loop_map, map_w=columns * CELL)

    def fronts(self, land, wars, units, factions=None, show_flags=False, **options):
        """Return {country or faction: [label]}. land has the owner of each column, and units has the units of each column."""
        world = self.world(len(land), **options)
        countries = {name: {"faction": (factions or {}).get(name)} for name in {*land, *(factions or {})}}
        for first, second in wars:
            countries[first].setdefault("at_war_with", []).append(second)
        owners = {color: land[color[0]] for color in world.map_data}
        placed = {(column, 0, 0): group for column, group in units.items()}
        names = {queries.get_country_faction_id(countries, name) or name: (factions or {}).get(name, name) for name in countries}
        turn = front_numbers._Turn(world, owners, placed, countries)
        found, = front_numbers.FrontNumbers(world, [], show_flags, hide_empty=False)._choose([turn])
        labels = {}
        for front in found:
            places = front_numbers._numbers(front.values)
            for side, soldiers, place, flags in zip(front.sides, front.soldiers, places, front.countries):
                labels.setdefault(names[side], []).append({"soldiers": soldiers, "cx": place[0], "countries": list(flags)})
        return labels

    def history(self, columns, turns, wars=(("A", "B"),), short_turns=0, **options):
        """The numbers of several turns. Each turn has the owner of each column, or of each province color, and the units."""
        world = self.world(columns, **options)
        countries = {name: {} for turn in turns for name in "ABC"}
        for first, second in wars:
            countries[first].setdefault("at_war_with", []).append(second)
        recorded = []
        for land, units in turns:
            owners = land if isinstance(land, dict) else {color: land[color[0]] for color in world.map_data}
            recorded.append((owners, {(column, 0, 0): group for column, group in units.items()}, countries if land != PEACE else {}))
        return front_numbers.FrontNumbers(world, recorded, show_flags=True, short_turns=short_turns)

    @staticmethod
    def shown(numbers, position, fade=0):
        """Return the fronts at a time that moves in a straight line between two turns."""
        turn = min(int(position), numbers.last_turn)
        return numbers.at(position, [turn, min(turn + 1, numbers.last_turn)], [1 - position + turn, position - turn], fade)

    def soldiers(self, *args, **options):
        return {side: sorted(round(label["soldiers"]) for label in labels) for side, labels in self.fronts(*args, **options).items()}

    def test_soldiers_follow_manpower_and_health_and_only_land_units_have_them(self):
        self.assertEqual(queries.get_unit_soldiers(unit("A", 60)), 600)
        self.assertEqual(queries.get_unit_soldiers(unit("A", type="Truck (Infantry)", original_type="Infantry")), 1000)
        with mock.patch.object(strength, "SOLDIERS_PER_MANPOWER", 7):
            self.assertEqual(queries.get_unit_soldiers(unit("A", 60)), 7 * 600)
            self.assertEqual(queries.get_unit_soldiers(unit("A", 60), 3), 3 * 600)
        for other in ("Ship", "Plane", "Removed Unit"):
            with self.subTest(other):
                self.assertEqual(queries.get_unit_soldiers(unit("A", type=other)), 0)

    def test_each_side_counts_its_units_near_the_border(self):
        depth = front_numbers.FRONT_DEPTH
        columns = depth + 2
        # The first column is one province too far. A unit of A also counts after it enters the land of B.
        found = self.soldiers("A" * columns + "B" * columns, [("A", "B")],
                              {0: [unit("A")], 1: [unit("A", 50)], columns: [unit("A"), unit("B", 20)]})
        self.assertEqual(found, {"A": [1500], "B": [200]})

    def test_units_at_sea_do_not_count(self):
        found = self.soldiers("AAABB", [("A", "B")], {0: [unit("A")], 2: [unit("A")]}, water=(0,))
        self.assertEqual(found, {"A": [1000], "B": [0]})

    def test_numbers_need_a_war_a_land_border_and_soldiers(self):
        troops = {1: [unit("A")], 2: [unit("B")]}
        self.assertTrue(self.fronts("AABB", [("A", "B")], troops))
        self.assertFalse(self.fronts("AABB", [], troops))
        self.assertFalse(self.fronts("AABB", [("A", "B")], {}))
        self.assertFalse(self.fronts("A-B", [("A", "B")], {0: [unit("A")]}, water=(1,)))

    def test_a_landing_has_its_own_numbers_and_flags(self):
        # A crosses the sea with help from C. A fleet and the troops of a country at peace are not a landing.
        def landing(*units, **options):
            return self.fronts("A-BBB", [("A", "B"), ("C", "B")], {2: units, 3: [unit("B", 50)]},
                               factions={"A": "Pact", "C": "Pact", "D": None}, water=(1,), **options)

        found = landing(unit("A"), unit("C", 20), show_flags=True)
        self.assertEqual({side: [(label["soldiers"], label["countries"]) for label in labels] for side, labels in found.items()},
                         {"Pact": [(1200, ["A", "C"])], "B": [(500, ["B"])]})
        for other in (unit("A", type="Ship"), unit("D")):
            self.assertFalse(landing(other))

    def test_a_landing_is_part_of_the_main_front_when_it_comes_close(self):
        # A holds the first column, and its troops in the land of B come closer to it.
        far = 1 + front_numbers.JOIN_DISTANCE + front_numbers.FRONT_DEPTH + 1
        land = "A" + "B" * (far + 1)
        turns = [(land, {0: [unit("A")], place: [unit("A", 50)]}) for place in (far, far, 1)]
        with mock.patch.object(front_numbers, "MIN_HEIGHT", 1 / 1000), mock.patch.object(front_numbers, "HEIGHT_SCALE", 1 / 1000):
            numbers = self.history(len(land), turns)
        self.assertEqual(sorted((track.first, track.last) for track in numbers.tracks), [(0, 1), (0, 2)])
        front, = self.shown(numbers, 2)
        self.assertIn(1500, front.values[front_numbers.SOLDIERS])

    def test_a_faction_has_one_number_without_its_neutral_members(self):
        found = self.soldiers("AABB", [("A", "B"), ("C", "B")], {1: [unit("A"), unit("C"), unit("D")], 2: [unit("B")]},
                              factions={"A": "Pact", "C": "Pact", "D": "Pact"})
        self.assertEqual(found, {"Pact": [2000], "B": [1000]})

    def test_a_unit_counts_for_its_closest_front_only(self):
        # B fights A on its left and C on its right.
        found = self.soldiers("AAABBBBCCC", [("A", "B"), ("C", "B")],
                              {2: [unit("A")], 3: [unit("B")], 6: [unit("B", 50)], 7: [unit("C")]})
        self.assertEqual(found, {"A": [1000], "B": [500, 1000], "C": [1000]})

    def test_the_number_of_a_side_is_on_its_side_also_across_the_edge_of_a_looping_map(self):
        for loop_map, land, border in ((False, "AAABBB", 3), (True, "BB--AA", 0)):
            with self.subTest(loop_map=loop_map):
                columns = len(land)
                found = self.fronts(land, [("A", "B")], {border: [unit("A")]}, loop_map=loop_map, water=(2, 3) if loop_map else ())
                (left,), (right,) = found["A"], found["B"]
                width = columns * CELL
                distances = [(label["cx"] - border * CELL + width / 2) % width - width / 2 for label in (left, right)]
                self.assertLess(distances[0], 0)
                self.assertGreater(distances[1], 0)
                self.assertLess(max(map(abs, distances)), 2 * CELL)

    def test_only_the_front_with_more_soldiers_shows_where_two_overlap(self):
        # The land of B is so narrow that the numbers of its two fronts meet, and they cannot get smaller or move away.
        land, wars = "AABCC", [("A", "B"), ("C", "B")]
        with mock.patch.multiple(front_numbers, MIN_HEIGHT=1 / 4, MAX_MOVE=0, SHARE_GAP=NEVER):
            for strong, weak in (("A", "C"), ("C", "A")):
                with self.subTest(strong=strong):
                    troops = {{"A": 1, "C": 3}[owner]: [unit(owner, health)] for owner, health in ((strong, 100), (weak, 50))}
                    self.assertEqual(set(self.fronts(land, wars, troops)), {strong, "B"})

    def test_fronts_that_overlap_share_the_space(self):
        # Both get smaller first. If they cannot, the one with fewer soldiers moves away.
        world = self.world(6)
        owners = {color: "AABBCC"[color[0]] for color in world.map_data}
        countries = {"A": {"at_war_with": ["B"]}, "B": {}, "C": {"at_war_with": ["B"]}}
        turn = front_numbers._Turn(world, owners, {(1, 0, 0): [unit("A")], (4, 0, 0): [unit("C", 50)]}, countries)
        for smallest in (1 / 1000, 1 / 5):
            with self.subTest(smallest=smallest), mock.patch.multiple(
                    front_numbers, HEIGHT_SCALE=1 / 5, MIN_HEIGHT=smallest, MAX_MOVE=100, SHARE_GAP=NEVER):
                (strong, weak), = front_numbers.FrontNumbers(world, [], hide_empty=False)._choose([turn])
                self.assertEqual(front_numbers._too_close(world, strong, weak), 0)
                heights = [front.values[front_numbers.HEIGHT] / front.height for front in (strong, weak)]
                self.assertAlmostEqual(*heights)
                self.assertEqual(heights[0] < 1, smallest < 1 / 5)
                self.assertEqual(strong.move, (0, 0))

    def test_a_side_between_two_close_fronts_has_one_number(self):
        wide, narrow = "AABBBBBBCC", "AAAABBCCCC"
        wars = [("A", "B"), ("C", "B")]
        troops = {1: [unit("A")], 2: [unit("B")], 7: [unit("B", 50)], 8: [unit("C")]}
        squeezed = {3: [unit("A")], 4: [unit("B")], 5: [unit("B", 50)], 6: [unit("C")]}
        with mock.patch.multiple(front_numbers, HEIGHT_SCALE=1 / 12, SHARE_GAP=0.5, SPLIT_GAP=0.5):
            numbers = self.history(10, [(wide, troops), (narrow, squeezed), (narrow, squeezed), (wide, troops)], wars)
            for position, expected in ((0, [500, 1000, 1000, 1000]), (1, [1000, 1000, 1500]), (1.5, [1000, 1000, 1500]),
                                       (3, [500, 1000, 1000, 1000])):
                with self.subTest(position=position):
                    labels = [(label, front) for front in self.shown(numbers, position) for label in front.labels]
                    self.assertEqual(sorted(round(label.soldiers) for label, _front in labels), expected)
                    if len(labels) == 3:
                        shared, front = next((label, front) for label, front in labels if round(label.soldiers) == 1500)
                        self.assertEqual(shared.countries, ["B"])
                        # It is between the numbers of the other sides.
                        places = sorted((front.values[front_numbers.X] + label.offset[0], label.soldiers) for label, front in labels)
                        self.assertEqual(round(places[1][1]), 1500)

    def test_a_small_front_does_not_turn_the_shared_number_of_a_large_one(self):
        world = self.world(4)
        fronts = []
        for soldiers, angle in ((1000, 10), (1, 70)):
            front = front_numbers.SimpleNamespace(
                values=front_numbers.np.array([50, 50, -angle, 10, 0, 8, soldiers, 0, -8, 500], dtype=float), angle=angle, opacity=1,
                shown=[True, True], hide_empty=True, countries=[{}, {}], countries_after=[{}, {}], turn_share=0, totals=None)
            front.groups = front_numbers._own_groups(front)
            fronts.append(front)
        shared = [(front, 0) for front in fronts]
        for front in fronts:
            front.groups[0] = shared
        front_numbers._set_shapes(world, fronts)
        self.assertEqual([front.heights[0] > 0 for front in fronts], [True, False])
        self.assertAlmostEqual(fronts[0].labels[0].angle, 10, delta=1)

    def test_a_shared_number_stays_until_the_fronts_are_clearly_apart(self):
        wars, turns = [("A", "B"), ("C", "B")], []
        for land, places in (("AAABBBCCC", (2, 3, 5, 6)), ("AAAABCCCC", (3, 4, 4, 5)), ("AAABBBCCC", (2, 3, 5, 6))):
            units = {}
            for place, owner in zip(places, "ABBC"):
                units.setdefault(place, []).append(unit(owner))
            turns.append((land, units))
        for split, expected in ((0, [4, 3, 4]), (100, [4, 3, 3])):
            with self.subTest(split=split), mock.patch.multiple(front_numbers, HEIGHT_SCALE=1 / 20, MIN_HEIGHT=1 / 1000, SHARE_GAP=0, SPLIT_GAP=split):
                numbers = front_numbers.FrontNumbers(self.world(9), [
                    ({color: land[color[0]] for color in self.world(9).map_data}, {(x, 0, 0): group for x, group in units.items()},
                     {"A": {"at_war_with": ["B"]}, "B": {}, "C": {"at_war_with": ["B"]}}) for land, units in turns], hide_empty=False)
                self.assertEqual([sum(len(front.labels) for front in self.shown(numbers, turn)) for turn in range(3)], expected)

    def test_a_large_front_does_not_get_smaller_for_a_small_one(self):
        world = self.world(6)
        owners = {color: "AABBCC"[color[0]] for color in world.map_data}
        turn = front_numbers._Turn(world, owners, {(1, 0, 0): [unit("A")], (4, 0, 0): [unit("C")]},
                                   {"A": {"at_war_with": ["B"]}, "B": {}, "C": {"at_war_with": ["B"]}})
        with mock.patch.object(front_numbers, "SHARE_GAP", NEVER):
            fronts, = front_numbers.FrontNumbers(world, [], hide_empty=False)._choose([turn])
        large, small = fronts
        for share, shrinks in ((0.9, True), (0.5, False)):
            with self.subTest(share=share), mock.patch.object(front_numbers, "SMALL_FRONT", 0.7):
                large.height, small.height = 40, 40 * share
                front_numbers._share_space(world, fronts)
                self.assertEqual(large.values[front_numbers.HEIGHT] < 40, shrinks)
                self.assertLess(small.values[front_numbers.HEIGHT], 40 * share)

    def test_the_side_with_fewer_soldiers_has_a_smaller_number(self):
        def heights(health):
            front, = self.shown(self.history(6, [("AAABBB", {2: [unit("A")], 3: [unit("B", health)]})]), 0)
            return sorted(front.heights)

        with mock.patch.object(front_numbers, "SMALLEST_SIDE", 0.5), mock.patch.object(front_numbers, "MIN_HEIGHT", 1 / 1000):
            ratios = [small / large for small, large in map(heights, (100, 64, 1))]
        for ratio, expected in zip(ratios, (1, 0.8, 0.5)):
            self.assertAlmostEqual(ratio, expected)

    def test_a_side_without_soldiers_can_be_hidden(self):
        world = self.world(6)
        owners = {color: "AAABBB"[color[0]] for color in world.map_data}
        turns = [(owners, {(2, 0, 0): [unit("A")], (3, 0, 0): group}, {"A": {"at_war_with": ["B"]}, "B": {}}) for group in ([], [unit("B")])]
        for hide_empty in (True, False):
            with self.subTest(hide_empty=hide_empty):
                numbers = front_numbers.FrontNumbers(world, turns, hide_empty=hide_empty)
                visible = [sum(height > 0 for height in self.shown(numbers, position)[0].heights) for position in (0, 0.5, 1)]
                self.assertEqual(visible, [1 if hide_empty else 2, 2, 2])

    def test_a_small_beachhead_near_a_larger_front_of_its_side_has_no_numbers(self):
        # A holds the first column. Its beachhead is beside the sea in the last column.
        columns = 9
        world = self.world(columns, water=(columns - 1,))
        countries = {"A": {"at_war_with": ["B", "C"]}, "B": {}, "C": {}}

        def fronts(landed, held=1, distance=columns, sea=True, defenders=0, other_enemy=False):
            place = columns - 2 if sea else columns - 3
            owners = {(x, y, 0): "A" if x == 0 or x == place and y < held else "C" if other_enemy and x > 2 else "B"
                      for x, y, _zero in world.map_data}
            units = {(0, 0, 0): [unit("A")] * 2, (1, 0, 0): [unit("B")], (place, 0, 0): [unit("A")] * landed,
                     (place - 1, 0, 0): [unit("B")] * defenders}
            with mock.patch.multiple(front_numbers, BEACHHEAD_LAND=2, BEACHHEAD_DISTANCE=distance, MIN_HEIGHT=1 / 1000, HEIGHT_SCALE=1 / 1000):
                return len(front_numbers.FrontNumbers(world, [(owners, units, countries)]).tracks)

        self.assertEqual(fronts(1), 1)
        self.assertEqual(fronts(1, held=0), 1)
        self.assertEqual(fronts(1, defenders=9), 1)
        for name, options in (("more soldiers", {"landed": 3}), ("more land", {"landed": 1, "held": 3}),
                              ("far away", {"landed": 1, "distance": 3}),
                              ("another enemy", {"landed": 1, "other_enemy": True}), ("inland", {"landed": 1, "sea": False})):
            with self.subTest(name):
                self.assertEqual(fronts(**options), 2)

    def test_a_border_splits_if_only_one_side_is_close(self):
        # B is on both sides of A, as Germany and Portugal are beside Spain.
        columns = 3 + 2 * front_numbers.JOIN_DISTANCE
        troops = {1: [unit("B")], 2: [unit("A")], columns - 3: [unit("A")], columns - 2: [unit("B")]}
        around = "BB" + "A" * (columns - 4) + "BB"
        self.assertEqual(len(self.history(columns, [(around, troops)]).tracks), 2)
        # A short gap in one line does not split it.
        gap = {(x, y, 0): "A" if x < 2 else "C" if y == 1 else "B" for x in range(4) for y in range(ROWS)}
        self.assertEqual(len(self.history(4, [(gap, {1: [unit("A")], 2: [unit("B")]})]).tracks), 1)

    def test_a_side_that_attacks_from_two_lands_has_two_fronts(self):
        # A is so narrow that both borders are close, as Finland is between Sweden and the Soviet Union.
        troops = {2: [unit("B")], 3: [unit("A")], 4: [unit("B")]}
        for land, most, fronts in (("BBBABBB", 1, 2), ("BBBABBB", 3 * ROWS, 1)):
            with self.subTest(most=most), mock.patch.object(front_numbers, "BEACHHEAD_LAND", most):
                self.assertEqual(len(self.history(7, [(land, troops)]).tracks), fronts)
        # The two parts of B are one land here.
        around = {(x, y, 0): "A" if x == 3 and y else "B" for x in range(7) for y in range(ROWS)}
        with mock.patch.object(front_numbers, "BEACHHEAD_LAND", 1):
            self.assertEqual(len(self.history(7, [(around, {2: [unit("B")], 3: [unit("A")]})]).tracks), 1)

    def test_the_parts_of_a_front_stay_one_front_while_they_are_close(self):
        most = front_numbers.JOIN_DISTANCE + 2
        columns = most + 7

        def land(gap, right=2):
            """A has the top rows. It also has all rows between two parts of B that are this many columns apart."""
            return {(x, y, 0): "A" if y < (2 if x < 3 else right) or 3 <= x < 2 + gap else "B" for x in range(columns) for y in range(ROWS)}

        troops = {0: [unit("A")], columns - 1: [unit("A", 50)]}
        # The border of a part can also move while the part is cut off.
        whole, close, far, moved = land(1), land(most), land(most + 1), land(most - 1, right=3)
        for name, turns, expected in (("cut off", (whole, close, close), [1, 1, 1]), ("cut off and moved", (whole, moved), [1, 1]),
                                      ("too far apart", (whole, close, far), [1, 1, 2]),
                                      ("started separately", (close, close), [2, 2]), ("close again", (whole, far, close), [1, 2, 2])):
            with self.subTest(name), mock.patch.multiple(front_numbers, HEIGHT_SCALE=1 / 1000, MIN_HEIGHT=1 / 1000, SHARE_GAP=NEVER, KEEP_DISTANCE=most):
                numbers = self.history(columns, [(owners, troops) for owners in turns])
                shown = [self.shown(numbers, turn) for turn in range(len(turns))]
                self.assertEqual([len(fronts) for fronts in shown], expected)
                for fronts in shown:
                    self.assertEqual(round(sum(front.values[front_numbers.SOLDIERS].sum() for front in fronts)), 1500)

    def test_a_beachhead_does_not_lose_its_number_when_the_parts_of_a_front_near_it_stay_together(self):
        # A has a landing in the first land column. It has more soldiers than the closest part of the main front, but not than both parts.
        most = front_numbers.JOIN_DISTANCE + 2
        near = 1 + front_numbers.BEACHHEAD_DISTANCE
        columns = near + most + 6

        def land(gap):
            cut = range(near + 3, near + 2 + gap)
            return {(x, y, 0): "A" if (x, y) == (1, 0) or x >= near and (y < 2 or x in cut) else "B" for x in range(columns) for y in range(ROWS)}

        troops = {1: [unit("A"), unit("A", 50)], near: [unit("A")], columns - 1: [unit("A")]}
        with mock.patch.multiple(front_numbers, HEIGHT_SCALE=1 / 1000, MIN_HEIGHT=1 / 1000, SHARE_GAP=NEVER, KEEP_DISTANCE=most):
            for turns, expected in (([land(most)], [1000, 1000, 1500]), ([land(1), land(most)], [1500, 2000])):
                numbers = self.history(columns, [(owners, troops) for owners in turns], water=(0,))
                shown = [label.soldiers for front in self.shown(numbers, len(turns) - 1) for label in front.labels]
                self.assertEqual(sorted(map(round, shown)), expected)

    def test_a_new_enemy_behind_a_narrow_country_has_its_own_front(self):
        troops = {2: [unit("B")], 3: [unit("A")], 4: [unit("B")]}
        for before in ("BBBABBB", "BBBACCC"):
            with self.subTest(before=before), mock.patch.object(front_numbers, "BEACHHEAD_LAND", 1):
                numbers = self.history(7, [(before, troops)] + [("BBBABBB", troops)] * 2)
                self.assertEqual([len(numbers.tracks), len(self.shown(numbers, 2))], [2, 2])

    def test_a_front_of_too_few_turns_has_no_numbers(self):
        troops = {2: [unit("A")], 3: [unit("B")]}
        war, peace = ("AAABBB", troops), (PEACE, troops)
        for short in (0, 1, 3):
            # A front of the first or the last turn can be longer than the recording.
            for before, turns, after, tracks in ((1, short, 1, 0), (1, short + 1, 1, 1), (0, short, 1, short > 0), (1, short, 0, short > 0)):
                with self.subTest(short=short, before=before, turns=turns, after=after):
                    recorded = [peace] * before + [war] * turns + [peace] * after
                    self.assertEqual(len(self.history(6, recorded, short_turns=short).tracks), tracks)

    def test_a_front_that_splits_for_a_short_time_keeps_its_soldiers(self):
        # B is on one side of A, and for too few turns on the other side too.
        one, both = "AAAAABB", "BBAAABB"
        troops = {2: [unit("A")], 4: [unit("A")], 5: [unit("B")]}
        turns = [(one, troops)] + [(both, {**troops, 1: [unit("B")]})] * 2 + [(one, troops)]
        self.assertEqual(len(self.history(7, turns, short_turns=1).tracks), 2)
        numbers = self.history(7, turns, short_turns=2)
        self.assertEqual(len(numbers.tracks), 1)
        front, = self.shown(numbers, 1)
        self.assertEqual(sorted(front.values[front_numbers.SOLDIERS].round()), [2000, 2000])

    def test_a_small_part_of_a_border_stays_with_the_larger_part(self):
        for soldiers, fronts in ((10, 1), (40, 2)):
            with self.subTest(soldiers=soldiers), mock.patch.object(front_numbers, "SMALL_PART", 0.2):
                numbers = self.history(7, [("BBAAABB", {1: [unit("B")], 5: [unit("B", soldiers)]})])
                self.assertEqual(len(numbers.tracks), fronts)
                total = sum(front.values[front_numbers.SOLDIERS].sum() for front in self.shown(numbers, 0))
                self.assertEqual(round(total), 1000 + 10 * soldiers)

    def test_two_fronts_become_one_without_showing_soldiers_twice(self):
        # C is between two parts of B, and then B takes its land.
        world = self.world(4)
        apart = {(x, y, 0): "A" if x < 2 else "C" if y in (1, 2) else "B" for x, y, _zero in world.map_data}
        joined = {color: "B" if owner == "C" else owner for color, owner in apart.items()}
        units = {(0, 0, 0): [unit("A")], (0, 3, 0): [unit("A", 50)]}
        countries = {"A": {"at_war_with": ["B"]}, "B": {}, "C": {}}
        turns = [(owners, units, countries) for owners in (apart, apart, joined, joined)]
        with mock.patch.multiple(front_numbers, HEIGHT_SCALE=1 / 1000, MIN_HEIGHT=1 / 1000, SHARE_GAP=NEVER):
            numbers = front_numbers.FrontNumbers(world, turns)
        for position, count in ((0, 2), (0.9, 2), (1, 1), (1.5, 1), (2, 1), (2.5, 1)):
            with self.subTest(position=position):
                fronts = self.shown(numbers, position)
                self.assertEqual(len(fronts), count)
                self.assertEqual(round(sum(front.values[front_numbers.SOLDIERS].sum() for front in fronts)), 1500)
        self.assertEqual(sorted(front.opacity for front in self.shown(numbers, 1.5, fade=1)), [0.5, 1])

    def test_a_shared_number_goes_from_one_recorded_total_to_the_next(self):
        # C can be between two parts of B. The two fronts of A share its number.
        parts = {(x, y, 0): "A" if x < 2 else "C" if y in (1, 2) else "B" for x in range(4) for y in range(ROWS)}
        whole = {color: "B" if owner == "C" else owner for color, owner in parts.items()}
        near = {(0, 0, 0): [unit("A")], (0, 3, 0): [unit("A", 50)]}
        # A is between B and C, and then C has no land.
        between, alone = ({(x, y, 0): land[x] for x in range(9) for y in range(ROWS)} for land in ("BBAAAAACC", "BBAAAAAAA"))
        far = {(2, 0, 0): [unit("A")], (6, 0, 0): [unit("A", 50)]}
        for name, (before, after), units, enemies, expected in (
                ("split", (whole, parts), near, "B", (1500, 1500)), ("merge", (parts, whole), near, "B", (1500, 1500)),
                ("end", (between, alone), far, "BC", (1500, 1000)), ("start", (alone, between), far, "BC", (1000, 1500))):
            countries = {"A": {"at_war_with": list(enemies)}, "B": {}, "C": {}}
            turns = [(owners, units, countries) for owners in (before, before, before, after, after, after)]
            with mock.patch.multiple(front_numbers, HEIGHT_SCALE=1 / 1000, MIN_HEIGHT=1 / 1000, SHARE_GAP=1000, SPLIT_GAP=1000, KEEP_DISTANCE=0):
                numbers = front_numbers.FrontNumbers(self.world(max(x for x, _y, _zero in before) + 1), turns, show_flags=True, short_turns=0)
            self.assertTrue(any(len(group) > 1 for track in numbers.tracks for groups in track.groups for group in groups), name)
            totals = [expected[0]] * 3 + [expected[1]] * 3
            for smooth in (False, True):
                for step in range(51):
                    position = step / 10
                    index = min(int(position), 4)
                    recorded, weights = [index, index + 1], [1 - position + index, position - index]
                    if smooth:
                        recorded, weights = capture_spread.turn_weights(front_numbers.np.array([position]), 5)
                        recorded, weights = recorded.tolist(), weights[0]
                    with self.subTest(name, smooth=smooth, position=position):
                        shown = [label.soldiers for front in numbers.at(position, recorded, weights, 0.2)
                                 for label in front.labels if label.countries == ["A"]]
                        self.assertEqual(len(shown), 1)
                        self.assertAlmostEqual(shown[0], sum(weight * totals[turn] for turn, weight in zip(recorded, weights)), delta=1)

    def test_fronts_that_start_or_stop_to_share_a_number_keep_their_soldiers(self):
        # B is between A and C. When it has less land, one number is for both of its fronts.
        wide = ("AABBBBBBCC", {1: [unit("A")], 2: [unit("B")], 7: [unit("B", 50)], 8: [unit("C")]})
        narrow = ("AAAABBCCCC", {3: [unit("A")], 4: [unit("B")], 5: [unit("B", 50)], 6: [unit("C")]})
        for turns, large in (([wide] * 3 + [narrow] * 3, [1000] * 3 + [1500] * 3), ([narrow] * 3 + [wide] * 3, [1500] * 3 + [1000] * 3)):
            with mock.patch.multiple(front_numbers, HEIGHT_SCALE=1 / 12, SHARE_GAP=0.5, SPLIT_GAP=0.5):
                numbers = self.history(10, turns, [("A", "B"), ("C", "B")])
            for step in range(51):
                position = step / 10
                recorded, weights = capture_spread.turn_weights(front_numbers.np.array([position]), 5)
                with self.subTest(large=large, position=position):
                    shown = sorted(label.soldiers for front in numbers.at(position, recorded.tolist(), weights[0], 0)
                                   for label in front.labels if label.countries == ["B"])
                    expected = [sum(weights[0] * [large[turn] for turn in recorded])]
                    # The smaller front has its own number on the turns without a shared one.
                    expected[:0] = [500] * (large[int(position)] == 1000)
                    self.assertEqual(len(shown), len(expected))
                    for soldiers, right in zip(shown, expected):
                        self.assertAlmostEqual(soldiers, right, delta=1)

    def test_a_landing_or_pocket_shows_both_sides_until_it_ends(self):
        def land(own, *others):
            return {(x, y, 0): "A" if (x < own) != ((x, y) in others) else "B" for x in range(8) for y in range(ROWS)}

        landing = {0: [unit("A")] * 2, 1: [unit("B")], 5: [unit("A")], 6: [unit("B", 50)]}
        pocket = {1: [unit("B")], 2: [unit("A", 50)], 4: [unit("A")], 5: [unit("B")] * 2}
        for name, apart, ended, troops, expected in (
                ("landing that joins", land(1), land(4), landing, {"A": [1000, 2000], "B": [500, 1000]}),
                ("pocket that is destroyed", land(5, (1, 0), (1, 1)), land(5), pocket, {"A": [500, 1000], "B": [1000, 2000]})):
            with mock.patch.multiple(front_numbers, HEIGHT_SCALE=1 / 1000, MIN_HEIGHT=1 / 1000, SHARE_GAP=NEVER):
                numbers = self.history(8, [(apart, troops)] * 3 + [(ended, {**troops, 1: []})])
            for turn in range(3):
                with self.subTest(name, turn=turn):
                    labels = [label for front in self.shown(numbers, turn) for label in front.labels]
                    self.assertEqual({side: sorted(round(label.soldiers) for label in labels if side in label.countries) for side in "AB"}, expected)

    def test_a_longer_front_has_larger_numbers(self):
        world = self.world(12)
        heights = []
        for columns in (2, 6, 12):
            # A has the top half, and B has the first columns of the bottom half.
            owners = {(x, y, 0): "A" if y < 2 else "B" if x < columns else "C" for x, y, _zero in world.map_data}
            numbers = front_numbers.FrontNumbers(world, [(owners, {(0, 0, 0): [unit("A")]}, {"A": {"at_war_with": ["B"]}})])
            heights.append(self.shown(numbers, 0)[0].values[front_numbers.HEIGHT])
        self.assertEqual(heights, sorted(set(heights)))

    def test_the_two_numbers_keep_their_distance_while_the_front_turns(self):
        # The border goes from vertical to horizontal, so each number has a quarter turn between the two maps.
        columns = ROWS
        upright = {(x, y, 0): "A" if x < 2 else "B" for x in range(columns) for y in range(ROWS)}
        level = {(x, y, 0): "A" if y < 2 else "B" for x in range(columns) for y in range(ROWS)}
        troops = {0: [unit("A")], 3: [unit("A"), unit("B")]}
        numbers = self.history(columns, [(upright, troops), (level, troops), (upright, troops)])
        self.assertEqual(len(numbers.tracks), 1)
        directions = set()
        for step in range(41):
            front, = self.shown(numbers, step / 20)
            values = front.values
            first, second = front_numbers._numbers(values)
            across = front_numbers._axes(values[front_numbers.DIRECTION])[1]
            directions.add(round(values[front_numbers.DIRECTION]))
            self.assertGreaterEqual((first - second) @ across, front_numbers.SIDE_GAP * values[front_numbers.HEIGHT] - 1e-6)
        self.assertGreater(len(directions), 10)

    def test_a_front_of_one_turn_counts_toward_the_soldiers_of_the_turn_after_it(self):
        numbers = self.history(6, [(PEACE, {2: [unit("A")]}), ("AAABBB", {2: [unit("A")], 3: [unit("B")]}),
                                   (PEACE, {2: [unit("A", 50)], 3: [unit("B")]})], short_turns=0)
        shown = [sorted(round(value) for value in self.shown(numbers, position)[0].values[front_numbers.SOLDIERS]) for position in (1, 1.5)]
        self.assertEqual(shown, [[1000, 1000], [750, 1000]])
        self.assertEqual([len(self.shown(numbers, position)) for position in (0, 0.99, 2)], [0, 0, 0])

    def test_a_front_keeps_its_numbers_down_to_one_province(self):
        whole = {(x, y, 0): "A" if x < 2 else "B" for x in range(4) for y in range(ROWS)}
        # Only one province of B is left.
        small = {color: "B" if color == (3, 0, 0) else "A" for color in whole}
        troops = {1: [unit("A")], 3: [unit("B")]}
        kept, = self.history(4, [(whole, troops), (small, troops)]).tracks
        self.assertEqual((kept.first, kept.last), (0, 1))

    def test_a_number_does_not_move_to_a_front_that_shares_only_the_land_behind_it(self):
        # The land around both borders overlaps in each case.
        depth = front_numbers.FRONT_DEPTH
        columns = 3 * depth + 6
        for moved, tracks in ((depth + 1, 1), (depth + 2, 2)):
            with self.subTest(moved=moved):
                turns = [("A" * width + "B" * (columns - width), {width - 1: [unit("A")], width: [unit("B")]})
                         for width in (depth + 1, depth + 1 + moved)]
                numbers = self.history(columns, turns)
                self.assertEqual(len(numbers.tracks), tracks)
                places = [front.values[front_numbers.X] for position in (0, 0.5) for front in self.shown(numbers, position)]
                self.assertEqual(len(places), 2)
                (self.assertEqual if tracks == 2 else self.assertNotEqual)(*places)

    def test_a_front_goes_on_when_a_country_joins_a_faction(self):
        world = self.world(4)
        owners = {color: "AABB"[color[0]] for color in world.map_data}
        troops = {(1, 0, 0): [unit("A")], (2, 0, 0): [unit("B")]}
        turns = [(owners, troops, {"A": {"at_war_with": ["B"], "faction": faction}, "B": {}}) for faction in (None, "Pact", None)]
        front, = front_numbers.FrontNumbers(world, turns).tracks
        self.assertEqual((front.first, front.last), (0, 2))

    def test_numbers_fade_after_the_front_starts_and_after_it_ends(self):
        troops = {2: [unit("A")], 3: [unit("B")]}
        war = "AAABBB", troops
        numbers = self.history(6, [(PEACE, {}), war, war, (PEACE, troops), (PEACE, troops), (PEACE, troops)])
        def opacity(position, fade):
            return [round(front.opacity, 3) for front in self.shown(numbers, position, fade)]

        self.assertEqual([opacity(position, 0) for position in (0.9, 1, 2.9, 3)], [[], [1], [1], []])
        self.assertEqual([opacity(position, 0.5) for position in (0.9, 1.25, 1.5, 3, 3.25, 3.5)], [[], [0.5], [1], [1], [0.5], []])
        # A fade that is longer than the war starts to go back from the place that it reached.
        self.assertEqual([opacity(position, 4) for position in (2, 3, 4)], [[0.25], [0.5], [0.25]])
        # The start and the end of the recording are not the start and the end of a war.
        whole = self.history(6, [war, war])
        self.assertEqual([self.shown(whole, position, 1)[0].opacity for position in (0, 0.5, 1)], [1, 1, 1])

    def test_a_front_shows_while_its_border_moves_but_not_beside_the_front_that_replaces_it(self):
        def border_time(turn, starts, _involves):
            return turn - 1.5 if starts else turn + 1.5

        def shown_at(numbers, position):
            return len(numbers.at(position, [0], [1], 0, border_time))

        troops = {2: [unit("A")], 3: [unit("B")]}
        war, peace = ("AAABBB", troops), (PEACE, troops)
        numbers = self.history(6, [peace] * 4 + [war] * 2 + [peace] * 4)
        self.assertEqual([shown_at(numbers, position) for position in (2.4, 2.5, 4, 6, 7.4, 7.5)], [0, 1, 1, 1, 1, 0])
        # Two wars at the same place are one after the other.
        numbers = self.history(6, [peace] * 3 + [war, peace, war] + [peace] * 3, short_turns=0)
        self.assertEqual({shown_at(numbers, step / 10) for step in range(15, 75)}, {1})

    def test_close_fronts_move_apart_between_turns(self):
        numbers = self.history(6, [("AAABBB", {2: [unit("A")]})])
        (first,), (second,) = self.shown(numbers, 0), self.shown(numbers, 0)
        second.values[front_numbers.X] += second.values[front_numbers.HEIGHT] / 2
        self.assertGreater(front_numbers._too_close(numbers.world, first, second), 0)
        before = second.values[front_numbers.X] - first.values[front_numbers.X]
        numbers._push_apart([first, second])
        self.assertGreater(second.values[front_numbers.X] - first.values[front_numbers.X], before)

    def test_flags_show_the_countries_with_land_or_soldiers_at_the_front(self):
        # C sends soldiers for A. D is in the same faction, but it has no land or soldiers there.
        found = self.fronts("AAB", [("A", "B"), ("C", "B"), ("D", "B")], {1: [unit("C"), unit("A", 50)], 2: []},
                            factions={"A": "Pact", "C": "Pact", "D": "Pact"}, show_flags=True)
        self.assertEqual({side: [label["countries"] for label in labels] for side, labels in found.items()},
                         {"Pact": [["C", "A"]], "B": [["B"]]})
        hidden = self.fronts("AAB", [("A", "B")], {1: [unit("A")]})
        self.assertEqual([label["countries"] for labels in hidden.values() for label in labels], [[], []])

    def test_an_integrated_puppet_has_the_flag_of_its_master(self):
        world = self.world(4)
        owners = {color: "PPBB"[color[0]] for color in world.map_data}
        for kind, master, flags in ((c.PUPPET_TYPE_INTEGRATED, "A", ["A", "C"]), (c.PUPPET_TYPE_AUTONOMOUS, "A", ["C", "P", "A"]),
                                    (c.PUPPET_TYPE_INTEGRATED, "P", ["C", "P", "A"])):
            with self.subTest(kind=kind, master=master):
                countries = {**{name: {"at_war_with": ["B"], "faction": "Pact"} for name in "ACP"}, "B": {}}
                countries["P"] = {**countries["P"], "master": master, "puppet_type": kind}
                # The soldiers of the master and the puppet count together.
                units = {(1, 0, 0): [unit("P", 40), unit("A", 30), unit("C", 50)]}
                front, = front_numbers.FrontNumbers(world, [(owners, units, countries)], show_flags=True).tracks
                self.assertIn(flags, [list(flag_row) for flag_row in front.countries[0]])

    def test_flags_keep_their_order_when_the_armies_change(self):
        world = self.world(4)
        owners = {color: "AABB"[color[0]] for color in world.map_data}
        countries = {**{name: {"at_war_with": ["B"], "faction": "Pact"} for name in "ACD"}, "B": {}}
        turns = [(owners, {(1, 0, 0): group}, countries) for group in (
            [unit("A", 90), unit("C", 50)], [unit("A", 10), unit("C"), unit("D")], [unit("D")])]
        front, = front_numbers.FrontNumbers(world, turns, show_flags=True).tracks
        self.assertEqual([next(list(flag_row) for flag_row in sides if "A" in flag_row) for sides in front.countries],
                         [["A", "C"], ["A", "C", "D"], ["A", "D"]])

    def test_flags_do_not_cover_each_other_or_the_number(self):
        armies = [dict.fromkeys(range(count), 1000) for count in range(1, 12)]
        armies += [{number: soldiers for number, soldiers in enumerate(group)} for group in ((900, 60, 40, 0), (5, 1000, 0, 300, 300), (0, 0))]
        for before in armies:
            for after in (before, dict(zip(before, reversed(before.values()))), {}):
                for share in (0, 0.4, 0.99):
                    with self.subTest(before=before, after=after, share=share):
                        places, width = front_numbers._flag_places(before, after, share)
                        self.assertEqual(len(places), len(before))
                        for number, (left, top, wide, high) in enumerate(places):
                            self.assertGreater(left, 0)
                            self.assertGreaterEqual(top, -1e-9)
                            self.assertLessEqual(top + high, 1 + 1e-9)
                            self.assertLessEqual(left + wide, width + 1e-9)
                            for other_left, other_top, other_wide, other_high in places[:number]:
                                self.assertTrue(left >= other_left + other_wide or other_left >= left + wide
                                                or top >= other_top + other_high or other_top >= top + high)

    def test_a_country_with_fewer_soldiers_has_a_smaller_flag(self):
        def heights(before, after, share):
            return [height for _left, _top, _width, height in front_numbers._flag_places(before, after, share)[0]]

        with mock.patch.object(front_numbers, "SMALLEST_FLAG", 0.1):
            large, middle, small, empty = heights({"A": 640, "B": 320, "C": 40, "D": 0}, {}, 0)
            self.assertAlmostEqual(large / small, 4)
            self.assertAlmostEqual((middle / small) ** 2, 8)
            self.assertAlmostEqual(empty, front_numbers.FLAGS_HEIGHT * 0.1)
            # The sizes change without a jump until the next turn.
            before, after = {"A": 900, "B": 100}, {"A": 100, "B": 900}
            first = [heights(before, after, share)[0] for share in (0, 0.25, 0.5, 0.75, 1)]
            self.assertEqual(first, sorted(first, reverse=True))
            self.assertAlmostEqual(first[-1], heights(after, after, 0)[0])

    def test_the_flags_of_a_front_follow_its_soldiers_between_turns(self):
        world = self.world(4)
        owners = {color: "AABB"[color[0]] for color in world.map_data}
        countries = {**{name: {"at_war_with": ["B"], "faction": "Pact"} for name in "AC"}, "B": {}}
        turns = [(owners, {(1, 0, 0): [unit("A", most), unit("C", 100 - most)]}, countries) for most in (90, 10, 10)]
        numbers = front_numbers.FrontNumbers(world, turns, show_flags=True)
        sizes = []
        for position in (0, 0.5, 0.999, 1, 1.5, 2):
            front, = self.shown(numbers, position)
            label = next(label for label in front.labels if "A" in label.countries)
            sizes.append(label.flags[label.countries.index("A")][3])
        self.assertGreater(sizes[0], sizes[1])
        self.assertGreater(sizes[1], sizes[2])
        for size in sizes[2:]:
            self.assertAlmostEqual(size, sizes[3], delta=0.01)


if __name__ == "__main__":
    unittest.main()
