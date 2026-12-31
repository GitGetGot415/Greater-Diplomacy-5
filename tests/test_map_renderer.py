"""Map and hover surfaces reuse their caches until invalidation."""

import unittest
from unittest.mock import patch

import pygame

from ui.rendering import hover_renderer, map_renderer, unit_render_index
from ui.bars import ui_bars
import data.constants as c
from tests.stub_map_screen import map_double


class CheckerboardAnimationTests(unittest.TestCase):
    def test_cached_scrolling_buffers_do_not_inherit_native_display_alpha(self):
        surface_type = pygame.Surface

        def native_surface(size, flags=0, depth=0):
            # Model a native window whose default format includes pixel alpha.
            if not flags and not depth:
                return surface_type(size, pygame.SRCALPHA)
            return surface_type(size, flags, depth)

        for cache in (ui_bars.checkerboard_canvas, ui_bars._checkerboard_blend_buffers):
            cache.cache_clear()
            self.addCleanup(cache.cache_clear)
        with patch.object(pygame, "Surface", side_effect=native_surface):
            canvas = ui_bars.checkerboard_canvas((40, 30))
            buffers = ui_bars._checkerboard_blend_buffers((40, 30))
            self.assertIs(ui_bars.checkerboard_canvas((40, 30)), canvas)
            self.assertIs(ui_bars._checkerboard_blend_buffers((40, 30)), buffers)
        for surface in (canvas, *buffers):
            self.assertEqual(surface.get_masks()[3], 0)

    def test_speed_changes_and_pause_keep_the_current_phase(self):
        with patch.object(ui_bars, "_checkerboard_scroll_clock", None), \
                patch.object(c, "CHECKERBOARD_SCROLL_SPEED", 10), \
                patch.object(pygame.time, "get_ticks", return_value=1000) as ticks:
            self.assertEqual(ui_bars.checkerboard_scroll_offset(), 10)
            ticks.return_value = 2000
            self.assertEqual(ui_bars.checkerboard_scroll_offset(), 20)
            c.CHECKERBOARD_SCROLL_SPEED = 20
            self.assertEqual(ui_bars.checkerboard_scroll_offset(), 20)
            ticks.return_value = 2500
            self.assertEqual(ui_bars.checkerboard_scroll_offset(), 30)
            c.CHECKERBOARD_SCROLL_SPEED = 0
            self.assertEqual(ui_bars.checkerboard_scroll_offset(), 30)
            ticks.return_value = 3000
            self.assertEqual(ui_bars.checkerboard_scroll_offset(), 30)


class NonLoopingMapRendererTests(unittest.TestCase):
    def test_hover_glow_scale_reuses_unchanged_sticker(self):
        map_screen = map_double(
            hover_glow_surf=pygame.Surface((10, 10), pygame.SRCALPHA))

        with patch.object(hover_renderer.pygame.transform, "scale",
                          wraps=pygame.transform.scale) as scale:
            first = hover_renderer._scaled_hover_glow(map_screen, (20, 20))
            second = hover_renderer._scaled_hover_glow(map_screen, (20, 20))

        self.assertIs(first, second)
        self.assertEqual(scale.call_count, 1)

    def test_viewport_scale_reuses_unchanged_source_region(self):
        source = pygame.Surface((20, 20))
        map_screen = map_double()
        rect = pygame.Rect(2, 3, 10, 8)

        with patch.object(map_renderer.pygame.transform, "scale",
                          wraps=pygame.transform.scale) as scale:
            first = map_renderer._scaled_map_region(map_screen, source, rect, (30, 24))
            second = map_renderer._scaled_map_region(map_screen, source, rect, (30, 24))

        self.assertIs(first, second)
        self.assertEqual(scale.call_count, 1)

        map_renderer.clear_viewport_scale_cache(map_screen)
        third = map_renderer._scaled_map_region(map_screen, source, rect, (30, 24))
        self.assertIsNot(first, third)


