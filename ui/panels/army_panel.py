"""Top-right persistent army cards for the playable strategic map."""

import pygame

import data.constants as c
from data import queries
from screens.game.defense_area_screen import DefenseAreaScreen
from ui import sound_effects
from ui.background_styles import ARMY_BUTTON_STYLES
from ui.navigation import screen_runner
from ui.panels import map_top_right_layout
from ui.panels.army_editor import draw_emblem, open_army_editor
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils, ui_elements

TRAY_BG = (15, 22, 42, 225)
TRAY_CARD_SATURATION = 0.45
TRAY_CARD_DARKEN = 0.42
TRAY_SELECTED_LIGHTEN = 0.18
TRAY_BORDER_LIGHTEN = 0.35
ARMY_CARD_ACTION_TOP = 5
ARMY_CARD_COUNT_GAP = 3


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


def _edit_rect(card):
    return pygame.Rect(card.right - 47, card.y + ARMY_CARD_ACTION_TOP, 17, 17)


def _close_rect(card):
    return pygame.Rect(card.right - 25, card.y + ARMY_CARD_ACTION_TOP, 17, 17)


def _move_up_rect(card):
    return pygame.Rect(card.right - 91, card.y + 4, 17, 17)


def _move_down_rect(card):
    return pygame.Rect(card.right - 91, card.y + 23, 17, 17)


def _target_area_rect(card):
    """The target-area control sits between vertical reorder arrows and Edit."""
    return pygame.Rect(card.right - 69, card.y + ARMY_CARD_ACTION_TOP, 17, 17)


def _open_target_area(map_screen, army):
    """Open an editable map picker without allowing submitted turns to mutate."""
    if army["id"] == c.UNASSIGNED_ARMY_ID:
        return
    if not map_screen.can_select_map_units():
        map_screen.show_feedback("Turn submitted or unavailable; unsubmit to edit target areas.")
        return
    screen_runner._run_pygame_sub_screen(map_screen, DefenseAreaScreen(map_screen, army["id"]))


def _visible(map_screen, orders_screen=None):
    """Return whether the army tray may occupy the current map workspace."""
    if orders_screen is not None and orders_screen.battle_screen is not None:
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
    map_screen.invalidate_map_presentation_cache(orders_only=True)


def _armies(map_screen, orders_screen=None):
    if not _visible(map_screen, orders_screen):
        return []
    armies = queries.get_armies(map_screen.session.player_country, map_screen.world.nation_data,
                               map_screen.world.map_data)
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
    return (orders_screen is not None and not orders_screen.read_only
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
    if orders_screen is not None and orders_screen.battle_screen is not None:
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
            open_army_editor(map_screen, army, orders_screen.refresh_ui if orders_screen is not None else None)
        else:
            map_screen.select_army(army["id"], open_orders=orders_screen is None)
            if orders_screen is not None:
                orders_screen.refresh_ui()
        return True
    return True


def draw(map_screen, surface, orders_screen=None, selected_ids=None):
    if orders_screen is not None and orders_screen.battle_screen is not None:
        return
    show_create = orders_screen is not None
    tray, armies = _layout(map_screen, show_create=show_create, orders_screen=orders_screen)
    if not armies and not show_create:
        return
    ui_elements.draw_pixel_panel(surface, tray, TRAY_BG, (100, 145, 215))
    title_font, text_font = fonts.get("tiny"), fonts.get("tiny")
    title = title_font.render("Armies", True, (185, 215, 255))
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
            draw_emblem(surface, army, (rect.x + 21, rect.centery), 25)
        has_emblem = bool(army.get("symbol") or army.get("custom_symbol"))
        text_x = rect.x + (39 if has_emblem else 9)
        name_text = army["name"]
        count_text = f"{len(army.get('unit_ids', []))} units"
        if not unassigned:
            text_width = _move_up_rect(rect).left - text_x - 4
            name_text = text_utils.fit_text(name_text, text_font, text_width)
        general = None if unassigned else army.get("general")
        if general:
            general_name = text_font.render(text_utils.fit_text(general["name"], text_font, text_width), True, (205, 220, 235))
            surface.blit(general_name, (text_x, rect.y + 23))
        name = text_font.render(name_text, True, (245, 245, 250))
        count = text_font.render(count_text, True, (205, 220, 235))
        surface.blit(name, (text_x, rect.y + 6))
        if unassigned:
            surface.blit(count, (text_x, rect.y + 23))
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
        count_position = ((target_area_rect.left + close_rect.right) // 2, target_area_rect.bottom + ARMY_CARD_COUNT_GAP)
        surface.blit(count, count.get_rect(midtop=count_position))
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
