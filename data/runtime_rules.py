"""Resolve scenario rules and active content for one world."""

# state_access constructs WorldState, which imports RuntimeRules. Keep queries and state_access imports local to avoid that cycle.


import pickle
from dataclasses import dataclass, field
from data.world_nations import WorldNations



class ActiveLibrary(dict):
    """Carry the explicit rule context through existing library-based interfaces."""

    def __init__(self, runtime):
        super().__init__()
        self.runtime_rules = runtime


@dataclass
class RuntimeRules:
    libraries: dict = field(default_factory=dict)
    disabled_tech_keys: set = field(default_factory=set)
    indexes: dict = field(default_factory=dict)
    revision: int = 0

    def rebuild(self, settings, defaults, *, map_editor=False):
        """Replace derived content in place. Saved settings remain authoritative.

        Each Unit / Building Stats category uses the map's defaults or the player's values.
        The map editor always uses the map's defaults.
        """
        # Local import: avoids a circular import with data.queries.
        from data import queries

        settings = queries.effective_scenario_settings(settings, map_editor=map_editor)

        # Each world owns its copy. Pickle copies this JSON data faster than deepcopy.
        active = {name: pickle.loads(pickle.dumps(dict(library), pickle.HIGHEST_PROTOCOL))
                  for name, library in defaults.items()}
        units = active['unit_library']
        buildings = active['building_library']
        tree = active['tech_tree']
        queries.apply_unit_range_overrides(units, settings)
        queries.apply_building_stat_overrides(buildings, settings)
        for library, key, time_key in (
                (units, 'unit_turn_overrides', 'production_time'),
                (buildings, 'building_turn_overrides', 'time')):
            for name, stats in library.items():
                family = queries.get_base_item_name(name)
                if family in settings.get(key, {}):
                    stats[time_key] = settings[key][family]
        disabled = set()
        for library, key in ((units, 'unit_disabled'), (buildings, 'building_disabled')):
            for name in list(library):
                if queries.get_base_item_name(name) not in settings.get(key, []):
                    continue
                tech = (queries.get_unit_research_requirement(name, library)[0]
                        if library is units else queries.get_building_required_tech(name)[0])
                if tech:
                    disabled.add(tech)
                del library[name]
        for key in disabled:
            tree.pop(key, None)
        if disabled:
            for stats in tree.values():
                stats['req'] = queries.strip_disabled_tech_requirements(stats.get('req', {}), disabled)
                if 'level_reqs' in stats:
                    stats['level_reqs'] = {
                        level: queries.strip_disabled_tech_requirements(reqs, disabled)
                        for level, reqs in stats['level_reqs'].items()}
        for name, library in active.items():
            destination = self.libraries.setdefault(name, ActiveLibrary(self))
            destination.clear()
            destination.update(library)
        self.disabled_tech_keys = disabled
        self.indexes.clear()
        self.revision += 1


def for_world(context):
    """Initialize world content lazily. A library carries the rules of the world it came from."""
    # Local import: avoids a circular import with data.queries.
    from data import queries
    # Local import: avoids a circular import with data.state_access.
    from data.state_access import world_for

    if isinstance(context, ActiveLibrary):
        return context.runtime_rules
    world = world_for(context)
    runtime = world.runtime_rules
    if not runtime.libraries:
        runtime.rebuild(world.scenario_settings, {
            name: queries._load_cached_json(name)
            for name in ('unit_library', 'building_library', 'tech_tree')}, map_editor=_is_map_editor(context))
    return runtime


def _is_map_editor(context):
    # Local import: avoids a circular import with data.game_state.
    from data.game_state import WorldState
    # A world and its country records carry no session. Only a game context can be the map editor.
    return not isinstance(context, (WorldState, WorldNations)) and context.session.is_editor


def rebuild(context, *, reload_defaults=False):
    """Reconstruct one world's content after loading, editing, or snapshot replacement."""
    # Local import: avoids a circular import with data.queries.
    from data import queries
    # Local import: avoids a circular import with data.state_access.
    from data.state_access import world_for

    runtime = for_world(context)
    defaults = {name: queries._load_cached_json(name, reload=reload_defaults)
                for name in ('unit_library', 'building_library', 'tech_tree')}
    runtime.rebuild(world_for(context).scenario_settings, defaults, map_editor=_is_map_editor(context))
    return runtime


def flag(context, name, default=False):
    # Local import: avoids a circular import with data.queries.
    from data import queries
    # Local import: avoids a circular import with data.state_access.
    from data.state_access import world_for
    return queries.get_scenario_flag(name, default, world_for(context).scenario_settings)


def value(context, name, default, cast=float):
    # Local import: avoids a circular import with data.state_access.
    from data.state_access import world_for
    raw = world_for(context).scenario_settings.get(name, default)
    try:
        return cast(raw)
    except (ValueError, TypeError):
        return default
