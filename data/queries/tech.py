"""Technology and research queries, unit unlock lookups, and research-edit previews."""

import copy
import data.constants as c
from data.number_utils import count_label
from data.state_access import world_for, session_for
from data.queries.content import get_time_appropriate_research
from data.queries.unit_info import (
    get_base_unit_name,
    get_infantry_family_year,
    get_unit_research_requirement,
    get_unit_tier,
    is_unit_unlocked,
)
from data.queries.air import get_air_unit_traits
from data import queries


def apply_time_appropriate_research_to_map(context, year):
    """Overwrites the map default and every living nation's research with the
    time-appropriate levels for `year`.

    Shared by the research editor's manual toggle and the date editor's
    auto-recompute (when "force_time_appropriate_research" is on), so the two
    can't drift into computing this differently.
    """
    world_state = world_for(context)
    time_app_res = get_time_appropriate_research(year, context=context)
    world_state.default_research = time_app_res.copy()
    for cid in queries.get_living_nations(world_state.map_data):
        world_state.nation_data[cid]["research"] = time_app_res.copy()
    queries.refresh_unit_stats(world_state.map_data, world_state.nation_data, queries.get_unit_library(context))
    return time_app_res


def get_map_default_research(context):
    """Return a copy of the map's default starting research for the current tech tree.

    Maps without a saved default use a fresh template. A saved default keeps its
    levels for current techs and takes template levels for techs it lacks.
    Reading never changes the saved default; editors store a default only when the player saves one.
    """
    fresh_template = {tech: (c.START_YEAR if data["max_lvl"] == 9999 else 0) for tech, data in queries.get_tech_tree(context).items()}
    if "infantry_type" in fresh_template: fresh_template["infantry_type"] = 1
    if "cavalry" in fresh_template: fresh_template["cavalry"] = 1
    saved = world_for(context).default_research or {}
    return {tech: saved.get(tech, level) for tech, level in fresh_template.items()}


def get_total_turns(time_manager):
    """Calculates the total number of turns elapsed since the start of the scenario."""
    return time_manager.total_turns


def get_building_required_tech(b_name):
    """The (research, level) that unlocks a building, or (None, 0). The shared library also has buildings that a world disables."""
    research = queries.get_building_library().get(b_name, {}).get("research")
    return (research["tech"], research["level"]) if research else (None, 0)


def get_tech_display_name(tech_key, *, context=None):
    """Keep research labels independent of stable save/protocol IDs."""
    return queries.get_tech_tree(context).get(tech_key, {}).get("display_name", tech_key.replace("_", " ").title())


def get_unit_unlock_index(context=None):
    """Map (tech, level) to the unit names and air traits that level unlocks.

    One pass over the unit library. A caller that lists many techs, such as the
    research screen, builds this once and passes it to get_tech_unlocks instead
    of making that function scan every unit for every tech.
    """
    library = queries.get_unit_library(context)
    index = {}
    for name, stats in library.items():
        requirement = get_unit_research_requirement(name, library, context=context)
        if requirement[0] in c.DATED_UNIT_RESEARCH_TRACKS:
            index.setdefault(requirement, []).append(name)
        if stats.get("air_role"):
            index.setdefault(requirement, []).extend(get_air_unit_traits(name, context=context))
        if capacity := queries.aircraft_capacity({"type": name}, context=context):
            index.setdefault(requirement, []).append(f"Holds {capacity} aircraft, which sail with the ship.")
    return index


