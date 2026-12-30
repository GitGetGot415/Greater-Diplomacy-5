"""Plan AI unit orders for several countries at once in worker processes.

ai_movement owns the planning. Each worker runs its per-country function on a
copy of the turn's state, and the game applies the finished orders. The orders
are the same as when one process plans the countries in turn order, because a
worker waits at the three places where a plan reads what earlier countries did:

* Loading or releasing air cargo moves units on the map that later countries see.
* Battle forecasts seat units by the reserve stances that each country rotates.
* The retreat rule counts friendly units that have no movement order.

Workers start countries in turn order and wait only for earlier ones, so they
cannot wait for each other.

Separate processes are necessary because Python runs one thread of game code at
a time. Only the running desktop game turns this on (enable). Tests, scripts, and
the web build plan in their own process.
"""

import copyreg
import gc
import io
import os
import pickle
import signal
import sys
import threading
import traceback
from collections import deque

from data import mod_changes, queries
import data.constants as c
from data.map.history_io import HistoryEncoder
from data.platform import IS_WEB, available_memory
from data.state_access import BackendState, StateAccess, session_for, world_for
from data.game_state import WorldState
from data.session_state import SessionState
from map_logic.ai import ai_tuning, ai_world
from map_logic.ai.ai_world import AIWorld
from map_logic.system32 import combat_rules
import mod_loader

#: The session fields that order planning reads. The others can hold keys, tasks, and drafts.
_SESSION_FIELDS = ("player_country", "active_players", "viewing_country", "tactical_mode", "player_unit",
                   "mode", "submitted_moves", "multiplayer_protected_countries")
#: The unit fields that order planning changes. Cargo moves travel separately.
_UNIT_FIELDS = ("order", "repair_trip", "combat_stance", "lane_target", "_combat_locked")
#: Read by the native math library when a process loads it. The planner makes no use of its
#: threads, and each one reserves memory.
_WORKER_ENVIRONMENT = {"OPENBLAS_NUM_THREADS": "1", "PYGAME_HIDE_SUPPORT_PROMPT": "1"}

_enabled = False
_workers = []
# A local game and a real-time server can process turns at the same time.
_workers_lock = threading.Lock()


class StaleAirCargo(Exception):
    """An earlier country moved air cargo after this country's plan started."""


# ============================================================================ #
#                              STATE TRANSFER                                  #
# ============================================================================ #

class _StatePickler(pickle.Pickler):
    """Copy the state that order planning reads, without surfaces, history, or tasks."""

    def reducer_override(self, value):
        if isinstance(value, StateAccess):
            state = {"_world": value.world, "_session": value.session, "ai_world": value.ai_world,
                     "visible_provinces": value.visible_provinces}
            if hasattr(value, "_air_geometry"):
                state.update(_air_geometry=value._air_geometry, _air_bounds=getattr(value, "_air_bounds", None), _air_distances={})
            return BackendState, (), state
        if isinstance(value, WorldState):
            return copyreg.__newobj__, (WorldState,), {**vars(value), "history": {}, "raw_json_data": {}}
        if isinstance(value, SessionState):
            return SessionState, (), {name: getattr(value, name) for name in _SESSION_FIELDS}
        if isinstance(value, HistoryEncoder):
            return HistoryEncoder, ()
        if isinstance(value, AIWorld):
            # Only purchases read the relief supply, and its cache cannot be copied.
            return copyreg.__newobj__, (AIWorld,), {**vars(value), "_relief_supply": None}
        return NotImplemented


def _pack_state(context, countries):
    # Aircraft ranges come from the map picture, which a worker does not have.
    if not hasattr(context, "_air_geometry") and hasattr(context, "id_map"):
        queries.build_air_geometry(context)
    buffer = io.BytesIO()
    _StatePickler(buffer, pickle.HIGHEST_PROTOCOL).dump((context, countries, queries.get_scenario_settings()))
    return buffer.getvalue()


