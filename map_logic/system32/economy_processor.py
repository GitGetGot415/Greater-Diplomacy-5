import random

from data.state_access import world_for, session_for
import data.constants as c
from data import queries

from data.io import country_io
from map_logic.territory import ownership
def process_economy(context, *, economies=None):
    """Calculates income, applies building yields, and deducts unit upkeep."""
    world_state = world_for(context)
    session_state = session_for(context)

    if economies is None:
        economies = queries.calculate_all_economies(world_state.map_data, world_state.nation_data, context=context)

    for name, stats in world_state.nation_data.items():
        if not queries.has_turn_economy(name, economies):
            continue

        econ = economies[name]

        # Safely .get() the resource so it initializes to 0 if missing
        stats["manpower"] = stats.get("manpower", 0) + econ["total_inc"]["manpower"] - econ["upkeep"]["manpower"]
        stats["materials"] = stats.get("materials", 0) + econ["total_inc"]["materials"] - econ["upkeep"]["materials"]
        stats["fuel"] = stats.get("fuel", 0) + econ["total_inc"]["fuel"] - econ["upkeep"]["fuel"]

        # Prevent negative resources
        for res in c.ECON_RESOURCE_KEYS:
            stats[res] = max(0, stats[res])

    return world_state.nation_data.get(session_state.player_country, {}).get("manpower", 0)

class _Rebellion:
    """New countries that rise where `owner` removed the cores of other countries."""

    def __init__(self, context, owner, foreign_cores, active_unit_counters):
        self.context = context
        self.owner = owner
        self.active_unit_counters = active_unit_counters
        self.unit_library = queries.get_unit_library(context)
        world_state = world_for(context)
        # The first foreign core gives the flag and the color.
        self.primary_core = primary_core = foreign_cores[0] if foreign_cores else None

        # Determine Militia Level natively
        current_year = world_state.time_manager.year
        tech_tree = queries.get_tech_tree(context)
        militia_years = tech_tree.get("militia", {}).get("years", [1910, 1915, 1920, 1925, 1930, 1935])

        self.militia_lvl = 1
        for i, y in enumerate(militia_years):
            if current_year >= y:
                self.militia_lvl = i + 1

        # Resolve flag and color from the primary core owner
        self.color = [200, 30, 30]
        self.flag_data = "DEFAULT"
        if primary_core:
            core_data = world_state.nation_data.get(primary_core, {})
            if not core_data:
                core_data = country_io.get_country_stats(primary_core)
            if core_data.get("color"):
                self.color = list(core_data["color"])
            if core_data.get("flag_data"):
                self.flag_data = core_data["flag_data"]

            # Bake the actual image into base64 so the rendering system doesn't
            # mistakenly try to load a local file named after the rebellion.
            surf = queries.decode_b64_to_surf(self.flag_data, c.FLAG_SIZE, country_name=primary_core)
            self.flag_data = queries.encode_surf_to_b64(surf)

    def spawn(self, target_prov, cores_for_naming, militia_count):
        context, owner = self.context, self.owner
        world_state = world_for(context)
        reb_id, reb_name = queries.generate_rebellion_name(cores_for_naming, world_state.nation_data)

        reb_data = queries.new_country_record(reb_name, self.color, {"militia": self.militia_lvl},
                                              flag_data=self.flag_data, is_rebellion=True,
                                              at_war_with=[owner])
        world_state.nation_data[reb_id] = reb_data

        if reb_id not in world_state.nation_data[owner].get("at_war_with", []):
            world_state.nation_data[owner].setdefault("at_war_with", []).append(reb_id)

        if hasattr(context, 'country_colors'):
            context.country_colors[reb_id] = tuple(self.color)

        militia_name = (queries.get_best_preferred_unit(reb_data["research"], self.unit_library, ["Militia"], context=context)
                        or queries.get_unit_for_family_year(self.unit_library, "Militia", c.DEFAULT_EQUIPMENT_YEAR, context=context))

        # Transfer ownership
        ownership.conquer_province(context, target_prov, reb_id)
        target_prov["_turn_start_owner"] = reb_id

        # Spawn militia
        for _ in range(militia_count):
            if militia_name is None:
                break
            u_dict = queries.create_unit_dict(militia_name, reb_id, self.unit_library, world_state.nation_data)
            u_dict["custom_name"] = queries.generate_unit_custom_name(u_dict, self.active_unit_counters, context=context)
            target_prov.setdefault("units", []).append(u_dict)

        # Give the rebellion cores globally on all territories that share its founding cores
        for map_prov in world_state.map_data.values():
            if any(core in map_prov.get("cores", []) for core in cores_for_naming):
                if reb_id not in map_prov.get("cores", []):
                    map_prov.setdefault("cores", []).append(reb_id)

        # Fallback for the target province itself just in case
        if reb_id not in target_prov.get("cores", []):
            target_prov.setdefault("cores", []).append(reb_id)
    


