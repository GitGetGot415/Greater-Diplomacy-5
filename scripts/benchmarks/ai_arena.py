"""Screen a change to the rule-based AI on a small generated map.

Usage:
    python scripts/benchmarks/ai_arena.py --change no_recruits
    python scripts/benchmarks/ai_arena.py --change path/to/my_change.py --games 40
    python scripts/benchmarks/ai_arena.py --change no_recruits --log decisions.txt

The map has one separate battlefield for each row of BATTLEFIELDS. Two countries
with mirrored land fight on each one. One uses the change and the other uses the
present rules. Each game is played twice, and the two countries swap rules the
second time. The result of a battlefield is the average difference that the
change made to a country in the same position. A new game gets new terrain,
armies, and stockpiles, because replays of one start are almost the same with
any random seed.

A change is a name in CHANGES, or a Python file with a patches() function. Both
return rows of (module, attribute name, new value). A row replaces a function or
a tuning number while a country with the change plans its orders, its economy, its
research choices, or its policies. To judge a rule that is already in the game,
write a change that turns the rule off, and read the result in reverse.

Limits:
* The map has no sea and no diplomacy. It cannot judge convoys, landings, navies,
  alliances, or wars on many fronts.
* A change cannot reach the work that all countries share, such as the turn's
  AIWorld snapshot. Nor can it replace the functions in _planning_functions.
* Small effects are hard to see. The noise change shows the error to expect. Four
  times as many games halve it.
* The arena can reject a change. Confirm a good result on real scenarios.

This is a developer tool. Builds do not include scripts/.
"""

import argparse
import asyncio
import contextlib
import importlib.util
import json
import math
import multiprocessing
import os
import random
import statistics
import sys
import tempfile
import time
import uuid
from collections import Counter, namedtuple

# Game imports stay inside functions. Each worker process sets up SDL and the import path first.

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_GAMES = 20
DEFAULT_TURNS = 12
#: A difference smaller than this many standard errors is not a clear effect.
CLEAR_EFFECT_ERRORS = 2
#: Games take turns with these starting years.
YEARS = (1914, 1939)

# --- Battlefield layout ---
ROWS = 5
COLUMNS = 4  # For each country.
# About the distance between province centers on the shipped Europe maps, because air ranges use pixels.
TILE_SIZE = 20
BATTLEFIELDS_PER_ROW = 4
BATTLEFIELD_GAP = 120

#: terrain: picked at random for each pair of mirrored tiles.
#: army: the average number of units of each kind.
#: second_army: the share of that army that the second country gets.
#: factories: how many tiles have industry. stockpile: a multiplier on STOCKPILE.
Battlefield = namedtuple("Battlefield", "name terrain army second_army factories stockpile")
BATTLEFIELDS = (
    Battlefield("Plains", ("plains",), {"infantry": 14}, 1.0, 5, 1.0),
    Battlefield("Forest", ("forest", "plains"), {"infantry": 14}, 1.0, 5, 1.0),
    Battlefield("Hills", ("hills", "plains"), {"infantry": 12, "artillery": 3}, 1.0, 5, 1.0),
    Battlefield("Mountains", ("mountain", "hills"), {"infantry": 12}, 1.0, 4, 1.0),
    Battlefield("Tanks", ("plains", "desert"), {"infantry": 9, "tank": 5}, 1.0, 6, 1.5),
    Battlefield("Artillery", ("plains", "forest"), {"infantry": 10, "artillery": 6}, 1.0, 5, 1.0),
    Battlefield("Aircraft", ("plains", "hills"), {"infantry": 11, "fighter": 3, "bomber": 3}, 1.0, 6, 1.5),
    Battlefield("Mixed", ("plains", "forest", "hills", "mountain"),
                {"infantry": 9, "tank": 2, "artillery": 2, "fighter": 1, "bomber": 1}, 1.0, 5, 1.0),
    Battlefield("Uneven", ("plains", "forest"), {"infantry": 15}, 0.6, 5, 1.0),
    Battlefield("Uneven tanks", ("plains", "hills"), {"infantry": 10, "tank": 4}, 0.6, 5, 1.0),
    Battlefield("Poor", ("plains", "forest"), {"infantry": 14}, 1.0, 2, 0.3),
    Battlefield("Rich", ("plains", "forest"), {"infantry": 6}, 1.0, 9, 3.0),
)
#: How much each random size can differ from its row in BATTLEFIELDS.
ARMY_SPREAD = 0.25
STOCKPILE = {"manpower": 5000, "materials": 7000, "fuel": 500}
INDUSTRY = ("Factory Lvl 1", "Recruitment Building Lvl 1")


