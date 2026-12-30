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
from data import mod_changes, queries
from data.session_state import REALTIME, TOURNAMENT
from screens.editors import mod_maker
from ui import dialogs
from ui.dialogs.file_browser_screen import FileBrowserScreen
from ui.widgets.ui_elements import TextField


class ModMakerTests(unittest.TestCase):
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
                (content, families), (research, techs) = [(folder, [key for _label, key in items]) for folder, items in screen._folders().items()]
                self.assertEqual(families, list(screen._members()))
                self.assertTrue(techs)
                self.assertFalse(set(techs) & set(families))
                self.assertEqual([row[1] for row in screen._tree_rows()], [content, *families, research, *techs])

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

    def test_the_header_button_turns_the_mod_on_and_off(self):
        name, stats = next(iter(queries.get_unit_library().items()))
        before = stats["health"]
        write_mod_file(self.mod_id, "data/units.json", {name: {"health": {"add": 7}}})
        screen = self.open()
        self.press(screen, "Mod: OFF")
        self.assertTrue(mod_loader.is_mod_active(self.mod_id))
        self.assertEqual(queries.get_unit_library()[name]["health"], before + 7)
        self.press(screen, "Mod: ON")
        self.assertFalse(mod_loader.is_mod_active(self.mod_id))
        self.assertEqual(queries.get_unit_library()[name]["health"], before)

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

    def names(self, screen):
        return [tab.item for tab in screen.editor_tabs]

    def click(self, screen, position, button=1, up=None):
        for kind, pos in ((pygame.MOUSEBUTTONDOWN, position), (pygame.MOUSEBUTTONUP, up or position)):
            with mock.patch.object(pygame.mouse, "get_pos", return_value=pos):
                screen.handle_events([pygame.event.Event(kind, button=button, pos=pos)])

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
        self.click(screen, rows[2].close_rect.center, up=(rows[2].rect.x + 5, rows[2].rect.centery))
        self.assertEqual(self.names(screen), units)
        self.click(screen, rows[2].close_rect.center)
        self.assertEqual((self.names(screen), screen.item), (units[:2], units[1]))
        self.assertTrue(screen.has_unsaved_changes())
        # The middle button closes a tab that is not open, and the open one stays.
        self.click(screen, (screen.editor_tab_rows[0].rect.x + 5, screen.editor_tab_rows[0].rect.centery), button=2)
        self.assertEqual((self.names(screen), screen.item), (units[1:2], units[1]))
        self.click(screen, screen.editor_tab_rows[0].close_rect.center)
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

    def test_mod_json_needs_no_name_and_a_name_in_it_changes_nothing(self):
        write_mod_file("empty", "mod.json", {})
        write_mod_file("folder", "mod.json", {"name": "Old Name"})
        for mod_id in ("empty", "folder"):
            mod = mod_loader.read_mod(mod_loader.mod_path(mod_id))
            self.assertEqual((mod.error, mod.name, mod.manifest), (None, mod_id, {}))
        maker = self.controller.states["MOD_MAKER"]
        maker.open("folder")
        self.assertEqual(maker.manifest["name"], "folder")
        self.assertTrue(maker.save())
        with open(os.path.join(mod_loader.mod_path("folder"), "mod.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"author": "", "description": ""})

    def test_the_starter_code_file_loads_and_never_replaces_code(self):
        path = mod_loader.create_code_file(self.mod_id)
        self.assertIsNone(mod_loader.read_mod(mod_loader.mod_path(self.mod_id)).error)
        with open(path, "w", encoding="utf-8") as f:
            f.write("MINE = 1\n")
        mod_loader.create_code_file(self.mod_id)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "MINE = 1\n")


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
