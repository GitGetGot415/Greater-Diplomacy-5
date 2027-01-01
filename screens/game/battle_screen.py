"""Managing one tile's battle: which duel each of your units fights, and who
waits in reserve.

The Orders screen owns a compact unit-command panel on the left and this lane
manager fills the clear space beside it when opened. This is where the two
decisions the lane model gives a player are edited on a separate drag-and-drop
screen opened by the overview's Edit button (labeled View, and read-only, for a
player with no units here):

  - which enemy a unit faces, when more than one is standing here. The default
    is the heaviest front first, which is usually right and occasionally very
    wrong -- a country that would rather finish off a weak neighbour than trade
    with the strong one has no other way to say so.
  - where a unit stands in the queue for the front rank. Holding a damaged unit
    back lets a fresh one take its slot, and a reserve takes no damage while
    the front bleeds. It is a preference, not a veto: a
    held unit still fills a slot nobody else can, because an empty slot is worse
    for the side than a hurt unit standing in it. Hold four of six men and the
    other two do not inherit four idle slots -- all four are still fielded.

Both are written straight onto the unit dict, where combat_rules.build_battle is
the only thing that reads them back. That is deliberate: a second store for
"who is fighting whom" is how the four callers of the old firing_lines drifted
apart in the first place. The screen is opened from Orders and closes back to
that Orders screen so battle inspection never strands the order controls.

A panel owned by the Orders screens rather than a registered state, because it
inspects one province and closes. Its battle data is a BattleView, which the
editor (screens/game/battle_editor.py) borrows while it is open.
"""

import pygame

import data.constants as c
from data import queries
from data.number_utils import count_label
from screens.game.battle_view import LANE_ROW_H, BattleView
from ui import dialogs
from ui.background_styles import BATTLE_CARD_COLORS, COMBAT_PANEL_STYLES, battle_card_color
from ui.bars import ui_bars
from ui.navigation.modal_screen import ModalScreen
from ui.rendering.font_manager import fonts
from ui.widgets.ui_elements import draw_pixel_panel, draw_wrapped_icon_row, make_info_button


#: Lane list and the selected lane's two combined side rosters.
PANE_LANES = "lanes"
PANE_FRONT = "front"
PANE_ENEMY = "enemy"
UNIT_PANES = (PANE_FRONT, PANE_ENEMY)

# Keep the original lane column beside the two opposing rosters.
LANE_COL_W = 200
CARD_COLUMNS = 3
CARD_H = 86
CARD_GAP = 4
CARD_ICON_SIZE = 24
CARD_PADDING = 4
CARD_STAT_H = 16
ROW_H = CARD_H + CARD_GAP
COL_GAP = 10
HEADER_H = 26
SCROLLBAR_W = 15
SCROLLBAR_GAP = 4
COLOR_HELP_BUTTON_TOP = 8

# The selected lane's projected winner lives below the scrolling panes and
# above the fixed footer controls. Keeping it outside the panes means it stays
# visible while a roster is scrolled, and changing the selected lane can replace
# the one-line forecast without making a second list compete for that space.
OUTCOME_H = 48
OUTCOME_GAP = 8