def _remove_foreign_cores(context, province, owner, active_unit_counters):
    """Leave the owner's core alone on a province. Its people, and sometimes their neighbors, rebel."""
    world_state = world_for(context)
    # Save foreign cores before removal for naming/flag/spread
    foreign_cores = [core for core in province.get("cores", []) if core != owner]

    # Apply relation penalty to the countries whose cores were removed
    for fc in foreign_cores:
        if fc in world_state.nation_data:
            existing_mods = world_state.nation_data[fc].get("temp_modifiers", {}).get(owner, {})
            current_penalty = existing_mods.get("removed_cores", 0)
            new_penalty = max(c.REL_MOD_MAX_REMOVE_CORE_PENALTY, current_penalty + c.REL_MOD_REMOVE_CORE)
            queries.add_temporary_modifier(fc, owner, "removed_cores", new_penalty, world_state.nation_data)

    # Remove all foreign cores, solidify player core
    province["cores"] = [owner]

    rebellion = _Rebellion(context, owner, foreign_cores, active_unit_counters)
    rebellion.spawn(province, foreign_cores, random.randint(c.REBELLION_MIN_MILITIA, c.REBELLION_MAX_MILITIA))

    # Nearby tiles with the same core can also rebel.
    if rebellion.primary_core:
        spread_candidates = queries.find_nearby_matching_core_tiles(
            province["id"], rebellion.primary_core, owner, world_state.id_to_province,
            c.REBELLION_MAX_SPREAD_DISTANCE)
        for neighbor, militia_count in zip(spread_candidates, (c.REBELLION_SECONDARY_MILITIA, c.REBELLION_TERTIARY_MILITIA)):
            cores = [core for core in neighbor.get("cores", []) if core != owner]
            if cores:
                rebellion.spawn(neighbor, cores, militia_count)


def _finish_building(context, province, item, owner, active_unit_counters):
    """Apply a completed entry of a building queue."""
    def report(text):
        if owner == session_for(context).player_country:
            context.show_feedback(text)

    if item.get("order_type") == "CORE":
        ownership.add_core(context, province, owner, refresh_visuals=False, primary=False)
        report(f"Province {province.get('id')} cored.")
    elif item.get("order_type") == "REMOVE_CORE":
        _remove_foreign_cores(context, province, owner, active_unit_counters)
        report(f"Cores removed. Rebellion in province {province.get('id')}.")
    elif item.get("item_name"):
        province["buildings"] = queries.buildings_after_adding(
            province.get("buildings", []), item["item_name"], queries.get_building_library(context))
        report(f"Constructed {item['item_name']}.")


def _finish_unit(context, province, item, owner, active_unit_counters):
    """Deploy a completed entry of a unit queue."""
    unit = queries.create_trained_unit(item, owner, queries.get_unit_library(context), world_for(context).nation_data)
    unit["custom_name"] = queries.generate_unit_custom_name(unit, active_unit_counters, context=context)
    province["units"].append(unit)
    if owner == session_for(context).player_country:
        context.show_feedback(f"Deployed {item['unit_type']}.")


def process_queues(context):
    """Processes only the first item of each province's unit and building queues."""
    world_state = world_for(context)
    ai_disabled = queries.get_scenario_flag("ai_disabled", world_state.scenario_settings)
    active_unit_counters = queries.build_active_unit_counters(world_state.map_data, context=context)

    for province in world_state.map_data.values():
        owner = province.get("owner", "None")
        # Freeze AI queues if AI is disabled
        if ai_disabled and owner not in session_for(context).active_players:
            continue
        if queries.is_province_in_active_combat(province, world_state.nation_data):
            continue

        for queue_name, finish in (("building_queue", _finish_building), ("unit_queue", _finish_unit)):
            queue = province.get(queue_name, [])
            if not queue:
                continue
            item = queue[0]
            item["turns_remaining"] -= 1
            if item["turns_remaining"] <= 0:
                finish(context, province, item, owner, active_unit_counters)
                # A rebellion can replace the province's queues, so remove the entry from both lists.
                for entries in (queue, province.get(queue_name, [])):
                    if item in entries:
                        entries.remove(item)


def initialize_income(context, *, skip=False):
    """Apply the existing fresh-world income once during construction."""
    if world_for(context).time_manager.total_turns == 0 and not session_for(context).is_editor and not skip:
        process_economy(context)
