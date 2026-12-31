import pygame
import data.constants as c
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
from ui.widgets import ui_elements
from data import queries
from ui.dialogs import pickers
from map_logic.diplomacy import diplomacy_messages
from map_logic.diplomacy.action_definitions import BILATERAL_ACTIONS

# ==========================================
# LAYOUT
# ==========================================

POPUP_WIDTH = 450
POPUP_HEIGHT = 130
POPUP_MAX_LINES = 4
POPUP_START_X = (c.SCREEN_WIDTH // 2) - (POPUP_WIDTH // 2)
POPUP_START_Y = 100
POPUP_OFFSET_STEP = 30

# Close ("X") box, anchored to the popup's top-right corner.
POPUP_CLOSE_SIZE = 25
POPUP_CLOSE_INSET_X = 30
POPUP_CLOSE_INSET_Y = 5

class DiplomaticPopup:
    def __init__(self, sender, text, index, message=None, *, read_key="read"):
        self.width = POPUP_WIDTH
        self.height = POPUP_HEIGHT
        #: The inbox entry this came from, so the popup can tell when it has
        #: been dealt with. Kept by identity rather than copied: marking the
        #: message read is what the Messages screen already does, and this reads
        #: the same object.
        self.message = message
        self.read_key = read_key
        
        # Start positions
        start_x = POPUP_START_X
        start_y = POPUP_START_Y
        
        # Cascade offset (cap it so it doesn't push completely off screen)
        offset_step = POPUP_OFFSET_STEP
        max_offset = min(start_x, c.SCREEN_HEIGHT - start_y - self.height)
        total_offset = min(offset_step * index, max_offset)
        
        self.rect = pygame.Rect(start_x + total_offset, start_y + total_offset, self.width, self.height)
        self.x_rect = pygame.Rect(self.rect.right - POPUP_CLOSE_INSET_X, self.rect.y + POPUP_CLOSE_INSET_Y,
                                  POPUP_CLOSE_SIZE, POPUP_CLOSE_SIZE)

        self.sender = sender
        self.text = text
        self.is_dragging = False
        self.drag_offset_x = 0
        self.drag_offset_y = 0

        self.font_title = fonts.get("heading2")
        self.font_body = fonts.get("small")
        self._image = None
        self._image_state = None

    def handle_event(self, event):
        """Returns action string if a state change is needed, otherwise handles internal dragging."""
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            if self.x_rect.collidepoint(event.pos):
                return "CLOSE"
            elif self.rect.collidepoint(event.pos):
                self.is_dragging = True
                self.drag_offset_x = self.rect.x - event.pos[0]
                self.drag_offset_y = self.rect.y - event.pos[1]
                return "DRAG"
                
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            self.is_dragging = False
            
        elif event.type == pygame.MOUSEMOTION:
            if self.is_dragging:
                self.rect.x = event.pos[0] + self.drag_offset_x
                self.rect.y = event.pos[1] + self.drag_offset_y
                self.x_rect.x = self.rect.right - POPUP_CLOSE_INSET_X
                self.x_rect.y = self.rect.y + POPUP_CLOSE_INSET_Y
                return "DRAG"
        return None

    def draw(self, surface):
        """Draw the kept pixels of this popup. Only the state of its close button changes them."""
        hovered = self.x_rect.collidepoint(pygame.mouse.get_pos())
        state = hovered, hovered and pygame.mouse.get_pressed()[0]
        if state != self._image_state:
            self._image = self._render(*state)
            self._image_state = state
        surface.blit(self._image, self.rect)

    def _render(self, close_hovered, close_pressed):
        """Return an opaque picture of the popup."""
        # Explicit RGB storage: on macOS the display's own format includes pixel alpha.
        image = pygame.Surface(self.rect.size, depth=32)

        # Draw background
        ui_elements.draw_pixel_panel(image, image.get_rect(), (40, 40, 50), (200, 150, 50))

        # Draw close button
        close_rect = self.x_rect.move(-self.rect.x, -self.rect.y)
        ui_elements.draw_pixel_button(image, close_rect, (150, 0, 0), hovered=close_hovered, pressed=close_pressed)
        x_surf = self.font_body.render("X", True, c.COLOR_WHITE)
        image.blit(x_surf, (close_rect.x + 8, close_rect.y + 3))

        # Draw Title
        title_surf = self.font_title.render(f"Diplomatic Alert: {self.sender}", True, c.COLOR_GOLD_HIGHLIGHT)
        image.blit(title_surf, (10, 10))

        # Capped at 4 lines so a long message can't spill out of the popup.
        lines = text_utils.wrap_text(self.text, self.font_body, self.width - 20,
                                     max_lines=POPUP_MAX_LINES)

        y_off = 45
        for line in lines:
            line_surf = self.font_body.render(line, True, c.UI_TEXT_BRIGHT)
            image.blit(line_surf, (10, y_off))
            y_off += 20
        return image


def _spawn_spectator_release_notices(map_screen):
    """Show release notices in the local spectator view of country mail."""
    nation_data = map_screen.world.nation_data
    for country, data in nation_data.items():
        for msg in data.get("inbox", []):
            if (not diplomacy_messages.is_game_notice(msg)
                    or msg.get("spectator_read") or msg.get("spectator_popup_shown")):
                continue
            name = queries.get_country_display_name(country, nation_data)
            content = msg.get("content", "")
            sender = diplomacy_messages.message_author_name(msg, nation_data)
            popup = DiplomaticPopup(sender, f"To {name}: {content}",
                                    len(map_screen.diplomatic_popups), message=msg, read_key="spectator_read")
            map_screen.diplomatic_popups.append(popup)
            msg["spectator_popup_shown"] = True


def spawn_popups_for_player(map_screen):
    """Show unseen alerts for the current country's inbox or local spectator orders."""
    # Headless turn contexts, such as the real-time server, have no popup list.
    if not hasattr(map_screen, 'diplomatic_popups'):
        map_screen.diplomatic_popups = []

    session = map_screen.session
    if session.player_country == "Spectator":
        if not (session.is_networked or session.is_editor or session.tactical_mode):
            _spawn_spectator_release_notices(map_screen)
        return
    if session.player_country in ("None", "Editor"):
        return

    if session.tactical_mode:
        # Mark the host country's alerts shown so they stay closed after independence.
        map_screen.diplomatic_popups = []
        for msg in map_screen.world.nation_data.get(map_screen.session.player_country, {}).get("inbox", []):
            if msg.get("type") == "DIPLOMACY":
                msg["popup_shown"] = True
        return

    p_data = map_screen.world.nation_data.get(map_screen.session.player_country, {})
    inbox = p_data.get("inbox", [])

    for msg in inbox:
        if msg.get("type") == "DIPLOMACY" and not msg.get("popup_shown", False):
            # Don't show popups for messages the player sent themselves
            if not msg.get("sender", "").startswith("To: "):
                idx = len(map_screen.diplomatic_popups)
                is_system = diplomacy_messages.is_system_notice(msg)
                content = msg.get("content", "")
                sender_id = msg.get("sender", "Unknown")
                sender = diplomacy_messages.message_author_name(msg, map_screen.world.nation_data)

                forwarded = diplomacy_messages.forwarded_attribution(msg, map_screen.world.nation_data)
                if forwarded:
                    content = "\n".join((">> FORWARDED MESSAGE", *forwarded, content))

                # Dynamically append instructions if action requires a bilateral response
                incoming_action, incoming_turns = queries.get_diplomatic_status(
                    sender_id, map_screen.session.player_country, map_screen.world.nation_data)
                if not is_system and incoming_turns > 0 and incoming_action in BILATERAL_ACTIONS:
                    content += "\n(See Messages to accept or decline)"

                popup = DiplomaticPopup(sender, content, idx, message=msg)
                map_screen.diplomatic_popups.append(popup)
            msg["popup_shown"] = True


def is_spent(map_screen, popup):
    """Whether this popup has stopped telling the player anything new.

    Two ways it can: the message has been read, or the request it was announcing
    has been answered. Neither used to close it -- popups were created and then
    never looked at again, so accepting a trade left its alert sitting on screen
    until it was dismissed by hand, next to an offer that no longer existed.

    Closing one by hand is deliberately not the same thing: the X leaves the
    message unread, because dismissing an alert is not reading your mail.
    """
    msg = popup.message
    if msg is None:
        return False
    if msg.get(popup.read_key):
        return True

    sender = msg.get("sender", "")
    if not sender or sender.startswith("To: ") or diplomacy_messages.is_system_notice(msg):
        return False

    # Was this announcing a request, and has that request been dealt with?
    action, turns = queries.get_diplomatic_status(
        sender, map_screen.session.player_country, map_screen.world.nation_data)
    if turns > 0 and action in BILATERAL_ACTIONS:
        answered, _ = diplomacy_messages.get_response_status(
            map_screen.world.nation_data, map_screen.session.player_country, sender)
        return bool(answered)
    return False


def close_spent_popups(map_screen):
    """Drops every popup that has been read or answered. Called each frame."""
    popups = map_screen.diplomatic_popups
    if not popups:
        return
    map_screen.diplomatic_popups = [p for p in popups if not is_spent(map_screen, p)]


def map_message_popups_visible(map_screen):
    """Whether map-level messages may sit above the current map workspace.

    Province details and other in-map menus need their own clear working area.
    Keep message popups alive while those menus are open, but neither draw nor
    let them intercept clicks until the player returns to the open map.
    """
    return not any((
        map_screen.selected_province,
        map_screen.session.selection_mode,
        map_screen.show_player_ready_screen,
        map_screen.session.is_saving,
        map_screen.session.thread_error,
    ))

def handle_events(map_screen, event):
    if (not hasattr(map_screen, 'diplomatic_popups')
            or not map_message_popups_visible(map_screen)):
        return False

    # A popup that has been dealt with must not swallow the click that lands on
    # where it used to be, so it goes before anything is hit-tested.
    close_spent_popups(map_screen)

    # Process from top-most (last in list) to bottom-most
    for i in reversed(range(len(map_screen.diplomatic_popups))):
        popup = map_screen.diplomatic_popups[i]
        res = popup.handle_event(event)
        
        if res == "CLOSE":
            # Hybrid Audio execution for tactile feedback
            pickers.play_click_sound()
            map_screen.diplomatic_popups.pop(i)
            return True
            
        elif res == "DRAG":
            # Bring dragged window to front
            if event.type == pygame.MOUSEBUTTONDOWN:
                p = map_screen.diplomatic_popups.pop(i)
                map_screen.diplomatic_popups.append(p)
            return True
            
    return False

def draw(map_screen, surface):
    if not hasattr(map_screen, 'diplomatic_popups'):
        return
    close_spent_popups(map_screen)
    if not map_message_popups_visible(map_screen):
        return
    for popup in map_screen.diplomatic_popups:
        popup.draw(surface)

def clear_popups(map_screen):
    map_screen.diplomatic_popups = []
