"""Data mods must change content predictably, and a change that does not fit must never stop the game."""

import ast
import json
import unittest
from pathlib import Path
from unittest import mock

from tests import app_harness

import data.constants as c
import mod_loader
from data import formulas, mod_changes, mod_items, queries, unit_variants
from data.packed_libraries import read_library_file
from data.runtime_rules import RuntimeRules
from map_logic.ai import ai_tech_eval


def mod(mod_id="probe", **data):
    return mod_loader.Mod(mod_id, "", data=data)


class ChangedValueTests(unittest.TestCase):
    def test_operations_combine_and_whole_numbers_stay_whole(self):
        self.assertEqual(mod_changes.changed_value(10, 4), 4)
        self.assertEqual(mod_changes.changed_value(10, {"multiply": 1.26}), 13)
        self.assertEqual(mod_changes.changed_value(10, {"add": -4, "multiply": 2}), 16)
        self.assertEqual(mod_changes.changed_value(0.5, {"add": 0.25}), 0.75)
        self.assertEqual(mod_changes.changed_value(10, {"add": -50}, minimum=1), 1)
        self.assertEqual(mod_changes.changed_value(10, {"add": 50}, maximum=20), 20)

    def test_a_change_of_the_wrong_kind_is_refused(self):
        for value, change in ((10, "ten"), (10, True), (10, {}), (10, {"double": 2}), (10, float("nan")),
                              (10, {"multiply": float("inf")}), ("text", {"add": 1}), (True, 1), ("text", 5),
                              (["text"], []), ({"a": 1}, {"set": {}})):
            with self.subTest(value=value, change=change), self.assertRaises(ValueError):
                mod_changes.changed_value(value, change)


