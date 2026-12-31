"""The factory table lists every factory, and cancelling started production asks first."""

import copy
import unittest
from unittest import mock

import pygame

import data.constants as c
from data import queries
from map_logic.actions import production_actions
from tests import app_harness

BUILD_TURNS = 5


class FactoriesScreenTests(unittest.TestCase):
    def setUp(self):
        app_harness.boot()
        self.game = app_harness.boot_map()
        self.country = self.game.session.player_country
        library = copy.deepcopy(queries.get_unit_library(self.game))
        self.unit_name = next(iter(library))
        library[self.unit_name]["production_time"] = BUILD_TURNS
        buildings = copy.deepcopy(queries.get_building_library(self.game))
        self.building_name = next(iter(buildings))
        self.enterContext(mock.patch.object(queries, "get_unit_library", return_value=library))
        self.enterContext(mock.patch.object(queries, "get_building_library", return_value=buildings))
        self.enterContext(app_harness.patch_map(
            self.game, map_data=copy.deepcopy(self.game.world.map_data),
            nation_data=copy.deepcopy(self.game.world.nation_data),
            selected_province=None, tactical_mode=False))
        for province in self.game.world.map_data.values():
            province["unit_queue"], province["building_queue"] = [], []
        self.province = next(province for province in self.game.world.map_data.values()
                             if province.get("owner") == self.country)
        self.province["units"] = []
        self.started = self.queue_order("unit_queue", {"unit_type": self.unit_name})
        self.started["turns_remaining"] -= 1
        self.new = self.queue_order("unit_queue", {"unit_type": self.unit_name})
        self.building = self.queue_order("building_queue", {"item_name": self.building_name})

    def queue_order(self, queue, intent):
        order = production_actions.preview_production(self.game, self.country, self.province, queue, intent).order
        self.province[queue].append(order)
        return order

    def open_screen(self):
        from screens.game.factories_screen import Factories_Screen
        screen = Factories_Screen(self.game)
        screen.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        return screen

    def set_factories(self, *provinces):
        for province in self.game.world.map_data.values():
            province["buildings"] = ["Basic Factory"] if any(province is chosen for chosen in provinces) else []

    def press(self, screen, position, drag=0):
        x, y = position
        for kind, pos in ((pygame.MOUSEBUTTONDOWN, (x, y)), (pygame.MOUSEBUTTONUP, (x, y + drag))):
            screen.handle_events([pygame.event.Event(kind, pos=pos, button=1)])

    def test_busy_and_idle_factories_are_listed_with_their_queues(self):
        idle = next(province for province in self.game.world.map_data.values()
                    if province.get("owner") == self.country and province is not self.province)
        self.set_factories(self.province, idle)
        screen = self.open_screen()
        self.assertEqual([row["province"]["id"] for row in screen.rows], [idle["id"], self.province["id"]])
        empty, busy = screen.rows
        self.assertEqual(empty["unit_queue"], empty["building_queue"])
        self.assertIn(str(self.started["turns_remaining"]), busy["unit_queue"])
        self.assertIn("+1", busy["unit_queue"])
        self.assertIn(self.building_name, busy["building_queue"])
        for column in screen.columns:
            screen.sort_by(column)
            screen.sort_by(column)

    def test_a_row_click_selects_the_province_and_a_drag_does_not(self):
        self.set_factories(self.province)
        screen = self.open_screen()
        position = screen.row_hitboxes[0][0].center
        self.press(screen, position, drag=40)
        self.assertFalse(screen.done)
        self.press(screen, position)
        self.assertTrue(screen.done)
        self.assertIs(self.game.selected_province, self.province)

    def open_province_screen(self):
        from screens.game.production import Production_Screen
        screen = Production_Screen()
        screen.start_with_province(self.province, self.game)
        return screen

    def test_the_rush_button_toggles_only_its_own_order(self):
        screen = self.open_province_screen()
        last_turn = self.queue_order("unit_queue", {"unit_type": self.unit_name})
        last_turn["turns_remaining"] = 1
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        before = copy.deepcopy(self.province["unit_queue"])

        def click_rush(index):
            screen.draw(surface)
            rect = next(rect for rect, row in screen.rush_hitboxes if row == index)
            screen.additional_events(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=rect.center, button=1))

        screen.draw(surface)
        self.assertEqual([row for _rect, row in screen.rush_hitboxes], [0, 1])
        click_rush(1)
        self.assertEqual([production_actions.is_rushed(order) for order in self.province["unit_queue"]], [False, True, False])
        self.assertEqual(self.province["unit_queue"][1]["turns_remaining"], BUILD_TURNS - 1)
        click_rush(1)
        self.assertEqual(self.province["unit_queue"], before)

    def test_a_long_queue_scrolls_without_moving_the_build_list(self):
        screen = self.open_province_screen()
        for _ in range(30):
            self.queue_order("unit_queue", {"unit_type": self.unit_name})
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        screen.draw(surface)
        queue, listing = screen.queue_scrolls["unit_queue"], screen.scroll
        self.assertLess(queue.limit, 0)
        with mock.patch("pygame.mouse.get_pos", return_value=queue.content_rect.center):
            screen.additional_events(pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=-1))
        self.assertLess(queue.value, 0)
        self.assertEqual(listing.value, 0)
        queue.value = queue.limit
        screen.draw(surface)
        unit_buttons = [(rect, index) for rect, index, kind in screen.cancel_hitboxes if kind == "unit"]
        self.assertEqual(unit_buttons[-1][1], len(self.province["unit_queue"]) - 1)
        self.assertNotIn(0, [index for _rect, index in unit_buttons])
        self.assertTrue(all(queue.content_rect.contains(rect) for rect, _index in unit_buttons if rect.height))

    def test_only_a_left_click_uses_the_queue_buttons(self):
        screen = self.open_province_screen()
        screen.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        before = copy.deepcopy(self.province)
        rects = [rect for rect, *_ in screen.cancel_hitboxes + screen.rush_hitboxes]
        with mock.patch("ui.dialogs.ask_yes_no") as ask:
            for rect in rects:
                for options in ({"button": 3}, {"button": 4}, {"button": 5}, {"button": 1, "mobile_drag": True}):
                    screen.additional_events(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=rect.center, **options))
        ask.assert_not_called()
        self.assertEqual(self.province, before)

    def test_queue_cards_are_rebuilt_only_when_an_order_changes(self):
        screen = self.open_province_screen()
        surface = pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT))
        screen.draw(surface)
        cards = screen.queue_cards
        screen.draw(surface)
        self.assertIs(screen.queue_cards, cards)
        self.started["turns_remaining"] -= 1
        screen.draw(surface)
        self.assertIsNot(screen.queue_cards, cards)
        self.assertEqual(production_actions.order_total_turns(
            self.game, self.country, self.province, "unit_queue", self.started), BUILD_TURNS)

    def test_a_closed_realtime_turn_disables_rushing_without_repeated_messages(self):
        screen = self.open_province_screen()
        with mock.patch.object(queries, "realtime_turn_open", return_value=False), \
                mock.patch.object(self.game, "show_feedback") as feedback:
            screen.additional_draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        self.assertEqual(screen.rush_hitboxes, [])
        feedback.assert_not_called()

    def test_an_order_without_progress_is_cancelled_without_a_warning(self):
        materials = self.game.world.nation_data[self.country]["materials"]
        with mock.patch("ui.dialogs.ask_yes_no") as ask:
            self.open_province_screen().cancel_order(1, "unit")
        ask.assert_not_called()
        self.assertEqual(self.province["unit_queue"], [self.started])
        self.assertEqual(self.game.world.nation_data[self.country]["materials"],
                         materials + self.new["refund"]["cost_materials"])

    def test_a_started_order_asks_before_it_is_cancelled(self):
        screen = self.open_province_screen()
        for confirmed in (False, True):
            with mock.patch("ui.dialogs.ask_yes_no") as ask:
                screen.cancel_order(0, "unit")
            ask.assert_called_once()
            self.assertTrue(any(item is self.started for item in self.province["unit_queue"]))
            ask.call_args.args[2](confirmed)
            self.assertEqual(any(item is self.started for item in self.province["unit_queue"]), not confirmed)

    def test_a_submitted_realtime_turn_blocks_cancellation(self):
        screen = self.open_province_screen()
        with mock.patch.object(queries, "require_realtime_turn_open", return_value=False), \
                mock.patch("ui.dialogs.ask_yes_no") as ask:
            screen.cancel_order(1, "unit")
            screen.cancel_order(0, "unit")
        ask.assert_not_called()
        self.assertEqual(self.province["unit_queue"], [self.started, self.new])

    def test_the_button_follows_the_viewer_and_mode(self):
        from screens.game.map_buttons import update_button_states
        self.addCleanup(update_button_states, self.game)
        for player, tactical, disabled in ((self.country, False, False), (self.country, True, True),
                                           ("Spectator", False, True)):
            with self.subTest(player=player, tactical=tactical), app_harness.patch_map(
                    self.game, player_country=player, tactical_mode=tactical, selection_mode=False,
                    ai_is_thinking=False, viewing_ai_moves=False):
                update_button_states(self.game)
                self.assertTrue(self.game.btn_gp_factories.visible)
                self.assertEqual(self.game.btn_gp_factories.disabled, disabled)


if __name__ == "__main__":
    unittest.main()