def get_tech_unlocks(tech_key, level, *, context=None, unit_unlocks=None):
    """Returns a list of strings detailing what this tech unlocks.

    `unit_unlocks` is an optional get_unit_unlock_index result for the same context.
    """
    if unit_unlocks is None:
        unit_unlocks = get_unit_unlock_index(context)
    unlocks = []
    for target_key, target_level in get_tech_level_gate_unlocks(tech_key, level, context=context):
        if target_key in c.DATED_UNIT_RESEARCH_TRACKS:
            # Equipment stages show their names, so players do not see these level numbers.
            name = queries.get_tech_tree(context)[target_key]["level_names"][str(target_level)]
        else:
            name = f"{get_tech_display_name(target_key, context=context)}, level {target_level}"
        unlocks.append(f"Research prerequisite: {name}")
    tech = queries.get_tech_tree(context).get(tech_key, {})
    for bonus in tech.get("building_output_bonuses", []):
        targets = list(bonus.get("building_families", []))
        targets.extend(group.replace("_", " ").title() for group in bonus.get("building_groups", []))
        for resource, amount in bonus.get("outputs", {}).items():
            increase = ((1.0 + amount) ** level - 1.0) * 100
            unlocks.append(f"+{increase:g}% {resource.title()} Output: {', '.join(targets)}")
        for resource, amount in bonus.get("flat_outputs", {}).items():
            unlocks.append(f"+{amount * level:g} {resource.title()} Output: {', '.join(targets)}")
    for modifier in tech.get("building_cost_modifiers", []):
        increase = modifier["increase"] * level * 100
        unlocks.append(f"{increase:+g}% Construction Cost for {', '.join(modifier['building_families'])}")
    if "unit_training" in tech:
        effect = tech["unit_training"]
        families = ", ".join(effect["unit_families"])
        unlocks.append(f"{families} Production Time: {count_label(effect['turns'], 'turn')}")
        unlocks.append(f"+{effect['health']} Max HP: {families}")
    bldg_lib = queries.get_building_library(context)
    for b_name in bldg_lib.keys():
        req_tech, req_lvl = queries.get_building_required_tech(b_name)
        if req_tech == tech_key and req_lvl == level:
            unlocks.append(b_name)
            
    # Hardcoded logic bonuses
    if tech_key == "bergius_process" and level == 1:
        unlocks.append(f"+{c.BERGIUS_FUEL_BONUS} Base Fuel/Turn")
    elif tech_key == "fuel_refining":
        limit = int(queries.get_max_fuel_conversion({"research": {tech_key: level}}) * 100)
        unlocks.append(f"Max Mat-to-Fuel Conversion: {limit}%")
        
    if tech_key == "general_recruitment":
        bonus = c.GENERAL_RECRUITMENT_BONUS
        unlocks.append(f"+{bonus} Base Manpower/Province")

    if tech_key == "resource_refining":
        mult = 1.0 + level * c.RESOURCE_REFINING_BONUS_PER_LVL
        unlocks.append(f"Resource Income x{mult:.1f}")

    if tech_key == "trucks" and level == 1:
        unlocks.append("Motorized Infantry (buildable up to your current Infantry tech)")
        unlocks.append("Naval units can now be loaded into Trucks")

    if tech_key == "armored_personnel_carriers" and level == 1:
        unlocks.append("Mechanized Infantry (buildable up to your current Infantry tech)")

    if tech_key == "infantry_fighting_vehicle" and level == 1:
        unlocks.append("Infantry Fighting Vehicle (buildable up to your current Infantry tech)")

    if tech_key == "submarine":
        unlocks.append("Invisible to neutral/enemy countries unless engaged in active combat")
        bonuses = ", ".join(f"x{multiplier:g} in {terrain.replace('_', ' ').title()}"
                            for terrain, multiplier in c.SUBMARINE_DAMAGE_BY_TERRAIN.items())
        unlocks.append(f"Damage {bonuses}; no bonus in other terrain.")

    unlocks.extend(unit_unlocks.get((tech_key, level), ()))

    return unlocks


def get_research_categories(tech_tree):
    """The tabs of the research screen, from left to right."""
    # Keep JSON category order for mod and scenario content.
    # Place Air before Industry when both categories are present.
    categories = list(dict.fromkeys(data["category"] for data in tech_tree.values()))
    if "AIR" in categories and "INDUSTRY" in categories:
        categories.remove("AIR")
        categories.insert(categories.index("INDUSTRY"), "AIR")
    return categories


