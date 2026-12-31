"""Units a quiet place does not need go to the front that does (ai_redeployment.Redeployment).

Avaria is at war with Bruland and at peace with Cirenia. Every board is one line
of tiles. Its west end is a front with Bruland.
"""

import unittest
from unittest.mock import patch

from data import queries
from map_logic.ai import ai_movement, ai_redeployment, ai_strike_orders, ai_tuning
from tests.test_ai_orders import GridScreen, fixture_unit

WATER = "Ocean"


def line(*owners):
    """{tile: (owner, neighbors)} for tiles 1, 2, 3... in a row."""
    last = len(owners)
    return {tile: (owner, [near for near in (tile - 1, tile + 1) if 1 <= near <= last]) for tile, owner in enumerate(owners, 1)}


class RedeploymentTests(unittest.TestCase):
    def setUp(self):
        library = {"Fixture Rifles": {"naval_unit": False}}
        self.enterContext(patch.object(ai_movement.queries, "get_unit_library", return_value=library))
        self.enterContext(patch.object(ai_tuning, "AI_FRONT_REACH_TURNS", 1))

    def board(self, *owners, **settings):
        self.screen = GridScreen(line(*owners), scenario_settings={"fog_of_war": False, "casus_belli_required": True, **settings})
        for province in self.screen.world.id_to_province.values():
            if province["owner"] == WATER:
                province["terrain"] = "coastal_sea"
            else:
                province["is_coastal"] = any(self.screen.world.id_to_province[near]["owner"] == WATER for near in province["neighbors"])
        return self.screen

    def place(self, tile, owner="Avaria", **stats):
        unit = fixture_unit(owner, **stats)
        self.screen.place(tile, unit)
        return unit

    def claim(self, claimant, *tiles):
        self.screen.world.nation_data[claimant]["claims"] = list(tiles)

    def plan(self):
        ai_movement.process_ai_unit_orders(self.screen, countries=["Avaria"])

    def short_front(self):
        """An enemy at the west end that the units there cannot match."""
        self.place(1, "Bruland", attack=100, health=1000)
        self.place(1, "Bruland", attack=100, health=1000)
        self.place(2, attack=100, health=1000)


class QuietBorderTests(RedeploymentTests):
    OWNERS = ("Bruland", *["Avaria"] * 6, "Cirenia")

    def test_a_guard_leaves_for_a_short_front_when_nobody_could_attack(self):
        self.board(*self.OWNERS)
        self.short_front()
        guard = self.place(7)
        self.place(8, "Cirenia", attack=1000)
        self.plan()
        self.assertEqual(guard["order"]["path"], [6], "Cirenia has no claim, so it cannot declare war")

    def test_a_guard_stays_against_a_neighbor_that_could_attack(self):
        self.board(*self.OWNERS)
        self.short_front()
        self.claim("Cirenia", 7)
        guard = self.place(7)
        self.place(8, "Cirenia", attack=1000)
        self.plan()
        self.assertEqual(guard["order"]["path"], [])

    def test_a_truce_makes_a_neighbor_harmless(self):
        self.board(*self.OWNERS)
        self.short_front()
        self.claim("Cirenia", 7)
        guard = self.place(7)
        self.place(8, "Cirenia", attack=1000)
        with patch.object(ai_movement.queries, "has_active_truce", return_value=True):
            self.plan()
        self.assertEqual(guard["order"]["path"], [6])

    def test_without_the_casus_belli_rule_any_neighbor_could_attack(self):
        self.board(*self.OWNERS, casus_belli_required=False)
        self.short_front()
        guard = self.place(7)
        self.place(8, "Cirenia", attack=1000)
        self.plan()
        self.assertEqual(guard["order"]["path"], [])

    def test_a_guard_stays_while_no_front_is_short(self):
        self.board(*self.OWNERS)
        self.place(2, attack=100, health=1000)
        guard = self.place(7)
        self.plan()
        self.assertEqual(guard["order"]["path"], [])

    def test_a_front_takes_only_what_it_lacks(self):
        self.board(*self.OWNERS)
        self.place(1, "Bruland")
        self.place(2)
        near, far = self.place(6), self.place(7)
        with patch.object(ai_tuning, "AI_FRONT_STRENGTH_MARGIN", 1.5):
            self.plan()
        self.assertEqual((near["order"]["path"], far["order"]["path"]), ([5], []))


