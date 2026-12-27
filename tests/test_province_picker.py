"""Check map selection and the Scripted Events province fields."""

import unittest
from unittest.mock import Mock, patch

import pygame

from map_logic import scenario_options
from screens.editors.scripted_events_editor import _EventEditScreen
from tests.stub_map_screen import map_double
from ui.camera.camera_handler import MapCamera
from ui.dialogs import province_picker


class ProvincePickerTests(unittest.TestCase):
    def setUp(self):
        pygame.font.init()
        self.land = {"id": 12, "terrain": "plains", "owner": "A"}
        self.water = {"id": 24, "terrain": "ocean", "owner": "Unclaimed"}
        self.game = map_double(camera=MapCamera(1), nation_data={"A": {"name": "Fixture"}},
                               map_data={12: self.land, 24: self.water}, id_to_province={12: self.land, 24: self.water})

    def test_single_picker_accepts_one_tile_and_restores_the_editor_camera(self):
        camera = self.game.camera
        result = Mock()
        with patch.object(province_picker.screen_runner, "_run_pygame_sub_screen") as run:
            province_picker.pick_provinces(self.game, result, initial_ids=(24,), include_water=True)
        self.assertIsNot(self.game.camera, camera)
        picker = run.call_args.args[1]
        self.assertEqual(picker.marked_ids, {24})
        clicked = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=(1, 1), mobile_touch=True)
        released = pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=clicked.pos, mobile_touch=True)
        with patch.object(picker, "is_over_ui", return_value=False), \
                patch.object(picker, "get_clicked_province", return_value=self.land):
            picker.additional_events(clicked)
            picker.additional_events(released)
        self.assertEqual(picker.marked_ids, {12})
        picker.confirm_button.callback()
        run.call_args.kwargs["on_done"]()
        self.assertIs(self.game.camera, camera)
        result.assert_called_once_with((12,))

    def test_multi_picker_preserves_repeated_ids_and_filters_new_water_tiles(self):
        picker = province_picker.ProvincePickerScreen(self.game, (12, 12), multiple=True, include_water=False)
        picker.select(self.water)
        self.assertEqual(picker.selected_ids, [12, 12])
        picker.confirm()
        self.assertEqual(picker.result, (12, 12))

        picker = province_picker.ProvincePickerScreen(self.game, (12, 12), multiple=True, include_water=True)
        picker.select(self.water)
        picker.select(self.land)
        self.assertEqual(picker.marked_ids, {24})
        picker.clear_selection()
        picker.confirm()
        self.assertEqual(picker.result, ())

    def test_desktop_pan_and_panel_clicks_do_not_change_selection(self):
        picker = province_picker.ProvincePickerScreen(self.game, (), multiple=True, include_water=True)
        pressed = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=(1, 1))
        released = pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=(2, 2))
        with patch.object(picker, "get_clicked_province") as hit, \
                patch.object(picker, "is_over_ui", side_effect=(False, False, True, False)), \
                patch.object(self.game.camera, "handle_input"), \
                patch.object(self.game.camera, "finish_pan_drag", side_effect=(True, False)):
            for event in (pressed, released, pressed, released):
                picker.additional_events(event)
            hit.assert_not_called()

    def test_required_multi_selection_cannot_confirm_an_empty_picker(self):
        picker = province_picker.ProvincePickerScreen(self.game, (12,), multiple=True, include_water=False, allow_empty=False)
        picker.clear_selection()
        self.assertTrue(picker.confirm_button.disabled)
        picker.confirm()
        self.assertFalse(picker.done)
        picker.select(self.land)
        self.assertFalse(picker.confirm_button.disabled)
        picker.confirm()
        self.assertEqual(picker.result, (12,))

    def test_scripted_grant_core_reopens_all_provinces_and_can_return_to_one(self):
        one = {"provinces": [12], "must_control": False}
        group = one | {"provinces": [12, 36]}
        revised = one | {"provinces": [36]}
        self.game.world.nation_data["A"]["scripted_events"] = [{"actions": [
            {"type": "grant_core", "rule_parameters": one},
        ]}]
        editor = _EventEditScreen(self.game, self.game, "A", 0)
        row = editor.acts[0]

        with patch.object(province_picker, "pick_provinces") as opened, \
                patch("ui.dialogs.scenario_rule_editor.choose_option") as choose:
            for initial, selection, expected in (((12,), (12, 36), group), ((12, 36), None, group), ((12, 36), (36,), revised)):
                editor._edit_option(row, scenario_options.REWARDS["grant_core"])
                self.assertEqual(opened.call_args.kwargs,
                                 dict(initial_ids=initial, multiple=True, include_water=False, allow_empty=False))
                opened.call_args.args[1](selection)
                if selection is not None:
                    choose.call_args.args[4](False)
                self.assertEqual(row.parameters, expected)

        editor.save_event()
        self.assertEqual(self.game.world.nation_data["A"]["scripted_events"][0]["actions"],
                         [{"type": "grant_core", "rule_parameters": revised}])

    def test_scripted_event_buttons_keep_the_saved_province_list_format(self):
        old = "12, 12"
        for rule_type, condition, include_water in (
                ("Occupying Tile", True, True), ("Queue Claims", False, False), ("Revoke Claims", False, False),
                ("Give Territory", False, True), ("Send Trade Deal", False, False), ("Request Land", False, False), ("Spawn Unit", False, True)):
            with self.subTest(rule_type=rule_type):
                key, group = ("value", "conditions") if condition else ("message", "actions")
                self.game.world.nation_data["A"]["scripted_events"] = [{group: [{"type": rule_type, key: old}]}]
                editor = _EventEditScreen(self.game, self.game, "A", 0)
                row = editor.conds[0] if condition else editor.acts[0]
                with patch.object(province_picker, "pick_provinces") as opened:
                    next(button for button in editor.elements if getattr(button, "text", "").startswith("Pick on Map")).callback()
                self.assertEqual(opened.call_args.kwargs, dict(initial_ids=(12, 12), multiple=True, include_water=include_water))
                result = opened.call_args.args[1]
                result(None)
                self.assertEqual(row.to_dict()[key], old)
                result((12, 12, 36))
                self.assertEqual(row.to_dict()[key], "12, 12, 36")
