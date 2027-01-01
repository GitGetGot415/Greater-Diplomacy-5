"""Four-axis compass rules, policies, and input.

The rule, as specified:

    Two Civilian axes (Political, Economic) and two Military axes (Quality,
    Strategy) each take one step per processed turn while a direction is set.
    Every effect is a row of c.POLITICS_AXIS_EFFECTS, interpolated linearly
    between the axis ends. Quality sets army damage; Political sets research.

Two things in there are easy to get quietly wrong and are pinned hardest here.
The first is *whose* multiplier applies: a volley is measured off a LaneSide's
front rank, which is a whole coalition's units, so applying one country's
multiplier to the total would leak a country's politics into its allies' guns.
The second is what happens at the end of the axis -- the direction has to clear
itself, because the map button's badge reads "am I still drifting" and a
country pressed against the wall forever would wear it forever.

The AI half is a target position rather than a direction, which is what stops
every country at war from ending up at +10 together.
"""

import asyncio
import unittest
from unittest.mock import Mock, patch


import data.constants as c
import pygame
from data import queries
from data.queries import relations
from map_logic import politics
from map_logic.system32 import combat_processor, combat_rules, turn_processor
from data.state_access import BackendState

from tests.stub_map_screen import MapDouble, map_double
from tests.combat_fixtures import damage_taken, StubBattleMap, unit
from tests.politics_fixtures import policy_fixtures
from data.session_state import LOCAL_PLAY, MAP_EDITOR, REALTIME


class StubTurnScreen(MapDouble):
    """Just the two attributes politics.tick reaches for."""

    def __init__(self, nation_data):
        self.world.nation_data = nation_data


class PoliticsScreenEditGuardTests(unittest.TestCase):
    """Tactical mode may read the axis but cannot steer it."""

    @classmethod
    def setUpClass(cls):
        pygame.init()
        pygame.display.set_mode((1, 1))

    def screen(self, tactical_mode):
        from screens.game.politics_screen import Politics_Screen

        map_screen = map_double(invalidate_map_presentation_cache=Mock())
        map_screen.session.player_country = "A"
        map_screen.session.tactical_mode = tactical_mode
        map_screen.world.nation_data = {
            "A": {"political_value": 0, "political_drift": 0},
        }
        return Politics_Screen(map_screen)

    @staticmethod
    def drift_buttons(screen):
        return [element for element in screen.elements if hasattr(element, "politics_axis")]

    def button(self, screen, axis, direction):
        return next(element for element in self.drift_buttons(screen)
                    if (element.politics_axis, element.politics_direction) == (axis, direction))

    @staticmethod
    def tab(screen, group):
        return next(element for element in screen.elements if getattr(element, "politics_group", None) == group)

    def test_tactical_mode_disables_all_direction_controls(self):
        screen = self.screen(True)

        self.assertTrue(screen.is_valid_player)
        self.assertFalse(screen.can_edit)
        self.assertEqual(len(self.drift_buttons(screen)), 6)
        self.assertTrue(all(button.disabled for button in self.drift_buttons(screen)))

    def test_tactical_mode_guard_does_not_change_the_direction(self):
        screen = self.screen(True)
        before = screen.drift

        for axis in politics.AXES:
            screen.set_drift(1, axis["id"])

        self.assertEqual(screen.drift, before)
        for axis in politics.AXES:
            self.assertEqual(politics.axis_drift(screen.map_screen.world.nation_data, "A", axis["id"]), 0)

    def test_strategic_mode_keeps_direction_controls_editable(self):
        screen = self.screen(False)

        self.assertTrue(screen.can_edit)
        self.assertTrue(all(not button.disabled for button in self.drift_buttons(screen)))

    def test_direction_buttons_queue_independent_steps_and_preview_the_turn(self):
        screen = self.screen(False)
        self.button(screen, politics.POLITICAL, 1).callback()
        self.button(screen, politics.ECONOMIC, -1).callback()
        nation_data = screen.map_screen.world.nation_data

        self.assertEqual((politics.economic_value(nation_data, "A"), screen.value), (0, 0))
        self.assertEqual((politics.axis_drift(nation_data, "A", politics.ECONOMIC), screen.drift), (-1, 1))
        self.assertEqual(screen._previews, {politics.POLITICAL: c.POLITICS_STEP, politics.ECONOMIC: -c.POLITICS_STEP,
                                            politics.QUALITY: 0, politics.STRATEGY: 0})
        from screens.game.politics_screen import DRIFT_MARKER
        self.assertTrue(self.tab(screen, politics.CIVILIAN).text.endswith(DRIFT_MARKER))
        self.assertFalse(self.tab(screen, politics.MILITARY).text.endswith(DRIFT_MARKER))
        politics.tick(screen.map_screen)
        self.assertEqual(politics.economic_value(nation_data, "A"), -c.POLITICS_STEP)
        self.assertEqual(screen.value, c.POLITICS_STEP)
        self.assertEqual(screen.map_screen.invalidate_map_presentation_cache.call_count, 2)

        # The Military tab steers its own two axes with the same controls.
        self.tab(screen, politics.MILITARY).callback()
        self.assertEqual(screen.group, politics.MILITARY)
        self.assertEqual({button.politics_axis for button in self.drift_buttons(screen)},
                         {politics.QUALITY, politics.STRATEGY})
        self.assertEqual(self.button(screen, politics.QUALITY, -1).text, "Numerous")
        self.assertEqual(self.button(screen, politics.QUALITY, 1).text, "Professional")
        self.button(screen, politics.QUALITY, 1).callback()
        self.button(screen, politics.STRATEGY, -1).callback()
        self.assertEqual(politics.axis_drift(nation_data, "A", politics.QUALITY), 1)
        self.assertEqual(politics.axis_drift(nation_data, "A", politics.STRATEGY), -1)
        self.assertTrue(self.tab(screen, politics.MILITARY).text.endswith(DRIFT_MARKER))
        self.assertTrue(self.button(screen, politics.QUALITY, 1).is_selected)

    def test_policy_activation_follows_current_position_while_drifting(self):
        policy = {"id": "eligibility_fixture", "name": "Eligibility Fixture", "effects": {}, "min_politics": 0}
        with policy_fixtures(policy):
            screen = self.screen(False)
            self.button(screen, politics.POLITICAL, 1).callback()  # Centralise from the strict boundary.
            self.assertTrue(screen.elements[-1].disabled)

            politics.tick(screen.map_screen)
            screen.refresh_ui()
            self.assertFalse(screen.elements[-1].disabled)

            self.button(screen, politics.POLITICAL, -1).callback()  # Liberalise back across the boundary.
            self.assertFalse(screen.elements[-1].disabled)

            politics.tick(screen.map_screen)
            screen.refresh_ui()
            self.assertTrue(screen.elements[-1].disabled)

    def test_politics_and_blank_policies_panels_split_the_available_height(self):
        screen = self.screen(False)

        self.assertEqual(screen.politics_rect.height, screen.policies_rect.height)
        self.assertLess(screen.politics_rect.bottom, screen.policies_rect.y)
        self.assertEqual(screen.policies_rect.bottom, c.SCREEN_HEIGHT - 20)

    def test_foreign_politics_view_is_read_only(self):
        from screens.game.politics_screen import Politics_Screen

        map_screen = map_double()
        map_screen.session.player_country = "A"
        map_screen.session.tactical_mode = False
        map_screen.world.nation_data = {
            "A": {"political_value": 0, "political_drift": 0},
            "B": {"political_value": 4, "political_drift": -1, "economic_drift": 1},
        }
        screen = Politics_Screen(map_screen, country_id="B")

        self.assertTrue(screen.is_read_only)
        self.assertFalse(screen.can_edit)
        controls = [element for element in screen.elements if not hasattr(element, "politics_group")]
        self.assertEqual(len(controls), 1, "foreign view has no policy or drift controls")
        # Directions are private, so the view shows only where B is.
        self.assertEqual(screen._previews[politics.POLITICAL], 4)
        self.assertEqual(screen._previews[politics.ECONOMIC], c.POLITICS_START)
        screen.set_drift(1)
        screen.set_drift(-1, politics.ECONOMIC)
        self.assertEqual(politics.drift(map_screen.world.nation_data, "B"), -1)
        self.assertEqual(politics.axis_drift(map_screen.world.nation_data, "B", politics.ECONOMIC), 1)
        # Viewing the Military axes is not editing.
        self.tab(screen, politics.MILITARY).callback()
        self.assertEqual(screen.group, politics.MILITARY)
        self.assertEqual(self.drift_buttons(screen), [])

    @policy_fixtures({"id": "civilian_fixture", "max_politics": 1, "effects": {"research": 1.25}},
                     {"id": "military_fixture", "min_strategy": 0, "effects": {}})
    def test_tabs_show_only_their_policies_while_active_policies_keep_applying(self):
        screen = self.screen(False)
        nation_data = screen.map_screen.world.nation_data
        active_id = "civilian_fixture"
        self.assertTrue(politics.activate_or_cancel_policy(nation_data, "A", active_id))
        for _ in range(c.POLICY_ACTIVATION_TURNS):
            politics.tick(screen.map_screen)
        research_before = politics.research_multiplier(nation_data, "A")

        with patch.object(screen, "_build_policy_card", wraps=screen._build_policy_card) as build_card:
            screen.refresh_ui()
            self.assertEqual([call.args[1]["id"] for call in build_card.call_args_list], [active_id])
            build_card.reset_mock()

            self.tab(screen, politics.MILITARY).callback()

            self.assertEqual([call.args[1]["id"] for call in build_card.call_args_list], ["military_fixture"])
            self.assertEqual(politics.policy_state(nation_data, "A", active_id)["status"], politics.POLICY_ACTIVE)
            self.assertEqual(politics.research_multiplier(nation_data, "A"), research_before)

    @policy_fixtures(*({"id": f"scroll_{requirement}_{index}", requirement: 0, "effects": {}}
                      for requirement in ("min_politics", "min_strategy") for index in range(5)))
    def test_policy_scrollbar_moves_cards_opposite_to_handle(self):
        screen = self.screen(False)
        screen.policies_rect.width = 620
        screen.refresh_ui()
        self.assertLess(screen.policy_scroll.limit, 0)
        screen.policy_scroll.track = pygame.Rect(100, 100, 500, 14)

        screen.policy_scroll.snap(screen.policy_scroll.track.midleft)
        self.assertEqual(screen.policy_scroll.value, 0,
                         "dragging the scrollbar left moves the policy cards right")

        screen.policy_scroll.snap(screen.policy_scroll.track.midright)
        self.assertEqual(screen.policy_scroll.value, screen.policy_scroll.limit,
                         "dragging the scrollbar right moves the policy cards left")

        # Directly dragging the cards retains the conventional, grab-and-pan
        # direction. Only the dedicated scrollbar is reversed.
        screen.policy_scroll.value = -100
        viewport = screen._policy_viewport_rect()
        start = viewport.center
        screen.additional_events(pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, pos=start, button=1))
        screen.additional_events(pygame.event.Event(
            pygame.MOUSEMOTION, pos=(start[0] - 20, start[1]), rel=(-20, 0)))
        self.assertEqual(screen.policy_scroll.value, -120)

        previous_limit = screen.policy_scroll.limit
        self.tab(screen, politics.MILITARY).callback()
        self.assertEqual(screen.policy_scroll.value, 0)
        self.assertEqual(screen.policy_scroll.limit, previous_limit)
        self.assertIsNone(screen.scroll.content_drag)
        self.assertIsNone(screen.policy_scroll.track)

    def test_starting_economic_slider_saves_both_coordinates_and_clears_drift(self):
        from screens.editors.politics_editor import Politics_Edit_Screen

        map_screen = map_double(mode=MAP_EDITOR, map_data={1: {"owner": "A"}},
                                nation_data={"A": {"political_value": 4, "political_drift": -1,
                                                   "economic_drift": 1}},
                                refresh_map_layers=Mock(), show_feedback=Mock())
        screen = Politics_Edit_Screen(map_screen, "A")
        self.assertEqual(len(screen.rows), len(politics.AXES))
        slider = screen.rows[1][0]
        slider.handle_event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=slider.handle_rect.center, button=1))
        slider.handle_event(pygame.event.Event(pygame.MOUSEMOTION, pos=slider.rect.midleft, mobile_touch=True))
        slider.handle_event(pygame.event.Event(pygame.MOUSEBUTTONUP, pos=slider.rect.midleft, button=1))
        self.assertEqual(politics.economic_value(map_screen.world.nation_data, "A"), c.POLITICS_START)
        screen.elements[2].callback()

        self.assertTrue(screen.done)
        self.assertEqual(politics.value(map_screen.world.nation_data, "A"), 4)
        self.assertEqual(politics.economic_value(map_screen.world.nation_data, "A"), c.POLITICS_MIN)
        for axis in politics.AXES:
            self.assertEqual(politics.axis_drift(map_screen.world.nation_data, "A", axis["id"]), 0)
        map_screen.refresh_map_layers.assert_called_once_with("relations")

        # The military sliders save the same way.
        screen = Politics_Edit_Screen(map_screen, "A")
        screen._set(2, 1.0)
        screen._set(3, 0.0)
        screen.save()
        self.assertEqual(politics.axis_value(map_screen.world.nation_data, "A", politics.QUALITY), c.POLITICS_MAX)
        self.assertEqual(politics.axis_value(map_screen.world.nation_data, "A", politics.STRATEGY), c.POLITICS_MIN)
        self.assertEqual(politics.value(map_screen.world.nation_data, "A"), 4)

        screen = Politics_Edit_Screen(map_screen, "A")
        screen.elements[1].callback()
        self.assertEqual((screen.value, screen.economic_value), (c.POLITICS_START, c.POLITICS_START))
        map_screen.session.mode = LOCAL_PLAY
        map_screen.session.player_country = "Spectator"
        map_screen.session.mode = REALTIME
        screen.save()
        self.assertEqual(politics.economic_value(map_screen.world.nation_data, "A"), c.POLITICS_MIN)


