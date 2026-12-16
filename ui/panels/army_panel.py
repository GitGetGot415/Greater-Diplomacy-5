"""Top-right persistent army cards for the playable strategic map."""

import pygame

import data.constants as c
from data import queries
from ui.background_styles import ARMY_EDITOR_STYLES, ARMY_BUTTON_STYLES
from ui.dialogs import pickers
from ui.rendering import symbol_loader
from ui.rendering.font_manager import fonts
from ui.panels import map_top_right_layout
from ui.widgets.ui_elements import process_text_input
from ui.widgets import ui_elements
from ui import mobile_keyboard, sound_effects

from screens.game.defense_area_screen import DefenseAreaScreen
from ui.navigation import screen_runner
from ui.navigation.modal_screen import ModalScreen


TRAY_BG = (15, 22, 42, 225)
CARD_BG = (38, 67, 112)
CARD_SELECTED = (62, 112, 175)
TRAY_CARD_SATURATION = 0.45
TRAY_CARD_DARKEN = 0.42
TRAY_SELECTED_LIGHTEN = 0.18
TRAY_BORDER_LIGHTEN = 0.35
EDITOR_BORDER = (125, 175, 240)
EDITOR_MIN_HEIGHT = 390
SYMBOL_TILE_SIZE = 40
SYMBOL_TILE_GAP = 8
SYMBOLS_PER_ROW = 12
SYMBOL_GRID_X = 35
SYMBOL_GRID_Y = 118
SYMBOL_CONTROLS_GAP = 14
# The editor is as wide as the emblem grid plus equal side margins.
EDITOR_WIDTH = (2 * SYMBOL_GRID_X + SYMBOLS_PER_ROW * SYMBOL_TILE_SIZE
                + (SYMBOLS_PER_ROW - 1) * SYMBOL_TILE_GAP)
SAMPLE_WIDTH = 94
ROTATION_BUTTON_WIDTH = 56
ROTATION_BUTTON_GAP = 6
FLIP_BUTTON_WIDTH = 80
# Preview, Rotation, and Flip form one row centered in the editor.
CONTROL_ROW_ROTATION_OFFSET = 160
CONTROL_ROW_FLIP_OFFSET = 415
CONTROL_ROW_X = (EDITOR_WIDTH - CONTROL_ROW_FLIP_OFFSET - FLIP_BUTTON_WIDTH) // 2
ROTATION_BUTTON_X = CONTROL_ROW_X + CONTROL_ROW_ROTATION_OFFSET
FLIP_BUTTON_X = CONTROL_ROW_X + CONTROL_ROW_FLIP_OFFSET
FOOTER_BUTTON_WIDTH = 98
FOOTER_BUTTON_GAP = 10
CUSTOM_SYMBOL_CHOICE = object()
CUSTOM_DIALOG_WIDTH = 500
CUSTOM_DIALOG_HEIGHT = 440
CUSTOM_CANVAS_PIXEL_SIZE = 14
CUSTOM_CANVAS_SIZE = c.ARMY_CUSTOM_SYMBOL_SIZE * CUSTOM_CANVAS_PIXEL_SIZE
CUSTOM_CANVAS_EMPTY_COLOR = (190, 202, 222)
CUSTOM_CANVAS_GRID_COLOR = (130, 145, 170)
CUSTOM_BRUSHES = (
    ("red", c.ARMY_CUSTOM_SYMBOL_RED, (215, 75, 75)),
    ("black", c.ARMY_CUSTOM_SYMBOL_BLACK, (15, 15, 20)),
    ("erase", c.ARMY_CUSTOM_SYMBOL_EMPTY, (65, 75, 95)),
)


def _muted_army_color(color):
    """Keep an army RGB's hue while making it suitable for a dark tray card."""
    red, green, blue = queries.normalize_army_symbol_color(color)
    neutral = round((red + green + blue) / 3)
    muted = queries.lerp_color((red, green, blue), (neutral, neutral, neutral),
                                1 - TRAY_CARD_SATURATION)
    return queries.lerp_color(muted, c.COLOR_BLACK, TRAY_CARD_DARKEN)


def _tray_card_colors(color, selected):
    """Return muted fill and readable border colors for an army tray card."""
    muted = _muted_army_color(color)
    fill = (queries.lerp_color(muted, c.COLOR_WHITE, TRAY_SELECTED_LIGHTEN)
            if selected else muted)
    return fill, queries.lerp_color(muted, c.COLOR_WHITE, TRAY_BORDER_LIGHTEN)


def _editor_rect():
    height = _editor_height()
    return pygame.Rect((c.SCREEN_WIDTH - EDITOR_WIDTH) // 2,
                       (c.SCREEN_HEIGHT - height) // 2,
                       EDITOR_WIDTH, height)


def _editor_state(map_screen):
    state = map_screen.army_editor_state
    if not isinstance(state, dict):
        return None
    army = next((item for item in queries.get_armies(
        map_screen.session.player_country, map_screen.world.nation_data, map_screen.world.map_data)
                 if item.get("id") == state.get("army_id")), None)
    if army is None or army["id"] == c.UNASSIGNED_ARMY_ID:
        map_screen.army_editor_state = None
        return None
    return state


