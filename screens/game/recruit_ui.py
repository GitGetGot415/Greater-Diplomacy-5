import pygame
import data.constants as c
from data import queries
from data.number_utils import count_label
from map_logic.actions import production_actions
from ui import dialogs
from ui.rendering import symbol_loader
from ui.rendering.font_manager import fonts
from ui.bars import ui_bars
from ui.widgets import text_utils
from ui.widgets import ui_elements
from ui.background_styles import PRODUCTION_QUEUE_STYLES

# ==========================================
# LAYOUT
# ==========================================

# --- Read-only queue box drawn on the map, under the Production button ---
MAP_QUEUE_OVERLAY_WIDTH = 400
MAP_QUEUE_OVERLAY_X = 400
MAP_QUEUE_OVERLAY_Y = 80
MAP_QUEUE_MIN_HEIGHT = 80
MAP_QUEUE_MAX_HEIGHT = 400

# --- Interactive queue panel on the Production screen ---
PANEL_WIDTH = 460
PANEL_MARGIN_X = 20
PANEL_TOP = 100
PANEL_BOTTOM_MARGIN = 200
PANEL_COLUMN_SPLIT = 230

# --- Shared row metrics for both panels ---
ROW_STEP_Y = 35
ROW_NAME_MAX_CHARS = 13
CANCEL_BOX_SIZE = 25
CANCEL_BOX_OFFSET_X = 185
RUSH_BOX_GAP = 5
RUSH_BOX_OFFSET_X = CANCEL_BOX_OFFSET_X - RUSH_BOX_GAP - CANCEL_BOX_SIZE
RUSH_ICON_SIZE = (19, 19)
ROW_MIN_FONT_SIZE = 14
ROW_TEXT_GAP = 5

PANEL_BORDER_COLOR = c.HUD_PANEL_BORDER
QUEUE_TEXT_COLOR = (255, 200, 50)
MUTED_TEXT_COLOR = c.UI_TEXT_MUTED
CANCEL_BOX_COLOR = (150, 0, 0)
RUSH_BOX_COLOR = (45, 65, 110)
RUSH_BOX_ACTIVE_COLOR = (40, 130, 60)

# Long-winded item names shortened so they fit a queue column.
NAME_ABBREVIATIONS = {"Chadian ": "", "Synthetic ": "Syn. "}


def get_queue_entry_text(item):
    """Renders one queue row as "<short name> (Nt)".

    Both queue panels (the interactive one on the Production screen and the
    read-only one on the map) show the exact same string, so the abbreviating,
    truncating and turn lookup all happen here once.
    """
    raw_name = item.get("unit_type", item.get("item_name", "Unknown Order"))
    for old, new in NAME_ABBREVIATIONS.items():
        raw_name = raw_name.replace(old, new)

    if "unit_type" in item:
        raw_name = queries.get_condensed_unit_name(raw_name)
    else:
        raw_name = queries.get_condensed_building_name(raw_name)

    raw_name = text_utils.truncate_chars(raw_name, ROW_NAME_MAX_CHARS)

    turns = item["turns_remaining"]
    return f"{raw_name} ({turns}t)"


def fitted_row_font(text, max_width):
    """Return the largest row font that keeps the text clear of the buttons."""
    for size in range(fonts.presets["button"]["size"], ROW_MIN_FONT_SIZE - 1, -1):
        font = fonts.get_size(size)
        if font.size(text)[0] <= max_width:
            break
    return font


def draw_cancel_box(surface, font, x, y):
    """Draws the red "X" cancel square and returns its rect for hit-testing."""
    rect = pygame.Rect(x, y, CANCEL_BOX_SIZE, CANCEL_BOX_SIZE)
    ui_elements.draw_pixel_button(surface, rect, CANCEL_BOX_COLOR)
    label = font.render("X", True, c.COLOR_WHITE)
    surface.blit(label, label.get_rect(center=rect.center))
    return rect


def draw_rush_box(surface, order, x, y, *, enabled):
    """Draws the clock square that rushes one unit and returns its rect for hit-testing."""
    rect = pygame.Rect(x, y, CANCEL_BOX_SIZE, CANCEL_BOX_SIZE)
    rushed = production_actions.is_rushed(order)
    ui_elements.draw_pixel_button(surface, rect, RUSH_BOX_ACTIVE_COLOR if rushed else RUSH_BOX_COLOR,
                                  selected=rushed, disabled=not enabled)
    icon = symbol_loader.get_symbol("Clock", 1, style="classic", fit_size=RUSH_ICON_SIZE, grayscale=not enabled)
    if icon is not None:
        surface.blit(icon, icon.get_rect(center=rect.center))
    return rect


