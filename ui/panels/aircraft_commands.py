"""Aircraft commands of a command panel: the mission menu, transport, targeting, and range outlines."""

import pygame
from math import cos, dist, inf, pi, sin, sqrt
import data.constants as c
from ui.widgets.ui_elements import make_info_button
from data import queries
from map_logic.actions import unit_actions
from screens.game import map_input
from ui.navigation.modal_screen import ModalScreen
from ui import dialogs
from ui.dialogs.list_select_screen import ListSelectScreen
from ui.navigation import screen_runner
from ui.panels.unit_command_rows import AIR_RANGE_DASH, AIR_RANGE_THICKNESS, BOMBARD_TARGET_COLOR, MOVE_TARGET_COLOR


AIR_MISSION_CHOICES = c.AIR_MISSION_CHOICES
AIR_MISSION_ICONS = {mission: c.AIR_MISSION_ICONS[mission]
                     for mission, _label, _icon in AIR_MISSION_CHOICES}


def _draw_range_dashes(surface, color, length, point_at):
    """Dash a line of this length. `point_at` gives the position at a fraction of the line."""
    dash, gap = AIR_RANGE_DASH
    count = max(1, round(length / (dash + gap)))
    for index in range(count):
        pygame.draw.line(surface, color, point_at(index / count), point_at((index + dash / (dash + gap)) / count), AIR_RANGE_THICKNESS)


