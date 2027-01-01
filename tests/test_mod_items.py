"""New units and buildings of mods must copy the game's own ones, keep working in a game, and never stop it."""

import copy
import itertools
import json
import unittest
from pathlib import Path
from unittest import mock

import pygame

from tests import app_harness
from tests.temp_mods import turn_on, use_temp_mods, write_mod_file

import data.constants as c
import mod_loader
from data import migrations, mod_changes, mod_items, queries, research_display
from data.map import load_map
from data.runtime_rules import RuntimeRules
from screens.editors import mod_maker_items
from ui.navigation import modal_stack
from ui.rendering import symbol_loader


def mod(mod_id="probe", **data):
    return mod_loader.Mod(mod_id, "", data=data)


def family_with(test, levels=1, file_name="units"):
    """A family of the game with some levels that passes a test of its first level."""
    return next(family for family, found in mod_items.families(file_name).items() if len(found) >= levels and test(found[0]))


def has_plain_research(level):
    return level.tech is not None and level.gate is None and level.tech not in c.DATED_UNIT_RESEARCH_TRACKS


class NewItemTests(unittest.TestCase):
    """What one entry of a data file makes."""

    def setUp(self):
        app_harness.boot()

    def test_every_unit_and_building_of_the_game_can_be_copied(self):
        for file_name in mod_items.LIBRARIES:
            for family, levels in mod_items.families(file_name).items():
                for own_research in (True, False):
                    with self.subTest(family=family, own_research=own_research):
                        limit = mod_items.max_levels(file_name, family, own_research)
                        self.assertGreaterEqual(limit, 1)
                        item = mod_items.new_item(file_name, "Probe Item", {"based_on": family, "levels": limit, "own_research": own_research})
                        self.assertEqual(len(item.entries), limit)
                        self.assertEqual(item.originals[0], levels[0].name)
                        if own_research:
                            years = item.tech["years"]
                            self.assertEqual(item.tech["max_lvl"], limit)
                            self.assertEqual(years, sorted(set(years)))
                            self.assertTrue(c.START_YEAR <= years[0] <= years[-1] <= c.END_YEAR)
                        else:
                            self.assertIsNone(item.tech)

    def test_a_copy_keeps_the_stats_and_gets_its_own_identity(self):
        family = family_with(has_plain_research, levels=2)
        first, second = [level.name for level in mod_items.families("units")[family][:2]]
        item = mod_items.new_item("units", "Probe Tank", {"based_on": second})
        (name, stats), = item.entries.items()
        original = queries.read_shipped_json("unit_library")[second]
        self.assertEqual({key: value for key, value in stats.items() if key != "metadata"},
                         {key: value for key, value in original.items() if key != "metadata"})
        self.assertEqual((name, stats["metadata"]["family"], stats["metadata"]["display_name"]), ("Probe Tank I", "Probe Tank", "Probe Tank"))
        self.assertEqual(stats["metadata"]["research"], {"tech": "probe_tank", "level": 1})
        self.assertNotIn(first, item.originals)

    def test_names_and_fields_that_do_not_fit_are_refused(self):
        unit = next(iter(mod_items.families("units")))
        for name in ("", " Tank", "Tank ", "Probe/Tank", "..", "Probe  Tank", "Probe Lvl 2", "Convoy Probe", unit, unit.upper(), "a" * 100):
            with self.subTest(name=name):
                self.assertTrue(mod_items.name_problem(name))
        self.assertIsNone(mod_items.name_problem("Probe Tank"))
        self.assertTrue(mod_items.name_problem("Probe Tank", ["probe tank"]))
        for fields in ({"based_on": "No Such Unit"}, {"based_on": 5}, {"based_on": unit, "levels": 0}, {"based_on": unit, "levels": True},
                       {"based_on": unit, "levels": 10_000}, {"based_on": unit, "own_research": "no"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                mod_items.new_item("units", "Probe Tank", fields)


class ActiveItemTests(unittest.TestCase):
    """New items together with the game's libraries."""

    def setUp(self):
        app_harness.boot()
        self.family = family_with(has_plain_research, levels=3)
        self.addCleanup(mod_changes.apply_active_mods)

    def use(self, *mods):
        patcher = mock.patch.object(mod_loader, "active_mods", return_value=list(mods))
        patcher.start()
        # Runs before the cleanup of setUp, so the game's own content returns.
        self.addCleanup(patcher.stop)
        mod_changes.apply_active_mods()

    def test_mods_add_items_first_and_change_values_second(self):
        base = queries.read_shipped_json("unit_library")[mod_items.families("units")[self.family][0].name]["health"]
        self.use(mod("changer", units={"Probe Tank": {"health": {"add": 7}}}),
                 mod("adder", units={"Probe Tank": {"based_on": self.family, "levels": 2, "health": {"add": 1}}, "Probe Tank II": {"health": 5}}))
        library = queries.get_unit_library()
        self.assertEqual((library["Probe Tank I"]["health"], library["Probe Tank II"]["health"]), (base + 8, 5))
        self.assertFalse(mod_changes.problems("changer") + mod_changes.problems("adder"))

    def test_the_first_mod_keeps_a_name_and_the_other_gets_a_message(self):
        self.use(mod("one", units={"Probe Tank": {"based_on": self.family, "health": 1}}),
                 mod("two", units={"Probe Tank": {"based_on": self.family, "levels": 2, "health": 2}}))
        self.assertEqual(queries.get_unit_library()["Probe Tank I"]["health"], 1)
        self.assertNotIn("Probe Tank II", queries.get_unit_library())
        self.assertFalse(mod_changes.problems("one"))
        self.assertEqual(len(mod_changes.problems("two")), 1)

    def test_an_item_with_a_mistake_changes_nothing_else(self):
        self.use(mod(units={"Probe Tank": {"based_on": "No Such Unit", "health": 5}, self.family: {"health": 6}}))
        self.assertEqual(len(mod_changes.problems("probe")), 1)
        self.assertEqual(queries.get_unit_library()[mod_items.families("units")[self.family][0].name]["health"], 6)

    def test_turning_the_mod_off_removes_its_items(self):
        with mock.patch.object(mod_loader, "active_mods", return_value=[mod(units={"Probe Tank": {"based_on": self.family}})]):
            mod_changes.apply_active_mods()
            self.assertIn("Probe Tank I", queries.get_unit_library())
            self.assertEqual(queries.get_original_name("Probe Tank"), self.family)
        mod_changes.apply_active_mods()
        self.assertNotIn("Probe Tank I", queries.get_unit_library())
        self.assertNotIn("probe_tank", queries.get_tech_tree())
        self.assertEqual(queries.get_original_name("Probe Tank"), "Probe Tank")

    def test_own_and_shared_research_unlock_the_levels(self):
        level = mod_items.families("units")[self.family][0]
        self.use(mod(units={"Own Tank": {"based_on": self.family, "levels": 2}, "Shared Tank": {"based_on": self.family, "own_research": False}}))
        self.assertTrue(queries.is_unit_unlocked("Own Tank I", {"own_tank": 1}))
        self.assertFalse(queries.is_unit_unlocked("Own Tank II", {"own_tank": 1}))
        self.assertFalse(queries.is_unit_unlocked("Own Tank I", {level.tech: level.level}))
        self.assertTrue(queries.is_unit_unlocked("Shared Tank I", {level.tech: level.level}))
        self.assertFalse(queries.is_unit_unlocked("Shared Tank I", {}))

    def test_a_unit_upgrades_to_its_last_level(self):
        self.use(mod(units={"Shared Tank": {"based_on": self.family, "own_research": False, "levels": 2}}))
        original = mod_items.families("units")[self.family]
        research = {original[0].tech: original[2].level}
        library, tree = queries.get_unit_library(), queries.get_tech_tree()
        self.assertEqual(queries.get_upgrade_target("Shared Tank I", research, library, tree), "Shared Tank II")
        self.assertIsNone(queries.get_upgrade_target("Shared Tank II", research, library, tree))

    def test_disabling_a_copy_keeps_the_research_that_it_shares(self):
        tech = mod_items.families("units")[self.family][0].tech
        self.use(mod(units={"Shared Tank": {"based_on": self.family, "own_research": False}, "Own Tank": {"based_on": self.family}}))
        rules = RuntimeRules()
        rules.rebuild({queries.MAP_DEFAULTS_KEY: {"unit_disabled": ["Shared Tank", "Own Tank"]}},
                      {name: queries._load_cached_json(name) for name in ("unit_library", "building_library", "tech_tree")})
        self.assertNotIn("Shared Tank I", rules.libraries["unit_library"])
        self.assertIn(tech, rules.libraries["tech_tree"])
        self.assertNotIn("own_tank", rules.libraries["tech_tree"])

    def test_the_game_treats_a_copy_like_its_original(self):
        self.use(mod(units={"Probe Boat": {"based_on": "Submarine"}, "Probe Ship": {"based_on": "Destroyer"}}))
        self.assertTrue(queries.is_submarine_unit("Probe Boat I"))
        self.assertFalse(queries.is_submarine_unit("Probe Ship I"))

    def test_a_new_building_has_its_own_line(self):
        family = family_with(has_plain_research, levels=2, file_name="buildings")
        first = mod_items.families("buildings")[family][0].name
        self.use(mod(buildings={"Probe Mill": {"based_on": family, "levels": 2}}))
        library = queries.get_building_library()
        self.assertEqual(queries.building_lines(library)["Probe Mill"], library[first]["group"])
        own_line = queries.building_line(first, library)
        self.assertEqual(queries.next_building_in_group("Probe Mill", [first], library), "Probe Mill Lvl 1")
        self.assertEqual(queries.next_building_in_group("Probe Mill", [first, "Probe Mill Lvl 1"], library), "Probe Mill Lvl 2")
        self.assertIsNone(queries.next_building_in_group("Probe Mill", ["Probe Mill Lvl 2"], library))
        self.assertEqual(queries.next_building_in_group(own_line, ["Probe Mill Lvl 1"], library),
                         queries.next_building_in_group(own_line, [], library))
        # The next level replaces only the building of the same line.
        self.assertEqual(sorted(queries.buildings_after_adding([first, "Probe Mill Lvl 1"], "Probe Mill Lvl 2", library)),
                         sorted([first, "Probe Mill Lvl 2"]))

    def test_changed_rules_change_the_next_building_of_a_line(self):
        family = family_with(has_plain_research, levels=2, file_name="buildings")
        first, second = (level.name for level in mod_items.families("buildings")[family][:2])
        defaults = {name: queries._load_cached_json(name) for name in ("unit_library", "building_library", "tech_tree")}
        rules = RuntimeRules()
        rules.rebuild({}, defaults)
        library = rules.libraries["building_library"]
        line = queries.building_line(first, library)
        self.assertEqual(queries.next_building_in_group(line, [first], library), second)
        self.assertEqual(queries.next_building_in_group(line, [first], dict(library)), second)
        rules.rebuild({}, dict(defaults, building_library={first: defaults["building_library"][first]}))
        self.assertIsNone(queries.next_building_in_group(line, [first], library))

    def test_the_building_of_a_mod_that_is_off_waits_in_the_province(self):
        own = mod_items.families("buildings")[family_with(has_plain_research, file_name="buildings")][0].name
        new = {"Probe Mill": {"based_on": own, "levels": 2}}
        self.use(mod(buildings=new))
        province = {"owner": "Nobody", "buildings": [own, "Probe Mill Lvl 1"]}
        load_map._repair_province(province, queries.get_building_library())
        self.assertEqual(province["buildings"], [own, "Probe Mill Lvl 1"])
        self.assertNotIn("inactive_buildings", province)

        self.use()
        for _load in range(2):
            load_map._repair_province(province, queries.get_building_library())
            self.assertEqual((province["buildings"], province["inactive_buildings"]), ([own], ["Probe Mill Lvl 1"]))
        # A save keeps it.
        saved = queries.build_saved_province_data(province)
        self.assertEqual(json.loads(json.dumps(saved))["inactive_buildings"], ["Probe Mill Lvl 1"])
        # An older turn did not have it.
        for older in (queries.overlay_saved_province_data, queries.apply_snapshot_province_state):
            later = {"json_key": "key", **copy.deepcopy(province)}
            older({"key": later}, {"key": {"owner": "Nobody", "buildings": [own]}})
            self.assertNotIn("inactive_buildings", later)

        self.use(mod(buildings=new))
        load_map._repair_province(province, queries.get_building_library())
        self.assertEqual(province["buildings"], [own, "Probe Mill Lvl 1"])
        self.assertNotIn("inactive_buildings", province)


class ResearchChangeTests(unittest.TestCase):
    """The years, tab, and appearance of research."""

    def setUp(self):
        app_harness.boot()
        self.tree = queries.read_shipped_json("tech_tree")
        self.tech = next(tech for tech, entry in self.tree.items() if len(entry.get("years", ())) > 2 and tech not in c.DATED_UNIT_RESEARCH_TRACKS
                         and entry["years"][-1] < c.END_YEAR)

    def change(self, tech, **fields):
        messages, tree = [], copy.deepcopy(self.tree)
        mod_changes.apply_changes("tech_tree", tree, [mod(research={tech: fields})], lambda _mod, _file, found: messages.extend(found))
        return tree[tech], messages

    def test_years_and_tab_change(self):
        years = self.tree[self.tech]["years"]
        other = next(name for name in mod_changes.research_categories() if name != self.tree[self.tech]["category"])
        entry, messages = self.change(self.tech, **{"years": {"add": 1}, "years.0": {"add": -1}, "category": other})
        self.assertEqual((entry["years"], entry["category"], messages), ([years[0], *(year + 1 for year in years[1:])], other, []))

    def test_a_first_year_and_a_gap_give_every_level_its_year(self):
        years = self.tree[self.tech]["years"]
        first, levels = years[0] + 1, range(len(years))
        for change, wanted in (({"first": first}, [year + 1 for year in years]), ({"gap": 1}, [years[0] + level for level in levels]),
                               ({"first": first, "gap": 2}, [first + 2 * level for level in levels]),
                               ({"first": first, "gap": 2, "add": 3}, [first + 3 + 2 * level for level in levels])):
            with self.subTest(change=change):
                entry, messages = self.change(self.tech, years=change)
                self.assertEqual((entry["years"], messages), (wanted, []))
        # The change of one level comes last.
        entry, messages = self.change(self.tech, **{"years.1": {"add": 1}, "years": {"first": first, "gap": 2}})
        self.assertEqual((entry["years"][:3], messages), ([first, first + 3, first + 4], []))

    def test_an_edited_level_that_does_not_fit_the_gap_is_named(self):
        years = self.tree[self.tech]["years"]
        entry, messages = self.change(self.tech, **{"years.1": years[1], "years": {"gap": 2 * (years[1] - years[0]) + 1}, "years.2": years[1]})
        self.assertEqual(entry["years"], years)
        self.assertEqual(len(messages), 1)
        self.assertIn("level 3", messages[0])

    def test_levels_after_the_timeline_are_left_out_and_stop_no_other_research(self):
        count = 3
        base = {"category": self.tree[self.tech]["category"], "cost": 1, "req": {}}
        years = [c.START_YEAR + 10 * level for level in range(6)]
        tree = {"long": {**base, "years": years, "max_lvl": 6, "level_reqs": {"2": {"other": 1}, "5": {"other": 2}}},
                "other": {**base, "years": years, "max_lvl": 6},
                "fixed": {**base, "years": years, "max_lvl": 6, "req": {"long": 5, "other": 5}},
                "matching": {**base, "years": years, "max_lvl": 6, "req": {"OR": [{"long": "MATCH_LEVEL"}, {"other": "MATCH_LEVEL"}]},
                             "level_reqs": {"4": {"long": "MATCH_LEVEL-1"}}}}
        gap = (c.END_YEAR - c.START_YEAR) // (count - 1)
        untouched = copy.deepcopy(tree["other"])
        mod_changes.apply_changes("tech_tree", tree, [mod(research={"long": {"years": {"first": c.START_YEAR, "gap": gap}}})])
        self.assertEqual((len(tree["long"]["years"]), tree["long"]["max_lvl"], list(tree["long"]["level_reqs"])), (count, count, ["2"]))
        self.assertEqual(mod_changes.shown_years(tree["long"]), [c.START_YEAR + gap * level for level in range(6)])
        self.assertEqual(tree["other"], untouched)
        self.assertEqual(tree["fixed"]["req"], {"long": count, "other": 5})
        has_last = {"long": count, "other": 0}
        for level in range(1, 7):
            with self.subTest(level=level):
                self.assertTrue(queries.check_tech_requirements(has_last, queries.get_tech_requirements(tree["matching"], level), level))
        self.assertFalse(queries.check_tech_requirements({"long": 1}, queries.get_tech_requirements(tree["matching"], 2), 2))

    def test_no_level_can_need_a_level_that_a_gap_leaves_out(self):
        for tech, entry in self.tree.items():
            if len(entry.get("years", ())) < 2:
                continue
            tree = copy.deepcopy(self.tree)
            mod_changes.apply_changes("tech_tree", tree, [mod(research={tech: {"years": {"gap": c.END_YEAR - c.START_YEAR}}})])
            self.assertLess(tree[tech]["max_lvl"], self.tree[tech]["max_lvl"])
            for name, other in tree.items():
                for level in range(1, other["max_lvl"] + 1):
                    for key, required in queries.walk_tech_requirements(queries.get_tech_requirements(other, level)):
                        if key == tech:
                            self.assertLessEqual(queries.tech_requirement_level(required, level), tree[tech]["max_lvl"], (tech, name, level))

    def test_a_country_never_starts_with_research_that_needs_a_moved_level(self):
        needed = {key for entry in self.tree.values() for key, _level in queries.walk_tech_requirements(
            queries.get_tech_requirements(entry, entry["max_lvl"])) if len(self.tree[key]["years"]) > 1}
        for key in {*needed, self.tech}:
            tree = copy.deepcopy(self.tree)
            tree["probe"] = {"category": "INDUSTRY", "cost": 1, "max_lvl": 1, "years": [self.tree[self.tech]["years"][2]], "req": {self.tech: 3}}
            mod_changes.apply_changes("tech_tree", tree, [mod(research={key: {"years": {"gap": 30}}})])
            with mock.patch.object(queries, "get_tech_tree", return_value=tree):
                for year in range(c.START_YEAR, c.END_YEAR + 1, 25):
                    levels = queries.get_time_appropriate_research(year)
                    saved = {"nation_data": {"A": {"research": dict(levels)}}}
                    # Loading a save grants missing requirements.
                    migrations.grant_research_prerequisites(saved, tree)
                    self.assertEqual(saved["nation_data"]["A"]["research"], levels, (key, year))

    def test_years_that_do_not_fit_change_nothing(self):
        for tech, fields in ((self.tech, {"years.0": self.tree[self.tech]["years"][1]}), (self.tech, {"years": {"add": 10_000}}),
                             (self.tech, {"years": {"gap": 0}}), (self.tech, {"years": {"gap": 1.5}}), (self.tech, {"years": {"first": "1900"}}),
                             (self.tech, {"years": {}}), (self.tech, {"years.999": 1900}),
                             (self.tech, {"category": "NO TAB"})):
            with self.subTest(tech=tech, fields=fields):
                entry, messages = self.change(tech, **fields)
                self.assertEqual((entry["years"], entry["category"]), (self.tree[tech]["years"], self.tree[tech]["category"]))
                self.assertEqual(len(messages), 1)

    def test_a_mod_changes_the_appearance_of_one_research(self):
        messages = []
        settings = research_display.with_mods([mod(research_display={
            self.tech: {"row": 2, "button_size": [90, 40], "icon_scale": 1.5}})], self.tree, [], lambda _mod, found: messages.extend(found))
        self.assertFalse(messages)
        self.assertEqual(research_display.technology_row(self.tech, settings), 2)
        node = research_display.node_settings(self.tech, self.tree[self.tech]["category"], 1, changes=settings)
        self.assertEqual((node["button_size"], node["icon_scale"]), ([90, 40], 1.5))

    def test_an_appearance_that_does_not_fit_is_refused(self):
        for tech, fields in (("no_such_research", {"row": 1}), (self.tech, {"row": 0}), (self.tech, {"row": 1.5}), (self.tech, {"button_size": [0, 5]}),
                             (self.tech, {"button_size": [90, 9_999]}), (self.tech, {"icon_scale": float("nan")}), (self.tech, {"color": "red"}), (self.tech, 5)):
            with self.subTest(tech=tech, fields=fields):
                messages = []
                settings = research_display.with_mods([mod(research_display={tech: fields})], self.tree, [], lambda _mod, found: messages.extend(found))
                self.assertEqual((settings, len(messages)), ({}, 1))

    def test_new_research_looks_like_its_original_and_the_mod_can_choose_the_row(self):
        level = mod_items.families("units")[family_with(has_plain_research)][0]
        fields = {"units": {"Probe Tank": {"based_on": level.name}}}
        for display in ({}, {"probe_tank": {"row": 3}}):
            probe = mod(**fields, research_display=display)
            tree = copy.deepcopy(self.tree)
            mod_changes.apply_changes("tech_tree", tree, [probe])
            settings = research_display.with_mods([probe], tree, [addition.item for addition in mod_items.additions([probe])])
            own = research_display.node_settings("probe_tank", tree["probe_tank"]["category"], 1, changes=settings)
            original = research_display.node_settings(level.tech, tree[level.tech]["category"], level.level, changes={})
            self.assertEqual((own["button_size"], own["icon_scale"]), (original["button_size"], original["icon_scale"]))
            rows = range(1, len(research_display.get_config()["layout"]["row_y"]) + 1)
            self.assertIn(research_display.technology_row("probe_tank", settings), [3] if display else rows)

    def test_the_appearance_does_not_separate_multiplayer_players(self):
        plain = mod(units={"Probe Tank": {"health": 1}})
        with_look = mod(units={"Probe Tank": {"health": 1}}, research_display={self.tech: {"row": 2}})
        self.assertEqual(plain.gameplay_hash, with_look.gameplay_hash)


class EquipmentYearTests(unittest.TestCase):
    """Infantry, cavalry, militia, and artillery units need a year. The unit and its research must move together."""

    def setUp(self):
        app_harness.boot()
        use_temp_mods(self)
        self.own = self.levels()
        self.aliases = migrations.equipment_stage_aliases()
        self.own_years = queries.get_research_years()

    @staticmethod
    def levels():
        """{unit: (research, level) that it needs last}, for each unit that needs a year"""
        tree, found = queries.get_tech_tree(), {}
        for name, stats in queries.get_unit_library().items():
            for requirement in stats["metadata"]["requirements"]:
                year = requirement.get("year", requirement.get("minimum_year"))
                if year in tree[requirement["tech"]]["years"] and year is not None:
                    found[name] = requirement["tech"], tree[requirement["tech"]]["years"].index(year) + 1
        return found

    def move(self, years, **files):
        write_mod_file(mod_loader.create_mod("My Mod"), "data/research.json", {tech: {"years": years} for tech in c.DATED_UNIT_RESEARCH_TRACKS})
        for name, content in files.items():
            write_mod_file("My Mod", f"data/{name}.json", content)
        turn_on("My Mod")
        self.assertFalse(mod_changes.problems("My Mod"))

    @staticmethod
    def research(tech, level):
        return {**dict.fromkeys(c.VEHICLE_INFANTRY_GATES.values(), 1), tech: level}

    def test_every_unit_keeps_its_level(self):
        art = {(style, name): symbol_loader._resolve_name_uncached(name, style) for style in c.UNIT_ART_STYLES for name in self.own}
        self.move({"first": c.START_YEAR + 3, "gap": 2})
        library, tree = queries.get_unit_library(), queries.get_tech_tree()
        self.assertTrue(self.own)
        self.assertEqual(self.levels(), self.own)
        for name, (tech, level) in self.own.items():
            with self.subTest(unit=name):
                family, year = library[name]["metadata"]["family"], tree[tech]["years"][level - 1]
                self.assertTrue(queries.is_unit_unlocked(name, self.research(tech, level), library))
                self.assertFalse(queries.is_unit_unlocked(name, self.research(tech, level - 1), library))
                self.assertEqual(queries.get_unit_for_family_tier(library, family, year), name)
        self.assertEqual({key: symbol_loader._resolve_name_uncached(key[1], key[0]) for key in art}, art)

    def test_units_after_the_timeline_stay_locked_and_the_others_still_upgrade(self):
        self.move({"gap": 20})
        library, tree = queries.get_unit_library(), queries.get_tech_tree()
        complete = {tech: entry["max_lvl"] for tech, entry in tree.items()}
        lost = {name for name, (tech, level) in self.own.items() if level > complete[tech]}
        self.assertTrue(lost)
        for name, (tech, level) in self.own.items():
            with self.subTest(unit=name):
                self.assertEqual(queries.is_unit_unlocked(name, complete, library), name not in lost)
                if name not in lost and level < complete[tech]:
                    self.assertNotIn(queries.get_upgrade_target(name, complete, library, tree), {None, *lost})

    def test_saves_keep_the_level_of_each_country(self):
        country = {"infantry_type": 9, "militia": 5, "artillery": 7}
        saved = {"research_years": self.own_years, "nation_data": {"A": {"research": dict(country)}}}
        # A save of an older version has no years. Its levels change to the new stages, with and without the mod.
        old = {"nation_data": {"A": {"research": dict(country)}}}
        wanted = migrations.migrate_infantry_research(copy.deepcopy(old), queries.get_tech_tree())
        self.move({"first": c.START_YEAR + 3, "gap": 2})
        tree = queries.get_tech_tree()
        self.assertEqual(queries.get_research_years(), self.own_years)
        self.assertEqual(migrations.migrate_infantry_research(copy.deepcopy(saved), tree), saved)
        self.assertEqual(migrations.migrate_infantry_research(old, tree), wanted)
        self.assertEqual(migrations.equipment_stage_aliases(), self.aliases)

    def test_a_country_goes_down_to_the_last_level_that_is_left(self):
        self.move({"gap": 20})
        tree = queries.get_tech_tree()
        saved = {"nation_data": {"A": {"research": {tech: len(years) for tech, years in self.own_years.items()}}}}
        migrations.clamp_research_levels(saved, tree)
        self.assertEqual(saved["nation_data"]["A"]["research"], {tech: tree[tech]["max_lvl"] for tech in self.own_years})

    def test_a_copy_that_shares_the_research_moves_with_it(self):
        family = next(family for family, levels in mod_items.families("units").items() if levels[0].tech in c.DATED_UNIT_RESEARCH_TRACKS)
        self.move({"first": c.START_YEAR + 3, "gap": 2}, units={"Probe Guard": {"based_on": family, "levels": 3, "own_research": False}})
        library = queries.get_unit_library()
        for number, original in enumerate(mod_items.families("units")[family][:3], 1):
            for research in (self.research(original.tech, number - 1), self.research(original.tech, number)):
                self.assertEqual(queries.is_unit_unlocked(f"Probe Guard {c.ROMAN_NUMERALS[number]}", research, library),
                                 queries.is_unit_unlocked(original.name, research, library))


class YearsOutsideTheTimelineTests(unittest.TestCase):
    """The research screen shows levels near the timeline at their place. They do not move its ends."""

    def setUp(self):
        controller, self.surface = app_harness.boot()
        self.game = app_harness.boot_map()
        use_temp_mods(self)
        self.addCleanup(mod_changes.reload_content, self.game)
        self.screen = controller.states["RESEARCH"]
        shipped = queries.read_shipped_json("tech_tree")
        self.tech = next(tech for tech, entry in shipped.items() if len(entry["years"]) > 2)
        self.count = len(shipped[self.tech]["years"])

    def open(self, **years):
        """Open the research screen of a country without research, with the changed years."""
        write_mod_file(mod_loader.create_mod("My Mod"), "data/research.json", {self.tech: years})
        turn_on("My Mod")
        mod_changes.reload_content(self.game)
        self.assertFalse(mod_changes.problems("My Mod"))
        self.screen.start_research(self.game)
        self.enterContext(mock.patch.dict(self.screen.subject_data, research={}, research_queue=[]))
        self.screen.set_category(self.screen.tech_tree[self.tech]["category"])

    def buttons(self, scroll):
        """{level: its button} with the timeline at a scroll position"""
        self.screen.timeline_scroll.value = self.screen.scroll_x = scroll
        self.screen.enforce_scroll_bounds()
        self.screen.refresh_ui()
        self.screen.draw(self.surface)
        shown = self.screen.nodes[self.screen.current_category]
        found = [element for element in self.screen.elements if getattr(element, "is_tech_node", False)]
        return {node["lvl"]: button for node, button in zip(shown, found, strict=True) if node["key"] == self.tech}

    def test_a_level_just_after_the_end_is_visible_and_locked(self):
        # The second last level is one year after the end, and the last one is far away.
        years = {f"years.{level}": c.END_YEAR + 3 - self.count + level for level in range(self.count - 1)}
        self.open(**years, **{f"years.{self.count - 1}": c.END_YEAR + 500})
        self.assertEqual(self.screen.tech_tree[self.tech]["max_lvl"], self.count - 2)
        buttons = self.buttons(-10 ** 9)
        near, far, last = (buttons[level] for level in (self.count - 1, self.count, self.count - 2))
        screen = self.surface.get_rect()
        self.assertEqual(last.rect.centerx, screen.centerx)
        self.assertAlmostEqual(near.rect.centerx - last.rect.centerx, self.screen.pixels_per_year, delta=1)
        self.assertTrue(screen.colliderect(near.rect))
        self.assertFalse(screen.colliderect(far.rect))
        near.callback()
        self.assertEqual(self.screen.details_screen.node["status"], "LOCKED")
        self.screen.details_screen.draw(self.surface)
        self.screen.details_screen.exit_screen()
        modal_stack.active().update()
        self.assertIsNone(modal_stack.active())

    def test_a_picker_shows_a_late_level_and_does_not_choose_it(self):
        self.open(years={"first": c.END_YEAR, "gap": 1})
        self.screen.picking_node = True
        self.addCleanup(delattr, self.screen, "picking_node")
        buttons = self.buttons(-10 ** 9)
        self.assertEqual([level for level, button in buttons.items() if button.disabled], list(range(2, self.count + 1)))

    def test_a_level_before_the_start_is_visible_and_works(self):
        self.open(years={"first": c.START_YEAR - 1, "gap": 1})
        self.assertEqual(self.screen.tech_tree[self.tech]["max_lvl"], self.count)
        buttons = self.buttons(10 ** 9)
        self.assertEqual(buttons[2].rect.centerx, self.surface.get_rect().centerx)
        self.assertLess(buttons[1].rect.centerx, buttons[2].rect.centerx)
        self.assertTrue(self.surface.get_rect().colliderect(buttons[1].rect))


class SpecialStatTests(unittest.TestCase):
    """Stats that only some units have."""

    def setUp(self):
        app_harness.boot()
        self.library = queries.read_shipped_json("unit_library")

    def test_a_mod_can_give_a_stat_where_the_game_uses_it(self):
        name = next(name for name, stats in self.library.items() if "naval_unit" in stats and not stats.get("air_role") and "bombard_range" not in stats)
        stats = copy.deepcopy(self.library[name])
        self.assertTrue(mod_changes.change_field(stats, "bombard_range", {"set": 2}))
        self.assertEqual(queries.get_bombardment_stats(stats), (stats["attack"], 2))
        self.assertFalse(mod_changes.change_field(stats, "air_attack_multiplier", {"set": 2}))
        self.assertNotIn("air_attack_multiplier", stats)

    def test_the_order_of_changes_makes_no_difference_to_a_bombardment(self):
        name = next(name for name, stats in self.library.items() if stats["attack"] and "naval_unit" in stats and not stats.get("air_role")
                    and queries.get_bombardment_stats(stats) is None)
        attack = self.library[name]["attack"]
        fields = {"bombard_range": {"set": 2}, "attack": {"multiply": 3}}
        # Without a change of its own, the bombardment attack is the final regular attack.
        for own, expected in (({}, 3 * attack), ({"bombard_attack": {"multiply": 2}}, 2 * attack), ({"bombard_attack": {"set": 0}}, 0)):
            for order in itertools.permutations((fields | own).items()):
                with self.subTest(order=order):
                    library = copy.deepcopy(self.library)
                    mod_changes.apply_changes("unit_library", library, [mod(units={name: dict(order)})])
                    self.assertEqual(queries.get_bombardment_stats(library[name]), (expected, 2))
        # The changes can also come from two mods.
        library = copy.deepcopy(self.library)
        mods = [mod(field, units={name: {field: change}}) for field, change in fields.items()]
        mod_changes.apply_changes("unit_library", library, mods)
        self.assertEqual(queries.get_bombardment_stats(library[name]), (3 * attack, 2))

    def test_an_air_multiplier_keeps_its_fraction(self):
        name = next(name for name, stats in self.library.items() if stats.get("air_role"))
        stats = copy.deepcopy(self.library[name])
        mod_changes.change_field(stats, "air_attack_multiplier", {"set": 1.25})
        self.assertEqual(stats["air_attack_multiplier"], 1.25)


class ImageTests(unittest.TestCase):
    def test_a_new_item_shows_its_own_image_or_the_image_of_its_original(self):
        app_harness.boot()
        use_temp_mods(self)
        unit, building = (family_with(has_plain_research, file_name=file_name) for file_name in ("units", "buildings"))
        self.addCleanup(symbol_loader.load_symbols)
        mod_loader.create_mod("My Mod")
        write_mod_file("My Mod", "data/units.json", {name: {"based_on": unit} for name in ("Probe Tank", "Plain Tank")})
        write_mod_file("My Mod", "data/buildings.json", {name: {"based_on": building} for name in ("Probe Mill", "Plain Mill")})
        image = pygame.Surface((14, 9), pygame.SRCALPHA)
        image.fill((1, 2, 3))
        for category, name in (("units", "Probe Tank"), ("buildings", "Probe Mill")):
            self.addCleanup(symbol_loader.SYMBOLS.pop, name, None)
            path = Path(mod_loader.mod_path("My Mod"), "assets", mod_maker_items.image_name(category, name))
            path.parent.mkdir(parents=True, exist_ok=True)
            pygame.image.save(image, path)
        turn_on("My Mod")
        symbol_loader.load_symbols()
        for own, plain, original in (("Probe Tank I", "Plain Tank I", mod_items.families("units")[unit][0].name),
                                     ("Probe Mill Lvl 1", "Plain Mill Lvl 1", mod_items.families("buildings")[building][0].name)):
            with self.subTest(own=own):
                symbol = symbol_loader.get_symbol(own, 1)
                self.assertEqual(symbol.get_at(symbol.get_rect().center)[:3], (1, 2, 3))
                same, expected = (symbol_loader.get_symbol(name, 1) for name in (plain, original))
                self.assertEqual(pygame.image.tobytes(same, "RGBA"), pygame.image.tobytes(expected, "RGBA"))


class ProductionTests(unittest.TestCase):
    def test_a_unit_of_a_mod_that_turns_on_later_has_a_row_in_production(self):
        game = app_harness.boot_map()
        controller, surface = app_harness.boot()
        production = controller.states["PRODUCTION"]
        use_temp_mods(self)
        research = game.world.nation_data[game.session.player_country]["research"]
        family = family_with(lambda level: has_plain_research(level) and level.stats.get("naval_unit") is False
                             and not queries.is_unit_obsolete(level.stats["metadata"]["family"], research))
        building = family_with(has_plain_research, file_name="buildings")
        write_mod_file(mod_loader.create_mod("My Mod"), "data/units.json", {"Probe Tank": {"based_on": family}})
        write_mod_file("My Mod", "data/buildings.json", {"Probe Mill": {"based_on": building}})
        turn_on("My Mod")
        mod_changes.reload_content(game)
        self.addCleanup(mod_changes.reload_content, game)
        # Other tests can leave another country's province selected on the shared map.
        province = next(p for p in game.world.map_data.values() if p["owner"] == game.session.player_country)
        with mock.patch.dict(research, {"probe_tank": 1, "probe_mill": 1}):
            production.start_with_province(province, game)
            production.draw(surface)
            texts = {getattr(element, "text", None) for element in production.elements}
        # A row shows the full name, or the short name when the full name does not fit.
        library = queries.get_unit_library(game)
        self.assertTrue(texts & {queries.get_unit_display_name("Probe Tank I", library), queries.get_condensed_unit_name("Probe Tank I", library)})
        self.assertTrue(texts & {"Probe Mill Lvl 1", queries.get_condensed_building_name("Probe Mill Lvl 1")})


if __name__ == "__main__":
    unittest.main()