class PoliticalAffinityTests(unittest.TestCase):
    def test_affinity_loses_one_point_per_step_between_positions(self):
        low, center, high = c.POLITICS_MIN, c.POLITICS_START, c.POLITICS_MAX
        span = high - low

        for a, b, political_distance, economic_distance in (
            ((center, center), (center, center), 0, 0),
            ((low, high), (low, high), 0, 0),
            ((center, center), (center - 1, center), 1, 0),
            ((center, center), (center, center + 1), 0, 1),
            ((center, center), (high, center), high - center, 0),
            ((low, high), (high, high), span, 0),
            ((low, high), (high, low), span, span),
            ((high, center - 3), (low + 2, center + 8), span - 2, 11),
        ):
            with self.subTest(a=a, b=b):
                data = {name: {politics.VALUE_KEY: political, politics.ECONOMIC_VALUE_KEY: economic}
                        for name, (political, economic) in (("A", a), ("B", b))}
                expected = {"political_affinity": 10 - political_distance, "economic_affinity": 10 - economic_distance}
                for breakdown in relations.get_mutual_relation_breakdowns("A", "B", data, {}):
                    actual = {kind: value for kind, value, _ in breakdown}
                    for kind, value in expected.items():
                        self.assertEqual(actual.get(kind, 0), value)

    def test_reputation_is_how_everyone_else_sees_a_country(self):
        low, high = c.POLITICS_MIN, c.POLITICS_MAX
        data = {"A": {politics.VALUE_KEY: low}, "B": {politics.VALUE_KEY: high}}
        a_to_b, b_to_a = relations.get_mutual_relation_breakdowns("A", "B", data, {})
        self.assertIn(("political_reputation", round(politics.effect_at("reputation", high)), None), a_to_b)
        self.assertIn(("political_reputation", round(politics.effect_at("reputation", low)), None), b_to_a)
        self.assertEqual(queries.get_relation_score("A", "A", data), 0)


class EconomicDriftTests(unittest.TestCase):
    def test_reaching_the_economic_edge_stops_only_horizontal_movement(self):
        screen = screen_with(A=(0, -1))
        politics.set_axis_value(screen.world.nation_data, "A", politics.ECONOMIC, c.POLITICS_MAX - c.POLITICS_STEP)
        politics.set_axis_drift(screen.world.nation_data, "A", politics.ECONOMIC, 1)
        politics.tick(screen)

        self.assertEqual(politics.economic_value(screen.world.nation_data, "A"), c.POLITICS_MAX)
        self.assertEqual(politics.axis_drift(screen.world.nation_data, "A", politics.ECONOMIC), 0)
        self.assertEqual(politics.value(screen.world.nation_data, "A"), -c.POLITICS_STEP)
        self.assertEqual(politics.drift(screen.world.nation_data, "A"), -1)


def screen_with(**by_country):
    """A nation_data holder where each country is (value, drift)."""
    nation_data = {}
    for name, (value, drift) in by_country.items():
        nation_data[name] = {"political_value": value, "political_drift": drift}
    return StubTurnScreen(nation_data)


def axis_damage_multiplier(value):
    """Expected Quality-only damage multiplier from the canonical tuning values."""
    low, high = c.POLITICS_AXIS_EFFECTS[politics.QUALITY]["damage"]
    return low + (high - low) * (value - c.POLITICS_MIN) / float(c.POLITICS_MAX - c.POLITICS_MIN)


def policy_effect(policy_id, effect):
    """Read a multiplier from the policy fixture."""
    return politics.policy(policy_id).get("effects", {}).get(effect, 1.0)


# ============================================================================ #
#                              THE MULTIPLIERS                                 #
# ============================================================================ #