def toggle_rush(map_screen, province, index, on_toggled):
    """Rush a queued unit, or return it to normal training."""
    if not queries.require_realtime_turn_open(map_screen, "production"):
        return
    try:
        order = production_actions.toggle_rush(map_screen, province.get("owner"), province, index)
    except ValueError as error:
        map_screen.show_feedback(str(error))
        return
    map_screen.invalidate_map_presentation_cache()
    health = queries.get_rushed_health_fraction(order)
    map_screen.show_feedback(f"Training rushed. The unit will spawn at {health:.0%} HP."
                             if production_actions.is_rushed(order) else "Training returned to normal.")
    on_toggled()


def cancel_order(map_screen, province, queue, item, on_cancelled):
    """Cancel and refund a queued order, asking first when it would lose progress."""
    owner = province.get("owner")
    if not queries.require_realtime_turn_open(map_screen, "production"):
        return
    if not production_actions.production_permission(map_screen, owner, province):
        return

    def cancel():
        # A real-time turn can close while the warning is open.
        if not queries.require_realtime_turn_open(map_screen, "production"):
            return
        index = next((i for i, queued in enumerate(province.get(queue, ())) if queued is item), None)
        try:
            production_actions.cancel_production(map_screen, owner, province, queue, index)
        except ValueError as error:
            map_screen.show_feedback(str(error))
            return
        map_screen.invalidate_map_presentation_cache()
        map_screen.show_feedback("Order cancelled and refunded.")
        on_cancelled()

    lost_turns = production_actions.lost_progress_turns(map_screen, owner, province, queue, item)
    if not lost_turns:
        cancel()
        return
    name = queries.get_unit_display_name(item["unit_type"], context=map_screen) if queue == "unit_queue" else item["item_name"]
    dialogs.ask_yes_no(
        "Cancel Production",
        f"{name} already has {count_label(lost_turns, 'turn')} of progress. "
        "You will get back what you paid, but the progress will be lost.",
        lambda confirmed: cancel() if confirmed else None,
        yes_label="Cancel Order", no_label="Keep Order", destructive=True)


