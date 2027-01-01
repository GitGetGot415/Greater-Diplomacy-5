import pygame
import os
from data import queries
from data.io import settings_schema, standalone_game
from ui.widgets import ui_elements
from ui import sound_effects
from ui.navigation.screen import Screen, ScreenLayer
from ui.navigation.modal_screen import ModalScreen
from ui.navigation.screen_runner import _run_pygame_sub_screen
from ui.background_styles import MUSIC_PANEL_STYLES
from ui.widgets.scroll_panes import ScrollPanes
from ui.widgets.text_utils import fit_text
from ui.widgets.ui_elements import Button, Slider, make_back_button, make_choice_button, make_info_button
from ui.rendering.font_manager import fonts
import data.constants as c
from beepbox_audio import source_seconds_from_timeline, timeline_seconds_from_source

from ui import dialogs
from ui.dialogs import pickers
from data.platform import downloads_dir
# ==========================================
# LAYOUT
# ==========================================

MUSIC_SCROLLBAR_WIDTH = 20
# Albums sit in a grid of ALBUM_COLUMNS tiles; the left pane is sized to hold it.
ALBUM_COLUMNS = 2
# Album folder names shown first, in this order. Names with no matching folder
# are skipped. Every other album follows, sorted A to Z.
ALBUM_ORDER = ["Greater Diplomacy 5", "Greater Diplomacy 4", "Greater Diplomacy 3", "Greater Diplomacy 2", "Greater Diplomacy 1", "Experimental"]
# The tile that makes a new album is always the last tile, after every album.
NEW_ALBUM_LABEL = "+ New Album"
ALBUM_DELETE_BUTTON_SIZE = (22, 22)
# How far the delete button sticks out past the tile's top-right corner.
ALBUM_DELETE_OVERHANG = 6
ALBUM_MARGIN = 20
ADD_SONG_LABEL = "+ Add Song"
# Sits inside the top-right corner of a song button. Songs are only 2px apart,
# so unlike the album button it cannot stick out.
SONG_DELETE_BUTTON_SIZE = (18, 18)
SONG_FILE_EXTENSIONS = list(c.MUSIC_AUDIO_EXTENSIONS) + [".json"]
ALBUM_GAP = 10
ALBUM_TILE_SIZE = (140, 170)
ALBUM_TEXT_TILE_SIZE = (140, 50)
# Tiles without a cover stack up to this many per slot.
ALBUM_MAX_TEXT_STACK = 3
# Every cover is stretched to this size so all tiles look alike.
ALBUM_COVER_SIZE = (120, 120)
ALBUM_COVER_BOTTOM_MARGIN = 10
MUSIC_LEFT_PANE_W = (ALBUM_MARGIN + ALBUM_COLUMNS * ALBUM_TILE_SIZE[0] + (ALBUM_COLUMNS - 1) * ALBUM_GAP
                     + ALBUM_GAP + MUSIC_SCROLLBAR_WIDTH + 5)
song_y = 32
# The scrolling lists start below the fixed top bar.
ALBUM_LIST_TOP = 120
TRACK_LIST_TOP = 200
TRACK_LIST_X = MUSIC_LEFT_PANE_W + 20
TRACK_SHUFFLE_TOGGLE_SIZE = (26, 26)
TRACK_SHUFFLE_TOGGLE_GAP = 4
TRACK_ALBUM_HEADER_HEIGHT = 32
TRACK_ALBUM_LABEL_GAP = 10
TRACK_ADD_SONG_DIVIDER_HEIGHT = 12
TRACK_ADD_SONG_DIVIDER_TOP_GAP = 8
TRACK_ADD_SONG_GAP = 8
# The right pane holds audio sliders and pinned song controls.
MUSIC_RIGHT_PANE_W = 260
MUSIC_RIGHT_PANE_X = c.SCREEN_WIDTH - MUSIC_RIGHT_PANE_W
MUSIC_RIGHT_CONTROL_W = 200
MUSIC_RIGHT_CONTROL_X = MUSIC_RIGHT_PANE_X + (MUSIC_RIGHT_PANE_W - MUSIC_RIGHT_CONTROL_W) // 2
MUSIC_STARTING_SONG_Y = 390
MUSIC_PIN_BUTTON_SIZE = (MUSIC_RIGHT_CONTROL_W, 32)
MUSIC_PIN_LABEL_GAP = 28
MUSIC_PIN_BUTTON_GAP = 8
MUSIC_TACTICAL_SONGS_BUTTON_Y = (MUSIC_STARTING_SONG_Y + MUSIC_PIN_LABEL_GAP
                                 + 2 * (MUSIC_PIN_BUTTON_SIZE[1] + MUSIC_PIN_BUTTON_GAP) + 24)
