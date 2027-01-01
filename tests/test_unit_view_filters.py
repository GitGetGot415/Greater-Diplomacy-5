"""Map-only unit filters share classification, fog and rendered hitboxes."""
import hashlib
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


import pygame

import data.constants as c
from data import queries
from ui.rendering import army_markers, combat_bubbles, map_renderer, order_arrows, overlay_renderer, unit_boxes, unit_render_index
from screens.game.map import Map
from screens.game.map_buttons import update_button_states
from tests import app_harness
from screens.game import map_input
from ui.bars import ui_bars
from ui.dialogs.help_window import _NavigationIntroPopup
from ui.information import tooltip
from tests.stub_map_screen import map_double
from data.session_state import MAP_EDITOR, TOURNAMENT


class UnitViewFilterTests(unittest.TestCase):
    def setUp(self):
        # Deliberately artificial content tests domain rules without balance
        # assumptions about any particular unit from the shipped library.
        library = {"Test Land": {}, "Test Ship": {"naval_unit": True},
                   "Test Plane": {"air_role": "fighter"}}
        self.library_patch = patch.object(queries, "get_unit_library", return_value=library)
        self.library_patch.start()
        self.addCleanup(self.library_patch.stop)
        self.units = [{"type": name, "owner": "A", "unit_id": name}
                      for name in library]
        self.province = {"id": 1, "center": (100, 100), "units": self.units}
        self.game = map_double(
            map_data={"one": self.province}, _presentation_cache_revision=0,
            unit_view_filter="ALL", player_country="A",
            nation_data={"A": {"armies": []}}, nation_colors={"A": (50, 100, 150)},
            camera=SimpleNamespace(zoom=4, tilt_factor=1),
            tactical_mode=False, player_unit=None, hovered_unit_stack=None,
            unit_hover_hitboxes=[], unit_stack_hitboxes=[], unit_selection_drag=None,
            is_unit_selected=lambda _unit: False, map_w=1000, loop_map=False)

    def test_current_form_drives_the_filter(self):
        for unit, expected in zip(self.units, ("LAND", "NAVAL", "AIR")):
            for view_filter in queries.UNIT_VIEW_FILTERS:
                self.assertEqual(queries.unit_matches_view_filter(unit, view_filter),
                                 view_filter in (expected, "ALL"))
        carried = {"type": "Convoy (Test Plane)", "original_type": "Test Plane"}
        self.assertTrue(queries.unit_matches_view_filter(carried, "NAVAL"))
        carried["order"] = {"type": "AIR_ATTACK"}
        self.assertEqual(queries.unit_map_stack_key(carried), ("NAVAL", None))
        carried["type"] = "Truck (Test Plane)"
        self.assertTrue(queries.unit_matches_view_filter(carried, "LAND"))
        self.assertEqual(queries.unit_map_stack_key(carried), ("LAND", None))
        self.assertFalse(queries.unit_matches_view_filter(carried, "AIR"))
        with self.assertRaises(ValueError):
            queries.unit_matches_view_filter(carried, "invalid")

    def draw_training_badge(self, *, suppressed=(), alphas=None):
        self.game.secondary_mode = "UNITS"
        self.game.visible_provinces = getattr(self.game, "visible_provinces", None)
        badge = pygame.Surface((12, 12))
        surface = pygame.Surface((400, 400))
        with (patch.object(queries, "world_to_screen", return_value=(100, 100)),
              patch.object(combat_bubbles, "combat_bubble_records", return_value=[]),
              patch.object(army_markers, "compact_army_groups", return_value=[]),
              patch.object(army_markers, "compact_area_unit_groups", return_value=[]),
              patch.object(army_markers, "army_group_presentation", return_value=([], [], set(suppressed))),
              patch.object(army_markers, "strategic_unit_fade_alphas", return_value=alphas or {}),
              patch.object(overlay_renderer, "draw_unit_icon"),
              patch.object(overlay_renderer, "status_icon", return_value=badge) as icons):
            overlay_renderer.draw_overlay_content(self.game, surface, draw_combat=False)
        return [call.args[1] for call in icons.call_args_list]

    def test_empty_factory_training_badge_uses_queued_category_for_every_filter(self):
        self.province["units"] = []
        for unit in self.units:
            self.province["unit_queue"] = [{"unit_type": unit["type"], "turns_remaining": 2}]
            self.game._presentation_cache_revision += 1
            for view_filter in queries.UNIT_VIEW_FILTERS:
                with self.subTest(unit=unit["type"], filter=view_filter):
                    self.game.unit_view_filter = view_filter
                    icons = self.draw_training_badge()
                    expected = queries.unit_matches_view_filter(unit, view_filter)
                    self.assertEqual(icons, [overlay_renderer.ICON_TRAINING] if expected else [])
                    index = unit_render_index.index_for(self.game)
                    self.assertEqual(index.records, ())
                    self.assertEqual(index.total_units, 0)

    def test_training_badge_does_not_depend_on_filtered_or_compact_garrisons(self):
        self.province["unit_queue"] = [{"unit_type": self.units[0]["type"]}]
        self.province["units"] = self.units[2:]
        self.game.unit_view_filter = "LAND"
        self.assertEqual(self.draw_training_badge(), [overlay_renderer.ICON_TRAINING])
        self.province["units"] = self.units[:1]
        self.game._presentation_cache_revision += 1
        self.assertEqual(self.draw_training_badge(suppressed=[id(self.units[0])]), [overlay_renderer.ICON_TRAINING])
        self.assertEqual(self.draw_training_badge(alphas={id(self.units[0]): 0}), [overlay_renderer.ICON_TRAINING])

    def test_fog_hides_training_even_when_the_queue_is_present(self):
        self.province["units"] = []
        self.province["unit_queue"] = [{"unit_type": self.units[0]["type"]}]
        self.game.visible_provinces = set()
        for partial in (set(), {self.province["id"]}):
            with self.subTest(partial=partial):
                self.game.partial_visible_provinces = partial
                self.assertEqual(self.draw_training_badge(), [])

    def test_queue_edits_refresh_cached_training_without_frame_classification(self):
        self.province["units"] = []
        unit_render_index.index_for(self.game)
        self.province["unit_queue"] = [{"unit_type": self.units[0]["type"]}]
        self.game._presentation_cache_revision += 1
        unit_render_index.index_for(self.game)
        with patch.object(queries, "is_training_troops", side_effect=AssertionError("Frame checked training")):
            self.assertEqual(self.draw_training_badge(), [overlay_renderer.ICON_TRAINING])
        self.province["unit_queue"].clear()
        self.game._presentation_cache_revision += 1
        self.assertEqual(self.draw_training_badge(), [])

    def test_production_status_ignores_unit_filter_and_refreshes_with_queue_edits(self):
        self.province["units"] = []
        self.game.unit_view_filter = "AIR"
        self.province["unit_queue"] = [{"unit_type": "Test Land"}]
        index = unit_render_index.index_for(self.game)
        self.assertIn(id(self.province), index.producing_unit_province_object_ids)
        self.assertNotIn(id(self.province), index.training_province_object_ids)
        with patch.object(queries, "is_training_troops", side_effect=AssertionError("Frame checked production")):
            self.assertIs(unit_render_index.index_for(self.game), index)
        self.province["unit_queue"].clear()
        self.game._presentation_cache_revision += 1
        index = unit_render_index.index_for(self.game)
        self.assertNotIn(id(self.province), index.producing_unit_province_object_ids)

    def mission_units(self):
        orders = ({}, {}, {"type": "AIR_PATROL"},
                  {"type": "AIR_PATROL", "priority": "STRONGEST"},
                  {"type": "AIR_ATTACK", "target_id": 2},
                  {"type": "AIR_ATTACK", "target_id": 3},
                  {"type": "AIR_REPOSITION", "target_id": 2})
        planes = [dict(self.units[2], unit_id=f"plane-{index}", order=order)
                  for index, order in enumerate(orders)]
        self.province["units"] = self.units[:2] + planes
        self.game._presentation_cache_revision += 1
        return planes

    def test_map_separates_domains_and_air_missions_with_matching_hitboxes(self):
        planes = self.mission_units()
        self.game.camera.tilt_factor = 0.2
        surface = pygame.Surface((400, 400))
        overlay_renderer.draw_unit_icon(self.game, surface, 200, 200, self.province)
        groups = self.game.unit_stack_hitboxes
        expected = [self.units[:1], self.units[1:2], planes[:2], planes[2:3],
                    planes[3:4], planes[4:6], planes[6:]]
        self.assertCountEqual([tuple(unit["unit_id"] for unit in group["units"]) for group in groups],
                              [tuple(unit["unit_id"] for unit in members) for members in expected])
        self.assertEqual([box["units"] for box in self.game.unit_hover_hitboxes],
                         [box["units"] for box in groups])
        for index, group in enumerate(groups):
            if group["units"][0] in planes[2:]:
                size = unit_boxes.army_emblem_size(group["rect"].height)
                badge_center = (group["rect"].right + unit_boxes.AIR_MISSION_GAP + size // 2,
                                group["rect"].centery)
                self.assertIsNone(map_input._unit_stack_at(self.game, badge_center))
                self.assertTrue(all(not box["rect"].collidepoint(badge_center)
                                    for box in self.game.unit_hover_hitboxes))

    def test_zoomed_out_markers_separate_domains_and_combine_air_missions(self):
        self.mission_units()
        self.game.camera.zoom = 0.2
        self.game.camera.pos = pygame.Vector2()
        self.game.top_ui_height = 100
        members = self.province["units"]
        self.game.world.nation_data["A"]["armies"] = [{
            "id": "mixed", "unit_ids": [unit["unit_id"] for unit in members]}]
        army_groups = army_markers.compact_army_groups(self.game, set())
        self.game.world.nation_data["A"]["armies"] = []
        area_groups = army_markers.compact_area_unit_groups(self.game, set(), set())
        for groups in (army_groups, area_groups):
            self.assertEqual(len(groups), 3)
            self.assertEqual(len({group["presentation_id"] for group in groups}), len(groups))
            for group in groups:
                domains = {queries.unit_display_domain(unit) for unit in group["units"]}
                self.assertEqual(len(domains), 1)
                if domains == {"AIR"}:
                    self.assertEqual(group["units"], members[2:])
            self.game.unit_stack_hitboxes = []
            with patch.object(unit_boxes, "draw_stack_badge") as badges:
                army_markers.draw_compact_army_groups(self.game, pygame.Surface((400, 400)), groups)
            badges.assert_not_called()

    def test_stack_classification_is_cached_until_orders_or_viewer_change(self):
        planes = self.mission_units()
        index = unit_render_index.index_for(self.game)
        with patch.object(queries, "unit_map_stack_key", side_effect=AssertionError):
            overlay_renderer.draw_unit_icon(self.game, pygame.Surface((400, 400)),
                                            200, 200, self.province)
        planes[0]["order"] = {"type": "AIR_ATTACK", "target_id": 2}
        self.game._presentation_cache_revision += 1
        updated = unit_render_index.index_for(self.game)
        self.assertIsNot(index, updated)
        self.assertEqual(updated.stack_keys[id(planes[0])], ("AIR", "STRIKE"))
        self.game.session.player_country = "B"
        self.assertEqual(unit_render_index.index_for(self.game).stack_keys[id(planes[0])],
                         ("AIR", "NONE"))

    def drawn_boxes(self, x=200):
        """Return a digest of the pixels, and the units of each box from top to bottom."""
        surface = pygame.Surface((400, 400))
        self.game.unit_hover_hitboxes = []
        self.game.unit_stack_hitboxes = []
        overlay_renderer.draw_unit_icon(self.game, surface, x, 200, self.province)
        return (hashlib.sha256(pygame.image.tobytes(surface, "RGB")).hexdigest(),
                [[id(unit) for unit in box["units"]] for box in self.game.unit_hover_hitboxes])

    def box_stack_units(self):
        """Put three units that share one box on the tile."""
        units = [dict(self.units[0], unit_id=f"land-{index}", health=10) for index in range(3)]
        self.province["units"] = units
        self.game._presentation_cache_revision += 1
        return units

    def test_a_moving_map_draws_the_kept_box_arrangement_at_the_new_position(self):
        self.box_stack_units()
        _pixels, members = self.drawn_boxes(x=150)
        left = self.game.unit_hover_hitboxes[0]["rect"].left
        with patch.object(queries, "group_units_by_army", side_effect=AssertionError("Frame arranged the boxes")):
            _pixels, moved_members = self.drawn_boxes(x=250)
        self.assertEqual(moved_members, members)
        self.assertGreater(self.game.unit_hover_hitboxes[0]["rect"].left, left)

    def test_each_change_draws_the_same_boxes_as_an_empty_cache(self):
        units = self.box_stack_units()
        self.game.is_unit_selected = lambda unit: unit["unit_id"] in selected
        selected = set()
        session = self.game.session

        def refresh(change):
            change()
            self.game._presentation_cache_revision += 1

        def play_one_unit():
            session.tactical_mode, session.player_unit = True, units[1]

        army = {"id": "one", "unit_ids": [units[0]["unit_id"]]}
        # The first six changes come without a refresh. World changes always bring one.
        changes = {
            "select": lambda: selected.add(units[2]["unit_id"]),
            "select another": lambda: (selected.clear(), selected.add(units[1]["unit_id"])),
            "clear the selection": selected.clear,
            "play one unit": play_one_unit,
            "play another unit": lambda: setattr(session, "player_unit", units[2]),
            "leave tactical play": lambda: setattr(session, "tactical_mode", False),
            "form an army": lambda: refresh(lambda: self.game.world.nation_data["A"].update(armies=[army])),
            "damage a stack": lambda: refresh(lambda: units[0].update(health=100)),
            "change the owner": lambda: refresh(lambda: units[1].update(owner="B")),
            "lose a unit": lambda: refresh(lambda: self.province["units"].remove(units[2])),
        }
        before = self.drawn_boxes()
        for name, change in changes.items():
            with self.subTest(change=name):
                change()
                kept = self.drawn_boxes()
                self.game._unit_render_index_cache = None
                self.assertEqual(kept, self.drawn_boxes())
                self.assertNotEqual(kept, before)
                before = kept

    def test_a_box_shows_only_the_units_that_are_visible_now(self):
        units = self.box_stack_units()
        for visible in (units, units[:2], units[1:], units[:1]):
            with patch.object(queries, "filter_visible_units", return_value=visible):
                _pixels, members = self.drawn_boxes()
            self.assertEqual(members, [[id(unit) for unit in visible]])

    def test_mission_change_preserves_the_compact_marker_without_restarting_animation(self):
        planes = self.mission_units()
        self.province["units"] = planes[:1]
        self.game.camera.zoom = 0.2
        duration_ms = round(army_markers.ARMY_GROUP_TRANSITION_SECONDS * 1000)
        with patch.object(c, "ARMY_GROUP_ANIMATIONS", True), \
             patch.object(overlay_renderer.pygame.time, "get_ticks", return_value=0):
            idle_groups = army_markers.compact_area_unit_groups(self.game, set(), set())
            army_markers.army_group_presentation(self.game, idle_groups, set())
        with patch.object(overlay_renderer.pygame.time, "get_ticks", return_value=duration_ms):
            _groups, moving, _suppressed = army_markers.army_group_presentation(self.game, idle_groups, set())
            self.assertEqual(moving, [])
            planes[0]["order"] = {"type": "AIR_ATTACK", "target_id": 2}
            self.game._presentation_cache_revision += 1
            strike_groups = army_markers.compact_area_unit_groups(self.game, set(), set())
            groups, moving, suppressed = army_markers.army_group_presentation(
                self.game, strike_groups, set())
        self.assertEqual([group["presentation_id"] for group in groups],
                         [group["presentation_id"] for group in idle_groups])
        self.assertEqual(moving, [])
        self.assertEqual(suppressed, {id(planes[0])})

    def test_zoomed_out_aircraft_keep_their_armies_separate(self):
        planes = self.mission_units()
        self.game.camera.zoom = 0.2
        self.game.world.nation_data["A"]["armies"] = [
            {"id": "first", "unit_ids": [unit["unit_id"] for unit in planes[:3]]},
            {"id": "second", "unit_ids": [unit["unit_id"] for unit in planes[3:5]]}]
        groups = army_markers.compact_army_groups(self.game, set())
        self.assertEqual([group["army"]["id"] for group in groups], ["first", "second"])
        self.assertEqual([group["units"] for group in groups], [planes[:3], planes[3:5]])
        areas = army_markers.compact_area_unit_groups(
            self.game, set(), {id(unit) for unit in planes[:5]})
        air_areas = [group for group in areas if group["units"][0]["type"] == "Test Plane"]
        self.assertEqual([group["units"] for group in air_areas], [planes[5:]])

    def test_zoomed_out_selected_and_transition_aircraft_hide_mission_badges(self):
        self.mission_units()
        self.game.camera.zoom = 0.2
        self.game.is_unit_selected = lambda _unit: True
        with patch.object(unit_boxes, "draw_stack_badge") as badges:
            overlay_renderer.draw_unit_icon(self.game, pygame.Surface((400, 400)),
                                            200, 200, self.province)
        badges.assert_not_called()
        air_boxes = [box for box in self.game.unit_stack_hitboxes
                     if box["units"][0]["type"] == "Test Plane"]
        self.assertEqual([box["units"] for box in air_boxes], [self.province["units"][2:]])
        self.game.unit_stack_hitboxes = []
        self.game.camera.pos = pygame.Vector2()
        self.game.top_ui_height = 0
        plane = self.province["units"][-1]
        with patch.object(unit_boxes, "draw_stack_badge") as badges:
            overlay_renderer.draw_army_group_transition_units(
                self.game, pygame.Surface((400, 400)),
                [{"unit": plane, "province": self.province, "position": (100, 100)}])
        badges.assert_not_called()

    def test_foreign_or_fogged_orders_do_not_reveal_missions(self):
        planes = self.mission_units()
        self.game.session.player_country = "B"
        with patch.object(unit_boxes, "draw_stack_badge", wraps=unit_boxes.draw_stack_badge) as badges:
            overlay_renderer.draw_unit_icon(self.game, pygame.Surface((400, 400)),
                                            200, 200, self.province)
        self.assertTrue(all(call.args[2] is None for call in badges.call_args_list))
        for viewer, preview in (("Spectator", False), ("B", True)):
            self.game.session.player_country = viewer
            self.game.session.viewing_ai_moves = preview
            self.assertEqual(unit_render_index.index_for(self.game).stack_keys[id(planes[4])],
                             ("AIR", "STRIKE"))
        with patch.object(unit_boxes, "draw_stack_badge") as badges:
            overlay_renderer.draw_unit_icon(self.game, pygame.Surface((400, 400)),
                                            200, 200, self.province, is_partial=True)
        badges.assert_not_called()

    def test_tactical_selection_groups_units_and_picks_from_the_clicked_stack(self):
        pygame.font.init()
        units = [dict(self.units[0], unit_id=f"land-{index}") for index in range(2)]
        self.province.update(owner="A", units=units)
        self.game.session.tactical_mode = True
        self.game.session.selection_mode = True
        self.game.session.player_country = "Spectator"
        self.game.show_feedback = Mock()
        for zoom in (0.2, 4):
            with self.subTest(zoom=zoom):
                self.game.camera.zoom = zoom
                self.game.unit_hover_hitboxes = []
                self.game.unit_stack_hitboxes = []
                overlay_renderer.draw_unit_icon(self.game, pygame.Surface((400, 400)),
                                                200, 200, self.province)
                self.assertEqual([box["units"] for box in self.game.unit_hover_hitboxes], [units])
                self.assertEqual(self.game.unit_stack_hitboxes, [])
                stack = self.game.unit_hover_hitboxes[0]
                with (patch("screens.setup.player_setup.pickers.open_listbox_selector") as picker,
                      patch("screens.setup.player_setup.sound_effects.play_ui_sound")):
                    self.assertTrue(map_input._select_tactical_unit_stack(self.game, stack["rect"].center))
                    labels, on_select = picker.call_args.args[-2:]
                    self.assertEqual(len(labels), len(units))
                    on_select(labels[1])
                self.assertIs(self.game.pending_unit, units[1])
                self.assertEqual(self.game.pending_selection, "A")
                self.assertIs(self.game.selected_province, self.province)

    def test_tactical_play_draws_only_the_players_division_apart_at_all_zooms(self):
        # The first patrol plane normally shares a stack with the second.
        player = self.mission_units()[0]
        self.game.session.tactical_mode = True
        self.game.session.player_unit = player

        def stacks(selection_mode):
            self.game.session.selection_mode = selection_mode
            self.game.unit_stack_hitboxes = []
            self.game._presentation_cache_revision += 1
            overlay_renderer.draw_unit_icon(self.game, pygame.Surface((400, 400)),
                                            200, 200, self.province)
            return [[unit["unit_id"] for unit in box["units"]]
                    for box in self.game.unit_stack_hitboxes]

        for zoom in (0.2, 4):
            with self.subTest(zoom=zoom):
                self.game.camera.zoom = zoom
                # Before play starts, the unit picker keeps the normal stacks.
                normal = stacks(True)
                self.assertTrue(any(player["unit_id"] in ids and len(ids) > 1 for ids in normal))
                expected = [[player["unit_id"]]] + [
                    rest for rest in ([uid for uid in ids if uid != player["unit_id"]] for ids in normal) if rest]
                self.assertCountEqual(stacks(False), expected)

    def preview_lines(self, visible=True):
        pygame.font.init()
        font = pygame.font.Font(None, 16)
        self.game.small_font = SimpleNamespace(render=Mock(wraps=font.render))
        self.game.hovered_province = self.province
        self.game.base_layer = "POLITICAL"
        self.game.secondary_mode = "UNITS"
        with patch.object(queries, "is_province_visible", return_value=visible):
            tooltip.draw_tooltip(self.game, pygame.Surface((400, 400)))
        return [call.args[0] for call in self.game.small_font.render.call_args_list]

    def test_hover_preview_uses_cached_map_filter_membership(self):
        for view_filter in queries.UNIT_VIEW_FILTERS:
            with self.subTest(view_filter=view_filter):
                self.game.unit_view_filter = view_filter
                expected = unit_render_index.index_for(self.game).view_records
                with patch.object(queries, "unit_matches_view_filter", side_effect=AssertionError):
                    lines = self.preview_lines()
                listed = [unit for unit in self.units if any(unit["type"] in line for line in lines)]
                self.assertEqual(listed, [unit for unit, _province in expected])
                self.assertEqual(self.province["units"], self.units)

    def test_preview_limit_applies_after_category_filtering(self):
        self.game.unit_view_filter = "AIR"
        planes = [dict(self.units[2], unit_id=f"plane-{index}")
                  for index in range(tooltip.UNIT_PREVIEW_LIMIT + 2)]
        self.province["units"] = [self.units[0]] * tooltip.UNIT_PREVIEW_LIMIT + planes
        lines = self.preview_lines()
        self.assertEqual(sum(self.units[2]["type"] in line for line in lines),
                         tooltip.UNIT_PREVIEW_LIMIT)
        self.assertFalse(any(self.units[0]["type"] in line for line in lines))
        self.assertIn(str(len(planes) - tooltip.UNIT_PREVIEW_LIMIT), lines[-1])

    def test_preview_keeps_fog_and_submarine_visibility(self):
        self.game.unit_view_filter = "NAVAL"
        submarine = {"type": "Submarine I", "owner": "B"}
        queries.get_unit_library()[submarine["type"]] = {"naval_unit": True}
        self.province["units"] = [self.units[1], submarine]
        self.assertIn(submarine, unit_render_index.index_for(
            self.game).view_units_by_province[id(self.province)])
        lines = self.preview_lines()
        self.assertTrue(any(self.units[1]["type"] in line for line in lines))
        self.assertFalse(any(submarine["type"] in line for line in lines))
        self.game.partial_visible_provinces = {self.province["id"]}
        for view_filter in ("LAND", "AIR", "NAVAL"):
            self.game.unit_view_filter = view_filter
            partial_lines = self.preview_lines(visible=False)
            self.game.partial_visible_provinces = set()
            self.assertEqual(partial_lines, self.preview_lines(visible=False))
            self.game.partial_visible_provinces = {self.province["id"]}
            self.assertFalse(any(unit["type"] in line
                                 for unit in self.province["units"] for line in partial_lines))
        self.game.session.player_country = "Spectator"
        self.game.world.nation_data["Spectator"] = {}
        self.assertTrue(any(submarine["type"] in line for line in self.preview_lines()))

    def test_selected_province_roster_retains_other_categories(self):
        from ui.panels import sidebar_info
        self.game.unit_view_filter = "AIR"
        with (patch.object(queries, "is_province_in_active_combat", return_value=False),
              patch.object(sidebar_info.combat_rules, "build_battle",
                           return_value=SimpleNamespace(profiles={}))):
            sidebar_info.prepare_unit_roster(self.game, self.province)
        rows = self.game._unit_roster_cache[self.province["id"]][2]
        self.assertEqual(set(rows), {id(unit) for unit in self.units})

    def test_filter_membership_is_cached_and_world_units_are_preserved(self):
        self.game.unit_view_filter = "AIR"
        first = unit_render_index.index_for(self.game)
        self.assertEqual(first.view_records, ((self.units[2], self.province),))
        self.assertEqual(len(first.records), len(self.units))
        with patch.object(queries, "unit_matches_view_filter", side_effect=AssertionError):
            self.assertIs(unit_render_index.index_for(self.game), first)
        self.game.unit_view_filter = "LAND"
        second = unit_render_index.index_for(self.game)
        self.assertIsNot(first, second)
        self.assertEqual(second.view_records, ((self.units[0], self.province),))
        self.units[0]["type"] = "Test Plane"
        self.game._presentation_cache_revision += 1
        self.assertEqual(unit_render_index.index_for(self.game).view_records, ())
        self.assertEqual(len(self.province["units"]), len(self.units))

    def test_only_matching_visible_units_publish_selection_and_hover_boxes(self):
        surface = pygame.Surface((300, 300))
        for tactical in (False, True):
            self.game.session.tactical_mode = tactical
            self.game.session.player_unit = self.units[2] if tactical else None
            for view_filter, expected in (("NAVAL", [self.units[1]]),
                                          ("LAND", [self.units[0]]),
                                          ("AIR", [self.units[2]]),
                                          ("ALL", self.units)):
                self.game.unit_view_filter = view_filter
                self.game.unit_hover_hitboxes = []
                self.game.unit_stack_hitboxes = []
                overlay_renderer.draw_unit_icon(self.game, surface, 100, 100, self.province)
                self.assertEqual({id(unit) for box in self.game.unit_hover_hitboxes
                                  for unit in box["units"]}, {id(unit) for unit in expected})
                self.assertEqual({id(unit) for box in self.game.unit_stack_hitboxes
                                  for unit in box["units"]}, {id(unit) for unit in expected})
        self.game.unit_view_filter = "AIR"
        self.game.unit_hover_hitboxes = []
        with patch.object(queries, "filter_visible_units", return_value=[]):
            overlay_renderer.draw_unit_icon(self.game, surface, 100, 100, self.province)
        self.assertEqual(self.game.unit_hover_hitboxes, [])

    def test_mixed_armies_and_foreign_area_markers_count_only_matching_members(self):
        self.game.camera.zoom = army_markers.ARMY_GROUP_ICON_MAX_ZOOM
        self.game.unit_view_filter = "AIR"
        self.game.world.nation_data["A"]["armies"] = [{
            "id": "mixed", "unit_ids": [unit["unit_id"] for unit in self.units]}]
        groups = army_markers.compact_army_groups(self.game, set())
        self.assertEqual([group["units"] for group in groups], [[self.units[2]]])
        self.game.world.nation_data["A"]["armies"] = []
        self.game.session.player_country = "Spectator"
        groups = army_markers.compact_area_unit_groups(self.game, set(), set())
        self.assertEqual([group["units"] for group in groups], [[self.units[2]]])
        self.game.visible_provinces = set()
        self.assertEqual(army_markers.compact_area_unit_groups(self.game, set(), set()), [])

    def test_area_clusters_are_shared_until_units_fog_or_armies_change(self):
        self.game.camera.zoom = army_markers.ARMY_GROUP_ICON_MAX_ZOOM
        clusters = army_markers._nearby_area_clusters

        def rebuilds(organized=frozenset()):
            with patch.object(army_markers, "_nearby_area_clusters", side_effect=clusters) as cluster:
                groups = army_markers.compact_area_unit_groups(self.game, set(), set(organized))
            return cluster.called, [group["units"] for group in groups]

        everyone = [[unit] for unit in self.units]
        self.assertEqual(rebuilds(), (True, everyone))
        self.game.camera.zoom /= 2
        self.assertEqual(rebuilds(), (False, everyone))
        self.game.is_unit_selected = lambda unit: unit is self.units[0]
        self.assertEqual(rebuilds(), (False, everyone[1:]))
        self.game.is_unit_selected = lambda _unit: False
        self.assertEqual(rebuilds({id(self.units[0])}), (True, everyone[1:]))
        self.game.visible_provinces = set()
        self.assertEqual(rebuilds(), (False, []))
        self.game.visible_provinces = {1}
        self.assertEqual(rebuilds(), (True, everyone))
        self.province["units"] = self.units[:2]
        self.game._presentation_cache_revision += 1
        self.assertEqual(rebuilds(), (True, everyone[:2]))

    def test_views_without_units_skip_provinces_outside_the_viewport(self):
        far_away = {"id": 2, "center": (100000, 100), "units": []}
        self.game.world.map_data["two"] = far_away
        self.game.camera.pos = pygame.Vector2()
        self.game.top_ui_height = 0
        surface = pygame.Surface((400, 400))
        index = unit_render_index.index_for(self.game)
        (province, x, y), = index.culled_provinces(self.game, surface)
        self.assertIs(province, self.province)
        self.assertEqual((x, y), queries.world_to_screen(self.province["center"], self.game))
        self.game.world.loop_map, self.game.world.map_w = True, 100000
        self.assertEqual([entry[0] for entry in index.culled_provinces(self.game, surface)], [self.province, far_away])

    def test_unknown_stacks_cannot_reveal_their_domain(self):
        surface = pygame.Surface((300, 300))
        with patch.object(unit_boxes, "unknown_box",
                          return_value=pygame.Surface((20, 20))) as unknown:
            for view_filter in queries.UNIT_VIEW_FILTERS:
                self.game.unit_view_filter = view_filter
                unknown.reset_mock()
                overlay_renderer.draw_unit_icon(
                    self.game, surface, 100, 100, self.province, is_partial=True)
                self.assertEqual(unknown.call_count, int(view_filter == "ALL"))

    def test_combat_display_and_hit_testing_share_filtered_cached_forecasts(self):
        land, _ship, air = self.units
        records = [
            {"unit_ids": {id(land)}, "information_available": True},
            {"unit_ids": {id(air)}, "information_available": True},
            {"unit_ids": {id(air)}, "information_available": False},
        ]
        self.game.unit_view_filter = "AIR"
        self.game._combat_bubble_records_cache = (
            (self.game._presentation_cache_revision, self.game.session.player_country,
             id(None), id(None), c.BATTLE_DISPLAY_MODE), records)
        with (patch.object(combat_bubbles, "combat_bubbles_are_visible", return_value=True),
              patch.object(queries, "get_combat_predictions", side_effect=AssertionError)):
            first = combat_bubbles.combat_bubble_records(self.game)
            self.assertEqual(first, [records[1]])
            self.assertIs(combat_bubbles.combat_bubble_records(self.game), first)
            self.game.unit_view_filter = "LAND"
            self.assertEqual(combat_bubbles.combat_bubble_records(self.game), [records[0]])
            self.game.unit_view_filter = "ALL"
            self.assertIs(combat_bubbles.combat_bubble_records(self.game), records)


class UnitViewControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app_harness.boot()
        cls.game = Map(load_path=app_harness.SCENARIO_PATH, is_scenario=True)
        cls.game.session.player_country = sorted(queries.get_living_nations(cls.game.world.map_data))[0]
        cls.game.session.selection_mode = False

    def setUp(self):
        self.game.selected_province = None
        self.game.unit_view_filter = queries.DEFAULT_UNIT_VIEW_FILTER
        self.game.unit_view_bar_collapsed = False
        self.game.unit_view_animation_start = None
        self.game.session.tactical_mode = False
        self.game.set_play_view_defaults()
        update_button_states(self.game)

    def test_filter_callbacks_clear_selection_without_changing_saved_state(self):
        game = self.game
        self.assertEqual(game.unit_view_filter, "ALL")
        buttons = list(game.unit_view_buttons.values())
        self.assertEqual(tuple(game.unit_view_buttons), queries.UNIT_VIEW_FILTERS)
        self.assertEqual([button.is_selected for button in buttons], [False, False, False, True])
        bar = ui_bars.map_unit_view_bar_rect(game)
        self.assertTrue(map_input.map_ui_bar_at_position(game, bar.center))
        for view_filter, button in game.unit_view_buttons.items():
            game.selected_unit_ids.add("old selection")
            game.army_group_transition_states["old"] = {}
            before = queries.build_save_dict(game)
            button.callback()
            self.assertEqual(game.unit_view_filter, view_filter)
            self.assertEqual(game.secondary_mode, "UNITS")
            self.assertTrue(button.is_selected)
            self.assertEqual(game.selected_unit_ids, set())
            self.assertEqual(game.army_group_transition_states, {})
            after = queries.build_save_dict(game)
            before.pop("generated_at")
            after.pop("generated_at")
            self.assertEqual(after, before)
            path = Path(c.ASSETS_DIR) / f"{view_filter.title()}.png"
            self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        game.selected_province = next(iter(game.world.map_data.values()))
        update_button_states(game)
        self.assertFalse(any(button.visible for button in buttons))
        self.assertIsNone(ui_bars.map_unit_view_bar_rect(game))

    def test_leaving_units_animates_before_hiding_controls_and_background(self):
        game = self.game
        for mode in ("ECONOMY", "RESOURCES", "BLANK"):
            with self.subTest(mode=mode):
                game.set_play_view_defaults()
                game.unit_view_animation_start = None
                update_button_states(game)
                button = game.unit_view_buttons["LAND"]
                button.is_pressed = True
                with patch.object(pygame.time, "get_ticks", return_value=1000):
                    game.set_view_mode(mode)
                update_button_states(game)
                self.assertEqual(game.unit_view_bar_progress, 1)
                self.assertIsNotNone(ui_bars.map_unit_view_bar_rect(game))
                self.assertFalse(button.is_pressed)
                self.assertTrue(game.btn_unit_view_toggle.disabled)
                game._advance_unit_view_animation(1050)
                update_button_states(game)
                self.assertGreater(game.unit_view_bar_progress, 0)
                self.assertLess(game.unit_view_bar_progress, 1)
                bar = ui_bars.map_unit_view_bar_rect(game)
                self.assertIsNotNone(bar)
                self.assertTrue(map_input.map_ui_bar_at_position(game, bar.center))
                with patch.object(game, "set_unit_view_filter") as change:
                    position = button.rect.center
                    for event_type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                        button.handle_event(pygame.event.Event(event_type, button=1, pos=position))
                    change.assert_not_called()
                game._advance_unit_view_animation(1100)
                update_button_states(game)
                self.assertEqual(game.unit_view_bar_progress, 0)
                self.assertIsNone(ui_bars.map_unit_view_bar_rect(game))
                self.assertIsNotNone(ui_bars.map_unit_view_toggle_rect(game))
                toggle = game.btn_unit_view_toggle
                self.assertTrue(toggle.disabled)
                position = toggle.rect.center
                with (patch.object(toggle, "callback") as toggle_action,
                      patch.object(pygame.mouse, "get_pos", return_value=position),
                      patch.object(map_input, "handle_map_events",
                                   side_effect=AssertionError("Disabled toggle click reached the map"))):
                    game.handle_events([
                        pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=position),
                        pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=position),
                    ])
                    toggle_action.assert_not_called()
                self.assertFalse(any(button.visible for button in game.unit_view_buttons.values()))
                self.assertFalse(game.unit_view_bar_collapsed)
                with patch.object(pygame.time, "get_ticks", return_value=1200):
                    game.set_view_mode("UNITS")
                game._advance_unit_view_animation(1250)
                update_button_states(game)
                self.assertGreater(game.unit_view_bar_progress, 0)
                self.assertLess(game.unit_view_bar_progress, 1)
                game._advance_unit_view_animation(1300)
                update_button_states(game)
                self.assertEqual(game.unit_view_bar_progress, 1)
                self.assertFalse(game.btn_unit_view_toggle.disabled)

    def test_view_switch_preserves_manual_collapse(self):
        game = self.game
        game.unit_view_bar_collapsed = True
        update_button_states(game)
        for mode in ("ECONOMY", "RESOURCES", "BLANK", "UNITS"):
            game.set_view_mode(mode)
            update_button_states(game)
            self.assertEqual(game.unit_view_bar_progress, 0)
            self.assertIsNone(game.unit_view_animation_start)
            self.assertIsNone(ui_bars.map_unit_view_bar_rect(game))
            self.assertTrue(game.btn_unit_view_toggle.visible)
            self.assertEqual(game.btn_unit_view_toggle.disabled, mode != "UNITS")
            self.assertTrue(game.unit_view_bar_collapsed)

    def test_view_switch_reverses_animation_without_jumping(self):
        game = self.game
        with patch.object(pygame.time, "get_ticks", return_value=1000):
            game.set_view_mode("ECONOMY")
        game._advance_unit_view_animation(1050)
        halfway = game.unit_view_bar_progress
        with patch.object(pygame.time, "get_ticks", return_value=1050):
            game.set_view_mode("RESOURCES")
        self.assertEqual(game.unit_view_animation_start, 1000)
        self.assertEqual(game.unit_view_bar_progress, halfway)
        with patch.object(pygame.time, "get_ticks", return_value=1050):
            game.set_view_mode("UNITS")
        self.assertEqual(game.unit_view_bar_progress, halfway)
        game._advance_unit_view_animation(1100)
        self.assertGreater(game.unit_view_bar_progress, halfway)
        game._advance_unit_view_animation(1150)
        update_button_states(game)
        self.assertEqual(game.unit_view_bar_progress, 1)

    def test_toggle_clicks_preserve_filter_and_save_without_selecting_the_map(self):
        game = self.game
        game.set_unit_view_filter("AIR")
        before = queries.build_save_dict(game)
        before.pop("generated_at")
        toggle = game.btn_unit_view_toggle
        pending_button = game.unit_view_buttons["NAVAL"]
        pending_button.is_pressed = True
        clock = [1000]
        with (patch.object(pygame.time, "get_ticks", side_effect=lambda: clock[0]),
              patch.object(map_input.queries, "get_clicked_province",
                           side_effect=AssertionError("Toggle click reached the map")),
              patch.object(game, "set_unit_view_filter") as change_filter):
            for collapsed in (True, False):
                position = toggle.rect.center
                with patch.object(pygame.mouse, "get_pos", return_value=position):
                    game.handle_events([
                        pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=position),
                        pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=position),
                    ])
                self.assertEqual(game.unit_view_bar_collapsed, collapsed)
                self.assertTrue(toggle.visible)
                self.assertEqual(game.unit_view_filter, "AIR")
                self.assertIsNone(game.selected_province)
                self.assertFalse(pending_button.is_pressed)
                self.assertIsNotNone(game.unit_view_animation_start)
                clock[0] += 50
                game._advance_unit_view_animation()
                update_button_states(game)
                self.assertGreater(game.unit_view_bar_progress, 0)
                self.assertLess(game.unit_view_bar_progress, 1)
                self.assertIsNotNone(ui_bars.map_unit_view_bar_rect(game))
                self.assertTrue(map_input.map_ui_bar_at_position(game, toggle.rect.center))
                filter_position = pending_button.rect.center
                with patch.object(pygame.mouse, "get_pos", return_value=filter_position):
                    game.handle_events([
                        pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=filter_position),
                        pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=filter_position),
                    ])
                change_filter.assert_not_called()
                clock[0] += 49
                game._advance_unit_view_animation()
                self.assertIsNotNone(game.unit_view_animation_start)
                clock[0] += 1
                game._advance_unit_view_animation()
                update_button_states(game)
                self.assertIsNone(game.unit_view_animation_start)
                self.assertEqual(ui_bars.map_unit_view_bar_rect(game) is None, collapsed)
                self.assertNotEqual(toggle.rect.center, position)
                self.assertEqual(map_input.map_ui_bar_at_position(game, position), not collapsed)
            pending_button.handle_event(pygame.event.Event(
                pygame.MOUSEBUTTONUP, button=1, pos=pending_button.rect.center))
            change_filter.assert_not_called()
        after = queries.build_save_dict(game)
        after.pop("generated_at")
        self.assertEqual(after, before)

    def test_reversing_the_animation_continues_from_its_current_position(self):
        game = self.game
        with patch.object(pygame.time, "get_ticks", return_value=1000):
            game.toggle_unit_view_bar()
        game._advance_unit_view_animation(1050)
        halfway = game.unit_view_bar_progress
        with patch.object(pygame.time, "get_ticks", return_value=1050):
            game.toggle_unit_view_bar()
        self.assertEqual(game.unit_view_bar_progress, halfway)
        game._advance_unit_view_animation(1100)
        self.assertGreater(game.unit_view_bar_progress, halfway)
        self.assertLess(game.unit_view_bar_progress, 1)
        game._advance_unit_view_animation(1150)
        update_button_states(game)
        self.assertEqual(game.unit_view_bar_progress, 1)
        self.assertIsNone(game.unit_view_animation_start)
        self.assertTrue(all(button.visible for button in game.unit_view_buttons.values()))

    def test_moving_toggle_consumes_release_after_it_moves_away(self):
        game = self.game
        with patch.object(pygame.time, "get_ticks", return_value=1000):
            game.toggle_unit_view_bar()
        game._advance_unit_view_animation(1050)
        update_button_states(game)
        toggle = game.btn_unit_view_toggle
        position = toggle.rect.center
        with (patch.object(pygame.mouse, "get_pos", return_value=position),
              patch.object(map_input, "handle_map_events",
                           side_effect=AssertionError("Toggle release reached the map"))):
            game.handle_events([pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=position)])
            self.assertTrue(toggle.is_pressed)
            game._advance_unit_view_animation(1075)
            update_button_states(game)
            self.assertFalse(toggle.rect.collidepoint(position))
            game.handle_events([pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=position)])
        self.assertFalse(toggle.is_pressed)
        self.assertTrue(game.unit_view_bar_collapsed)

    def test_toggle_follows_existing_mode_and_panel_visibility(self):
        game = self.game
        for collapsed in (False, True):
            game.unit_view_bar_collapsed = collapsed
            for changes, visible in (
                    ({"tactical_mode": True}, True),
                    ({"player_country": "Spectator"}, True),
                    ({"mode": TOURNAMENT}, True),
                    ({"mode": MAP_EDITOR}, True),
                    ({"selection_mode": True}, False),
                    ({"hide_raised_rect": True}, False),
                    ({"ai_is_thinking": True}, False),
                    ({"selected_province": next(iter(game.world.map_data.values()))}, False)):
                with self.subTest(collapsed=collapsed, changes=tuple(changes)):
                    with app_harness.patch_map(game, **changes):
                        update_button_states(game)
                        self.assertEqual(game.btn_unit_view_toggle.visible, visible)
                        self.assertEqual(ui_bars.map_unit_view_toggle_rect(game) is not None, visible)
                        self.assertEqual(any(button.visible for button in game.unit_view_buttons.values()),
                                         visible and not collapsed)
        update_button_states(game)

    def test_changing_unit_filter_does_not_switch_or_announce_a_map_view(self):
        game = self.game
        for mode in ("UNITS", "ECONOMY"):
            game.secondary_mode = mode
            with (patch.object(game, "set_view_mode") as switch_view,
                  patch.object(game, "show_feedback") as feedback):
                game.set_unit_view_filter("AIR")
            self.assertEqual(game.secondary_mode, mode)
            switch_view.assert_not_called()
            feedback.assert_not_called()

    def test_editor_filter_callbacks_keep_editor_tools_and_hide_gameplay_controls(self):
        game = self.game
        with app_harness.patch_map(game, mode=MAP_EDITOR, player_country="Editor"):
            update_button_states(game)
            for view_filter, button in game.unit_view_buttons.items():
                button.callback()
                self.assertEqual(game.unit_view_filter, view_filter)
                self.assertTrue(button.visible)
                self.assertTrue(button.is_selected)
                self.assertTrue(game.btn_ed_unit.visible)
                self.assertFalse(game.btn_next_turn.visible)
                self.assertFalse(game.can_select_map_units())
        update_button_states(game)

    def test_order_arrows_follow_the_unit_filter(self):
        game = self.game
        library = {"Test Land": {}, "Test Ship": {"naval_unit": True},
                   "Test Plane": {"air_role": "fighter"}}
        units = [{"type": name, "owner": game.session.player_country,
                  "order": {"type": "MOVE", "path": [index + 2]}}
                 for index, name in enumerate(library)]
        origin = {"id": 1, "center": (100, 100), "units": units}
        with (app_harness.patch_map(game, map_data={"one": origin},
                         _unit_render_index_cache=None),
              patch.object(queries, "get_unit_library", return_value=library),
              patch.object(overlay_renderer, "draw_overlay_content", return_value=[]),
              patch.object(order_arrows, "draw_midpoint_bounces"),
              patch.object(combat_bubbles, "draw_combat_bubbles"),
              patch.object(map_renderer.country_names, "draw_country_names"),
              patch.object(order_arrows, "draw_split_movement_path") as arrows):
            for view_filter, expected in (("LAND", [[2]]), ("NAVAL", [[3]]),
                                          ("AIR", [[4]]), ("ALL", [[2], [3], [4]])):
                game.unit_view_filter = view_filter
                arrows.reset_mock()
                map_renderer.draw_map_screen(
                    game, pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
                self.assertEqual([call.args[3] for call in arrows.call_args_list], expected)

    def test_economy_hover_renders_conversion_with_a_province_selected(self):
        game = self.game
        player = game.session.player_country
        owned = next(tile for tile in game.world.map_data.values() if tile["owner"] == player)
        country = game.world.nation_data[player]
        font = Mock(wraps=game.small_font)
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        with (app_harness.patch_map(game, selected_province=owned, visible_provinces=None,
                                    small_font=font, base_layer="POLITICAL"),
              patch.dict(country, mat_to_fuel_slider=0.5, conscription_slider=1),
              patch.object(c, "COUNTRY_BASE_YIELDS", {"manpower": 0, "materials": 100, "fuel": 0}),
              patch.object(c, "FUEL_CONVERSION_RATIO", 0.1),
              patch.object(queries, "get_max_fuel_conversion", return_value=0.5),
              patch.object(queries, "get_clicked_province", return_value=owned)):
            game.refresh_ui()
            game.set_view_mode("ECONOMY")
            position = surface.get_rect().center
            map_input._update_map_hover(game, False, *position)
            with patch.object(pygame.mouse, "get_pos", return_value=position):
                map_renderer.draw_map_screen(game, surface)

        self.assertTrue(any(call.args[0].startswith("Fuel Conversion") for call in font.render.call_args_list))

    def _help_topic_with_inline_icons(self, popup):
        """Return the index and text of the shipped Help text that shows inline icons."""
        for index, (category_index, topic_index) in enumerate(popup.topics):
            for block in popup.categories[category_index]["topics"][topic_index]["blocks"]:
                if "[icon:" in block.get("text", ""):
                    return index, block["text"]
        self.fail("No Help text shows inline icons.")

    def test_tutorial_shows_every_filter_icon_and_caches_it_before_drawing(self):
        from ui.dialogs import help_window
        icons = {}
        for index, view_filter in enumerate(queries.UNIT_VIEW_FILTERS):
            color = (40 + index * 30, 20, 70)
            icon = pygame.Surface((20, 14))
            icon.fill(color)
            icons[view_filter.lower()] = icon
        self.addCleanup(setattr, _NavigationIntroPopup, "last_topic_index",
                        _NavigationIntroPopup.last_topic_index)
        with patch.dict(help_window.ui_elements.UI_ICONS, icons):
            popup = _NavigationIntroPopup(map_double(tactical_mode=False))
            topic, text = self._help_topic_with_inline_icons(popup)
            self.assertLessEqual(set(icons), set(re.findall(r"\[icon:([a-z_]+)", text)))
            popup.select_topic(topic)
        with patch.object(help_window, "render_inline_text", side_effect=AssertionError("Frame prepared tutorial")):
            popup.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))

    def test_tutorial_image_markers_preserve_text_and_image_order(self):
        from ui.dialogs import help_window
        icon = pygame.Surface((20, 10))
        icon.fill((17, 83, 121))
        note = "[icon:air:32] first\nChanged [icon:naval:12] repeated [icon:air] end"
        with patch.dict(help_window.ui_elements.UI_ICONS, {"air": icon, "naval": icon}):
            popup = _NavigationIntroPopup(map_double(tactical_mode=False))
            parts = popup._inline_parts(note, (225, 225, 225))
        groups = [image for text, image in parts if image is not None]
        self.assertEqual(len(groups), 3)
        self.assertIn((" first\n", None), parts)
        self.assertEqual(parts[-1], (" end", None))

    def test_tutorial_without_markers_keeps_plain_text(self):
        note = "Air and Naval can appear without images."
        popup = _NavigationIntroPopup(map_double(tactical_mode=False))
        self.assertEqual(popup._inline_parts(note, (225, 225, 225)), [(note, None)])

if __name__ == "__main__":
    unittest.main()