class MultiplierTests(unittest.TestCase):
    def test_every_effect_runs_linearly_between_its_ends(self):
        """Each end is the table's value, and every step moves the same distance."""
        for axis, effects in c.POLITICS_AXIS_EFFECTS.items():
            for effect, (low, high) in effects.items():
                with self.subTest(effect=effect):
                    self.assertEqual(politics.EFFECT_AXES[effect], axis)
                    self.assertAlmostEqual(politics.effect_at(effect, c.POLITICS_MIN), low)
                    self.assertAlmostEqual(politics.effect_at(effect, c.POLITICS_MAX), high)
                    step = (high - low) / (c.POLITICS_MAX - c.POLITICS_MIN)
                    for value in range(c.POLITICS_MIN, c.POLITICS_MAX):
                        self.assertAlmostEqual(politics.effect_at(effect, value + 1)
                                               - politics.effect_at(effect, value), step)

    def test_effect_names_are_unique_across_axes(self):
        names = [effect for effects in c.POLITICS_AXIS_EFFECTS.values() for effect in effects]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(c.POLITICS_AXIS_EFFECTS), set(politics.AXES_BY_ID))

    def test_quality_sets_damage_and_political_sets_research(self):
        for value in (c.POLITICS_MIN, c.POLITICS_START, c.POLITICS_MAX):
            with self.subTest(value=value):
                quality = {"A": {politics.QUALITY_VALUE_KEY: value, politics.VALUE_KEY: c.POLITICS_MAX,
                                 politics.ECONOMIC_VALUE_KEY: c.POLITICS_MAX}}
                political = {"A": {politics.VALUE_KEY: value, politics.ECONOMIC_VALUE_KEY: c.POLITICS_MAX,
                                   politics.QUALITY_VALUE_KEY: c.POLITICS_MAX}}
                self.assertAlmostEqual(politics.damage_multiplier(quality, "A"), politics.effect_at("damage", value))
                self.assertAlmostEqual(politics.research_multiplier(political, "A"), politics.effect_at("research", value))

    def test_a_nation_nobody_has_touched_is_centrist(self):
        """An old save has none of these keys, and must play exactly as before."""
        nation_data = {"A": {}}
        self.assertEqual(politics.value(nation_data, "A"), c.POLITICS_START)
        self.assertEqual(politics.drift(nation_data, "A"), 0)
        self.assertEqual(politics.damage_multiplier(nation_data, "A"), 1.0)
        self.assertEqual(politics.research_multiplier(nation_data, "A"), 1.0)

    def test_a_nation_that_is_not_in_the_table_at_all_is_centrist(self):
        """Rebellions and splinter states are read before they are written."""
        self.assertEqual(politics.value({}, "Nobody"), c.POLITICS_START)
        self.assertEqual(politics.damage_multiplier({}, "Nobody"), 1.0)

    def test_a_corrupt_value_reads_as_centrist_rather_than_crashing(self):
        nation_data = {"A": {"political_value": "left", "political_drift": None}}
        self.assertEqual(politics.value(nation_data, "A"), c.POLITICS_START)
        self.assertEqual(politics.drift(nation_data, "A"), 0)


class BandTests(unittest.TestCase):
    """The bands divide the political axis and name each part of it."""

    def test_the_bands_cover_the_axis_in_order(self):
        bounds = [bound for bound, _label, _palette in politics.BANDS]
        self.assertEqual(bounds[-1], c.POLITICS_MAX)
        self.assertEqual(bounds, sorted(bounds))

    def test_economic_labels_follow_the_same_five_bands(self):
        economic_labels = {bound: politics.economic_label(bound) for bound, _label, _palette in politics.BANDS}
        self.assertEqual(len(set(economic_labels.values())), 5)
        for value in range(c.POLITICS_MIN, c.POLITICS_MAX + 1):
            with self.subTest(value=value):
                label = politics.economic_label(value)
                self.assertEqual(label, economic_labels[politics.band(value)[0]])
                self.assertEqual(label == "Mixed", -2 <= value <= 2)


# ============================================================================ #
#                                THE DRIFT                                     #
# ============================================================================ #

class DriftTests(unittest.TestCase):
    def test_one_step_per_processed_turn(self):
        screen = screen_with(A=(c.POLITICS_START, 1))
        politics.tick(screen)
        self.assertEqual(politics.value(screen.world.nation_data, "A"),
                         c.POLITICS_START + c.POLITICS_STEP)
        politics.tick(screen)
        self.assertEqual(politics.value(screen.world.nation_data, "A"),
                         c.POLITICS_START + 2 * c.POLITICS_STEP)

    def test_configured_turns_from_the_centre_reaches_an_end(self):
        screen = screen_with(A=(c.POLITICS_START, 1))
        turns = (c.POLITICS_MAX - c.POLITICS_START) // c.POLITICS_STEP
        for _ in range(turns):
            politics.tick(screen)
        self.assertEqual(politics.value(screen.world.nation_data, "A"), c.POLITICS_MAX)

    def test_configured_turns_crosses_the_whole_axis(self):
        screen = screen_with(A=(c.POLITICS_MIN, 1))
        turns = (c.POLITICS_MAX - c.POLITICS_MIN) // c.POLITICS_STEP
        for _ in range(turns):
            politics.tick(screen)
        self.assertEqual(politics.value(screen.world.nation_data, "A"), c.POLITICS_MAX)

    def test_holding_still_moves_nothing(self):
        screen = screen_with(A=(3, 0))
        for _ in range(5):
            politics.tick(screen)
        self.assertEqual(politics.value(screen.world.nation_data, "A"), 3)

    def test_reaching_the_end_clears_the_direction(self):
        """Which is what puts the map button's badge out by itself."""
        screen = screen_with(A=(c.POLITICS_MAX - 1, 1))
        politics.tick(screen)
        self.assertEqual(politics.value(screen.world.nation_data, "A"), c.POLITICS_MAX)
        self.assertEqual(politics.drift(screen.world.nation_data, "A"), 0)

    def test_the_value_never_leaves_the_axis(self):
        screen = screen_with(A=(c.POLITICS_MAX, 1), B=(c.POLITICS_MIN, -1))
        for _ in range(5):
            politics.tick(screen)
        self.assertEqual(politics.value(screen.world.nation_data, "A"), c.POLITICS_MAX)
        self.assertEqual(politics.value(screen.world.nation_data, "B"), c.POLITICS_MIN)

    def test_the_pseudo_nations_are_left_alone(self):
        """GLOBAL_EVENTS is a log, not a country."""
        screen = StubTurnScreen({"GLOBAL_EVENTS": {"political_drift": 1}})
        politics.tick(screen)
        self.assertNotIn("political_value", screen.world.nation_data["GLOBAL_EVENTS"])

    def test_every_axis_drifts_and_tick_reports_whose_quality_moved(self):
        """The turn rescales maximum health only for the countries this names."""
        screen = StubTurnScreen({name: {} for name in ("A", "B", "C")})
        for axis in politics.AXES:
            politics.set_axis_drift(screen.world.nation_data, "A", axis["id"], 1)
        politics.set_axis_drift(screen.world.nation_data, "B", politics.STRATEGY, -1)
        politics.set_axis_value(screen.world.nation_data, "C", politics.QUALITY, c.POLITICS_MAX)
        politics.set_axis_drift(screen.world.nation_data, "C", politics.QUALITY, 1)
        self.assertEqual(politics.tick(screen), {"A"})
        for axis in politics.AXES:
            self.assertEqual(politics.axis_value(screen.world.nation_data, "A", axis["id"]), c.POLITICS_STEP)
        self.assertEqual(politics.axis_value(screen.world.nation_data, "B", politics.STRATEGY), -c.POLITICS_STEP)
        self.assertEqual(politics.axis_drift(screen.world.nation_data, "C", politics.QUALITY), 0)

    def test_each_nation_drifts_on_its_own(self):
        screen = screen_with(A=(0, 1), B=(0, -1), C=(0, 0))
        for _ in range(3):
            politics.tick(screen)
        self.assertEqual(politics.value(screen.world.nation_data, "A"), 3)
        self.assertEqual(politics.value(screen.world.nation_data, "B"), -3)
        self.assertEqual(politics.value(screen.world.nation_data, "C"), 0)


# ============================================================================ #
#                                POLICIES                                     #
# ============================================================================ #

