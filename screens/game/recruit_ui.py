from dataclasses import dataclass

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

# --- Interactive queue cards on the Production screen ---
# (province queue, heading, button type), left to right.
QUEUE_COLUMNS = (("building_queue", "Buildings", "building"), ("unit_queue", "Units", "unit"))
QUEUE_PADDING = 10
QUEUE_HEADER_HEIGHT = 44
QUEUE_SCROLLBAR_WIDTH = 8
QUEUE_SCROLLBAR_GAP = 1
ACTIVE_CARD_HEIGHT = 78
ACTIVE_CARD_ART_MARGIN = 6
ACTIVE_NAME_FONT_SIZE = 20
WAITING_CARD_HEIGHT = 40
WAITING_CARD_ART_MARGIN = 4
WAITING_NAME_FONT_SIZE = 18
WAITING_TIME_WIDTH = 48
WAITING_TIME_ICON_SIZE = (14, 14)
CARD_GAP = 4
CARD_TEXT_GAP = 4
CARD_NAME_CENTER_Y = 20
CARD_BUTTON_TOP = 8
CARD_BUTTON_MARGIN = 6
CARD_GRADIENT_STRENGTH = 0.6
PROGRESS_BAR_TOP = 46
PROGRESS_BAR_HEIGHT = 22
PROGRESS_MIN_SEGMENT_WIDTH = 4
ART_PADDING = 3
CANCEL_BOX_SIZE = 25
RUSH_BOX_GAP = 5
RUSH_ICON_SIZE = (19, 19)
ROW_MIN_FONT_SIZE = 14
ROW_TEXT_GAP = 5

# --- Read-only map queue rows ---
ROW_STEP_Y = 35
ROW_NAME_MAX_CHARS = 13

# The picture for coring and core removal, which are not buildings.
ADMINISTRATION_SYMBOL = "Flag"

ACTIVE_CARD_COLOR = (62, 62, 84)
WAITING_CARD_COLOR = (44, 44, 60)
WAITING_CARD_BORDER_COLOR = (90, 90, 115)
ART_BOX_COLOR = (24, 24, 34)
ART_BOX_BORDER_COLOR = (90, 90, 100)
PROGRESS_SEGMENT_COLOR = (25, 25, 40)
PANEL_BORDER_COLOR = c.HUD_PANEL_BORDER
QUEUE_TEXT_COLOR = (255, 200, 50)
MUTED_TEXT_COLOR = c.UI_TEXT_MUTED
CANCEL_BOX_COLOR = (150, 0, 0)
RUSH_BOX_COLOR = (45, 65, 110)
RUSH_BOX_ACTIVE_COLOR = (40, 130, 60)

# Long-winded item names shortened so they fit a queue column.
NAME_ABBREVIATIONS = {"Chadian ": "", "Synthetic ": "Syn. "}


def get_queue_entry_text(item):
    """Renders one row of the read-only map queue as "<short name> (Nt)"."""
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


def fitted_font(text, max_width, size, min_size=ROW_MIN_FONT_SIZE):
    """Return the largest font up to `size` that keeps the text within the width."""
    for candidate in range(size, min_size - 1, -1):
        font = fonts.get_size(candidate)
        if font.size(text)[0] <= max_width:
            break
    return font


def fitted_name(full, short, max_width):
    """Return the full name, or its short form when the full name is too wide at the smallest font."""
    return full if fonts.get_size(ROW_MIN_FONT_SIZE).size(full)[0] <= max_width else short


def draw_item_art(surface, rect, symbol):
    """Draws a unit's or building's picture in a recessed square."""
    ui_elements.draw_pixel_panel(surface, rect, ART_BOX_COLOR, ART_BOX_BORDER_COLOR, recessed=True, gradient_strength=0.0)
    size = rect.width - 2 * ART_PADDING
    icon = symbol_loader.get_symbol(symbol, 1, fit_size=(size, size))
    if icon is not None:
        surface.blit(icon, icon.get_rect(center=rect.center))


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


@dataclass(frozen=True)
class QueueCard:
    """One order's picture. `top` is its offset in the scrolling column."""
    face: pygame.Surface
    top: int


def queue_state(map_screen, province):
    """Everything that the queue cards show. The screen rebuilds the cards when it changes."""
    return (province["id"], map_screen.world.time_manager.total_turns,
            tuple(tuple((order.get("unit_type"), order.get("item_name"), order["turns_remaining"], order.get("normal_turns"))
                        for order in province.get(queue, ())) for queue, _label, _type in QUEUE_COLUMNS))


