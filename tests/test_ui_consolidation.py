"""Behavior of the shared menu lists, lobby, editor windows, and text fields."""

import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import pygame

from tests import app_harness
from tests.stub_map_screen import map_double, mock_map
from data.session_state import LOCAL_PLAY, MAP_EDITOR


def key(code, text=""):
    return pygame.event.Event(pygame.KEYDOWN, key=code, unicode=text, mod=0)


def click(pos):
    return pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=pos)


def button_named(screen, text):
    return next(el for el in screen.elements if getattr(el, "text", None) == text)


def save_browser(*, ironman_mode=False):
    from screens.menus.load_game import Load_Game
    from ui.widgets.content_browser import ContentEntry

    screen = Load_Game()
    entry = ContentEntry("Save", os.path.join(screen.managed_dir, "Save"), 0, "Fixture date")
    screen.entries = [entry]
    screen.summary_cache = {entry.path: {"details": [], "error": "", "ironman_mode": ironman_mode}}
    screen.selected_entry = entry
    screen.refresh_ui()
    return screen


class SharedUiTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.controller, cls.surface = app_harness.boot()


class TextFieldTests(SharedUiTestCase):
    def test_on_change_receives_each_edit_and_not_unchanged_keys(self):
        from ui.widgets.ui_elements import TextField

        changes = []
        field = TextField(0, 0, 100, 30, "a", on_change=changes.append)
        field.active = True
        field.handle_event(key(pygame.K_b, "b"))
        field.handle_event(key(pygame.K_LSHIFT))
        field.handle_event(key(pygame.K_BACKSPACE))
        self.assertEqual(changes, ["ab", "a"])

    def test_closing_the_phone_keyboard_unfocuses_the_field(self):
        from ui import mobile_keyboard
        from ui.widgets.ui_elements import TextField

        field = TextField(0, 0, 100, 30, "Rome")
        field.active = True
        field.handle_event(pygame.event.Event(mobile_keyboard.KEYBOARD_DISMISSED))
        self.assertFalse(field.active)
        self.assertEqual(field.text, "Rome")

    def test_wrapped_field_replaces_a_keyboard_selection_at_the_length_limit(self):
        from ui.widgets import ui_elements

        changes = []
        field = ui_elements.TextField(0, 0, 200, 60, "Be calm.", max_length=8, on_change=changes.append, wrap=True)
        field.active = True
        for event in (key(pygame.K_HOME), *(key(pygame.K_RIGHT) for _ in "Be ")):
            field.handle_event(event)
        for _ in "calm":
            event = key(pygame.K_RIGHT)
            event.mod = pygame.KMOD_SHIFT
            field.handle_event(event)
        copy = key(pygame.K_c)
        copy.mod = pygame.KMOD_CTRL
        paste = key(pygame.K_v)
        paste.mod = pygame.KMOD_CTRL
        with mock.patch.object(ui_elements, "_copy_to_clipboard", return_value=True) as copied:
            field.handle_event(copy)
        copied.assert_called_once_with("calm")
        with mock.patch.object(ui_elements, "_clipboard_text", return_value="boldly"):
            field.handle_event(paste)
        self.assertEqual(field.text, "Be bold.")
        self.assertEqual(changes, ["Be bold."])
        select_all = key(pygame.K_a)
        select_all.mod = pygame.KMOD_CTRL
        field.handle_event(select_all)
        field.handle_event(key(pygame.K_DELETE))
        self.assertEqual(field.text, "")

    def press(self, field, code, mods=0, text=""):
        field.handle_event(pygame.event.Event(pygame.KEYDOWN, key=code, unicode=text, mod=mods))

    def test_a_single_line_field_edits_the_text_that_the_mouse_selects(self):
        from ui.widgets import ui_elements

        changes = []
        field = ui_elements.TextField(20, 10, 300, 30, "Free Republic", on_change=changes.append)
        x_of = lambda index: field._text_left(field._text_view()) + field._text_font().size(field.text[:index])[0]
        field.draw(self.surface)
        field.handle_event(click((x_of(5), 25)))
        field.handle_event(pygame.event.Event(pygame.MOUSEMOTION, pos=(x_of(8), 25), rel=(9, 0), buttons=(1, 0, 0)))
        field.handle_event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=(x_of(8), 25)))
        field.handle_event(pygame.event.Event(pygame.MOUSEMOTION, pos=(x_of(1), 25), rel=(-9, 0), buttons=(0, 0, 0)))
        self.assertEqual(field.selected_text, "Rep")
        field.draw(self.surface)
        with mock.patch.object(ui_elements, "_copy_to_clipboard", return_value=True) as copied:
            self.press(field, pygame.K_c, pygame.KMOD_CTRL)
            self.assertEqual((field.text, changes), ("Free Republic", []))
            self.press(field, pygame.K_x, pygame.KMOD_CTRL)
        self.assertEqual([call.args for call in copied.call_args_list], [("Rep",), ("Rep",)])
        self.assertEqual(field.text, "Free ublic")
        for letter in "St":
            self.press(field, ord(letter.lower()), text=letter)
        self.assertEqual(field.text, "Free Stublic")
        for expected in ("Free ublic", "Free Republic", "Free Republic"):
            self.press(field, pygame.K_z, pygame.KMOD_CTRL)
            self.assertEqual(field.text, expected)
        self.press(field, pygame.K_y, pygame.KMOD_CTRL)
        self.press(field, pygame.K_z, pygame.KMOD_CTRL | pygame.KMOD_SHIFT)
        self.assertEqual(field.text, "Free Stublic")
        self.assertEqual(changes[-1], field.text)
        self.assertTrue(field.active)

    def test_every_field_undoes_and_a_new_text_from_the_screen_cannot_be_undone(self):
        from ui.widgets.ui_elements import TextField

        for wrap in (False, True):
            with self.subTest(wrap=wrap):
                field = TextField(0, 0, 200, 60, "one", wrap=wrap)
                field.active = True
                self.press(field, pygame.K_BACKSPACE)
                self.press(field, pygame.K_z, pygame.KMOD_GUI)
                self.assertEqual(field.text, "one")
                field.text = "another"
                self.press(field, pygame.K_z, pygame.KMOD_CTRL)
                self.press(field, pygame.K_s, text="s")
                self.assertEqual(field.text, "anothers")
                # AltGr types characters. Other letters with Ctrl type nothing.
                self.press(field, pygame.K_8, pygame.KMOD_LCTRL | pygame.KMOD_RALT, "[")
                self.press(field, pygame.K_b, pygame.KMOD_CTRL, "b")
                self.assertEqual(field.text, "anothers[")

    def test_a_long_single_line_shows_the_caret_and_its_start_without_focus(self):
        from ui.widgets.ui_elements import TextField

        field = TextField(0, 0, 120, 30, "a long name for a country " * 4)
        view = field._text_view()
        caret_x = lambda: field._text_left(view) + field._text_font().size(field.text[:field._caret])[0]
        field.active = True
        for code in (pygame.K_END, pygame.K_HOME, pygame.K_END, *[pygame.K_LEFT] * 30):
            self.press(field, code)
            field.draw(self.surface)
            self.assertTrue(view.x <= caret_x() <= view.right)
        field.active = False
        field.draw(self.surface)
        self.assertEqual(field._text_left(view), view.x)

    def test_a_number_stays_a_number_wherever_the_player_types(self):
        from ui.widgets import ui_elements

        for start, place, typed, decimal, expected in (
                ("15", 1, "0", False, "105"), ("15", 0, "-", False, "-15"), ("15", 1, "-", False, "15"), ("-15", 0, "2", False, "-15"),
                ("-15", 0, "-", False, "-15"), ("15", 1, ".", True, "1.5"), ("1.5", 0, ".", True, "1.5"), ("15", 1, ".", False, "15"),
                ("", 0, "-1.2.3x", True, "-1.23")):
            with self.subTest(start=start, place=place, typed=typed), mock.patch.object(ui_elements, "_clipboard_text", return_value=typed):
                field = ui_elements.TextField(0, 0, 100, 30, start, numeric=True, decimal=decimal)
                field.active = True
                field._place_caret(place)
                self.press(field, pygame.K_v, pygame.KMOD_CTRL)
                self.assertEqual(field.text, expected)

    def test_a_drag_from_a_field_selects_text_and_does_not_move_the_list(self):
        from ui import mobile_keyboard
        from ui.navigation.screen import Screen
        from ui.widgets.ui_elements import TextField

        for on_phone in (False, True):
            with self.subTest(on_phone=on_phone), mock.patch.object(mobile_keyboard, "_phone_keyboard", on_phone):
                screen = Screen()
                field = TextField(0, 0, 200, 30, "Rome")
                screen.elements = [field]
                screen.scroll.content_rect, screen.scroll.limit = pygame.Rect(0, 0, 200, 200), -500
                screen.additional_events = screen.handle_content_drag
                screen.handle_events([click((10, 15)), pygame.event.Event(pygame.MOUSEMOTION, pos=(150, -30), rel=(140, -45), buttons=(1, 0, 0))])
                self.assertEqual(screen.scroll.value == 0, not on_phone)
                self.assertEqual(bool(field.selected_text), not on_phone)

    def test_wrapped_field_scrollbar_drag_keeps_the_caret_in_place(self):
        from ui.widgets.ui_elements import TextField

        text = "word " * 30
        field = TextField(0, 0, 130, 70, text, wrap=True)
        field.active = True
        field.draw(self.surface)
        scroll = field._text_scroll
        start = scroll.handle.center
        end = (start[0], scroll.track.bottom)
        field.handle_event(click(start))
        field.handle_event(pygame.event.Event(pygame.MOUSEMOTION, pos=end, rel=(0, end[1] - start[1]), buttons=(1, 0, 0)))
        field.handle_event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=end))
        self.assertEqual(scroll.value, scroll.limit)
        self.assertTrue(field.active)
        field.handle_event(key(pygame.K_a, "a"))
        self.assertEqual(field.text, text + "a")


