import pygame
from ui.navigation.screen import Screen
import data.constants as c
from map_logic.actions.player_actions import rename_player_faction
from ui.bars import ui_bars
from ui.widgets.flag_icons import draw_flag_centered
from ui.widgets.ui_elements import Button, make_back_button, make_info_button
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
# The roster deliberately ends above the action buttons.  Its content can grow
# freely; this fixed viewport, rather than a growing sequence of row positions,
# is what keeps a large faction usable at every screen height.
ROSTER_LEFT_OFFSET = 300
ROSTER_WIDTH = 600
ROSTER_TOP_Y = 160
ROSTER_BOTTOM_BUTTON_GAP = 245
ROSTER_ROW_HEIGHT = 30
ROSTER_SECTION_GAP = 16
ROSTER_SCROLLBAR_WIDTH = 12
ROSTER_SCROLLBAR_INSET = 15    # from the roster's right edge to the scrollbar's left edge
KICK_BUTTON_SIZE = (100, 26)
KICK_BUTTON_GAP = 10           # on both sides of the button
CLAIM_BUTTON_SIZE = "faction_claim"   # centered on the screen, in the Rename Faction slot
CLAIM_BUTTON_BOTTOM_GAP = 220
CLAIM_HELP_GAP = 20            # between Claim Leadership and its help button
STRENGTH_SUBTOTAL_COLOR = c.COLOR_GOLD_HIGHLIGHT
STRENGTH_TOTAL_COLOR = c.UI_COLORS["orange"][1]

