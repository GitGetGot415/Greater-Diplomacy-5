"""Draw the political map or the factions map at any time between the recorded turns.

The preview and the exported video show the same picture from TimelapseMap.frame,
so a player sees the video before it is exported.
"""

import math
import os
import threading
from functools import partial
from types import SimpleNamespace

import numpy as np
import pygame

import data.constants as c
from data import queries
from data.io import country_io
from data.map import history_io, load_map
from data.platform import IS_WEB, run_background
from map_logic.system32.time_handler import MINUTES_PER_DAY, MINUTES_PER_HOUR, MONTH_NAMES, date_from_day_number, day_number
from ui.camera.camera_handler import MapCamera
from ui.rendering import capture_spread, country_names, front_numbers, frontline_glow, refresh_map
from ui.rendering.font_manager import fonts

#: Video sizes by name. H.264 needs an even width and height, and Android encoders need multiples of 16.
#: Browsers encode small pictures, which also suit phones.
VIDEO_SIZES = {"720p": (1280, 720)} if IS_WEB else {"1080p": (1920, 1080), "1440p": (2560, 1440), "4K": (3840, 2160)}
#: The caption and its font, as shares of the picture height.
CAPTION_SHARE = 48 / 1080
CAPTION_FONT_SHARE = 32 / 1080
CAPTION_COLOR = c.MODAL_BG
#: The text between the turn, the date, and the time.
CAPTION_SEPARATOR = " | "
#: The smallest side of a map tile that is drawn again as the borders move.
TILE_SIZE = 128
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
        self.colors_by_id = {province["id"]: color for color, province in provinces.items()}
        map_data = {color: {field: province[field] for field in PROVINCE_FIELDS if field in province}
                    for color, province in provinces.items()}
        map_w, map_h = id_map.get_size()
        self.world = SimpleNamespace(
            map_data=map_data, id_to_province={province["id"]: province for province in map_data.values()},
            nation_data={}, loop_map=loop_map, map_w=map_w, map_h=map_h)
        self.country_colors = {}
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
        self.moves = _RecentResults(2 if self.prepares_ahead else 1, self.turn_lock)
        # Smooth borders need the captures of the turns before and after the shown one, and the worker one more.
        self.captures = _RecentResults(2 * capture_spread.MAX_SHIFT + (2 if self.prepares_ahead else 1), self.turn_lock)
        # Owner 0 is no province.
        self.owner_numbers = {None: 0}
        self.slot_owners = {}
        self.views = _RecentResults(2, threading.Lock())
        self.names = _MovingNames(self.world)
        # The places of the names, without and with instant events. The second one is found when it is needed.
        self.name_places = {False: self._find_name_places(False)}
        # The frontline numbers for each choice of their options. They are found when they are needed.
        self.fronts = {}
        # The edges of the provinces, for the frontline glow. They are found when they are needed.
        self.province_edges = None
        # Each war as (country, country, first turn, turn after the last one).
        self.wars = self._find_wars()
        # When the border passes each captured province, for each key of captures.
        self.capture_times = {}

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

    def _date_and_time(self, index, share):
        """The date and the time of day at a time between two turns. Each day between them takes the same time.

        A date that the game cannot read has no time of day.
        """
        date = self._recorded_date(index)
        first = day_number(date)
        last = day_number(self._recorded_date(index + 1)) if share else first
        if first is None or last is None:
            return date, ""
        day, minutes = divmod(math.floor((first + (last - first) * share) * MINUTES_PER_DAY), MINUTES_PER_DAY)
        hour, minute = divmod(minutes, MINUTES_PER_HOUR)
        return date_from_day_number(day) if share else date, f"{hour:02}:{minute:02}"

    def _draw_caption(self, frame, caption, index, share, show_turn, show_date, show_time):
        """Draw the turn, the date, and the time in fixed columns, so they do not shake as the time passes."""
        font = fonts.get_size(round(frame.get_height() * CAPTION_FONT_SHARE))
        date, time = self._date_and_time(index, share)
        # Each column has a width and its texts, as (text, anchor, x in the column).
        columns = []
        if show_turn:
            turn_width = font.size(f"Turn {'0' * len(str(self.turns[-1][0]))}")[0]
            columns.append((turn_width, [(f"Turn {self.turns[index][0]}", "midright", turn_width)]))
        if show_date:
            day, month = split_date(date)
            last_day, last_month = split_date(self._recorded_date(self.last_index))
            year = last_month.partition(",")[2]
            months = [f"{name},{year}" for name in MONTH_NAMES] if last_day else [last_month]
            space = font.size(" ")[0]
            day_width = font.size("00")[0] + space if last_day else 0
            month_width = max(font.size(text)[0] for text in months)
            # Center the date between the separators. It moves only when the month changes.
            month_x = day_width + (month_width - font.size(month)[0]) // 2
            columns.append((day_width + month_width, [(day, "midright", month_x - space), (month, "midleft", month_x)]))
        if show_time:
            columns.append((font.size("00:00")[0], [(time, "midleft", 0)]))
        separator = font.render(CAPTION_SEPARATOR, True, c.COLOR_WHITE)
        width = sum(column_width for column_width, _texts in columns) + separator.get_width() * (len(columns) - 1)
        left = caption.centerx - width // 2
        for number, (column_width, texts) in enumerate(columns):
            if number:
                frame.blit(separator, separator.get_rect(midleft=(left, caption.centery)))
                left += separator.get_width()
            for text, anchor, x in texts:
                picture = font.render(text, True, c.COLOR_WHITE)
                frame.blit(picture, picture.get_rect(**{anchor: (left + x, caption.centery)}))
            left += column_width

    def _countries(self, index):
        return self.turns[index][1].get("nation_data", {})

    def _show_owners(self, owners):
        """Give the provinces these owners."""
        for color, owner in owners.items():
            self.world.map_data[color]["owner"] = owner

    def _find_name_places(self, instant_events):
        """Return the places of the country names on every turn.

        Finding all of them first shows the same names after a jump to a turn as after playing to it.
        """
        places = _NamePlaces(self.names)
        old_owners = shown = None
        for index in range(len(self)):
            before = owners = self._owners(index)
            if instant_events and old_owners not in (None, owners):
                transfers = self._event_transfers(index - 1, old_owners, owners)
                before = {**owners, **{color: old_owners[color] for color in transfers}}
            for step_owners in (before, owners):
                if step_owners == shown:
                    places.add_step()
                else:
                    self._show_owners(step_owners)
                    places.add_step(country_names.landmass_blobs(self, lambda province: province["owner"]))
                    shown = step_owners
            old_owners = owners
        return places

    def _find_fronts(self, show_flags, hide_empty, short_turns, soldiers_per_manpower):
        """Return the frontline numbers of every turn. Flags and longer numbers need more space, so they can change which fronts have numbers."""
        turns = []
        for index in range(len(self)):
            provinces = self.turns[index][1].get("provinces", {})
            units = {color: provinces.get(key, {}).get("units") for color, key in self.json_keys.items()}
            turns.append((self._owners(index), units, self._countries(index)))
        return front_numbers.FrontNumbers(self.world, turns, show_flags, hide_empty, short_turns, soldiers_per_manpower)

    def _find_wars(self):
        wars, going_on = [], {}
        for index in range(len(self) + 1):
            countries = self._countries(index) if index < len(self) else {}
            pairs = {tuple(sorted((country, enemy))) for country in countries for enemy in queries.get_enemies(country, countries)}
            for pair in sorted(going_on.keys() - pairs):
                wars.append((*pair, going_on.pop(pair), index))
            for pair in pairs - going_on.keys():
                going_on[pair] = index
        return wars

    def _border_time(self, position, smooth, instant_events, turn, starts, involves):
        """Return when the borders of a war that starts or ends on this turn start or stop to move.

        involves(province, winner, loser) selects the captures. The borders of a
        war can move before its first turn and after its last one.
        """
        shift = capture_spread.MAX_SHIFT if smooth else 0
        # A capture that cannot be visible yet does not change the picture.
        last = min(turn + shift if starts else turn, self.last_index, math.ceil(position + shift))
        times = [turn]
        for index in range(max(0, turn - 1 if starts else turn - 1 - shift), last):
            key = index, smooth, instant_events
            if key not in self.capture_times:
                with self.turn_lock:
                    if key not in self.capture_times:
                        self._find_captures(*key)
            times += [start if starts else end for province, winner, loser, start, end in self.capture_times[key]
                      if involves(province, winner, loser)]
        return min(times) if starts else max(times)

    def _war_opacity(self, position, fade, border_time):
        """Return a table that tells for each pair of owner numbers how visible their war is, from 0 to 1."""
        # More owners can get a number while this looks at other turns. They are not in the picture.
        numbers = dict(self.owner_numbers)
        table = np.zeros((len(numbers),) * 2, dtype=np.float32)
        lead = front_numbers.MAX_LEAD
        for first, second, start, end in self.wars:
            if (first not in numbers or second not in numbers
                    or not start - lead <= position < end + lead + fade):
                continue

            def involves(_province, winner, loser):
                return {winner, loser} == {first, second}

            # A war at the start or the end of the recording does not appear or disappear.
            starts = border_time(start, True, involves) if start and position < start + fade else -math.inf
            ends = border_time(end, False, involves) if end < len(self) and position >= end else math.inf
            pair = numbers[first], numbers[second]
            table[pair] = table[pair[::-1]] = max(table[pair], front_numbers.fade_opacity(position, starts, ends, fade))
        return table

    def _front_points(self, position, moves, fade, border_time):
        """Return the map points on the borders between countries at war, and their opacity.

        moves has the moving borders, or None on a recorded turn.
        """
        index = int(position)
        if self.province_edges is None or index not in self.slot_owners:
            # The worker uses the same shading caches and owner numbers.
            with self.turn_lock:
                if self.province_edges is None:
                    self.province_edges = frontline_glow.ProvinceEdges(
                        refresh_map.filled_province_slots(self)[1], self.world.loop_map)
                self._slot_owners(index)
        war_opacity = self._war_opacity(position, fade, border_time)
        if moves is None:
            return self.province_edges.fronts(self.slot_owners[index], war_opacity)
        still = self.province_edges.fronts(self.slot_owners[index], war_opacity, moves.moving)
        return [np.concatenate(parts) for parts in zip(still, moves.front_points(war_opacity))]

    def _colors(self, index, factions):
        """Return the color of each country on a turn. factions uses the colors of the factions map."""
        countries = self._countries(index)
        colors = country_io.country_colors_from(countries)
        if factions:
            get_color = refresh_map.faction_view_colors(countries, colors)
            colors = {country: get_color(country) for country in countries}
        return colors

    def _draw_turn(self, index, factions):
        """Return the full-size map of one turn."""
        self._show_owners(self._owners(index))
        self.country_colors = self._colors(index, factions)
        # Fill the water before scaling. Scaling mixes the color key into the coast.
        full_map = pygame.Surface(self.id_map.get_size(), depth=32)
        full_map.fill(c.OCEAN_DARK_BLUE)
        full_map.blit(refresh_map.political_map_surface(self), (0, 0))
        return full_map

    def _changed_land(self, old, new):
        """Return the land provinces that have a new owner."""
        return [color for color, owner in new.items()
                if owner != old[color] and self.world.map_data[color].get("terrain") not in refresh_map.VISUAL_WATER_MAPPING]

    def _event_transfers(self, index, old, new):
        """Return the land that changed its owner after a turn without a capture, such as in a peace deal or a release.

        History does not record the reason. Land is captured only by units that
        entered it, from a country that is still an enemy, is gone, or never owned it.
        """
        def at_war(turn, first, second):
            countries = self._countries(turn)
            return any(two in countries.get(one, {}).get("at_war_with", ()) for one, two in ((first, second), (second, first)))

        entered = {}
        for color, key in self.json_keys.items():
            for unit in self.turns[index + 1][1].get("provinces", {}).get(key, {}).get("units", ()):
                origin = unit.get("_previous_province_id")
                if origin is not None:
                    # A fast unit can take the province that it came from and move on in the same turn.
                    for province in (self.world.map_data[color]["id"], origin):
                        entered.setdefault(province, set()).add(unit.get("owner"))
        living = set(new.values())
        transfers = set()
        for color in self._changed_land(old, new):
            loser, winner = old[color], new[color]
            enemies = (loser in c.OWNERLESS_OWNERS or at_war(index + 1, loser, winner)
                       or loser not in living and at_war(index, loser, winner))
            if not enemies or not entered.get(self.world.map_data[color]["id"], set()) - {loser}:
                transfers.add(color)
        return transfers

    def _capture_groups(self, new, changed):
        """Number the captured provinces. Neighbors that the same country captured share a number."""
        provinces = self.world.map_data
        captured = {provinces[color]["id"]: color for color in changed}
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

    def _capture_entries(self, index, old, new, groups):
        """Return pairs of a captured province and the province that its units came from."""
        colors = self.colors_by_id
        snapshots = self.turns[index + 1][1].get("provinces", {})
        entries = set()
        for color, group in groups.items():
            units = snapshots.get(self.json_keys[color], {}).get("units", ())
            # An ally can take land for a country that has no units there.
            units = ([unit for unit in units if unit.get("owner") == new[color]]
                     or [unit for unit in units if unit.get("owner") != old[color]])
            neighbors = self.world.map_data[color].get("neighbors", ())
            for origin in {unit.get("_previous_province_id") for unit in units}.intersection(neighbors):
                if origin in colors and groups.get(colors[origin]) != group:
                    entries.add((color, colors[origin]))
        return entries

    def _slot_owners(self, index):
        """Return the owner number of each province slot on a turn."""
        if index not in self.slot_owners:
            pixels = refresh_map.filled_province_slots(self)[0]
            owners = self._owners(index)
            slot_owners = np.zeros(pixels.slot_count + 1, dtype=np.int32)
            for color, province in self.world.map_data.items():
                slot = pixels.slot_for(color)
                if slot is not None:
                    water = refresh_map.VISUAL_WATER_MAPPING.get(province.get("terrain"))
                    slot_owners[slot] = self.owner_numbers.setdefault(water or owners[color], len(self.owner_numbers))
            self.slot_owners[index] = slot_owners
        return self.slot_owners[index]

    def _find_captures(self, index, smooth, instant_events):
        """Return the pixels that change owner between a turn and the next one, and their delays, as (xs, ys, delays)."""
        old, new = self._owners(index), self._owners(index + 1)
        pixels, slots = refresh_map.filled_province_slots(self)
        if self.slot_pixels is None:
            self.slot_pixels = capture_spread.SlotPixels(slots, pixels.slot_count + 1)
        transfers = self._event_transfers(index, old, new) if instant_events else ()
        groups = self._capture_groups(new, [color for color in self._changed_land(old, new) if color not in transfers])
        group = np.zeros(pixels.slot_count + 1, dtype=np.int32)
        for color, number in groups.items():
            slot = pixels.slot_for(color)
            if slot is not None:
                group[slot] = number
        old_owner, new_owner = self._slot_owners(index), self._slot_owners(index + 1)
        captured = xs, ys = self.slot_pixels.of(np.flatnonzero(group))
        entries = [(pixels.slot_for(color), pixels.slot_for(origin))
                   for color, origin in self._capture_entries(index, old, new, groups)]
        entries = [pair for pair in entries if None not in pair]
        delays = capture_spread.capture_delays(
            slots, captured, old_owner, new_owner, group, self.world.loop_map, entries)[captured]
        if smooth:
            water = [self.owner_numbers.get(name, 0) for name in refresh_map.VISUAL_WATER_MAPPING.values()]
            land = ~np.isin(old_owner, [0, *water])
            own_slots = slots[captured]
            members_of = group[own_slots]
            for number in np.unique(members_of).tolist():
                members = np.flatnonzero(members_of == number)
                owner = new_owner[own_slots[members[0]]]
                delays[members] = capture_spread.front_delays(
                    slots, (xs[members], ys[members]), delays[members], index, self.last_index,
                    lambda turn: self._slot_owners(turn) == owner, land, self.world.loop_map)
        times = []
        for color in groups:
            slot = pixels.slot_for(color)
            passed = delays[slots[captured] == slot] if slot is not None else ()
            if len(passed):
                times.append((self.world.map_data[color]["id"], new[color], old[color],
                              index + float(passed.min()), index + float(passed.max())))
        # The drawing thread reads this without a lock, so store only a complete list.
        self.capture_times[index, smooth, instant_events] = times
        if transfers:
            # This land changes at once, when the next turn starts.
            event_slots = [slot for slot in map(pixels.slot_for, transfers) if slot is not None]
            event_xs, event_ys = self.slot_pixels.of(event_slots)
            xs, ys = np.concatenate((xs, event_xs)), np.concatenate((ys, event_ys))
            delays = np.concatenate((delays, np.ones(len(event_xs), dtype=delays.dtype)))
        return xs, ys, delays

    def _find_moves(self, index, smooth, instant_events, factions):
        """Return the moving borders between a turn and the next one."""
        # A smooth border can pass captured land some turns early or late.
        shift = capture_spread.MAX_SHIFT if smooth else 0
        turns = range(max(0, index - shift), min(self.last_index, index + shift + 1))
        slots = refresh_map.filled_province_slots(self)[1]
        shown_slots = refresh_map.shown_province_slots(self)[1]
        slot_owners = {turn: self._slot_owners(turn) for turn in (*turns, turns[-1] + 1)}
        numbers = self.owner_numbers
        layers, moving = [], []
        for turn in turns:
            xs, ys, delays = self.captures.get((turn, smooth, instant_events),
                                               lambda: self._find_captures(turn, smooth, instant_events))
            delays = delays + (turn - index)
            layer = np.full(slots.shape, np.nan, dtype=np.float32)
            layer[xs, ys] = delays
            layers.append((turn, layer))
            # The recorded maps already show the earlier captures and do not show the later ones.
            shown = delays > 0 if turn < index else delays <= 1 if turn > index else slice(None)
            moving.append((xs[shown], ys[shown]))

        others = [turn for turn in slot_owners if turn not in (index, index + 1)]
        old_colors = self._owner_colors(factions, numbers, index, index + 1, *others)
        new_colors = self._owner_colors(factions, numbers, index + 1, index, *others)
        new_color = (old_colors != new_colors).any(axis=1)
        fades = np.any([new_color[owners] for owners in slot_owners.values()], axis=0)
        moving.append(self.slot_pixels.of(np.flatnonzero(fades)))
        is_land = np.array([owner is not None and owner not in c.OWNERLESS_OWNERS for owner in numbers])
        moves = _MovingBorders(self._turn(index, factions), self._turn(index + 1, factions), old_colors, new_colors, is_land, self.world.loop_map)
        for rect, window in self._tiles_near(*(np.concatenate(places) for places in zip(*moving))):
            window_slots = slots[window]
            moves.add_tile(rect, slot_owners[turns[0]][window_slots],
                           [(turn - index, layer[window], slot_owners[turn + 1][window_slots]) for turn, layer in layers],
                           slot_owners[index][shown_slots[window]] > 0, fades[window_slots].any())
        # Smooth borders are between their recorded places when the turn starts. The worker draws them ahead of time here.
        moves.show(0)
        return moves

    def _owner_colors(self, factions, owners, *turns):
        """Return the color of each owner on the first of these turns that has it."""
        colors = {}
        for turn in reversed(turns):
            colors.update(self._colors(turn, factions))
        colors.update({None: c.COLOR_BLACK, "Ocean": c.OCEAN_DARK_BLUE})
        return np.array([colors.get(owner, refresh_map.UNOWNED_COLOR) for owner in owners], dtype=np.float32)

    def _tiles_near(self, xs, ys):
        """Yield (rect, window) for each map tile whose shading can change with these pixels.

        window selects the tile and the pixels around it that its shading needs.
        """
        reach = refresh_map.EDGE_BAND_REACH
        lengths = self.world.map_w, self.world.map_h
        edges = [np.linspace(0, length, max(1, length // TILE_SIZE) + 1).astype(np.intp) for length in lengths]
        columns, rows = (np.repeat(np.arange(len(edge) - 1), np.diff(edge)) for edge in edges)
        # A tile is wider than the shading reaches, so these corners find every tile.
        near = {place for dx in (-reach, reach) for dy in (-reach, reach)
                for place in np.unique(columns[(xs + dx) % lengths[0]] * len(rows) + rows[(ys + dy) % lengths[1]]).tolist()}
        for place in sorted(near):
            starts = divmod(place, len(rows))
            (x0, x1), (y0, y1) = (edge[start:start + 2].tolist() for edge, start in zip(edges, starts))
            # The shading of the full map also continues across the map edges.
            window = np.ix_(np.arange(x0 - reach, x1 + reach) % lengths[0], np.arange(y0 - reach, y1 + reach) % lengths[1])
            yield pygame.Rect(x0, y0, x1 - x0, y1 - y0), window

    def _turn(self, index, factions):
        return self.turn_pictures.get((index, factions), lambda: self._draw_turn(index, factions))

    def _turn_moves(self, *key):
        return self.moves.get(key, lambda: self._find_moves(*key))

    def _prepare(self, *key):
        try:
            with self.turn_lock:
                if not self.closed:
                    self._turn_moves(*key)
        finally:
            self.preparing = False

    def _prepare_ahead(self, index, *options):
        key = index, *options
        if (self.prepares_ahead and not self.preparing and 0 <= index < self.last_index
                and key not in self.moves.results):
            self.preparing = True
            run_background(self._prepare, *key)

    def clear_pictures(self):
        """Draw every turn again after a map setting changes."""
        with self.turn_lock:
            self.slot_pixels = self.province_edges = None
            self.slot_owners.clear()
            self.capture_times.clear()
            for results in (self.turn_pictures, self.captures, self.moves, self.views):
                results.clear()

    def close(self):
        """Wait for the worker. The game map uses the same shading caches."""
        with self.turn_lock:
            self.closed = True

    # ------------------------------------------------------------------ #
    #                               DRAWING                               #
    # ------------------------------------------------------------------ #

    def _draw_view(self, full_map, area, size):
        """Scale the shown area of a full-size map."""
        left, top, width = area
        zoom = size[0] / width
        map_w, map_h = self.world.map_w, self.world.map_h
        x0, x1 = math.floor(left), math.ceil(left + width)
        y0, y1 = max(0, math.floor(top)), min(map_h, math.ceil(top + size[1] / zoom))
        if not self.world.loop_map:
            x0, x1 = max(0, x0), min(map_w, x1)
        if 0 <= x0 and x1 <= map_w:
            region = full_map.subsurface((x0, y0, x1 - x0, y1 - y0))
        else:
            # A looping map continues across its edge.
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

    def frame(self, position, size, area=None, show_names=True, factions=False, smooth=False, instant_events=False, show_fronts=False,
              front_fade=0, front_flags=False, hide_empty=True, front_glow=False, short_turns=front_numbers.SHORT_TURNS,
              show_turn=True, show_date=True, show_time=False, soldiers_per_manpower=None):
        """Return a new picture of the map and its caption.

        position counts recorded turns from 0. Position 2.5 is halfway between
        the third and the fourth turn. area is a result of shown_area, or None
        for the full map. factions shows the factions map instead of the
        political map, with the names of the factions. smooth moves the borders and names without a stop at each
        turn, so they are not always at their recorded place on a turn.
        instant_events changes land at once if no units captured it, and the
        names with it. show_fronts adds the soldiers on each side of a frontline.
        front_flags adds the flags of the countries on each side. hide_empty
        hides the number of a side with 0 soldiers, and short_turns the numbers
        of the fronts that last at most this many turns. front_glow
        highlights the borders between countries at war. front_fade is the time
        that the numbers and the glow take to appear or disappear, in turns.
        show_turn, show_date, and show_time select the parts of the caption.
        soldiers_per_manpower changes the frontline numbers. None is the default of the game.
        """
        index = min(int(position), self.last_index)
        share = position - index if index < self.last_index else 0
        view_size = map_size(size)
        area = area or self._full_area(view_size)
        frame = pygame.Surface(size, depth=32)
        frame.fill(CAPTION_COLOR)
        moves = None
        if share or smooth and index < self.last_index:
            moves = self._turn_moves(index, smooth, instant_events, factions)
            moves.show(share)
            full_map, version = moves.picture, moves.version
        else:
            full_map, version = self._turn(index, factions), (index, factions)
        frame.blit(self.views.get((version, area, view_size), lambda: self._draw_view(full_map, area, view_size)), (0, 0))
        picture = frame.subsurface((0, 0), view_size)
        # The numbers and the glow of a war start and end with its moving borders.
        border_time = partial(self._border_time, index + share, smooth, instant_events)
        if front_glow:
            frontline_glow.draw(picture, area, *self._front_points(index + share, moves, front_fade, border_time),
                                self.world.map_w if self.world.loop_map else None)
        # How much each recorded turn counts for the places of the names and numbers.
        turns, weights = [index, min(index + 1, self.last_index)], [1 - share, share]
        if smooth:
            turns, weights = capture_spread.turn_weights(np.array([index + share]), self.last_index)
            turns, weights = turns.tolist(), weights[0]
        if show_names:
            if instant_events not in self.name_places:
                # The worker also changes the owners in world.map_data.
                with self.turn_lock:
                    self.name_places[instant_events] = self._find_name_places(instant_events)
            places = self.name_places[instant_events]
            if smooth:
                self.names.show_smooth(places, index, turns, weights, self._countries)
            else:
                following = index + 1 if share else index
                new = places.before_events(following) if share else places.after_events(index)
                self.names.show((places, index, following), places.after_events(index), new,
                                {**self._countries(following), **self._countries(index)}, share)
            self.names.base_layer = "FACTIONS" if factions else "POLITICAL"
            self.names.draw(picture, area)
        if show_fronts:
            key = front_flags, hide_empty, short_turns, soldiers_per_manpower
            if key not in self.fronts:
                self.fronts[key] = self._find_fronts(*key)
            fronts = self.fronts[key]
            fronts.draw(picture, area, fronts.at(index + share, turns, weights, front_fade, border_time))
        if index != self.drawn_index:
            self.direction = 1 if index > self.drawn_index else -1
            self.drawn_index = index
        if share:
            self._prepare_ahead(index + self.direction, smooth, instant_events, factions)

        caption = pygame.Rect(0, view_size[1], size[0], size[1] - view_size[1])
        self._draw_caption(frame, caption, index, share, show_turn, show_date, show_time)
        return frame


class _MovingBorders:
    """The full-size map between two turns. The normal shading of the game follows the borders as they move."""

    def __init__(self, old_map, new_map, old_colors, new_colors, is_land, loop_map):
        self.old_map, self.new_map = old_map, new_map
        self.old_colors, self.new_colors = old_colors, new_colors
        self.is_land = is_land
        self.loop_map = loop_map
        self.picture = old_map.copy()
        #: A new object each time the picture changes, so a scaled view knows its picture.
        self.version = object()
        self.tiles = []
        #: The pixels of all tiles.
        self.moving = np.zeros(old_map.get_size(), dtype=bool)

    def add_tile(self, rect, old, captures, is_province, fades):
        """Add a part of the map that changes. The arrays also cover the pixels around it that its shading needs.

        old holds the owners before all captures. captures has (turn, delays, new
        owners) for each turn in order. Turn 0 is the shown one.
        """
        layers, before, after = [], [], []
        for turn, delays, new in captures:
            changes = ~np.isnan(delays)
            count = np.count_nonzero(changes)
            if count:
                # A map without province gaps also has no line at a moving border.
                layers.append((delays, new, changes & is_province & c.SHOW_PROVINCE_GAPS, count))
                before.append(count if turn < 0 else 0)
                after.append(count if turn <= 0 else 0)
        # With these numbers of captured pixels, the tile looks as on a recorded turn.
        recorded = {tuple(before): self.old_map, tuple(after): self.new_map}
        self.tiles.append(SimpleNamespace(rect=rect, old=old, layers=layers, is_province=is_province, fades=fades,
                                          recorded=recorded, shown=(tuple(before), None), share=0, borders=(None, None)))
        self.moving[rect.left:rect.right, rect.top:rect.bottom] = True

    @staticmethod
    def _owners(tile, captured, counts):
        owners = tile.old
        for layer, count, (_delays, new, _lines, _total) in zip(captured, counts, tile.layers):
            if count:
                owners = np.where(layer, new, owners)
        return owners

    def front_points(self, war_opacity):
        """Return the points on borders between countries at war in the shown picture, and their opacity."""
        width, height = self.picture.get_size()
        reach = refresh_map.EDGE_BAND_REACH
        inner = slice(reach, 1 - reach), slice(reach, 1 - reach)
        found = [(np.empty((0, 2)), np.empty(0))]
        for tile in self.tiles:
            counts = tile.shown[0]
            if tile.borders[0] != counts:
                owners = self._owners(tile, [delays <= tile.share for delays, *_rest in tile.layers], counts)[inner].copy()
                # The map ends here, so the pixels on its other side are not neighbors.
                if tile.rect.right == width and not self.loop_map:
                    owners[-1] = owners[-2]
                if tile.rect.bottom == height:
                    owners[:, -1] = owners[:, -2]
                tile.borders = counts, frontline_glow.pixel_borders(owners, *tile.rect.topleft)
            points, first, second = tile.borders[1]
            opacities = war_opacity[first, second]
            at_war = opacities > 0
            found.append((points[at_war], opacities[at_war]))
        return [np.concatenate(parts) for parts in zip(*found)]

    def show(self, share):
        """Change the picture to this share of the turn."""
        colors = self.old_colors + (self.new_colors - self.old_colors) * share
        values = refresh_map.shaded_pixel_values(self.picture, colors.astype(np.uint8))
        reach = refresh_map.EDGE_BAND_REACH
        inner = slice(reach, -reach), slice(reach, -reach)
        for tile in self.tiles:
            captured = [delays <= share for delays, _new, _lines, _total in tile.layers]
            counts = tuple(np.count_nonzero(layer) for layer in captured)
            shown = counts, share if tile.fades else None
            if shown == tile.shown:
                continue
            tile.shown, tile.share = shown, share
            self.version = object()
            if not tile.fades and counts in tile.recorded:
                self.picture.blit(tile.recorded[counts], tile.rect, tile.rect)
                continue
            owners = self._owners(tile, captured, counts)
            line = np.zeros(owners.shape, dtype=bool)
            levels = refresh_map.shading_levels(owners, self.is_land[owners])
            # Borders and the lines between provinces are black.
            for layer, count, (_delays, _new, lines, total) in zip(captured, counts, tile.layers):
                # A capture that did not start, or is complete, has no moving border.
                if 0 < count < total:
                    line |= refresh_map.border_line(owners, lines & layer, lines & ~layer)
            picture = values[levels, owners * (tile.is_province & ~line)]
            pygame.surfarray.pixels2d(self.picture)[tile.rect.left:tile.rect.right, tile.rect.top:tile.rect.bottom] = picture[inner]


class _NamePlaces:
    """The place of each country name on every turn, before and after the events of the turn.

    Names move between turns. A change between the two steps of one turn shows
    at once. Without instant events, the two steps are the same.
    """

    def __init__(self, names):
        self.names = names
        #: The landmasses of each step. Each turn has two steps.
        self.steps = []
        #: Each name as {step: landmass} for the steps that it is there, and the names of the last step.
        self.tracks = []
        self.last_tracks = []

    def before_events(self, turn):
        return self.steps[2 * turn]

    def after_events(self, turn):
        return self.steps[2 * turn + 1]

    def add_step(self, landmasses=None):
        """Continue the names on the next step. landmasses is None if no land changed."""
        old = self.steps[-1] if self.steps else []
        if landmasses is None:
            landmasses = old
        else:
            pairs = self.names.pairs(old, landmasses)
            old_tracks, self.last_tracks = self.last_tracks, []
            for index, blob in enumerate(landmasses):
                if index in pairs:
                    old_index = pairs[index][0]
                    # The angle of a name continues from the step before it.
                    blob["angle"] = country_names.readable_angle(blob["angle"], old[old_index]["angle"])
                    self.last_tracks.append(old_tracks[old_index])
                else:
                    self.tracks.append({})
                    self.last_tracks.append(self.tracks[-1])
        step = len(self.steps)
        self.steps.append(landmasses)
        for track, blob in zip(self.last_tracks, landmasses):
            track[step] = self.names.continued(track[step - 1], blob) if step - 1 in track else blob


class _MovingNames:
    """The country names between two turns. The shared label code reads this as a map screen."""

    show_country_names = True
    base_layer = "POLITICAL"
    top_ui_height = 0
    core_text_blobs = ()
    #: The landmass values that a name follows.
    FOLLOWED = ("cx", "cy", "length", "thickness", "angle")
    #: A smooth name also follows the size that hides the names of small landmasses.
    BLENDED = (*FOLLOWED, "count")

    def __init__(self, world):
        self.session = SimpleNamespace(tactical_mode=False, selection_mode=False)
        self.world = SimpleNamespace(nation_data={}, loop_map=world.loop_map, map_w=world.map_w)
        self.camera = MapCamera(1)
        self.key = None
        self.country_text_blobs = []
        self.moves = []
        self.shown_names = {}

    def show(self, key, old, new, countries, share):
        """Show the names at a share of the time between two turns. key names the turns, so one turn is matched once."""
        if key != self.key:
            self.key = key
            self.moves = [(blob, None, 0) for blob in old] if old is new else self._match(old, new)
            self._set_names([blob for blob, _change, _fade in self.moves], countries)
        for shown, (blob, change, fade) in zip(self.country_text_blobs, self.moves):
            if change:
                shown.update((field, blob[field] + change[field] * share) for field in self.FOLLOWED)
            shown["opacity"] = round(255 * (share if fade > 0 else 1 - share if fade else 1))

    def show_smooth(self, name_places, turn, turns, weights, countries_of):
        """Show each name at the mix of its places on several turns. countries_of returns the countries of a turn."""
        key = name_places, "smooth", turn, *turns
        if key != self.key:
            self.key = key
            steps = [step for number in turns for step in (2 * number, 2 * number + 1)]
            blobs, places = [], []
            for track in name_places.tracks:
                if any(step in track for step in steps):
                    first, last = min(track), max(track)
                    # A name that is not there keeps its closest place while it fades.
                    known = [track[max(first, min(step, last))] for step in steps]
                    blobs.append(track[max(first, min(2 * turn + 1, last))])
                    places.append([[*(blob[field] for field in self.BLENDED), step in track] for step, blob in zip(steps, known)])
            places = np.array(places, dtype=float).reshape(len(blobs), len(turns), 2, len(self.BLENDED) + 1)
            before, after = places[:, :, 0], places[:, :, 1]
            # Mix the places without the jumps at events. Then add the jumps until the shown turn, so each shows at once.
            jumps = np.cumsum(after - before, axis=1)
            shown = turns.index(turn)
            self.moves = after - jumps + jumps[:, shown:shown + 1]
            countries = {}
            for number in sorted(turns, key=lambda number: -abs(number - turn)):
                countries.update(countries_of(number))
            self._set_names(blobs, countries)
        if self.country_text_blobs:
            for shown, (*place, opacity) in zip(self.country_text_blobs, np.einsum("nti,t->ni", self.moves, weights).tolist()):
                shown.update(zip(self.BLENDED, place), opacity=round(255 * max(0, min(opacity, 1))))
                # The mix gives 0.9999 for one province, and the label code hides a name with less than one.
                shown["count"] = round(shown["count"])

    def _set_names(self, blobs, countries):
        self.world.nation_data = countries
        # The label code recognizes a list by its id. The earlier list still exists here, so the ids differ.
        self.country_text_blobs = [dict(blob) for blob in blobs]
        names = {blob["owner"]: [countries.get(blob["owner"], {}).get(field) for field in ("name", "faction")] for blob in blobs}
        if any(owner not in self.shown_names or self.shown_names[owner] != name for owner, name in names.items()):
            country_names.clear_country_name_cache(self)
            self.shown_names = names

    def _change(self, old, new):
        change = {field: new[field] - old[field] for field in self.FOLLOWED}
        if self.world.loop_map:
            change["cx"] = (change["cx"] + self.world.map_w / 2) % self.world.map_w - self.world.map_w / 2
        return change

    def continued(self, old, new):
        """Return the new landmass with its values counted on from the old one, past the edge of a looping map."""
        change = self._change(old, new)
        return {**new, **{field: old[field] + change[field] for field in self.FOLLOWED}}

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

    def draw(self, picture, area):
        left, top, width = area
        self.camera.pos.update(left, top)
        self.camera.zoom = picture.get_width() / width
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
