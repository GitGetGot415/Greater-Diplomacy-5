"""Draw a fiery glow along the borders between countries at war."""

import math
from functools import lru_cache

import numpy as np
import pygame

#: The colors from the edge of the glow to its middle, as (heat, color, opacity from 0 to 1).
#: No color is darker than the one before it, so the hottest of two flames always covers the other.
FIRE = ((0, (120, 10, 0), 0), (0.35, (205, 45, 0), 0.4), (0.7, (255, 120, 10), 0.85), (0.9, (255, 200, 70), 1), (1, (255, 245, 180), 1))
#: How far the glow reaches from a border, as a share of the picture width, and at least in map pixels.
REACH_SHARE = 1 / 110
REACH_MAP_PIXELS = 7
#: The flames along a border have this many sizes, from the smallest share of the reach to all of it.
FLAME_SIZES = 8
SMALLEST_FLAME = 0.55
#: The length of the waves of large and small flames along a border, in reaches.
WAVE_LENGTHS = (3.1, 5.3, 9.7)
#: The number of different opacities while the glow appears or disappears.
OPACITY_STEPS = 32


def _edges(values):
    """Return (xs, ys, across, first, second) for each pixel with another value than the pixel to its right or below it.

    across is True for the pixel to the right. The last column and row are only neighbors.
    """
    parts = []
    here = values[:-1, :-1]
    for across, near in ((True, values[1:, :-1]), (False, values[:-1, 1:])):
        xs, ys = np.nonzero(here != near)
        parts.append((xs, ys, np.full(len(xs), across), here[xs, ys], near[xs, ys]))
    return [np.concatenate(part) for part in zip(*parts)]


def _middles(xs, ys, across):
    """The points in the middle between two pixels."""
    return np.column_stack((np.where(across, xs + 1, xs + 0.5), np.where(across, ys + 0.5, ys + 1)))


class ProvinceEdges:
    """The edges of all provinces. Building this once reads the full map."""

    def __init__(self, slots, loop_map):
        slots = np.concatenate((slots, slots[:1] if loop_map else slots[-1:]))
        self.xs, self.ys, across, self.first, self.second = _edges(np.concatenate((slots, slots[:, -1:]), axis=1))
        self.points = _middles(self.xs, self.ys, across)

    def fronts(self, slot_owners, war_opacity, moving=None):
        """Return the points on borders between countries at war, and their opacity.

        war_opacity is a table for each pair of owner numbers. moving marks the
        pixels of the map where the borders move. They are not included.
        """
        opacities = war_opacity[slot_owners[self.first], slot_owners[self.second]]
        found = np.flatnonzero(opacities)
        if moving is not None:
            found = found[~moving[self.xs[found], self.ys[found]]]
        return self.points[found], opacities[found]


def pixel_borders(owners, left, top):
    """Return the points on borders in a part of the map, and the owner numbers on both sides.

    owners has the owner number of each pixel, with one more column and row.
    """
    xs, ys, across, first, second = _edges(owners)
    return _middles(xs, ys, across) + (left, top), first, second


@lru_cache(maxsize=2 * OPACITY_STEPS)
def _flames(reach, strength):
    """Return round flames of each size. Their colors are multiplied by their opacity. strength is the opacity in OPACITY_STEPS."""
    heats, colors, opacities = zip(*FIRE)
    flames = []
    for size in np.linspace(SMALLEST_FLAME, 1, FLAME_SIZES):
        radius = max(1.0, reach * size)
        half = math.ceil(radius)
        places = np.arange(-half, half + 1)
        heat = np.clip(1 - np.hypot(places[:, None], places[None]) / radius, 0, 1)
        opacity = np.interp(heat, heats, opacities) * strength / OPACITY_STEPS
        flame = pygame.Surface(heat.shape, pygame.SRCALPHA)
        pixels = pygame.surfarray.pixels3d(flame)
        for channel in range(3):
            pixels[..., channel] = np.interp(heat, heats, [color[channel] for color in colors]) * opacity
        del pixels
        pygame.surfarray.pixels_alpha(flame)[:] = opacity * 255
        flames.append(flame)
    return flames


def draw(picture, area, points, opacities, loop_width=None):
    """Draw the glow at these map points. area is the shown map area as (left, top, width).

    opacities has a number from 0 to 1 for each point. loop_width is the width of a looping map.
    """
    left, top, width = area
    zoom = picture.get_width() / width
    reach = max(picture.get_width() * REACH_SHARE, REACH_MAP_PIXELS * zoom)
    places = (points - (left, top)) * zoom
    if loop_width:
        places = np.concatenate([places + (offset * zoom, 0) for offset in (-loop_width, 0, loop_width)])
        points, opacities = np.concatenate([points] * 3), np.concatenate([opacities] * 3)
    strengths = np.rint(opacities * OPACITY_STEPS).astype(int)
    shown = ((places > -reach) & (places < np.array(picture.get_size()) + reach)).all(axis=1) & (strengths > 0)
    # The strongest flame of each place comes first.
    shown = np.flatnonzero(shown)[np.argsort(-strengths[shown], kind="stable")]
    places, points, strengths = places[shown], points[shown], strengths[shown]
    if not len(places):
        return
    # Flames that are much closer than their size look the same as one.
    step = max(1, reach / 8)
    cells = np.floor((places + reach) / step).astype(np.int64)
    _cells, kept = np.unique(cells[:, 0] * (int(cells[:, 1].max()) + 1) + cells[:, 1], return_index=True)
    places, points, strengths = places[kept], points[kept], strengths[kept]
    # The size of the flames belongs to the place on the map, so it does not shake when the picture moves.
    xs, ys = (points * zoom / reach * math.tau).T
    waves = sum(np.sin(xs / length + number) * np.sin(ys / length + 2 * number) for number, length in enumerate(WAVE_LENGTHS))
    sizes = np.clip((waves / 2 + 1) / 2 * FLAME_SIZES, 0, FLAME_SIZES - 1).astype(int)
    flames = {strength: _flames(round(reach, 1), strength) for strength in np.unique(strengths).tolist()}
    layer = pygame.Surface(picture.get_size(), pygame.SRCALPHA)
    layer.blits([(flame, (x - flame.get_width() // 2, y - flame.get_height() // 2), None, pygame.BLEND_RGBA_MAX)
                 for strength, size, x, y in zip(strengths.tolist(), sizes.tolist(), *places.astype(int).T.tolist())
                 for flame in (flames[strength][size],)], False)
    picture.blit(layer, (0, 0), special_flags=pygame.BLEND_PREMULTIPLIED)
