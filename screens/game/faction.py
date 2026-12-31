import pygame
from ui.navigation.screen import Screen
import data.constants as c
from map_logic.actions.player_actions import rename_player_faction
from ui.background_styles import FACTION_PANEL_STYLES
from ui.bars import ui_bars
from ui.widgets.flag_icons import draw_flag_centered
from ui.widgets.ui_elements import Button, draw_progress_bar, make_back_button
from ui.widgets.text_utils import fit_text
from ui.rendering.font_manager import fonts
from map_logic.diplomacy import faction_leadership
from map_logic.diplomacy.action_definitions import availability
from data import queries
from ui import dialogs

from map_logic.diplomacy import player_diplomacy_actions
from ui.rendering import country_names
from screens.game import map_input
from data.number_utils import count_label

PAGE_MARGIN = 40
PANEL_GAP = 12                 # between the panels, the leadership strip, and the buttons
PANEL_PADDING = 14
TITLE_Y = 28
TITLE_SIDE_MARGIN = 160        # keeps a long faction name clear of the Back button
SUMMARY_Y = 82
PANELS_TOP = 116
COMPARISON_WIDTH = 420
STRIP_HEIGHT = 46
BUTTON_HEIGHT = c.SIZES["medium"][1]
BUTTON_GAP = 20
BUTTON_BOTTOM_GAP = 20
CLAIM_BUTTON_SIZE = "faction_claim"   # Rename Faction uses the same slot for the leader

# The member list scrolls inside a fixed pane, which keeps a large faction usable.
HEADER_ROW_HEIGHT = 26
MEMBER_ROW_HEIGHT = 48
MEMBER_ROW_GAP = 4
SCROLLBAR_WIDTH = 12
SCROLLBAR_GAP = 8
ROW_FLAG_SIZE = (36, 24)
ROW_FLAG_X = 10
ROW_NAME_X = 58
ROW_NAME_WIDTH = 270
# Right edges, from the left of a row. The share bar ends before the share text.
ROW_STRENGTH_RIGHT = 420
ROW_SHARE_BAR = (440, 130, 14)        # x, width, height
ROW_SHARE_RIGHT = 620
ROW_RATIO_GAP = 12                    # from the ratio to the right edge of the row

DETAIL_FLAG_SIZE = (72, 48)
DETAIL_TABLE_Y = 84
DETAIL_ROW_HEIGHT = 30
DETAIL_VALUE_RIGHTS = (270, 390)      # You, Them
DETAIL_BUTTON_HEIGHT = 40

STRIP_BAR_SIZE = (320, 16)
STRIP_TURNS_WIDTH = 130

STRENGTH_SUBTOTAL_COLOR = c.COLOR_GOLD_HIGHLIGHT
STRENGTH_TOTAL_COLOR = c.UI_COLORS["orange"][1]


def _ratio_text(mine, theirs):
    return f"{mine / theirs:,.2f}x" if theirs > 0 else "N/A"


def _strength_text(power):
    return f"{power['total']:,.1f}"


