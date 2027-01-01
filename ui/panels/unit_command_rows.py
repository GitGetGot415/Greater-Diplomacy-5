"""The unit rows of a command panel: their layout, text, icons, and marks on the map."""

import pygame
import data.constants as c
from ui.widgets import flag_icons
from data import queries
from ui.widgets.text_utils import fit_text, wrap_text
from ui.rendering import order_arrows, symbol_loader, unit_boxes
from data.io import country_io


# ==========================================
# SHARED COMMAND PANEL LAYOUT
# ==========================================

# Both command panels start at the same top edge. The battle pane beside either
# panel always uses the full height.
PANEL_Y = 5
PANEL_HEIGHT = c.SCREEN_HEIGHT - 70
PANEL_INSET = 8
HEADER_HELP_MAX_LINES = 2
BATTLE_PANEL_GAP = 8

UNIT_ROW_X_OFFSET = 4
UNIT_ICON_OFFSET_X = 7
UNIT_ICON_OFFSET_Y = 4
UNIT_ICON_SIZE = 32
UNIT_NAME_OFFSET_X = 46
UNIT_NAME_OFFSET_Y = 1
UNIT_STATUS_OFFSET_Y = 20
UNIT_HEALTH_BAR_OFFSET_Y = 35
UNIT_HEALTH_BAR_HEIGHT = 3

# Six tightly packed icon commands: convert, disband, repair, rename, upgrade,
# bombard (air mission for aircraft). Live status appears in the hovered header.
ACTION_START_OFFSET_X = 242
ACTION_BUTTON_STEP_X = 28
ACTION_BUTTON_OFFSET_Y = 6
ACTION_COL_CONVERT = 0
ACTION_COL_DISBAND = 1
ACTION_COL_REPAIR = 2
ACTION_COL_RENAME = 3
ACTION_COL_UPGRADE = 4
ACTION_COL_BOMBARD = 5
ACTION_ICON_INSET = 2

RENAME_BOX_OFFSET_X = UNIT_NAME_OFFSET_X
RENAME_BOX_OFFSET_Y = 7
RENAME_BOX_SIZE = (ACTION_START_OFFSET_X - UNIT_NAME_OFFSET_X - 8, 26)

# The final slim column cancels whatever order the row currently carries,
# including movement (which has no dedicated command glyph of its own).
CANCEL_BOX_GAP_X = 2
CANCEL_BOX_OFFSET_Y = 11
CANCEL_BOX_SIZE = 16

PANEL_BORDER_COLOR = c.HUD_PANEL_BORDER
SCROLLBAR_WIDTH = 8

TARGET_MARKER_RADIUS = 12
TARGET_MARKER_THICKNESS = 3
AIR_RANGE_THICKNESS = 2
AIR_RANGE_DASH = (10, 8)  # Dash and gap of the range outlines at a flight's destination.
MOVE_TARGET_COLOR = (0, 255, 0)
BOMBARD_TARGET_COLOR = (255, 200, 50)
BOMBARD_PREVIEW_ALPHA = 160

WHEEL_SCROLL_STEP = 30
UNIT_ICON_ZOOM = 1.5
# A press and release closer than this is a click, not a drag.
MAP_CLICK_DRAG_THRESHOLD = 4


