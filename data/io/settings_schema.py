"""Define setting names and current-value conversions in one table.

Writers use current names. Readers accept older names.
Current keys take priority when both names exist.
main.py applies the returned settings through this schema.

Keybinds use the caller's defaults and pygame key names in keybind_io.
Older names and their conversion rules belong to data.migrations.
"""

from collections import namedtuple
from dataclasses import dataclass
import math

import data.constants as c
from data.io import game_files, starting_defaults
from data import migrations
# Preserve older imports. The rules have one owner in data.migrations.
from data.migrations import migrate_setting_names, normalize_ai_mode

#: name    -- the attribute name on Controller, and the key in the values dict
#: json_key-- what it is called on disk
#: default -- a zero-argument callable reading starting_defaults.json;
#:            live runtime settings never replace the reset or load defaults
#: coerce  -- applied to whatever comes off disk (JSON has no tuples)
SettingField = namedtuple("SettingField", "name json_key default coerce")


def _field(name, json_key, coerce=None):
    def default():
        value = starting_defaults.get_starting_value("settings_config.json", json_key)
        return coerce(value) if coerce else value
    return SettingField(name, json_key, default, coerce)


def _coerce_music_pitch_timeline(value):
    """Keep malformed or future timeline settings safe at the static default."""
    if value in (c.MUSIC_PITCH_TIMELINE_STATIC, c.MUSIC_PITCH_TIMELINE_DYNAMIC):
        return value
    return c.DEFAULT_MUSIC_PITCH_TIMELINE


def _coerce_checkerboard_gradient(value):
    """Keep saved gradient values within the slider range."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return c.DEFAULT_CHECKERBOARD_GRADIENT_STRENGTH
    return max(0.0, min(float(value), c.MAX_CHECKERBOARD_GRADIENT_STRENGTH))


def _coerce_checkerboard_speed(value):
    """Keep saved movement speeds within the slider range."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return c.DEFAULT_CHECKERBOARD_SCROLL_SPEED
    return max(0.0, min(float(value), c.MAX_CHECKERBOARD_SCROLL_SPEED))


def _coerce_autosave_interval(value):
    """Keep saved autosave intervals within the slider range."""
    if type(value) is not int:
        return c.DEFAULT_AUTOSAVE_INTERVAL_TURNS
    return max(c.MIN_AUTOSAVE_INTERVAL_TURNS, min(value, c.MAX_AUTOSAVE_INTERVAL_TURNS))


def normalize_compact_unit_marker_zoom(value):
    """Keep the saved and displayed threshold in the slider range."""
    if type(value) not in (int, float) or (isinstance(value, float) and not math.isfinite(value)):
        return c.DEFAULT_COMPACT_UNIT_MARKER_ZOOM
    return round(max(c.MIN_COMPACT_UNIT_MARKER_ZOOM, min(value, c.MAX_COMPACT_UNIT_MARKER_ZOOM)), 1)


def _coerce_song_list(value):
    """Keep the song paths of a saved tactical song list, with forward slashes."""
    if not isinstance(value, list):
        return []
    return [game_files.distribution_asset_path(song) for song in value if isinstance(song, str) and song]


_TACTICAL_SONG_SETTINGS = ("tactical_infantry_songs", "tactical_tank_songs")


def _coerce_prompt_injection_protection(value):
    if isinstance(value, bool):
        return value
    return starting_defaults.get_starting_value("settings_config.json", "prompt_injection_protection")


def _coerce_control_mode(value):
    return value if value in c.CONTROL_MODES else c.DEFAULT_CONTROL_MODE