def _open_editor(map_screen, army, on_done=None):
    if army["id"] == c.UNASSIGNED_ARMY_ID:
        return
    map_screen.army_editor_state = {
        "army_id": army["id"],
        "name": army["name"],
        "symbol": army.get("symbol", ""),
        "symbol_color": queries.normalize_army_symbol_color(
            army.get("symbol_color")),
        "symbol_rotation": queries.normalize_army_symbol_rotation(
            army.get("symbol_rotation")),
        "symbol_flipped": queries.normalize_army_symbol_flipped(
            army.get("symbol_flipped")),
        "custom_symbol": queries.normalize_army_custom_symbol(
            army.get("custom_symbol")),
        "color_channel": None,
        "name_active": False,
    }
    screen_runner._run_pygame_sub_screen(map_screen, _ArmyEditorModal(map_screen), on_done=on_done)


def _name_field_rect(rect):
    return pygame.Rect(rect.x + 70, rect.y + 57, rect.width - 92, 28)


def _symbol_rects(rect):
    choices = [""] + queries.army_symbol_choices() + [CUSTOM_SYMBOL_CHOICE]
    rects = []
    for index, symbol in enumerate(choices):
        row, column = divmod(index, SYMBOLS_PER_ROW)
        rects.append((symbol, pygame.Rect(
            rect.x + SYMBOL_GRID_X + column * (SYMBOL_TILE_SIZE + SYMBOL_TILE_GAP),
            rect.y + SYMBOL_GRID_Y + row * (SYMBOL_TILE_SIZE + SYMBOL_TILE_GAP),
            SYMBOL_TILE_SIZE, SYMBOL_TILE_SIZE)))
    return rects


def _symbol_grid_rows():
    """Return the picker rows, including no-emblem and custom choices."""
    choice_count = len(queries.army_symbol_choices()) + 2
    return (choice_count + SYMBOLS_PER_ROW - 1) // SYMBOLS_PER_ROW


def _color_section_y(rect):
    rows = _symbol_grid_rows()
    grid_height = rows * SYMBOL_TILE_SIZE + (rows - 1) * SYMBOL_TILE_GAP
    return rect.y + SYMBOL_GRID_Y + grid_height + SYMBOL_CONTROLS_GAP


def _sample_rect(rect):
    color_bottom = _color_section_y(rect) + 2 * 33 + 18
    return pygame.Rect(rect.x + CONTROL_ROW_X, color_bottom + 16, SAMPLE_WIDTH, 44)


def _rotation_button_rects(rect):
    sample = _sample_rect(rect)
    return [(rotation, pygame.Rect(
        rect.x + ROTATION_BUTTON_X + index * (ROTATION_BUTTON_WIDTH + ROTATION_BUTTON_GAP),
        sample.y + 8, ROTATION_BUTTON_WIDTH, 27))
            for index, rotation in enumerate(c.ARMY_SYMBOL_ROTATIONS)]


def _flip_button_rect(rect):
    sample = _sample_rect(rect)
    return pygame.Rect(rect.x + FLIP_BUTTON_X, sample.y + 8,
                       FLIP_BUTTON_WIDTH, 27)


def _save_cancel_rects(rect):
    """Return the Save and Cancel buttons, centered as a pair at the bottom."""
    left = rect.centerx - FOOTER_BUTTON_WIDTH - FOOTER_BUTTON_GAP // 2
    save = pygame.Rect(left, rect.bottom - 42, FOOTER_BUTTON_WIDTH, 26)
    cancel = pygame.Rect(save.right + FOOTER_BUTTON_GAP, save.y, FOOTER_BUTTON_WIDTH, 26)
    return save, cancel


def _editor_height():
    # Keep Save/Cancel beneath the preview when newly installed emblems add
    # rows to the picker, rather than letting controls overlap or leave view.
    rows = _symbol_grid_rows()
    content_bottom = (SYMBOL_GRID_Y + rows * SYMBOL_TILE_SIZE
                      + (rows - 1) * SYMBOL_TILE_GAP
                      + SYMBOL_CONTROLS_GAP + 2 * 33 + 18 + 16 + 44)
    return max(EDITOR_MIN_HEIGHT, content_bottom + 44)


def _color_bar_rect(rect, channel):
    return pygame.Rect(rect.x + 116, _color_section_y(rect) + channel * 33, 310, 18)


def _set_color_from_position(state, rect, channel, position):
    bar = _color_bar_rect(rect, channel)
    value = round(255 * max(0, min(1, (position[0] - bar.left) / bar.width)))
    state["symbol_color"][channel] = value


def _edit_rect(card):
    return pygame.Rect(card.right - 47, card.y + 10, 17, 17)


def _close_rect(card):
    return pygame.Rect(card.right - 25, card.y + 10, 17, 17)


def _move_up_rect(card):
    return pygame.Rect(card.right - 91, card.y + 4, 17, 17)


def _move_down_rect(card):
    return pygame.Rect(card.right - 91, card.y + 23, 17, 17)


def _target_area_rect(card):
    """The target-area control sits between vertical reorder arrows and Edit."""
    return pygame.Rect(card.right - 69, card.y + 10, 17, 17)


def _open_target_area(map_screen, army):
    """Open an editable map picker without allowing submitted turns to mutate."""
    if army["id"] == c.UNASSIGNED_ARMY_ID:
        return
    if not map_screen.can_select_map_units():
        map_screen.show_feedback("Turn submitted or unavailable; unsubmit to edit target areas.")
        return
    screen_runner._run_pygame_sub_screen(map_screen, DefenseAreaScreen(map_screen, army["id"]))