class Battle_Screen(ModalScreen):
    """A tile's lanes, and the player's units in them.

    ModalScreen supplies its widgets, panes, and panel frame. The Orders screens
    draw it, send it their events, and drop it when it closes.
    """

    ROW_HEIGHT = ROW_H
    PAD = 16
    PANEL_BG, PANEL_BORDER, PANEL_BORDER_WIDTH = c.PANEL_THEME_DANGER
    PANEL_STYLE = COMBAT_PANEL_STYLES["main"]
    # The panel sits close under its title to leave room for the lanes.
    TITLE_Y_OFFSET = 8

    def __init__(self, map_screen, province, orders_screen, panel_rect):
        # Set before super(), because the title depends on whether any of these units are ours.
        self.view = BattleView(map_screen, province)
        self.orders_screen = orders_screen
        super().__init__(map_screen, self.get_panel_title(), panel_size=panel_rect.size)
        self.panel_rect = pygame.Rect(panel_rect)
        self.regions = {}
        self.lane_outcome = None
        # {pane: [(rect, payload)]}, filled by refresh_ui and read by the
        # foreground painters. Safe to cache because Screen.scroll_by calls
        # refresh_ui on every wheel notch, so the rects never go stale.
        self.row_paint = {}
        self.refresh_ui()

    # ------------------------------------------------------------------ #
    #                              COMMANDS                              #
    # ------------------------------------------------------------------ #

    def can_edit_realtime(self):
        return queries.require_realtime_turn_open(self.map_screen, "battle orders")

    def open_editor(self):
        """Opens the battle editor; a player with no units here opens it read-only."""
        if not self.view.visible:
            return
        if self.view.my_units() and (not self.map_screen.can_select_map_units()
                                or not self.can_edit_realtime()):
            return
        self.orders_screen.battle_editor_overview = self
        self.orders_screen.go_to("BATTLE_EDITOR")

    def editor_closed(self):
        view = self.view
        view.province = self.map_screen.world.id_to_province.get(view.province["id"], view.province)
        self.refresh_ui()

    def exit_screen(self):
        """Closes this panel and leaves Orders open -- the Close button, or Back/Esc."""
        self.done = True
        self.orders_screen.close_battle_panel(self)

    # ------------------------------------------------------------------ #
    #                              LAYOUT                                #
    # ------------------------------------------------------------------ #

    def _layout(self):
        p = self.panel_rect
        top = p.y + 64
        footer_top = p.bottom - 66
        self.outcome_rect = pygame.Rect(
            p.x + self.PAD, footer_top - OUTCOME_H,
            max(1, p.width - 2 * self.PAD), OUTCOME_H)
        view_h = max(HEADER_H + 1,
                     self.outcome_rect.top - OUTCOME_GAP - top)
        x = p.x + self.PAD
        self.regions = {PANE_LANES: pygame.Rect(
            x, top, LANE_COL_W, view_h)}
        x += LANE_COL_W + COL_GAP
        col_w = (p.width - 2 * self.PAD - LANE_COL_W - 2 * COL_GAP) // 2
        for pane in UNIT_PANES:
            self.regions[pane] = pygame.Rect(
                x, top + HEADER_H, col_w, view_h - HEADER_H)
            x += col_w + COL_GAP
        self.list_top = top
        self.view_h = view_h

    def pane_rects(self):
        return self.regions

    def show_color_help(self):
        dialogs.show_info(
            "Battle Card Colors",
            f"{BATTLE_CARD_COLORS['frontline'].capitalize()}: Frontline units.\n"
            f"{BATTLE_CARD_COLORS['reserve'].capitalize()}: Available reserves.\n"
            f"{BATTLE_CARD_COLORS['held'].capitalize()}: Held reserves.\n\n"
            "Muted, grayer cards: Units you cannot control.")

    # ------------------------------------------------------------------ #
    #                             RENDERING                              #
    # ------------------------------------------------------------------ #

    def _build_footer(self, btn_y):
        p = self.panel_rect
        viewing = not self.view.my_units()
        edit = self.button(p.x + self.PAD, btn_y, 130, "blue",
                           "View" if viewing else "Edit", self.open_editor)
        edit.disabled = not (self.view.visible and (viewing or self.map_screen.can_select_map_units()))
        self.elements.append(edit)
        self.elements.append(
            self.button(p.right - self.PAD - 130, btn_y, 130,
                        "red", "Close Battle", self.exit_screen, sound_kind="back"))

    def refresh_ui(self):
        self.view.rebuild()
        self._layout()
        self.elements = []
        self.row_paint = {}
        self.card_surfaces = {}
        self.side_counts = {}
        self.lane_outcome = None
        p = self.panel_rect

        self._build_footer(p.bottom - 52)
        color_help = make_info_button(0, p.y + COLOR_HELP_BUTTON_TOP, self.show_color_help)
        color_help.rect.right = p.right - self.PAD
        self.elements.append(color_help)

        if not self.view.visible or not self.view.battle.lanes:
            return

        self._lane_rows()
        lane, near, far = self.view.current()
        self.lane_outcome = self.view.estimate_outcome(lane)
        for side, pane in ((near, PANE_FRONT), (far, PANE_ENEMY)):
            # Keep the player's whole available bench, including allied units,
            # while showing the opposing lane's own reserves in its column.
            reserves = self.view.side_bench(side) if self.view.is_mine(side) else side.reserve
            # Display available reserves before held units without changing
            # combat priority or separating the continuous roster into sections.
            reserves = sorted(reserves, key=lambda unit: unit.get("combat_stance") == "RESERVE")
            units = list(side.front) + list(reserves)
            self.side_counts[pane] = len(units)
            self._unit_cards(pane, units, reserve_ids={id(unit) for unit in reserves})

    def _lane_rows(self):
        """One row per lane: the two sides' flags, and how the fight stands.

        Buttons carry no text -- _paint_lanes draws the shared lane labels over them.
        """
        rect = self.regions[PANE_LANES]
        # Every lane is selectable; the player's are picked out in color so a
        # crowded tile still reads at a glance.
        mine = {id(lane) for lane in self.view.my_lanes()}
        self.row_paint[PANE_LANES] = []
        for i, y in self.pane_rows(PANE_LANES, len(self.view.battle.lanes), rect.y,
                                   rect.height, row_h=LANE_ROW_H):
            lane = self.view.battle.lanes[i]
            color = "blue" if id(lane) in mine else "grey"
            btn = self.button(rect.x, y, rect.width - SCROLLBAR_W - SCROLLBAR_GAP,
                              color, "", lambda idx=i: self._select(idx))
            btn.rect.height = LANE_ROW_H
            btn.height = LANE_ROW_H
            btn.is_selected = (i == self.view.selected_lane)
            self.add_pane_row(PANE_LANES, btn)
            sides = tuple((side, len(side.front)) for side in self.view.near_far(lane))
            self.row_paint[PANE_LANES].append(
                (btn.rect, self.view.lane_label(lane, btn.rect.size, sides)))

    def _unit_cards(self, pane, unit_list, *, reserve_ids):
        """Passive, cached cards; only lane rows and footer actions are buttons."""
        rect = self.regions[pane]
        card_w = (rect.width - SCROLLBAR_W - SCROLLBAR_GAP
                  - (CARD_COLUMNS - 1) * CARD_GAP) // CARD_COLUMNS
        self.row_paint[pane] = []
        rows = (len(unit_list) + CARD_COLUMNS - 1) // CARD_COLUMNS
        # A different lane can have fewer cards than the previously scrolled one.
        scroll = self.pane(pane)
        limit = min(0, rect.height - rows * self.ROW_HEIGHT)
        scroll.value = max(limit, min(0, scroll.value))
        for grid_row, y in self.pane_rows(pane, rows, rect.y, rect.height):
            for column in range(CARD_COLUMNS):
                index = grid_row * CARD_COLUMNS + column
                if index >= len(unit_list):
                    break
                unit = unit_list[index]
                card_rect = pygame.Rect(
                    rect.x + column * (card_w + CARD_GAP), y, card_w, CARD_H)
                self.row_paint[pane].append((card_rect, (unit, "")))
                self.card_surfaces[pane, id(unit)] = self._card_surface(
                    unit, card_rect.size, id(unit) in reserve_ids)

    def _card_surface(self, unit, size, is_reserve):
        surface = pygame.Surface(size, pygame.SRCALPHA)
        held = unit.get("combat_stance") == "RESERVE"
        color = battle_card_color(
            frontline=not is_reserve, held=held, controllable=self.view.can_command(unit))
        draw_pixel_panel(surface, surface.get_rect(), color,
                         self.PANEL_BORDER)
        row = self.view.combat_row_data[id(unit)]
        icon = row["unit_icon"]
        if icon is not None:
            icon = pygame.transform.scale_by(icon, CARD_ICON_SIZE / max(icon.get_size()))
            surface.blit(icon, icon.get_rect(
                center=(size[0] // 2, CARD_PADDING + CARD_ICON_SIZE // 2)))
        # Use the same stat entries as Orders and the editor, including the
        # separate fort bonus. Always show defense, including zero.
        entries = dict(row["entries"])
        entries.setdefault(c.ICON_DEFENSE, queries.format_number(row["defense"]))
        for index, key in enumerate((c.ICON_ATTACK, c.ICON_HEALTH, c.ICON_DEFENSE)):
            draw_wrapped_icon_row(
                surface, fonts.get("small"), [(key, entries[key])],
                CARD_PADDING, CARD_PADDING * 2 + CARD_ICON_SIZE + index * CARD_STAT_H,
                c.UI_TEXT_LIGHT, max(1, size[0] - CARD_PADDING * 2), icon_size=16)
        return surface

    # -- painting -------------------------------------------------------- #

    def _paint_lanes(self, surface):
        for rect, label in self.row_paint.get(PANE_LANES, ()):
            surface.blit(label, rect)

    def _paint_side_heading(self, surface, rect, side, count_text):
        """Paints a side's flags and roster count above its unit column."""
        header_rect = pygame.Rect(rect.x, rect.y - HEADER_H, rect.width, HEADER_H)
        small = fonts.get("small")
        count_surf = small.render(count_text, True, c.UI_TEXT_DIM)
        available_width = max(1, header_rect.width - count_surf.get_width() - 8)
        self.view.draw_side_flags(surface, side, header_rect.x, header_rect, small, available_width)
        surface.blit(
            count_surf,
            count_surf.get_rect(midright=(header_rect.right, header_rect.centery)))

    def _paint_units(self, pane):
        """Blit cached cards without hover states or gameplay queries."""
        def paint(surface):
            for rect, (unit, _note) in self.row_paint.get(pane, ()):
                surface.blit(self.card_surfaces[pane, id(unit)], rect)
        return paint

    def draw_elements(self, surface):
        """Rows crop to their own pane, and their decoration crops with them.

        Each side has one clip region shared by its front and reserve cards.
        """
        self.draw_panes(surface, foregrounds={
            PANE_LANES: self._paint_lanes,
            **{pane: self._paint_units(pane) for pane in UNIT_PANES},
        })

    def _select(self, index):
        self.view.selected_lane = index
        self.refresh_ui()

    def get_panel_title(self):
        owner = self.view.province.get("owner", "Unclaimed")
        verb = "Manage" if self.view.my_units() else "View"
        owner_name = queries.get_country_display_name(owner, self.view.map_screen.world.nation_data)
        return f"{verb} Battle - Province {self.view.province.get('id')} ({owner_name})"

    def draw_body(self, surface):
        p = self.panel_rect

        if not self.view.visible:
            self.label(surface, "This province is hidden by fog of war.",
                       (p.x + self.PAD, self.list_top), preset="normal")
            return

        if not self.view.battle.lanes:
            self.label(surface, "No lanes here -- nobody in this province is fighting anybody.",
                       (p.x + self.PAD, self.list_top), preset="normal")
            return

        lane, near, far = self.view.current()
        summary = (f"Combat width {self.view.battle.width} of {self.view.combat_width}   |   "
                   f"{count_label(len(self.view.battle.lanes), 'lane')}   |   {lane.slots} slots per side")
        if not (self.view.is_mine(near) or self.view.is_mine(far)):
            summary += "   |   OBSERVING - you have no units in this duel"
        self.label(surface, summary, (p.x + self.PAD, p.y + 30))

        # Who is on each side and what width they were given. A side is a
        # coalition and the split between its members is the thing a player has
        # no other way to find out -- it is why their nine units field five.
        self.label(surface, f"{self.view.composition(near)}   v   {self.view.composition(far)}",
                   (p.x + self.PAD, p.y + 48))

        for side, pane in ((near, PANE_FRONT), (far, PANE_ENEMY)):
            self._paint_side_heading(
                surface, self.regions[pane], side,
                f"{self.side_counts[pane]} units")

        ui_bars.draw_translucent_panel(
            surface, self.regions[PANE_LANES], (0, 0, 0, 60),
            border_color=c.UI_TEXT_MUTED, border_width=1)
        self.view.draw_outcome(surface, lane, self.outcome_rect, self.lane_outcome)

    def draw(self, surface):
        """Paints this panel only: Orders has already drawn the live map and its own panel."""
        ui_bars.draw_screen_panel(surface, self, self.get_panel_title())
        self.draw_body(surface)
        self.draw_elements(surface)
        self.draw_foreground(surface)

    def draw_foreground(self, surface):
        for pane in (PANE_LANES, *UNIT_PANES):
            rect = self.regions.get(pane)
            if rect:
                # Rows are clipped above this fixed edge as they scroll into
                # the footer, instead of disappearing a whole row early.
                pygame.draw.line(surface, c.UI_TEXT_MUTED,
                                 (rect.left, rect.bottom), (rect.right - 1, rect.bottom))
                # The shared helper shows negative scroll ranges and clears
                # stale hitboxes when a pane no longer needs a scrollbar.
                self.draw_pane_scrollbar(
                    surface, pane, rect.right - SCROLLBAR_W, rect.y, rect.height,
                    width=SCROLLBAR_W)

    def additional_events(self, event):
        self.route_pane_scroll(event)

