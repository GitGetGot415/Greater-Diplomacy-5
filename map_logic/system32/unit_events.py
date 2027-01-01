"""Record the latest resolved turn without changing game rules."""


from data.state_access import world_for, session_for
from contextlib import contextmanager
from contextvars import ContextVar
import math

from data import queries
import data.constants as c

_RECORDER = ContextVar("unit_event_recorder", default=None)
EVENT_LABELS = {
    "DAMAGE_RECEIVED": "Damage Received", "DAMAGE_DEALT": "Damage Dealt",
    "DESTROYED": "Destroyed", "DISBANDED": "Disbanded", "DEPLOYED": "Deployed",
    "MOVED": "Moved", "REPAIRED": "Repaired", "CONVERTED": "Converted",
    "UPGRADED": "Upgraded", "EXPENDED": "Weapon Expended",
}
HIDDEN_TILE = "???"
# The report phases in which only an aircraft's attack damages the units below it.
AIR_PHASES = ("Air missions", "Interception")


def unit_name(unit):
    return unit.get("custom_name") or queries.get_unit_display_name(unit.get("type", "Unit"))


def normalize_log(value, turn):
    """Discard stale reports and malformed fields at save/network boundaries."""
    empty = {"turn": turn, "events": []}
    if not isinstance(value, dict) or type(value.get("turn")) is not int or value["turn"] != turn:
        return empty
    events = value.get("events")
    if not isinstance(events, list):
        return empty
    for row in events:
        if not isinstance(row, dict) or not isinstance(row.get("event"), str) or row["event"] not in EVENT_LABELS:
            continue
        if not all(isinstance(row.get(key), str) for key in ("owner", "unit_id", "unit_name", "details")):
            continue
        if type(row.get("tile_id")) is not int:
            continue
        amount = row.get("amount", 0)
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not math.isfinite(amount) or amount < 0:
            continue
        entry = {key: row[key] for key in ("owner", "unit_id", "unit_name", "tile_id", "event", "details")}
        entry["amount"] = amount
        # Old reports have plain text. Ignore invalid optional details without losing the event.
        parts = row.get("detail_parts")
        if (isinstance(parts, list) and parts
                and all(isinstance(part, dict) and isinstance(part.get("text"), str)
                        and ("owner" not in part or isinstance(part["owner"], str) and bool(part["owner"]))
                        for part in parts)
                and "".join(part["text"] for part in parts) == entry["details"]):
            entry["detail_parts"] = [{key: part[key] for key in ("text", "owner") if key in part} for part in parts]
        empty["events"].append(entry)
    return empty


def saved_log(context):
    world_state = world_for(context)
    return normalize_log(world_state.unit_event_log, world_state.time_manager.total_turns)


def saved_reads(context):
    world_state = world_for(context)
    reads = session_for(context).unit_event_read_turns
    return {owner: turn for owner, turn in reads.items()
            if isinstance(owner, str) and type(turn) is int and turn == world_state.time_manager.total_turns}


def restore(context, metadata):
    world_state = world_for(context)
    session_state = session_for(context)
    world_state.unit_event_log = normalize_log(metadata.get("unit_event_log"), world_state.time_manager.total_turns)
    reads = metadata.get("unit_event_read_turns", {})
    session_state.unit_event_read_turns = {
        owner: turn for owner, turn in reads.items()
        if isinstance(owner, str) and type(turn) is int and turn == world_state.time_manager.total_turns
    } if isinstance(reads, dict) else {}
    event_filter_for(context)


def set_event_filter(context, event):
    """Keep the event filter local to this report. Do not save or send it."""
    world_state = world_for(context)
    if event is not None and event not in EVENT_LABELS:
        raise ValueError("Select a known unit event type or None.")
    context.unit_event_filter = event
    context.unit_event_filter_turn = world_state.time_manager.total_turns


def event_filter_for(context):
    """Clear the local filter when a new turn arrives."""
    world_state = world_for(context)
    # Lightweight map fixtures can omit local display preferences.
    if context.unit_event_filter_turn != world_state.time_manager.total_turns:
        set_event_filter(context, None)
    return context.unit_event_filter


def entries_for(context):
    """Limit reports to the viewer's units, including casualties no longer on the map."""
    session_state = session_for(context)
    rows = saved_log(context)["events"]
    if session_state.is_editor or session_state.player_country == c.TOURNAMENT_SPECTATOR:
        return []
    if session_state.player_country == "Spectator":
        return rows
    rows = [row for row in rows if row["owner"] == session_state.player_country]
    if session_state.tactical_mode:
        unit = session_state.player_unit
        rows = [row for row in rows if unit and row["unit_id"] == unit.get("unit_id")]
    return rows