# ============================================================================ #
#                                  CHANGES                                     #
# ============================================================================ #

def _no_change():
    """Check: both countries use the present rules, so every difference must be zero."""
    return []


def _noise():
    """Check: shuffle the country's tiles once more. Their order is random already, so no clear effect may appear."""
    from map_logic.ai import ai_construction
    original = ai_construction._compute_economy_ratios

    def with_new_tile_order(context, ai_country, data, my_provs, *args):
        # Its own generator keeps the game's random numbers the same for the other countries.
        random.Random(f"{context.world.time_manager.total_turns} {ai_country}").shuffle(my_provs)
        return original(context, ai_country, data, my_provs, *args)
    return [(ai_construction, "_compute_economy_ratios", with_new_tile_order)]


def _no_recruits():
    """Check: buy no units. This must be clearly bad."""
    from map_logic.ai import ai_unit_eval
    return [(ai_unit_eval, "purchasable", lambda values: {})]


def _no_new_artillery():
    """Check: buy no land unit that can bombard. Real scenarios gave a smaller army (-1.2% in 12 turns)."""
    from data import queries
    from map_logic.ai import ai_unit_eval
    original = ai_unit_eval.purchasable
    return [(ai_unit_eval, "purchasable", lambda values: {
        name: value for name, value in original(values).items() if value.naval or not queries.can_bombard(name)})]


def _no_early_retreat():
    """Check: never leave hopeless front tiles before the fight. Real scenarios gave no clear effect."""
    from map_logic.ai import ai_front_guard
    return [(ai_front_guard, "fall_back", lambda *args: None)]


CHANGES = {
    "none": _no_change,
    "noise": _noise,
    "no_recruits": _no_recruits,
    "no_new_artillery": _no_new_artillery,
    "no_early_retreat": _no_early_retreat,
}


def load_patches(change):
    """The rows of a named change or of a Python file's patches() function."""
    if change in CHANGES:
        return CHANGES[change]()
    spec = importlib.util.spec_from_file_location("arena_change", change)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.patches()


def _planning_functions():
    """Where one country makes its own choices: (module, function name, position of the country's ID)."""
    from map_logic.ai import ai_construction, ai_movement, ai_politics, ai_research
    return ((ai_movement, "plan_country_orders", 1),
            (ai_construction, "plan_country_economy", 1),
            (ai_research, "_rank_for_country", 1),
            (ai_politics, "decide", 1))


@contextlib.contextmanager
def replaced(patches):
    """Use the new values, and put the original values back after."""
    originals = [(module, name, getattr(module, name)) for module, name, _value in patches]
    try:
        for module, name, value in patches:
            setattr(module, name, value)
        yield
    finally:
        for module, name, value in reversed(originals):
            setattr(module, name, value)


@contextlib.contextmanager
def rules_by_country(patches, changed):
    """While this is active, only the `changed` countries plan with `patches`."""
    functions = _planning_functions()
    for module, name, _value in patches:
        if any((module, name) == (owner, function) for owner, function, _position in functions):
            raise ValueError(f"{name} selects each country's rules, so a change cannot replace it. Replace a function that it calls.")

    def by_country(original, position):
        def plan(*args, **options):
            if args[position] not in changed:
                return original(*args, **options)
            with replaced(patches):
                return original(*args, **options)
        return plan

    with replaced([(module, name, by_country(getattr(module, name), position)) for module, name, position in functions]):
        yield


# ============================================================================ #
#                                    MAP                                       #
# ============================================================================ #