class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(policy_fixtures(
            {"id": "subsidy_fixture", "max_politics": -2, "effects": {"research": 1.4, "manpower": 0.8, "materials": 0.9, "fuel": 0.85}},
            {"id": "civilian_fixture", "max_politics": 3, "effects": {"research": 1.2, "manpower": 0.9}},
            {"id": "industry_fixture", "max_economics": -2, "effects": {"research": 0.75, "materials": 1.15, "manpower": 0.8}},
            {"id": "recruitment_fixture", "min_politics": -3, "effects": {}},
            {"id": "damage_fixture", "min_politics": 2, "effects": {"damage": 1.15}},
            {"id": "quality_min_fixture", "min_quality": -3, "effects": {}},
            {"id": "fuel_fixture", "max_quality": 3, "effects": {"fuel": 0.8}},
            {"id": "fort_fixture", "min_strategy": 2, "effects": {"fort_cost": 0.8, "materials": 0.7, "defense": 1.15}},
            {"id": "health_fixture", "min_strategy": 2, "effects": {"max_health": 1.3, "damage": 0.85}},
            {"id": "land_stats_fixture", "min_quality": -2, "effects": {"land_speed": 1, "land_max_health": 0.6, "land_defense": 0.7}},
            {"id": "upkeep_fixture", "min_quality": -2, "effects": {"land_unit_upkeep": 1.3}},
        ))

    def screen_at(self, political_value=0, economic_value=0):
        return StubTurnScreen({"A": {"political_value": political_value, "economic_value": economic_value}})

    def activate_and_finish(self, screen, policy_id):
        self.assertTrue(politics.activate_or_cancel_policy(screen.world.nation_data, "A", policy_id))
        for _ in range(c.POLICY_ACTIVATION_TURNS):
            politics.tick(screen)

    def test_policy_requirements_are_strict(self):
        for policy_id, bound, eligible in (("subsidy_fixture", -2, -3),
                                            ("civilian_fixture", 3, 2),
                                            ("recruitment_fixture", -3, -2),
                                            ("damage_fixture", 2, 3)):
            for economic in (c.POLITICS_MIN, c.POLITICS_MAX):
                with self.subTest(policy=policy_id, economic=economic):
                    screen = self.screen_at(political_value=bound, economic_value=economic)
                    self.assertFalse(politics.requirements_met(screen.world.nation_data, "A", policy_id))
                    politics.set_axis_value(screen.world.nation_data, "A", politics.POLITICAL, eligible)
                    self.assertTrue(politics.requirements_met(screen.world.nation_data, "A", policy_id))

    def test_losing_a_requirement_cancels_before_the_turn_uses_the_effect(self):
        policy_id = "subsidy_fixture"
        screen = self.screen_at(political_value=-3, economic_value=c.POLITICS_MAX)
        self.activate_and_finish(screen, policy_id)
        politics.set_axis_drift(screen.world.nation_data, "A", politics.POLITICAL, 1)

        politics.tick(screen)

        self.assertIsNone(politics.policy_state(screen.world.nation_data, "A"))
        self.assertAlmostEqual(politics.research_multiplier(screen.world.nation_data, "A"),
                               politics.effect_at("research", politics.value(screen.world.nation_data, "A")))

    def test_nonpolitical_policy_thresholds_are_strict(self):
        for policy_id, axis, bound, eligible_side in (
            ("industry_fixture", politics.ECONOMIC, -2, -1),
            ("quality_min_fixture", politics.QUALITY, -3, 1),
            ("fuel_fixture", politics.QUALITY, 3, -1),
            ("fort_fixture", politics.STRATEGY, 2, 1),
            ("health_fixture", politics.STRATEGY, 2, 1),
            ("land_stats_fixture", politics.QUALITY, -2, 1),
        ):
            with self.subTest(policy=policy_id):
                screen = self.screen_at()
                nation_data = screen.world.nation_data
                politics.set_axis_value(nation_data, "A", axis, bound)
                self.assertFalse(politics.requirements_met(nation_data, "A", policy_id))
                self.assertFalse(politics.activate_or_cancel_policy(nation_data, "A", policy_id))
                draft = {policy_id: {"status": politics.POLICY_ACTIVATING}}
                with self.assertRaises(ValueError):
                    politics.canonicalize_policy_draft(nation_data, "A", draft)

                politics.set_axis_value(nation_data, "A", axis, bound + eligible_side)
                self.assertIn(policy_id, politics.canonicalize_policy_draft(nation_data, "A", draft))
                self.activate_and_finish(screen, policy_id)
                politics.set_axis_drift(nation_data, "A", axis, -eligible_side)
                politics.tick(screen)
                self.assertIsNone(politics.policy_state(nation_data, "A", policy_id))

    def test_cancel_can_be_undone_before_the_next_processed_turn(self):
        screen = self.screen_at(0, -3)
        self.activate_and_finish(screen, "industry_fixture")
        self.assertTrue(politics.activate_or_cancel_policy(
            screen.world.nation_data, "A", "industry_fixture"))
        self.assertEqual(politics.policy_state(screen.world.nation_data, "A")["status"],
                         politics.POLICY_CANCELLING)

        self.assertTrue(politics.activate_or_cancel_policy(
            screen.world.nation_data, "A", "industry_fixture"))
        self.assertEqual(politics.policy_state(screen.world.nation_data, "A")["status"],
                         politics.POLICY_ACTIVE)
        self.assertAlmostEqual(politics.resource_multiplier(screen.world.nation_data, "A", "materials"),
                               policy_effect("industry_fixture", "materials"))

    def test_cancellation_finishes_on_the_next_processed_turn(self):
        screen = self.screen_at(0, -3)
        self.activate_and_finish(screen, "industry_fixture")
        politics.activate_or_cancel_policy(screen.world.nation_data, "A", "industry_fixture")

        politics.tick(screen)

        self.assertIsNone(politics.policy_state(screen.world.nation_data, "A"))

    def test_unprocessed_activation_cancels_immediately(self):
        screen = self.screen_at(0, -3)
        politics.activate_or_cancel_policy(screen.world.nation_data, "A", "industry_fixture")

        politics.activate_or_cancel_policy(screen.world.nation_data, "A", "industry_fixture")

        self.assertIsNone(politics.policy_state(
            screen.world.nation_data, "A", "industry_fixture"))
        self.assertNotIn(politics.POLICY_KEY, screen.world.nation_data["A"])

    def test_each_eligible_policy_has_its_own_activation_and_effect(self):
        screen = self.screen_at(economic_value=-3)
        politics.activate_or_cancel_policy(screen.world.nation_data, "A", "civilian_fixture")
        politics.activate_or_cancel_policy(screen.world.nation_data, "A", "industry_fixture")

        for _ in range(c.POLICY_ACTIVATION_TURNS):
            politics.tick(screen)

        self.assertEqual(politics.policy_state(screen.world.nation_data, "A", "civilian_fixture")["status"],
                         politics.POLICY_ACTIVE)
        self.assertEqual(politics.policy_state(screen.world.nation_data, "A", "industry_fixture")["status"],
                         politics.POLICY_ACTIVE)
        self.assertAlmostEqual(politics.research_multiplier(screen.world.nation_data, "A"),
                               politics.effect_at("research", politics.value(screen.world.nation_data, "A"))
                               * policy_effect("civilian_fixture", "research")
                               * policy_effect("industry_fixture", "research"))
        self.assertAlmostEqual(politics.resource_multiplier(screen.world.nation_data, "A", "manpower"),
                               policy_effect("civilian_fixture", "manpower")
                               * policy_effect("industry_fixture", "manpower"))

    def test_unit_stat_policies_stack_and_rescale_wounded_units(self):
        screen = self.screen_at()
        nation_data = screen.world.nation_data
        politics.set_axis_value(nation_data, "A", politics.STRATEGY, 3)
        base = {"health": 1000, "attack": 10, "defense": 5, "speed": 2}
        library = {"Ground": base, "Ship": {**base, "naval_unit": True}, "Plane": {**base, "air_role": "fighter"}}
        units = {name: queries.create_unit_dict(name, "A", library, nation_data) for name in library}
        original_health = units["Ground"]["max_health"]
        for member in units.values():
            member["health"] *= 0.4
        screen.world.map_data = {1: {"units": list(units.values())}}
        for policy_id in ("health_fixture", "land_stats_fixture"):
            self.assertTrue(politics.activate_or_cancel_policy(nation_data, "A", policy_id))
        for _ in range(c.POLICY_ACTIVATION_TURNS - 1):
            self.assertEqual(politics.tick(screen), set())
        self.assertEqual(queries.create_unit_dict("Ground", "A", library, nation_data)["speed"], base["speed"])

        owners = politics.tick(screen)
        self.assertEqual(owners, {"A"})
        queries.refresh_unit_stats(screen.world.map_data, nation_data, library, owners=owners)

        health_multiplier = policy_effect("health_fixture", "max_health")
        for name, member in units.items():
            is_land = name == "Ground"
            multiplier = health_multiplier * (policy_effect("land_stats_fixture", "land_max_health") if is_land else 1)
            speed_bonus = policy_effect("land_stats_fixture", "land_speed") if is_land else 0
            self.assertEqual(member["max_health"], round(original_health * multiplier))
            self.assertAlmostEqual(member["health"] / member["max_health"], 0.4)
            self.assertEqual(member["speed"], base["speed"] + speed_bonus)
            self.assertAlmostEqual(member["defense"], base["defense"] * (policy_effect("land_stats_fixture", "land_defense") if is_land else 1))
            new_unit = queries.create_unit_dict(name, "A", library, nation_data)
            self.assertEqual([new_unit[stat] for stat in ("max_health", "speed", "defense")],
                             [member[stat] for stat in ("max_health", "speed", "defense")])
        self.assertAlmostEqual(politics.damage_multiplier(nation_data, "A"),
                               politics.axis_effect(nation_data, "A", "damage") * policy_effect("health_fixture", "damage"))

        self.assertTrue(politics.activate_or_cancel_policy(nation_data, "A", "land_stats_fixture"))
        owners = politics.tick(screen)
        self.assertEqual(owners, {"A"})
        queries.refresh_unit_stats(screen.world.map_data, nation_data, library, owners=owners)
        self.assertEqual(units["Ground"]["speed"], base["speed"])
        self.assertEqual(units["Ground"]["defense"], base["defense"])
        self.assertEqual(units["Ground"]["max_health"], round(original_health * health_multiplier))
        self.assertAlmostEqual(units["Ground"]["health"] / units["Ground"]["max_health"], 0.4)

    def test_transport_uses_its_current_domain_and_restores_updated_land_stats(self):
        screen = self.screen_at()
        nation_data = screen.world.nation_data
        library = {"Ground": {"health": 1000, "speed": 2, "attack": 10, "defense": 5}}
        member = queries.create_unit_dict("Ground", "A", library, nation_data)
        member["health"] *= 0.5
        with patch.object(queries, "get_unit_library", return_value=library):
            queries.load_transport(member, "Convoy", context=screen)
            convoy_speed, convoy_health = member["speed"], member["max_health"]
            self.activate_and_finish(screen, "land_stats_fixture")
            queries.apply_library_stats(member, library, nation_data)
            self.assertEqual((member["speed"], member["max_health"]), (convoy_speed, convoy_health))
            queries.revert_transport(member, context=screen)
        expected = queries.create_unit_dict("Ground", "A", library, nation_data)
        self.assertEqual((member["speed"], member["max_health"]), (expected["speed"], expected["max_health"]))
        self.assertAlmostEqual(member["health"], expected["max_health"] * 0.5)

    def test_land_speed_policy_changes_movement_on_activation_and_cancellation_turns(self):
        game = BackendState()
        game.session.player_country = "A"
        game.session.active_players = ["A"]
        game.world.nation_data["A"] = {"is_playable": True, "research": {}}
        library = {"Ground": {"health": 1000, "speed": 1, "attack": 10, "defense": 5}}
        ground = queries.create_unit_dict("Ground", "A", library, game.world.nation_data)
        for index, neighbors in ((1, [2]), (2, [1, 3]), (3, [2])):
            province = {"id": index, "json_key": str(index), "terrain": "Plains", "neighbors": neighbors,
                        "owner": "A", "cores": ["A"], "units": []}
            game.world.map_data[index] = game.world.id_to_province[index] = province
        game.world.map_data[1]["units"] = [ground]
        ground["order"]["path"] = [2, 3]
        self.assertTrue(politics.activate_or_cancel_policy(game.world.nation_data, "A", "land_stats_fixture"))
        for _ in range(c.POLICY_ACTIVATION_TURNS - 1):
            politics.tick(game)

        with patch.object(queries, "get_unit_library", return_value=library):
            asyncio.run(turn_processor.resolve_turn_logic(game))
            self.assertIn(ground, game.world.map_data[3]["units"])
            ground["order"]["path"] = [2, 1]
            self.assertTrue(politics.activate_or_cancel_policy(game.world.nation_data, "A", "land_stats_fixture"))
            asyncio.run(turn_processor.resolve_turn_logic(game))
        self.assertIn(ground, game.world.map_data[2]["units"])
        self.assertEqual(ground["order"]["path"], [1])

    def test_resource_policy_changes_the_shared_economy_calculation(self):
        map_data = {"p": {"owner": "A", "cores": ["A"], "resources": {},
                          "buildings": [], "units": []}}
        for policy_id, resources in (("subsidy_fixture", ("manpower", "materials", "fuel")),
                                     ("fuel_fixture", ("fuel",)),
                                     ("fort_fixture", ("materials",))):
            with self.subTest(policy=policy_id):
                screen = self.screen_at(political_value=-3)
                nation_data = screen.world.nation_data
                nation_data["A"]["research"] = {}
                politics.set_axis_value(nation_data, "A", politics.STRATEGY, 3)
                before = queries.calculate_all_economies(map_data, nation_data)["A"]["total_inc"]
                self.activate_and_finish(screen, policy_id)
                after = queries.calculate_all_economies(map_data, nation_data)["A"]["total_inc"]
                for resource in resources:
                    self.assertGreater(before[resource], 0)
                    self.assertAlmostEqual(after[resource], before[resource] * policy_effect(policy_id, resource))

    def test_fort_policy_combines_with_strategy_for_defense_and_fort_prices(self):
        policy_id = "fort_fixture"
        screen = self.screen_at()
        nation_data = screen.world.nation_data
        strategy = politics.policy(policy_id)["min_strategy"] + 1
        politics.set_axis_value(nation_data, "A", politics.STRATEGY, strategy)
        defender = unit("A", defense=50)
        fort = "Fort Lvl 1"
        province = {"owner": "A", "buildings": [fort]}
        library = {fort: {"group": "fortification", "cost_materials": 300},
                   "Fixture Building": {"group": "recruitment", "cost_materials": 300}}
        baseline_fort_defense = queries.get_fort_defense_bonus(province, defender, nation_data, combat_active=True)
        self.assertGreater(baseline_fort_defense, 0)
        baseline_building = queries.get_building_cost("Fixture Building", "A", {}, library, nation_data)

        self.activate_and_finish(screen, policy_id)

        multiplier = politics.effect_at("defense", strategy) * policy_effect(policy_id, "defense")
        self.assertAlmostEqual(combat_rules.damage_after_defense(defender, 200, nation_data), 200 - 50 * multiplier)
        self.assertAlmostEqual(queries.get_fort_defense_bonus(province, defender, nation_data, combat_active=True),
                               baseline_fort_defense * policy_effect(policy_id, "defense"))
        cost = queries.get_building_cost(fort, "A", {}, library, nation_data)
        self.assertEqual(cost["cost_materials"], round(300 * politics.effect_at("fort_cost", strategy)
                                                     * policy_effect(policy_id, "fort_cost")))
        self.assertEqual(queries.get_building_cost("Fixture Building", "A", {}, library, nation_data), baseline_building)

    def test_land_upkeep_policy_changes_only_land_units_in_the_shared_economy(self):
        policy_id = "upkeep_fixture"
        screen = self.screen_at()
        nation_data = screen.world.nation_data
        politics.set_axis_value(nation_data, "A", politics.QUALITY, politics.policy(policy_id)["min_quality"] + 1)
        base = {"health": 1000, **{f"cost_{resource}": 100 for resource in c.ECON_RESOURCE_KEYS}}
        library = {"Ground": base, "Ship": {**base, "naval_unit": True}, "Plane": {**base, "air_role": "fighter"}}
        maps = {name: {"p": {"id": 1, "owner": "A", "cores": ["A"], "resources": {}, "buildings": [],
                             "units": [{"type": name, "owner": "A"}]}} for name in library}
        with (patch.object(queries, "get_unit_library", return_value=library),
              patch.object(c, "UPKEEP_MODIFIERS", dict.fromkeys(c.ECON_RESOURCE_KEYS, 1))):
            before = {name: queries.calculate_all_economies(tiles, nation_data)["A"]["upkeep"] for name, tiles in maps.items()}
            self.activate_and_finish(screen, policy_id)
            after = {name: queries.calculate_all_economies(tiles, nation_data)["A"]["upkeep"] for name, tiles in maps.items()}
        for name in library:
            multiplier = policy_effect(policy_id, "land_unit_upkeep") if name == "Ground" else 1
            for resource in c.ECON_RESOURCE_KEYS:
                with self.subTest(unit=name, resource=resource):
                    self.assertGreater(before[name][resource], 0)
                    self.assertAlmostEqual(after[name][resource], before[name][resource] * multiplier)

    def test_policy_stacks_its_damage_bonus_on_the_axis_bonus(self):
        policy_id = "damage_fixture"
        screen = self.screen_at(political_value=politics.policy(policy_id)["min_politics"] + 1)
        self.activate_and_finish(screen, policy_id)
        quality = politics.axis_value(screen.world.nation_data, "A", politics.QUALITY)
        self.assertAlmostEqual(politics.damage_multiplier(screen.world.nation_data, "A"),
                               axis_damage_multiplier(quality) * policy_effect(policy_id, "damage"))
        self.assertAlmostEqual(politics.research_multiplier(screen.world.nation_data, "A"),
                               politics.effect_at("research", politics.value(screen.world.nation_data, "A"))
                               * policy_effect(policy_id, "research"))


