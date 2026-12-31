"""The code that the Mod Maker writes must load in the game, and the function search must show the game's real functions."""

import ast
import types
import unittest
from unittest import mock

import pygame

from tests import app_harness
from tests.temp_mods import use_temp_mods

import mod_loader
import modding
from data import mod_changes, mod_code
from screens.editors.function_browser import FunctionBrowser
from ui.widgets import ui_elements
from ui.widgets.code_field import CodeField


def read_functions():
    if not mod_code.all_functions():
        steps = mod_code.function_steps()
        count = sum(1 for _step in steps)
        assert count == steps.total


def key(key_code, text="", mod=0):
    return pygame.event.Event(pygame.KEYDOWN, key=key_code, unicode=text, mod=mod)


class SnippetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app_harness.boot()
        read_functions()

    def test_every_useful_function_exists(self):
        targets = {item.target for item in mod_code.all_functions()}
        self.assertEqual([target for target in mod_code.USEFUL_FUNCTIONS if target not in targets], [])

    def test_the_code_of_every_event_and_useful_function_loads(self):
        for item in (*mod_code.events(), *mod_code.useful_functions()):
            kinds = ("on",) if item.is_event else ("before", "after", "wrap", "replace")
            source = mod_loader.STARTER_CODE
            for kind in kinds:
                if kind == "replace" and not mod_code.can_replace(item):
                    continue
                with self.subTest(target=item.target, kind=kind):
                    source, caret = mod_code.add_snippet(source, item, kind)
                    self.assertIsNone(mod_loader.code_problem(source))
                    self.assertTrue(source[caret:].startswith(("@", "from ")))

    def test_the_code_for_a_new_value_gives_the_value_of_the_game(self):
        source = ('import math\nBASE = 3\nTABLE = {"a": [BASE, 5], "b": {"c": -1.5}}  # é\nLONG = (BASE\n        + 2)\nPAIR, OTHER = ("é", BASE), math.pi\n'
                  'MADE = {name: [step + BASE for step in range(size)] for name, size in (("x", 2), ("y", BASE))}\nTEXT = f"{TABLE} and {LONG}"\n'
                  "PICK = max((1, 2), key=lambda size: -size * TABLE['a'][0])\nNOTED: int = 4\n")
        game = types.ModuleType("game.fixture")
        exec(source, vars(game))
        item = lambda name, *keys: mod_code.CodeItem(".".join(("game.fixture", name, *keys)), name + "".join(f"[{key}]" for key in keys), "", "game.fixture", True)
        self.addCleanup(mod_code._read_module.cache_clear)
        with mock.patch.object(mod_loader, "module_file", return_value="game/fixture.py"), \
                mock.patch.object(mod_loader, "read_source", return_value=source):
            mod_code._read_module.cache_clear()
            for picked, expected in ((item("BASE"), 3), (item("TABLE"), game.TABLE), (item("TABLE", "a", "1"), 5), (item("TABLE", "a", "0"), 3),
                                     (item("TABLE", "b", "c"), -1.5), (item("LONG"), 5), (item("PAIR"), game.PAIR), (item("OTHER"), game.OTHER),
                                     (item("MADE"), game.MADE), (item("TEXT"), game.TEXT), (item("PICK"), 1), (item("NOTED"), 4)):
                with self.subTest(constant=picked.target):
                    code, caret = mod_code.add_constant("", picked, "change", (0, 0))
                    self.assertEqual(eval(code[caret:].strip(), {"fixture": game}), expected)

    def test_every_rule_is_a_constant_that_the_search_finds(self):
        self.assertEqual(len(mod_code.useful_constants()), len(mod_changes.RULES))
        self.assertTrue(set(mod_code.useful_constants()) < set(mod_code.all_constants()))

    def test_the_code_for_every_constant_has_no_mistake(self):
        # By file, because mod_code keeps only the last file that it read.
        for item in sorted(mod_code.all_constants(), key=lambda item: item.module):
            with self.subTest(constant=item.target):
                source, _caret = mod_code.add_constant("", item, "change", (0, 0))
                self.assertIsNone(mod_loader.code_problem(source))
                text, place = mod_code.constant_source(item)
                self.assertLess(place, len(text))

    def test_an_inserted_constant_replaces_the_selection_and_keeps_the_names_of_the_file(self):
        item = lambda name: next(item for item in mod_code.all_constants() if item.name == name)
        width, manpower = item("COMBAT_WIDTH"), item('BASE_YIELDS["manpower"]')
        for source, picked, expected in (
                ('"""A mod."""\nx = |\n', width, '"""A mod."""\n\nimport data.constants as c\nx = c.COMBAT_WIDTH|\n'),
                ("import data.constants as k\nx = |5| + 1", manpower, 'import data.constants as k\nx = k.BASE_YIELDS["manpower"]| + 1'),
                ("from data import queries, constants\nx = |", width, "from data import queries, constants\nx = constants.COMBAT_WIDTH|"),
                # The file uses the name c for something else.
                ("for c in 'ab':\n    x = |", width, "import data.constants as constants\nfor c in 'ab':\n    x = constants.COMBAT_WIDTH|"),
                ("|\ndef (", width, "import data.constants as c\nc.COMBAT_WIDTH|\ndef (")):
            with self.subTest(source=source):
                start = source.index("|")
                end = max(start, source.rindex("|") - 1)
                text, caret = mod_code.add_constant(source.replace("|", ""), picked, "insert", (start, end))
                self.assertEqual(text[:caret] + "|" + text[caret:], expected)

    def test_a_changed_constant_goes_below_the_other_code(self):
        items = {item.name: item for item in mod_code.useful_constants()}
        source, first = mod_code.add_constant(mod_loader.STARTER_CODE, items["COMBAT_WIDTH"], "change", (0, 0))
        self.assertTrue(source[:first].endswith("\n\n\nc.COMBAT_WIDTH = "))
        source, second = mod_code.add_constant(source, items["CONVOY_ATK"], "change", (0, 0))
        self.assertRegex(source[:second], r"\nc\.COMBAT_WIDTH = .+\nc\.CONVOY_ATK = \Z")
        self.assertEqual(source.count("import data.constants as c"), 1)

    def test_a_game_file_with_the_name_of_a_mod_file_gets_another_name(self):
        item = next(item for item in mod_code.all_constants() if item.module == "map_logic.ai.ai_tuning")
        source, _caret = mod_code.add_constant("from . import ai_tuning\n", item, "change", (0, 0))
        self.assertIn("from map_logic.ai import ai_tuning as game_ai_tuning\n", source)
        self.assertIn(f"\ngame_ai_tuning.{item.name} = ", source)

    def test_the_readers_of_a_constant_come_from_the_code_of_the_game(self):
        files = {"game/a.py": "import game.b as b\nfrom game.b import SPEED\nFAST = b.LIMIT * 2\ndef f(size=b.SIZE):\n    return b.RATE, FAST\n",
                 "game/b.py": "SPEED, LIMIT = 1, 2\nRATE = 3  # Each turn.\n# How large\n# it is.\nSIZE = (LIMIT\n        + SPEED)\n"}
        # These hold what the search shows, so the fixture must not stay in them.
        for kept in (mod_code._functions, mod_code._callers, mod_code._rules, mod_code._constants, mod_code._readers, mod_code._early_readers):
            self.addCleanup(lambda kept=kept, old=kept.copy(): (kept.clear(), kept.extend(old) if isinstance(old, list) else kept.update(old)))
        self.enterContext(mock.patch.object(mod_loader, "game_files", return_value=[("game.a", "game/a.py"), ("game.b", "game/b.py")]))
        self.enterContext(mock.patch.object(mod_loader, "module_file", lambda module: module.replace(".", "/") + ".py"))
        self.enterContext(mock.patch.object(mod_loader, "read_source", files.get))
        self.enterContext(mock.patch.object(mod_changes, "RULES", {}))
        list(mod_code.function_steps())
        items = {item.name: item for item in mod_code.all_constants()}
        self.assertEqual({name: item.description for name, item in items.items()},
                         {"FAST": "", "SPEED": "", "LIMIT": "", "RATE": "Each turn.", "SIZE": "How large it is."})
        self.assertEqual({name: mod_code.readers(item) for name, item in items.items()},
                         {"FAST": ["game.a.f"], "SPEED": [], "LIMIT": [], "RATE": ["game.a.f"], "SIZE": ["game.a.f"]})
        early = {name: [part for part in ("game/a.py", "game/b.py") if part in mod_code._early_readers_note(item)] for name, item in items.items()}
        self.assertEqual(early, {"FAST": [], "SPEED": ["game/a.py", "game/b.py"], "LIMIT": ["game/a.py", "game/b.py"], "RATE": [], "SIZE": ["game/a.py"]})
        source, caret = mod_code.add_constant("", items["SIZE"], "change", (0, 0))
        self.assertEqual(source[caret:], "(b.LIMIT\n        + b.SPEED)\n")

    def test_a_replacement_works_like_the_original(self):
        item = next(item for item in mod_code.useful_functions() if item.name == "get_military_strength")
        code = mod_code.snippet(item, "replace")
        names = {}
        with mock.patch.dict(modding._patches, {item.target: []}), \
                mock.patch.dict(modding.mod_ids, {f"{modding.MOD_PACKAGE}.probe": "probe"}):
            names.update(__name__=f"{modding.MOD_PACKAGE}.probe.main", replace=modding.replace)
            exec(compile(code, "probe", "exec"), names)
        from data.queries import strength
        game = {"1": {"units": [{"owner": "A", "health": 5, "attack": 3, "defense": 2, "type": "Unknown"}]}}
        self.assertEqual(names["replace_get_military_strength"]("A", game), strength.get_military_strength("A", game))

    def test_functions_that_need_their_class_or_file_cannot_be_replaced(self):
        source = ("import os\n\nclass A:\n    def plain(self, size=os.sep):\n        text = '''a\n  b'''\n        return os.path, text\n"
                  "    def parent(self): return super().parent()\n    def secret(self): return self.__x\n\ndef change():\n    global os\n")
        items = {name: mod_code.CodeItem(f"game.{name}", name, "", "game") for name in ("A.plain", "A.parent", "A.secret", "change")}
        with mock.patch.object(mod_loader, "module_file", return_value="game.py"), \
                mock.patch.object(mod_loader, "read_source", return_value=source):
            self.assertEqual({name: mod_code.can_replace(item) for name, item in items.items()},
                             {"A.plain": True, "A.parent": False, "A.secret": False, "change": False})
            code = mod_code.snippet(items["A.plain"], "replace")
            before = mod_code.snippet(items["A.plain"], "before")
        self.assertIn("a\n  b", next(node.value for node in ast.walk(ast.parse(code))
                                     if isinstance(node, ast.Constant) and "a" in str(node.value) and "\n" in str(node.value)))
        self.assertEqual(code.count("from game import os"), 2)
        self.assertIn("size=None", before)

    def test_an_import_of_a_missing_mod_file_is_a_mistake(self):
        files = ["main.py", "economy.py", "more/names.py", "pack/__init__.py"]
        for name, source, line in (
                ("main.py", "from . import economy, more, pack\nfrom .economy import any_name\nfrom .more import names\nfrom .pack import any_name\n", None),
                ("main.py", "A = 1\nfrom . import war\n", 2), ("main.py", "from .war import a\n", 1), ("main.py", "from .more import war\n", 1),
                ("more/names.py", "from .. import economy\nfrom ..economy import a\nfrom . import names\n", None),
                ("more/names.py", "from . import economy\n", 1), ("main.py", "from modding import on\nimport os\n", None)):
            with self.subTest(name=name, source=source):
                problem = mod_code.import_problem(source, name, files)
                self.assertEqual(problem and problem[0], line)

    def move_imports(self, source, name, moves, files):
        place = lambda file: moves.get(file, file)
        modules = {mod_code._module_parts(file): mod_code._module_parts(place(file)) for file in files}
        return mod_code._move_imports(source, name, place(name), modules)

    def test_a_renamed_file_keeps_every_import_working(self):
        files = ["main.py", "economy.py", "war.py", "more", "more/names.py"]
        for name, source, expected in (
                ("main.py", "from . import war, economy  # note\n", "from . import war, trade  # note\n"),
                ("main.py", "from . import (\n    economy,\n    war)\n", "from . import (\n    trade,\n    war)\n"),
                # Code that uses the old name, or has the new name for something else, continues to work.
                ("main.py", "from . import economy\neconomy.tax()\n", "from . import trade as economy\neconomy.tax()\n"),
                ("main.py", "from . import economy\ndef trade(): pass\n", "from . import trade as economy\ndef trade(): pass\n"),
                ("main.py", "from . import economy as e\n", "from . import trade as e\n"),
                ("main.py", "x = 'é'; from .economy import economy\n", "x = 'é'; from .trade import economy\n"),
                ("more/names.py", "from .. import economy\nfrom ..economy import a\n", "from .. import trade\nfrom ..trade import a\n"),
                # These are other files.
                ("more/names.py", "from . import economy\n", None), ("main.py", "from .more import economy\nimport economy\n", None),
                ("main.py", "from . import economy\ndef (\n", None)):
            with self.subTest(source=source):
                self.assertEqual(self.move_imports(source, name, {"economy.py": "trade.py"}, files), expected or source)

    def test_a_moved_file_keeps_every_import_working(self):
        files = ["main.py", "economy.py", "war.py", "more", "more/names.py", "pack", "pack/__init__.py"]
        into, folder = {"economy.py": "more/economy.py"}, {"more": "pack/more", "more/names.py": "pack/more/names.py"}
        for moves, name, source, expected in (
                (into, "main.py", "from . import economy, war\n", "from .more import economy\nfrom . import war\n"),
                (into, "main.py", "if True: from . import economy, war as w\n", "if True: from .more import economy; from . import war as w\n"),
                (into, "main.py", "try:\n    from . import (war,\n        economy)  # note\nfinally: pass\n",
                 "try:\n    from . import war\n    from .more import economy  # note\nfinally: pass\n"),
                (into, "main.py", "from .economy import (a,\n    b)\n", "from .more.economy import (a,\n    b)\n"),
                (into, "more/names.py", "from ..economy import a\n", "from .economy import a\n"),
                # The moved file finds the others from its new place.
                (into, "economy.py", "from . import war, pack\nfrom .more.names import a\nfrom .pack import b\n",
                 "from .. import war, pack\nfrom .names import a\nfrom ..pack import b\n"),
                (folder, "main.py", "from .more import names\nfrom . import more, pack\n", "from .pack.more import names\nfrom .pack import more\nfrom . import pack\n"),
                (folder, "more/names.py", "from .. import war\nfrom . import names\n", "from ... import war\nfrom . import names\n")):
            with self.subTest(source=source):
                result = self.move_imports(source, name, moves, files)
                self.assertEqual(result, expected)
                self.assertIsNone(mod_code.import_problem(result, moves.get(name, name), [moves.get(file, file) for file in files if file.endswith(".py")]))

    def test_new_code_keeps_the_names_that_the_file_has(self):
        item = mod_code.events()[0]
        source = '"""A mod."""\nfrom __future__ import annotations\nimport os\n'
        for count in (1, 2):
            source, _caret = mod_code.add_snippet(source, item, "on")
            tree = ast.parse(source)
            self.assertEqual(len([node for node in tree.body if isinstance(node, ast.FunctionDef)]), count)
        self.assertEqual(len({node.name for node in tree.body if isinstance(node, ast.FunctionDef)}), 2)
        self.assertEqual(source.count("from modding import on"), 1)
        self.assertEqual(ast.get_docstring(tree), "A mod.")
        source, _caret = mod_code.add_snippet(source, mod_code.useful_functions()[0], "wrap")
        self.assertIn("from modding import on, wrap\n", source)
        self.assertIsNone(mod_loader.code_problem(source))