class PickerSearchFocusTests(SharedUiTestCase):
    """The picker's search box opens the phone keyboard only while focused."""

    def picker(self):
        from ui.dialogs.list_select_screen import ListSelectScreen
        return ListSelectScreen(self.controller, "Pick", "Choose", ["Rome", "Paris"], lambda _value: None)

    def empty_spot(self, screen):
        return click((screen.panel_rect.centerx, screen.panel_rect.bottom - 25))

    def test_phone_keyboard_opens_only_after_tapping_the_search_box(self):
        from ui import mobile_keyboard

        screen = self.picker()
        with mock.patch.object(mobile_keyboard, "_phone_keyboard", True), \
                mock.patch.object(mobile_keyboard, "request") as request:
            screen.draw(self.surface)
            request.assert_not_called()
            screen.handle_events([key(pygame.K_UNKNOWN, "r")])
            self.assertEqual(screen.search_text, "")

            screen.handle_events([click(screen.search_field.rect.center)])
            screen.draw(self.surface)
            request.assert_called()
            screen.handle_events([key(pygame.K_UNKNOWN, "r")])
            self.assertEqual(screen.search_text, "r")

    def test_tapping_away_or_closing_the_keyboard_unfocuses_the_search_box(self):
        from ui import mobile_keyboard

        screen = self.picker()
        with mock.patch.object(mobile_keyboard, "_phone_keyboard", True):
            for leave in (self.empty_spot(screen), pygame.event.Event(mobile_keyboard.KEYBOARD_DISMISSED)):
                with self.subTest(event=pygame.event.event_name(leave.type)):
                    screen.handle_events([click(screen.search_field.rect.center)])
                    self.assertTrue(screen.search_field.active)
                    screen.handle_events([leave])
                    self.assertFalse(screen.search_field.active)

    def test_typing_filters_without_the_phone_keyboard(self):
        from ui import mobile_keyboard

        screen = self.picker()
        with mock.patch.object(mobile_keyboard, "_phone_keyboard", False):
            screen.handle_events([self.empty_spot(screen), key(pygame.K_UNKNOWN, "p")])
        self.assertEqual(screen.search_text, "p")
        self.assertEqual(screen.visible_items, ["Paris"])

    def test_the_search_box_edits_the_middle_of_its_text(self):
        screen = self.picker()
        screen.handle_events([key(pygame.K_UNKNOWN, "p"), key(pygame.K_UNKNOWN, "r"), key(pygame.K_LEFT), key(pygame.K_UNKNOWN, "a")])
        self.assertEqual(screen.search_text, "par")
        self.assertEqual(screen.visible_items, ["Paris"])

    def test_back_clears_the_filter_before_it_closes_the_picker(self):
        screen = self.picker()
        screen.handle_events([key(pygame.K_UNKNOWN, "p")])
        self.assertFalse(screen.listening_for)
        screen.handle_back_key()
        self.assertEqual(screen.visible_items, screen.items)
        self.assertFalse(screen.done)
        screen.handle_back_key()
        self.assertTrue(screen.done)


class MenuListTests(SharedUiTestCase):
    def test_scenario_library_routes_input_through_its_panes(self):
        from screens.setup.new_game import New_Game

        screen = New_Game()
        with mock.patch.object(screen, "route_pane_scroll") as scroll:
            event = click((0, 0))
            screen.additional_events(event)
            scroll.assert_called_once_with(event)

    def test_refresh_hides_buttons_and_ignores_input(self):
        from screens.setup.new_game import New_Game
        from screens.setup.select_base_map import Select_Base_Map

        for screen_type in (New_Game, Select_Base_Map):
            with self.subTest(screen=screen_type.__name__):
                screen = screen_type()
                screen.is_refreshing = True
                screen.update()
                self.assertTrue(screen.elements)
                self.assertFalse(any(el.visible for el in screen.elements))
                with mock.patch.object(screen, "additional_events") as events:
                    screen.handle_events([click((0, 0))])
                    events.assert_not_called()
                screen.draw(self.surface)
                screen.is_refreshing = False
                screen.update()
                self.assertTrue(all(el.visible for el in screen.elements))

    def test_every_picker_builds_rows_that_report_their_value(self):
        from screens.multiplayer.realtime_multiplayer import Realtime_Scenario_Select

        screen = Realtime_Scenario_Select()
        picked = []
        screen.elements = []
        screen.add_menu_list([("Label", "value")], picked.append)
        screen.elements[0].callback()
        self.assertEqual(picked, ["value"])
        screen.draw(self.surface)


class LobbyTests(SharedUiTestCase):
    @staticmethod
    def player(name, player_id, country_id, ready=False):
        return SimpleNamespace(name=name, player_id=player_id, country_id=country_id, ready=ready,
                               connected=True, ping_ms=5)

    def guest_lobby(self):
        from screens.multiplayer.realtime_multiplayer import Realtime_Remote_Lobby

        screen = Realtime_Remote_Lobby()
        screen.client = mock.Mock(map_bundle={})
        screen.view = SimpleNamespace(
            player_id="guest", host_id="host", config=SimpleNamespace(),
            available_countries=["Alpha", "Beta"],
            players={"guest": self.player("Guest", "guest", "Alpha"),
                     "host": self.player("Host", "host", "Beta", ready=True)})
        screen.refresh_ui()
        return screen

    def test_guest_lobby_draws_when_a_player_has_a_country(self):
        # The guest lobby called a helper that only the join screen defined.
        self.guest_lobby().draw(self.surface)

    def test_guest_rows_and_ready_only_send_requests(self):
        screen = self.guest_lobby()
        button_named(screen, "Beta: Host").callback()
        screen.client.send.assert_called_once_with("select_country", {"country_id": "Beta"})
        screen.client.send.reset_mock()
        button_named(screen, "Mark Ready").callback()
        screen.client.send.assert_called_once_with("ready", {"ready": True})

    def test_host_rows_change_the_session_directly(self):
        from screens.multiplayer.realtime_multiplayer import Realtime_Lobby

        screen = Realtime_Lobby()
        screen.server_map = map_double(nation_data={})
        screen.session = mock.Mock(
            host_id="host", countries=["Alpha"], config=SimpleNamespace(scenario_id="Scenario", max_players=2,
                                                                        max_turns=9, turn_minutes=3),
            players={"host": self.player("Host", "host", None)})
        screen.internet_button_color = lambda: "blue"
        screen.internet_button_label = lambda: "Internet"
        screen.refresh_ui()
        button_named(screen, "Alpha: Available").callback()
        screen.session.select_country.assert_called_once_with("host", "Alpha")
        self.assertTrue(any(getattr(el, "text", "") == "Mark Host Ready" for el in screen.elements))
        screen.draw(self.surface)


