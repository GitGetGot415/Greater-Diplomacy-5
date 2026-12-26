"""Units a quiet place does not need go to the front that does (ai_movement._Redeployment).

Avaria is at war with Bruland and at peace with Cirenia. Every board is one line
of tiles. Its west end is a front with Bruland.
"""

import unittest
from unittest.mock import patch

from map_logic.ai import ai_movement, ai_tuning, ai_world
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


if __name__ == "__main__":
    unittest.main()