class FunctionBrowserTests(unittest.TestCase):
    def setUp(self):
        self.controller, self.surface = app_harness.boot()
        use_temp_mods(self)
        read_functions()
        self.picked = []
        self.screen = FunctionBrowser(self.controller.states["MODS"], lambda *picked: self.picked.append(picked))

    def press(self, label):
        next(el for el in self.screen.elements if label in getattr(el, "text", "") and hasattr(el, "callback")).callback()

    def test_every_listed_item_opens_and_draws(self):
        for item in list(self.screen._items):
            with self.subTest(item=item.target):
                self.screen.select(item)
                self.screen.draw(self.surface)
                self.assertTrue(self.screen.code.text)

    def test_show_all_adds_every_function_and_the_search_filters_them(self):
        short = len(self.screen._items)
        self.press("Show All")
        self.assertEqual(len(self.screen._items), len(modding.EVENTS) + len(mod_code.all_functions()))
        self.assertGreater(len(self.screen._items), short)
        item = mod_code.useful_functions()[-1]
        self.screen.search.set_text(item.target)
        self.screen._list_items()
        self.assertEqual(self.screen._items[0].target, item.target)
        self.screen.search.set_text("no function has this name")
        self.screen._list_items()
        self.screen.draw(self.surface)
        self.assertIsNone(self.screen.item)

    def test_the_constant_search_lists_the_rules_and_then_every_constant(self):
        self.screen = FunctionBrowser(self.controller.states["MODS"], lambda *picked: self.picked.append(picked), constants=True)
        self.assertEqual(self.screen._items, mod_code.useful_constants())
        for item in list(self.screen._items):
            with self.subTest(item=item.target):
                self.screen.select(item)
                self.screen.draw(self.surface)
                self.assertTrue(self.screen.code.text)
        # The label of a rule finds it.
        rule = mod_code.useful_constants()[-1]
        self.screen.search.set_text(mod_changes.RULES[rule.target.removeprefix(f"{mod_code.CONSTANTS_MODULE}.")].label)
        self.screen._list_items()
        self.assertIn(rule, self.screen._items)
        self.screen.search.set_text("")
        self.press("Show All")
        self.assertEqual(self.screen._items, mod_code.all_constants())
        self.screen.select(rule)
        self.press("Insert")
        self.assertEqual(self.picked, [(rule, "insert")])
        self.assertTrue(self.screen.done)

    def test_a_change_goes_to_the_editor_and_closes_the_search(self):
        item = mod_code.useful_functions()[0]
        self.screen.select(item)
        self.press("Wrap")
        self.assertEqual(self.picked, [(item, "wrap")])
        self.assertTrue(self.screen.done)


