"""Read and write the turn history used by the timeline.

Disk history uses compact JSON. The writer stores the first snapshot and the
changes for each later turn.
A list change can carry an offset when entries were inserted at its front.
Reading restores independent full snapshots for all existing callers.
Files with full snapshots remain supported in plain and compressed files.
Use read for history files. It prefers the compressed file.
Use read_map_turns for the History and Timelapse screens. It keeps only the fields
that a map picture needs.
Buffered text writes avoid json.dump's many small writes.
"""

import gzip
import json
import os
import pickle
import tempfile
import zlib

import data.constants as c

#: The compressed form is written; the plain form is only ever read, for saves
#: made before compression existed.
GZ_NAME = "history.json.gz"
PLAIN_NAME = "history.json"
DELTA_FORMAT = "gd5-history-delta-v1"

#: What a picture of the map needs from a snapshot. A nested dict lists the kept
#: fields of a record. ANY_KEY stands for every key. A list holds the kept fields of
#: each of its entries. True keeps the whole value.
ANY_KEY = "*"
MAP_FIELDS = {"date_str": True,
              "provinces": {ANY_KEY: {"owner": True, "units": [{"owner": True, "_previous_province_id": True, "type": True,
                                                              "original_type": True, "health": True, "max_health": True}]}},
              "nation_data": {ANY_KEY: {"name": True, "color": True, "at_war_with": True, "faction": True, "is_faction_leader": True,
                                      "flag_data": True, "master": True, "puppet_type": True}}}


def dump_text(obj, indent=None):
    """Serialize in one buffered write rather than json.dump's many small ones."""
    return json.dumps(obj, indent=indent)


def dump_compact_text(obj):
    """Serialize JSON without indentation or optional whitespace."""
    return json.dumps(obj, separators=(",", ":"))


def dump_save_text(obj):
    """Serialize save and map JSON readably without one line per value.

    Nested dicts and non-flat lists are indented by SAVE_INDENT spaces. Flat
    primitive lists stay on one line. json.loads reads the same value as from
    json.dumps(obj).
    """
    return _save_text(obj, 0)


# json.dumps builds a new encoder for each call with non-default separators.
_LINE_ENCODER = json.JSONEncoder(separators=(", ", ": "))


def _save_key(key):
    """Write a dictionary key as json.dumps does."""
    if isinstance(key, str):
        return json.dumps(key)
    if key is None or isinstance(key, (bool, int, float)):
        return json.dumps(json.dumps(key))
    raise TypeError(f"keys must be str, int, float, bool or None, not {type(key).__name__}")


def _save_text(value, depth):
    """Format one value, keeping flat primitive lists on one line."""
    if not isinstance(value, (dict, list, tuple)) or not value:
        return json.dumps(value)
    if isinstance(value, (list, tuple)) and all(not isinstance(item, (dict, list, tuple)) for item in value):
        return _LINE_ENCODER.encode(value)
    if isinstance(value, dict):
        opening, closing = "{", "}"
        items = [_save_key(key) + ": " + _save_text(item, depth + 1) for key, item in value.items()]
    else:
        opening, closing = "[", "]"
        items = [_save_text(item, depth + 1) for item in value]
    indent = " " * (c.SAVE_INDENT * depth)
    separator = ",\n" + indent + " " * c.SAVE_INDENT
    return opening + separator[1:] + separator.join(items) + "\n" + indent + closing


#: How many of the previous list's first entries to look for further along the
#: current list. A match means entries were inserted at the front, as a
#: country's inbox does with each new message.
_FRONT_INSERT_SEARCH = 4


def _front_insert_offset(previous, current):
    """Return how many entries appear to be inserted at the front, or 0."""
    for source in range(min(len(previous), _FRONT_INSERT_SEARCH)):
        try:
            return current.index(previous[source], source + 1) - source
        except ValueError:
            continue
    return 0


def _list_delta(previous, current, offset):
    """Compare current[index] with previous[index - offset]."""
    changes = {}
    for index, value in enumerate(current):
        source = index - offset
        delta = (_snapshot_delta(previous[source], value) if 0 <= source < len(previous)
                 else ["set", value])
        if delta is not None:
            changes[str(index)] = delta
    if offset:
        return ["list", len(current), changes, offset]
    if changes or len(previous) != len(current):
        return ["list", len(current), changes]
    return None


