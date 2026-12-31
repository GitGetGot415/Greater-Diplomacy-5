"""The units and armies of the current frame, sorted once for every map overlay."""

import numpy as np
from data import queries


#: How far outside the viewport a province centre may sit and still be drawn.
#: A province is culled by its centre, but what hangs off it is much bigger than
#: a point: a stack of unit boxes for six nations at full zoom is a few hundred
#: pixels tall, and cropping one at the screen edge would make it pop.
CULL_MARGIN = 250


class _UnitRenderIndex:
    """Cache provinces with units or matching training queues for map rendering.

    The game state remains the province/unit dictionaries.  This index only
    stores references into that state plus compact NumPy arrays for province
    centers and unit counts.  Building it at a presentation boundary avoids
    repeatedly walking every empty province and lets viewport culling happen
    in one vectorized operation before the per-stack drawing code runs.
    """

    def __init__(self, map_data, view_filter=queries.DEFAULT_UNIT_VIEW_FILTER,
                 player_country=None, viewing_ai_moves=False, nation_data=None):
        occupied = []
        records = []
        centers = []
        counts = []
        self.view_units_by_province = {}
        self.training_province_object_ids = set()
        self.producing_unit_province_object_ids = set()
        self.stack_keys = {}
        # Carriers whose aircraft have order arrows are drawn even off screen,
        # because the arrows start at the aircraft boxes and can cross the view.
        self.launching_province_object_ids = set()
        launching = []
        view_records = []
        orders = []

        for province in map_data.values():
            units = province.get("units", [])
            producing_units = queries.is_training_troops(province)
            if producing_units:
                self.producing_unit_province_object_ids.add(id(province))
            training = producing_units and (
                view_filter == queries.DEFAULT_UNIT_VIEW_FILTER
                or queries.is_training_troops(province, view_filter))
            if training:
                self.training_province_object_ids.add(id(province))
            if not units and not training:
                continue
            occupied.append(province)
            records.extend((unit, province) for unit in units)
            for unit in queries.units_with_carrier_aircraft(units):
                stack_key = queries.unit_map_stack_key(unit)
                if (stack_key[0] == "AIR" and player_country is not None
                        and not queries.can_view_unit_orders(unit, player_country, viewing_ai_moves, nation_data=nation_data)):
                    stack_key = ("AIR", "NONE")
                self.stack_keys[id(unit)] = stack_key
            launching.append(any(
                (plane.get("order") or {}).get("type") in queries.AIR_TARGET_MISSION_TYPES.values()
                and self.stack_keys[id(plane)] != ("AIR", "NONE")
                for unit in units for plane in unit.get("carrier_aircraft", ())))
            if launching[-1]:
                self.launching_province_object_ids.add(id(province))
            view_units = tuple(unit for unit in units
                               if queries.unit_matches_view_filter(unit, view_filter))
            self.view_units_by_province[id(province)] = view_units
            view_records.extend((unit, province) for unit in view_units)
            carried = [(ship, plane) for ship in view_units for plane in ship.get("carrier_aircraft", ())]
            orders.extend((province, holder, unit, unit["order"])
                          for holder, unit in [*((unit, unit) for unit in view_units), *carried]
                          if unit.get("order") and queries.can_view_unit_orders(
                              unit, player_country, viewing_ai_moves, nation_data=nation_data))
            centers.append(province.get("center", (0.0, 0.0)))
            counts.append(len(units))

        self.occupied_provinces = tuple(occupied)
        self.records = tuple(records)
        self.view_records = tuple(view_records)
        #: The orders that the player can see, as (province, holder, unit, order).
        #: The holder is the carrier of an aircraft aboard, else the unit itself.
        self.viewable_orders = tuple(orders)
        self.view_unit_object_ids = {id(unit) for unit, _province in view_records}
        self.live_by_object_id = {
            id(unit): (unit, province) for unit, province in self.records
        }
        self.centers = np.asarray(centers, dtype=np.float64)
        if not self.centers.size:
            self.centers = np.empty((0, 2), dtype=np.float64)
        else:
            self.centers = self.centers.reshape((-1, 2))
        self.launching = np.asarray(launching, dtype=bool)
        self.unit_counts = np.asarray(counts, dtype=np.int32)
        self.total_units = int(self.unit_counts.sum(dtype=np.int64))
        self._map_data = map_data
        self._all_provinces = None
        self._army_unit_object_ids = None
        #: The kept box arrangement of each province, by object ID. overlay_renderer fills it.
        self.box_stacks = {}

    def culled_candidates(self, map_screen, surface):
        """Return unit or training provinces near this viewport, and carriers launching aircraft."""
        if not self.occupied_provinces:
            return ()

        cam = map_screen.camera
        # Lightweight map doubles used by editor/tests may only expose zoom
        # and tilt.  Keep their established per-province path; real Map
        # instances always provide camera.pos and take the vectorized route.
        if not hasattr(cam, "pos"):
            candidates = []
            for province in self.occupied_provinces:
                offsets = ([0, -map_screen.world.map_w, map_screen.world.map_w]
                           if map_screen.world.loop_map and map_screen.world.map_w else [0])
                positions = [queries.world_to_screen(
                    province["center"], map_screen, offset)
                    for offset in offsets]
                sx, sy = positions[0]
                sx, sy = int(sx), int(sy)
                if any(-CULL_MARGIN < int(copy_sx) < surface.get_width() + CULL_MARGIN
                       and -CULL_MARGIN < int(copy_sy) < surface.get_height() + CULL_MARGIN
                       for copy_sx, copy_sy in positions):
                    candidates.append((province, float(sx), float(sy)))
            return tuple(candidates)

        screen_x, screen_y, visible = self._positions_near_viewport(self.centers, map_screen, surface)
        indexes = np.flatnonzero(visible | self.launching)
        return tuple(
            (self.occupied_provinces[int(index)],
             float(screen_x[index]), float(screen_y[index]))
            for index in indexes
        )

    def army_unit_object_ids(self, map_screen):
        """Return the object IDs of the units in the player's armies. Army changes replace this index."""
        if self._army_unit_object_ids is None:
            player = map_screen.session.player_country
            nation_data = map_screen.world.nation_data
            unit_ids = {unit_id for army in queries.get_armies(player, nation_data, self._map_data)
                        for unit_id in army.get("unit_ids", []) if isinstance(unit_id, str)}
            self._army_unit_object_ids = frozenset(
                id(unit) for unit, _province in self.records
                if unit.get("unit_id") in unit_ids and queries.unit_command_country(unit, nation_data) == player)
        return self._army_unit_object_ids

    def culled_provinces(self, map_screen, surface):
        """Return every province near this viewport, for views that draw more than units."""
        # Lightweight map doubles can lack camera.pos, as in culled_candidates.
        if not hasattr(map_screen.camera, "pos"):
            return tuple((province, None, None) for province in self._map_data.values())
        if self._all_provinces is None:
            provinces = tuple(self._map_data.values())
            centers = np.asarray([province["center"] for province in provinces], dtype=np.float64).reshape((-1, 2))
            self._all_provinces = provinces, centers
        provinces, centers = self._all_provinces
        screen_x, screen_y, visible = self._positions_near_viewport(centers, map_screen, surface)
        return tuple((provinces[int(index)], float(screen_x[index]), float(screen_y[index]))
                     for index in np.flatnonzero(visible))

    @staticmethod
    def _positions_near_viewport(centers, map_screen, surface):
        """Return the screen positions of these centers and which of them are near the viewport."""
        cam = map_screen.camera
        screen_x = (centers[:, 0] - cam.pos.x) * cam.zoom
        screen_y = ((centers[:, 1] - cam.pos.y) * cam.zoom
                     * cam.tilt_factor + map_screen.top_ui_height)
        visible = (
            (screen_x > -CULL_MARGIN)
            & (screen_x < surface.get_width() + CULL_MARGIN)
            & (screen_y > -CULL_MARGIN)
            & (screen_y < surface.get_height() + CULL_MARGIN)
        )
        if map_screen.world.loop_map and map_screen.world.map_w:
            # The overlay later draws the copies at x +/- map_w. Include a
            # province when any copy is on screen, especially on narrow looped
            # maps where the viewport can straddle the seam.
            wrapped_screen_x = map_screen.world.map_w * cam.zoom
            for offset_x in (-wrapped_screen_x, wrapped_screen_x):
                copy_x = screen_x + offset_x
                visible |= (
                    (copy_x > -CULL_MARGIN)
                    & (copy_x < surface.get_width() + CULL_MARGIN)
                ) & (
                    (screen_y > -CULL_MARGIN)
                    & (screen_y < surface.get_height() + CULL_MARGIN)
                )
        return screen_x, screen_y, visible


def index_for(map_screen):
    """Return the unit index for the current presentation revision."""
    revision = map_screen._presentation_cache_revision
    view_filter = map_screen.unit_view_filter
    player_country = map_screen.session.player_country
    viewing_ai_moves = map_screen.session.viewing_ai_moves
    cached = map_screen._unit_render_index_cache
    cache_key = (revision, view_filter, player_country, viewing_ai_moves)
    if cached is not None and cached[0] == cache_key:
        return cached[1]

    index = _UnitRenderIndex(map_screen.world.map_data, view_filter, player_country, viewing_ai_moves, map_screen.world.nation_data)
    map_screen._unit_render_index_cache = (cache_key, index)
    return index
