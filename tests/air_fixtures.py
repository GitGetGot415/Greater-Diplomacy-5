"""Shared air fixtures: a controlled aircraft library, a small world, tiles, and wings."""

import asyncio
from copy import deepcopy
import json
import os
import tempfile
from unittest.mock import Mock, patch

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
import pygame

from data import queries
import data.constants as c
from data import runtime_rules
from data.multiplayer.tournament import files as tournament_files
from map_logic.system32.time_handler import TimeHandler
from tests.stub_map_screen import map_double, synchronous_progress
from data.session_state import LOCAL_PLAY


def controlled_air_library():
    """Supply artificial families with explicit stats for mechanics tests."""
    roles = {"Biplane Fighter": "fighter", "Monoplane Fighter": "fighter", "Jet Fighter": "fighter",
             "Biplane Bomber": "bomber", "Monoplane Bomber": "bomber", "Jet Bomber": "bomber",
             "Zeppelin": "bomber", "V1 Flying Bomb": "missile", "V2 Rocket": "missile"}
    names = [f"{base} {c.ROMAN_NUMERALS[level]}"
             for base in roles if base not in ("Zeppelin", "V1 Flying Bomb", "V2 Rocket")
             for level in (1, 2)]
    names.extend(("Zeppelin I", "V1 Flying Bomb I", "V2 Rocket I", "Infantry", "Infantry Type 1910",
                  "WW1 Tank I", "WW1 Railroad Gun I", "Artillery VII", "Battleship I", "Submarine I", "Convoy", "Truck"))
    library = {}
    for name in names:
        base = queries.get_base_unit_name(name)
        stats = {"attack": 80, "defense": 0, "health": 1000, "speed": 1,
                 "cost_materials": 1000, "cost_manpower": 100, "cost_fuel": 0,
                 "production_time": 2, "naval_unit": name in ("Battleship I", "Submarine I", "Convoy")}
        role = roles.get(base)
        if role:
            consumable = base in ("V1 Flying Bomb", "V2 Rocket")
            stats.update(air_role=role, air_range_px=240, air_consumable=consumable,
                         air_attack_multiplier=2 if role == "fighter" else 1,
                         air_interception_immune=base == "V2 Rocket",
                         air_damages_forts=role != "fighter",
                         speed=2 if consumable else 0)
        if base in ("WW1 Railroad Gun", "Artillery"):
            stats.update(bombard_attack=80, bombard_range=1)
        library[name] = stats
    return library


def install_air_fixture(case):
    """Patch tunable fields and restore them after each test."""
    library = controlled_air_library()
    tree = {}
    for name in library:
        family = queries.get_base_unit_name(name, library)
        levels = sum(queries.get_base_unit_name(other, library) == family for other in library)
        tree[queries.get_unit_tech_key(family)] = {
            "display_name": family, "max_lvl": levels,
            "years": list(range(1910, 1910 + levels)), "cost": 100, "req": {}}
    tree["infantry_type"]["years"] = [1910]
    tree["infantry_type"]["max_lvl"] = 1
    for name, stats in library.items():
        tree[queries.get_unit_tech_key(queries.get_base_unit_name(name))]["category"] = (
            "AIR" if stats.get("air_role") else "INFANTRY")
    # Loading refreshes these libraries from disk in place. Use fixture files
    # so save/load tests retain the same controlled data after that refresh.
    directory = case.enterContext(tempfile.TemporaryDirectory())
    for field, filename, data in (("UNIT_DATA_PATH", "units.json", library),
                                  ("RESEARCH_TEMPLATE_PATH", "research.json", tree)):
        path = os.path.join(directory, filename)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        case.enterContext(patch.object(c, field, path))
        key = "unit_library" if field == "UNIT_DATA_PATH" else "tech_tree"
        case.enterContext(patch.dict(queries._JSON_CACHE[key], {"path": path, "data": data}))
    case.enterContext(patch.object(queries, "get_unit_library", return_value=library))
    case.enterContext(patch.object(queries, "get_tech_tree", return_value=tree))