def _blank_custom_symbol():
    return [[c.ARMY_CUSTOM_SYMBOL_EMPTY] * c.ARMY_CUSTOM_SYMBOL_SIZE
            for _row in range(c.ARMY_CUSTOM_SYMBOL_SIZE)]


def _custom_symbol_pixels(custom_symbol):
    normalized = queries.normalize_army_custom_symbol(custom_symbol)
    return ([list(row) for row in normalized]
            if normalized else _blank_custom_symbol())


def _custom_symbol_rows(pixels):
    return queries.normalize_army_custom_symbol(["".join(row) for row in pixels])


def _draw_emblem(surface, symbol, custom_symbol, color, rotation, center, size, flipped=False):
    if custom_symbol:
        emblem = symbol_loader.get_custom_army_symbol(
            custom_symbol, size, tuple(queries.normalize_army_symbol_color(color)))
    elif not symbol:
        return
    else:
        key = f"{c.ARMY_SYMBOL_KEY_PREFIX}{symbol}"
        native_size = symbol_loader.get_native_size(key, style="classic")
        if not native_size:
            return
        zoom = (size * 2) / max(native_size)
        emblem = symbol_loader.get_symbol(key, zoom, color=tuple(color), style="classic")
    if emblem:
        rotation = queries.normalize_army_symbol_rotation(rotation)
        flipped = queries.normalize_army_symbol_flipped(flipped)
        emblem = symbol_loader.orient_army_symbol(emblem, rotation, flipped)
        surface.blit(emblem, emblem.get_rect(center=center))


def _save_editor(map_screen):
    state = _editor_state(map_screen)
    if state is None or not queries.realtime_turn_open(map_screen):
        return False
    army = queries.update_army_presentation(
        map_screen.session.player_country, state["army_id"], state["name"],
        state["symbol"], state["symbol_color"], state["symbol_rotation"],
        state["symbol_flipped"], state["custom_symbol"],
        map_screen.world.nation_data,
        map_screen.world.map_data)
    if army is None:
        map_screen.show_feedback("Enter a name.")
        return False
    map_screen.army_editor_state = None
    map_screen.army_custom_symbol_state = None
    _refresh_presentation(map_screen)
    map_screen.show_feedback(f"Updated {army['name']}.")
    return True


def _open_custom_symbol_editor(map_screen, editor_state):
    map_screen.army_custom_symbol_state = {
        "army_id": editor_state["army_id"],
        "pixels": _custom_symbol_pixels(editor_state["custom_symbol"]),
        "brush": c.ARMY_CUSTOM_SYMBOL_RED,
    }
    screen_runner._run_pygame_sub_screen(map_screen, _ArmyEditorModal(map_screen, custom=True))


def _custom_symbol_editor_state(map_screen):
    state = map_screen.army_custom_symbol_state
    editor_state = _editor_state(map_screen)
    if (not isinstance(state, dict) or editor_state is None
            or state.get("army_id") != editor_state["army_id"]):
        map_screen.army_custom_symbol_state = None
        return None
    return state


def _custom_symbol_editor_rect():
    return pygame.Rect((c.SCREEN_WIDTH - CUSTOM_DIALOG_WIDTH) // 2,
                       (c.SCREEN_HEIGHT - CUSTOM_DIALOG_HEIGHT) // 2,
                       CUSTOM_DIALOG_WIDTH, CUSTOM_DIALOG_HEIGHT)


def _custom_canvas_rect(rect):
    return pygame.Rect(rect.x + 20, rect.y + 82, CUSTOM_CANVAS_SIZE, CUSTOM_CANVAS_SIZE)


def _custom_brush_rects(rect):
    return [(name, value, color, pygame.Rect(rect.x + 330, rect.y + 114 + index * 43,
                                               135, 32))
            for index, (name, value, color) in enumerate(CUSTOM_BRUSHES)]


def _set_custom_pixel(custom_state, canvas, position):
    if not canvas.collidepoint(position):
        return False
    column = (position[0] - canvas.x) // CUSTOM_CANVAS_PIXEL_SIZE
    row = (position[1] - canvas.y) // CUSTOM_CANVAS_PIXEL_SIZE
    custom_state["pixels"][row][column] = custom_state["brush"]
    return True


def _apply_custom_symbol(map_screen, custom_state):
    custom_symbol = _custom_symbol_rows(custom_state["pixels"])
    if custom_symbol is None:
        map_screen.show_feedback("Draw at least one red or black pixel.")
        return
    editor_state = map_screen.army_editor_state
    editor_state["symbol"] = ""
    editor_state["custom_symbol"] = custom_symbol
    map_screen.army_custom_symbol_state = None


def _handle_custom_symbol_event(map_screen, event, cancel_editor):
    custom_state = _custom_symbol_editor_state(map_screen)
    if custom_state is None:
        return False
    rect = _custom_symbol_editor_rect()
    canvas = _custom_canvas_rect(rect)
    if event.type == pygame.KEYDOWN:
        if event.key == pygame.K_RETURN:
            _apply_custom_symbol(map_screen, custom_state)
        return True
    if event.type == pygame.MOUSEMOTION and event.buttons[0]:
        _set_custom_pixel(custom_state, canvas, event.pos)
        return True
    if event.type == pygame.MOUSEBUTTONUP and event.button == 1:
        return True
    if event.type != pygame.MOUSEBUTTONDOWN or event.button != 1:
        return False
    if not rect.collidepoint(event.pos):
        return True
    if _set_custom_pixel(custom_state, canvas, event.pos):
        return True
    for _name, value, _color, button in _custom_brush_rects(rect):
        if button.collidepoint(event.pos):
            custom_state["brush"] = value
            return True
    clear = pygame.Rect(rect.x + 330, rect.y + 268, 135, 30)
    if clear.collidepoint(event.pos):
        custom_state["pixels"] = _blank_custom_symbol()
        return True
    cancel = pygame.Rect(rect.right - 120, rect.bottom - 42, 94, 26)
    done = pygame.Rect(rect.right - 224, rect.bottom - 42, 94, 26)
    if cancel.collidepoint(event.pos):
        cancel_editor()
    elif done.collidepoint(event.pos):
        _apply_custom_symbol(map_screen, custom_state)
    return True


