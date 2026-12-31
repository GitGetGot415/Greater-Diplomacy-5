import pygame
import data.constants as c
from ui.navigation.screen import Screen
from ui.bars import ui_bars
from ui.background_styles import PRODUCTION_PANEL_STYLES
from ui.widgets import ui_elements
from ui.widgets.ui_elements import Button, make_back_button
from screens.editors import mod_maker
from screens.game import recruit_ui
from ui.rendering import symbol_loader
from ui.rendering.font_manager import fonts
from data import queries
from ui.dialogs import pickers
from map_logic import politics
from map_logic.actions import production_actions
from ui.bars import resource_hud, view_mode_buttons
from screens.game import map_input
from ui.dialogs.checkbox_list_screen import CheckboxItem, SectionHeader


# ==========================================
# LAYOUT
# ==========================================


# Fixed chrome (drawn over the scrolling content)
HEADER_HEIGHT = 80
HEADER_TITLE_POS = (150, 25)
CONTENT_MARGIN_Y = 10

# Scrolling build table: one panel per section, with a title row and one row per item.
PANEL_X = 20
PANEL_WIDTH = 625
PANEL_LABEL_X = PANEL_X + 10
SECTION_HEADER_HEIGHT = 24
SECTION_PAD = 2
SECTION_GAP = 6
SECTION_SPACING = 2 * SECTION_PAD + SECTION_GAP + SECTION_HEADER_HEIGHT
LIST_START_Y = HEADER_HEIGHT + CONTENT_MARGIN_Y + SECTION_HEADER_HEIGHT + SECTION_PAD

ROW_STEP_Y = 28
ROW_BUTTON_INSET_Y = 2
ROW_BUTTON_HEIGHT = ROW_STEP_Y - 2 * ROW_BUTTON_INSET_Y
ROW_ART_X = PANEL_X + 7
ROW_ART_SIZE = 26
LIST_X = PANEL_X + 36
NAME_BUTTON_WIDTH = 196
NAME_BUTTON_PAD = 12
STAT_FONT_SIZE = 16
STAT_MIN_FONT_SIZE = 11
STAT_CELL_PAD = 2
STAT_ICON_SIZE = (16, 16)
STAT_ICON_RIGHT_INSET = 1

# (key, title row icon, width), left to right after the name button.
STAT_COLUMNS = (
    ("time", "Clock", 30),
    ("cost_materials", ui_elements.RESOURCE_ICONS["materials"], 48),
    ("cost_manpower", ui_elements.RESOURCE_ICONS["manpower"], 42),
    ("cost_fuel", ui_elements.RESOURCE_ICONS["fuel"], 42),
    ("attack", c.ICON_ATTACK, 46),
    ("defense", c.ICON_DEFENSE, 38),
    ("health", c.ICON_HEALTH, 46),
    ("speed", ui_elements.ICON_SPEED, 24),
    ("bombard_attack", c.ICON_BOMBARDMENT, 40),
    ("bombard_range", ui_elements.ICON_BOMBARD_RANGE, 26),
)
COST_COLUMNS = ("time", "cost_materials", "cost_manpower", "cost_fuel")
COMBAT_COLUMNS = ("attack", "defense", "health", "speed")
BOMBARD_COLUMNS = ("bombard_attack", "bombard_range")


def _stat_column_edges():
    """Return the left and right edge of each stat column."""
    edges, x = {}, LIST_X + NAME_BUTTON_WIDTH + 4
    for key, _icon, width in STAT_COLUMNS:
        edges[key] = (x, x + width)
        x += width
    return edges


STAT_COLUMN_EDGES = _stat_column_edges()
# Building rows show their output in place of the combat stats.
OUTPUT_X = STAT_COLUMN_EDGES["attack"][0] + 14
OUTPUT_ENTRY_GAP = 10
AIR_DAMAGE_RIGHT = PANEL_X + PANEL_WIDTH - 8

# While a mod is open in the Mod Maker, a button at the end of each row opens that row's item there.
# The table gets this much wider for it, and the queue panel gets narrower.
MOD_EDIT_SIZE = (34, ROW_BUTTON_HEIGHT)
MOD_EDIT_COLUMN_WIDTH = 40

# Production queues, right of the table
QUEUE_PANEL_X = 660
QUEUE_PANEL_RIGHT = c.SCREEN_WIDTH - 20

# Infantry/Artillery/missile rows: variant mode toggles ("Mot"/"Mec"/"IFV",
# Artillery's single "Hvy", or "SR"/"MR"/"IR"/"IC") sit where the button
# normally starts. The button gets narrower, so its right edge and the stat
# columns stay aligned with every other row.
VARIANT_TOGGLE_SIZE = (26, ROW_BUTTON_HEIGHT)
INFANTRY_MODE_BTN_GAP = 2
INFANTRY_MODE_TO_MAIN_GAP = 2


def variant_block_width(count):
    """Width of `count` variant-toggle squares plus the gap to the main button."""
    return VARIANT_TOGGLE_SIZE[0] * count + INFANTRY_MODE_BTN_GAP * (count - 1) + INFANTRY_MODE_TO_MAIN_GAP


# Heavy Artillery rides Artillery's own research (see
# c.UNIT_TECH_KEY_OVERRIDES) rather than a separate gate tech, so unlike
# the Infantry variants it's always available once the row itself
# is being drawn at all - there's nothing separate to grey it out for.
ARTILLERY_VARIANTS = (
    ("heavy", "Heavy Artillery", "Hvy", True),
)

# The missile row builds the first of these a country has unless a toggle is on.
MISSILE_DEFAULT_FAMILIES = ("V2 Rocket", "V1 Flying Bomb")
# (mode key, name-swap target, toggle label), left to right.
MISSILE_VARIANTS = (
    ("srbm", "SRBM", "SR"),
    ("mrbm", "MRBM", "MR"),
    ("irbm", "IRBM", "IR"),
    ("icbm", "ICBM", "IC"),
)
MISSILE_VARIANT_FAMILIES = tuple(family for _key, family, _label in MISSILE_VARIANTS)
MISSILE_FAMILIES = MISSILE_DEFAULT_FAMILIES + MISSILE_VARIANT_FAMILIES


