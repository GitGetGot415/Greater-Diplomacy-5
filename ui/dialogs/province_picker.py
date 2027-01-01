"""Pick one or more provinces on the live scenario map."""

from copy import deepcopy

import pygame

import data.constants as c
from data import queries
from map_logic import scenario_options
from screens.game import map_input
from ui.navigation import screen_runner
from ui.navigation.screen import MapOverlayScreen
from ui.rendering import overlay_renderer
from ui.rendering.font_manager import fonts
from ui.widgets import text_utils
from ui.widgets.ui_elements import Button
from data.number_utils import count_label


class ProvincePickerScreen(MapOverlayScreen):
    overlay_alpha = 0
    CENTER_PANEL = False
    PANEL_SIZE = (540, 145)
    PANEL_TOP = 25
    SELECTION_MARKER_RADIUS = 7
    MIN_SELECTION_MARKER_PIXELS = 4

    def __init__(self, map_screen, initial_ids, *, multiple, include_water, allow_empty=True):
        panel = pygame.Rect(0, self.PANEL_TOP, *self.PANEL_SIZE)
        panel.centerx = c.SCREEN_WIDTH // 2
        super().__init__(map_screen, panel)
        self.multiple = multiple
        self.include_water = include_water
        self.allow_empty = multiple and allow_empty
        self.selected_ids = list(initial_ids) if multiple else list(initial_ids)[:1]
        self.result = None
        self._pick_pressed = False
        self.PANEL_TITLE = "Select Provinces" if multiple else "Select Province"
        self.confirm_button = Button(panel.left + 24, panel.bottom - 44,
                                     (c.SIZES["medium"][0], c.SIZES["small"][1]), "green", "Confirm",
                                     self.confirm, font_preset="normal")
        self.clear_button = Button(panel.centerx - 25, panel.bottom - 44, "small", "orange", "Clear",
                                   self.clear_selection, font_preset="normal")
        self.elements = [self.confirm_button, self.clear_button,
                         Button(panel.right - 136, panel.bottom - 44, "small", "red", "Cancel", self.exit_screen,
                                font_preset="normal", sound_kind="back")]
        self.refresh_selection()

    def refresh_selection(self):
        self.marked_ids = set(self.selected_ids)
        count = len(self.marked_ids)
        if self.multiple:
            label = f"{count_label(count, 'province')} selected"
        elif self.selected_ids:
            label = scenario_options.province_label(self.map_screen.world, self.selected_ids[0])
        else:
            label = "No province selected"
        font = fonts.get("normal")
        label = text_utils.fit_text(label, font, self.panel_rect.width - 48)
        self.selection_label = font.render(label, True, c.UI_TEXT_LIGHT)
        self.confirm_button.apply_state(enabled=self.allow_empty or bool(count))
        self.clear_button.apply_state(enabled=bool(count))

    def clear_selection(self):
        self.selected_ids.clear()
        self.refresh_selection()

    def select(self, province):
        if province is None:
            return
        province_id = province["id"]
        if self.multiple and province_id in self.marked_ids:
            self.selected_ids = [pid for pid in self.selected_ids if pid != province_id]
        elif self.include_water or not queries.is_water_province(province):
            if self.multiple:
                self.selected_ids.append(province_id)
            else:
                self.selected_ids = [province_id]
        else:
            return
        self.refresh_selection()

    def confirm(self):
        if self.allow_empty or self.selected_ids:
            self.result = tuple(self.selected_ids)
            self.exit_screen()

    def touch_map_at(self, position):
        if not self.is_over_ui(position):
            return self.map_screen

    def cancel_pointer_input(self):
        self._pick_pressed = False
        super().cancel_pointer_input()

    def additional_events(self, event):
        if self.done:
            return
        if event.type not in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
            super().additional_events(event)
            return
        on_ui = self.is_over_ui(event.pos)
        camera = self.map_screen.camera
        mobile = getattr(event, "mobile_touch", False)
        if not mobile:
            camera.handle_input(event, self.map_screen, on_ui, pan_buttons=map_input.mouse_buttons_for_map_panning())
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self._pick_pressed = not on_ui and not getattr(event, "mobile_drag", False)
        elif event.type == pygame.MOUSEBUTTONUP:
            dragged = not mobile and camera.finish_pan_drag(event.button)
            if event.button == 1:
                if self._pick_pressed and not on_ui and not dragged:
                    self.select(self.get_clicked_province(event.pos))
                self._pick_pressed = False

    def draw_content(self, surface):
        radius = max(self.SELECTION_MARKER_RADIUS, self.MIN_SELECTION_MARKER_PIXELS / self.map_screen.camera.zoom)
        for province_id in self.marked_ids:
            overlay_renderer.draw_map_highlight(surface, self.map_screen, province_id, c.COLOR_SUCCESS_GREEN,
                                                base_radius=radius)
        self.draw_panel(surface)
        surface.blit(self.selection_label, (self.panel_rect.left + 24, self.panel_rect.top + 58))


def pick_provinces(map_screen, on_result, *, initial_ids=(), multiple=False, include_water=False, allow_empty=True):
    """Return the chosen IDs on Confirm and None on Cancel."""
    picker = ProvincePickerScreen(map_screen, initial_ids, multiple=multiple, include_water=include_water, allow_empty=allow_empty)
    previous_camera = map_screen.camera
    map_screen.camera = deepcopy(previous_camera)

    def closed():
        map_screen.camera = previous_camera
        on_result(picker.result)

    screen_runner._run_pygame_sub_screen(map_screen, picker, on_done=closed)