def _handle_editor_event(map_screen, event, cancel_editor):
    state = _editor_state(map_screen)
    if state is None:
        return False
    rect = _editor_rect()
    if event.type == mobile_keyboard.KEYBOARD_DISMISSED:
        state["name_active"] = False
        return True
    if event.type == pygame.KEYDOWN:
        if event.key == pygame.K_RETURN:
            _save_editor(map_screen)
        elif not state["name_active"]:
            return True
        elif event.key == pygame.K_a and event.mod & (pygame.KMOD_CTRL | pygame.KMOD_GUI):
            state["name"] = ""
        elif event.key == pygame.K_c and event.mod & (pygame.KMOD_CTRL | pygame.KMOD_GUI):
            pickers.copy_to_clipboard(state["name"])
        else:
            state["name"], _ = process_text_input(event, state["name"], max_length=80)
        return True
    if event.type == pygame.MOUSEMOTION and state.get("color_channel") is not None:
        if event.buttons[0]:
            _set_color_from_position(state, rect, state["color_channel"], event.pos)
            return True
        state["color_channel"] = None
        return False
    if event.type == pygame.MOUSEBUTTONUP and event.button == 1:
        state["color_channel"] = None
        # A modal editor owns left-click interaction even when the release is
        # outside its border; otherwise a drag ending over the map can issue
        # an unrelated map action. Middle/right map gestures still pass on.
        return True
    if event.type != pygame.MOUSEBUTTONDOWN or event.button != 1:
        return False
    state["name_active"] = _name_field_rect(rect).collidepoint(event.pos)
    if state["name_active"]:
        return True
    if not rect.collidepoint(event.pos):
        return True
    close = pygame.Rect(rect.right - 30, rect.y + 10, 18, 18)
    if close.collidepoint(event.pos):
        cancel_editor()
        return True
    for symbol, symbol_rect in _symbol_rects(rect):
        if symbol_rect.collidepoint(event.pos):
            if symbol is CUSTOM_SYMBOL_CHOICE:
                _open_custom_symbol_editor(map_screen, state)
                return True
            sound_effects.play_ui_sound("select_sub_category")
            state["symbol"] = symbol
            state["custom_symbol"] = None
            return True
    for channel in range(3):
        if _color_bar_rect(rect, channel).inflate(0, 10).collidepoint(event.pos):
            state["color_channel"] = channel
            _set_color_from_position(state, rect, channel, event.pos)
            return True
    for rotation, button in _rotation_button_rects(rect):
        if button.collidepoint(event.pos):
            sound_effects.play_ui_sound("select_category")
            state["symbol_rotation"] = rotation
            return True
    flip = _flip_button_rect(rect)
    if flip.collidepoint(event.pos):
        state["symbol_flipped"] = not state["symbol_flipped"]
        return True
    save, cancel = _save_cancel_rects(rect)
    if save.collidepoint(event.pos):
        _save_editor(map_screen)
    elif cancel.collidepoint(event.pos):
        cancel_editor()
    return True


