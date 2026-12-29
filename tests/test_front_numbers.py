"""Frontline numbers count the soldiers of both sides of a recorded border at war."""

import unittest
from types import SimpleNamespace
from unittest import mock

from data import queries
from data.queries import strength
from ui.rendering import front_numbers

LIBRARY = {"Infantry": {"cost_manpower": 1000}, "Ship": {"cost_manpower": 1000, "naval_unit": True},
           "Plane": {"cost_manpower": 1000, "air_role": "fighter"}}
CELL = 32
ROWS = 4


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

    def fronts(self, land, wars, units, factions=None, **options):
        """Return {country or faction: [label]}. land has the owner of each column, and units has the units of each column."""
        world = self.world(len(land), **options)
        nations = {name: {"faction": (factions or {}).get(name)} for name in {*land, *(factions or {})}}
        for first, second in wars:
            nations[first].setdefault("at_war_with", []).append(second)
        owners = {color: land[color[0]] for color in world.map_data}
        placed = {(column, 0, 0): group for column, group in units.items()}
        names = {queries.get_country_faction_id(nations, name) or name: (factions or {}).get(name, name) for name in nations}
        labels = {}
        for blob in front_numbers.front_blobs(world, owners, placed, nations):
            labels.setdefault(names[blob["owner"][0]], []).append(blob)
        return labels

    def soldiers(self, *args, **options):
        return {side: sorted(round(label["soldiers"]) for label in labels) for side, labels in self.fronts(*args, **options).items()}

    def test_soldiers_follow_manpower_and_health_and_only_land_units_have_them(self):
        self.assertEqual(queries.get_unit_soldiers(unit("A", 60)), 600)
        self.assertEqual(queries.get_unit_soldiers(unit("A", type="Truck (Infantry)", original_type="Infantry")), 1000)
        with mock.patch.object(strength, "SOLDIERS_PER_MANPOWER", 7):
            self.assertEqual(queries.get_unit_soldiers(unit("A", 60)), 7 * 600)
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
        with mock.patch.object(front_numbers, "MIN_FRONT_PROVINCES", 2 * ROWS + 1):
            self.assertFalse(self.fronts("AABB", [("A", "B")], troops))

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
        # The land of B is so narrow that the numbers of its two fronts meet.
        land, wars = "AABCC", [("A", "B"), ("C", "B")]
        with mock.patch.object(front_numbers, "MIN_HEIGHT", 1 / 4), mock.patch.object(front_numbers, "MAX_HEIGHT", 1 / 4):
            for strong, weak in (("A", "C"), ("C", "A")):
                with self.subTest(strong=strong):
                    troops = {{"A": 1, "C": 3}[owner]: [unit(owner, health)] for owner, health in ((strong, 100), (weak, 50))}
                    self.assertEqual(set(self.fronts(land, wars, troops)), {strong, "B"})


if __name__ == "__main__":
    unittest.main()
