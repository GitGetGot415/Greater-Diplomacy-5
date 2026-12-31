"""Game version stamps and the conversion entry points.

The version stamp records which game wrote a file. It matches real-time players, and tells
a tournament host that a move needs approval. A file from a newer game gives a warning and still loads.
Conversion never depends on it. Every rule in conversions.py runs on every load.
See documentation/migration/MIGRATIONS.md.
"""

import re

import data.constants as c
from data.migrations import conversions
from data.migrations.validation import expect


def version_number(version):
    """Read "v46" as 46. Data from before version stamps reads as 0."""
    if isinstance(version, str):
        match = re.fullmatch(r"v(\d+)", version.strip())
        if match:
            return int(match.group(1))
    return 0


CURRENT_VERSION = version_number(c.GAME_VERSION)


def upgrade_save(save_meta, map_data):
    """Convert one loaded save to the current format in place.

    save_meta is meta.json, and map_data is map_data.json by JSON key. Every conversion
    rule runs, whatever version wrote the save. History snapshots are not converted here.
    upgrade_history_turn converts a snapshot when a player selects it. Return the saved version number.
    """
    expect(save_meta, dict, "meta")
    version = version_number(save_meta.get("version"))
    conversions.convert_save(save_meta, map_data)
    save_meta["version"] = c.GAME_VERSION
    return version


def upgrade_history_turn(snapshot, map_data):
    """Convert one history snapshot to the current format in place, before it becomes live state."""
    conversions.convert_history_turn(snapshot, map_data)


def move_version(player_data):
    """Return a move's version number, or 0 for an unstamped move."""
    expect(player_data, dict, "move")
    return version_number(player_data.get("game_version"))


def upgrade_move(player_data, unit_library=None):
    """Convert a tournament move to the current format in place.

    Every conversion rule runs, whatever version wrote the move. The host approves
    a move from another version first. The move then passes normal validation.
    """
    version = move_version(player_data)
    conversions.convert_move(player_data, unit_library)
    player_data["game_version"] = c.GAME_VERSION
    return version