def world():
    countries = {name: {"name": name, "is_playable": True,
        "at_war_with": [other for other in ("A", "B", "C") if other != name],
        "research": {}, "materials": 100000, "fuel": 100000, "manpower": 100000}
        for name in ("A", "B", "C")}
    time_manager = TimeHandler(start_year=1939)
    time_manager.day = 1
    time_manager.total_turns = 4
    return map_double(map_data={}, id_to_province={}, nation_data=countries,
        id_map=pygame.Surface((2400, 32)), scenario_settings={}, tactical_mode=False,
        player_unit=None, player_country="A", loop_map=False, active_players=["A"],
        current_player_index=0, script_variables={}, default_research={},
        time_manager=time_manager,
        multiplayer_session_key="air-test-session", submitted_moves=set())


def patrol_world(*, patrol_type="Biplane Fighter I", priority="STRONGEST", legacy_truck=False):
    """Build independent patrol and transport state for UI and persistence tests."""
    game = world()
    base = tile(game, 1, 8)
    tile(game, 2, 30, owner="B")
    fighter = wing(base, patrol_type, order={"type": "AIR_PATROL", "priority": priority})
    rocket = wing(base, "V2 Rocket I")
    queries.load_transport(rocket, "Convoy")
    if legacy_truck:
        rocket.update(type="Truck (V2 Rocket)", max_health=c.TRUCK_MAX_HP,
                      health=c.TRUCK_MAX_HP * 0.4, naval_unit=False)
    game.world.raw_json_data = {p["json_key"]: dict(p) for p in game.world.map_data.values()}
    game.terrain_map = game.id_map.copy()
    game.political_map = game.id_map.copy()
    game.cores_map = game.id_map.copy()
    game.session.mode = LOCAL_PLAY
    game.world.history = {}
    return game, fighter, rocket


def runtime_map(*, force_editor=False):
    """Construct a real map with fresh fixture data and surfaces, without save files."""
    # Pure air-rule tests do not need to import the map screen.
    from screens.game.map import Map

    game, _fighter, _rocket = patrol_world()

    def load_fixture(target, load_path, scenario_settings=None):
        yield "Loading Fixture..."
        for name in ("map_data", "id_to_province", "nation_data", "raw_json_data", "history",
                     "scenario_settings", "script_variables", "default_research", "loop_map"):
            setattr(target.world, name, getattr(game.world, name))
        for name in ("active_players", "current_player_index"):
            setattr(target.session, name, getattr(game.session, name))
        for name in ("id_map", "terrain_map", "political_map", "cores_map"):
            setattr(target, name, getattr(game, name))
        target.world.time_manager = TimeHandler(start_year=1939)
        target.world.time_manager.total_turns = 4
        target.session.player_country = "Editor" if force_editor else "A"
        target.country_colors = {"A": (80, 100, 120), "B": (140, 160, 180), "C": (200, 220, 240)}
        for name, color in target.country_colors.items():
            target.world.nation_data[name]["color"] = color
        runtime_rules.rebuild(target)
        queries.build_air_geometry(target)

    with patch("screens.game.map.load_map.load_map_asset_steps", side_effect=load_fixture):
        return Map(load_path="air-fixture", force_editor=force_editor, skip_initial_income=True)


def tile(game, pid, x, owner="A", water=False, width=4, center=None):
    color = (pid, 1, 1)
    province = {"id": pid, "center": center or (x + width / 2, 5), "map_color": color,
        "json_key": str(color), "terrain": c.WATER_TERRAINS[0] if water else "Plains",
        "owner": "Ocean" if water else owner, "units": [], "neighbors": [],
        "buildings": [], "cores": [], "resources": {}, "unit_queue": [], "building_queue": []}
    game.world.map_data[color] = province
    game.world.id_to_province[pid] = province
    pygame.draw.rect(game.id_map, color, pygame.Rect(x, 4, width, 2))
    return province


def wing(base, name="Monoplane Bomber I", owner="A", order=None):
    unit = queries.create_unit_dict(name, owner, queries.get_unit_library())
    if order:
        unit["order"] = dict(order, base_id=base["id"])
    base["units"].append(unit)
    return unit


def remove_version_stamp(save_path):
    """Make a save written by this game read as a save from before version stamps."""
    meta_path = os.path.join(save_path, "meta.json")
    with open(meta_path) as file:
        meta = json.load(file)
    meta.pop("version")
    with open(meta_path, "w") as file:
        json.dump(meta, file)


