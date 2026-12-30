"""The Mod Maker's text, event, image, and sound pages must store changes that the game can use."""

import os
import tempfile
import unittest
from unittest import mock

import pygame

from tests import app_harness
from tests.temp_mods import turn_on, use_temp_mods, write_mod_file

import mod_loader
from data import mod_changes, queries
from data.io import mod_assets
from map_logic.ai import scripted_events
from map_logic import scenario_options
from screens.editors import mod_maker, mod_maker_pages
from ui import dialogs, sound_effects
from ui.dialogs import pickers, scenario_rule_editor
from ui.navigation import screen_runner


class PageCase(unittest.TestCase):
    def setUp(self):
        self.controller, self.surface = app_harness.boot()
        use_temp_mods(self)
        self.mod_id = mod_loader.create_mod("My Mod")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def open(self, category, item=None):
        return mod_maker.ModMakerScreen(self.controller.states["MODS"], self.mod_id, category=category, item=item)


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
        self.assertTrue(screen.is_changed(name))


class EventsPageTests(PageCase):
    def add(self, screen, name="Relief"):
        """Press Add Event and return the event window that opens."""
        with mock.patch.object(dialogs, "ask_string", lambda *args, **options: args[2](name)), \
                mock.patch.object(screen_runner, "run_screen") as run_screen:
            screen.page.add()
        return run_screen.call_args.args[0]()

    def save_event(self, screen, name="Relief"):
        window = self.add(screen, name)
        window.add_action()
        window._set(window.conds[0], "type", "True")
        window._set(window.acts[0], "type", "leave_faction")
        window.save_event()
        return screen.item

    def test_an_event_reaches_the_game_with_a_permanent_id(self):
        screen = self.open(mod_changes.EVENTS_FILE)
        key = self.save_event(screen)
        screen.page.assign("name", "New Name")
        screen.page._set_country(next(iter(queries.get_country_data())))
        self.assertTrue(screen.save())
        reopened = self.open(mod_changes.EVENTS_FILE)
        self.assertEqual(reopened.items(), [("New Name", key)])
        turn_on(self.mod_id)
        self.assertTrue(reopened.save())
        (mod_id, event_id, event), = mod_changes.events()
        self.assertEqual((mod_id, event_id, event["name"], len(event["conditions"]), len(event["actions"])),
                         (self.mod_id, key, "New Name", 1, 1))

    def test_a_canceled_or_empty_event_stores_nothing(self):
        screen = self.open(mod_changes.EVENTS_FILE)
        window = self.add(screen)
        with mock.patch.object(dialogs, "show_error") as show_error:
            window.save_event()
        show_error.assert_called_once()
        self.assertFalse(window.done)
        window.exit_screen()
        self.assertEqual(screen.data, {})

    def test_delete_asks_first(self):
        screen = self.open(mod_changes.EVENTS_FILE)
        self.save_event(screen, "One")
        self.save_event(screen, "Two")
        for answer, left in ((False, 2), (True, 1)):
            with mock.patch.object(dialogs, "ask_yes_no", lambda *args, **options: args[2](answer)):
                screen.page.remove()
            self.assertEqual(len(screen.items()), left)
        screen.draw(self.surface)

    def test_events_offer_only_options_that_work_on_every_map(self):
        window = mod_maker_pages.ModEventEditScreen
        for offered, every in ((window.CONDITION_TYPES, scripted_events.CONDITIONS), (window.ACTION_TYPES, scripted_events.ACTIONS)):
            self.assertTrue(offered)
            for name, definition in every.items():
                fields = definition.fields if isinstance(definition, scenario_options.Rule) else (definition.field,)
                needs_map = bool(set(fields) & {*mod_maker_pages.MAP_FIELDS})
                self.assertEqual(name in offered, not needs_map, name)

    def test_every_offered_option_opens_without_a_map(self):
        window = self.add(self.open(mod_changes.EVENTS_FILE))
        for rows, add, offered in ((window.conds, window.add_condition, window.CONDITION_TYPES),
                                   (window.acts, window.add_action, window.ACTION_TYPES)):
            add()
            row = rows[-1]
            for name, definition in offered.items():
                with self.subTest(option=name):
                    window._set(row, "type", name)
                    window.draw(self.surface)
                    if not isinstance(definition, scenario_options.Rule) or not definition.fields:
                        continue
                    # Pick the first choice of each field, as a player does.
                    with mock.patch.object(scenario_rule_editor, "choose_option",
                                           lambda parent, title, prompt, items, select, back, **options: select(_value(items[0]))), \
                            mock.patch.object(dialogs, "ask_integer", lambda title, label, answer, **options: answer(options["minvalue"])), \
                            mock.patch.object(dialogs, "ask_string", lambda title, label, answer, **options: answer(options["initial"] or "Text")):
                        window._edit_option(row, definition)
                    scenario_options.validate_parameters(definition, row.parameters)


def _value(item):
    return item[1] if isinstance(item, tuple) else item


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


if __name__ == "__main__":
    unittest.main()