class CodeFieldTests(unittest.TestCase):
    def setUp(self):
        _controller, self.surface = app_harness.boot()

    def field(self, text="", caret=None, **options):
        field = CodeField(0, 0, 400, 200, text, **options)
        field.active = True
        field._place_caret(len(text) if caret is None else caret)
        return field

    def type(self, field, *events):
        for event in events:
            field.handle_event(key(*event) if isinstance(event, tuple) else key(pygame.key.key_code(event), event))
        return field.text

    def test_enter_and_tab_follow_the_indentation(self):
        enter, tab, back = (pygame.K_RETURN, "\r"), (pygame.K_TAB, "\t"), (pygame.K_BACKSPACE, "\b")
        self.assertEqual(self.type(self.field("def f():"), enter, "a", enter, "b"), "def f():\n    a\n    b")
        self.assertEqual(self.type(self.field("ab"), tab), "ab  ")
        self.assertEqual(self.type(self.field("x = 1\n        "), back), "x = 1\n    ")
        self.assertEqual(self.type(self.field("\tif x:"), enter), "\tif x:\n\t\t")
        self.assertEqual(self.type(self.field("    x"), (pygame.K_TAB, "\t", pygame.KMOD_SHIFT)), "x")

    def test_tab_moves_every_selected_line(self):
        field = self.field("a\n\nb\nc")
        field._place_caret(0)
        field._place_caret(4, extend=True)
        self.assertEqual(self.type(field, (pygame.K_TAB, "\t")), "    a\n\n    b\nc")
        self.assertEqual(self.type(field, (pygame.K_TAB, "\t", pygame.KMOD_SHIFT)), "a\n\nb\nc")

    def test_undo_and_redo_follow_words(self):
        undo, redo = (pygame.K_z, "", pygame.KMOD_CTRL), (pygame.K_y, "", pygame.KMOD_CTRL)
        changes = []
        field = self.field(on_change=changes.append)
        self.type(field, "a", "b", (pygame.K_SPACE, " "), "c", "d")
        self.assertEqual([self.type(field, undo) for _step in range(4)], ["ab ", "ab", "", ""])
        self.assertEqual([self.type(field, redo) for _step in range(4)], ["ab", "ab ", "ab cd", "ab cd"])
        self.assertEqual(changes[-1], "ab cd")
        self.type(field, undo, "x")
        self.assertEqual(self.type(field, redo), "ab x")

    def test_paste_keeps_lines_and_alt_gr_types_brackets(self):
        field = self.field()
        with mock.patch.object(ui_elements, "_clipboard_text", return_value="if a:\r\n\tb\n"):
            self.type(field, (pygame.K_v, "", pygame.KMOD_CTRL))
        self.assertEqual(field.text, "if a:\n\tb\n")
        self.assertEqual(self.type(self.field(), (pygame.K_8, "[", pygame.KMOD_LCTRL | pygame.KMOD_RALT)), "[")

    def test_a_read_only_field_only_copies(self):
        field = self.field("abc", read_only=True)
        self.type(field, "x", (pygame.K_RETURN, "\r"), (pygame.K_BACKSPACE, "\b"), (pygame.K_v, "", pygame.KMOD_CTRL))
        self.assertEqual(field.text, "abc")
        with mock.patch.object(ui_elements, "_copy_to_clipboard", return_value=True) as copy:
            self.type(field, (pygame.K_a, "", pygame.KMOD_CTRL), (pygame.K_c, "", pygame.KMOD_CTRL))
        copy.assert_called_once_with("abc")

    def test_each_row_draws_all_of_its_text(self):
        text = 'def f(a):\n\t"""Text\n  more""" # note\n\treturn f"{a}" + \'b\' * 12\n' + "x = " + " + ".join(["long"] * 60) + "\n'open"
        field = self.field(text)
        field.error_line = 2
        field.draw(self.surface)
        _font, _view, _height, lines = field._wrapped_layout()
        for start, end in lines:
            parts = list(field._color_runs(start, end, "plain"))
            self.assertEqual("".join(text[first:last] for first, last, _color in parts), text[start:end])
        # Each line is one row, so that the row has the number of the line.
        self.assertEqual([text[start:end] for start, end in lines], text.split("\n"))

    def test_long_lines_scroll_sideways_to_the_caret(self):
        text = "short\n" + "\tlong word " * 40 + "\nend"
        field, side = self.field(text, 0), lambda: field._side_scroll.value
        field.draw(self.surface)
        self.assertLess(field._side_scroll.limit, 0)
        self.assertEqual(side(), 0)
        self.type(field, "down", "end")
        field.draw(self.surface)
        self.assertEqual(side(), field._side_scroll.limit)

        # A click finds the letter under the mouse although the text moved.
        _font, view, line_height, lines = field._wrapped_layout()
        point = view.right - 60, view.y + line_height * 3 // 2
        field.handle_event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=point))
        field.handle_event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=point))
        x = field._text_left(view) + field._text_font().size(text[lines[1][0]:field._caret])[0]
        self.assertLess(abs(x - point[0]), 40)
        self.type(field, "home")
        field.draw(self.surface)
        self.assertEqual(side(), 0)

        # The scrollbar and the wheel move the text, and the caret stays.
        track, caret = field._side_scroll.track, field._caret
        for kind, pos in ((pygame.MOUSEBUTTONDOWN, track.midleft), (pygame.MOUSEMOTION, track.midright), (pygame.MOUSEBUTTONUP, track.midright)):
            field.handle_event(pygame.event.Event(kind, button=1, pos=pos, rel=(1, 0), buttons=(1, 0, 0)))
        field.draw(self.surface)
        self.assertEqual((side(), field._caret), (field._side_scroll.limit, caret))
        with mock.patch.object(pygame.key, "get_mods", return_value=pygame.KMOD_SHIFT):
            field.handle_event(pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=1, pos=view.center))
        self.assertGreater(side(), field._side_scroll.limit)
        field.set_text("short")
        field.draw(self.surface)
        self.assertEqual((side(), field._side_scroll.track), (0, None))

    def test_the_search_goes_through_every_match(self):
        text = "Tax = 1\n" + "\n" * 60 + "x" * 200 + "tax.tax(TAX)"
        field = self.field(text, 0)
        self.assertEqual((field.matches, field.match_number), ([], None))
        field.set_query("tax")
        self.assertEqual([text[start:end] for start, end in field.matches], ["Tax", "tax", "tax", "TAX"])
        self.assertIsNone(field.match_number)
        numbers = []
        for step in (0, 0, 1, 1, 1, 1, -1, -1):
            field.go_to_match(step)
            field.draw(self.surface)
            numbers.append(field.match_number)
            # The whole match shows.
            _font, view, line_height, lines = field._wrapped_layout()
            start, end = field.matches[field.match_number - 1]
            row = field._wrapped_row(lines)
            x = [field._text_left(view) + field._text_font().size(text[lines[row][0]:index])[0] for index in (start, end)]
            self.assertTrue(view.x <= x[0] < x[1] <= view.right)
            self.assertTrue(view.y <= view.y + row * line_height + field._text_scroll.value <= view.bottom - line_height)
        self.assertEqual(numbers, [1, 1, 2, 3, 4, 1, 4, 3])
        # Special letters of patterns are only text.
        field.set_query("tax.tax(")
        self.assertEqual(len(field.matches), 1)
        field.set_query("none")
        field.go_to_match(1)
        self.assertEqual(field.selected_text, "tax")


if __name__ == "__main__":
    unittest.main()
