"""Own scenario focus tree definitions and country inheritance."""

from collections import deque
from copy import deepcopy

import data.constants as c
from data.queries.content import get_scenario_flag


def enabled(world):
    return get_scenario_flag("use_focus_trees", c.DEFAULT_USE_FOCUS_TREES, world.scenario_settings)


def tree_for(world, country_id):
    """Return the country's tree or the shared map default."""
    country = world.nation_data.get(country_id)
    if country_id in c.UNPLAYABLE_NATIONS or not isinstance(country, dict):
        return {}
    return country.get("focus_tree") or world.default_focus_tree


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
        rewards = node.get("rewards", {})
        if (not isinstance(rewards, dict)
                or any(resource not in c.ECON_RESOURCE_KEYS or type(amount) is not int or amount <= 0
                       for resource, amount in rewards.items())):
            raise ValueError(f"{node['name']} has an invalid resource reward.")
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
    paths = {node_id: {node_id} for node_id in tree}
    visited = 0
    while ready:
        node_id = ready.popleft()
        visited += 1
        path = paths[node_id]
        if any(exclusive[target] & path for target in path):
            raise ValueError(f"{tree[node_id]['name']} requires mutually exclusive focuses.")
        for child in children[node_id]:
            paths[child].update(path)
            pending[child] -= 1
            if not pending[child]:
                ready.append(child)
    if visited != len(tree):
        raise ValueError("Focus prerequisites form a loop.")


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
    world.default_focus_tree = deepcopy(default)