def _no_action():
    """The callback of a list button that is shown but cannot be used."""


def resolve_variant(mode, variants):
    """Validates a stored mode against current research, returning the
    (possibly corrected) mode and its unit-name prefix swap target."""
    for key, prefix, _label, available in variants:
        if mode == key:
            return (key, prefix) if available else ("normal", None)
    return "normal", None

# Clicks only register between the header band and the resource bar, so a
# button that has scrolled behind either one stays visible but inert.
CLICK_GUARD_TOP = HEADER_HEIGHT
CLICK_GUARD_BOTTOM = c.SCREEN_HEIGHT - resource_hud.BAR_HEIGHT

# Scroll feel
SCROLL_WHEEL_STEP = 50
SCROLL_LERP = 0.15

# --- Section panels: (attr prefix, label, border, text color) ---
# Each entry paints one colored block behind its rows. Adding a section means
# adding a row here plus the matching self.<prefix>_start_y / _end_y markers.
SECTION_PANELS = [
    ("admin",    "ADMINISTRATION",     (150, 100, 200), (200, 150, 255)),
    ("other",    "GENERAL BUILDINGS",  (200, 100, 30),  (255, 150, 50)),
    ("infantry", "INFANTRY",           (50, 150, 50),   c.COLOR_SUCCESS_GREEN),
    ("tank",     "TANKS",              (40, 120, 40),   (80, 200, 80)),
    ("navy",     "NAVAL FORCES",       (50, 50, 150),   (100, 150, 255)),
    ("air",      "AIR",                (200, 50, 50),   (255, 100, 100)),
    ("custom",   "CUSTOM",             (200, 180, 50),  (255, 220, 100)),
]

BAR_YIELD_COLOR = (150, 255, 150)
BAR_STAT_COLOR = (200, 200, 200)
BAR_PENALTY_COLOR = (255, 100, 100)
ROW_STRIPE_COLOR = (0, 0, 0, 45)