def draw_recruitment_overlay(surface, target_province, can_edit):
    """Draws the separated queues and returns the cancel buttons and the enabled rush buttons."""
    cancel_buttons, rush_buttons = [], []

    panel_rect = pygame.Rect(c.SCREEN_WIDTH - PANEL_WIDTH - PANEL_MARGIN_X, PANEL_TOP,
                             PANEL_WIDTH, c.SCREEN_HEIGHT - PANEL_BOTTOM_MARGIN)
    style = PRODUCTION_QUEUE_STYLES["production"]
    ui_elements.draw_pixel_panel(surface, panel_rect, style["color"], PANEL_BORDER_COLOR,
                                 gradient_strength=style["gradient_strength"])
    split_x = panel_rect.x + PANEL_COLUMN_SPLIT
    pygame.draw.line(surface, PANEL_BORDER_COLOR, (split_x, panel_rect.y), (split_x, panel_rect.bottom), 2)

    font = fonts.get("heading1")
    small_font = fonts.get("button")

    surface.blit(font.render("Buildings", True, c.COLOR_WHITE), (panel_rect.x + 20, panel_rect.y + 20))
    surface.blit(font.render("Units", True, c.COLOR_WHITE), (panel_rect.x + 250, panel_rect.y + 20))

    def render_half(queue_list, q_type, start_x):
        for i, item in enumerate(queue_list):
            y_pos = panel_rect.y + 70 + (i * ROW_STEP_Y)
            text = get_queue_entry_text(item)
            row_font = fitted_row_font(text, RUSH_BOX_OFFSET_X - ROW_TEXT_GAP) if q_type == "unit" else small_font
            label = row_font.render(text, True, QUEUE_TEXT_COLOR)
            surface.blit(label, (start_x, y_pos + (small_font.get_height() - label.get_height()) // 2))
            if q_type == "unit":
                enabled = can_edit and production_actions.can_toggle_rush(item)
                rush_box = draw_rush_box(surface, item, start_x + RUSH_BOX_OFFSET_X, y_pos, enabled=enabled)
                if enabled:
                    rush_buttons.append((rush_box, i))
            cancel_buttons.append((draw_cancel_box(surface, small_font, start_x + CANCEL_BOX_OFFSET_X, y_pos), i, q_type))

    render_half(target_province.get("building_queue", []), "building", panel_rect.x + 10)
    render_half(target_province.get("unit_queue", []), "unit", panel_rect.x + 240)

    return cancel_buttons, rush_buttons


def draw_map_queue_overlay(surface, target_province, map_screen=None):
    """Draws a read-only split queue under the construction button on the map screen."""
    b_queue = target_province.get("building_queue", [])
    u_queue = target_province.get("unit_queue", [])

    # --- FOG OF WAR VISIBILITY CHECK ---
    is_visible = queries.is_province_visible(map_screen, target_province["id"])

    # Fixed height while fogged (just the hidden text); otherwise sized to the
    # longer of the two queues, clamped so it never collapses or runs off-screen.
    if is_visible:
        rows = max(len(b_queue), len(u_queue))
        panel_height = max(MAP_QUEUE_MIN_HEIGHT, min(MAP_QUEUE_MAX_HEIGHT, rows * ROW_STEP_Y + 40))
    else:
        panel_height = MAP_QUEUE_MIN_HEIGHT

    panel_rect = pygame.Rect(MAP_QUEUE_OVERLAY_X, MAP_QUEUE_OVERLAY_Y, MAP_QUEUE_OVERLAY_WIDTH, panel_height)

    style = PRODUCTION_QUEUE_STYLES["map"]
    ui_elements.draw_pixel_panel(surface, panel_rect, style["color"], PANEL_BORDER_COLOR,
                                 gradient_strength=style["gradient_strength"])
    pygame.draw.line(surface, PANEL_BORDER_COLOR, (panel_rect.centerx, panel_rect.y), (panel_rect.centerx, panel_rect.bottom), 2)

    font = fonts.get("normal")
    small_font = fonts.get("tiny")

    columns = ((b_queue, panel_rect.x + 10), (u_queue, panel_rect.centerx + 10))

    surface.blit(font.render("Buildings", True, c.COLOR_WHITE), (columns[0][1], panel_rect.y + 10))
    surface.blit(font.render("Units", True, c.COLOR_WHITE), (columns[1][1], panel_rect.y + 10))

    # If the province is hidden by fog, draw the hidden text under both columns and stop
    if not is_visible:
        if map_screen is not None:
            map_screen.scroll_state("queue").content_rect = None
        hidden_txt = font.render("(Hidden by Fog of War)", True, MUTED_TEXT_COLOR)
        for _queue, start_x in columns:
            surface.blit(hidden_txt, (start_x, panel_rect.y + 40))
        return

    # --- SCROLLABLE BODY ---
    # A queue can hold more entries than the (height-capped) panel can show at
    # once, so the body is clipped and scrolled with the mouse wheel instead
    # of truncating with a "+N more..." line.
    body_rect = pygame.Rect(panel_rect.x, panel_rect.y + 35, panel_rect.width, panel_rect.bottom - (panel_rect.y + 35))
    body_top = body_rect.y

    scroll_offset = 0
    if map_screen is not None:
        map_screen.scroll_state("queue").content_rect = body_rect
        scroll_max = map_screen.queue_scroll_max
        scroll_offset = max(0, min(map_screen.scroll_state("queue").value, scroll_max))

    content_bottom = body_top
    with ui_bars.clip_scroll_region(surface, body_rect):
        for queue_list, start_x in columns:
            if not queue_list:
                surface.blit(font.render("(Queue Empty)", True, MUTED_TEXT_COLOR), (start_x, body_top - scroll_offset))
                continue

            for i, item in enumerate(queue_list):
                y_pos = body_top - scroll_offset + (i * ROW_STEP_Y)
                surface.blit(small_font.render(get_queue_entry_text(item), True, QUEUE_TEXT_COLOR), (start_x, y_pos))

            content_bottom = max(content_bottom, body_top + len(queue_list) * ROW_STEP_Y)

    if map_screen is not None:
        content_height = content_bottom - body_top
        map_screen.queue_scroll_max = max(0, content_height - body_rect.height)
        map_screen.scroll_state("queue").value = min(scroll_offset, map_screen.queue_scroll_max)
