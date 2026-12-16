import pygame
from ui.navigation.screen import Screen
from ui.widgets.ui_elements import Button, Slider, make_back_button, make_info_button, make_toggle_button
import data.constants as c
from data import queries
from data.io import starting_defaults
from ui import dialogs
from ui.rendering.font_manager import fonts
from screens.editors import unit_stats_editor


# ==========================================
# LAYOUT
# ==========================================
# General scenario rules use the left column. AI rules use the right panel.
# The footer opens the Unit / Building Stats editor.


ROW_H = 50
INFO_GAP = 10  # gap between an info button's right edge and its setting button's left edge
# Half the leftover height between a "scenario_setting_button" (36px) and the
# smaller "scenario_setting_info" square (32px), so the two line up on center.
INFO_Y_NUDGE = (c.SIZES["scenario_setting_button"][1] - c.SIZES["scenario_setting_info"][1]) // 2

# --- Left column: general scenario rules ---
# High enough that the Fog of War slider's label clears it.
LEFT_HEADER_Y = 62
LEFT_TOP_Y = 110
LEFT_BTN_X = 330
LEFT_INFO_X = LEFT_BTN_X - c.SIZES["scenario_setting_info"][0] - INFO_GAP
# Fog of War is the first row; the on/off rules follow it.
FOG_ROW_Y = LEFT_TOP_Y
TOGGLE_TOP_Y = LEFT_TOP_Y + ROW_H

# --- Right column: AI settings, boxed off to keep it visually distinct ---
AI_PANEL_TOP = 85
AI_PANEL_BOTTOM = 360
AI_HEADER_Y = 95
AI_TOP_Y = 140
AI_BTN_X = 800
AI_INFO_X = AI_BTN_X - c.SIZES["scenario_setting_info"][0] - INFO_GAP
AI_PANEL_RECT = pygame.Rect(AI_INFO_X - 20, AI_PANEL_TOP,
                            (AI_BTN_X + c.SIZES["scenario_setting_button"][0] + 20) - (AI_INFO_X - 20),
                            AI_PANEL_BOTTOM - AI_PANEL_TOP)

SLIDER_WIDTH = 180
SLIDER_Y_OFFSET = 8

# --- Footer actions ---
DAYS_PER_TURN_ROW_Y = LEFT_TOP_Y + 8 * ROW_H
TRUCE_ROW_Y = LEFT_TOP_Y + 9 * ROW_H
DAMAGE_FLOOR_ROW_Y = LEFT_TOP_Y + 10 * ROW_H
DEFENSE_FLOOR_ROW_Y = LEFT_TOP_Y + 11 * ROW_H
RESET_ROW_Y = 615
STATS_EDITOR_ROW_Y = 675

# ==========================================
# TOGGLES
# ==========================================

# (settings key, default constant, label, tooltip). One entry per on/off
# scenario rule: adding a row here gives it a button, a toggle, an info
# button and a reset entry, in that order down the left column.
TOGGLE_ROWS = [
    ("casus_belli_required", c.DEFAULT_CASUS_BELLI, "Casus Belli Required",
     "Requires a valid justification (casus belli) before a country can declare war on another."),
    ("free_repairs", c.DEFAULT_FREE_REPAIRS, "Free Repairs",
     "When enabled, repairing a damaged unit costs nothing. When disabled, repair "
     "costs materials, manpower, and fuel proportional to missing health."),
    ("surprise_attack", c.DEFAULT_SURPRISE_ATTACK, "Surprise Attack",
     "Lets armies attack on the same turn as a war declaration instead of making them wait until the other size receives it, catching the enemy by surprise."),
    ("disable_factions", c.DEFAULT_DISABLE_FACTIONS, "Disable Factions",
     "Disables the faction system for every country."),
    ("battle_royale", c.DEFAULT_BATTLE_ROYALE, "Battle Royale",
     "Starts every country at war with every other country from turn one."),
    ("bounce_tiebreaker", c.DEFAULT_BOUNCE_TIEBREAKER, "Bounce Tiebreaker",
     "When equally-matched attackers contest a province, this makes the move bounce "
     "instead of letting chance decide who takes it."),
    ("disable_cores", c.DEFAULT_DISABLE_CORES, "Disable Cores",
     "Ignores cores as a game mechanic: every country is treated as fully cored on all its "
     "territory, so there are no non-core penalties and nothing to manually core or remove "
     "(the AI won't try to core or remove cores either). Cores still exist behind the scenes "
     "for things like releasing puppets."),
]

