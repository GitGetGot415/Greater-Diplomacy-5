"""The Mod Maker's text, image, sound, and code pages must match the files of the mod."""

import os
import tempfile
import unittest
from unittest import mock

import pygame

from tests import app_harness
from tests.temp_mods import turn_on, use_temp_mods, write_mod_file

import mod_loader
from data import mod_changes, mod_code, queries
from data.io import mod_assets
from screens.editors import mod_maker, mod_maker_list
from ui import dialogs, mobile_keyboard, sound_effects
from ui.dialogs import pickers
from ui.dialogs.file_browser_screen import FileBrowserScreen
from ui.navigation import modal_stack, touch_input


class PageCase(unittest.TestCase):
    def setUp(self):
        self.controller, self.surface = app_harness.boot()
        use_temp_mods(self)
        self.mod_id = mod_loader.create_mod("My Mod")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def open(self, category, item=None):
        screen = mod_maker.ModMakerScreen()
        screen.open(self.mod_id, category=category, item=item)
        return screen


class TextPageTests(PageCase):
    def test_lines_change_the_game_and_undoing_them_removes_the_change(self):
        screen = self.open("text")
        name, original = next((name, entry) for name, entry in screen.page.library.items()
                              if not name.startswith("_") and not mod_changes.text_placeholders(entry))
        screen.select_item(name)
        first = screen.page.groups()[0][1][0]
        screen.page.set_line(0, 0, "A new line.")
        screen.page.add_line(0)
        count = len(screen.page.groups()[0][1])
        screen.page.set_line(0, count - 1, "Another line.")
        turn_on(self.mod_id)
        self.assertTrue(screen.save())
        groups = mod_changes.text_groups(queries.get_ai_responses()[name])
        self.assertEqual((groups[0][1][0], groups[0][1][-1]), ("A new line.", "Another line."))
        screen.page.remove_line(0, count - 1)
        screen.page.set_line(0, 0, first)
        self.assertEqual(screen.data, {})
        self.assertEqual(screen.page.library[name], original)

    def test_a_hand_made_entry_with_a_wrong_shape_opens(self):
        name = next(name for name in queries.read_shipped_json("ai_responses") if not name.startswith("_"))
        write_mod_file(self.mod_id, "data/text.json", {name: 5})
        screen = self.open("text", name)
        screen.draw(self.surface)
        self.assertTrue(screen.is_changed(name, screen.category))


class AssetPageTests(PageCase):
    def image(self, size, color="red"):
        path = os.path.join(self.folder, "picked.png")
        surface = pygame.Surface(size)
        surface.fill(color)
        pygame.image.save(surface, path)
        return path

    def pick(self, screen, path):
        with mock.patch.object(pickers, "open_file_browser", lambda *args, **options: options["on_result"](path)):
            screen.page.choose()

    def test_a_replaced_image_loads_in_the_game_and_reset_removes_it(self):
        screen = self.open("art")
        name, game_file = next(iter(screen.page.assets.items()))
        screen.select_item(name)
        size = pygame.image.load(game_file).get_size()
        picked = self.image((size[0] + 3, size[1] + 1))
        for answer, wanted in ((None, None), (False, (size[0] + 3, size[1] + 1)), (True, size)):
            with mock.patch.object(dialogs, "ask_yes_no", lambda *args, **options: args[2](answer)):
                self.pick(screen, picked)
            self.assertEqual(screen.has_unsaved_changes(), wanted is not None)
            if wanted:
                self.assertEqual(screen.files[name].get_size(), wanted)
        screen.draw(self.surface)
        self.assertIsNone(mod_assets.replacement(game_file))
        turn_on(self.mod_id)
        self.assertTrue(screen.save())
        self.assertFalse(screen.has_unsaved_changes())
        image = mod_assets.load_image(game_file)
        self.assertEqual((image.get_size(), image.get_at((0, 0))[:3]), (size, (255, 0, 0)))

        reopened = self.open("art", name)
        reopened.page.reset()
        self.assertTrue(os.path.exists(mod_loader.asset_path(self.mod_id, name)))
        self.assertTrue(reopened.save())
        self.assertFalse(os.path.exists(mod_loader.asset_path(self.mod_id, name)))
        self.assertIsNone(mod_assets.replacement(game_file))

    def test_a_replaced_sound_can_have_another_extension(self):
        screen = self.open("sounds")
        name, game_file = next((name, path) for name, path in screen.page.assets.items() if name.endswith(".wav"))
        screen.select_item(name)
        stem = os.path.splitext(name)[0]
        with mock.patch.object(sound_effects, "open_sound_file"):
            for extension in (".ogg", ".mp3"):
                path = os.path.join(self.folder, "picked" + extension)
                with open(path, "wb") as f:
                    f.write(extension.encode())
                self.pick(screen, path)
                self.assertTrue(screen.save())
        self.assertEqual(list(mod_loader.read_mod(screen.mod.path).assets), [stem + ".mp3"])
        turn_on(self.mod_id)
        self.assertTrue(screen.save())
        self.assertEqual(mod_assets.replacement(game_file), mod_loader.asset_path(self.mod_id, stem + ".mp3"))

    def test_a_file_that_cannot_load_is_refused(self):
        path = os.path.join(self.folder, "picked.png")
        with open(path, "wb") as f:
            f.write(b"not an image")
        for category in ("art", "sounds"):
            screen = self.open(category)
            with self.subTest(category=category), mock.patch.object(dialogs, "show_error") as show_error:
                screen.page.use_file(path)
                show_error.assert_called_once()
                self.assertFalse(screen.has_unsaved_changes())

    def test_files_from_outside_the_mod_maker_stay(self):
        write_mod_file(self.mod_id, "assets/images/By Hand.png", "x")
        screen = self.open("art")
        write_mod_file(self.mod_id, "assets/images/Later.png", "x")
        self.assertTrue(screen.save())
        self.assertEqual(set(mod_loader.read_mod(screen.mod.path).assets), {"images/By Hand.png", "images/Later.png"})


