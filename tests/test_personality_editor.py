"""Editing a country's temperament, and having it stick.

ai_personality_overrides had a reader, two tests and no writer of any kind, so
the only way to set a personality was to hand-edit a scenario JSON. That matters
because without one the traits are procedural -- reproducible, but historically
arbitrary: this seed gives the 1939 German Reich an aggression of 0.51 and the
USSR 0.04.

What is asserted here is the contract the screen depends on, not its pixels:
edits must be authored (so nothing regenerates them), must actually change what
the AI decides, and must survive a save/load round trip.
"""

import json
import unittest
from unittest.mock import Mock

import pygame

from data import queries
from data.session_state import MAP_EDITOR, REALTIME, TOURNAMENT
from map_logic.ai import ai_personality
from screens.editors.personality_editor import Personality_Edit_Screen, Personality_List_Screen
from tests.stub_map_screen import map_double


class AuthoredTraitTests(unittest.TestCase):
    def setUp(self):
        self.nation_data = {"Avaria": {}}

    def edit(self, **traits):
        full = dict.fromkeys(ai_personality.TRAITS, 0.5)
        full.update(traits)
        return ai_personality.set_authored(self.nation_data, "Avaria", full)

    def test_an_edit_is_marked_as_authored(self):
        self.assertIn(self.edit(aggression=0.9)["_source"], ai_personality.AUTHORED_SOURCES)

    def test_an_authored_trait_is_never_regenerated(self):
        """The whole point: a later get() must not overwrite the editor."""
        self.edit(aggression=0.9)
        for _ in range(3):
            got = ai_personality.get(self.nation_data, "Avaria", {"ai_personality_seed": "other"})
            self.assertEqual(got["aggression"], 0.9)

    def test_a_scenario_override_does_not_beat_the_editor(self):
        self.edit(aggression=0.9)
        settings = {"ai_personality_overrides": {"Avaria": {"aggression": 0.1}}}
        self.assertEqual(
            ai_personality.get(self.nation_data, "Avaria", settings)["aggression"], 0.9)

    def test_out_of_range_values_are_clamped(self):
        stored = self.edit(aggression=4.0, caution=-2.0)
        self.assertLessEqual(stored["aggression"], 1.0)
        self.assertGreaterEqual(stored["caution"], 0.0)

    def test_every_trait_is_written(self):
        stored = self.edit()
        for name in ai_personality.TRAITS:
            self.assertIn(name, stored)

    def test_clearing_the_block_restores_procedural_traits(self):
        """What the screen's Reset button does -- back to being regenerated."""
        self.edit(aggression=0.9)
        self.nation_data["Avaria"].pop("personality")
        got = ai_personality.get(self.nation_data, "Avaria", {})
        self.assertEqual(got["_source"], "procedural")
        self.assertNotEqual(got["aggression"], 0.9)

    def test_an_edit_survives_a_save_round_trip(self):
        """personality lives inside nation_data, so it serializes for free --
        but only if it is plain JSON, which set_authored has to keep it."""
        import json
        self.edit(aggression=0.87, loyalty=0.12)
        reloaded = json.loads(json.dumps(self.nation_data))
        got = ai_personality.get(reloaded, "Avaria", {})
        self.assertAlmostEqual(got["aggression"], 0.87)
        self.assertAlmostEqual(got["loyalty"], 0.12)
        self.assertIn(got["_source"], ai_personality.AUTHORED_SOURCES)


class EditedTraitsChangeBehaviourTests(unittest.TestCase):
    """An editor that set a number nothing read would be worse than none."""

    def test_aggression_moves_war_desire(self):
        from map_logic.ai import ai_opinion, ai_world

        def desire(aggression):
            nation_data = {
                "Avaria": {"at_war_with": [], "claims": [], "puppets": [],
                           "master": "", "faction": "", "temp_modifiers": {}, "relations": {},
                           "manpower": 5000, "materials": 5000, "fuel": 500, "war_durations": {}},
                "Borland": {"at_war_with": [], "claims": [], "puppets": [],
                            "master": "", "faction": "", "temp_modifiers": {}, "relations": {},
                            "manpower": 5000, "materials": 5000, "fuel": 500, "war_durations": {}},
            }
            map_data = {
                "1": {"id": 1, "json_key": "1", "owner": "Avaria", "cores": ["Avaria"],
                      "neighbors": [2], "units": [], "resources": [], "buildings": [],
                      "is_coastal": False},
                "2": {"id": 2, "json_key": "2", "owner": "Borland", "cores": ["Avaria"],
                      "neighbors": [1], "units": [], "resources": [], "buildings": [],
                      "is_coastal": False},
            }
            full = dict.fromkeys(ai_personality.TRAITS, 0.5)
            full["aggression"] = aggression
            ai_personality.set_authored(nation_data, "Avaria", full)
            world = ai_world.AIWorld(map_data, nation_data, {1: map_data["1"], 2: map_data["2"]})
            return ai_opinion.war_desire(world, "Avaria", "Borland")

        self.assertGreater(desire(1.0), desire(0.0),
                           "a belligerent nation must want war more than a peaceable one")