def get_upgrade_target(unit_type, player_research, unit_library, tech_tree, *, context=None):
    """Return the researched equipment stage or tier within the current family.

    A mod's new unit can have fewer levels than its research. Its last level is then the target.
    """
    current = queries.get_unit_metadata(unit_type, unit_library, context=context)
    if current["tier_order"] <= 0:
        return None
    track = current["research"]["tech"]
    yearly = ("year" in current["research"] or
              any("minimum_year" in requirement for requirement in current["requirements"]))
    target = (get_infantry_family_year(track, player_research, tech_tree) if yearly
              else player_research.get(track, 0))
    if target is None or target <= 0:
        return None
    best, best_level = None, 0
    for name in unit_library:
        metadata = queries.get_unit_metadata(name, unit_library, context=context)
        if metadata["family"] != current["family"] or metadata["tier_order"] <= current["tier_order"]:
            continue
        level = metadata["tier_order"] if yearly else metadata["research"].get("level", 1)
        if level == target:
            return name
        if "based_on" in metadata and best_level < level < target:
            best, best_level = name, level
    return best


def get_best_preferred_unit(player_research, unit_library, preference_list, *, context=None):
    """Find the highest available tier in the existing family preference order."""
    for family in reversed(preference_list):
        candidates = [name for name in unit_library
                      if get_base_unit_name(name, unit_library, context=context) == family
                      and is_unit_unlocked(name, player_research, unit_library, context=context)]
        if candidates:
            return max(candidates, key=lambda name: get_unit_tier(name, unit_library, context=context))
    return None


def _best_unit_for_role(player_research, unit_library, role, preference_list, *, context=None):
    """Highest-scoring unlocked unit filling a role, by stats rather than by name.

    These two used to walk a hand-written list in constants.py backwards, so the
    last entry won: Main Battle Tanks and Destroyers the moment either was
    researched, whatever they cost, and Heavy Tanks, Artillery, Submarines and
    Carriers never. They keep their signatures because the random map generator
    seeds starting armies with them and mods may call them, but the answer now
    comes from map_logic.ai.ai_unit_eval like every other unit decision.

    The old preference list survives as the fallback for a caller with no
    research at all, where there is nothing to score.
    """
    # Local import: avoids a circular import with map_logic.ai.ai_unit_eval.
    from map_logic.ai import ai_unit_eval

    candidates = ai_unit_eval.buildable_units(player_research, unit_library)
    if candidates:
        prices = {res: 1.0 for res in ai_unit_eval.RESOURCES}
        ctx = ai_unit_eval.context(prices, volley=1000.0, stack=queries.typical_lane_slots())
        best = ai_unit_eval.best_by_role(
            ai_unit_eval.evaluate(candidates, unit_library, ctx), role)
        if best:
            return best
    return get_best_preferred_unit(player_research, unit_library, preference_list, context=context)


def get_best_offensive_unit(player_research, unit_library, *, context=None):
    """Finds the best offensive unit the nation has unlocked."""
    # Local import: avoids a circular import with map_logic.ai.ai_unit_eval.
    from map_logic.ai import ai_unit_eval
    return _best_unit_for_role(player_research, unit_library,
                               ai_unit_eval.ROLE_ASSAULT, c.AI_OFFENSIVE_UNIT_PREFERENCE, context=context)


def get_best_naval_unit(player_research, unit_library, *, context=None):
    """Finds the best naval unit the nation has unlocked."""
    # Local import: avoids a circular import with map_logic.ai.ai_unit_eval.
    from map_logic.ai import ai_unit_eval
    return _best_unit_for_role(player_research, unit_library,
                               ai_unit_eval.ROLE_NAVAL, c.AI_NAVAL_UNIT_PREFERENCE, context=context)


REQ_GROUP_KEYS = ("OR", "AND")


