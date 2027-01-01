"""The Mod Maker must store only changes, apply them when the mod is on, and never change the game's own files."""

import json
import os
import unittest
from unittest import mock

import pygame

from tests import app_harness
from tests.temp_mods import turn_on, use_temp_mods, write_mod_file

import mod_loader
import modding
from data import formulas, mod_changes, mod_items, queries, research_display, unit_variants
from data.session_state import REALTIME, TOURNAMENT
from screens.editors import mod_maker, mod_maker_formula, mod_maker_items, mod_maker_list
from ui import dialogs
from ui.dialogs.file_browser_screen import FileBrowserScreen
from ui.navigation import modal_stack
from ui.widgets.ui_elements import Button, TextField


class ModMakerScreenTestCase(unittest.TestCase):
    """A temporary mod, and the screen that edits it."""

    def setUp(self):
        self.controller, self.surface = app_harness.boot()
        use_temp_mods(self)
        self.mod_id = mod_loader.create_mod("My Mod")

    def open(self, **options):
        screen = mod_maker.ModMakerScreen()
        screen.open(self.mod_id, **options)
        return screen

    def data_file(self, name):
        path = os.path.join(mod_loader.mod_path(self.mod_id), "data", f"{name}.json")
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    @staticmethod
    def press(screen, label):
        next(el for el in screen.elements if getattr(el, "text", None) == label and hasattr(el, "callback")).callback()

    def click(self, screen, position, button=1, up=None):
        for kind, pos in ((pygame.MOUSEBUTTONDOWN, position), (pygame.MOUSEBUTTONUP, up or position)):
            with mock.patch.object(pygame.mouse, "get_pos", return_value=pos):
                screen.handle_events([pygame.event.Event(kind, button=button, pos=pos)])

    def names(self, screen):
        return [tab.item for tab in screen.editor_tabs]


