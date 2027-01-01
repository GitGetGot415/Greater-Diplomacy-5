"""Per-unit command controls shared by the Orders and Tactical Orders screens.

Both screens list unit rows over the live map. A row shows one unit's icon,
name, health, and current order. A commandable row also gets the icon commands
(convert, disband, repair, rename, upgrade, and bombard or air mission) and a
cancel box. This module owns the rules each command checks before it calls
``map_logic.actions.unit_actions``, map targeting for bombardment, the embedded
battle panel, and the map input that both screens share. ``unit_command_rows``
draws the rows, and ``aircraft_commands`` owns the aircraft missions.

Each screen keeps its own layout, header, roster, and navigation.
"""

import pygame
import data.constants as c
from data.io import keybind_io
from ui.navigation.screen import resolve_keybind
from ui.widgets.ui_elements import Button, MainTextField, field_text
from data import queries
from map_logic.actions import unit_actions
from ui.rendering import map_utils, order_arrows
from ui.panels import army_panel, map_top_right_layout
from screens.game import battle_screen, map_input
from ui import sound_effects
from data.number_utils import count_label
from ui.panels.aircraft_commands import AircraftCommandControls
from ui.panels.unit_command_rows import (
    ACTION_BUTTON_OFFSET_Y, ACTION_BUTTON_STEP_X, ACTION_COL_BOMBARD, ACTION_COL_CONVERT, ACTION_COL_DISBAND,
    ACTION_COL_RENAME, ACTION_COL_REPAIR, ACTION_COL_UPGRADE, ACTION_START_OFFSET_X, BATTLE_PANEL_GAP,
    BOMBARD_PREVIEW_ALPHA, BOMBARD_TARGET_COLOR, PANEL_HEIGHT, RENAME_BOX_OFFSET_X, RENAME_BOX_OFFSET_Y,
    RENAME_BOX_SIZE, UnitCommandRows, WHEEL_SCROLL_STEP,
)

UNIT_NAME_MAX_LENGTH = 50