class EditCountryFieldTests(SharedUiTestCase):
    def test_map_editor_identity_returns_to_the_same_country_picker(self):
        from data import queries
        from screens.editors import menus
        from ui.navigation import modal_stack

        game = map_double(mode=MAP_EDITOR, player_country="Spectator", done=False,
                          map_data={1: {"owner": "Alpha"}, 2: {"owner": "Beta"}},
                          nation_data={"Alpha": {"name": "Alphaland", "color": [1, 2, 3]},
                                       "Beta": {"name": "Betaland", "color": [4, 5, 6]}},
                          refresh_ui=mock.Mock(), show_feedback=mock.Mock())
        with mock.patch.object(modal_stack, "_stack", []), \
                mock.patch.object(queries, "decode_b64_to_surf", return_value=pygame.Surface((2, 2))), \
                mock.patch.object(queries, "scrub_default_images"):
            menus.spec_select_edit_country(game)
            picker_modal = modal_stack.active()
            picker = picker_modal.screen
            picker.search_text = "land"
            picker.refresh_ui()

            button_named(picker, "Alphaland").callback()
            editor_modal = modal_stack.active()
            self.assertIsNot(editor_modal, picker_modal)
            self.assertEqual(editor_modal.screen.editing_country, "Alpha")
            editor_modal.screen.country_name = "New Alphaland"
            editor_modal.screen.btn_save.callback()
            editor_modal.update()
            self.assertIs(modal_stack.active(), picker_modal)
            self.assertEqual(picker.search_text, "land")
            self.assertIn(("New Alphaland", "Alpha"), picker.visible_items)

            button_named(picker, "Betaland").callback()
            editor_modal = modal_stack.active()
            self.assertEqual(editor_modal.screen.editing_country, "Beta")
            editor_modal.screen.btn_cancel.callback()
            editor_modal.update()
            self.assertIs(modal_stack.active(), picker_modal)

            button_named(picker, "Cancel").callback()
            picker_modal.update()
            self.assertTrue(modal_stack.active() is None)
            self.assertFalse(game.done)

    def test_set_buttons_use_separate_libraries_and_save_the_selected_images(self):
        from data import constants as c, queries
        from data.queries import images
        from screens.editors.edit_country import Edit_Country_Screen
        from ui.navigation import modal_stack, screen_runner

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        flag_dir, portrait_dir = root / "flags", root / "portraits"
        original = (190, 70, 10, 255)
        flag, portrait = (15, 90, 130, 128), (70, 30, 180, 192)
        fixture = pygame.Surface((4, 4), pygame.SRCALPHA)
        for directory, title, color in ((flag_dir, "Default Flag", flag), (portrait_dir, "Default Portrait", portrait)):
            directory.mkdir()
            fixture.fill(original)
            pygame.image.save(fixture, directory / "Alpha.png")
            fixture.fill(color)
            pygame.image.save(fixture, directory / f"{title}.png")

        self.enterContext(mock.patch.multiple(c, FLAGS_DIR=str(flag_dir), PORTRAITS_DIR=str(portrait_dir),
                                              DEFAULT_FLAG_PATH=str(flag_dir / "Default Flag.png"),
                                              DEFAULT_PORTRAIT_PATH=str(portrait_dir / "Default Portrait.png")))
        self.enterContext(mock.patch.multiple(images, _default_flag_b64=None, _default_port_b64=None,
                                              _local_image_b64_cache={}, _dynamic_image_cache={}))
        self.enterContext(mock.patch.object(modal_stack, "_stack", []))
        game = map_double(player_country="Alpha", nation_data={"Alpha": {"name": "Alpha", "color": [1, 2, 3]}},
                          show_feedback=mock.Mock())
        editor = Edit_Country_Screen()
        editor.start_editor(game)
        screen_runner._run_pygame_sub_screen(game, editor)
        editor_modal = modal_stack.active()

        editor.btn_set_flag.callback()
        picker = modal_stack.active()
        button_named(picker.screen, "Cancel").callback()
        picker.update()
        self.assertIs(modal_stack.active(), editor_modal)
        self.assertFalse(editor.has_unsaved_changes())

        for button, title, attr, color in ((editor.btn_set_flag, "Default Flag", "flag_surf", flag),
                                            (editor.btn_set_port, "Default Portrait", "portrait_surf", portrait)):
            button.callback()
            picker = modal_stack.active()
            self.assertEqual(set(picker.screen.images), {"Alpha.png", f"{title}.png"})
            button_named(picker.screen, title).callback()
            picker.update()
            self.assertIs(modal_stack.active(), editor_modal)
            self.assertEqual(getattr(editor, attr).get_at((0, 0)), color)
            editor.undo()
            self.assertEqual(getattr(editor, attr).get_at((0, 0)), original)
            editor.redo()
            self.assertEqual(getattr(editor, attr).get_at((0, 0)), color)

        country = game.world.nation_data["Alpha"]
        self.assertNotIn("flag_data", country)
        self.assertNotIn("portrait_data", country)
        editor.btn_save.callback()
        self.assertEqual(queries.decode_b64_to_surf(country["flag_data"], editor.flag_size, country_name="Alpha").get_at((0, 0)), flag)
        self.assertEqual(queries.decode_b64_to_surf(country["portrait_data"], editor.portrait_size, is_portrait=True, country_name="Alpha").get_at((0, 0)), portrait)

    def test_brush_hex_and_opacity_slider_sync_and_save_in_the_image(self):
        from data import queries
        from data.queries import images
        from screens.editors.edit_country import Edit_Country_Screen
        from ui.navigation import modal_stack

        game = map_double(player_country="Alpha", nation_data={"Alpha": {"name": "Alpha", "color": [1, 2, 3]}},
                          show_feedback=mock.Mock())
        editor = Edit_Country_Screen()
        self.enterContext(mock.patch.object(modal_stack, "_stack", []))
        with mock.patch.object(queries, "decode_b64_to_surf", side_effect=lambda _data, size, **kwargs: pygame.Surface(size)):
            editor.start_editor(game)

        brush_color = button_named(editor, "Brush Color")
        editor.handle_events([click(brush_color.rect.center),
                              pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=brush_color.rect.center)])
        modal = modal_stack.active()
        picker = modal.screen
        opacity = picker.sliders[3]
        self.assertEqual(opacity.value, 255)
        self.assertEqual(picker.hex_field.text, "000000FF")
        picker.handle_events([click(opacity.handle_rect.center),
                              pygame.event.Event(pygame.MOUSEMOTION, pos=opacity.rect.center, mobile_touch=True),
                              pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=opacity.rect.center)])
        self.assertEqual(picker.hex_field.text, "0000007F")
        picker.handle_events([click(picker.hex_field.rect.center)])
        picker.hex_field.set_text("123456")
        picker.handle_events([key(pygame.K_RETURN)])
        self.assertEqual(picker.hex_field.text, "1234567F")

        picker.handle_events([click(picker.hex_field.rect.center)])
        picker.hex_field.set_text("")
        picker.handle_events([key(ord(digit), digit) for digit in "12345640"] + [key(pygame.K_RETURN)])
        self.assertEqual(opacity.value, 0x40)
        confirm_pos = button_named(picker, "OK").rect.center
        picker.handle_events([click(confirm_pos), pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=confirm_pos)])
        modal.update()
        self.assertEqual(editor.active_color, (0x12, 0x34, 0x56, 0x40))

        editor.handle_events([click(editor.flag_rect.topleft)])
        with mock.patch.object(queries, "scrub_default_images"):
            editor.btn_save.callback()
        flag = images.load_png_b64(game.world.nation_data["Alpha"]["flag_data"])
        self.assertEqual(flag.get_at((0, 0)), (0x12, 0x34, 0x56, 0x40))

    def test_typing_reaches_the_clicked_field_and_captures_the_keyboard(self):
        from screens.editors.edit_country import Edit_Country_Screen
        from ui.navigation.screen import keyboard_input_is_captured

        screen = Edit_Country_Screen()
        screen.elements = list(screen.fields.values())
        screen.adjective = "Old"
        self.assertFalse(keyboard_input_is_captured(screen))
        screen.handle_events([click(screen.fields["ADJECTIVE"].rect.center)])
        self.assertTrue(keyboard_input_is_captured(screen))
        screen.handle_events([key(pygame.K_x, "x")])
        self.assertEqual(screen.adjective, "Oldx")
        self.assertEqual(screen.country_name, "")

    def test_undo_changes_the_focused_field_or_else_the_drawing(self):
        from screens.editors.edit_country import Edit_Country_Screen

        screen = Edit_Country_Screen()
        screen.elements = list(screen.fields.values())
        field = screen.fields["NAME"]
        field.active = True
        before = field.text
        undo_key = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_z, unicode="z", mod=pygame.KMOD_CTRL)
        with mock.patch.object(screen, "undo") as undo:
            screen.handle_events([key(pygame.K_b, "b")])
            self.assertEqual(field.text, before + "b")
            with mock.patch("pygame.key.get_mods", return_value=pygame.KMOD_CTRL):
                screen.handle_events([undo_key])
                self.assertEqual(field.text, before)
                undo.assert_not_called()
                field.active = False
                screen.handle_events([undo_key])
        undo.assert_called_once()
        self.assertEqual(field.text, before)


class DeclareIndependenceFieldTests(SharedUiTestCase):
    def screen(self):
        from screens.game.declare_independence import Declare_Independence_Screen

        map_screen = mock_map(player_country="Alpha", player_unit=None, map_data={},
                               nation_data={"Core": {"name": "Coreland"}}, top_bar_rect=None)
        return Declare_Independence_Screen(map_screen)

    def test_back_key_leaves_the_name_box_before_the_screen(self):
        screen = self.screen()
        screen.name_field.active = True
        screen.handle_back_key()
        self.assertFalse(screen.name_field.active)
        self.assertFalse(screen.done)
        screen.handle_back_key()
        self.assertTrue(screen.done)

    def test_new_country_starts_with_the_independence_stockpile(self):
        import data.constants as c
        from screens.game import declare_independence

        screen = self.screen()
        game = screen.map_screen
        game.session.mode = LOCAL_PLAY
        game.world.nation_data["Alpha"] = {"manpower": 7, "materials": 7, "fuel": 7, "research": {}}
        game.session.player_unit = {"type": "Fixture", "owner": "Alpha", "order": {"type": "MOVE", "path": [2]}}
        game.session.active_players = ["Alpha"]
        game.nation_colors = {}
        screen.name_field.text = "Breakaway"
        with mock.patch.object(declare_independence.turn_manager, "advance_time"), \
                mock.patch.object(declare_independence.queries, "set_unit_owner"), \
                mock.patch.object(declare_independence, "log_global_event"):
            screen.confirm_independence()
        country = game.world.nation_data[game.session.player_country]
        for resource, amount in c.TACTICAL_INDEPENDENCE_STOCKPILE.items():
            self.assertEqual(country[resource], amount)
        self.assertEqual(country["name"], "Breakaway")
        self.assertEqual(game.session.active_players, [game.session.player_country])

    def test_choosing_a_core_renames_and_enter_confirms(self):
        screen = self.screen()
        screen.select_core("Core")
        self.assertEqual(screen.name_field.text, "Free Coreland")
        screen.name_field.active = True
        with mock.patch.object(screen.name_field, "on_submit") as submit:
            screen.name_field.handle_event(key(pygame.K_RETURN))
        submit.assert_called_once()