class ModMakerTests(ModMakerScreenTestCase):
    def test_every_tab_and_item_opens_and_draws(self):
        screen = self.open()
        for category in mod_maker.CATEGORIES:
            screen.select_category(category)
            screen.draw(self.surface)
            for _label, item in screen.items() if category != "details" else ():
                with self.subTest(category=category, item=item):
                    screen.select_item(item)
                    self.assertTrue(screen.page or screen.value_rows())
            screen.draw(self.surface)

    def test_a_typed_change_of_a_family_reaches_every_member_after_save(self):
        turn_on(self.mod_id)
        screen = self.open(category="units")
        family, members = next((family, names) for family, names in screen._members().items() if len(names) > 1)
        base = {name: queries.read_shipped_json("unit_library")[name]["health"] for name in members}
        screen.select_item(family)
        path = ("units", family, "health")
        screen.type_value(path, "10")
        screen.next_operation(path)
        screen.next_operation(path)
        self.press(screen, "Save")

        self.assertEqual(self.data_file("units"), {family: {"health": {"add": 10}}})
        self.assertEqual({name: queries.get_unit_library()[name]["health"] for name in members},
                         {name: value + 10 for name, value in base.items()})

    def test_the_research_of_a_unit_is_with_the_unit_and_keeps_its_data_file(self):
        found = mod_changes.research_items()
        for category in ("units", "buildings"):
            family, tech = next((name, techs[0]) for name, techs in found[category].items() if techs and name not in techs)
            own = next(name for name, techs in found[category].items() if name in techs)
            with self.subTest(category=category):
                write_mod_file(self.mod_id, "data/research.json", {tech: {"cost": {"add": 1}}})
                screen = self.open(category=category, item=family)
                self.assertTrue(screen.is_changed(family, category))
                self.assertFalse(screen.has_unsaved_changes())
                self.assertEqual(mod_maker.changed_categories(mod_loader.describe_mod(self.mod_id)), [mod_maker.CATEGORIES[category].label])
                self.assertIn(("research", tech, "cost"), [row.path for row in screen.value_rows()])
                screen.type_value(("research", tech, "cost"), "5")
                self.assertTrue(screen.is_unsaved(family, category))
                self.assertEqual(screen.unsaved_tabs(), {category})
                # Research without a unit or building is an item of the list.
                screen.select_item(own)
                self.assertEqual({row.path[:2] for row in screen.value_rows()}, {("research", own)})
                screen.type_value(("research", own, "cost"), "7")
                screen.draw(self.surface)
                self.assertTrue(screen.save())
                self.assertEqual(self.data_file("research"), {tech: {"cost": {"add": 5}}, own: {"cost": {"set": 7}}})
                self.assertIsNone(self.data_file(category))

    def test_units_and_buildings_have_a_folder_for_research_without_content(self):
        for category in ("units", "buildings"):
            with self.subTest(category=category):
                screen = self.open(category=category)
                content, research = screen._folders()
                families, techs = ([key for _label, key in screen._folder_items(folder)] for folder in (content, research))
                self.assertEqual(set(families), set(screen._members()))
                self.assertEqual(families, [key for _label, key in screen.items()][:len(families)])
                self.assertTrue(techs)
                self.assertFalse(set(techs) & set(families))
                rows = [key for _label, key, _depth, _is_open in screen._tree_rows()]
                self.assertEqual([key for key in rows if key in (content, research) or isinstance(key, str)], [content, *families, research, *techs])

                # A closed folder hides only its own items, and still shows that one of them has a change.
                screen.select_row(content)
                self.assertEqual([row[1] for row in screen._tree_rows()], [content, research, *techs])
                self.assertEqual(screen.item, families[0])
                self.assertFalse(screen.item_rows[content].unsaved)
                screen.type_value(screen.value_rows()[0].path, "5")
                self.assertTrue(screen.item_rows[content].unsaved)
                self.assertEqual(screen.item_rows[content].text_color, mod_maker.CHANGED_COLOR)
                self.assertFalse(screen.is_unsaved(research, category))
                screen.draw(self.surface)

                # The search shows matches in closed folders, and an item that opens also opens its folder.
                screen.search.set_text(families[0])
                self.assertIn(families[0], screen.item_rows)
                screen.search.set_text("")
                screen.select_item(techs[0])
                self.assertNotIn(families[0], screen.item_rows)
                screen.select_item(families[0])
                self.assertIn(families[0], screen.item_rows)

    def test_units_with_shared_stats_have_a_folder_inside_the_units(self):
        screen = self.open(category="units")
        for base in {variant.base for variant in unit_variants.VARIANTS.values()}:
            with self.subTest(base=base):
                folder = mod_maker.ListFolder("units", base)
                rows = {key: (depth, is_open) for _label, key, depth, is_open in screen._tree_rows()}
                units = unit_variants.unit_group(base)
                self.assertEqual([key for _label, key in screen._folder_items(folder)], units)
                self.assertEqual({rows[unit][0] for unit in units}, {rows[folder][0] + 1})
                # A closed folder shows that one of its units has a change, and it opens for a unit inside it.
                screen.select_row(folder)
                self.assertFalse({key for _label, key, _depth, _is_open in screen._tree_rows()} & set(units))
                screen.set_change(("units", units[-1], "health"), {"set": 5})
                self.assertTrue(screen.item_rows[folder].unsaved)
                screen.draw(self.surface)
                screen.select_item("Cavalry")
                screen.select_item(units[-1])
                self.assertIn(units[-1], screen.item_rows)

    def test_the_name_of_one_level_opens_its_family(self):
        family, members = next((family, names) for family, names in self.open(category="units")._members().items() if len(names) > 1)
        self.assertEqual(self.open(category="units", item=members[1]).item, family)

    def test_hand_made_changes_of_one_level_survive_a_save(self):
        name = next(iter(queries.read_shipped_json("unit_library")))
        change = {name: {"health": {"add": 7}}}
        write_mod_file(self.mod_id, "data/units.json", change)
        self.assertTrue(self.open(category="units").save())
        self.assertEqual(self.data_file("units"), change)

    def test_the_fields_on_the_screen_edit_the_mod(self):
        screen = self.open(category=mod_changes.RULES_FILE)
        fields = [el for el in screen.elements if isinstance(el, TextField) and el is not screen.search]
        rows = screen.value_rows()
        self.assertTrue(fields)
        fields[0].set_text("1.5.")
        self.assertIsNone(screen.change_at(rows[0].path))
        fields[0].set_text("0.25")
        self.assertEqual(screen.change_at(rows[0].path), {"set": 0.25})
        self.press(screen, "Reset")
        self.assertEqual(screen.data, {})

    def test_removing_the_last_change_removes_its_data_file(self):
        rule = next(iter(mod_changes.RULES))
        screen = self.open(category=mod_changes.RULES_FILE)
        screen.type_value((mod_changes.RULES_FILE, rule), "1")
        self.assertTrue(screen.save())
        self.assertIsNotNone(self.data_file("rules"))
        screen.reset_value((mod_changes.RULES_FILE, rule))
        self.assertTrue(screen.save())
        self.assertIsNone(self.data_file("rules"))

    def test_hand_made_details_and_combined_changes_survive_a_save(self):
        change = {"multiply": 2, "add": 1}
        rule = next(iter(mod_changes.RULES))
        write_mod_file(self.mod_id, "mod.json", {"sandbox": "on", "note": "keep"})
        write_mod_file(self.mod_id, "data/rules.json", {rule: change})
        screen = self.open(category=mod_changes.RULES_FILE)
        screen.next_operation((mod_changes.RULES_FILE, next(name for name in mod_changes.RULES if name != rule)))
        self.assertTrue(screen.save())
        self.assertEqual(self.data_file("rules"), {rule: change})
        manifest = mod_loader.read_mod(mod_loader.mod_path(self.mod_id)).manifest
        self.assertEqual((manifest["sandbox"], manifest["note"]), ("on", "keep"))

    def test_back_asks_before_it_discards_changes(self):
        screen = self.open(category=mod_changes.RULES_FILE)
        screen.type_value((mod_changes.RULES_FILE, next(iter(mod_changes.RULES))), "1")
        for answer in (False, True):
            with self.subTest(answer=answer), mock.patch.object(dialogs, "ask_yes_no", lambda *args, **options: args[2](answer)):
                screen.exit_screen()
                self.assertEqual(screen.done, answer)
        self.assertIsNone(self.data_file("rules"))

    def test_tabs_items_and_buttons_follow_the_draft_while_the_player_types(self):
        screen = self.open(category=mod_changes.RULES_FILE)
        field = next(el for el in screen.elements if isinstance(el, TextField) and el is not screen.search)
        controls = {label: next(el for el in screen.elements if getattr(el, "text", None) == label)
                    for label in ("Save", "Reset", mod_maker.CATEGORIES[mod_changes.RULES_FILE].label, screen.item)}
        *buttons, tab, item = controls.values()

        def shown():
            self.assertIn(field, screen.elements)
            return ([button.disabled for button in buttons], *((row.text_color == mod_maker.CHANGED_COLOR, row.unsaved)
                                                               for row in (tab, item)))

        unchanged, changed = ([True, True], (False, False), (False, False)), ([False, False], (True, True), (True, True))
        self.assertEqual(shown(), unchanged)
        field.set_text("0.25")
        self.assertEqual(shown(), changed)
        field.set_text("")
        self.assertEqual(shown(), unchanged)

        field.set_text("0.25")
        self.assertTrue(screen.save())
        save, reset = (next(el for el in screen.elements if getattr(el, "text", None) == label) for label in ("Save", "Reset"))
        self.assertEqual((save.disabled, reset.disabled), (True, False))
        # The mod still changes the item, but nothing waits for Save.
        for row in (screen._tabs[mod_changes.RULES_FILE], screen.item_rows[screen.item]):
            self.assertEqual((row.text_color, row.unsaved), (mod_maker.CHANGED_COLOR, False))

    def test_each_tab_shows_its_own_unsaved_changes(self):
        screen = self.open()
        screen._set_detail("author", "Someone")
        screen.files["images/Stack.png"] = "new.png"
        screen.files["sounds/New.wav"] = "new.wav"
        screen.show_changes()
        self.assertEqual({key for key, tab in screen._tabs.items() if tab.unsaved}, {"details", "art", "sounds"})

    def keep_items(self, screen, category, count):
        """Open some items of a category so that each one keeps its tab. Returns the items."""
        screen.select_category(category)
        items = [item for _label, item in screen.items()][:count]
        for item in items:
            screen.select_item(item)
            screen.active_tab.is_preview = False
        return items

    def test_the_next_item_replaces_a_tab_until_a_double_click_or_a_change_keeps_it(self):
        screen = self.open()
        self.assertEqual(self.names(screen), [])
        screen.select_category("units")
        first, second, third, fourth = [item for _label, item in screen.items()][:4]
        self.assertEqual(self.names(screen), [first])
        time = FileBrowserScreen.DOUBLE_CLICK_MS * 10
        with mock.patch.object(pygame.time, "get_ticks", side_effect=lambda: time):
            screen.select_row(second)
            self.assertEqual(self.names(screen), [second])
            # Two slow clicks are not a double click.
            time += FileBrowserScreen.DOUBLE_CLICK_MS + 1
            screen.select_row(second)
            time += FileBrowserScreen.DOUBLE_CLICK_MS + 1
            screen.select_row(third)
            screen.select_row(third)
            screen.select_row(fourth)
        self.assertEqual(self.names(screen), [third, fourth])

        row = screen.value_rows()[0]
        screen.type_value(row.path, "5")
        self.assertFalse(screen.active_tab.is_preview)
        self.assertEqual([row.unsaved for row in screen.editor_tab_rows], [False, True])
        screen.select_category("buildings")
        self.assertEqual(self.names(screen)[:2], [third, fourth])
        self.assertEqual(len(screen.editor_tabs), 3)

    def test_the_tabs_go_between_categories_and_keep_the_place(self):
        screen = self.open()
        units = self.keep_items(screen, "units", 2)
        screen.pane("values").value = -50
        buildings = self.keep_items(screen, "buildings", 2)
        self.assertEqual(self.names(screen), units + buildings)
        self.assertEqual(screen.pane("values").value, 0)
        screen.draw(self.surface)

        self.click(screen, (screen.editor_tab_rows[1].rect.x + 5, screen.editor_tab_rows[1].rect.centery))
        self.assertEqual((screen.category, screen.item, screen.pane("values").value), ("units", units[1], -50))
        self.assertIn(screen.item, screen.item_rows)
        # The left tabs return to the item that the player used last there.
        screen.click_tab(screen.editor_tabs[2])
        screen.select_category("units")
        self.assertEqual(screen.item, units[1])
        screen.select_category("buildings")
        self.assertEqual(screen.item, buildings[0])
        screen.select_category("details")
        self.assertIsNone(screen.active_tab)
        self.assertEqual(len(screen.editor_tab_rows), 4)
        screen.draw(self.surface)

    def test_a_closed_tab_keeps_its_changes_and_the_last_used_tab_opens(self):
        screen = self.open()
        units = self.keep_items(screen, "units", 3)
        screen.type_value(screen.value_rows()[0].path, "5")
        rows = screen.editor_tab_rows
        # Only a press and a release on the cross close the tab.
        self.click(screen, rows[2].cross_rect.center, up=(rows[2].rect.x + 5, rows[2].rect.centery))
        self.assertEqual(self.names(screen), units)
        self.click(screen, rows[2].cross_rect.center)
        self.assertEqual((self.names(screen), screen.item), (units[:2], units[1]))
        self.assertTrue(screen.has_unsaved_changes())
        # The middle button closes a tab that is not open, and the open one stays.
        self.click(screen, (screen.editor_tab_rows[0].rect.x + 5, screen.editor_tab_rows[0].rect.centery), button=2)
        self.assertEqual((self.names(screen), screen.item), (units[1:2], units[1]))
        self.click(screen, screen.editor_tab_rows[0].cross_rect.center)
        self.assertEqual((self.names(screen), screen.category, screen.item), ([], "details", None))
        screen.draw(self.surface)
        self.assertTrue(screen.save())
        self.assertIn(units[2], self.data_file("units"))

    def test_a_long_row_of_tabs_scrolls_to_the_open_one(self):
        screen = self.open()
        items = self.keep_items(screen, "units", 20)
        area = screen.editor_tabs_rect
        last = screen.editor_tab_rows[-1]
        self.assertTrue(area.contains(last.rect))
        self.assertFalse(area.colliderect(screen.editor_tab_rows[0].rect))
        with mock.patch.object(pygame.mouse, "get_pos", return_value=area.center):
            for _step in range(100):
                screen.handle_events([pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=1)])
        self.assertTrue(area.contains(screen.editor_tab_rows[0].rect))
        self.assertEqual(screen.item, items[-1])
        # A drag moves the row and is not a click.
        value, start = screen.pane("editor_tabs").value, area.center
        with mock.patch.object(pygame.mouse, "get_pos", return_value=start):
            screen.handle_events([pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=start),
                                  pygame.event.Event(pygame.MOUSEMOTION, pos=(start[0] - 60, start[1]), rel=(-60, 0), buttons=(1, 0, 0)),
                                  pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=(start[0] - 60, start[1]))])
        self.assertLess(screen.pane("editor_tabs").value, value)
        self.assertEqual((screen.item, self.names(screen)), (items[-1], items))
        # Closed tabs leave no empty space at the right.
        for tab in screen.editor_tabs[1:]:
            screen.close_tab(tab)
        self.assertEqual(screen.pane("editor_tabs").value, 0)

    def test_the_areas_of_the_screen_do_not_overlap(self):
        screen = self.open()
        for category in mod_maker.CATEGORIES:
            screen.select_category(category)
            areas = [screen.tabs_rect, screen.editor_rect, screen.status_rect]
            if screen.editor_tabs:
                areas.append(screen.editor_tabs_rect)
            if category != "details":
                areas.append(screen.list_rect)
            with self.subTest(category=category):
                self.assertEqual([area.collidelistall(areas) for area in areas], [[index] for index in range(len(areas))])
                for name, pane in screen.pane_rects().items():
                    area = {"items": screen.list_rect, "editor_tabs": screen.editor_tabs_rect}.get(name, screen.editor_rect)
                    self.assertTrue(area.contains(pane))

    def press_save_keys(self, screen, mod=pygame.KMOD_LCTRL):
        screen.handle_events([pygame.event.Event(pygame.KEYDOWN, key=pygame.K_s, mod=mod, unicode="\x13")])

    def test_the_save_keys_save_and_the_player_continues_to_type(self):
        screen = self.open()
        with mock.patch.object(screen, "save") as save:
            self.press_save_keys(screen)
            save.assert_not_called()
        field = [el for el in screen.elements if isinstance(el, TextField)][-1]
        field.active = True
        for event in ({"key": pygame.K_a, "unicode": "a"}, {"key": pygame.K_b, "unicode": "b"}, {"key": pygame.K_LEFT, "unicode": ""}):
            screen.handle_events([pygame.event.Event(pygame.KEYDOWN, mod=0, **event)])
        # AltGr reports Ctrl and Alt.
        self.press_save_keys(screen, pygame.KMOD_LCTRL | pygame.KMOD_RALT)
        self.assertTrue(screen.has_unsaved_changes())
        self.press_save_keys(screen)
        self.assertFalse(screen.has_unsaved_changes())
        screen.handle_events([pygame.event.Event(pygame.KEYDOWN, key=pygame.K_c, mod=0, unicode="c")])
        self.assertEqual(screen.manifest["description"], "acb")

        # A value field, and a name that also renames the folder.
        screen.manifest["name"] = "New Name"
        screen.select_category("units")
        field = next(el for el in screen.elements if isinstance(el, TextField) and el is not screen.search)
        field.active = True
        for text in "12":
            screen.handle_events([pygame.event.Event(pygame.KEYDOWN, key=ord(text), mod=0, unicode=text)])
            self.press_save_keys(screen)
        self.assertEqual(screen.change_at(screen.value_rows()[0].path), {"set": 12})
        self.assertEqual((self.folders(), screen.has_unsaved_changes()), (["New Name"], False))

    def test_save_waits_for_a_change_of_the_details(self):
        screen = self.open()
        save = next(el for el in screen.elements if getattr(el, "text", None) == "Save")
        field = next(el for el in screen.elements if isinstance(el, TextField))
        name = field.text
        for text, disabled in (("Another Name", False), (name, True)):
            field.set_text(text)
            self.assertEqual(save.disabled, disabled)

    def test_edit_and_back_go_between_the_mods_screen_and_the_mod_maker(self):
        mods, maker = self.controller.states["MODS"], self.controller.states["MOD_MAKER"]
        for screen in (mods, maker):
            self.addCleanup(setattr, screen, "done", False)
        other = mod_loader.create_mod("Another Mod")
        mods.on_enter(self.controller, None)
        self.assertNotEqual(mods.selected_entry.name, self.mod_id)
        mods.select_entry(next(entry for entry in mods.entries if entry.name == self.mod_id))
        with mock.patch.object(mod_maker, "_open_mod", None):
            self.press(mods, "Edit")
            self.assertEqual((mods.done, mods.next_state), (True, "MOD_MAKER"))
            maker.on_enter(self.controller, mods)
        self.assertEqual((maker.mod.id, maker.map_screen), (self.mod_id, None))
        maker.exit_screen()
        self.assertEqual((maker.done, maker.next_state), (True, "MODS"))
        mods.select_entry(next(entry for entry in mods.entries if entry.name == other))
        mods.on_enter(self.controller, maker)
        self.assertEqual(mods.selected_entry.name, self.mod_id)

    def test_settings_and_music_return_to_the_same_draft(self):
        mods, maker = self.controller.states["MODS"], self.controller.states["MOD_MAKER"]
        with mock.patch.object(mod_maker, "_open_mod", self.mod_id):
            maker.on_enter(self.controller, mods)
        maker.show("code")
        maker.page.new_file("main")
        field = maker.page.field
        field.apply_edit("MINE = 1\n", 3)
        opened = []
        # The buttons with only an icon.
        for index in range(2):
            button = [el for el in maker.elements if isinstance(el, Button) and not el.text][index]
            button.callback()
            overlay = modal_stack.active()
            opened.append(overlay.screen)
            overlay.draw(self.surface)
            if overlay.screen is self.controller.states["SETTINGS"]:
                # Its own screens open in the same place.
                overlay.screen.go_to("KEYBINDS")
                overlay.update()
                overlay.screen.exit_screen()
                overlay.update()
            overlay.screen.exit_screen()
            overlay.update()
            self.assertIsNone(modal_stack.active())
            self.assertFalse(maker.done or overlay.screen.done)
            self.assertIs(maker.page.field, field)
            self.assertEqual((field.text, maker.has_unsaved_changes()), ("MINE = 1\n", True))
            maker.draw(self.surface)
        self.assertCountEqual(opened, [self.controller.states["SETTINGS"], self.controller.states["MUSIC_PLAYER"]])

    def test_a_mod_needs_a_name(self):
        screen = self.open()
        screen.manifest["name"] = "  "
        with mock.patch.object(dialogs, "show_error") as show_error:
            self.assertFalse(screen.save())
        show_error.assert_called_once()

    def folders(self):
        return mod_loader.mod_folders()

    def test_the_folder_of_a_new_mod_has_its_exact_name(self):
        for name in ("Flame Tank!", "Ünï v1.2"):
            self.assertEqual(mod_loader.create_mod(name), name)
        self.assertEqual(self.folders(), ["Flame Tank!", "My Mod", "Ünï v1.2"])

    def test_names_that_are_used_or_cannot_be_folders_are_refused(self):
        before = self.folders()
        for name in ("My Mod", "my mod", "", " ", "../..", "a/b", "a:b", ".hidden", "end.", "CON", "enabled_mods.json"):
            mod_loader.set_mod_enabled("My Mod", False)
            with self.subTest(name=name), self.assertRaises(modding.ModError):
                mod_loader.create_mod(name)
        self.assertEqual(self.folders(), before)

    def test_a_refused_name_returns_to_the_typed_text(self):
        typed = []

        def ask_string(_title, _text, done, initial="", **_options):
            typed.append(initial)
            if len(typed) == 1:
                done("my mod")

        with mock.patch.object(dialogs, "ask_string", ask_string), mock.patch.object(dialogs, "show_error") as show_error:
            mod_maker.create_mod(self.controller.states["MODS"])
        show_error.assert_called_once()
        self.assertEqual(typed, ["", "my mod"])

    def test_save_renames_the_folder_and_keeps_the_settings_and_every_file(self):
        write_mod_file(self.mod_id, "code/main.py", "VALUE = 1\n")
        write_mod_file(self.mod_id, "assets/images/Stack.png", "")
        mod_loader.set_mod_enabled(self.mod_id, True)
        screen = self.open(category="code")
        rule = next(iter(mod_changes.RULES))
        screen.set_change((mod_changes.RULES_FILE, rule), {"set": 1})
        screen.manifest["name"] = " New Name "
        self.assertTrue(screen.save())

        self.assertEqual(self.folders(), ["New Name"])
        self.assertEqual((mod_loader.is_mod_enabled("New Name"), mod_loader.is_mod_enabled("My Mod")), (True, False))
        mod = mod_loader.read_mod(mod_loader.mod_path("New Name"))
        self.assertEqual((mod.data, list(mod.assets), mod.manifest["old_names"]),
                         ({"rules": {rule: {"set": 1}}}, ["images/Stack.png"], ["My Mod"]))
        self.assertEqual((screen.mod.id, screen.item, screen.has_unsaved_changes()), ("New Name", mod.code_files[0], False))
        screen.draw(self.surface)

        # A name with other capital letters is the same mod, so it can change to that.
        screen.manifest["name"] = "NEW name"
        self.assertTrue(screen.save())
        self.assertEqual(self.folders(), ["NEW name"])

    def test_save_refuses_the_name_of_another_mod(self):
        mod_loader.create_mod("Other")
        screen = self.open()
        screen.manifest["name"] = "other"
        with mock.patch.object(dialogs, "show_error") as show_error:
            self.assertFalse(screen.save())
        show_error.assert_called_once()
        self.assertEqual(self.folders(), ["My Mod", "Other"])

    def test_the_folder_name_is_the_name_of_a_mod_whatever_mod_json_contains(self):
        write_mod_file("empty", "mod.json", {})
        write_mod_file("folder", "mod.json", {"name": "Other Name"})
        for mod_id in ("empty", "folder"):
            mod = mod_loader.read_mod(mod_loader.mod_path(mod_id))
            self.assertEqual((mod.error, mod.name), (None, mod_id))
        maker = self.controller.states["MOD_MAKER"]
        maker.open("folder")
        self.assertEqual(maker.manifest["name"], "folder")
        self.assertTrue(maker.save())
        self.assertEqual(self.controller.states["MOD_MAKER"].mod.name, "folder")