def get_tech_level_gate_unlocks(tech_key, level, *, context=None):
    """Return first research levels and added level gates that name this technology level."""
    unlocks = []
    for key, data in queries.get_tech_tree(context).items():
        gates = [(1, data.get("req", {}))]
        gates.extend((int(target), reqs) for target, reqs in data.get("level_reqs", {}).items())
        for target, requirements in gates:
            if ((key, target) not in unlocks
                    and any(dependency == tech_key and tech_requirement_level(required, target) == level
                            for dependency, required in queries.walk_tech_requirements(requirements))):
                unlocks.append((key, target))
    return unlocks


def get_tech_requirements(tech_data, target_level=1):
    """Combine base requirements with gates at or below the target level."""
    requirements = [tech_data.get("req", {})]
    requirements.extend(reqs for level, reqs in tech_data.get("level_reqs", {}).items()
                        if int(level) <= target_level)
    requirements = [reqs for reqs in requirements if reqs]
    if not requirements:
        return {}
    return requirements[0] if len(requirements) == 1 else {"AND": requirements}


def tech_requirement_level(value, target_level):
    """Resolve a fixed prerequisite level or a MATCH_LEVEL expression, such as MATCH_LEVEL-1 or MATCH_LEVEL<=20."""
    if isinstance(value, str) and value.startswith("MATCH_LEVEL"):
        offset, _, limit = value[len("MATCH_LEVEL"):].partition("<=")
        level = target_level + (int(offset) if offset else 0)
        return min(level, int(limit)) if limit else level
    return value


def check_tech_requirements(res_levels, reqs, target_lvl=1):
    """Centralized tech requirement checker.

    A plain {tech: lvl, ...} mapping means every entry has to be met. "OR" and
    "AND" each take a LIST of such mappings and may be nested inside each other:
        {"AND": [{"heavy_tank": 4}, {"OR": [{"light_tank": 1}, {"armored_car": 1}]}]}
    Anything that is not a group key is read as a tech name.
    """
    if not reqs: return True

    if "OR" in reqs:
        return any(check_tech_requirements(res_levels, sub, target_lvl) for sub in reqs["OR"])
    if "AND" in reqs:
        return all(check_tech_requirements(res_levels, sub, target_lvl) for sub in reqs["AND"])
    return all(res_levels.get(k, 0) >= tech_requirement_level(v, target_lvl) for k, v in reqs.items())


def research_start_error(research, tech_name, tech):
    """Return the reason that a country cannot start the next level."""
    current_level = research.get(tech_name, 0)
    if not isinstance(current_level, int) or current_level < 0:
        return "Invalid research level."
    if current_level >= tech.get("max_lvl", 0):
        return "That research is already complete."
    target_level = current_level + 1
    if not check_tech_requirements(research, get_tech_requirements(tech, target_level), target_level):
        return "Research requirements are not met."
    cost = tech.get("cost")
    if not isinstance(cost, (int, float)) or cost <= 0:
        return "Invalid research technology."
    return ""


def build_research_project(tech_name, points_remaining):
    """Construct the current project schema without changing progress policy."""
    return {"tech_name": tech_name, "points_remaining": points_remaining}