def _draw_editor(map_screen, surface):
    state = _editor_state(map_screen)
    if state is None:
        return
    rect = _editor_rect()
    title_font, text_font = fonts.get("button"), fonts.get("tiny")
    title = title_font.render("EDIT ARMY", True, (235, 245, 255))
    surface.blit(title, (rect.x + 18, rect.y + 11))
    close = pygame.Rect(rect.right - 30, rect.y + 10, 18, 18)
    ui_elements.draw_pixel_button(surface, close, (130, 45, 45))
    x = text_font.render("X", True, (255, 235, 235))
    surface.blit(x, x.get_rect(center=close.center))
    label = text_font.render("Name", True, (205, 220, 240))
    surface.blit(label, (rect.x + 20, rect.y + 66))
    name_box = _name_field_rect(rect)
    style = ARMY_EDITOR_STYLES["name_field"]
    ui_elements.draw_text_box(
        surface, name_box, state["name"], active=state["name_active"], font=text_font, pad_x=7,
        bg_color=style["color"],
        border_color=c.INPUT_BORDER_ACTIVE if state["name_active"] else (110, 155, 215),
        gradient_strength=style["gradient_strength"])
    symbol_label = text_font.render("Map emblem", True, (205, 220, 240))
    surface.blit(symbol_label, (rect.x + 20, rect.y + 98))
    for symbol, symbol_rect in _symbol_rects(rect):
        is_custom = symbol is CUSTOM_SYMBOL_CHOICE
        selected = bool(state["custom_symbol"]) if is_custom else state["symbol"] == symbol
        ui_elements.draw_pixel_button(surface, symbol_rect, (39, 60, 95), selected=selected)
        if is_custom:
            caption = text_font.render("Custom", True, (225, 235, 250))
            surface.blit(caption, caption.get_rect(center=symbol_rect.center))
        elif symbol:
            _draw_emblem(surface, symbol, None, state["symbol_color"], state["symbol_rotation"],
                         symbol_rect.center, 26, flipped=state["symbol_flipped"])
    component_names = ("Red", "Green", "Blue")
    component_colors = ((215, 75, 75), (75, 205, 105), (80, 140, 230))
    for channel, (name_text, component_color) in enumerate(zip(component_names, component_colors)):
        y = _color_section_y(rect) + channel * 33
        label = text_font.render(name_text, True, component_color)
        surface.blit(label, (rect.x + 20, y + 2))
        bar = _color_bar_rect(rect, channel)
        ratio = state["symbol_color"][channel] / 255
        ui_elements.draw_progress_bar(surface, bar, ratio, component_color,
                                       track_color=(16, 22, 37), border_color=(140, 175, 220))
        value = text_font.render(str(state["symbol_color"][channel]), True, (240, 240, 245))
        surface.blit(value, (bar.right + 10, y + 2))
    sample = _sample_rect(rect)
    style = ARMY_EDITOR_STYLES["emblem_preview"]
    ui_elements.draw_pixel_panel(surface, sample, style["color"], (110, 155, 215), recessed=True,
                                 gradient_strength=style["gradient_strength"])
    _draw_emblem(surface, state["symbol"], state["custom_symbol"], state["symbol_color"],
                 state["symbol_rotation"], sample.center, 32,
                 flipped=state["symbol_flipped"])
    rotation_label = text_font.render("Rotation", True, (205, 220, 240))
    surface.blit(rotation_label, (sample.right + 12, sample.y + 15))
    for rotation, button in _rotation_button_rects(rect):
        selected = state["symbol_rotation"] == rotation
        ui_elements.draw_pixel_button(surface, button, (39, 60, 95), selected=selected)
        label = text_font.render(f"{rotation}", True, (235, 245, 255))
        surface.blit(label, label.get_rect(center=button.center))
    flip = _flip_button_rect(rect)
    ui_elements.draw_pixel_button(surface, flip, (39, 60, 95), selected=state["symbol_flipped"])
    label = text_font.render("Flip", True, (235, 245, 255))
    surface.blit(label, label.get_rect(center=flip.center))
    save, cancel = _save_cancel_rects(rect)
    for button, text, color in ((cancel, "Cancel", (84, 100, 130)),
                                (save, "Save", (55, 120, 78))):
        ui_elements.draw_pixel_button(surface, button, color)
        label = text_font.render(text, True, (245, 245, 250))
        surface.blit(label, label.get_rect(center=button.center))


def _draw_custom_symbol_editor(map_screen, surface):
    custom_state = _custom_symbol_editor_state(map_screen)
    if custom_state is None:
        return
    rect = _custom_symbol_editor_rect()
    title_font, text_font = fonts.get("button"), fonts.get("tiny")
    title = title_font.render("DRAW CUSTOM EMBLEM", True, (235, 245, 255))
    surface.blit(title, (rect.x + 18, rect.y + 15))
    instructions = text_font.render("20 x 20 pixels; red, black, or erase", True,
                                    (205, 220, 240))
    surface.blit(instructions, (rect.x + 20, rect.y + 49))
    canvas = _custom_canvas_rect(rect)
    pygame.draw.rect(surface, CUSTOM_CANVAS_EMPTY_COLOR, canvas)
    pixel_colors = {c.ARMY_CUSTOM_SYMBOL_RED: c.DEFAULT_ARMY_SYMBOL_COLOR,
                    c.ARMY_CUSTOM_SYMBOL_BLACK: c.COLOR_BLACK,
                    c.ARMY_CUSTOM_SYMBOL_EMPTY: CUSTOM_CANVAS_EMPTY_COLOR}
    for row, pixels in enumerate(custom_state["pixels"]):
        for column, pixel in enumerate(pixels):
            pixel_rect = pygame.Rect(canvas.x + column * CUSTOM_CANVAS_PIXEL_SIZE,
                                     canvas.y + row * CUSTOM_CANVAS_PIXEL_SIZE,
                                     CUSTOM_CANVAS_PIXEL_SIZE, CUSTOM_CANVAS_PIXEL_SIZE)
            pygame.draw.rect(surface, pixel_colors[pixel], pixel_rect)
            pygame.draw.rect(surface, CUSTOM_CANVAS_GRID_COLOR, pixel_rect, 1)
    pygame.draw.rect(surface, (150, 190, 245), canvas, 2)
    brush_label = text_font.render("Brush", True, (205, 220, 240))
    surface.blit(brush_label, (rect.x + 330, rect.y + 82))
    for name, value, color, button in _custom_brush_rects(rect):
        selected = custom_state["brush"] == value
        pygame.draw.rect(surface, color, button, border_radius=4)
        pygame.draw.rect(surface, (215, 235, 255) if selected else (100, 135, 180),
                         button, 2 if selected else 1, border_radius=4)
        label = text_font.render(name.title(), True,
                                 (245, 245, 250) if value != c.ARMY_CUSTOM_SYMBOL_BLACK
                                 else (230, 230, 235))
        surface.blit(label, label.get_rect(center=button.center))
    clear = pygame.Rect(rect.x + 330, rect.y + 268, 135, 30)
    ui_elements.draw_pixel_button(surface, clear, (72, 84, 110))
    clear_label = text_font.render("Clear", True, (245, 245, 250))
    surface.blit(clear_label, clear_label.get_rect(center=clear.center))
    cancel = pygame.Rect(rect.right - 120, rect.bottom - 42, 94, 26)
    done = pygame.Rect(rect.right - 224, rect.bottom - 42, 94, 26)
    for button, text, color in ((cancel, "Cancel", (84, 100, 130)),
                                (done, "Done", (55, 120, 78))):
        ui_elements.draw_pixel_button(surface, button, color)
        label = text_font.render(text, True, (245, 245, 250))
        surface.blit(label, label.get_rect(center=button.center))


