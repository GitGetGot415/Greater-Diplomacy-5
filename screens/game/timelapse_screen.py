"""Show the map on each recorded turn, for the Timelapse and History menus.

Timelapse plays the turns and exports them as a video. History opens the same
view on the latest turn, so a player sees the map before returning to a turn.
"""

import pygame

import data.constants as c
from data.io import video_export
from data.platform import LoadingSteps
from ui.dialogs import file_exchange
from ui.navigation import screen_runner
from ui.navigation.screen import Screen
from ui.rendering import timelapse
from ui.rendering.font_manager import fonts
from ui.sound_effects import play_ui_sound
from ui.widgets.text_utils import fit_text
from ui.widgets.ui_elements import Button, Slider, draw_pixel_panel, make_back_button, make_toggle_button

# ==========================================
# LAYOUT
# ==========================================

MARGIN = 24
VIEW_RECT = pygame.Rect(MARGIN, 76, c.SCREEN_WIDTH - 2 * MARGIN, 500)
VIEW_COLOR = (15, 17, 22)
# The slider label starts 25 pixels above the track.
SLIDER_Y = VIEW_RECT.bottom + 36
CONTROLS_Y = c.SCREEN_HEIGHT - 64
CONTROL_HEIGHT = 44
CONTROL_GAP = 10
STEP_WIDTH = 50
PLAY_WIDTH = 120
OPTION_WIDTH = 190
FINISH_WIDTH = 220
TITLE_MAX_WIDTH = c.SCREEN_WIDTH - 2 * 150

# ==========================================
# PLAYBACK
# ==========================================

#: Turns shown each second, in the preview and in the exported video.
SPEEDS = (1, 2, 5, 10, 15)
DEFAULT_SPEED = 5
#: One turn is a picture, not a timelapse.
MIN_TURNS = 2


