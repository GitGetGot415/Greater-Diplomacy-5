"""Check content drag direction, input separation, and scroll limits."""

from types import SimpleNamespace
import unittest
from unittest import mock

import pygame

from ui.navigation.screen import Screen
from screens.game import map_input
from screens.game.messages import Messages_Screen
from screens.menus import translate
from tests.stub_map_screen import map_double
from data.session_state import SessionState


def drag_events(start=(50, 50), delta=(0, 30)):
    end = (start[0] + delta[0], start[1] + delta[1])
    return (
        pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=start, button=1),
        pygame.event.Event(pygame.MOUSEMOTION, pos=end, rel=delta, buttons=(1, 0, 0)),
        pygame.event.Event(pygame.MOUSEBUTTONUP, pos=end, button=1),
    )


class ContentDragTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.display.init()
        pygame.display.set_mode((1, 1))
        pygame.font.init()

    def screen(self):
        screen = Screen()
        screen.refresh_ui = mock.Mock()
        screen.scroll.value = -150
        screen.scroll.limit = -500
        screen.scroll.content_rect = pygame.Rect(0, 0, 200, 200)
        return screen

    def test_direct_content_drag_follows_the_pointer_on_both_axes(self):
        for axis, delta in (("y", (0, 30)), ("y", (0, -30)), ("x", (30, 0)), ("x", (-30, 0))):
            with self.subTest(axis=axis, delta=delta):
                screen = self.screen()
                screen.scroll.axis = axis
                for event in drag_events(delta=delta):
                    screen.handle_content_drag(event)
                self.assertEqual(screen.scroll.value, -150 + delta[0 if axis == "x" else 1])
                self.assertIsNone(screen.scroll.content_drag)

    def test_standard_list_drag_follows_the_pointer_and_cancels_a_pressed_row(self):
        screen = self.screen()
        row = SimpleNamespace(is_pressed=True)
        screen.elements = [row]
        for event in drag_events():
            screen.handle_list_scroll(event, content=True)
        self.assertEqual(screen.scroll.value, -120)
        self.assertFalse(row.is_pressed)
        self.assertFalse(screen.is_content_dragging())

    def test_small_motion_preserves_clicks_and_scroll_limits_clamp_drags(self):
        screen = self.screen()
        row = SimpleNamespace(is_pressed=True)
        screen.elements = [row]
        for event in drag_events(delta=(0, 2)):
            screen.handle_content_drag(event)
        self.assertEqual(screen.scroll.value, -150)
        self.assertTrue(row.is_pressed)
        for delta, expected in (((0, 1000), 0), ((0, -1000), -500)):
            with self.subTest(delta=delta):
                for event in drag_events(delta=delta):
                    screen.handle_content_drag(event)
                self.assertEqual(screen.scroll.value, expected)

    def test_scrollbar_drag_and_wheel_keep_their_directions(self):
        screen = self.screen()
        screen.scroll.track = pygame.Rect(180, 0, 20, 200)
        screen.scroll.handle = pygame.Rect(180, 40, 20, 40)
        for event in drag_events(start=screen.scroll.handle.center):
            screen.handle_list_scroll(event, content=True)
        self.assertLess(screen.scroll.value, -150)
        self.assertFalse(screen.scroll.bar_drag)
        self.assertFalse(screen.is_content_dragging())
        before = screen.scroll.value
        screen.handle_list_scroll(pygame.event.Event(pygame.MOUSEWHEEL, y=-1, x=0))
        self.assertLess(screen.scroll.value, before)

    def test_map_panels_convert_positive_offsets_to_the_same_content_direction(self):
        for panel in ("country_actions", *map_input.MAP_PANELS):
            with self.subTest(panel=panel):
                screen = self.screen()
                screen.selected_province = {"id": 1}
                screen.session = SessionState(selection_mode=False)
                for name in ("country_actions", *map_input.MAP_PANELS):
                    screen.scroll_state(name).content_rect = None
                    screen.scroll_state(name).value = 150
                    setattr(screen, f"{name}_scroll_max", 500)
                screen.scroll_state(panel).content_rect = screen.scroll.content_rect
                for event in drag_events():
                    map_input._handle_panel_scrolling(screen, event, *event.pos)
                self.assertEqual(screen.scroll_state(panel).value, 120)

    def test_message_thread_drag_pulls_the_thread_down(self):
        screen = Messages_Screen()
        screen.map_screen = map_double(tactical_mode=False, player_country="A", nation_data={})
        screen.selected_recipient = "B"
        screen.thread_rect = screen.thread_scroll.content_rect = pygame.Rect(280, 64, 1000, 512)
        screen.thread_scroll.value = 150
        screen.max_msg_scroll = 500
        screen.scroll.content_rect = pygame.Rect(0, 0, 200, 200)
        with mock.patch("screens.game.messages.queries.is_diplomat_busy", return_value=True):
            for event in drag_events(start=(700, 100)):
                screen.additional_events(event)
        self.assertEqual(screen.thread_scroll.value, 180)
        self.assertIsNone(screen.thread_scroll.content_drag)

    def translation_screen(self):
        items = [(f"Map {index}", f"map_{index}") for index in range(30)]
        self.enterContext(mock.patch.object(translate.Translate, "_items", return_value=items))
        self.enterContext(mock.patch.object(translate.Translate, "_draw_warning", return_value=0))
        return translate.Translate(), items

    def test_translation_only_scrolls_over_the_panel_and_ignores_cropped_clicks(self):
        screen, items = self.translation_screen()
        rows = screen.scroll.content_rect
        wheel = pygame.event.Event(pygame.MOUSEWHEEL, y=-1, x=0)
        with mock.patch("pygame.mouse.get_pos", return_value=(screen._list_panel.right, rows.centery)):
            screen.handle_events([wheel])
        self.assertEqual(screen.scroll.value, 0)
        with mock.patch("pygame.mouse.get_pos", return_value=rows.center):
            screen.handle_events([wheel])
        self.assertLess(screen.scroll.value, 0)

        first_map = next(button for button in screen.elements if button.text == items[0][0])
        hidden = (first_map.rect.centerx, first_map.rect.top)
        visible = first_map.rect.clip(rows).center
        for position, expected in ((hidden, None), (visible, items[0])):
            with mock.patch("pygame.mouse.get_pos", return_value=position):
                screen.handle_events(drag_events(start=position, delta=(0, 0)))
            self.assertEqual(screen.pending, expected)

    def test_translation_drag_scrolls_and_scrollbar_reaches_the_last_map(self):
        screen, items = self.translation_screen()
        first_map = next(button for button in screen.elements if button.text == items[0][0])
        with mock.patch("pygame.mouse.get_pos", return_value=first_map.rect.center):
            screen.handle_events(drag_events(start=first_map.rect.center, delta=(0, -30)))
        self.assertLess(screen.scroll.value, 0)
        self.assertIsNone(screen.pending)

        screen.additional_draw(pygame.Surface(screen._list_panel.bottomright))
        start = screen.scroll.handle.center
        screen.handle_events(drag_events(start=start, delta=(0, screen.scroll.track.bottom - start[1])))
        self.assertEqual(screen.scroll.value, screen.scroll.limit)
        last_map = next(button for button in screen.elements if button.text == items[-1][0])
        with mock.patch("pygame.mouse.get_pos", return_value=last_map.rect.center):
            screen.handle_events(drag_events(start=last_map.rect.center, delta=(0, 0)))
        self.assertEqual(screen.pending, items[-1])

    def test_translation_lists_new_files_when_the_window_regains_focus(self):
        with mock.patch.object(translate.Translate, "_items", return_value=[]) as list_maps:
            screen = translate.Translate()
            screen.set_direction("FROM_ODMAP")
            list_maps.return_value = [("New map", "new_map.odmap")]
            screen.handle_events([pygame.event.Event(pygame.WINDOWFOCUSGAINED)])

        row = next(button for button in screen.elements if button.text == "New map")
        with mock.patch("pygame.mouse.get_pos", return_value=row.rect.center):
            screen.handle_events(drag_events(start=row.rect.center, delta=(0, 0)))
        self.assertEqual(screen.pending, ("New map", "new_map.odmap"))


if __name__ == "__main__":
    unittest.main()