def build_queue_cards(map_screen, province, panel_width):
    """Render each queue's cards. The first order is in progress, and the others wait for it."""
    paused = queries.is_province_in_active_combat(province, map_screen.world.nation_data)
    width = panel_width // len(QUEUE_COLUMNS) - 2 * QUEUE_PADDING
    cards = {}
    for queue, _label, _type in QUEUE_COLUMNS:
        cards[queue], top, finish_turns = [], 0, 0
        for index, order in enumerate(province.get(queue, ())):
            finish_turns += order["turns_remaining"]
            face = (_active_card(map_screen, province, queue, order, width, paused) if index == 0
                    else _waiting_card(map_screen, queue, order, width, finish_turns))
            cards[queue].append(QueueCard(face, top))
            top += face.get_height() + CARD_GAP
    return cards


def _order_names(map_screen, queue, order):
    """Return the picture name, the full name, and the short name of an order."""
    if queue == "unit_queue":
        name = order["unit_type"]
        return name, queries.get_unit_display_name(name, context=map_screen), queries.get_condensed_unit_name(name)
    name = order["item_name"]
    symbol = ADMINISTRATION_SYMBOL if order.get("order_type") in queries.ADMINISTRATIVE_ACTIONS else name
    return symbol, name, queries.get_condensed_building_name(name)


def _buttons_left(queue, width):
    """Return the left edge of an order's buttons on its card."""
    count = 2 if queue == "unit_queue" else 1
    return width - CARD_BUTTON_MARGIN - count * CANCEL_BOX_SIZE - (count - 1) * RUSH_BOX_GAP


def _card_base(map_screen, queue, order, size, color, border, art_margin):
    """Draw a card's panel and picture. Return the card, the text's left edge, and both names."""
    face = pygame.Surface(size)
    ui_elements.draw_pixel_panel(face, face.get_rect(), color, border, gradient_strength=CARD_GRADIENT_STRENGTH)
    symbol, full, short = _order_names(map_screen, queue, order)
    art_size = size[1] - 2 * art_margin
    draw_item_art(face, pygame.Rect(art_margin, art_margin, art_size, art_size), symbol)
    return face, 2 * art_margin + art_size + CARD_TEXT_GAP, full, short


def _draw_card_name(face, full, short, x, max_width, size):
    text = fitted_name(full, short, max_width)
    label = fitted_font(text, max_width, size).render(text, True, c.COLOR_WHITE)
    face.blit(label, label.get_rect(midleft=(x, CARD_NAME_CENTER_Y)))


def _active_card(map_screen, province, queue, order, width, paused):
    face, text_x, full, short = _card_base(map_screen, queue, order, (width, ACTIVE_CARD_HEIGHT), ACTIVE_CARD_COLOR,
                                           c.COLOR_GOLD_HIGHLIGHT, ACTIVE_CARD_ART_MARGIN)
    _draw_card_name(face, full, short, text_x, _buttons_left(queue, width) - text_x - ROW_TEXT_GAP, ACTIVE_NAME_FONT_SIZE)

    remaining = order["turns_remaining"]
    try:
        total = production_actions.order_total_turns(map_screen, province.get("owner"), province, queue, order)
    except ValueError:
        total = remaining  # The item is no longer in the active library, so its full time is unknown.
    bar = pygame.Rect(text_x, PROGRESS_BAR_TOP, width - CARD_BUTTON_MARGIN - text_x, PROGRESS_BAR_HEIGHT)
    ui_elements.draw_progress_bar(face, bar, (total - remaining) / max(1, total), disabled=paused)
    inner = bar.inflate(-4, -4)
    if inner.width >= total * PROGRESS_MIN_SEGMENT_WIDTH:
        for turn in range(1, total):
            x = inner.x + round(inner.width * turn / total)
            pygame.draw.line(face, PROGRESS_SEGMENT_COLOR, (x, inner.top), (x, inner.bottom - 1))

    text = "Paused (Combat)" if paused else f"{count_label(remaining, 'turn')} left"
    font = fonts.get("normal")
    outline, label = font.render(text, True, c.COLOR_BLACK), font.render(text, True, c.COLOR_WHITE)
    label_rect = label.get_rect(center=bar.center)
    for offset in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)):
        face.blit(outline, label_rect.move(offset))
    face.blit(label, label_rect)
    return face


