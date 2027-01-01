import pygame
from ui.navigation.screen import Screen
from ui.widgets.ui_elements import Button, Slider, make_back_button, make_info_button, make_toggle_button, on_off_color
import data.constants as c
from data import queries
from data.number_utils import count_label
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

# --- Section boxes: each group of settings sits in its own outlined box ---
PANEL_TOP = 85
PANEL_HEADER_Y = 95
PANEL_PADDING = 20  # between a box's border and the controls inside it
PANEL_BOTTOM_PADDING = 20  # below the last row's slot
PANEL_GAP = 30  # between the Scenario Rules and AI Settings boxes
PANEL_FILL = (255, 255, 255, 18)
PANEL_BORDER = (150, 150, 220)
PANEL_HEADER_COLOR = (230, 230, 255)

# --- Right column: AI settings ---
AI_PANEL_TOP = PANEL_TOP
AI_PANEL_BOTTOM = 410
AI_TOP_Y = 140
AI_BTN_X = 800
AI_INFO_X = AI_BTN_X - c.SIZES["scenario_setting_info"][0] - INFO_GAP
AI_PANEL_RECT = pygame.Rect(AI_INFO_X - PANEL_PADDING, AI_PANEL_TOP,
                            (AI_BTN_X + c.SIZES["scenario_setting_button"][0] + PANEL_PADDING) - (AI_INFO_X - PANEL_PADDING),
                            AI_PANEL_BOTTOM - AI_PANEL_TOP)

# --- Left side: general scenario rules, in two columns ---
# The first row lines up with the AI Settings box's first row.
LEFT_TOP_Y = AI_TOP_Y
RULE_COLUMN_GAP = 40
RULE_INFO_OFFSET = c.SIZES["scenario_setting_info"][0] + INFO_GAP  # info button sits this far left of its control
RULES_RIGHT = AI_PANEL_RECT.left - PANEL_GAP - PANEL_PADDING
# Setting x for each column; the rows fill the first column, then the second.
RULE_BTN_XS = (RULES_RIGHT - 2 * c.SIZES["scenario_setting_button"][0] - RULE_COLUMN_GAP - RULE_INFO_OFFSET,
               RULES_RIGHT - c.SIZES["scenario_setting_button"][0])
RULES_LEFT = RULE_BTN_XS[0] - RULE_INFO_OFFSET

SLIDER_WIDTH = 180
SLIDER_Y_OFFSET = 8

# --- Footer actions ---
RESET_ROW_Y = 615
STATS_EDITOR_ROW_Y = 675

# ==========================================
# TOGGLES
# ==========================================

# (settings key, default constant, label, tooltip). One entry per on/off
# scenario rule: adding a row here gives it a toggle, an info button and a
# reset entry. rule_rows places every rule row in the two columns.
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
    ("allow_guarantees", c.DEFAULT_ALLOW_GUARANTEES, "Allow Guarantees",
     "Lets countries guarantee the independence of other countries. When disabled, nobody can "
     "make a new guarantee, but guarantees that the scenario starts with still count."),
    ("allow_volunteers", c.DEFAULT_ALLOW_VOLUNTEERS, "Allow Volunteers",
     "Lets countries send volunteer divisions to fight in another country's war."),
    ("allow_military_attaches", c.DEFAULT_ALLOW_MILITARY_ATTACHES, "Allow Attachés",
     "Lets countries send a military attaché to a country at war, to see what it sees. When disabled, nobody "
     "can send a new attaché, but attachés that the scenario starts with stay."),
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

DAYS_PER_TURN_LABEL = "Days Per Turn"
DAYS_PER_TURN_TOOLTIP = "Sets how many in-game days pass with each turn you take."

TRUCE_LABEL = "Truce After Peace"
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
AI_PREDICTIVE_TOOLTIP = ("AI-controlled countries see the unit orders players gave this turn before "
                         "they choose their own moves, and use them to counter. They see an order when "
                         "the unit starts on, or moves onto, a tile they can see.")