class _ArmyEditorModal(ModalScreen):
    """Give each army editing layer its own input and return to its parent."""
    PANEL_STYLE = ARMY_EDITOR_STYLES["main"]
    PANEL_BORDER = EDITOR_BORDER
    PANEL_BORDER_WIDTH = 2

    def __init__(self, map_screen, *, custom=False):
        rect = _custom_symbol_editor_rect() if custom else _editor_rect()
        super().__init__(map_screen, None, panel_size=rect.size)
        self.OVERLAY_ALPHA = 130 if custom else 105
        self.custom = custom

    @property
    def listening_for(self):
        state = self.map_screen.army_editor_state
        return bool(not self.custom and state and state["name_active"])

    def handle_back_key(self):
        if self.custom:
            self.map_screen.army_custom_symbol_state = None
        else:
            self.map_screen.army_editor_state = None
        self.go_back()

    def handle_events(self, events):
        handle = _handle_custom_symbol_event if self.custom else _handle_editor_event
        for event in events:
            if self.done or (not self.custom and self.map_screen.army_custom_symbol_state is not None):
                return
            if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                self.handle_back_key()
            else:
                handle(self.map_screen, event, self.handle_back_key)
                self.update()

    def update(self):
        state = _custom_symbol_editor_state if self.custom else _editor_state
        if state(self.map_screen) is None:
            self.finish_exit()

    def draw_body(self, surface):
        draw_editor = _draw_custom_symbol_editor if self.custom else _draw_editor
        draw_editor(self.map_screen, surface)
        self.draw_feedback(surface)


def _visible(map_screen, orders_screen=None):
    """Return whether the army tray may occupy the current map workspace."""
    if orders_screen is not None and getattr(orders_screen, "battle_screen", None) is not None:
        return False
    # The turn loading screen covers the map, so the tray has nothing to act on.
    if map_screen.session.ai_is_thinking or map_screen.session.is_refreshing:
        return False
    return (not map_screen.session.selection_mode
            and not map_screen.session.is_editor
            and (map_screen.army_panel_visible_in_orders
                 or not map_screen.selected_province)
            and map_screen.session.player_country not in ("None", "Spectator")
            and not map_screen.session.tactical_mode)


def prepare(map_screen):
    """Cache the Unassigned card after units, rosters, or the player change."""
    map_screen.unassigned_army_country = map_screen.session.player_country
    map_screen.unassigned_army_card = queries.get_unassigned_army(
        map_screen.session.player_country, map_screen.world.nation_data, map_screen.world.map_data)


def _refresh_presentation(map_screen):
    # Lightweight UI test doubles do not provide the full map cache owner.
    invalidate = getattr(map_screen, "invalidate_map_presentation_cache", None)
    if invalidate is not None:
        invalidate()
    else:
        prepare(map_screen)


def _armies(map_screen, orders_screen=None):
    if not _visible(map_screen, orders_screen):
        return []
    armies = queries.get_armies(map_screen.session.player_country, map_screen.world.nation_data,
                               map_screen.world.map_data)
    # Test doubles may omit cached presentation data. Real maps prepare it at state changes.
    unassigned = map_screen.unassigned_army_card
    cache_country = map_screen.unassigned_army_country
    return ([unassigned] + armies
            if c.SHOW_UNCLAIMED and cache_country == map_screen.session.player_country
            and unassigned and unassigned["unit_ids"]
            else armies)


def _layout(map_screen, show_create=False, orders_screen=None):
    armies = _armies(map_screen, orders_screen)
    row_count = len(armies) + int(show_create)
    tray = map_top_right_layout.army_tray_rect(map_screen, row_count)
    content_height = row_count * (map_top_right_layout.CARD_HEIGHT + 5)
    min_scroll = min(0, tray.height - map_top_right_layout.TRAY_HEADER_HEIGHT - content_height)
    scroll_y = map_screen.scroll_state("army_panel").value
    map_screen.scroll_state("army_panel").value = max(min_scroll, min(0, scroll_y))
    map_screen.army_panel_rect = tray
    map_screen.scroll_state("army_panel").limit = min_scroll
    return tray, armies


def _create_rect(tray, armies, scroll_y):
    return map_top_right_layout.card_rect(tray, len(armies), scroll_y)


def _orders_can_manage_armies(map_screen, orders_screen):
    return (orders_screen is not None and not getattr(orders_screen, "read_only", False)
            and map_screen.can_select_map_units())


def _orders_can_use_selection(map_screen, orders_screen):
    return (_orders_can_manage_armies(map_screen, orders_screen)
            and bool(map_screen.selected_map_unit_ids()))


def blocks_map_touch(map_screen, position, orders_screen=None):
    """Keep map gestures out of the army tray."""
    if not _visible(map_screen, orders_screen):
        return False
    tray, armies = _layout(map_screen, show_create=orders_screen is not None,
                            orders_screen=orders_screen)
    return bool(armies or orders_screen is not None) and tray.collidepoint(position)