def _waiting_card(map_screen, queue, order, width, finish_turns):
    face, text_x, full, short = _card_base(map_screen, queue, order, (width, WAITING_CARD_HEIGHT), WAITING_CARD_COLOR,
                                           WAITING_CARD_BORDER_COLOR, WAITING_CARD_ART_MARGIN)
    time_x = _buttons_left(queue, width) - WAITING_TIME_WIDTH
    _draw_card_name(face, full, short, text_x, time_x - text_x - ROW_TEXT_GAP, WAITING_NAME_FONT_SIZE)
    icon = symbol_loader.get_symbol("Clock", 1, style="classic", fit_size=WAITING_TIME_ICON_SIZE)
    if icon is not None:
        face.blit(icon, icon.get_rect(midleft=(time_x, CARD_NAME_CENTER_Y)))
    label = fonts.get("small").render(str(finish_turns), True, c.COLOR_GOLD_HIGHLIGHT)
    face.blit(label, label.get_rect(midleft=(time_x + WAITING_TIME_ICON_SIZE[0] + CARD_TEXT_GAP, CARD_NAME_CENTER_Y)))
    return face


def draw_queue_panel(surface, panel_rect, province, cards, scrolls, can_edit):
    """Draws both queues and returns the visible cancel buttons and the enabled rush buttons.

    `scrolls` holds one ScrollState per queue.
    """
    cancel_buttons, rush_buttons = [], []
    style = PRODUCTION_QUEUE_STYLES["production"]
    ui_elements.draw_pixel_panel(surface, panel_rect, style["color"], PANEL_BORDER_COLOR,
                                 gradient_strength=style["gradient_strength"])
    pygame.draw.line(surface, PANEL_BORDER_COLOR, (panel_rect.centerx, panel_rect.y),
                     (panel_rect.centerx, panel_rect.bottom - 1), 2)

    column_width = panel_rect.width // len(QUEUE_COLUMNS)
    header_y = panel_rect.y + QUEUE_HEADER_HEIGHT // 2
    for column, (queue, title, q_type) in enumerate(QUEUE_COLUMNS):
        orders, scroll = province.get(queue, ()), scrolls[queue]
        body = pygame.Rect(panel_rect.x + column * column_width + QUEUE_PADDING, panel_rect.y + QUEUE_HEADER_HEIGHT,
                           column_width - 2 * QUEUE_PADDING, panel_rect.height - QUEUE_HEADER_HEIGHT - QUEUE_PADDING)
        heading = fonts.get("heading2").render(title, True, c.COLOR_WHITE)
        surface.blit(heading, heading.get_rect(midleft=(body.x, header_y)))
        count = fonts.get("normal").render(str(len(orders)), True, c.UI_TEXT_DIM)
        surface.blit(count, count.get_rect(midright=(body.right, header_y)))

        content_height = cards[queue][-1].top + cards[queue][-1].face.get_height() if cards[queue] else 0
        scroll.limit = min(0, body.height - content_height)
        scroll.scroll_by(0)
        scroll.content_rect = body
        with ui_bars.clip_scroll_region(surface, body):
            for index, (card, order) in enumerate(zip(cards[queue], orders)):
                rect = card.face.get_rect(topleft=(body.x, body.y + card.top + int(scroll.value)))
                if not rect.colliderect(body):
                    continue
                surface.blit(card.face, rect)
                box_x, box_y = rect.right - CARD_BUTTON_MARGIN - CANCEL_BOX_SIZE, rect.y + CARD_BUTTON_TOP
                # Only the visible part of a button accepts clicks.
                box = draw_cancel_box(surface, fonts.get("button"), box_x, box_y).clip(body)
                cancel_buttons.append((box, index, q_type))
                if q_type == "unit":
                    enabled = can_edit and production_actions.can_toggle_rush(order)
                    box = draw_rush_box(surface, order, box_x - RUSH_BOX_GAP - CANCEL_BOX_SIZE, box_y, enabled=enabled).clip(body)
                    if enabled:
                        rush_buttons.append((box, index))
        if scroll.limit < 0:
            scroll.draw_scrollbar(surface, body.right + QUEUE_SCROLLBAR_GAP, body.y, body.height, QUEUE_SCROLLBAR_WIDTH)
        else:
            scroll.track = scroll.handle = None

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