# ============================================================================ #
#                                THE DAMAGE                                    #
# ============================================================================ #

def two_country_tile(a_value=c.POLITICS_START, b_value=c.POLITICS_START):
    """A and B at war on one tile, each with one unit. Returns (screen, prov)."""
    screen = StubBattleMap()
    screen.add_country("A", at_war_with=["B"])
    screen.add_country("B", at_war_with=["A"])
    politics.set_axis_value(screen.world.nation_data, "A", politics.QUALITY, a_value)
    politics.set_axis_value(screen.world.nation_data, "B", politics.QUALITY, b_value)
    prov = screen.add_province("p1", "A", units=[unit("A"), unit("B")])
    return screen, prov


class CombatDamageTests(unittest.TestCase):
    def damage_dealt_by_a(self, a_value):
        screen, prov = two_country_tile(a_value=a_value)
        b_units = [u for u in prov["units"] if u["owner"] == "B"]
        combat_processor.process_combat(screen)
        return damage_taken(b_units)

    def test_a_centrist_nation_deals_its_core_territory_modifier_at_home(self):
        self.assertAlmostEqual(self.damage_dealt_by_a(c.POLITICS_START),
                               unit("A")["attack"] * politics.effect_at("core_territory_damage", c.POLITICS_START))

    def test_numerous_armies_hit_softer(self):
        base = self.damage_dealt_by_a(c.POLITICS_START) / axis_damage_multiplier(c.POLITICS_START)
        self.assertAlmostEqual(self.damage_dealt_by_a(c.POLITICS_MIN),
                               base * axis_damage_multiplier(c.POLITICS_MIN))

    def test_professional_armies_hit_harder(self):
        base = self.damage_dealt_by_a(c.POLITICS_START) / axis_damage_multiplier(c.POLITICS_START)
        self.assertAlmostEqual(self.damage_dealt_by_a(c.POLITICS_MAX),
                               base * axis_damage_multiplier(c.POLITICS_MAX))

    def test_it_applies_to_damage_dealt_while_defending_too(self):
        """A lane fight is simultaneous -- there is no attacker to single out."""
        screen, prov = two_country_tile(b_value=c.POLITICS_MAX)
        a_units = [u for u in prov["units"] if u["owner"] == "A"]
        combat_processor.process_combat(screen)
        # B fights on A's core, which is non-core territory for B.
        self.assertAlmostEqual(damage_taken(a_units),
                               unit("B")["attack"] * axis_damage_multiplier(c.POLITICS_MAX)
                               * politics.effect_at("non_core_territory_damage", c.POLITICS_START))

    def test_a_nations_politics_does_not_leak_into_its_allies_guns(self):
        """The multiplier is per unit, not per volley.

        A and B fight C side by side, sharing one LaneSide. If the multiplier
        were applied to the side's pooled attack, whichever of the two the code
        happened to read first would arm the other.
        """
        screen = StubBattleMap()
        screen.add_country("A", at_war_with=["C"])
        screen.add_country("B", at_war_with=["C"])
        screen.add_country("C", at_war_with=["A", "B"])
        queries.set_country_faction(screen.world.nation_data, 'A', 'Fixture Coalition')
        queries.set_country_faction(screen.world.nation_data, 'B', 'Fixture Coalition')
        politics.set_axis_value(screen.world.nation_data, "A", politics.QUALITY, c.POLITICS_MAX)

        prov = screen.add_province("p1", "C", units=[unit("A"), unit("B"), unit("C")])
        c_units = [u for u in prov["units"] if u["owner"] == "C"]
        combat_processor.process_combat(screen)

        # A's politics applies only to A's volley, not its centrist ally B's.
        # Both fight on C's core, which is non-core territory for each.
        base = unit("A")["attack"] * politics.effect_at("non_core_territory_damage", c.POLITICS_START)
        self.assertAlmostEqual(
            damage_taken(c_units),
            base * (axis_damage_multiplier(c.POLITICS_MAX)
                    + axis_damage_multiplier(c.POLITICS_START)))

    def test_volley_without_nation_data_is_unmodified(self):
        """The callers that compare raw unit stats must see raw unit stats."""
        nation_data = {"A": {politics.QUALITY_VALUE_KEY: c.POLITICS_MAX}}
        units = [unit("A")]
        base = units[0]["attack"]
        self.assertAlmostEqual(combat_rules.volley(units), base)
        self.assertAlmostEqual(combat_rules.volley(units, None, nation_data),
                               base * axis_damage_multiplier(c.POLITICS_MAX))