def _assignment_target_at(map_screen, position, tray, armies, orders_screen):
    if (orders_screen is None or not tray.collidepoint(position)
            or not _orders_can_use_selection(map_screen, orders_screen)):
        return None
    return next((army for index, army in enumerate(armies)
                 if army["id"] != c.UNASSIGNED_ARMY_ID
                 and map_top_right_layout.card_rect(tray, index,
                         map_screen.scroll_state("army_panel").value).collidepoint(position)), None)


def has_secondary_action_at(map_screen, position, orders_screen=None):
    """Whether a hold on this card can assign selected units to a different army."""
    if map_screen is None or not _visible(map_screen, orders_screen):
        return False
    tray, armies = _layout(map_screen, show_create=orders_screen is not None,
                            orders_screen=orders_screen)
    target = _assignment_target_at(map_screen, position, tray, armies, orders_screen)
    return bool(target is not None and any(unit_id not in target["unit_ids"]
                for unit_id in map_screen.selected_map_unit_ids()))


def handle_event(map_screen, event, orders_screen=None):
    """Consume army-card input before it can select a province underneath."""
    # Orders uses right-button release to issue movement.  A press on an army
    # card is instead an assignment action, so retain it through its matching
    # release even when the pointer is now over the map behind the tray.
    if (event.type == pygame.MOUSEBUTTONUP and event.button == 3
            and map_screen._army_tray_right_click_active):
        map_screen._army_tray_right_click_active = False
        return True
    if orders_screen is not None and getattr(orders_screen, "battle_screen", None) is not None:
        return False
    show_create = orders_screen is not None
    tray, armies = _layout(map_screen, show_create=show_create, orders_screen=orders_screen)
    if not armies and not show_create:
        return False
    if event.type == pygame.MOUSEWHEEL and tray.collidepoint(pygame.mouse.get_pos()):
        map_screen.scroll_state("army_panel").value = max(
            map_screen.scroll_state("army_panel").limit,
            min(0, map_screen.scroll_state("army_panel").value + event.y * 28))
        return True
    if getattr(event, "mobile_touch", False):
        scroll = map_screen.scroll_state("army_panel")
        scroll.content_rect = map_screen.army_panel_rect
        if map_screen.handle_content_drag(event, scroll, refresh=False):
            return True
    if getattr(event, "mobile_drag", False) and tray.collidepoint(event.pos):
        return True
    if event.type != pygame.MOUSEBUTTONDOWN:
        return False
    if event.button == 3:
        if orders_screen is None or not tray.collidepoint(event.pos):
            return False
        map_screen._army_tray_right_click_active = True
        target = _assignment_target_at(map_screen, event.pos, tray, armies, orders_screen)
        if target is not None:
            map_screen.assign_selection_to_army(target["id"])
            orders_screen.refresh_ui()
        return True
    if event.button != 1:
        return False
    if not tray.collidepoint(event.pos):
        return False
    if show_create:
        create_rect = _create_rect(tray, armies, map_screen.scroll_state("army_panel").value)
        if create_rect.colliderect(tray) and create_rect.collidepoint(event.pos):
            if _orders_can_use_selection(map_screen, orders_screen):
                map_screen.create_army_from_selection()
                orders_screen.refresh_ui()
            return True
    for index, army in enumerate(armies):
        rect = map_top_right_layout.card_rect(tray, index, map_screen.scroll_state("army_panel").value)
        if not rect.colliderect(tray) or not rect.collidepoint(event.pos):
            continue
        if army["id"] == c.UNASSIGNED_ARMY_ID:
            map_screen.select_army(army["id"], open_orders=orders_screen is None)
            if orders_screen is not None:
                orders_screen.refresh_ui()
            return True
        if not map_screen.can_select_map_units():
            return True
        close_rect = _close_rect(rect)
        if close_rect.collidepoint(event.pos):
            sound_effects.play_ui_sound("click")
            queries.disband_army(map_screen.session.player_country, army["id"],
                                  map_screen.world.nation_data, map_screen.world.map_data)
            _refresh_presentation(map_screen)
            map_screen.show_feedback(f"Disbanded {army['name']}.")
        elif _move_up_rect(rect).collidepoint(event.pos):
            if queries.move_army(map_screen.session.player_country, army["id"], -1,
                                  map_screen.world.nation_data, map_screen.world.map_data):
                sound_effects.play_ui_sound("select_view")
                _refresh_presentation(map_screen)
                map_screen.show_feedback(f"Moved {army['name']} up.")
        elif _move_down_rect(rect).collidepoint(event.pos):
            if queries.move_army(map_screen.session.player_country, army["id"], 1,
                                  map_screen.world.nation_data, map_screen.world.map_data):
                sound_effects.play_ui_sound("select_view")
                _refresh_presentation(map_screen)
                map_screen.show_feedback(f"Moved {army['name']} down.")
        elif _target_area_rect(rect).collidepoint(event.pos):
            sound_effects.play_ui_sound("select_view")
            _open_target_area(map_screen, army)
        elif _edit_rect(rect).collidepoint(event.pos):
            sound_effects.play_ui_sound("select_view")
            _open_editor(map_screen, army, orders_screen.refresh_ui if orders_screen is not None else None)
        else:
            map_screen.select_army(army["id"], open_orders=orders_screen is None)
            if orders_screen is not None:
                orders_screen.refresh_ui()
        return True
    return True


