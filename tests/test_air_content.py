"""Air content uses the shared research, production and network rules."""
import copy
import json
import re
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pygame


import data.constants as c
from data import queries
from data.runtime_rules import RuntimeRules
from ui.dialogs import pickers
from ui.navigation import modal_stack
from data.multiplayer.realtime.session import MapRealtimeDriver, RealtimeError
from map_logic.ai import ai_tech_eval, ai_unit_eval
from map_logic.system32.research_processor import process_national_research
from tests import app_harness
from tests.research_fixtures import research_lock_cases
from tests.tournament_fixtures import fast_tournament_crypto
from tests.stub_map_screen import state_owner, map_double, sample_map_screen
from tests import test_tournament_moves as tournament_harness

# Read current content for checks of data use across systems.
AIR_CONTENT = {
    key: (data["years"][0], data.get("req", {}),
          data.get("level_names", {}).get("1", data["display_name"]))
    for key, data in queries.get_tech_tree().items() if data["category"] == "AIR"
}
AIRCRAFT_LEVEL_YEARS = {
    key: data["years"] for key, data in queries.get_tech_tree().items()
    if data["category"] == "AIR" and data.get("level_names")
}

def aircraft_cases():
    """Read aircraft names and unlock levels for checks of real content."""
    return [(queries.get_unit_research_requirement(name)[0], name)
            for name, stats in queries.get_unit_library().items() if stats.get("air_role")]


def aircraft_replacement_cases():
    """Derive replacement cases from the canonical rules and unit library."""
    library = queries.get_unit_library()
    aircraft_by_tech = {queries.get_unit_tech_key(queries.get_base_unit_name(name)): name
                        for name, stats in library.items() if stats.get("air_role")
                        and queries.get_unit_tier(name) <= 1}
    return [(obsolete, aircraft_by_tech[tech], tech)
            for obsolete in aircraft_by_tech.values()
            for tech in c.OBSOLESCENCE_RULES.get(queries.get_base_unit_name(obsolete), [])]


class AirCategoryMigrationTests(unittest.TestCase):
    def test_legacy_group_classification_preserves_air_membership(self):
        library = {
            "Legacy Wing": {"production_group": "Aerospace"},
            "Current Wing": {"production_group": "Air"},
            "Custom Unit": {"production_group": "Custom category"},
        }
        groups = queries.get_grouped_units(library, by_family=False)
        self.assertCountEqual(groups[queries.UNIT_GROUP_AIR], ["Legacy Wing", "Current Wing"])
        self.assertIn("Custom Unit", groups[queries.UNIT_GROUP_INFANTRY])

    def test_legacy_libraries_migrate_on_load_and_reload_in_place(self):
        for cache_key, field, legacy, current in (
            ("unit_library", "production_group", "Aerospace", "Air"),
            ("tech_tree", "category", "AEROSPACE", "AIR"),
        ):
            with self.subTest(library=cache_key), tempfile.TemporaryDirectory() as temporary:
                path = Path(temporary) / "library.json"
                old = {"entry": {field: legacy, "unknown_field": 17},
                       "mod_entry": {field: "MOD_CATEGORY"}}
                path.write_text(json.dumps(old), encoding="utf-8")
                with mock.patch.dict(queries._JSON_CACHE, {cache_key: {"path": str(path), "data": None}}):
                    library = queries._load_cached_json(cache_key)
                    self.assertEqual(library["entry"], {field: current, "unknown_field": 17})
                    self.assertEqual(library["mod_entry"][field], "MOD_CATEGORY")
                    self.assertIs(queries._load_cached_json(cache_key), library)
                    library["scenario_only_entry"] = {field: "SCENARIO"}
                    self.assertIs(queries._load_cached_json(cache_key, reload=True), library)
                    self.assertNotIn("scenario_only_entry", library)
                    self.assertEqual(library["entry"][field], current)
                    expected = copy.deepcopy(library)
                    queries.normalize_cached_json_names(cache_key, library)
                    self.assertEqual(library, expected)
                    queries.save_cached_json(cache_key, library)
                    self.assertEqual(json.loads(path.read_text(encoding="utf-8")), expected)

    def test_research_accepts_legacy_category_selection(self):
        from screens.game.research import Research_Screen
        screen = object.__new__(Research_Screen)
        with mock.patch.object(screen, "enforce_scroll_bounds"), mock.patch.object(screen, "refresh_ui"):
            screen.set_category("AEROSPACE")
        self.assertEqual(screen.current_category, "AIR")


