"""Coverage for fort construction, layering data, and combat protection."""

import unittest
from unittest.mock import patch


import data.constants as c
from data import queries
from map_logic.ai import ai_construction
from map_logic.system32 import combat_processor
from ui.widgets import ui_elements
from tests.stub_map_screen import MapDouble, map_double


def unit(owner, attack=0, defense=0, health=100000):
    return {
        "type": "Infantry",
        "owner": owner,
        "health": health,
        "max_health": health,
        "attack": attack,
        "defense": defense,
    }


class FortTests(unittest.TestCase):
    def test_fort_bonus_only_protects_owner_and_faction_members_in_combat(self):
        province = {"owner": "A", "buildings": ["Fort Lvl 20"], "units": []}
        countries = {
            "A": {"faction": "Allies", "at_war_with": ["C"]},
            "B": {"faction": "Allies", "at_war_with": ["C"]},
            "C": {"faction": "Enemy", "at_war_with": ["A", "B"]},
        }
        province["units"] = [unit("A"), unit("C")]

        expected = queries.get_fort_level(province) * c.FORT_DEFENSE_PER_LEVEL
        self.assertEqual(queries.get_fort_defense_bonus(province, unit("A"), countries), expected)
        self.assertEqual(queries.get_fort_defense_bonus(province, unit("B"), countries), expected)
        self.assertEqual(queries.get_fort_defense_bonus(province, unit("C"), countries), 0)

        province["units"] = [unit("A")]
        self.assertEqual(queries.get_fort_defense_bonus(province, unit("A"), countries), 0)

    def test_fort_bonus_reduces_damage_in_tile_combat(self):
        province = {
            "owner": "A",
            "buildings": ["Fort Lvl 20"],
            "units": [unit("A", defense=0), unit("C", attack=500)],
        }
        countries = {
            "A": {"at_war_with": ["C"]},
            "C": {"at_war_with": ["A"]},
        }

        # Combat resolution must apply the shared fort defense rule.
        target = province["units"][0]
        before = target["health"]
        bonus = queries.get_fort_level(province) * c.FORT_DEFENSE_PER_LEVEL
        combat_processor.apply_group_damage(
            500, [target],
            lambda defender: queries.get_fort_defense_bonus(
                province, defender, countries, combat_active=True),
        )
        self.assertEqual(target["health"], before - max(0, 500 - bonus))

    def test_fort_bonus_is_not_reduced_when_the_defender_is_wounded(self):
        province = {"owner": "A", "buildings": ["Fort Lvl 5"], "units": []}
        countries = {"A": {"at_war_with": ["B"]}, "B": {"at_war_with": ["A"]}}
        target = unit("A", health=100000)
        target["max_health"] = 100000
        target["health"] = 50000
        province["units"] = [target]

        before = target["health"]
        bonus = queries.get_fort_level(province) * c.FORT_DEFENSE_PER_LEVEL
        combat_processor.apply_group_damage(
            100, [target],
            lambda defender: queries.get_fort_defense_bonus(
                province, defender, countries, combat_active=True),
        )

        # Wounds must not reduce the fort's separate defense bonus.
        self.assertEqual(target["health"], before - max(0, 100 - bonus))

    def test_artillery_damages_fort_and_refunds_queued_upgrade(self):
        class Screen(MapDouble):
            pass

        screen = Screen()
        gun = {
            "type": "Artillery III", "owner": "B", "health": 1000,
            "max_health": 1000, "bombard_attack": 100,
            "order": {"type": "BOMBARD", "target_id": 2},
        }
        defender = unit("A")
        source = {"id": 1, "owner": "B", "neighbors": [2], "units": [gun]}
        target = {
            "id": 2, "owner": "A", "neighbors": [1],
            "buildings": ["Fort Lvl 5"], "units": [defender],
            "building_queue": [{
                "order_type": "BUILDING", "item_name": "Fort Lvl 6",
                "refund": {"cost_materials": 7000,
                            "cost_manpower": 0, "cost_fuel": 0},
            }],
        }
        screen.world.map_data = {1: source, 2: target}
        screen.world.id_to_province = {1: source, 2: target}
        screen.world.nation_data = {
            "A": {"materials": 0, "at_war_with": ["B"]},
            "B": {"at_war_with": ["A"]},
        }

        combat_processor.process_bombardments(screen)

        self.assertEqual(queries.get_fort_level(target), 4)
        self.assertEqual(target["building_queue"], [])
        self.assertEqual(screen.world.nation_data["A"]["materials"], 7000)
        self.assertEqual(gun["order"], {"type": "MOVE", "path": []})

    def test_ui_shows_fort_defense_as_a_separate_bonus(self):
        with patch.object(ui_elements, "draw_icon_row") as draw_row:
            ui_elements.draw_combat_stats(
                None, None, "", 0, 0, 100, 1, 0, 0, (200, 200, 200),
                labeled=False, defense_bonus=50,
            )

        entries = draw_row.call_args.args[3]
        self.assertIn((c.ICON_DEFENSE, "0 + 50"), entries)

    def test_ai_never_queues_fortifications(self):
        screen = map_double(map_data={"1": {}})
        prov = screen.world.map_data["1"]
        prov.update({"id": 1, "owner": "A", "cores": ["A"], "buildings": [],
                     "building_queue": []})
        data = {"materials": 100000, "manpower": 100000, "fuel": 100000, "research": {}}
        # Worth building on output alone, so only the rule keeps it off the queue.
        building_library = {
            "Fort Lvl 1": {"group": "fortification", "cost_materials": 1, "prod_materials": 1000},
        }
        flat = {"manpower": 1000, "materials": 1000, "fuel": 1000}
        state = {"econ": {"total_inc": flat, "upkeep": {}},
                 "inc_man": 1000, "inc_mat": 1000, "inc_fuel": 1000,
                 "upk_man": 0, "upk_mat": 0, "upk_fuel": 0}

        ai_construction._apply_construction_logic(
            screen, "A", data, [prov], building_library, state)

        self.assertEqual(prov["building_queue"], [])

if __name__ == "__main__":
    unittest.main()