class NewItemEditorTests(ModMakerScreenTestCase):
    """The player adds a unit or building, and changes its levels, research, and image."""

    @staticmethod
    def family(category, levels):
        return next(family for family, found in mod_items.families(category).items()
                    if len(found) >= levels and found[0].tech and not found[0].gate and found[0].tech not in queries.c.DATED_UNIT_RESEARCH_TRACKS)

    def test_the_button_asks_for_a_name_and_an_original(self):
        for category in mod_maker_items.KINDS:
            with self.subTest(category=category):
                family = self.family(category, 3)
                second = mod_items.families(category)[family][1].name
                screen = self.open(category=category)
                answers = iter([family, second])
                with mock.patch.object(mod_maker_items.dialogs, "ask_string", lambda _title, _text, on_result, **_options: on_result(" Probe Item ")), \
                     mock.patch.object(mod_maker_items.pickers, "open_listbox_selector",
                                       lambda _screen, _title, _prompt, _items, on_pick, **_options: on_pick(next(answers))):
                    self.press(screen, f"New {mod_maker_items.KINDS[category][0]}")
                self.assertEqual(screen.item, "Probe Item")
                self.assertEqual(screen.data[category], {"Probe Item": {"based_on": second}})
                screen.draw(self.surface)

    def test_a_used_name_shows_a_message_and_the_typed_text_returns(self):
        screen = self.open(category="units")
        used = next(iter(mod_items.families("units")))
        with mock.patch.object(mod_maker_items.dialogs, "ask_string", side_effect=[None, None]) as ask, \
             mock.patch.object(mod_maker_items.dialogs, "show_error") as error:
            self.press(screen, "New Unit")
            ask.call_args.args[2](used)
        self.assertEqual(ask.call_args.kwargs["initial"], used)
        error.assert_called_once()
        self.assertFalse(screen.has_unsaved_changes())

    def test_levels_values_and_research_of_a_new_item_reach_the_game(self):
        turn_on(self.mod_id)
        family = self.family("units", 2)
        base = [queries.read_shipped_json("unit_library")[level.name]["health"] for level in mod_items.families("units")[family][:2]]
        screen = self.open(category="units")
        mod_maker_items.add_item(screen, "units", "Probe Tank", family)
        screen.type_levels("2")
        screen.type_levels("0")
        self.assertTrue(screen.problem())
        screen.type_levels("2")
        self.assertFalse(screen.problem())
        path = ("units", "Probe Tank", "health")
        screen.type_value(path, "10")
        screen.next_operation(path)
        screen.next_operation(path)
        screen.show_level("Probe Tank II")
        screen.type_value(("units", "Probe Tank II", "health"), "4")
        screen.draw(self.surface)
        self.assertTrue(screen.save())
        library = queries.get_unit_library()
        self.assertEqual([library[f"Probe Tank {number}"]["health"] for number in ("I", "II")], [base[0] + 10, 4])

        # A level that goes away takes its changes with it.
        screen.show_level("")
        screen.type_levels("1")
        self.assertTrue(screen.save())
        self.assertEqual(set(self.data_file("units")), {"Probe Tank"})

        # The research goes away with the item's own research.
        screen.type_value(("research", "probe_tank", "cost"), "5")
        screen.set_own_research(False)
        screen.draw(self.surface)
        self.assertTrue(screen.save())
        self.assertIsNone(self.data_file("research"))
        self.assertNotIn("probe_tank", queries.get_tech_tree())

        mod_maker_items.delete_item(screen, "Probe Tank")
        screen.draw(self.surface)
        self.assertTrue(screen.save())
        self.assertIsNone(self.data_file("units"))
        self.assertNotIn("Probe Tank I", queries.get_unit_library())

    def test_an_item_with_a_mistake_opens_and_can_be_deleted(self):
        write_mod_file(self.mod_id, "data/units.json", {"Probe Tank": {"based_on": "No Such Unit"}})
        screen = self.open(category="units", item="Probe Tank")
        screen.draw(self.surface)
        self.assertTrue(screen.problem())
        with mock.patch.object(mod_maker_items.dialogs, "ask_yes_no", lambda _title, _text, on_result, **_options: on_result(True)):
            self.press(screen, "Delete")
        self.assertNotIn("units", screen.data)

    def type_name(self, screen, name):
        """Replace the selected name in the row, and press Enter."""
        for key, char in (*((pygame.K_UNKNOWN, char) for char in name), (pygame.K_RETURN, "")):
            screen.handle_events([pygame.event.Event(pygame.KEYDOWN, key=key, mod=0, unicode=char)])

    def test_the_cross_deletes_a_new_item_and_the_open_item_stays(self):
        for category in mod_maker_items.KINDS:
            with self.subTest(category=category):
                screen = self.open(category=category)
                for name in ("Probe One", "Probe Two"):
                    mod_maker_items.add_item(screen, category, name, self.family(category, 1))
                # Only the new items show, so that no scroll hides them.
                screen.search.set_text("Probe")
                screen.draw(self.surface)
                with mock.patch.object(dialogs, "ask_yes_no", side_effect=lambda _title, _text, done, **_options: done(True)) as ask_yes_no:
                    self.click(screen, screen.item_rows["Probe One"].cross_rect.center, button=3)
                    ask_yes_no.assert_not_called()
                    self.click(screen, screen.item_rows["Probe One"].cross_rect.center)
                    ask_yes_no.assert_called_once()
                self.assertEqual((set(screen.data[category]), screen.item), ({"Probe Two"}, "Probe Two"))
                # The player can only delete and rename what the mod itself adds.
                screen.search.set_text("")
                self.assertFalse(any(isinstance(row, mod_maker_list.OwnRow) for key, row in screen.item_rows.items() if key != "Probe Two"))

    def test_a_click_on_the_name_of_an_open_new_item_renames_it(self):
        for category in mod_maker_items.KINDS:
            with self.subTest(category=category):
                screen = self.open(category=category)
                for name in ("Probe One", "Probe Two"):
                    mod_maker_items.add_item(screen, category, name, self.family(category, 1))
                screen.search.set_text("Probe")
                self.click(screen, screen.item_rows["Probe One"].name_rect.center)
                self.assertEqual((screen.item, screen.name_edit.is_active), ("Probe One", False))
                screen.name_edit._last_click = None, 0
                self.click(screen, screen.item_rows["Probe One"].name_rect.center)
                self.assertTrue(screen.name_edit.is_active)
                screen.draw(self.surface)
                with mock.patch.object(dialogs, "show_error") as show_error:
                    self.type_name(screen, "Probe Two")
                    show_error.assert_called_once()
                self.type_name(screen, " B")
                self.assertEqual((list(screen.data[category]), screen.item), (["Probe Two B", "Probe Two"], "Probe Two B"))
                self.assertIn("Probe Two B", self.names(screen))
                self.assertNotIn("Probe One", self.names(screen))
                screen.draw(self.surface)

    def test_a_renamed_item_keeps_its_levels_research_and_image(self):
        turn_on(self.mod_id)
        screen = self.open(category="units")
        mod_maker_items.add_item(screen, "units", "Probe Tank", self.family("units", 2))
        screen.type_levels("2")
        screen.set_image(pygame.Surface((12, 9), pygame.SRCALPHA))
        screen.type_value(("units", "Probe Tank II", "health"), "4")
        screen.type_value(("research", "probe_tank", "cost"), "5")
        screen.set_change(("research_display", "probe_tank", "row"), 1)
        self.assertTrue(screen.save())
        before = {name: self.data_file(name) for name in ("units", "research", "research_display")}
        image = lambda name: os.path.join(mod_loader.mod_path(self.mod_id), "assets", *mod_maker_items.image_name("units", name).split("/"))

        screen.show_level("Probe Tank II")
        # Only other capital letters, and then another name.
        for old, new in (("Probe Tank", "Probe tank"), ("Probe tank", "Sample Tank")):
            self.assertTrue(mod_maker_items.rename_item(screen, old, new))
            self.assertEqual((screen.item, screen.level), (new, f"{new} II"))
            self.assertTrue(screen.has_unsaved_changes())
            self.assertTrue(screen.save())
            self.assertFalse(screen.has_unsaved_changes())
            self.assertEqual([name for name in os.listdir(os.path.dirname(image(new)))], [os.path.basename(image(new))])
        self.assertEqual(self.data_file("units"), {"Sample Tank": before["units"]["Probe Tank"], "Sample Tank II": before["units"]["Probe Tank II"]})
        for name in ("research", "research_display"):
            self.assertEqual(self.data_file(name), {"sample_tank": before[name]["probe_tank"]})
        library = queries.get_unit_library()
        self.assertEqual((library["Sample Tank II"]["health"], "Probe Tank I" in library), (4, False))
        self.assertIsNone(mod_loader.read_mod(screen.mod.path).error)

        # The old name before Save leaves nothing to save.
        mod_maker_items.rename_item(screen, "Sample Tank", "Other Tank")
        mod_maker_items.rename_item(screen, "Other Tank", "Sample Tank")
        self.assertFalse(screen.has_unsaved_changes())

    def test_two_items_can_swap_their_names_and_images(self):
        screen = self.open(category="units")
        colors = {"Probe One": (200, 0, 0), "Probe Two": (0, 0, 200)}
        for name, color in colors.items():
            mod_maker_items.add_item(screen, "units", name, self.family("units", 1))
            image = pygame.Surface((4, 4), pygame.SRCALPHA)
            image.fill(color)
            screen.set_image(image)
        self.assertTrue(screen.save())
        for old, new in (("Probe One", "Probe"), ("Probe Two", "Probe One"), ("Probe", "Probe Two")):
            self.assertTrue(mod_maker_items.rename_item(screen, old, new))
        shown = lambda: [tuple(screen.content.image("units", name).get_at((1, 1)))[:3] for name in colors]
        swapped = [colors["Probe Two"], colors["Probe One"]]
        self.assertEqual(shown(), swapped)
        self.assertTrue(screen.save())
        self.assertEqual(shown(), swapped)
        screen = self.open(category="units")
        self.assertEqual(shown(), swapped)

    def test_a_new_name_can_correct_an_item(self):
        write_mod_file(self.mod_id, "data/units.json", {"Probe Tank II": {"based_on": self.family("units", 1)}})
        screen = self.open(category="units", item="Probe Tank II")
        self.assertTrue(screen.problem())
        self.assertTrue(mod_maker_items.rename_item(screen, "Probe Tank II", "Probe Tank"))
        self.assertIsNone(screen.problem())
        self.assertEqual(set(screen.data["units"]), {"Probe Tank"})

    def test_the_image_of_a_new_item_is_saved_with_the_mod(self):
        for category in mod_maker_items.KINDS:
            with self.subTest(category=category):
                screen = self.open(category=category)
                mod_maker_items.add_item(screen, category, "Probe Item", self.family(category, 1))
                screen.set_image(pygame.Surface((12, 9), pygame.SRCALPHA))
                screen.draw(self.surface)
                self.assertTrue(screen.save())
                path = os.path.join(mod_loader.mod_path(self.mod_id), "assets", *mod_maker_items.image_name(category, "Probe Item").split("/"))
                self.assertTrue(os.path.exists(path))
                mod_maker_items.delete_item(screen, "Probe Item")
                self.assertTrue(screen.save())
                self.assertFalse(os.path.exists(path))

    def test_one_level_of_the_games_own_unit_can_change(self):
        family, members = next((family, names) for family, names in self.open(category="units")._members().items() if len(names) > 1)
        screen = self.open(category="units", item=family)
        screen.show_level(members[1])
        screen.type_value(("units", members[1], "health"), "9")
        screen.show_level("")
        health = next(row for row in screen.value_rows() if row.path == ("units", family, "health"))
        self.assertEqual(screen.new_values(health)[1], 9)
        self.assertTrue(screen.save())
        self.assertEqual(self.data_file("units"), {members[1]: {"health": {"set": 9}}})

    def open_formula(self, category="units", field="health"):
        """(screen, item, path) with the open, empty formula of an item with levels and research."""
        screen = self.open(category=category)
        item = next(name for name, levels in screen._members().items()
                    if len(levels) > 2 and screen.content.techs(category, name) and field in queries.read_shipped_json(f"{category[:-1]}_library")[levels[0]])
        screen.select_item(item)
        path = category, item, field
        while screen._operation(path) != mod_changes.FORMULA:
            screen.next_operation(path)
        return screen, item, path

    @staticmethod
    def clear_formula(screen):
        """Remove the formula of the game that the player starts from."""
        screen.formula._field.set_text("")

    @staticmethod
    def value_row(screen, path):
        return next(row for row in screen.value_rows() if row.path == path)

    @staticmethod
    def type_keys(screen, text="", key=0):
        for letter in text or ("",):
            screen.handle_events([pygame.event.Event(pygame.KEYDOWN, key=key, unicode=letter, mod=0)])

    def test_a_typed_formula_shows_the_values_that_the_game_gets(self):
        turn_on(self.mod_id)
        for category, field in (("units", "health"), ("buildings", "cost_materials")):
            with self.subTest(category=category):
                screen, item, path = self.open_formula(category, field)
                self.assertFalse(screen.has_change(self.value_row(screen, path)))
                self.clear_formula(screen)
                self.type_keys(screen, "first * 1.05 ^ level + year")
                self.assertIsNone(screen.problem())
                screen.draw(self.surface)
                # One level can still have its own value.
                level = screen.level_names()[1]
                screen.show_level(level)
                self.assertTrue(screen.has_change(self.value_row(screen, (category, level, field))))
                screen.type_value((category, level, field), "7")
                screen.show_level("")
                shown = screen.new_values(self.value_row(screen, path))
                self.assertTrue(screen.save())
                self.assertEqual(self.data_file(category)[item], {field: {"formula": "first * 1.05 ^ level + year"}})
                library = queries.get_unit_library() if category == "units" else queries.get_building_library()
                self.assertEqual([library[name][field] for name in screen.level_names()], shown)
                self.assertEqual(shown[1], 7)
                self.assertEqual(mod_changes.problems(self.mod_id), [])

    def test_every_example_works_for_every_value_with_levels(self):
        screen = self.open()
        for category in ("units", "buildings"):
            screen.select_category(category)
            item = max(screen._members(), key=lambda name: len(screen._members()[name]))
            screen.select_item(item)
            for row in screen.value_rows():
                if row.is_flag or not row.names:
                    continue
                for name, text in mod_maker_formula.EXAMPLES:
                    with self.subTest(item=item, row=row.label, example=name):
                        screen.set_formula(row.path, text)
                        self.assertEqual(len(screen.new_values(row)), len(row.values))
        screen, _item, path = self.open_formula()
        with mock.patch.object(mod_maker_formula.pickers, "open_listbox_selector") as picker:
            self.press(screen, "Examples")
        picker.call_args.args[4](mod_maker_formula.EXAMPLES[0][1])
        self.assertEqual(screen.change_at(path), {"formula": mod_maker_formula.EXAMPLES[0][1]})
        # The player continues in the field of the example.
        self.type_keys(screen, " + 1")
        self.assertEqual(screen.change_at(path), {"formula": mod_maker_formula.EXAMPLES[0][1] + " + 1"})

    def test_a_formula_starts_with_the_one_that_the_game_uses(self):
        """data/generators/recipes.py makes each value from a start and a growth for each stage."""
        for category in ("units", "buildings"):
            screen = self.open(category=category)
            for item, levels in screen._members().items():
                if len(levels) < 2:
                    continue
                screen.select_item(item)
                for row in screen.value_rows():
                    if row.names and not row.is_flag and not unit_variants.variant_formula(item, row.path[-1]):
                        with self.subTest(item=item, row=row.label):
                            screen.set_formula(row.path, formulas.game_formula(row.values))
                            self.assertEqual(screen.new_values(row), row.values)
                            # Other units can follow this one.
                            screen.reset_value(row.path)

        # It is not a change until the player edits it.
        screen, _item, path = self.open_formula()
        start = screen.formula._field.text
        self.assertEqual(start, formulas.game_formula(self.value_row(screen, path).values))
        self.assertFalse(screen.has_unsaved_changes())
        screen.draw(self.surface)
        self.type_keys(screen, " + 1")
        self.assertEqual(screen.change_at(path), {"formula": start + " + 1"})
        for _letter in " + 1":
            self.type_keys(screen, key=pygame.K_BACKSPACE)
        self.assertEqual(screen.formula._field.text, start)
        self.assertFalse(screen.has_unsaved_changes())

    def test_a_unit_shows_the_changes_of_the_unit_that_it_follows(self):
        turn_on(self.mod_id)
        family, variant = next(iter(unit_variants.VARIANTS.items()))
        stat, (source, *_rule) = next((stat, rule) for stat, rule in variant.stats.items() if rule[0] == "attack")
        screen, path = self.open(category="units", item=family), ("units", family, stat)
        self.assertFalse(screen.has_change(self.value_row(screen, path)))
        screen.select_item(variant.base)
        screen.set_formula(("units", variant.base, source), "game * 2 + level")
        screen.select_item(family)
        row = self.value_row(screen, path)
        self.assertTrue(screen.has_change(row))
        followed = screen.new_values(row)
        screen.draw(self.surface)

        # The formula starts with the rule of the unit, which is not a change.
        while screen._operation(path) != mod_changes.FORMULA:
            screen.next_operation(path)
        self.assertEqual(screen.formula._field.text, unit_variants.variant_formula(family, stat))
        self.assertIsNone(screen.change_at(path))
        self.assertEqual(screen.new_values(row), followed)
        self.type_keys(screen, " + 3")
        shown = screen.new_values(row)
        self.assertEqual(shown, [value + 3 for value in followed])
        screen.draw(self.surface)
        level = screen.level_names()[0]
        screen.show_level(level)
        self.assertEqual(screen.new_values(self.value_row(screen, ("units", level, stat))), shown[:1])
        screen.show_level("")
        self.assertTrue(screen.save())
        library = queries.get_unit_library()
        for row in screen.value_rows():
            # A value without its own number uses another value of the unit.
            if row.names and not row.game_text:
                self.assertEqual([mod_changes.field_value(library[name], row.path[-1]) for name in screen.level_names()],
                                 screen.new_values(row), row.label)
        self.assertEqual(mod_changes.problems(self.mod_id), [])

    def test_a_mistake_in_a_formula_stays_in_the_draft_and_shows_until_it_is_right(self):
        screen, _item, path = self.open_formula()
        self.clear_formula(screen)
        self.type_keys(screen, "(game")
        self.assertIn(")", screen.problem())
        with self.assertRaises(ValueError):
            screen.new_values(self.value_row(screen, path))
        screen.draw(self.surface)
        self.assertEqual(screen.change_at(path), {"formula": "(game"})
        self.type_keys(screen, ")")
        self.assertIsNone(screen.problem())
        self.assertEqual(screen.new_values(self.value_row(screen, path)), self.value_row(screen, path).values)

    def test_a_number_and_a_formula_come_back_when_the_operation_changes(self):
        screen, _item, path = self.open_formula()
        screen.reset_value(path)
        game = self.value_row(screen, path).values
        for operation, number in (("set", "50"), ("multiply", "2"), ("add", "-3")):
            with self.subTest(operation=operation):
                screen.reset_value(path)
                screen._operations[path] = operation
                screen.type_value(path, number)
                number_values = screen.new_values(self.value_row(screen, path))
                while screen._operation(path) != mod_changes.FORMULA:
                    screen.next_operation(path)
                kept = screen.change_at(path)["formula"]
                if operation == "add":
                    # The formula starts with the same result as the number.
                    self.assertEqual(screen.new_values(self.value_row(screen, path)), number_values)
                screen.formula.type(kept + " + 1")
                screen.next_operation(path)
                self.assertEqual(screen.change_at(path), {mod_changes.OPERATIONS[0]: float(number)})
                while screen._operation(path) != mod_changes.FORMULA:
                    screen.next_operation(path)
                self.assertEqual(screen.change_at(path), {"formula": kept + " + 1"})
        screen.reset_value(path)
        self.assertFalse(screen.has_unsaved_changes())
        self.assertEqual(self.value_row(screen, path).values, game)

    def test_the_formula_area_opens_and_closes_without_a_change_of_the_mod(self):
        screen, item, path = self.open_formula()
        self.clear_formula(screen)
        self.type_keys(screen, "game + 1")
        change = screen.change_at(path)

        def fields():
            return [element for element in screen.elements if isinstance(element, TextField) and element.text == "game + 1"]

        for close in (lambda: self.type_keys(screen, key=pygame.K_RETURN), lambda: self.press(screen, "Done"),
                      lambda: (screen.show("rules"), screen.show("units", item))):
            self.assertEqual(len(fields()), 1)
            self.assertTrue(fields()[0].active)
            close()
            screen.draw(self.surface)
            self.assertEqual(fields(), [])
            self.assertEqual(screen.change_at(path), change)
            screen.formula.open(path)
        # The page of the last value also has space for the area, and the page gets shorter again.
        rows = [row for row in screen.value_rows() if row.names and not row.is_flag]
        screen.formula.close()
        limit = screen.pane("values").limit
        while screen._operation(rows[-1].path) != mod_changes.FORMULA:
            screen.next_operation(rows[-1].path)
        self.assertTrue(screen.values_rect.contains(screen._formula_area[1]))
        self.assertLess(screen.pane("values").limit, limit)
        screen.pane("values").value = screen.pane("values").limit
        screen.formula.close()
        self.assertEqual(screen.pane("values").limit, limit)
        self.assertGreaterEqual(screen.pane("values").value, limit)

    def test_a_new_unit_with_its_own_research_can_use_a_formula(self):
        turn_on(self.mod_id)
        screen = self.open(category="units")
        mod_maker_items.add_item(screen, "units", "Probe Tank", self.family("units", 3))
        screen.type_levels("3")
        path = "units", "Probe Tank", "health"
        while screen._operation(path) != mod_changes.FORMULA:
            screen.next_operation(path)
        self.clear_formula(screen)
        self.type_keys(screen, "level * 1000 + year")
        shown = screen.new_values(self.value_row(screen, path))
        self.assertTrue(screen.save())
        library = queries.get_unit_library()
        self.assertEqual([library[name]["health"] for name in screen.level_names()], shown)
        self.assertEqual(mod_changes.problems(self.mod_id), [])
        # A unit with one level can have a formula too.
        screen.type_levels("1")
        screen.draw(self.surface)
        self.assertEqual(len(screen.new_values(self.value_row(screen, path))), 1)

    def test_a_unit_without_a_bombardment_attack_shows_that_it_uses_its_attack(self):
        screen, library = self.open(category="units"), queries.read_shipped_json("unit_library")
        found = set()
        for family, levels in screen._members().items():
            screen.select_item(family)
            row = next((row for row in screen.value_rows() if row.path[-1] == "bombard_attack"), None)
            if row is None:
                continue
            has_own = "bombard_attack" in library[levels[0]]
            found.add(has_own)
            with self.subTest(family=family):
                self.assertEqual(row.game_text, None if has_own else f"Same as normal {mod_changes.FIELD_LABELS['attack']}")
                if not has_own:
                    self.assertEqual(row.values, [library[name]["attack"] for name in levels])
        self.assertEqual(found, {True, False})

    def test_a_picked_unit_or_building_goes_into_the_formula(self):
        turn_on(self.mod_id)
        for category, field, other_field in (("units", "health", "attack"), ("buildings", "cost_materials", "cost_fuel")):
            with self.subTest(category=category):
                screen, item, path = self.open_formula(category, field)
                changes = screen.content.changes(mod_items.LIBRARIES[category])
                # A unit that follows this one cannot be in its formula.
                other = next(family for family in changes.families if family != item and family not in unit_variants.VARIANTS and {field, other_field} <= set(changes.stats(family)))
                word = formulas.word(other)

                def pick(stat):
                    with mock.patch.object(mod_maker_formula.pickers, "open_listbox_selector") as picker:
                        self.press(screen, f"Add {mod_maker_items.KINDS[category][0]}")
                        picker.call_args.args[4](other)
                        self.assertIn(stat, [value for _label, value in picker.call_args.args[3]])
                        picker.call_args.args[4](stat)

                # The first one replaces the formula of the game. The next one goes to the caret.
                pick(field)
                self.assertEqual(screen.change_at(path), {"formula": word})
                self.type_keys(screen, " + ")
                pick(other_field)
                self.type_keys(screen, " * 2")
                self.assertEqual(screen.change_at(path), {"formula": f"{word} + {word}_{other_field} * 2"})
                self.assertIsNone(screen.problem())
                screen.draw(self.surface)
                # The other one changes later, and the values follow it.
                before = screen.new_values(self.value_row(screen, path))
                screen.set_change((category, other, field), {"add": 1000})
                shown = screen.new_values(self.value_row(screen, path))
                self.assertEqual(shown, [value + 1000 for value in before])
                self.assertTrue(screen.save())
                library = queries.get_unit_library() if category == "units" else queries.get_building_library()
                self.assertEqual([library[name][field] for name in screen.level_names()], shown)
                # A circle is a mistake.
                screen.set_change((category, other, field), {"formula": formulas.word(item)})
                self.assertIn(word, screen.problem())

    def test_a_new_name_of_a_unit_reaches_the_formulas_that_use_it(self):
        screen = self.open(category="units")
        mod_maker_items.add_item(screen, "units", "Probe Tank", self.family("units", 3))
        cavalry, militia = ("units", "Cavalry", "health"), ("units", "Militia", "health")
        screen.set_change(cavalry, {"formula": "Probe_Tank + probe_tank_attack * light_tank"})
        screen.set_change(militia, {"formula": "probe_tank + ("})
        self.assertTrue(mod_maker_items.rename_item(screen, "Probe Tank", "New Tank"))
        self.assertEqual(screen.change_at(cavalry), {"formula": "new_tank + new_tank_attack * light_tank"})
        self.assertEqual(screen.change_at(militia), {"formula": "new_tank + ("})
        screen.select_item("Cavalry")
        self.assertIsNone(screen.problem())

    def test_research_and_single_levels_get_no_formula(self):
        screen, _item, path = self.open_formula()
        level = screen.level_names()[1]
        cases = [(path[0], level, path[2])]
        screen.show_level(level)
        tech = screen.content.techs("units", screen.item)[0]
        cases.append(("research", tech, "cost"))
        for case in cases:
            with self.subTest(path=case):
                found = set()
                for _step in range(5):
                    screen.next_operation(case)
                    found.add(screen._operation(case))
                self.assertEqual(found, set(mod_changes.OPERATIONS))
        # A mod made by hand can have a formula for one level. The page shows its result, and Reset removes it.
        screen.set_change(cases[0], {"formula": "level * 100"})
        screen.refresh_ui()
        screen.draw(self.surface)
        self.assertEqual(screen.new_values(self.value_row(screen, cases[0])), [200])
        screen.reset_value(cases[0])
        self.assertIsNone(screen.change_at(cases[0]))

    def test_the_list_of_levels_marks_each_one_with_its_own_change(self):
        screen = self.open(category="units")
        family = next(family for family in screen._members() if len(screen._members()[family]) > 2 and screen.content.techs("units", family))
        screen.select_item(family)
        tech, second = screen.content.techs("units", family)[0], screen.level_names()[1]

        def marked():
            with mock.patch.object(mod_maker.pickers, "_run_pygame_sub_screen") as run:
                screen.pick_level()
            picker = run.call_args.args[1]
            picker.draw(self.surface)
            normal = picker.row_color(screen.level_names()[2])
            return [value for _label, value in picker.items if picker.row_color(value) != normal]

        self.assertEqual(marked(), [])
        for path, expected in ((("units", second, "health"), [second]), (("units", family, "health"), [""]), (("research", tech, "cost"), [""])):
            with self.subTest(path=path):
                screen.set_change(path, {"set": 9})
                self.assertEqual(marked(), expected)
                screen.set_change(path, None)
                self.assertEqual(marked(), [])

        # The fields that make a new unit are not changed values.
        mod_maker_items.add_item(screen, "units", "Probe Tank", self.family("units", 3))
        screen.type_levels("3")
        self.assertEqual(marked(), [])

    def test_an_on_off_value_stores_only_a_difference(self):
        screen = self.open(category="units")
        library = queries.read_shipped_json("unit_library")
        family = next(family for family, names in screen._members().items() if library[names[0]].get("air_role"))
        screen.select_item(family)
        row = next(row for row in screen.value_rows() if row.is_flag)
        before = screen.new_values(row)[0]
        screen.toggle_flag(row)
        self.assertIs(screen.new_values(row)[0], not before)
        self.assertTrue(screen.has_unsaved_changes())
        screen.toggle_flag(row)
        self.assertFalse(screen.has_unsaved_changes())