class EditorWindowTests(SharedUiTestCase):
    def test_invalid_starting_economy_keeps_all_values_in_the_draft(self):
        from screens.editors.date_economy_screens import Starting_Economy_Edit_Screen

        country = {"materials": 3, "fuel": 7}
        screen = Starting_Economy_Edit_Screen(mock_map(player_country="Editor", nation_data={"Alpha": country}), "Alpha")
        screen.fields["materials"].text = "12"
        screen.fields["fuel"].text = ""
        with mock.patch("ui.dialogs.show_error") as error:
            screen.action_button.callback()
        error.assert_called_once()
        self.assertEqual(country, {"materials": 3, "fuel": 7})
        self.assertFalse(screen.done)
        screen.fields["fuel"].text = "8"
        screen.action_button.callback()
        self.assertEqual((country["materials"], country["fuel"]), (12, 8))
        self.assertTrue(screen.done)

    def test_date_form_writes_its_fields(self):
        from screens.editors.date_economy_screens import Editor_Date_Screen

        time_manager = SimpleNamespace(day=1, month_index=0, year=1900)
        map_screen = mock_map(player_country="Editor", time_manager=time_manager, scenario_settings={})
        screen = Editor_Date_Screen(map_screen)
        self.assertEqual(len(screen.fields), 4)
        for name, text in (("day", "9"), ("month", "3"), ("year", "1941"), ("days_per_turn", "7")):
            screen.fields[name].text = text
        with mock.patch("screens.editors.date_economy_screens.queries.save_scenario_settings"), \
                mock.patch("screens.editors.date_economy_screens.queries.get_scenario_flag", return_value=False):
            button_named(screen, "Apply Date").callback()
        self.assertEqual((time_manager.day, time_manager.month_index, time_manager.year), (9, 2, 1941))
        self.assertEqual(map_screen.world.scenario_settings["base_days_per_turn"], 7)
        self.assertTrue(screen.done)

    def test_form_field_focus_captures_the_keyboard(self):
        from screens.editors.date_economy_screens import Starting_Economy_Edit_Screen
        from ui.navigation.screen import keyboard_input_is_captured

        map_screen = mock_map(player_country="Editor", nation_data={"Alpha": {}})
        screen = Starting_Economy_Edit_Screen(map_screen, "Alpha")
        self.assertFalse(keyboard_input_is_captured(screen))
        next(iter(screen.fields.values())).active = True
        self.assertTrue(keyboard_input_is_captured(screen))

    def test_nation_list_edit_opens_its_edit_screen(self):
        from screens.editors.date_economy_screens import Starting_Economy_Edit_Screen, Starting_Economy_List_Screen

        map_screen = mock_map(player_country="Editor", map_data={}, nation_data={"Alpha": {}})
        with mock.patch("ui.navigation.screen.queries.get_living_nations", return_value=["Alpha"]):
            screen = Starting_Economy_List_Screen(map_screen)
        with mock.patch("ui.navigation.screen_runner._run_pygame_sub_screen") as run:
            screen.edit("Alpha")
        opened = run.call_args.args[1]
        self.assertIsInstance(opened, Starting_Economy_Edit_Screen)
        self.assertEqual(opened.country_id, "Alpha")
        self.assertEqual(run.call_args.kwargs["on_done"], screen.refresh_ui)

    def test_editor_picker_sorts_and_searches_by_disambiguated_country_name(self):
        from screens.editors.date_economy_screens import Starting_Economy_List_Screen

        game = mock_map(player_country="Editor", map_data={}, nation_data={
            "A": {"name": "Zulu"}, "B": {"name": "Alpha"}, "C": {"name": "Alpha"}})
        with mock.patch("ui.navigation.screen.queries.get_living_nations", return_value={"A", "B", "C"}):
            screen = Starting_Economy_List_Screen(game)
        self.assertEqual(screen.visible_countries, [("Alpha (B)", "B"), ("Alpha (C)", "C"), ("Zulu", "A")])
        screen.search_field.set_text("ALPHA")
        self.assertEqual(screen.visible_countries, [("Alpha (B)", "B"), ("Alpha (C)", "C")])
        with mock.patch.object(screen, "edit") as edit:
            button_named(screen, "Alpha (C)").callback()
        edit.assert_called_once_with("C")

    def test_attribute_picker_stores_the_value_and_rebuilds(self):
        from ui.dialogs import pickers

        screen = mock.Mock()
        with mock.patch.object(pickers, "open_listbox_selector") as selector:
            pickers.open_attribute_picker(screen, "selected_country", "Title", "Prompt", ["Alpha"])
        selector.call_args.args[4]("Alpha")
        self.assertEqual(screen.selected_country, "Alpha")
        screen.refresh_ui.assert_called_once()


class ToggleAndFooterTests(SharedUiTestCase):
    def test_toggle_button_reports_its_state_and_callback(self):
        from ui.widgets.ui_elements import make_toggle_button

        callback = mock.Mock()
        button = make_toggle_button(0, 0, "medium", "Fog", True, callback)
        self.assertEqual(button.text, "Fog: ON")
        self.assertEqual(make_toggle_button(0, 0, "medium", "Fog", False, callback).text, "Fog: OFF")
        button.callback()
        callback.assert_called_once()

    def test_checkbox_list_confirm_and_cancel_keep_their_results(self):
        from ui.dialogs.checkbox_list_screen import CheckboxItem, CheckboxListScreen

        results = []
        screen = CheckboxListScreen(self.controller, "Pick", "Prompt", [CheckboxItem("a", "A", checked=True)],
                                    results.append)
        button_named(screen, "Cancel").callback()
        self.assertEqual(results, [])
        button_named(screen, "Confirm").callback()
        self.assertEqual(results, [["a"]])

    def test_checkbox_list_search_filters_rows_and_keeps_hidden_ticks(self):
        from ui.dialogs.checkbox_list_screen import CheckboxItem, CheckboxListScreen, SectionHeader

        results = []
        rome, paris, tank = CheckboxItem("rome", "Rome", checked=True), CheckboxItem("paris", "Paris"), CheckboxItem("tank", "Tank")
        cities, units = SectionHeader("Cities"), SectionHeader("Units")
        screen = CheckboxListScreen(self.controller, "Pick", "Prompt", [cities, rome, paris, units, tank], results.append, searchable=True)
        for letter in "PAR":
            screen.handle_events([key(getattr(pygame, f"K_{letter.lower()}"), letter)])
        self.assertEqual(screen.visible_items, [cities, paris])
        screen.draw(self.surface)
        # The tools change only the rows that the search shows.
        button_named(screen, "Select All").callback()
        self.assertEqual([rome.checked, paris.checked, tank.checked], [True, True, False])
        button_named(screen, "Deselect All").callback()
        self.assertEqual([rome.checked, paris.checked, tank.checked], [True, False, False])
        screen.search_field.set_text("no such row")
        self.assertEqual(screen.visible_items, [])
        screen.draw(self.surface)
        # Back clears the search first and closes the list second.
        screen.handle_back_key()
        self.assertEqual((screen.visible_items, screen.done), (screen.items, False))
        screen.search_field.set_text("tank")
        button_named(screen, "Confirm").callback()
        self.assertEqual(results, [["rome"]])
        screen.search_field.set_text("")
        screen.handle_back_key()
        self.assertTrue(screen.done)


class FolderRowTests(SharedUiTestCase):
    def test_ironman_disables_history_and_allows_loading_the_current_turn(self):
        screen = save_browser(ironman_mode=True)
        self.assertTrue(button_named(screen, "History").disabled)
        self.assertTrue(button_named(screen, "Timelapse").disabled)
        self.assertFalse(button_named(screen, "Load Game").disabled)

    def test_save_selection_and_actions_use_the_selected_folder(self):
        screen = save_browser()
        screen.select_entry(None)
        with mock.patch.object(screen, "load_specific_save") as load:
            button_named(screen, "Save").callback()
        load.assert_not_called()
        for label, handler in (("Load Game", "load_specific_save"), ("History", "open_history_menu"),
                               ("Timelapse", "open_timelapse_menu"),
                               ("Rename", "start_rename"), ("Export", "export_save_zip"), ("Delete…", "start_delete")):
            with self.subTest(label=label), mock.patch.object(screen, handler) as called:
                button_named(screen, label).callback()
                called.assert_called_once_with("Save")

    def turn_viewer_click_sounds(self, label, turn_count):
        """Every sound one click on History or Timelapse makes, including the button's own."""
        from screens.game import timelapse_screen
        from screens.menus import load_game
        from ui import sound_effects

        screen = save_browser()
        button = button_named(screen, label)
        turn_map = mock.MagicMock(turns=[("1", {})] * turn_count)
        turn_map.__len__.return_value = turn_count
        turn_map.turn_number.return_value = 1
        with mock.patch.object(load_game.timelapse, "saved_timelapse", return_value=turn_map), \
                mock.patch.object(timelapse_screen, "TimelapseScreen"), \
                mock.patch.object(timelapse_screen, "HistoryScreen"), \
                mock.patch.object(sound_effects, "play_ui_sound") as sound, \
                mock.patch.object(timelapse_screen, "play_ui_sound", sound), \
                mock.patch.object(timelapse_screen.screen_runner, "run_loading") as loading, \
                mock.patch("pygame.mouse.get_pos", return_value=button.rect.center):
            button.handle_event(click(button.rect.center))
            button.handle_event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=button.rect.center))
            steps = loading.call_args.args[0]
            next(steps)
            with self.assertRaises(StopIteration) as completed:
                next(steps)
            loading.call_args.kwargs["on_done"](completed.exception.value)
        from ui.navigation import modal_stack
        modal_stack.pop()
        return [call.args[0] for call in sound.call_args_list]

    def test_history_with_nothing_to_show_plays_only_the_info_sound(self):
        self.assertEqual(self.turn_viewer_click_sounds("History", 0), ["info"])
        self.assertEqual(self.turn_viewer_click_sounds("Timelapse", 1), ["info"])

    def test_history_with_turns_plays_only_time_select(self):
        self.assertEqual(self.turn_viewer_click_sounds("History", 1), ["time_select"])
        self.assertEqual(self.turn_viewer_click_sounds("Timelapse", 2), ["time_select"])