class UnitCommandRows:
    """Draws unit rows and order marks. ``UnitCommandControls`` combines this with the commands."""

    def fit_icon(self, icon, size_preset, padding=6):
        """Shrinks an oversized unit sprite so it stays inside its button.

        Unit art is drawn at roughly real-world scale, so a Railroad Gun or a
        Battleship is many times the size of an infantryman and would otherwise
        spill out over the neighbouring rows.
        """
        if not icon:
            return icon

        box_w, box_h = c.SIZES.get(size_preset, (50, 50))
        box_w, box_h = box_w - padding, box_h - padding
        w, h = icon.get_size()

        if w <= box_w and h <= box_h:
            return icon

        ratio = min(box_w / w, box_h / h)
        return pygame.transform.smoothscale(icon, (max(1, int(w * ratio)), max(1, int(h * ratio))))

    def _get_action_icon(self, name, button_size=None):
        """Fill the button's icon area, scaling small glyphs up as well as down."""
        button_size = button_size or c.SIZES["orders_action_icon"]
        icon_side = max(1, min(button_size) - 2 * ACTION_ICON_INSET)
        key = (name, icon_side)
        if key not in self.action_icons:
            self.action_icons[key] = symbol_loader.get_symbol(
                name, zoom=1, fit_size=(icon_side, icon_side))
        return self.action_icons[key]

    def _order_summary(self, unit_index, unit):
        """Short status text and color for a compact roster row."""
        if queries.unit_is_air_drop_recovering(unit):
            return f"{queries.air_drop_recovery_turns(unit)}t recovery", c.UI_TEXT_MUTED
        if self.bombarding_unit_index == unit_index:
            return f"Select {self.targeting_label} target", BOMBARD_TARGET_COLOR

        order = unit.get("order", {})
        if not self._has_active_order(order):
            return "Ready", c.UI_TEXT_MUTED

        path = order.get("path", [])
        if path:
            step_word = "step" if len(path) == 1 else "steps"
            return f"Move: {len(path)} {step_word} to P{path[-1]}", (255, 225, 80)

        order_type = order.get("type", "")
        turns = order.get("turns_left")
        turn_suffix = f" | {turns}t" if turns is not None else ""
        if order_type == "MOVE":
            # An empty MOVE is the engine's normal idle placeholder, not an
            # order waiting for a destination.  _has_active_order filters it,
            # but keep this fallback neutral for malformed legacy data.
            return "Ready", c.UI_TEXT_MUTED
        if order_type == "BOMBARD":
            return f"Bombard: P{order.get('target_id', '?')}", BOMBARD_TARGET_COLOR
        if order_type in queries.AIR_ORDER_TYPES:
            radius = queries.air_order_radius(unit, order_type, context=self.map_screen)
            target_labels = {"AIR_ATTACK": "Strike", "AIR_REPOSITION": "Reposition", "AIR_DROP": "Air Drop", "SUPPLY_DROP": "Supply Drop"}
            if order.get("carrier_id"):
                target_labels["AIR_REPOSITION"] = "Land on carrier"
            label = (f"Defend Area: {order.get('priority', queries.AIR_DEFAULT_PRIORITY).title()} First"
                     if order_type == "AIR_PATROL" else
                     f"{target_labels[order_type]}: P{(order.get('route') or [order.get('target_id', '?')])[-1]}")
            if order.get("route"):
                label += f" | {len(queries.flight_stops(order))}t"
            return f"{label} | {radius:g}px", BOMBARD_TARGET_COLOR
        if order_type == "CONVERT":
            return f"Convert to {order.get('to', '?')}{turn_suffix}", (100, 180, 255)
        if order_type == "UPGRADE":
            return f"Upgrade to {queries.get_unit_display_name(order.get('target_type', '?'))}{turn_suffix}", (255, 170, 70)
        if order_type == "REPAIR":
            return f"Repairing{turn_suffix}", (100, 255, 120)
        if order_type == "DISBAND":
            return f"Disbanding{turn_suffix}", (255, 100, 100)
        if order_type:
            return order_type.title(), c.UI_TEXT_LIGHT
        return "Order queued", c.UI_TEXT_LIGHT

    @staticmethod
    def _has_active_order(order):
        """Whether an order warrants status color and an individual cancel X.

        Movement resolution retains an empty MOVE dictionary as an idle
        placeholder.  It has no destination or effect, so it must look and
        behave exactly like a unit with no order at all.
        """
        if not isinstance(order, dict) or not order:
            return False
        return order.get("type") != "MOVE" or bool(order.get("path"))

    @classmethod
    def _header_help_lines(cls, help_text, font):
        """Wrap header guidance without letting it intrude into the roster."""
        return wrap_text(
            help_text, font, cls.PANEL_WIDTH - (PANEL_INSET * 2),
            max_lines=HEADER_HELP_MAX_LINES, ellipsis=c.ELLIPSIS)

    def _unit_row_icon_rect(self, row_y):
        return pygame.Rect(self.PANEL_X + UNIT_ICON_OFFSET_X, row_y + UNIT_ICON_OFFSET_Y,
                           UNIT_ICON_SIZE, UNIT_ICON_SIZE)

    @staticmethod
    def _unit_row_health(unit):
        try:
            return float(unit.get("health", 0)), max(1.0, float(unit.get("max_health", 1)))
        except (TypeError, ValueError):
            return 0.0, 1.0

    def _draw_unit_row(self, surface, row_key, unit, province, unit_index, row_y, display_index,
                       owner_color, small_font, tiny_font, show_actions, *, icon_overlay=None):
        """Draws one 40px roster row underneath its transparent hitbox/icons."""
        row_rect = pygame.Rect(
            self.PANEL_X + UNIT_ROW_X_OFFSET, row_y,
            self.PANEL_WIDTH - SCROLLBAR_WIDTH - UNIT_ROW_X_OFFSET - 2,
            self.row_height)
        is_own = unit.get("owner") == self.map_screen.session.player_country
        under_command = not is_own and self._has_unit_command(unit)
        selectable = not self._command_blocked_silent(unit)
        selected = selectable and self.map_screen.is_unit_selected(unit)

        if selected:
            row_color = (45, 68, 68)
        elif display_index % 2:
            row_color = (37, 40, 46)
        else:
            row_color = (29, 32, 38)
        pygame.draw.rect(surface, row_color, row_rect)
        pygame.draw.rect(surface,
                         c.COLOR_GOLD_HIGHLIGHT if selected else (62, 66, 74),
                         row_rect, 1)

        row_owner_color = self.map_screen.country_colors.get(
            queries.get_unit_combat_owner(unit), owner_color)
        strip_color = row_owner_color if selected else tuple(max(35, channel // 2)
                                                              for channel in row_owner_color)
        pygame.draw.rect(surface, strip_color,
                         (row_rect.x, row_rect.y, 4, row_rect.height))

        icon_box = self._unit_row_icon_rect(row_y)
        pygame.draw.rect(surface, (20, 22, 26), icon_box)
        pygame.draw.rect(surface, (90, 95, 105), icon_box, 1)
        icon = self.unit_row_icons.get(row_key)
        if icon:
            surface.blit(icon, icon.get_rect(center=icon_box.center))
            if icon_overlay is not None:
                surface.blit(icon_overlay, icon_overlay.get_rect(center=icon_box.center))

        name_x = self.PANEL_X + UNIT_NAME_OFFSET_X
        action_x = self.PANEL_X + ACTION_START_OFFSET_X
        text_width = action_x - name_x - 7

        # rename_field takes the place of the name while the player changes it.
        if self.renaming_unit_index != row_key:
            name_color = (245, 245, 245) if selectable else c.UI_TEXT_MUTED
            name_start = name_x
            if under_command:
                name_start = flag_icons.draw_flag_centered(surface, unit["owner"], self.map_screen.world.nation_data,
                                                        name_x, row_y + UNIT_NAME_OFFSET_Y, small_font.get_height())
            name = fit_text(
                unit.get("custom_name") or queries.get_unit_display_name(unit.get("type", "Unit"), self.unit_library),
                small_font, action_x - name_start - 7)
            name_surf = small_font.render(name, True, name_color)
            surface.blit(name_surf,
                         (name_start, row_y + UNIT_NAME_OFFSET_Y))

            hp, max_hp = self._unit_row_health(unit)
            hp_ratio = max(0.0, min(1.0, hp / max_hp))
            if row_key in self._row_order_summaries:
                summary, summary_color = self._row_order_summaries[row_key]
            else:
                owner_id = unit.get("owner", "Unknown")
                summary = queries.get_country_display_name(owner_id, self.map_screen.world.nation_data)
                summary_color = c.UI_TEXT_MUTED
            volunteer_note = (" | Volunteer: " + queries.get_country_display_name(
                                  unit["volunteer_host"], self.map_screen.world.nation_data)
                              if unit.get("volunteer_host") else "")
            if under_command:
                summary = f"Under Your Command | {summary}"
            location = f"P{province['id']} | " + ("Aboard | " if id(unit) in self._aboard_unit_ids else "")
            status = fit_text(f"{location}HP {int(hp_ratio * 100)}% | {summary}{volunteer_note}",
                              tiny_font, text_width)
            surface.blit(tiny_font.render(status, True, summary_color),
                         (name_x, row_y + UNIT_STATUS_OFFSET_Y))

            bar_rect = pygame.Rect(name_x, row_y + UNIT_HEALTH_BAR_OFFSET_Y,
                                   text_width, UNIT_HEALTH_BAR_HEIGHT)
            pygame.draw.rect(surface, (65, 25, 25), bar_rect)
            if hp_ratio > 0:
                if hp_ratio > 0.6:
                    health_color = (50, 175, 70)
                elif hp_ratio > 0.3:
                    health_color = (205, 155, 40)
                else:
                    health_color = (195, 55, 45)
                fill_rect = bar_rect.copy()
                fill_rect.width = max(1, int(bar_rect.width * hp_ratio))
                pygame.draw.rect(surface, health_color, fill_rect)

        order = unit.get("order")
        has_order = self._has_active_order(order)
        if show_actions and selectable and has_order:
            cancel_x = (self.PANEL_X + ACTION_START_OFFSET_X
                        + (6 * ACTION_BUTTON_STEP_X) + CANCEL_BOX_GAP_X)
            cancel_rect = pygame.Rect(cancel_x, row_y + CANCEL_BOX_OFFSET_Y,
                                      CANCEL_BOX_SIZE, CANCEL_BOX_SIZE)
            pygame.draw.rect(surface, (145, 25, 25), cancel_rect)
            pygame.draw.rect(surface, (230, 120, 120), cancel_rect, 1)
            x_label = tiny_font.render("X", True, c.COLOR_WHITE)
            surface.blit(x_label, x_label.get_rect(center=cancel_rect.center))
            self.cancel_rects.append((cancel_rect, unit_index, province))

    def draw_target_markers(self, surface, origin_node, prov_ids, color):
        """Rings every tile the player is currently allowed to click (move steps or bombard targets)."""
        for p_id in prov_ids:
            prov = self.map_screen.world.id_to_province.get(p_id)
            if not prov:
                continue

            cx, cy = list(prov["center"])

            # Account for map wrap to get the shortest distance
            if self.map_screen.world.loop_map:
                world_dx = cx - origin_node["center"][0]
                if world_dx > self.map_screen.world.map_w / 2:
                    cx -= self.map_screen.world.map_w
                elif world_dx < -self.map_screen.world.map_w / 2:
                    cx += self.map_screen.world.map_w

            # Loop the pathmaking circles so they draw on the seam
            offsets = [0, -self.map_screen.world.map_w, self.map_screen.world.map_w] if self.map_screen.world.loop_map else [0]
            for offset in offsets:
                sx, sy = queries.world_to_screen([cx, cy], self.map_screen, offset)

                if 0 <= sx <= c.SCREEN_WIDTH and 0 <= sy <= c.SCREEN_HEIGHT:
                    pygame.draw.circle(surface, color, (int(sx), int(sy)), TARGET_MARKER_RADIUS, TARGET_MARKER_THICKNESS)

    def _cache_row_icon(self, row_key, unit):
        """Build one roster row's unit icon in its combat owner's color."""
        combat_owner = queries.get_unit_combat_owner(unit)
        row_owner_color = self.map_screen.country_colors.get(combat_owner, country_io.DEFAULT_COUNTRY_COLOR)
        icon = symbol_loader.get_symbol(
            unit.get("type", ""), zoom=UNIT_ICON_ZOOM, color=row_owner_color, country=combat_owner)
        self.unit_row_icons[row_key] = self.fit_icon(
            icon, "small_square", padding=8)

    def _draw_selected_order_paths(self, surface, records, owner_color):
        """Draw each selected unit's current order on the map, through fog.

        Each path begins at its own province and keeps its own speed, even
        when the group spans the map.
        """
        for unit, origin in records:
            if not self.map_screen.is_unit_selected(unit):
                continue
            order = unit.get("order", {})
            if not isinstance(order, dict):
                continue
            path = order.get("path", [])
            if path:
                order_arrows.draw_split_movement_path(
                    surface, self.map_screen, origin, path,
                    queries.presentation_move_speed(self.map_screen, unit), owner_color, force_visible=True)
            elif order.get("type") == "BOMBARD":
                target_id = order.get("target_id")
                bomb_range = queries.get_bombardment_range(unit.get("type", ""), context=self.map_screen)
                order_arrows.draw_bombardment_arrow(
                    surface, self.map_screen, origin, target_id,
                    bomb_range, force_visible=True)
            elif order.get("type") in queries.AIR_TARGET_MISSION_TYPES.values():
                order_arrows.draw_split_movement_path(surface, self.map_screen,
                    unit_boxes.order_path_start(self.map_screen, unit, origin), queries.flight_stops(order), 1, owner_color, force_visible=True)
