"""Read and write the turn history used by the timeline.

Disk history uses compact JSON and compares two compressed representations.
The writer stores full snapshots or snapshot changes, whichever is smaller.
A list change can carry an offset when entries were inserted at its front.
Reading restores independent full snapshots for all existing callers.
Legacy full snapshots remain supported in plain and compressed files.
Use read for history files. It prefers the compressed file.
Use read_turn_dates for the menu. It does not retain full snapshots.
Buffered text writes avoid json.dump's many small writes.
"""

import copy
import gzip
import json
import os
import tempfile
import zlib

import data.constants as c

#: The compressed form is written; the plain form is only ever read, for saves
#: made before compression existed.
GZ_NAME = "history.json.gz"
PLAIN_NAME = "history.json"
DELTA_FORMAT = "gd5-history-delta-v1"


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


def encode_history(history):
    """Store one initial snapshot and the changes for each later turn."""
    previous = None
    turns = []
    for turn, snapshot in history.items():
        turns.append([str(turn), _snapshot_delta(previous, snapshot)])
        previous = snapshot
    return {"_history_format": DELTA_FORMAT, "turns": turns}


def decode_history(payload, *, dates_only=False):
    """Read full snapshots, or only turn dates for the history menu."""
    if not isinstance(payload, dict):
        raise ValueError("history root must be an object")
    if "_history_format" not in payload:
        if dates_only:
            if not all(isinstance(snapshot, dict) for snapshot in payload.values()):
                raise ValueError("history snapshot must be an object")
            return {turn: snapshot.get("date_str", f"Turn {turn}")
                    for turn, snapshot in payload.items()}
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
        if dates_only and isinstance(delta, list) and delta:
            # Apply only date changes. Loading still validates the full snapshot.
            if delta[0] == "set" and len(delta) == 2 and isinstance(delta[1], dict):
                delta = ["set", {key: value for key, value in delta[1].items() if key == "date_str"}]
            elif delta[0] == "dict" and len(delta) == 4 and isinstance(delta[2], dict):
                delta = ["dict", delta[1],
                         {key: value for key, value in delta[2].items() if key == "date_str"}, None]
        snapshot = _restore_delta(previous, delta)
        if not isinstance(snapshot, dict):
            raise ValueError("history snapshot must be an object")
        if dates_only:
            # The menu needs one current snapshot, not a copy of every turn.
            history[turn] = snapshot.get("date_str", f"Turn {turn}")
            previous = snapshot
        else:
            # Timeline edits or save migrations must not change another turn.
            previous = history[turn] = copy.deepcopy(snapshot)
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


class HistoryEncoder:
    """Keep the compressed history between saves, so each save encodes only new turns.

    A snapshot must not change after its first save.
    """

    def __init__(self):
        self._restart()

    def _restart(self):
        self._turns = []
        self._full = _GzipText("{")
        self._deltas = _GzipText('{"_history_format":' + dump_compact_text(DELTA_FORMAT) + ',"turns":[')

    def _continues_with(self, turns):
        return len(self._turns) <= len(turns) and all(
            old_turn == turn and old_snapshot is snapshot
            for (old_turn, old_snapshot), (turn, snapshot) in zip(self._turns, turns))

    def encode(self, history):
        """Return full snapshots or their changes, whichever compresses smaller.

        Indented patches can expand large histories. Comparing actual compressed
        sizes also handles histories with many changes.
        """
        turns = list(history.items())
        if not self._continues_with(turns):
            self._restart()
        try:
            for turn, snapshot in turns[len(self._turns):]:
                separator = "," if self._turns else ""
                previous = self._turns[-1][1] if self._turns else None
                self._full.write(separator + dump_compact_text(str(turn)) + ":" + dump_compact_text(snapshot))
                self._deltas.write(separator + dump_compact_text([str(turn), _snapshot_delta(previous, snapshot)]))
                self._turns.append((turn, snapshot))
        except BaseException:
            # One stream can hold a turn that the other does not.
            self._restart()
            raise
        return min(self._full.finished("}"), self._deltas.finished("]}"), key=len)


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


def read(load_path):
    """Load independent full snapshots, compressed or plain."""
    return _read(load_path, dates_only=False)


def read_turn_dates(load_path):
    """Load turn dates without copying and retaining the full timeline."""
    return _read(load_path, dates_only=True)


def _read(load_path, *, dates_only):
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
            return decode_history(payload, dates_only=dates_only)
        except (OSError, EOFError, UnicodeError, ValueError) as e:
            print(f"[ERROR] Could not load {os.path.basename(path)}: {e}")
            # A partially written compressed file should not hide a valid
            # legacy history.json beside it.  Try the next supported format.
            continue

    return {}
