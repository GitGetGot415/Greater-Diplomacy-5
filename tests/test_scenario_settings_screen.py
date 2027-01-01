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
                self.assertIn(step.title(), self.slide(step))
                self.assertEqual((self.screen.settings["fog_of_war"], self.screen.settings["fog_of_war_strength"]),
                                 (True, step))
        self.assertIn("Off", self.slide("off"))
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
                         (queries.get_scenario_flag("fog_of_war", {}), c.DEFAULT_FOG_OF_WAR_STRENGTH))


class RuleToggleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app_harness.boot()

    def setUp(self):
        from screens.setup.scenario_settings import RESET_ROW_Y, TOGGLE_ROWS, Scenario_Settings
        self.rows, self.footer_top = TOGGLE_ROWS, RESET_ROW_Y
        self.enterContext(mock.patch.object(queries, "get_scenario_settings", return_value=None))
        self.enterContext(mock.patch.object(queries, "save_scenario_settings"))
        self.screen = Scenario_Settings()

    def test_every_rule_toggles_from_its_default_and_resets(self):
        for key, label, _tooltip in self.rows:
            default = queries.get_scenario_flag(key, {})
            with self.subTest(rule=key):
                self.assertEqual(self.screen.settings[key], default)
                next(element for element in self.screen.elements
                     if getattr(element, "text", "").startswith(f"{label}: ")).callback()
                self.assertEqual(self.screen.settings[key], not default)
                self.screen.reset_defaults()
                self.assertEqual(self.screen.settings[key], default)

    def test_foreign_help_is_allowed_by_default(self):
        for key in ("allow_guarantees", "allow_volunteers", "allow_military_attaches"):
            self.assertTrue(self.screen.settings[key])

    def test_the_rules_stay_above_the_footer_buttons(self):
        self.assertLess(self.screen.rules_panel_rect.bottom, self.footer_top)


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
        default = queries.get_scenario_flag("predictive_ai", {})
        for enabled in (default, not default):
            self.assertEqual(self.screen.settings["predictive_ai"], enabled)
            self.assertEqual(self.button("Predictive AI").text, f"Predictive AI: {'ON' if enabled else 'OFF'}")
            if enabled == default:
                self.button("Predictive AI").callback()
        self.screen.reset_defaults()
        self.assertEqual(self.screen.settings["predictive_ai"], default)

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


if __name__ == "__main__":
    unittest.main()
