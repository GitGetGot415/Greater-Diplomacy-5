"""Predictive AI: AI countries read the unit orders players gave this turn.

The fixtures are artificial: one player country P at war with one AI country
A, on a few provinces laid out by hand, so no test depends on real map or
unit tuning.
"""

import unittest
from unittest import mock

from data import queries
# The movement processor first: importing ai_world on its own starts an existing import cycle.
from map_logic.system32 import movement_processor  # noqa: F401
from tests.stub_map_screen import StubMapScreen
from map_logic.ai import ai_world


def fixture_unit(owner, unit_id, path=None, speed=1):
    unit = {"owner": owner, "unit_id": unit_id, "type": "Fixture", "health": 10, "max_health": 10, "speed": speed}
    if path is not None:
        unit["order"] = {"type": "MOVE", "path": list(path)}
    return unit


class PredictiveFixture(unittest.TestCase):
    """P (a player) holds a front tile and a rear tile; A (the AI) borders the front."""

    def setUp(self):
        self.game = StubMapScreen(["P", "A"], human_players=("P",))
        self.game.set_war("P", "A")
        self.game.world.scenario_settings["predictive_ai"] = True
        # The fog rule has its own tests, which set the visible tiles directly.
        self.game.world.scenario_settings["fog_of_war"] = False
        self.a_home = self.game.home_of("A")["id"]
        self.front = self.game.add_province("P")["id"]
        self.rear = self.game.add_province("P")["id"]
        self.game.border(self.a_home, self.front)
        self.game.border(self.front, self.rear)

    def place(self, tile, unit):
        self.game.world.id_to_province[tile]["units"].append(unit)
        return unit

    def forecasts(self, viewer="A"):
        return ai_world.build(self.game).predicted_orders(viewer)


class OrderForecastTests(PredictiveFixture):
    def test_the_rule_is_off_by_default(self):
        self.place(self.front, fixture_unit("P", "retreating", [self.rear]))
        del self.game.world.scenario_settings["predictive_ai"]
        self.assertEqual(self.forecasts(), ())

    def test_a_player_withdrawal_is_forecast(self):
        unit = self.place(self.front, fixture_unit("P", "retreating", [self.rear]))
        (forecast,) = self.forecasts()
        self.assertIs(forecast.unit, unit)
        self.assertEqual((forecast.origin, forecast.steps, forecast.end), (self.front, (self.rear,), self.rear))
        self.assertTrue(forecast.withdraws)

    def test_steps_stop_at_this_turns_speed(self):
        far = self.game.add_province("P")["id"]
        self.game.border(self.rear, far)
        self.place(self.front, fixture_unit("P", "slow", [self.rear, far], speed=1))
        self.place(self.front, fixture_unit("P", "fast", [self.rear, far], speed=2))
        steps = {forecast.unit["unit_id"]: forecast.steps for forecast in self.forecasts()}
        self.assertEqual(steps, {"slow": (self.rear,), "fast": (self.rear, far)})

    def test_an_advance_into_enemy_land_is_not_a_withdrawal(self):
        self.place(self.front, fixture_unit("P", "attacking", [self.a_home]))
        (forecast,) = self.forecasts()
        self.assertFalse(forecast.withdraws)

    def test_a_unit_with_an_order_that_stays_is_forecast_in_place(self):
        unit = self.place(self.front, fixture_unit("P", "disbanding"))
        unit["order"] = {"type": "DISBAND"}
        (forecast,) = self.forecasts()
        self.assertEqual((forecast.steps, forecast.end), ((), self.front))

    def test_only_player_orders_are_read_and_only_by_ai_countries(self):
        self.place(self.a_home, fixture_unit("A", "ai unit", [self.front]))
        self.place(self.front, fixture_unit("P", "player unit", [self.rear]))
        self.assertEqual([forecast.unit["unit_id"] for forecast in self.forecasts()], ["player unit"])
        self.assertEqual(self.forecasts(viewer="P"), (), "a player's own planning never reads player orders")

    def test_tactical_play_is_left_out(self):
        self.place(self.front, fixture_unit("P", "retreating", [self.rear]))
        self.game.session.tactical_mode = True
        self.assertEqual(self.forecasts(), ())

    def test_an_order_is_known_once_the_unit_starts_on_or_enters_a_visible_tile(self):
        hidden = self.game.add_province("P")["id"]
        self.game.border(hidden, self.front)
        self.place(hidden, fixture_unit("P", "to the front", [self.front]))
        self.place(hidden, fixture_unit("P", "stays hidden", [self.rear]))
        world = ai_world.build(self.game)
        with mock.patch.object(world, "visible_provinces", return_value={self.front, self.a_home}):
            known = [forecast.unit["unit_id"] for forecast in world.predicted_orders("A")]
        self.assertEqual(known, ["to the front"])

    def test_the_fog_rule(self):
        forecast = queries.OrderForecast({}, 1, (2, 3), True)
        self.assertTrue(queries.order_forecast_is_known(forecast, None))
        self.assertTrue(queries.order_forecast_is_known(forecast, {1}))
        self.assertTrue(queries.order_forecast_is_known(forecast, {3}))
        self.assertFalse(queries.order_forecast_is_known(forecast, {4}))


if __name__ == "__main__":
    unittest.main()