class _UnitIndex:
    """Name units and provinces by their place in the map, which every copy of the state shares.

    Build it before planning, because loading air cargo moves units.
    """

    def __init__(self, context):
        world = world_for(context)
        self.nations = world.nation_data
        self.provinces = list(world.map_data.values())
        self.units = []
        self.transports = {}
        self.commanded = {}
        #: {unit ID: (country, number)} for each unit whose reserve stance can change this turn.
        self.rotating = {}
        for place, province in enumerate(self.provinces):
            fighting = {}
            for unit in queries.units_with_air_cargo(province.get("units", ())):
                country = queries.unit_planning_country(context, unit)
                if country not in fighting:
                    fighting[country] = queries.is_nation_in_combat_here(country, province, self.nations)
                if fighting[country] or "combat_stance" in unit:
                    self.rotating[unit.get("unit_id")] = country, len(self.units)
                self.commanded.setdefault(country, []).append(len(self.units))
                if queries.air_unit_can_transport(unit, context=context):
                    self.transports.setdefault(country, []).append((len(self.units), place))
                self.units.append(unit)
        self.numbers = {id(unit): number for number, unit in enumerate(self.units)}
        self.places = {id(province): place for place, province in enumerate(self.provinces)}

    def plan(self, country, *, cargo_changed):
        """What `country`'s plan changed: unit fields, its resources, and any moved air cargo."""
        transports = self.transports.get(country, ()) if cargo_changed else ()
        record = self.nations[country]
        return {
            "units": [(number, {name: unit[name] for name in _UNIT_FIELDS if name in unit})
                      for number in self.commanded.get(country, ()) for unit in (self.units[number],)],
            "resources": {resource: record[resource] for resource in c.ECON_RESOURCE_KEYS if resource in record},
            "rosters": {place: [self.numbers[id(unit)] for unit in self.provinces[place]["units"]] for _, place in transports},
            "cargo": {number: [self.numbers[id(unit)] for unit in self.units[number]["air_cargo"]]
                      for number, _ in transports if "air_cargo" in self.units[number]},
        }

    def apply(self, country, plan):
        """Make this copy of the state match a plan from another copy."""
        for number, fields in plan["units"]:
            unit = self.units[number]
            for name in _UNIT_FIELDS:
                if name in fields:
                    unit[name] = fields[name]
                else:
                    unit.pop(name, None)
        self.nations[country].update(plan["resources"])
        for place, numbers in plan["rosters"].items():
            self.provinces[place]["units"][:] = [self.units[number] for number in numbers]
        for number, cargo in plan["cargo"].items():
            self.units[number]["air_cargo"] = [self.units[carried] for carried in cargo]

    def stances(self, country):
        return {number: self.units[number].get("combat_stance") for number in self.commanded.get(country, ())}

    def set_stances(self, stances):
        for number, stance in stances.items():
            _set_stance(self.units[number], stance)


def _set_stance(unit, stance):
    if stance is None:
        unit.pop("combat_stance", None)
    else:
        unit["combat_stance"] = stance


# ============================================================================ #
#                              WORKER PROCESS                                  #
# ============================================================================ #

class _EarlierCountries:
    """A worker's view of the countries that plan before the current one. ai_movement calls it."""

    def __init__(self, channel, index, countries):
        self.channel = channel
        self.index = index
        self.places = {country: place for place, country in enumerate(countries)}
        self.country = None
        self.ordered = set()
        self.cargo_known = set()
        self.new_cargo = []
        self.cargo_changed = False
        self.rotators = {country for country, _ in index.rotating.values()}
        self.reserves = {}
        self.published = None

    def start(self, country):
        self.country = country
        self.cargo_changed = False
        self.published = None

    def finish(self):
        """The finished plan of the current country, whose orders this copy now has."""
        if self.published is not None and self.published != self.index.stances(self.country):
            raise RuntimeError(f"{self.country} changed its reserves after other countries used them")
        self.ordered.add(self.country)
        return self.plan()

    def plan(self):
        return self.index.plan(self.country, cargo_changed=self.cargo_changed)

    def _earlier(self, countries, known):
        place = self.places[self.country]
        return [country for country in countries if self.places.get(country, place) < place and country not in known]

    def _request(self, kind, countries):
        self.channel.send((kind, self.country, countries))
        return self.channel.recv()

    def confirm_air_cargo(self, cargo_changed):
        """Wait until earlier countries' cargo moves are known, then publish this country's.

        Raises StaleAirCargo if an earlier move was missing from this country's plan.
        """
        earlier = self._earlier(self.index.transports, self.cargo_known)
        if earlier:
            moves = self._request("cargo", earlier)
            self.cargo_known.update(earlier)
            self.new_cargo = [(country, plan) for country, plan in moves if plan is not None]
            if self.new_cargo:
                raise StaleAirCargo
        if self.country in self.index.transports:
            self.cargo_changed = bool(cargo_changed)
            self.cargo_known.add(self.country)
            self.channel.send(("moved", self.country, self.plan() if cargo_changed else None))

    def apply_cargo(self):
        for country, plan in self.new_cargo:
            self.index.apply(country, plan)
            # The cargo moved before that country rotated its reserves.
            self.index.set_stances(self.reserves.get(country, {}))

    def publish_reserves(self, rotate):
        """Send the reserve stances that `rotate` will give this country's units at the end of its plan."""
        if self.country in self.rotators:
            current = self.index.stances(self.country)
            rotate()
            self.published = self.index.stances(self.country)
            self.index.set_stances(current)
            self.channel.send(("rotated", self.country, self.published))

    def update_reserves(self, sides):
        """Give the units in a forecast battle the stances that earlier countries chose."""
        place = self.places[self.country]
        rotating = [(unit, *self.index.rotating[unit["unit_id"]]) for side in sides for unit in side
                    if unit.get("unit_id") in self.index.rotating]
        rotating = [entry for entry in rotating if self.places.get(entry[1], place) < place]
        needed = sorted({country for _, country, _ in rotating}.difference(self.ordered, self.reserves))
        if needed:
            for country, stances in self._request("reserves", needed):
                self.reserves[country] = stances
                self.index.set_stances(stances)
        # The forecast can hold copies of units that were made before the stances arrived.
        for unit, _, number in rotating:
            _set_stance(unit, self.index.units[number].get("combat_stance"))

    def wait_for_orders(self, countries):
        """Wait for the orders of those `countries` that plan before this one, and apply them."""
        earlier = self._earlier(sorted(countries & self.index.commanded.keys()), self.ordered)
        if earlier:
            for country, plan in self._request("orders", earlier):
                # confirm_air_cargo already applied the cargo moves.
                self.index.apply(country, {**plan, "rosters": {}, "cargo": {}})
            self.ordered.update(earlier)