class ButtonMenuPageTests(SharedUiTestCase):
    def test_new_game_category_page_routes_each_button(self):
        from screens.setup.new_game import New_Game

        screen = New_Game()
        screen.draw(self.surface)
        button_named(screen, "Alternate Scenarios").callback()
        self.assertEqual(screen.sub_state, "ALTERNATE")
        screen.draw(self.surface)

    def test_map_browser_tab_opens_a_category(self):
        from screens.setup.select_base_map import Select_Base_Map

        screen = Select_Base_Map(choosing_sources=True)
        button_named(screen, "Historical Scenarios").callback()
        self.assertEqual(screen.sub_state, "OTHER_HISTORICAL")


class ResearchDetailsTests(SharedUiTestCase):
    def open_details(self, **node_fields):
        from screens.game.research import Research_Screen

        game = app_harness.boot_map()
        research = Research_Screen()
        research.start_research(game)
        tech = next(iter(research.tech_tree))
        node = {"status": "AVAILABLE", "tech_key": tech, "level": 1, "icon": None, "cost": 100,
                "display_name": research.get_display_name(tech, 1), "target_year": research.tech_year(tech, 1), **node_fields}
        with mock.patch("screens.game.research._run_pygame_sub_screen") as run:
            research.open_modal(node)
        return research, research.details_screen, run

    def test_details_open_as_a_sub_screen_and_reset_when_closed(self):
        research, details, run = self.open_details()
        self.assertIs(run.call_args.args[1], details)
        details.draw(self.surface)
        run.call_args.kwargs["on_done"]()
        self.assertIsNone(research.details_screen)
        self.assertTrue(research.elements)

    def test_back_key_closes_only_the_details(self):
        research, details, _run = self.open_details()
        details.handle_back_key()
        self.assertTrue(details.done)
        self.assertFalse(research.done)

    def test_start_action_calls_research_then_closes(self):
        research, details, _run = self.open_details()
        with mock.patch.object(research, "start_or_resume_research") as start:
            details.start_research()
        start.assert_called_once_with(details.node["tech_key"])
        self.assertTrue(details.done)

    def test_drawing_does_not_run_the_research_forecast(self):
        from data import queries

        _research, details, _run = self.open_details()
        with mock.patch.object(queries, "get_research_multiplier", side_effect=AssertionError("frame rules")):
            details.draw(self.surface)

    def test_ahead_of_time_warning_needs_the_penalty_to_add_turns(self):
        """A rate that does not divide the cost, such as one with faction
        sharing, still finishes on time when the target year has passed."""
        from data import queries

        # The cost is not a whole number of turns at this rate.
        with mock.patch.object(queries, "get_project_research_rate", return_value=30.0):
            _research, on_time, _run = self.open_details(cost=100, target_year=0)
            _research, early, _run = self.open_details(cost=100, target_year=99999)
        self.assertIsNone(on_time.warning_icon)
        self.assertIsNotNone(early.warning_icon)


class MatchDetailsTests(SharedUiTestCase):
    @staticmethod
    def player(name, connected=True):
        return SimpleNamespace(player_id=name, name=name, country_id=None, eliminated=False, submitted=False,
                               connected=connected, ping_ms=5)

    def map_screen(self, session):
        map_screen = mock.Mock(realtime_session=session, nation_data={})
        map_screen.map_screen = None
        return map_screen

    def test_rows_follow_the_session_and_keep_the_chosen_sort(self):
        from ui.panels.realtime_status_panel import _MatchDetails

        session = SimpleNamespace(host_id="Host", players={"a": self.player("Bravo"), "b": self.player("Alpha")})
        screen = _MatchDetails(self.map_screen(session))
        screen.sort_by(screen.columns[0])
        self.assertEqual([row["player"] for row in screen.rows], ["Alpha", "Bravo"])

        session.players["c"] = self.player("Aaron", connected=False)
        screen.update()
        self.assertEqual([row["player"] for row in screen.rows], ["Aaron", "Alpha", "Bravo"])
        self.assertEqual(screen.rows[0]["connection"], "Disconnected")
        screen.draw(self.surface)

    def test_no_session_shows_an_empty_table(self):
        from ui.panels.realtime_status_panel import _MatchDetails

        screen = _MatchDetails(self.map_screen(None))
        self.assertEqual(screen.rows, [])
        screen.update()
        screen.draw(self.surface)


class BackKeySoundTests(SharedUiTestCase):
    """The back key sounds like a Back button when it goes back, and only then."""

    def back_sounds(self, screen):
        from ui.navigation import screen as screen_module
        from ui import sound_effects

        with mock.patch.object(sound_effects, "play_ui_sound") as sound, \
                mock.patch.object(screen_module, "play_ui_sound", sound), \
                mock.patch("ui.navigation.screen.queries.get_keybind",
                           side_effect=lambda _action, default: default):
            screen_module.dispatch_global_keys(screen, key(pygame.K_ESCAPE))
        return [call.args[0] for call in sound.call_args_list]

    def test_leaving_an_ordinary_screen_plays_back_once(self):
        from ui.navigation.screen import Screen

        screen = Screen()
        self.assertEqual(self.back_sounds(screen), ["back"])
        self.assertTrue(screen.done)

    def test_leaving_new_map_sources_plays_back_once(self):
        from screens.setup import select_base_map

        screen = select_base_map.Select_Base_Map(choosing_sources=True)
        self.assertEqual(self.back_sounds(screen), ["back"])
        self.assertEqual(screen.next_state, "MAP_EDITOR_MENU")
        self.assertTrue(screen.done)

    def test_leaving_a_text_box_is_silent(self):
        from screens.game.declare_independence import Declare_Independence_Screen

        screen = Declare_Independence_Screen(mock_map(player_country="Alpha", player_unit=None, map_data={},
                                                       nation_data={}, top_bar_rect=None))
        screen.name_field.active = True
        self.assertEqual(self.back_sounds(screen), [])
        self.assertFalse(screen.done)
        self.assertEqual(self.back_sounds(screen), ["back"])
        self.assertTrue(screen.done)

    def test_keybind_capture_and_the_main_menu_are_silent(self):
        from screens.menus.keybinds import Keybinds
        from screens.menus.menu import Menu

        screen = object.__new__(Keybinds)
        screen.done = False
        screen.listening_for = "BACK"
        screen.handle_back_key()
        self.assertFalse(screen.done)
        menu = object.__new__(Menu)
        with mock.patch.object(Menu, "exit_screen") as leave, mock.patch("ui.navigation.screen.play_ui_sound") as sound:
            menu.handle_back_key()
        leave.assert_called_once()
        sound.assert_not_called()

    def test_map_only_sounds_when_it_closes_something(self):
        from screens.game.map import Map
        from screens.setup import player_setup
        from ui import sound_effects

        game = mock.Mock(selected_province=None, pending_selection=None)
        with mock.patch.object(sound_effects, "play_ui_sound") as sound:
            Map.handle_back_key(game)
            sound.assert_not_called()
            game.pending_selection = "CountryA"
            with mock.patch.object(player_setup, "cancel_selection") as cancel:
                Map.handle_back_key(game)
            cancel.assert_called_once_with(game)
            game.pending_selection = None
            game.selected_province = {"id": 1}
            Map.handle_back_key(game)
            sound.assert_called_once_with("back")
        game.deselect_province.assert_called_once()

    def test_go_back_option_on_a_three_way_popup_plays_back_from_the_keyboard(self):
        from ui import dialogs
        from ui.navigation import modal_stack
        from ui import sound_effects

        answers = []
        dialogs.ask_yes_no("T", "Body.", answers.append, back_label="Go back")
        modal = modal_stack.active()
        with mock.patch.object(sound_effects, "play_ui_sound") as sound:
            modal.handle_events([key(pygame.K_ESCAPE)])
        sound.assert_called_once_with("back")
        modal_stack.pop()