class TimelapseScreen(Screen):
    """Play recorded turns, or step through them.

    on_load receives a turn number and makes this the History menu.
    Without it, this is the Timelapse menu, which exports a video.
    export_problem says why this device cannot export one.
    """

    def __init__(self, turn_map, name, *, on_load=None, export_problem=None):
        super().__init__()
        self.bg_color = (25, 28, 35)
        self.turn_map = turn_map
        self.name = name
        self.on_load = on_load
        title = "Timelapse" if on_load is None else "History"
        self.title = fit_text(f"{title}: {name}" if name else title, fonts.get(self.title_preset), TITLE_MAX_WIDTH)
        self.index = 0 if on_load is None else self.last_index
        self.speed = DEFAULT_SPEED
        self.show_names = True
        self.playing = False
        self.play_started = 0
        self.play_index = 0
        self.preview = None
        self.preview_key = None
        self.export_problem = export_problem
        self.slider = Slider(VIEW_RECT.x, SLIDER_Y, VIEW_RECT.width, self.turn_text(), self.index,
                             self.drag_to, visual_max=max(1, self.last_index), allowed_max=max(1, self.last_index),
                             click_track=True)
        self.refresh_ui()

    @property
    def last_index(self):
        return len(self.turn_map) - 1

    def turn_text(self):
        return f"Turn: {self.turn_map.turn_number(self.index)} / {self.turn_map.turn_number(self.last_index)}"

    def refresh_ui(self):
        x = MARGIN
        controls = []
        for width, build in (
                (STEP_WIDTH, lambda *place: Button(*place, "blue", "<", lambda: self.step(-1))),
                (PLAY_WIDTH, lambda *place: Button(*place, "green", "Play", self.toggle_play)),
                (STEP_WIDTH, lambda *place: Button(*place, "blue", ">", lambda: self.step(1))),
                (OPTION_WIDTH, lambda *place: Button(*place, "blue", "", self.next_speed, font_preset="button_small")),
                (OPTION_WIDTH, lambda *place: make_toggle_button(
                    *place, "Country Names", self.show_names, self.toggle_names, font_preset="button_small"))):
            controls.append(build(x, CONTROLS_Y, (width, CONTROL_HEIGHT)))
            x += width + CONTROL_GAP
        self.back_step, self.play_button, self.next_step, self.speed_button, _names = controls
        label, callback = (("Export Video", self.export_video) if self.on_load is None
                           else ("Load This Turn", self.load_turn))
        finish = Button(c.SCREEN_WIDTH - MARGIN - FINISH_WIDTH, CONTROLS_Y, (FINISH_WIDTH, CONTROL_HEIGHT),
                        "purple", label, callback)
        finish.apply_state(enabled=self.export_problem is None, color="purple")
        self.elements = [make_back_button(self.exit_screen), self.slider, *controls, finish]
        self.update_controls()

    def update_controls(self):
        """Update the controls in place. New buttons would lose a press while the turns play."""
        self.back_step.apply_state(enabled=self.index > 0, color="blue")
        self.next_step.apply_state(enabled=self.index < self.last_index, color="blue")
        self.play_button.text = "Pause" if self.playing else "Play"
        self.play_button.apply_state(enabled=self.last_index > 0, color="orange" if self.playing else "green")
        self.speed_button.text = f"Speed: {self.speed} {'Turn' if self.speed == 1 else 'Turns'}/s"

    # ------------------------------------------------------------------ #
    #                              PLAYBACK                               #
    # ------------------------------------------------------------------ #

    def show_index(self, index):
        self.index = max(0, min(index, self.last_index))
        self.slider.text = self.turn_text()
        if not self.slider.dragging:
            self.slider.set_value(self.index)
        self.update_controls()

    def drag_to(self, value):
        self.playing = False
        self.show_index(round(value))

    def step(self, change):
        self.playing = False
        self.show_index(self.index + change)

    def start_clock(self):
        """Count turns from the shown one, so a speed change does not jump."""
        self.play_started = pygame.time.get_ticks()
        self.play_index = self.index

    def toggle_play(self):
        self.playing = not self.playing
        if self.playing and self.index == self.last_index:
            self.show_index(0)
        self.start_clock()
        self.update_controls()

    def next_speed(self):
        self.speed = SPEEDS[(SPEEDS.index(self.speed) + 1) % len(SPEEDS)]
        self.start_clock()
        self.update_controls()

    def toggle_names(self):
        self.show_names = not self.show_names
        self.refresh_ui()

    def update(self):
        if not self.playing:
            return
        elapsed = pygame.time.get_ticks() - self.play_started
        # A slow device skips turns here, so the preview keeps the speed of the video.
        index = min(self.play_index + elapsed * self.speed // 1000, self.last_index)
        if index == self.last_index:
            self.playing = False
            self.show_index(index)
        elif index != self.index:
            self.show_index(index)

    # ------------------------------------------------------------------ #
    #                              ACTIONS                                #
    # ------------------------------------------------------------------ #

    def load_turn(self):
        self.on_load(self.turn_map.turn_number(self.index))
        self.exit_screen()

    def export_video(self):
        self.playing = False
        self.update_controls()
        file_name = file_exchange.export_file_name(f"{self.name} Timelapse", "Timelapse", ".mp4")

        def produce(path):
            return video_export.export_steps(
                path, len(self.turn_map), self.turn_map.frame_size, self.speed,
                lambda index: self.turn_map.frame(index, self.show_names))

        file_exchange.export_file(file_name, produce, game_state=self)

    # ------------------------------------------------------------------ #
    #                              DRAWING                                #
    # ------------------------------------------------------------------ #

    def update_preview(self):
        """Draw the shown turn once. A drag can pass many turns between two frames."""
        key = self.index, self.show_names
        if key == self.preview_key:
            return
        frame = self.turn_map.frame(*key)
        width, height = frame.get_size()
        scale = min(VIEW_RECT.width / width, VIEW_RECT.height / height)
        self.preview = pygame.transform.smoothscale(frame, (int(width * scale), int(height * scale)))
        self.preview_key = key

    def additional_draw(self, surface):
        self.update_preview()
        draw_pixel_panel(surface, VIEW_RECT, VIEW_COLOR, recessed=True)
        surface.blit(self.preview, self.preview.get_rect(center=VIEW_RECT.center))
        if self.export_problem:
            text = fonts.get("small").render(self.export_problem, True, c.UI_TEXT_MUTED)
            surface.blit(text, text.get_rect(bottomright=(VIEW_RECT.right, SLIDER_Y - 8)))


def open_timelapse(read, name="", *, on_load=None, on_empty=None, map_screen=None):
    """Read a TimelapseMap behind the loading bar, then show it.

    on_empty runs instead when fewer than the needed turns are recorded.
    History needs one turn, because a player can still return to it.
    map_screen is the running game under the viewer, if there is one.
    """
    status = "Loading History..."

    def steps():
        yield status
        turn_map = read()
        problem = None
        if on_load is None and turn_map.turns:
            problem = yield from video_export.problem_steps(turn_map.frame_size, DEFAULT_SPEED)
        return turn_map, problem

    def show(result):
        turn_map, problem = result
        if len(turn_map) < (MIN_TURNS if on_load is None else 1):
            on_empty(len(turn_map))
            return
        play_ui_sound("time_select")
        screen_runner.run_screen(TimelapseScreen(turn_map, name, on_load=on_load, export_problem=problem),
                                 clear_hover_for=map_screen)

    screen_runner.run_loading(LoadingSteps(steps(), 1), status, on_done=show)


def open_live_timelapse(map_screen):
    """Open the timelapse of the running game over its map. A running game has no name."""
    open_timelapse(lambda: timelapse.live_timelapse(map_screen), map_screen=map_screen)
