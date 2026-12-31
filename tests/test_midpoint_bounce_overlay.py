"""Regression tests for the map's hostile head-on movement preview."""

import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch


from ui.rendering import army_markers, order_arrows
import pygame
from tests.stub_map_screen import map_double
from pygame.math import Vector2
from data.session_state import LOCAL_PLAY
from map_logic.system32 import combat_forecast, combat_processor, combat_rules, unit_events


def province(province_id, units):
    return {
        "id": province_id,
        "center": (province_id * 100, 100),
        "units": units,
    }


def moving_unit(owner, destination, attack=100):
    return {
        "type": "Infantry",
        "owner": owner,
        "order": {"type": "MOVE", "path": [destination]},
        "health": 100,
        "max_health": 100,
        "attack": attack,
        "defense": 0,
    }


class BouncePreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()
        pygame.display.set_mode((400, 300))
        from ui.rendering import symbol_loader
        symbol_loader.load_symbols()

    def setUp(self):
        self.screen = map_double()
        self.screen.session.player_country = "A"
        self.screen.session.viewing_ai_moves = False
        self.screen.session.mode = LOCAL_PLAY
        self.screen.world.map_data = {
            1: province(1, [moving_unit("A", 2)]),
            2: province(2, [moving_unit("B", 1)]),
        }
        self.screen.world.nation_data = {
            "A": {"at_war_with": ["B"]},
            "B": {"at_war_with": ["A"]},
        }

        self.screen.world.id_to_province = self.screen.world.map_data
        self.screen.camera = SimpleNamespace(
            zoom=army_markers.ARMY_GROUP_ICON_MAX_ZOOM + 0.1,
            tilt_factor=1.0, pos=Vector2(0, 0))
        self.screen.visible_provinces = None
        self.screen.partial_visible_provinces = set()
        self.screen.world.map_w = 400
        self.screen.world.loop_map = False
        self.screen.top_ui_height = 0

    def test_ai_move_view_shows_the_full_hostile_swap(self):
        self.screen.session.viewing_ai_moves = True

        self.assertEqual(
            [outcome["pair"] for outcome in order_arrows.midpoint_bounce_outcomes(self.screen)], [(1, 2)])

    def test_normal_play_does_not_reveal_the_enemy_order(self):
        self.assertEqual(
            [outcome["pair"] for outcome in order_arrows.midpoint_bounce_outcomes(self.screen)], [])

    def test_spectator_can_preview_the_full_board(self):
        self.screen.session.player_country = "Spectator"

        self.assertEqual(
            [outcome["pair"] for outcome in order_arrows.midpoint_bounce_outcomes(self.screen)], [(1, 2)])

    def test_a_forecast_runs_again_only_after_the_map_state_changes(self):
        self.screen.session.viewing_ai_moves = True
        with patch.object(combat_forecast, "meeting_overrun_side", return_value=None) as forecast:
            first = order_arrows.midpoint_bounce_outcomes(self.screen)
            self.assertIs(order_arrows.midpoint_bounce_outcomes(self.screen), first)
            forecast.assert_called_once()
            del self.screen.world.map_data[2]["units"][0]["order"]
            self.screen._presentation_cache_revision += 1
            self.assertEqual(order_arrows.midpoint_bounce_outcomes(self.screen), [])

    def test_a_one_volley_wipe_is_predicted_as_an_overrun(self):
        self.screen.session.viewing_ai_moves = True
        self.screen.world.map_data[1]["units"] = [moving_unit("A", 2, attack=1000)]
        self.screen.world.map_data[2]["units"] = [moving_unit("B", 1, attack=0)]

        outcome = order_arrows.midpoint_bounce_outcomes(self.screen)

        self.assertEqual(len(outcome), 1)
        self.assertTrue(outcome[0]["overrun"])
        self.assertEqual((outcome[0]["origin_id"], outcome[0]["target_id"]), (1, 2))

    def test_overrun_direction_follows_the_other_winner(self):
        self.screen.session.viewing_ai_moves = True
        self.screen.world.map_data[1]["units"] = [moving_unit("A", 2, attack=0)]
        self.screen.world.map_data[2]["units"] = [moving_unit("B", 1, attack=1000)]

        outcome = order_arrows.midpoint_bounce_outcomes(self.screen)

        self.assertTrue(outcome[0]["overrun"])
        self.assertEqual((outcome[0]["origin_id"], outcome[0]["target_id"]), (2, 1))

    def test_narrow_endpoint_prevents_an_overrun_in_either_direction(self):
        self.screen.session.viewing_ai_moves = True
        world = self.screen.world
        with patch.multiple(combat_rules.c, COMBAT_WIDTH=4, MIN_LANE_SLOTS_PER_SIDE=1,
                            COMBAT_WIDTH_BY_TERRAIN={"narrow": 2, "wide": 4}):
            for attacker in (1, 2):
                with self.subTest(attacker=attacker):
                    first, second = world.map_data.values()
                    first["terrain"], second["terrain"] = "narrow", "wide"
                    for tile, owner in ((first, "A"), (second, "B")):
                        attack = 1000 if tile["id"] == attacker else 0
                        tile["units"] = [moving_unit(owner, 3 - tile["id"], attack=attack)
                                         for _ in range(2)]
                    self.screen._presentation_cache_revision += 1
                    sides = [first["units"], second["units"]]
                    default_width = combat_forecast.estimated_combat_outcome(sides, world.nation_data)
                    self.assertEqual((default_width["winner_side"], default_width["turns"]),
                                     (attacker - 1, 1))

                    with unit_events.record_turn(self.screen):
                        before = copy.deepcopy(world.map_data)
                        outcome, = order_arrows.midpoint_bounce_outcomes(self.screen)
                    self.assertFalse(outcome["overrun"])
                    self.assertEqual(world.map_data, before)
                    self.assertEqual(world.unit_event_log["events"], [])

                    result = combat_processor.resolve_meeting_engagement(
                        first, second, *sides, world.nation_data)
                    self.assertTrue(result.survivors1 and result.survivors2)

    def test_tactical_crossing_preview_follows_the_player_in_both_directions(self):
        library = {"Fixture Infantry I": {"naval_unit": False, "bombard_range": 0}}
        for player_side in (1, 2):
            with self.subTest(player_side=player_side), \
                    patch("data.queries.get_unit_library", return_value=library), \
                    patch.object(combat_forecast, "meeting_overrun_side") as forecast:
                self.screen.session.viewing_ai_moves = True
                self.screen.session.tactical_mode = True
                for province in self.screen.world.map_data.values():
                    province["units"][0]["type"] = "Fixture Infantry I"
                self.screen.session.player_unit = self.screen.world.map_data[player_side]["units"][0]
                self.screen._presentation_cache_revision += 1
                outcome = order_arrows.midpoint_bounce_outcomes(self.screen)
                self.assertTrue(outcome[0]["overrun"])
                self.assertEqual((outcome[0]["origin_id"], outcome[0]["target_id"]),
                                 (player_side, 3 - player_side))
                forecast.assert_not_called()
                self.screen.session.viewing_ai_moves = False
                self.assertEqual(order_arrows.midpoint_bounce_outcomes(self.screen), [])

    def test_army_group_zoom_hides_bounce_and_overrun_previews(self):
        self.screen.session.viewing_ai_moves = True
        self.screen.camera.zoom = army_markers.ARMY_GROUP_ICON_MAX_ZOOM
        surface = pygame.Surface((400, 300), pygame.SRCALPHA)

        self.assertEqual(order_arrows.midpoint_bounce_outcomes(self.screen), [])
        order_arrows.draw_midpoint_bounces(self.screen, surface)

        self.assertFalse(any(
            surface.get_at((x, y)).a
            for x in range(surface.get_width())
            for y in range(surface.get_height())))

    def test_another_attacker_removes_the_tactical_crossing_preview_without_a_forecast(self):
        library = {"Fixture Infantry I": {"naval_unit": False, "bombard_range": 0}}
        self.screen.session.viewing_ai_moves = True
        self.screen.session.tactical_mode = True
        self.screen.world.map_data[3] = province(3, [moving_unit("B", 1)])
        for tile in self.screen.world.map_data.values():
            tile["units"][0]["type"] = "Fixture Infantry I"
        self.screen.session.player_unit = self.screen.world.map_data[1]["units"][0]
        with patch("data.queries.get_unit_library", return_value=library), \
                patch.object(combat_forecast, "meeting_overrun_side") as forecast:
            self.assertEqual(order_arrows.midpoint_bounce_outcomes(self.screen), [])
            forecast.assert_not_called()


if __name__ == "__main__":
    unittest.main()
