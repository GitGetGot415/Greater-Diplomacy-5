"""Timelapse and History show recorded turns before a player exports or loads one."""

import os
import shutil
import tempfile
import unittest
from unittest import mock

import pygame

from tests import app_harness

COLORS = {"A": (200, 20, 20), "B": (20, 20, 200)}
LEFT, RIGHT = (1, 0, 0), (2, 0, 0)


def two_province_map(owners):
    """A timelapse of a map with a left and a right province. owners lists (left, right) per turn."""
    from ui.rendering import timelapse

    id_map = pygame.Surface((64, 32))
    id_map.fill(LEFT)
    id_map.fill(RIGHT, (32, 0, 32, 32))
    provinces = {
        LEFT: {"json_key": "left", "id": 1, "terrain": "Plains", "center": (16, 16), "neighbors": [2]},
        RIGHT: {"json_key": "right", "id": 2, "terrain": "Plains", "center": (48, 16), "neighbors": [1]},
    }
    turns = {str(turn): {"date_str": f"Date {turn}", "nation_data": {name: {"color": color} for name, color in COLORS.items()},
                         "provinces": {"left": {"owner": left}, "right": {"owner": right}}}
             for turn, (left, right) in enumerate(owners, 9)}
    return timelapse.TimelapseMap(turns, provinces, id_map, False)


def button_named(screen, text):
    return next(element for element in screen.elements if getattr(element, "text", None) == text)


class TimelapseTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.controller, cls.surface = app_harness.boot()

    def viewer(self, turns=3, **options):
        from screens.game.timelapse_screen import TimelapseScreen
        return TimelapseScreen(two_province_map([("A", "B")] * turns), "Save", **options)


