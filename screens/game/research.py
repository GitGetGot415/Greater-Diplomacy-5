import math

import pygame
from ui.navigation.screen import Screen, ScreenLayer
import data.constants as c
from ui.widgets import ui_elements
from ui.widgets.ui_elements import (Button, draw_resource_string, draw_combat_stats, draw_bombardment_stats,
                                    make_choice_button)
from ui.rendering.font_manager import fonts
from ui.rendering import symbol_loader
from data import queries, research_display
from ui.bars import ui_bars
from ui.background_styles import RESEARCH_PANEL_STYLES
from map_logic import politics
from ui.widgets.text_utils import wrap_text
from ui.dialogs.list_select_screen import ListSelectScreen
from ui.navigation.modal_screen import ModalScreen
from ui.navigation.screen_runner import _run_pygame_sub_screen
from ui import dialogs
from map_logic.system32.research_processor import select_research
from data.number_utils import count_label

ICON_WARNING = "Warning"
MAX_RESEARCH_TURN_SIMULATION = 5000


# ==========================================
# LAYOUT
# ==========================================

LARGE_ICON_BUILDING_GROUPS = ["industry", "recruitment"]
EXIT_BTN_POS = (20, 10)
CATEGORY_BTN_START_X = 180
CATEGORY_BTN_GAP = 5
CATEGORY_BTN_RIGHT_MARGIN = 20
CATEGORY_BTN_Y = 10

HEADER_HEIGHT = 70
HEADER_TITLE_Y = 75
HEADER_OUTPUT_Y = 85
HEADER_OUTPUT_MARGIN_X = 30
AIR_RULES_BTN_GAP = 10
RESEARCH_BREAKDOWN_PADDING = 8
RESEARCH_BREAKDOWN_GAP = 14
RESEARCH_BREAKDOWN_LABELS = {
    "base": "Base research",
    "politics": "Political system",
    "policies": "Domestic policies",
    "funding": "Research funding",
}

TIMELINE_AXIS_Y = 180
TIMELINE_TICK_HALF = 10
TIMELINE_YEAR_LABEL_OFFSET_Y = -40
TIMELINE_YEAR_PADDING = 5     # Extra years drawn either side of the viewport
RESEARCH_LAYOUT = research_display.get_config()["layout"]
NODE_ROW_HALF_HEIGHT = RESEARCH_LAYOUT["row_center_offset"]

# Horizontal scrollbar spanning the full width along the very bottom of the
# screen, letting the whole START_YEAR..END_YEAR timeline be dragged at once.
HSCROLLBAR_HEIGHT = 16
HSCROLLBAR_MARGIN_X = 20
HSCROLLBAR_MARGIN_BOTTOM = 8

# Active research slots box, bottom-left over the timeline. Sits above the
# scrollbar's footprint (height + bottom margin) plus a small gap, so its
# whole box is shifted up rather than merely clipped at the bottom.
HUD_SLOT_STEP_Y = 25
HUD_BASE_HEIGHT = 80
HUD_X = 20
HUD_WIDTH = 400
HUD_BOTTOM_PAD = 20
HUD_SCROLLBAR_CLEARANCE = HSCROLLBAR_HEIGHT + HSCROLLBAR_MARGIN_BOTTOM + 10
HUD_TITLE_X = 30
HUD_TITLE_OFFSET_Y = 10
HUD_SLOT_TEXT_X = 40
HUD_FIRST_SLOT_OFFSET_Y = 40
EDITOR_HELP_LINES = ("EDIT STARTING RESEARCH:", "Click a tech to add it and its prerequisites.",
                     "Click researched tech to remove it and dependents.", "Changes apply immediately to this country.",
                     "Default level: purple = missing, pink = researched.")
SPECTATOR_HELP_LINES = ("EDIT COUNTRY RESEARCH:",) + EDITOR_HELP_LINES[1:3] + (
    "Exit opens Save, Don't save, or Go back.",)

# Tech detail modal
MODAL_WIDTH = 800
MODAL_HEIGHT = 500
MODAL_ALPHA = 180
MODAL_TITLE_Y = 30
MODAL_ICON_X = 30
MODAL_ICON_Y = 100
MODAL_ICON_BOX = RESEARCH_LAYOUT["modal_icon_box"]
MODAL_TEXT_X = 200          # Left edge of every text column in the modal
MODAL_COST_Y = 100
MODAL_WARNING_Y = 130
MODAL_FUNDING_Y = MODAL_WARNING_Y + 20
MODAL_BODY_START_Y = 170
MODAL_LINE_STEP_Y = 30
MODAL_SUBHEAD_STEP_Y = 25
MODAL_ENTITY_PADDING_Y = 10
MODAL_COMPACT_LINE_STEP_Y = 20
MODAL_COMPACT_ENTITY_PADDING_Y = 5
MODAL_TEXT_RIGHT_MARGIN = 20
MODAL_TRAIT_LINE_GAP = 2
MODAL_BTN_Y_OFFSET = 430
MODAL_ACTION_BTN_X = 50
MODAL_CANCEL_BTN_X = 650

# Completed-tech text list
COMPLETED_START_Y = 150
COMPLETED_COLUMN_WIDTH = 320
COMPLETED_START_X = 10
COMPLETED_HEADER_STEP_Y = 40
COMPLETED_ROW_STEP_Y = 28
COMPLETED_INDENT_X = 10
COMPLETED_RIGHT_MARGIN = 10

# Scroll feel
SCROLL_WHEEL_STEP = 70
SCROLL_LERP = 0.15

# --- Node row heights (visual layout, deliberately hand-tuned) ---

# Tech families whose display name is "<Class> Type <year>" rather than a
# roman numeral tier, keyed off the year list in the tech tree.
YEAR_TIER_TECHS = {
    "infantry_type": "Infantry Type",
}

# Tech keys whose display name is fixed and unrelated to their level.
FIXED_TECH_NAMES = {
    "civilian_car": "Civilian Car",
    "bergius_process": "Bergius Process",
    "basic_factory": "Basic Factory",
    "basic_recruitment": "Basic Recruitment Center",
    "trucks": "Trucks",
    "armored_personnel_carriers": "Armored Personnel Carriers",
    "infantry_fighting_vehicle": "Infantry Fighting Vehicle",
    "electromagnetic_launcher": "Electromagnetic Launcher",
}

# Tech nodes whose icon isn't just its own display name (see draw_tech_nodes).
# Trucks/APCs unlock a *capability* rather than a directly-buildable unit of the
# same name, so they borrow the closest existing unit icon.
TECH_ICON_OVERRIDES = {
    "resource_refining": "Iron",
    "trucks": "Truck",
    "armored_personnel_carriers": "Mechanized Infantry",
}

# Tech keys displayed as "<Name> Lvl <n>" instead of a roman numeral.
LEVEL_SUFFIX_TECHS = {
    "recruitment_buildings": "Recruitment Building",
    "general_recruitment": "General Recruitment",
    "resource_refining": "Resource Refining",
    "factory": "Factory",
    "fuel_refining": "Fuel Refining",
}

DEFAULT_TECH_COST = 300

STATUS_COLORS = {"COMPLETED": "green", "RESEARCHING": "orange", "AVAILABLE": "blue", "LOCKED": "grey"}