def _snapshot_delta(previous, current):
    """Return changed JSON values, with None for an unchanged value."""
    if type(previous) is not type(current):
        return ["set", current]
    if isinstance(current, dict):
        removed = [str(key) for key in previous if key not in current]
        changes = {}
        for key, value in current.items():
            delta = (_snapshot_delta(previous[key], value) if key in previous
                     else ["set", value])
            if delta is not None:
                changes[str(key)] = delta
        # Country order can affect turn processing. Preserve reordered keys.
        expected_order = [key for key in previous if key in current]
        expected_order.extend(key for key in current if key not in previous)
        order = [str(key) for key in current] if expected_order != list(current) else None
        if removed or changes or order is not None:
            return ["dict", removed, changes, order]
        return None
    if isinstance(current, (list, tuple)):
        inserted = previous and current and previous[0] != current[0]
        offset = _front_insert_offset(previous, current) if inserted else 0
        if offset:
            # Entries inserted at the front change every index. When only those
            # entries are new, skip the slow comparison of unrelated entries.
            shifted = _list_delta(previous, current, offset)
            if len(shifted[2]) == offset:
                return shifted
        delta = _list_delta(previous, current, 0)
        # Keep the comparison with shifted indexes when it is smaller.
        if offset and len(dump_compact_text(shifted)) < len(dump_compact_text(delta)):
            return shifted
        return delta
    return None if previous == current else ["set", current]


def _restore_delta(previous, delta):
    """Restore a snapshot without changing its predecessor."""
    if delta is None:
        return previous
    if not isinstance(delta, list) or not delta:
        raise ValueError("invalid history delta")
    operation = delta[0]
    if operation == "set" and len(delta) == 2:
        return delta[1]
    if operation == "dict" and len(delta) == 4 and isinstance(previous, dict):
        removed, changes, order = delta[1:]
        if (not isinstance(removed, list) or not all(isinstance(key, str) for key in removed)
                or not isinstance(changes, dict)):
            raise ValueError("invalid history dictionary delta")
        removed = set(removed)
        result = {key: value for key, value in previous.items() if key not in removed}
        for key, change in changes.items():
            result[key] = _restore_delta(result.get(key), change)
        if order is not None:
            if (not isinstance(order, list) or not all(isinstance(key, str) for key in order)
                    or len(order) != len(result) or set(order) != set(result)):
                raise ValueError("invalid history dictionary order")
            result = {key: result[key] for key in order}
        return result
    if operation == "list" and len(delta) in (3, 4) and isinstance(previous, list):
        # The optional offset means current[index] is compared with
        # previous[index - offset]. Older files have no offset.
        length, changes = delta[1:3]
        offset = delta[3] if len(delta) == 4 else 0
        if (type(length) is not int or length < 0 or type(offset) is not int
                or not 0 <= offset <= length or not isinstance(changes, dict)):
            raise ValueError("invalid history list delta")
        kept = previous[:length - offset]
        if any(str(index) not in changes
               for index in (*range(offset), *range(offset + len(kept), length))):
            raise ValueError("missing history list entries")
        result = [None] * offset + kept + [None] * (length - offset - len(kept))
        for key, change in changes.items():
            if not key.isdecimal() or not 0 <= int(key) < length:
                raise ValueError("invalid history list index")
            index = int(key)
            result[index] = _restore_delta(result[index], change)
        return result
    raise ValueError("invalid history delta operation")


def _keep_fields(value, fields):
    """Copy a snapshot value with only the listed fields."""
    if isinstance(fields, list) and isinstance(value, (list, tuple)):
        return [_keep_fields(item, fields[0]) for item in value]
    if not isinstance(fields, dict) or not isinstance(value, dict):
        return value
    if ANY_KEY in fields:
        return {key: _keep_fields(item, fields[ANY_KEY]) for key, item in value.items()}
    return {key: _keep_fields(value[key], kept) for key, kept in fields.items() if key in value}