DAYS_PER_TURN_TOOLTIP = "Sets how many in-game days pass with each turn you take."

TRUCE_TOOLTIP = (
    "Sets how many turns a non-aggression truce lasts after a peace deal is "
    "signed. Set it to 0 to allow war declarations immediately.")

DAMAGE_FLOOR_TOOLTIP = (
    "How much damage a unit still deals at 0% health, as a share of its full "
    "attack, in melee combat and bombardment alike. A wounded unit's damage "
    "scales down linearly between this floor and 100% as its health drops. "
    "0% means a dying unit deals no damage at all; 100% means health has no "
    "effect on damage.")

DEFENSE_FLOOR_TOOLTIP = (
    "How much defense a unit still offers at 0% health, as a share of its "
    "full defense. A wounded unit's defense scales down linearly between "
    "this floor and 100% as its health drops. 0% means a dying unit blocks "
    "no damage at all; 100% means health has no effect on defense.")

FOG_TOOLTIP = ("Hides territory and units you can't currently see. Off turns it off; "
               "Lite, Normal, and Extreme set how strong the effect is.")

# Fog of War slider stops, as (name, slider position). "off" clears fog_of_war;
# the others turn it on and are saved as fog_of_war_strength.
FOG_OFF = "off"
FOG_STEPS = [(FOG_OFF, 0.0), ("lite", 1.0), ("normal", 2.0), ("extreme", 3.0)]

# Highest number of turns the "wait before war" AI slider can reach.
MAX_TURNS_BEFORE_WAR = 100.0

AI_TOGGLE_TOOLTIP = ("Turns AI-controlled countries on or off. With AI off, "
                     "other countries take no actions on their turns.")
AI_NAIVE_TOOLTIP = ("AI-controlled countries accept every trade and peace deal offered to them, "
                    "whatever its terms, even from countries they are at war with.")
AI_TURNS_TOOLTIP = ("Minimum number of turns from the start of the game the AI "
                    "will wait before it's allowed to declare war.")
AI_CHANCE_TOOLTIP = "Chance each turn that an AI meeting the conditions for war actually declares it."


