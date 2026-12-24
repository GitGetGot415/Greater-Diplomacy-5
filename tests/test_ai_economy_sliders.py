"""The AI's conscription and fuel-conversion sliders.

saves/runv3: the Soviet Union had 50,000 manpower banked, so the conscription
slider's emergency branch converted three quarters of its manpower income. What
it kept fell below its manpower upkeep, the purchase loop's upkeep cap then
refused every purchase, and the army stopped growing. Germany, short of fuel
with materials to spare, used half of its legal fuel conversion and could not
afford a single tank.
"""

import unittest
from unittest.mock import patch

import data.constants as c
from map_logic.ai import ai_tuning
from data import queries
from map_logic.ai import ai_construction


def state(raw_man=20000, upk_man=6000, ratio_man=0.3, ratio_mat=0.4,
          target_man=1.2, target_mat=0.9, raw_fuel=0, upk_fuel=0, gross_mat=0):
    return {"raw_man": raw_man, "upk_man": upk_man, "ratio_man": ratio_man,
            "ratio_mat": ratio_mat, "target_man": target_man, "target_mat": target_mat,
            "raw_fuel": raw_fuel, "upk_fuel": upk_fuel, "gross_mat": gross_mat}


class ConscriptionFloorTests(unittest.TestCase):
    def test_an_emergency_never_converts_below_what_upkeep_needs(self):
        data = {"manpower": ai_tuning.AI_RESOURCE_CONVERSIONS["conscription"]["emergency"] + 1, "materials": 50000}
        ai_construction._update_conscription_slider(data, state())
        kept = data["conscription_slider"] * 20000
        self.assertLessEqual(6000 / kept, c.AI_UPKEEP_TARGETS["manpower"] + 1e-9)

    def test_with_no_upkeep_to_cover_the_emergency_branch_still_converts(self):
        data = {"manpower": ai_tuning.AI_RESOURCE_CONVERSIONS["conscription"]["emergency"] + 1, "materials": 50000}
        ai_construction._update_conscription_slider(data, state(upk_man=0))
        self.assertLess(data["conscription_slider"], 1.0)

    def test_the_floor_never_exceeds_keeping_everything(self):
        data = {"manpower": ai_tuning.AI_RESOURCE_CONVERSIONS["conscription"]["emergency"] + 1, "materials": 50000}
        ai_construction._update_conscription_slider(data, state(upk_man=10 ** 9))
        self.assertEqual(data["conscription_slider"], 1.0)


class FuelConversionTests(unittest.TestCase):
    MAX = 0.14
    MATERIALS = 100000

    def convert(self, fuel, raw_fuel, upkeep, materials=None, **over):
        """The rate chosen by a country with this fuel stock, fuel income before conversion, and fuel upkeep."""
        rule = ai_tuning.AI_RESOURCE_CONVERSIONS["fuel"]
        data = {"materials": rule["min"] + 1 if materials is None else materials, "fuel": rule["panic_product"] + 1 + fuel}
        with patch.object(queries, "get_max_fuel_conversion", return_value=self.MAX):
            ai_construction._update_fuel_conversion_slider(
                data, state(raw_fuel=raw_fuel, upk_fuel=upkeep, gross_mat=self.MATERIALS, **over))
        return data["mat_to_fuel_slider"]

    def test_a_large_shortage_uses_the_whole_legal_conversion(self):
        self.assertEqual(self.convert(fuel=0, raw_fuel=0, upkeep=10 ** 9), self.MAX)

    def test_a_small_shortage_converts_only_what_upkeep_needs(self):
        rate = self.convert(fuel=0, raw_fuel=0, upkeep=1000)
        self.assertGreater(rate, 0.0)
        self.assertLess(rate, self.MAX)
        fuel = ai_tuning.AI_RESOURCE_CONVERSIONS["fuel"]["panic_product"] + 1
        drain = 1000 - rate * self.MATERIALS * c.FUEL_CONVERSION_RATIO
        self.assertAlmostEqual(fuel / drain, ai_tuning.AI_UPKEEP_HORIZON)

    def test_with_fuel_to_spare_it_converts_nothing(self):
        self.assertEqual(self.convert(fuel=0, raw_fuel=2000, upkeep=1000), 0.0)

    def test_a_stock_that_lasts_needs_no_conversion(self):
        self.assertEqual(self.convert(fuel=1000 * ai_tuning.AI_UPKEEP_HORIZON, raw_fuel=0, upkeep=1000), 0.0)

    def test_the_rate_does_not_depend_on_last_turns_rate(self):
        """The income in the economy result includes the conversion the last rate made."""
        economy = {"total_inc": {"manpower": 1, "materials": 1, "fuel": 700},
                   "upkeep": {"manpower": 0, "materials": 0, "fuel": 1000},
                   "gross_materials": self.MATERIALS, "breakdown": {"fuel": {"conversion": 600}}}
        with patch.object(ai_construction, "world_for"), patch.object(queries, "get_enemies", return_value=()):
            result = ai_construction._compute_economy_ratios(None, "Avaria", {}, [], economy, {})
        self.assertEqual((result["raw_fuel"], result["gross_mat"]), (100, self.MATERIALS))

    def test_a_country_short_of_materials_keeps_them(self):
        self.assertEqual(self.convert(fuel=0, raw_fuel=0, upkeep=1000, ratio_mat=1.0), 0.0)

    def test_piled_up_materials_are_converted_whatever_the_upkeep(self):
        spare = ai_tuning.AI_RESOURCE_CONVERSIONS["fuel"]["emergency"] + 1
        self.assertEqual(self.convert(fuel=0, raw_fuel=2000, upkeep=0, materials=spare), self.MAX)


if __name__ == "__main__":
    unittest.main()