class ResearchAppearanceTests(ModMakerScreenTestCase):
    """The preview of the research screen."""

    def setUp(self):
        super().setUp()
        self.screen = self.open(category="units")
        tree = queries.read_shipped_json("tech_tree")
        family = next(family for family, techs in mod_changes.research_items()["units"].items() if techs and family in self.screen._members()
                      and techs[0] not in queries.c.DATED_UNIT_RESEARCH_TRACKS and research_display.technology_row(techs[0]) is not None
                      and 2 < len(tree[techs[0]]["years"]) and tree[techs[0]]["years"][0] > queries.c.START_YEAR + 5
                      and tree[techs[0]]["years"][-1] < queries.c.END_YEAR - 5)
        self.screen.select_item(family)
        self.screen.toggle_research()
        self.view = self.screen.research_view
        self.tech = self.view.tech
        self.years = list(self.view.entry["years"])
        self.view.show_level(1)

    def mouse(self, kind, position, buttons=(1, 0, 0)):
        details = {"pos": position, "buttons": buttons, "rel": (0, 0)} if kind == pygame.MOUSEMOTION else {"pos": position, "button": 1}
        self.screen.handle_events([pygame.event.Event(kind, details)])

    def drag(self, start, distance, *, release=True):
        end = start[0] + distance[0], start[1] + distance[1]
        self.mouse(pygame.MOUSEBUTTONDOWN, start)
        self.mouse(pygame.MOUSEMOTION, end)
        if release:
            self.mouse(pygame.MOUSEBUTTONUP, end)

    def own_node(self, level=1):
        return next(node for node in self.view.nodes if node[:2] == (self.view.tech, level))

    def button(self):
        return self.view._placed(self.own_node())

    def open_all_levels(self, tech=None):
        """Open a research as the player does. It starts with all levels."""
        if tech:
            self.screen.show(*self.screen.content.item_with(tech))
        self.view.show_level(0)

    def level_rows(self):
        """{level: (label, color)} of the Level list. Level 0 is All Levels."""
        with mock.patch.object(mod_maker.pickers, "_run_pygame_sub_screen") as run:
            self.view.pick_level()
        shown = run.call_args.args[1]
        return {value: (label, shown.row_color(value)) for label, value in shown.items}

    def test_research_opens_with_all_levels(self):
        other = next(tech for tech, entry in queries.read_shipped_json("tech_tree").items() if tech != self.tech and len(entry["years"]) > 1)
        self.screen.show(*self.screen.content.item_with(other))
        self.assertTrue(self.view.shows_all_levels)
        self.assertEqual(next(iter(self.level_rows().values()))[0], "All Levels")
        self.assertIn("All Levels", [label for label, *_rest in self.screen._view_buttons()])
        self.assertFalse(self.screen.has_unsaved_changes())
        self.screen.draw(self.surface)

    def test_the_first_year_and_the_gap_move_every_level(self):
        self.open_all_levels()
        self.assertEqual(self.view.values()["first"], self.years[0])
        self.view.type_field("first", str(self.years[0] + 1))
        self.assertEqual(self.view.entry["years"], [year + 1 for year in self.years])
        self.view.type_field("gap", "1")
        wanted = [self.years[0] + 1 + level for level in range(len(self.years))]
        self.assertEqual((self.view.entry["years"], self.view.values()["gap"]), (wanted, 1))
        self.assertEqual({node.level for node in self.view.nodes if node.tech == self.tech}, set(range(1, len(self.years) + 1)))
        self.assertEqual([level for level, (_label, color) in self.level_rows().items() if color == "orange"], [0])
        self.screen.draw(self.surface)
        self.assertTrue(self.screen.save())
        self.assertEqual(self.data_file("research"), {self.tech: {"years": {"first": self.years[0] + 1, "gap": 1}}})
        # The saved mod gives the same years to the game and to a new Mod Maker.
        tree = queries.read_shipped_json("tech_tree")
        mod_changes.apply_changes("tech_tree", tree, [mod_loader.Mod("probe", "", data={"research": self.data_file("research")})])
        self.assertEqual(tree[self.tech]["years"], wanted)

    def test_the_games_own_values_leave_no_change(self):
        self.open_all_levels()
        own = self.view.values()
        # Research with uneven gaps shows none.
        for field in ("first", "gap") if own["gap"] else ("first",):
            self.view.type_field(field, str(own[field] + 1))
            self.assertTrue(self.view.is_changed())
            self.view.type_field(field, str(own[field]))
            self.assertFalse(self.view.is_changed(), field)

    def test_an_edited_level_keeps_its_year_and_is_named_when_it_does_not_fit(self):
        self.view.show_level(2)
        self.view.type_field("year", str(self.years[1] + 1))
        self.assertEqual([level for level, (_label, color) in self.level_rows().items() if color == "orange"], [2])
        self.open_all_levels()
        self.view.type_field("first", str(self.years[0] - 1))
        years = [self.years[0] - 1, self.years[1] + 1, *(year - 1 for year in self.years[2:])]
        self.assertEqual(self.view.entry["years"], years)
        for field, value in (("first", self.years[1] + 2), ("gap", 1)):
            with self.subTest(field=field):
                self.view.type_field(field, str(value))
                self.assertIn("level 2", self.screen.problem())
                self.assertEqual(self.view.entry["years"], years)

    def test_the_status_bar_counts_the_levels_after_the_timeline(self):
        self.open_all_levels()
        self.view.type_field("gap", str(queries.c.END_YEAR - self.years[0]))
        self.assertEqual(len(self.view.entry["years"]), 2)
        self.assertIn(str(len(self.years) - 2), self.screen.problem())
        self.screen.draw(self.surface)
        # The preview and the list keep every level.
        self.view.type_field("first", str(self.years[0] + 1))
        self.assertEqual(list(self.level_rows()), list(range(len(self.years) + 1)))
        self.assertEqual({node.level for node in self.view.nodes if node.tech == self.tech}, set(range(1, len(self.years) + 1)))
        self.screen.draw(self.surface)
        self.press(self.screen, "Reset")
        self.assertEqual((self.view.entry["years"], self.screen.problem()), (self.years, None))

    def test_levels_near_the_timeline_are_visible_and_far_ones_are_not(self):
        start, end, count = queries.c.START_YEAR, queries.c.END_YEAR, len(self.years)
        for year, scroll, near, far in ((end + 2 - count, -10 ** 9, count, None), (start - 1, 10 ** 9, 1, None), (start - 500, 10 ** 9, None, 1)):
            with self.subTest(year=year):
                self.open_all_levels()
                self.view.type_field("gap", "1")
                self.view.type_field("first", str(year))
                self.assertFalse(self.view._problem)
                self.view.scroll.value = scroll
                self.view._limit_scroll()
                self.screen.draw(self.surface)
                for level, is_visible in ((near, True), (far, False)):
                    if level:
                        self.assertEqual(self.view.preview_rect.colliderect(self.view._placed(self.own_node(level))), is_visible)

    def test_one_level_can_have_a_year_after_the_timeline(self):
        last = len(self.years)
        self.view.show_level(last)
        self.view.type_field("year", str(queries.c.END_YEAR + 1))
        self.assertEqual((self.view.level, self.view.values()["year"], self.view.entry["max_lvl"]), (last, queries.c.END_YEAR + 1, last - 1))
        self.view.type_field("year", str(self.years[-1]))
        self.assertEqual((self.view.entry["years"], self.screen.problem()), (self.years, None))

    def test_a_drag_moves_levels_out_of_the_timeline_and_back(self):
        self.open_all_levels()
        to_the_end = queries.c.END_YEAR - self.years[-1] + 1
        years = [year + to_the_end for year in self.years]
        node, start = self.own_node(), self.view._placed(self.own_node()).center
        far = start[0] + round(self.view._year_width * to_the_end), start[1]
        self.mouse(pygame.MOUSEBUTTONDOWN, start)
        self.mouse(pygame.MOUSEMOTION, far)
        self.assertEqual((self.view.entry["years"], self.view.years), (years[:-1], years))
        self.assertTrue(self.view.shows_all_levels)
        self.mouse(pygame.MOUSEMOTION, start)
        self.assertEqual((self.view.entry["years"], self.own_node().rect), (self.years, node.rect))
        self.mouse(pygame.MOUSEBUTTONUP, start)
        # A move after a typed first year changes that year.
        self.open_all_levels()
        self.view.type_field("first", str(self.years[0] + 2))
        self.drag(self.button().center, (round(-self.view._year_width * 2), 0))
        self.assertEqual(self.view.entry["years"], self.years)
        self.assertFalse(self.view.is_changed())

    def test_a_click_on_a_level_shows_only_that_level(self):
        self.open_all_levels()
        scroll = self.view.scroll.value
        node = next(node for node in self.view.nodes if node.tech == self.tech and node.level > 1
                    and self.view._node_at(self.view._placed(node).center) is node)
        self.drag(self.view._placed(node).center, (0, 0))
        self.assertEqual((self.view.shows_all_levels, self.view.level, self.view.scroll.value), (False, node.level, scroll))
        self.assertEqual(self.view.values()["year"], self.years[node.level - 1])

    def test_uneven_years_start_without_a_gap_and_a_typed_gap_makes_them_even(self):
        tree = queries.read_shipped_json("tech_tree")
        for tech in queries.c.DATED_UNIT_RESEARCH_TRACKS:
            with self.subTest(tech=tech):
                self.open_all_levels(tech)
                years = tree[tech]["years"]
                is_even = len({later - earlier for earlier, later in zip(years, years[1:])}) == 1
                self.assertEqual(self.view.values()["gap"] is not None, is_even)
                self.screen.draw(self.surface)
                self.view.type_field("gap", "1")
                self.assertEqual(self.view.entry["years"], [years[0] + level for level in range(len(years))])
                self.view.show_level(2)
                self.view.type_field("year", str(years[0] + 1))
                self.assertFalse(self.view._problem)
                self.press(self.screen, "Reset")
                self.assertEqual(self.view.entry["years"], years)

    def test_every_research_opens_and_draws(self):
        for category in ("units", "buildings"):
            self.screen.select_category(category)
            for _label, item in self.screen.items():
                self.screen.select_item(item)
                with self.subTest(item=item):
                    if self.screen.shows_research:
                        self.assertTrue(self.view.nodes)
                        self.assertTrue(self.screen.content_rect.contains(self.view.preview_rect))
                    self.screen.draw(self.surface)

    def test_a_drag_moves_the_research_to_a_row_and_other_years(self):
        row = self.view.values()["row"]
        other = row + 1 if row < 6 else row - 1
        down = round(self.view._row_center(other) - self.view._row_center(row))
        self.drag(self.button().center, (round(self.view._year_width * 2), down))
        self.assertEqual(self.view.values()["row"], other)
        self.assertEqual(self.view.entry["years"], [year + 2 for year in self.years])
        self.screen.draw(self.surface)
        self.assertTrue(self.screen.save())
        self.assertEqual(self.data_file("research"), {self.tech: {"years": {"add": 2}}})
        self.assertEqual(self.data_file("research_display"), {self.tech: {"row": other}})

        self.press(self.screen, "Reset")
        self.assertTrue(self.screen.save())
        self.assertIsNone(self.data_file("research"))
        self.assertIsNone(self.data_file("research_display"))

    def test_a_drag_of_the_corner_changes_only_the_size(self):
        before = self.view.values()
        corner = self.button().bottomright
        self.drag((corner[0] - 2, corner[1] - 2), (10, 10))
        after = self.view.values()
        self.assertGreater(after["width"], before["width"])
        self.assertGreater(after["height"], before["height"])
        self.assertEqual((after["row"], self.view.entry["years"]), (before["row"], self.years))

    def test_escape_cancels_a_drag_and_keeps_the_screen_open(self):
        self.view.type_field("icon_scale", "2")
        before = self.view.values()
        self.drag(self.button().center, (round(self.view._year_width * 2), 0), release=False)
        self.assertTrue(self.view.is_dragging)
        self.assertNotEqual(self.view.entry["years"], self.years)
        self.screen.handle_events([pygame.event.Event(pygame.KEYDOWN, {"key": pygame.K_ESCAPE, "unicode": "", "mod": 0})])
        self.assertFalse(self.view.is_dragging)
        self.assertEqual((self.view.values(), self.view.entry["years"]), (before, self.years))
        self.assertTrue(self.screen.shows_research)

    def test_a_click_and_a_drag_of_the_background_change_nothing(self):
        self.drag(self.button().center, (0, 0))
        empty = self.view.preview_rect.x + 5, self.view.preview_rect.bottom - 5
        self.assertFalse(any(self.view._placed(node).collidepoint(empty) for node in self.view.nodes))
        scroll = self.view.scroll.value
        self.drag(empty, (60, 0))
        self.assertNotEqual(self.view.scroll.value, scroll)
        self.assertFalse(self.screen.has_unsaved_changes())

    def other_button(self):
        """A button of another research that is on the screen, and is not under a button of the open one."""
        return next(node for node in self.view.nodes if node.tech != self.view.tech and node.level > 1
                    and self.view.preview_rect.contains(self.view._placed(node)) and node[:2] not in self.view._overlaps)

    def test_a_click_on_another_research_opens_it_at_that_level(self):
        self.view.type_field("width", "5000")
        node, scroll = self.other_button(), self.view.scroll.value
        self.drag(self.view._placed(node).center, (0, 0))
        self.assertEqual((self.view.tech, self.view.level, self.view.scroll.value), (node.tech, node.level, scroll))
        self.assertIn(node.tech, self.screen.content.techs(self.screen.category, self.screen.item))
        self.assertTrue(self.screen.shows_research)
        self.assertFalse(self.screen.problem())
        self.assertFalse(self.screen.has_unsaved_changes())
        self.screen.draw(self.surface)

    def test_a_button_that_a_click_opens_has_a_highlight_under_the_mouse(self):
        def look(node, position):
            with mock.patch.object(pygame.mouse, "get_pos", return_value=position):
                self.screen.draw(self.surface)
            return pygame.image.tobytes(self.surface.subsurface(self.view._placed(node)), "RGB")

        away = self.view.preview_rect.x + 5, self.view.preview_rect.bottom - 5
        other, own = self.other_button(), self.own_node()
        self.assertNotEqual(look(other, away), look(other, self.view._placed(other).center))
        self.assertEqual(look(own, away), look(own, self.view._placed(own).center))
        # A drag moves the preview, and opens nothing.
        start = self.view._placed(other).center
        self.drag(start, (-40, 0), release=False)
        with mock.patch.object(pygame.mouse, "get_pos", return_value=(start[0] - 40, start[1])):
            self.assertIsNone(self.view.hovered_node())

    def test_a_drag_that_starts_on_another_research_only_scrolls(self):
        node, scroll = self.other_button(), self.view.scroll.value
        self.drag(self.view._placed(node).center, (-40, 0))
        self.assertEqual((self.view.tech, self.view.scroll.value), (self.tech, scroll - 40))

    def test_a_click_opens_new_research_and_research_of_the_other_category(self):
        category = self.view.entry["category"]
        mod_maker_items.add_item(self.screen, "units", "Probe Tank", self.screen.item)
        building = next(item for item, techs in mod_changes.research_items()["buildings"].items()
                        if techs and item in mod_items.families("buildings"))
        tech = mod_changes.research_items()["buildings"][building][0]
        self.screen.set_change(("research", tech, "category"), {"set": category})
        for wanted, place in (("probe_tank", ("units", "Probe Tank")), (tech, ("buildings", building))):
            with self.subTest(tech=wanted):
                self.screen.show("units", next(item for item, techs in mod_changes.research_items()["units"].items() if self.tech in techs))
                node = next(node for node in self.view.nodes if node.tech == wanted)
                self.view.scroll.value = self.view.preview_rect.width // 2 - node.rect.centerx
                # The wanted button is above the others.
                with mock.patch.object(self.view, "nodes", [*self.view.nodes, node]):
                    self.mouse(pygame.MOUSEBUTTONDOWN, self.view._placed(node).center)
                self.mouse(pygame.MOUSEBUTTONUP, self.view._placed(node).center)
                self.assertEqual((self.screen.category, self.screen.item, self.view.tech), (*place, wanted))

    def test_the_list_of_tabs_has_the_order_of_the_research_screen(self):
        with mock.patch.object(mod_maker.pickers, "_run_pygame_sub_screen") as run:
            self.view.pick_tab()
        research = self.controller.states["RESEARCH"]
        research.setup_nodes()
        self.assertEqual([value for _label, value in run.call_args.args[1].items], [name for name in research.categories if name != "COMPLETED"])

    def test_every_research_belongs_to_an_item_that_shows_it(self):
        for tech in queries.read_shipped_json("tech_tree"):
            category, item = self.screen.content.item_with(tech)
            self.assertEqual(self.screen.content.techs(category, item)[0], tech)

    def test_the_scrollbar_goes_from_the_first_year_to_the_last(self):
        self.screen.draw(self.surface)
        track, center = self.view.scroll.track, self.view.preview_rect.width / 2
        self.assertTrue(self.screen.content_rect.contains(track))
        self.assertFalse(self.view.preview_rect.colliderect(track))

        def shown_year():
            return queries.c.START_YEAR + (center - self.view.scroll.value) / self.view._year_width

        self.mouse(pygame.MOUSEBUTTONDOWN, self.view.scroll.handle.center)
        for x, year in ((track.x - 50, queries.c.START_YEAR), (track.right + 50, queries.c.END_YEAR)):
            self.mouse(pygame.MOUSEMOTION, (x, track.centery))
            self.assertAlmostEqual(shown_year(), year, delta=1)
            self.screen.draw(self.surface)
        self.mouse(pygame.MOUSEBUTTONUP, (track.right + 50, track.centery))
        # The mouse moves nothing after its button goes up.
        self.mouse(pygame.MOUSEMOTION, track.center, buttons=(0, 0, 0))
        self.assertAlmostEqual(shown_year(), queries.c.END_YEAR, delta=1)
        # A press on the track goes there at once.
        self.mouse(pygame.MOUSEBUTTONDOWN, track.center)
        self.mouse(pygame.MOUSEBUTTONUP, track.center)
        self.assertAlmostEqual(shown_year(), (queries.c.START_YEAR + queries.c.END_YEAR) / 2, delta=5)
        self.assertFalse(self.screen.has_unsaved_changes())

    def test_typed_values_apply_and_a_value_that_does_not_fit_shows_why(self):
        for field, value in (("row", 3), ("width", 90), ("height", 45), ("icon_scale", 1.5), ("year", self.years[0] - 1)):
            with self.subTest(field=field):
                self.view.type_field(field, str(value))
                self.assertEqual(self.view.values()[field], value)
                self.assertFalse(self.view._problem)
        before = self.view.values()
        for field, value in (("row", 0), ("width", 5_000), ("icon_scale", 0), ("year", self.years[1]), ("year", 1)):
            with self.subTest(field=field, value=value):
                self.view.type_field(field, str(value))
                self.assertTrue(self.screen.problem())
                self.assertEqual(self.view.values(), before)

    def test_two_buttons_in_one_place_show_a_warning(self):
        other = next(node for node in self.view.nodes if research_display.technology_row(node.tech) not in (None, self.view.values()["row"]))
        self.view.type_field("row", str(research_display.technology_row(other.tech)))
        self.view.type_field("width", "800")
        self.view.type_field("height", "300")
        self.assertTrue(self.screen.problem())
        self.screen.draw(self.surface)