class OneSoundPerClickTests(SharedUiTestCase):
    def tearDown(self):
        from ui.navigation import modal_stack
        while modal_stack.active() is not None:
            modal_stack.pop()

    def click_sounds(self, button, *modules):
        """Every sound one click on `button` makes, wherever it is played from."""
        from ui import sound_effects

        with mock.patch.object(sound_effects, "play_ui_sound") as sound:
            patches = [mock.patch.object(module, "play_ui_sound", sound) for module in modules]
            for patch in patches:
                patch.start()
            try:
                with mock.patch("pygame.mouse.get_pos", return_value=button.rect.center):
                    button.handle_event(click(button.rect.center))
                    button.handle_event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=button.rect.center))
            finally:
                for patch in patches:
                    patch.stop()
        return [call.args[0] for call in sound.call_args_list]

    def test_tournament_help_plays_only_info(self):
        from screens.multiplayer.multiplayer_hub import Multiplayer_Hub

        self.assertEqual(self.click_sounds(button_named(Multiplayer_Hub(), "Help")), ["info"])

    def test_assets_and_identity_play_table_once_and_open_their_screens(self):
        menu = self.controller.states["MENU"]
        with mock.patch.object(menu, "go_to") as navigate, \
                mock.patch.object(menu.assets_btn, "visible", True):
            self.assertEqual(self.click_sounds(menu.assets_btn), ["paper"])
        navigate.assert_called_once_with("VIEW_ASSETS")

        game = app_harness.boot_map()
        with app_harness.patch_map(game, mode=LOCAL_PLAY), \
                mock.patch.object(game, "editing_country", "", create=True), \
                mock.patch.object(game.btn_gp_edit, "visible", True), \
                mock.patch.object(game.btn_gp_edit, "disabled", False), \
                mock.patch.object(game, "change_state") as navigate:
            self.assertEqual(self.click_sounds(game.btn_gp_edit), ["paper"])
            self.assertEqual(game.editing_country, game.session.player_country)
        navigate.assert_called_once_with("EDIT_COUNTRY")

    def test_list_and_checkbox_selection_play_subcategory_once(self):
        from ui.dialogs.list_select_screen import ListSelectScreen
        from ui.dialogs.checkbox_list_screen import CheckboxItem, CheckboxListScreen

        picked = []
        screen = ListSelectScreen(self.controller, "Pick", "Choose", [("Choice", "value")], picked.append)
        self.assertEqual(self.click_sounds(button_named(screen, "Choice")), ["select_sub_category"])
        self.assertEqual(picked, ["value"])
        self.assertTrue(screen.done)

        screen = ListSelectScreen(self.controller, "Pick", "Choose", [("Choice", "other")], picked.append)
        with mock.patch("ui.sound_effects.play_ui_sound") as sound:
            screen.handle_events([key(pygame.K_RETURN)])
        sound.assert_called_once_with("select_sub_category")
        self.assertEqual(picked, ["value", "other"])
        self.assertTrue(screen.done)

        item = CheckboxItem("value", "Choice")
        screen = CheckboxListScreen(self.controller, "Pick", "Choose", [item], picked.append)
        row = next(element for element in screen.elements if getattr(element, "is_scrollable", False))
        self.assertEqual(self.click_sounds(row), ["select_sub_category"])
        self.assertTrue(item.checked)
        self.assertEqual(self.click_sounds(button_named(screen, "Deselect All")), ["select_sub_category"])
        self.assertFalse(item.checked)

    def test_puppets_plays_its_sound_once_and_opens_the_menu(self):
        from screens.game import map_buttons

        game = map_double(mode=LOCAL_PLAY, player_country="A", save_map_data=mock.Mock(),
                               change_state=mock.Mock(), camera_tilt_slider_val=0.5, set_camera_tilt=mock.Mock())
        with mock.patch.object(map_buttons.player_diplomacy_actions, "open_puppets_menu") as open_puppets:
            map_buttons._build_left_bar_buttons(game)
            self.assertEqual(self.click_sounds(game.btn_gp_puppets), ["puppets"])
        open_puppets.assert_called_once_with(game)

    def message_screen(self, text):
        from screens.game.messages import Messages_Screen
        from tests.stub_map_screen import map_double

        screen = Messages_Screen()
        screen.map_screen = map_double(
            player_country="A", tactical_mode=False, show_feedback=mock.Mock(),
            map_data={(0, 0, 0): {"id": 1, "owner": "A"}, (1, 0, 0): {"id": 2, "owner": "B"}},
            nation_data={"A": {"name": "A", "inbox": []}, "B": {"name": "B", "is_playable": True}})
        screen.selected_recipient = "B"
        screen.compose_text = text
        screen.refresh_ui()
        return screen

    def test_add_contact_plays_new_contact_once_and_opens_the_contact_picker(self):
        screen = self.message_screen("")
        # Find the button by its action. Its label is editable UI text.
        add = next(el for el in screen.elements if getattr(el, "callback", None) == screen.toggle_add_contact)
        self.assertEqual(self.click_sounds(add), ["new_contact"])
        self.assertTrue(screen.show_all_contacts)

    def test_color_picker_reset_and_cancel_keep_separate_callbacks(self):
        from ui.dialogs import pickers
        from ui.navigation import modal_stack

        for label in ("Reset", "Cancel", "OK"):
            with self.subTest(action=label):
                confirm, reset = mock.Mock(), mock.Mock()
                pickers.open_color_picker(self.controller, "Conversation Theme", (12, 34, 56), confirm, on_reset=reset)
                screen = modal_stack.active().screen
                self.assertEqual(len(screen.sliders), 3)
                self.assertEqual(screen.hex_field.text, "0C2238")
                self.click_sounds(button_named(screen, label))
                self.assertTrue(screen.done)
                self.assertEqual(confirm.call_count, int(label == "OK"))
                if label == "OK":
                    confirm.assert_called_once_with((12, 34, 56))
                self.assertEqual(reset.call_count, int(label == "Reset"))
                modal_stack.pop()

    def test_queuing_a_message_plays_send_once_and_keeps_the_draft(self):
        from map_logic.diplomacy import diplomacy_messages

        screen = self.message_screen("  Fixture message  ")
        self.assertEqual(self.click_sounds(button_named(screen, "Queue")), ["send_message"])
        self.assertEqual(screen.compose_text, "")
        self.assertEqual(screen.drafts, ["Fixture message"])
        pending = diplomacy_messages.get_pending(screen.map_screen.world.nation_data, "A", "B")
        self.assertEqual(pending["message"], "Fixture message")

    def test_deleting_a_queued_message_plays_delete_once_and_preserves_other_drafts(self):
        from map_logic.diplomacy import diplomacy_messages
        from ui import sound_effects

        screen = self.message_screen("")
        screen.drafts = ["Keep this", "Remove this"]
        screen.save_current_draft()
        rectangle = pygame.Rect(700, 300, 25, 25)
        screen.draft_edit_rects = [(rectangle, 1)]
        with mock.patch.object(sound_effects, "play_ui_sound") as sound:
            screen.additional_events(click(rectangle.center))
        sound.assert_called_once_with("delete_message")
        self.assertEqual(screen.drafts, ["Keep this"])
        pending = diplomacy_messages.get_pending(screen.map_screen.world.nation_data, "A", "B")
        self.assertEqual(pending["message"], "Keep this")

    def test_blocked_or_invalid_message_deletion_does_not_play_delete(self):
        from ui import sound_effects
        from data import constants as c

        for tactical, index, y in ((True, 0, 300), (False, 5, 300), (False, 0, c.SCREEN_HEIGHT - 30)):
            with self.subTest(tactical=tactical, index=index, y=y):
                screen = self.message_screen("")
                screen.map_screen.session.tactical_mode = tactical
                screen.drafts = ["Keep this"]
                rectangle = pygame.Rect(700, y, 25, 25)
                screen.draft_edit_rects = [(rectangle, index)]
                with mock.patch.object(sound_effects, "play_ui_sound") as sound:
                    screen.additional_events(click(rectangle.center))
                sound.assert_not_called()
                self.assertEqual(screen.drafts, ["Keep this"])

    def test_trade_offer_delete_plays_only_when_the_offer_is_removed(self):
        from map_logic.diplomacy import diplomacy_messages
        from ui import sound_effects

        for turns in (0, 1):
            with self.subTest(turns=turns):
                screen = self.message_screen("")
                screen.map_screen.world.nation_data["A"]["pending_diplomacy"] = {
                    "B": {"action": "TRADE", "turns": turns, "parameters": {}}}
                rectangle = pygame.Rect(700, 300, 25, 25)
                screen.draft_edit_rects = [(rectangle, "TRADE_OFFER")]
                with mock.patch.object(sound_effects, "play_ui_sound") as sound:
                    screen.additional_events(click(rectangle.center))
                pending = diplomacy_messages.get_pending(screen.map_screen.world.nation_data, "A", "B")
                if turns:
                    sound.assert_not_called()
                    self.assertEqual(pending["action"], "TRADE")
                else:
                    sound.assert_called_once_with("delete_message")
                    self.assertEqual(pending, {})

    def test_trade_editor_cancellation_plays_only_when_an_offer_is_removed(self):
        from screens.game import deal_screen

        for has_offer in (False, True):
            with self.subTest(has_offer=has_offer):
                pending = {"B": {"action": "TRADE", "turns": 0}} if has_offer else {}
                screen = object.__new__(deal_screen.Deal_Screen)
                screen.kind = deal_screen.deal_mod.KIND_TRADE
                screen.map_screen = map_double(
                    nation_data={"A": {"pending_diplomacy": pending}}, show_feedback=mock.Mock())
                screen.player, screen.target_nation = "A", "B"
                screen._clear_draft = mock.Mock()
                with mock.patch.object(deal_screen.sound_effects, "play_ui_sound") as sound:
                    screen.revoke_offer()
                if has_offer:
                    sound.assert_called_once_with("delete_message")
                else:
                    sound.assert_not_called()
                self.assertEqual(pending, {})
                self.assertTrue(screen.done)

    def test_empty_message_or_missing_recipient_does_not_play_send(self):
        from ui import sound_effects

        screen = self.message_screen("   ")
        self.assertEqual(self.click_sounds(button_named(screen, "Queue")), [])
        screen.selected_recipient = None
        screen.compose_text = "Fixture message"
        with mock.patch.object(sound_effects, "play_ui_sound") as sound:
            screen.send_message()
        sound.assert_not_called()

    def test_enter_queues_a_message_with_one_send_sound(self):
        from ui import sound_effects

        screen = self.message_screen("Fixture message")
        with mock.patch.object(sound_effects, "play_ui_sound") as sound:
            screen.additional_events(key(pygame.K_RETURN, "\r"))
        sound.assert_called_once_with("send_message")
        self.assertEqual(screen.drafts, ["Fixture message"])

    def test_trade_send_sound_only_plays_after_successful_validation(self):
        from screens.game import deal_screen

        for problems in ([], ["Fixture rejection"]):
            for editing in (False, True):
                with self.subTest(problems=problems, editing=editing):
                    screen = object.__new__(deal_screen.Deal_Screen)
                    screen.kind = deal_screen.deal_mod.KIND_TRADE
                    screen.map_screen = map_double(map_data={}, nation_data={"A": {}, "B": {}}, show_feedback=mock.Mock())
                    screen.player, screen.target_nation = "A", "B"
                    screen.fields = {"NOTE": SimpleNamespace(text="Fixture note")}
                    screen.reach = {}
                    screen.is_editing = editing
                    screen.done = False
                    screen.build_deal = mock.Mock(return_value={"fixture": True})
                    screen._clear_draft = mock.Mock()
                    with mock.patch.object(deal_screen.deal_mod, "validate", return_value=problems), \
                            mock.patch.object(deal_screen.deal_mod, "describe", return_value=["Fixture terms"]), \
                            mock.patch.object(deal_screen.diplomacy_messages, "set_pending") as queue, \
                            mock.patch.object(deal_screen.sound_effects, "play_ui_sound") as sound:
                        screen.confirm()
                    if problems:
                        sound.assert_not_called()
                        queue.assert_not_called()
                        self.assertFalse(screen.done)
                    else:
                        sound.assert_called_once_with("send_message")
                        self.assertEqual(queue.call_args.args[3], "TRADE")
                        self.assertTrue(screen.done)

    def test_claims_and_editor_metadata_play_table_once_and_call_their_handlers(self):
        from screens.game import map_buttons

        for is_editor in (False, True):
            game = map_double(mode=MAP_EDITOR if is_editor else LOCAL_PLAY, player_country="A", save_map_data=mock.Mock(),
                                   change_state=mock.Mock(), camera_tilt_slider_val=0.5, set_camera_tilt=mock.Mock())
            with self.subTest(is_editor=is_editor), \
                    mock.patch.object(map_buttons.player_diplomacy_actions, "open_claims_menu") as open_claims, \
                    mock.patch.object(map_buttons.editor_menus, "open_editor_metadata") as open_metadata:
                # Metadata and Mail share a button. Rebuild it for each mode.
                map_buttons._build_left_bar_buttons(game)
                self.assertEqual(self.click_sounds(game.btn_gp_claims), ["paper"])
                open_claims.assert_called_once_with(game)
                if is_editor:
                    self.assertEqual(self.click_sounds(game.btn_gp_msgs), ["paper"])
                    open_metadata.assert_called_once_with(game)
                else:
                    self.assertEqual(self.click_sounds(game.btn_gp_msgs), ["paper"])
                    game.change_state.assert_called_once_with("MESSAGES")

    def test_portrait_selection_plays_subcategory_once_and_returns_the_path(self):
        from ui.dialogs.character_select_screen import CharacterSelectScreen

        picked = []
        path = "Fixture/portrait.png"
        with mock.patch("ui.dialogs.character_select_screen.discover_character_images", return_value=[path]), \
                mock.patch.object(CharacterSelectScreen, "_thumbnail", return_value=None):
            screen = CharacterSelectScreen(self.controller, "", picked.append)
        row = next(element for element in screen.elements
                   if getattr(element, "is_scrollable", False) and element.text != "+ Add New")
        self.assertEqual(self.click_sounds(row), ["select_sub_category"])
        self.assertEqual(picked, [path])

    def test_multiplayer_country_choice_plays_subcategory_and_sends_only_a_request(self):
        screen = LobbyTests().guest_lobby()
        self.assertEqual(self.click_sounds(button_named(screen, "Beta: Host")), ["select_sub_category"])
        screen.client.send.assert_called_once_with("select_country", {"country_id": "Beta"})

    def test_saved_content_selection_plays_subcategory_without_loading(self):
        screen = save_browser()
        with mock.patch.object(screen, "load_specific_save") as load:
            self.assertEqual(self.click_sounds(button_named(screen, "Save")), ["select_sub_category"])
        load.assert_not_called()
        self.assertIsNone(screen.selected_entry)

    def test_country_editor_selection_plays_category_once(self):
        from screens.editors.personality_editor import Personality_List_Screen
        from tests.stub_map_screen import map_double

        game = map_double(map_data={(0, 0, 0): {"id": 1, "owner": "A"}}, nation_data={"A": {"name": "A"}})
        screen = Personality_List_Screen(game)
        with mock.patch.object(screen, "edit") as edit:
            self.assertEqual(self.click_sounds(button_named(screen, "A")), ["select_category"])
        edit.assert_called_once_with("A")

    def test_asset_folder_and_file_clicks_play_selection_sounds_once(self):
        from data.io.game_files import GLOBAL_ASSETS_DIR, LOCAL_ASSETS_DIR, asset_folders
        from screens.menus import view_assets
        from ui import sound_effects

        with tempfile.TemporaryDirectory() as temporary:
            for folder in (f"{LOCAL_ASSETS_DIR}/First", f"{GLOBAL_ASSETS_DIR}/flags"):
                directory = Path(temporary, folder)
                directory.mkdir(parents=True)
                (directory / "fixture.txt").write_text("Fixture text", encoding="utf-8")
            with mock.patch.object(view_assets, "asset_folders", wraps=lambda _: asset_folders(temporary)), \
                    mock.patch.object(sound_effects, "play_ui_sound") as sound:
                screen = view_assets.View_Assets()
                sound.assert_not_called()
                self.assertEqual(self.click_sounds(button_named(screen, "flags")), ["select_category"])
                self.assertEqual(screen.current_folder, "flags")
                self.assertEqual(self.click_sounds(button_named(screen, "fixture.txt")), ["select_sub_category"])
                self.assertEqual(screen.current_file, "fixture.txt")
                self.assertEqual(screen.preview_kind, "text")

    def test_guest_lobby_popup_buttons_play_only_info(self):
        lobby = LobbyTests().guest_lobby()
        lobby.reconnect_token = "code"
        for label in ("Match Rules", "Copy Reconnect Code"):
            with self.subTest(label=label), mock.patch("ui.dialogs.pickers.copy_to_clipboard", return_value=True):
                self.assertEqual(self.click_sounds(button_named(lobby, label)), ["info"])

    def test_host_lobby_popup_buttons_play_only_info(self):
        from screens.multiplayer.realtime_multiplayer import Realtime_Lobby

        screen = Realtime_Lobby()
        screen.server_map = map_double(nation_data={})
        screen.session = mock.Mock(
            host_id="host", countries=[],
            config=SimpleNamespace(scenario_id="Scenario", max_players=2, max_turns=9, turn_minutes=3, port=1),
            players={"host": LobbyTests.player("Host", "host", None)})
        screen.lan_invite = "invite"
        screen.internet_button_color = lambda: "blue"
        screen.internet_button_label = lambda: "Internet Invite"
        screen.refresh_ui()
        for label in ("Copy LAN Invite", "Internet Invite", "Networking Status"):
            with self.subTest(label=label), mock.patch("ui.dialogs.pickers.copy_to_clipboard", return_value=True):
                self.assertEqual(self.click_sounds(button_named(screen, label)), ["info"])

    def test_networking_help_plays_only_info(self):
        from screens.multiplayer.realtime_multiplayer import Realtime_Host_Setup

        screen = Realtime_Host_Setup()
        self.assertEqual(self.click_sounds(button_named(screen, "Networking Help")), ["info"])

    def load_game_row(self, label):
        screen = save_browser()
        return screen, button_named(screen, label)

    def test_save_row_clicks_when_it_loads(self):
        from screens.menus import load_game

        screen, row = self.load_game_row("Load Game")
        self.assertEqual(self.click_sounds(row, load_game), ["click"])
        self.assertTrue(screen.done)

    def test_a_turn_from_the_history_menu_does_not_click_a_second_time(self):
        from screens.menus import load_game

        screen, _row = self.load_game_row("History")
        with mock.patch.object(load_game, "play_ui_sound") as sound:
            screen.load_specific_save("Save", history_turn=3)
        sound.assert_not_called()

    def test_add_country_clicks_for_its_list_and_plays_info_when_there_is_none(self):
        from screens.editors import historical_leaders_editor as editor

        screen = editor.Historical_Leaders_Editor()
        button = button_named(screen, "+ Add Country")
        data = {"Alpha": {"is_playable": True, "name": "Alpha Republic"}}
        with mock.patch.object(editor.queries, "get_country_data", return_value=data):
            screen.data = {}
            with mock.patch.object(editor.pickers, "open_listbox_selector") as picker:
                self.assertEqual(self.click_sounds(button), ["click"])
            picker.assert_called_once()
            self.assertEqual(picker.call_args.args[3], [("Alpha Republic", "Alpha")])
            screen.data = {"Alpha": []}
            self.assertEqual(self.click_sounds(button), ["info"])

    def test_removing_a_tracked_country_works_without_a_map(self):
        from screens.editors import historical_leaders_editor as editor

        screen = editor.Historical_Leaders_Editor()
        self.assertIsNone(screen.map_screen)
        screen.data = {"Alpha": []}
        data = {"Alpha": {"is_playable": True, "name": "Alpha Republic"}}
        with mock.patch.object(editor.queries, "get_country_data", return_value=data), \
                mock.patch.object(editor.dialogs, "ask_yes_no") as ask:
            screen.remove_country("Alpha")
        self.assertIn("Alpha Republic", ask.call_args.args[1])

    def test_data_refresh_confirm_clicks_only_when_maps_were_found(self):
        from screens.setup import new_game

        screen = new_game.New_Game()
        with mock.patch.object(new_game.pickers, "open_checkbox_list") as picker:
            screen.trigger_global_data_refresh()
        self.assertIsNone(picker.call_args.kwargs["confirm_sound"])
        on_picked = picker.call_args.args[4]
        for started, expected in ((True, ["click"]), (False, [])):
            with self.subTest(started=started), \
                    mock.patch.object(new_game.map_refresh, "refresh_map_directories", return_value=started), \
                    mock.patch.object(new_game, "play_ui_sound") as sound:
                on_picked([])
                self.assertEqual([call.args[0] for call in sound.call_args_list], expected)

    def test_checkbox_lists_click_on_confirm_by_default(self):
        from ui.dialogs.checkbox_list_screen import CheckboxListScreen

        screen = CheckboxListScreen(self.controller, "T", "P", [], lambda _keys: None)
        self.assertEqual(self.click_sounds(button_named(screen, "Confirm")), ["click"])

    def test_token_page_clicks_unless_the_browser_fails(self):
        from screens.multiplayer import realtime_multiplayer as realtime
        from ui import sound_effects

        screen = object.__new__(realtime.Realtime_Relay_Setup)
        with mock.patch.object(realtime, "IS_WEB", False), \
                mock.patch.object(realtime, "play_ui_sound") as sound, \
                mock.patch.object(sound_effects, "play_ui_sound", sound):
            with mock.patch.object(realtime.webbrowser, "open"):
                screen.open_token_page()
            sound.assert_called_once_with("click")
            sound.reset_mock()
            with mock.patch.object(realtime.webbrowser, "open", side_effect=OSError):
                screen.open_token_page()
            sound.assert_called_once_with("info")

    def test_realtime_details_plays_only_the_table_sound(self):
        game = app_harness.boot_map()
        button = game.btn_realtime_details
        # It is hidden outside a real-time match.
        with mock.patch.object(game, "realtime_session", None), mock.patch.object(button, "visible", True), \
                mock.patch.object(button, "disabled", False):
            self.assertEqual(self.click_sounds(button), ["paper"])