def _keep_delta_fields(delta, fields):
    """Reduce a delta to the listed fields. An invalid delta stays as it is, so restoring it fails."""
    if fields is True or not isinstance(delta, list) or not delta:
        return delta
    if delta[0] == "set" and len(delta) == 2:
        return ["set", _keep_fields(delta[1], fields)]
    if delta[0] == "list" and len(delta) in (3, 4) and isinstance(delta[2], dict) and isinstance(fields, list):
        changes = {key: _keep_delta_fields(change, fields[0]) for key, change in delta[2].items()}
        return ["list", delta[1], changes, *delta[3:]]
    if delta[0] == "dict" and len(delta) == 4 and isinstance(delta[2], dict) and isinstance(fields, dict):
        every = fields.get(ANY_KEY)
        changes = {key: _keep_delta_fields(change, every or fields[key])
                   for key, change in delta[2].items() if every or key in fields}
        # The saved order lists fields that are not kept, and a picture does not use it.
        return ["dict", delta[1], changes, None]
    return delta


def map_turns(history):
    """Reduce full snapshots, such as a running game's history, to MAP_FIELDS."""
    return {turn: _keep_fields(snapshot, MAP_FIELDS) for turn, snapshot in history.items()}


def encode_history(history):
    """Store one initial snapshot and the changes for each later turn."""
    previous = None
    turns = []
    for turn, snapshot in history.items():
        turns.append([str(turn), _snapshot_delta(previous, snapshot)])
        previous = snapshot
    return {"_history_format": DELTA_FORMAT, "turns": turns}


def decode_history(payload, *, map_only=False):
    """Read full snapshots, or only the MAP_FIELDS of each turn."""
    if not isinstance(payload, dict):
        raise ValueError("history root must be an object")
    if "_history_format" not in payload:
        if map_only:
            if not all(isinstance(snapshot, dict) for snapshot in payload.values()):
                raise ValueError("history snapshot must be an object")
            return map_turns(payload)
        return payload
    if payload["_history_format"] != DELTA_FORMAT or not isinstance(payload.get("turns"), list):
        raise ValueError("unsupported history format")
    history = {}
    previous = None
    for entry in payload["turns"]:
        if (not isinstance(entry, list) or len(entry) != 2
                or not isinstance(entry[0], str) or entry[0] in history):
            raise ValueError("invalid history turn entry")
        turn, delta = entry
        if map_only:
            # Apply only the kept changes. Loading still validates the full snapshot.
            delta = _keep_delta_fields(delta, MAP_FIELDS)
        snapshot = _restore_delta(previous, delta)
        if not isinstance(snapshot, dict):
            raise ValueError("history snapshot must be an object")
        if map_only:
            # These turns are only read, so unchanged records can stay shared between them.
            previous = history[turn] = snapshot
        else:
            # Timeline edits or save migrations must not change another turn.
            # Pickle copies this JSON data faster than deepcopy.
            previous = history[turn] = pickle.loads(pickle.dumps(snapshot, pickle.HIGHEST_PROTOCOL))
    return history


class _GzipText:
    """A gzip stream that can return its finished bytes and still grow later."""

    def __init__(self, start):
        # MAX_WBITS + 16 selects the gzip container.
        self._compressor = zlib.compressobj(c.HISTORY_GZIP_LEVEL, zlib.DEFLATED, zlib.MAX_WBITS + 16)
        self._chunks = []
        self.write(start)

    def write(self, text):
        self._chunks.append(self._compressor.compress(text.encode("utf-8")))

    def finished(self, end):
        compressor = self._compressor.copy()
        return b"".join((*self._chunks, compressor.compress(end.encode("utf-8")), compressor.flush()))


#: The compressed file before its first turn and after its last one.
_HISTORY_START = '{"_history_format":' + dump_compact_text(DELTA_FORMAT) + ',"turns":['
_HISTORY_END = "]}"