def country_ids(index):
    """The two countries of one battlefield. The second one is on the right."""
    return f"Arena {index + 1} A", f"Arena {index + 1} B"


def _tile_rectangles(index):
    """{(side, column, row): (x, y, width)} for one battlefield. Column 0 is the front.

    Every second row moves half a tile away from the center line, and its front
    tiles fill the gap. Inner tiles then have six neighbors, as on most maps, and
    the two sides are exact mirror images.
    """
    grid_row, grid_column = divmod(index, BATTLEFIELDS_PER_ROW)
    half_width = COLUMNS * TILE_SIZE + TILE_SIZE // 2
    center = BATTLEFIELD_GAP + half_width + grid_column * (2 * half_width + BATTLEFIELD_GAP)
    top = BATTLEFIELD_GAP + grid_row * (ROWS * TILE_SIZE + BATTLEFIELD_GAP)
    rectangles = {}
    for row in range(ROWS):
        shift = TILE_SIZE // 2 if row % 2 else 0
        for column in range(COLUMNS):
            start = column * TILE_SIZE + shift if column else 0
            end = (column + 1) * TILE_SIZE + shift
            rectangles[0, column, row] = (center - end, top + row * TILE_SIZE, end - start)
            rectangles[1, column, row] = (center + start, top + row * TILE_SIZE, end - start)
    return rectangles


def _are_neighbors(first, second):
    (x1, y1, width1), (x2, y2, width2) = first, second
    if y1 == y2:
        return x1 + width1 == x2 or x2 + width2 == x1
    return abs(y1 - y2) == TILE_SIZE and x1 < x2 + width2 and x2 < x1 + width1


def _spread(rng, amount):
    return amount * rng.uniform(1 - ARMY_SPREAD, 1 + ARMY_SPREAD)