def canonical_research_selection(country_data, requested, tech_tree=None, *, context=None):
    """Preview an ordered selection using authoritative progress and prerequisites."""
    if (not isinstance(requested, list) or
            any(not isinstance(tech, str) for tech in requested) or
            len(set(requested)) != len(requested)):
        raise ValueError("Invalid research selection.")
    if not isinstance(country_data, dict):
        raise ValueError("Unknown country research selection.")
    tech_tree = queries.get_tech_tree(context) if tech_tree is None else tech_tree
    research = country_data.get("research", {})
    if not isinstance(research, dict):
        raise ValueError("Invalid authoritative research data.")
    current_queue = country_data.get("research_queue", [])
    if not isinstance(current_queue, list):
        raise ValueError("Invalid authoritative research queue.")
    running = {project.get("tech_name"): project for project in current_queue
               if isinstance(project, dict) and isinstance(project.get("tech_name"), str)}
    # A mod that is off now can have given more slots. The country can still cancel those projects one at a time.
    if len(requested) > c.RESEARCH_SLOTS and not running.keys() >= set(requested):
        raise ValueError("Invalid research selection.")
    progress = copy.deepcopy(country_data.get("research_progress", {}))
    if not isinstance(progress, dict):
        progress = {}

    # Paused projects retain the authoritative remaining point total.
    for tech_name, project in running.items():
        if tech_name not in requested:
            remaining = project.get("points_remaining", tech_tree.get(tech_name, {}).get("cost", 0))
            if isinstance(remaining, (int, float)) and remaining >= 0:
                progress[tech_name] = remaining

    canonical_projects = []
    for tech_name in requested:
        tech = tech_tree.get(tech_name)
        if not isinstance(tech, dict):
            raise ValueError("Unknown research technology.")
        if tech_name in running:
            # Keep the server's project object and progress, never the
            # similarly shaped value supplied by a client.
            project = copy.deepcopy(running[tech_name])
        else:
            error = research_start_error(research, tech_name, tech)
            if error:
                raise ValueError(error)
            cost = tech["cost"]
            remaining = progress.pop(tech_name, cost)
            if not isinstance(remaining, (int, float)) or remaining < 0:
                remaining = cost
            project = build_research_project(tech_name, remaining)
        progress.pop(tech_name, None)
        canonical_projects.append(project)
    return {"projects": canonical_projects,
            "research_progress": progress}


def edited_research_levels(research, tech_key, level, researched, tech_tree=None, *, context=None):
    """Grant prerequisites or remove dependent levels without changing the input."""
    tree = queries.get_tech_tree(context) if tech_tree is None else tech_tree
    if not isinstance(tech_key, str) or tech_key not in tree:
        raise ValueError("This technology is not available in this map.")
    if isinstance(level, bool) or not isinstance(level, int) or not 1 <= level <= tree[tech_key]["max_lvl"]:
        raise ValueError("Select a technology level within this map's research tree.")
    if researched is None:
        researched = research.get(tech_key, 0) < level
    result = dict(research)

    def grant(key, required, state, visiting, verified):
        if required <= 0 or verified.get(key, 0) >= required:
            return
        if key not in tree or required > tree[key]["max_lvl"]:
            raise ValueError("A research prerequisite is unavailable in this map.")
        if key in visiting:
            raise ValueError("Research prerequisites contain a cycle.")
        for target in range(verified.get(key, 0) + 1, required + 1):
            satisfy(get_tech_requirements(tree[key], target), target, state, visiting | {key}, verified)
            state[key] = max(state.get(key, 0), target)
            verified[key] = target

    def satisfy(requirements, target, state, visiting, verified):
        if "OR" in requirements:
            candidates = []
            for branch in requirements["OR"]:
                candidate = dict(state)
                candidate_verified = dict(verified)
                try:
                    satisfy(branch, target, candidate, visiting, candidate_verified)
                except ValueError:
                    continue
                added = sum(max(0, value - state.get(key, 0)) for key, value in candidate.items())
                candidates.append((added, candidate, candidate_verified))
            if not candidates:
                raise ValueError("No research prerequisite branch is available in this map.")
            _, chosen, chosen_verified = min(candidates, key=lambda item: item[0])
            state.update(chosen)
            verified.update(chosen_verified)
        elif "AND" in requirements:
            for branch in requirements["AND"]:
                satisfy(branch, target, state, visiting, verified)
        else:
            for key, value in requirements.items():
                grant(key, tech_requirement_level(value, target), state, visiting, verified)

    if researched:
        grant(tech_key, level, result, set(), {})
    else:
        result[tech_key] = min(result.get(tech_key, 0), level - 1)
        affected = {tech_key}
        while True:
            changed = False
            for key, data in tree.items():
                requirements = get_tech_requirements(data, data["max_lvl"])
                if not any(dependency in affected for dependency, _ in queries.walk_tech_requirements(requirements)):
                    continue
                current = result.get(key, 0)
                for target in range(1, current + 1):
                    if not queries.check_tech_requirements(result, get_tech_requirements(data, target), target):
                        result[key] = target - 1
                        affected.add(key)
                        changed = True
                        break
            if not changed:
                break
    return result