class AirRulesTests(unittest.TestCase):
    def test_every_biplane_bomber_tier_can_finish_normal_research(self):
        tech = "biplane_bomber"
        library, tree = queries.get_unit_library(), queries.get_tech_tree()
        tiers = {queries.get_unit_research_requirement(name, library)[1]: name
                 for name, stats in library.items() if stats["metadata"]["family"] == "Biplane Bomber"}
        self.assertEqual(tree[tech]["max_lvl"], max(tiers))
        research = queries.edited_research_levels({}, tech, 1, True, tree)
        research[tech] = 0
        country = {"research": research, "research_queue": []}
        game = map_double(nation_data={"A": country}, player_country="A", scenario_settings={},
                               time_manager=SimpleNamespace(year=c.END_YEAR, day=1, month_index=0),
                               show_feedback=mock.Mock())
        for level, name in sorted(tiers.items()):
            with self.subTest(unit=name):
                self.assertFalse(queries.is_unit_unlocked(name, research, library))
                selection = queries.canonical_research_selection(country, [tech], tree)
                self.assertEqual(selection["projects"][0]["points_remaining"], tree[tech]["cost"])
                country["research_queue"] = selection["projects"]
                country["research_queue"][0]["points_remaining"] = 0
                with mock.patch("map_logic.politics.research_multiplier", return_value=1):
                    process_national_research(game)
                self.assertEqual(country["research_queue"], [])
                self.assertEqual(research[tech], level)
                self.assertTrue(queries.is_unit_unlocked(name, research, library))
                self.assertIn(name, ai_unit_eval.buildable_units(research, library))

    def test_aircraft_research_requirements_are_enforced_for_every_air_tech(self):
        tree = queries.get_tech_tree()
        for tech, locked, unlocked in research_lock_cases(tree, "AIR"):
            with self.subTest(tech=tech):
                requirements = queries.get_tech_requirements(tree[tech], unlocked[tech] + 1)
                self.assertFalse(queries.check_tech_requirements(locked, requirements, unlocked[tech] + 1))
                self.assertTrue(queries.check_tech_requirements(unlocked, requirements, unlocked[tech] + 1))

    def test_jet_transport_content_matches_its_generated_recipes(self):
        from data.generators.generate_data import build_research_template_text, build_unit_data_text

        tech_key = "jet_transport"
        technology = queries.get_tech_tree()[tech_key]
        generated_technology = json.loads(build_research_template_text())[tech_key]
        self.assertEqual(technology, generated_technology)

        library = queries.get_unit_library()
        generated_units = json.loads(build_unit_data_text())
        for level in range(1, technology["max_lvl"] + 1):
            name = f"{technology['display_name']} {c.ROMAN_NUMERALS[level]}"
            with self.subTest(unit=name):
                self.assertEqual(library[name], generated_units[name])

    def test_each_aircraft_level_unlocks_library_stats_for_players_and_ai(self):
        library = queries.get_unit_library()
        tree = queries.get_tech_tree()
        research_index = queries.get_unit_research_index(library)
        unit_unlocks = queries.get_unit_unlock_index()
        for tech, years in AIRCRAFT_LEVEL_YEARS.items():
            base = tree[tech]["display_name"]
            for level in range(1, len(years) + 1):
                name = f"{base} {c.ROMAN_NUMERALS[level]}"
                with self.subTest(unit=name):
                    created = queries.create_unit_dict(name, "A", library)
                    for field in ("health", "attack", "defense", "speed"):
                        self.assertEqual(created[field], library[name][field])
                    self.assertEqual(queries.get_unit_research_requirement(name), (tech, level))
                    before = {tech: level - 1}
                    after = {tech: level}
                    self.assertFalse(queries.is_unit_unlocked(name, before))
                    self.assertTrue(queries.is_unit_unlocked(name, after))
                    self.assertEqual(ai_tech_eval.units_unlocked_by(
                        tech, before, library, research_index=research_index), (name,))
                    self.assertIn(name, ai_unit_eval.buildable_units(after, library, research_index=research_index))
                    self.assertTrue(set(queries.get_air_unit_traits(name)).issubset(
                        queries.get_tech_unlocks(tech, level, unit_unlocks=unit_unlocks)))
                    self.assertIsNone(queries.get_upgrade_target(name, after, library, tree))
                    if level > 1:
                        self.assertEqual(queries.get_upgrade_target(f"{base} I", after, library, tree), name)

    def test_each_aircraft_prerequisite_must_be_met(self):
        tree = queries.get_tech_tree()
        for tech in AIR_CONTENT:
            requirements = tree[tech].get("req", {})
            self.assertTrue(queries.check_tech_requirements(requirements, requirements))
            for prerequisite, required_level in requirements.items():
                missing = dict(requirements, **{prerequisite: required_level - 1})
                with self.subTest(tech=tech, prerequisite=prerequisite):
                    self.assertFalse(queries.check_tech_requirements(missing, requirements))

    def test_air_capability_helpers_read_current_library_flags(self):
        for name, stats in queries.get_unit_library().items():
            if not stats.get("air_role"):
                continue
            with self.subTest(unit=name):
                self.assertEqual(queries.air_unit_can_patrol({"type": name}),
                                 not stats.get("air_consumable", False)
                                 and not stats.get("air_transport_capacity", 0))
                self.assertEqual(queries.air_unit_can_damage_forts({"type": name}),
                                 bool(stats.get("air_damages_forts", False)))

    def test_legacy_production_choices_and_upgrade_targets_migrate_once(self):
        from data import migrations
        province = {"terrain": "plains",
                    "units": [{"type": "Biplane Fighter", "unit_id": "old-wing",
                               "order": {"type": "UPGRADE", "target_type": "Biplane Fighter"}}]}
        tree = {"flight_basics": {"max_lvl": 2, "req": {}},
                "test_aircraft": {"max_lvl": 1, "req": {"flight_basics": 2}}}
        country = {"research": {"test_aircraft": 1}, "research_progress": {"test_aircraft": 123},
                   "custom_production_units": ["Biplane Fighter", "Zeppelin"]}
        saved = {"nation_data": {"A": country}}
        def load():
            # The loader grants prerequisites after conversion, when the scenario selects its tree.
            migrations.upgrade_save(saved, {"P": province})
            migrations.grant_research_prerequisites(saved, tree)

        with mock.patch.object(queries, "get_tech_tree", return_value=tree):
            load()
            self.assertEqual(province["units"][0]["type"], "Biplane Fighter I")
            self.assertEqual(province["units"][0]["order"]["target_type"], "Biplane Fighter I")
            self.assertEqual(country["custom_production_units"], ["Biplane Fighter I", "Zeppelin I"])
            self.assertEqual(country["research"], {"test_aircraft": 1, "flight_basics": 2})
            self.assertEqual(country["research_progress"], {"test_aircraft": 123})
            expected = copy.deepcopy((province, country))
            load()
            self.assertEqual((province, country), expected)
        for new in migrations.LEGACY_AIRCRAFT_NAMES.values():
            self.assertIn(new, queries.get_unit_library())

    def test_fort_damage_capabilities_survive_data_generation(self):
        from data.generators.generate_data import build_unit_data_text
        library = queries.get_unit_library()
        generated = json.loads(build_unit_data_text())
        for name, stats in library.items():
            if not stats.get("air_role"):
                continue
            with self.subTest(unit=name):
                expected = bool(stats.get("air_damages_forts", False))
                self.assertEqual(queries.air_unit_can_damage_forts({"type": name}), expected)
                self.assertEqual(bool(generated[name].get("air_damages_forts", False)), expected)

    def test_fort_damage_notes_follow_capability_changes(self):
        stats = {"air_role": "fighter", "air_range_px": 80, "air_damages_forts": False}
        with mock.patch.object(queries, "get_unit_library", return_value={"Test Fighter": stats}):
            incapable = queries.get_air_unit_traits("Test Fighter")
            self.assertFalse(queries.air_unit_can_damage_forts({"type": "Test Fighter"}))
            stats["air_damages_forts"] = True
            capable = queries.get_air_unit_traits("Test Fighter")
            self.assertTrue(queries.air_unit_can_damage_forts({"type": "Test Fighter"}))
        self.assertEqual(len(incapable), len(capable))
        self.assertEqual(sum(a != b for a, b in zip(incapable, capable)), 1)

    def test_fort_damage_uses_current_type_not_unit_or_saved_transport_fields(self):
        library = {"Test Bomber": {"air_role": "bomber", "air_damages_forts": True},
                   "Test Fighter": {"air_role": "fighter", "air_damages_forts": False},
                   "Convoy": {"naval_unit": True, "health": 100, "attack": 0, "defense": 0, "speed": 1}}
        self.enterContext(mock.patch.object(queries, "get_unit_library", return_value=library))
        bomber = {"type": "Test Bomber"}
        self.assertTrue(queries.air_unit_can_damage_forts(bomber))
        fighter = {"type": "Test Fighter", "air_damages_forts": True}
        self.assertFalse(queries.air_unit_can_damage_forts(fighter))
        queries.load_transport(bomber, "Convoy")
        bomber["air_damages_forts"] = True
        self.assertFalse(queries.air_unit_can_damage_forts(bomber))
        queries.revert_transport(bomber)
        self.assertTrue(queries.air_unit_can_damage_forts(bomber))

    def test_researched_replacements_make_aircraft_obsolete_for_ui_and_ai(self):
        library = queries.get_unit_library()
        cases = aircraft_replacement_cases()
        self.assertTrue(cases)
        for obsolete, replacement, tech in cases:
            with self.subTest(unit=obsolete):
                research = {queries.get_unit_research_requirement(obsolete)[0]: 1, tech: 0}
                self.assertFalse(queries.is_unit_obsolete(queries.get_base_unit_name(obsolete), research))
                self.assertIn(obsolete, ai_unit_eval.buildable_units(research, library))
                research[tech] = 1
                self.assertTrue(queries.is_unit_obsolete(queries.get_base_unit_name(obsolete), research))
                self.assertNotIn(obsolete, ai_unit_eval.buildable_units(research, library))
                self.assertIn(replacement, ai_unit_eval.buildable_units(research, library))
                # Obsolescence filters the default list, not custom build legality.
                self.assertTrue(queries.is_unit_unlocked(obsolete, research))

    def test_legacy_aircraft_names_preserve_units_transports_and_queue(self):
        from data import migrations
        names = migrations.LEGACY_AIRCRAFT_NAMES
        province = {"terrain": "plains", "units": [{"type": old} for old in names],
                    "unit_queue": [{"unit_type": old, "turns_remaining": 2} for old in names]}
        # Aircraft no longer ride in Trucks. The step renames the cargo, then unpacks it on land.
        province["units"].append({"type": "Truck (Piston Bomber)", "original_type": "Piston Bomber",
                                  "unit_id": "bomber", "max_health": c.TRUCK_MAX_HP,
                                  "health": c.TRUCK_MAX_HP / 2, "original_max_health": 100})
        migrations.upgrade_save({}, {"P": province})
        self.assertEqual([unit["type"] for unit in province["units"][:-1]], list(names.values()))
        self.assertEqual([item["unit_type"] for item in province["unit_queue"]], list(names.values()))
        bomber = province["units"][-1]
        self.assertEqual((bomber["type"], bomber["unit_id"], bomber["health"]),
                         ("Monoplane Bomber I", "bomber", 50))
        self.assertNotIn("original_type", bomber)

    def test_air_research_notes_follow_the_unit_capabilities(self):
        for key, (_, _, name) in AIR_CONTENT.items():
            with self.subTest(unit=name):
                if name not in queries.get_unit_library():
                    self.assertEqual(queries.get_air_unit_traits(name), [])
                    continue
                with mock.patch.object(queries, "air_order_radius", wraps=queries.air_order_radius) as radius:
                    traits = queries.get_air_unit_traits(name)
                stats = queries.get_unit_library()[name]
                expected = {"AIR_DROP"} if stats.get("air_transport_capacity", 0) else {"AIR_ATTACK"}
                if not stats.get("air_consumable"):
                    expected.add("AIR_REPOSITION")
                # Patrol uses the strike radius (air_order_radius), so the note reads it once as "Strike / Patrol".
                self.assertEqual({call.args[1] for call in radius.call_args_list}, expected)
                self.assertTrue(traits)
                self.assertTrue(set(traits).issubset(queries.get_tech_unlocks(key, 1)))

    def test_air_notes_follow_changed_range_bonus_and_interception_data(self):
        stats = {"air_role": "fighter", "air_range_px": 333, "air_attack_multiplier": 11}
        with mock.patch.object(queries, "get_unit_library", return_value={"Test Fighter": stats}):
            traits = queries.get_air_unit_traits("Test Fighter")
            self.assertTrue(any(f"{queries.air_order_radius({'type': 'Test Fighter'}, 'AIR_ATTACK'):g}" in line
                                for line in traits))
            self.assertTrue(any(f"{stats['air_attack_multiplier']:g}" in line for line in traits))
            self.assertTrue(any(f"{stats['air_range_px']:g}" in line for line in traits))
        stats = {"air_role": "bomber", "air_range_px": 80}
        with mock.patch.object(queries, "get_unit_library", return_value={"Test Bomber": stats}):
            plain = queries.get_air_unit_traits("Test Bomber")
            stats["air_attack_multiplier"] = 0.25
            weak = queries.get_air_unit_traits("Test Bomber")
        self.assertEqual(len(weak), len(plain) + 1)
        self.assertTrue(any("0.25" in line for line in weak))
        stats = {"air_role": "rocket", "air_range_px": 80,
                 "air_consumable": True, "air_interception_immune": True}
        with mock.patch.object(queries, "get_unit_library", return_value={"Test Rocket": stats}):
            immune = queries.get_air_unit_traits("Test Rocket")
            stats["air_interception_immune"] = False
            interceptable = queries.get_air_unit_traits("Test Rocket")
        self.assertNotEqual(immune, interceptable)
        self.assertEqual(sum(a != b for a, b in zip(immune, interceptable)), 1)

    def test_aircraft_research_schema_has_one_year_per_level(self):
        tree = queries.get_tech_tree()
        for key, (year, requirements, name) in AIR_CONTENT.items():
            with self.subTest(tech=key):
                self.assertEqual(tree[key]["category"], "AIR")
                years = tree[key]["years"]
                self.assertEqual(tree[key]["max_lvl"], len(years))
                self.assertEqual(years, sorted(set(years)))
                self.assertEqual(tree[key]["display_name"], queries.get_base_unit_name(name))
                self.assertTrue(queries.check_tech_requirements(requirements, tree[key]["req"]))
                if requirements:
                    self.assertFalse(queries.check_tech_requirements({}, tree[key]["req"]))

    def test_air_roles_and_stats_share_ui_ai_unlocks(self):
        library = queries.get_unit_library()
        for key, (_, _, name) in AIR_CONTENT.items():
            with self.subTest(tech=key):
                if name not in library:
                    self.assertNotIn(name, library)
                    self.assertEqual(ai_tech_eval.units_unlocked_by(key, {}, library), ())
                    continue
                self.assertTrue(library[name]["air_role"])
                self.assertGreater(library[name]["air_range_px"], 0)
                self.assertFalse(queries.is_unit_unlocked(name, {}))
                self.assertTrue(queries.is_unit_unlocked(name, {key: 1}))
                self.assertIn(name, ai_tech_eval.units_unlocked_by(key, {}, library))
                self.assertIn(name, ai_unit_eval.buildable_units({key: 1}, library))
                self.assertEqual(queries.classify_unit_group(name, library[name]),
                                 queries.UNIT_GROUP_AIR)
                created = queries.create_unit_dict(name, "A", library)
                self.assertEqual(created["type"], name)
                self.assertEqual(created["health"], library[name]["health"])
                self.assertTrue(queries.is_air_unit(created))

    def test_exact_units_and_families_have_the_same_category(self):
        library = queries.get_unit_library()
        expected = [name for name, stats in library.items() if stats.get("air_role")]
        for by_family in (True, False):
            groups = queries.get_grouped_units(library, by_family=by_family)
            entries = set(map(queries.get_base_unit_name, expected)) if by_family else expected
            self.assertCountEqual(groups[queries.UNIT_GROUP_AIR], entries)
            self.assertFalse(set(expected).intersection(groups[queries.UNIT_GROUP_INFANTRY]))

    def test_research_completion_unlocks_production(self):
        country = {"research": {}, "research_queue": [
            {"tech_name": "biplane", "points_remaining": 1}]}
        map_ref = map_double(nation_data={"A": country}, player_country="A",
                                 time_manager=SimpleNamespace(year=queries.get_tech_tree()["biplane"]["years"][0],
                                                              day=1, month_index=0),
                                 scenario_settings={}, show_feedback=mock.Mock())
        with mock.patch("map_logic.politics.research_multiplier", return_value=1):
            process_national_research(map_ref)
        self.assertEqual(country["research_queue"], [])
        self.assertTrue(queries.is_unit_unlocked("Biplane Fighter I", country["research"]))

    def test_existing_save_shape_preserves_techs_progress_and_unit_queue(self):
        map_ref = sample_map_screen()
        country = map_ref.world.nation_data["Avaria"]
        country.update(research={key: 1 for key in AIR_CONTENT},
                       research_queue=[{"tech_name": "jet_fighter", "points_remaining": 50}],
                       research_progress={"jet_engine": 75})
        province = next(iter(map_ref.world.map_data.values()))
        province["unit_queue"] = [{"unit_type": "Biplane Fighter I", "turns_remaining": 1}]
        saved = json.loads(json.dumps(queries.build_save_dict(map_ref)))
        self.assertEqual(saved["nation_data"]["Avaria"], country)
        self.assertEqual(saved["provinces"]["(7, 0, 0)"]["unit_queue"], province["unit_queue"])
        # Old saves use a sparse research dictionary: missing new keys are locked.
        self.assertFalse(queries.is_unit_unlocked("Biplane Fighter I", {"infantry_type": 1}))
        prerequisites = queries.get_tech_tree()["jet_bomber"].get("req", {})
        self.assertFalse(queries.is_unit_unlocked("Jet Bomber I", prerequisites))
        self.assertTrue(set(AIR_CONTENT).issubset(queries.get_time_appropriate_research(c.START_YEAR)))

    def test_icons_are_real_png_files(self):
        for key, (_, _, name) in AIR_CONTENT.items():
            folder = "images" if name not in queries.get_unit_library() else "classic"
            path = Path(c.ASSETS_ROOT_DIR) / folder / f"{queries.get_base_unit_name(name)}.png"
            with self.subTest(icon=path):
                self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")