class ContentChangeTests(unittest.TestCase):
    def setUp(self):
        app_harness.boot()
        self.addCleanup(mod_changes._problems.clear)

    def change(self, cache_key, library, *mods):
        with mock.patch.object(mod_loader, "active_mods", return_value=list(mods)):
            mod_changes.change_content(cache_key, library)
        return library

    @staticmethod
    def units():
        return {name: {"health": 100, "attack": 10, "metadata": {"family": family}}
                for name, family in (("Tank I", "Tank"), ("Tank II", "Tank"), ("Truck I", "Truck"))}

    def test_a_family_change_reaches_each_member_and_an_exact_name_applies_last(self):
        units = self.change("unit_library", self.units(), mod(units={"Tank II": {"attack": {"add": 1}},
                                                                     "Tank": {"attack": {"multiply": 2}}}))
        self.assertEqual([stats["attack"] for stats in units.values()], [20, 21, 10])

    def test_two_mods_change_the_same_value_in_order(self):
        units = self.change("unit_library", self.units(), mod("a", units={"Tank": {"attack": {"multiply": 2}}}),
                            mod("b", units={"Tank": {"attack": {"add": 5}}}))
        self.assertEqual(units["Tank I"]["attack"], 25)

    def test_a_formula_calculates_each_level_and_a_change_of_one_level_applies_last(self):
        units = self.change("unit_library", self.units(), mod(units={"Tank II": {"attack": {"add": 1}},
                                                                     "Tank": {"attack": {"formula": "first * 2 ^ level + levels"}}}))
        self.assertEqual([stats["attack"] for stats in units.values()], [22, 43, 10])
        # One level can have a formula too, with the same meaning of the words.
        units = self.change("unit_library", self.units(), mod(units={"Tank II": {"attack": {"formula": "level * 100 + levels"}}}))
        self.assertEqual([stats["attack"] for stats in units.values()], [10, 202, 10])

    def test_a_formula_uses_the_value_after_earlier_mods_and_keeps_the_limits_of_a_value(self):
        units = self.change("unit_library", self.units(), mod("a", units={"Tank": {"attack": {"multiply": 2}}}),
                            mod("b", units={"Tank": {"attack": {"formula": "game + 0.6"}, "health": {"formula": "-level"}}}))
        self.assertEqual([stats["attack"] for stats in units.values()], [21, 21, 10])
        for name in ("Tank I", "Tank II"):
            self.assertIsInstance(units[name]["attack"], int)
            self.assertEqual(units[name]["health"], mod_changes.changed_value(100, -1, mod_changes.field_minimum(units[name], "health")))

    def test_a_formula_with_a_mistake_changes_no_level_and_is_reported(self):
        # The third one has a result for the first level only.
        for change in ({"formula": "game *"}, {"formula": "speed"}, {"formula": "game / (2 - level)"}, {"formula": 5}, {"formula": "game", "add": 1}):
            with self.subTest(change=change):
                units = self.change("unit_library", self.units(), mod(units={"Tank": {"attack": change, "health": 7}}))
                self.assertEqual([(stats["attack"], stats["health"]) for stats in units.values()], [(10, 7), (10, 7), (10, 100)])
                self.assertEqual(len(mod_changes.problems("probe")), 1)

    def test_a_formula_uses_the_year_of_the_research_after_the_changes_of_the_mod(self):
        tree = queries.read_shipped_json("tech_tree")
        for cache_key, file_name in (("unit_library", "units"), ("building_library", "buildings")):
            for own_family, techs in mod_changes.research_items()[file_name].items():
                library = queries.read_shipped_json(cache_key)
                names = [name for name, entry in library.items() if mod_changes.content_family(cache_key, name, entry) == own_family]
                if not names or not techs:
                    continue
                field = next(iter(mod_changes.number_fields(library[names[0]])))
                with self.subTest(family=own_family):
                    tech, level, _gate = mod_items.research_level(library[names[0]])
                    changes = mod(**{file_name: {own_family: {field: {"formula": "year"}}}, "research": {tech: {"years": {"add": 1}}}})
                    self.change(cache_key, library, changes)
                    self.assertEqual(library[names[0]][field], tree[tech]["years"][level - 1] + 1)

    def test_a_unit_follows_the_changes_of_its_base_and_then_gets_its_own(self):
        shipped = queries.read_shipped_json("unit_library")
        families = {}
        for name, entry in shipped.items():
            families.setdefault(mod_changes.content_family("unit_library", name, entry), {})[mod_items.research_level(entry)[1]] = name
        for family, variant in unit_variants.VARIANTS.items():
            stat, (source, multiplier, added) = next((stat, rule) for stat, rule in variant.stats.items() if rule[0] == "attack")
            word = f"{formulas.word(variant.base)}_attack"
            # The own change comes last, although its mod is the first one.
            mods = [mod("a", units={family: {stat: {"add": 7}}}), mod("b", units={variant.base: {source: {"formula": "game * 2 + level"}}})]
            library = self.change("unit_library", queries.read_shipped_json("unit_library"), *mods)
            own = self.change("unit_library", queries.read_shipped_json("unit_library"), mods[1], mod("c", units={family: {stat: {"formula": f"{word} + 1"}}}))
            other = next(field for field, rule in variant.stats.items() if rule[0] != source)
            with self.subTest(family=family):
                for level, name in families[family].items():
                    base = library[families[variant.base][level]][source]
                    self.assertEqual(base, shipped[families[variant.base][level]][source] * 2 + level)
                    self.assertAlmostEqual(library[name][stat], base * multiplier + added + 7, delta=0.5)
                    self.assertAlmostEqual(own[name][stat], base + 1)
                    self.assertEqual(library[name][other], shipped[name][other])
                self.assertEqual([mod_changes.problems(mod_id) for mod_id in "abc"], [[], [], []])

    def test_a_formula_uses_the_final_value_of_another_family_in_the_same_year(self):
        tree = queries.read_shipped_json("tech_tree")
        for cache_key, file_name in (("unit_library", "units"), ("building_library", "buildings")):
            shipped = queries.read_shipped_json(cache_key)
            families = {}
            for name, entry in shipped.items():
                families.setdefault(mod_changes.content_family(cache_key, name, entry), []).append(name)

            def years(family):
                found = []
                for name in families[family]:
                    tech, level, _gate = mod_items.research_level(shipped[name])
                    found.append(tree[tech]["years"][level - 1] if tech else None)
                return found

            dated = [family for family in families if None not in years(family) and family not in unit_variants.VARIANTS]
            # Two long families with different years.
            user, source = next((a, b) for a in dated for b in dated if min(len(families[a]), len(families[b])) > 4 and years(a) != years(b))
            field = next(iter(mod_changes.number_fields(shipped[families[user][0]])))
            other = [name for name in mod_changes.number_fields(shipped[families[source][0]]) if name != field][0]
            for text, stat in ((formulas.word(source), field), (f"{formulas.word(source)}_{other}", other)):
                with self.subTest(user=user, source=source, stat=stat):
                    # The mod that changes the other family comes later.
                    library = self.change(cache_key, queries.read_shipped_json(cache_key), mod("a", **{file_name: {user: {field: {"formula": f"{text} + 1"}}}}),
                                          mod("b", **{file_name: {source: {stat: {"add": 5}}}}))
                    self.assertEqual(mod_changes.problems("a") + mod_changes.problems("b"), [])
                    for name, year in zip(families[user], years(user)):
                        level = max([index for index, other_year in enumerate(years(source)) if other_year <= year], default=0)
                        self.assertAlmostEqual(library[name][field], shipped[families[source][level]][stat] + 6, delta=0.5)

    def test_families_without_years_use_the_level_with_the_same_number(self):
        units = self.change("unit_library", self.units(), mod(units={"Tank": {"attack": {"formula": "truck_health + level"}}, "Truck": {"health": {"formula": "tank"}},
                                                                     "Tank II": {"health": 7}}))
        # A truck has only one level, and its health comes from the first tank.
        self.assertEqual([(stats["health"], stats["attack"]) for stats in units.values()], [(100, 101), (7, 102), (100, 10)])
        self.assertEqual(mod_changes.problems("probe"), [])

    def test_formulas_that_need_each_other_are_mistakes_and_the_rest_apply(self):
        units = self.change("unit_library", self.units(), mod(units={"Tank": {"attack": {"formula": "truck * 2"}, "health": {"formula": "tank"}},
                                                                     "Truck": {"attack": {"formula": "tank_health + tank"}, "health": {"formula": "tank_attack"}}}))
        # The health of the truck is not part of the circle.
        self.assertEqual([(stats["health"], stats["attack"]) for stats in units.values()], [(100, 10), (100, 10), (10, 10)])
        self.assertEqual(len(mod_changes.problems("probe")), 3)
        # A unit follows its base, so the base cannot use the unit.
        family, variant = next(iter(unit_variants.VARIANTS.items()))
        self.change("unit_library", queries.read_shipped_json("unit_library"), mod(units={variant.base: {"attack": {"formula": formulas.word(family)}}}))
        self.assertEqual(len(mod_changes.problems("probe")), 1)

    def test_a_long_chain_of_formulas_is_not_too_deep(self):
        count = 1500
        units = {f"Unit {index}": {"attack": 10, "metadata": {"family": f"Unit {index}"}} for index in range(count)}
        changes = {f"Unit {index}": {"attack": {"formula": f"unit_{index + 1} + 1"}} for index in range(count - 1)}
        with mock.patch.object(mod_changes, "stat_sections", return_value={"Basic": ["attack"]}):
            self.change("unit_library", units, mod(units=changes))
        self.assertEqual(units["Unit 0"]["attack"], 10 + count - 1)

    def test_every_family_and_stat_has_its_own_word(self):
        for cache_key in ("unit_library", "building_library"):
            changes = mod_changes.LibraryChanges(cache_key, queries.read_shipped_json(cache_key), [], [], dict)
            for family in changes.families:
                for stat in changes.stats(family):
                    self.assertEqual(changes.references(changes.word_of(family, stat, None), "x"), [(changes.word_of(family, stat, None), family, stat)])
        # A unit with the name of a word or function gets another word.
        units = {name: {"attack": 1, "metadata": {"family": name}} for name in ("Level", "Max", "Max!")}
        words = mod_changes.LibraryChanges("unit_library", units, [], [], dict).words
        self.assertEqual({family for family, stat in words.values() if stat is None}, set(units))

    def test_rules_and_research_refuse_a_formula(self):
        with self.assertRaises(ValueError):
            mod_changes.changed_value(10, {"formula": "game"})

    def test_a_dotted_field_reaches_nested_values(self):
        tree = {"training": {"cost": 5, "unit_training": {"health": 100}, "bonuses": [{"outputs": {"fuel": 1}}]}}
        self.change("tech_tree", tree, mod(research={"training": {"unit_training.health": {"add": 1},
                                                                  "bonuses.0.outputs.fuel": 3}}))
        self.assertEqual(tree["training"]["unit_training"]["health"], 101)
        self.assertEqual(tree["training"]["bonuses"][0]["outputs"]["fuel"], 3)

    def test_changes_that_do_not_fit_are_reported_and_the_rest_apply(self):
        units = self.change("unit_library", self.units(), mod(units={
            "Submarine": {"attack": 1}, "Truck": {"wings": 2, "attack": "many", "health": 0}, "Tank": 5}))
        self.assertEqual(units["Truck I"], {"health": 1, "attack": 10, "metadata": {"family": "Truck"}})
        self.assertEqual(len(mod_changes.problems("probe")), 4)

    def test_text_accepts_lines_and_refuses_unknown_keys(self):
        text = {"_README": ["notes"], "TIMEOUT": "Timeout.", "GREETING": ["Hello."]}
        self.change("ai_responses", text, mod(text={"TIMEOUT": ["Late.", "Too late."], "GREETING": "Hi.",
                                                    "_README": "x", "GONE": "x"}))
        self.assertEqual(text, {"_README": ["notes"], "TIMEOUT": ["Late.", "Too late."], "GREETING": "Hi."})
        self.assertEqual(len(mod_changes.problems("probe")), 2)

    def test_text_that_would_stop_the_game_is_refused(self):
        group = {"when": {"at_war": True}, "lines": ["War with {enemy}."]}
        original = [group, {"lines": ["Hello {enemy}."]}]
        for entry in ("Hi {enemy}.", "Hi.", ["A", "B {enemy}"], [group, "Hi."]):
            with self.subTest(entry=entry):
                self.assertIsNone(mod_changes.text_problem(original, entry))
        for entry in ("Hi {friend}.", "Hi {", "Hi {}.", "Hi {enemy!z}.", "Hi {enemy:d}.", [], [group], 5, [5],
                      [{"lines": []}], [{"when": "always", "lines": "Hi."}], ["Hi.", None]):
            with self.subTest(entry=entry):
                self.assertTrue(mod_changes.text_problem(original, entry))

    def test_every_real_text_entry_keeps_its_meaning_in_groups(self):
        for name, entry in queries.read_shipped_json("ai_responses").items():
            if not name.startswith("_"):
                with self.subTest(name=name):
                    groups = mod_changes.text_groups(entry)
                    self.assertEqual(mod_changes.text_groups(mod_changes.text_entry(groups)), groups)
                    self.assertIsNone(mod_changes.text_problem(entry, entry))

    def test_every_real_family_and_number_field_accepts_a_change(self):
        for cache_key, path in (("unit_library", c.UNIT_DATA_PATH), ("building_library", c.BUILDING_DATA_PATH),
                                ("tech_tree", c.RESEARCH_TEMPLATE_PATH)):
            library = read_library_file(cache_key, path)
            changes = {}
            for name, entry in library.items():
                family = changes.setdefault(mod_changes.content_family(cache_key, name, entry), {})
                family.update({field: {"add": 1} for field, value in entry.items() if mod_changes._is_number(value)})
            before = json.loads(json.dumps(library))
            file_name = mod_changes.CONTENT_FILES[cache_key]
            followers = {name: fields for name, fields in changes.items() if name in unit_variants.VARIANTS}
            if cache_key == "unit_library":
                # A unit that follows another one adds its change to the changed value of that unit.
                self.change(cache_key, before, mod(units={name: fields for name, fields in changes.items() if name not in followers}))
                followed = {name: entry for name, entry in before.items() if mod_changes.content_family(cache_key, name, entry) in followers}
                before = {**json.loads(json.dumps(library)), **followed}
            self.change(cache_key, library, mod(**{file_name: changes}))
            with self.subTest(library=cache_key):
                self.assertEqual(mod_changes.problems("probe"), [])
                for name, entry in before.items():
                    for field, value in entry.items():
                        if mod_changes._is_number(value):
                            self.assertAlmostEqual(library[name][field], value + 1)

    def test_a_map_setting_still_overrides_a_mod(self):
        buildings = mod_changes.read_library(c.BUILDING_DATA_PATH, "building_library")
        name, stats = next((name, stats) for name, stats in buildings.items() if stats["time"] > 1)
        family = queries.get_base_item_name(name)
        stats["time"] += 5
        runtime = RuntimeRules()
        defaults = {"unit_library": queries.get_unit_library(), "building_library": buildings, "tech_tree": queries.get_tech_tree()}
        runtime.rebuild({}, defaults)
        self.assertEqual(runtime.libraries["building_library"][name]["time"], stats["time"])
        runtime.rebuild({queries.MAP_DEFAULTS_KEY: {"building_turn_overrides": {family: 3}}}, defaults)
        self.assertEqual(runtime.libraries["building_library"][name]["time"], 3)