class TerritoryDamageTests(unittest.TestCase):
    """Strategy's damage modifier depends on whose core the tile is."""

    def observed_multiplier(self, tile_owner, cores, strategy=c.POLITICS_START, *, disable_cores=False):
        screen = StubBattleMap()
        screen.world.scenario_settings["disable_cores"] = disable_cores
        screen.add_country("A", at_war_with=["B"])
        screen.add_country("B", at_war_with=["A"])
        politics.set_axis_value(screen.world.nation_data, "A", politics.STRATEGY, strategy)
        a_unit, b_unit = unit("A"), unit("B")
        screen.add_province("p1", tile_owner, units=[a_unit, b_unit], cores=cores)
        base_attack = combat_rules.volley([a_unit], nation_data=screen.world.nation_data)
        combat_processor.process_combat(screen)
        return damage_taken([b_unit]) / base_attack

    def test_core_and_non_core_modifiers_follow_strategy(self):
        for strategy in (c.POLITICS_MIN, c.POLITICS_START, c.POLITICS_MAX):
            with self.subTest(strategy=strategy):
                self.assertAlmostEqual(self.observed_multiplier("A", ["A"], strategy),
                                       politics.effect_at("core_territory_damage", strategy))
                self.assertAlmostEqual(self.observed_multiplier("B", ["B"], strategy),
                                       politics.effect_at("non_core_territory_damage", strategy))

    def test_retaking_an_occupied_core_keeps_the_core_modifier(self):
        self.assertAlmostEqual(self.observed_multiplier("B", ["A", "B"]),
                               politics.effect_at("core_territory_damage", c.POLITICS_START))

    def test_disable_cores_counts_every_owned_tile_as_core(self):
        core = politics.effect_at("core_territory_damage", c.POLITICS_START)
        non_core = politics.effect_at("non_core_territory_damage", c.POLITICS_START)
        for setting, owned_multiplier, occupied_multiplier in (
                (True, core, non_core), ("True", core, non_core),
                (False, non_core, core), ("False", non_core, core)):
            with self.subTest(setting=setting):
                self.assertAlmostEqual(self.observed_multiplier("A", [], disable_cores=setting), owned_multiplier)
                self.assertAlmostEqual(self.observed_multiplier("B", ["A"], disable_cores=setting), occupied_multiplier)


    def test_each_side_of_a_border_clash_fights_on_its_own_tile(self):
        nation_data = {"A": {"at_war_with": ["B"]}, "B": {"at_war_with": ["A"]}}
        a_home = {"id": "p1", "owner": "A", "cores": ["A"]}
        b_home = {"id": "p2", "owner": "B", "cores": ["B"]}
        a_unit, b_unit = unit("A"), unit("B")
        battle = combat_rules.build_battle([[a_unit], [b_unit]], nation_data, tiles=(a_home, b_home))
        shots = {id(targets[0]): attack for targets, attack in combat_rules.exchange(battle, nation_data)}
        core = politics.effect_at("core_territory_damage", c.POLITICS_START)
        self.assertAlmostEqual(shots[id(b_unit)], combat_rules.volley([a_unit], nation_data=nation_data) * core)
        self.assertAlmostEqual(shots[id(a_unit)], combat_rules.volley([b_unit], nation_data=nation_data) * core)


class DefenseAndHealthTests(unittest.TestCase):
    def test_strategy_scales_unit_defense_and_fort_defense(self):
        defender = unit("A", defense=50)
        province = {"owner": "A", "cores": ["A"], "buildings": ["Fort Lvl 2"], "units": [defender]}
        for strategy in (c.POLITICS_MIN, c.POLITICS_START, c.POLITICS_MAX):
            with self.subTest(strategy=strategy):
                nation_data = {"A": {politics.STRATEGY_VALUE_KEY: strategy}}
                multiplier = politics.effect_at("defense", strategy)
                self.assertAlmostEqual(combat_rules.damage_after_defense(defender, 200, nation_data),
                                       200 - 50 * multiplier)
                self.assertAlmostEqual(
                    queries.get_fort_defense_bonus(province, defender, nation_data, combat_active=True),
                    2 * c.FORT_DEFENSE_PER_LEVEL * multiplier)

    def test_quality_rescales_maximum_health_and_keeps_the_health_fraction(self):
        library = {"Infantry": {"health": 1000, "attack": 10, "defense": 0, "speed": 1}}
        soldier = {"type": "Infantry", "owner": "A", "health": 500, "max_health": 1000}
        map_data = {1: {"owner": "A", "units": [soldier]}}
        for quality in (c.POLITICS_MIN, c.POLITICS_MAX, c.POLITICS_START):
            with self.subTest(quality=quality):
                nation_data = {"A": {politics.QUALITY_VALUE_KEY: quality}}
                queries.refresh_unit_stats(map_data, nation_data, library)
                expected = round(1000 * politics.effect_at("max_health", quality))
                self.assertEqual(soldier["max_health"], expected)
                self.assertAlmostEqual(soldier["health"] / soldier["max_health"], 0.5)
                self.assertEqual(queries.create_unit_dict("Infantry", "A", library, nation_data)["max_health"], expected)


