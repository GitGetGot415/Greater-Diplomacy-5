"""Runs the JavaScript code of mods.

A JavaScript mod changes the rules of the game, and the results of the functions in FUNCTIONS, in code/main.js:

    constants.RATIFICATION_TURNS = 2;
    after("get_building_cost", (result, building, country) => {
        result.materials *= 0.8;
        return result;
    });

`constants` is a copy of the rules in data/mod_changes.py. A function gets copies of its values. The code gets nothing
else: no files, no network, no other programs, and no part of the running game. The game checks everything that comes back.

The game keeps the results of the functions, so equal values must give equal results.

Each run has its own QuickJS engine with a limit on time and memory.

Keep this module free of game imports, as modding is.
"""

import json
import math
import re
import threading
from typing import Callable, NamedTuple

import modding

TIME_LIMIT_SECONDS = 1
MEMORY_LIMIT_BYTES = 16 * 1024 * 1024
#: Below the stack of the game's own thread on every system.
STACK_LIMIT_BYTES = 256 * 1024
_MAX_MESSAGE_LENGTH = 300
_MAX_KEPT_RESULTS = 100_000

#: Players in one multiplayer game must get equal results from equal code, so the code has no clock and no random numbers.
_REMOVE_DIFFERENCES = "delete globalThis.Date; delete globalThis.performance; delete Math.random;"

#: Makes `after`, and returns the function that Python calls. The names that start with gd5 are left out of the place of a mistake.
_SETUP = """(function gd5Setup() {
  const { parse, stringify } = JSON, changes = {};
  globalThis.after = function gd5After(name, change) {
    if (!gd5Names.includes(name)) throw new Error(`there is no function "${name}" for JavaScript`);
    if (typeof change !== "function") throw new Error("after needs a function");
    (changes[name] ??= []).push(change);
  };
  const gd5Names = parse(globalThis.gd5Functions);
  delete globalThis.gd5Functions;
  return function gd5Run(name, inputs) {
    if (!name) return stringify({ constants: globalThis.constants, functions: Object.keys(changes) });
    let [result, ...values] = parse(inputs);
    for (const change of changes[name]) {
      const changed = change(result, ...values);
      // Code that changes a table does not need to return it.
      if (changed !== undefined) result = changed;
    }
    return stringify(result);
  };
})()"""


class JavaScriptError(modding.ModError):
    """A mistake in a mod's JavaScript. `line` is None if the place is not known."""

    def __init__(self, text, line=None):
        super().__init__(f"line {line}: {text}" if line else text)
        self.text, self.line = text, line


# ============================================================================ #
#                                 FUNCTIONS                                    #
# ============================================================================ #

class Number(NamedTuple):
    """A number that the code can return. A number outside the limits becomes the nearest limit."""
    minimum: float
    maximum: float
    whole: bool = False


class GameFunction(NamedTuple):
    """A function of the game whose result JavaScript can change."""
    target: str
    #: The names of the values that the code gets after the result.
    names: tuple
    #: Makes these values. It has the same arguments as the function of the game.
    inputs: Callable
    #: A Number, or {name in the code: (key in the game's result, Number)}
    result: object
    #: The parts of the value named unit
    unit_parts: tuple = ()


#: {name in the code: key} of the parts of a unit on the map.
_UNIT = {"type": "type", "country": "owner", "health": "health", "max_health": "max_health", "attack": "attack", "defense": "defense", "speed": "speed"}
#: The parts of a kind of unit, which has no country and no damage.
_MODEL = ("name", "health", "attack", "defense", "speed")


def _unit(unit):
    return {name: unit[key] for name, key in _UNIT.items() if key in unit}


def _model(stats):
    """The parts of a kind of unit in the unit library. The game can also ask for one that the library does not have."""
    return {"name": stats.get("metadata", {}).get("display_name"), **{name: stats[name] for name in _MODEL if name in stats}}


