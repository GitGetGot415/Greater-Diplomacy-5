"""JavaScript mods change only the rules of the game, within the limits of those rules."""

import importlib.util
import os
import unittest
from unittest import mock

from tests import app_harness
from tests.temp_mods import use_temp_mods, write_mod_file

import mod_javascript
import mod_loader
import modding
import data.constants as c
from data import mod_changes
from screens.editors import mod_maker
from screens.menus.mods import Mods

HAS_ENGINE = importlib.util.find_spec("quickjs")


@unittest.skipUnless(HAS_ENGINE, "QuickJS is not installed")
class EngineTests(unittest.TestCase):
    VALUES = {"WIDTH": 4, "TABLE.first": 10, "TABLE.pair.0": 1, "TABLE.pair.1": 2}

    def run_code(self, code):
        return mod_javascript.changed_constants(code, self.VALUES)

    def assert_fails(self, code, *parts):
        with self.assertRaises(modding.ModError) as caught:
            self.run_code(code)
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
        with mock.patch.object(mod_javascript, "TIME_LIMIT_SECONDS", 0.1):
            for code in ("while (true) {}", "/(a+)+b/.test('a'.repeat(40))", "Array.prototype.indexOf.call({length: 2 ** 53 - 1}, 1)",
                         "constants.toJSON = () => { while (true) {} }"):
                with self.subTest(code=code):
                    self.assert_fails(code, "ran for more than")

    def test_too_much_memory_or_depth_is_an_error(self):
        for code in ("let a = []; while (true) a.push('x'.repeat(1000) + a.length);", "function f() { return f() + 1; } f();",
                     "let o = constants; for (let i = 0; i < 900; i++) { o.a = {}; o = o.a; } o.toJSON = function f() { return f(); }"):
            with self.subTest(code=code):
                self.assert_fails(code)

    def test_a_result_that_is_not_a_table_is_an_error(self):
        for code in ("constants = 5;", "constants = undefined;", "constants = null;", "JSON.stringify = () => 5;", "JSON.stringify = () => '{';",
                     "JSON.stringify = () => '['.repeat(100000);", "JSON.stringify = () => ({});"):
            with self.subTest(code=code):
                self.assert_fails(code)

    def test_code_has_no_way_to_the_computer_and_nothing_that_differs_between_players(self):
        names = ("require", "process", "fetch", "XMLHttpRequest", "WebSocket", "std", "os", "Date", "performance")
        for name in (*names, "Math.random"):
            with self.subTest(name=name):
                self.assertEqual(self.run_code(f"constants.WIDTH = typeof {name} === 'undefined' ? 1 : 0;"), {"WIDTH": 1})
        self.assert_fails("import('os'); import x from 'os';")


class JavaScriptModTests(unittest.TestCase):
    def setUp(self):
        app_harness.boot()
        use_temp_mods(self)
        patcher = mock.patch.object(mod_loader, "_broken_mods", {})
        patcher.start()
        self.addCleanup(patcher.stop)
        # An int rule, with room to change it inside its limits.
        self.rule = "TRUCK_ATK"
        self.limits = mod_changes.RULES[self.rule]
        self.base = mod_changes.base_rule(self.rule)

    def start(self, code, mod_id="probe", **data):
        """Start the game with a mod."""
        write_mod_file(mod_id, "mod.json", {})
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
        write_mod_file("probe", "mod.json", {"sandbox": "on"})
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

    def test_multiplayer_compares_the_code(self):
        def copy_of(code, manifest=None):
            mod_id = mod_loader.create_mod(f"Copy {len(mod_loader.mod_folders())}")
            write_mod_file(mod_id, "mod.json", manifest or {})
            write_mod_file(mod_id, "code/main.js", code)
            return mod_loader.read_mod(mod_loader.mod_path(mod_id))

        first = copy_of("let a = 1;\n")
        self.assertEqual(copy_of("let a = 1;\n").gameplay_hash, first.gameplay_hash)
        self.assertNotEqual(copy_of("let a = 2;\n").gameplay_hash, first.gameplay_hash)
        # The code changes rules, so a mod cannot say that it is only cosmetic.
        self.assertFalse(copy_of("", {"cosmetic": True}).cosmetic)

    def test_a_mod_uses_one_language_and_web_has_no_javascript(self):
        write_mod_file("both", "mod.json", {})
        write_mod_file("both", "code/main.js", "")
        write_mod_file("both", "code/helper.py", "")
        self.assertIn("one language", mod_loader.read_mod(mod_loader.mod_path("both")).error)
        os.remove(os.path.join(mod_loader.mod_path("both"), "code", "helper.py"))
        self.assertIsNone(mod_loader.read_mod(mod_loader.mod_path("both")).error)
        with mock.patch.object(mod_loader.sys, "platform", "emscripten"):
            self.assertIn("desktop", mod_loader.read_mod(mod_loader.mod_path("both")).error)

    def test_the_mod_maker_opens_and_keeps_the_code(self):
        write_mod_file("probe", "mod.json", {})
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


if __name__ == "__main__":
    unittest.main()
