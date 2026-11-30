"""Own focus tree definitions, legal selections, and country progress."""

from collections import deque
from copy import deepcopy

import data.constants as c
from data import queries
from data.queries.content import get_scenario_flag
from map_logic import focus_rules


PREREQUISITE_MODES = {"all": "Require All", "any": "Require Any"}


def enabled(world):
    return get_scenario_flag("use_focus_trees", c.DEFAULT_USE_FOCUS_TREES, world.scenario_settings)


def has_trees(world):
    return bool(world.default_focus_tree or any(country.get("focus_tree") for country in world.nation_data.values()))


def tree_for(world, country_id):
    """Return the country's tree or the shared map default."""
    country = world.nation_data.get(country_id)
    if country_id in c.UNPLAYABLE_NATIONS or not isinstance(country, dict):
        return {}
    return country.get("focus_tree") or world.default_focus_tree


def progress_for(world, country_id):
    return world.nation_data.get(country_id, {}).get("focus_progress", {})


def exclusive_nodes(tree, node_id):
    exclusions = tree[node_id].get("exclusive", [])
    return [key for key, node in tree.items() if key in exclusions or node_id in node.get("exclusive", [])]


def prerequisite_mode(node):
    return node.get("prerequisite_mode", "all")


def node_status(tree, progress, node_id, *, world=None, country_id=None):
    """Return the node state and the reason a new selection is blocked."""
    node = tree[node_id]
    completed = set(progress.get("completed", []))
    active = progress.get("active")
    queued = progress.get("queued")
    if node_id in completed:
        return "completed", "Focus completed."
    if node_id == active:
        return "active", "Focus in progress."
    if node_id == queued:
        return "queued", "Focus selected for this turn."
    chosen = completed | ({active} if active else set())
    if chosen:
        for other_id in exclusive_nodes(tree, node_id):
            if other_id in chosen:
                return "locked", f"Excluded by {tree[other_id]['name']}."
    prerequisites = node.get("prerequisites", [])
    requires_any = prerequisite_mode(node) == "any"
    missing = [target for target in prerequisites if target not in completed]
    if missing and (not requires_any or len(missing) == len(prerequisites)):
        requirement = "Requires one of " if requires_any and len(prerequisites) > 1 else "Requires "
        return "locked", requirement + ", ".join(tree[target]["name"] for target in missing) + "."
    if active or queued:
        return "locked", "Only one focus can be selected at a time."
    if country_id is not None:
        unmet = focus_rules.first_unmet(world, country_id, node.get("conditions", []))
        if unmet:
            return "locked", f"Start condition unmet. {unmet}."
    return "available", ""


def validate_selection(world, country_id, node_id):
    """Validate a focus ID against current authoritative country state."""
    if not enabled(world):
        raise ValueError("Focus trees are off.")
    if country_id not in queries.get_living_nations(world.map_data):
        raise ValueError("This country has no territory.")
    tree = tree_for(world, country_id)
    if not isinstance(node_id, str) or node_id not in tree:
        raise ValueError("Unknown focus.")
    progress = progress_for(world, country_id)
    status, reason = node_status(tree, progress, node_id, world=world, country_id=country_id)
    if status not in ("available", "queued"):
        raise ValueError(reason)


def queue_focus(world, country_id, node_id):
    validate_selection(world, country_id, node_id)
    world.nation_data[country_id].setdefault("focus_progress", {})["queued"] = node_id


def undo_selection(world, country_id):
    """Remove a selection made during planning."""
    progress = progress_for(world, country_id)
    if progress:
        progress.pop("queued", None)
        if not progress:
            world.nation_data[country_id].pop("focus_progress")