class HistoryEncoder:
    """Keep the compressed history between saves, so each save encodes only new turns.

    A snapshot must not change after its first save or load. Call forget or
    restart for a snapshot that must change.
    """

    def __init__(self):
        self.restart()

    def restart(self):
        """Encode every turn again at the next save."""
        self._turns = []
        self._loaded_file = None
        self._deltas = _GzipText(_HISTORY_START)

    def resume(self, loaded_file, history):
        """Continue from the bytes of the compressed file that this history was read from."""
        self.restart()
        self._turns = list(history.items())
        self._loaded_file = loaded_file

    def forget(self, snapshot):
        """Encode every turn again if an earlier save or load holds this changed snapshot."""
        if any(held is snapshot for _turn, held in self._turns):
            self.restart()

    def _continue_loaded_file(self):
        """Take the turns of the loaded file over as text, without comparing them again."""
        text = gzip.decompress(self._loaded_file).decode("utf-8")
        self._loaded_file = None
        if text.startswith(_HISTORY_START) and text.endswith(_HISTORY_END):
            self._deltas = _GzipText(text[:-len(_HISTORY_END)])
        else:
            # An older file can hold full snapshots or other spacing.
            self.restart()

    def _continues_with(self, turns):
        return len(self._turns) <= len(turns) and all(
            old_turn == turn and old_snapshot is snapshot
            for (old_turn, old_snapshot), (turn, snapshot) in zip(self._turns, turns))

    def encode(self, history):
        """Return the first snapshot and the changes for each later turn, compressed."""
        turns = list(history.items())
        if not self._continues_with(turns):
            self.restart()
        if self._loaded_file is not None:
            self._continue_loaded_file()
        try:
            for turn, snapshot in turns[len(self._turns):]:
                separator = "," if self._turns else ""
                previous = self._turns[-1][1] if self._turns else None
                self._deltas.write(separator + dump_compact_text([str(turn), _snapshot_delta(previous, snapshot)]))
                self._turns.append((turn, snapshot))
        except BaseException:
            # The stream can hold part of a turn that is not in the list.
            self.restart()
            raise
        return self._deltas.finished(_HISTORY_END)


def _write_compressed_history(save_path, history, encoder):
    """Replace the file only after the complete history is written."""
    payload = encoder.encode(history)
    target = os.path.join(save_path, GZ_NAME)
    descriptor, temporary_path = tempfile.mkstemp(prefix=".history-", suffix=".gz", dir=save_path)
    try:
        with os.fdopen(descriptor, "wb") as raw:
            raw.write(payload)
        os.replace(temporary_path, target)
    except BaseException:
        os.remove(temporary_path)
        raise
    return target


def write(save_path, history, compress=True, encoder=None):
    """Writes the history into `save_path`, returning the file actually written.

    Removes the other form so a folder never holds a stale plain history beside
    a fresh compressed one -- `read` prefers the compressed file, and a leftover
    would otherwise sit there confusing anyone looking at the folder. Empty
    history has no timeline to preserve, so it is represented by no file.

    Pass the same HistoryEncoder to later writes of one game to encode only new turns.
    """
    if not history:
        for filename in (GZ_NAME, PLAIN_NAME):
            try:
                os.remove(os.path.join(save_path, filename))
            except FileNotFoundError:
                pass
        return None

    if compress:
        target = _write_compressed_history(save_path, history, encoder or HistoryEncoder())
        stale = os.path.join(save_path, PLAIN_NAME)
    else:
        payload = dump_text(encode_history(history), indent=c.HISTORY_INDENT)
        target, stale = os.path.join(save_path, PLAIN_NAME), os.path.join(save_path, GZ_NAME)
        with open(target, "w") as f:
            f.write(payload)

    if os.path.exists(stale):
        try:
            os.remove(stale)
        except OSError:
            pass  # A stale file is untidy, not a failed save.

    return target


def read(load_path, encoder=None):
    """Load independent full snapshots, compressed or plain.

    The game's HistoryEncoder then continues from a compressed file, so the
    first save does not encode the loaded turns again.
    """
    return _read(load_path, map_only=False, encoder=encoder)


def read_map_turns(load_path):
    """Load only the MAP_FIELDS of each turn. The turns share records, so do not change them."""
    return _read(load_path, map_only=True)


def _read(load_path, *, map_only, encoder=None):
    """Load history data. Return an empty dictionary when no file is usable.

    A corrupt or unreadable history costs the timeline, not the save, so this
    reports and returns empty rather than raising into the load path.
    """
    gz_path = os.path.join(load_path, GZ_NAME)
    plain_path = os.path.join(load_path, PLAIN_NAME)

    for path, opener in ((gz_path, lambda p: gzip.open(p, "rt", encoding="utf-8")),
                         (plain_path, lambda p: open(p, "r", encoding="utf-8"))):
        if not os.path.exists(path):
            continue
        try:
            with opener(path) as f:
                payload = json.load(f)
            history = decode_history(payload, map_only=map_only)
            if encoder is not None and path == gz_path:
                with open(path, "rb") as f:
                    encoder.resume(f.read(), history)
            return history
        except (OSError, EOFError, UnicodeError, ValueError) as e:
            print(f"[ERROR] Could not load {os.path.basename(path)}: {e}")
            # A partially written compressed file should not hide a valid
            # legacy history.json beside it.  Try the next supported format.
            continue

    return {}