def build_provinces(seed):
    """Every battlefield's provinces. Returns ({json key: province}, {(battlefield, side, column, row): province ID}, rectangles)."""
    provinces, ids, rectangles = {}, {}, {}
    for index, battlefield in enumerate(BATTLEFIELDS):
        rng = random.Random(f"{seed} land {index}")
        tiles = _tile_rectangles(index)
        for place in tiles:
            ids[(index, *place)] = len(ids) + 1
        columns_and_rows = [(column, row) for column in range(COLUMNS) for row in range(ROWS)]
        terrain = {place: rng.choice(battlefield.terrain) for place in columns_and_rows}
        industry = set(rng.sample(columns_and_rows, battlefield.factories))
        for place, rectangle in tiles.items():
            side, column, row = place
            tile_id = ids[(index, *place)]
            owner = country_ids(index)[side]
            color = (tile_id % 256, tile_id // 256, 0)
            rectangles[color] = rectangle
            provinces[str(color)] = {
                "id": tile_id, "terrain": terrain[column, row], "is_coastal": False,
                "center": [rectangle[0] + rectangle[2] // 2, rectangle[1] + TILE_SIZE // 2],
                "neighbors": [ids[(index, *other)] for other in tiles if other != place and _are_neighbors(rectangle, tiles[other])],
                "owner": owner, "cores": [owner], "units": [], "orders": [], "resources": {},
                "buildings": list(INDUSTRY) if (column, row) in industry else [],
                "unit_queue": [], "building_queue": []}
    return provinces, ids, rectangles


def _army_choices(context, year, rng):
    """One unit type of each kind for the year, chosen by what the unit can do."""
    from data import queries
    library = queries.get_unit_library(context)
    names = sorted(name for name in queries.get_latest_units_for_year(library, year, context=context)
                   if not queries.is_naval_unit(name, context=context))
    infantry = [name for name in names if queries.ai_force_category(name, context=context) == "INFANTRY" and not library[name].get("cost_fuel")]
    kinds = {
        "infantry": [max(infantry, key=lambda name: library[name]["attack"])],
        "tank": [name for name in names if queries.ai_force_category(name, context=context) == "TANKS"],
        "artillery": [name for name in names if queries.can_bombard(name, context=context) and not library[name].get("cost_fuel")],
        "fighter": [name for name in names if library[name].get("air_role") == "fighter"],
        "bomber": [name for name in names if library[name].get("air_role") == "bomber"],
    }
    # Years before aircraft or tanks give that share of the army to infantry.
    return {kind: rng.choice(choices or kinds["infantry"]) for kind, choices in kinds.items()}


def _place_armies(context, seed, year, ids):
    from data import queries
    library, nation_data = queries.get_unit_library(context), context.world.nation_data
    for index, battlefield in enumerate(BATTLEFIELDS):
        rng = random.Random(f"{seed} army {index}")
        choices = _army_choices(context, year, rng)
        for kind, average in battlefield.army.items():
            for number in range(max(1, round(_spread(rng, average)))):
                # Aircraft start behind the front, and ground units mostly on it.
                column = COLUMNS - 1 if kind in ("fighter", "bomber") else rng.choices(range(COLUMNS), range(COLUMNS, 0, -1))[0]
                row, chance = rng.randrange(ROWS), rng.random()
                for side, country in enumerate(country_ids(index)):
                    if side and chance >= battlefield.second_army:
                        continue
                    province = context.world.id_to_province[ids[index, side, column, row]]
                    unit = queries.create_unit_dict(choices[kind], country, library, nation_data)
                    province["units"].append(unit)
    queries.refresh_unit_stats(context.world.map_data, nation_data, library)


def _scenario_settings():
    """The released settings, never the developer's own. Battle Royale turns off AI diplomacy."""
    from data.io import starting_defaults
    settings = starting_defaults.get_starting_default("scenario_settings.json")
    settings.update(battle_royale=True, use_scripted_events=False, use_focus_trees=False, force_time_appropriate_research=True)
    return settings


def build_game(seed):
    """A new game on the arena map, loaded as a scenario by the game's own loader."""
    import pygame
    from data import queries
    from data.map.load_map import load_backend_state

    year = YEARS[seed % len(YEARS)]
    provinces, ids, rectangles = build_provinces(seed)
    # A deleted country has no record. Hundreds of unused records would slow every turn.
    nation_data = {"GLOBAL_EVENTS": {"deleted_countries": list(queries.get_country_data())}}
    for index, battlefield in enumerate(BATTLEFIELDS):
        rng = random.Random(f"{seed} stockpile {index}")
        stockpile = {resource: round(_spread(rng, amount) * battlefield.stockpile) for resource, amount in STOCKPILE.items()}
        for side, country in enumerate(country_ids(index)):
            nation_data[country] = queries.new_country_record(country, (40 + 15 * index, 200 * side, 120), {}, **stockpile)
    meta = {"nation_data": nation_data, "date": {"day": 1, "month": 0, "year": year, "total_turns": 0}, "loop_map": False,
            "player_country": "None", "active_players": [], "current_player_index": 0, "factions": {}}
    width = max(x + tile_width for x, _y, tile_width in rectangles.values()) + BATTLEFIELD_GAP
    height = max(y for _x, y, _width in rectangles.values()) + TILE_SIZE + BATTLEFIELD_GAP
    id_map = pygame.Surface((width, height), depth=24)
    for color, (x, y, tile_width) in rectangles.items():
        id_map.fill(color, (x, y, tile_width, TILE_SIZE))

    with tempfile.TemporaryDirectory() as directory:
        pygame.image.save(id_map, os.path.join(directory, "id_map.png"))
        for name, content in (("map_data.json", provinces), ("meta.json", meta)):
            with open(os.path.join(directory, name), "w", encoding="utf-8") as handle:
                json.dump(content, handle)
        context = load_backend_state(directory, is_scenario=True, scenario_settings=_scenario_settings())
    context.session.selection_mode = False
    context.session.player_country = "Spectator"
    # Battle Royale starts a war between all countries. Here each country fights only its neighbor.
    for index in range(len(BATTLEFIELDS)):
        first, second = country_ids(index)
        context.world.nation_data[first]["at_war_with"] = [second]
        context.world.nation_data[second]["at_war_with"] = [first]
    _place_armies(context, seed, year, ids)
    return context


# ============================================================================ #
#                                   GAMES                                      #
# ============================================================================ #

def _measure(context):
    """{country: (owned provinces, army strength)}"""
    from data import queries
    land, army = Counter(), Counter()
    for province in context.world.map_data.values():
        land[province["owner"]] += 1
        for unit in queries.units_with_air_cargo(province["units"]):
            army[unit["owner"]] += queries.calculate_unit_strength(unit)
    return {country: (land[country], army[country]) for index in range(len(BATTLEFIELDS)) for country in country_ids(index)}


def _describe_turn(context, turn, changed, queued):
    """One line for each country: what it bought and where its units go. `queued` holds the orders already seen."""
    from data import queries
    from map_logic.actions import production_actions
    bought, moves = {}, {}
    for province in context.world.map_data.values():
        for order in province["unit_queue"]:
            if id(order) not in queued:
                queued[id(order)] = order
                name = order["unit_type"] + (" (rushed)" if production_actions.is_rushed(order) else "")
                bought.setdefault(province["owner"], Counter())[name] += 1
        for unit in queries.units_with_air_cargo(province["units"]):
            order = unit.get("order") or {}
            path = order.get("path")
            kind = order.get("type", "MOVE")
            if kind == "MOVE":
                target = context.world.id_to_province[path[0]] if path else None
                kind = "HOLD" if target is None else "MOVE" if target["owner"] == unit["owner"] else "ATTACK"
            moves.setdefault(unit["owner"], Counter())[kind] += 1
    lines = []
    for country, (land, army) in _measure(context).items():
        battlefield = BATTLEFIELDS[int(country.split()[1]) - 1].name
        text = [", ".join(f"{count} {name}" for name, count in sorted(counts.get(country, {}).items())) or "none" for counts in (bought, moves)]
        lines.append(f"turn {turn:2} | {country} ({battlefield}) | {'CHANGE ' if country in changed else 'present'} | "
                     f"land {land:2} army {army:7.0f} | buys: {text[0]} | orders: {text[1]}")
    return lines


def changed_countries(swap):
    """Half of the countries: one of each battlefield. The other half has the change in the swapped game."""
    return {country_ids(index)[(index + swap) % 2] for index in range(len(BATTLEFIELDS))}


def play_game(seed, swap, turns, patches, log=False):
    """Play one game. Returns (final measures, log lines)."""
    from data import queries
    from map_logic.system32 import turn_processor
    queries.get_settings()["ai_mode"] = "OFF"
    # Both games of a swapped pair get the same random numbers, so chance cancels out where play is the same.
    id_source = random.Random(f"{seed} ids")
    original_uuid4 = uuid.uuid4
    uuid.uuid4 = lambda: uuid.UUID(int=id_source.getrandbits(128), version=4)
    try:
        random.seed(seed)
        context = build_game(seed)
        # Snapshots for the history screen are not used here.
        context.world.ironman_mode = True
        changed = changed_countries(swap)
        lines, queued = [], {}
        random.seed(seed)
        with rules_by_country(patches, changed):
            for turn in range(1, turns + 1):
                context.session.ai_is_thinking = True
                asyncio.run(turn_processor.prepare_turn(context))
                context.session.ai_is_thinking = False
                if log:
                    lines += _describe_turn(context, turn, changed, queued)
                context.session.viewing_ai_moves = True
                asyncio.run(turn_processor.resolve_turn_logic(context))
                context.session.viewing_ai_moves = False
        return _measure(context), lines
    finally:
        uuid.uuid4 = original_uuid4


def _start_worker():
    """Prepare a new process: the game folder, no window, and no printed turn reports."""
    os.chdir(ROOT)
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    sys.stdout = open(os.devnull, "w", encoding="utf-8")


def _play_task(task):
    seed, swap, turns, change, log = task
    return (seed, swap), play_game(seed, swap, turns, load_patches(change), log)


# ============================================================================ #
#                                  RESULTS                                     #
# ============================================================================ #

def effects(results):
    """{battlefield index: [(land change, army change in percent)]}, one row for each pair of games.

    Each row compares both countries with the change and without it, each in its own position.
    """
    rows = {index: [] for index in range(len(BATTLEFIELDS))}
    for seed in sorted({seed for seed, _swap in results}):
        for index in rows:
            with_change, without = [0, 0], [0, 0]
            for swap in (0, 1):
                changed = changed_countries(swap)
                for country in country_ids(index):
                    total = with_change if country in changed else without
                    for measure, value in enumerate(results[seed, swap][country]):
                        total[measure] += value
            average_army = (with_change[1] + without[1]) / 2
            rows[index].append(((with_change[0] - without[0]) / 2,
                                100 * (with_change[1] - without[1]) / average_army if average_army else 0.0))
    return rows


def _mean_and_error(values):
    return statistics.fmean(values), statistics.stdev(values) / math.sqrt(len(values)) if len(values) > 1 else math.inf


def _verdict(mean, error):
    if not mean or abs(mean) < CLEAR_EFFECT_ERRORS * error:
        return "no clear effect"
    return "BETTER" if mean > 0 else "WORSE"


def report(rows):
    samples = [row for battlefield in rows.values() for row in battlefield]
    print(f"\n{len(samples)} samples. Change minus present rules, for one country:")
    for label, unit, measure in (("Land", "tiles", 0), ("Army", "%", 1)):
        mean, error = _mean_and_error([row[measure] for row in samples])
        print(f"  {label}: {mean:+.2f} ± {error:.2f} {unit}  {_verdict(mean, error)}")
    print("\nBy battlefield (few samples each, so use these only to find where to look):")
    for index, battlefield in rows.items():
        (land, land_error), (army, army_error) = (_mean_and_error([row[measure] for row in battlefield]) for measure in (0, 1))
        print(f"  {BATTLEFIELDS[index].name:13} land {land:+6.2f} ± {land_error:4.2f}   army {army:+6.1f}% ± {army_error:4.1f}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--change", required=True, help=f"One of {', '.join(CHANGES)}, or a Python file with a patches() function.")
    parser.add_argument("--games", type=int, default=DEFAULT_GAMES, help="Different starts. Each one is played twice.")
    parser.add_argument("--turns", type=int, default=DEFAULT_TURNS)
    parser.add_argument("--first-seed", type=int, default=0, help="Use a new range to confirm a result on fresh starts.")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2), help="Games to play at the same time.")
    parser.add_argument("--log", help="Write the decisions of the first start to this text file.")
    args = parser.parse_args()
    # Windows pipes otherwise use an encoding that damages the ± sign.
    sys.stdout.reconfigure(encoding="utf-8")
    change = args.change if args.change in CHANGES else os.path.abspath(args.change)
    if change not in CHANGES and not os.path.isfile(change):
        parser.error(f"{args.change} is not a change name or a Python file.")

    # Workers read these when they start.
    os.environ.update(PYTHONHASHSEED="0", SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy",
                      PYGAME_HIDE_SUPPORT_PROMPT="1", OPENBLAS_NUM_THREADS="1")
    seeds = range(args.first_seed, args.first_seed + args.games)
    tasks = [(seed, swap, args.turns, change, bool(args.log) and seed == args.first_seed) for seed in seeds for swap in (0, 1)]
    started = time.perf_counter()
    with multiprocessing.get_context("spawn").Pool(min(args.jobs, len(tasks)), _start_worker) as pool:
        finished = dict(pool.imap_unordered(_play_task, tasks))
    print(f"{args.change}: {len(tasks)} games of {args.turns} turns in {time.perf_counter() - started:.0f}s")
    report(effects({key: measures for key, (measures, _lines) in finished.items()}))
    if args.log:
        with open(args.log, "w", encoding="utf-8") as handle:
            for swap in (0, 1):
                handle.write(f"=== Start {args.first_seed}, game {swap + 1} of 2 ===\n" + "\n".join(finished[args.first_seed, swap][1]) + "\n\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