class FullscreenKeyTests(SharedUiTestCase):
    def test_a_focused_field_leaves_only_function_keys_to_fullscreen(self):
        from ui.navigation.screen import Screen, fullscreen_key_is_captured

        screen = object.__new__(Screen)
        for key in (pygame.K_F11, pygame.K_f):
            self.assertFalse(fullscreen_key_is_captured(screen, key))
        screen.listening_for = "field"
        self.assertFalse(fullscreen_key_is_captured(screen, pygame.K_F11))
        for key in (pygame.K_f, pygame.K_RETURN, pygame.K_BACKSPACE, pygame.K_LEFT):
            self.assertTrue(fullscreen_key_is_captured(screen, key))

    def test_keybind_capture_and_loading_keep_every_key(self):
        from screens.menus.keybinds import Keybinds
        from ui.navigation.screen import fullscreen_key_is_captured
        from ui.navigation.screen_runner import _LoadingModal

        keybinds = object.__new__(Keybinds)
        keybinds.listening_for = None
        self.assertFalse(fullscreen_key_is_captured(keybinds, pygame.K_F11))
        keybinds.listening_for = "FULLSCREEN"
        self.assertTrue(fullscreen_key_is_captured(keybinds, pygame.K_F11))
        self.assertTrue(fullscreen_key_is_captured(object.__new__(_LoadingModal), pygame.K_F11))