class DisplayedDamageTests(unittest.TestCase):
    """What the panels print is what the fight delivers.

    The battle screen and the province sidebar both scale a unit's printed
    attack by how wounded it is. They have to scale it by the owner's politics
    too, or an authoritarian country's roster advertises a number the resolver
    will not produce -- which is the same class of bug as the research screen
    quoting an unmodified pts/turn. One helper, read by both the screens and
    the resolver, is what keeps them from drifting.
    """

    def test_it_stacks_on_top_of_the_health_penalty(self):
        wounded = unit("A", attack=100, health=50000)
        wounded["max_health"] = 100000
        nation_data = {"A": {politics.QUALITY_VALUE_KEY: c.POLITICS_MAX}}

        health_multiplier = wounded["health"] / wounded["max_health"]
        self.assertAlmostEqual(combat_rules.health_damage_multiplier(wounded), health_multiplier)
        self.assertAlmostEqual(
            combat_rules.effective_damage_multiplier(wounded, nation_data),
            health_multiplier * axis_damage_multiplier(c.POLITICS_MAX))

    def test_it_runs_the_full_span(self):
        healthy = unit("A", attack=100)
        for value in (c.POLITICS_MIN, c.POLITICS_START, c.POLITICS_MAX):
            nation_data = {"A": {politics.QUALITY_VALUE_KEY: value}}
            self.assertAlmostEqual(
                combat_rules.effective_damage_multiplier(healthy, nation_data),
                axis_damage_multiplier(value))

    def test_without_nation_data_it_is_the_bare_health_penalty(self):
        """The panels that price a unit type, not this country's copy of one."""
        wounded = unit("A", attack=100, health=50000)
        wounded["max_health"] = 100000
        self.assertAlmostEqual(combat_rules.effective_damage_multiplier(wounded),
                               wounded["health"] / wounded["max_health"])

    def test_the_printed_figure_matches_what_the_turn_deals(self):
        """The contract, end to end: one unit, one enemy, one exchange."""
        for value in (c.POLITICS_MIN, c.POLITICS_START, c.POLITICS_MAX):
            screen, prov = two_country_tile(a_value=value)
            attacker = next(u for u in prov["units"] if u["owner"] == "A")
            defenders = [u for u in prov["units"] if u["owner"] == "B"]

            printed = (attacker["attack"]
                       * combat_rules.effective_damage_multiplier(attacker, screen.world.nation_data, province=prov))
            combat_processor.process_combat(screen)

            self.assertAlmostEqual(damage_taken(defenders), printed,
                                   msg=f"panel and resolver disagree at {value:+d}")


class BombardmentDamageTests(unittest.TestCase):
    def bombardment_damage(self, a_value):
        screen = StubBattleMap()
        screen.add_country("A", at_war_with=["B"])
        screen.add_country("B", at_war_with=["A"])
        politics.set_axis_value(screen.world.nation_data, "A", politics.QUALITY, a_value)

        gun = unit("A", kind="Artillery")
        gun["bombard_attack"] = 100
        gun["order"] = {"type": "BOMBARD", "target_id": "p2"}

        origin = screen.add_province("p1", "A", units=[gun])
        target = screen.add_province("p2", "B", units=[unit("B")])
        origin["neighbors"] = ["p2"]
        target["neighbors"] = ["p1"]

        defenders = list(target["units"])
        combat_processor.process_bombardments(screen)
        return damage_taken(defenders)

    def test_bombardment_scales_with_the_firing_nations_politics(self):
        centrist = self.bombardment_damage(c.POLITICS_START)
        if centrist <= 0:
            self.skipTest("this stub's artillery cannot reach -- see get_bombardment_range")
        self.assertAlmostEqual(self.bombardment_damage(c.POLITICS_MAX),
                               centrist * axis_damage_multiplier(c.POLITICS_MAX))
        self.assertAlmostEqual(self.bombardment_damage(c.POLITICS_MIN),
                               centrist * axis_damage_multiplier(c.POLITICS_MIN))


# ============================================================================ #
#                                THE RESEARCH                                  #
# ============================================================================ #

class ResearchTests(unittest.TestCase):
    """The resolver reads the multiplier off the country whose queue it is on."""

    def points_after_one_turn(self, political_value, economic_value=c.POLITICS_MAX):
        from map_logic.system32 import research_processor

        class Screen(MapDouble):
            pass

        screen = Screen()
        screen.world.scenario_settings = {}
        screen.session.player_country = "A"
        screen.world.nation_data = {
            "A": {"research": {},
                  "research_queue": [{"tech_name": "fixture",
                                      "points_remaining": 100000}],
                  "political_value": political_value, "economic_value": economic_value},
        }

        class Time:
            year, month_index, day, total_turns = 1910, 0, 1, 1

        screen.world.time_manager = Time()
        screen.show_feedback = lambda *_a, **_k: None

        before = screen.world.nation_data["A"]["research_queue"][0]["points_remaining"]
        with patch.object(queries, "get_tech_tree", return_value={"fixture": {"years": [1900]}}):
            research_processor.process_national_research(screen)
        after = screen.world.nation_data["A"]["research_queue"][0]["points_remaining"]
        return before - after

    def test_centrist_research_is_independent_of_the_economy(self):
        base = self.points_after_one_turn(c.POLITICS_START, c.POLITICS_MIN)
        self.assertGreater(base, 0)
        self.assertEqual(self.points_after_one_turn(c.POLITICS_START, c.POLITICS_MAX), base)

    def test_research_at_each_political_endpoint_uses_the_configured_multiplier(self):
        base = queries.get_unmodified_research_points(queries.get_days_per_turn({}))
        for position in (c.POLITICS_MIN, c.POLITICS_MAX):
            with self.subTest(position=position):
                self.assertAlmostEqual(self.points_after_one_turn(position), base * politics.effect_at("research", position))


class QualityResearchYearTests(unittest.TestCase):
    """Quality moves the year the ahead-of-time penalty measures from."""

    def test_professional_researches_ahead_and_numerous_behind(self):
        professional_offset = politics.effect_at("research_year_months", c.POLITICS_MAX) / 12
        tree = {"due_now": {"years": [1920]}, "future": {"years": [1920 + professional_offset]}}
        for quality in (c.POLITICS_MIN, c.POLITICS_START, c.POLITICS_MAX):
            with self.subTest(quality=quality):
                nation_data = {"A": {"research": {}, politics.QUALITY_VALUE_KEY: quality,
                                     "research_queue": [{"tech_name": name, "points_remaining": 10_000} for name in tree]}}
                progress = queries.get_normal_research_progress(nation_data, "A", tree, 10, 1920.0)
                base = queries.get_base_research_points(nation_data, "A", 10)
                year = 1920.0 + politics.effect_at("research_year_months", quality) / 12
                self.assertAlmostEqual(queries.get_research_year(nation_data, "A", 1920.0), year)
                for name, data in tree.items():
                    self.assertAlmostEqual(progress[name], base * queries.get_research_multiplier(year, data["years"][0]))
                if quality == c.POLITICS_MAX:
                    self.assertAlmostEqual(progress["future"], base)
                if quality == c.POLITICS_MIN:
                    self.assertLess(progress["due_now"], base)


class AircraftRangeTests(unittest.TestCase):
    def test_strategy_scales_every_mission_radius(self):
        library = {"Fixture Bomber": {"air_role": "bomber", "air_range_px": 10}}
        bomber = {"type": "Fixture Bomber", "owner": "A"}
        with patch.object(queries, "get_unit_library", return_value=library):
            listed = {kind: queries.air_order_radius(bomber, kind) for kind in ("AIR_ATTACK", "AIR_REPOSITION")}
            for strategy in (c.POLITICS_MIN, c.POLITICS_START, c.POLITICS_MAX):
                with self.subTest(strategy=strategy):
                    context = map_double(nation_data={"A": {politics.STRATEGY_VALUE_KEY: strategy}})
                    for kind, radius in listed.items():
                        self.assertAlmostEqual(queries.air_order_radius(bomber, kind, context=context),
                                               radius * politics.effect_at("aircraft_range", strategy))


class FactionResearchTests(unittest.TestCase):
    """Research sharing counts faction partners per exact completed level."""

    def nation_data(self):
        return {
            "A": {"faction": "Pact", "research": {"infantry_type": 0}},
            "B": {"faction": "Pact", "research": {"infantry_type": 1}},
            "C": {"faction": "Pact", "research": {"infantry_type": 2}},
            "Outside": {"faction": "Other", "research": {"infantry_type": 9}},
        }

    def test_only_faction_partners_with_the_target_level_share_research(self):
        from data import queries

        nation_data = self.nation_data()
        self.assertAlmostEqual(
            queries.get_faction_research_bonus("A", "infantry_type", 1, nation_data),
            2 * c.FACTION_RESEARCH_BONUS_PER_MEMBER)
        self.assertAlmostEqual(
            queries.get_faction_research_bonus("A", "infantry_type", 2, nation_data),
            c.FACTION_RESEARCH_BONUS_PER_MEMBER)
        self.assertAlmostEqual(
            queries.get_faction_research_bonus("A", "infantry_type", 3, nation_data), 0.0)

    def test_sharing_bonus_caps_at_fifty_percent(self):
        from data import queries

        nation_data = self.nation_data()
        for index in range(6):
            nation_data[f"Partner {index}"] = {
                "faction": "Pact", "research": {"infantry_type": 1}}
        self.assertAlmostEqual(
            queries.get_faction_research_bonus("A", "infantry_type", 1, nation_data),
            c.FACTION_RESEARCH_BONUS_CAP)

    def test_resolver_applies_the_shared_research_multiplier(self):
        from map_logic.system32 import research_processor

        class Screen(MapDouble):
            pass

        def points_spent(with_partner):
            screen = Screen()
            screen.world.scenario_settings = {}
            screen.session.player_country = "A"
            screen.world.nation_data = {
                "A": {"faction": "Pact" if with_partner else "",
                      "research": {"infantry_type": 0},
                      "research_queue": [{"tech_name": "infantry_type",
                                          "points_remaining": 100000}],
                      "political_value": c.POLITICS_START},
            }
            if with_partner:
                screen.world.nation_data['B'] = {'research': {'infantry_type': 1}}
                queries.set_country_faction(screen.world.nation_data, 'B', 'Pact')

            class Time:
                year, month_index, day, total_turns = 1910, 0, 1, 1

            screen.world.time_manager = Time()
            screen.show_feedback = lambda *_a, **_k: None
            before = screen.world.nation_data["A"]["research_queue"][0]["points_remaining"]
            research_processor.process_national_research(screen)
            after = screen.world.nation_data["A"]["research_queue"][0]["points_remaining"]
            return before - after

        self.assertAlmostEqual(points_spent(True), points_spent(False)
                               * (1.0 + c.FACTION_RESEARCH_BONUS_PER_MEMBER))


