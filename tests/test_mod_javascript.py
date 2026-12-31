"""JavaScript mods change only the rules of the game and the results of some functions, within limits."""

import importlib
import importlib.util
import inspect
import os
import re
import subprocess
import sys
import textwrap
import threading
import types
import unittest
from unittest import mock

import pygame

from tests import app_harness
from tests.temp_mods import use_temp_mods, write_mod_file

import mod_javascript
import mod_loader
import modding
import data.constants as c
from data import mod_changes, mod_code
from screens.editors import mod_maker
from screens.editors.function_browser import FunctionBrowser
from screens.menus.mods import Mods
from ui.widgets import code_field

HAS_ENGINE = importlib.util.find_spec("quickjs")


@unittest.skipUnless(HAS_ENGINE, "QuickJS is not installed")
class EngineTests(unittest.TestCase):
    VALUES = {"WIDTH": 4, "TABLE.first": 10, "TABLE.pair.0": 1, "TABLE.pair.1": 2}

    def engine(self, code, **options):
        return mod_javascript.Engine(code, self.VALUES, **options)

    def run_code(self, code):
        return self.engine(code).changed_constants

    def assert_fails(self, code, *parts):
        with self.assertRaises(modding.ModError) as caught:
            self.engine(code, time_limit=0.1)
        for part in parts:
            self.assertIn(part, str(caught.exception))

    def test_returns_only_what_the_code_changed(self):
        self.assertEqual(self.run_code(""), {})
        self.assertEqual(self.run_code("constants.WIDTH *= 2; constants.TABLE.pair[1] = 0.5;"), {"WIDTH": 8, "TABLE.pair.1": 0.5})
        self.assertEqual(self.run_code("constants.TABLE.pair = [1, 7]; constants.NEW = 3; delete constants.WIDTH;"),
                         {"TABLE.pair.1": 7, "NEW": 3, "WIDTH": None})

    def test_an_error_names_its_line(self):
        self.assert_fails("let a = 1;\nmissing(a);", "line 2", "missing")
        self.assert_fails("let a = 1;\nlet = = 2;", "line 2", "SyntaxError")
        self.assert_fails("throw 'plain text';", "plain text")

    def test_code_that_does_not_stop_is_stopped(self):
        for code in ("while (true) {}", "/(a+)+b/.test('a'.repeat(40))", "Array.prototype.indexOf.call({length: 2 ** 53 - 1}, 1)",
                     "constants.toJSON = () => { while (true) {} }"):
            with self.subTest(code=code):
                self.assert_fails(code, "too long")

    def test_too_much_memory_or_depth_is_an_error(self):
        for code in ("let a = []; while (true) a.push('x'.repeat(1000) + a.length);", "function f() { return f() + 1; } f();",
                     "let o = constants; for (let i = 0; i < 900; i++) { o.a = {}; o = o.a; } o.toJSON = function f() { return f(); }"):
            with self.subTest(code=code):
                self.assert_fails(code)

    def test_a_result_that_is_not_a_table_is_an_error(self):
        for code in ("constants = 5;", "constants = undefined;", "constants = null;", "constants.toJSON = () => 'text';"):
            with self.subTest(code=code):
                self.assert_fails(code)

    def test_code_has_no_way_to_the_computer_and_nothing_that_differs_between_players(self):
        names = ("require", "process", "fetch", "XMLHttpRequest", "WebSocket", "std", "os", "Date", "performance")
        for name in (*names, "Math.random"):
            with self.subTest(name=name):
                self.assertEqual(self.run_code(f"constants.WIDTH = typeof {name} === 'undefined' ? 1 : 0;"), {"WIDTH": 1})
        self.assert_fails("import('os'); import x from 'os';")


    def test_a_function_gets_its_values_and_changes_the_result(self):
        engine = self.engine("""
            after("get_building_cost", (result, building, country) => { result.materials += building.length; });
            after("get_building_cost", (result, building, country) => ({ ...result, fuel: country === null ? 1 : 2 }));
            after("combat_width_for_terrain", (result, terrain) => terrain === "ocean" ? result * constants.WIDTH : undefined);
        """)
        self.assertEqual(engine.functions, {"get_building_cost", "combat_width_for_terrain"})
        self.assertEqual(engine.call("get_building_cost", {"materials": 5, "fuel": 0}, ("Mill", None)), {"materials": 9, "fuel": 1})
        self.assertEqual([engine.call("combat_width_for_terrain", 10, (terrain,)) for terrain in ("ocean", None)], [40, 10])

    def test_equal_values_give_equal_results(self):
        engine = self.engine('let count = 0; after("combat_width_for_terrain", (result) => result + ++count);')
        self.assertEqual([engine.call("combat_width_for_terrain", 10, ("ocean",)) for _ in range(3)], [11] * 3)

    def test_mistakes_with_functions_name_the_line_of_the_mod(self):
        self.assert_fails('let a = 1;\nafter("no_such_function", (result) => result);', "line 2", "no_such_function")
        self.assert_fails('\n\nafter("war_desire", 5);', "line 3", "needs a function")
        engine = self.engine('after("war_desire", (result) => {\n    missing();\n});\nafter("peace_appetite", () => { while (true) {} });', time_limit=0.1)
        for name, parts in (("war_desire", ("line 2", "missing")), ("peace_appetite", ("line 4", "too long"))):
            with self.assertRaises(modding.ModError) as caught:
                engine.call(name, 0.5, ("A", "B"))
            for part in parts:
                self.assertIn(part, str(caught.exception))

    def test_threads_use_one_mod_at_the_same_time(self):
        engine = self.engine('after("combat_width_for_terrain", (result) => { for (let i = 0; i < 2000; i++) result += 1; return result; });')
        results = {}

        def work(start):
            results[start] = [engine.call("combat_width_for_terrain", number, (None,)) - number for number in range(start, start + 100)]
        threads = [threading.Thread(target=work, args=(number * 1000,)) for number in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(results, {number * 1000: [2000] * 100 for number in range(6)})


class GameFunctionTests(unittest.TestCase):
    """The table must fit the functions of the game."""

    @classmethod
    def setUpClass(cls):
        app_harness.boot()

    def test_every_function_exists_with_the_same_arguments(self):
        for name, function in mod_javascript.FUNCTIONS.items():
            with self.subTest(name=name):
                mod_loader.check_target(function.target)
                self.assertIn(function.target, mod_code.USEFUL_FUNCTIONS)
                module, bare_name = mod_loader.split_target(function.target)
                shape = lambda part: [(value.name, value.kind, value.default is value.empty) for value in inspect.signature(part).parameters.values()]
                self.assertEqual(shape(function.inputs), shape(inspect.unwrap(getattr(importlib.import_module(module), bare_name))))

    def test_the_combat_width_has_the_limits_of_its_rule(self):
        rule, number = mod_changes.RULES["COMBAT_WIDTH"], mod_javascript.FUNCTIONS["combat_width_for_terrain"].result
        self.assertEqual((number.minimum, number.maximum), (rule.minimum, rule.maximum))


def _result_fixture(function):
    """A result of the game, with one part that the code cannot change."""
    if isinstance(function.result, mod_javascript.Number):
        return function.result.minimum
    return {"kept": "text", **{key: number.minimum for key, number in function.result.values()}}


@unittest.skipUnless(HAS_ENGINE, "QuickJS is not installed")
class ResultTests(unittest.TestCase):
    """What the game does with a result of the code."""

    def change(self, name, code):
        mod = types.SimpleNamespace(engine=mod_javascript.Engine(f'after("{name}", (result) => {{ {code} }});', {}))
        function = mod_javascript.FUNCTIONS[name]
        function = function._replace(inputs=lambda: ())
        with mock.patch.dict(mod_javascript.FUNCTIONS, {name: function}):
            return mod_javascript.result_change(mod, name)(_result_fixture(function))

    def test_every_result_stays_in_its_limits(self):
        for name, function in mod_javascript.FUNCTIONS.items():
            with self.subTest(name=name):
                if isinstance(function.result, mod_javascript.Number):
                    self.assertEqual(self.change(name, "return 1e300;"), function.result.maximum)
                    self.assertEqual(self.change(name, "return -1e300;"), function.result.minimum)
                else:
                    self.assertEqual(self.change(name, "for (const key in result) result[key] = 1e300;"),
                                     {"kept": "text", **{key: number.maximum for key, number in function.result.values()}})

    def test_a_whole_number_stays_whole(self):
        self.assertIs(type(self.change("unit_movement_speed", "return 2.6;")), int)
        self.assertEqual(self.change("unit_movement_speed", "return 2.6;"), 3)

    def test_a_result_of_another_type_is_an_error(self):
        for name, code in (("war_desire", "return 'text';"), ("war_desire", "return NaN;"), ("war_desire", "return true;"), ("war_desire", "return null;"),
                           ("get_core_cost", "return 5;"), ("get_core_cost", "return [1];"), ("get_core_cost", "result.materials = 'text';"),
                           ("get_core_cost", "result.material = 5;"), ("get_core_cost", "result.materials = result; return result;")):
            with self.subTest(name=name, code=code), self.assertRaises(modding.ModError) as caught:
                self.change(name, code)
            self.assertIn(name, str(caught.exception))


class JavaScriptModTests(unittest.TestCase):
    def setUp(self):
        app_harness.boot()
        use_temp_mods(self)
        patcher = mock.patch.object(mod_loader, "_broken_mods", {})
        patcher.start()
        self.addCleanup(patcher.stop)
        # The loader prepares the functions of the game for the first mod that needs them.
        for patcher in (mock.patch.object(mod_loader, "_finder", mod_loader._ModFinder()), mock.patch.object(sys, "meta_path", list(sys.meta_path))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(modding.notices.clear)
        self.addCleanup(modding.forget, "probe")
        # An int rule, with room to change it inside its limits.
        self.rule = "TRUCK_ATK"
        self.limits = mod_changes.RULES[self.rule]
        self.base = mod_changes.base_rule(self.rule)

    def start(self, code, mod_id="probe", **data):
        """Start the game with a mod."""
        write_mod_file(mod_id, "mod.json", {"language": "javascript"})
        write_mod_file(mod_id, "code/main.js", code)
        for name, changes in data.items():
            write_mod_file(mod_id, f"data/{name}.json", changes)
        mod_loader.set_mod_enabled(mod_id, True)
        mod_loader.activate([mod_id])
        mod_changes.apply_active_mods()

    @unittest.skipUnless(HAS_ENGINE, "QuickJS is not installed")
    def test_changes_rules_after_the_data_of_the_mod(self):
        self.start(f"constants.{self.rule} += 1;", rules={self.rule: 7})
        self.assertEqual(c.TRUCK_ATK, 8)
        # Running the code again starts from the game's own value.
        mod_changes.reload_content()
        self.assertEqual(c.TRUCK_ATK, 8)

    @unittest.skipUnless(HAS_ENGINE, "QuickJS is not installed")
    def test_values_follow_the_limits_and_bad_changes_are_reported(self):
        self.start(f"constants.{self.rule} = 1e12; constants.TRUCK_DEF = 'text'; constants.NO_SUCH_RULE = 1; delete constants.CONVOY_ATK;")
        self.assertEqual(c.TRUCK_ATK, self.limits.maximum)
        for name in ("TRUCK_DEF", "CONVOY_ATK"):
            self.assertEqual(getattr(c, name), mod_changes.base_rule(name))
        problems = "\n".join(mod_changes.problems("probe"))
        for name in ("TRUCK_DEF", "CONVOY_ATK", "NO_SUCH_RULE"):
            self.assertIn(name, problems)

    @unittest.skipUnless(HAS_ENGINE, "QuickJS is not installed")
    def test_a_mod_that_fails_changes_nothing_and_shows_its_error(self):
        with mock.patch("traceback.print_exception"):
            self.start(f"constants.{self.rule} = 1;\nmissing();", rules={self.rule: self.base + 5})
        self.assertEqual(c.TRUCK_ATK, self.base)
        self.assertFalse(mod_loader.is_mod_active("probe"))
        self.assertIn("line 2", mod_loader.describe_mod("probe")["error"])
        mod_changes.reload_content()
        self.assertEqual(c.TRUCK_ATK, self.base)

    @unittest.skipUnless(HAS_ENGINE, "QuickJS is not installed")
    def test_changes_to_the_file_wait_for_a_restart(self):
        self.start(f"constants.{self.rule} = 7;")
        write_mod_file("probe", "code/main.js", f"constants.{self.rule} = 9;")
        mod_changes.reload_content()
        self.assertEqual((c.TRUCK_ATK, mod_loader.describe_mod("probe")["restart"]), (7, "changes"))
        mod_loader.set_mod_enabled("probe", False)
        mod_changes.reload_content()
        self.assertEqual((c.TRUCK_ATK, mod_loader.describe_mod("probe")["restart"]), (7, "off"))

    def test_the_sandbox_setting_does_not_apply(self):
        write_mod_file("probe", "mod.json", {"language": "javascript", "sandbox": "on"})
        write_mod_file("probe", "code/main.js", "")
        mod_loader.set_mod_enabled("probe", True)
        mod_loader.set_mod_sandboxed("probe", False)
        mod_loader.activate(["probe"])
        info = mod_loader.describe_mod("probe")
        self.assertEqual((info["has_code"], info["has_python"], info["requests_unrestricted"], info["restart"]), (True, False, False, None))
        self.assertEqual(mod_loader._active_sandbox, {})
        screen = Mods()
        screen.on_enter(None, None)
        self.assertFalse({"Restricted", "Unrestricted"} & {getattr(element, "text", None) for element in screen.elements})
        self.assertIn("JavaScript", screen.access_note(screen.selected_info)[0])
        screen.draw(app_harness.boot()[1])

    def test_multiplayer_compares_the_code(self):
        def copy_of(code, manifest=None):
            mod_id = mod_loader.create_mod(f"Copy {len(mod_loader.mod_folders())}")
            write_mod_file(mod_id, "mod.json", {"language": "javascript", **(manifest or {})})
            write_mod_file(mod_id, "code/main.js", code)
            return mod_loader.read_mod(mod_loader.mod_path(mod_id))

        first = copy_of("let a = 1;\n")
        self.assertEqual(copy_of("let a = 1;\n").gameplay_hash, first.gameplay_hash)
        self.assertNotEqual(copy_of("let a = 2;\n").gameplay_hash, first.gameplay_hash)
        # The code changes rules, so a mod cannot say that it is only cosmetic.
        self.assertFalse(copy_of("", {"cosmetic": True}).cosmetic)

    def test_the_language_decides_which_code_the_game_reads(self):
        path = mod_loader.mod_path("both")
        write_mod_file("both", "code/main.js", "let a = 1;\n")
        write_mod_file("both", "code/main.py", "A = 1\n")
        write_mod_file("both", "code/helper.py", "not python (")
        write_mod_file("both", "mod.json", {})
        self.assertIn("helper.py", mod_loader.read_mod(path).error)
        for language in ("Python", "", None, ["python"]):
            write_mod_file("both", "mod.json", {"language": language})
            self.assertIn("language", mod_loader.read_mod(path).error)
        write_mod_file("both", "mod.json", {"language": "javascript"})
        mod = mod_loader.read_mod(path)
        self.assertEqual((mod.error, mod.script, mod.code_files), (None, "let a = 1;\n", []))
        # A change to a file that the game does not read makes no difference in multiplayer.
        write_mod_file("both", "code/main.py", "A = 2\n")
        self.assertEqual(mod_loader.read_mod(path).gameplay_hash, mod.gameplay_hash)
        with mock.patch.object(mod_loader.sys, "platform", "emscripten"):
            self.assertIn("desktop", mod_loader.read_mod(mod_loader.mod_path("both")).error)

    @unittest.skipUnless(HAS_ENGINE, "QuickJS is not installed")
    def test_a_mistake_during_the_game_turns_the_mod_off_and_keeps_the_result_of_the_game(self):
        self.start('after("get_unmodified", (result) => result);'.replace("get_unmodified", "combat_width_for_terrain").replace("=> result", "=> missing()"))
        target = mod_javascript.FUNCTIONS["combat_width_for_terrain"].target
        width = modding.shim(target)(lambda terrain: 10)
        with mock.patch("traceback.print_exception"):
            self.assertEqual([width("ocean"), width("ocean")], [10, 10])
        self.assertFalse(mod_loader.is_mod_enabled("probe"))
        self.assertEqual(len(modding.notices), 1)
        self.assertIn("line 1", modding.notices[0])

    @unittest.skipUnless(HAS_ENGINE, "QuickJS is not installed")
    def test_the_game_uses_the_changed_functions_from_its_start(self):
        code = textwrap.dedent("""
            import mod_loader, sys
            mod_loader.read_mod = lambda path: mod_loader.Mod("probe", path, script=sys.argv[1])
            mod_loader.activate(["probe"])
            from data import queries
            from map_logic.system32 import combat_rules
            library = {"Probe": {"cost_materials": 100, "cost_fuel": 7, "time": 3}}
            print("RESULT", queries.get_building_cost("Probe", None, {}, library, {}), queries.unit_movement_speed({"type": "Probe", "speed": 1}),
                  combat_rules.damage_after_defense({"owner": "A", "defense": 0}, 50, {}))
        """)
        script = """
            after("get_building_cost", (result, building, country) => { if (building === "Probe" && country === null) result.materials *= 2; });
            after("unit_movement_speed", (result, unit) => unit.type === "Probe" ? 4 : result);
            after("damage_after_defense", (result, unit, attack) => unit.country === "A" ? result + attack : result);
        """
        done = subprocess.run([sys.executable, "-c", code, script], cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              capture_output=True, text=True, timeout=60)
        line = next((line for line in done.stdout.splitlines() if line.startswith("RESULT")), done.stderr)
        self.assertEqual(line, "RESULT " + str({"cost_materials": 200, "cost_fuel": 7, "time": 3}) + " 4 100")

    def test_the_mod_maker_opens_and_keeps_the_code(self):
        write_mod_file("probe", "mod.json", {"language": "javascript"})
        write_mod_file("probe", "code/main.js", "let a = 1;\n")
        screen = mod_maker.ModMakerScreen()
        screen.open("probe", category="code")
        self.assertEqual(screen.code.name(screen.item), "main.js")
        self.assertEqual([screen.code.name(path) for path in screen.code.paths], ["main.js"])
        path = screen.code.paths[0]
        screen.code.texts[path] = "let a = 2;\n"
        screen.code.write()
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "let a = 2;\n")


class EditorTests(unittest.TestCase):
    """Writing JavaScript in the Mod Maker."""

    @classmethod
    def setUpClass(cls):
        app_harness.boot()
        if not mod_code.all_functions():
            for _step in mod_code.function_steps():
                pass

    def open(self, *files):
        self.surface = app_harness.boot()[1]
        use_temp_mods(self)
        write_mod_file("probe", "mod.json", {"language": "javascript"})
        for name in files:
            write_mod_file("probe", f"code/{name}", "")
        screen = mod_maker.ModMakerScreen()
        screen.open("probe", category="code")
        screen.draw(self.surface)
        return screen

    @staticmethod
    def button(screen, label):
        return next(element for element in screen.elements if getattr(element, "text", None) == label)

    def test_a_new_main_file_makes_a_mod_that_loads(self):
        screen = self.open()
        screen.page.new_file("main")
        self.assertTrue(screen.save())
        screen.draw(self.surface)
        self.assertEqual((screen.item, screen.page.field.language), (screen.code.path("main.js"), code_field.JAVASCRIPT))
        mod = mod_loader.read_mod(mod_loader.mod_path("probe"))
        self.assertEqual((mod.error, mod.script), (None, mod_loader.STARTER_SCRIPT))
        self.assertFalse(self.button(screen, "Find Function").disabled)

    def test_a_javascript_mod_can_have_every_other_file(self):
        screen = self.open("main.js", "notes.txt")
        code = screen.code
        self.assertEqual(code.name(code.new_file("war")), "war.js")
        for name in ("main.py", "more.py"):
            code.new_file(name)
        self.assertIsNone(code.rename_error("notes.txt", "notes.py"))
        self.assertTrue(screen.save())
        mod = mod_loader.read_mod(mod_loader.mod_path("probe"))
        self.assertEqual((mod.error, mod.script, mod.code_files), (None, "", []))

    @unittest.skipUnless(HAS_ENGINE, "QuickJS is not installed")
    def test_the_editor_finds_the_line_of_a_mistake(self):
        for source, line in (("let a = 1;\nlet = = 2;", 2), ("\n\nmissing();", 3), ("\nafter('nope', () => 1);", 2),
                             ("\nconstants.NO_SUCH_RULE = 5;", 2), ("\n\nconstants.BASE_YIELDS.fuel = 'text';", 3)):
            with self.subTest(source=source):
                self.assertEqual(mod_code.script_problem(source)[0], line)
        self.assertIn("too long", mod_code.script_problem("while (true) {}")[1])
        self.assertIsNone(mod_code.script_problem(mod_loader.STARTER_SCRIPT))
        screen = self.open("main.js", "notes.txt")
        screen.page.field.apply_edit("missing();", 0)
        screen.page._check()
        self.assertIn("missing", screen.page.problem())

    @unittest.skipUnless(HAS_ENGINE, "QuickJS is not installed")
    def test_the_template_shows_every_function_and_changes_nothing_until_the_player_edits_it(self):
        edited = mod_loader.STARTER_SCRIPT.replace("* 1", "* 0.5").replace("*= 1;", "*= 0.5;").replace("+ 0", "+ 5").replace("- 0 *", "- 5 *")
        template, changed = (mod_javascript.Engine(source, mod_changes.base_rules()) for source in (mod_loader.STARTER_SCRIPT, edited))
        self.assertEqual((template.changed_constants, template.functions), ({}, mod_javascript.FUNCTIONS.keys()))
        country = re.search('MY_COUNTRY = "(.+)"', mod_loader.STARTER_SCRIPT)[1]
        unit = {"type": "Medium Tank I", "name": "Medium Tank I", "country": country, "health": 40, "max_health": 40, "attack": 5, "defense": 5, "speed": 2}
        matching = {
            "get_building_cost": ["Fort Lvl 1", country], "get_building_output": ["Factory Lvl 1"], "get_unit_upkeep": [unit, country], "get_core_cost": [country],
            "get_base_research_points": [country], "terrain_damage_multiplier": [unit, "forest"], "damage_after_defense": [{**unit, "health": 10}, 50],
            "combat_width_for_terrain": ["swamp"], "get_fort_defense_bonus": [unit, "hills"], "unit_movement_speed": [unit], "war_desire": ["A", country],
            "peace_appetite": ["A", country]}
        for name, function in mod_javascript.FUNCTIONS.items():
            result = 40 if isinstance(function.result, mod_javascript.Number) else dict.fromkeys(function.result, 40)
            with self.subTest(name=name):
                self.assertEqual(template.call(name, result, matching[name]), result)
                self.assertNotEqual(changed.call(name, result, matching[name]), result)
                # The game can also leave out a value or a part of a unit.
                self.assertEqual(template.call(name, result, [{} if isinstance(value, dict) else None for value in matching[name]]), result)

    @unittest.skipUnless(HAS_ENGINE, "QuickJS is not installed")
    def test_the_code_for_every_function_and_constant_changes_nothing_and_has_no_mistake(self):
        source = mod_loader.STARTER_SCRIPT
        for item in (*mod_code.script_functions(), *mod_code.useful_constants()):
            source, caret = mod_code.add_script_code(source, item, "change" if item.is_constant else "after", (0, 0))
            self.assertTrue(source[caret:])
        engine = mod_javascript.Engine(source, mod_changes.base_rules())
        self.assertEqual((engine.changed_constants, engine.functions), ({}, set(mod_javascript.FUNCTIONS)))
        self.assertIsNone(mod_code.script_problem(source))

    def test_insert_puts_the_name_in_place_of_the_selection(self):
        item = next(item for item in mod_code.useful_constants() if item.name == 'BASE_YIELDS["fuel"]')
        self.assertEqual(mod_code.add_script_code("let a = X;", item, "insert", (8, 9)), ("let a = constants.BASE_YIELDS.fuel;", 34))

    def test_the_search_lists_only_what_javascript_can_use(self):
        picked = []
        for constants, count in ((False, len(mod_javascript.FUNCTIONS)), (True, len(mod_changes.RULES))):
            screen = FunctionBrowser(app_harness.boot()[0].states["MODS"], lambda *item: picked.append(item), constants=constants, language=code_field.JAVASCRIPT)
            screen.draw(app_harness.boot()[1])
            self.assertEqual(len(screen._items), count)
            labels = {getattr(element, "text", None) for element in screen.elements}
            self.assertFalse(labels & {"Before", "Wrap", "Replace", "Add"})
            self.assertTrue(next(element for element in screen.elements if "Show All" in (getattr(element, "text", None) or "")).disabled)
            self.button(screen, "Change" if constants else "After").callback()
        self.assertEqual([kind for _item, kind in picked], ["after", "change"])


class HighlightTests(unittest.TestCase):
    def setUp(self):
        app_harness.boot()

    def colors(self, text, name="main.js"):
        """{colored part of the text: its kind}"""
        language = code_field.file_language(name)
        return {match.group().strip(): match.lastgroup for match in language.tokens.finditer(text)}

    def test_javascript_parts_get_their_kind(self):
        self.assertEqual(self.colors("const a = 0x1F; // it's a note\nlet b = 'it\\'s // text';"),
                         {"const": "keyword", "0x1F": "number", "// it's a note": "comment", "let": "keyword", "'it\\'s // text'": "string"})
        self.assertEqual(self.colors("/* one\ntwo */ `three\n${four}` /* open"),
                         {"/* one\ntwo */": "comment", "`three\n${four}`": "string", "/* open": "comment"})
        self.assertEqual(self.colors("result.default = news + $new + undefined"), {"undefined": "keyword"})

    def test_a_division_is_not_a_regular_expression(self):
        self.assertEqual(self.colors("x = a / b / c; y = (a) / 2 / d[0] / e"), {"2": "number", "0": "number"})
        self.assertEqual(self.colors("x = /it's [/] \\/ /gi; return /'/;"), {"/it's [/] \\/ /gi": "regex", "return": "keyword", "/'/": "regex"})

    def test_a_file_has_the_language_of_its_extension(self):
        self.assertIs(code_field.file_language("main.py"), code_field.PYTHON)
        self.assertIsNone(code_field.file_language("notes.txt"))

    def test_enter_indents_after_an_open_bracket(self):
        event = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN, unicode="\r", mod=0)
        for text, language, indented in (("if (a) {", code_field.JAVASCRIPT, True), ("a(); // {", code_field.JAVASCRIPT, False), ("case 1:", code_field.JAVASCRIPT, False),
                                         ("if a:", code_field.PYTHON, True), ("a = {", code_field.PYTHON, False), ("a:", None, False)):
            with self.subTest(text=text):
                field = code_field.CodeField(0, 0, 400, 200, text)
                field.language, field.active = language, True
                field._place_caret(len(text))
                field.handle_event(event)
                self.assertEqual(field.text, text + "\n" + (" " * code_field.TAB_SPACES if indented else ""))


if __name__ == "__main__":
    unittest.main()