class KeybindSoundTests(SharedUiTestCase):
    def test_orders_and_production_keys_play_the_view_button_sound_once(self):
        from screens.game import map_input
        from ui import sound_effects

        for mode, action in map_input.VIEW_MODE_SCREEN_ACTIONS.items():
            with self.subTest(action=action), mock.patch.object(sound_effects, "play_ui_sound") as sound, \
                    mock.patch.object(map_input.queries, "get_keybind_changes_screen", return_value=False):
                screen = self.orders_screen()
                screen.refresh_ui = mock.Mock()
                map_screen = screen.map_screen = mock.Mock()
                screen.handle_view_mode_key(mode)
                sound.assert_called_once_with("select_view")
                map_screen.set_view_mode.assert_called_once_with(mode)

    def test_every_map_key_reaches_a_handler_of_the_map_and_its_screens(self):
        from data.io import keybind_io
        from screens.game.map import Map
        from screens.game.orders import Orders_Screen
        from screens.game.production import Production_Screen
        from ui.navigation import screen as screen_module

        keys = {"MAP_TERRAIN", "MAP_POLITICAL", "MAP_RELATIONS", "MAP_CORES", "MAP_FACTIONS", "VIEW_RESOURCES",
                "VIEW_BLANK", "TOGGLE_NAMES", "ORDERS", "ECONOMY"}
        for screen_class in (Map, Orders_Screen, Production_Screen):
            for action, handler, *arguments in screen_module.KEYBIND_ACTION_HANDLERS:
                if action not in keys:
                    continue
                with self.subTest(screen=screen_class.__name__, action=action), \
                        mock.patch.object(screen_module, "keyboard_input_is_captured", return_value=False), \
                        mock.patch.object(screen_class, handler) as handle:
                    screen = object.__new__(screen_class)
                    screen_module.dispatch_global_keys(
                        screen, pygame.event.Event(pygame.KEYDOWN, key=keybind_io.default_keybind(action)))
                    handle.assert_called_once_with(*arguments)

    def test_production_does_not_change_the_view_mode_in_tactical_mode(self):
        from screens.game.production import Production_Screen
        from ui import sound_effects

        screen = object.__new__(Production_Screen)
        for mode in ("UNITS", "ECONOMY", "RESOURCES", "BLANK"):
            with self.subTest(mode=mode), mock.patch.object(sound_effects, "play_ui_sound") as sound:
                screen.map_screen = mock_map(tactical_mode=True)
                screen.handle_view_mode_key(mode)
                sound.assert_not_called()

    def orders_screen(self):
        from screens.game.orders import Orders_Screen

        screen = object.__new__(Orders_Screen)
        screen.renaming_unit_index = None
        screen.read_only = False
        screen.map_screen = mock_map(tactical_mode=False)
        return screen

    def test_clear_orders_key_plays_the_cancel_sound_even_with_nothing_to_clear(self):
        from ui import sound_effects

        screen = self.orders_screen()
        with mock.patch.object(type(screen), "clear_all_orders", return_value=False), \
                mock.patch.object(sound_effects, "play_ui_sound") as sound:
            screen.handle_clear_orders_key()
        sound.assert_called_once_with("cancel_orders")

    def test_clear_orders_key_does_not_repeat_a_sound_already_played(self):
        from ui import sound_effects

        screen = self.orders_screen()
        with mock.patch.object(type(screen), "clear_all_orders", return_value=True), \
                mock.patch.object(sound_effects, "play_ui_sound") as sound:
            screen.handle_clear_orders_key()
        sound.assert_not_called()

    def test_clear_orders_key_is_silent_where_it_is_unavailable(self):
        from ui import sound_effects

        screen = self.orders_screen()
        screen.read_only = True
        with mock.patch.object(type(screen), "clear_all_orders") as clear, \
                mock.patch.object(sound_effects, "play_ui_sound") as sound:
            screen.handle_clear_orders_key()
        clear.assert_not_called()
        sound.assert_not_called()


class ChoiceButtonTests(SharedUiTestCase):
    def test_selection_and_availability_are_reported(self):
        from ui.widgets.ui_elements import make_choice_button

        callback = mock.Mock()
        chosen = make_choice_button(0, 0, "medium", "A", True, callback)
        self.assertTrue(chosen.is_selected)
        self.assertFalse(chosen.disabled)
        chosen.callback()
        callback.assert_called_once()
        self.assertTrue(make_choice_button(0, 0, "medium", "B", False, callback, enabled=False).disabled)


if __name__ == "__main__":
    unittest.main()
