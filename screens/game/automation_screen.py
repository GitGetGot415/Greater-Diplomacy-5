import pygame
import data.constants as c
from data import queries
from ui.widgets.ui_elements import Button, make_back_button
from ui.rendering.font_manager import fonts
from ui.navigation.screen import Screen
from ui.background_styles import AUTOMATION_PANEL_STYLES
from ui.bars import ui_bars
from ui import sound_effects
from map_logic.ai.automation_logic import (
    automate_player_construction, clear_player_construction,
    automate_player_movement, clear_player_movement,
    automate_player_research, clear_player_research
)

from ui.dialogs import ask_yes_no


#: Label, automation key, run and clear actions, and the clear confirmation.
#: One list: the drawing pass used to carry its own copy of just the labels,
#: which is how a row could be renamed in one place and not the other.
AUTOMATION_OPTIONS = (
    ("Construction", "construction", automate_player_construction, clear_player_construction, "Cancel construction and recruitment? Paid resources are refunded and progress is lost."),
    ("Troop Movement", "movement", automate_player_movement, clear_player_movement, "Clear troop movement routes? Other orders stay queued."),
    ("Research", "research", automate_player_research, clear_player_research, "Pause all research projects? Project progress is saved."),
)

ROW_SPACING = 150


class Automation_Screen(Screen):
    PANEL_STYLE = AUTOMATION_PANEL_STYLES["main"]
    PANEL_BORDER = c.COLOR_DIM_BORDER
    PANEL_BORDER_WIDTH = 3
    TITLE_PRESET = "title"
    TITLE_Y_OFFSET = 20

    def __init__(self, map_screen):
        super().__init__()
        # Dark red background
        self.bg_color = (60, 20, 20)
        self.map_screen = map_screen
        self.player = map_screen.session.player_country
        self.panel_rect = pygame.Rect(c.SCREEN_WIDTH//2 - 400, 100, 800, c.SCREEN_HEIGHT - 200)

        self.is_valid_player = self.player in self.map_screen.world.nation_data and self.player not in ["Spectator", "None", "Editor"]

        # Initialize automation state if not exists
        if self.is_valid_player:
            p_data = self.map_screen.world.nation_data[self.player]
            if "automation" not in p_data:
                p_data["automation"] = {"construction": False, "movement": False, "research": False}

        self.refresh_ui()

    def refresh_ui(self):
        self.elements = [make_back_button(self.exit_screen, style="map")]

        if not self.is_valid_player:
            return

        y_pos = self.panel_rect.y + 100
        for _name, key, auto_func, clear_func, clear_question in AUTOMATION_OPTIONS:
            is_checked = self.map_screen.world.nation_data[self.player]["automation"].get(key, False)
            chk_col = "green" if is_checked else "grey"
            btn_chk = Button(self.panel_rect.x + 50, y_pos, "automation_option", chk_col, "Automate Next Turn", lambda k=key: self.toggle_automation(k), font_preset="normal")

            btn_clr = Button(self.panel_rect.x + 300, y_pos, "automation_option", "orange", "Clear", lambda f=clear_func, q=clear_question: self.confirm_then(f, q), font_preset="normal")

            btn_run = Button(self.panel_rect.x + 550, y_pos, "automation_option", "blue", "Automate This Turn", lambda f=auto_func: self.confirm_then(f, "Automate this turn? May overwrite your current queue/moves."), font_preset="normal")

            self.elements.extend([btn_chk, btn_clr, btn_run])
            y_pos += ROW_SPACING

    def toggle_automation(self, key):
        if self.can_edit_realtime():
            val = self.map_screen.world.nation_data[self.player]["automation"].get(key, False)
            self.map_screen.world.nation_data[self.player]["automation"][key] = not val
            if self.map_screen.session.is_realtime:
                # The map's regular draft sync runs every frame, but clearing
                # its fingerprint here makes this visible preference update
                # send on the very next frame even if the screen was opened
                # between normal map updates.
                self.map_screen._realtime_draft_fingerprint = None
                state = "enabled" if not val else "disabled"
                self.map_screen.show_feedback(
                    f"{key.replace('_', ' ').title()} automation {state}; it runs when this timed turn processes.")
            self.refresh_ui()

    def confirm_then(self, action, question):
        """Asks before running a destructive automation action.

        Was a hand-rolled dimming overlay, box and Cancel/Confirm pair kept in
        `confirm_action`/`confirm_text` on the screen; ask_yes_no is the same
        prompt with Enter/Esc handling and the standard chrome.
        """

        def answered(confirmed):
            if confirmed and self.can_edit_realtime():
                changed = action(self.map_screen)
                if action in (clear_player_construction, automate_player_construction, automate_player_movement):
                    # Rebuild cached training markers after construction queue changes, and stored
                    # arrows after new orders. Automated movement can also load cargo, which changes supply.
                    self.map_screen.invalidate_map_presentation_cache()
                elif action is clear_player_movement and changed:
                    # Remove the stored arrows and mission badges of the stopped units.
                    self.map_screen.invalidate_map_presentation_cache(orders_only=True)
                # Without a popup, the Clear button already played its sound.
                if action is clear_player_movement and changed and not c.DISABLE_POPUP_CONFIRMATIONS:
                    sound_effects.play_ui_sound("cancel_orders")
            self.refresh_ui()

        ask_yes_no("Automation", question, answered)

    def can_edit_realtime(self):
        return bool(self.is_valid_player) and queries.realtime_turn_open(self.map_screen)

    def additional_draw(self, surface):
        ui_bars.draw_screen_panel(surface, self, "Automation Settings")

        if not self.is_valid_player:
            msg_font = fonts.get("normal")
            msg_surf = msg_font.render("Automation is not available in Spectator Mode.", True, (255, 150, 150))
            surface.blit(msg_surf, (self.panel_rect.centerx - msg_surf.get_width()//2, self.panel_rect.centery))
            return

        normal_font = fonts.get("normal")
        y_pos = self.panel_rect.y + 70
        for name, _key, _auto, _clear, _question in AUTOMATION_OPTIONS:
            lbl_surf = normal_font.render(name, True, c.UI_TEXT_LIGHT)
            surface.blit(lbl_surf, (self.panel_rect.centerx - lbl_surf.get_width()//2, y_pos))
            y_pos += ROW_SPACING