class _WorkerState:
    """One turn's copied state and the countries planned from it."""

    def __init__(self, channel, payload):
        # ai_movement imports this module, so a worker loads the planner after startup.
        from map_logic.ai import ai_movement
        self.planner = ai_movement
        self.context, countries, settings = pickle.loads(payload)
        defaults = queries.get_scenario_settings()
        defaults.clear()
        defaults.update(settings)
        self.index = _UnitIndex(self.context)
        planned = ai_world.planning_countries(self.context, ai_world.for_screen(self.context), countries)
        self.earlier = _EarlierCountries(channel, self.index, planned)
        self.order_pass = ai_movement.begin_order_pass(self.context, countries, earlier=self.earlier)
        combat_rules.before_battle = self.earlier.update_reserves

    def plan(self, country):
        index = self.index
        roster = self.order_pass.nation_units[country]
        starting = list(roster)
        units = [(unit, dict(unit)) for number in index.commanded.get(country, ()) for unit in (index.units[number],)]
        rosters = [(province["units"], list(province["units"])) for _, place in index.transports.get(country, ())
                   for province in (index.provinces[place],)]
        resources = {resource: index.nations[country][resource] for resource in c.ECON_RESOURCE_KEYS if resource in index.nations[country]}
        while True:
            self.earlier.start(country)
            try:
                contested = self.planner.plan_country_orders(self.context, country, self.order_pass)
                break
            except StaleAirCargo:
                for unit, saved in units:
                    unit.clear()
                    unit.update(saved)
                for units_here, saved in rosters:
                    units_here[:] = saved
                roster[:] = starting
                index.nations[country].update(resources)
                self.earlier.apply_cargo()
                self.order_pass.refresh_supply(self.context)
        # Units that a transport released joined the roster during the plan.
        released = [(index.numbers[id(unit)], index.places[id(province)]) for unit, province in roster[len(starting):]]
        return self.earlier.finish(), released, contested


def _run_worker(channel):
    """Plan countries until the game closes the channel."""
    # Ctrl+C in a console reaches every process. The game decides when workers stop.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    os.chdir(mod_loader.BASE_DIR)
    # As in turn_processor, garbage sweeps during a turn free almost nothing.
    # The worker collects once, after it sends its last plan.
    gc.disable()
    state = None
    while True:
        try:
            kind, value = channel.recv()
            if kind == "state":
                if value != mod_loader.active_mods():
                    mod_loader.use_data_mods(value)
                    mod_changes.apply_active_mods()
                state = _WorkerState(channel, channel.recv_bytes())
            elif kind == "plan":
                channel.send(("done", value, state.plan(value)))
            elif kind == "finish":
                state = combat_rules.before_battle = None
                gc.collect()
        except (EOFError, OSError):
            return
        except Exception:
            # Process boundary: the game plans again in its own process, where a real error surfaces.
            channel.send(("failed", None, traceback.format_exc()))
            return


# ============================================================================ #
#                               GAME PROCESS                                   #
# ============================================================================ #

def enable():
    """Allow workers in this process. Only the running game calls this, after its modules load.

    The macOS app cannot start another copy of its Python, so it keeps planning in one process.
    """
    global _enabled
    frozen_macos = sys.platform == "darwin" and getattr(sys, "frozen", False)
    _enabled = not IS_WEB and not frozen_macos


def _process_tools():
    """The multiprocessing modules. The web build has no processes and cannot import them."""
    import multiprocessing
    from multiprocessing import connection
    return multiprocessing.get_context("spawn"), connection.wait