class UnitLayerTests(unittest.TestCase):
    def setUp(self):
        self.screen = map_double(secondary_mode="UNITS", player_country="A", selected_unit_ids=set(),
                                 hovered_unit_stack=None, hovered_combat_bubble=None)
        self.background = pygame.Surface((40, 30))
        self.background.fill((40, 90, 160), (0, 0, 20, 30))

    def draw(self):
        """Draw one frame. Return its pixels and whether the units were drawn again."""
        half_transparent = pygame.Surface((20, 10), pygame.SRCALPHA)
        half_transparent.fill((200, 100, 50, 128))
        # The second blit overlaps the first and the border of the background.
        def units(_map_screen, surface):
            surface.blit(half_transparent, (5, 5))
            surface.blit(half_transparent, (15, 10))
        surface = self.background.copy()
        with patch.object(map_renderer, "draw_units_and_orders", side_effect=units) as draws:
            map_renderer.draw_unit_layer(self.screen, surface)
        fresh = self.background.copy()
        units(self.screen, fresh)
        for x in range(surface.get_width()):
            for y in range(surface.get_height()):
                for shown, expected in zip(surface.get_at((x, y)), fresh.get_at((x, y))):
                    self.assertAlmostEqual(shown, expected, delta=2)
        return draws.called

    def test_a_still_view_keeps_its_units_over_a_moving_background(self):
        self.assertTrue(self.draw())
        self.assertTrue(self.draw())
        self.assertFalse(self.draw())
        self.background.fill((90, 200, 30))
        self.assertFalse(self.draw())

    def test_every_change_of_the_view_or_the_map_draws_the_units_again(self):
        def set_hover():
            self.screen.hovered_unit_stack = {"province": {"id": 1}, "units": [{}]}

        def change_drag():
            self.screen.unit_selection_drag["current"] = (9, 9)

        changes = {
            "camera": lambda: setattr(self.screen.camera.pos, "x", self.screen.camera.pos.x + 1),
            "zoom": lambda: setattr(self.screen.camera, "zoom", self.screen.camera.zoom / 2),
            "map state": lambda: setattr(self.screen, "_presentation_cache_revision",
                                         self.screen._presentation_cache_revision + 1),
            "selection": lambda: self.screen.selected_unit_ids.add("unit"),
            "hovered stack": set_hover,
            "hovered battle": lambda: setattr(self.screen, "hovered_combat_bubble", {"kind": "province"}),
            "drag start": lambda: setattr(self.screen, "unit_selection_drag", {"start": (1, 1), "current": (2, 2)}),
            "drag": change_drag,
            "fog": lambda: setattr(self.screen, "visible_provinces", {1}),
            "view": lambda: setattr(self.screen, "secondary_mode", "ECONOMY"),
        }
        for name, change in changes.items():
            with self.subTest(change=name):
                self.draw()
                self.draw()
                self.assertFalse(self.draw())
                change()
                self.assertTrue(self.draw())
        self.draw()
        with patch.object(c, "UNIT_ART_STYLE", "another style"):
            self.assertTrue(self.draw())

    def test_a_moving_army_marker_draws_the_units_in_every_frame(self):
        self.screen.army_group_transition_states = {"army": {"phase": "compress"}}
        for _ in range(3):
            self.assertTrue(self.draw())
        self.screen.army_group_transition_states["army"]["phase"] = "collapsed"
        self.draw()
        self.draw()
        self.assertFalse(self.draw())


class ViewableOrderTests(unittest.TestCase):
    def test_the_index_lists_only_orders_that_the_player_can_see(self):
        order = {"type": "MOVE", "path": [2]}
        plane = {"type": "Plane", "owner": "A", "order": order}
        ship = {"type": "Ship", "owner": "A", "carrier_aircraft": [plane]}
        mine, idle = {"type": "Infantry", "owner": "A", "order": order}, {"type": "Infantry", "owner": "A"}
        foreign = {"type": "Infantry", "owner": "B", "order": order}
        tile = {"id": 1, "center": (0, 0), "units": [ship, mine, idle, foreign]}
        screen = map_double(map_data={1: tile}, player_country="A", nation_data={"A": {}, "B": {}})
        own_orders = [(tile, mine, mine, order), (tile, ship, plane, order)]
        self.assertEqual(list(unit_render_index.index_for(screen).viewable_orders), own_orders)
        screen.session.viewing_ai_moves = True
        self.assertEqual(list(unit_render_index.index_for(screen).viewable_orders),
                         [own_orders[0], (tile, foreign, foreign, order), own_orders[1]])


if __name__ == "__main__":
    unittest.main()