@fast_tournament_crypto()
class AirRealtimeTests(unittest.TestCase):
    def setUp(self):
        self.rules = RuntimeRules()
        self.reset_map()
        queries.get_unit_library(self.map)
        before = copy.deepcopy(self.rules.libraries)
        self.addCleanup(self.assertEqual, self.rules.libraries, before)

    def reset_map(self):
        """Reset mutable game state while retaining this test's fixed scenario rules."""
        province = {"id": 1, "owner": "A", "cores": ["A"], "is_coastal": False,
                    "buildings": ["Basic Factory"], "unit_queue": [], "units": []}
        country = {"research": {}, "research_queue": []}
        for resource in c.ECON_RESOURCE_KEYS:
            country[resource] = 1 + sum(stats.get(f"cost_{resource}", 0)
                                      for stats in queries.get_unit_library().values())
        self.map = map_double(map_data={"home": province}, id_to_province={1: province},
                             nation_data={"A": country}, scenario_settings={}, runtime_rules=self.rules)
        self.driver = MapRealtimeDriver(self.map)

    def test_aircraft_gates_use_authoritative_research(self):
        for tech, (_, requirements, _) in AIR_CONTENT.items():
            command = {"type": "research_queue", "tech_names": [tech]}
            for prerequisite, required_level in requirements.items():
                self.map.world.nation_data["A"]["research"] = dict(requirements, **{prerequisite: required_level - 1})
                with self.subTest(tech=tech, prerequisite=prerequisite), self.assertRaises(RealtimeError):
                    self.driver.validate_draft("A", [command])
            self.map.world.nation_data["A"]["research"] = dict(requirements)
            project = self.driver.validate_draft("A", [command])[0]["projects"][0]
            self.assertEqual(project["tech_name"], tech)
            self.assertEqual(project["points_remaining"], queries.get_tech_tree()[tech]["cost"])

    def test_every_aircraft_tier_uses_server_research_and_production_stats(self):
        for tech, years in AIRCRAFT_LEVEL_YEARS.items():
            base = queries.get_tech_tree()[tech]["display_name"]
            for level in range(1, len(years) + 1):
                name = f"{base} {c.ROMAN_NUMERALS[level]}"
                command = {"type": "province_queue", "province_id": 1, "queue": "unit_queue",
                           "items": [{"unit_type": name, "turns_remaining": 0}]}
                with self.subTest(unit=name):
                    self.map.world.nation_data["A"]["research"] = {tech: level - 1}
                    with self.assertRaises(RealtimeError):
                        self.driver.validate_draft("A", [command])
                    self.map.world.nation_data["A"]["research"] = {tech: level}
                    item = self.driver.validate_draft("A", [command])[0]["items"][0]
                    self.assertEqual(item["turns_remaining"], queries.get_unit_library()[name]["production_time"])

    def test_research_requires_prerequisites_and_keeps_server_costs(self):
        command = {"type": "research_queue", "tech_names": ["jet_fighter"]}
        requirements = queries.get_tech_tree()["jet_fighter"]["req"]
        if requirements:
            with self.assertRaises(RealtimeError):
                self.driver.validate_draft("A", [command])
        self.map.world.nation_data["A"]["research"] = dict(requirements)
        canonical = self.driver.validate_draft("A", [command])[0]
        self.assertEqual(canonical["projects"][0]["points_remaining"],
                         queries.get_tech_tree()["jet_fighter"]["cost"])
        for names in (["biplane", "biplane"], [123], ["missing_tech"]):
            with self.subTest(names=names), self.assertRaises(RealtimeError):
                self.driver.validate_draft("A", [{"type": "research_queue", "tech_names": names}])

    def test_new_bomber_research_is_authoritative(self):
        for tech_key, unit_name in (("biplane_bomber", "Biplane Bomber I"), ("zeppelin", "Zeppelin I")):
            self.reset_map()
            command = {"type": "research_queue", "tech_names": [tech_key]}
            requirements = queries.get_tech_tree()[tech_key]["req"]
            if requirements:
                with self.assertRaises(RealtimeError):
                    self.driver.validate_draft("A", [command])
            self.map.world.nation_data["A"]["research"] = dict(requirements)
            projects = self.driver.validate_draft("A", [command])[0]["projects"]
            self.assertEqual(projects[0]["tech_name"], tech_key)
            self.assertEqual(projects[0]["points_remaining"],
                             queries.get_tech_tree()[tech_key]["cost"])

    def test_unit_orders_need_research_and_ownership_and_use_server_stats(self):
        for tech_key, unit_name in aircraft_cases():
            self.reset_map()
            command = {"type": "province_queue", "province_id": 1, "queue": "unit_queue",
                       "items": [{"unit_type": unit_name, "turns_remaining": 0, "refund": {}}]}
            with self.assertRaises(RealtimeError):
                self.driver.validate_draft("A", [command])
            self.map.world.nation_data["A"]["research"] = {tech_key: queries.get_unit_research_requirement(unit_name)[1]}
            canonical = self.driver.validate_draft("A", [command])[0]["items"][0]
            stats = queries.get_unit_library()[unit_name]
            self.assertEqual(canonical["turns_remaining"], stats["production_time"])
            self.assertEqual(canonical["refund"], {key: stats[key] for key in
                                                  ("cost_materials", "cost_manpower", "cost_fuel")})
            self.map.world.map_data["home"]["owner"] = "B"
            with self.assertRaises(RealtimeError):
                self.driver.validate_draft("A", [command])

    def test_tournament_intents_use_host_aircraft_costs_and_research(self):
        from map_logic.actions import production_actions
        for tech_key, unit_name in aircraft_cases():
            self.reset_map()
            harness = tournament_harness.TournamentMoveTests()
            host = tournament_harness.Host()
            host.world.runtime_rules = self.rules
            province = copy.deepcopy(self.map.world.map_data["home"])
            province.update(json_key="home", owner="Leader", cores=["Leader"],
                            is_coastal=queries.get_unit_metadata(unit_name)["recruitment"]["coastal"])
            host.world.map_data = {"home": province}
            host.world.id_to_province = {province["id"]: province}
            research = {tech_key: queries.get_unit_research_requirement(unit_name)[1]}
            research_queue = [{"tech_name": "jet_engine", "points_remaining": 50}]
            host.world.nation_data["Leader"].update(research=research.copy(), research_queue=copy.deepcopy(research_queue))
            stats = queries.get_unit_library()[unit_name]
            for resource in c.ECON_RESOURCE_KEYS:
                host.world.nation_data["Leader"][resource] = 1 + stats[f"cost_{resource}"]
            expected = production_actions.prepare_production(
                host, "Leader", province, "unit_queue", {"unit_type": unit_name}).order
            older_entry = {key: value for key, value in expected.items() if key != "refund"}
            command = {"type": "province_queue", "province_id": province["id"], "queue": "unit_queue", "items": [older_entry]}
            move = harness.player_data(host, player_intents=[command])
            with tempfile.TemporaryDirectory() as directory:
                path = harness.write_move(directory, "air.gd5move", "Leader", move)
                result = harness.import_moves(host, [path])
            self.assertEqual(result["loaded"], 1, result["rejections"])
            self.assertEqual(host.world.nation_data["Leader"]["research_queue"], research_queue)
            self.assertEqual(host.world.map_data["home"]["unit_queue"], [expected])
            self.assertEqual(host.world.nation_data["Leader"]["research"], research)


class AirScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.controller, cls.surface = app_harness.boot()
        cls.map = app_harness.boot_map()

    def setUp(self):
        self.research = self.controller.states["RESEARCH"]
        self.production = self.controller.states["PRODUCTION"]
        self.addCleanup(self.restore_screens)
        self.country = self.map.session.player_country
        nation_data = copy.deepcopy(self.map.world.nation_data)
        country = nation_data[self.country]
        country["research"] = {key: data["max_lvl"] for key, data in queries.get_tech_tree().items()}
        country["research_queue"] = []
        for resource in c.ECON_RESOURCE_KEYS:
            country[resource] = 1 + sum(stats.get(f"cost_{resource}", 0)
                                      for stats in queries.get_unit_library().values())
        self.enterContext(mock.patch.object(self.map.world, "nation_data", nation_data))
        self.enterContext(mock.patch.object(self.map.session, "tactical_mode", False))
        self.enterContext(mock.patch.object(self.map, "viewing_research_country", "", create=True))
        self.province = copy.deepcopy(next(p for p in self.map.world.map_data.values() if p["owner"] == self.country))
        self.province.update(buildings=["Basic Factory"], cores=[self.country], is_coastal=False,
                             unit_queue=[], building_queue=[])

    def restore_screens(self):
        self.research.start_research(self.map)
        self.production.start_with_province(self.map.selected_province, self.map)

    def test_single_level_labels_keep_canonical_types_in_modals_production_and_custom_choices(self):
        from tests.research_fixtures import fixture_metadata

        name, family, tech = "Fixture Wing I", "Fixture Wing", "fixture_wing"
        metadata = fixture_metadata(family=family)
        metadata.update(research={"tech": tech, "level": 1}, requirements=[{"tech": tech, "level": 1}],
                        display_name=family, tier_kind="roman", tier_label="I", division_suffix="")
        library = {name: {"health": 101, "attack": 13, "defense": 3, "speed": 1,
                         "cost_materials": 43, "cost_manpower": 17, "cost_fuel": 5, "production_time": 2,
                         "production_group": "Air", "air_role": "bomber", "air_range_px": 70,
                         "naval_unit": False, "metadata": metadata}}
        tree = {tech: {"category": "AIR", "display_name": family, "max_lvl": 1, "years": [1900],
                       "cost": 37, "req": {}, "level_names": {"1": name}}}
        country = self.map.world.nation_data[self.country]
        country.update(research={tech: 1}, custom_production_units=[])
        with mock.patch.object(queries, "get_unit_library", return_value=library), \
                mock.patch.object(queries, "get_tech_tree", return_value=tree):
            production = type(self.production)()
            self.research.start_research(self.map)
            self.research.set_category("AIR")
            node = next(button for button in self.research.elements if getattr(button, "is_tech_node", False))
            self.assertEqual(node.text, family)
            with mock.patch("screens.game.research._run_pygame_sub_screen"):
                node.callback()
            self.assertEqual(self.research.details_screen.modal_entities, [name])
            production.start_with_province(self.province, self.map)
            next(button for button in production.elements if getattr(button, "text", "") == family).callback()
            self.assertEqual(self.province["unit_queue"][-1]["unit_type"], name)
            with mock.patch.object(pickers, "open_checkbox_list") as picker:
                production.open_custom_unit_manager()
            item = next(item for item in picker.call_args.args[3] if getattr(item, "key", None) == name)
            self.assertEqual(item.label, family)
            picker.call_args.args[4]([item.key])
            self.assertEqual(country["custom_production_units"], [name])

    def test_research_category_callback_uses_air_data(self):
        self.research.start_research(self.map)
        categories = self.research.categories
        self.assertEqual(categories, ["INFANTRY", "TANKS", "NAVY", "AIR", "INDUSTRY", "COMPLETED"])
        labels = ["INFANTRY", "TANKS", "NAVY", "AIR", "INDUSTRY", "COMPLETED"]
        buttons = [el for el in self.research.elements if getattr(el, "text", None) in labels]
        self.assertEqual([button.text for button in buttons], labels)
        buttons[labels.index("AIR")].callback()
        self.assertEqual(self.research.current_category, "AIR")
        self.assertEqual({node["key"] for node in self.research.nodes["AIR"]}, set(AIR_CONTENT))
        for key, (_, _, name) in AIR_CONTENT.items():
            self.assertEqual(self.research.get_display_name(key, 1), queries.get_unit_display_name(name))
        self.research.draw(self.surface)
        self.research.set_category("COMPLETED")
        self.research.draw(self.surface)

    def test_aircraft_rules_button_works_only_in_air_research(self):
        self.research.start_research(self.map)
        for category in self.research.categories:
            with self.subTest(category=category), mock.patch("screens.game.research.dialogs.show_info") as show_info:
                self.research.set_category(category)
                button, = (el for el in self.research.elements if getattr(el, "text", None) == "?")
                self.assertEqual(button.disabled, category != "AIR")
                self.research.draw(self.surface)
                for event_type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                    self.research.handle_events([pygame.event.Event(event_type, button=1, pos=button.rect.center)])
                self.assertEqual(show_info.call_count, category == "AIR")

    def test_aircraft_rules_do_not_wrap(self):
        self.research.start_research(self.map)
        self.research.show_air_rules()
        wrapper = modal_stack.active()
        try:
            written_lines = "\n".join(f"- {rule}" for rule in queries.get_air_combat_rules()).split("\n")
            self.assertEqual(wrapper.screen.lines, written_lines)
            wrapper.draw(self.surface)
        finally:
            modal_stack.pop()

    def test_aircraft_rules_state_the_real_efficiency_equation(self):
        changed = {"AIR_STACK_EFFICIENCY_PENALTY": 0.125, "AIR_STACK_EFFICIENCY_BREAKPOINT": 9,
                   "AIR_STACK_LARGE_EFFICIENCY_BASE": 0.7, "AIR_STACK_LARGE_EFFICIENCY_PENALTY": 0.07,
                   "AIR_STACK_MIN_ATTACK_EFFICIENCY": 0.33}
        for settings in ({key: getattr(c, key) for key in changed}, changed):
            with self.subTest(settings=settings), mock.patch.multiple(c, **settings):
                rule = next(rule for rule in queries.get_air_combat_rules() if "√" in rule)
                base, penalty, large_base, large_penalty, minimum = (
                    float(value) / 100 for value in re.findall(r"([\d.]+)%", rule))
                breakpoint_count = int(re.search(r"above (\d+)", rule, re.IGNORECASE)[1])
                for count in range(1, 101):
                    start, step = (base, penalty) if count <= breakpoint_count else (large_base, large_penalty)
                    self.assertAlmostEqual(max(minimum, start - step * (count - 1) ** 0.5),
                                           queries.air_stack_attack_efficiency(count))
                examples = [re.findall(r"(\d+) aircraft: ([\d.]+)%", rule) for rule in queries.get_air_combat_rules() if "√" not in rule]
                examples = [example for found in examples for example in found]
                self.assertEqual([int(count) for count, _ in examples], [1, 2, 3, 4, 5, 10, 15, 20])
                for count, percent in examples:
                    self.assertAlmostEqual(float(percent) / 100, queries.air_stack_attack_efficiency(int(count)), places=3)

    def test_air_details_use_current_traits_and_cached_unlocks(self):
        self.research.start_research(self.map)
        for key, (year, _, name) in AIR_CONTENT.items():
            if key == "jet_engine":
                continue
            with self.subTest(unit=name):
                with mock.patch("screens.game.research._run_pygame_sub_screen"):
                    self.research.open_modal({"tech_key": key, "level": 1, "status": "COMPLETED",
                        "display_name": name, "target_year": year, "icon": None,
                        "cost": self.research.tech_cost(key)})
                details = self.research.details_screen
                self.assertTrue(set(queries.get_air_unit_traits(name)).issubset(details.modal_unlocks))
                with mock.patch.object(queries, "get_tech_unlocks", side_effect=AssertionError("frame traits")):
                    details.draw(self.surface)

    def test_aircraft_timeline_levels_follow_research_data(self):
        self.research.start_research(self.map)
        self.research.set_category("AIR")
        buttons = [element for element in self.research.elements if getattr(element, "is_tech_node", False)]
        expected = {(tech, level) for tech, data in self.research.tech_tree.items()
                    if data["category"] == "AIR" for level in range(1, data["max_lvl"] + 1)}
        self.assertEqual({(node["key"], node["lvl"]) for node in self.research.nodes["AIR"]}, expected)
        self.assertEqual(len(buttons), len(expected))
        for tech, level in expected:
            base = self.research.tech_tree[tech].get("display_name", "")
            name = self.research.tech_tree[tech].get("level_names", {}).get(str(level), base)
            self.assertEqual(self.research.get_display_name(tech, level), queries.get_unit_display_name(name))
            self.assertEqual(self.research.tech_year(tech, level), self.research.tech_tree[tech]["years"][level - 1])

    def test_production_air_damage_labels_use_current_multipliers_and_cache_results(self):
        from ui.rendering.font_manager import fonts
        library = dict(self.production.unit_library)
        fighters = [name for name, stats in library.items() if stats.get("air_role") == "fighter"]
        weak, plain = [name for name, stats in library.items() if stats.get("air_role") == "bomber"][:2]
        # Use artificial multipliers to check data propagation. A plane that is not a fighter has a label only if it has a multiplier.
        library[fighters[0]] = dict(library[fighters[0]], air_attack_multiplier=2.75)
        library[weak] = dict(library[weak], air_attack_multiplier=0.25)
        library[plain] = {key: value for key, value in library[plain].items() if key != "air_attack_multiplier"}
        self.enterContext(mock.patch.object(self.production, "unit_library", library))
        self.map.world.nation_data[self.country]["custom_production_units"] = fighters + [weak, plain]
        font_get = fonts.get
        small_font = mock.Mock(wraps=font_get("small"))
        with mock.patch.object(fonts, "get", side_effect=lambda name: small_font if name == "small" else font_get(name)):
            self.production.start_with_province(self.province, self.map)
        rows = [stats for _, stats, _, kind in self.production.active_bars if kind == "UNIT"]
        labeled = {id(stats): stats for stats in rows if stats.get("air_role") == "fighter" or stats.get("air_attack_multiplier", 1.0) != 1.0}
        self.assertIn(0.25, [stats.get("air_attack_multiplier") for stats in labeled.values()])
        labels = dict(self.production.air_damage_labels)
        self.assertEqual(set(labels), set(labeled))
        rendered_text = [call.args[0] for call in small_font.render.call_args_list]
        for stats in labeled.values():
            self.assertIn(f"(Air Dmg x{stats.get('air_attack_multiplier', 1.0):g})", rendered_text)
        self.production.additional_draw(self.surface)
        self.production.additional_draw(self.surface)
        self.assertTrue(all(self.production.air_damage_labels[key] is label for key, label in labels.items()))
    def test_production_groups_air_and_recruitment_rows(self):
        from screens.game.production import MISSILE_FAMILIES, SECTION_PANELS
        self.production.start_with_province(self.province, self.map)
        air_rows = recruitment_rows = 0
        for rect, stats, y, kind in self.production.active_bars:
            if kind == "UNIT" and stats.get("production_group") == queries.UNIT_GROUP_AIR:
                air_rows += 1
                self.assertTrue(self.production.air_start_y <= y < self.production.air_end_y)
            if kind == "BUILDING" and stats.get("group") == "recruitment":
                recruitment_rows += 1
                self.assertTrue(self.production.other_start_y <= y < self.production.other_end_y)
        families = [queries.get_base_unit_name(name) for _, _, name in AIR_CONTENT.values()
                    if name in queries.get_unit_library()]
        research = self.map.world.nation_data[self.country]["research"]
        aircraft = [family for family in families
                    if family not in MISSILE_FAMILIES and not queries.is_unit_obsolete(family, research)]
        # Every missile shares one row.
        self.assertEqual(air_rows, len(aircraft) + 1)
        self.assertEqual(recruitment_rows, 1)
        self.assertNotIn("recruit", [prefix for prefix, *_ in SECTION_PANELS])
        self.assertGreater(self.production.air_end_y, self.production.air_start_y)
        self.production.draw(self.surface)

    def missile_research(self, *families):
        """Research that unlocks exactly the first stage of these missile families."""
        return {queries.get_unit_tech_key(family): 1 for family in families}

    def click_missile_toggle(self, label, row=0):
        toggles = [button for button in self.production.elements if button.text == label]
        toggles[row].callback()

    def missile_rows(self):
        """The missile each missile row builds, from top to bottom."""
        from screens.game.production import MISSILE_FAMILIES
        library = self.production.unit_library
        names = {queries.get_condensed_unit_name(name, library): queries.get_base_unit_name(name)
                 for name in library if queries.get_base_unit_name(name) in MISSILE_FAMILIES}
        return [names[button.text] for button in self.production.elements if button.text in names]

    def test_missile_row_builds_the_default_until_a_toggle_picks_another(self):
        from screens.game.production import MISSILE_DEFAULT_FAMILIES, MISSILE_FAMILIES, MISSILE_VARIANTS
        rocket, flying_bomb = MISSILE_DEFAULT_FAMILIES
        country = self.map.world.nation_data[self.country]
        country["custom_production_units"] = []
        for families, expected in (((), []), ((flying_bomb,), [flying_bomb]),
                                   ((flying_bomb, rocket), [rocket]), (MISSILE_FAMILIES, [rocket])):
            with self.subTest(researched=families):
                country["research"] = self.missile_research(*families)
                self.production.start_with_province(self.province, self.map)
                self.assertEqual(self.missile_rows(), expected)

        for _key, family, label in MISSILE_VARIANTS:
            with self.subTest(toggle=label):
                self.click_missile_toggle(label)
                self.assertEqual(self.missile_rows(), [family])
        with mock.patch.object(self.production, "buy_unit") as buy:
            next(button for button in self.production.elements if button.text == queries.get_condensed_unit_name(
                self.production._highest_unlocked_tier(family), self.production.unit_library)).callback()
        buy.assert_called_once_with(self.production._highest_unlocked_tier(family))
        self.click_missile_toggle(label)
        self.assertEqual(self.missile_rows(), [rocket])

    def test_unresearched_missile_toggles_are_disabled(self):
        from screens.game.production import MISSILE_DEFAULT_FAMILIES, MISSILE_VARIANTS
        country = self.map.world.nation_data[self.country]
        country["custom_production_units"] = []
        researched = MISSILE_VARIANTS[0]
        country["research"] = self.missile_research(*MISSILE_DEFAULT_FAMILIES, researched[1])
        self.production.start_with_province(self.province, self.map)
        disabled = {label: next(button for button in self.production.elements if button.text == label).disabled
                    for _key, _family, label in MISSILE_VARIANTS}
        self.assertEqual(disabled, {label: label != researched[2] for _key, _family, label in MISSILE_VARIANTS})
        self.click_missile_toggle(MISSILE_VARIANTS[-1][2])
        self.assertEqual(self.missile_rows(), [MISSILE_DEFAULT_FAMILIES[0]])

    def test_custom_rocket_row_has_its_own_missile_toggles(self):
        from screens.game.production import MISSILE_DEFAULT_FAMILIES, MISSILE_FAMILIES, MISSILE_VARIANTS
        country = self.map.world.nation_data[self.country]
        country["research"] = self.missile_research(*MISSILE_FAMILIES)
        self.production.start_with_province(self.province, self.map)
        rocket = MISSILE_DEFAULT_FAMILIES[0]
        country["custom_production_units"] = [self.production._highest_unlocked_tier(rocket)]
        self.production.refresh_ui()
        _key, family, label = MISSILE_VARIANTS[0]
        self.click_missile_toggle(label, row=1)
        self.assertEqual(self.missile_rows(), [rocket, family])

    def test_a_later_missile_keeps_earlier_ballistic_missiles_buildable_for_the_ai(self):
        from screens.game.production import MISSILE_DEFAULT_FAMILIES, MISSILE_FAMILIES
        library = queries.get_unit_library()
        rocket, flying_bomb = MISSILE_DEFAULT_FAMILIES
        buildable = {queries.get_base_unit_name(name)
                     for name in ai_unit_eval.buildable_units(self.missile_research(*MISSILE_FAMILIES), library)}
        self.assertEqual(buildable & set(MISSILE_FAMILIES), set(MISSILE_FAMILIES) - {flying_bomb})

    def test_production_replacements_hide_default_rows_but_allow_custom_rows(self):
        country = self.map.world.nation_data[self.country]
        cases = aircraft_replacement_cases()
        self.assertTrue(cases)
        for obsolete, replacement, tech in cases:
            with self.subTest(unit=obsolete):
                country["research"] = {queries.get_unit_research_requirement(obsolete)[0]: 1,
                                       tech: 0}
                country["custom_production_units"] = [obsolete]
                self.production.start_with_province(self.province, self.map)
                old_label = queries.get_condensed_unit_name(obsolete, self.production.unit_library)
                new_label = queries.get_condensed_unit_name(replacement, self.production.unit_library)
                self.assertEqual(sum(button.text == old_label for button in self.production.elements), 2)

                country["research"][tech] = 1
                self.production.refresh_ui()
                old_row, = [button for button in self.production.elements if button.text == old_label]
                replacement_row, = [button for button in self.production.elements if button.text == new_label]
                with mock.patch.object(self.production, "buy_unit") as buy:
                    old_row.callback()
                    replacement_row.callback()
                self.assertEqual(buy.call_args_list, [mock.call(obsolete), mock.call(replacement)])

    def test_buy_boundary_rejects_unresearched_foreign_and_read_only_orders(self):
        self.production.start_with_province(self.province, self.map)
        scenarios = ({"research": {}}, {"tactical_mode": True}, {"player_country": "Other"},
                     {"player_country": "Spectator"})
        for changes in scenarios:
            with self.subTest(changes=changes), mock.patch.object(c, "SPECTATOR_CAN_EDIT_PRODUCTION", False):
                with mock.patch.dict(self.map.world.nation_data[self.country],
                                     {"research": changes["research"]} if "research" in changes else {}):
                    with ExitStack() as stack:
                        for key, value in changes.items():
                            if key != "research":
                                stack.enter_context(mock.patch.object(state_owner(self.map, key), key, value))
                        self.production.buy_unit("Biplane Fighter I")
            self.assertEqual(self.province["unit_queue"], [])
        self.production.buy_unit("Biplane Fighter I")
        self.assertEqual(self.province["unit_queue"][0]["unit_type"], "Biplane Fighter I")