def can_edit_starting_research(context, country_id):
    """Starting research edits belong to a local map editor and a living country."""
    return bool(session_for(context).is_editor
                and can_edit_country_research(context, country_id))


def can_edit_country_research(context, country_id):
    """Allow direct research changes in a local editor or permitted spectator game."""
    world_state = world_for(context)
    session_state = session_for(context)
    return bool((session_state.is_editor
                 or (session_state.player_country == "Spectator"
                     and c.SPECTATOR_CAN_EDIT_RESEARCH))
                and not session_state.tactical_mode
                and not session_state.is_tournament
                and not session_state.is_realtime
                and isinstance(country_id, str)
                and country_id in world_state.nation_data
                and country_id in queries.get_living_nations(world_state.map_data))


def toggle_starting_research(context, country_id, tech_key, level):
    """Apply a map editor click through the shared country research editor."""
    if not can_edit_starting_research(context, country_id):
        raise ValueError("Starting research can only be changed for a country in the local map editor.")
    return toggle_country_research(context, country_id, tech_key, level)


def toggle_country_research(context, country_id, tech_key, level):
    """Apply a permitted click and clear projects invalidated by changed research."""
    world_state = world_for(context)
    if not can_edit_country_research(context, country_id):
        raise ValueError("Research editing requires a local map editor or permitted spectator.")
    country = world_state.nation_data[country_id]
    state, _ = preview_country_research_edit(country, tech_key, level, context=context)
    changed = {key for key, value in state["research"].items() if value != country.get("research", {}).get(key, 0)}
    _apply_country_research_state(context, country_id, state)
    return changed


RESEARCH_EDIT_FIELDS = ("research", "research_queue", "research_progress", "current_research")


def country_research_edit_state(country):
    """Copy research fields without retaining references to the live country."""
    return {key: copy.deepcopy(country[key]) for key in RESEARCH_EDIT_FIELDS if key in country}


def preview_country_research_edit(country, tech_key, level, *, context=None):
    """Return changed research fields and the projects whose progress is discarded."""
    country = country_research_edit_state(country)
    research = country.get("research", {})
    tree = queries.get_tech_tree(context)
    result = edited_research_levels(research, tech_key, level, None, tree, context=context)
    changed = {key for key in result if result[key] != research.get(key, 0)}
    research = country.setdefault("research", {})
    research.update(result)
    invalidated = set(changed)
    pending = {project["tech_name"] for project in country.get("research_queue", [])}
    pending.update(country.get("research_progress", {}))
    current_research = country.get("current_research")
    if isinstance(current_research, str):
        pending.add(current_research)
    for key in pending:
        if key in tree and (research.get(key, 0) >= tree[key]["max_lvl"]
                           or not queries.check_tech_requirements(research, get_tech_requirements(tree[key], research.get(key, 0) + 1),
                                                          research.get(key, 0) + 1)):
            invalidated.add(key)
    if "research_queue" in country:
        country["research_queue"][:] = [project for project in country["research_queue"]
                                        if project["tech_name"] not in invalidated]
    for key in invalidated:
        country.get("research_progress", {}).pop(key, None)
    if isinstance(current_research, str) and current_research in invalidated:
        country["current_research"] = None
    return country, invalidated & pending


def _apply_country_research_state(context, country_id, state):
    """Apply research fields while preserving existing dictionary and list references."""
    country = world_for(context).nation_data[country_id]
    training = queries.get_unit_training(country.get("research", {}), context=context)
    for key in RESEARCH_EDIT_FIELDS:
        if key not in state:
            continue
        value = copy.deepcopy(state[key])
        current = country.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            current.clear()
            current.update(value)
        elif isinstance(current, list) and isinstance(value, list):
            current[:] = value
        else:
            country[key] = value
    queries.refresh_trained_unit_stats(context, country_id, training)


