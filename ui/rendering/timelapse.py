"""Draw the political map of each recorded turn for the timelapse preview and video.

The preview and the exported video show the same picture from TimelapseMap.frame,
so a player sees the video before it is exported.
"""

import math
import os
from types import SimpleNamespace

import pygame

import data.constants as c
from data.io import country_io
from data.map import history_io, load_map
from data.platform import IS_WEB
from ui.camera.camera_handler import MapCamera
from ui.rendering import country_names, refresh_map
from ui.rendering.font_manager import fonts

#: The largest frame. Browsers encode smaller frames, which also suit phones.
MAX_FRAME_SIZE = (1280, 720) if IS_WEB else (1920, 1080)
#: H.264 needs an even width and height. Android encoders need multiples of 16.
FRAME_SIZE_STEP = 16 if IS_WEB else 2
CAPTION_HEIGHT = 48
CAPTION_COLOR = c.MODAL_BG
CAPTION_FONT = "heading1"
#: Province fields that drawing needs. The owner comes from the shown turn.
PROVINCE_FIELDS = ("id", "terrain", "center", "neighbors")


def turn_label(turn, snapshot):
    """The turn number and its date, as the caption and the History screen show them."""
    return f"Turn {turn}: {snapshot.get('date_str', '')}".rstrip(": ")


class TimelapseMap:
    """A map that can show any recorded turn, without a running game.

    turns maps turn numbers to snapshots with history_io.MAP_FIELDS.
    provinces maps id_map colors to province records with a json_key.
    """

    # The label code reads these from a map screen. A timelapse has no fog, menus, or tilt.
    show_country_names = True
    base_layer = "POLITICAL"
    top_ui_height = 0
    extreme_hidden_provinces = frozenset()
    core_text_blobs = ()

    def __init__(self, turns, provinces, id_map, loop_map, max_size=MAX_FRAME_SIZE):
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

        # A map never grows, because that adds no detail.
        scale = min(max_size[0] / map_w, (max_size[1] - CAPTION_HEIGHT) / map_h, 1)
        self.map_size = tuple(max(1, int(length * scale)) for length in (map_w, map_h))
        # The caption color fills the pixels that rounding up adds.
        self.frame_size = tuple(math.ceil(length / FRAME_SIZE_STEP) * FRAME_SIZE_STEP
                                for length in (self.map_size[0], self.map_size[1] + CAPTION_HEIGHT))
        self.camera = MapCamera(self.map_size[0] / map_w)

    def __len__(self):
        return len(self.turns)

    def turn_number(self, index):
        return int(self.turns[index][0])

    def _show_turn(self, snapshot):
        owners = snapshot.get("provinces", {})
        for color, province in self.world.map_data.items():
            province["owner"] = owners.get(self.json_keys[color], {}).get("owner", "Unclaimed")
        self.world.nation_data = snapshot.get("nation_data", {})
        self.nation_colors = country_io.nation_colors_from(self.world.nation_data)

    def frame(self, index, show_names=True):
        """Return a new surface of frame_size with the map and the date of one turn."""
        turn, snapshot = self.turns[index]
        self._show_turn(snapshot)
        # Fill the water before scaling. Scaling mixes the color key into the coast.
        full_map = pygame.Surface(self.id_map.get_size())
        full_map.fill(c.OCEAN_DARK_BLUE)
        full_map.blit(refresh_map.political_map_surface(self), (0, 0))

        frame = pygame.Surface(self.frame_size)
        frame.fill(CAPTION_COLOR)
        map_area = frame.subsurface(((self.frame_size[0] - self.map_size[0]) // 2, 0), self.map_size)
        map_area.blit(pygame.transform.smoothscale(full_map, self.map_size), (0, 0))
        if show_names:
            country_names.clear_country_name_cache(self)
            self.country_text_blobs = country_names.landmass_blobs(self, lambda province: province["owner"])
            country_names.draw_country_names(self, map_area)

        caption = pygame.Rect(0, self.map_size[1], self.frame_size[0], self.frame_size[1] - self.map_size[1])
        text = fonts.get(CAPTION_FONT).render(turn_label(turn, snapshot), True, c.COLOR_WHITE)
        frame.blit(text, text.get_rect(center=caption.center))
        return frame


def saved_timelapse(save_dir):
    """Read the timelapse of a save folder without loading the game."""
    turns, provinces, loop_map = load_map.read_save_map_turns(save_dir)
    id_map = pygame.image.load(os.path.join(save_dir, "id_map.png")).convert()
    return TimelapseMap(turns, provinces, id_map, loop_map)


def live_timelapse(map_screen):
    """Read the timelapse of a running game from its history in memory."""
    world = map_screen.world
    return TimelapseMap(history_io.map_turns(world.history), world.map_data, map_screen.id_map, world.loop_map)