class ResearchItemTests(unittest.TestCase):
    def test_every_research_has_a_place_in_the_mod_maker(self):
        app_harness.boot()
        found = mod_changes.research_items()
        placed = {tech for items in found.values() for techs in items.values() for tech in techs}
        self.assertEqual(placed, set(queries.read_shipped_json("tech_tree")))
        # Research with its own item is not also a part of a unit or building.
        own = {name for items in found.values() for name, techs in items.items() if name in techs}
        shared = {tech for items in found.values() for name, techs in items.items() if name not in techs for tech in techs}
        self.assertFalse(own & shared)

    def test_a_unit_and_a_building_have_the_research_that_unlocks_them(self):
        app_harness.boot()
        found = mod_changes.research_items()
        for name, entry in queries.read_shipped_json("unit_library").items():
            techs = found["units"][mod_changes.content_family("unit_library", name, entry)]
            self.assertTrue(set(techs) & {part["tech"] for part in entry["metadata"]["requirements"]}, name)
        for name, entry in queries.read_shipped_json("building_library").items():
            tech, _level = queries.get_building_required_tech(name)
            techs = found["buildings"][mod_changes.content_family("building_library", name, entry)]
            self.assertEqual(techs, [tech] if tech else [], name)


class RuleTests(unittest.TestCase):
    def setUp(self):
        app_harness.boot()
        self.addCleanup(mod_changes.apply_rules, vars(c))

    def apply(self, **rules):
        with mock.patch.object(mod_loader, "active_mods", return_value=[mod(rules=rules)] if rules else []):
            mod_changes.apply_rules(vars(c))

    @staticmethod
    def value(name):
        owner, key = mod_changes._find_field(vars(c), name)
        return owner[key]

    def test_every_rule_exists_inside_its_limits(self):
        for name, rule in mod_changes.RULES.items():
            with self.subTest(rule=name):
                self.assertTrue(mod_changes._is_number(self.value(name)))
                self.assertLessEqual(rule.minimum, mod_changes.base_rule(name))
                self.assertGreaterEqual(rule.maximum, mod_changes.base_rule(name))

    def test_the_rules_page_and_the_game_rules_section_hold_the_same_values_in_the_same_order(self):
        text = (Path(mod_loader.BASE_DIR) / "data/constants.py").read_text(encoding="utf-8-sig")
        lines = text.splitlines()
        start, end = lines.index("# GAME RULES"), lines.index("# END OF GAME RULES")

        def numbers(name, value):
            entries = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, (list, tuple)) else None
            return [name] if entries is None else [found for key, entry in entries for found in numbers(f"{name}.{key}", entry)]

        section = [found for node in ast.parse(text).body if start < node.lineno <= end and isinstance(node, ast.Assign)
                   for found in numbers(node.targets[0].id, getattr(c, node.targets[0].id))]
        self.assertEqual(section, list(mod_changes.RULES))

    def test_rules_of_a_category_have_different_labels_and_sections_for_all_or_none(self):
        for category in {rule.category for rule in mod_changes.RULES.values()}:
            rules = [rule for rule in mod_changes.RULES.values() if rule.category == category]
            with self.subTest(category=category):
                self.assertEqual(len({(rule.section, rule.label) for rule in rules}), len(rules))
                self.assertIn(sum(rule.section is None for rule in rules), (0, len(rules)))

    def test_no_module_keeps_its_own_copy_of_a_rule(self):
        # A rule changes without a restart, so a copy made while a module loads would keep the old value.
        root = Path(mod_loader.BASE_DIR)
        constants = {name.split(".")[0] for name in mod_changes.RULES}
        copies = []

        def visit(node, path, inside):
            if (not inside and isinstance(node, ast.Attribute) and node.attr in constants
                    and isinstance(node.value, ast.Name) and node.value.id == "c"):
                copies.append(f"{path}: {node.attr}")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                for default in (*node.args.defaults, *filter(None, node.args.kw_defaults)):
                    visit(default, path, inside)
                for child in node.body if isinstance(node.body, list) else [node.body]:
                    visit(child, path, True)
                return
            for child in ast.iter_child_nodes(node):
                visit(child, path, inside)

        for package in mod_loader.GAME_PACKAGES:
            for path in (root / package).rglob("*.py"):
                visit(ast.parse(path.read_text(encoding="utf-8-sig")), path.relative_to(root), False)
        # politics.EFFECT_AXES keeps only the names of the effects, which a rule cannot change.
        self.assertEqual(copies, [f"{Path('map_logic/politics.py')}: POLITICS_AXIS_EFFECTS"])

    def test_a_rule_changes_within_its_limits_and_returns_to_the_game_value(self):
        names = ("RATIFICATION_TURNS", "BASE_YIELDS.manpower", "POLITICS_AXIS_EFFECTS.political.coring_cost.0")
        tables = [getattr(c, name.split(".")[0]) for name in names[1:]]
        original = {name: self.value(name) for name in mod_changes.RULES}
        for name in names:
            with self.subTest(rule=name):
                maximum = mod_changes.RULES[name].maximum
                self.apply(**{name: {"set": maximum + 1000}})
                self.assertEqual({key: self.value(key) for key in original}, {**original, name: maximum})
                self.apply()
                self.assertEqual({key: self.value(key) for key in original}, original)
        self.assertTrue(all(table is getattr(c, name.split(".")[0]) for table, name in zip(tables, names[1:])))

    def test_queries_follow_a_changed_rule(self):
        self.apply(COMBAT_WIDTH=40, CORE_CONSTRUCTION_TURNS=c.MAX_CORE_CONSTRUCTION_TURNS + 5, FUEL_REFINING_CONVERSION_PER_LVL=1,
                   GENERAL_RECRUITMENT_BONUS=777)
        self.assertEqual(queries.typical_lane_slots(), 20)
        self.assertEqual(queries.get_administrative_turn_limits("CORE")[1], c.MAX_CORE_CONSTRUCTION_TURNS + 5)
        self.assertEqual(queries.get_administrative_turns("CORE"), c.MAX_CORE_CONSTRUCTION_TURNS + 5)
        self.assertEqual(queries.get_max_fuel_conversion({"research": {"fuel_refining": 5}}), c.MAX_CONVERSION_SLIDER_VAL)
        prices = dict.fromkeys(c.ECON_RESOURCE_KEYS, 1.0)
        self.assertEqual(ai_tech_eval.economy_gain("general_recruitment", 1, prices, queries.get_building_library(),
                                                   dict.fromkeys(c.ECON_RESOURCE_KEYS, 0)), 777)

    def test_a_value_from_code_stays_when_the_rules_apply_again(self):
        self.addCleanup(mod_changes._code_rules.clear)
        name, other, table_rule = "RATIFICATION_TURNS", "COMBAT_WIDTH", "BASE_YIELDS.manpower"
        self.apply(**{name: 7, other: 40})
        for value in (9, 11):  # Code can set a value when it starts, and again in an event.
            c.RATIFICATION_TURNS = value
            c.BASE_YIELDS["manpower"] = value
            for rules in ({name: 7, other: 40, table_rule: 5}, {name: 8, other: 50}, {}):
                with self.subTest(value=value, rules=rules):
                    self.apply(**rules)
                    self.assertEqual((self.value(name), self.value(table_rule)), (value, value))
                    self.assertEqual(self.value(other), rules.get(other, mod_changes.base_rule(other)))

    def test_a_table_from_code_without_a_place_for_a_rule_stays(self):
        name = "POLITICS_AXIS_EFFECTS.political.coring_cost.0"
        with mock.patch.dict(c.POLITICS_AXIS_EFFECTS["political"], coring_cost=(3, 4)):
            self.apply(**{name: 2})
            self.assertEqual(c.POLITICS_AXIS_EFFECTS["political"]["coring_cost"], (3, 4))

    def test_a_mod_cannot_change_a_constant_that_is_not_a_rule(self):
        original = c.SAVES_DIR
        self.addCleanup(mod_changes._problems.clear)
        self.apply(SAVES_DIR="elsewhere", GAME_VERSION="v0")
        self.assertEqual(c.SAVES_DIR, original)
        self.assertEqual(len(mod_changes.problems("probe")), 2)


if __name__ == "__main__":
    unittest.main()