class Production_Screen(Screen):
    back_state = "MAP"

    def __init__(self):
        super().__init__()
        self.bg_color = (25, 25, 25)
        self.target_province = None
        self.map_screen = None
        self.btn_back = None
        self.cancel_hitboxes = []
        self.rush_hitboxes = []
        
        self.unit_library = queries.get_unit_library(self.map_screen)
        self.building_library = queries.get_building_library(self.map_screen)
        self.tech_tree = queries.get_tech_tree(self.map_screen)
        
        self.active_bars = []
        # Each section's rendered panel and its offset in the scrolling list.
        self.section_faces = []
        self.queue_cards = {}
        self.queue_cards_state = None

        # Scroll variables
        self.scroll_y = 0
        self.scroll.value = 0
        self.scroll.limit = 0

        # Which variant the single combined Infantry row currently builds -
        # "normal", "motorized", or "mechanized". Purely a UI selection, not
        # game state, so it isn't persisted - see start_with_province.
        self.infantry_mode = "normal"

        # Each custom infantry stage has its own vehicle toggle.
        # custom_production_units stores the regular infantry stage name.
        self.custom_infantry_modes = {}

        # Mirrors infantry_mode/custom_infantry_modes above, but for the single
        # Artillery/Heavy Artillery toggle - "normal" or "heavy".
        self.artillery_mode = "normal"
        self.custom_artillery_modes = {}

        # The same pair for the missile row - "normal" or a MISSILE_VARIANTS key.
        self.missile_mode = "normal"
        self.custom_missile_modes = {}

    def on_enter(self, app, previous):
        game_map = app.states["MAP"]
        if previous is app.states["MOD_MAKER"]:
            # The player continues at the same row, with the same unit choices.
            self.refresh_ui()
        elif game_map.selected_province:
            self.start_with_province(game_map.selected_province, game_map)

    def can_edit_realtime(self):
        return queries.require_realtime_turn_open(self.map_screen, "production")

    def _mark_draft_changed(self):
        """Invalidate presentation and queue one real-time draft sync per edit."""
        self.map_screen.invalidate_map_presentation_cache()

    def exit_screen(self):
        if c.MAP_NAVIGATION_MODE == "CLASSIC":
            # Classic: Back lands on the plain province menu, tile still
            # selected. (The view-mode row only ever switches the map overlay
            # in Classic -- see navigate_view_mode -- so this is the only path
            # that leaves Production at all.)
            super().exit_screen()
            return

        # Preemptive: Back means leaving this province's screens entirely --
        # land on the bare map, not back on its province menu. (Resources/Blank
        # in the view-mode row go through navigate_view_mode instead, which
        # keeps the tile selected -- that's the "regular province menu" path.)
        if self.map_screen:
            self.map_screen.deselect_province()
        super().exit_screen()

    def handle_events(self, events):
        # Override to block all interaction
        if self.map_screen.session.tactical_mode:
            for event in events:
                if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                    if self.btn_back and self.btn_back.rect.collidepoint(event.pos):
                        self.exit_screen() # Allow back button explicitly
                    else:
                        self.map_screen.show_feedback("In tactical mode you cannot change national production.")
            return

        super().handle_events(events)

    def handle_orders_key(self):
        """E. Same as clicking the Units button in the view-mode row; also
        jumps screens when the Keybinds screen's per-key toggle is on -- see
        screens.game.map_input.handle_view_mode_keybind."""
        if self.map_screen.session.tactical_mode:
            return
        map_input.handle_view_mode_keybind(self.map_screen, "UNITS", "ORDERS", origin=self)

    def handle_economy_key(self):
        """R. Same as clicking the Economy button in the view-mode row; also
        jumps screens when the Keybinds screen's per-key toggle is on -- see
        screens.game.map_input.handle_view_mode_keybind."""
        if self.map_screen.session.tactical_mode:
            return
        map_input.handle_view_mode_keybind(self.map_screen, "ECONOMY", "ECONOMY", origin=self)

    def handle_terrain_key(self):
        map_input.handle_map_layer_keybind(self.map_screen, "TERRAIN")

    def handle_political_key(self):
        map_input.handle_map_layer_keybind(self.map_screen, "POLITICAL")

    def handle_relations_key(self):
        map_input.handle_map_layer_keybind(self.map_screen, "RELATIONS")

    def handle_cores_key(self):
        map_input.handle_map_layer_keybind(self.map_screen, "CORES")

    def handle_factions_key(self):
        map_input.handle_map_layer_keybind(self.map_screen, "FACTIONS")

    def handle_resources_key(self):
        if self.map_screen.session.tactical_mode:
            return
        map_input.handle_view_toggle_keybind(self.map_screen, "RESOURCES", origin=self)

    def handle_blank_key(self):
        if self.map_screen.session.tactical_mode:
            return
        map_input.handle_view_toggle_keybind(self.map_screen, "BLANK", origin=self)

    def handle_toggle_names_key(self):
        map_input.handle_toggle_names_keybind(self.map_screen)

    def start_with_province(self, province, map_ref):
        self.target_province = province
        self.map_screen = map_ref
        self.scroll_y = 0
        self.scroll.value = 0
        for scroll in self.queue_scrolls.values():
            scroll.value = 0
        self.infantry_mode = "normal"
        self.custom_infantry_modes = {}
        self.artillery_mode = "normal"
        self.custom_artillery_modes = {}
        self.missile_mode = "normal"
        self.custom_missile_modes = {}
        self.refresh_ui()

    def enforce_scroll_bounds(self):
        self.scroll.value = max(self.scroll.limit, min(self.scroll.value, 0))
        self.scroll_y = max(self.scroll.limit, min(self.scroll_y, 0))

    def update(self):
        super().update()
        self.enforce_scroll_bounds()
        if abs(self.scroll_y - self.scroll.value) > 0.5:
            self.scroll_y += (self.scroll.value - self.scroll_y) * SCROLL_LERP

        # Keep scrollable buttons pinned to the list. They stay visible (the
        # ProductionChromeOverlay draws over them once they slide behind the
        # header/resource-HUD bars) but a click only registers while the click
        # itself lands clear of those bars, so a still-visible sliver of a
        # button stays clickable and no sfx sneaks through on the hidden part.
        for el in self.elements:
            if getattr(el, 'is_scrollable', False):
                el.rect.y = el.base_y + int(self.scroll_y)
                el.click_guard = lambda: CLICK_GUARD_TOP <= pygame.mouse.get_pos()[1] <= CLICK_GUARD_BOTTOM

    def _add_scroll_button(self, x_pos, row_y, color, text, callback,
                           size=(NAME_BUTTON_WIDTH, ROW_BUTTON_HEIGHT), font_preset="button_small"):
        """Creates one of the production screen's scrollable list buttons
        (building/unit/manage rows) and registers it in self.elements."""
        y_offset = row_y + ROW_BUTTON_INSET_Y
        btn = Button(x_pos, y_offset + int(self.scroll_y), size, color, text, callback, font_preset=font_preset)
        btn.fit_text = btn.fit_single_line = True
        btn.base_y = y_offset
        btn.is_scrollable = True
        self.elements.append(btn)
        return btn

    def _add_mod_edit_button(self, category, item):
        """Put the open mod's Edit button at the end of the current row."""
        if self.editable_mod is None:
            return
        self._add_scroll_button(PANEL_X + PANEL_WIDTH, self._list_y, "purple", "Edit",
                                lambda: mod_maker.open_mod_maker(self, self.editable_mod, category, item),
                                size=MOD_EDIT_SIZE, font_preset="tiny")

    @property
    def _table_width(self):
        return PANEL_WIDTH + (MOD_EDIT_COLUMN_WIDTH if self.editable_mod is not None else 0)

    def _queue_panel_rect(self):
        left = QUEUE_PANEL_X + self._table_width - PANEL_WIDTH
        top = HEADER_HEIGHT + CONTENT_MARGIN_Y
        return pygame.Rect(left, top, QUEUE_PANEL_RIGHT - left, CLICK_GUARD_BOTTOM - CONTENT_MARGIN_Y - top)

    @property
    def queue_scrolls(self):
        """One scrolling pane per production queue."""
        return {queue: self.scroll_state(queue) for queue, _label, _type in recruit_ui.QUEUE_COLUMNS}

    def _add_section(self, prefix, add_rows):
        """Add one section's rows. A section without rows takes no space."""
        start_y = self._list_y
        setattr(self, f"{prefix}_start_y", start_y)
        add_rows()
        setattr(self, f"{prefix}_end_y", self._list_y)
        if self._list_y > start_y:
            self._list_y += SECTION_SPACING

    def refresh_ui(self):
        self.btn_back = make_back_button(self.exit_screen)
        self.view_mode_buttons = view_mode_buttons.build(
            lambda mode: map_input.navigate_view_mode(self.map_screen, mode, origin=self))
        view_mode_buttons.sync_highlight(self.view_mode_buttons, self.map_screen.secondary_mode)
        self.elements = [self.btn_back, *self.view_mode_buttons]

        self.active_bars = []
        self.queue_cards_state = None
        self.editable_mod = mod_maker.editable_mod(self.map_screen)
        self._list_y = LIST_START_Y

        self._add_section("admin", self._add_administrative_rows)
        self._add_section("other", self._add_building_rows)
        self._add_unit_sections()
        self._add_section("custom", self._add_custom_unit_rows)

        # Calculate maximum scroll distance
        # Negative floor, matching ScrollState.limit -- see enforce_scroll_bounds.
        self.scroll.limit = min(0, CLICK_GUARD_BOTTOM - CONTENT_MARGIN_Y - SECTION_PAD - self.custom_end_y)

        # The table's pane ends where the queue panel starts, because the queues scroll on their own.
        self.scroll.content_rect = pygame.Rect(0, CLICK_GUARD_TOP, self._queue_panel_rect().x,
                                               CLICK_GUARD_BOTTOM - CLICK_GUARD_TOP)
        self.section_faces = [self._build_section_face(*section) for section in SECTION_PANELS
                              if getattr(self, f"{section[0]}_end_y") > getattr(self, f"{section[0]}_start_y")]

    def _spectator_locked(self):
        return self.map_screen.session.player_country == "Spectator" and not c.SPECTATOR_CAN_EDIT_PRODUCTION

    def _owner_research(self):
        owner = self.target_province.get("owner")
        return self.map_screen.world.nation_data.get(owner, {}).get("research", {})

    def _can_produce(self):
        return self.can_edit_realtime() and production_actions.production_permission(
            self.map_screen, self.target_province.get("owner"), self.target_province)

    def _add_building_row(self, color, text, callback, stats, *, enabled, building=None):
        button = self._add_scroll_button(LIST_X, self._list_y, color, text, callback)
        button.apply_state(enabled=enabled, color=color)
        if building:
            self._add_mod_edit_button("buildings", queries.get_base_item_name(building))
        self._finish_row({**stats, "row_symbol": building or recruit_ui.ADMINISTRATION_SYMBOL}, "BUILDING")

    def _finish_row(self, stats, row_type):
        """Record the current row's stats for the table and move to the next row."""
        row = pygame.Rect(PANEL_X, self._list_y, self._table_width, ROW_STEP_Y)
        self.active_bars.append((row, stats, self._list_y, row_type))
        self._list_y += ROW_STEP_Y

    def _add_administrative_rows(self):
        province = self.target_province
        owner = province.get("owner")
        for action, color, label, callback, labels in (
                ("CORE", "purple", "Core Territory", self.start_coring,
                 {"queued": "Coring...", "reach": "Cannot Core"}),
                ("REMOVE_CORE", "red", "Remove Cores", self.start_remove_cores,
                 {"queued": "Removing Cores...", "reach": "Cannot Remove",
                  "foreign_cores": "No Foreign Cores", "garrison": "Needs Garrison"})):
            quote = production_actions.preview_production(
                self.map_screen, owner, province, "building_queue", {"order_type": action})
            blocker = quote.blocker[0] if quote.blocker else None
            if blocker in ("disabled", "cored"):
                continue
            permitted = self._can_produce()
            enabled = not blocker and permitted
            if blocker == "queued" or permitted:
                label = labels.get(blocker, label)
            stats = {"time": quote.order["turns_remaining"], **quote.cost}
            self._add_building_row(color if enabled else "grey", label, callback, stats, enabled=enabled)

    def _add_building_rows(self):
        province = self.target_province
        owner = province.get("owner")
        research = self._owner_research()
        factory_multiplier = politics.factory_output_multiplier(self.map_screen.world.nation_data, owner)
        non_core_multiplier = politics.axis_effect(self.map_screen.world.nation_data, owner, "non_core_building_output")

        for group_id in queries.building_lines(self.building_library):
            target = queries.next_building_in_group(group_id, province.get("buildings", []), self.building_library)
            if not target:
                continue

            quote = production_actions.preview_production(
                self.map_screen, owner, province, "building_queue", {"item_name": target},
                building_library=self.building_library)
            blocker = quote.blocker[0] if quote.blocker else None
            if blocker == "prerequisite":
                continue
            data = {"time": quote.order["turns_remaining"], "group": quote.order["group"], **quote.cost}
            # Compare this building chain only; unrelated buildings retain their yields.
            output, data["previous_yields"] = queries.group_yields(
                province, target, research, self.building_library, context=self.map_screen,
                factory_multiplier=factory_multiplier, non_core_multiplier=non_core_multiplier)
            data.update({f"prod_{res}": amount for res, amount in output.items()})
            enabled = not blocker and self._can_produce()
            label = "Building..." if blocker == "queued" else recruit_ui.fitted_name(
                target, queries.get_condensed_building_name(target), NAME_BUTTON_WIDTH - NAME_BUTTON_PAD)
            self._add_building_row("orange" if enabled else "grey", label,
                                   lambda t=target: self.start_construction(t), data, enabled=enabled, building=target)

    def _add_unit_row(self, unit_name, btn_color, x_offset=0):
        province = self.target_province
        quote = production_actions.preview_production(
            self.map_screen, province.get("owner"), province, "unit_queue",
            {"unit_type": unit_name}, unit_library=self.unit_library)
        can_activate = self._can_produce()
        enabled = can_activate and not quote.blocker
        # The click still explains why this displayed unit cannot be built here.
        width = NAME_BUTTON_WIDTH - x_offset
        label = recruit_ui.fitted_name(queries.get_unit_display_name(unit_name, self.unit_library),
                                       queries.get_condensed_unit_name(unit_name, self.unit_library), width - NAME_BUTTON_PAD)
        self._add_scroll_button(LIST_X + x_offset, self._list_y, btn_color if enabled else "grey", label,
                                (lambda: self.buy_unit(unit_name)) if can_activate else _no_action,
                                size=(width, ROW_BUTTON_HEIGHT))

        stats = {**self._trained_stats(unit_name), **quote.cost, "time": quote.order["turns_remaining"], "row_symbol": unit_name}
        air_damage = stats.get("air_attack_multiplier", 1.0)
        if stats.get("air_role") == "fighter" or air_damage != 1:
            stats["air_damage"] = air_damage
        self._add_mod_edit_button("units", queries.get_base_item_name(unit_name))
        self._finish_row(stats, "UNIT")

    def _add_variant_toggles(self, mode, set_mode, variants):
        """Draws the variant toggle squares at the row's left edge (see
        variant_block_width). Always drawn, disabled/greyed when the
        corresponding tech isn't researched. `set_mode(key)` should flip to
        that mode, or back to 'normal' if it's already active."""
        toggle_x = LIST_X
        spectator_locked = self._spectator_locked()
        for key, _prefix, label, available in variants:
            toggle_color = "orange" if (available and mode == key) else "blue"
            toggle_cb = (lambda k=key: set_mode(k)) if (available and not spectator_locked) else _no_action
            toggle_btn = self._add_scroll_button(toggle_x, self._list_y, toggle_color, label, toggle_cb,
                                                  size=VARIANT_TOGGLE_SIZE, font_preset="tiny")
            toggle_btn.disabled = not available or spectator_locked
            toggle_x += VARIANT_TOGGLE_SIZE[0] + INFANTRY_MODE_BTN_GAP

    def _add_variant_row(self, variants, get_mode, store_mode, unit_for_prefix, btn_color):
        """One production button with variant toggles to its left, so a family's
        variants share a row. `unit_for_prefix` names the unit the chosen variant
        builds, or None when there is nothing to build."""
        mode, prefix = resolve_variant(get_mode(), variants)
        store_mode(mode)
        unit_name = unit_for_prefix(prefix)
        if unit_name is None:
            return

        def set_mode(new_mode):
            # Clicking the already-active mode toggles it back off.
            store_mode(new_mode if get_mode() != new_mode else "normal")
            self.refresh_ui()

        self._add_variant_toggles(mode, set_mode, variants)
        self._add_unit_row(unit_name, btn_color, x_offset=variant_block_width(len(variants)))

    def _unit_in_variant_family(self, prefix, unit_name):
        """The same tier as `unit_name` in the family named by `prefix`."""
        if not prefix:
            return unit_name
        tier = queries.get_unit_tier(unit_name, context=self.map_screen)
        return queries.get_unit_for_family_tier(self.unit_library, prefix, tier, context=self.map_screen)

    def _add_infantry_row(self, variants):
        """Single combined Infantry row: a Mot/Mec/IFV toggle to the left of
        the production button picks which variant it builds (they all share
        Infantry's own current year - see queries.get_infantry_family_year),
        instead of separate rows per variant."""
        base_year = queries.get_infantry_family_year("infantry_type", self._owner_research(), self.tech_tree)
        if base_year is None:
            return
        self._add_variant_row(
            variants, lambda: self.infantry_mode, lambda mode: setattr(self, "infantry_mode", mode),
            lambda prefix: queries.get_unit_for_family_tier(self.unit_library, prefix or "Infantry Type", base_year,
                                                            context=self.map_screen),
            "green")

    def _add_artillery_row(self):
        """Single combined Artillery row: a Hvy toggle to the left of the
        production button switches to Heavy Artillery, which shares
        Artillery's own research level exactly (see
        c.UNIT_TECH_KEY_OVERRIDES) instead of getting a row of its own."""
        highest_unlocked = self._highest_unlocked_tier("Artillery")
        if highest_unlocked is None:
            return
        self._add_variant_row(
            ARTILLERY_VARIANTS, lambda: self.artillery_mode, lambda mode: setattr(self, "artillery_mode", mode),
            lambda prefix: self._unit_in_variant_family(prefix, highest_unlocked), "green")

    def _add_missile_row(self):
        """Single combined missile row: an SR/MR/IR/IC toggle to the left of the
        production button picks a ballistic missile. With no toggle on, the row
        builds the V2 Rocket, or the V1 Flying Bomb before the V2 is researched."""
        # The variants come last so a country without a V1 or V2 still gets the row.
        default = next(filter(None, map(self._highest_unlocked_tier, MISSILE_FAMILIES)), None)
        self._add_variant_row(
            self._missile_variants(), lambda: self.missile_mode, lambda mode: setattr(self, "missile_mode", mode),
            lambda prefix: self._highest_unlocked_tier(prefix) if prefix else default, "red")

    def _add_custom_variant_row(self, base_name, variants, modes, btn_color):
        """Give each custom entry its own independent variant toggle."""
        self._add_variant_row(
            variants, lambda: modes.get(base_name, "normal"), lambda mode: modes.__setitem__(base_name, mode),
            lambda prefix: self._unit_in_variant_family(prefix, base_name), btn_color)

    def _highest_unlocked_tier(self, group_name):
        """Return the latest unlocked equipment stage or numbered tier in a family."""
        research = self._owner_research()
        highest_lvl, highest_unlocked = -1, None
        for name in self.unit_library:
            if queries.get_base_unit_name(name, context=self.map_screen) == group_name:
                lvl = queries.get_unit_tier(name, self.unit_library, context=self.map_screen)
                if queries.is_unit_unlocked(name, research, self.unit_library, context=self.map_screen) and lvl > highest_lvl:
                    highest_lvl, highest_unlocked = lvl, name
        return highest_unlocked

    def _trained_stats(self, unit_name):
        training = queries.get_unit_training(self._owner_research(), context=self.map_screen)
        return queries.get_trained_unit_stats(unit_name, self.unit_library, training, context=self.map_screen)

    def _unit_speed_sort_key(self, unit_name):
        # Fastest-to-build units float to the top of their category;
        # materials cost is the tiebreaker when build time is equal.
        stats = self._trained_stats(unit_name)
        return (stats.get('production_time', 0), stats.get('cost_materials', 0))

    def _add_unit_group_rows(self, groups, btn_color):
        research = self._owner_research()
        unlocked_units = []
        for group_name in groups:
            if queries.is_unit_obsolete(group_name, research):
                continue

            highest_unlocked = None
            tech_key = queries.get_unit_tech_key(group_name, context=self.map_screen)

            if tech_key in ("infantry_type", "motorized_infantry", "mechanized_infantry", "infantry_fighting_vehicle"):
                year = queries.get_infantry_family_year(tech_key, research, self.tech_tree)
                if year is not None:
                    highest_unlocked = queries.get_unit_for_family_tier(self.unit_library, group_name, year, context=self.map_screen)
            else:
                highest_unlocked = self._highest_unlocked_tier(group_name)

            if highest_unlocked:
                unlocked_units.append(highest_unlocked)

        for unit_name in sorted(unlocked_units, key=self._unit_speed_sort_key):
            self._add_unit_row(unit_name, btn_color)

    def _infantry_variants(self):
        """(mode key, name-swap target, toggle label, available) for every
        non-regular variant, left to right. Whether Motorized/Mechanized/IFV
        Infantry are unlocked at all (Trucks/APCs/IFV researched) is shared by the
        main Infantry row and every custom Infantry row, since the toggle's
        availability isn't per-year, just global."""
        research = self._owner_research()
        return tuple(
            (key, family, label, queries.get_infantry_family_year(tech, research, self.tech_tree) is not None)
            for key, family, label, tech in (
                ("motorized", "Motorized Infantry Type", "Mot", "motorized_infantry"),
                ("mechanized", "Mechanized Infantry Type", "Mec", "mechanized_infantry"),
                ("ifv", "Infantry Fighting Vehicle Type", "IFV", "infantry_fighting_vehicle"),
            ))

    def _missile_variants(self):
        """MISSILE_VARIANTS with each one's availability from current research."""
        return tuple((key, family, label, self._highest_unlocked_tier(family) is not None)
                     for key, family, label in MISSILE_VARIANTS)

    def _add_unit_sections(self):
        # Mods can add families after this screen exists.
        infantry_groups, tank_groups, navy_groups, air_groups = queries.get_ordered_unit_groups(
            self.unit_library, context=self.map_screen)
        # Motorized/Mechanized/IFV are folded into the combined Infantry row above,
        # and Heavy Artillery into the combined Artillery row above - none of the
        # four are listed as their own group here.
        other_infantry_groups = [g for g in infantry_groups
                                  if g not in ("Infantry Type", "Motorized Infantry Type",
                                               "Mechanized Infantry Type", "Infantry Fighting Vehicle Type",
                                               "Artillery", "Heavy Artillery")]

        def add_infantry_rows():
            self._add_infantry_row(self._infantry_variants())
            self._add_artillery_row()
            self._add_unit_group_rows(other_infantry_groups, "green")

        def add_navy_rows():
            if self.target_province.get("is_coastal", False):
                self._add_unit_group_rows(navy_groups, "blue")

        def add_air_rows():
            # Every missile is folded into the combined missile row.
            self._add_unit_group_rows([g for g in air_groups if g not in MISSILE_FAMILIES], "red")
            self._add_missile_row()

        self._add_section("infantry", add_infantry_rows)
        self._add_section("tank", lambda: self._add_unit_group_rows(tank_groups, "green"))
        self._add_section("navy", add_navy_rows)
        self._add_section("air", add_air_rows)

    def _add_custom_unit_rows(self):
        # --- CUSTOM UNIT LOGIC ---
        # Lets a player build a specific researched tier (e.g. Medium Tank II) even
        # when a higher tier is researched and would otherwise be the only option shown.
        owner_nation = self.target_province.get("owner")
        research = self._owner_research()
        p_data = self.map_screen.world.nation_data.get(owner_nation)
        owner_valid = p_data is not None

        custom_units = p_data.get("custom_production_units", []) if owner_valid else []
        valid_custom_units = [u for u in custom_units if u in self.unit_library and queries.is_unit_unlocked(u, research, context=self.map_screen)]
        if owner_valid and valid_custom_units != custom_units:
            p_data["custom_production_units"] = valid_custom_units
        custom_units = valid_custom_units

        if not owner_valid or self._spectator_locked():
            manage_color, manage_cb = "grey", _no_action
        else:
            manage_color, manage_cb = "pink", self.open_custom_unit_manager

        self._add_scroll_button(LIST_X, self._list_y, manage_color, "Edit Custom Units", manage_cb)
        self._list_y += ROW_STEP_Y

        # Stale entries (removed from the custom list since the last toggle) don't
        # need to stick around in the per-row toggle state.
        self.custom_infantry_modes = {k: v for k, v in self.custom_infantry_modes.items() if k in custom_units}
        self.custom_artillery_modes = {k: v for k, v in self.custom_artillery_modes.items() if k in custom_units}
        self.custom_missile_modes = {k: v for k, v in self.custom_missile_modes.items() if k in custom_units}

        infantry_variants = self._infantry_variants()
        missile_variants = self._missile_variants()
        for unit_name in sorted(custom_units, key=self._unit_speed_sort_key):
            base_name = queries.get_base_unit_name(unit_name, context=self.map_screen)
            if base_name == "Infantry Type":
                self._add_custom_variant_row(unit_name, infantry_variants, self.custom_infantry_modes, "yellow")
            elif base_name == "Artillery":
                self._add_custom_variant_row(unit_name, ARTILLERY_VARIANTS, self.custom_artillery_modes, "yellow")
            elif base_name == "V2 Rocket":
                self._add_custom_variant_row(unit_name, missile_variants, self.custom_missile_modes, "yellow")
            else:
                self._add_unit_row(unit_name, "yellow")

    def _can_start_administrative_action(self, order_type):
        return self._can_produce() and queries.is_administrative_action_enabled(
            order_type, self.map_screen.world.scenario_settings)

    def start_coring(self):
        if self._can_start_administrative_action("CORE"):
            self._submit_production("building_queue", {"order_type": "CORE"}, "Started Coring Territory")

    def start_remove_cores(self):
        if self._can_start_administrative_action("REMOVE_CORE"):
            self._submit_production("building_queue", {"order_type": "REMOVE_CORE"}, "Started Core Removal")

    def start_construction(self, b_name):
        self._submit_production("building_queue", {"order_type": "BUILDING", "item_name": b_name}, f"Started {b_name}")

    def buy_unit(self, unit_name):
        label = queries.get_unit_display_name(unit_name, self.unit_library)
        self._submit_production("unit_queue", {"unit_type": unit_name}, f"Production started: {label}")

    def _submit_production(self, queue, intent, feedback):
        if not self.map_screen or not self.can_edit_realtime():
            return
        owner = self.target_province.get("owner")
        try:
            production_actions.submit_production(
                self.map_screen, owner, self.target_province, queue, intent,
                unit_library=self.unit_library, building_library=self.building_library)
        except ValueError as error:
            self.map_screen.show_feedback(str(error))
            return
        self._mark_draft_changed()
        self.map_screen.show_feedback(feedback)
        self.refresh_ui()

    def open_custom_unit_manager(self):
        if not self.can_edit_realtime():
            return
        if not self.map_screen: return

        owner_nation = self.target_province.get("owner")
        p_data = self.map_screen.world.nation_data.get(owner_nation)
        if p_data is None: return

        player_research = p_data.get("research", {})
        current_custom = set(p_data.get("custom_production_units", []))

        # Group every unit the player currently has the research level for, regardless
        # of whether it's the group's highest tier (that restriction is what this menu exists to bypass).
        # Same category rule the production columns use. Motorized/Mechanized/
        # IFV Infantry, Heavy Artillery and the ballistic missiles aren't listed
        # separately - add the plain "Infantry Type <year>"/"Artillery <numeral>"/
        # "V2 Rocket <numeral>" entry here and use the toggles next to it on the
        # production screen's Custom row to build that variant instead.
        categorized = queries.get_grouped_units(
            self.unit_library, by_family=False,
            unit_filter=lambda name, stats: queries.is_unit_unlocked(name, player_research, context=self.map_screen), context=self.map_screen)

        for names in categorized.values():
            names[:] = [n for n in names
                        if queries.get_base_unit_name(n, context=self.map_screen) not in (
                            "Motorized Infantry Type", "Mechanized Infantry Type",
                            "Infantry Fighting Vehicle Type", "Heavy Artillery", *MISSILE_VARIANT_FAMILIES)]
            names.sort()


        items = []
        for category, names in categorized.items():
            if not names:
                continue
            items.append(SectionHeader(category))
            items.extend(CheckboxItem(name, queries.get_unit_display_name(name, self.unit_library),
                                      checked=name in current_custom) for name in names)

        def on_picked(picked):
            if picked is None:
                return
            p_data["custom_production_units"] = picked
            self._mark_draft_changed()
            self.refresh_ui()

        pickers.open_checkbox_list(
            self, "Manage Custom Production Units",
            "Select researched units to add to the Custom build category:",
            items, on_picked, confirm_label="Apply", searchable=True)

    def cancel_order(self, index, q_type):
        queue = "building_queue" if q_type == "building" else "unit_queue"
        recruit_ui.cancel_order(self.map_screen, self.target_province, queue,
                                self.target_province[queue][index], self.refresh_ui)

    def additional_events(self, event):
        for scroll in self.queue_scrolls.values():
            if event.type == pygame.MOUSEWHEEL:
                hovered = scroll.content_rect and scroll.content_rect.collidepoint(pygame.mouse.get_pos())
                if not hovered or scroll.limit >= 0:
                    continue
            if self.handle_list_scroll(event, scroll, content=True, refresh=False):
                return

        if event.type == pygame.MOUSEWHEEL:
            self.scroll.value += event.y * SCROLL_WHEEL_STEP
            self.enforce_scroll_bounds()

        # Content-drag moves the pane's target (not the displayed scroll_y) so a drag eases in
        # exactly like the wheel does, via the same lerp in update(). refresh=False
        # since update() already repositions every is_scrollable button off
        # base_y + scroll_y each frame -- no need to rebuild the whole list per pixel.
        if self.handle_content_drag(event, refresh=False):
            self.enforce_scroll_bounds()
            return

        # The wheel also reports button presses, and a touch drag starts with one.
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1 and not getattr(event, "mobile_drag", False):
            if self.map_screen.session.player_country == "Spectator" and not c.SPECTATOR_CAN_EDIT_PRODUCTION:
                return
                
            for rect, index in self.rush_hitboxes:
                if rect.collidepoint(event.pos):
                    recruit_ui.toggle_rush(self.map_screen, self.target_province, index, self.refresh_ui)
                    return

            for rect, index, q_type in self.cancel_hitboxes:
                if rect.collidepoint(event.pos):
                    self.cancel_order(index, q_type)
                    return

    def additional_draw(self, surface):
        if not self.target_province: return

        # Fixed header + resource HUD, drawn first now that the scrolling content
        # below is genuinely clipped to the list pane's content rect instead of needing a
        # chrome layer painted over it afterwards to hide whatever slid behind it.
        self.draw_chrome(surface)

        # --- DRAW SCROLLING CONTENT ---
        with ui_bars.clip_scroll_region(surface, self.scroll.content_rect):
            for face, y in self.section_faces:
                surface.blit(face, (PANEL_X, y + int(self.scroll_y)))

    def _build_section_face(self, prefix, label, border, text_color):
        """Render a section's panel, title row, pictures, and stats. Its buttons are drawn over it."""
        start_y, end_y = getattr(self, f"{prefix}_start_y"), getattr(self, f"{prefix}_end_y")
        top = start_y - SECTION_PAD - SECTION_HEADER_HEIGHT
        face = pygame.Surface((self._table_width, end_y + SECTION_PAD - top))
        ui_elements.draw_pixel_background(face, face.get_rect(), PRODUCTION_PANEL_STYLES[prefix])
        face.fill(tuple(channel // 2 for channel in border), (0, 0, face.get_width(), SECTION_HEADER_HEIGHT))
        header_y = SECTION_HEADER_HEIGHT // 2
        title = fonts.get("normal").render(label, True, text_color)
        face.blit(title, title.get_rect(midleft=(PANEL_LABEL_X - PANEL_X, header_y)))

        stripe = pygame.Surface((face.get_width(), ROW_STEP_Y), pygame.SRCALPHA)
        stripe.fill(ROW_STRIPE_COLOR)
        for y in range(start_y + ROW_STEP_Y, end_y, 2 * ROW_STEP_Y):
            face.blit(stripe, (0, y - top))

        rows = [(stats, y - top + ROW_STEP_Y // 2, row_type) for _rect, stats, y, row_type in self.active_bars
                if start_y <= y < end_y]
        units = [stats for stats, _y, row_type in rows if row_type == "UNIT"]
        bombards = any(map(queries.get_bombardment_stats, units))
        shown = (COST_COLUMNS if rows else ()) + (COMBAT_COLUMNS if units else ()) + (BOMBARD_COLUMNS if bombards else ())
        for key, icon_name, _width in STAT_COLUMNS:
            icon = symbol_loader.get_symbol(icon_name, 1, style="classic", fit_size=STAT_ICON_SIZE) if key in shown else None
            if icon is not None:
                right = STAT_COLUMN_EDGES[key][1] - PANEL_X - STAT_ICON_RIGHT_INSET
                face.blit(icon, icon.get_rect(midright=(right, header_y)))
        if prefix == "other":
            self._draw_stat(face, "Output", BAR_YIELD_COLOR, header_y, left=OUTPUT_X)
        elif not bombards and any("air_damage" in stats for stats in units):
            self._draw_stat(face, "Air Dmg", BAR_STAT_COLOR, header_y, right=AIR_DAMAGE_RIGHT)

        for stats, y, row_type in rows:
            art = pygame.Rect(ROW_ART_X - PANEL_X, 0, ROW_ART_SIZE, ROW_ART_SIZE)
            art.centery = y
            recruit_ui.draw_item_art(face, art, stats["row_symbol"])
            for key in COST_COLUMNS:
                if stats.get(key):
                    self._draw_stat_cell(face, key, stats[key], c.COLOR_GOLD_HIGHLIGHT, y)
            if row_type == "UNIT":
                self._draw_unit_stats(face, stats, y, bombards)
            elif prefix == "other":
                self._draw_output(face, stats, y)
        pygame.draw.rect(face, border, face.get_rect(), 2)
        return face, top

    @staticmethod
    def _draw_stat(face, text, color, center_y, *, left=None, right=None, max_width=None):
        """Draw table text from one edge, at screen x coordinates, shrunk to a maximum width."""
        font = (fonts.get_size(STAT_FONT_SIZE) if max_width is None
                else recruit_ui.fitted_font(text, max_width, STAT_FONT_SIZE, STAT_MIN_FONT_SIZE))
        label = font.render(text, True, color)
        rect = (label.get_rect(midright=(right - PANEL_X, center_y)) if left is None
                else label.get_rect(midleft=(left - PANEL_X, center_y)))
        face.blit(label, rect)

    def _draw_stat_cell(self, face, key, value, color, center_y):
        left, right = STAT_COLUMN_EDGES[key]
        self._draw_stat(face, queries.format_number(value), color, center_y, right=right - STAT_CELL_PAD,
                        max_width=right - left - 2 * STAT_CELL_PAD)

    def _draw_unit_stats(self, face, stats, center_y, section_bombards):
        for key in COMBAT_COLUMNS:
            if stats.get(key):
                self._draw_stat_cell(face, key, stats[key], BAR_STAT_COLOR, center_y)
        bombard = queries.get_bombardment_stats(stats)
        if bombard:
            for key, value in zip(BOMBARD_COLUMNS, bombard):
                self._draw_stat_cell(face, key, value, BAR_STAT_COLOR, center_y)
        if "air_damage" in stats:
            multiplier = stats["air_damage"]
            # The title row names this value unless the section uses these columns for bombardment.
            text = f"Air x{multiplier:g}" if section_bombards else f"x{multiplier:g}"
            self._draw_stat(face, text, BAR_PENALTY_COLOR if multiplier < 1 else c.COLOR_SUCCESS_GREEN, center_y,
                            right=AIR_DAMAGE_RIGHT, max_width=AIR_DAMAGE_RIGHT - STAT_COLUMN_EDGES["speed"][1])

    def _draw_output(self, face, stats, center_y):
        """Draw a building's old and new output for each resource, shrunk together to fit the row."""
        entries = []
        for resource in c.ECON_RESOURCE_KEYS:
            previous, new = stats["previous_yields"][resource], stats.get(f"prod_{resource}", 0)
            if previous or new:
                sign = "+" if new > 0 else ""
                entries.append((resource, f"{queries.format_number(previous)} -> ", f"{sign}{queries.format_number(new)}"))
        if not entries:
            self._draw_stat(face, "None", BAR_YIELD_COLOR, center_y, left=OUTPUT_X)
            return
        fixed_width = len(entries) * (STAT_ICON_SIZE[0] + 4 + OUTPUT_ENTRY_GAP)
        text = "".join(old + new for _resource, old, new in entries)
        font = recruit_ui.fitted_font(text, AIR_DAMAGE_RIGHT - OUTPUT_X - fixed_width, STAT_FONT_SIZE, STAT_MIN_FONT_SIZE)
        x = OUTPUT_X - PANEL_X
        for resource, old, new in entries:
            icon = symbol_loader.get_symbol(ui_elements.RESOURCE_ICONS[resource], 1, style="classic", fit_size=STAT_ICON_SIZE)
            if icon is not None:
                face.blit(icon, icon.get_rect(center=(x + STAT_ICON_SIZE[0] // 2, center_y)))
            x += STAT_ICON_SIZE[0] + 4
            for value, color in ((old, c.COLOR_GOLD_HIGHLIGHT), (new, BAR_YIELD_COLOR)):
                label = font.render(value, True, color)
                face.blit(label, label.get_rect(midleft=(x, center_y)))
                x += label.get_width()
            x += OUTPUT_ENTRY_GAP

    def draw_chrome(self, surface):
        """Fixed header + resource HUD."""
        if not self.target_province: return

        pygame.draw.rect(surface, self.bg_color, (0, 0, c.SCREEN_WIDTH, HEADER_HEIGHT))
        title_font = fonts.get("heading1")

        # Determine the name to display at the top of the production queue!
        owner_nation = self.target_province.get("owner", "Unclaimed")
        owner_name = self.map_screen.world.nation_data.get(owner_nation, {}).get("name", owner_nation)
        surface.blit(title_font.render(f"{owner_name} Production", True, c.COLOR_WHITE), HEADER_TITLE_POS)

        resource_hud.draw_resource_bar(surface, self.map_screen, target_nation=owner_nation,
                                       start_x=view_mode_buttons.RESOURCE_BAR_OFFSET_X)

        # Draw Queue (Returns hitbox rectangles for the event handler)
        # Drawing uses the silent turn check. _can_produce shows feedback when the turn is closed.
        can_edit = queries.realtime_turn_open(self.map_screen) and production_actions.production_permission(
            self.map_screen, self.target_province.get("owner"), self.target_province)
        panel_rect = self._queue_panel_rect()
        state = recruit_ui.queue_state(self.map_screen, self.target_province)
        if state != self.queue_cards_state:
            self.queue_cards = recruit_ui.build_queue_cards(self.map_screen, self.target_province, panel_rect.width)
            self.queue_cards_state = state
        self.cancel_hitboxes, self.rush_hitboxes = recruit_ui.draw_queue_panel(
            surface, panel_rect, self.target_province, self.queue_cards, self.queue_scrolls, can_edit)