def draw(map_screen, surface, orders_screen=None, selected_ids=None):
    if orders_screen is not None and getattr(orders_screen, "battle_screen", None) is not None:
        return
    show_create = orders_screen is not None
    tray, armies = _layout(map_screen, show_create=show_create, orders_screen=orders_screen)
    if not armies and not show_create:
        return
    ui_elements.draw_pixel_panel(surface, tray, TRAY_BG, (100, 145, 215))
    title_font, text_font = fonts.get("tiny"), fonts.get("tiny")
    title = title_font.render("ARMIES", True, (185, 215, 255))
    surface.blit(title, (tray.x + 8, tray.y + 5))
    clip = surface.get_clip()
    surface.set_clip(tray)
    if selected_ids is None:
        selected_ids = set(map_screen.selected_map_unit_ids())
    for index, army in enumerate(armies):
        rect = map_top_right_layout.card_rect(tray, index, map_screen.scroll_state("army_panel").value)
        if not rect.colliderect(tray):
            continue
        selected = bool(selected_ids) and selected_ids == set(army.get("unit_ids", []))
        unassigned = army["id"] == c.UNASSIGNED_ARMY_ID
        card_color, border_color = _tray_card_colors(
            army.get("symbol_color", c.DEFAULT_ARMY_SYMBOL_COLOR), selected)
        if unassigned:
            card_color = c.UNASSIGNED_ARMY_COLOR
        style = ARMY_BUTTON_STYLES["unassigned" if unassigned else "army_group"]
        ui_elements.draw_pixel_button(surface, rect, card_color, selected=selected,
                                      border_color=border_color,
                                      gradient_strength=style["gradient_strength"])
        if not unassigned:
            _draw_emblem(surface, army.get("symbol", ""), army.get("custom_symbol"),
                         army.get("symbol_color", c.DEFAULT_ARMY_SYMBOL_COLOR),
                         army.get("symbol_rotation", c.DEFAULT_ARMY_SYMBOL_ROTATION),
                         (rect.x + 21, rect.centery), 25,
                         flipped=army.get("symbol_flipped"))
        name = text_font.render(army["name"], True, (245, 245, 250))
        count = text_font.render(f"{len(army.get('unit_ids', []))} units", True, (205, 220, 235))
        text_x = rect.x + (39 if army.get("symbol") or army.get("custom_symbol") else 9)
        surface.blit(name, (text_x, rect.y + 6))
        surface.blit(count, (text_x, rect.y + 23))
        if unassigned:
            continue
        first_army_index = int(armies[0]["id"] == c.UNASSIGNED_ARMY_ID)
        for arrow_rect, label, enabled in (
                (_move_up_rect(rect), "^", index > first_army_index),
                (_move_down_rect(rect), "v", index < len(armies) - 1)):
            ui_elements.draw_pixel_button(surface, arrow_rect, (62, 88, 135), disabled=not enabled)
            arrow = text_font.render(label, True, (230, 240, 255) if enabled else (120, 130, 145))
            surface.blit(arrow, arrow.get_rect(center=arrow_rect.center))
        target_area_rect = _target_area_rect(rect)
        has_target_area = bool(army.get("defense_area"))
        style = ARMY_BUTTON_STYLES["T"]
        ui_elements.draw_pixel_button(surface, target_area_rect,
                                      style["active_color"] if has_target_area else style["color"],
                                      gradient_strength=style["gradient_strength"])
        target_area = text_font.render("T", True, (235, 255, 240))
        surface.blit(target_area, target_area.get_rect(center=target_area_rect.center))
        edit_rect = _edit_rect(rect)
        style = ARMY_BUTTON_STYLES["E"]
        ui_elements.draw_pixel_button(surface, edit_rect, style["color"],
                                      gradient_strength=style["gradient_strength"])
        edit = text_font.render("E", True, (230, 240, 255))
        surface.blit(edit, edit.get_rect(center=edit_rect.center))
        close_rect = _close_rect(rect)
        ui_elements.draw_pixel_button(surface, close_rect, (130, 45, 45))
        x = text_font.render("X", True, (255, 235, 235))
        surface.blit(x, x.get_rect(center=close_rect.center))
    if show_create:
        create_rect = _create_rect(tray, armies, map_screen.scroll_state("army_panel").value)
        if create_rect.colliderect(tray):
            enabled = (_orders_can_manage_armies(map_screen, orders_screen)
                       and bool(selected_ids))
            style = ARMY_BUTTON_STYLES["create"]
            ui_elements.draw_pixel_button(surface, create_rect, style["color"], disabled=not enabled,
                                          gradient_strength=style["gradient_strength"])
            label = text_font.render("+ Create Army", True,
                                     (235, 250, 240) if enabled else (135, 145, 155))
            surface.blit(label, label.get_rect(center=create_rect.center))
    surface.set_clip(clip)
    if map_screen.scroll_state("army_panel").limit < 0:
        track = pygame.Rect(tray.right - 7, tray.y + 4, 6, tray.height - 8)
        handle_h = max(18, int(track.height * tray.height /
                               (tray.height - map_screen.scroll_state("army_panel").limit)))
        travel = track.height - handle_h
        ratio = map_screen.scroll_state("army_panel").value / map_screen.scroll_state("army_panel").limit
        handle = pygame.Rect(track.x, track.y + int(travel * ratio), track.width, handle_h)
        ui_elements.draw_slider(surface, track, handle)
