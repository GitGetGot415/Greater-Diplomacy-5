"""Convert older Greater Diplomacy 5 (GD5) data to the current formats.

Every conversion of older GD5 data lives in this package. See data/migrations/MIGRATIONS.md.

versions.py       Version stamps and the conversion entry points, upgrade_save and upgrade_move.
conversions.py    Every conversion rule for older saves and moves. Every rule runs on every load.
validation.py     Shared recovery readers for saves and structural checks for player input.
released_content.py Generated released names and historical equipment meanings.
settings.py       Older settings names and mouse-button controls.
units.py          Older unit identifiers, categories, and unit metadata.
research.py       Saved research levels, prerequisites, and the active technology tree.
repairs.py        Load repairs against the active libraries, and faction roster repair.
tournament.py     Tournament move projections and encrypted-file payloads.

Keep imports from other games in their separate translation modules.
Loaders own saved-file access. Shared gameplay modules own current rules and validation.
Queries import this package. Keep query imports local to avoid that cycle.
Preserve unknown valid fields.

Never add version-numbered steps or a chain of steps. See MIGRATIONS.md.

Callers import names from this package. Tests that replace CURRENT_VERSION
must replace it in data.migrations.versions, which reads it.
"""

from data.migrations.versions import (
    NewerVersionError,
    version_number,
    CURRENT_VERSION,
    check_version,
    upgrade_save,
    upgrade_history_turn,
    move_version,
    upgrade_move,
)
from data.migrations.settings import (
    SETTING_ALIASES,
    LEGACY_SETTINGS_KEYWORD_NAMES,
    setting_keys,
    read_setting_value,
    controller_setting_values,
    normalize_ai_mode,
    migrate_setting_names,
    migrate_mouse_button_actions,
)
from data.migrations.research import (
    LEGACY_INFANTRY_RESEARCH_YEARS,
    migrate_infantry_research,
    clamp_research_levels,
    grant_research_prerequisites,
)
from data.migrations.units import (
    normalize_air_category,
    legacy_unit_tech_key,
    legacy_unit_metadata,
    legacy_unit_group,
    legacy_ai_force_category,
    normalize_cached_json_names,
    LEGACY_AIRCRAFT_NAMES,
    LEGACY_UNIT_NAMES,
    equipment_stage_aliases,
)
# Queries import these rules. tournament.py below imports queries, so export the rules first.
from data.migrations.conversions import (convert_focus_trees, convert_historical_leader_images,
                                         convert_scenario_interesting_countries, convert_scenario_settings,
                                         remove_legacy_game_setup_preferences)
from data.migrations.repairs import (
    clamp_building_level,
    clamp_building_queue,
    normalize_production_order,
    repair_faction_rosters,
)
from data.migrations.tournament import (
    tournament_player_intents,
    decode_saved_json,
)
from data.migrations.conversions import (
    LEGACY_RESEARCH_DEFAULT_DAYS,
    LEGACY_RESEARCH_POINTS_PER_DAY,
)