def hidden_raiders(context):
    """{viewer: {tile: {(owner, unit name)}}}: who struck each country from the air last turn from a base it cannot see.

    Each entry comes from that country's own report, so it holds what a player
    reads there. An air mission also reports the fire a country's own aircraft
    took over their target, so the caller keeps only the tiles the enemy came to.
    """
    hidden = f" (province {HIDDEN_TILE})"
    raiders = {}
    for row in saved_log(context)["events"]:
        if row["event"] == "DAMAGE_RECEIVED" and row["details"].startswith(AIR_PHASES):
            viewer = row["owner"]
            names = {(part["owner"], part["text"].removesuffix(hidden)) for part in row.get("detail_parts", ())
                     if part.get("owner", viewer) != viewer and part["text"].endswith(hidden)}
            if names:
                raiders.setdefault(viewer, {}).setdefault(row["tile_id"], set()).update(names)
    return raiders


def refresh_presentation(context):
    """Prepare the badge at a state or viewer boundary, never in a frame loop."""
    world_state = world_for(context)
    session_state = session_for(context)
    event_filter_for(context)
    context._unit_event_view = entries_for(context)
    turn = world_state.time_manager.total_turns
    reads = session_state.unit_event_read_turns
    context._unit_event_unread = (0 if reads.get(session_state.player_country) == turn
                                    else len(context._unit_event_view))


def mark_read(context):
    # Read status is a local presentation preference, including on network clients.
    world_state = world_for(context)
    session_state = session_for(context)
    reads = session_state.unit_event_read_turns
    turn = world_state.time_manager.total_turns
    session_state.unit_event_read_turns = {owner: value for owner, value in reads.items() if value == turn}
    session_state.unit_event_read_turns[session_state.player_country] = turn
    refresh_presentation(context)


def mark_unread(context):
    """Mark only the current viewer's last-turn report as unread."""
    session_state = session_for(context)
    session_state.unit_event_read_turns = saved_reads(context)
    session_state.unit_event_read_turns.pop(session_state.player_country, None)
    refresh_presentation(context)


def _state(context):
    world_state = world_for(context)
    return {id(unit): (unit, province["id"], unit.get("type", ""),
                      unit.get("health", 0))
            for province in world_state.map_data.values()
            for unit in queries.units_with_air_cargo(province.get("units", []))}


