"""Supply Drop calculation, orders, turn resolution, and mission help on small artificial maps."""

import data.constants as c
from data import queries
from tests.test_supply import SupplyFixture, division, game, province


class SupplyDropCalculationTests(SupplyFixture):
    def assert_supply(self, snapshot, unit, *fractions):
        for actual, expected in zip(snapshot.fractions(unit), fractions, strict=True):
            self.assertAlmostEqual(actual, expected)

    def assert_same_total(self, after, before):
        for resource in c.ECON_RESOURCE_KEYS:
            totals = [sum(area.production[resource] for area in snapshot.for_country("A").areas.values()) for snapshot in (after, before)]
            self.assertAlmostEqual(*totals)

    def test_drop_moves_the_base_provinces_output_without_creating_supply(self):
        factory = province(1, "A", [2], output=(100, 60, 20))
        plain = province(2, "A", [1], output=(0, 10, 0))
        pocket = province(3, "A", output=(0, 0, 0))
        home, cut_off = division(plain), division(pocket)
        world = game(factory, plain, pocket)
        before = queries.SupplySnapshot(world)
        self.assert_supply(before, home, 1, 0.7, 0.2)
        self.assert_supply(before, cut_off, 0, 0, 0)

        after = before.with_supply_drops([("A", 1, 3)])
        # Only the factory province's output travels. The rest of its area stays.
        self.assert_supply(after, cut_off, 1, 0.6, 0.2)
        self.assert_supply(after, home, 0, 0.1, 0)
        self.assert_same_total(after, before)
        # The original snapshot stays valid for the phases that already used it.
        self.assert_supply(before, home, 1, 0.7, 0.2)
        self.assert_supply(before, cut_off, 0, 0, 0)
        self.assertIs(before.with_supply_drops([]), before)

    def test_drop_takes_only_what_the_target_area_needs(self):
        factory = province(1, "A", output=(500, 500, 500))
        pocket = province(2, "A", [3], output=(40, 0, 0))
        inner = province(3, "A", [2])
        unit = division(inner)
        snapshot = queries.SupplySnapshot(game(factory, pocket, inner)).with_supply_drops([("A", 1, 2)])
        self.assert_supply(snapshot, unit, 1, 1, 1)
        self.assertEqual(snapshot.for_country("A").areas[1].production, {"manpower": 440, "materials": 400, "fuel": 400})
        self.assertEqual(snapshot.for_country("A").production_tiles[1], {"manpower": 440, "materials": 400, "fuel": 400})

    def test_extra_aircraft_and_several_targets_never_duplicate_supply(self):
        factory = province(1, "A", output=(100, 100, 100))
        near, far = province(2, "A"), province(3, "A")
        first, second = division(near), division(far)
        before = queries.SupplySnapshot(game(factory, near, far))
        self.assert_supply(before.with_supply_drops([("A", 1, 2)] * 3), first, 1, 1, 1)
        shared = before.with_supply_drops([("A", 1, 2), ("A", 1, 3)])
        self.assert_supply(shared, first, 0.5, 0.5, 0.5)
        self.assert_supply(shared, second, 0.5, 0.5, 0.5)
        self.assert_same_total(shared, before)

    def test_chain_passes_supply_through_a_stop_in_any_order(self):
        factory = province(1, "A", output=(300, 300, 300))
        stop = province(2, "A", output=(0, 50, 0))
        pocket = province(3, "A")
        for _ in range(3):
            division(pocket)
        before = queries.SupplySnapshot(game(factory, stop, pocket))
        for flights in ([("A", 1, 2), ("A", 2, 3)], [("A", 2, 3), ("A", 1, 2)]):
            with self.subTest(flights=flights):
                after = before.with_supply_drops(flights)
                self.assert_supply(after, pocket["units"][0], 1, 1, 1)
                self.assert_same_total(after, before)
        # A lost first flight leaves the stop's own output.
        self.assert_supply(before.with_supply_drops([("A", 2, 3)]), pocket["units"][0], 0, 1 / 6, 0)
        # A lost second flight leaves the factory's output at home, because the stop needs none.
        broken = before.with_supply_drops([("A", 1, 2)])
        self.assert_supply(broken, pocket["units"][0], 0, 0, 0)
        self.assertEqual(broken.for_country("A").areas[1].production["manpower"], 300)

    def test_chain_through_one_connected_area_reaches_the_pocket(self):
        factory = province(1, "A", [2], output=(100, 100, 100))
        stop = province(2, "A", [1])
        pocket = province(3, "A")
        unit = division(pocket)
        before = queries.SupplySnapshot(game(factory, stop, pocket))
        self.assert_supply(before.with_supply_drops([("A", 2, 3)]), unit, 0, 0, 0)
        self.assert_supply(before.with_supply_drops([("A", 1, 2), ("A", 2, 3)]), unit, 1, 1, 1)

    def test_loop_moves_each_output_once(self):
        first = province(1, "A", output=(100, 0, 0))
        second = province(2, "A", output=(0, 100, 0))
        one, two = division(first), division(second)
        before = queries.SupplySnapshot(game(first, second))
        after = before.with_supply_drops([("A", 1, 2), ("A", 2, 1)])
        self.assert_same_total(after, before)
        self.assert_supply(after, one, 0, 1, 0)
        self.assert_supply(after, two, 1, 0, 0)

    def test_drop_reaches_divisions_on_enemy_land_with_no_supply_area(self):
        factory = province(1, "A", output=(100, 100, 100))
        hostile = province(2, "B", [3])
        beyond = province(3, "B", [2])
        unit = division(hostile)
        before = queries.SupplySnapshot(game(factory, hostile, beyond))
        after = before.with_supply_drops([("A", 1, 2)])
        self.assert_supply(before, unit, 0, 0, 0)
        self.assert_supply(after, unit, 1, 1, 1)
        self.assert_same_total(after, before)

    def test_drop_helps_the_area_that_supplies_a_front_on_enemy_land(self):
        factory = province(1, "A", output=(100, 100, 100))
        pocket = province(2, "A", [3])
        hostile = province(3, "B", [2])
        unit = division(hostile)
        after = queries.SupplySnapshot(game(factory, pocket, hostile)).with_supply_drops([("A", 1, 3)])
        self.assert_supply(after, unit, 1, 1, 1)

    def test_allied_divisions_share_a_drop_without_duplicating_it(self):
        factory = province(1, "A", output=(100, 100, 100))
        pocket = province(2, "C")
        hostile = province(3, "B")
        mine, ally = division(pocket), division(pocket, "C")
        stranded = division(hostile, "C")
        world = game(factory, pocket, hostile)
        world.world.nation_data["C"]["at_war_with"] = ["B"]
        world.world.nation_data["B"]["at_war_with"].append("C")
        before = queries.SupplySnapshot(world)
        self.assertEqual(before.with_supply_drops([("A", 1, 3)]).fractions(stranded), (0, 0, 0), "C is not an ally yet")
        world.world.nation_data["A"]["puppets"] = ["C"]
        world.world.nation_data["C"]["master"] = "A"
        before = queries.SupplySnapshot(world)
        after = before.with_supply_drops([("A", 1, 2)])
        self.assertGreater(after.status(mine).readiness, 0)
        self.assertGreater(after.status(ally).readiness, 0)
        received = sum(after.fractions(unit)[1] * 100 for unit in (mine, ally))
        self.assertAlmostEqual(received + after.for_country("A").production_tiles[1]["materials"], 100)
        self.assert_supply(before.with_supply_drops([("A", 1, 3)]), stranded, 1, 1, 1)

    def test_base_that_loses_its_surplus_no_longer_supplies_an_ally(self):
        factory = province(1, "A", [2], output=(100, 100, 100))
        ally_land = province(2, "C", [1])
        pocket = province(3, "A")
        ally = division(ally_land, "C")
        division(pocket)
        world = game(factory, ally_land, pocket)
        world.world.nation_data["A"]["puppets"] = ["C"]
        world.world.nation_data["C"]["master"] = "A"
        before = queries.SupplySnapshot(world)
        self.assert_supply(before, ally, 1, 1, 1)
        after = before.with_supply_drops([("A", 1, 3)])
        self.assert_supply(after, pocket["units"][0], 1, 1, 1)
        self.assert_supply(after, ally, 0, 0, 0)

    def test_province_without_output_or_a_lost_base_delivers_nothing(self):
        empty, lost, pocket = province(1, "A"), province(2, "B", output=(100, 100, 100)), province(3, "A")
        unit = division(pocket)
        snapshot = queries.SupplySnapshot(game(empty, lost, pocket)).with_supply_drops([("A", 1, 3), ("A", 2, 3)])
        self.assert_supply(snapshot, unit, 0, 0, 0)