class ResearchCountrySelectScreen(ListSelectScreen):
    """Choose a spectator research mode before choosing a country."""
    MODE_ROW_HEIGHT = 50
    MODE_BUTTON_SIZE = (140, 36)
    MODE_BUTTON_GAP = 10
    PANEL_SIZE = (ListSelectScreen.PANEL_SIZE[0], ListSelectScreen.PANEL_SIZE[1] + MODE_ROW_HEIGHT)
    SEARCH_BOX_Y = ListSelectScreen.SEARCH_BOX_Y + MODE_ROW_HEIGHT
    ROW_TOP = ListSelectScreen.ROW_TOP + MODE_ROW_HEIGHT

    def __init__(self, map_screen):
        self.mode = "VIEW"
        items = queries.country_picker_items(queries.get_living_nations(map_screen.world.map_data),
                                             map_screen.world.nation_data, sort_by_name=True)
        super().__init__(map_screen, "Select Country's Research", "Select Country to View or Edit Research:",
                         items, self.open_country)

    def edit_allowed(self):
        return bool(self.items and self.map_screen.session.player_country == "Spectator"
                    and queries.can_edit_country_research(self.map_screen, self.items[0][1]))

    def set_mode(self, mode):
        if mode not in ("VIEW", "EDIT") or (mode == "EDIT" and not self.edit_allowed()):
            return
        self.mode = mode
        self.refresh_ui()

    def refresh_ui(self):
        super().refresh_ui()
        width, height = self.MODE_BUTTON_SIZE
        start_x = self.panel_rect.centerx - (2 * width + self.MODE_BUTTON_GAP) // 2
        for index, (mode, label) in enumerate((("VIEW", "View"), ("EDIT", "Edit"))):
            button = Button(start_x + index * (width + self.MODE_BUTTON_GAP),
                            self.panel_rect.y + ListSelectScreen.SEARCH_BOX_Y,
                            (width, height), "blue", label, lambda value=mode: self.set_mode(value))
            button.apply_state(enabled=mode == "VIEW" or self.edit_allowed(), color="blue")
            button.is_selected = self.mode == mode
            self.elements.append(button)

    def select(self, item):
        # Recheck permissions if the spectator switch or game mode changed while open.
        if self.mode == "EDIT" and not self.edit_allowed():
            self.mode = "VIEW"
            self.refresh_ui()
            return
        super().select(item)

    def open_country(self, country_id):
        self.map_screen.viewing_research_country = country_id
        self.map_screen.viewing_research_mode = self.mode
        self.map_screen.next_state, self.map_screen.done = "RESEARCH", True