class _TurnRecorder:
    def __init__(self, context):
        world_state = world_for(context)
        self.context = context
        queries.ensure_unit_ids(world_state.map_data)
        self.state = _state(context)
        self.locations = {identity: state[1] for identity, state in self.state.items()}
        self.rows = []
        self.visibility = {}
        self.phase = "Turn resolution"
        self.damage_seen = set()
        self.loss_tiles = {}
        self.loss_phases = {}
        self.expended = {}

    def tile(self, unit):
        return self.locations.get(id(unit), -1)

    def add(self, unit, event, tile=None, amount=0, details="", detail_parts=None):
        # Queue deployments also receive stable IDs before their first report.
        if not unit.get("unit_id"):
            queries.ensure_unit_ids(self.context.world.map_data)
        row = {"owner": unit.get("owner", ""), "unit_id": unit.get("unit_id", ""),
                          "unit_name": unit_name(unit), "event": event,
                          "tile_id": self.tile(unit) if tile is None else tile,
                          "amount": amount, "details": details or self.phase}
        if detail_parts:
            row["detail_parts"] = detail_parts
        self.rows.append(row)

    def counterpart(self, viewer, unit):
        tile = self.tile(unit)
        if unit.get("owner") != viewer:
            if viewer not in self.visibility:
                session = self.context.session
                tactical = session.tactical_mode and viewer == session.player_country and session.player_unit
                self.visibility[viewer] = queries.viewer_visible_provinces(
                    self.context.world, viewer, session.player_unit if tactical else None)
            visible = self.visibility[viewer]
            province = self.context.world.id_to_province.get(tile)
            if (province is None or visible is not None and tile not in visible
                    or not queries.is_unit_visible_to(unit, viewer, province, self.context.world.nation_data)):
                tile = HIDDEN_TILE
        return {"text": f"{unit_name(unit)} (province {tile})", "owner": unit["owner"]}

    def damage_details(self, viewer, units):
        parts = [{"text": f"{self.phase}: "}]
        for index, unit in enumerate(units):
            if index:
                parts.append({"text": "; "})
            parts.append(self.counterpart(viewer, unit))
        return parts

    def damage(self, unit, amount, sources, tile):
        if amount <= 0:
            return
        sources = [(source, weight) for source, weight in sources or () if weight > 0]
        # Combat details reveal unit identities, but hidden positions stay private.
        parts = self.damage_details(unit.get("owner"), [source for source, _weight in sources]) if sources else None
        self.add(unit, "DAMAGE_RECEIVED", tile, amount,
                 "".join(part["text"] for part in parts) if parts else self.phase, detail_parts=parts)
        self.damage_seen.add(id(unit))
        self.loss_tiles[id(unit)] = tile
        self.loss_phases[id(unit)] = self.phase
        total = sum(weight for _source, weight in sources)
        for source, weight in sources:
            parts = self.damage_details(source.get("owner"), [unit])
            self.add(source, "DAMAGE_DEALT", tile, amount * weight / total,
                     "".join(part["text"] for part in parts), detail_parts=parts)

    def finish_step(self):
        current = _state(self.context)
        for identity, (unit, tile, old_type, health) in self.state.items():
            after = current.get(identity)
            if after is None:
                event = "DISBANDED" if self.phase == "Disbanding" else "DESTROYED"
                if identity in self.expended:
                    event = "EXPENDED"
                if event == "DESTROYED" and health > 0 and identity not in self.damage_seen:
                    self.damage(unit, health, (), self.tile(unit))
                self.add(unit, event, self.expended.get(identity, self.loss_tiles.get(identity, self.tile(unit))),
                         details=self.loss_phases.get(identity, self.phase) if event == "DESTROYED" else self.phase)
                continue
            if after[1] != tile:
                self.add(unit, "MOVED", after[1], details=f"{self.phase}: from province {tile}")
            if after[2] != old_type:
                event = "UPGRADED" if self.phase == "Upgrades" else "CONVERTED"
                self.add(unit, event, after[1], details=f"{old_type} -> {after[2]}")
            if after[3] > health and after[2] == old_type:
                self.add(unit, "REPAIRED", after[1], after[3] - health)
            if after[3] < health and identity not in self.damage_seen and after[2] == old_type:
                self.damage(unit, min(health, health - after[3]), (), after[1])
        for identity, (unit, tile, _type, _health) in current.items():
            if identity not in self.state:
                self.add(unit, "DEPLOYED", tile)
        self.state = current
        self.locations = {identity: state[1] for identity, state in current.items()}
        self.visibility.clear()
        self.damage_seen.clear()
        self.loss_tiles.clear()
        self.loss_phases.clear()
        self.expended.clear()


@contextmanager
def record_turn(context):
    world_state = world_for(context)
    session_state = session_for(context)
    recorder = _TurnRecorder(context)
    token = _RECORDER.set(recorder)
    try:
        yield
        world_state.unit_event_log = {"turn": world_state.time_manager.total_turns, "events": recorder.rows}
        session_state.unit_event_read_turns = {}
        set_event_filter(context, None)
    finally:
        _RECORDER.reset(token)


@contextmanager
def record_phase(label):
    """Label combat entries in a nested phase without scanning the map."""
    recorder = _RECORDER.get()
    previous = recorder.phase if recorder is not None else None
    if recorder is not None:
        recorder.phase = label
    try:
        yield
    finally:
        if recorder is not None:
            recorder.phase = previous


def run_step(context, label, function):
    recorder = _RECORDER.get()
    if recorder is not None:
        recorder.phase = label
    function(context)
    if recorder is not None:
        recorder.finish_step()


def record_damage(unit, amount, sources=None, tile=None):
    recorder = _RECORDER.get()
    # Forecasts use copied units. They must never enter the authoritative report.
    if recorder is not None and id(unit) in recorder.state:
        recorder.damage(unit, amount, sources, recorder.tile(unit) if tile is None else tile)


def set_locations(province, units):
    """Update combat locations during movement without losing the initial position."""
    recorder = _RECORDER.get()
    if recorder is not None:
        for unit in queries.units_with_air_cargo(units):
            recorder.locations[id(unit)] = province["id"]
        recorder.visibility.clear()


def record_expended(unit, tile):
    recorder = _RECORDER.get()
    if recorder is not None and id(unit) in recorder.state:
        recorder.expended[id(unit)] = tile