def make_runtime_save(directory, legacy_truck=False, patrol_type="Biplane Fighter I", priority="STRONGEST"):
    game, fighter, rocket = patrol_world(
        patrol_type=patrol_type, priority=priority, legacy_truck=legacy_truck)
    game.show_feedback = Mock()
    with patch.object(c, "SAVES_DIR", directory):
        from data.map import save_map
        asyncio.run(save_map.save_map_data(game, "air-roundtrip"))
    path = os.path.join(directory, "air-roundtrip")
    if legacy_truck:
        remove_version_stamp(path)
    return game, fighter, rocket, path


def install_transport_library(case):
    install_air_fixture(case)
    library = queries.get_unit_library()
    library["Monoplane Transport"] = {
        "health": 1000, "attack": 0, "defense": 0, "speed": 1,
        "cost_materials": 500, "cost_manpower": 30, "cost_fuel": 20,
        "production_time": 2, "naval_unit": False,
        "air_role": "transport", "air_range_px": 100, "air_transport_capacity": 1}
    library["Monoplane Transport I"] = deepcopy(library["Monoplane Transport"])
    library["Fixture Cargo"] = {
        "health": 2800, "attack": 50, "defense": 0, "speed": 2,
        "cost_materials": 100, "cost_manpower": 40, "cost_fuel": 10,
        "production_time": 1, "naval_unit": False}
    with open(c.UNIT_DATA_PATH, "w", encoding="utf-8") as handle:
        json.dump(library, handle)


class TransportFixture:
    """Set up transport state and use the owning test for patch cleanup."""

    def set_up_transport(self):
        install_transport_library(self)
        self.game = world()
        self.base = tile(self.game, 1, 8)
        self.destination = tile(self.game, 2, 80)
        self.base["neighbors"] = [2]
        self.destination["neighbors"] = [1]
        queries.build_air_geometry(self.game)
        self.plane = wing(self.base, "Monoplane Transport")
        self.cargo = wing(self.base, "Fixture Cargo")

    def load(self):
        queries.set_air_cargo(self.game, "A", self.plane, self.base, [self.cargo["unit_id"]])

    def factory(self, province, *, output=100000, name="Basic Factory"):
        library = dict(queries.get_building_library())
        library[name] = {"group": "industry", "prod_materials": output, "prod_manpower": output}
        self.enterContext(patch.object(queries, "get_building_library", return_value=library))
        province.update(buildings=[name], cores=["A", "B"])
        return province

    def plan_air(self, *, fog=False):
        from map_logic.ai import ai_air_orders

        queries.build_air_geometry(self.game)
        records = [(unit, province) for province in self.game.world.map_data.values()
                   for unit in province["units"] if unit["owner"] == "A"]
        with patch.dict(self.game.world.scenario_settings, {"use_default_other": False, "fog_of_war": fog}):
            ai_air_orders.assign_air_orders(self.game, "A", records)

    def screen(self):
        from screens.game.orders import Orders_Screen

        screen = Orders_Screen()
        screen.map_screen = self.game
        screen.target_province = self.base
        screen.refresh_ui = Mock()
        screen._mark_draft_changed = Mock()
        self.game.show_feedback = Mock()
        return screen

    def plan_drop(self):
        target = tile(self.game, 4, 30, owner="B")
        queries.build_air_geometry(self.game)
        self.load()
        self.plane["order"] = queries.air_move_order(self.game, self.plane, self.base, target)
        self.assertEqual(self.plane["order"]["type"], "AIR_DROP")
        return target

    def import_client(self, client, transform=None):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "transport.gd5move")
            tournament_files.export_move_file(client, path, "key")
            if transform:
                with open(path) as handle:
                    payload = json.load(handle)
                data = tournament_files.decrypt_dict(payload["data"], "key")
                transform(data)
                payload["data"] = tournament_files.encrypt_dict(data, "key")
                with open(path, "w") as handle:
                    json.dump(payload, handle)
            with patch.object(tournament_files, "run_with_progress", synchronous_progress):
                return tournament_files.load_move_files(self.game, [path], {"A": "key"})
