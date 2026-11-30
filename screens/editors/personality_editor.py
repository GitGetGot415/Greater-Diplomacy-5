"""Editing what an AI nation is like -- see screens/editors/__init__.py.

Personality drives war appetite, peace terms, who a nation will ally with and
whether it keeps a promise, but until this screen there was no way to set it
short of hand-editing a scenario JSON: ai_personality_overrides had a reader,
two tests and no writer at all. Without an override the traits are procedural,
which means reproducible but historically arbitrary -- this seed gives the 1939
German Reich an aggression of 0.51 and the USSR 0.04.

Saving goes through ai_personality.set_authored, which stamps the traits
`_source: "editor"` so nothing regenerates them, and they persist for free
inside nation_data.
The editor also stores optional LLM guidance in the same country record.
"""
import pygame
import data.constants as c
from ui.background_styles import EDITOR_PANEL_STYLES
from data import queries
from ui.navigation.screen import EditorSliderScreen, NationListOverlayScreen
from ui.widgets.ui_elements import Button, Slider, TextField
from ui.rendering.font_manager import fonts
from map_logic.ai import ai_personality

#: What each end of a trait means, so the screen explains itself.
TRAIT_POLES = {
    "aggression": ("peaceable", "belligerent"),
    "ambition": ("content", "expansionist"),
    "caution": ("reckless", "cautious"),
    "loyalty": ("faithless", "loyal"),
    "trust": ("suspicious", "trusting"),
}


class Personality_Edit_Screen(EditorSliderScreen):
    PANEL_STYLE = EDITOR_PANEL_STYLES["personality"]
    RESET_LABEL = "Reset to Procedural"

    SLIDER_TOP = 90
    ROW_STEP = 50
    BEHAVIOR_X = 30
    BEHAVIOR_LABEL_TOP = 320
    BEHAVIOR_TOP = 341
    BEHAVIOR_HEIGHT = 83

    def __init__(self, map_screen, country_id):
        super().__init__(map_screen, pygame.Rect(0, 0, 520, 520))
        self.country_id = country_id
        world = map_screen.world
        traits = ai_personality.get(world.nation_data, country_id, world.scenario_settings, persist=False)
        self.authored_traits = traits.get("_source") in ai_personality.AUTHORED_SOURCES
        self.saved_values = {trait: float(traits.get(trait, 0.5)) for trait in ai_personality.TRAITS}
        self.values = self.saved_values.copy()
        self.reset_values = None
        self.saved_behavior = ai_personality.llm_behavior(map_screen.world.nation_data, country_id)
        self.behavior_field = TextField(0, 0, self.panel_rect.width - 2 * self.BEHAVIOR_X,
                                        self.BEHAVIOR_HEIGHT, self.saved_behavior,
                                        font_preset="small", wrap=True)
        self.refresh_ui()

    @property
    def listening_for(self):
        return self.behavior_field.active

    def refresh_ui(self):
        super().refresh_ui()
        p = self.panel_rect
        self.behavior_field.rect.topleft = (p.x + self.BEHAVIOR_X, p.y + self.BEHAVIOR_TOP)
        self.behavior_field.disabled = not queries.can_bulk_edit_map(self.map_screen)
        self.elements.append(self.behavior_field)

    def handle_back_key(self):
        if self.behavior_field.active:
            self.behavior_field.active = False
            self.behavior_field.cancel_pointer_input()
        else:
            super().handle_back_key()

    def additional_events(self, event):
        # The behavior field owns this panel's only scroll area.
        if event.type != pygame.MOUSEWHEEL:
            super().additional_events(event)

    def cancel_pointer_input(self):
        self.behavior_field.cancel_pointer_input()
        super().cancel_pointer_input()

    def _set(self, trait, value):
        self.values[trait] = value

    def slider_rows(self):
        p = self.panel_rect
        rows = []
        for row, name in enumerate(ai_personality.TRAITS):
            slider = Slider(p.x + self.SLIDER_X, p.y + self.SLIDER_TOP + row * self.ROW_STEP, self.SLIDER_W,
                            name.capitalize(), self.values[name], lambda v, n=name: self._set(n, v))
            rows.append((slider, *TRAIT_POLES.get(name, ("low", "high"))))
        return rows

    def reset(self):
        traits = ai_personality.generated_traits(self.country_id, self.map_screen.world.scenario_settings)
        self.reset_values = {trait: traits[trait] for trait in ai_personality.TRAITS}
        self.values = self.reset_values.copy()
        self.refresh_ui()

    def has_unsaved_changes(self):
        return (self.values != self.saved_values or (self.reset_values is not None and self.authored_traits)
                or ai_personality.normalize_llm_behavior(self.behavior_field.text) != self.saved_behavior)

    def save(self):
        if not queries.can_bulk_edit_map(self.map_screen):
            return
        world = self.map_screen.world
        nation_data = world.nation_data
        behavior = ai_personality.normalize_llm_behavior(self.behavior_field.text)
        behavior_changed = behavior != self.saved_behavior
        if behavior_changed:
            ai_personality.set_llm_behavior(nation_data, self.country_id, behavior)
        if self.reset_values is not None and self.values == self.reset_values:
            nation_data.setdefault(self.country_id, {}).pop("personality", None)
            ai_personality.get(nation_data, self.country_id, world.scenario_settings)
        elif self.values != self.saved_values or not behavior_changed:
            ai_personality.set_authored(nation_data, self.country_id, self.values)
        else:
            ai_personality.get(nation_data, self.country_id, world.scenario_settings)
        self.map_screen.show_feedback("Saved personality for " + queries.get_country_display_name(
            self.country_id, nation_data))
        self.done = True

    def get_panel_title(self):
        return queries.get_country_display_name(self.country_id, self.map_screen.world.nation_data) + " Personality"

    def draw_content(self, surface):
        super().draw_content(surface)
        p = self.panel_rect
        small = fonts.get("small")
        label_color = c.UI_TEXT_DIM if self.behavior_field.disabled else c.UI_TEXT_BRIGHT
        label = small.render("LLM Behavior", True, label_color)
        surface.blit(label, (p.x + self.BEHAVIOR_X, p.y + self.BEHAVIOR_LABEL_TOP))
        note = ai_personality.describe(self.map_screen.world.nation_data, self.country_id,
                                       self.map_screen.world.scenario_settings)
        summary = small.render(f"Currently saved as: {note}", True, c.UI_TEXT_DIM)
        surface.blit(summary, (p.x + 30, p.bottom - 90))


class Personality_List_Screen(NationListOverlayScreen):
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_SPECIAL
    PANEL_STYLE = EDITOR_PANEL_STYLES["personality_list"]
    PANEL_TITLE = "AI Personalities"
    LIST_NOTE = "Unmarked nations use procedural traits and have no custom LLM guidance."
    EDIT_SCREEN = Personality_Edit_Screen

    def country_button(self, country_id, x, y):
        nation_data = self.map_screen.world.nation_data
        stored = nation_data.get(country_id, {}).get("personality") or {}
        authored = (stored.get("_source") in ai_personality.AUTHORED_SOURCES
                    or bool(ai_personality.llm_behavior(nation_data, country_id)))
        country_name = queries.get_country_display_name(country_id, nation_data)
        label = f"[AUTHORED] {country_name}" if authored else country_name
        return Button(x, y, "list_row", "green" if authored else "blue", label,
                      lambda cid=country_id: self.edit(cid))
