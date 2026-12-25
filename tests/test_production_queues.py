"""The national production table lists, filters, opens, and cancels queued orders."""

import copy
import unittest
from unittest import mock

import pygame

import data.constants as c
from data import queries
from map_logic.actions import production_actions
from tests import app_harness

BUILD_TURNS = 5


class ProductionQueuesScreenTests(unittest.TestCase):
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
        from screens.game.production_queues import Production_Queues_Screen
        screen = Production_Queues_Screen(self.game)
        screen.draw(pygame.Surface((c.SCREEN_WIDTH, c.SCREEN_HEIGHT)))
        return screen

    def click(self, screen, item, *, cancel):
        from screens.game import production_queues
        rect = next(rect for rect, row in screen.row_hitboxes if row["item"] is item)
        x = rect.right - production_queues.CANCEL_WIDTH // 2 if cancel else rect.x + 1
        for kind in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
            screen.handle_events([pygame.event.Event(kind, pos=(x, rect.centery), button=1)])

    def test_filters_show_each_queue(self):
        screen = self.open_screen()
        items = lambda: {id(row["item"]) for row in screen.rows}
        self.assertEqual(items(), {id(self.started), id(self.new), id(self.building)})
        screen.set_filter("unit_queue")
        self.assertEqual(items(), {id(self.started), id(self.new)})
        screen.set_filter("building_queue")
        self.assertEqual(items(), {id(self.building)})

    def test_an_order_without_progress_is_cancelled_without_a_warning(self):
        screen = self.open_screen()
        materials = self.game.world.nation_data[self.country]["materials"]
        with mock.patch("ui.dialogs.ask_yes_no") as ask:
            self.click(screen, self.new, cancel=True)
        ask.assert_not_called()
        self.assertEqual(self.province["unit_queue"], [self.started])
        self.assertEqual(self.game.world.nation_data[self.country]["materials"],
                         materials + self.new["refund"]["cost_materials"])
        self.assertFalse(any(row["item"] is self.new for row in screen.rows))

    def test_a_started_order_asks_before_it_is_cancelled(self):
        screen = self.open_screen()
        for confirmed in (False, True):
            with mock.patch("ui.dialogs.ask_yes_no") as ask:
                self.click(screen, self.started, cancel=True)
            ask.assert_called_once()
            self.assertTrue(any(item is self.started for item in self.province["unit_queue"]))
            ask.call_args.args[2](confirmed)
            self.assertEqual(any(item is self.started for item in self.province["unit_queue"]), not confirmed)

    def test_the_province_screen_gives_the_same_warning(self):
        from screens.game.production import Production_Screen
        screen = Production_Screen()
        screen.start_with_province(self.province, self.game)
        with mock.patch("ui.dialogs.ask_yes_no") as ask:
            screen.cancel_order(1, "unit")
            ask.assert_not_called()
            screen.cancel_order(0, "unit")
            ask.assert_called_once()
        self.assertEqual(self.province["unit_queue"], [self.started])

    def test_a_submitted_realtime_turn_blocks_cancellation(self):
        screen = self.open_screen()
        with mock.patch.object(queries, "require_realtime_turn_open", return_value=False), \
                mock.patch("ui.dialogs.ask_yes_no") as ask:
            self.click(screen, self.new, cancel=True)
            self.click(screen, self.started, cancel=True)
        ask.assert_not_called()
        self.assertEqual(self.province["unit_queue"], [self.started, self.new])

    def test_a_row_click_selects_the_province_and_a_drag_does_not(self):
        screen = self.open_screen()
        rect = screen.row_hitboxes[0][0]
        for kind, offset in ((pygame.MOUSEBUTTONDOWN, 0), (pygame.MOUSEBUTTONUP, 40)):
            screen.handle_events([pygame.event.Event(kind, pos=(rect.x + 1, rect.centery + offset), button=1)])
        self.assertFalse(screen.done)
        self.click(screen, self.new, cancel=False)
        self.assertTrue(screen.done)
        self.assertIs(self.game.selected_province, self.province)

    def test_the_button_follows_the_viewer_and_mode(self):
        from screens.game.map_buttons import update_button_states
        self.addCleanup(update_button_states, self.game)
        for player, tactical, visible, disabled in ((self.country, False, True, False), (self.country, True, True, True),
                                                    ("Spectator", False, False, False)):
            with self.subTest(player=player, tactical=tactical), app_harness.patch_map(
                    self.game, player_country=player, tactical_mode=tactical, selection_mode=False,
                    ai_is_thinking=False, viewing_ai_moves=False):
                update_button_states(self.game)
                self.assertEqual(self.game.btn_gp_production.visible, visible)
                if visible:
                    self.assertEqual(self.game.btn_gp_production.disabled, disabled)


if __name__ == "__main__":
    unittest.main()
