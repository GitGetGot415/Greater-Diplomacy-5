"""Draw the political map at any time between the recorded turns.

The preview and the exported video show the same picture from TimelapseMap.frame,
so a player sees the video before it is exported.
"""

import math
import os
import threading
from types import SimpleNamespace

import numpy as np
import pygame

import data.constants as c
from data.io import country_io
from data.map import history_io, load_map
from data.platform import IS_WEB, run_background
from map_logic.system32.time_handler import MONTH_NAMES, date_from_day_number, day_number
from ui.camera.camera_handler import MapCamera
from ui.rendering import capture_spread, country_names, refresh_map
from ui.rendering.font_manager import fonts

#: Video sizes by name. H.264 needs an even width and height, and Android encoders need multiples of 16.
#: Browsers encode small pictures, which also suit phones.
VIDEO_SIZES = {"720p": (1280, 720)} if IS_WEB else {"1080p": (1920, 1080), "1440p": (2560, 1440), "4K": (3840, 2160)}
#: The caption and its font, as shares of the picture height.
CAPTION_SHARE = 48 / 1080
CAPTION_FONT_SHARE = 32 / 1080
CAPTION_COLOR = c.MODAL_BG
#: The share of a turn that one pixel needs to change its color.
CAPTURE_FADE = 0.12
#: How many degrees a name can lean past vertical before it turns to read from the other end.
MAX_NAME_LEAN = 30
#: Province fields that drawing needs. The owner comes from the shown turn.
PROVINCE_FIELDS = ("id", "terrain", "center", "neighbors")


def split_date(date):
    """Split a date into its day and the rest, such as "3" and "April, 1939 AD"."""
    if day_number(date) is None:
        return "", date
    day, _space, month = date.partition(" ")
    return day, month


def map_size(size):
    """The part of a picture above its caption."""
    return size[0], size[1] - round(size[1] * CAPTION_SHARE)


def readable_angle(angle, previous):
    """Return the angle or its opposite direction, whichever needs the smaller turn and is still readable."""
    return min((choice for choice in (angle - 180, angle, angle + 180) if abs(choice) <= 90 + MAX_NAME_LEAN),
               key=lambda choice: abs(choice - previous))


class _RecentResults:
    """Keep the results that were used last, because a full-size map needs many megabytes.

    work_lock lets one thread at a time make a result. Reading a finished result does not wait for it.
    """

    def __init__(self, limit, work_lock):
        self.limit = limit
        self.work_lock = work_lock
        self.results = {}
        self.results_lock = threading.Lock()

    def _find(self, key):
        with self.results_lock:
            if key not in self.results:
                return None
            # Most recently used last, so the oldest result goes first.
            self.results[key] = result = self.results.pop(key)
            return result

    def clear(self):
        with self.results_lock:
            self.results.clear()

    def get(self, key, make):
        result = self._find(key)
        if result is None:
            with self.work_lock:
                # Another thread can finish this result while this one waits.
                result = self._find(key)
                if result is None:
                    result = make()
                    with self.results_lock:
                        while len(self.results) >= self.limit:
                            del self.results[next(iter(self.results))]
                        self.results[key] = result
        return result