class _AirMissionSelectScreen(ModalScreen):
    """One click selects an air mission; Back dismisses without changing it."""
    PANEL_SIZE = (660, 618)
    OPTION_TOP = 65
    OPTION_GAP = 48
    OPTION_INSET = 20
    HELP_GAP = 8
    CANCEL_BOTTOM = 46

    def __init__(self, orders, choices, on_select, *, enabled_missions=None):
        super().__init__(orders.map_screen, "Select air mission")
        self.choices = choices
        self.enabled_missions = ({mission for mission, _label, _icon in choices}
                                 if enabled_missions is None else set(enabled_missions))
        self.elements = []
        help_buttons = []
        help_width, help_height = c.SIZES["scenario_setting_info"]
        help_x = self.panel_rect.right - self.OPTION_INSET - help_width
        for row, (mission, label, icon) in enumerate(choices):
            button = self.button(self.panel_rect.x + self.OPTION_INSET,
                self.panel_rect.y + self.OPTION_TOP + row * self.OPTION_GAP,
                help_x - self.HELP_GAP - (self.panel_rect.x + self.OPTION_INSET), "blue", label,
                lambda selected=mission: self.select(selected, on_select))
            button.right_image = orders._get_action_icon(icon, button.rect.size)
            if mission == "NONE":
                button.sound_kind = None
            button.apply_state(enabled=mission in self.enabled_missions, color="blue")
            self.elements.append(button)
            # Help stays available for a mission that this aircraft cannot perform now.
            help_buttons.append(make_info_button(help_x, button.rect.y, lambda selected=mission: self.show_help(selected),
                                                 y_offset=(button.rect.height - help_height) // 2))
        self.elements.extend(help_buttons)
        self.elements.append(self.button(self.panel_rect.x + self.OPTION_INSET,
            self.panel_rect.bottom - self.CANCEL_BOTTOM,
            self.panel_rect.width - 2 * self.OPTION_INSET, "red", "Cancel", self.exit_screen, sound_kind="back"))

    def show_help(self, mission):
        title, text = c.AIR_MISSION_HELP[mission]
        dialogs.show_info(title, text, align="left")

    def select(self, mission, on_select):
        if mission not in self.enabled_missions:
            return
        self.exit_screen()
        on_select(mission)


class AircraftCommandControls:
    """The aircraft part of ``UnitCommandControls``, which supplies the shared command checks."""

    def _init_aircraft_commands(self):
        # Capture live unit references while waiting for an aircraft target.
        self._air_target_records = []
        self._air_target_mission = None
        self.air_range_previews = []
        self.air_strike_range_previews = []
        self.air_flight_end_previews = []
        self._air_range_records = []
        self._air_range_hover_target = None
        self._air_range_input_key = None
        self._air_range_preview_key = ()
        self._air_range_layer = None
        self._air_range_layer_key = None

    def _open_loaded_transport_menu(self, plane, province):
        if (not plane.get("air_cargo")
                or "TRANSPORT" not in queries.available_air_missions(self.map_screen, plane, province)):
            return False
        self.open_air_transport(plane, province)
        return True

    def _refresh_air_range_previews(self, destination=None):
        """Cache one outline per aircraft at selection, order, or hover changes."""
        self.air_range_previews = []
        self.air_strike_range_previews = []
        self.air_flight_end_previews = []
        seen_ranges = set()
        preview_rules = {}
        records = self._air_target_records or self._air_range_records
        for unit, base in records:
            order = unit.get("order")
            # Cargo eligibility depends on each carrier's live cargo records.
            # Empty aircraft share rules by type, combat owner, and current order.
            profile = (unit.get("type"), queries.get_unit_combat_owner(unit),
                       order.get("type") if isinstance(order, dict) else None,
                       id(unit) if unit.get("air_cargo") else None)
            if profile not in preview_rules:
                if self._air_target_records:
                    if (self._air_target_mission == "MOVE"
                            and queries.air_unit_can_move_on_ground(unit, context=self.map_screen)):
                        preview_rules[profile] = None
                        continue
                    kind = queries.AIR_TARGET_MISSION_TYPES[self._air_target_mission]
                else:
                    kind = queries.air_range_preview_kind(self.map_screen, unit, destination)
                preview_rules[profile] = kind, queries.air_order_radius(unit, kind, context=self.map_screen)
            preview = preview_rules[profile]
            if preview is None:
                continue
            kind, radius = preview
            previews = (self.air_range_previews if kind == "AIR_REPOSITION"
                        else self.air_strike_range_previews)
            key = (kind == "AIR_REPOSITION", tuple(base["center"]), radius)
            if key not in seen_ranges:
                previews.append((base, radius))
                seen_ranges.add(key)
        if not self._air_target_records:
            self._add_flight_end_previews(records, seen_ranges)

        preview_key = tuple((tuple(base["center"]), radius, MOVE_TARGET_COLOR)
                            for base, radius in self.air_range_previews)
        preview_key += tuple((tuple(base["center"]), radius, BOMBARD_TARGET_COLOR)
                             for base, radius in self.air_strike_range_previews)
        preview_key += tuple((tuple(end["center"]), radius, color, "dashed")
                             for end, radius, color in self.air_flight_end_previews)
        if preview_key != self._air_range_preview_key:
            self._air_range_preview_key = preview_key
            self._air_range_layer_key = None
            if not preview_key:
                self._air_range_layer = None

    def _add_flight_end_previews(self, records, seen_ranges):
        """Show the Move and mission ranges that each moving aircraft will have at its last stop."""
        radii = {}
        for unit, _base in records:
            order = unit.get("order")
            if not isinstance(order, dict) or order.get("type") != "AIR_REPOSITION":
                continue
            end = self.map_screen.world.id_to_province.get(queries.flight_stops(order)[-1])
            if end is None:
                continue
            profile = unit.get("type"), unit.get("owner")
            if profile not in radii:
                mission = "AIR_DROP" if queries.air_unit_can_transport(unit, context=self.map_screen) else "AIR_ATTACK"
                radii[profile] = [queries.air_order_radius(unit, kind, context=self.map_screen)
                                  for kind in ("AIR_REPOSITION", mission)]
            for color, is_move, radius in zip((MOVE_TARGET_COLOR, BOMBARD_TARGET_COLOR), (True, False), radii[profile]):
                key = (is_move, tuple(end["center"]), radius)
                if key not in seen_ranges:
                    self.air_flight_end_previews.append((end, radius, color))
                    seen_ranges.add(key)

    def _refresh_air_range_hover(self, position):
        """Recheck hover after mouse or camera input, retaining cached outlines."""
        camera = self.map_screen.camera
        input_key = (tuple(position), tuple(camera.pos), camera.zoom, camera.tilt_factor)
        if input_key == self._air_range_input_key:
            return
        self._air_range_input_key = input_key
        if not self._air_range_records:
            return
        on_ui = (self.panel_rect.collidepoint(position)
                 or map_input.map_ui_bar_at_position(self.map_screen, position))
        destination = None if on_ui else queries.get_clicked_province(position, self.map_screen)
        # Empty map space and UI retain the last territory's range preview.
        if destination is not None and destination is not self._air_range_hover_target:
            self._air_range_hover_target = destination
            self._refresh_air_range_previews(destination)

    def open_air_mission_select(self, index, province, row_key=None):
        units = queries.units_with_carrier_aircraft(province.get("units", []))
        if not 0 <= index < len(units):
            return
        unit = units[index]
        if self._command_blocked(unit) or not queries.is_air_unit(unit, context=self.map_screen):
            return
        if self._open_loaded_transport_menu(unit, province):
            return
        enabled_missions = self._available_air_missions(unit, province)
        popup = _AirMissionSelectScreen(self, AIR_MISSION_CHOICES,
            lambda mission: self.set_air_mission(unit, province, mission, row_key),
            enabled_missions=enabled_missions)
        screen_runner._run_pygame_sub_screen(self.map_screen, popup)

    def _air_mission_unit_index(self, unit, province, unit_indexes=None):
        # The selector may outlive a snapshot, a country switch, or a unit's
        # current form. Recheck its live identity and permissions on selection.
        if self.map_screen.world.id_to_province.get(province["id"]) is not province:
            return None
        index = (unit_indexes.get(id(unit)) if unit_indexes is not None else
                 next((i for i, current in enumerate(queries.units_with_carrier_aircraft(province.get("units", [])))
                      if current is unit), None))
        if index is None or not queries.is_air_unit(unit, context=self.map_screen) or self._command_blocked_silent(unit):
            return None
        return index

    def _available_air_missions(self, unit, province):
        available = queries.available_air_missions(self.map_screen, unit, province)
        if unit.get("owner") != self.map_screen.session.player_country:
            return [mission for mission in available if mission != "TRANSPORT"]
        return available

    def _air_mission_order(self, unit, province, mission):
        if mission == "NONE":
            return {"type": "MOVE", "path": []}
        if mission not in queries.AIR_INTERCEPTION_PRIORITIES:
            raise ValueError("Choose No mission or a Defend area priority.")
        order = {"type": "AIR_PATROL", "priority": mission}
        return queries.canonical_air_order(self.map_screen, unit, province, order)

    def set_air_mission(self, unit, province, mission, row_key=None):
        index = self._air_mission_unit_index(unit, province)
        if index is None or mission not in AIR_MISSION_ICONS:
            return
        if mission == "TRANSPORT":
            self.open_air_transport(unit, province)
            return
        if mission in queries.AIR_TARGET_MISSION_TYPES:
            self.start_air_targeting([(unit, province)], mission, row_key)
            return
        try:
            order = self._air_mission_order(unit, province, mission)
        except ValueError as exc:
            self.map_screen.show_feedback(str(exc))
            return
        had_order = bool(unit.get("order"))
        result = unit_actions.apply_action(self.map_screen, self.map_screen.session.player_country, province, unit, order)
        if mission == "NONE" and had_order:
            self._play_order_sound("cancel_orders", [result])
        self.cancel_bombard_targeting(refresh=False)
        self._mark_draft_changed()
        self.refresh_ui()

    def open_air_transport(self, plane, province):
        if (self._air_mission_unit_index(plane, province) is None
                or "TRANSPORT" not in self._available_air_missions(plane, province)):
            return
        queries.ensure_unit_ids(self.map_screen.world.map_data)
        capacity = queries.air_transport_capacity(plane, context=self.map_screen)

        def picker_items():
            cargo = plane.get("air_cargo", [])
            items = [(f"Release: {unit.get('custom_name') or queries.get_unit_display_name(unit['type'], context=self.map_screen)}", ("RELEASE", unit["unit_id"]))
                     for unit in cargo]
            items.extend((f"Load: {unit.get('custom_name') or queries.get_unit_display_name(unit['type'], context=self.map_screen)}", ("LOAD", unit["unit_id"]))
                         for unit in province.get("units", []) if queries.air_cargo_is_eligible(plane, unit, context=self.map_screen)
                         and not self._command_blocked_silent(unit))
            if queries.air_unit_can_air_drop(plane, context=self.map_screen):
                items.append(("Air Drop (select enemy land)", ("AIR_DROP", None)))
            return items

        popup = None

        def select_cargo(choice):
            if choice[0] == "AIR_DROP":
                self.start_air_targeting([(plane, province)], "AIR_DROP")
                popup.exit_screen()
                return
            if self.change_air_transport(plane, province, *choice):
                popup.prompt = (f"Cargo: {len(plane.get('air_cargo', []))} / {capacity}. "
                                "Choose a unit to load or release.")
                popup.set_items(picker_items())

        popup = ListSelectScreen(self.map_screen, "Air transport",
            f"Cargo: {len(plane.get('air_cargo', []))} / {capacity}. Choose a unit to load or release.",
            picker_items(), select_cargo,
            is_enabled=lambda item: item[1][0] != "LOAD" or len(plane.get('air_cargo', [])) < capacity,
            close_on_select=False)
        screen_runner._run_pygame_sub_screen(self.map_screen, popup)

    def change_air_transport(self, plane, province, action, unit_id):
        if self._air_mission_unit_index(plane, province) is None:
            return False
        cargo_ids = [unit["unit_id"] for unit in plane.get("air_cargo", [])]
        if action == "RELEASE" and unit_id in cargo_ids:
            cargo_ids.remove(unit_id)
        elif action == "LOAD" and unit_id not in cargo_ids:
            unit = next((u for u in province.get("units", []) if u.get("unit_id") == unit_id), None)
            if unit is None or self._command_blocked_silent(unit):
                return
            cargo_ids.append(unit_id)
        else:
            return False
        try:
            queries.set_air_cargo(self.map_screen, self.map_screen.session.player_country, plane, province, cargo_ids)
        except ValueError as exc:
            self.map_screen.show_feedback(str(exc))
            return False
        self.cancel_bombard_targeting(refresh=False)
        # Loaded units leave their tile, so they no longer draw its supply.
        self._mark_draft_changed(orders_only=False)
        self.refresh_ui()
        return True

    def start_air_targeting(self, records, mission, row_key=None):
        records = [(unit, base) for unit, base in records
                   if self._air_mission_unit_index(unit, base) is not None
                   and mission in queries.available_air_missions(self.map_screen, unit, base)]
        if not records:
            self.map_screen.show_feedback("No selected aircraft can perform that mission now.")
            return
        if mission == "CARRIER":
            # Aircraft aboard a docked carrier unload at once. Any others still need a target.
            docked = [(unit, base) for unit, base in records
                      if not queries.is_water_province(base) and queries.aircraft_carrier_of(unit, base) is not None]
            if docked:
                self._unload_aircraft(docked)
                docked_ids = {id(unit) for unit, _base in docked}
                records = [(unit, base) for unit, base in records if id(unit) not in docked_ids]
                if not records:
                    return
        self.cancel_bombard_targeting(refresh=False)
        self._air_target_records = records
        self._air_target_mission = mission
        self.bombarding_unit_index = "GROUP_AIR" if row_key is None else row_key
        self.targeting_label = {"MOVE": "movement", "CARRIER": "carrier", "STRIKE": "strike", "AIR_DROP": "air drop", "SUPPLY_DROP": "supply drop"}[mission]
        self.map_screen.show_feedback(
            f"Select a {self.targeting_label} target. Existing orders stay until a valid target is chosen. Esc cancels targeting.")
        self.refresh_ui()

    def _unload_aircraft(self, records):
        """Order aircraft aboard docked carriers onto their port tile."""
        unloaded = 0
        for unit, base in records:
            try:
                order = queries.air_move_order(self.map_screen, unit, base, base, mission="CARRIER")
            except ValueError as error:
                self.map_screen.show_feedback(str(error))
                continue
            unit_actions.apply_action(self.map_screen, self.map_screen.session.player_country, base, unit, order)
            unloaded += 1
        if unloaded:
            self.cancel_bombard_targeting(refresh=False)
            self._finish_batch_command("Unload", unloaded)

    def _target_province_at(self, position):
        """Carrier targeting reads the unit icon under the pointer first, because icons can cover nearby tiles."""
        if self._air_target_mission == "CARRIER":
            province = map_input.unit_stack_province_at(self.map_screen, position)
            if province is not None:
                return province
        return queries.get_clicked_province(position, self.map_screen)

    def set_air_target(self, destination):
        """Validate the captured selection before replacing any aircraft orders."""
        if not self._air_target_records:
            return
        planned = []
        for unit, base in self._air_target_records:
            if self._air_mission_unit_index(unit, base) is None:
                self.map_screen.show_feedback("The aircraft selection changed. Select the mission again.")
                self.cancel_bombard_targeting()
                return
            try:
                order = queries.air_move_order(self.map_screen, unit, base, destination,
                                               mission=self._air_target_mission, planned=planned)
            except ValueError as exc:
                self.map_screen.show_feedback(str(exc))
                return
            planned.append((unit, base, order))
        for unit, base, order in planned:
            unit_actions.apply_action(self.map_screen, self.map_screen.session.player_country, base, unit, order)
        self.cancel_bombard_targeting(refresh=False)
        self._finish_batch_command("Air mission", len(planned))

    def draw_air_range(self, surface, base, radius, color, dashed=False):
        """Draw one range boundary onto the shared aircraft overlay.

        Tilt changes the displayed shape, never gameplay reach. Close clipped
        arcs along map edges: on small maps the circle itself can lie entirely
        outside the image even though the whole map is covered. A looping map
        has no side edges, so the outline continues across the seam.
        """
        map_ref = self.map_screen
        camera = map_ref.camera
        previous_clip = surface.get_clip()
        radius_x = radius * camera.zoom
        radius_y = radius_x * camera.tilt_factor
        map_w = map_ref.world.map_w
        # The view starts in the first map copy and shows at most two. A circle
        # around a base in the copy on either side can reach into them.
        offsets, shown_w = ((-map_w, 0, map_w, 2 * map_w), 2 * map_w) if map_ref.world.loop_map else ((0,), map_w)
        west, east = (-inf, inf) if map_ref.world.loop_map else (0, map_w)
        cx, cy = base["center"]
        edges = []
        for x in (west, east):
            remaining = radius * radius - (x - cx) ** 2
            if remaining >= 0:
                span = sqrt(remaining)
                low, high = max(0, cy - span), min(map_ref.world.map_h, cy + span)
                if low <= high:
                    edges.append(((x, low), (x, high)))
        for y in (0, map_ref.world.map_h):
            remaining = radius * radius - (y - cy) ** 2
            if remaining >= 0:
                span = sqrt(remaining)
                low, high = max(west, cx - span), min(east, cx + span)
                if low <= high:
                    edges.append(((low, y), (high, y)))
        left, top = queries.world_to_screen((0, 0), map_ref)
        right, bottom = queries.world_to_screen((shown_w, map_ref.world.map_h), map_ref)
        map_rect = pygame.Rect(round(left), round(top), round(right - left), round(bottom - top))
        clip = previous_clip.clip(map_rect).clip(pygame.Rect(
            0, map_ref.top_ui_height, surface.get_width(), surface.get_height() - map_ref.total_ui_h))
        surface.set_clip(clip)
        for offset in offsets:
            sx, sy = queries.world_to_screen(base["center"], map_ref, offset)
            rect = pygame.Rect(round(sx - radius_x), round(sy - radius_y),
                               max(1, round(2 * radius_x)), max(1, round(2 * radius_y)))
            if rect.colliderect(clip):
                if dashed:
                    _draw_range_dashes(surface, color, pi * (radius_x + radius_y), lambda part: (
                        sx + radius_x * cos(2 * pi * part), sy + radius_y * sin(2 * pi * part)))
                else:
                    pygame.draw.ellipse(surface, color, rect, AIR_RANGE_THICKNESS)
                for start, end in edges:
                    # The bottom/right world edges fall just outside pygame's
                    # exclusive Rect bounds; keep their strokes inside the image.
                    points = []
                    for point in (start, end):
                        x, y = queries.world_to_screen(point, map_ref, offset)
                        points.append((max(map_rect.left, min(map_rect.right - 1, round(x))),
                                       max(map_rect.top, min(map_rect.bottom - 1, round(y)))))
                    if dashed:
                        _draw_range_dashes(surface, color, dist(*points), lambda part: pygame.Vector2(points[0]).lerp(points[1], part))
                    else:
                        pygame.draw.line(surface, color, *points, AIR_RANGE_THICKNESS)
        surface.set_clip(previous_clip)

    def _draw_cached_air_ranges(self, surface):
        """Cache all selected ranges in one reusable viewport surface."""
        if not self._air_range_preview_key:
            return
        map_ref = self.map_screen
        camera = map_ref.camera
        clip = surface.get_clip()
        key = (self._air_range_preview_key, camera.zoom, camera.tilt_factor,
               tuple(camera.pos), map_ref.world.map_w, map_ref.world.map_h, map_ref.world.loop_map,
               map_ref.top_ui_height, map_ref.total_ui_h, surface.get_size(), tuple(clip))
        if key != self._air_range_layer_key:
            layer = self._air_range_layer
            if layer is None or layer.get_size() != surface.get_size():
                layer = pygame.Surface(surface.get_size(), pygame.SRCALPHA)
                self._air_range_layer = layer
            else:
                layer.set_clip(None)
                layer.fill((0, 0, 0, 0))
            layer.set_clip(clip)
            # Separate range bitmaps require a viewport-sized scan, copy, and
            # alpha blit per base. Draw every outline into this one layer instead.
            for base, radius in self.air_range_previews:
                self.draw_air_range(layer, base, radius, MOVE_TARGET_COLOR)
            for base, radius in self.air_strike_range_previews:
                self.draw_air_range(layer, base, radius, BOMBARD_TARGET_COLOR)
            for end, radius, color in self.air_flight_end_previews:
                self.draw_air_range(layer, end, radius, color, dashed=True)
            self._air_range_layer_key = key
        surface.blit(self._air_range_layer, (0, 0))