AI_TURNS_TOOLTIP = ("Minimum number of turns from the start of the game the AI "
                    "will wait before it's allowed to declare war.")
AI_CHANCE_TOOLTIP = "Chance each turn that an AI meeting the conditions for war actually declares it."

AI_TOGGLE_ROWS = (
    ("comically_naive_ai", c.DEFAULT_COMICALLY_NAIVE_AI, "Comically Naive AI", AI_NAIVE_TOOLTIP),
    ("predictive_ai", c.DEFAULT_PREDICTIVE_AI, "Predictive AI", AI_PREDICTIVE_TOOLTIP),
)

SLIDER_SETTINGS = {
    "damage_at_zero_health": (c.DAMAGE_AT_ZERO_HEALTH, lambda v: f"Damage at 0% HP: {v * 100:.0f}%"),
    "defense_at_zero_health": (c.DEFENSE_AT_ZERO_HEALTH, lambda v: f"Defense at 0% HP: {v * 100:.0f}%"),
    "turns_to_wait_before_war": (c.TURNS_TO_WAIT_BEFORE_WAR, lambda v: f"Turns Before War: {int(v)}"),
    "ai_war_declaration_chance": (c.AI_WAR_DECLARATION_CHANCE, lambda v: f"War Chance: {v:.2f}"),
}


def _fog_mode(settings):
    if not queries.get_scenario_flag("fog_of_war", c.DEFAULT_FOG_OF_WAR, settings):
        return FOG_OFF
    name = settings.get("fog_of_war_strength", c.DEFAULT_FOG_OF_WAR_STRENGTH)
    if isinstance(name, str) and name != FOG_OFF and name in dict(FOG_STEPS):
        return name
    return c.DEFAULT_FOG_OF_WAR_STRENGTH