SETTINGS_FIELDS = (
    _field("sfx_volume", "sfx_volume"),
    _field("music_volume", "music_volume"),
    _field("num_players", "num_players"),
    _field("ai_mode", "ai_mode", coerce=normalize_ai_mode),
    _field("gemini_api_key", "gemini_api_key"),
    _field("chatgpt_api_key", "chatgpt_api_key"),
    _field("claude_api_key", "claude_api_key"),
    _field("ollama_base_url", "ollama_base_url"),
    _field("gemini_model", "gemini_model"),
    _field("chatgpt_model", "chatgpt_model"),
    _field("claude_model", "claude_model"),
    _field("ollama_model", "ollama_model"),
    _field("ai_immersion_level", "ai_immersion_level"),
    _field("music_pitch", "music_pitch"),
    _field("sfx_pitch", "sfx_pitch"),
    _field("target_fps", "target_fps"),
    _field("ai_threads", "ai_threads"),
    _field("show_fps", "show_fps"),
    _field("show_turn_counter", "show_turn_counter"),
    _field("disable_popup_confirmations", "disable_popup_confirmations"),
    _field("autosave_interval_turns", "autosave_interval_turns", coerce=_coerce_autosave_interval),
    _field("show_strategic_intro_popup", "show_strategic_intro_popup"),
    _field("saves_dir", "saves_dir"),
    _field("custom_scenarios_dir", "custom_scenarios_dir"),
    _field("ocean_light_color", "ocean_light_color", coerce=tuple),
    _field("ocean_dark_color", "ocean_dark_color", coerce=tuple),
    _field("tournament_saves_dir", "tournament_saves_dir"),
    _field("checkerboard_water", "checkerboard_water"),
    _field("deepseek_api_key", "deepseek_api_key"),
    _field("kimi_api_key", "kimi_api_key"),
    _field("deepseek_model", "deepseek_model"),
    _field("kimi_model", "kimi_model"),
    _field("unit_art_style", "unit_art_style"),
    _field("map_navigation_mode", "map_navigation_mode"),
    # Per-keybind "change screen with this keybind" toggle next to the Orders/
    # Production rows on the Keybinds screen -- independent of
    # map_navigation_mode, see screens.game.map_input.handle_view_mode_keybind.
    # Keybinds' "Reset Keybinds" restores their configured starting values.
    _field("orders_key_changes_screen", "orders_key_changes_screen"),
    _field("economy_key_changes_screen", "economy_key_changes_screen"),
    _field("battle_display_mode", "battle_display_mode"),
    _field("mouse_button_actions", "mouse_button_actions", coerce=c.normalize_mouse_button_actions),
    _field("army_group_animations", "army_group_animations"),
    _field("compact_unit_markers", "compact_unit_markers", coerce=lambda value: value if isinstance(value, bool) else c.DEFAULT_COMPACT_UNIT_MARKERS),
    _field("compact_unit_marker_zoom", "compact_unit_marker_zoom", coerce=normalize_compact_unit_marker_zoom),
    _field("music_pitch_timeline", "music_pitch_timeline",
           coerce=_coerce_music_pitch_timeline),
    _field("show_unclaimed", "show_unclaimed"),
    _field("show_province_gaps", "show_province_gaps"),
    _field("center_on_clicked_unit", "center_on_clicked_unit"),
    _field("openrouter_api_key", "openrouter_api_key"),
    _field("openrouter_model", "openrouter_model"),
    _field("custom_base_url", "custom_base_url"),
    _field("custom_api_key", "custom_api_key"),
    _field("custom_model", "custom_model"),
    _field("checkerboard_gradient_strength", "checkerboard_gradient_strength", coerce=_coerce_checkerboard_gradient),
    _field("checkerboard_scroll_speed", "checkerboard_scroll_speed", coerce=_coerce_checkerboard_speed),
    # Songs for tactical battles without enemy tanks, and for tactical battles with any enemy tank.
    _field("tactical_infantry_songs", "tactical_infantry_songs", coerce=_coerce_song_list),
    _field("tactical_tank_songs", "tactical_tank_songs", coerce=_coerce_song_list),
    _field("control_mode", "control_mode", coerce=_coerce_control_mode),
    _field("show_tactical_intro_popup", "show_tactical_intro_popup"),
    _field("prompt_injection_protection", "prompt_injection_protection", coerce=_coerce_prompt_injection_protection),
)

_FIELDS_BY_NAME = {field.name: field for field in SETTINGS_FIELDS}


def intro_popup_setting(tactical_mode):
    """Return the startup tutorial preference for the current play mode."""
    return "show_tactical_intro_popup" if tactical_mode else "show_strategic_intro_popup"


def read_setting(saved, name, default=None):
    """Read one setting. A current key takes priority over an older key."""
    field = _FIELDS_BY_NAME[name]
    raw = migrations.read_setting_value(saved, field.json_key)
    if raw is None:
        return field.default() if default is None else default
    return field.coerce(raw) if field.coerce else raw


def defaults():
    """Every setting at its shipped value."""
    return {field.name: field.default() for field in SETTINGS_FIELDS}


def _filled_values(values):
    """Fill missing runtime values without applying file-load conversions."""
    current = migrate_setting_names(dict(values))
    filled = defaults()
    filled.update({key: value for key, value in current.items() if key in filled})
    return filled


def to_json_dict(values):
    """The on-disk shape, minus keybinds (keybind_io adds those)."""
    filled = _filled_values(values)
    for name in _TACTICAL_SONG_SETTINGS:
        filled[name] = _coerce_song_list(filled[name])
    return {field.json_key: filled[field.name] for field in SETTINGS_FIELDS}


def from_json_dict(saved):
    """Reads a settings file, honouring legacy key names and coercions."""
    saved = saved if isinstance(saved, dict) else {}
    return {field.name: read_setting(saved, field.name) for field in SETTINGS_FIELDS}


def from_controller(controller):
    """Reads the live settings back off the Controller."""
    return {field.name: getattr(controller, field.name, field.default()) for field in SETTINGS_FIELDS}


def apply_to_controller(controller, values):
    """Writes settings onto the Controller under their canonical names."""
    filled = _filled_values(values)
    for name in _TACTICAL_SONG_SETTINGS:
        filled[name] = [game_files.music_track_path(track, c.MUSIC_DIR) for track in _coerce_song_list(filled[name])]
    for field in SETTINGS_FIELDS:
        setattr(controller, field.name, filled[field.name])
    return filled


@dataclass(frozen=True)
class SettingsLoadResult:
    """Return keybinds and schema-normalized values without positional conversion."""
    keybinds: dict
    values: dict
