"""Show the map on each recorded turn, for the Timelapse and History menus.

Timelapse plays the turns and exports them as a video. History opens on the
latest turn, so a player sees the map before returning to a turn.
"""

import math

import pygame

import data.constants as c
from data import queries
from data.io import video_export
from data.platform import LoadingSteps
from screens.game import map_input
from ui.dialogs import file_exchange
from ui.navigation import screen_runner
from ui.navigation.screen import Screen
from ui.rendering import front_numbers, timelapse
from ui.rendering.font_manager import fonts
from ui.sound_effects import play_ui_sound
from ui.widgets.text_utils import wrap_text, wrap_text_compact
from ui.widgets.ui_elements import (OVERLAY_BUTTON_GAP, OVERLAY_BUTTON_SIZE, OVERLAY_BUTTON_TOP, Button, Slider,
                                    TextField, draw_pixel_panel, make_back_button, make_overlay_buttons,
                                    make_toggle_button)

# ==========================================
# LAYOUT
# ==========================================

MARGIN = 24
#: The picture has the shape of the video, so it shows exactly what an export shows.
VIEW_RECT = pygame.Rect(MARGIN, 76, 960, 540)
VIEW_COLOR = (15, 17, 22)
VIEW_BORDER = 4
#: The lines of a title fill the space above the picture. A longer title gets smaller text, down to this size.
TITLE_HEIGHT = 64
MIN_TITLE_SIZE = 14
# The slider label starts 25 pixels above the track.
SLIDER_Y = VIEW_RECT.bottom + 44
COLUMN_X = VIEW_RECT.right + MARGIN
COLUMN_WIDTH = c.SCREEN_WIDTH - MARGIN - COLUMN_X
CONTROL_HEIGHT = 44
CONTROL_GAP = 10
#: The options of the Timelapse menu are thinner than its other buttons.
OPTION_HEIGHT = 30
OPTION_GAP = 4
STEP_WIDTH = 50
FIELD_SIZE = (112, 34)
# History has only one row of controls below its picture, so the picture is larger.
HISTORY_ROW_Y = c.SCREEN_HEIGHT - 16 - CONTROL_HEIGHT
HISTORY_VIEW = pygame.Rect(MARGIN, VIEW_RECT.y, c.SCREEN_WIDTH - 2 * MARGIN, HISTORY_ROW_Y - 24 - VIEW_RECT.y)
#: Factions and Names, to the left of the Settings and Music buttons.
NAMES_RECT = pygame.Rect(0, OVERLAY_BUTTON_TOP, 120, OVERLAY_BUTTON_SIZE[1])
NAMES_RECT.right = c.SCREEN_WIDTH - MARGIN - 2 * (OVERLAY_BUTTON_SIZE[0] + OVERLAY_BUTTON_GAP)
FACTIONS_RECT = NAMES_RECT.move(-NAMES_RECT.width - OVERLAY_BUTTON_GAP, 0)
#: Turn, Date, and Time, to the right of the Back button of the Timelapse menu.
TURN_RECT = pygame.Rect(c.BACK_BTN_TOPLEFT[0] + c.SIZES["small"][0] + OVERLAY_BUTTON_GAP, OVERLAY_BUTTON_TOP, 90, OVERLAY_BUTTON_SIZE[1])
DATE_RECT = TURN_RECT.move(TURN_RECT.width + OVERLAY_BUTTON_GAP, 0)
TIME_RECT = DATE_RECT.move(DATE_RECT.width + OVERLAY_BUTTON_GAP, 0)

# ==========================================
# PLAYBACK
# ==========================================

#: The time that each turn takes, in the preview and in the exported video.
DEFAULT_TURN_SECONDS = 1.0
MIN_TURN_SECONDS, MAX_TURN_SECONDS = 0.01, 600
#: The longest and the default time that frontline numbers and the glow take to appear or disappear, and the steps of its slider, in seconds.
MAX_FRONT_FADE = 2
DEFAULT_FRONT_FADE = 0.1
FRONT_FADE_STEP = 0.1
#: The most turns that a front can last and still have no numbers.
MAX_SHORT_TURNS = 9
#: The limits of the soldiers that a frontline number shows for each manpower.
MIN_SOLDIERS_PER_MANPOWER, MAX_SOLDIERS_PER_MANPOWER = 0.01, 1000
#: One turn is a picture, not a timelapse.
MIN_TURNS = 2