def saved_scenario_settings_text(settings):
    """Format a save's rules for the read-only Load Game dialog."""
    if settings is None:
        return "Scenario settings are unavailable for this save."

    def toggle_text(label, enabled):
        return f"{label}: {'ON' if enabled else 'OFF'}"

    def slider_text(key):
        default, label_for = SLIDER_SETTINGS[key]
        try:
            return label_for(float(settings.get(key, default)))
        except (TypeError, ValueError, OverflowError):
            return label_for(float(default))

    try:
        days = queries.get_days_per_turn(settings)
    except (TypeError, ValueError, OverflowError):
        days = c.DEFAULT_DAYS_PER_TURN
    lines = ["Scenario Rules", f"Fog of War: {_fog_mode(settings).title()}"]
    lines.extend(toggle_text(label, queries.get_scenario_flag(key, default, settings))
                 for key, default, label, _tooltip in TOGGLE_ROWS)
    lines.extend([
        f"{DAYS_PER_TURN_LABEL}: {days}",
        f"{TRUCE_LABEL}: {count_label(queries.get_truce_turns(settings), 'turn')}",
        slider_text("damage_at_zero_health"),
        slider_text("defense_at_zero_health"),
        toggle_text("Force Time-Appropriate Research", queries.get_scenario_flag(
            "force_time_appropriate_research", c.DEFAULT_FORCE_TIME_APPROPRIATE_RESEARCH, settings)),
        "", "AI Settings", toggle_text("AI", not queries.get_scenario_flag("ai_disabled", c.DEFAULT_AI_DISABLED, settings)),
    ])
    lines.extend(toggle_text(label, queries.get_scenario_flag(key, default, settings))
                 for key, default, label, _tooltip in AI_TOGGLE_ROWS)
    lines.extend([slider_text("turns_to_wait_before_war"), slider_text("ai_war_declaration_chance"), "", "Unit / Building Stats"])
    effective = queries.effective_scenario_settings(settings)
    for category, label in unit_stats_editor.UnitStatsEditorScreen.CATEGORIES:
        if queries.uses_map_defaults(settings, category):
            source = "Map defaults"
        elif any(effective.get(key) for key in queries.EDITOR_CATEGORY_SETTINGS[category]):
            source = "Custom overrides"
        else:
            source = "Library defaults"
        lines.append(f"{label}: {source}")
    return "\n".join(lines)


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
            "truce_turns", "ai_disabled", "comically_naive_ai", "predictive_ai", "turns_to_wait_before_war",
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

        # The rows fill the first column, then the second, split evenly.
        rows = self.rule_rows()
        per_column = (len(rows) + len(RULE_BTN_XS) - 1) // len(RULE_BTN_XS)
        rules_bottom = LEFT_TOP_Y + per_column * ROW_H + PANEL_BOTTOM_PADDING
        self.rules_panel_rect = pygame.Rect(RULES_LEFT - PANEL_PADDING, PANEL_TOP,
                                            RULES_RIGHT - RULES_LEFT + 2 * PANEL_PADDING, rules_bottom - PANEL_TOP)
        for index, (title, tooltip, build_control) in enumerate(rows):
            column, row = divmod(index, per_column)
            x, y = RULE_BTN_XS[column], LEFT_TOP_Y + row * ROW_H
            self.elements.append(self.make_info_button(x - RULE_INFO_OFFSET, y, title, tooltip))
            self.elements.append(build_control(x, y))

        self.elements.extend(self.build_ai_section())

        stats_editor_btn = Button("centered", STATS_EDITOR_ROW_Y, "scenario_setting_button", "purple",
                                  "Edit Unit / Building Stats", self.open_unit_stats_editor, font_preset="button_small")
        if (queries.scenario_has_unit_stat_customizations(self.settings)
                or queries.scenario_has_construction_customizations(self.settings)):
            stats_editor_btn.notification_text = "!"

        self.elements.extend([
            Button("centered", RESET_ROW_Y, "scenario_setting_button", "red", "Reset to Defaults",
                   self.reset_defaults, font_preset="button_small"),
            stats_editor_btn,
        ])

    def rule_rows(self):
        """Every scenario rule row in order, as (info title, tooltip, control builder at x, y)."""
        rows = [("Fog of War", FOG_TOOLTIP, self.build_fog_slider)]
        for key, default, label, tooltip in TOGGLE_ROWS:
            rows.append((label, tooltip, lambda x, y, k=key, d=default, text=label: make_toggle_button(
                x, y, "scenario_setting_button", text, queries.get_scenario_flag(k, d, self.settings),
                lambda: self.toggle(k, d), font_preset="button_small")))
        return rows + [
            (DAYS_PER_TURN_LABEL, DAYS_PER_TURN_TOOLTIP, self.build_days_per_turn_button),
            (TRUCE_LABEL, TRUCE_TOOLTIP, self.build_truce_slider),
            ("Wounded Damage Floor", DAMAGE_FLOOR_TOOLTIP, self.build_damage_floor_slider),
            ("Wounded Defense Floor", DEFENSE_FLOOR_TOOLTIP, self.build_defense_floor_slider),
        ]

    def build_days_per_turn_button(self, x, y):
        value = self.settings.get("days_per_turn", starting_defaults.get_starting_value("scenario_settings.json", "days_per_turn"))
        return Button(x, y, "scenario_setting_button", "blue", f"{DAYS_PER_TURN_LABEL}: {value}",
                      self.cycle_days_per_turn, font_preset="button_small")

    def build_fog_slider(self, x, y):
        """The Off/Lite/Normal/Extreme slider that sets fog_of_war and its strength."""
        steps = dict(FOG_STEPS)
        name = _fog_mode(self.settings)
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

        self.fog_slider = Slider(x, y + SLIDER_Y_OFFSET, SLIDER_WIDTH,
                                 label_for(name), steps[name], on_slide,
                                 visual_max=max_value, allowed_max=max_value)
        return self.fog_slider

    def build_ai_section(self):
        ai_disabled = queries.get_scenario_flag("ai_disabled", c.DEFAULT_AI_DISABLED, self.settings)
        elements = [
            self.make_info_button(AI_INFO_X, AI_TOP_Y, "AI", AI_TOGGLE_TOOLTIP),
            make_toggle_button(AI_BTN_X, AI_TOP_Y, "scenario_setting_button", "AI", not ai_disabled,
                               self.toggle_ai_disabled, font_preset="button_small"),
        ]
        for row, (key, default, label, tooltip) in enumerate(AI_TOGGLE_ROWS, start=1):
            y = AI_TOP_Y + row * ROW_H
            is_on = queries.get_scenario_flag(key, default, self.settings)
            button = make_toggle_button(AI_BTN_X, y, "scenario_setting_button", label, is_on,
                                        lambda k=key, d=default: self.toggle(k, d), font_preset="button_small")
            button.apply_state(enabled=not ai_disabled, color=on_off_color(is_on))
            elements.extend((self.make_info_button(AI_INFO_X, y, label, tooltip), button))

        turns_slider = self.build_ai_slider("turns_slider", AI_TOP_Y + 3 * ROW_H, "turns_to_wait_before_war", MAX_TURNS_BEFORE_WAR, int)
        chance_slider = self.build_ai_slider("chance_slider", AI_TOP_Y + 4 * ROW_H, "ai_war_declaration_chance", 1.0, float)
        # The other AI rules do nothing while the AI is off; their saved values are kept.
        if ai_disabled:
            for slider in (turns_slider, chance_slider):
                slider.disabled = True
                slider.show_value_when_disabled = True

        return elements + [
            self.make_info_button(AI_INFO_X, AI_TOP_Y + 3 * ROW_H, "Turns Before War", AI_TURNS_TOOLTIP),
            turns_slider,
            self.make_info_button(AI_INFO_X, AI_TOP_Y + 4 * ROW_H, "War Chance", AI_CHANCE_TOOLTIP),
            chance_slider,
        ]

    def build_value_slider(self, x, y, attr, key, max_value, cast):
        """A slider bound straight to a numeric scenario setting.

        Shared by the AI sliders and any other numeric rule (e.g. the wounded
        damage floor) so they save and relabel themselves the same way.
        """
        default, label_for = SLIDER_SETTINGS[key]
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

    def build_ai_slider(self, attr, y, key, max_value, cast):
        return self.build_value_slider(AI_BTN_X, y, attr, key, max_value, cast)

    def build_damage_floor_slider(self, x, y):
        return self.build_value_slider(
            x, y, "damage_floor_slider", "damage_at_zero_health",
            1.0, float)

    def build_defense_floor_slider(self, x, y):
        return self.build_value_slider(
            x, y, "defense_floor_slider", "defense_at_zero_health",
            1.0, float)

    def build_truce_slider(self, x, y):
        value = queries.get_truce_turns(self.settings)

        def on_slide(val):
            self.settings["truce_turns"] = max(
                c.MIN_TRUCE_TURNS,
                min(c.MAX_TRUCE_TURNS, int(round(val))))
            self.truce_slider.text = f"{TRUCE_LABEL}: {count_label(self.settings['truce_turns'], 'turn')}"
            self._save_settings()

        self.truce_slider = Slider(
            x, y + SLIDER_Y_OFFSET, SLIDER_WIDTH,
            f"{TRUCE_LABEL}: {count_label(value, 'turn')}", value, on_slide,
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
        self.draw_section_panel(surface, self.rules_panel_rect, "Scenario Rules")
        self.draw_section_panel(surface, AI_PANEL_RECT, "AI Settings")

    @staticmethod
    def draw_section_panel(surface, rect, title):
        """An outlined box with its header, so each group of settings reads as its own section."""
        panel = pygame.Surface(rect.size, pygame.SRCALPHA)
        panel.fill(PANEL_FILL)
        surface.blit(panel, rect.topleft)
        pygame.draw.rect(surface, PANEL_BORDER, rect, 2, border_radius=6)
        header = fonts.get("heading2").render(title, True, PANEL_HEADER_COLOR)
        surface.blit(header, header.get_rect(midtop=(rect.centerx, PANEL_HEADER_Y)))