# ============================================================================ #
#                                  THE AI                                      #
# ============================================================================ #

class StubWorld:
    """The parts of an AIWorld that ai_politics reads."""

    def __init__(self, nation_data, ratios=None, neighbors=None):
        self.nation_data = nation_data
        self._ratios = ratios or {}
        self.neighbors = neighbors or {}
        self.provs_by_owner = {}
        self.units_by_owner = {}
        self.land_border_tiles = {}
        self.economies = {}

    def power_ratio(self, country, other):
        return self._ratios.get((country, other), (1.0, 1.0))


def ai_world_with(*countries, **kwargs):
    nation_data = {n: {"name": n, "at_war_with": []} for n in countries}
    return StubWorld(nation_data, **kwargs)


def at_war(world, a="A", b="B"):
    world.nation_data[a]["at_war_with"] = [b]
    world.nation_data[b]["at_war_with"] = [a]


class AIPoliticsTests(unittest.TestCase):
    def setUp(self):
        from map_logic.ai import ai_politics
        self.ai_politics = ai_politics

    def land(self, world, cored, uncored, country="A"):
        world.provs_by_owner[country] = ([{"owner": country, "cores": [country]} for _ in range(cored)]
                                         + [{"owner": country, "cores": []} for _ in range(uncored)])

    # --- Political and Economic follow how much land is cored --------------

    def test_fully_cored_land_is_libertarian_and_market(self):
        world = ai_world_with("A")
        self.land(world, 5, 0)
        with patch.object(c, "DISABLE_CORES", False):
            self.assertEqual(self.ai_politics.desired_value(world, "A"), c.POLITICS_MIN)
            self.assertEqual(self.ai_politics.desired_economic_value(world, "A"), c.POLITICS_MAX)

    def test_uncored_land_pulls_toward_authority_and_planning(self):
        world = ai_world_with("A")
        with patch.object(c, "DISABLE_CORES", False):
            self.land(world, 4, 1)
            some = (self.ai_politics.desired_value(world, "A"), self.ai_politics.desired_economic_value(world, "A"))
            self.land(world, 1, 4)
            most = (self.ai_politics.desired_value(world, "A"), self.ai_politics.desired_economic_value(world, "A"))
        self.assertGreater(some[0], c.POLITICS_MIN)
        self.assertLess(some[1], c.POLITICS_MAX)
        self.assertEqual(most, (c.POLITICS_MAX, c.POLITICS_MIN))

    # --- Quality -------------------------------------------------------------

    def test_a_safe_well_garrisoned_solvent_nation_is_professional(self):
        world = ai_world_with("A")
        self.assertEqual(self.ai_politics.desired_quality_value(world, "A"), c.POLITICS_MAX)

    def test_losing_a_war_pulls_toward_numerous(self):
        def target(border, glob):
            world = ai_world_with("A", "B", ratios={("A", "B"): (border, glob)})
            at_war(world)
            return self.ai_politics.desired_quality_value(world, "A")

        self.assertLess(target(0.2, 0.2), target(5.0, 5.0))
        self.assertLess(target(5.0, 5.0), c.POLITICS_MAX)

    def test_a_long_thinly_held_border_pulls_toward_numerous(self):
        """A big country that cannot put a unit on every border tile wants more of them, cheaper."""
        world = ai_world_with("A")
        world.land_border_tiles["A"] = set(range(10))
        world.units_by_owner["A"] = [({"owner": "A", "type": "Fixture"}, {}) for _ in range(2)]
        with patch.object(queries, "is_air_unit", return_value=False):
            thin = self.ai_politics.desired_quality_value(world, "A")
            world.units_by_owner["A"] = [({"owner": "A", "type": "Fixture"}, {}) for _ in range(10)]
            manned = self.ai_politics.desired_quality_value(world, "A")
        self.assertLess(thin, c.POLITICS_START)
        self.assertEqual(manned, c.POLITICS_MAX)

    def test_an_unaffordable_army_pulls_toward_numerous(self):
        """A resource-poor country that cannot pay its upkeep wants the cheaper army."""
        world = ai_world_with("A")
        income = {"manpower": 1000, "materials": 1000, "fuel": 1000}
        world.economies["A"] = {"total_inc": income, "upkeep": dict.fromkeys(income, 0)}
        self.assertEqual(self.ai_politics.desired_quality_value(world, "A"), c.POLITICS_MAX)
        world.economies["A"]["upkeep"] = dict(income)
        self.assertEqual(self.ai_politics.desired_quality_value(world, "A"), c.POLITICS_MIN)

    # --- Strategy ------------------------------------------------------------

    def test_strategy_is_balanced_at_peace_and_follows_the_war_at_war(self):
        world = ai_world_with("A", "B")
        self.assertEqual(self.ai_politics.desired_strategy_value(world, "A"), c.POLITICS_START)

        winning = ai_world_with("A", "B", ratios={("A", "B"): (5.0, 5.0)})
        losing = ai_world_with("A", "B", ratios={("A", "B"): (0.2, 0.2)})
        at_war(winning)
        at_war(losing)
        self.assertLess(self.ai_politics.desired_strategy_value(winning, "A"), c.POLITICS_START)
        self.assertGreater(self.ai_politics.desired_strategy_value(losing, "A"), c.POLITICS_START)

    def test_enemies_on_its_cores_turn_a_winning_nation_defensive(self):
        world = ai_world_with("A", "B", ratios={("A", "B"): (5.0, 5.0)})
        at_war(world)
        self.land(world, 3, 0)
        offensive = self.ai_politics.desired_strategy_value(world, "A")
        world.provs_by_owner["B"] = [{"owner": "B", "cores": ["A"]}]
        self.assertEqual(self.ai_politics.desired_strategy_value(world, "A"), c.POLITICS_MAX)
        self.assertLess(offensive, c.POLITICS_START)

    # --- Walking toward the targets --------------------------------------------

    def test_it_walks_every_axis_toward_its_target_and_stops_on_arrival(self):
        world = ai_world_with("A", "B")
        targets = {axis: desired(world, "A") for axis, desired in self.ai_politics.DESIRED_POSITIONS.items()}
        for axis, target in targets.items():
            politics.set_axis_value(world.nation_data, "A", axis, target)
        directions = self.ai_politics.decide(world, "A", world.nation_data)
        self.assertEqual(set(directions.values()), {0})

        for axis, target in targets.items():
            with self.subTest(axis=axis):
                if target > c.POLITICS_MIN:
                    politics.set_axis_value(world.nation_data, "A", axis, c.POLITICS_MIN)
                    self.assertEqual(self.ai_politics.decide(world, "A", world.nation_data)[axis], 1)
                    self.assertEqual(politics.axis_drift(world.nation_data, "A", axis), 1)
                if target < c.POLITICS_MAX:
                    politics.set_axis_value(world.nation_data, "A", axis, c.POLITICS_MAX)
                    self.assertEqual(self.ai_politics.decide(world, "A", world.nation_data)[axis], -1)
                politics.set_axis_value(world.nation_data, "A", axis, target)

    def test_a_war_turns_a_drifting_nation_around(self):
        """The target is recomputed every turn, so it reverses rather than snaps."""
        world = ai_world_with("A", "B", ratios={("A", "B"): (0.2, 0.2)})
        politics.set_axis_value(world.nation_data, "A", politics.QUALITY, 4)
        self.assertEqual(self.ai_politics.decide(world, "A", world.nation_data)[politics.QUALITY], 1)

        at_war(world)
        self.assertEqual(self.ai_politics.decide(world, "A", world.nation_data)[politics.QUALITY], -1)
        self.assertEqual(politics.axis_value(world.nation_data, "A", politics.QUALITY), 4,
                         "deciding must not move the value; only tick does that")

    def test_the_same_world_decides_the_same_way_twice(self):
        """No `random` -- see the note in ai_personality.procedural."""
        first = ai_world_with("A", "B", ratios={("A", "B"): (0.7, 1.3)})
        second = ai_world_with("A", "B", ratios={("A", "B"): (0.7, 1.3)})
        at_war(first)
        at_war(second)
        for desired in self.ai_politics.DESIRED_POSITIONS.values():
            self.assertEqual(desired(first, "A"), desired(second, "A"))


if __name__ == "__main__":
    unittest.main()