class ModMakerInGameTests(unittest.TestCase):
    def setUp(self):
        self.controller, self.surface = app_harness.boot()
        self.map = app_harness.boot_map()
        use_temp_mods(self)
        self.mod_id = mod_loader.create_mod("My Mod")
        turn_on(self.mod_id)
        self.production = self.controller.states["PRODUCTION"]
        # Give the map its own content and stats again. Cleanups run in reverse order, so the mods are gone by then.
        self.addCleanup(self.production.refresh_ui)
        self.addCleanup(mod_changes.reload_content, self.map)
        self.addCleanup(mod_loader.set_mod_enabled, self.mod_id, False)
        patcher = mock.patch.object(mod_maker, "_open_mod", self.mod_id)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.maker = self.controller.states["MOD_MAKER"]
        for screen in (self.production, self.maker):
            self.addCleanup(setattr, screen, "done", False)

    def edit_buttons(self):
        self.production.refresh_ui()
        return [el for el in self.production.elements if getattr(el, "text", "") == "Edit"]

    def test_edit_opens_the_open_mod_at_the_unit(self):
        buttons = self.edit_buttons()
        self.assertTrue(buttons)
        buttons[-1].callback()
        self.assertEqual((self.production.done, self.production.next_state), (True, "MOD_MAKER"))
        self.maker.on_enter(self.controller, self.production)
        self.assertEqual((self.maker.mod.id, self.maker.map_screen), (self.mod_id, self.map))
        self.assertIn(self.maker.item, self.maker._members())

    def test_back_returns_to_the_same_place_in_production(self):
        self.production.infantry_mode = "kept"
        self.addCleanup(setattr, self.production, "infantry_mode", "normal")
        with mock.patch.object(self.production, "refresh_ui") as refresh:
            mod_maker.open_mod_maker(self.production, self.mod_id)
            self.maker.on_enter(self.controller, self.production)
            self.maker.exit_screen()
            self.assertEqual(self.maker.next_state, "PRODUCTION")
            self.production.on_enter(self.controller, self.maker)
            refresh.assert_called_once()
            self.assertEqual(self.production.infantry_mode, "kept")
            self.production.on_enter(self.controller, self.map)
            self.assertEqual(self.production.infantry_mode, "normal")

    def test_no_edit_button_without_an_active_mod_or_in_multiplayer(self):
        for mode in (TOURNAMENT, REALTIME):
            with self.subTest(mode=mode), mock.patch.object(self.map.session, "mode", mode):
                self.assertIsNone(mod_maker.editable_mod(self.map))
        with mock.patch.object(mod_maker, "_open_mod", "deleted_mod"):
            self.assertEqual(self.edit_buttons(), [])
        with mock.patch.object(mod_maker, "_open_mod", None):
            self.assertEqual(self.edit_buttons(), [])
        mod_loader.set_mod_enabled(self.mod_id, False)
        mod_changes.reload_content()
        self.assertEqual(self.edit_buttons(), [])

    def test_a_save_in_a_game_changes_its_units_now(self):
        unit = next(unit for province in self.map.world.map_data.values() for unit in province.get("units", []))
        family = queries.get_base_item_name(unit["type"], context=self.map)
        before = unit["attack"]
        screen = self.maker
        screen.open(self.mod_id, self.map, "units", family)
        screen._operations["units", family, "attack"] = "add"
        screen.type_value(("units", family, "attack"), "1000")
        self.assertTrue(screen.save())
        self.assertGreater(queries.get_unit_library(self.map)[unit["type"]]["attack"], 1000 - 1)
        self.assertGreater(unit["attack"], before)


if __name__ == "__main__":
    unittest.main()