class LLMBehaviorEditorTests(unittest.TestCase):
    country = "Avaria"

    def setUp(self):
        pygame.display.init()
        pygame.font.init()
        self.map = map_double(mode=MAP_EDITOR, nation_data={self.country: {}}, show_feedback=Mock())

    @staticmethod
    def click(screen, element):
        screen.handle_events([
            pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=element.rect.center),
            pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=element.rect.center),
        ])

    def test_text_only_save_survives_reopening_without_pinning_procedural_traits(self):
        self.map.world.map_data[(0, 0, 0)] = {"id": 1, "owner": self.country}
        listing = Personality_List_Screen(self.map)
        screen = Personality_Edit_Screen(self.map, self.country)
        self.assertEqual(screen.behavior_field.text, "")
        self.click(screen, screen.behavior_field)
        self.assertTrue(screen.text_input_active)
        screen.handle_events([
            pygame.event.Event(pygame.KEYDOWN, key=ord(char), unicode=char, mod=0)
            for char in "Speak in binary."
        ])
        screen.handle_back_key()
        self.assertFalse(screen.text_input_active)
        self.assertFalse(screen.done)
        save_button = next(item for item in screen.elements if getattr(item, "callback", None) == screen.save)
        self.click(screen, save_button)
        self.assertTrue(screen.done)
        listing.refresh_ui()
        self.assertIn(f"[AUTHORED] {self.country}", [element.text for element in listing.elements])

        saved = json.loads(json.dumps(queries.build_save_dict(self.map, include_provinces=False)))
        self.map.world.nation_data = saved["nation_data"]
        reopened = Personality_Edit_Screen(self.map, self.country)
        self.assertEqual(reopened.behavior_field.text, "Speak in binary.")
        self.assertEqual(self.map.world.nation_data[self.country]["personality"]["_source"], "procedural")

    def test_reset_keeps_behavior_and_clearing_it_takes_effect_on_save(self):
        country_data = self.map.world.nation_data
        ai_personality.set_authored(country_data, self.country, dict.fromkeys(ai_personality.TRAITS, 0.5))
        ai_personality.set_llm_behavior(country_data, self.country, "Speak in rhyme.")
        screen = Personality_Edit_Screen(self.map, self.country)
        screen.reset()
        self.assertEqual(screen.behavior_field.text, "Speak in rhyme.")
        self.assertEqual(country_data[self.country]["personality"]["_source"], "editor")
        self.assertTrue(screen.has_unsaved_changes())
        screen.behavior_field.text = "  "
        screen.save()
        self.assertEqual(country_data[self.country]["personality"]["_source"], "procedural")
        self.assertNotIn(ai_personality.LLM_BEHAVIOR_FIELD, country_data[self.country])
        listing = Personality_List_Screen(self.map)
        self.assertEqual(listing.country_button(self.country, 0, 0).text, self.country)

    def test_scroll_and_drag_select_in_the_editor_then_save_the_replacement(self):
        text = "Be calm. " + "Wide words. " * 30
        ai_personality.set_llm_behavior(self.map.world.nation_data, self.country, text)
        screen = Personality_Edit_Screen(self.map, self.country)
        field = screen.behavior_field
        font, view, line_height, _ = field._wrapped_layout()
        y = view.top + line_height // 2
        start = (view.left + font.size("Be ")[0], y)
        end = (view.left + font.size("Be calm")[0], y)

        screen.handle_events([pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=-1, pos=start)])
        self.assertLess(field._text_scroll.value, 0)
        screen.handle_events([pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=1, pos=start)])
        self.assertEqual(field._text_scroll.value, 0)
        screen.handle_events([
            pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=start),
            pygame.event.Event(pygame.MOUSEMOTION, pos=end, rel=(end[0] - start[0], 0), buttons=(1, 0, 0)),
            pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=end),
            *(pygame.event.Event(pygame.KEYDOWN, key=ord(char), unicode=char, mod=0) for char in "bold"),
        ])

        save_button = next(item for item in screen.elements if getattr(item, "callback", None) == screen.save)
        self.click(screen, save_button)
        saved = ai_personality.llm_behavior(self.map.world.nation_data, self.country)
        self.assertEqual(saved, text.strip().replace("Be calm.", "Be bold."))

    def test_non_editor_sessions_cannot_write_behavior(self):
        for mode in (REALTIME, TOURNAMENT):
            with self.subTest(mode=mode):
                self.map.session.mode = mode
                screen = Personality_Edit_Screen(self.map, self.country)
                self.assertTrue(screen.behavior_field.disabled)
                screen.behavior_field.text = "A player tries to set model guidance."
                screen.save()
                self.assertEqual(ai_personality.llm_behavior(self.map.world.nation_data, self.country), "")


if __name__ == "__main__":
    unittest.main()
