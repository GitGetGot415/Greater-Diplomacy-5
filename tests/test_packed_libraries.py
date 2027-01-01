"""The library files that store shared values once give full records."""

import tempfile
import unittest
from pathlib import Path

from data import packed_libraries

DEFAULTS = {"materials": 0, "at_war_with": [], "research": {"fixture_arms": 3, "fixture_ships": 0}}


class CountryFileTests(unittest.TestCase):
    def test_written_countries_read_back_as_full_records(self):
        countries = {
            "A": {"name": "A", "color": [1, 2, 3], "materials": 0, "at_war_with": [], "research": {"fixture_arms": 3, "fixture_ships": 0}},
            "B": {"name": "Other Name", "color": [4, 5, 6], "materials": 7, "at_war_with": ["A"],
                  "research": {"fixture_arms": 1, "fixture_ships": 0}}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "countries.json")
            packed_libraries.write_countries(countries, DEFAULTS, path)
            self.assertEqual(packed_libraries.read_library_file("country_data", path), countries)
        self.assertEqual(packed_libraries.pack_countries(countries, DEFAULTS)["countries"]["A"], {"color": [1, 2, 3]})

    def test_countries_do_not_share_their_default_values(self):
        first, second = packed_libraries.unpack_countries({"defaults": DEFAULTS, "countries": {"A": {}, "B": {}}}).values()
        first["at_war_with"].append("B")
        first["research"]["fixture_ships"] = 1
        self.assertEqual((second["at_war_with"], second["research"]["fixture_ships"]), ([], 0))
        self.assertEqual(DEFAULTS["at_war_with"], [])


class UnitFileTests(unittest.TestCase):
    def test_a_library_with_full_records_does_not_change(self):
        library = {"Fixture Gun I": {"attack": 5, "metadata": {"family": "Fixture Gun"}}, "Fixture Tank I": {"attack": 7}}
        self.assertEqual(packed_libraries.unpack_units(library), library)


if __name__ == "__main__":
    unittest.main()