class Faction_Screen(Screen):
    back_state = "MAP"

    def __init__(self):
        super().__init__()
        self.bg_color = (30, 35, 40)
        self.map_screen = None
        self.scroll.value = 0
        self.scroll.limit = 0
        self.scroll.content_rect = None

    def on_enter(self, app, previous):
        self.start_faction(app.states["MAP"])

    def start_faction(self, map_ref):
        self.map_screen = map_ref
        self.scroll.value = 0
        self.refresh_ui()

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen)]

        if not self.map_screen: return

        player_country = self.map_screen.session.player_country
        nation_data = self.map_screen.world.nation_data
        my_faction = queries.get_country_faction(player_country, nation_data)

        if not my_faction:
            return

        members, _standings, members_top = self._layout_roster(nation_data, my_faction)
        is_leader = queries.is_faction_leader(player_country, nation_data)

        # Determine if there are pending actions
        pending_action, _ = queries.get_diplomatic_status(player_country, player_country, nation_data)

        # 1. Leave Faction Button
        leave_text = "Undo Leave" if pending_action == "LEAVE_FACTION" else "Leave Faction"
        leave_color = "red" if pending_action == "LEAVE_FACTION" else "orange"
        btn_leave = Button(c.SCREEN_WIDTH // 2 - 250, c.SCREEN_HEIGHT - 100, "medium", leave_color, leave_text, self.leave_faction)
        
        is_puppet = bool(nation_data.get(player_country, {}).get("master", ""))
        
        if is_leader:
            btn_leave.disabled = True
            btn_leave.text = "Leaders Cannot Leave"
        elif is_puppet:
            btn_leave.apply_state(enabled=False, text="Puppets Cannot Leave")
            
        self.elements.append(btn_leave)

        # 2. Disband Faction Button
        disband_text = "Undo Disband" if pending_action == "DISBAND_FACTION" else "Disband Faction"
        disband_color = "orange" if pending_action == "DISBAND_FACTION" else "red"
        btn_disband = Button(c.SCREEN_WIDTH // 2 + 50, c.SCREEN_HEIGHT - 100, "medium", disband_color, disband_text, self.disband_faction)
        btn_disband.disabled = not is_leader
        self.elements.append(btn_disband)

        # 3. Faction Territories Button
        btn_territories = Button(c.SCREEN_WIDTH // 2 - 100, c.SCREEN_HEIGHT - 160, "medium", "blue", "Faction Territories", self.view_territories)
        self.elements.append(btn_territories)
        
        # 4. Rename Faction Button
        if is_leader:
            btn_rename = Button(c.SCREEN_WIDTH // 2 - c.SIZES["medium"][0] // 2, c.SCREEN_HEIGHT - CLAIM_BUTTON_BOTTOM_GAP, "medium", "blue", "Rename Faction", self.start_rename)
            self.elements.append(btn_rename)
            self._add_kick_buttons(members, members_top)

        # 5. Claim Leadership Button
        #
        # Shown to every member rather than only to one already qualified, so a
        # player can find out that the chair is takeable at all -- and read how
        # far off they are. A disabled button carrying its own reason is the
        # idiom the two above already use.
        if not is_leader:
            self.elements.append(self._claim_button(pending_action))
            claim_w, claim_h = c.SIZES[CLAIM_BUTTON_SIZE]
            btn_help = make_info_button(
                c.SCREEN_WIDTH // 2 - claim_w // 2 + claim_w + CLAIM_HELP_GAP,
                c.SCREEN_HEIGHT - CLAIM_BUTTON_BOTTOM_GAP, self.show_strength_help,
                y_offset=(claim_h - c.SIZES["scenario_setting_info"][1]) // 2)
            btn_help.disabled = not queries.get_faction_leader(my_faction, nation_data)
            self.elements.append(btn_help)

    def _kick_button_x(self):
        return (self.scroll.content_rect.right - ROSTER_SCROLLBAR_INSET
                - KICK_BUTTON_GAP - KICK_BUTTON_SIZE[0])

    def _add_kick_buttons(self, members, top):
        """Give the leader a Kick button on every other member's row."""
        player = self.map_screen.session.player_country
        nation_data = self.map_screen.world.nation_data
        pane = self.scroll.content_rect
        guard = self.content_hover_guard()
        for index, member in enumerate(members):
            y = top + index * ROSTER_ROW_HEIGHT
            if member == player or y + ROSTER_ROW_HEIGHT <= pane.top or y >= pane.bottom:
                continue
            pending_action, _ = queries.get_diplomatic_status(player, member, nation_data)
            queued = pending_action == "KICK_FACTION_MEMBER"
            button = Button(self._kick_button_x(), y + (ROSTER_ROW_HEIGHT - KICK_BUTTON_SIZE[1]) // 2,
                            KICK_BUTTON_SIZE, "red", "Undo Kick" if queued else "Kick",
                            lambda nation=member: self.kick_member(nation), font_preset="button_small")
            allowed = queued or availability(self.map_screen, player, member, "KICK_FACTION_MEMBER").allowed
            button.apply_state(enabled=allowed, color="red")
            button.is_scrollable = True
            button.click_guard = guard
            self.elements.append(button)

    def show_strength_help(self):
        """Both strength sums and the bar that the leadership claim compares."""
        player = self.map_screen.session.player_country
        comparison = faction_leadership.strength_comparison(self.map_screen, player)
        if comparison is None:
            return
        nation_data = self.map_screen.world.nation_data
        mine, theirs = comparison["mine"], comparison["theirs"]
        ratio = mine["total"] / theirs["total"] if theirs["total"] > 0 else 0
        headings = (f"{queries.get_country_display_name(player, nation_data)} (You)",
                    f"{queries.get_country_display_name(comparison['leader'], nation_data)} (Leader)")
        footer = [f"Needed to claim: {theirs['total']:,.1f} x {comparison['margin']:g} = {comparison['bar']:,.1f}",
                  f"You have {ratio:.2f}x the leader's strength",
                  f"Turns at or above the bar: {comparison['turns_held']} of {comparison['turns_needed']}"]
        dialogs.show_comparison_table("Leadership Strength", headings,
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
        btn = Button(c.SCREEN_WIDTH // 2 - c.SIZES[CLAIM_BUTTON_SIZE][0] // 2,
                     c.SCREEN_HEIGHT - CLAIM_BUTTON_BOTTOM_GAP, CLAIM_BUTTON_SIZE,
                     "red" if queued else "orange", text, self.claim_leadership)

        if queued:
            return btn

        state = faction_leadership.standing(self.map_screen, player)
        if state is None:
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
        held, needed, ahead = state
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

        player_country = self.map_screen.session.player_country
        nation_data = self.map_screen.world.nation_data
        my_faction = queries.get_country_faction(player_country, nation_data)

        font_heading = fonts.get("heading1")
        font_normal = fonts.get("normal")

        if not my_faction:
            ui_bars.draw_centered_title(surface, "No Faction", 100, font_preset="title", color=c.UI_TEXT_MUTED)
            return

        ui_bars.draw_centered_title(surface, f"Faction: {my_faction}", 40, font_preset="title")

        leader = queries.get_faction_leader(my_faction, nation_data)

        leader_name = queries.get_country_display_name(leader, nation_data)
        leader_txt = font_heading.render(f"Leader: {leader_name}", True, c.COLOR_GOLD_HIGHLIGHT)
        surface.blit(leader_txt, (c.SCREEN_WIDTH // 2 - leader_txt.get_width() // 2, 120))

        self._draw_roster(surface, nation_data, my_faction, font_heading, font_normal)

    def _layout_roster(self, nation_data, faction):
        """Set the roster's pane and scroll limit. Return its members, challenges and first member row."""
        # Alphabetize what the player reads, not the internal nation IDs.  The
        # latter can differ after a rename or imported save and should never
        # determine the visible roster order.
        members = sorted(
            queries.get_faction_members(faction, nation_data),
            key=lambda nation: (queries.get_country_display_name(nation, nation_data).casefold(),
                                nation),
        )
        standings = faction_leadership.contenders(nation_data, faction)
        left = c.SCREEN_WIDTH // 2 - ROSTER_LEFT_OFFSET
        bottom = c.SCREEN_HEIGHT - ROSTER_BOTTOM_BUTTON_GAP
        self.scroll.content_rect = pygame.Rect(left, ROSTER_TOP_Y,
                                                ROSTER_WIDTH, bottom - ROSTER_TOP_Y)

        challenge_height = 0
        if standings:
            challenge_height = ROSTER_ROW_HEIGHT * (len(standings) + 1) + ROSTER_SECTION_GAP
        content_height = challenge_height + ROSTER_ROW_HEIGHT * (len(members) + 1)
        self.scroll.limit = min(0, self.scroll.content_rect.height - content_height)
        self.scroll.value = max(self.scroll.limit, min(0, self.scroll.value))
        members_top = self.scroll.content_rect.top + self.scroll.value + challenge_height + ROSTER_ROW_HEIGHT
        return members, standings, members_top

    def _draw_roster(self, surface, nation_data, faction, font_heading, font_normal):
        """Draw a clipped, scrollable faction roster and active challenges."""
        members, standings, _members_top = self._layout_roster(nation_data, faction)
        player = self.map_screen.session.player_country
        is_leader = queries.is_faction_leader(player, nation_data)
        left = self.scroll.content_rect.left
        y = self.scroll.content_rect.top + self.scroll.value
        with ui_bars.clip_scroll_region(surface, self.scroll.content_rect):
            if standings:
                heading = font_normal.render("Building a claim on the leadership:", True,
                                             c.MSG_NOTIFICATION_COLOR)
                surface.blit(heading, (left, y))
                y += ROSTER_ROW_HEIGHT
                for nation, held, needed in standings:
                    name = queries.get_country_display_name(nation, nation_data)
                    if held >= needed:
                        when = "can claim it now"
                    else:
                        remaining = needed - held
                        when = f"{count_label(remaining, 'more turn')} of holding it"
                    text_x = draw_flag_centered(surface, nation, nation_data, left + 4,
                                                 y, ROSTER_ROW_HEIGHT)
                    line = font_normal.render(f"{name} -- {when}", True, c.UI_TEXT_LIGHT)
                    surface.blit(line, (text_x, y))
                    y += ROSTER_ROW_HEIGHT
                y += ROSTER_SECTION_GAP

            surface.blit(font_heading.render("Members:", True, c.UI_TEXT_LIGHT), (left, y))
            y += ROSTER_ROW_HEIGHT
            for member in members:
                text_x = draw_flag_centered(surface, member, nation_data, left + 4,
                                             y, ROSTER_ROW_HEIGHT)
                name = self._member_label(member, nation_data)
                if is_leader and member != player:
                    name = fit_text(name, font_normal, self._kick_button_x() - KICK_BUTTON_GAP - text_x)
                txt = font_normal.render(name, True, c.COLOR_WHITE)
                surface.blit(txt, (text_x, y))
                y += ROSTER_ROW_HEIGHT

        if self.scroll.limit < 0:
            self.draw_list_scrollbar(surface, self.scroll.content_rect.right - ROSTER_SCROLLBAR_INSET,
                                     self.scroll.content_rect.top,
                                     self.scroll.content_rect.height, width=ROSTER_SCROLLBAR_WIDTH)

    def _member_label(self, member, nation_data):
        """Return a player-facing roster label for a faction member."""
        name = queries.get_country_display_name(member, nation_data)
        if queries.is_government_in_exile(member, self.map_screen.world.map_data,
                                          nation_data):
            return f"{name} (Government in Exile)"
        return name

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