def queue_ai_focuses(context):
    world = context.world
    if not enabled(world):
        return
    for country_id in queries.get_active_ai_nations(context, randomize=False):
        tree = tree_for(world, country_id)
        progress = progress_for(world, country_id)
        available = [node_id for node_id in tree
                     if node_status(tree, progress, node_id, world=world, country_id=country_id)[0] == "available"]
        if available:
            selected = min(available, key=lambda node_id: (-tree[node_id].get("priority", 0), node_id))
            queue_focus(world, country_id, selected)


def start_queued(context):
    """Start legal choices using the date and turn on which they were queued."""
    world = context.world
    if not enabled(world):
        return
    for country_id in sorted(queries.get_living_nations(world.map_data)):
        progress = progress_for(world, country_id)
        queued = progress.pop("queued", None)
        if queued is None:
            continue
        tree = tree_for(world, country_id)
        if queued not in tree:
            continue
        node = tree[queued]
        try:
            validate_selection(world, country_id, queued)
        except ValueError as error:
            if country_id == context.session.player_country:
                context.show_feedback(f"{node['name']}: {error}")
            continue
        progress["active"] = queued
        progress["turns_remaining"] = node["turns"]
        _award_rewards(context, country_id, node, queued, progress, starting=True)


def tick(context):
    """Advance one resolved turn and award each completed focus once."""
    world = context.world
    if not enabled(world):
        return
    for country_id in sorted(queries.get_living_nations(world.map_data)):
        progress = progress_for(world, country_id)
        active = progress.get("active")
        if not active:
            continue
        tree = tree_for(world, country_id)
        if active not in tree:
            progress.pop("active")
            progress.pop("turns_remaining", None)
            if "skipped_rewards" in progress:
                progress["skipped_rewards"].pop(active, None)
            continue
        progress["turns_remaining"] -= 1
        if progress["turns_remaining"] > 0:
            continue
        progress["completed"] = [*progress.get("completed", []), active]
        progress.pop("active")
        progress.pop("turns_remaining")
        _award_rewards(context, country_id, tree[active], active, progress)


def _award_rewards(context, country, node, node_id, progress, *, starting=False):
    field = "start_effects" if starting else "effects"
    skipped = list(focus_rules.apply_rewards(context, country, node.get(field, [])))
    if skipped:
        progress.setdefault("skipped_rewards", {}).setdefault(node_id, []).extend(skipped)
        if country == context.session.player_country:
            status = "started" if starting else "completed"
            context.show_feedback(f"{node['name']} {status}. Rewards skipped: {len(skipped)}.")


def validate_tree(tree):
    """Check the node fields and whether every node has a possible path."""
    if not isinstance(tree, dict):
        raise ValueError("A focus tree must contain named nodes.")
    prerequisites, exclusive = {}, {}
    for node_id, node in tree.items():
        if (not isinstance(node_id, str) or not node_id.strip() or not isinstance(node, dict)
                or not isinstance(node.get("name"), str) or not node["name"].strip()
                or not isinstance(node.get("description", ""), str)
                or type(node.get("turns")) is not int or node["turns"] < 1
                or type(node.get("priority", 0)) is not int):
            raise ValueError("Each focus needs an ID, name, and positive duration.")
        position = node.get("position", [0, 0])
        if not isinstance(position, list) or len(position) != 2 or any(type(axis) is not int for axis in position):
            raise ValueError(f"{node['name']} needs a valid position.")
        mode = prerequisite_mode(node)
        if not isinstance(mode, str) or mode not in PREREQUISITE_MODES:
            raise ValueError(f"{node['name']} has an invalid prerequisite mode.")
        if "rewards" in node:
            raise ValueError(f"{node['name']} has an invalid resource reward.")
        try:
            focus_rules.validate_entries(node.get("conditions", []), focus_rules.CONDITIONS)
            focus_rules.validate_entries(node.get("start_effects", []), focus_rules.REWARDS)
            focus_rules.validate_entries(node.get("effects", []), focus_rules.REWARDS)
        except ValueError as error:
            raise ValueError(f"{node['name']}: {error}") from error
        for field, links in (("prerequisites", prerequisites), ("exclusive", exclusive)):
            targets = node.get(field, [])
            if (not isinstance(targets, list)
                    or any(not isinstance(target, str) or target == node_id or target not in tree for target in targets)
                    or len(set(targets)) != len(targets)):
                raise ValueError(f"{node['name']} has an invalid {field} link.")
            links[node_id] = set(targets)

    children = {node_id: [] for node_id in tree}
    pending = {node_id: len(targets) for node_id, targets in prerequisites.items()}
    for node_id, targets in prerequisites.items():
        for target in targets:
            children[target].append(node_id)
    ready = deque(node_id for node_id, count in pending.items() if not count)
    ordered = []
    while ready:
        node_id = ready.popleft()
        ordered.append(node_id)
        for child in children[node_id]:
            pending[child] -= 1
            if not pending[child]:
                ready.append(child)
    if len(ordered) != len(tree):
        raise ValueError("Focus prerequisites form a loop.")

    if any(exclusive.values()):
        for node_id, targets in exclusive.items():
            for target in targets:
                exclusive[target].add(node_id)
        for node_id in ordered:
            if not _has_compatible_path(tree, prerequisites, exclusive, node_id):
                raise ValueError(f"{tree[node_id]['name']} requires mutually exclusive focuses.")