def confirm_country_research_edit(context, country_id, original, draft):
    """Save a permitted spectator draft only if the live research is unchanged."""
    world_state = world_for(context)
    session_state = session_for(context)
    if (session_state.player_country != "Spectator"
            or session_state.is_editor
            or not can_edit_country_research(context, country_id)):
        raise ValueError("Research editing requires a permitted local spectator.")
    country = world_state.nation_data[country_id]
    if country_research_edit_state(country) != original:
        raise ValueError("Country research changed while editing. Cancel and reopen this country's research.")
    _apply_country_research_state(context, country_id, draft)


def walk_tech_requirements(reqs):
    """Yields every (tech_name, required_level) leaf in a req block, at any nesting depth."""
    for key, val in (reqs or {}).items():
        if key in REQ_GROUP_KEYS:
            for sub in val:
                yield from walk_tech_requirements(sub)
        else:
            yield key, val


def limit_tech_requirements(reqs, limits):
    """Rebuilds a req block for technologies that lost their last levels. `limits` has {tech: its last level}."""
    def limited(key, value):
        if key in REQ_GROUP_KEYS:
            return [limit_tech_requirements(sub, limits) for sub in value]
        if key not in limits:
            return value
        return f"{value}<={limits[key]}" if isinstance(value, str) else min(value, limits[key])

    return {key: limited(key, value) for key, value in (reqs or {}).items()}


def strip_disabled_tech_requirements(reqs, disabled_techs):
    """Rebuilds a req block with every leaf naming a disabled tech bypassed
    (treated as already satisfied), so a scenario that disables a unit/building
    never leaves some other tech permanently unresearchable behind it.

    Mirrors the OR/AND walk in check_tech_requirements/walk_tech_requirements,
    but returns a smaller req tree instead of a bool: a satisfied AND clause is
    dropped, and an OR satisfied by one clause collapses the whole group.
    """
    if not reqs or not disabled_techs:
        return reqs or {}

    if "OR" in reqs:
        subs = [strip_disabled_tech_requirements(sub, disabled_techs) for sub in reqs["OR"]]
        if any(not sub for sub in subs):
            return {}
        return {"OR": subs}

    if "AND" in reqs:
        subs = [strip_disabled_tech_requirements(sub, disabled_techs) for sub in reqs["AND"]]
        subs = [sub for sub in subs if sub]
        if not subs:
            return {}
        if len(subs) == 1:
            return subs[0]
        return {"AND": subs}

    return {k: v for k, v in reqs.items() if k not in disabled_techs}


def get_exact_year(time_manager):
    """Calculates the exact fractional year based on the game's 360-day calendar."""
    return time_manager.year + (time_manager.month_index / 12.0) + (time_manager.day / 360.0)


def get_research_year(nation_data, country_id, current_exact_year):
    """The year a country's ahead-of-time penalty measures from.

    Quality shifts it: a professional country researches as though it were up
    to ten months later, a numerous one as though it were up to ten months
    earlier. The calendar itself does not move.
    """
    # Politics imports the query package for its other rules.
    from map_logic import politics
    return current_exact_year + politics.axis_effect(nation_data, country_id, "research_year_months") / 12.0


def get_research_multiplier(current_exact_year, target_year):
    """Calculates the ahead-of-time penalty multiplier.

    Pass a country's get_research_year, not the bare calendar year.
    """
    years_ahead = target_year - current_exact_year
    if years_ahead > 0:
        return c.EARLY_RESEARCH_MULTIPLIER ** years_ahead
    return 1.0


def get_unmodified_research_points(days_per_turn):
    """Points per slot before the economic system, policies, and other modifiers."""
    return c.BASE_RESEARCH_POINTS_PER_DAY * days_per_turn


def get_base_research_points(nation_data, country_id, days_per_turn):
    """Normal points per slot before project-specific modifiers."""
    _, _, modified = get_base_research_rates(nation_data, country_id, days_per_turn)
    return modified


