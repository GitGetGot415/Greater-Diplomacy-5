"""Load cached research presentation settings without initializing the UI.

A mod can change them for one research with data/research_display.json:

    {"flame_tank": {"row": 5, "button_size": [150, 60], "icon_scale": 2.5}}

New research of a mod starts with the appearance of the research that it copies, in a free row.
"""

from functools import cache, lru_cache
import json
import math

import mod_loader
from data import mod_changes, mod_items


CONFIG_PATH = "data/json/research_display.json"
#: Building groups with a larger icon.
LARGE_ICON_BUILDING_GROUPS = ("industry", "recruitment")
#: (smallest, largest) value of each setting that a mod can change.
WIDTH_LIMITS, HEIGHT_LIMITS, ICON_SCALE_LIMITS = (20, 800), (20, 300), (0.1, 20)


def _positive(value, location):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value <= 0):
        raise ValueError(f"{location} must be a finite number greater than zero.")


def button_dimensions(size, config=None):
    """Resolve a named preset or an explicit pixel pair."""
    if config is None:
        config = get_config()
    if isinstance(size, str):
        if size not in config["button_sizes"]:
            raise ValueError(f"Unknown research button_size {size!r}; add it to button_sizes.")
        size = config["button_sizes"][size]
    if not isinstance(size, (tuple, list)) or len(size) != 2:
        raise ValueError("Research button_size must name a preset or contain [width, height].")
    for value in size:
        _positive(value, "Research button dimension")
        if int(value) != value:
            raise ValueError("Research button dimensions must be whole pixels.")
    return tuple(int(value) for value in size)


def _validate_settings(settings, config):
    if not isinstance(settings, dict):
        raise ValueError("Research display settings must be JSON objects.")
    if "button_size" in settings:
        button_dimensions(settings["button_size"], config)
    for field in ("icon_scale", "large_icon_scale"):
        if field in settings:
            _positive(settings[field], field)


@lru_cache(maxsize=None)
def get_config(path=CONFIG_PATH):
    """Read settings once per path. Restart the game after file edits."""
    try:
        with open(path, encoding="utf-8") as source:
            config = json.load(source)
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Cannot load {path}. Correct the research display file: {error}") from error

    try:
        for size in config["button_sizes"].values():
            if not isinstance(size, list):
                raise ValueError("button_sizes presets must contain [width, height] pixel pairs.")
            button_dimensions(size, config)
        _validate_settings(config["defaults"], config)
        for field in ("button_size", "icon_scale", "large_icon_scale"):
            config["defaults"][field]
        for settings in config.get("categories", {}).values():
            _validate_settings(settings, config)
        for settings in config.get("technologies", {}).values():
            _validate_settings(settings, config)
            for level in settings.get("levels", {}).values():
                _validate_settings(level, config)
        layout = config["layout"]
        if len(layout["row_y"]) != 6:
            raise ValueError("layout.row_y must contain six row positions.")
        for value in layout["row_y"]:
            _positive(value, "layout.row_y")
        for field in ("default_row_y", "row_center_offset", "pixels_per_year", "modal_icon_box"):
            _positive(layout[field], f"layout.{field}")
        for tech_key, settings in config.get("technologies", {}).items():
            if settings.get("row", 1) not in range(1, len(layout["row_y"]) + 1):
                raise ValueError(f"{tech_key} row must name a position in layout.row_y.")
        for scale in config.get("symbol_scales", {}).values():
            _positive(scale, "symbol_scales")
        for style in config.get("styles", {}).values():
            _positive(style.get("button_scale", 1.0), "style.button_scale")
            for scale in style.get("icon_scales", {}).values():
                _positive(scale, "style.icon_scales")
            for override in style.get("button_scale_overrides", {}).values():
                for field in ("width", "height"):
                    _positive(override.get(field, 1.0), f"style.{field}")
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise ValueError(f"Invalid {path}: {error}") from error
    return config


def symbol_scale(symbol_name):
    """Return the zoom multiplier for a resolved symbol. Unlisted symbols use 1.0."""
    return get_config().get("symbol_scales", {}).get(symbol_name, 1.0)


def technology_row(tech_key, changes=None):
    """The number of a technology's row, or None for the default row. `changes` replaces the settings of the active mods."""
    changed = (mod_settings() if changes is None else changes).get(tech_key, {})
    return changed.get("row", get_config().get("technologies", {}).get(tech_key, {}).get("row"))


def row_y(row):
    layout = get_config()["layout"]
    return layout["default_row_y"] if row is None else layout["row_y"][row - 1]


def technology_row_y(tech_key):
    """Return the screen row for a technology. Technologies without a row use the default row."""
    return row_y(technology_row(tech_key))


def node_settings(tech_key, category, level, *, large_icon=False, changes=None):
    """Apply defaults, category, technology, exact-level, then mod settings. `changes` replaces those of the active mods."""
    config = get_config()
    settings = dict(config["defaults"])
    if large_icon:
        settings["icon_scale"] = settings["large_icon_scale"]
    settings.update(config.get("categories", {}).get(category, {}))
    technology = config.get("technologies", {}).get(tech_key, {})
    settings.update({key: value for key, value in technology.items() if key not in ("levels", "row")})
    settings.update(technology.get("levels", {}).get(str(level), {}))
    changed = (mod_settings() if changes is None else changes).get(tech_key, {})
    settings.update({key: value for key, value in changed.items() if key != "row"})
    return settings


