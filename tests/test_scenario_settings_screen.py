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


class AiSectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app_harness.boot()

    def setUp(self):
        from screens.setup.scenario_settings import Scenario_Settings
        self.enterContext(mock.patch.object(queries, "get_scenario_settings", return_value=None))
        self.enterContext(mock.patch.object(queries, "save_scenario_settings"))
        self.screen = Scenario_Settings()

    def button(self, prefix):
        return next(element for element in self.screen.elements
                    if getattr(element, "text", "").startswith(prefix) and not hasattr(element, "dragging"))

    def ai_controls(self):
        return (self.button("Comically Naive AI"), self.button("Predictive AI"),
                self.screen.turns_slider, self.screen.chance_slider)

    def test_predictive_ai_toggles_saves_and_resets(self):
        self.assertFalse(c.DEFAULT_PREDICTIVE_AI)
        self.assertEqual(self.button("Predictive AI").text, "Predictive AI: OFF")
        self.button("Predictive AI").callback()
        self.assertTrue(self.screen.settings["predictive_ai"])
        self.assertEqual(self.button("Predictive AI").text, "Predictive AI: ON")
        self.screen.reset_defaults()
        self.assertEqual(self.screen.settings["predictive_ai"], c.DEFAULT_PREDICTIVE_AI)

    def test_turning_the_ai_off_disables_the_other_ai_rules_until_it_is_back_on(self):
        self.screen.settings["ai_disabled"] = False
        self.screen.refresh_ui()
        self.assertFalse(any(control.disabled for control in self.ai_controls()))
        self.button("AI:").callback()
        self.assertTrue(self.screen.settings["ai_disabled"])
        self.assertTrue(all(control.disabled for control in self.ai_controls()))
        self.assertEqual(self.screen.turns_slider.get_display_string(),
                         f"Turns Before War: {int(self.screen.settings['turns_to_wait_before_war'])}",
                         "a disabled slider still shows its saved value")
        self.button("AI:").callback()
        self.assertFalse(any(control.disabled for control in self.ai_controls()))

    def test_ai_rule_toggles_use_the_on_off_colors_while_the_ai_is_on(self):
        self.screen.settings.update(ai_disabled=False, comically_naive_ai=False, predictive_ai=True)
        self.screen.refresh_ui()
        self.assertEqual(self.button("Comically Naive AI").color, c.UI_COLORS["red"][0])
        self.assertEqual(self.button("Predictive AI").color, c.UI_COLORS["green"][0])


if __name__ == "__main__":
    unittest.main()