class Scenario_Settings(Screen):
    _session_bound = False
    _session_on_close = None

    back_state = "NEW_GAME" # Track which screen to return to
    title = "Scenario Settings"
    title_y = 30

    def __init__(self):
        super().__init__()
        self.bg_color = (80, 20, 60)
        # Load persistent settings instead of creating defaults
        self.settings = queries.get_scenario_settings()
        if not self.settings:
            self.settings = self.default_settings()
        self.refresh_ui()

    # A real-time lobby owns an in-memory settings dictionary.  Reusing this
    # screen must not overwrite the player's global scenario_settings.json.
    pending_session_settings = None
    pending_session_back_state = None
    pending_session_on_close = None

    @classmethod
    def configure_realtime_session(cls, settings, back_state, on_close=None):
        cls.pending_session_settings = settings
        cls.pending_session_back_state = back_state
        cls.pending_session_on_close = on_close

    def _adopt_pending_session(self):
        if self.__class__.pending_session_settings is None:
            return
        self.settings = self.__class__.pending_session_settings
        self.back_state = self.__class__.pending_session_back_state or "NEW_GAME"
        self._session_bound = True
        self._session_on_close = self.__class__.pending_session_on_close
        self.__class__.pending_session_settings = None
        self.__class__.pending_session_back_state = None
        self.__class__.pending_session_on_close = None
        self.refresh_ui()

    def _save_settings(self):
        if not self._session_bound:
            queries.save_scenario_settings(self.settings)

    def default_settings(self):
        """Return starting values for this screen. Keep separate editor settings."""
        keys = [key for key, _default, _label, _tip in TOGGLE_ROWS] + [
            "fog_of_war", "fog_of_war_strength", "days_per_turn",
            "truce_turns", "ai_disabled", "comically_naive_ai", "turns_to_wait_before_war",
            "ai_war_declaration_chance", "damage_at_zero_health",
            "defense_at_zero_health", "force_time_appropriate_research",
        ]
        starting = queries.get_default_scenario_settings()
        return {key: starting[key] for key in keys}

    def make_info_button(self, x, y, tooltip_title, tooltip_text):
        return make_info_button(x, y,
                                lambda: dialogs.show_info(tooltip_title, tooltip_text),
                                y_offset=INFO_Y_NUDGE)

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen)]

        self.elements.append(self.make_info_button(LEFT_INFO_X, FOG_ROW_Y, "Fog of War", FOG_TOOLTIP))
        self.elements.append(self.build_fog_slider())

        for i, (key, default, label, tooltip) in enumerate(TOGGLE_ROWS):
            y = TOGGLE_TOP_Y + i * ROW_H
            is_on = queries.get_scenario_flag(key, default, self.settings)
            self.elements.append(self.make_info_button(LEFT_INFO_X, y, label, tooltip))
            self.elements.append(
                make_toggle_button(LEFT_BTN_X, y, "scenario_setting_button", label, is_on,
                                   lambda k=key, d=default: self.toggle(k, d), font_preset="button_small")
            )

        dpt_val = self.settings.get("days_per_turn", starting_defaults.get_starting_value("scenario_settings.json", "days_per_turn"))
        self.elements.append(self.make_info_button(LEFT_INFO_X, DAYS_PER_TURN_ROW_Y, "Days Per Turn", DAYS_PER_TURN_TOOLTIP))
        self.elements.append(
            Button(LEFT_BTN_X, DAYS_PER_TURN_ROW_Y, "scenario_setting_button", "blue",
                   f"Days Per Turn: {dpt_val}", self.cycle_days_per_turn, font_preset="button_small")
        )

        self.elements.append(self.make_info_button(LEFT_INFO_X, TRUCE_ROW_Y,
                                                   "Truce After Peace", TRUCE_TOOLTIP))
        self.elements.append(self.build_truce_slider())

        self.elements.append(self.make_info_button(LEFT_INFO_X, DAMAGE_FLOOR_ROW_Y, "Wounded Damage Floor", DAMAGE_FLOOR_TOOLTIP))
        self.elements.append(self.build_damage_floor_slider())

        self.elements.append(self.make_info_button(LEFT_INFO_X, DEFENSE_FLOOR_ROW_Y, "Wounded Defense Floor", DEFENSE_FLOOR_TOOLTIP))
        self.elements.append(self.build_defense_floor_slider())

        self.elements.extend(self.build_ai_section())

        stats_editor_btn = Button("centered", STATS_EDITOR_ROW_Y, "scenario_setting_button", "purple",
                                  "Edit Unit / Building Stats", self.open_unit_stats_editor, font_preset="button_small")
        if (queries.scenario_has_unit_stat_customizations(self.settings)
                or queries.scenario_has_construction_customizations(self.settings)):
            stats_editor_btn.notification_text = "!"

        self.elements.extend([
            Button("centered", RESET_ROW_Y, "scenario_setting_button", "grey", "Reset to Defaults",
                   self.reset_defaults, font_preset="button_small"),
            stats_editor_btn,
        ])

    def build_fog_slider(self):
        """The Off/Lite/Normal/Extreme slider that sets fog_of_war and its strength."""
        steps = dict(FOG_STEPS)
        if queries.get_scenario_flag("fog_of_war", c.DEFAULT_FOG_OF_WAR, self.settings):
            name = self.settings.get("fog_of_war_strength", c.DEFAULT_FOG_OF_WAR_STRENGTH)
            if name not in steps or name == FOG_OFF:
                name = c.DEFAULT_FOG_OF_WAR_STRENGTH
        else:
            name = FOG_OFF
        max_value = FOG_STEPS[-1][1]

        def label_for(step):
            return f"Fog of War: {step.title()}"

        def on_slide(val):
            # Snap to whichever stop the handle landed nearest
            step = min(FOG_STEPS, key=lambda item: abs(item[1] - val))[0]
            self.settings["fog_of_war"] = step != FOG_OFF
            if step != FOG_OFF:
                self.settings["fog_of_war_strength"] = step
            self.fog_slider.text = label_for(step)
            self._save_settings()

        self.fog_slider = Slider(LEFT_BTN_X, FOG_ROW_Y + SLIDER_Y_OFFSET, SLIDER_WIDTH,
                                 label_for(name), steps[name], on_slide,
                                 visual_max=max_value, allowed_max=max_value)
        return self.fog_slider

    def build_ai_section(self):
        ai_disabled = queries.get_scenario_flag("ai_disabled", c.DEFAULT_AI_DISABLED, self.settings)
        naive = queries.get_scenario_flag("comically_naive_ai", c.DEFAULT_COMICALLY_NAIVE_AI, self.settings)

        elements = [
            self.make_info_button(AI_INFO_X, AI_TOP_Y, "AI", AI_TOGGLE_TOOLTIP),
            make_toggle_button(AI_BTN_X, AI_TOP_Y, "scenario_setting_button", "AI", not ai_disabled,
                               self.toggle_ai_disabled, font_preset="button_small"),
            self.make_info_button(AI_INFO_X, AI_TOP_Y + ROW_H, "Comically Naive AI", AI_NAIVE_TOOLTIP),
            make_toggle_button(AI_BTN_X, AI_TOP_Y + ROW_H, "scenario_setting_button", "Comically Naive AI", naive,
                               lambda: self.toggle("comically_naive_ai", c.DEFAULT_COMICALLY_NAIVE_AI),
                               font_preset="button_small"),
            self.make_info_button(AI_INFO_X, AI_TOP_Y + 2 * ROW_H, "Turns Before War", AI_TURNS_TOOLTIP),
            self.build_ai_slider("turns_slider", AI_TOP_Y + 2 * ROW_H, "turns_to_wait_before_war",
                                 c.TURNS_TO_WAIT_BEFORE_WAR, MAX_TURNS_BEFORE_WAR,
                                 lambda v: f"Turns Before War: {int(v)}", int),
            self.make_info_button(AI_INFO_X, AI_TOP_Y + 3 * ROW_H, "War Chance", AI_CHANCE_TOOLTIP),
            self.build_ai_slider("chance_slider", AI_TOP_Y + 3 * ROW_H, "ai_war_declaration_chance",
                                 c.AI_WAR_DECLARATION_CHANCE, 1.0,
                                 lambda v: f"War Chance: {v:.2f}", float),
        ]
        return elements

    def build_value_slider(self, x, y, attr, key, default, max_value, label_for, cast):
        """A slider bound straight to a numeric scenario setting.

        Shared by the AI sliders and any other numeric rule (e.g. the wounded
        damage floor) so they save and relabel themselves the same way.
        """
        value = float(self.settings.get(key, default))

        def on_slide(val):
            self.settings[key] = cast(val)
            getattr(self, attr).text = label_for(val)
            self._save_settings()

        slider = Slider(x, y + SLIDER_Y_OFFSET, SLIDER_WIDTH,
                        label_for(value), value, on_slide,
                        visual_max=max_value, allowed_max=max_value)
        setattr(self, attr, slider)
        return slider

    def build_ai_slider(self, attr, y, key, default, max_value, label_for, cast):
        return self.build_value_slider(AI_BTN_X, y, attr, key, default, max_value, label_for, cast)

    def build_damage_floor_slider(self):
        return self.build_value_slider(
            LEFT_BTN_X, DAMAGE_FLOOR_ROW_Y, "damage_floor_slider", "damage_at_zero_health",
            c.DAMAGE_AT_ZERO_HEALTH, 1.0,
            lambda v: f"Damage at 0% HP: {v * 100:.0f}%", float)

    def build_defense_floor_slider(self):
        return self.build_value_slider(
            LEFT_BTN_X, DEFENSE_FLOOR_ROW_Y, "defense_floor_slider", "defense_at_zero_health",
            c.DEFENSE_AT_ZERO_HEALTH, 1.0,
            lambda v: f"Defense at 0% HP: {v * 100:.0f}%", float)

    def build_truce_slider(self):
        value = queries.get_truce_turns(self.settings)

        def on_slide(val):
            self.settings["truce_turns"] = max(
                c.MIN_TRUCE_TURNS,
                min(c.MAX_TRUCE_TURNS, int(round(val))))
            self.truce_slider.text = f"Truce After Peace: {self.settings['truce_turns']} turns"
            self._save_settings()

        self.truce_slider = Slider(
            LEFT_BTN_X, TRUCE_ROW_Y + SLIDER_Y_OFFSET, SLIDER_WIDTH,
            f"Truce After Peace: {value} turns", value, on_slide,
            visual_max=c.MAX_TRUCE_TURNS, allowed_max=c.MAX_TRUCE_TURNS)
        return self.truce_slider

    def toggle(self, key, default):
        if self._session_bound:
            self.settings[key] = not queries.get_scenario_flag(key, default, self.settings)
        else:
            queries.toggle_scenario_flag(self.settings, key, default)
        self.refresh_ui()

    def toggle_ai_disabled(self):
        self.toggle("ai_disabled", c.DEFAULT_AI_DISABLED)

    def open_unit_stats_editor(self):
        # Refresh the badge from the shared settings after the modal closes;
        # unsaved edits stay inside the editor draft.
        unit_stats_editor.open_unit_stats_editor(on_done=lambda screen: self.refresh_ui(), settings=self.settings,
                               persist=not self._session_bound)

    def cycle_days_per_turn(self):
        options = c.DAYS_PER_TURN_OPTIONS
        current = self.settings.get("days_per_turn", starting_defaults.get_starting_value("scenario_settings.json", "days_per_turn"))
        next_idx = (options.index(current) + 1) % len(options) if current in options else 0
        self.settings["days_per_turn"] = options[next_idx]
        self._save_settings()
        self.refresh_ui()

    def reset_defaults(self):
        self.settings.update(self.default_settings())
        self._save_settings()
        self.refresh_ui()

    def exit_screen(self):
        was_session_bound = self._session_bound
        on_close = self._session_on_close
        if was_session_bound and on_close:
            on_close(self.settings)
        super().exit_screen()
        if was_session_bound:
            # The controller reuses this screen for ordinary New Game later.
            self._session_bound = False
            self._session_on_close = None
            self.settings = queries.get_scenario_settings() or self.default_settings()

    def update(self):
        self._adopt_pending_session()
        super().update()

    def additional_draw(self, surface):

        left_center_x = LEFT_INFO_X + (LEFT_BTN_X + c.SIZES["scenario_setting_button"][0] - LEFT_INFO_X) // 2
        header_font = fonts.get("heading2")
        left_header = header_font.render("Scenario Rules", True, (230, 230, 230))
        surface.blit(left_header, left_header.get_rect(midtop=(left_center_x, LEFT_HEADER_Y)))

        # Boxed panel keeps the AI settings reading as their own distinct section.
        panel = pygame.Surface(AI_PANEL_RECT.size, pygame.SRCALPHA)
        panel.fill((255, 255, 255, 18))
        surface.blit(panel, AI_PANEL_RECT.topleft)
        pygame.draw.rect(surface, (150, 150, 220), AI_PANEL_RECT, 2, border_radius=6)

        ai_header = header_font.render("AI Settings", True, (230, 230, 255))
        surface.blit(ai_header, ai_header.get_rect(midtop=(AI_PANEL_RECT.centerx, AI_HEADER_Y)))