class ResearchDetailsScreen(ModalScreen):
    """One technology's cost, unlocks, statistics, and research action.

    Everything it shows is prepared when it opens, so drawing runs no rules.
    """
    PANEL_SIZE = (MODAL_WIDTH, MODAL_HEIGHT)
    OVERLAY_ALPHA = MODAL_ALPHA
    PANEL_STYLE = RESEARCH_PANEL_STYLES["details"]
    PANEL_BORDER = (200, 200, 200)
    PANEL_BORDER_WIDTH = 2
    TITLE_PRESET = "heading1"
    TITLE_Y_OFFSET = MODAL_TITLE_Y

    def __init__(self, research, node):
        super().__init__(research, node["display_name"])
        self.research = research
        self.node = node
        self.unit_library = research.unit_library
        self.building_library = research.building_library
        self._cache_icon()
        self._cache_forecast()
        self._cache_unlocks()
        self.refresh_ui()

    def _cache_icon(self):
        self.big_icon = None
        icon = self.node["icon"]
        if icon:
            width, height = icon.get_size()
            scale_factor = min(MODAL_ICON_BOX / width, MODAL_ICON_BOX / height)
            self.big_icon = pygame.transform.scale(icon, (width * scale_factor, height * scale_factor))

    def _cache_forecast(self):
        """Prepares the cost line and any warning about how long research will take."""
        map_screen = self.research.map_screen
        cost = self.node["cost"]
        subject = self.research.subject
        tech_key, level = self.node["tech_key"], self.node["level"]
        days_per_turn = queries.get_days_per_turn(map_screen.world.scenario_settings)
        base_points = queries.get_base_research_points(map_screen.world.nation_data, subject, days_per_turn)
        faction_bonus = queries.get_faction_research_bonus(subject, tech_key, level, map_screen.world.nation_data)
        pts_per_turn = queries.get_project_research_rate(base_points, map_screen.world.nation_data, subject, tech_key, level)

        self.funding_surface = None
        if self.node["status"] == "RESEARCHING" and not self.research.editing_research_levels:
            awards = queries.get_projected_research_funding_awards(map_screen, subject)
            bonus = awards.get(tech_key, 0)
            if bonus:
                self.funding_surface = fonts.get("normal").render(
                    f"Next turn research funding +{bonus:,.2f} pts", True, c.COLOR_GOLD_HIGHLIGHT)

        # --- AHEAD OF TIME SIMULATION ---
        target_year = self.node.get("target_year", 1900)
        actual_turns = on_time_turns = 0
        sim_year = queries.get_research_year(map_screen.world.nation_data, subject,
                                             queries.get_exact_year(map_screen.world.time_manager))
        pts_accumulated = on_time_pts = 0
        year_inc = days_per_turn / 360.0

        # Simulate the research progress turn-by-turn using the central math query.
        # A project finishes in the first turn its points reach the cost, so both
        # counts are whole turns. The on-time count uses the same sums without the
        # penalty, which keeps an on-time project's two counts identical.
        while pts_per_turn > 0 and pts_accumulated < cost and actual_turns < MAX_RESEARCH_TURN_SIMULATION:
            mult = queries.get_research_multiplier(sim_year, target_year)
            pts_accumulated += (pts_per_turn * mult)
            sim_year += year_inc
            actual_turns += 1
            if on_time_pts < cost:
                on_time_pts += pts_per_turn
                on_time_turns += 1

        # This estimate covers normal research. The next turn's funding is
        # shown separately because income and the queue can change each turn.
        time_txt = count_label(max(1, on_time_turns), "turn") if pts_per_turn > 0 else "normal research halted"
        sharing_text = (f"; faction sharing +{int(faction_bonus * 100)}%"
                        if faction_bonus else "")
        self.cost_surface = fonts.get("heading2").render(
            f"Research Cost: {queries.format_number(cost)} pts ({time_txt}{sharing_text})",
            True, c.COLOR_GOLD_HIGHLIGHT)

        warning = None
        if pts_per_turn <= 0:
            warning = "Normal research is halted at full Authoritarian."
        elif pts_accumulated < cost:
            warning = f"Estimated Actual Time: >{MAX_RESEARCH_TURN_SIMULATION} turns"
        elif actual_turns > on_time_turns:
            warning = f"Ahead of Time Penalty! Estimated Actual Time: ~{actual_turns} turns"
        self.warning_surface = fonts.get("normal").render(warning, True, (255, 100, 100)) if warning else None
        self.warning_icon_size = max(16, fonts.get("normal").get_height())
        self.warning_icon = ui_elements.scale_icon(ICON_WARNING, self.warning_icon_size) if warning else None

    def _cache_unlocks(self):
        """Wraps capability notes and prepares each listed entity's numbers."""
        research = self.research
        map_screen = research.map_screen
        self.entity_name = research.get_entity_name(self.node["tech_key"], self.node["level"])
        self.modal_unlocks = queries.get_tech_unlocks(
            self.node["tech_key"], self.node["level"], context=map_screen)
        self.modal_entities = list(dict.fromkeys(
            name for name in [self.entity_name, *self.modal_unlocks]
            if name in self.unit_library or name in self.building_library))
        compact = len(self.modal_entities) > 1
        self.modal_body_line_step = MODAL_COMPACT_LINE_STEP_Y if compact else MODAL_LINE_STEP_Y
        self.modal_subhead_step = MODAL_COMPACT_LINE_STEP_Y if compact else MODAL_SUBHEAD_STEP_Y
        self.modal_entity_padding = MODAL_COMPACT_ENTITY_PADDING_Y if compact else MODAL_ENTITY_PADDING_Y
        factory_multiplier = politics.factory_output_multiplier(map_screen.world.nation_data, research.subject)
        self.modal_building_outputs = {
            name: queries.get_building_output(name, research.subject_data.get("research", {}),
                                             self.building_library, context=map_screen, factory_multiplier=factory_multiplier)
            for name in [self.entity_name, *self.modal_unlocks]
            if name in self.building_library}
        self.modal_building_costs = {
            name: (queries.get_building_cost(name, research.subject, map_screen.world.map_data, self.building_library,
                                             map_screen.world.nation_data)
                   if research.subject in map_screen.world.nation_data
                   else self.building_library[name])
            for name in self.modal_building_outputs}
        has_air_traits = self.unit_library.get(self.entity_name, {}).get("air_role")
        self.modal_body_font = fonts.get("small" if has_air_traits or compact else "normal")
        font = self.modal_body_font
        width = MODAL_WIDTH - MODAL_TEXT_X - MODAL_TEXT_RIGHT_MARGIN
        self.modal_unlock_surfaces = [font.render(line, True, (150, 255, 150))
            for unlock in self.modal_unlocks
            for line in wrap_text(f"- {queries.get_unit_display_name(unlock, self.unit_library)}", font, width)]
        self.modal_unlock_line_step = (font.get_height() + MODAL_TRAIT_LINE_GAP
                                       if has_air_traits else self.modal_body_line_step)

    def _action(self):
        """The (label, color, callback) of the action button, or None."""
        research = self.research
        if research.picking_node:
            return "Select Level", "blue", self.select_level
        if not research.can_edit:
            # The one slot the action button lives in, so an onlooker has no
            # route to start or pause research at all rather than a
            # disabled-looking button that still fires.
            label = "Tactical: Read Only" if research.map_screen.session.tactical_mode else "Spectator: Read Only"
            return label, "grey", lambda: None
        status = self.node["status"]
        if status == "AVAILABLE":
            if len(research.subject_data.get("research_queue", [])) >= c.RESEARCH_SLOTS:
                return "Slots Full", "grey", lambda: None
            return "Start Research", "blue", self.start_research
        if status == "RESEARCHING":
            return "Pause", "orange", self.pause_research
        if status == "LOCKED":
            return "Missing Reqs", "red", lambda: None
        if status == "COMPLETED":
            return "Researched", "green", lambda: None
        return None

    def refresh_ui(self):
        p = self.panel_rect
        y = p.y + MODAL_BTN_Y_OFFSET
        self.elements = [Button(p.x + MODAL_CANCEL_BTN_X, y, "small", "red", "Cancel", self.exit_screen)]
        action = self._action()
        if action:
            label, color, callback = action
            self.elements.append(Button(p.x + MODAL_ACTION_BTN_X, y, "medium", color, label, callback))

    def start_research(self):
        self.research.start_or_resume_research(self.node["tech_key"])
        self.exit_screen()

    def select_level(self):
        self.research.selected_node = (self.node["tech_key"], self.node["level"])
        self.research.exit_screen()
        self.exit_screen()

    def pause_research(self):
        self.research.pause_research(self.node["tech_key"])
        self.exit_screen()

    def draw_body(self, surface):
        panel_rect = self.panel_rect

        if self.big_icon:
            surface.blit(self.big_icon,
                         (panel_rect.x + MODAL_ICON_X + (MODAL_ICON_BOX - self.big_icon.get_width()) // 2,
                          panel_rect.y + MODAL_ICON_Y + (MODAL_ICON_BOX - self.big_icon.get_height()) // 2))

        text_x = panel_rect.x + MODAL_TEXT_X
        surface.blit(self.cost_surface, (text_x, panel_rect.y + MODAL_COST_Y))

        if self.warning_surface:
            warn_x = text_x
            if self.warning_icon:
                surface.blit(self.warning_icon, (warn_x, panel_rect.y + MODAL_WARNING_Y + 2))
                warn_x += self.warning_icon_size + 5
            surface.blit(self.warning_surface, (warn_x, panel_rect.y + MODAL_WARNING_Y))
        if self.funding_surface:
            surface.blit(self.funding_surface, (text_x, panel_rect.y + MODAL_FUNDING_Y))

        y_off = panel_rect.y + MODAL_BODY_START_Y # Shifted down to make room for the warning text

        # Show what this tech unlocks - one per line so a long bonus string
        # doesn't get crammed alongside others and run off the edge of the modal.
        unlocks = self.modal_unlocks
        font_small = self.modal_body_font
        if unlocks:
            surface.blit(font_small.render("Unlocks:", True, (150, 255, 150)), (text_x, y_off))
            y_off += self.modal_body_line_step
            for rendered in self.modal_unlock_surfaces:
                surface.blit(rendered, (text_x, y_off))
                y_off += self.modal_unlock_line_step

        entities_to_show = self.modal_entities

        # Fallback ONLY if there's no unit, no building, and no programmatic unlocks
        if not entities_to_show and not unlocks:
            txt1 = "Advanced statistical data unavailable."
            surface.blit(font_small.render(txt1, True, c.UI_TEXT_MUTED), (text_x, y_off))
            y_off += MODAL_LINE_STEP_Y

        # Draw stats for all relevant entities dynamically
        for entity in entities_to_show:
            # Draw a sub-header if the tech unlocks multiple things or if the unlocked item has a different name than the tech
            if entity != self.entity_name or len(entities_to_show) > 1:
                label = queries.get_unit_display_name(entity, self.unit_library)
                surface.blit(font_small.render(f"Stats for {label}:", True, c.COLOR_GOLD_HIGHLIGHT), (text_x, y_off))
                y_off += self.modal_subhead_step

            if entity in self.unit_library:
                s = self.unit_library[entity]

                # --- MODIFIED COMBAT STATS STRING ---
                draw_combat_stats(
                    surface, font_small, "Combat Stats:   ",
                    s.get('attack', 0), s.get('defense', 0), s.get('health', 0), s.get('speed', 0),
                    text_x, y_off, c.UI_TEXT_LIGHT
                )
                y_off += self.modal_body_line_step

                if 'bombard_attack' in s:
                    draw_bombardment_stats(
                        surface, font_small,
                        s.get('bombard_attack', 0), s.get('bombard_range', 0),
                        text_x, y_off, c.UI_TEXT_LIGHT
                    )
                    y_off += self.modal_body_line_step

                draw_resource_string(
                    surface, font_small, "Production Cost:   ",
                    s.get('cost_materials', 0), s.get('cost_manpower', 0), s.get('cost_fuel', 0),
                    text_x, y_off, c.UI_TEXT_LIGHT
                )
                y_off += self.modal_body_line_step

            elif entity in self.building_library:
                s = self.modal_building_costs[entity]

                txt1 = f"Construction Time: {count_label(max(1, s.get('time', 0) // 1), 'turn')}"
                surface.blit(font_small.render(txt1, True, c.UI_TEXT_LIGHT), (text_x, y_off))
                y_off += self.modal_body_line_step

                draw_resource_string(
                    surface, font_small, "Yield (Per Turn):   ",
                    self.modal_building_outputs[entity]["materials"],
                    self.modal_building_outputs[entity]["manpower"],
                    self.modal_building_outputs[entity]["fuel"],
                    text_x, y_off, (150, 255, 150), is_yield=True
                )
                y_off += self.modal_body_line_step

                draw_resource_string(
                    surface, font_small, "Construction Cost:   ",
                    s.get('cost_materials', 0), s.get('cost_manpower', 0), s.get('cost_fuel', 0),
                    text_x, y_off, c.UI_TEXT_LIGHT
                )
                y_off += self.modal_body_line_step

            y_off += self.modal_entity_padding


class Research_Screen(Screen):
    back_state = "MAP"
    picking_node = False
    initial_node = None

    def __init__(self):
        super().__init__()
        self.bg_color = (20, 20, 30)
        self.map_screen = None
        self.editor_country = ""
        self.spectator_research_mode = "VIEW"
        self.spectator_draft = None
        self.research_edit_original = None
        self.research_edit_country = ""
        self.research_edit_token = None
        self.research_confirmation_pending = False
        self.current_category = "INFANTRY" 
        self.header_output_rect = None

        # REPLACED DISK I/O WITH CACHED QUERIES
        self.tech_tree = queries.get_tech_tree(self.map_screen)
        self.unit_library = queries.get_unit_library(self.map_screen)
        self.building_library = queries.get_building_library(self.map_screen)
        
        #: The open details window, cleared when it closes.
        self.details_screen = None

        # --- Timeline Variables ---
        # The timeline pane holds the target offset; scroll_x eases toward it.
        self.scroll_x = 0
        self.min_scroll_x = self.max_scroll_x = 0
        self.pixels_per_year = RESEARCH_LAYOUT["pixels_per_year"]
        self.timeline_scroll.content_rect = pygame.Rect(0, HEADER_HEIGHT, c.SCREEN_WIDTH, c.SCREEN_HEIGHT - HEADER_HEIGHT)

        self.setup_nodes()

    def on_enter(self, app, previous):
        self.start_research(app.states["MAP"])

    @property
    def subject(self):
        """Whose research this screen is showing.

        A player sees their own. A spectator picks a nation first, and it
        arrives on the map screen as `viewing_research_country` -- the same
        hand-off channel `editing_country` already uses for the identity
        editor, rather than a second mechanism doing the same job.
        """
        if self.editor_country:
            return self.editor_country
        chosen = self.map_screen.viewing_research_country
        return chosen or self.map_screen.session.player_country

    @property
    def editing_starting_research(self):
        return bool(self.editor_country)

    @property
    def editing_research_levels(self):
        return self.editing_starting_research or (
            self.map_screen.session.player_country == "Spectator" and self.spectator_research_mode == "EDIT")

    @property
    def subject_data(self):
        if self.spectator_draft is not None and self.subject == self.research_edit_country:
            return self.spectator_draft
        return self.map_screen.world.nation_data[self.subject]

    @property
    def can_edit(self):
        """Whether this viewer may change what the subject researches.

        Tactical mode has always been read-only here. A spectator is the same
        kind of onlooker, gated by its own switch so a host can hand out the
        view without the power.
        """
        if self.editing_starting_research:
            return queries.can_edit_starting_research(self.map_screen, self.subject)
        if self.map_screen.session.player_country == "Spectator":
            return (self.spectator_research_mode == "EDIT"
                    and queries.can_edit_country_research(self.map_screen, self.subject))
        if self.map_screen.session.tactical_mode:
            return False
        if not queries.realtime_turn_open(self.map_screen):
            return False
        return self.subject == self.map_screen.session.player_country

    def handle_events(self, events):
        for event in events:
            for el in self.elements:
                el.handle_event(event)
            self.additional_events(event)

    def setup_nodes(self):
        """Dynamically positions nodes based on their associated year."""
        # Keep JSON category order for mod and scenario content.
        # Place Air before Industry when both categories are present.
        self.categories = list(dict.fromkeys(data["category"] for data in self.tech_tree.values()))
        if "AIR" in self.categories and "INDUSTRY" in self.categories:
            self.categories.remove("AIR")
            self.categories.insert(self.categories.index("INDUSTRY"), "AIR")
        if not self.picking_node:
            self.categories.append("COMPLETED")
        self.tech_years = {}
        for tech_key, data in self.tech_tree.items():
            years = data.get("years", [1900] * data["max_lvl"])
            for i, y in enumerate(years):
                self.tech_years[(tech_key, i + 1)] = y

        self.nodes = {cat: [] for cat in self.categories if cat != "COMPLETED"}

        for tech_key, data in self.tech_tree.items():
            cat = data["category"]
            if cat in self.nodes:
                max_lvl = data["max_lvl"]
                for lvl in range(1, max_lvl + 1):
                    year = self.tech_years.get((tech_key, lvl), 1900)
                    row_y = research_display.technology_row_y(tech_key)
                    self.nodes[cat].append({
                        "key": tech_key,
                        "lvl": lvl,
                        "year": year,
                        "base_y": row_y
                    })

    def hud_slots_rect(self):
        """Screen-space rect of the ACTIVE RESEARCH SLOTS box drawn over the timeline."""
        hud_height = HUD_BASE_HEIGHT + (c.RESEARCH_SLOTS * HUD_SLOT_STEP_Y)
        if self.editing_research_levels:
            lines = EDITOR_HELP_LINES if self.editing_starting_research else SPECTATOR_HELP_LINES
            hud_height = max(hud_height, HUD_TITLE_OFFSET_Y + len(lines) * HUD_SLOT_STEP_Y + HUD_BOTTOM_PAD)
        top_y = c.SCREEN_HEIGHT - hud_height - HUD_SCROLLBAR_CLEARANCE
        return pygame.Rect(HUD_X, top_y, HUD_WIDTH, hud_height - HUD_BOTTOM_PAD)

    def _sync_tech_node_positions(self):
        """Slides tech-node buttons with the timeline scroll. They stay visible
        (ResearchHudOverlay draws the slots box over them once they slide behind
        it -- tall nodes like railroad guns/landkreuzers can reach that corner)
        but a click only registers while clear of the HUD, so no sfx sneaks through."""
        hud_rect = self.hud_slots_rect()
        for el in self.elements:
            if getattr(el, 'is_tech_node', False):
                el.rect.x = el.base_x + self.scroll_x
                # Checked against the click position, not the whole button rect, so the
                # still-visible sliver of a node only partly behind the HUD stays clickable.
                el.click_guard = lambda hr=hud_rect: not hr.collidepoint(pygame.mouse.get_pos())

    def update(self):
        super().update()
        self.enforce_scroll_bounds()

        if abs(self.scroll_x - self.timeline_scroll.value) > 0.5:
            self.scroll_x += (self.timeline_scroll.value - self.scroll_x) * SCROLL_LERP

        self._sync_tech_node_positions()

    def additional_events(self, event):
        if self.current_category in self.nodes:
            if event.type == pygame.MOUSEWHEEL:
                self.timeline_scroll.value += event.y * SCROLL_WHEEL_STEP

            # A grab on the scrollbar itself takes priority over dragging the
            # timeline content -- otherwise a mouse-down on the bar would arm
            # both gestures and fight over the same motion events.
            if not self.handle_timeline_scrollbar(event):
                # Content-drag moves the timeline target, same as the wheel, and lets
                # update()'s existing lerp ease scroll_x the rest of the way -- matches
                # every other scrollable list instead of this being the one screen
                # dragged with the right mouse button.
                self.handle_content_drag(event, self.timeline_scroll, lo=self.min_scroll_x,
                                         hi=self.max_scroll_x, refresh=False)

            # --- Clamp user input immediately ---
            self.enforce_scroll_bounds()

            self._sync_tech_node_positions()

    @property
    def timeline_scroll(self):
        """The timeline pane. Its value is the target offset on scroll_x's signed range."""
        return self.scroll_state("timeline", "x")

    def handle_timeline_scrollbar(self, event):
        """Drag-to-scroll on the horizontal scrollbar track/handle at the
        bottom of the screen. Mirrors Screen.handle_list_scroll's
        grab/drag/snap pattern, but against scroll_x's own signed min/max-year
        range instead of the standard 0..negative-limit convention -- so it
        snaps the timeline pane itself rather than going through that helper.
        Returns True when the event was consumed.
        """
        scroll = self.timeline_scroll
        if event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            was_dragging = scroll.bar_drag
            scroll.bar_drag = False
            if was_dragging:
                return True

        track, handle = scroll.track, scroll.handle

        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1 and track:
            if handle and handle.collidepoint(event.pos):
                # Keep the grab point so the first motion does not jump.
                scroll.bar_drag = True
                scroll.grab_offset = event.pos[0] - handle.centerx
                self._cancel_pressed_elements()
                return True
            if track.collidepoint(event.pos):
                scroll.bar_drag = True  # Clicking the bare track jumps to that spot
                scroll.grab_offset = 0
                self._cancel_pressed_elements()
                self.snap_timeline_scroll(event.pos[0])
                return True
        elif event.type == pygame.MOUSEMOTION and scroll.bar_drag:
            self.snap_timeline_scroll(event.pos[0] - scroll.grab_offset)
            return True

        return False

    def snap_timeline_scroll(self, mouse_x):
        """Jumps the timeline target to wherever the scrollbar handle was dragged.

        year_to_x's scroll_x convention runs backwards from a left-to-right
        scrollbar (scroll_x is most positive at the timeline's START_YEAR end
        and most negative at its END_YEAR end -- see year_to_x), so the
        min/max passed to the generic horizontal-scrollbar math are negated
        and swapped to land the handle at the correct end.
        """
        track = self.timeline_scroll.track
        if not track:
            return
        value = ui_bars.calculate_scroll_snap_horizontal(
            mouse_x, -self.max_scroll_x, -self.min_scroll_x, track.x, track.width)
        self.timeline_scroll.value = -value

    def tech_year(self, tech_key, lvl):
        """The year a year-tiered tech reaches this level."""
        years = self.tech_tree.get(tech_key, {}).get("years", [c.START_YEAR])
        return years[min(max(lvl, 1) - 1, len(years) - 1)]

    def get_display_name(self, tech_key, lvl):
        """Show single-level unit labels without changing the referenced unit type."""
        return queries.get_unit_display_name(self.get_entity_name(tech_key, lvl), self.unit_library)

    def get_entity_name(self, tech_key, lvl):
        """The content identifier of a technology level or its unlocked unit.

        An explicit content name takes precedence.
        Content with several levels adds a Roman numeral to that name.
        Tables define year labels, fixed names, and "<Name> Lvl <n>" labels.
        Other techs use the title-cased key and a Roman numeral.
        """
        tech = self.tech_tree.get(tech_key, {})
        level_name = tech.get("level_names", {}).get(str(lvl))
        if level_name:
            return level_name
        content_name = tech.get("display_name")
        if content_name:
            if self.tech_tree[tech_key]["max_lvl"] > 1:
                return f"{content_name} {c.ROMAN_NUMERALS.get(lvl, str(lvl))}"
            return content_name

        if tech_key in YEAR_TIER_TECHS:
            return f"{YEAR_TIER_TECHS[tech_key]} {self.tech_year(tech_key, lvl)}"

        if tech_key in FIXED_TECH_NAMES:
            return FIXED_TECH_NAMES[tech_key]

        if tech_key in LEVEL_SUFFIX_TECHS:
            return f"{LEVEL_SUFFIX_TECHS[tech_key]} Lvl {lvl}"

        base_name = tech_key.replace('_', ' ').title()
        return f"{base_name} {c.ROMAN_NUMERALS.get(lvl, str(lvl))}"

    def year_to_x(self, year, include_scroll=True):
        """Screen x of a year on the timeline. The node buttons position
        themselves before the scroll offset is applied, hence the flag."""
        current_year = self.map_screen.world.time_manager.year
        x = (year - current_year) * self.pixels_per_year + (c.SCREEN_WIDTH // 2)
        return x + self.scroll_x if include_scroll else x

    def tech_cost(self, tech_key):
        return self.tech_tree.get(tech_key, {}).get("cost", DEFAULT_TECH_COST)

    def start_research(self, map_ref, editor_country=""):
        if editor_country and not queries.can_edit_starting_research(map_ref, editor_country):
            raise ValueError("Country research editing requires the local map editor.")
        self.map_screen = map_ref
        self.editor_country = editor_country
        # Picker modes are display state. Old saves and direct callers default to View.
        self.spectator_research_mode = "VIEW" if self.picking_node else map_ref.viewing_research_mode
        self.done = False
        self.next_state = None
        self.research_edit_token = object()
        self.research_confirmation_pending = False
        self.spectator_draft = None
        self.research_edit_original = None
        self.research_edit_country = ""
        if not editor_country and map_ref.session.player_country == "Spectator" and self.spectator_research_mode == "EDIT":
            self.research_edit_country = self.subject
            self.research_edit_original = queries.country_research_edit_state(map_ref.world.nation_data[self.subject])
            self.spectator_draft = queries.country_research_edit_state(map_ref.world.nation_data[self.subject])
        self.tech_tree = queries.get_tech_tree(map_ref)
        self.unit_library = queries.get_unit_library(map_ref)
        self.building_library = queries.get_building_library(map_ref)
        self.current_category = "INFANTRY"
        self.details_screen = None
        self.scroll_x = 0
        self.timeline_scroll.value = 0
        # Research_Screen is a singleton built once at boot (see main.py), but the
        # scenario's tech_tree can be pruned (disabled units/buildings) on every
        # map load -- rebuild self.nodes from whatever tech_tree looks like now,
        # instead of the stale set of keys computed at startup.
        self.setup_nodes()
        if self.current_category not in self.categories:
            self.current_category = self.categories[0]
        self.enforce_scroll_bounds()
        self.refresh_ui()

    def set_category(self, cat):
        self.current_category = queries.normalize_air_category(cat)
        self.scroll_x = 0
        self.timeline_scroll.value = 0
        self.enforce_scroll_bounds()
        self.refresh_ui()

    def _mark_draft_changed(self):
        """Queue a single real-time sync after a research-queue edit."""
        self.map_screen.invalidate_map_presentation_cache()

    def refresh_ui(self):
        self.elements = []
        # "is the subject a real nation" rather than "is the player not None":
        # the literal "Spectator" is not a key in nation_data, which is what
        # used to make this screen unreachable for them at all.
        if not self.map_screen or (not self.picking_node and self.subject not in self.map_screen.world.nation_data):
            return
        player_data = self.subject_data
        res_levels = player_data.setdefault("research", {})
        queue = player_data.setdefault("research_queue", [])
        self.cache_header()
        
        self.elements.append(Button(*EXIT_BTN_POS, "small", "red", "Cancel" if self.picking_node else "Exit",
                                    self.exit_screen, sound_kind="back"))

        category_width, category_height = c.SIZES["medium"]
        available_width = c.SCREEN_WIDTH - CATEGORY_BTN_START_X - CATEGORY_BTN_RIGHT_MARGIN
        category_width = min(category_width,
                             (available_width - CATEGORY_BTN_GAP * (len(self.categories) - 1)) // len(self.categories))
        for i, cat in enumerate(self.categories):
            self.elements.append(make_choice_button(
                CATEGORY_BTN_START_X + i * (category_width + CATEGORY_BTN_GAP), CATEGORY_BTN_Y,
                (category_width, category_height), cat, self.current_category == cat,
                lambda c=cat: self.set_category(c), sound_kind="select_category"))

        if self.header_output_rect is not None:
            air_rules = ui_elements.make_info_button(0, 0, self.show_air_rules)
            air_rules.rect.midright = (self.header_output_rect.left - AIR_RULES_BTN_GAP, self.header_output_rect.centery)
            air_rules.disabled = self.current_category != "AIR"
            self.elements.append(air_rules)

        if self.current_category == "COMPLETED":
            self.cache_completed_text_list(res_levels)
        else:
            self.draw_tech_nodes(res_levels, queue)
            self.cache_connections(res_levels)
            # Drawn last so it covers any tech-node button still sliding past it.
            if not self.picking_node:
                self.elements.append(ScreenLayer(self, "draw_hud_slots"))
            self.elements.append(ScreenLayer(self, "draw_timeline_scrollbar"))
            self._sync_tech_node_positions()

    def show_air_rules(self):
        """Explain the combat rules that every aircraft shares."""
        dialogs.show_info("Aircraft Rules", "\n".join(f"- {rule}" for rule in queries.get_air_combat_rules()),
                          align="left", fit_width=True)

    def cache_header(self):
        """Prepare the country title, output, and editor instructions after changes."""
        font = fonts.get("heading1")
        category = self.current_category
        name = queries.get_country_display_name(self.subject, self.map_screen.world.nation_data)
        prefix = f"{name} -- " if self.editing_starting_research or self.subject != self.map_screen.session.player_country else ""
        self.header_title_surface = font.render(f"{prefix}Viewing: {category.title()}", True, c.COLOR_WHITE)
        self.header_output_rect = None
        if self.editing_research_levels:
            hud_font = fonts.get("button")
            lines = EDITOR_HELP_LINES if self.editing_starting_research else SPECTATOR_HELP_LINES
            self.editor_help_surfaces = []
            width = HUD_WIDTH - (HUD_TITLE_X - HUD_X) * 2
            for line in lines:
                rendered = hud_font.render(line, True, c.UI_TEXT_LIGHT)
                if rendered.get_width() > width:
                    height = max(1, round(rendered.get_height() * width / rendered.get_width()))
                    rendered = pygame.transform.smoothscale(rendered, (width, height))
                self.editor_help_surfaces.append(rendered)
        else:
            breakdown = queries.get_projected_research_breakdown(self.map_screen, self.subject)
            points = max(0, sum(breakdown.values()))
            self.header_output_surface = font.render(f"RESEARCH: {points:,.2f} pts/turn", True, (0, 255, 255))
            self.header_output_rect = self.header_output_surface.get_rect(topright=(c.SCREEN_WIDTH - HEADER_OUTPUT_MARGIN_X, HEADER_OUTPUT_Y))
            self.header_breakdown_surface = self._render_research_breakdown(breakdown)

    def _render_research_breakdown(self, breakdown):
        font = fonts.get("normal")
        title = font.render("Research per slot per turn", True, c.UI_TEXT_BRIGHT)
        rows = []
        for key, points in breakdown.items():
            if not points and key not in {"base", "funding"}:
                continue
            label = font.render(RESEARCH_BREAKDOWN_LABELS[key], True, c.UI_TEXT_LIGHT)
            color = c.COLOR_SUCCESS_GREEN if points > 0 and key != "base" else c.UI_TEXT_LIGHT
            if points < 0:
                color = (240, 125, 125)
            value = font.render(f"{points:+,.2f}" if points and key != "base" else f"{points:,.2f}", True, color)
            rows.append((label, value))
        pad = RESEARCH_BREAKDOWN_PADDING
        line_height = font.get_linesize() + 2
        rows_width = max((label.get_width() + RESEARCH_BREAKDOWN_GAP + value.get_width() for label, value in rows), default=0)
        width = max(title.get_width(), rows_width) + 2 * pad
        panel = pygame.Surface((width, (len(rows) + 1) * line_height + 2 * pad))
        ui_elements.draw_pixel_panel(panel, panel.get_rect(), RESEARCH_PANEL_STYLES["details"]["color"], c.UI_TEXT_LIGHT, border_width=1)
        panel.blit(title, (pad, pad))
        for index, (label, value) in enumerate(rows, start=1):
            y = pad + index * line_height
            panel.blit(label, (pad, y))
            panel.blit(value, value.get_rect(topright=(width - pad, y)))
        return panel

    def draw_tech_nodes(self, res_levels, queue):
        unit_unlocks = queries.get_unit_unlock_index(self.map_screen)
        map_defaults = queries.get_map_default_research(self.map_screen) if self.editing_starting_research else {}
        for node in self.nodes.get(self.current_category, []):
            tech_key = node["key"]
            lvl = node["lvl"]
            year = node["year"]
            base_y = node["base_y"]
            
            display_name = self.get_display_name(tech_key, lvl)
            entity_name = self.get_entity_name(tech_key, lvl)
            unlocks = queries.get_tech_unlocks(tech_key, lvl, context=self.map_screen, unit_unlocks=unit_unlocks)
            is_large = (self.building_library.get(tech_key, {}).get("group") in LARGE_ICON_BUILDING_GROUPS or
                        any(self.building_library.get(u, {}).get("group") in LARGE_ICON_BUILDING_GROUPS for u in unlocks))
            presentation = research_display.node_settings(
                tech_key, self.current_category, lvl, large_icon=is_large)
            raw_btn_w, raw_btn_h = research_display.button_dimensions(presentation["button_size"])
            icon_name = self.tech_tree[tech_key].get("level_icons", {}).get(
                str(lvl), TECH_ICON_OVERRIDES.get(tech_key, entity_name))

            # Style adjustments follow the central node settings. Icons scale independently.
            button_scale = symbol_loader.get_research_button_scale()
            width_scale, height_scale = symbol_loader.get_research_button_scale_overrides(icon_name, country=self.subject)
            btn_w = max(1, int(raw_btn_w * button_scale * width_scale))
            btn_h = max(1, int(raw_btn_h * button_scale * height_scale))
            x_offset = btn_w // 2

            base_x = self.year_to_x(year, include_scroll=False) - x_offset
            # Keep tall nodes and connection anchors on the same row center.
            node_y = (base_y + NODE_ROW_HALF_HEIGHT) - (btn_h // 2)
            
            cur_lvl = res_levels.get(tech_key, 0)
            is_researching = any(q["tech_name"] == tech_key for q in queue)
            
            status = "LOCKED"
            if cur_lvl >= lvl:
                status = "COMPLETED"
            elif is_researching and cur_lvl + 1 == lvl:
                status = "RESEARCHING"
            elif cur_lvl == lvl - 1 and not queries.research_start_error(res_levels, tech_key, self.tech_tree[tech_key]):
                status = "AVAILABLE"
                    
            btn_color = self.tech_button_color(tech_key, lvl, status, map_defaults)

            icon_scale = presentation["icon_scale"]
            # Use the resolved image's style, including country variants and Classic fallbacks.
            icon_scale *= symbol_loader.get_research_scale(icon_name, country=self.subject)

            icon = symbol_loader.get_symbol(icon_name, icon_scale, country=self.subject)
            
            node_info = {
                "tech_key": tech_key,
                "level": lvl,
                "display_name": display_name,
                "cost": self.tech_cost(tech_key),
                "status": status,
                "icon": icon,
                "target_year": year
            }
            
            btn = Button(base_x + self.scroll_x, node_y, (btn_w, btn_h), btn_color, display_name,
                         lambda n=node_info: self.open_modal(n), image=icon, show_text=False,
                         sound_kind="select_sub_category")

            # A gold percentage badge marks every not-yet-completed level for
            # which faction partners can share finished research. The resolver
            # asks this same query, so the tree cannot promise a bonus that its
            # research points do not receive.
            faction_bonus = queries.get_faction_research_bonus(
                self.subject, tech_key, lvl, self.map_screen.world.nation_data)
            if status != "COMPLETED" and faction_bonus:
                btn.notification_text = f"+{int(faction_bonus * 100)}%"
                btn.notification_color = (255, 0, 0)

            btn.base_x = base_x
            btn.is_tech_node = True
            if self.picking_node:
                btn.is_selected = self.initial_node == (tech_key, lvl)
            
            self.elements.append(btn)

    def tech_button_color(self, tech_key, level, status, map_defaults):
        """Mark map-default levels only in the map research editor."""
        if self.editing_starting_research and map_defaults.get(tech_key, 0) == level:
            return "pink" if status == "COMPLETED" else "purple"
        return STATUS_COLORS[status]

    def open_modal(self, node_info):
        if self.editing_research_levels:
            self.toggle_editor_tech(node_info["tech_key"], node_info["level"])
            return
        self.cancel_active_drags()
        self.details_screen = ResearchDetailsScreen(self, node_info)
        _run_pygame_sub_screen(self.map_screen, self.details_screen, on_done=self._details_closed)

    def _details_closed(self):
        self.details_screen = None
        self.refresh_ui()

    def toggle_editor_tech(self, tech_key, level):
        if not self.editing_research_levels or self.done or self.research_confirmation_pending:
            return
        try:
            if self.editing_starting_research:
                queries.toggle_starting_research(self.map_screen, self.subject, tech_key, level)
            else:
                if not self.can_edit or self.subject != self.research_edit_country or self.spectator_draft is None:
                    raise ValueError("Research editing requires a permitted local spectator.")
                preview, lost_projects = queries.preview_country_research_edit(self.spectator_draft, tech_key, level, context=self.map_screen)
                token = self.research_edit_token
                before = self.spectator_draft

                def apply_edit(accepted):
                    if token is not self.research_edit_token:
                        return
                    self.research_confirmation_pending = False
                    if not accepted or self.done or self.spectator_draft is not before:
                        return
                    if not self.can_edit or self.subject != self.research_edit_country:
                        self.map_screen.show_feedback("Research editing is no longer permitted for this country.")
                        return
                    self.spectator_draft = preview
                    self.refresh_ui()

                if lost_projects:
                    names = ", ".join(queries.get_tech_display_name(key, context=self.map_screen) for key in sorted(lost_projects))
                    message = (f"This edit affects research in progress: {names}.\n"
                               "The affected projects and their progress will be lost.\n"
                               "Changing technologies back will not restore this progress.\n"
                               "Cancel the entire edit to keep the original research and progress.\n"
                               "Continue with this change?")
                    self.research_confirmation_pending = True
                    dialogs.ask_yes_no("Discard Research Progress", message, apply_edit)
                else:
                    apply_edit(True)
                return
        except ValueError as error:
            self.map_screen.show_feedback(str(error))
            return
        self._mark_draft_changed()
        self.refresh_ui()

    def confirm_research_edit(self):
        if self.spectator_draft is None or self.done or self.research_confirmation_pending:
            return
        try:
            if not self.can_edit or self.subject != self.research_edit_country:
                raise ValueError("Research editing is no longer permitted for this country.")
            queries.confirm_country_research_edit(self.map_screen, self.research_edit_country,
                                                  self.research_edit_original, self.spectator_draft)
        except ValueError as error:
            self.map_screen.show_feedback(str(error))
            return
        self._mark_draft_changed()
        self._close_research_screen()

    def exit_screen(self):
        """Ask whether to save or discard a spectator draft before leaving."""
        if self.done or self.research_confirmation_pending:
            return
        if self.spectator_draft is None:
            self._close_research_screen()
            return
        # A new dialog invalidates callbacks from earlier research warnings.
        token = self.research_edit_token = object()
        self.research_confirmation_pending = True

        def finish_exit(save):
            if token is not self.research_edit_token or self.done:
                return
            self.research_confirmation_pending = False
            self.research_edit_token = object()
            if save is True:
                self.confirm_research_edit()
            elif save is False:
                self._close_research_screen()

        dialogs.ask_yes_no("Save Research Changes",
                                  "Save applies all research edits. Don't save discards all edits and exits. "
                                  "Go back keeps your draft open on the research screen.",
                                  finish_exit, yes_label="Save", no_label="Don't save", back_label="Go back")

    def _close_research_screen(self):
        """Clear the draft and leave after the exit choice is resolved."""
        self.spectator_draft = None
        self.research_edit_original = None
        self.research_edit_country = ""
        self.research_edit_token = None
        self.research_confirmation_pending = False
        super().exit_screen()

    def start_or_resume_research(self, tech_name):
        if self.editing_research_levels or not self.can_edit:
            return
        player_data = self.subject_data
        requested = [project["tech_name"] for project in player_data.get("research_queue", [])]
        try:
            select_research(player_data, requested + [tech_name], self.tech_tree)
        except ValueError as error:
            self.map_screen.show_feedback(str(error))
            return
        self._mark_draft_changed()
        self.refresh_ui()

    def pause_research(self, tech_name):
        if self.editing_research_levels or not self.can_edit:
            return
        player_data = self.subject_data
        requested = [project["tech_name"] for project in player_data.get("research_queue", [])
                     if project["tech_name"] != tech_name]
        try:
            select_research(player_data, requested, self.tech_tree)
        except ValueError as error:
            self.map_screen.show_feedback(str(error))
            return
        self._mark_draft_changed()
        self.refresh_ui()

    def draw_timeline_axis(self, surface):
        if self.current_category in ["COMPLETED"]:
            return

        current_year = self.map_screen.world.time_manager.year
        axis_y = TIMELINE_AXIS_Y

        pygame.draw.line(surface, (150, 150, 150), (0, axis_y), (c.SCREEN_WIDTH, axis_y), 3)
        year_font = fonts.get("heading2")

        start_year = int((-self.scroll_x - (c.SCREEN_WIDTH // 2)) / self.pixels_per_year) + current_year - TIMELINE_YEAR_PADDING
        end_year = int((c.SCREEN_WIDTH - self.scroll_x - (c.SCREEN_WIDTH // 2)) / self.pixels_per_year) + current_year + TIMELINE_YEAR_PADDING

        # --- Clamp the visual tick marks ---
        start_year = max(c.START_YEAR, start_year)
        end_year = min(c.END_YEAR + 1, end_year) # +1 so the actual END_YEAR is drawn
        # ----------------------------------------

        for year in range(start_year, end_year):
            x = self.year_to_x(year)

            # Removed the modulo 5 check; draws a major tick and text for every year
            pygame.draw.line(surface, (200, 200, 200), (x, axis_y - TIMELINE_TICK_HALF), (x, axis_y + TIMELINE_TICK_HALF), 2)
            txt = year_font.render(str(year), True, c.UI_TEXT_LIGHT)
            surface.blit(txt, (x - txt.get_width()//2, axis_y + TIMELINE_YEAR_LABEL_OFFSET_Y))

    def cache_connections(self, res_levels):
        """Prepare prerequisite lines and arrows at state or category changes."""
        self.connection_segments = []
        nodes = self.nodes.get(self.current_category, [])
        lookup = {(n["key"], n["lvl"]): n for n in nodes}
        
        for node in nodes:
            k = node["key"]
            l = node["lvl"]

            x1 = self.year_to_x(node["year"], include_scroll=False)
            y1 = node["base_y"] + NODE_ROW_HALF_HEIGHT
            p1 = (x1, y1)
            
            def draw_line_to_prev(req_k, req_lvl):
                prev_node = lookup.get((req_k, req_lvl))
                if prev_node:
                    x2 = self.year_to_x(prev_node["year"], include_scroll=False)
                    y2 = prev_node["base_y"] + NODE_ROW_HALF_HEIGHT
                    p2 = (x2, y2)
                    color = (0, 255, 0) if res_levels.get(req_k, 0) >= req_lvl else (100, 100, 100)
                    
                    arrow = None
                    
                    # Draw Arrow in the middle pointing from p2 -> p1
                    mx, my = (p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2
                    dx = p1[0] - p2[0]
                    dy = p1[1] - p2[1]

                    # Only draw arrows if the line is long enough to avoid extreme clutter
                    if math.hypot(dx, dy) > 20:
                        angle_rad = math.atan2(dy, dx)
                        head_size = 10
                        # Shift the tip forward so the arrowhead's centroid (not its tip) sits on the midpoint
                        half_depth = (head_size * math.cos(math.pi / 6)) / 2
                        tip = (mx + half_depth * math.cos(angle_rad),
                               my + half_depth * math.sin(angle_rad))
                        left_wing = (tip[0] - head_size * math.cos(angle_rad - math.pi / 6),
                                     tip[1] - head_size * math.sin(angle_rad - math.pi / 6))
                        right_wing = (tip[0] - head_size * math.cos(angle_rad + math.pi / 6),
                                       tip[1] - head_size * math.sin(angle_rad + math.pi / 6))
                        arrow = (tip, left_wing, right_wing)
                    self.connection_segments.append((p2, p1, color, arrow))

            # Draw standard linear connection to previous level
            if l > 1:
                draw_line_to_prev(k, l - 1)
                
            reqs = queries.get_tech_requirements(self.tech_tree[k], l)
            previous_reqs = (set(queries.walk_tech_requirements(
                queries.get_tech_requirements(self.tech_tree[k], l - 1))) if l > 1 else set())
            
            def process_req(req_k, req_v):
                # If the requirement is dynamic, draw it for EVERY level
                if isinstance(req_v, str) and req_v.startswith("MATCH_LEVEL"):
                    req_val = queries.tech_requirement_level(req_v, l)
                    draw_line_to_prev(req_k, req_val)
                # Draw fixed requirements where they first enter the chain.
                elif (req_k, req_v) not in previous_reqs:
                    draw_line_to_prev(req_k, req_v)

            # Draw an arrow per prerequisite, whatever OR/AND nesting it sits in
            for req_k, req_v in queries.walk_tech_requirements(reqs):
                process_req(req_k, req_v)

    def draw_connections(self, surface):
        for start, end, color, arrow in self.connection_segments:
            pygame.draw.line(surface, color, (start[0] + self.scroll_x, start[1]),
                             (end[0] + self.scroll_x, end[1]), 3)
            if arrow:
                pygame.draw.polygon(surface, color, [(x + self.scroll_x, y) for x, y in arrow])

    def draw_hud_slots(self, surface):
        hud_rect = self.hud_slots_rect()
        style = RESEARCH_PANEL_STYLES["slots"]
        ui_elements.draw_pixel_panel(surface, hud_rect, style["color"], (200, 200, 200),
                                     gradient_strength=style["gradient_strength"])
        if self.editing_research_levels:
            for index, rendered in enumerate(self.editor_help_surfaces):
                surface.blit(rendered, (HUD_TITLE_X, hud_rect.top + HUD_TITLE_OFFSET_Y + index * HUD_SLOT_STEP_Y))
            return
        hud_font = fonts.get("button")
        surface.blit(hud_font.render("ACTIVE RESEARCH SLOTS:", True, (255, 255, 0)), (HUD_TITLE_X, hud_rect.top + HUD_TITLE_OFFSET_Y))

        queue = self.subject_data.get("research_queue", [])
        for i in range(c.RESEARCH_SLOTS):
            y_off = hud_rect.top + HUD_FIRST_SLOT_OFFSET_Y + (i * HUD_SLOT_STEP_Y)
            if i < len(queue):
                p = queue[i]
                tech_name = queries.get_tech_display_name(p['tech_name'])
                pts_left = p.get('points_remaining', 0)
                total_cost = self.tech_cost(p['tech_name'])
                progress_pct = int((1 - (pts_left / total_cost)) * 100)
                
                txt = f"Slot {i+1}: {tech_name} ({pts_left} pts left | {progress_pct}%)"
                surface.blit(hud_font.render(txt, True, c.COLOR_SUCCESS_GREEN), (HUD_SLOT_TEXT_X, y_off))
            else:
                surface.blit(hud_font.render(f"Slot {i+1}: [EMPTY]", True, c.UI_TEXT_MUTED), (HUD_SLOT_TEXT_X, y_off))

    def draw_timeline_scrollbar(self, surface):
        """Full-width scrollbar along the very bottom of the screen, so the
        entire START_YEAR..END_YEAR timeline can be dragged in one go instead
        of only via the wheel or a drag on the (much narrower) node area."""
        track_x = HSCROLLBAR_MARGIN_X
        track_y = c.SCREEN_HEIGHT - HSCROLLBAR_MARGIN_BOTTOM - HSCROLLBAR_HEIGHT
        track_w = c.SCREEN_WIDTH - (2 * HSCROLLBAR_MARGIN_X)

        # See snap_timeline_scroll for why this is negated/swapped.
        self.timeline_scroll.track, self.timeline_scroll.handle = ui_bars.draw_standard_scrollbar_horizontal(
            surface, -self.scroll_x, -self.max_scroll_x, -self.min_scroll_x,
            track_x, track_y, track_w, HSCROLLBAR_HEIGHT)

    def cache_completed_text_list(self, res_levels):
        """Lay out the completed overview at the input/state boundary."""
        self.completed_text_surfaces = []
        text_font = fonts.get("button")
        label_font = fonts.get("heading2")
        
        organized = {cat: [] for cat in self.categories if cat != "COMPLETED"}
        for tech_id, data in self.tech_tree.items():
            cat = data["category"]
            lvl = res_levels.get(tech_id, 0)
            organized[cat].append((tech_id, lvl, data["max_lvl"]))

        column_width = min(COMPLETED_COLUMN_WIDTH,
                           (c.SCREEN_WIDTH - COMPLETED_START_X - COMPLETED_RIGHT_MARGIN) // max(1, len(organized)))

        def cache_text(text, font, color, x, y, width):
            rendered = font.render(text, True, color)
            if rendered.get_width() > width:
                height = max(1, round(rendered.get_height() * width / rendered.get_width()))
                rendered = pygame.transform.smoothscale(rendered, (width, height))
            self.completed_text_surfaces.append((rendered, (x, y)))

        for i, (cat_name, techs) in enumerate(organized.items()):
            curr_x = COMPLETED_START_X + (i * column_width)
            curr_y = COMPLETED_START_Y
            
            cache_text(cat_name, label_font, c.COLOR_GOLD_HIGHLIGHT, curr_x, curr_y,
                       column_width - COMPLETED_INDENT_X)
            curr_y += COMPLETED_HEADER_STEP_Y
            
            techs.sort(key=lambda x: x[2] != 9999)
            
            for tech_id, lvl, max_lvl in techs:
                display_name = self.tech_tree[tech_id].get("display_name", tech_id.replace('_', ' ').title())
                
                if max_lvl == 1:
                    val_text = ": YES" if lvl >= 1 else ": NO"
                elif tech_id in YEAR_TIER_TECHS:
                    val_text = f": {self.tech_year(tech_id, lvl)}" if lvl > 0 else ": 0"
                else:
                    val_text = f": {lvl}"

                color = c.UI_TEXT_LIGHT if lvl > 0 else (100, 100, 100)

                cache_text(f"{display_name}{val_text}", text_font, color,
                           curr_x + COMPLETED_INDENT_X, curr_y,
                           column_width - 2 * COMPLETED_INDENT_X)
                curr_y += COMPLETED_ROW_STEP_Y

    def render_completed_text_list(self, surface):
        for rendered, position in self.completed_text_surfaces:
            surface.blit(rendered, position)

    def enforce_scroll_bounds(self):
        """Prevents the timeline from scrolling past the defined START_YEAR or END_YEAR."""
        if self.map_screen:
            current_year = self.map_screen.world.time_manager.year
            # Negative scroll moves the camera to future years (right), positive to past years (left)
            self.min_scroll_x = -((c.END_YEAR - current_year) * self.pixels_per_year)
            self.max_scroll_x = -((c.START_YEAR - current_year) * self.pixels_per_year)

            self.timeline_scroll.value = max(self.min_scroll_x, min(self.timeline_scroll.value, self.max_scroll_x))
            self.scroll_x = max(self.min_scroll_x, min(self.scroll_x, self.max_scroll_x))

    def additional_draw(self, surface):
        if not self.map_screen: return
        
        # --- Axis Rendering ---
        self.draw_timeline_axis(surface)
        
        # --- Standard Header ---
        ui_elements.draw_pixel_background(surface, pygame.Rect(0, 0, c.SCREEN_WIDTH, HEADER_HEIGHT),
                                          RESEARCH_PANEL_STYLES["header"])
        pygame.draw.line(surface, (200, 200, 200), (0, HEADER_HEIGHT), (c.SCREEN_WIDTH, HEADER_HEIGHT), 2)

        ts = self.header_title_surface
        surface.blit(ts, (c.SCREEN_WIDTH//2 - ts.get_width()//2, HEADER_TITLE_Y))

        if self.header_output_rect is not None:
            surface.blit(self.header_output_surface, self.header_output_rect)

        if self.current_category == "COMPLETED":
            self.render_completed_text_list(surface)
        else:
            self.draw_connections(surface)

        # ACTIVE RESEARCH SLOTS is now drawn by ResearchHudOverlay (appended last
        # in refresh_ui), so it renders on top of any scrolled tech-node button.

    def draw(self, surface):
        super().draw(surface)
        anchor = self.header_output_rect
        if anchor is not None and anchor.collidepoint(pygame.mouse.get_pos()):
            panel = self.header_breakdown_surface
            surface.blit(panel, panel.get_rect(topright=anchor.bottomright))


class ResearchNodePicker(Research_Screen):
    """Use the scenario's actual tree to choose a technology and level."""

    picking_node = True

    def __init__(self, map_screen, country_id=None, initial=None):
        super().__init__()
        self.country_id = country_id
        self.initial_node = initial
        self.selected_node = None
        self.start_research(map_screen)
        if initial is not None and initial in self.tech_years:
            tech_key, _level = initial
            self.set_category(self.tech_tree[tech_key]["category"])
            offset = c.SCREEN_WIDTH // 2 - self.year_to_x(self.tech_years[initial], include_scroll=False)
            self.timeline_scroll.value = self.scroll_x = offset
            self.enforce_scroll_bounds()
            self._sync_tech_node_positions()

    @property
    def subject(self):
        return self.country_id

    @property
    def subject_data(self):
        if self.country_id is None:
            research = queries.get_map_default_research(self.map_screen)
        else:
            research = self.map_screen.world.nation_data[self.country_id].get("research", {})
        return {"research": research}

    @property
    def can_edit(self):
        return False

    def hud_slots_rect(self):
        return pygame.Rect(0, 0, 0, 0)

    def cache_header(self):
        font = fonts.get("heading1")
        self.header_title_surface = font.render(f"Select Research Level - {self.current_category}", True, c.UI_TEXT_BRIGHT)


def pick_research_node(map_screen, on_result, *, country_id=None, initial=None):
    if not queries.get_tech_tree(map_screen):
        dialogs.show_info("Select Research Level", "This map has no research levels.", on_result=lambda: on_result(None))
        return
    screen = ResearchNodePicker(map_screen, country_id, initial)
    _run_pygame_sub_screen(map_screen, screen, on_done=lambda: on_result(screen.selected_node))