class SpareUnitTests(RedeploymentTests):
    OWNERS = ("Bruland", *["Avaria"] * 6, "Cirenia")

    def test_a_secure_front_sends_its_spare_units_to_a_threatened_border(self):
        self.board(*self.OWNERS)
        self.place(1, "Bruland", attack=1, health=100)
        units = [self.place(2, attack=100, health=1000) for _ in range(4)]
        self.place(7)  # The lone guard that a quiet border had before was never reinforced.
        self.claim("Cirenia", 7)
        self.place(8, "Cirenia", attack=100, health=1000)
        with patch.object(ai_strike_orders, "_strike_group", return_value=None):
            self.plan()
        leaving = [unit for unit in units if unit["order"]["path"] == [3]]
        self.assertTrue(leaving, "the long march starts before the war is won")
        self.assertLess(len(leaving), len(units), "the front keeps what it needs")

    def test_an_even_front_sends_nobody(self):
        self.board(*self.OWNERS)
        self.place(1, "Bruland", attack=100, health=1000)
        units = [self.place(2, attack=100, health=1000) for _ in range(2)]
        self.place(7)
        self.claim("Cirenia", 7)
        self.place(8, "Cirenia", attack=100, health=1000)
        with patch.object(ai_strike_orders, "_strike_group", return_value=None):
            self.plan()
        self.assertNotIn([3], [unit["order"]["path"] for unit in units])


class StrandedUnitTests(RedeploymentTests):
    # An island (8), two sea tiles, then a mainland with the front.
    OWNERS = ("Bruland", "Avaria", "Avaria", "Avaria", "Avaria", WATER, WATER, "Avaria")

    def test_units_on_an_island_board_when_the_mainland_is_short_and_one_stays(self):
        self.board(*self.OWNERS)
        self.short_front()
        units = [self.place(8) for _ in range(3)]
        self.plan()
        self.assertEqual([unit["order"]["type"] for unit in units].count("CONVERT"), 2)

    def test_nobody_is_recalled_while_no_front_is_short(self):
        self.board(*self.OWNERS)
        self.place(2, attack=100, health=1000)
        units = [self.place(8) for _ in range(3)]
        self.plan()
        self.assertNotIn("CONVERT", [unit["order"]["type"] for unit in units])

    def test_a_convoy_sails_home_and_does_not_turn_back_when_the_need_is_met(self):
        self.board(*self.OWNERS)
        self.short_front()
        convoy = dict(self.place(7), type="Convoy (Fixture Rifles)")
        self.screen.world.id_to_province[7]["units"][:] = [convoy]
        self.plan()
        self.assertEqual(convoy["order"]["path"], [6, 5])
        self.screen.world.id_to_province[1]["units"].clear()
        self.plan()
        self.assertEqual(convoy["order"]["path"], [6, 5])

    def test_a_front_that_is_short_gets_only_the_convoys_a_landing_does_not_need(self):
        # The convoys wait at sea between the mainland and an enemy island with one weak defender.
        self.board("Bruland", "Avaria", "Avaria", "Avaria", "Avaria", WATER, WATER, "Bruland")
        self.place(8, "Bruland", attack=1, health=10)
        ready = [dict(self.place(7, attack=100, health=1000), type="Convoy (Fixture Rifles)") for _ in range(queries.typical_lane_slots() + 2)]
        self.screen.world.id_to_province[7]["units"][:] = ready

        def headings():
            self.plan()
            return [unit["order"]["path"][-1:] for unit in ready]

        # The outnumbered unit falls back a tile, so the enemy is two turns from the new front.
        with patch.object(ai_tuning, "AI_FRONT_REACH_TURNS", 2), patch.object(
                ai_redeployment.Crossings, "match", lambda crossings, travellers, kept=(): {index: (8, [8]) for index in range(len(travellers))}):
            self.assertEqual(headings().count([5]), 0, "with no short front the landing keeps everyone")
            self.short_front()
            self.assertEqual(headings().count([5]), 2)


if __name__ == "__main__":
    unittest.main()