def number_text(number):
    """Show a number without zeros at its end."""
    return f"{number:.2f}".rstrip("0").rstrip(".")


def typed_number(text, smallest, largest):
    """Return a typed number inside these limits, or None for other text."""
    try:
        number = float(text)
    except ValueError:
        return None
    return max(smallest, min(number, largest)) if math.isfinite(number) else None


def length_text(seconds):
    """Show a video length as minutes and seconds."""
    minutes, seconds = divmod(math.ceil(seconds), 60)
    return f"{minutes}:{seconds:02}"


class TurnViewer(Screen):
    """Show recorded turns on a map with a slider. TimelapseScreen and HistoryScreen add their own controls.

    A subclass sets the places of the shared controls. SLIDER is the left end, top, and width of the track.
    controller opens Settings and Music over this screen.
    """

    menu_name = ""
    #: The title is centered, so it needs the same space on both sides.
    title_max_width = 2 * (FACTIONS_RECT.left - CONTROL_GAP) - c.SCREEN_WIDTH
    VIEW = SLIDER = BACK_STEP = NEXT_STEP = None
    #: Show only recorded turns, without the scenes between them.
    snap_turns = True

    def __init__(self, turn_map, name, *, position=0, controller=None):
        super().__init__()
        self.bg_color = (25, 28, 35)
        self.turn_map = turn_map
        self.name = name
        self.title_font, self.title_lines = self.fit_title()
        # The time in the recorded turns. 2.5 is halfway between the third and the fourth turn.
        self.position = position
        self.show_names = False
        # The factions map instead of the political map.
        self.show_factions = False
        self.preview = None
        self.preview_key = None
        self.controller = controller
        self.map_rect = pygame.Rect(self.VIEW.topleft, timelapse.map_size(self.VIEW.size))
        turn_map.open_camera(self.map_rect)
        self.slider = Slider(*self.SLIDER, self.turn_text(), self.position,
                             self.drag_to, visual_max=max(1, self.last_index), allowed_max=max(1, self.last_index),
                             click_track=True)

    def get_title(self):
        return f"{self.menu_name}: {self.name}" if self.name else self.menu_name

    def fit_title(self):
        """Return the font and the lines of the title. More lines come before smaller text."""
        for size in range(fonts.presets[self.title_preset]["size"], MIN_TITLE_SIZE - 1, -1):
            font = fonts.get_size(size)
            max_lines = TITLE_HEIGHT // font.get_height()
            lines = wrap_text_compact(self.get_title(), font, self.title_max_width)
            if len(lines) <= max_lines:
                return font, lines
        return font, wrap_text(self.get_title(), font, self.title_max_width, max_lines=max_lines, ellipsis=c.ELLIPSIS)

    def draw_title(self, surface):
        """Draw the last line at the place of a title with one line, and the other lines above it."""
        bottom = self.title_y + fonts.get(self.title_preset).get_height()
        for line in reversed(self.title_lines):
            picture = self.title_font.render(line, True, c.COLOR_WHITE)
            rect = surface.blit(picture, picture.get_rect(midbottom=(c.SCREEN_WIDTH // 2, bottom)))
            bottom = rect.top

    @property
    def last_index(self):
        return len(self.turn_map) - 1

    @property
    def index(self):
        """The recorded turn at the shown time."""
        return int(self.position)

    def turn_text(self):
        return f"Turn: {self.turn_map.turn_number(self.index)} / {self.turn_map.turn_number(self.last_index)}"

    def refresh_ui(self):
        self.back_step = Button(*self.BACK_STEP.topleft, self.BACK_STEP.size, "blue", "<", lambda: self.step(-1))
        self.next_step = Button(*self.NEXT_STEP.topleft, self.NEXT_STEP.size, "blue", ">", lambda: self.step(1))
        self.elements = [make_back_button(self.exit_screen), self.slider, self.back_step, self.next_step,
                         make_toggle_button(*FACTIONS_RECT.topleft, FACTIONS_RECT.size, "Factions", self.show_factions,
                                            self.toggle_factions, font_preset="button_small"),
                         make_toggle_button(*NAMES_RECT.topleft, NAMES_RECT.size, "Names", self.show_names,
                                            self.toggle_names, font_preset="button_small"),
                         *self.own_controls()]
        for button in make_overlay_buttons(c.SCREEN_WIDTH - MARGIN, self.open_overlay):
            if self.controller is None:
                # A menu preview in an editor has no running game to change.
                button.apply_state(enabled=False)
            self.elements.append(button)
        self.update_controls()

    def own_controls(self):
        """Return the controls that only this menu has."""
        raise NotImplementedError

    def update_controls(self):
        """Update the controls in place. New buttons would lose a press while the turns play."""
        self.back_step.apply_state(enabled=self.position > 0, color="blue")
        self.next_step.apply_state(enabled=self.position < self.last_index, color="blue")

    def show_position(self, position):
        position = max(0, min(position, self.last_index))
        self.position = int(position) if self.snap_turns else position
        self.slider.text = self.turn_text()
        if not self.slider.dragging:
            self.slider.set_value(self.position)
        self.update_controls()

    def drag_to(self, value):
        self.show_position(round(value) if self.snap_turns else value)
        if self.snap_turns:
            # The handle also stops only at turns.
            self.slider.set_value(self.position)

    def step(self, change):
        """Go to the recorded turn before or after the shown time."""
        self.show_position(math.floor(self.position) + 1 if change > 0 else math.ceil(self.position) - 1)

    def toggle_names(self):
        self.show_names = not self.show_names
        self.refresh_ui()

    def toggle_factions(self):
        self.show_factions = not self.show_factions
        self.refresh_ui()

    def update(self):
        self.turn_map.update_camera()

    # ------------------------------------------------------------------ #
    #                               CAMERA                                #
    # ------------------------------------------------------------------ #

    def touch_map_at(self, position):
        return self.turn_map if self.map_rect.collidepoint(position) else None

    def additional_events(self, event):
        on_ui = not self.map_rect.collidepoint(getattr(event, "pos", None) or pygame.mouse.get_pos())
        if event.type == pygame.KEYDOWN and self.listening_for or event.type == pygame.MOUSEWHEEL and on_ui:
            return
        camera = self.turn_map.camera
        camera.handle_input(event, self.turn_map, on_ui, pan_buttons=map_input.mouse_buttons_for_map_panning())
        if event.type == pygame.MOUSEBUTTONUP:
            camera.finish_pan_drag(event.button)

    def finish_exit(self):
        self.turn_map.close()
        super().finish_exit()

    def open_overlay(self, state):
        """Open Settings or Music. Back returns to the same time and view."""
        look = c.OCEAN_DARK_BLUE, c.SHOW_PROVINCE_GAPS

        def closed():
            if (c.OCEAN_DARK_BLUE, c.SHOW_PROVINCE_GAPS) != look:
                self.turn_map.clear_pictures()
                self.preview_key = None
            if state == "SETTINGS":
                # The game map uses the same shading caches as the worker of the timelapse.
                with self.turn_map.turn_lock:
                    # The screen under the timelapse can show a setting that changed.
                    self.controller.active_state.on_enter(self.controller, self.controller.states[state])

        screen_runner.open_state_over(self.controller, state, self, closed)

    # ------------------------------------------------------------------ #
    #                              DRAWING                                #
    # ------------------------------------------------------------------ #

    def picture_options(self):
        """The options of TimelapseMap.frame after the size."""
        return self.turn_map.shown_area(), self.show_names, self.show_factions

    def update_preview(self):
        """Draw a picture only when it changes."""
        key = self.position, self.VIEW.size, *self.picture_options()
        if key != self.preview_key:
            self.preview = self.turn_map.frame(*key)
            self.preview_key = key

    def additional_draw(self, surface):
        self.update_preview()
        draw_pixel_panel(surface, self.VIEW.inflate(2 * VIEW_BORDER, 2 * VIEW_BORDER), VIEW_COLOR, recessed=True)
        surface.blit(self.preview, self.VIEW)


class HistoryScreen(TurnViewer):
    """Show each recorded turn exactly, and return to one. on_load receives its turn number."""

    menu_name = "History"
    VIEW = HISTORY_VIEW
    BACK_STEP = pygame.Rect(MARGIN, HISTORY_ROW_Y, STEP_WIDTH, CONTROL_HEIGHT)
    LOAD = pygame.Rect(COLUMN_X, HISTORY_ROW_Y, COLUMN_WIDTH, CONTROL_HEIGHT)
    NEXT_STEP = BACK_STEP.move(LOAD.left - CONTROL_GAP - BACK_STEP.right, 0)
    SLIDER = (BACK_STEP.right + 2 * CONTROL_GAP, BACK_STEP.centery - 10,
              NEXT_STEP.left - BACK_STEP.right - 4 * CONTROL_GAP)

    def __init__(self, turn_map, name, on_load, *, controller=None):
        super().__init__(turn_map, name, position=len(turn_map) - 1, controller=controller)
        self.on_load = on_load
        self.refresh_ui()

    def own_controls(self):
        return [Button(*self.LOAD.topleft, self.LOAD.size, "purple", "Load This Turn", self.load_turn)]

    def load_turn(self):
        self.on_load(self.turn_map.turn_number(self.index))
        self.exit_screen()


class TimelapseScreen(TurnViewer):
    """Play recorded turns and export them as a video.

    export_problem says why this device cannot export one. can_show_fronts is
    False if the frontline numbers would show troops that the player cannot see.
    """

    menu_name = "Timelapse"
    title_max_width = c.SCREEN_WIDTH - 2 * (TIME_RECT.right + CONTROL_GAP)
    VIEW = VIEW_RECT
    SLIDER = VIEW_RECT.x, SLIDER_Y, VIEW_RECT.width
    BACK_STEP = pygame.Rect(COLUMN_X, VIEW_RECT.y, STEP_WIDTH, CONTROL_HEIGHT)
    NEXT_STEP = BACK_STEP.move(COLUMN_WIDTH - STEP_WIDTH, 0)
    SECONDS = pygame.Rect((COLUMN_X + COLUMN_WIDTH - FIELD_SIZE[0], BACK_STEP.bottom + CONTROL_GAP), FIELD_SIZE)
    # Its label is long, so the field is narrow.
    SOLDIERS = pygame.Rect(COLUMN_X + COLUMN_WIDTH - 70, SECONDS.bottom + CONTROL_GAP, 70, FIELD_SIZE[1])
    OPTIONS_Y = SOLDIERS.bottom + CONTROL_GAP
    # The label of each slider is above its track, and Export Video is below them.
    FADE = COLUMN_X + CONTROL_GAP, VIEW_RECT.bottom - CONTROL_HEIGHT - 36, COLUMN_WIDTH - 2 * CONTROL_GAP
    SHORT = FADE[0], FADE[1] - 52, FADE[2]

    def __init__(self, turn_map, name, *, export_problem=None, can_show_fronts=True, controller=None):
        super().__init__(turn_map, name, controller=controller)
        self.turn_seconds = DEFAULT_TURN_SECONDS
        # The parts of the caption below the map.
        self.show_turn = self.show_date = True
        self.show_time = False
        self.video_size = next(iter(timelapse.VIDEO_SIZES))
        # Borders speed up and slow down over several turns, without a stop at each turn.
        self.smooth_border_changes = False
        # Land from peace deals, releases, and other events changes at once instead of moving its border.
        self.instant_event_transfers = True
        # A fiery glow along the borders between countries at war.
        self.frontline_glow = False
        # The soldiers on each side of a frontline.
        self.frontline_numbers = False
        # The flags of the countries beside these numbers.
        self.frontline_flags = False
        # No number for a side with 0 soldiers.
        self.hide_empty_sides = False
        # No numbers for a front that lasts at most this many turns. The picture uses the second value.
        self.short_turns = self.shown_short_turns = front_numbers.SHORT_TURNS
        self.short_slider = Slider(*self.SHORT, self.short_text(), self.short_turns, self.drag_short,
                                   visual_max=MAX_SHORT_TURNS, allowed_max=MAX_SHORT_TURNS, click_track=True)
        self.short_slider.show_value_when_disabled = True
        self.can_show_fronts = can_show_fronts
        # The seconds that these numbers and the glow take to appear or disappear.
        self.front_fade = DEFAULT_FRONT_FADE
        self.fade_slider = Slider(*self.FADE, self.fade_text(), self.front_fade, self.drag_fade,
                                  visual_max=MAX_FRONT_FADE, allowed_max=MAX_FRONT_FADE, click_track=True)
        self.fade_slider.show_value_when_disabled = True
        self.snap_turns = False
        self.playing = False
        self.play_started = 0
        self.play_position = 0
        self.export_problem = export_problem
        self.seconds_field = TextField(*self.SECONDS, number_text(self.turn_seconds), max_length=6,
                                       label="Seconds per Turn", on_change=self.type_seconds)
        # The soldiers that the frontline numbers show for each manpower. The picture uses the second value.
        self.soldiers_per_manpower = self.shown_soldiers_per_manpower = queries.SOLDIERS_PER_MANPOWER
        self.soldiers_field = TextField(*self.SOLDIERS, number_text(self.soldiers_per_manpower), max_length=5,
                                        label="Soldiers per Manpower", on_change=self.type_soldiers)
        self.refresh_ui()

    def get_title(self):
        """The name of the save. A running game has no name."""
        return self.name or self.menu_name

    @property
    def listening_for(self):
        return self.seconds_field.active or self.soldiers_field.active

    def make_option(self, y, label, is_on, on_click, enabled=True):
        button = make_toggle_button(COLUMN_X, y, (COLUMN_WIDTH, OPTION_HEIGHT), label, is_on, on_click, font_preset="button_small")
        if not enabled:
            button.apply_state(enabled=False)
        return button

    def own_controls(self):
        play_x = self.BACK_STEP.right + CONTROL_GAP
        self.play_button = Button(play_x, self.BACK_STEP.y, (self.NEXT_STEP.left - CONTROL_GAP - play_x, CONTROL_HEIGHT),
                                  "green", "Play", self.toggle_play)
        controls = [self.play_button, self.seconds_field, self.soldiers_field]
        for rect, label, is_on, on_click in ((TURN_RECT, "Turn", self.show_turn, self.toggle_turn),
                                             (DATE_RECT, "Date", self.show_date, self.toggle_date),
                                             (TIME_RECT, "Time", self.show_time, self.toggle_time)):
            controls.append(make_toggle_button(*rect.topleft, rect.size, label, is_on, on_click, font_preset="button_small"))
        y = self.OPTIONS_Y
        if len(timelapse.VIDEO_SIZES) > 1:
            controls.append(Button(COLUMN_X, y, (COLUMN_WIDTH, OPTION_HEIGHT), "blue", f"Resolution: {self.video_size}",
                                   self.next_video_size, font_preset="button_small"))
            y += OPTION_HEIGHT + OPTION_GAP
        shows_fronts = self.can_show_fronts and self.frontline_numbers
        for label, is_on, on_click, enabled in (
                ("Instant Event Transfers", self.instant_event_transfers, self.toggle_instant_events, True),
                ("Smooth Border Changes", self.smooth_border_changes, self.toggle_smooth, True),
                ("Frontline Glow", self.frontline_glow, self.toggle_glow, True),
                ("Frontline Numbers", self.frontline_numbers, self.toggle_fronts, self.can_show_fronts),
                ("Frontline Flags", self.frontline_flags, self.toggle_flags, shows_fronts),
                ("Hide Empty Sides", self.hide_empty_sides, self.toggle_empty_sides, shows_fronts)):
            controls.append(self.make_option(y, label, is_on, on_click, enabled))
            y += OPTION_HEIGHT + OPTION_GAP
        self.short_slider.disabled = self.soldiers_field.disabled = not shows_fronts
        self.fade_slider.disabled = not (shows_fronts or self.frontline_glow)
        export = Button(COLUMN_X, VIEW_RECT.bottom - CONTROL_HEIGHT, (COLUMN_WIDTH, CONTROL_HEIGHT), "purple", "Export Video",
                        self.export_video)
        export.apply_state(enabled=self.export_problem is None, color="purple")
        # Snap to Turns belongs to the slider, so it is beside the track.
        snap = self.make_option(self.slider.rect.centery - OPTION_HEIGHT // 2, "Snap to Turns", self.snap_turns, self.toggle_snap)
        return [*controls, self.short_slider, self.fade_slider, export, snap]

    def update_controls(self):
        super().update_controls()
        self.play_button.text = "Pause" if self.playing else "Play"
        self.play_button.apply_state(enabled=self.last_index > 0, color="orange" if self.playing else "green")

    # ------------------------------------------------------------------ #
    #                              PLAYBACK                               #
    # ------------------------------------------------------------------ #

    def drag_to(self, value):
        self.playing = False
        super().drag_to(value)

    def step(self, change):
        self.playing = False
        super().step(change)

    def start_clock(self):
        """Count from the shown time, so a speed change does not jump."""
        self.play_started = pygame.time.get_ticks()
        self.play_position = self.position

    def toggle_play(self):
        self.playing = not self.playing
        if self.playing and self.position == self.last_index:
            self.show_position(0)
        self.start_clock()
        self.update_controls()

    def type_seconds(self, text):
        """Use a typed number at once. Other text keeps the earlier speed."""
        seconds = typed_number(text, MIN_TURN_SECONDS, MAX_TURN_SECONDS)
        if seconds is not None:
            self.turn_seconds = seconds
            self.start_clock()

    def type_soldiers(self, text):
        """Keep a typed number. Other text keeps the earlier one."""
        soldiers = typed_number(text, MIN_SOLDIERS_PER_MANPOWER, MAX_SOLDIERS_PER_MANPOWER)
        if soldiers is not None:
            self.soldiers_per_manpower = soldiers

    def toggle_turn(self):
        self.show_turn = not self.show_turn
        self.refresh_ui()

    def toggle_date(self):
        self.show_date = not self.show_date
        self.refresh_ui()

    def toggle_time(self):
        self.show_time = not self.show_time
        self.refresh_ui()

    def toggle_smooth(self):
        self.smooth_border_changes = not self.smooth_border_changes
        self.refresh_ui()

    def toggle_instant_events(self):
        self.instant_event_transfers = not self.instant_event_transfers
        self.refresh_ui()

    def toggle_glow(self):
        self.frontline_glow = not self.frontline_glow
        self.refresh_ui()

    def toggle_fronts(self):
        self.frontline_numbers = not self.frontline_numbers
        self.refresh_ui()

    def fade_text(self):
        return f"Frontline Fade: {number_text(self.front_fade)} s"

    def drag_fade(self, value):
        self.front_fade = round(round(value / FRONT_FADE_STEP) * FRONT_FADE_STEP, 2)
        self.fade_slider.text = self.fade_text()
        self.fade_slider.set_value(self.front_fade)

    def short_text(self):
        return f"Hide Short Fronts: {self.short_turns} turn{'' if self.short_turns == 1 else 's'}"

    def drag_short(self, value):
        self.short_turns = round(value)
        self.short_slider.text = self.short_text()
        self.short_slider.set_value(self.short_turns)

    def toggle_flags(self):
        self.frontline_flags = not self.frontline_flags
        self.refresh_ui()

    def toggle_empty_sides(self):
        self.hide_empty_sides = not self.hide_empty_sides
        self.refresh_ui()

    def toggle_snap(self):
        self.snap_turns = not self.snap_turns
        self.show_position(self.position)
        self.start_clock()
        self.refresh_ui()

    def next_video_size(self):
        sizes = list(timelapse.VIDEO_SIZES)
        self.video_size = sizes[(sizes.index(self.video_size) + 1) % len(sizes)]
        self.refresh_ui()

    def update(self):
        super().update()
        if not self.short_slider.dragging:
            # A new value needs all fronts again, which takes too long for each value under the pointer.
            self.shown_short_turns = self.short_turns
        if not self.seconds_field.active and self.seconds_field.text != number_text(self.turn_seconds):
            # Show the speed in use after a player types something else.
            self.turn_seconds = float(number_text(self.turn_seconds))
            self.seconds_field.text = number_text(self.turn_seconds)
        if not self.soldiers_field.active:
            # A new value needs all fronts again, which takes too long for each typed character.
            self.soldiers_field.text = number_text(self.soldiers_per_manpower)
            self.soldiers_per_manpower = self.shown_soldiers_per_manpower = float(self.soldiers_field.text)
        if not self.playing:
            return
        elapsed = (pygame.time.get_ticks() - self.play_started) / 1000
        # A slow device skips pictures here, so the preview keeps the speed of the video.
        self.playing = self.play_position + elapsed / self.turn_seconds < self.last_index
        self.show_position(self.play_position + elapsed / self.turn_seconds)

    # ------------------------------------------------------------------ #
    #                              ACTIONS                                #
    # ------------------------------------------------------------------ #

    def handle_back_key(self):
        if self.listening_for:
            self.seconds_field.active = self.soldiers_field.active = False
        else:
            super().handle_back_key()

    def open_overlay(self, state):
        """The timelapse stays paused after Settings or Music closes."""
        self.playing = False
        self.update_controls()
        super().open_overlay(state)

    def video_seconds(self):
        """The video also shows the last turn for the time of one turn."""
        return len(self.turn_map) * self.turn_seconds

    def picture_options(self):
        """The options of TimelapseMap.frame after the size. Snap to Turns shows the turns exactly as recorded."""
        front_fade = 0 if self.snap_turns else self.front_fade / self.turn_seconds
        return (*super().picture_options(), self.smooth_border_changes and not self.snap_turns,
                self.instant_event_transfers, self.frontline_numbers, front_fade, self.frontline_flags,
                self.hide_empty_sides, self.frontline_glow, self.shown_short_turns,
                self.show_turn, self.show_date, self.show_time, self.shown_soldiers_per_manpower)

    def export_video(self):
        self.playing = False
        self.update_controls()
        file_name = file_exchange.export_file_name(f"{self.name} Timelapse", "Timelapse", ".mp4")
        # The viewer stays open behind the export, so keep the settings of this moment.
        size, options, snap_turns = timelapse.VIDEO_SIZES[self.video_size], self.picture_options(), self.snap_turns
        pictures_per_turn = self.turn_seconds * video_export.VIDEO_FPS
        count = max(1, round(self.video_seconds() * video_export.VIDEO_FPS))

        def draw(picture):
            position = picture / pictures_per_turn
            return self.turn_map.frame(int(position) if snap_turns else position, size, *options)

        file_exchange.export_file(file_name, lambda path: video_export.export_steps(path, count, size, draw),
                                  game_state=self)

    def additional_draw(self, surface):
        super().additional_draw(surface)
        text = fonts.get("normal").render(f"Video Length: {length_text(self.video_seconds())}", True, c.UI_TEXT_BRIGHT)
        # Below Export Video, which ends with the picture.
        surface.blit(text, (COLUMN_X, VIEW_RECT.bottom + CONTROL_GAP))
        if self.export_problem:
            text = fonts.get("small").render(self.export_problem, True, c.UI_TEXT_MUTED)
            surface.blit(text, text.get_rect(bottomright=(VIEW_RECT.right, SLIDER_Y - 8)))


def open_timelapse(read, name="", *, on_load=None, on_empty=None, map_screen=None, can_show_fronts=True, controller=None):
    """Read a TimelapseMap behind the loading bar, then show it.

    on_empty runs instead when fewer than the needed turns are recorded.
    History needs one turn, because a player can still return to it.
    map_screen is the running game under the viewer, if there is one.
    controller is the app, which has the Settings and Music screens.
    """
    status = "Loading History..."

    def steps():
        yield status
        turn_map = read()
        problem = None
        if on_load is None and turn_map.turns:
            problem = yield from video_export.problem_steps(next(iter(timelapse.VIDEO_SIZES.values())))
        return turn_map, problem

    def show(result):
        turn_map, problem = result
        if len(turn_map) < (MIN_TURNS if on_load is None else 1):
            on_empty(len(turn_map))
            return
        play_ui_sound("time_select")
        if on_load is None:
            screen = TimelapseScreen(turn_map, name, export_problem=problem, can_show_fronts=can_show_fronts,
                                     controller=controller)
        else:
            screen = HistoryScreen(turn_map, name, on_load, controller=controller)
        screen_runner.run_screen(screen, clear_hover_for=map_screen)

    screen_runner.run_loading(LoadingSteps(steps(), 1), status, on_done=show)


def open_live_timelapse(map_screen):
    """Open the timelapse of the running game over its map. A running game has no name."""
    # Fog of war hides foreign troops, so it also hides their numbers.
    sees_all_troops = queries.get_map_fog_visibility(map_screen)[0] is None
    open_timelapse(lambda: timelapse.live_timelapse(map_screen), map_screen=map_screen,
                   can_show_fronts=sees_all_troops, controller=map_screen.controller)