class CodePageTests(PageCase):
    def shown(self, screen):
        return screen.page.field.text

    @staticmethod
    def change_file(path, text, time):
        """Change a file as another program does. The time makes sure that the change is visible."""
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        os.utime(path, (time, time))

    @staticmethod
    def read(path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_a_mod_without_code_shows_no_files_and_takes_a_new_one(self):
        screen = self.open("code")
        screen.draw(self.surface)
        self.assertEqual((screen.items(), screen.item, screen.page.problem()), ([], None, None))
        with self.answer("main"):
            next(el for el in screen.elements if getattr(el, "text", None) == "New File").callback()
        screen.draw(self.surface)
        self.assertEqual([label for label, _path in screen.items()], ["main.py"])
        self.assertEqual(self.shown(screen), mod_loader.STARTER_CODE)
        self.assertTrue(screen.save())
        self.assertIsNone(mod_loader.read_mod(screen.mod.path).error)

    def test_a_new_file_can_come_from_a_template(self):
        screen = self.make_files("main.py", "more/notes.txt")
        def pick(template):
            next(el for el in screen.elements if getattr(el, "text", None) == "New File").callback()
            popup = modal_stack.active()
            popup.screen.draw(self.surface)
            buttons = {el.text: el for el in popup.screen.elements if getattr(el, "text", None) in mod_code.STARTER_FILES}
            disabled = [name for name, button in buttons.items() if button.disabled]
            buttons[template].callback()
            popup.update()
            self.assertIsNone(modal_stack.active())
            return disabled

        self.assertEqual(pick("main.js"), ["main.py"])
        self.assertEqual((screen.code.name(screen.item), self.shown(screen)), ("main.js", mod_loader.STARTER_SCRIPT))
        # A folder can have its own copy, and main.py imports it.
        screen.select_item(screen.code.path("more/notes.txt"))
        self.assertEqual(pick("main.py"), [])
        self.assertEqual((screen.code.name(screen.item), self.shown(screen)), ("more/main.py", mod_loader.STARTER_CODE))
        self.assertEqual(screen.code.texts[screen.code.path("main.py")], "from .more import main\n")

    def press_delete(self, screen, *answers):
        """Press Delete Code and give one answer to each popup."""
        # The player's own setting can turn popups off.
        self.enterContext(mock.patch("data.constants.DISABLE_POPUP_CONFIRMATIONS", False))
        remaining = list(answers)
        next(el for el in screen.elements if getattr(el, "text", None) == "Delete Code").callback()
        while remaining:
            popup = modal_stack.active()
            popup.screen.answer(remaining.pop(0))
            popup.update()
        self.assertIsNone(modal_stack.active())

    def test_delete_code_asks_twice_and_keeps_the_rest_of_the_mod(self):
        write_mod_file(self.mod_id, "code/main.py", "MINE = 1\n")
        write_mod_file(self.mod_id, "code/more/helpers.py", "MINE = 2\n")
        write_mod_file(self.mod_id, "assets/images/By Hand.png", "x")
        screen = self.open("code")
        screen.manifest["author"] = "Not Saved"
        code = os.path.join(screen.mod.path, mod_loader.CODE_DIR)

        for answers in ((False,), (True, False)):
            with self.subTest(answers=answers):
                self.press_delete(screen, *answers)
                self.assertEqual(len(screen.items()), 2)
                self.assertTrue(os.path.isfile(os.path.join(code, "main.py")))

        self.press_delete(screen, True, True)
        screen.draw(self.surface)
        self.assertFalse(os.path.exists(code))
        self.assertEqual(screen.items(), [])
        self.assertEqual(screen.manifest["author"], "Not Saved")
        labels = [getattr(el, "text", None) for el in screen.elements]
        self.assertIn("New File", labels)
        self.assertNotIn("Delete Code", labels)
        mod = mod_loader.read_mod(screen.mod.path)
        self.assertEqual((mod.error, mod.has_code, list(mod.assets)), (None, False, ["images/By Hand.png"]))

    def test_a_failed_delete_shows_an_error_and_keeps_the_files_that_remain(self):
        write_mod_file(self.mod_id, "code/main.py", "MINE = 1\n")
        screen = self.open("code")
        with mock.patch.object(mod_loader.shutil, "rmtree", side_effect=PermissionError("in use")), \
                mock.patch.object(dialogs, "show_error") as show_error:
            self.press_delete(screen, True, True)
        show_error.assert_called_once()
        self.assertEqual([label for label, _path in screen.items()], ["main.py"])

    def test_the_editor_follows_other_programs_until_the_player_types(self):
        write_mod_file(self.mod_id, "code/main.py", "OLD = 1\n")
        write_mod_file(self.mod_id, "code/more/helpers.py", "\tDEEP = 1\n")
        screen = self.open("code")
        self.assertEqual([label for label, _path in screen.items()], ["more/helpers.py", "main.py"])
        self.change_file(screen.item, "NEW = 1\n", 1)
        screen.refresh_ui()
        self.assertEqual(self.shown(screen), "NEW = 1\n")
        self.assertFalse(screen.has_unsaved_changes())

        screen.page.field.apply_edit("MINE = 1\n", 0)
        self.change_file(screen.item, "OTHER = 1\n", 2)
        screen.refresh_ui()
        self.assertEqual(self.shown(screen), "MINE = 1\n")

        screen.select_item(screen.items()[0][1])
        self.assertEqual(self.shown(screen), "\tDEEP = 1\n")
        os.remove(screen.item)
        screen.refresh_ui()
        screen.draw(self.surface)
        self.assertIsNone(screen.page.field)

    def test_save_writes_only_the_files_that_the_player_changed(self):
        write_mod_file(self.mod_id, "code/main.py", "A = 1\n")
        write_mod_file(self.mod_id, "code/helpers.py", "B = 1\n")
        screen = self.open("code")
        helpers, main = (path for _label, path in screen.items())
        times = {path: os.path.getmtime(path) for path in (main, helpers)}
        screen.select_item(main)
        screen.page.field.apply_edit("A = 'é'\n", 0)
        self.assertTrue(screen.has_unsaved_changes())
        self.assertTrue(screen.is_unsaved(main, screen.category))
        self.assertTrue(screen.save())
        self.assertFalse(screen.has_unsaved_changes())
        self.assertEqual(self.read(main), "A = 'é'\n")
        self.assertEqual(os.path.getmtime(helpers), times[helpers])

    def test_the_player_chooses_when_two_programs_changed_a_file(self):
        for answer, expected in ((None, "OTHER = 1\n"), (True, "MINE = 1\n"), (False, "OTHER = 1\n")):
            with self.subTest(answer=answer):
                write_mod_file(self.mod_id, "code/main.py", "OLD = 1\n")
                screen = self.open("code")
                screen.page.field.apply_edit("MINE = 1\n", 0)
                self.change_file(screen.item, "OTHER = 1\n", 1)
                with mock.patch.object(dialogs, "ask_yes_no", side_effect=lambda _title, _text, done, **_options: done(answer)) as ask:
                    self.assertFalse(screen.save())
                ask.assert_called_once()
                self.assertEqual(self.read(screen.item), expected)
                self.assertEqual(screen.has_unsaved_changes(), answer is None)
                self.assertEqual(self.shown(screen), "MINE = 1\n" if answer is None else expected)

    def test_a_mistake_shows_its_line_and_the_mod_stays_editable(self):
        screen = self.make_files("main.py")
        screen.page.update()
        self.assertIsNone(screen.page.field.error_line)
        with mock.patch.object(screen.page, "CHECK_DELAY_MS", 0):
            for code, line in (("A = 1\nif A\n", 2), ('from modding import on\n\n@on("no_event")\ndef f(): pass\n', 3),
                               ('from modding import after\n@after("data.no_function")\ndef f(): pass\n', 2)):
                with self.subTest(code=code):
                    screen.page.field.apply_edit(code, 0)
                    screen.page.update()
                    screen.draw(self.surface)
                    self.assertEqual(screen.page.field.error_line, line)
        self.assertTrue(screen.save())
        info = mod_loader.describe_mod(self.mod_id)
        self.assertEqual((info["valid"], info["editable"]), (False, True))
        self.assertEqual(self.shown(self.open("code")), code)

    def test_escape_leaves_the_field_before_it_closes_the_mod_maker(self):
        screen = self.make_files("main.py")
        screen.page.field.active = True
        escape = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0, unicode="")
        screen.handle_back_key()
        screen.handle_events([escape])
        self.assertEqual((screen.page.field.active, screen.done), (False, False))
        screen.handle_back_key()
        self.assertTrue(screen.done)

    def test_a_new_file_is_imported_and_saved_with_the_mod(self):
        screen = self.open("code")
        screen.page.new_file("main")
        main = screen.item
        with mock.patch.object(dialogs, "ask_string", side_effect=lambda _title, _text, done, **_options: done("economy")):
            next(el for el in screen.elements if getattr(el, "text", None) == "New File").callback()
        path = screen.item
        self.assertEqual([label for label, _path in screen.items()], ["economy.py", "main.py"])
        self.assertFalse(os.path.exists(path))
        self.assertTrue(screen.has_unsaved_changes())
        self.assertTrue(screen.save())
        self.assertIn("from . import economy\n", self.read(main))
        self.assertEqual(self.read(path), mod_code.NEW_FILE_CODE)
        self.assertIsNone(mod_loader.read_mod(screen.mod.path).error)
        self.assertFalse(screen.has_unsaved_changes())

    def test_names_that_cannot_work_make_no_file(self):
        write_mod_file(self.mod_id, "code/main.py", "from modding import on\n")
        write_mod_file(self.mod_id, "code/more/names.py", "A = 1\n")
        screen = self.open("code")
        for name in ("main", "MAIN", "main.py", "MORE.", ".hidden", "con"):
            with self.subTest(name=name), mock.patch.object(dialogs, "show_error") as show_error:
                screen.page.new_file(name)
                show_error.assert_called_once()
        self.assertEqual(len(screen.items()), 2)
        self.assertFalse(screen.has_unsaved_changes())

    def click(self, screen, position, button=1):
        # A row of a list takes a click only while the mouse is over the list.
        with mock.patch.object(pygame.mouse, "get_pos", return_value=position):
            for kind in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                screen.handle_events([pygame.event.Event(kind, button=button, pos=position)])

    def key(self, screen, key, text="", mod=0):
        screen.handle_events([pygame.event.Event(pygame.KEYDOWN, key=key, mod=mod, unicode=text)])

    def click_cross(self, screen, path):
        self.click(screen, screen.item_rows[path].cross_rect.center)

    def rename(self, screen, path, name):
        """Type a new name in the row of a file or a folder. A letter that a name cannot have is not typed."""
        screen.page.start_rename(path)
        self.key(screen, pygame.K_a, mod=pygame.KMOD_CTRL)
        for char in name:
            self.key(screen, pygame.K_UNKNOWN, char)
        self.key(screen, pygame.K_RETURN)

    def test_a_click_on_the_name_of_the_open_file_edits_it(self):
        screen = self.make_files("main.py", "war.py")
        main, war = (screen.code.path(name) for name in ("main.py", "war.py"))
        now = 0
        with mock.patch.object(pygame.time, "get_ticks", side_effect=lambda: now):
            def click_name(path, wait):
                nonlocal now
                now += wait
                self.click(screen, screen.item_rows[path].name_rect.center)
                screen.draw(self.surface)
            slow, fast = FileBrowserScreen.DOUBLE_CLICK_MS + 1, 1
            # The first click opens the file, and a double click keeps its tab.
            click_name(war, slow)
            self.assertEqual((screen.item, screen.active_tab.is_preview, screen.name_edit.is_active), (war, True, False))
            click_name(war, fast)
            self.assertEqual((screen.active_tab.is_preview, screen.name_edit.is_active), (False, False))
            click_name(war, slow)
        self.assertTrue(screen.name_edit.is_active)
        # The part before the extension is selected, so typing replaces it. The code stays the same.
        for char in "sea":
            self.key(screen, pygame.K_UNKNOWN, char)
        self.assertEqual(self.labels(screen), ["main.py", "war.py"])
        self.key(screen, pygame.K_RETURN)
        self.assertFalse(screen.name_edit.is_active)
        self.assertEqual((self.labels(screen), screen.item), (["main.py", "sea.py"], screen.code.path("sea.py")))
        self.assertEqual(self.shown(screen), "")
        self.assertEqual(self.code_files(), {"main.py": "", "war.py": ""})
        self.assertIn(main, screen.item_rows)

    def test_how_the_player_leaves_a_name(self):
        for leave, name in (("escape", "war.py"), ("back", "war.py"), ("click", "sea.py"), ("phone keyboard", "sea.py"), ("save", "sea.py")):
            with self.subTest(leave=leave):
                write_mod_file(self.mod_id, "code/war.py", "")
                screen = self.make_files("main.py", "war.py")
                screen.page.start_rename(screen.code.path("war.py"))
                for char in "sea":
                    self.key(screen, pygame.K_UNKNOWN, char)
                if leave == "escape":
                    self.key(screen, pygame.K_ESCAPE)
                elif leave == "back":
                    screen.handle_back_key()
                elif leave == "click":
                    self.click(screen, screen.editor_rect.center)
                elif leave == "phone keyboard":
                    screen.handle_events([pygame.event.Event(mobile_keyboard.KEYBOARD_DISMISSED)])
                else:
                    self.key(screen, pygame.K_s, mod=pygame.KMOD_CTRL)
                    self.assertEqual(set(self.code_files()), {"main.py", "sea.py"})
                self.assertEqual((self.labels(screen), screen.name_edit.is_active, screen.done), (sorted(("main.py", name)), False, False))

    def test_a_click_that_ends_a_name_cannot_reach_a_row_that_moved(self):
        screen = self.make_files("a.py", "b.py", "c.py")
        screen.page.start_rename(screen.code.path("a.py"))
        self.key(screen, pygame.K_UNKNOWN, "z")
        with mock.patch.object(dialogs, "ask_yes_no") as ask_yes_no:
            self.click_cross(screen, screen.code.path("b.py"))
            ask_yes_no.assert_not_called()
            self.assertIn("z.py", self.labels(screen))
            # An unchanged name moves no row.
            screen.page.start_rename(screen.code.path("z.py"))
            self.click_cross(screen, screen.code.path("b.py"))
            ask_yes_no.assert_called_once()

    def test_a_wrong_name_stays_open_for_a_correction(self):
        screen = self.make_files("main.py", "war.py")
        with mock.patch.object(dialogs, "show_error") as show_error:
            self.rename(screen, screen.code.path("war.py"), "main")
            show_error.assert_called_once()
        self.assertTrue(screen.name_edit.is_active)
        self.key(screen, pygame.K_UNKNOWN, "2")
        self.key(screen, pygame.K_RETURN)
        self.assertEqual(self.labels(screen), ["main.py", "main2.py"])
        # An empty name keeps the old one.
        self.rename(screen, screen.code.path("main2.py"), "")
        self.assertEqual((self.labels(screen), screen.name_edit.is_active), (["main.py", "main2.py"], False))

    def test_only_the_left_button_deletes_and_only_on_the_cross(self):
        screen = self.make_files("main.py", "war.py")
        war = screen.code.path("war.py")
        cross, name = screen.item_rows[war].cross_rect.center, screen.item_rows[war].name_rect.center
        with mock.patch.object(dialogs, "ask_yes_no") as ask_yes_no:
            for button in (2, 3):
                for position in (cross, name):
                    self.click(screen, position, button=button)
            with mock.patch.object(pygame.mouse, "get_pos", return_value=cross):
                screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=cross),
                                      pygame.event.Event(pygame.MOUSEMOTION, pos=name, rel=(40, 0), buttons=(1, 0, 0)),
                                      pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=name)])
            ask_yes_no.assert_not_called()
            self.assertEqual((screen.page.dragged_item, screen.item), (None, screen.code.main))
            self.click(screen, cross)
            ask_yes_no.assert_called_once()
        self.assertEqual(screen.item, screen.code.main)

    def test_rename_file_waits_for_save_and_changes_the_imports(self):
        write_mod_file(self.mod_id, "code/main.py", "from . import economy, war\n")
        write_mod_file(self.mod_id, "code/economy.py", "A = 1\n")
        write_mod_file(self.mod_id, "code/war.py", "from .economy import A\n")
        screen = self.open("code")
        paths = {label: path for label, path in screen.items()}
        screen.select_item(paths["economy.py"])
        screen.page.field.apply_edit("A = 2\n", 0)
        field = screen.page.field
        self.rename(screen, paths["economy.py"], "trade")
        self.assertEqual(([label for label, _path in screen.items()], screen.page.field), (["main.py", "trade.py", "war.py"], field))
        self.assertTrue(os.path.isfile(paths["economy.py"]))

        # Typing goes to the new file, and another open file stays open.
        field.apply_edit("A = 3\n", 0)
        trade = screen.item
        screen.select_item(paths["main.py"])
        self.rename(screen, paths["war.py"], "WAR")
        self.assertEqual((screen.item, self.shown(screen)), (paths["main.py"], "from . import trade, WAR\n"))
        self.assertTrue(screen.save())
        self.assertFalse(screen.has_unsaved_changes())
        folder = os.path.dirname(trade)
        self.assertEqual(sorted(os.listdir(folder)), ["WAR.py", "main.py", "trade.py"])
        self.assertEqual((self.read(trade), self.read(os.path.join(folder, "WAR.py"))), ("A = 3\n", "from .trade import A\n"))
        self.assertIsNone(mod_loader.read_mod(screen.mod.path).error)

    def test_a_file_cannot_get_the_name_of_another_file(self):
        write_mod_file(self.mod_id, "code/main.py", "from . import war\n")
        write_mod_file(self.mod_id, "code/war.py", "")
        write_mod_file(self.mod_id, "code/more/names.py", "")
        screen = self.open("code")
        path = next(path for label, path in screen.items() if label == "war.py")
        for name in ("main", "MAIN", "con", "end."):
            with self.subTest(name=name), mock.patch.object(dialogs, "show_error") as show_error:
                self.rename(screen, path, name)
                show_error.assert_called_once()
                self.key(screen, pygame.K_ESCAPE)
        self.rename(screen, path, "war")
        self.rename(screen, next(path for label, path in screen.items() if label == "more/names.py"), "war")
        self.assertEqual([label for label, _path in screen.items()], ["more/war.py", "main.py", "war.py"])

    def code_files(self):
        """{name: text} of every file in the code folder on the disk, and the names of the empty folders."""
        root = os.path.join(mod_loader.mod_path(self.mod_id), "code")
        found = {}
        for folder, folders, files in os.walk(root):
            names = [os.path.relpath(os.path.join(folder, name), root).replace(os.sep, "/") for name in files]
            found |= {name: self.read(os.path.join(root, name)) for name in names}
            if not files and not folders:
                found[os.path.relpath(folder, root).replace(os.sep, "/")] = None
        return found

    def labels(self, screen):
        """The rows of the list, with a "/" behind each folder."""
        return [f"{label}/" if is_open is not None else label for label, _key, _depth, is_open in screen.page.tree_rows()]

    def row(self, screen, name):
        return screen.item_rows[screen.code.path(name)].rect

    def drag(self, screen, name, position):
        start = self.row(screen, name).center
        event = lambda kind, pos, **values: screen.handle_events([pygame.event.Event(kind, pos=pos, **values)])
        event(pygame.MOUSEBUTTONDOWN, start, button=1)
        for pos in ((start[0] + 3, start[1]), (start[0] + 9, start[1]), position):
            event(pygame.MOUSEMOTION, pos, rel=(1, 1), buttons=(1, 0, 0))
        self.assertIsNotNone(screen.page.dragged_item)
        screen.draw(self.surface)
        event(pygame.MOUSEBUTTONUP, position, button=1)
        self.assertIsNone(screen.page.dragged_item)

    def make_files(self, *names):
        for name in names:
            write_mod_file(self.mod_id, f"code/{name}", "")
        return self.open("code")

    def test_a_new_folder_takes_new_files_and_waits_for_save(self):
        screen = self.make_files("main.py")
        answers = iter(("units", "tanks", "empty"))
        with mock.patch.object(dialogs, "ask_string", side_effect=lambda _title, _text, done, **_options: done(next(answers))):
            for label in ("New Folder", "New File"):
                next(el for el in screen.elements if getattr(el, "text", None) == label).callback()
            self.assertEqual((self.labels(screen), screen.code.name(screen.item)), (["units/", "tanks.py", "main.py"], "units/tanks.py"))
            # The next folder goes next to the open file.
            screen.page.start_new_folder()
        self.assertEqual(self.labels(screen), ["units/", "empty/", "tanks.py", "main.py"])
        self.assertEqual(self.code_files(), {"main.py": ""})
        self.assertTrue(screen.save())
        self.assertEqual(self.code_files(), {"main.py": "from .units import tanks\n", "units/tanks.py": mod_code.NEW_FILE_CODE, "units/empty": None})
        self.assertFalse(screen.has_unsaved_changes())
        self.assertEqual(self.labels(self.open("code")), ["units/", "empty/", "tanks.py", "main.py"])

    def test_a_click_opens_and_closes_a_folder(self):
        screen = self.make_files("main.py", "more/names.py", "more/deep/a.py")
        self.assertEqual((screen.item, self.labels(screen)), (screen.code.main, ["more/", "deep/", "a.py", "names.py", "main.py"]))
        self.click(screen, self.row(screen, "more").center)
        self.assertEqual((self.labels(screen), screen.page.folder), (["more/", "main.py"], "more"))
        self.assertEqual(screen.item, screen.code.main)
        screen.draw(self.surface)
        more = self.row(screen, "more")
        # The row beside the name opens the folder again, and the name can change.
        self.click(screen, (more.right - 5, more.centery))
        self.assertEqual((len(self.labels(screen)), screen.name_edit.is_active), (5, False))
        screen.name_edit._last_click = None, 0
        self.click(screen, screen.item_rows[screen.code.path("more")].name_rect.center)
        self.assertTrue(screen.name_edit.is_active)
        self.click(screen, self.row(screen, "main.py").center)
        self.assertEqual((len(self.labels(screen)), screen.page.folder, screen.name_edit.is_active), (5, "", False))
        # The search shows every file, also of a closed folder.
        screen.page.click_row(screen.code.path("more"))
        screen.search.set_text("names")
        self.assertEqual([row.text for row in screen.item_rows.values()], ["more/names.py"])

    def test_a_dragged_file_goes_into_a_folder_with_its_imports(self):
        write_mod_file(self.mod_id, "code/main.py", "from . import economy, war\n")
        write_mod_file(self.mod_id, "code/economy.py", "from .war import A\n")
        write_mod_file(self.mod_id, "code/war.py", "A = 1\n")
        write_mod_file(self.mod_id, "code/more/names.py", "")
        screen = self.open("code")
        screen.select_item(screen.code.path("economy.py"))
        field = screen.page.field
        before = self.code_files()
        self.drag(screen, "economy.py", self.row(screen, "more").center)
        self.assertEqual((screen.code.name(screen.item), screen.page.field), ("more/economy.py", field))
        self.assertEqual(self.shown(screen), "from ..war import A\n")
        self.assertEqual(self.code_files(), before)
        self.assertTrue(screen.save())
        self.assertEqual(self.code_files(), {"main.py": "from .more import economy\nfrom . import war\n", "more/economy.py": "from ..war import A\n",
                                             "war.py": "A = 1\n", "more/names.py": ""})
        self.assertIsNone(mod_loader.read_mod(screen.mod.path).error)
        self.assertNotIn("code_order", mod_loader.read_mod(screen.mod.path).manifest)

        # Below the list is the code folder itself. A move back before Save leaves nothing to save.
        self.drag(screen, "war.py", self.row(screen, "more").center)
        self.assertTrue(screen.has_unsaved_changes())
        screen.page.drop(screen.code.path("more/war.py"), mod_maker_list.DropTarget("", placed=False))
        self.assertEqual({name for name in screen.code.texts if screen.code.is_changed(name)} - {screen.code.main}, set())
        self.assertFalse(screen.code._deleted)

    def test_dragged_files_keep_their_order_after_save(self):
        screen = self.make_files("main.py", "a.py", "b.py", "more/x.py")
        self.assertEqual(self.labels(screen), ["more/", "x.py", "a.py", "b.py", "main.py"])
        hash_before = mod_loader.read_mod(screen.mod.path).gameplay_hash
        row = self.row(screen, "a.py")
        self.drag(screen, "main.py", (row.centerx, row.y + 3))
        self.assertEqual(self.labels(screen), ["more/", "x.py", "main.py", "a.py", "b.py"])
        self.drag(screen, "more", (row.centerx, screen.list_rect.bottom - 80))
        self.assertEqual(self.labels(screen), ["main.py", "a.py", "b.py", "more/", "x.py"])
        self.assertTrue(screen.save())
        self.assertFalse(screen.has_unsaved_changes())
        self.assertEqual(self.labels(self.open("code")), ["main.py", "a.py", "b.py", "more/", "x.py"])
        self.assertEqual(mod_loader.read_mod(screen.mod.path).gameplay_hash, hash_before)
        # A renamed file keeps its place.
        self.rename(screen, screen.code.path("a.py"), "z")
        self.assertEqual(self.labels(screen), ["main.py", "z.py", "b.py", "more/", "x.py"])

    def test_a_drag_that_cannot_work_changes_nothing(self):
        screen = self.make_files("main.py", "a.py", "more/a.py", "more/deep/b.py")
        labels = self.labels(screen)
        for name, target, errors in (("a.py", "more", 1), ("more", "more/deep", 0), ("more/a.py", "more", 0), ("a.py", "a.py", 0)):
            with self.subTest(name=name, target=target), mock.patch.object(dialogs, "show_error") as show_error:
                self.drag(screen, name, self.row(screen, target).center)
                self.assertEqual(show_error.call_count, errors)
        self.drag(screen, "a.py", (screen.editor_rect.center))
        self.assertEqual((self.labels(screen), screen.has_unsaved_changes()), (labels, False))

        # The place where the player lets go decides.
        start = self.row(screen, "a.py").center
        screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=start, button=1),
                              pygame.event.Event(pygame.MOUSEMOTION, pos=self.row(screen, "main.py").center, rel=(0, 30), buttons=(1, 0, 0)),
                              pygame.event.Event(pygame.MOUSEBUTTONUP, pos=screen.editor_rect.center, button=1)])
        self.assertEqual((self.labels(screen), screen.has_unsaved_changes()), (labels, False))

        # Escape stops the drag, and the screen stays open.
        screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=start, button=1),
                              pygame.event.Event(pygame.MOUSEMOTION, pos=self.row(screen, "more").center, rel=(0, -30), buttons=(1, 0, 0))])
        self.assertTrue(screen.listening_for)
        screen.handle_events([pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0, unicode="")])
        self.assertFalse(screen.page.dragged_item or screen.listening_for or screen.done)

    def test_a_folder_can_be_renamed_and_deleted_with_everything_in_it(self):
        write_mod_file(self.mod_id, "code/main.py", "from .more import names\nfrom .more.deep import a\n")
        for name in ("more/names.py", "more/notes.txt", "more/deep/a.py"):
            write_mod_file(self.mod_id, f"code/{name}", "")
        screen = self.open("code")
        # Only other capital letters.
        self.rename(screen, screen.code.path("more"), "More")
        self.assertTrue(screen.save())
        self.assertEqual(set(self.code_files()), {"main.py", "More/names.py", "More/notes.txt", "More/deep/a.py"})
        self.rename(screen, screen.code.path("More"), "units")
        self.assertTrue(screen.save())
        self.assertEqual(self.code_files(), {"main.py": "from .units import names\nfrom .units.deep import a\n", "units/names.py": "",
                                             "units/notes.txt": "", "units/deep/a.py": ""})
        with mock.patch.object(dialogs, "ask_yes_no", side_effect=lambda _title, _text, done, **_options: done(True)):
            self.click_cross(screen, screen.code.path("units"))
        self.assertEqual((self.labels(screen), len(self.code_files())), (["main.py"], 4))
        self.assertTrue(screen.save())
        self.assertEqual(self.code_files(), {"main.py": ""})

    def touch(self, screen, *steps):
        """Send finger events. Each step is (kind, position, time)."""
        now = 0
        with mock.patch.object(touch_input, "detect_control_mode", return_value="MOBILE"):
            touch = touch_input.TouchInput()
        with mock.patch.object(touch_input.pygame.time, "get_ticks", side_effect=lambda: now):
            for kind, (x, y), now in steps:
                event = pygame.event.Event(kind, touch_id=1, finger_id=1, x=x / self.surface.get_width(), y=y / self.surface.get_height(), dx=0, dy=0)
                screen.handle_events(touch.process_events([event], screen, "MOBILE"))

    def test_a_finger_that_holds_drags_and_a_swipe_scrolls(self):
        screen = self.make_files("main.py", "more/x.py", *(f"file_{index:02}.py" for index in range(30)))
        # The list opens at main.py, which is its last row.
        screen.pane("items").value = 0
        screen.refresh_ui()
        start, hold = self.row(screen, "file_05.py").center, touch_input.HOLD_MILLISECONDS + 1
        labels = self.labels(screen)
        self.touch(screen, (pygame.FINGERDOWN, start, 0), (pygame.FINGERMOTION, (start[0], start[1] - 60), 50), (pygame.FINGERUP, (start[0], start[1] - 60), 90))
        self.assertLess(screen.pane("items").value, 0)
        self.assertEqual(self.labels(screen), labels)

        screen.pane("items").value = 0
        screen.refresh_ui()
        folder = self.row(screen, "more").center
        self.touch(screen, (pygame.FINGERDOWN, start, 0), (pygame.FINGERMOTION, folder, hold), (pygame.FINGERUP, folder, hold + 50))
        self.assertIn("more/file_05.py", [label for label, _path in screen.items()])
        self.assertEqual(screen.pane("items").value, 0)

    def test_the_tabs_follow_files_that_move_or_go(self):
        screen = self.make_files("main.py", "a.py", "more/a.py", "more/deep/b.py")
        tabs = lambda: [(row.text, row.tab.item == screen.code.path(name)) for row, name in zip(screen.editor_tab_rows, names, strict=True)]
        for name in ("a.py", "more/a.py", "more/deep/b.py"):
            screen.select_item(screen.code.path(name))
            screen.active_tab.is_preview = False
        # Two files with one name show their folders.
        names = ["a.py", "more/a.py", "more/deep/b.py"]
        self.assertEqual(tabs(), [("a.py", True), ("more/a.py", True), ("b.py", True)])

        screen.select_item(screen.code.path("a.py"))
        self.rename(screen, screen.code.path("more"), "units")
        names = ["a.py", "units/a.py", "units/deep/b.py"]
        self.assertEqual(tabs(), [("a.py", True), ("units/a.py", True), ("b.py", True)])
        self.drag(screen, "a.py", self.row(screen, "units/deep").center)
        names[0] = "units/deep/a.py"
        self.assertEqual(tabs(), [("units/deep/a.py", True), ("units/a.py", True), ("b.py", True)])
        self.assertEqual(screen.item, screen.code.path("units/deep/a.py"))

        # The files of the draft move with the folder of the mod.
        screen.manifest["name"] = "New Name"
        self.assertTrue(screen.save())
        self.assertEqual(tabs(), [("units/deep/a.py", True), ("units/a.py", True), ("b.py", True)])
        self.assertIn("New Name", screen.item)

        # A tab opens the folders around its file.
        screen.page.click_row(screen.code.path("units"))
        self.assertNotIn("deep/", self.labels(screen))
        screen.click_tab(screen.editor_tabs[2])
        self.assertIn(screen.item, screen.item_rows)

        screen.page.delete_item("units/deep")
        self.assertEqual({tab.label for tab in screen.editor_tabs}, {"main.py", "units/a.py"})

    def test_the_status_bar_has_the_line_and_column_of_the_caret(self):
        write_mod_file(self.mod_id, "code/main.py", "A = 1\n\tB\n" + "long " * 200)
        screen = self.open("code")
        field = screen.page.field
        self.assertEqual(field.caret_position, (1, 1))
        for text, position in (("A =", (1, 4)), ("A = 1\n", (2, 1)), ("A = 1\n\t", (2, 5)), (field.text, (3, 1001))):
            field._place_caret(len(text))
            self.assertEqual(field.caret_position, position)
            self.assertIn(str(position[1]), screen.page.place())
            screen.draw(self.surface)
        screen.select_category("units")
        screen.draw(self.surface)
        screen.select_category("text")
        self.assertIsNone(screen.page.place())

    def test_the_save_keys_keep_the_caret_and_undo_steps_of_a_file(self):
        screen = self.make_files("main.py")
        field = screen.page.field
        field.active = True
        for key, mod, unicode in ((pygame.K_a, 0, "a"), (pygame.K_s, pygame.KMOD_LCTRL, "\x13"), (pygame.K_b, 0, "b")):
            screen.handle_events([pygame.event.Event(pygame.KEYDOWN, key=key, mod=mod, unicode=unicode)])
        self.assertEqual((self.code_files(), self.shown(screen)), ({"main.py": "a"}, "ab"))
        self.assertIs(screen.page.field, field)
        self.assertTrue(field.active)

    def test_find_searches_the_open_file(self):
        write_mod_file(self.mod_id, "code/main.py", "tax = 1\nTAX = 2\n")
        write_mod_file(self.mod_id, "code/war.py", "tax = 3\n")
        screen = self.open("code")
        page = screen.page
        def press(key, unicode="", mod=0):
            screen.handle_events([pygame.event.Event(pygame.KEYDOWN, key=key, mod=mod, unicode=unicode)])
        page.field.active = True
        press(pygame.K_f, "\x06", pygame.KMOD_LCTRL)
        self.assertEqual((page._find.active, page.field.active, page.find_count()), (True, False, ""))
        for letter in "tax":
            press(ord(letter), letter)
        self.assertEqual(page.find_count(), "1 of 2")
        press(pygame.K_RETURN)
        self.assertEqual((page.find_count(), page.field.selected_text), ("2 of 2", "TAX"))
        press(pygame.K_RETURN, mod=pygame.KMOD_LSHIFT)
        next(el for el in screen.elements if getattr(el, "text", None) == ">").callback()
        self.assertEqual((page.find_count(), page._find.active), ("2 of 2", True))
        self.assertFalse(screen.has_unsaved_changes())
        screen.update()
        screen.draw(self.surface)

        # The search stays open for the next file.
        screen.select_item(screen.code.path("war.py"))
        self.assertEqual(page.find_count(), "? of 1")
        press(ord("x"), "x")
        screen.update()
        screen.draw(self.surface)
        self.assertEqual(page.find_count(), "No results")
        self.assertTrue(next(el for el in screen.elements if getattr(el, "text", None) == ">").disabled)

        # Escape closes only the search, and the player types in the code again.
        press(pygame.K_ESCAPE)
        self.assertEqual((page._find, page.field.active, page.field.matches), (None, True, []))
        # The search starts with the selected text. The Back key also closes it first.
        page.field._place_caret(0)
        page.field._place_caret(3, extend=True)
        press(pygame.K_f, "\x06", pygame.KMOD_LCTRL)
        self.assertEqual((page._find.text, page.find_count()), ("tax", "1 of 1"))
        page._find.active = False
        screen.handle_back_key()
        self.assertEqual((page._find, screen.done), (None, False))
        screen.handle_back_key()
        self.assertTrue(screen.done)

    def answer(self, name):
        """The player types a name in the next question. A letter that the question refuses is not typed."""
        def ask(_title, _text, done, is_valid_char=None, **_options):
            done("".join(filter(is_valid_char, name)))
        return mock.patch.object(dialogs, "ask_string", side_effect=ask)

    def test_a_file_can_have_any_extension(self):
        screen = self.make_files("main.py")
        for typed, name in (("README.md", "README.md"), ("My notes.txt", "My notes.txt"), ("Tank.java", "Tank.java"), ("war", "war.py"), ("sea.PY", "sea.py")):
            with self.answer(typed):
                screen.page.start_new_file()
            self.assertEqual(screen.code.name(screen.item), name)
            screen.page._check()
            screen.draw(self.surface)
        # Only Python files run, so only they get an import and can use the game's functions.
        self.assertEqual(screen.code.texts[screen.code.main], "from . import war, sea\n")
        find = lambda: [el.disabled for el in screen.elements if getattr(el, "text", None) in ("Find Function", "Find Constant")]
        self.assertEqual(find(), [False, False])
        screen.select_item(screen.code.path("README.md"))
        self.assertEqual(find(), [True, True])
        screen.page.field.apply_edit("def broken(:", 0)
        screen.page._check()
        self.assertIsNone(screen.page.problem())
        before = mod_loader.read_mod(screen.mod.path).gameplay_hash
        self.assertTrue(screen.save())
        self.assertEqual({name: text for name, text in self.code_files().items() if not name.endswith(".py")},
                         {"README.md": "def broken(:", "My notes.txt": "", "Tank.java": ""})
        self.assertIsNone(mod_loader.read_mod(screen.mod.path).error)
        # A file that the game does not run makes no difference in multiplayer.
        after = mod_loader.read_mod(screen.mod.path).gameplay_hash
        self.assertNotEqual(before, after)
        screen.page.field.apply_edit("Other text", 0)
        self.assertTrue(screen.save())
        self.assertEqual(mod_loader.read_mod(screen.mod.path).gameplay_hash, after)

    def test_a_rename_can_change_the_type_of_a_file(self):
        write_mod_file(self.mod_id, "code/main.py", "from . import war\n")
        write_mod_file(self.mod_id, "code/war.py", "A = 1\n")
        screen = self.open("code")
        rename = lambda name, new_name: self.rename(screen, screen.code.path(name), new_name)
        rename("war.py", "war.txt")
        self.assertEqual((screen.code.texts, screen.has_unsaved_changes()), ({screen.code.main: "", screen.code.path("war.txt"): "A = 1\n"}, True))
        # A name without an extension keeps the old one.
        rename("war.txt", "peace")
        self.assertIn("peace.txt", self.labels(screen))
        self.assertTrue(screen.save())
        self.assertEqual(self.code_files(), {"main.py": "", "peace.txt": "A = 1\n"})
        rename("peace.txt", "war.py")
        self.assertTrue(screen.save())
        self.assertEqual(self.code_files(), {"main.py": "from . import war\n", "war.py": "A = 1\n"})
        self.assertIsNone(mod_loader.read_mod(screen.mod.path).error)

    def test_names_that_a_file_cannot_have(self):
        screen = self.make_files("main.py", "war.py", "notes.txt", "more/x.py")
        code = screen.code
        for name in ("notes.txt", "NOTES.txt", "war", ".hidden", "end.", "con.txt", "main.py"):
            with self.subTest(name=name):
                self.assertIsNotNone(code.new_file_error(name))
        for name in ("war.txt", "more.py", "2.py", "class.py", "main.js", "my file.py", "class.java", "a.b.c"):
            with self.subTest(name=name):
                self.assertIsNone(code.new_file_error(name))

    def test_the_player_can_do_anything_with_the_files_that_start_a_mod(self):
        screen = self.make_files("main.py", "main.js", "more/__init__.py")
        for name, new_name in (("main.py", "old main.py"), ("main.js", "main.py"), ("more/__init__.py", "x.txt"), ("old main.py", "main.js")):
            screen.page.rename(name, new_name)
        self.drag(screen, "main.js", self.row(screen, "more").center)
        self.assertTrue(screen.save())
        self.assertEqual(set(self.code_files()), {"main.py", "more/x.txt", "more/main.js"})
        for name in ("main.py", "more/x.txt", "more/main.js"):
            screen.page.delete_item(name)
        self.assertEqual((screen.item, screen.items()), (None, []))
        screen.draw(self.surface)
        self.assertTrue(screen.save())
        mod = mod_loader.read_mod(screen.mod.path)
        self.assertEqual((mod.error, mod.has_code), (None, False))

    def test_a_mod_without_its_start_file_reports_that_and_stays_editable(self):
        screen = self.make_files("main.py", "war.py")
        screen.page.delete_item("main.py")
        self.assertEqual(screen.code.name(screen.item), "war.py")
        self.assertIn("main.py is missing", screen.page.problem())
        self.assertTrue(screen.save())
        info = mod_loader.describe_mod(self.mod_id)
        self.assertEqual((info["valid"], info["editable"], info["error"]), (False, True, screen.page.problem()))
        screen = self.open("code")
        self.assertEqual(self.labels(screen), ["war.py"])
        screen.page.rename("war.py", "main.py")
        self.assertIsNone(screen.page.problem())
        self.assertTrue(screen.save())
        self.assertIsNone(mod_loader.read_mod(screen.mod.path).error)

    def test_main_imports_only_files_that_python_can_import(self):
        screen = self.make_files("main.py")
        code = screen.code
        code.texts[code.main] = "sea = 1\n"
        for name in ("1st", "class", "my file.py", "sea", "__init__"):
            screen.page.new_file(name)
            self.assertEqual((code.texts[code.main], code.texts[screen.item]), ("sea = 1\n", ""), name)
        code.texts[code.main] = ""
        screen.page.rename("1st.py", "first")
        self.assertEqual(code.texts[code.main], "from . import first\n")
        code.new_folder("more")
        code.texts[code.path("sea.py")] = "from .first import A\n"
        code.move("first.py", "more")
        self.assertEqual((code.texts[code.main], code.texts[code.path("sea.py")]), ("from .more import first\n", "from .more.first import A\n"))
        # The other file keeps its import, so that the editor can show the mistake.
        code.rename("more", "my folder")
        self.assertEqual((code.texts[code.main], code.texts[code.path("sea.py")]), ("", "from .more.first import A\n"))
        code.rename("my folder", "less")
        self.assertEqual(code.texts[code.main], "from .less import first\n")
        code.rename("sea.py", "class")
        self.assertIn("class.py", self.labels(self.reopened(screen)))

    def reopened(self, screen):
        self.assertTrue(screen.save())
        return self.open("code")

    def test_the_type_of_the_mod_waits_for_save_and_decides_the_start_file(self):
        write_mod_file(self.mod_id, "mod.json", {"author": "Someone", "unknown": 1})
        screen = self.make_files("main.py", "main.js", "notes.txt")
        kept = mod_loader.read_mod(screen.mod.path).manifest
        for language in ("javascript", "python"):
            next(el for el in screen.elements if str(getattr(el, "text", "")).startswith("Type: ")).callback()
            self.assertEqual((screen.code.language, screen.code.name(screen.code.main)), (language, mod_loader.START_FILES[language]))
            self.assertTrue(screen.has_unsaved_changes())
            screen.draw(self.surface)
            self.assertTrue(screen.save())
            self.assertFalse(screen.has_unsaved_changes())
            mod = mod_loader.read_mod(screen.mod.path)
            self.assertEqual((mod.language, bool(mod.code_files), mod.script is not None), (language, language == "python", language == "javascript"))
            find = {}
            for name in ("main.py", "main.js", "notes.txt"):
                screen.select_item(screen.code.path(name))
                find[name] = not next(el for el in screen.elements if getattr(el, "text", None) == "Find Function").disabled
            self.assertEqual(find, {name: name == mod_loader.START_FILES[language] for name in find})
        self.assertEqual({key: mod.manifest.get(key) for key in kept}, kept)

    def test_a_file_that_is_not_text_can_move_but_not_change(self):
        screen = self.make_files("main.py", "more/x.py", "a.txt", ".hidden")
        root, images = screen.code.folder, {"one.png": b"\x89PNG\0one", "two.png": b"\x89PNG\0two"}
        for name, content in images.items():
            with open(os.path.join(root, name), "wb") as f:
                f.write(content)
        screen = self.open("code")
        self.assertEqual(self.labels(screen), ["more/", "x.py", "a.txt", "main.py", "one.png", "two.png"])
        screen.select_item(screen.code.path("one.png"))
        self.assertIsNone(screen.page.field)
        screen.draw(self.surface)

        # The two files change places, and a new text file gets the old name of one of them.
        for name, new_name in (("one.png", "three.png"), ("two.png", "one.png"), ("three.png", "two.png")):
            screen.page.rename(name, new_name)
        self.assertEqual(screen.code.name(screen.item), "two.png")
        self.drag(screen, "two.png", self.row(screen, "more").center)
        screen.code.new_file("two.png")
        self.assertTrue(screen.has_unsaved_changes())
        self.assertTrue(screen.save())
        self.assertFalse(screen.has_unsaved_changes())
        with open(os.path.join(root, "one.png"), "rb") as one, open(os.path.join(root, "more", "two.png"), "rb") as two:
            self.assertEqual((one.read(), two.read()), (images["two.png"], images["one.png"]))
        self.assertEqual(os.path.getsize(os.path.join(root, "two.png")), 0)
        self.assertTrue(os.path.isfile(os.path.join(root, ".hidden")))
        screen.page.delete_item("one.png")
        self.assertTrue(screen.save())
        self.assertFalse(os.path.exists(os.path.join(root, "one.png")))

    def test_every_file_has_an_icon(self):
        screen = self.make_files("main.py", "README.md", "a.unknown", "more/data.json")
        for name in ("main.py", "README.md", "a.unknown", "more/data.json"):
            self.assertIsNotNone(screen.item_rows[screen.code.path(name)].icon, name)
        self.assertIsNone(screen.item_rows[screen.code.path("more")].icon)
        self.assertIsNotNone(screen.editor_tab_rows[0].icon)
        screen.select_category("units")
        self.assertIsNone(screen.item_rows[screen.item].icon)

    def test_a_finger_can_use_the_search(self):
        write_mod_file(self.mod_id, "code/main.py", "tax = 1\nTAX = 2\n")
        screen = self.open("code")
        page = screen.page
        page.field._place_caret(3)
        page.field._place_caret(0, extend=True)

        def tap(label):
            place = next(el for el in screen.elements if getattr(el, "text", None) == label).rect.center
            self.touch(screen, (pygame.FINGERDOWN, place, 0), (pygame.FINGERUP, place, 50))

        tap("Find")
        self.assertEqual((page._find.active, page.field.active, page.find_count()), (True, False, "1 of 2"))
        self.assertFalse(any(getattr(el, "text", None) == "Find" for el in screen.elements))
        tap(">")
        self.assertEqual(page.find_count(), "2 of 2")
        tap("X")
        self.assertIsNone(page._find)
        tap("Find")
        self.assertIsNotNone(page._find)

    def test_a_tab_keeps_the_undo_steps_and_unsaved_text_of_a_file(self):
        screen = self.make_files("main.py", "war.py")
        screen.page.field.apply_edit("A = 1\n", 0)
        main = screen.active_tab
        field = screen.page.field
        screen.select_item(screen.code.path("war.py"))
        screen.close_tab(main)
        self.assertTrue(screen.has_unsaved_changes())
        screen.select_item(screen.code.main)
        self.assertIs(screen.page.field, field)
        self.assertEqual(self.shown(screen), "A = 1\n")

    def test_delete_file_waits_for_save_and_removes_the_import(self):
        write_mod_file(self.mod_id, "code/main.py", "from . import economy, war\n")
        for name in ("economy", "war"):
            write_mod_file(self.mod_id, f"code/{name}.py", "A = 1\n")
        screen = self.open("code")
        paths = {label: path for label, path in screen.items()}
        self.assertNotIn("Delete File", [getattr(el, "text", None) for el in screen.elements])
        for answer in (False, True):
            screen.select_item(paths["economy.py"])
            with mock.patch.object(dialogs, "ask_yes_no", side_effect=lambda _title, _text, done, **_options: done(answer)):
                self.click_cross(screen, paths["economy.py"])
            self.assertEqual("economy.py" in [label for label, _path in screen.items()], not answer)
            self.assertEqual(screen.has_unsaved_changes(), answer)
        self.assertTrue(os.path.isfile(paths["economy.py"]))
        self.assertEqual(self.shown(screen), "from . import war\n")
        self.assertTrue(screen.save())
        self.assertFalse(os.path.exists(paths["economy.py"]))
        self.assertEqual(self.read(paths["main.py"]), "from . import war\n")
        self.assertFalse(screen.has_unsaved_changes())

        screen.page.delete_item("war.py")
        screen.page.new_file("war")
        self.assertTrue(screen.save())
        self.assertEqual(self.read(paths["war.py"]), mod_code.NEW_FILE_CODE)

    def test_the_help_button_opens_the_help(self):
        screen = self.make_files("main.py")
        titles = []
        for button in [el for el in screen.elements if getattr(el, "text", None) == "?"]:
            with mock.patch.object(dialogs, "show_info") as show_info:
                button.callback()
            show_info.assert_called_once()
            titles.append(show_info.call_args.args[0])
        self.assertEqual(sorted(titles), ["Code Help", "Files"])

    def test_a_picked_constant_goes_to_the_caret_or_below_the_code(self):
        for _step in mod_code.function_steps() if not mod_code.all_constants() else ():
            pass
        screen = self.make_files("main.py")
        item = next(item for item in mod_code.useful_constants() if item.name == "COMBAT_WIDTH")
        field = screen.page.field
        field.apply_edit("x = 5\n", 5)
        screen.page.add_code(item, "insert")
        self.assertEqual(self.shown(screen), "import data.constants as c\nx = 5c.COMBAT_WIDTH\n")
        field.apply_edit("x = 5\n", 0)
        screen.page.add_code(item, "change")
        start, end = field.selection
        self.assertEqual((start, field.text[:start].rpartition("\n")[2]), (end, "c.COMBAT_WIDTH = "))
        self.assertIsNone(mod_loader.code_problem(field.text))

    def test_a_picked_function_goes_into_the_open_file_as_one_undo_step(self):
        screen = self.make_files("main.py")
        before = self.shown(screen)
        item = mod_code.useful_functions()[0]
        screen.page.add_code(item, "after")
        self.assertIn(f'@after("{item.target}")', self.shown(screen))
        self.assertIsNone(mod_loader.code_problem(self.shown(screen)))
        self.assertTrue(screen.has_unsaved_changes())
        screen.page.field.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, mod=pygame.KMOD_CTRL, unicode=""))
        self.assertEqual(self.shown(screen), before)
        self.assertFalse(screen.has_unsaved_changes())


if __name__ == "__main__":
    unittest.main()