def _worker_count(countries):
    """Half the logical processors less one for the game window, within the task and free memory.

    A small PC still gets two workers. The window then draws more smoothly than
    beside planning in its own process, where the two take turns.
    """
    processors = os.cpu_count() or 1
    if processors < ai_tuning.AI_ORDER_WORKER_MIN_PROCESSORS:
        return 0
    count = min(max(2, processors // 2 - 1), ai_tuning.AI_ORDER_WORKER_LIMIT, countries)
    memory = available_memory()
    if memory is not None:
        count = min(count, len(_workers) + memory // ai_tuning.AI_ORDER_WORKER_MEMORY)
    return count


def _start_workers(count):
    """Keep `count` or more idle workers. They stay open between turns."""
    # Spawned processes read their environment when they start.
    previous = {name: os.environ.get(name) for name in _WORKER_ENVIRONMENT}
    os.environ.update(_WORKER_ENVIRONMENT)
    try:
        processes, _wait = _process_tools()
        while len(_workers) < count:
            channel, far_end = processes.Pipe()
            process = processes.Process(target=_run_worker, args=(far_end,), daemon=True, name="AI orders")
            process.start()
            far_end.close()
            _workers.append((process, channel))
    finally:
        for name, value in previous.items():
            if value is None:
                del os.environ[name]
            else:
                os.environ[name] = value


def stop_workers():
    while _workers:
        process, channel = _workers.pop()
        channel.close()
        process.terminate()


def plan_countries(context, countries):
    """Plan `countries` in workers without changing `context`.

    Returns [(country, plan, released units, contested tiles)] for apply_plans, or None when
    the caller must plan in this process.
    """
    # A worker uses the changes of data mods. It does not run mod code, which can change the planner itself.
    if not _enabled or any(mod.has_code for mod in mod_loader.active_mods()):
        return None
    world = context.ai_world
    if world is None:
        return None
    units = world.units_by_side
    planned = ai_world.planning_countries(context, world, countries)
    active = [country for country in planned if units.get(country)]
    if sum(len(units[country]) for country in active) < ai_tuning.AI_ORDER_WORKER_MIN_UNITS:
        return None
    # Loading air cargo gives a unit without an ID a random one, which would differ between processes.
    if not all(unit.get("unit_id") for province in world_for(context).map_data.values()
               for unit in queries.units_with_air_cargo(province.get("units", ()))):
        return None
    if not _workers_lock.acquire(blocking=False):
        return None
    try:
        count = _worker_count(len(active))
        if count < 2:
            return None
        try:
            _start_workers(count)
            session_for(context).progress["movement_tasks"].total = len(planned)
            return _run_countries([channel for _, channel in _workers[:count]], _pack_state(context, countries),
                                  active, session_for(context).progress["movement_tasks"])
        except (EOFError, OSError, ChildProcessError) as error:
            print(f"[WARN] AI order workers stopped, so this turn uses one process: {type(error).__name__} {error}")
            stop_workers()
            return None
    finally:
        _workers_lock.release()


def _run_countries(channels, payload, countries, progress):
    """Hand out countries in turn order and answer each worker when the earlier plans it needs exist."""
    for channel in channels:
        channel.send(("state", mod_loader.active_mods()))
        channel.send_bytes(payload)
    _processes, wait = _process_tools()
    pending = deque(countries)
    plans = {}
    # What each kind of request needs from an earlier country.
    known = {"cargo": {}, "reserves": {}, "orders": {}}
    waiting = {}

    def start_next(channel):
        if pending:
            channel.send(("plan", pending.popleft()))

    for channel in channels:
        start_next(channel)
    skipped = progress.total - len(countries)
    while len(plans) < len(countries):
        for channel in wait(channels):
            kind, country, value = channel.recv()
            if kind == "failed":
                raise ChildProcessError(value)
            if kind == "done":
                plans[country] = value
                known["orders"][country] = value[0]
                # A country without a battle ends its plan without publishing reserves.
                known["reserves"].setdefault(country, {number: fields.get("combat_stance") for number, fields in value[0]["units"]})
                # Keep the final country pending until the shared order cleanup also finishes.
                progress.completed = min(skipped + len(plans), progress.total - 1)
                start_next(channel)
            elif kind == "moved":
                known["cargo"][country] = value
            elif kind == "rotated":
                known["reserves"][country] = value
            else:
                waiting[channel] = kind, value
        for channel, (kind, needed) in list(waiting.items()):
            if all(country in known[kind] for country in needed):
                del waiting[channel]
                channel.send([(country, known[kind][country]) for country in needed])
    for channel in channels:
        channel.send(("finish", None))
    return [(country, *plans[country]) for country in countries]


def apply_plans(context, plans, nation_units):
    """Give the game's units the finished orders and add released cargo to `nation_units`. Returns every contested tile."""
    index = _UnitIndex(context)
    contested = set()
    for country, plan, released, tiles in plans:
        index.apply(country, plan)
        nation_units[country].extend((index.units[number], index.provinces[place]) for number, place in released)
        contested |= tiles
    return contested