class TimelapseMap:
    """A map that can show any time between recorded turns, without a running game.

    turns maps turn numbers to snapshots with history_io.MAP_FIELDS.
    provinces maps id_map colors to province records with a json_key.
    camera selects the shown part of the map in the viewer.
    """

    # The camera code reads these from a map screen. A timelapse has no menus over the map.
    top_ui_height = total_ui_h = 0
    hide_raised_rect = True

    def __init__(self, turns, provinces, id_map, loop_map):
        self.turns = sorted(turns.items(), key=lambda item: int(item[0]))
        self.id_map = id_map
        self.session = SimpleNamespace(tactical_mode=False, selection_mode=False)
        self.json_keys = {color: province["json_key"] for color, province in provinces.items()}
        map_data = {color: {field: province[field] for field in PROVINCE_FIELDS if field in province}
                    for color, province in provinces.items()}
        map_w, map_h = id_map.get_size()
        self.world = SimpleNamespace(
            map_data=map_data, id_to_province={province["id"]: province for province in map_data.values()},
            nation_data={}, loop_map=loop_map, map_w=map_w, map_h=map_h)
        self.nation_colors = {}
        # The label search skips these provinces on a map screen.
        self.extreme_hidden_provinces = frozenset()
        self.camera = None
        self.min_zoom = 1

        # One worker prepares the turn that follows in the direction of the playback or the slider,
        # so the picture does not stop at each turn.
        # Browsers have no worker, so they keep only the turns in the picture.
        self.prepares_ahead = not IS_WEB
        self.preparing = False
        self.closed = False
        self.drawn_index = 0
        self.direction = 1
        self.slot_pixels = None
        # The worker and the drawing thread share the owners in world.map_data and the shading caches.
        self.turn_lock = threading.RLock()
        self.turn_pictures = _RecentResults(3 if self.prepares_ahead else 2, self.turn_lock)
        self.delays = _RecentResults(2 if self.prepares_ahead else 1, self.turn_lock)
        view_lock = threading.RLock()
        self.views = _RecentResults(2, view_lock)
        self.changes = _RecentResults(1, view_lock)
        self.names = _MovingNames(self.world)
        self.name_angles = self._find_name_angles()

    def __len__(self):
        return len(self.turns)

    @property
    def last_index(self):
        return len(self.turns) - 1

    def turn_number(self, index):
        return int(self.turns[index][0])

    # ------------------------------------------------------------------ #
    #                               CAMERA                                #
    # ------------------------------------------------------------------ #

    def open_camera(self, viewport):
        """Show the full map in a part of the window."""
        self.min_zoom = self._full_zoom(viewport.size)
        self.camera = MapCamera(self.min_zoom, viewport)
        self.update_camera()

    def _full_zoom(self, size):
        return min(size[0] / self.world.map_w, size[1] / self.world.map_h)

    def update_camera(self):
        """Move the camera, and center a map that is smaller than the viewport."""
        camera = self.camera
        camera.update(self, camera.viewport.height)
        if abs(camera.zoom - camera.target_zoom) <= 0.001:
            # The camera stops slightly before its target, which would cut off the edge of a full map.
            camera.zoom = camera.target_zoom
        camera.pos.x, camera.pos.y = self._centered(camera.pos, camera.zoom, camera.viewport.size)

    def _centered(self, position, zoom, size):
        x, y = position
        empty_x, empty_y = size[0] / zoom - self.world.map_w, size[1] / zoom - self.world.map_h
        return (-empty_x / 2 if empty_x > 0 and not self.world.loop_map else x), (-empty_y / 2 if empty_y > 0 else y)

    def shown_area(self):
        """The map area in the viewer as (left, top, width). frame draws the same area at any size."""
        return self.camera.pos.x, self.camera.pos.y, self.camera.viewport.width / self.camera.zoom

    def _full_area(self, size):
        zoom = self._full_zoom(size)
        return *self._centered((0, 0), zoom, size), size[0] / zoom

    # ------------------------------------------------------------------ #
    #                                TURNS                                #
    # ------------------------------------------------------------------ #

    def _owners(self, index):
        owners = self.turns[index][1].get("provinces", {})
        return {color: owners.get(key, {}).get("owner", "Unclaimed") for color, key in self.json_keys.items()}

    def _recorded_date(self, index):
        return self.turns[index][1].get("date_str", "")

    def _date(self, index, share):
        """The date at a time between two turns. Each day between them takes the same time."""
        date = self._recorded_date(index)
        if not share:
            return date
        first, last = day_number(date), day_number(self._recorded_date(index + 1))
        if first is None or last is None:
            return date
        return date_from_day_number(math.floor(first + (last - first) * share))

    def _draw_caption(self, frame, caption, index, share):
        """Draw the turn, the day, and the month in fixed columns, so they do not shake as the days pass."""
        font = fonts.get_size(round(frame.get_height() * CAPTION_FONT_SHARE))
        day, month = split_date(self._date(index, share))
        last_day, last_month = split_date(self._recorded_date(self.last_index))
        year = last_month.partition(",")[2]
        months = [f"{name},{year}" for name in MONTH_NAMES] if last_day else [last_month]
        space = font.size(" ")[0]
        turn_width = font.size(f"Turn {'0' * len(str(self.turns[-1][0]))}:")[0] + space
        day_width = font.size("00")[0] + space if last_day else 0
        left = caption.centerx - (turn_width + day_width + max(font.size(text)[0] for text in months)) // 2
        month_x = left + turn_width + day_width
        for text, anchor, x in ((f"Turn {self.turns[index][0]}:", "midleft", left),
                                (day, "midright", month_x - space), (month, "midleft", month_x)):
            picture = font.render(text, True, c.COLOR_WHITE)
            frame.blit(picture, picture.get_rect(**{anchor: (x, caption.centery)}))

    def _nations(self, index):
        return self.turns[index][1].get("nation_data", {})

    def _landmasses(self, owners):
        """Give the provinces these owners, and return the country landmasses."""
        for color, owner in owners.items():
            self.world.map_data[color]["owner"] = owner
        return country_names.landmass_blobs(self, lambda province: province["owner"])

    def _find_name_angles(self):
        """Return the name angle of each landmass on each turn.

        Each angle continues from the turn before it. Finding all of them first
        shows the same names after a jump to a turn as after playing to it.
        """
        angles = []
        old_owners, old = None, []
        for index in range(len(self)):
            owners = self._owners(index)
            if owners != old_owners:
                new = self._landmasses(owners)
                for new_index, (old_index, _change) in self.names.pairs(old, new).items():
                    new[new_index]["angle"] = readable_angle(new[new_index]["angle"], old[old_index]["angle"])
                old_owners, old = owners, new
            angles.append(tuple(blob["angle"] for blob in old))
        return angles

    def _draw_turn(self, index):
        """Return the full-size map and the country landmasses of one turn."""
        landmasses = self._landmasses(self._owners(index))
        for blob, angle in zip(landmasses, self.name_angles[index]):
            blob["angle"] = angle
        self.nation_colors = country_io.nation_colors_from(self._nations(index))
        # Fill the water before scaling. Scaling mixes the color key into the coast.
        full_map = pygame.Surface(self.id_map.get_size(), depth=32)
        full_map.fill(c.OCEAN_DARK_BLUE)
        full_map.blit(refresh_map.political_map_surface(self), (0, 0))
        return full_map, landmasses

    def _capture_groups(self, old, new):
        """Number the captured provinces. Neighbors that the same country captured share a number."""
        provinces = self.world.map_data
        captured = {provinces[color]["id"]: color for color, owner in new.items()
                    if owner != old[color] and provinces[color].get("terrain") not in refresh_map.VISUAL_WATER_MAPPING}
        groups = {}
        for first in captured.values():
            if first in groups:
                continue
            groups[first] = number = max(groups.values(), default=0) + 1
            waiting = [first]
            while waiting:
                for neighbor in provinces[waiting.pop()].get("neighbors", ()):
                    color = captured.get(neighbor)
                    if color is not None and color not in groups and new[color] == new[first]:
                        groups[color] = number
                        waiting.append(color)
        return groups

    def _capture_delays(self, index):
        """The capture delay of each map pixel between a turn and the next one."""
        old, new = self._owners(index), self._owners(index + 1)
        pixels, slots = refresh_map.filled_province_slots(self)
        if self.slot_pixels is None:
            self.slot_pixels = capture_spread.SlotPixels(slots, pixels.slot_count + 1)
        groups = self._capture_groups(old, new)
        numbers = {}
        old_owner, new_owner, group = (np.zeros(pixels.slot_count + 1, dtype=np.int32) for _ in range(3))
        for color, province in self.world.map_data.items():
            slot = pixels.slot_for(color)
            if slot is not None and province.get("terrain") not in refresh_map.VISUAL_WATER_MAPPING:
                old_owner[slot] = numbers.setdefault(old[color], len(numbers) + 1)
                new_owner[slot] = numbers.setdefault(new[color], len(numbers) + 1)
                group[slot] = groups.get(color, 0)
        captured = self.slot_pixels.of(np.flatnonzero(group))
        return capture_spread.capture_delays(slots, captured, old_owner, new_owner, group, self.world.loop_map)

    def _turn(self, index):
        return self.turn_pictures.get(index, lambda: self._draw_turn(index))

    def _turn_delays(self, index):
        return self.delays.get(index, lambda: self._capture_delays(index))

    def _prepare(self, index):
        try:
            with self.turn_lock:
                if not self.closed:
                    self._turn(index)
                    self._turn(index + 1)
                    self._turn_delays(index)
        finally:
            self.preparing = False

    def _prepare_ahead(self, index):
        if (self.prepares_ahead and not self.preparing and 0 <= index < self.last_index
                and index not in self.delays.results):
            self.preparing = True
            run_background(self._prepare, index)

    def clear_pictures(self):
        """Draw every turn again, for example with a new water color."""
        with self.turn_lock:
            for results in (self.turn_pictures, self.views, self.changes):
                results.clear()

    def close(self):
        """Wait for the worker. The game map uses the same shading caches."""
        with self.turn_lock:
            self.closed = True

    # ------------------------------------------------------------------ #
    #                               DRAWING                               #
    # ------------------------------------------------------------------ #

    def _draw_view(self, index, area, size):
        """Scale the shown area of one turn."""
        left, top, width = area
        zoom = size[0] / width
        map_w, map_h = self.world.map_w, self.world.map_h
        x0, x1 = math.floor(left), math.ceil(left + width)
        y0, y1 = max(0, math.floor(top)), min(map_h, math.ceil(top + size[1] / zoom))
        if not self.world.loop_map:
            x0, x1 = max(0, x0), min(map_w, x1)
        full_map = self._turn(index)[0]
        region = pygame.Surface((x1 - x0, y1 - y0), depth=32)
        for copy_x in range(x0 // map_w * map_w, x1, map_w):
            region.blit(full_map, (copy_x - x0, -y0))
        # Enlarge by a whole number first. Each map pixel then keeps the same size and sharp edges.
        if zoom > 1:
            region = pygame.transform.scale_by(region, math.ceil(zoom))
        region = pygame.transform.smoothscale(
            region, (max(1, round((x1 - x0) * zoom)), max(1, round((y1 - y0) * zoom))))
        view = pygame.Surface(size, depth=32)
        view.fill(c.OCEAN_DARK_BLUE)
        view.blit(region, (round((x0 - left) * zoom), round((y0 - top) * zoom)))
        return view

    def _view(self, index, area, size):
        return self.views.get((index, area, size), lambda: self._draw_view(index, area, size))

    def _find_change(self, index, area, size):
        """List the pixels that differ between a turn and the next one, with their colors and delays."""
        old, new = self._view(index, area, size), self._view(index + 1, area, size)
        xs, ys = np.nonzero(pygame.surfarray.pixels2d(old) != pygame.surfarray.pixels2d(new))
        colors = pygame.surfarray.pixels3d(old)[xs, ys].astype(np.float32)
        difference = pygame.surfarray.pixels3d(new)[xs, ys] - colors
        left, top, width = area
        map_x = np.floor(left + (xs + 0.5) * width / size[0]).astype(np.intp)
        map_y = np.floor(top + (ys + 0.5) * width / size[0]).astype(np.intp)
        map_x = map_x % self.world.map_w if self.world.loop_map else np.clip(map_x, 0, self.world.map_w - 1)
        map_y = np.clip(map_y, 0, self.world.map_h - 1)
        return xs, ys, colors, difference, self._turn_delays(index)[map_x, map_y]

    def _draw_change(self, picture, change, share):
        xs, ys, colors, difference, delays = change
        if not len(xs):
            return
        amount = np.clip((share * (1 + CAPTURE_FADE) - delays) / CAPTURE_FADE, 0, 1)
        # Other changes, such as a new country color, fade during the full turn.
        amount = np.where(np.isnan(amount), np.float32(share), amount)
        pygame.surfarray.pixels3d(picture)[xs, ys] = (colors + difference * amount[:, None]).astype(np.uint8)

    def frame(self, position, size, area=None, show_names=True):
        """Return a new picture of the map and its date.

        position counts recorded turns from 0. Position 2.5 is halfway between
        the third and the fourth turn. area is a result of shown_area, or None
        for the full map.
        """
        index = min(int(position), self.last_index)
        share = position - index if index < self.last_index else 0
        view_size = map_size(size)
        area = area or self._full_area(view_size)
        frame = pygame.Surface(size, depth=32)
        frame.fill(CAPTION_COLOR)
        frame.blit(self._view(index, area, view_size), (0, 0))
        picture = frame.subsurface((0, 0), view_size)
        if share:
            change = self.changes.get((index, area, view_size), lambda: self._find_change(index, area, view_size))
            self._draw_change(picture, change, share)
        if show_names:
            following = index + 1 if share else index
            self.names.show((index, following), self._turn(index)[1], self._turn(following)[1],
                            {**self._nations(following), **self._nations(index)})
            self.names.draw(picture, share, area)
        if index != self.drawn_index:
            self.direction = 1 if index > self.drawn_index else -1
            self.drawn_index = index
        if share:
            self._prepare_ahead(index + self.direction)

        caption = pygame.Rect(0, view_size[1], size[0], size[1] - view_size[1])
        self._draw_caption(frame, caption, index, share)
        return frame


class _MovingNames:
    """The country names between two turns. The shared label code reads this as a map screen."""

    show_country_names = True
    base_layer = "POLITICAL"
    top_ui_height = 0
    core_text_blobs = ()
    #: The landmass values that a name follows.
    FOLLOWED = ("cx", "cy", "length", "thickness", "angle")

    def __init__(self, world):
        self.session = SimpleNamespace(tactical_mode=False, selection_mode=False)
        self.world = SimpleNamespace(nation_data={}, loop_map=world.loop_map, map_w=world.map_w)
        self.camera = MapCamera(1)
        self.key = None
        self.country_text_blobs = []
        self.moves = []
        self.shown_names = {}

    def show(self, key, old, new, nations):
        """Match the landmasses of two turns. key names the turns, so one turn is matched once."""
        if key == self.key:
            return
        self.key = key
        self.world.nation_data = nations
        moves = [(blob, None, 0) for blob in old] if old is new else self._match(old, new)
        # The label code recognizes a list by its id. The earlier list still exists here, so the ids differ.
        self.country_text_blobs = [dict(blob) for blob, _change, _fade in moves]
        self.moves = moves
        names = {blob["owner"]: nations.get(blob["owner"], {}).get("name") for blob, _change, _fade in moves}
        if any(owner not in self.shown_names or self.shown_names[owner] != name for owner, name in names.items()):
            country_names.clear_country_name_cache(self)
            self.shown_names = names

    def _change(self, old, new):
        change = {field: new[field] - old[field] for field in self.FOLLOWED}
        if self.world.loop_map:
            change["cx"] = (change["cx"] + self.world.map_w / 2) % self.world.map_w - self.world.map_w / 2
        return change

    def pairs(self, old, new):
        """Match the closest landmasses of each country. Return {new index: (old index, change)}."""
        close = []
        for old_index, old_blob in enumerate(old):
            for new_index, new_blob in enumerate(new):
                if old_blob["owner"] == new_blob["owner"]:
                    change = self._change(old_blob, new_blob)
                    distance = math.hypot(change["cx"], change["cy"])
                    # A name does not travel to a distant landmass.
                    if distance <= max(old_blob["length"], new_blob["length"]):
                        close.append((distance, old_index, new_index, change))
        pairs, used = {}, set()
        for _distance, old_index, new_index, change in sorted(close, key=lambda pair: pair[:3]):
            if old_index not in used and new_index not in pairs:
                used.add(old_index)
                pairs[new_index] = old_index, change
        return pairs

    def _match(self, old, new):
        """Return (landmass, change, fade). fade is -1 for a name that disappears and 1 for a new one."""
        pairs = self.pairs(old, new)
        used = {old_index for old_index, _change in pairs.values()}
        return ([(old[old_index], change, 0) for old_index, change in pairs.values()]
                + [(blob, None, -1) for index, blob in enumerate(old) if index not in used]
                + [(blob, None, 1) for index, blob in enumerate(new) if index not in pairs])

    def draw(self, picture, share, area):
        left, top, width = area
        self.camera.pos.update(left, top)
        self.camera.zoom = picture.get_width() / width
        for shown, (blob, change, fade) in zip(self.country_text_blobs, self.moves):
            if change:
                shown.update((field, blob[field] + change[field] * share) for field in self.FOLLOWED)
            shown["opacity"] = round(255 * (share if fade > 0 else 1 - share if fade else 1))
        country_names.draw_country_names(self, picture, smooth=True)


def saved_timelapse(save_dir):
    """Read the timelapse of a save folder without loading the game."""
    turns, provinces, loop_map = load_map.read_save_map_turns(save_dir)
    id_map = pygame.image.load(os.path.join(save_dir, "id_map.png")).convert()
    return TimelapseMap(turns, provinces, id_map, loop_map)


def live_timelapse(map_screen):
    """Read the timelapse of a running game from its history in memory."""
    world = map_screen.world
    return TimelapseMap(history_io.map_turns(world.history), world.map_data, map_screen.id_map, world.loop_map)