def _has_compatible_path(tree, prerequisites, exclusive, node_id):
    """Check mandatory links first, then search alternatives until one path works."""
    paths = [({node_id}, set(), [])]
    while paths:
        pending, included, alternatives = paths.pop()
        while pending:
            focus = pending.pop()
            if exclusive[focus] & included:
                break
            included.add(focus)
            targets = prerequisites[focus]
            if targets and prerequisite_mode(tree[focus]) == "any":
                alternatives.append(targets)
            else:
                pending.update(targets - included)
        else:
            remaining = [targets for targets in alternatives if targets.isdisjoint(included)]
            if not remaining:
                return True
            choices = remaining.pop()
            paths.extend(({choice}, included.copy(), remaining.copy())
                         for choice in choices if exclusive[choice].isdisjoint(included))
    return False


def store_tree(world, country_id, tree):
    """Save a map editor tree. An empty country tree restores inheritance."""
    validate_tree(tree)
    if country_id is None:
        world.default_focus_tree = deepcopy(tree)
    elif tree:
        world.nation_data[country_id]["focus_tree"] = deepcopy(tree)
    else:
        world.nation_data[country_id].pop("focus_tree", None)


def restore_trees(world, save_data):
    """Restore the map default after loading and validate all authored trees."""
    default = save_data.get("default_focus_tree", {})
    validate_tree(default)
    for country_id, country in world.nation_data.items():
        if "focus_tree" in country:
            try:
                validate_tree(country["focus_tree"])
            except ValueError as error:
                raise ValueError(f"{country_id}: {error}") from error
        progress = country.get("focus_progress", {})
        if not isinstance(progress, dict):
            raise ValueError(f"{country_id}: Invalid focus progress.")
        completed = progress.get("completed", [])
        active = progress.get("active")
        if (not isinstance(completed, list) or any(not isinstance(node_id, str) for node_id in completed)
                or len(set(completed)) != len(completed)
                or any(field in progress and not isinstance(progress[field], str) for field in ("active", "queued"))
                or ("active" in progress and (type(progress.get("turns_remaining")) is not int
                                              or progress["turns_remaining"] < 1 or active in completed))):
            raise ValueError(f"{country_id}: Invalid focus progress.")
        skipped = progress.get("skipped_rewards", {})
        if (not isinstance(skipped, dict) or any((node_id not in completed and node_id != active) or not isinstance(notes, list)
                or any(not isinstance(note, str) for note in notes) for node_id, notes in skipped.items())):
            raise ValueError(f"{country_id}: Invalid skipped focus rewards.")
    world.default_focus_tree = deepcopy(default)
