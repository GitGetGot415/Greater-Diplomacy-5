"""Check that the Scenario Settings controls write the saved rule keys."""

import unittest
from unittest import mock

import data.constants as c
from data import queries
from tests import app_harness


class FogOfWarSliderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app_harness.boot()

    def setUp(self):
        from screens.setup.scenario_settings import FOG_STEPS, Scenario_Settings
        self.steps = dict(FOG_STEPS)
        self.enterContext(mock.patch.object(queries, "get_scenario_settings", return_value=None))
        self.save = self.enterContext(mock.patch.object(queries, "save_scenario_settings"))
        self.screen = Scenario_Settings()

    def slide(self, step):
        slider = self.screen.fog_slider
        slider.callback(self.steps[step])
        return slider.text

    def test_each_stop_sets_fog_and_its_strength(self):
        for step in ("lite", "normal", "extreme"):
            with self.subTest(step=step):
                self.assertEqual(self.slide(step), f"Fog of War: {step.title()}")
                self.assertEqual((self.screen.settings["fog_of_war"], self.screen.settings["fog_of_war_strength"]),
                                 (True, step))
        self.assertEqual(self.slide("off"), "Fog of War: Off")
        self.assertEqual((self.screen.settings["fog_of_war"], self.screen.settings["fog_of_war_strength"]),
                         (False, "extreme"), "Off keeps the last strength for when fog returns")
        self.save.assert_called_with(self.screen.settings)

    def test_the_slider_starts_from_the_saved_rule(self):
        self.screen.settings.update(fog_of_war=False, fog_of_war_strength="lite")
        self.screen.refresh_ui()
        self.assertEqual(self.screen.fog_slider.value, self.steps["off"])
        self.screen.settings["fog_of_war"] = True
        self.screen.refresh_ui()
        self.assertEqual(self.screen.fog_slider.value, self.steps["lite"])

    def test_reset_restores_fog_and_its_strength(self):
        self.slide("off")
        self.screen.reset_defaults()
        self.assertEqual((self.screen.settings["fog_of_war"], self.screen.settings["fog_of_war_strength"]),
                         (c.DEFAULT_FOG_OF_WAR, c.DEFAULT_FOG_OF_WAR_STRENGTH))


if __name__ == "__main__":
    unittest.main()