class TimelapseMapTests(TimelapseTestCase):
    def test_each_frame_shows_the_owners_of_its_own_turn(self):
        turn_map = two_province_map([("A", "A"), ("A", "B")])
        frames = [turn_map.frame(index, show_names=False) for index in (0, 1, 0)]
        left, right = (turn_map.map_size[0] // 4, 16), (turn_map.map_size[0] * 3 // 4, 16)

        self.assertEqual(frames[0].get_at(right), frames[0].get_at(left))
        self.assertNotEqual(frames[1].get_at(right), frames[1].get_at(left))
        self.assertEqual(frames[2].get_at(right), frames[0].get_at(right))

    def test_turns_are_in_number_order(self):
        turn_map = two_province_map([("A", "B")] * 3)
        self.assertEqual([turn_map.turn_number(index) for index in range(len(turn_map))], [9, 10, 11])

    def test_a_frame_size_suits_the_video_encoder(self):
        from ui.rendering import timelapse
        for step in (2, 16):
            with self.subTest(step=step), mock.patch.object(timelapse, "FRAME_SIZE_STEP", step):
                turn_map = two_province_map([("A", "B")])
                self.assertEqual([length % step for length in turn_map.frame_size], [0, 0])
                self.assertEqual(turn_map.frame(0).get_size(), turn_map.frame_size)

    def test_a_saved_timelapse_uses_the_saved_provinces(self):
        from data.map import history_io, load_map
        from ui.rendering import timelapse

        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        id_map = pygame.Surface((4, 4))
        id_map.fill(LEFT)
        pygame.image.save(id_map, os.path.join(directory, "id_map.png"))
        history_io.write(directory, {"5": {"date_str": "Date", "nation_data": {"A": {"color": COLORS["A"]}},
                                           "provinces": {str(LEFT): {"owner": "A", "units": []}}}})
        provinces = {str(LEFT): {"id": 1, "terrain": "Plains", "center": [2, 2], "neighbors": []}}
        with mock.patch.object(load_map, "_read_save_metadata", return_value={"loop_map": True}), \
                mock.patch.object(load_map, "_read_saved_provinces", return_value=provinces):
            turn_map = timelapse.saved_timelapse(directory)
        turn_map.frame(0)
        self.assertEqual(turn_map.turn_number(0), 5)
        self.assertEqual(turn_map.world.map_data[LEFT]["owner"], "A")
        self.assertTrue(turn_map.world.loop_map)


class TimelapseScreenTests(TimelapseTestCase):
    def test_history_starts_on_the_latest_turn_and_loads_the_shown_turn(self):
        loaded = mock.Mock()
        screen = self.viewer(on_load=loaded)
        self.assertEqual(screen.index, screen.last_index)
        button_named(screen, "<").callback()
        button_named(screen, "Load This Turn").callback()
        loaded.assert_called_once_with(10)
        self.assertTrue(screen.done)

    def test_play_shows_turns_at_the_chosen_speed_and_stops_at_the_end(self):
        screen = self.viewer(turns=4)
        screen.speed = 2
        with mock.patch.object(pygame.time, "get_ticks") as ticks:
            ticks.return_value = 1000
            screen.toggle_play()
            shown = []
            for ticks.return_value in (1400, 1500, 2100, 9000):
                screen.update()
                shown.append(screen.index)
            self.assertEqual(shown, [0, 1, 2, 3])
            self.assertFalse(screen.playing)
            # Play at the end starts again from the first turn.
            screen.toggle_play()
        self.assertEqual((screen.index, screen.playing), (0, True))

    def test_playing_keeps_the_same_buttons_so_a_press_is_not_lost(self):
        screen = self.viewer()
        before = list(screen.elements)
        screen.toggle_play()
        screen.show_index(1)
        self.assertEqual(screen.elements, before)

    def test_dragging_the_slider_shows_a_turn_and_stops_playback(self):
        screen = self.viewer()
        screen.toggle_play()
        screen.slider.callback(1.6)
        self.assertEqual((screen.index, screen.playing), (2, False))

    def test_the_picture_is_drawn_once_for_each_shown_turn(self):
        screen = self.viewer()
        with mock.patch.object(screen.turn_map, "frame", wraps=screen.turn_map.frame) as frame:
            for _ in range(3):
                screen.draw(self.surface)
            screen.step(1)
            screen.draw(self.surface)
        self.assertEqual([call.args[0] for call in frame.call_args_list], [0, 1])

    def test_export_writes_every_turn_with_the_preview_settings(self):
        from screens.game import timelapse_screen

        screen = self.viewer()
        screen.next_speed()
        screen.toggle_names()
        with mock.patch.object(timelapse_screen.file_exchange, "export_file") as export:
            button_named(screen, "Export Video").callback()
        file_name, produce = export.call_args.args
        self.assertEqual(os.path.splitext(file_name)[1], ".mp4")
        with mock.patch.object(timelapse_screen.video_export, "export_steps") as steps, \
                mock.patch.object(screen.turn_map, "frame") as frame:
            self.assertIs(produce("chosen.mp4"), steps.return_value)
            path, count, size, speed, draw = steps.call_args.args
            draw(2)
        self.assertEqual((path, count, size, speed), ("chosen.mp4", 3, screen.turn_map.frame_size, screen.speed))
        frame.assert_called_once_with(2, False)

    def test_export_is_disabled_when_the_device_cannot_make_a_video(self):
        self.assertTrue(button_named(self.viewer(export_problem="No encoder."), "Export Video").disabled)
        self.assertFalse(button_named(self.viewer(), "Export Video").disabled)

    def test_the_map_button_needs_two_recorded_turns(self):
        from screens.game import map_buttons

        game = app_harness.boot_map()
        for history, enabled in (({}, False), ({"1": {}}, False), ({"1": {}, "2": {}}, True)):
            with self.subTest(turns=len(history)), \
                    app_harness.patch_map(game, history=history, selection_mode=False):
                map_buttons.update_button_states(game)
                self.assertEqual(game.btn_gp_timelapse.disabled, not enabled)


if __name__ == "__main__":
    unittest.main()
