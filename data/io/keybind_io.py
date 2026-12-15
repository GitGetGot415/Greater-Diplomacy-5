import os
import pygame
import data.constants as c
from data import queries
from data.io import settings_schema, starting_defaults

CONFIG_PATH = c.SETTINGS_CONFIG_PATH

def save_settings_values(keybind_dict, values):
    """Write named settings and pygame keybinds using the current schema."""
    values = {name: value for name, value in values.items()
              if value is not None}

    # ``None`` is an intentional, persistent "unassigned" binding.  Omitting
    # it would make load restore the action's default, which prevents players
    # from clearing an existing default keybind.
    data_to_save = {"keybinds": {action: (pygame.key.name(code)
                                             if code is not None else None)
                                 for action, code in keybind_dict.items()}}
    data_to_save.update(settings_schema.to_json_dict(values))
    queries.save_cached_json("settings", data_to_save)


def default_keybind(action):
    """Return a configured pygame key code, including an unassigned None."""
    name = starting_defaults.get_starting_value("settings_config.json", "keybinds")[action]
    return pygame.key.key_code(name) if name is not None else None


def default_keybinds():
    """Return independent keyboard defaults for startup and reset controls."""
    names = starting_defaults.get_starting_value("settings_config.json", "keybinds")
    return {action: pygame.key.key_code(name) if name is not None else None
            for action, name in names.items()}


def _load_keybinds(saved_data, default_binds):
    """Key names back to pygame codes, with any action missing from the file
    left at its default."""
    # Older files can be a bare binding map. A partial settings dictionary
    # without "keybinds" must not interpret volume/model values as key names.
    saved_binds = (saved_data.get("keybinds", {}) if "keybinds" in saved_data else
                   {action: name for action, name in saved_data.items() if action in default_binds})
    binds = dict(default_binds)
    for action, key_name in saved_binds.items():
        if key_name is None:
            binds[action] = None
            continue
        # Deliberately unguarded: an unparseable key name propagates to
        # the settings loader, which falls back to defaults for the whole
        # file. Preserved from the original -- treating a corrupt keybind as
        # "this settings file is not trustworthy" is a judgement call, not an
        # accident, so it is not something to change while refactoring.
        binds[action] = pygame.key.key_code(key_name)
    return binds


def load_settings_result(default_binds, default_volume=None, default_music_volume=None):
    """Load named settings and retain caller volume defaults and keybind behavior."""
    fallback = settings_schema.defaults()
    if default_volume is None:
        default_volume = fallback["sfx_volume"]
    if default_music_volume is None:
        default_music_volume = fallback["music_volume"]
    fallback["sfx_volume"] = default_volume
    fallback["music_volume"] = default_music_volume

    try:
        saved_data = (queries.get_settings() if os.path.exists(CONFIG_PATH)
                      else starting_defaults.get_starting_default("settings_config.json"))
        saved_data = saved_data if isinstance(saved_data, dict) else {}

        values = settings_schema.from_json_dict(saved_data)
        # The two volumes fall back to the caller's arguments rather than the
        # schema defaults -- a settings file that predates them, or one that is
        # a bare keybind map, must not reset the player's audio to full.
        if "sfx_volume" not in saved_data:
            values["sfx_volume"] = default_volume
        if "music_volume" not in saved_data:
            values["music_volume"] = default_music_volume

        return settings_schema.SettingsLoadResult(_load_keybinds(saved_data, default_binds), values)
    except (OSError, ValueError, TypeError) as e:
        # A missing, unreadable or malformed settings file falls back to the defaults.
        print(f"[ERROR] Could not load settings: {e}")
        return settings_schema.SettingsLoadResult(dict(default_binds), fallback)