class Faction_Screen(Screen):
    back_state = "MAP"

    def __init__(self):
        super().__init__()
        self.bg_color = (30, 35, 40)
        self.map_screen = None
        self.faction = ""
        self.members = []
        self.selected_member = None
        inner_width = c.SCREEN_WIDTH - 2 * PAGE_MARGIN
        self.buttons_y = c.SCREEN_HEIGHT - BUTTON_BOTTOM_GAP - BUTTON_HEIGHT
        self.strip_rect = pygame.Rect(PAGE_MARGIN, self.buttons_y - PANEL_GAP - STRIP_HEIGHT, inner_width, STRIP_HEIGHT)
        panel_height = self.strip_rect.top - PANEL_GAP - PANELS_TOP
        self.members_rect = pygame.Rect(PAGE_MARGIN, PANELS_TOP, inner_width - COMPARISON_WIDTH - PANEL_GAP, panel_height)
        self.comparison_rect = pygame.Rect(self.members_rect.right + PANEL_GAP, PANELS_TOP, COMPARISON_WIDTH, panel_height)
        self.list_rect = self.members_rect.inflate(-2 * PANEL_PADDING, -2 * PANEL_PADDING)
        self.list_rect.top += HEADER_ROW_HEIGHT
        self.list_rect.height -= HEADER_ROW_HEIGHT
        self.scroll.content_rect = self.list_rect

    def on_enter(self, app, previous):
        self.start_faction(app.states["MAP"])

    def start_faction(self, map_ref):
        """Read every member's strength once. The map does not process turns while this screen is open."""
        self.map_screen = map_ref
        self.scroll.value = 0
        self.selected_member = None
        self.faction = queries.get_country_faction(map_ref.session.player_country, map_ref.world.nation_data)
        self.members = faction_leadership.member_strengths(map_ref, self.faction)
        self.refresh_ui()

    def _member(self, nation):
        return next((row for row in self.members if row["nation"] == nation), None)

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen)]
        if not self.map_screen or not self.faction:
            return

        player = self.map_screen.session.player_country
        nation_data = self.map_screen.world.nation_data
        is_leader = queries.is_faction_leader(player, nation_data)
        if self.selected_member is None:
            # The leader, or the strongest other member if the player leads.
            others = [row["nation"] for row in self.members if row["nation"] != player]
            leader = queries.get_faction_leader(self.faction, nation_data)
            self.selected_member = leader if leader in others else next(iter(others), None)

        self._add_member_rows()
        self._prepare_comparison(is_leader)
        self._prepare_leadership_strip()
        self._add_action_buttons(is_leader)

    def _add_action_buttons(self, is_leader):
        player = self.map_screen.session.player_country
        nation_data = self.map_screen.world.nation_data
        pending_action, _ = queries.get_diplomatic_status(player, player, nation_data)

        # 1. Claim Leadership Button, or Rename Faction for the leader
        #
        # Shown to every member rather than only to one already qualified, so a
        # player can find out that the chair is takeable at all -- and read how
        # far off they are. A disabled button carrying its own reason is the
        # idiom Leave Faction already uses.
        if is_leader:
            first = Button(0, self.buttons_y, CLAIM_BUTTON_SIZE, "blue", "Rename Faction", self.start_rename)
        else:
            first = self._claim_button(pending_action)

        # 2. Faction Territories Button
        btn_territories = Button(0, self.buttons_y, "medium", "blue", "Faction Territories", self.view_territories)

        # 3. Leave Faction Button
        leave_text = "Undo Leave" if pending_action == "LEAVE_FACTION" else "Leave Faction"
        leave_color = "red" if pending_action == "LEAVE_FACTION" else "orange"
        btn_leave = Button(0, self.buttons_y, "medium", leave_color, leave_text, self.leave_faction)
        btn_leave.fit_text = btn_leave.fit_single_line = True
        if is_leader:
            btn_leave.apply_state(enabled=False, text="Leaders Cannot Leave")
        elif nation_data.get(player, {}).get("master", ""):
            btn_leave.apply_state(enabled=False, text="Puppets Cannot Leave")

        # 4. Disband Faction Button
        disband_text = "Undo Disband" if pending_action == "DISBAND_FACTION" else "Disband Faction"
        disband_color = "orange" if pending_action == "DISBAND_FACTION" else "red"
        btn_disband = Button(0, self.buttons_y, "medium", disband_color, disband_text, self.disband_faction)
        btn_disband.apply_state(enabled=is_leader, color=disband_color)

        buttons = (first, btn_territories, btn_leave, btn_disband)
        x = (c.SCREEN_WIDTH - sum(button.rect.width for button in buttons) - BUTTON_GAP * (len(buttons) - 1)) // 2
        for button in buttons:
            button.rect.x = x
            x += button.rect.width + BUTTON_GAP
            self.elements.append(button)

    def _add_member_rows(self):
        """Add one button for each visible member. The player's own row cannot be selected."""
        player = self.map_screen.session.player_country
        pane = self.list_rect
        self.scroll.limit = min(0, pane.height - len(self.members) * MEMBER_ROW_HEIGHT + MEMBER_ROW_GAP)
        self.scroll.value = max(self.scroll.limit, min(0, self.scroll.value))
        size = (pane.width - SCROLLBAR_WIDTH - SCROLLBAR_GAP, MEMBER_ROW_HEIGHT - MEMBER_ROW_GAP)
        guard = self.content_hover_guard()
        for index, row in enumerate(self.members):
            y = pane.top + index * MEMBER_ROW_HEIGHT + self.scroll.value
            if y + MEMBER_ROW_HEIGHT <= pane.top or y >= pane.bottom:
                continue
            nation = row["nation"]
            button = Button(pane.left, y, size, "blue",
                            queries.get_country_display_name(nation, self.map_screen.world.nation_data),
                            lambda target=nation: self.select_member(target),
                            image=self._row_surface(row, size), show_text=False, sound_kind="select_category")
            button.apply_state(enabled=nation != player, color="blue")
            button.is_selected = nation == self.selected_member
            button.is_scrollable = True
            button.click_guard = guard
            self.elements.append(button)
        self.scroll.track, self.scroll.handle = ui_bars.get_standard_scrollbar_rects(
            self.scroll.value, self.scroll.limit, pane.right - SCROLLBAR_WIDTH, pane.top, pane.height, SCROLLBAR_WIDTH)

    def _row_surface(self, row, size):
        """Draw a member's flag, name, status, strength, share and ratio to the player."""
        nation_data = self.map_screen.world.nation_data
        player = self.map_screen.session.player_country
        nation, power = row["nation"], row["power"]
        surface = pygame.Surface(size, pygame.SRCALPHA)
        middle = size[1] // 2
        normal, small = fonts.get("normal"), fonts.get("small")

        draw_flag_centered(surface, nation, nation_data, ROW_FLAG_X, 0, size[1], ROW_FLAG_SIZE)
        name = normal.render(fit_text(queries.get_country_display_name(nation, nation_data), normal, ROW_NAME_WIDTH),
                             True, c.COLOR_WHITE)
        status = self._member_status(row)
        if status:
            text = small.render(fit_text(status, small, ROW_NAME_WIDTH), True, c.UI_TEXT_LIGHT)
            surface.blit(name, name.get_rect(bottomleft=(ROW_NAME_X, middle + 2)))
            surface.blit(text, text.get_rect(topleft=(ROW_NAME_X, middle + 1)))
        else:
            surface.blit(name, name.get_rect(midleft=(ROW_NAME_X, middle)))

        bar_x, bar_width, bar_height = ROW_SHARE_BAR
        draw_progress_bar(surface, pygame.Rect(bar_x, middle - bar_height // 2, bar_width, bar_height), row["share"])
        ratio = "-" if nation == player else _ratio_text(self._member(player)["power"]["total"], power["total"])
        for text, right in ((_strength_text(power), ROW_STRENGTH_RIGHT), (f"{row['share']:.0%}", ROW_SHARE_RIGHT),
                            (ratio, size[0] - ROW_RATIO_GAP)):
            rendered = normal.render(text, True, c.COLOR_WHITE)
            surface.blit(rendered, rendered.get_rect(midright=(right, middle)))
        return surface

    def _member_status(self, row):
        """Return the line under a member's name, or an empty string."""
        player = self.map_screen.session.player_country
        nation_data = self.map_screen.world.nation_data
        nation, claim = row["nation"], row["claim"]
        parts = []
        if nation == player:
            parts.append("You")
        if queries.is_faction_leader(nation, nation_data):
            parts.append("Leader")
        master = nation_data.get(nation, {}).get("master", "")
        if master:
            parts.append(f"Puppet of {queries.get_country_display_name(master, nation_data)}")
        if queries.is_government_in_exile(nation, self.map_screen.world.map_data, nation_data):
            parts.append("Government in Exile")
        if queries.get_diplomatic_status(player, nation, nation_data)[0] == "KICK_FACTION_MEMBER":
            parts.append("Kick Pending")
        if claim and claim["held"] > 0 and claim["ahead"]:
            # Everyone in the faction sees a claim: a handover changes who negotiates for the bloc.
            # A member below the bar now loses its count at the next turn, so it has no claim to show.
            remaining = claim["needed"] - claim["held"]
            parts.append(f"Can claim in {count_label(remaining, 'turn')}" if remaining > 0
                         else "Can claim now")
        return " | ".join(parts)

    def select_member(self, nation):
        if self._member(nation) is None or nation in (self.selected_member, self.map_screen.session.player_country):
            return
        self.selected_member = nation
        self.refresh_ui()

    def _prepare_comparison(self, is_leader):
        """Draw the comparison with the selected member, and add its buttons."""
        rect = self.comparison_rect
        self.comparison_surface = surface = pygame.Surface(rect.size, pygame.SRCALPHA)
        normal, small, heading = fonts.get("normal"), fonts.get("small"), fonts.get("heading2")
        if self.selected_member is None:
            surface.blit(normal.render("No other members.", True, c.UI_TEXT_MUTED), (PANEL_PADDING, PANEL_PADDING))
            return

        player = self.map_screen.session.player_country
        nation_data = self.map_screen.world.nation_data
        row = self._member(self.selected_member)
        mine, theirs = self._member(player)["power"], row["power"]
        name_x = draw_flag_centered(surface, row["nation"], nation_data, PANEL_PADDING, PANEL_PADDING,
                                    DETAIL_FLAG_SIZE[1], DETAIL_FLAG_SIZE) + PANEL_PADDING // 2
        name_width = rect.width - PANEL_PADDING - name_x
        name = queries.get_country_display_name(row["nation"], nation_data)
        surface.blit(heading.render(fit_text(name, heading, name_width), True, c.UI_TEXT_BRIGHT), (name_x, PANEL_PADDING))
        surface.blit(small.render(fit_text(self._member_status(row), small, name_width), True, c.UI_TEXT_MUTED),
                     (name_x, PANEL_PADDING + heading.get_height()))

        def table_row(y, label, values, color, value_color=None):
            surface.blit(normal.render(label, True, color), (PANEL_PADDING, y))
            for text, right in zip(values, DETAIL_VALUE_RIGHTS):
                rendered = normal.render(text, True, value_color or color)
                surface.blit(rendered, rendered.get_rect(topright=(right, y)))

        y = DETAIL_TABLE_Y
        table_row(y, "", ("You", "Them"), c.UI_TEXT_MUTED)
        for label, read, color in (
                ("Army strength", lambda power: power["military"]["total"], None),
                ("Income value", lambda power: power["economy_power"], None),
                ("Total strength", lambda power: power["total"], STRENGTH_TOTAL_COLOR)):
            y += DETAIL_ROW_HEIGHT
            table_row(y, label, (f"{read(mine):,.1f}", f"{read(theirs):,.1f}"), color or c.UI_TEXT_LIGHT)
        y += DETAIL_ROW_HEIGHT + PANEL_PADDING
        surface.blit(normal.render(f"You have {_ratio_text(mine['total'], theirs['total'])} their strength",
                                   True, c.UI_TEXT_BRIGHT), (PANEL_PADDING, y))

        width = (rect.width - 3 * PANEL_PADDING) // 2
        button_y = rect.bottom - PANEL_PADDING - DETAIL_BUTTON_HEIGHT
        # The popup plays its own sound.
        self.elements.append(Button(rect.left + PANEL_PADDING, button_y, (width, DETAIL_BUTTON_HEIGHT), "blue",
                                    "Full Breakdown", self.show_strength_breakdown, sound_kind=None))
        if is_leader:
            self.elements.append(self._kick_button(
                self.selected_member, rect.left + 2 * PANEL_PADDING + width, button_y, (width, DETAIL_BUTTON_HEIGHT)))

    def _kick_button(self, member, x, y, size):
        player = self.map_screen.session.player_country
        pending_action, _ = queries.get_diplomatic_status(player, member, self.map_screen.world.nation_data)
        queued = pending_action == "KICK_FACTION_MEMBER"
        button = Button(x, y, size, "red", "Undo Kick" if queued else "Kick", lambda: self.kick_member(member))
        allowed = queued or availability(self.map_screen, player, member, "KICK_FACTION_MEMBER").allowed
        button.apply_state(enabled=allowed, color="red")
        return button

    def _prepare_leadership_strip(self):
        """Draw the player's progress to a claim, or the closest other member's if the player cannot claim."""
        player = self.map_screen.session.player_country
        claimants = [row for row in self.members if row["claim"]]
        row = next((row for row in claimants if row["nation"] == player), None)
        if row is None:
            row = max(claimants, key=lambda other: (other["claim"]["ahead"], other["claim"]["held"], other["power"]["total"]),
                      default=None)

        self.strip_surface = surface = pygame.Surface(self.strip_rect.size, pygame.SRCALPHA)
        font = fonts.get("normal")
        middle = self.strip_rect.height // 2

        def draw_text(text, x, color):
            rendered = font.render(text, True, color)
            surface.blit(rendered, rendered.get_rect(midleft=(x, middle)))
            return x + rendered.get_width() + PANEL_PADDING

        x = draw_text("Leadership", PANEL_PADDING, c.COLOR_GOLD_HIGHLIGHT)
        if row is None:
            draw_text("No member can claim it.", x, c.UI_TEXT_MUTED)
            return
        claim, power = row["claim"], row["power"]["total"]
        turns_x = self.strip_rect.width - PANEL_PADDING - STRIP_TURNS_WIDTH
        bar = pygame.Rect(turns_x - PANEL_PADDING - STRIP_BAR_SIZE[0], middle - STRIP_BAR_SIZE[1] // 2, *STRIP_BAR_SIZE)
        progress = f"{_ratio_text(power, claim['leader_power'])} of the {claim['margin']:g}x needed"
        name = "You" if row["nation"] == player else queries.get_country_display_name(
            row["nation"], self.map_screen.world.nation_data)
        name_width = bar.left - PANEL_PADDING - x - font.size(f": {progress}")[0]
        draw_text(f"{fit_text(name, font, name_width)}: {progress}", x, c.UI_TEXT_BRIGHT)
        draw_progress_bar(surface, bar, power / claim["bar"] if claim["bar"] > 0 else float(claim["ahead"]))
        draw_text(f"{claim['held']} of {claim['needed']} turns", turns_x, c.UI_TEXT_BRIGHT)

    def show_strength_breakdown(self):
        """Both strength sums, and the bar for a leadership claim between the two countries."""
        nation_data = self.map_screen.world.nation_data
        me, them = self._member(self.map_screen.session.player_country), self._member(self.selected_member)
        mine, theirs = me["power"], them["power"]

        def heading(row, role):
            return f"{queries.get_country_display_name(row['nation'], nation_data)}{role}"

        them_leads = queries.is_faction_leader(them["nation"], nation_data)
        footer = [f"You have {_ratio_text(mine['total'], theirs['total'])} their strength"]
        claim = None
        if them_leads:
            claim = me["claim"]
        elif queries.is_faction_leader(me["nation"], nation_data):
            claim = them["claim"]
        if claim:
            footer += [f"Needed to claim: {claim['leader_power']:,.1f} x {claim['margin']:g} = {claim['bar']:,.1f}",
                       f"Turns at or above the bar: {claim['held']} of {claim['needed']}"]
        dialogs.show_comparison_table("Strength", (heading(me, " (You)"), heading(them, " (Leader)" if them_leads else "")),
                                      self._strength_rows(mine, theirs), footer)

    @staticmethod
    def _strength_rows(mine, theirs):
        """(your value, label, leader's value, color, rule_below) for each step of nation_power.

        A value that a weight or divisor changes shows the value that counts,
        with the operation in its label.
        """
        def row(label, read, color=None, rule_below=False, fmt="{:,.1f}"):
            return fmt.format(read(mine)), label, fmt.format(read(theirs)), color, rule_below

        army, economy = mine["military"], mine["economy"]
        return [
            row("Units", lambda p: p["military"]["units"], fmt="{:,}"),
            row("Attack", lambda p: p["military"]["attack"]),
            row("Defense", lambda p: p["military"]["defense"]),
            row(f"Health / {army['health_divisor']:g}", lambda p: p["military"]["health_value"]),
            row("Army strength", lambda p: p["military"]["total"], STRENGTH_SUBTOTAL_COLOR, True),
            row(f"Manpower income x {economy['manpower_weight']:g}", lambda p: p["economy"]["manpower_value"]),
            row(f"Materials income x {economy['materials_weight']:g}", lambda p: p["economy"]["materials_value"]),
            row(f"Fuel income x {economy['fuel_weight']:g}", lambda p: p["economy"]["fuel_value"]),
            row(f"Income value / {mine['economy_divisor']:g}", lambda p: p["economy_power"],
                STRENGTH_SUBTOTAL_COLOR, True),
            row("Total strength", lambda p: p["total"], STRENGTH_TOTAL_COLOR, True),
        ]

    def _claim_button(self, pending_action):
        """Take the chair, or the reason you cannot yet.

        The wait is stated as a fact about the world -- "stronger for 3 of 6
        turns" -- rather than counted down silently, because a mechanic whose
        only visible symptom is a button that turns on one day is one nobody
        finds.
        """
        player = self.map_screen.session.player_country
        queued = pending_action == "CLAIM_FACTION_LEADERSHIP"
        text = "Undo Claim" if queued else "Claim Leadership"
        btn = Button(0, self.buttons_y, CLAIM_BUTTON_SIZE, "red" if queued else "orange", text, self.claim_leadership)

        if queued:
            return btn

        claim = self._member(player)["claim"]
        if claim is None:
            nation_data = self.map_screen.world.nation_data
            if nation_data.get(player, {}).get("master", ""):
                btn.apply_state(enabled=False, text="Puppets Cannot Claim")
            elif not queries.get_faction_leader(
                    queries.get_country_faction(player, nation_data), nation_data):
                btn.apply_state(enabled=False, text="Faction Needs A Leader")
            else:
                btn.apply_state(enabled=False, text="Cannot Claim Leadership")
            return btn

        # The count is from the last turn processing; `ahead` is now. The claim
        # resolves after the next count, so it needs both.
        held, needed, ahead = claim["held"], claim["needed"], claim["ahead"]
        if held >= needed and ahead:
            return btn
        if not ahead:
            btn.apply_state(enabled=False, text=f"Need {c.FACTION_CHALLENGE_MARGIN}x The Leader")
        else:
            btn.apply_state(enabled=False, text=f"Stronger For {held} Of {needed} Turns")
        return btn

    def claim_leadership(self):
        self.queue_diplomacy_action(self.map_screen.session.player_country,
                                    "CLAIM_FACTION_LEADERSHIP")

    def leave_faction(self):
        self.queue_diplomacy_action(self.map_screen.session.player_country, "LEAVE_FACTION")

    def disband_faction(self):
        self.queue_diplomacy_action(self.map_screen.session.player_country, "DISBAND_FACTION")

    def kick_member(self, member):
        if not player_diplomacy_actions.can_edit_diplomacy(self.map_screen):
            return
        self.queue_diplomacy_action(member, "KICK_FACTION_MEMBER")

    def view_territories(self):
        self.next_state, self.done = "FACTION_TERRITORIES", True
        
    def start_rename(self):
        """Opens the popup that asks for a new faction name."""
        player_country = self.map_screen.session.player_country
        current_name = queries.get_country_faction(player_country, self.map_screen.world.nation_data)
        dialogs.ask_string("Rename Faction", f"Enter a new name for {current_name}:", self.confirm_rename,
                           initial=current_name, allow_empty=False, max_length=c.FACTION_NAME_MAX_LENGTH)

    def confirm_rename(self, new_name):
        """Applies the popup's answer. Cancel gives None, which changes nothing."""
        if new_name is None or not self.map_screen: return
        if self.map_screen.session.is_realtime:
            if not player_diplomacy_actions.can_edit_diplomacy(self.map_screen):
                return
        player_country = self.map_screen.session.player_country
        old_name = queries.get_country_faction(player_country, self.map_screen.world.nation_data)
        new_name = new_name.strip()

        if new_name and old_name and new_name != old_name:
            renamed = rename_player_faction(self.map_screen, new_name)
            if renamed:
                self.map_screen.show_feedback(f"Faction renamed to {new_name}.")
                self.faction = queries.get_country_faction(player_country, self.map_screen.world.nation_data)
                country_names.clear_country_name_cache(self.map_screen)
                self.map_screen.refresh_diplomacy_maps()
            else:
                self.map_screen.show_feedback(
                    "Faction names must be unique, and only its leader may rename it.")

        self.refresh_ui()

    def additional_events(self, event):
        self.handle_list_scroll(event, content=True)

    def additional_draw(self, surface):
        if not self.map_screen: return

        if not self.faction:
            ui_bars.draw_centered_title(surface, "No Faction", 100, font_preset="title", color=c.UI_TEXT_MUTED)
            return

        title = fit_text(f"Faction: {self.faction}", fonts.get("title"), c.SCREEN_WIDTH - 2 * TITLE_SIDE_MARGIN)
        ui_bars.draw_centered_title(surface, title, TITLE_Y, font_preset="title")
        ui_bars.draw_centered_title(surface, self._summary_text(), SUMMARY_Y, font_preset="normal", color=c.UI_TEXT_LIGHT)

        style = FACTION_PANEL_STYLES["main"]
        _background, border, border_width = c.PANEL_THEME_INFO
        for rect in (self.members_rect, self.comparison_rect, self.strip_rect):
            ui_bars.draw_modal_box(surface, rect, bg_color=style["color"], border_color=border,
                                   border_width=border_width, gradient_strength=style["gradient_strength"])
        self._draw_column_headings(surface)
        surface.blit(self.comparison_surface, self.comparison_rect)
        surface.blit(self.strip_surface, self.strip_rect)
        self.draw_list_scrollbar(surface, self.list_rect.right - SCROLLBAR_WIDTH, self.list_rect.top,
                                 self.list_rect.height, SCROLLBAR_WIDTH)

    def _summary_text(self):
        mine = self._member(self.map_screen.session.player_country)
        total = sum(row["power"]["total"] for row in self.members)
        return (f"{count_label(len(self.members), 'member')}  |  Total strength {total:,.1f}  |  "
                f"Yours {_strength_text(mine['power'])} ({mine['share']:.0%}, #{self.members.index(mine) + 1})")

    def _draw_column_headings(self, surface):
        font = fonts.get("small")
        left, y = self.list_rect.left, self.list_rect.top - HEADER_ROW_HEIGHT
        row_right = self.list_rect.width - SCROLLBAR_WIDTH - SCROLLBAR_GAP - ROW_RATIO_GAP
        surface.blit(font.render("Members", True, c.UI_TEXT_DIM), (left + ROW_NAME_X, y))
        for text, right in (("Strength", ROW_STRENGTH_RIGHT), ("Share", ROW_SHARE_RIGHT), ("You/Them", row_right)):
            rendered = font.render(text, True, c.UI_TEXT_DIM)
            surface.blit(rendered, rendered.get_rect(topright=(left + right, y)))


class Faction_Territories_Screen(Screen):
    back_state = "FACTION"

    def __init__(self):
        super().__init__()
        self.map_screen = None

    def on_enter(self, app, previous):
        self.start_view(app.states["MAP"])

    def start_view(self, map_ref):
        self.map_screen = map_ref
        self.map_screen.rebuild_on_demand_layer("faction_territories")
        self.refresh_ui()

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen)]

    def draw_background(self, surface):
        # Same live flat/checkerboard ocean background as the main map
        # (see Map_Screen.draw_background) instead of the generic always-on
        # checkerboard every other bg_image_path-less screen gets.
        if self.map_screen:
            self.map_screen.draw_background(surface)
        else:
            super().draw_background(surface)

    def additional_draw(self, surface):
        if not self.map_screen: return

        prev_layer = self.map_screen.base_layer
        prev_active = self.map_screen.active_map
        
        self.map_screen.base_layer = "FACTION_TERRITORIES"
        self.map_screen.active_map = self.map_screen.faction_territories_map
        
        self.map_screen.draw_clean_map_background(surface)
        
        self.map_screen.base_layer = prev_layer
        self.map_screen.active_map = prev_active
        
        ui_bars.draw_centered_title(surface, "Faction Territories (Pre-War Borders)", c.TOP_BAR_UI_CENTER_Y)

    def update(self):
        super().update()
        if self.map_screen:
            self.map_screen.camera.update(self.map_screen, c.SCREEN_HEIGHT)

    def handle_events(self, events):
        for event in events:
            super().handle_events([event])
            self.additional_events(event)

    def additional_events(self, event):
        if not self.map_screen: return
        
        if event.type in (pygame.MOUSEWHEEL, pygame.MOUSEMOTION, pygame.KEYDOWN):
            position = getattr(event, "pos", None)
            if position is None:
                position = pygame.mouse.get_pos()
            on_ui = map_input.map_ui_bar_at_position(self.map_screen, position)
            self.map_screen.camera.handle_input(event, self.map_screen, on_ui)