MUSIC_PROGRESS_X = MUSIC_LEFT_PANE_W + 20
MUSIC_PROGRESS_Y = 155
MUSIC_PROGRESS_SIZE = (400, 15)
MUSIC_TIMELINE_BUTTON_SIZE = (70, 40)
MUSIC_TIMELINE_BUTTON_GAP = 10
MUSIC_TIMELINE_BUTTON_X = MUSIC_PROGRESS_X + MUSIC_PROGRESS_SIZE[0] + 20
MUSIC_TIMELINE_BUTTON_Y = MUSIC_PROGRESS_Y - (MUSIC_TIMELINE_BUTTON_SIZE[1] - MUSIC_PROGRESS_SIZE[1]) // 2
MUSIC_TIMELINE_HELP_BUTTON_X = (
    MUSIC_TIMELINE_BUTTON_X + (2 * MUSIC_TIMELINE_BUTTON_SIZE[0])
    + MUSIC_TIMELINE_BUTTON_GAP + MUSIC_TIMELINE_BUTTON_GAP
)
MUSIC_TIMELINE_HELP_BUTTON_Y = (
    MUSIC_TIMELINE_BUTTON_Y
    + (MUSIC_TIMELINE_BUTTON_SIZE[1] - c.SIZES["scenario_setting_info"][1]) // 2
)
# Tactical Songs subscreen. Each (setting name, label) song list gets one scrolling column.
TACTICAL_SONG_LISTS = (("tactical_infantry_songs", "No Enemy Tanks"), ("tactical_tank_songs", "Enemy Tanks"))
TACTICAL_ROW_SIZE = (360, 30)
TACTICAL_PAD = 20
TACTICAL_COLUMN_GAP = 40
TACTICAL_SCROLLBAR_GAP = 6
TACTICAL_COLUMN_W = TACTICAL_ROW_SIZE[0] + TACTICAL_SCROLLBAR_GAP + MUSIC_SCROLLBAR_WIDTH
TACTICAL_PANEL_SIZE = (2 * TACTICAL_PAD + len(TACTICAL_SONG_LISTS) * TACTICAL_COLUMN_W
                       + (len(TACTICAL_SONG_LISTS) - 1) * TACTICAL_COLUMN_GAP, 600)
# Offsets from the panel's top edge.
TACTICAL_LABEL_Y = 72
TACTICAL_LIST_TOP = 104
# Offsets from the panel's bottom edge.
TACTICAL_LIST_BOTTOM_GAP = 80
TACTICAL_RESET_SIZE = (200, 40)
TACTICAL_RESET_BOTTOM_GAP = 20


class MusicScrubber:
    """A dedicated interactive UI slider specifically for scrubbing music playback."""
    def __init__(self, x, y, width, height, callback):
        self.rect = pygame.Rect(x, y, width, height)
        self.callback = callback
        self.value = 0.0  # Range: 0.0 to 1.0
        self.is_dragging = False
        self.visible = True
        self.current_time_str = "00:00"
        self.total_time_str = "00:00"

    def _format_time(self, seconds):
        s = int(max(0, seconds))
        return f"{s // 60:02d}:{s % 60:02d}"

    def update_progress(self, current_sec, total_sec):
        if total_sec > 0:
            self.total_time_str = self._format_time(total_sec)
            
            if self.is_dragging:
                # Show projected time while dragging
                scrub_time = self.value * total_sec
                self.current_time_str = self._format_time(scrub_time)
            else:
                # Sync exactly with playback if not dragging
                self.current_time_str = self._format_time(current_sec)
                self.value = max(0.0, min(1.0, current_sec / total_sec))
        else:
            self.total_time_str = "00:00"
            self.current_time_str = "00:00"
            if not self.is_dragging:
                self.value = 0.0

    def handle_event(self, event):
        if not self.visible: return
        
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            # Expand hitbox slightly vertically to make it easier to grab
            hitbox = self.rect.inflate(0, 10)
            if hitbox.collidepoint(event.pos):
                self.is_dragging = True
                self._update_value_from_mouse(event.pos[0])
                
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            if self.is_dragging:
                self.is_dragging = False
                if self.callback:
                    self.callback(self.value)
                    
        elif event.type == pygame.MOUSEMOTION:
            if self.is_dragging:
                self._update_value_from_mouse(event.pos[0])

    def _update_value_from_mouse(self, mouse_x):
        rel_x = max(0, min(mouse_x - self.rect.x, self.rect.width))
        self.value = rel_x / self.rect.width

    def draw(self, surface):
        if not self.visible: return
        
        # Draw text above the track
        font = fonts.get("tiny")
        text_str = f"Progress:  {self.current_time_str} / {self.total_time_str}"
        text_surf = font.render(text_str, True, c.COLOR_WHITE)
        text_rect = text_surf.get_rect(topleft=(self.rect.x, self.rect.y - 20))
        surface.blit(text_surf, text_rect)
        
        fill_width = int(self.value * self.rect.width)
        handle_x = self.rect.x + fill_width
        handle_rect = pygame.Rect(handle_x - 5, self.rect.y - 5, 10, self.rect.height + 10)
        ui_elements.draw_slider(surface, self.rect, handle_rect,
                                dragging=self.is_dragging, progress_ratio=self.value)