_AMOUNT, _COST = Number(0, 1_000_000_000), Number(0, 1_000_000_000, whole=True)
_RESOURCES = ("manpower", "materials", "fuel")
_RESOURCE_AMOUNTS = {name: (name, _AMOUNT) for name in _RESOURCES}
_RESOURCE_COSTS = {name: (f"cost_{name}", _COST) for name in _RESOURCES}
_SHARE = Number(0, 1)

#: {name in the code: GameFunction}. Each one works out an answer from its values and changes nothing.
FUNCTIONS = {function.target.rpartition(".")[2]: function for function in (
    GameFunction("data.queries.economy.get_building_cost", ("building", "country"),
                 lambda b_name, country, map_data, bldg_lib, nation_data, *, context=None, research=None, factory_count=None: (b_name, country), _RESOURCE_COSTS),
    GameFunction("data.queries.economy.get_building_output", ("building",),
                 lambda building_name, research, building_library=None, *, context=None, multipliers=None, modifiers=None, factory_multiplier=1.0: (building_name,),
                 _RESOURCE_AMOUNTS),
    GameFunction("data.queries.economy.get_unit_upkeep", ("unit", "country"),
                 lambda stats, nation_data=None, owner=None, *, unit=None: (_model(stats), owner), _RESOURCE_AMOUNTS, _MODEL),
    GameFunction("data.queries.economy.get_core_cost", ("country",),
                 lambda country, map_data, scenario_settings, nation_data: (country,), {**_RESOURCE_COSTS, "turns": ("time", Number(1, 1000, whole=True))}),
    GameFunction("data.queries.tech.get_base_research_points", ("country",), lambda nation_data, country_id, days_per_turn: (country_id,), _AMOUNT),
    GameFunction("map_logic.system32.combat_rules.terrain_damage_multiplier", ("unit", "terrain"),
                 lambda unit, province: (_unit(unit), province.get("terrain")), Number(0, 100), tuple(_UNIT)),
    GameFunction("map_logic.system32.combat_rules.damage_after_defense", ("unit", "attack"),
                 lambda unit, attack_per_target, nation_data=None, defense_bonus=0: (_unit(unit), attack_per_target), _AMOUNT, tuple(_UNIT)),
    GameFunction("map_logic.system32.combat_rules.combat_width_for_terrain", ("terrain",), lambda terrain: (terrain,), Number(2, 200, whole=True)),
    GameFunction("data.queries.forts.get_fort_defense_bonus", ("unit", "terrain"),
                 lambda province, unit, nation_data, combat_active=None: (_unit(unit), province.get("terrain")), _AMOUNT, tuple(_UNIT)),
    GameFunction("data.queries.supply.unit_movement_speed", ("unit",), lambda unit, *, supply=None: (_unit(unit),), Number(0, 100, whole=True), tuple(_UNIT)),
    GameFunction("map_logic.ai.ai_opinion.war_desire", ("country", "target"), lambda world, country, target, scenario_settings=None: (country, target), _SHARE),
    GameFunction("map_logic.ai.ai_opinion.peace_appetite", ("country", "enemy"),
                 lambda world, country, enemy, scenario_settings=None, *, agreement=None, scores=None: (country, enemy), _SHARE),
)}


def _shown_result(function, result):
    """The result of the game as the code gets it."""
    if isinstance(function.result, Number):
        return result
    return {name: result[key] for name, (key, _number) in function.result.items() if key in result}


def _checked_result(function, result, changed):
    """The result for the game after the code changed it. A part of a table that is missing keeps its value."""
    if isinstance(function.result, Number):
        return _checked_number("the result", changed, function.result)
    if not isinstance(changed, dict):
        raise JavaScriptError("the result must be a table")
    parts = {}
    for name, value in changed.items():
        if name not in function.result:
            raise JavaScriptError(f"the result has no {name}")
        key, number = function.result[name]
        parts[key] = _checked_number(f"result.{name}", value, number)
    return {**result, **parts}