def has_large_icon(tech_key, level, building_library):
    """Whether a technology level unlocks a building with a larger icon."""
    return any(stats.get("group") in LARGE_ICON_BUILDING_GROUPS and stats.get("research") == {"tech": tech_key, "level": level}
               for stats in building_library.values())


# ============================================================================ #
#                                   MODS                                       #
# ============================================================================ #

def _check_change(tech_key, fields, tree):
    """Raise ValueError for appearance settings that do not fit."""
    if tech_key not in tree:
        raise ValueError(f"there is no {tech_key}")
    if not isinstance(fields, dict) or set(fields) - {"row", "button_size", "icon_scale"}:
        raise ValueError(f"{tech_key}: use row, button_size, and icon_scale")
    rows = len(get_config()["layout"]["row_y"])
    if "row" in fields and (type(fields["row"]) is not int or not 1 <= fields["row"] <= rows):
        raise ValueError(f"{tech_key}: row: use a whole number from 1 to {rows}")
    try:
        if "button_size" in fields:
            for value, (low, high) in zip(button_dimensions(fields["button_size"]), (WIDTH_LIMITS, HEIGHT_LIMITS)):
                if not low <= value <= high:
                    raise ValueError(f"button_size: use {low} to {high} pixels")
        if "icon_scale" in fields:
            _positive(fields["icon_scale"], "icon_scale")
            if not ICON_SCALE_LIMITS[0] <= fields["icon_scale"] <= ICON_SCALE_LIMITS[1]:
                raise ValueError(f"icon_scale: use {ICON_SCALE_LIMITS[0]} to {ICON_SCALE_LIMITS[1]}")
    except ValueError as problem:
        raise ValueError(f"{tech_key}: {problem}") from None


def with_mods(mods, tree, items, report=None):
    """{technology: the settings that a list of mods gives it}.

    `tree` is the tech tree with the changes of these mods, and `items` are their NewItems.
    `report` gets the ID of a mod and the messages about settings that do not fit.
    """
    settings = {item.tech_key: _original_settings(item) for item in items if item.tech}
    placed = set()
    for mod in mods:
        messages = []
        for tech_key, fields in mod.data.get(mod_changes.DISPLAY_FILE, {}).items():
            try:
                _check_change(tech_key, fields, tree)
            except ValueError as problem:
                messages.append(f"{mod_changes.DISPLAY_FILE}: {problem}")
                continue
            settings.setdefault(tech_key, {}).update(fields)
            if "row" in fields:
                placed.add(tech_key)
        if report:
            report(mod.id, messages)
    for item in items:
        if item.tech and item.tech_key not in placed:
            _place(item.tech_key, tree, settings)
    return settings


def _original_settings(item):
    """New research looks like the research that it copies."""
    if item.original_research is None:
        return {}
    tech_key, level = item.original_research
    large = item.file_name == "buildings" and next(iter(item.entries.values()))["group"] in LARGE_ICON_BUILDING_GROUPS
    original = node_settings(tech_key, item.tech["category"], level, large_icon=large, changes={})
    look = {key: original[key] for key in ("button_size", "icon_scale")}
    row = technology_row(tech_key, {})
    return look if row is None else {**look, "row": row}


def _place(tech_key, tree, settings):
    """Put new research in the free row that is nearest to its own row, or else in the row where it covers the least."""
    rows = range(1, len(get_config()["layout"]["row_y"]) + 1)
    own = settings[tech_key].get("row", rows[-1])
    others = [box for key, entry in tree.items() if key != tech_key and entry["category"] == tree[tech_key]["category"]
              for box in _boxes(key, tree, settings)]

    def cost(row):
        placed = _boxes(tech_key, tree, {**settings, tech_key: {**settings[tech_key], "row": row}})
        return sum(box.clip(other).width * box.clip(other).height for box in placed for other in box.collideobjectsall(others)), abs(row - own)

    settings[tech_key]["row"] = min(rows, key=cost)


def _boxes(tech_key, tree, changes):
    """The rectangle of each level's button, without the scale of an art style. Year 0 is at the left edge."""
    # Local import: data.constants loads this module, and the translation checks load data.constants without pygame.
    import pygame
    entry, layout = tree[tech_key], get_config()["layout"]
    center_y = row_y(technology_row(tech_key, changes)) + layout["row_center_offset"]
    boxes = []
    for level, year in enumerate(mod_changes.shown_years(entry), 1):
        box = pygame.Rect((0, 0), button_dimensions(node_settings(tech_key, entry["category"], level, changes=changes)["button_size"]))
        box.center = year * layout["pixels_per_year"], center_y
        boxes.append(box)
    return boxes


@cache
def mod_settings():
    """{technology: settings} of the mods that are in effect now."""
    # Local import: queries needs the mods' data, and this module must load before the queries.
    from data import queries
    return with_mods(mod_loader.active_mods(), queries.get_tech_tree(), mod_items.active_items(), mod_changes.report_display)


def clear_mod_settings():
    mod_settings.cache_clear()
