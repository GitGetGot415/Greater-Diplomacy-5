"""Keep country appearance updates separate from gameplay fields."""

import copy
import unittest

from data import queries


class CountryAppearanceActionTests(unittest.TestCase):
    def test_identity_update_preserves_gameplay_and_copies_draft_values(self):
        countries = {"A": {"name": "Before", "materials": 7, "research": {"fixture": 2}}}
        draft = {"name": "After", "color": [10, 20, 30]}
        changed = queries.apply_country_appearance(countries, "A", draft)
        draft["color"][0] = 99
        self.assertEqual(set(changed), {"name", "color"})
        self.assertEqual(countries["A"]["materials"], 7)
        self.assertEqual(countries["A"]["research"], {"fixture": 2})
        self.assertIsNot(countries["A"]["color"], draft["color"])

    def test_gameplay_fields_are_rejected_before_mutation(self):
        countries = {"A": {"name": "Before", "materials": 7}}
        before = copy.deepcopy(countries)
        with self.assertRaises(ValueError):
            queries.apply_country_appearance(countries, "A", {"name": "After", "materials": 99})
        self.assertEqual(countries, before)

    def test_unknown_target_cannot_create_a_country(self):
        countries = {}
        with self.assertRaises(ValueError):
            queries.apply_country_appearance(countries, "missing", {"name": "After"})
        self.assertEqual(countries, {})