class UnitCommandControls(AircraftCommandControls, UnitCommandRows):
    """Unit rows, unit commands, and map targeting for a command panel screen.

    Combine with ``Screen``: ``class X(UnitCommandControls, Screen)``. The
    screen provides ``PANEL_X``, ``PANEL_WIDTH``, ``panel_rect``,
    ``start_with_province``, ``inspect_province``, and ``refresh_ui``. Screens
    can override the ``_handle_panel_event``, ``_handle_map_selection_event``,
    and ``_cancel_box_region`` hooks.
    """
    rename_text = field_text(lambda screen: screen.rename_field)

    def _init_unit_commands(self):
        self.target_province = None
        self.map_screen = None
        self.cancel_rects = []
        self.action_buttons = []
        self.unit_row_icons = {}
        self.action_icons = {}
        self._row_order_summaries = {}
        # Object IDs of the listed aircraft that are aboard a carrier.
        self._aboard_unit_ids = frozenset()
        self._presentation_state = None
        self.battle_screen = None
        self.entered_from_combat_bubble = False
        self.return_to_province_menu = True
        self.renaming_unit_index = None
        self.renaming_unit_province = None
        self.renaming_unit_actual_index = None
        self.rename_field = MainTextField(0, 0, *RENAME_BOX_SIZE, max_length=UNIT_NAME_MAX_LENGTH, pad_x=5, font_preset="tiny")

        self._init_aircraft_commands()
        self.bombarding_unit_index = None
        self.bombarding_unit_province = None
        self.bombarding_unit_actual_index = None
        self._consume_bombard_target_release = False
        self.bombard_target_preview = set()
        self.targeting_label = "bombardment"

        # True on a province where the player commands nothing: every unit is
        # listed, none of them is editable. Set per province in
        # start_with_province, but defined here so a screen built and painted
        # before its first handoff is not a special case.
        self.read_only = False

        self.scroll.value = 0
        self.scroll.limit = 0
        self.row_height = 40

        self.unit_library = queries.get_unit_library(self.map_screen)

    def _begin_command_session(self, province, map_ref):
        """Reset per-visit state and read the map's one-shot entry flags.

        Returns whether the visit should open the battle panel, which a combat
        bubble on the map requests.
        """
        self.target_province = province
        self.map_screen = map_ref
        self.return_to_province_menu = map_ref._orders_return_to_province_menu
        map_ref._orders_return_to_province_menu = True
        open_battle_on_entry = bool(map_ref._orders_entered_from_combat_bubble)
        self.entered_from_combat_bubble = open_battle_on_entry
        map_ref._orders_entered_from_combat_bubble = False
        self.battle_screen = None
        self.scroll.value = 0
        self.cancel_bombard_targeting(refresh=False)
        self.renaming_unit_index = None
        self.renaming_unit_province = None
        self.renaming_unit_actual_index = None
        return open_battle_on_entry

    def exit_screen(self):
        # The battle inspector is an optional child panel now, so leaving
        # Orders removes both windows in one transition back to the map.
        self.battle_screen = None
        # Selection belongs to this Orders session.  Returning to the map or
        # province menu must not leave a group armed for an accidental move.
        if self.map_screen:
            self.map_screen.clear_map_unit_selection()
        if self.entered_from_combat_bubble or not self.return_to_province_menu:
            # A combat bubble is a direct map entry point, so Back should
            # return to the map rather than reopen the selected province menu.
            if self.map_screen:
                self.map_screen.deselect_province()
            super().exit_screen()
            return

        # Orders entered from the province menu deliberately keeps that menu
        # alive regardless of the global navigation-mode preference.
        super().exit_screen()

    def on_enter(self, app, previous):
        game_map = app.states["MAP"]
        if (previous is app.states["BATTLE_EDITOR"]
                and previous.overview is self.battle_screen
                and self.battle_screen is not None
                and previous.player == game_map.session.player_country
                and previous.opened_turn == game_map.world.time_manager.total_turns):
            # Returning from the full-screen editor keeps the existing Orders
            # workspace, selected units, scroll position, and battle panel.
            self.target_province = self.battle_screen.view.province
            self.refresh_ui()
            self.battle_screen.refresh_ui()
            return
        if game_map.selected_province:
            self.start_with_province(game_map.selected_province, game_map)

    def _mark_draft_changed(self, *, orders_only=True):
        """Publish one order-edit boundary to the hosting map cache/sync path."""
        self.map_screen.invalidate_map_presentation_cache(orders_only=orders_only)

    def go_to_battle(self):
        """Opens the battle inspector beside Orders without leaving it."""
        if not self.map_screen or not self.target_province:
            return
        if not queries.is_province_in_active_combat(
                self.target_province, self.map_screen.world.nation_data):
            self.refresh_ui()
            return
        self.open_battle_panel()

    def battle_panel_rect(self):
        """The clear right-hand space beside Orders while a battle is open."""
        x = self.panel_rect.right + BATTLE_PANEL_GAP
        width = c.SCREEN_WIDTH - map_top_right_layout.PANEL_RIGHT_MARGIN - x
        # A battle inspector needs room for its lane rows even when Orders is
        # currently compact because the selected roster is short.
        return pygame.Rect(x, self.panel_rect.y, max(1, width), PANEL_HEIGHT)

    def open_battle_panel(self):
        """Creates the optional in-Orders battle panel for this province."""
        if not self.map_screen or not self.target_province:
            return
        if not queries.is_province_in_active_combat(
                self.target_province, self.map_screen.world.nation_data):
            self.refresh_ui()
            return
        if self.battle_screen is None:
            self.battle_screen = battle_screen.Battle_Screen(
                self.map_screen, self.target_province, self, self.battle_panel_rect())
        self.refresh_ui()

    def close_battle_panel(self, panel=None):
        """Removes the battle pane while keeping Orders open."""
        if panel is not None and panel is not self.battle_screen:
            return
        self.battle_screen = None
        self.refresh_ui()

    def handle_orders_key(self):
        """E. Same as clicking the Units button in the view-mode row; also
        jumps screens when the Keybinds screen's per-key toggle is on -- see
        screens.game.map_input.handle_view_mode_keybind."""
        map_input.handle_view_mode_keybind(self.map_screen, "UNITS", "ORDERS", origin=self)

    def handle_economy_key(self):
        """R. Same as clicking the Economy button in the view-mode row; also
        jumps screens when the Keybinds screen's per-key toggle is on -- see
        screens.game.map_input.handle_view_mode_keybind."""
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
        map_input.handle_view_toggle_keybind(self.map_screen, "RESOURCES", origin=self)

    def handle_blank_key(self):
        map_input.handle_view_toggle_keybind(self.map_screen, "BLANK", origin=self)

    def handle_toggle_names_key(self):
        map_input.handle_toggle_names_keybind(self.map_screen)

    def _with_keybind_hint(self, action, text):
        """Append the bound key name to a command tooltip when assigned."""
        key = resolve_keybind(self, action, keybind_io.default_keybind(action))
        if key is None:
            return text
        return f"{text} [{pygame.key.name(key).upper()}]"

    def _keybind_single_record(self):
        """Return (row_key, unit, province, index) for a single target unit, or None."""
        return None

    def _unit_keybind_available(self):
        return (self.renaming_unit_index is None
                and not self.read_only
                and self.map_screen is not None)

    def _toggle_single_maintenance(self, kind, start):
        if not self._unit_keybind_available():
            return
        record = self._keybind_single_record()
        if record is None:
            return
        _row_key, unit, province, index = record
        if self._command_blocked(unit):
            return
        order = unit.get("order")
        if isinstance(order, dict) and order.get("type") == kind:
            self.cancel_unit_order(index, province)
            return
        try:
            prepared = unit_actions.maintenance_order(
                self.map_screen, unit["owner"], province, unit, kind)
        except ValueError as error:
            self.map_screen.show_feedback(str(error))
            return
        sound_effects.play_ui_sound("click")
        start(index, province, prepared)

    def handle_unit_convert_key(self):
        self._toggle_single_maintenance(
            "CONVERT", lambda index, province, _prepared: self.convert_unit(index, province))

    def handle_unit_repair_key(self):
        self._toggle_single_maintenance(
            "REPAIR", lambda index, province, _prepared: self.repair_unit(index, province))

    def handle_unit_upgrade_key(self):
        self._toggle_single_maintenance(
            "UPGRADE", lambda index, province, prepared: self.upgrade_unit(index, prepared["target_type"], province))

    def handle_unit_disband_key(self):
        if not self._unit_keybind_available():
            return
        if self.map_screen.session.tactical_mode:
            self.map_screen.show_feedback("Disband: unavailable in tactical mode")
            return
        record = self._keybind_single_record()
        if record is None:
            return
        _row_key, unit, province, index = record
        if self._command_blocked(unit):
            return
        order = unit.get("order")
        if isinstance(order, dict) and order.get("type") == "DISBAND":
            self.cancel_unit_order(index, province)
            return
        if error := unit_actions.disband_error(self.map_screen, province, unit):
            self.map_screen.show_feedback(error)
            return
        sound_effects.play_ui_sound("click")
        self.disband_unit(index, province)

    def handle_unit_rename_key(self):
        if not self._unit_keybind_available():
            return
        record = self._keybind_single_record()
        if record is None:
            return
        row_key, unit, province, index = record
        if self._command_blocked(unit):
            return
        sound_effects.play_ui_sound("click")
        self.start_renaming(index, province, row_key)

    def handle_unit_bombard_mission_key(self):
        if not self._unit_keybind_available():
            return
        if self.bombarding_unit_index is not None:
            sound_effects.play_ui_sound("cancel_orders")
            self.cancel_bombard_targeting()
            return
        record = self._keybind_single_record()
        if record is None:
            return
        row_key, unit, province, index = record
        if self._command_blocked(unit):
            return
        if queries.is_air_unit(unit, context=self.map_screen):
            sound_effects.play_ui_sound("click")
            self.open_air_mission_select(index, province, row_key)
            return
        order = unit.get("order")
        if isinstance(order, dict) and order.get("type") == "BOMBARD":
            self.cancel_unit_order(index, province)
            return
        unit_name = unit.get("type", "")
        if not queries.can_bombard(unit_name, context=self.map_screen):
            self.map_screen.show_feedback("Bombard: unit has no bombardment")
            return
        if queries.is_water_province(province) and not queries.is_naval_unit(unit_name, context=self.map_screen):
            self.map_screen.show_feedback("Bombard: land guns cannot fire at sea")
            return
        sound_effects.play_ui_sound("bombardment_selected")
        self.start_bombard_targeting(index, province, row_key)

    @staticmethod
    def _play_order_sound(kind, results):
        """Play one effect when a player action changes at least one order.

        Returns whether it played.
        """
        changed = any(result.changed for result in results)
        if changed:
            sound_effects.play_ui_sound(kind)
        return changed

    def _finish_batch_command(self, label, count):
        if not count:
            self.map_screen.show_feedback(f"No selected units can {label.lower()} now.")
            return
        self._mark_draft_changed()
        self.map_screen.show_feedback(f"{label} ordered for {count_label(count, 'selected unit')}.")
        self.refresh_ui()

    @staticmethod
    def _carrier_groups(records):
        """List each unit once, with the aircraft aboard a carrier directly below their ship."""
        grouped, listed = [], set()
        for unit, province in records:
            carrier = queries.aircraft_carrier_of(unit, province)
            for member in queries.units_with_carrier_aircraft([unit if carrier is None else carrier]):
                if id(member) not in listed:
                    listed.add(id(member))
                    grouped.append((member, province))
        return grouped

    def _has_unit_command(self, unit):
        return unit_actions.unit_permission(self.map_screen, self.map_screen.session.player_country, unit)

    def _command_blocked_silent(self, unit):
        """True if tactical mode forbids acting on this unit.

        A tactical player pilots one specific unit, not their whole nation, so
        other units they own in the same stack must be rejected the same way
        foreign units are -- every order-issuing method needs this check, not
        just the buttons that call it.
        """
        if queries.unit_is_air_drop_recovering(unit):
            return True
        if self.read_only:
            return True
        if not self._has_unit_command(unit):
            return True
        return not self.map_screen.can_select_map_units()

    def _command_blocked(self, unit):
        """Like _command_blocked_silent, but also surfaces feedback to the player."""
        if self._command_blocked_silent(unit):
            self.map_screen.show_feedback(
                "This unit is recovering from an air drop and cannot be controlled."
                if queries.unit_is_air_drop_recovering(unit) else
                "In tactical mode you can command only your own unit.")
            return True
        return False

    def _add_action_button(self, unit_index, row_y, slot, color, help_text,
                           callback, icon_name, row_guard, *, enabled=True):
        x = self.PANEL_X + ACTION_START_OFFSET_X + (slot * ACTION_BUTTON_STEP_X)
        button = Button(x, row_y + ACTION_BUTTON_OFFSET_Y, "orders_action_icon",
                        color, "", callback, image=self._get_action_icon(icon_name),
                        show_text=False)
        button.help_text = help_text
        button.unit_index = unit_index
        button.action_slot = slot
        # A row inside a scroll list passes its hover guard. A fixed row passes
        # None and is neither clipped to the list nor guarded by it.
        button.is_scrollable = row_guard is not None
        button.click_guard = row_guard
        if not enabled:
            button.apply_state(enabled=False)
        self.elements.append(button)
        self.action_buttons.append(button)
        return button

    def _build_unit_action_buttons(self, row_key, index, unit, province, row_y, row_guard):
        """Builds the six HOI-style icon commands for one visible roster row."""
        unit_name = unit.get("type", "")
        order = unit.get("order", {})
        if not isinstance(order, dict):
            order = {}
        order_type = order.get("type", "")
        is_convoy = unit_name.startswith("Convoy")
        is_truck = unit_name.startswith("Truck")
        is_naval = queries.is_naval_unit(unit_name, context=self.map_screen)
        is_tactical = self.map_screen.session.tactical_mode
        buttons = []
        combat_cache = {}

        def add(slot, color, help_text, callback, icon_name, enabled=True, sound_kind="click"):
            button = self._add_action_button(
                row_key, row_y, slot, color, help_text, callback, icon_name,
                row_guard, enabled=enabled)
            button.sound_kind = sound_kind
            buttons.append(button)
            return button

        def add_maintenance(kind, slot, icon, active_color, start_color, label, start, keybind_action):
            if order_type == kind:
                return add(slot, active_color,
                           self._with_keybind_hint(keybind_action, f"Cancel {label}"),
                           lambda: self.cancel_unit_order(index, province),
                           icon, sound_kind=None)
            try:
                prepared = unit_actions.maintenance_order(
                    self.map_screen, unit["owner"], province, unit, kind, combat_cache=combat_cache)
            except ValueError as error:
                return add(slot, "grey", str(error), lambda: None, icon, enabled=False)
            help_text, callback = start(prepared)
            return add(slot, start_color, self._with_keybind_hint(keybind_action, help_text), callback, icon)

        # Convert between land, convoy, truck and ship forms.
        if is_convoy:
            convert_icon = "Unconvoying"
        elif is_truck:
            convert_icon = "Untrucking"
        elif is_naval:
            convert_icon = "Trucking"
        else:
            convert_icon = "Convoying"

        def conversion_button(prepared):
            target = prepared["to"]
            if queries.is_air_unit(unit, context=self.map_screen) or queries.is_air_transport(unit, context=self.map_screen):
                label = f"Convert to {target} ({count_label(prepared['turns_left'], 'turn')})"
            else:
                label = {"Land Unit": "Convert convoy to land unit", "Ship": "Convert truck to ship",
                         "Truck": "Convert ship to truck", "Convoy": "Convert land unit to convoy"}[target]
            return label, lambda: self.convert_unit(index, province)

        add_maintenance("CONVERT", ACTION_COL_CONVERT, convert_icon, "red", "blue",
                        "conversion", conversion_button, "UNIT_CONVERT")

        if order_type == "DISBAND":
            add(ACTION_COL_DISBAND, "red",
                self._with_keybind_hint("UNIT_DISBAND", "Cancel disband order"),
                lambda idx=index, p=province: self.cancel_unit_order(idx, p), "Disbanding", sound_kind=None)
        elif is_tactical and unit is self.map_screen.session.player_unit:
            add(ACTION_COL_DISBAND, "grey", "Disband: unavailable in tactical mode",
                lambda: None, "Disbanding", enabled=False)
        elif error := unit_actions.disband_error(self.map_screen, province, unit):
            add(ACTION_COL_DISBAND, "grey", error,
                lambda: None, "Disbanding", enabled=False)
        else:
            add(ACTION_COL_DISBAND, "red",
                self._with_keybind_hint("UNIT_DISBAND", "Disband unit"),
                lambda idx=index, p=province: self.disband_unit(idx, p), "Disbanding")

        add_maintenance("REPAIR", ACTION_COL_REPAIR, "Repairing", "orange", "green", "repair order",
                        lambda _: ("Repair unit", lambda: self.repair_unit(index, province)),
                        "UNIT_REPAIR")

        if self.renaming_unit_index == row_key:
            btn_rename = add(ACTION_COL_CONVERT, "green", "Save unit name (Enter)",
                             lambda idx=index, p=province: self.save_unit_name(idx, p), "Text")
            self.rename_field.rect.topleft = self.PANEL_X + RENAME_BOX_OFFSET_X, row_y + RENAME_BOX_OFFSET_Y
            self.rename_field.is_scrollable = row_guard is not None
            self.rename_field.click_guard = row_guard
            self.elements.append(self.rename_field)
        else:
            btn_rename = add(ACTION_COL_RENAME, "blue",
                             self._with_keybind_hint("UNIT_RENAME", "Rename unit"),
                             lambda idx=index, p=province, key=row_key: self.start_renaming(idx, p, key), "Text")

        def upgrade_button(prepared):
            target = prepared["target_type"]
            return f"Upgrade to {target}", lambda: self.upgrade_unit(index, target, province)

        add_maintenance("UPGRADE", ACTION_COL_UPGRADE, "Upgrading", "red", "orange",
                        "upgrade order", upgrade_button, "UNIT_UPGRADE")

        if queries.is_air_unit(unit, context=self.map_screen):
            mission = queries.air_unit_mission_icon(unit)
            targeting = any(current is unit for current, _base in self._air_target_records)
            if targeting and not unit.get("air_cargo"):
                mission = self._air_target_mission
            air_help = ("Select a map target; click to change mission" if targeting
                        else "Select air mission: move, strike, transport, defend area, or no mission")
            add(ACTION_COL_BOMBARD, "orange" if targeting else "yellow",
                self._with_keybind_hint("UNIT_BOMBARD_MISSION", air_help),
                lambda idx=index, p=province, key=row_key: self.open_air_mission_select(idx, p, key),
                c.AIR_MISSION_ICONS[mission])
        elif order_type == "BOMBARD":
            add(ACTION_COL_BOMBARD, "red",
                self._with_keybind_hint("UNIT_BOMBARD_MISSION", "Cancel bombardment"),
                lambda idx=index, p=province: self.cancel_unit_order(idx, p),
                "Bombardment Arrows", sound_kind=None)
        elif not queries.can_bombard(unit_name, context=self.map_screen):
            add(ACTION_COL_BOMBARD, "grey", "Bombard: unit has no bombardment",
                lambda: None, "Bombardment Arrows", enabled=False)
        elif queries.is_water_province(province) and not is_naval:
            add(ACTION_COL_BOMBARD, "grey", "Bombard: land guns cannot fire at sea",
                lambda: None, "Bombardment Arrows", enabled=False)
        elif self.bombarding_unit_index == row_key:
            add(ACTION_COL_BOMBARD, "orange",
                self._with_keybind_hint("UNIT_BOMBARD_MISSION", "Select target (click to cancel)"),
                self.cancel_bombard_targeting, "Bombardment Arrows")
        else:
            add(ACTION_COL_BOMBARD, "yellow",
                self._with_keybind_hint("UNIT_BOMBARD_MISSION", "Select bombardment target"),
                lambda idx=index, p=province, key=row_key: self.start_bombard_targeting(idx, p, key),
                "Bombardment Arrows", sound_kind="bombardment_selected")

        # Rename gets the name field and one Save glyph to itself. This is the
        # compact counterpart of the old row hiding its other five buttons.
        if self.renaming_unit_index == row_key:
            for button in buttons:
                if button is not btn_rename:
                    button.apply_state(visible=False)

    def start_renaming(self, index, province=None, row_key=None):
        province = province or self.target_province
        units = queries.units_with_carrier_aircraft(province.get("units", []))
        if 0 <= index < len(units):
            if self._command_blocked(units[index]):
                return
            self.rename_field.set_text(units[index].get("custom_name", ""))
            self.rename_field.active = True
        self.renaming_unit_index = index if row_key is None else row_key
        self.renaming_unit_province = province
        self.renaming_unit_actual_index = index
        self.refresh_ui()

    def save_unit_name(self, index, province=None):
        province = province or self.renaming_unit_province or self.target_province
        units = queries.units_with_carrier_aircraft(province.get("units", []))
        if 0 <= index < len(units):
            if self._command_blocked(units[index]):
                return
            if self.rename_text.strip():
                units[index]["custom_name"] = self.rename_text.strip()
            else:
                units[index].pop("custom_name", None)
            self._mark_draft_changed()
        self.renaming_unit_index = None
        self.renaming_unit_province = None
        self.renaming_unit_actual_index = None
        self.refresh_ui()

    def repair_unit(self, index, province=None):
        self._apply_maintenance(index, province, {"type": "REPAIR"},
                                lambda order: f"Repair ordered ({count_label(order['turns_left'], 'turn')}).")

    def upgrade_unit(self, index, target_type, province=None):
        name = queries.get_unit_display_name(target_type, self.unit_library)
        self._apply_maintenance(index, province, {"type": "UPGRADE", "target_type": target_type},
                                lambda order: f"Upgrade to {name} ordered ({count_label(order['turns_left'], 'turn')}).")

    def _apply_maintenance(self, index, province, order, feedback):
        province = province or self.target_province
        units = queries.units_with_carrier_aircraft(province.get("units", []))
        if not 0 <= index < len(units):
            return
        unit = units[index]
        if self._command_blocked(unit):
            return
        try:
            result = unit_actions.apply_action(self.map_screen, self.map_screen.session.player_country, province, unit, order)
        except ValueError as error:
            self.map_screen.show_feedback(str(error))
            return
        self._mark_draft_changed()
        self.map_screen.show_feedback(feedback(result.order))
        self.refresh_ui()

    def start_bombard_targeting(self, index, province=None, row_key=None):
        """Arms a gun and waits for the player to click the tile it should shell."""
        province = province or self.target_province
        units = queries.units_with_carrier_aircraft(province.get("units", []))
        if not (0 <= index < len(units)): return

        if self._command_blocked(units[index]):
            return

        unit = units[index]
        if queries.is_air_unit(unit, context=self.map_screen):
            self.set_air_mission(unit, province, "STRIKE", row_key)
            return
        self.cancel_bombard_targeting(refresh=False)
        self.targeting_label = "bombardment"
        self.bombard_target_preview = queries.get_bombardment_targets(
            province, self.map_screen.world.id_to_province, queries.get_bombardment_range(unit.get("type", ""), context=self.map_screen))

        self.bombarding_unit_index = index if row_key is None else row_key
        self.bombarding_unit_province = province
        self.bombarding_unit_actual_index = index
        self.map_screen.show_feedback("Select a province within range to bombard.")
        self.refresh_ui()

    def cancel_bombard_targeting(self, refresh=True):
        self._air_target_records = []
        self._air_target_mission = None
        self.bombarding_unit_index = None
        self.bombarding_unit_province = None
        self.bombarding_unit_actual_index = None
        if refresh:
            self.refresh_ui()

    def set_bombard_target(self, index, dest, province=None):
        if self._air_target_records:
            self.set_air_target(dest)
            return
        province = province or self.bombarding_unit_province or self.target_province
        units = queries.units_with_carrier_aircraft(province.get("units", []))
        if not (0 <= index < len(units)):
            self.cancel_bombard_targeting(refresh=False)
            return

        unit = units[index]
        u_type = unit.get("type", "")
        if self._command_blocked(unit):
            return
        if queries.is_air_unit(unit, context=self.map_screen):
            return

        # The same rule process_bombardments applies: guns fire from land, and
        # ships that carry them (Battleship, Dreadnought, Carrier) fire from the
        # water by design.
        if (queries.is_water_province(province)
                and not (unit.get("naval_unit") or queries.is_naval_unit(u_type, context=self.map_screen))):
            self.map_screen.show_feedback("This unit cannot bombard from water.")
            self.cancel_bombard_targeting(refresh=False)
            self.refresh_ui()
            return

        bomb_range = queries.get_bombardment_range(u_type, context=self.map_screen)
        in_range = queries.get_bombardment_targets(province, self.map_screen.world.id_to_province, bomb_range)

        if dest["id"] not in in_range:
            self.map_screen.show_feedback("Target out of bombardment range.")
            return

        # A gun that is firing stays put, so any queued movement is dropped
        unit_actions.apply_action(self.map_screen, self.map_screen.session.player_country, province, unit, {"type": "BOMBARD", "target_id": dest["id"]})
        self._mark_draft_changed()
        self.cancel_bombard_targeting(refresh=False)
        self.map_screen.show_feedback(f"Bombarding province {dest['id']}. The unit cannot move this turn.")
        self.refresh_ui()

    def disband_unit(self, index, province=None):
        province = province or self.target_province
        units = queries.units_with_carrier_aircraft(province.get("units", []))
        if 0 <= index < len(units):
            unit = units[index]
            if self._command_blocked(unit):
                return
            if error := unit_actions.disband_error(self.map_screen, province, unit):
                self.map_screen.show_feedback(error)
                return
            unit_actions.apply_action(self.map_screen, self.map_screen.session.player_country, province, unit, {"type": "DISBAND", "turns_left": 1})
            self._mark_draft_changed()
            self.map_screen.show_feedback(f"Disbanding {queries.get_unit_display_name(unit.get('type'), self.unit_library)} ({count_label(1, 'turn')}).")
            self.refresh_ui()

    def convert_unit(self, index, province=None):
        self._apply_maintenance(index, province, {"type": "CONVERT", "to": unit_actions.AUTO_CONVERSION_TARGET},
                                lambda order: f"Converting to {order['to']} ({count_label(order['turns_left'], 'turn')}).")

    def cancel_unit_order(self, index, province=None):
        province = province or self.target_province
        units = queries.units_with_carrier_aircraft(province.get("units", []))
        if 0 <= index < len(units):
            if self._command_blocked(units[index]):
                return
            if any(unit is units[index] for unit, _base in self._air_target_records):
                self.cancel_bombard_targeting(refresh=False)
            if "order" in units[index]:
                had_order = bool(units[index]["order"])
                result = unit_actions.cancel_action(self.map_screen, self.map_screen.session.player_country, province, units[index])
                if had_order:
                    self._play_order_sound("cancel_orders", [result])
                self._mark_draft_changed()
                self.map_screen.show_feedback("Order cancelled.")
                self.refresh_ui()

    @property
    def text_input_active(self):
        return self.renaming_unit_index is not None or super().text_input_active

    def touch_map_at(self, position):
        map_screen = self.map_screen
        if (map_screen is None or self.panel_rect.collidepoint(position)
                or (self.battle_screen is not None
                    and self.battle_screen.panel_rect.collidepoint(position))
                or map_input.map_ui_bar_at_position(map_screen, position)
                or army_panel.blocks_map_touch(map_screen, position, orders_screen=self)):
            return None
        if any(element.visible and element.rect.collidepoint(position)
               for element in self.elements if isinstance(element, Button)):
            return None
        return map_screen

    def cancel_pointer_input(self):
        super().cancel_pointer_input()
        if self.map_screen is not None:
            self.map_screen.cancel_pointer_input()

    def _secondary_input_blocked(self):
        return self.map_screen is None

    def has_secondary_action_at(self, position):
        if self._secondary_input_blocked():
            return False
        if army_panel.has_secondary_action_at(self.map_screen, position, orders_screen=self):
            return True
        # Armed targeting already accepts an ordinary click at the destination.
        if self.read_only or self.bombarding_unit_index is not None:
            return False
        return (self.touch_map_at(position) is self.map_screen
                and map_input.has_secondary_map_action(self.map_screen, position))

    def handle_events(self, events):
        for event in events:
            # Opening a combat bubble consumes its release even if the new
            # battle panel now covers the pointer.
            if (self.map_screen and self.map_screen._ignore_left_until_release
                    and event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP)
                    and event.button == 1):
                if event.type == pygame.MOUSEBUTTONUP:
                    self.map_screen._ignore_left_until_release = False
                continue
            # Battle is a child pane, not a modal stacked over Orders. Route
            # events in its rectangle first so its lane rows and scrollbars
            # remain interactive while the left Orders panel stays live.
            if self.battle_screen is not None and event.type in (
                    pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP,
                    pygame.MOUSEMOTION, pygame.MOUSEWHEEL):
                event_pos = getattr(event, "pos", pygame.mouse.get_pos())
                dragging_battle_scrollbar = any(
                    self.battle_screen.pane(pane).bar_drag for pane in self.battle_screen.pane_rects())
                # Keep a grabbed battle scrollbar in control until release,
                # including when the cursor leaves the child panel.
                if (self.battle_screen.panel_rect.collidepoint(event_pos)
                        or dragging_battle_scrollbar):
                    self.battle_screen.handle_events([event])
                    continue

            if self._handle_panel_event(event):
                continue

            if (self.rename_field in self.elements
                    and event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.MOUSEMOTION)):
                was_selecting = self.rename_field.is_selecting
                self.rename_field.handle_event(event)
                if was_selecting or self.rename_field.is_selecting:
                    # The mouse selects text. It does not move the list or the map.
                    continue

            if event.type == pygame.KEYDOWN and self.renaming_unit_index is not None:
                if event.key == pygame.K_RETURN:
                    self.save_unit_name(self.renaming_unit_actual_index,
                                        self.renaming_unit_province)
                elif event.key == resolve_keybind(self, "BACK", keybind_io.default_keybind("BACK")):
                    self.renaming_unit_index = None
                    self.renaming_unit_province = None
                    self.renaming_unit_actual_index = None
                    self.refresh_ui()
                else:
                    self.rename_field.handle_event(event)
                continue

            if (event.type == pygame.MOUSEBUTTONDOWN and event.button == 1
                    and not getattr(event, "mobile_drag", False)):
                # Guarded to the visible panel so a cancel box scrolled behind
                # the panel's edge (clipped, no longer drawn) can't fire.
                panel_rect = self._cancel_box_region()
                if panel_rect is None or panel_rect.collidepoint(event.pos):
                    for rect, idx, province in self.cancel_rects:
                        if rect.collidepoint(event.pos):
                            self.cancel_unit_order(idx, province)
                            return

            # --- Scrollbar click/drag (grab the handle or jump via the track),
            # or grab the panel's own content and drag it directly ---
            if event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP) and event.button == 1:
                if self.handle_list_scroll(event, content=True):
                    return

            # --- Handle Mousewheel Scrolling ---
            if event.type == pygame.MOUSEWHEEL:
                # The header stays fixed; only the roster viewport takes the wheel.
                if self.scroll.content_rect.collidepoint(pygame.mouse.get_pos()):
                    self.scroll_by(event, speed=WHEEL_SCROLL_STEP)

            # Screen dispatches additional_events after the widgets. Doing
            # it again can overwrite a mission with movement on the same click.
            super().handle_events([event])

    def additional_events(self, event):
        map_input.resolve_map_mouse_gesture_conflict(self.map_screen, event)
        if self.map_screen._ignore_left_until_release:
            if event.type == pygame.MOUSEBUTTONUP and event.button == 1:
                self.map_screen._ignore_left_until_release = False
                return
            if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                return
        if self.map_screen._ignore_right_until_release:
            if event.type == pygame.MOUSEBUTTONUP and event.button == 3:
                self.map_screen._ignore_right_until_release = False
                return
            if event.type == pygame.MOUSEBUTTONDOWN and event.button == 3:
                return

        # Dragging the scrollbar handle (or the panel's own content) takes
        # priority over camera panning/hover.
        if event.type == pygame.MOUSEMOTION and (self.scroll.bar_drag
                                                  or self.is_content_dragging()):
            self.handle_list_scroll(event, content=True)
            return

        mx, my = pygame.mouse.get_pos()

        # The entire compact panel is UI, including its fixed header. Keeping
        # one rect for drawing, clipping and input prevents map clicks leaking
        # through a gap between the controls and roster.
        panel_rect = self.panel_rect
        event_pos = getattr(event, "pos", (mx, my))
        on_ui = (panel_rect.collidepoint(event_pos)
                 or map_input.map_ui_bar_at_position(self.map_screen, event_pos))
        if getattr(event, "mobile_drag", False):
            # Scroll helpers have already armed their drag. Do not interpret
            # the initial drag press as a click on a map-targeting control.
            return

        # Exclude Orders turns a map-pan binding into main-map-only panning,
        # leaving that button free for the normal Orders move gesture.
        pan_buttons = map_input.mouse_buttons_for_map_panning(in_orders=True)
        camera = self.map_screen.camera
        if (not getattr(event, "mobile_touch", False)
                and not (event.type == pygame.MOUSEWHEEL and on_ui)):
            camera.handle_input(event, self.map_screen, on_ui, pan_buttons=pan_buttons)
            if (event.type == pygame.MOUSEBUTTONUP
                    and camera.finish_pan_drag(event.button)
                    and map_input.mouse_button_has_action(event, "issue_orders")):
                return

        if event.type in (pygame.MOUSEMOTION, pygame.MOUSEWHEEL, pygame.MOUSEBUTTONUP):
            self._refresh_air_range_hover(event_pos)

        # Targeting is a modal map action. It must run before the normal
        # left-click selection gesture below, otherwise every target click is
        # consumed as the start of a selection rectangle.
        if (event.type == pygame.MOUSEBUTTONDOWN and event.button == 1
                and self.bombarding_unit_index is not None):
            # A mouse press has a matching release. Consume both halves of
            # this modal click so the release cannot fall through to the
            # ordinary empty-map exit gesture after the target is assigned.
            self._consume_bombard_target_release = True
            self.map_screen.unit_selection_drag = None
            if not on_ui:
                dest = self._target_province_at(event.pos)
                if dest:
                    self.set_bombard_target(self.bombarding_unit_actual_index, dest,
                                            self.bombarding_unit_province)
            return

        if (event.type == pygame.MOUSEBUTTONUP and event.button == 1
                and self._consume_bombard_target_release):
            self._consume_bombard_target_release = False
            self.map_screen.unit_selection_drag = None
            return

        # An armed strike/barrage also accepts the configured order gesture.
        # Let the camera finish a pan first, then consume both press/release so
        # a right-click cannot fall through to full-range air repositioning.
        if (event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP)
                and self.bombarding_unit_index is not None
                and map_input.mouse_button_has_action(event, "issue_orders")):
            self.map_screen.unit_selection_drag = None
            if event.type == pygame.MOUSEBUTTONUP and not on_ui:
                destination = self._target_province_at(event.pos)
                if destination:
                    self.set_bombard_target(self.bombarding_unit_actual_index, destination,
                                            self.bombarding_unit_province)
            return

        if map_input._handle_combat_bubble_click(
                self.map_screen, event, on_ui, origin=self):
            return

        if self._handle_map_selection_event(event, on_ui):
            return

        if (event.type == pygame.MOUSEBUTTONDOWN
                and map_input.mouse_button_has_action(event, "issue_orders")):
            return

        if (event.type == pygame.MOUSEBUTTONUP
                and map_input.mouse_button_has_action(event, "issue_orders")):
            if not on_ui and not self.read_only:
                destination = queries.get_clicked_province(event.pos, self.map_screen)
                if destination and self.map_screen.selected_unit_records():
                    if self.map_screen.issue_selected_move_orders(
                            destination,
                            append=bool(pygame.key.get_mods() & pygame.KMOD_SHIFT)):
                        self.refresh_ui()
            return

        # --- Dynamic Map Hover Update ---
        if event.type == pygame.MOUSEMOTION:
            self.map_screen.hovered_unit_stack = map_input._unit_stack_at(
                self.map_screen, event.pos)
            self.map_screen.hovered_province = (
                None if self.map_screen.hovered_unit_stack
                else queries.get_clicked_province(event.pos, self.map_screen))

            if self.map_screen.hovered_province:
                curr_id = self.map_screen.hovered_province["id"]
                if curr_id != self.map_screen.last_hovered_id:
                    self.map_screen.hover_glow_surf, self.map_screen.hover_glow_rect = map_utils.create_glow_surface(
                        self.map_screen.id_map, self.map_screen.hovered_province["map_color"]
                    )
                    self.map_screen.last_hovered_id = curr_id
            else:
                self.map_screen.last_hovered_id = None
                self.map_screen.hover_glow_surf = None

    def draw_range_previews(self, surface):
        aiming_province = self.bombarding_unit_province or self.target_province
        focused_units = queries.units_with_carrier_aircraft(aiming_province.get("units", []))
        aiming_index = self.bombarding_unit_actual_index
        targeting = (self.bombarding_unit_index is not None and isinstance(aiming_index, int)
                     and 0 <= aiming_index < len(focused_units))
        self._draw_cached_air_ranges(surface)
        if not targeting or self._air_target_records:
            return
        self.draw_target_markers(surface, aiming_province, self.bombard_target_preview, BOMBARD_TARGET_COLOR)
        hovered = queries.get_clicked_province(pygame.mouse.get_pos(), self.map_screen)
        if hovered and hovered["id"] in self.bombard_target_preview:
            bomb_range = queries.get_bombardment_range(focused_units[aiming_index].get("type", ""), context=self.map_screen)
            order_arrows.draw_bombardment_arrow(surface, self.map_screen, aiming_province,
                hovered["id"], bomb_range, alpha=BOMBARD_PREVIEW_ALPHA, force_visible=True)

    def draw_background(self, surface):
        # Defer to Map_Screen's own background (flat fill or checkerboard,
        # per the Settings toggle, tinted to the live zoom-based ocean color)
        # instead of the generic always-on checkerboard every other screen
        # without a bg_image_path gets -- Orders is just the map plus a panel.
        if self.map_screen:
            self.map_screen.draw_background(surface)
        else:
            super().draw_background(surface)

    def _current_presentation_state(self):
        """Track map state boundaries, including authoritative multiplayer snapshots."""
        map_ref = self.map_screen
        state = (map_ref._presentation_cache_revision,
                 map_ref.session.player_country, map_ref.world.time_manager.total_turns,
                 map_ref.session.tactical_mode, frozenset(map_ref.selected_unit_ids))
        if map_ref.session.is_realtime:
            player = map_ref.realtime_session.players.get(map_ref.realtime_player_id)
            state += (map_ref.realtime_session.phase,
                      (player.submitted, player.eliminated) if player else None)
        return state

    def update(self):
        super().update()
        if (self.map_screen and self.target_province
                and self._presentation_state != self._current_presentation_state()):
            self.refresh_ui()
        if self.battle_screen is not None:
            if not queries.is_province_in_active_combat(
                    self.target_province, self.map_screen.world.nation_data):
                self.battle_screen = None
            else:
                self.battle_screen.update()
        # Ensure the camera keeps running its smooth zoom/pan lerp math
        # even when the Orders screen is the active state
        if self.map_screen:
            self.map_screen.camera.update(self.map_screen, c.SCREEN_HEIGHT)
            map_input.update_relations_hover(self.map_screen, workspace=self)
            self._refresh_air_range_hover(pygame.mouse.get_pos())

    def _hovered_action_help(self, position):
        """Help text of the visible command icon under ``position``, if any."""
        for button in self.action_buttons:
            if button.visible and button.rect.collidepoint(position):
                return button.help_text
        return None

    def _active_command_help(self):
        """Header guidance while a rename or a map target is in progress."""
        if self.renaming_unit_index is not None:
            return "Type a name | Enter saves | Esc cancels"
        if self.bombarding_unit_index is not None:
            return (f"Click a province to set the {self.targeting_label} target | Esc cancels targeting"
                    if self._air_target_records else "Click a highlighted province to set the bombardment target")
        return None

    def _cancel_command_input(self):
        """Back first cancels an inline rename or a map target. Returns whether it did."""
        if self.renaming_unit_index is not None:
            self.renaming_unit_index = None
            self.renaming_unit_province = None
            self.renaming_unit_actual_index = None
            self.refresh_ui()
            return True
        if self.bombarding_unit_index is not None:
            sound_effects.play_ui_sound("back")
            self.cancel_bombard_targeting()
            return True
        return False

    def handle_back_key(self):
        # Inline editing and bombardment targeting each consume Escape before
        # it is allowed to close the whole panel.
        if not self._cancel_command_input():
            self.go_back()

    def _handle_panel_event(self, event):
        """Screen-specific panel input before the shared row input. Return True to consume."""
        return False

    def _handle_map_selection_event(self, event, on_ui):
        """Screen-specific map click input. Return True to consume the event."""
        return False

    def _cancel_box_region(self):
        """The rect that a click must land in to reach a row's cancel box."""
        return self.scroll.content_rect

    def _return_to_clicked_province(self, position):
        """Leave for the clicked province's menu after a short empty-map click.

        Outside an armed modal command, a short map click returns to the
        clicked province's menu. Do not let the ordinary Map view-mode
        navigation run here: this handoff is explicitly back to the province
        inspector.
        """
        if map_input._select_map_province(
                self.map_screen, position, navigate=False):
            self.return_to_province_menu = True
            self.entered_from_combat_bubble = False
        self.exit_screen()