def get_base_research_rates(nation_data, country_id, days_per_turn):
    """Return per-slot points before modifiers, after the political system, and after policy."""
    # Politics imports the query package for its other rules.
    from map_logic import politics
    base = get_unmodified_research_points(days_per_turn)
    political = base * politics.axis_effect(nation_data, country_id, "research")
    modified = base * politics.research_multiplier(nation_data, country_id)
    return base, political, modified


def get_project_research_rate(base_points, nation_data, country_id, tech_name, level):
    """An on-time project's normal rate, including completed faction research."""
    return base_points * (1.0 + queries.get_faction_research_bonus(country_id, tech_name, level, nation_data))


def next_research_turn_year(time_manager, days_per_turn):
    """The first research tick uses the date after the turn advances."""
    return get_exact_year(time_manager) + days_per_turn / 360.0


MAX_RESEARCH_ESTIMATE_TURNS = 5000


def estimate_normal_research(context, country_id, tech_name, level, target_year, cost, *, use_saved_progress=False):
    """Estimate regular progress at the current rate and retain any saved project progress."""
    world = world_for(context)
    nation_data = world.nation_data
    # Scenario pickers can show a technology without a selected country.
    country = nation_data.get(country_id, {})
    saved = None
    if use_saved_progress and level == country.get("research", {}).get(tech_name, 0) + 1:
        saved = country.get("research_progress", {}).get(tech_name)
        for project in country.get("research_queue", []):
            if project["tech_name"] == tech_name:
                saved = project["points_remaining"]
                break

    remaining = cost if saved is None else saved
    days = queries.get_days_per_turn(world.scenario_settings)
    starting_year = next_research_turn_year(world.time_manager, days)
    initial_year = get_research_year(nation_data, country_id, starting_year)
    base = get_base_research_points(nation_data, country_id, days)
    rate = queries.get_project_research_rate(base, nation_data, country_id, tech_name, level)
    sharing = queries.get_faction_research_bonus(country_id, tech_name, level, nation_data)
    if rate <= 0:
        return None, None, sharing, saved is not None

    points = on_time_points = 0
    on_time_turns = 0
    for elapsed in range(MAX_RESEARCH_ESTIMATE_TURNS):
        if points >= remaining:
            return elapsed, on_time_turns, sharing, saved is not None
        year = initial_year + elapsed * days / 360.0
        points += rate * queries.get_research_multiplier(year, target_year)
        if on_time_points < remaining:
            on_time_turns += 1
            on_time_points += rate
    turns = MAX_RESEARCH_ESTIMATE_TURNS if points >= remaining else None
    return turns, on_time_turns, sharing, saved is not None


def get_normal_research_progress(nation_data, country_id, tech_tree, days_per_turn, current_year):
    """Calculate each queued project's regular progress for the turn."""
    country = nation_data[country_id]
    levels = country.get("research", {})
    base_points = get_base_research_points(nation_data, country_id, days_per_turn)
    research_year = get_research_year(nation_data, country_id, current_year)
    progress = {}
    for project in country.get("research_queue", []):
        tech_name = project["tech_name"]
        level = levels.get(tech_name, 0)
        years = tech_tree.get(tech_name, {}).get("years", [1850])
        target_year = years[min(level, len(years) - 1)]
        rate = queries.get_project_research_rate(base_points, nation_data, country_id, tech_name, level + 1)
        progress[tech_name] = rate * queries.get_research_multiplier(research_year, target_year)
    return progress


def has_free_research_slots(nation, nation_data):
    """Returns True if the nation is researching fewer than c.RESEARCH_SLOTS techs."""
    # Prevent the research notification from popping up for the Spectator or Ocean
    if nation in c.UNPLAYABLE_NATIONS:
        return False

    queue = nation_data.get(nation, {}).get("research_queue", [])
    return len(queue) < c.RESEARCH_SLOTS