class Music_Player(ScrollPanes, Screen):
    preview = False
    standalone = None
    progress_slider = None

    def __init__(self, controller, *, standalone=None, preview=False, preview_albums=None, album_directories=None, preview_starting_song=None):
        super().__init__()
        self.controller = controller
        self.standalone = standalone
        self.preview = preview
        self.preview_albums = controller.all_albums if preview_albums is None else preview_albums
        self.preview_album_directories = album_directories or {}
        self.preview_starting_song = preview_starting_song
        self.preview_active_albums = list(self.preview_albums) if preview else []
        self.bg_color = (25, 25, 30)
        self.back_state = "MENU"
        
        # Track auto-plays so UI syncs when a song naturally ends.
        # FIX: Explicitly set to None on boot so the UI forcefully syncs 
        # to the audio engine the very first time the menu is opened.
        self._last_playing_track = None
        
        # Ensure directories and files exist
        if not self.preview and not os.path.exists(c.MUSIC_DIR):
            os.makedirs(c.MUSIC_DIR)
        
        self.pane("album").value = 0
        self.pane("track").value = 0
        self.pane("album").limit = 0
        self.pane("track").limit = 0
        
        # Drag state trackers for scrollbars
        self.pane("album").bar_drag = False
        self.pane("track").bar_drag = False
        self.pane("album").track = None
        self.pane("album").handle = None
        self.pane("track").track = None
        self.pane("track").handle = None
        
        
        self.refresh_ui()

    @property
    def is_standalone(self):
        return standalone_game.IS_STANDALONE if self.standalone is None else self.standalone

    @property
    def active_albums(self):
        return self.preview_active_albums if self.preview else self.controller.active_albums

    @property
    def playlist(self):
        if self.preview:
            return [track for album in self.preview_active_albums for track in self.preview_albums[album]]
        return self.controller.playlist

    def on_enter(self, app, previous):
        self.return_to_previous_context(app, previous)

    def refresh_ui(self):
        self.elements = []
        self.pane("album").content_rect = pygame.Rect(0, ALBUM_LIST_TOP, MUSIC_LEFT_PANE_W, c.SCREEN_HEIGHT - ALBUM_LIST_TOP)
        self.pane("track").content_rect = pygame.Rect(MUSIC_LEFT_PANE_W, TRACK_LIST_TOP, MUSIC_RIGHT_PANE_X - MUSIC_LEFT_PANE_W, c.SCREEN_HEIGHT - TRACK_LIST_TOP)
        self._add_albums()
        self._add_tracks()
        # The fixed controls draw over the two scrolling lists.
        self.elements.append(ScreenLayer(self, "draw_top_bar"))
        self.elements.append(make_back_button(self.exit_screen))
        self._add_playback_controls()
        self._add_audio_controls()
        self._add_starting_song_controls()
        if self.preview:
            self._lock_preview_controls()

    def _add_pane_button(self, pane, button):
        """Add a button of a scrolling list. It gets clicks only below the fixed bar."""
        top = self.pane(pane).content_rect.top
        button.click_guard = lambda: pygame.mouse.get_pos()[1] >= top
        button.pane = pane
        self.elements.append(button)
        return button

    def _add_delete_button(self, button, position, size, callback):
        """Put an X on a list button. Clicks on the X do not reach the button below it."""
        delete = self._add_pane_button(button.pane, Button(*position, size, "red", "X", callback, font_preset="tiny"))
        delete.apply_state(enabled=not self.preview, color="red")
        guard = button.click_guard
        button.hover_blocker = delete
        button.click_guard = lambda: not delete.rect.collidepoint(pygame.mouse.get_pos()) and guard()

    def _album_cover(self, album):
        """The first picture in the album's folder that loads, or None."""
        folder = self.album_directory(album)
        if folder is None or not os.path.exists(folder):
            return None
        for file in os.listdir(folder):
            if file.lower().endswith((".png", ".jpg", ".jpeg")):
                try:
                    picture = pygame.image.load(os.path.join(folder, file)).convert_alpha()
                    return pygame.transform.smoothscale(picture, ALBUM_COVER_SIZE)
                except (pygame.error, OSError) as error:
                    print(f"[ERROR] Could not load icon {file} for {album}: {error}")
        return None

    def _add_album_tile(self, album, cover):
        """Add one album, or the new-album tile for None. The caller positions it."""
        if album is None:
            tile = Button(0, 0, ALBUM_TEXT_TILE_SIZE, "blue", NEW_ALBUM_LABEL, self.start_new_album)
        else:
            tile = Button(0, 0, ALBUM_TILE_SIZE if cover else ALBUM_TEXT_TILE_SIZE,
                          "green" if album in self.active_albums else "grey", album,
                          lambda: self.toggle_album(album), image=cover, layout="vertical" if cover else "horizontal")
        tile.fit_text = True
        tile.image_bottom_margin = ALBUM_COVER_BOTTOM_MARGIN
        tile.sound_kind = "select_category"
        self._add_pane_button("album", tile)
        if album is not None and queries.is_deletable_album(album):
            # Sticks out of the tile's top-right corner.
            self._add_delete_button(tile, (tile.rect.right - ALBUM_DELETE_BUTTON_SIZE[0] + ALBUM_DELETE_OVERHANG,
                                           tile.rect.y - ALBUM_DELETE_OVERHANG),
                                    ALBUM_DELETE_BUTTON_SIZE, lambda: self.start_delete_album(album))
        return tile

    def _add_albums(self):
        """Lay the album tiles out in rows of ALBUM_COLUMNS slots.

        A slot holds one tile with a cover, or a stack of up to ALBUM_MAX_TEXT_STACK tiles without one.
        """
        rows = []
        # None stands for the new-album tile, which always comes last.
        for album in [*self.album_display_order(), None]:
            cover = None if album is None else self._album_cover(album)
            tile = self._add_album_tile(album, cover)
            slot = rows[-1][-1] if rows else None
            if cover is None and slot and slot[0].image is None and len(slot) < ALBUM_MAX_TEXT_STACK:
                slot.append(tile)
            elif rows and len(rows[-1]) < ALBUM_COLUMNS:
                rows[-1].append([tile])
            else:
                rows.append([[tile]])

        # Fill the last row's text slots from left to right before stacking, in the
        # same visual order as the covers.
        last_row = rows[-1]
        covers = max((index + 1 for index, slot in enumerate(last_row) if slot[0].image is not None), default=0)
        text_tiles = [tile for slot in last_row[covers:] for tile in slot]
        columns = min(ALBUM_COLUMNS - covers, len(text_tiles))
        if columns > 1:
            last_row[covers:] = [text_tiles[index::columns] for index in range(columns)]

        # Room above the first row so the delete buttons are not cut off.
        content_height = ALBUM_DELETE_OVERHANG
        for row in rows:
            top = ALBUM_LIST_TOP + self.pane("album").value + content_height
            for column, slot in enumerate(row):
                x, y = ALBUM_MARGIN + column * (ALBUM_TILE_SIZE[0] + ALBUM_GAP), top
                for tile in slot:
                    if tile.hover_blocker is not None:
                        tile.hover_blocker.rect.move_ip(x - tile.rect.x, y - tile.rect.y)
                    tile.rect.topleft = (x, y)
                    y += tile.height + ALBUM_GAP
            content_height += max(sum(tile.height + ALBUM_GAP for tile in slot) for slot in row)
        self.pane("album").limit = min(0, c.SCREEN_HEIGHT - ALBUM_LIST_TOP - content_height - 20)

    def _add_track_divider(self, y, height, label=""):
        """A line across the song list, with the album's name in its middle."""
        width = c.SIZES["song"][0] + TRACK_SHUFFLE_TOGGLE_GAP + TRACK_SHUFFLE_TOGGLE_SIZE[0]
        divider = pygame.Surface((width, height), pygame.SRCALPHA)
        if label:
            font = fonts.get("small")
            text = font.render(fit_text(label, font, width - 4 * TRACK_ALBUM_LABEL_GAP), True, c.UI_TEXT_DIM)
            rect = text.get_rect(center=divider.get_rect().center)
            lines = ((0, rect.left - TRACK_ALBUM_LABEL_GAP, rect.centery),
                     (rect.right + TRACK_ALBUM_LABEL_GAP, width - 1, rect.centery))
            divider.blit(text, rect)
        else:
            lines = ((0, width - 1, height // 2),)
        for left, right, line_y in lines:
            pygame.draw.line(divider, c.UI_TEXT_DIM, (left, line_y), (right, line_y))
        self._track_dividers.append((divider, divider.get_rect(topleft=(TRACK_LIST_X, y))))

    def _add_track(self, path, y):
        """Add one song with its shuffle switch."""
        song = Button(TRACK_LIST_X, y, "song", "orange" if self.controller.now_playing == path else "grey",
                      os.path.basename(path), lambda: self.play_track(path))
        song.fit_text = True
        song.fit_single_line = True
        song.sound_kind = "select_sub_category"
        self._add_pane_button("track", song)

        # A song that shuffle skips stays available for manual playback.
        color = "grey" if self.controller.is_shuffle_disabled(path) else "green"
        shuffle = Button(song.rect.right + TRACK_SHUFFLE_TOGGLE_GAP, y + (song_y - TRACK_SHUFFLE_TOGGLE_SIZE[1]) // 2,
                         TRACK_SHUFFLE_TOGGLE_SIZE, color, "S", lambda: self.toggle_shuffle_exclusion(path),
                         font_preset="tiny")
        shuffle.apply_state(enabled=not self.preview, color=color)
        self._add_pane_button("track", shuffle)

        if queries.is_deletable_song(path):
            self._add_delete_button(song, (song.rect.right - SONG_DELETE_BUTTON_SIZE[0], song.rect.y),
                                    SONG_DELETE_BUTTON_SIZE, lambda: self.start_delete_song(path))

    def _add_tracks(self):
        """List the songs of the active albums, with a divider above each album."""
        top = TRACK_LIST_TOP + self.pane("track").value
        y = top
        self._track_dividers = []
        previous_album = None
        for path in self.playlist:
            album = os.path.basename(os.path.dirname(path.replace("\\", "/")))
            if album != previous_album:
                self._add_track_divider(y, TRACK_ALBUM_HEADER_HEIGHT, album)
                y += TRACK_ALBUM_HEADER_HEIGHT
                previous_album = album
            self._add_track(path, y)
            y += song_y

        if self.playlist:
            y += TRACK_ADD_SONG_DIVIDER_TOP_GAP
            self._add_track_divider(y, TRACK_ADD_SONG_DIVIDER_HEIGHT)
            y += TRACK_ADD_SONG_DIVIDER_HEIGHT + TRACK_ADD_SONG_GAP
        # Always the last row of the song list.
        self._add_pane_button("track", Button(TRACK_LIST_X, y, "song", "blue", ADD_SONG_LABEL,
                                              self.start_add_song, sound_kind=None))
        y += song_y
        self.pane("track").limit = min(0, c.SCREEN_HEIGHT - TRACK_LIST_TOP - (y - top) - 20)

    def _add_playback_controls(self):
        self.elements.append(Button(TRACK_LIST_X, 80, "medium", "green", "Skip / Random Song",
                                    self.play_track, sound_kind="skip_song"))
        self.elements.append(Button(MUSIC_LEFT_PANE_W + 240, 80, "medium", "orange", "Play" if self.is_paused() else "Pause",
                                    self.toggle_pause, sound_kind="toggle_pause"))
        self.progress_slider = MusicScrubber(MUSIC_PROGRESS_X, MUSIC_PROGRESS_Y, *MUSIC_PROGRESS_SIZE, self.scrub_music)
        self.elements.append(self.progress_slider)
        for index, (label, mode, callback) in enumerate((
                ("Static", c.MUSIC_PITCH_TIMELINE_STATIC, self.set_static_pitch_timeline),
                ("Dynamic", c.MUSIC_PITCH_TIMELINE_DYNAMIC, self.set_dynamic_pitch_timeline))):
            self.elements.append(make_choice_button(
                MUSIC_TIMELINE_BUTTON_X + index * (MUSIC_TIMELINE_BUTTON_SIZE[0] + MUSIC_TIMELINE_BUTTON_GAP),
                MUSIC_TIMELINE_BUTTON_Y, MUSIC_TIMELINE_BUTTON_SIZE, label,
                self.controller.music_pitch_timeline == mode, callback, idle_color="grey", font_preset="tiny"))
        self.elements.append(make_info_button(MUSIC_TIMELINE_HELP_BUTTON_X, MUSIC_TIMELINE_HELP_BUTTON_Y,
                                              self.show_timeline_and_queue_help))

    def _add_audio_controls(self):
        for y, label, value, callback in (
                (40, "SFX Vol", self.controller.sfx_volume, self.set_sfx_volume),
                (100, "SFX Pitch", self.controller.sfx_pitch, self.set_sfx_pitch),
                (180, "Music Vol", self.controller.music_volume, self.set_music_volume),
                (240, "Music Pitch", self.controller.music_pitch, self.set_music_pitch)):
            self.elements.append(Slider(MUSIC_RIGHT_CONTROL_X, y, MUSIC_RIGHT_CONTROL_W, label, value, callback))
        self.elements.append(Button(MUSIC_RIGHT_CONTROL_X, 300, "medium", "red", "Reset to Defaults", self.reset_audio_defaults))

    def _add_starting_song_controls(self):
        """The starting song does not depend on active albums or on the shuffle switches."""
        self.elements.append(ScreenLayer(self, "draw_starting_song_label"))
        y = MUSIC_STARTING_SONG_Y + MUSIC_PIN_LABEL_GAP
        set_button = Button(MUSIC_RIGHT_CONTROL_X, y, MUSIC_PIN_BUTTON_SIZE, "blue", "Set as Starting Song",
                            self.set_starting_song, font_size=18)
        set_button.apply_state(enabled=self.controller.now_playing not in (None, "", "None"), color="blue")
        clear_button = Button(MUSIC_RIGHT_CONTROL_X, y + MUSIC_PIN_BUTTON_SIZE[1] + MUSIC_PIN_BUTTON_GAP,
                              MUSIC_PIN_BUTTON_SIZE, "red", "Clear Starting Song",
                              self.reset_starting_song, font_size=18)
        clear_button.apply_state(enabled=bool(self.controller.starting_song), color="red")
        self.elements.extend((set_button, clear_button))
        # A standalone game has no tactical battles to pick songs for.
        if not self.is_standalone:
            self.elements.append(Button(MUSIC_RIGHT_CONTROL_X, MUSIC_TACTICAL_SONGS_BUTTON_Y, MUSIC_PIN_BUTTON_SIZE,
                                        "blue", "Tactical Songs", self.open_tactical_songs, font_size=18))

    def _lock_preview_controls(self):
        """A preview of a standalone game's player changes no songs and no audio settings."""
        locked_callbacks = {self.start_new_album, self.start_add_song, self.reset_audio_defaults,
                            self.set_starting_song, self.reset_starting_song,
                            self.set_static_pitch_timeline, self.set_dynamic_pitch_timeline}
        for element in self.elements:
            if isinstance(element, Slider):
                element.disabled = True
            elif isinstance(element, Button) and element.callback in locked_callbacks:
                element.apply_state(enabled=False)

    def is_paused(self):
        music = self.controller.music
        return music is not None and music.paused

    def play_track(self, track_path=None):
        """Helper to play a track and instantly update the UI colors."""
        self.controller._frozen_time = 0.0
        if track_path:
            self.controller.play_specific_song(track_path)
        elif self.preview:
            self.controller.play_random_song(playlist=self.playlist)
        else:
            self.controller.play_random_song()
        self._last_playing_track = self.controller.now_playing
        self.refresh_ui()

    def toggle_pause(self):
        music = self.controller.music
        if music is not None:
            music.pause(not music.paused)
        self.refresh_ui()

    def scrub_music(self, val):
        music = self.controller.music
        if music is None or not self.controller.now_playing or self.controller.now_playing == "None":
            return

        length = self.get_current_track_length()
        if length <= 0: return

        # Clamp slightly to prevent End-of-File crashes
        safe_length = max(0, length - 0.5)
        target_time = val * safe_length
        was_paused = music.paused
        music.seek(source_seconds_from_timeline(
            target_time, music.speed, self.controller.music_pitch_timeline,
        ))
        self.controller._frozen_time = target_time
        # Pygame Mixer resumes a paused track when it seeks.
        if music.paused != was_paused:
            self.refresh_ui()

    def get_current_track_length(self):
        track = self.controller.now_playing
        music = self.controller.music
        if not track or track == "None" or music is None:
            return 0
        return timeline_seconds_from_source(
            music.source_length(), music.speed, self.controller.music_pitch_timeline,
        )

    def get_current_track_pos(self):
        """The playback position on the selected timeline, or the last known one."""
        music = self.controller.music
        source_position = music.source_position() if music is not None else None
        if source_position is not None:
            self.controller._frozen_time = timeline_seconds_from_source(
                source_position, music.speed, self.controller.music_pitch_timeline,
            )
        return self.controller._frozen_time

    def update(self):
        super().update()

        # Sync UI if track auto-plays/changes externally or upon first opening the menu
        current_track = self.controller.now_playing
        if self._last_playing_track != current_track:
            self._last_playing_track = current_track
            # Read the elapsed time from the backend so the scrubber does not start at 0:00.
            self.controller._frozen_time = 0.0
            self.get_current_track_pos()
            self.refresh_ui()

        # Continuously sync the scrubber visual and text with actual audio progress
        if self.progress_slider is not None:
            length = self.get_current_track_length()
            pos = self.get_current_track_pos()
            self.progress_slider.update_progress(pos, length)

    # --- AUDIO MODIFICATION HANDLERS ---
    def reset_audio_defaults(self):
        """Restore the configured starting volume, pitch, and timeline settings."""
        if self.preview:
            return
        defaults = settings_schema.defaults()
        self.set_sfx_volume(defaults["sfx_volume"])
        self.set_music_volume(defaults["music_volume"])
        self.set_sfx_pitch(defaults["sfx_pitch"])
        self.set_music_pitch(defaults["music_pitch"])
        self.set_music_pitch_timeline(defaults["music_pitch_timeline"])
        self.refresh_ui()

    def set_sfx_volume(self, val):
        if self.preview:
            return
        self.controller.sfx_volume = val
        sound_effects.set_sfx_volume(val)
        self.save_audio_settings()

    def set_music_volume(self, val):
        if self.preview:
            return
        self.controller.music_volume = val
        if self.controller.music is not None:
            self.controller.music.set_volume(self.controller.track_volume(self.controller.now_playing))
        self.save_audio_settings()

    def set_music_pitch(self, val):
        if self.preview:
            return
        music = self.controller.music
        if music is not None:
            # Keep the musical position while the speed changes.
            source_position = music.source_position()
            music.set_speed(0.5 + val)
            if source_position is not None:
                self.controller._frozen_time = timeline_seconds_from_source(
                    source_position, music.speed, self.controller.music_pitch_timeline,
                )
        self.controller.music_pitch = val
        self.save_audio_settings()

    def set_static_pitch_timeline(self):
        self.set_music_pitch_timeline(c.MUSIC_PITCH_TIMELINE_STATIC)

    def set_dynamic_pitch_timeline(self):
        self.set_music_pitch_timeline(c.MUSIC_PITCH_TIMELINE_DYNAMIC)

    def show_timeline_and_queue_help(self):
        """Explain pitch timeline options and random-song exclusions."""

        dialogs.show_info(
            "Music Player Help",
            "Static keeps the displayed song length and your current progress "
            "position unchanged when you adjust pitch. Higher pitch moves the "
            "progress slider faster; lower pitch moves it slower.\n\n"
            "Dynamic changes the displayed song length with the pitch. Higher "
            "pitch shortens the displayed duration and lower pitch lengthens it.\n\n"
            "The S beside a song sets whether Skip / Random Song can pick it. "
            "A green S means the song can be picked. A gray S means the song "
            "is skipped; click it again to put the song back in the random queue.",
        )

    def set_music_pitch_timeline(self, timeline_mode):
        """Choose whether the scrubber shows source or elapsed playback time."""
        if self.preview:
            return
        if timeline_mode not in (
                c.MUSIC_PITCH_TIMELINE_STATIC, c.MUSIC_PITCH_TIMELINE_DYNAMIC):
            return
        self.controller.music_pitch_timeline = timeline_mode
        if self.controller.now_playing != "None":
            self.controller._frozen_time = self.get_current_track_pos()
        self.save_audio_settings()
        self.refresh_ui()
        
    def set_sfx_pitch(self, val):
        if self.preview:
            return
        self.controller.sfx_pitch = val
        sound_effects.set_sfx_pitch(val)
        self.save_audio_settings()
        
    def save_audio_settings(self):
        if self.preview:
            return
        queries.save_global_settings(self.controller)

    # --- STARTING SONG ACTIONS ---
    def set_starting_song(self):
        if self.preview:
            return
        if self.controller.now_playing and self.controller.now_playing != "None":
            self.controller.starting_song = self.controller.now_playing
            self.controller.save_starting_song()
            self.refresh_ui()

    def reset_starting_song(self):
        if self.preview:
            return
        self.controller.starting_song = None
        self.controller.save_starting_song()
        self.refresh_ui()

    def open_tactical_songs(self):
        if self.preview:
            return
        _run_pygame_sub_screen(self, TacticalSongsScreen(self))

    # --- PLAYLIST ACTIONS ---
    def album_display_order(self):
        """Album names in screen order: ALBUM_ORDER first, then the rest A to Z."""
        albums = self.preview_albums if self.preview else self.controller.all_albums
        pinned = [album for album in ALBUM_ORDER if album in albums]
        return pinned + sorted(album for album in albums if album not in pinned)

    def album_directory(self, album):
        if self.preview and album in self.preview_album_directories:
            return self.preview_album_directories[album]
        return os.path.join(c.MUSIC_DIR, album)

    def deletable_albums(self):
        """The albums that accept new songs: every album not in UNDELETABLE_ALBUMS."""
        return [album for album in self.album_display_order() if queries.is_deletable_album(album)]

    def start_add_song(self):
        if self.preview:
            return
        albums = self.deletable_albums()
        if not albums:
            dialogs.show_info("Add Song", "Create an album before adding a song.")
            return
        sound_effects.play_ui_sound("click")
        pickers.open_listbox_selector(self, "Add Song", "Which album should the song go in?",
                                      albums, self.pick_song_file)

    def pick_song_file(self, album):
        if self.preview:
            return
        pickers.open_file_browser(self, f"Select a Song for {album}", downloads_dir(),
                                  extensions=SONG_FILE_EXTENSIONS,
                                  on_result=lambda path: self.add_song(album, path))

    def add_song(self, album, path):
        if self.preview:
            return
        if not path:
            return
        try:
            queries.add_song_to_album(path, album)
        except ValueError as error:
            dialogs.show_error("Add Song", str(error))
            return
        self.controller.load_music_data()
        self.refresh_ui()

    def start_delete_song(self, track_path):
        if self.preview:
            return
        dialogs.ask_yes_no(
            "Delete Song", f"Delete '{os.path.basename(track_path)}'? This cannot be undone.",
            lambda confirmed, p=track_path: self.delete_song(p) if confirmed else None)

    def delete_song(self, track_path):
        if self.preview:
            return
        if self.controller.now_playing.replace("\\", "/") == track_path.replace("\\", "/"):
            # The playing file stays open, which blocks deleting it.
            dialogs.show_error("Delete Song", "This song is playing. Play another song first.")
            return
        try:
            queries.delete_song(track_path)
        except ValueError as error:
            dialogs.show_error("Delete Song", str(error))
            return
        self.controller.load_music_data()
        self.refresh_ui()
        # The shorter list can leave the pane scrolled past its new end.
        if self.pane("track").value < self.pane("track").limit:
            self.pane("track").value = self.pane("track").limit
            self.refresh_ui()

    def start_new_album(self):
        if self.preview:
            return
        dialogs.ask_string("New Album", "Album Name:", self.create_album, allow_empty=False)

    def create_album(self, name):
        if self.preview:
            return
        if name is None:
            return
        try:
            queries.create_album(name)
        except ValueError as error:
            dialogs.show_error("New Album", str(error))
            return
        self.controller.load_music_data()
        self.refresh_ui()

    def start_delete_album(self, album):
        if self.preview:
            return
        dialogs.ask_yes_no(
            "Delete Album", f"Delete '{album}' and every file in it? This cannot be undone.",
            lambda confirmed, a=album: self.delete_album(a) if confirmed else None)

    def delete_album(self, album):
        if self.preview:
            return
        album_prefix = f"{c.MUSIC_DIR}/{album}/"
        if self.controller.now_playing.replace("\\", "/").startswith(album_prefix):
            # The playing file stays open, which blocks deleting its folder.
            dialogs.show_error("Delete Album", f"A song from {album} is playing. Play a song from another album first.")
            return
        try:
            queries.delete_album(album)
        except ValueError as error:
            dialogs.show_error("Delete Album", str(error))
            return
        self.controller.load_music_data()
        self.refresh_ui()
        # The shorter list can leave the pane scrolled past its new end.
        if self.pane("album").value < self.pane("album").limit:
            self.pane("album").value = self.pane("album").limit
            self.refresh_ui()

    def toggle_album(self, album):
        if self.preview:
            if album in self.preview_active_albums:
                self.preview_active_albums.remove(album)
            else:
                self.preview_active_albums.append(album)
            self.refresh_ui()
            return
        if album in self.controller.active_albums:
            self.controller.active_albums.remove(album)
        else:
            self.controller.active_albums.append(album)
            
        self.controller.save_active_albums()
        self.controller.build_playlist()
        self.refresh_ui()

    def toggle_shuffle_exclusion(self, track_path):
        if self.preview:
            return
        self.controller.toggle_shuffle_disabled_track(track_path)
        self.refresh_ui()

    # The two panes are ordinary scrollable lists, so they both go through
    # Screen.handle_list_scroll / draw_list_scrollbar with their own attrs.
    def pane_rects(self):
        return {"album": self.pane("album").content_rect, "track": self.pane("track").content_rect}

    def additional_events(self, event):
        self.route_pane_scroll(event)

    def draw_top_bar(self, surface):
        """Fixed chrome painted over the two independently scrolling panes."""
        clip = surface.get_clip()
        try:
            surface.set_clip(clip.clip(pygame.Rect(0, 0, MUSIC_LEFT_PANE_W, 120)))
            # Use the full pane's gradient so the fixed header has no color seam.
            self.draw_album_background(surface)
        finally:
            surface.set_clip(clip)
        header = pygame.Rect(MUSIC_LEFT_PANE_W, 0, MUSIC_RIGHT_PANE_X - MUSIC_LEFT_PANE_W, 200)
        ui_elements.draw_pixel_background(surface, header, MUSIC_PANEL_STYLES["header"])
        right_pane = pygame.Rect(MUSIC_RIGHT_PANE_X, 0, MUSIC_RIGHT_PANE_W, c.SCREEN_HEIGHT)
        ui_elements.draw_pixel_background(surface, right_pane, MUSIC_PANEL_STYLES["controls"])
        for divider_x in (MUSIC_LEFT_PANE_W, MUSIC_RIGHT_PANE_X):
            pygame.draw.line(surface, (100, 100, 100),
                             (divider_x, 0), (divider_x, c.SCREEN_HEIGHT), 2)

        font_title = fonts.get("heading1")
        font_norm = fonts.get("normal")
        surface.blit(font_title.render("ALBUMS", True, c.COLOR_WHITE), (20, 80))
        now_playing = (f"Now Playing: {os.path.basename(self.controller.now_playing)}"
                       if self.controller.now_playing != "None" else "Now Playing: Nothing")
        surface.blit(font_norm.render(now_playing, True, c.COLOR_GOLD_HIGHLIGHT),
                     (MUSIC_LEFT_PANE_W + 20, 30))

    def draw_starting_song_label(self, surface):
        """Fixed HUD label showing which track, if any, starts on boot."""
        font = fonts.get("normal")
        track = self.preview_starting_song if self.preview else self.controller.starting_song
        name = os.path.basename(track) if track else "None (Random)"
        label = fit_text(f"Starting Song: {name}", font, MUSIC_RIGHT_CONTROL_W)
        surface.blit(font.render(label, True, c.COLOR_GOLD_HIGHLIGHT),
                     (MUSIC_RIGHT_CONTROL_X, MUSIC_STARTING_SONG_Y))

    def draw_elements(self, surface):
        """Two independent scrolling panes, each cropped to its own rect."""
        self.draw_panes(surface, foregrounds={"track": self.draw_track_dividers})

    def draw_track_dividers(self, surface):
        """Draw cached dividers inside the song pane's clip region."""
        for divider, rect in self._track_dividers:
            surface.blit(divider, rect)

    def draw_album_background(self, surface):
        left_pane = pygame.Rect(0, 0, MUSIC_LEFT_PANE_W, c.SCREEN_HEIGHT)
        ui_elements.draw_pixel_background(surface, left_pane, MUSIC_PANEL_STYLES["albums"])

    def additional_draw(self, surface):
        # Left pane background, drawn underneath the album buttons.
        self.draw_album_background(surface)

        # --- DYNAMIC SCROLLBAR RENDERING ---
        self.draw_pane_scrollbar(surface, "album", MUSIC_LEFT_PANE_W - MUSIC_SCROLLBAR_WIDTH - 5, 120,
                                 c.SCREEN_HEIGHT - 120, width=MUSIC_SCROLLBAR_WIDTH)
        self.draw_pane_scrollbar(surface, "track", MUSIC_RIGHT_PANE_X - MUSIC_SCROLLBAR_WIDTH - 5, 200,
                                 c.SCREEN_HEIGHT - 200, width=MUSIC_SCROLLBAR_WIDTH)


class TacticalSongsScreen(ModalScreen):
    """Subscreen of the music player that edits the song lists tactical battles pick from.

    A battle where the enemy has any tank picks a random tank song. Any other
    battle picks a random infantry song. See Controller.set_tactical_battle_music in main.py.
    """

    PANEL_SIZE = TACTICAL_PANEL_SIZE

    def __init__(self, player):
        super().__init__(player, "Tactical Songs")
        self.player = player
        self.controller = player.controller
        for setting, _label in TACTICAL_SONG_LISTS:
            self.pane(setting).value = 0
        self.refresh_ui()

    def column_x(self, index):
        return self.panel_rect.x + TACTICAL_PAD + index * (TACTICAL_COLUMN_W + TACTICAL_COLUMN_GAP)

    def list_rect(self, index):
        top = self.panel_rect.y + TACTICAL_LIST_TOP
        return pygame.Rect(self.column_x(index), top, TACTICAL_ROW_SIZE[0],
                           self.panel_rect.bottom - TACTICAL_LIST_BOTTOM_GAP - top)

    def pane_rects(self):
        return {setting: self.list_rect(index) for index, (setting, _label) in enumerate(TACTICAL_SONG_LISTS)}

    def refresh_ui(self):
        self.elements = [Button(self.panel_rect.x + 20, self.panel_rect.y + 20, "small", "red",
                                "Back", self.exit_screen, sound_kind="back")]
        for index, (setting, _label) in enumerate(TACTICAL_SONG_LISTS):
            rect = self.list_rect(index)
            self.pane(setting).content_rect = rect
            songs = getattr(self.controller, setting)
            # The row after the last song adds a song.
            for row, y in self.pane_rows(setting, len(songs) + 1, rect.y, rect.height, row_h=song_y):
                if row == len(songs):
                    self.add_pane_row(setting, Button(
                        rect.x, y, TACTICAL_ROW_SIZE, "blue", ADD_SONG_LABEL,
                        lambda s=setting: self.start_add_song(s), sound_kind=None))
                    continue
                song_button = Button(rect.x, y, TACTICAL_ROW_SIZE, "grey",
                                     os.path.basename(songs[row]), None)
                song_button.fit_text = True
                song_button.fit_single_line = True
                song_button.apply_state(enabled=False)
                self.add_pane_row(setting, song_button)
                self.add_pane_row(setting, Button(
                    song_button.rect.right - SONG_DELETE_BUTTON_SIZE[0], y, SONG_DELETE_BUTTON_SIZE,
                    "red", "X", lambda s=setting, r=row: self.remove_song(s, r), font_preset="tiny"))
        self.elements.append(Button(
            self.panel_rect.centerx - TACTICAL_RESET_SIZE[0] // 2,
            self.panel_rect.bottom - TACTICAL_RESET_BOTTOM_GAP - TACTICAL_RESET_SIZE[1],
            TACTICAL_RESET_SIZE, "red", "Reset to Defaults", self.reset_defaults))

    def start_add_song(self, setting):
        items = [(f"{os.path.basename(track)} ({album})", track)
                 for album in self.player.album_display_order()
                 for track in self.controller.all_albums[album]]
        if not items:
            dialogs.show_info("Add Song", "There are no songs to add.")
            return
        sound_effects.play_ui_sound("click")
        pickers.open_listbox_selector(
            self, "Add Song", "Which song should play?", items,
            lambda track, s=setting: self.add_song(s, track),
            is_enabled=lambda item, s=setting: item[1] not in getattr(self.controller, s))

    def add_song(self, setting, track):
        songs = getattr(self.controller, setting)
        if track not in songs:
            songs.append(track)
            self.save()

    def remove_song(self, setting, index):
        del getattr(self.controller, setting)[index]
        self.save()

    def reset_defaults(self):
        defaults = settings_schema.defaults()
        for setting, _label in TACTICAL_SONG_LISTS:
            setattr(self.controller, setting, defaults[setting])
        self.save()

    def save(self):
        queries.save_global_settings(self.controller)
        self.refresh_ui()
        # A shorter list can leave its pane scrolled past the new end.
        clamped = False
        for setting, _label in TACTICAL_SONG_LISTS:
            if self.pane_scroll(setting) < self.pane_scroll_limit(setting):
                self.pane(setting).value = self.pane_scroll_limit(setting)
                clamped = True
        if clamped:
            self.refresh_ui()

    def additional_events(self, event):
        self.route_pane_scroll(event)

    def draw_body(self, surface):
        font = fonts.get("normal")
        for index, (_setting, label) in enumerate(TACTICAL_SONG_LISTS):
            surface.blit(font.render(label, True, c.COLOR_GOLD_HIGHLIGHT),
                         (self.column_x(index), self.panel_rect.y + TACTICAL_LABEL_Y))

    def draw_elements(self, surface):
        self.draw_panes(surface)

    def draw_foreground(self, surface):
        for index, (setting, _label) in enumerate(TACTICAL_SONG_LISTS):
            rect = self.list_rect(index)
            self.draw_pane_scrollbar(surface, setting, rect.right + TACTICAL_SCROLLBAR_GAP, rect.y,
                                     rect.height, width=MUSIC_SCROLLBAR_WIDTH)