def _checked_number(name, value, number):
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise JavaScriptError(f"{name} must be a number")
    value = min(number.maximum, max(number.minimum, value))
    return round(value) if number.whole else value


def result_change(mod, name):
    """The function that changes the result of a game function as the code of a mod says. modding runs it after that function."""
    function = FUNCTIONS[name]

    def change(result, *args, **kwargs):
        engine = mod.engine
        if name not in engine.functions:
            return None
        try:
            changed = engine.call(name, _shown_result(function, result), function.inputs(*args, **kwargs))
            return _checked_result(function, result, changed)
        except JavaScriptError as error:
            raise JavaScriptError(f"{name}: {error}") from error
    return change


# ============================================================================ #
#                                  ENGINE                                      #
# ============================================================================ #

class Engine:
    """The running code of one mod.

    `values` is {name: value} of the constants, and a dot in a name reads a value inside a table.
    Raises JavaScriptError for code that fails.
    """

    def __init__(self, source, values, *, time_limit=TIME_LIMIT_SECONDS):
        self._source, self._values, self._time_limit = source, values, time_limit
        #: Two threads cannot share an engine, so each thread that calls a function runs the code again.
        self._local = threading.local()
        self._results = {}
        state = self._run("", "")
        try:
            result = dict(_flat(state["constants"]))
            #: The names of the functions that the code changes.
            self.functions = frozenset(state["functions"])
        except (AttributeError, KeyError, TypeError, RecursionError) as error:
            raise JavaScriptError("constants is not a table of values after the code ran") from error
        #: {name: new value} for the constants that the code changed, added, or removed. A removed constant has None.
        self.changed_constants = {name: result.get(name) for name in {**values, **result} if result.get(name) != values.get(name)}

    def call(self, name, result, inputs):
        """The result of a function after the code changed it."""
        text = json.dumps([result, *inputs])
        key = name, text
        if key not in self._results:
            if len(self._results) >= _MAX_KEPT_RESULTS:
                self._results.clear()
            self._results[key] = self._run(name, text)
        return self._results[key]

    def _run(self, name, inputs):
        # Only mods with JavaScript need the engine, and the web version does not have it.
        import quickjs
        try:
            if not hasattr(self._local, "run"):
                self._local.run = self._start(quickjs.Context())
            return json.loads(self._local.run(name, inputs))
        except quickjs.JSException as error:
            raise _error(str(error)) from error
        except (TypeError, ValueError, RecursionError) as error:
            raise JavaScriptError("the code did not give a value that the game can read") from error

    def _start(self, context):
        context.set_time_limit(self._time_limit)
        context.set_memory_limit(MEMORY_LIMIT_BYTES)
        context.set_max_stack_size(STACK_LIMIT_BYTES)
        context.eval(_REMOVE_DIFFERENCES)
        context.set("gd5Functions", json.dumps(list(FUNCTIONS)))
        run = context.eval(_SETUP)
        context.set("constants", context.parse_json(json.dumps(_tables(self._values))))
        context.eval(self._source)
        return run


def _tables(values):
    """{"A.b": 1} as {"A": {"b": 1}}."""
    tables = {}
    for name, value in values.items():
        *parents, last = name.split(".")
        table = tables
        for parent in parents:
            table = table.setdefault(parent, {})
        table[last] = value
    return tables


def _flat(table, prefix=""):
    """The opposite of _tables. The code can put a list in place of a table."""
    for key, value in enumerate(table) if isinstance(table, list) else table.items():
        if isinstance(value, (dict, list)):
            yield from _flat(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{key}", value


def _error(error):
    """What went wrong, with its line. QuickJS puts the message first and then each place in the code."""
    text, *places = error.split("\n")
    if text == "InternalError: interrupted":
        text = "the code ran for too long"
    lines = (re.search(r"<input>:(\d+)", place) for place in places if "gd5" not in place)
    return JavaScriptError(text[:_MAX_MESSAGE_LENGTH], next((int(line.group(1)) for line in lines if line), None))
