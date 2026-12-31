"""Runs the JavaScript code of mods.

A JavaScript mod changes the rules of the game in code/main.js:

    constants.RATIFICATION_TURNS = 2;
    constants.BASE_YIELDS.manpower *= 1.5;

`constants` is a copy of the rules in data/mod_changes.py. The code gets nothing else: no files, no network, no other
programs, and no part of the running game. mod_changes.apply_rules checks each changed value before the game uses it.

Each run has its own QuickJS engine with a limit on time and memory.

Keep this module free of game imports, as modding is.
"""

import json
import re

import modding

TIME_LIMIT_SECONDS = 1
MEMORY_LIMIT_BYTES = 16 * 1024 * 1024
#: Below the stack of the game's own thread on every system.
STACK_LIMIT_BYTES = 256 * 1024
_MAX_MESSAGE_LENGTH = 300

#: Players in one multiplayer game must get equal rules from equal code, so the code has no clock and no random numbers.
_REMOVE_DIFFERENCES = "delete globalThis.Date; delete globalThis.performance; delete Math.random;"


def changed_constants(source, values):
    """Run a mod's code. Returns {name: new value} for the constants that it changed, added, or removed.

    `values` is {name: value}, and a dot in a name reads a value inside a table. A removed constant gets None.
    Raises ModError for code that fails.
    """
    # Only mods with JavaScript need the engine, and the web version does not have it.
    import quickjs
    context = quickjs.Context()
    context.set_time_limit(TIME_LIMIT_SECONDS)
    context.set_memory_limit(MEMORY_LIMIT_BYTES)
    context.set_max_stack_size(STACK_LIMIT_BYTES)
    try:
        context.eval(_REMOVE_DIFFERENCES)
        context.set("constants", context.parse_json(json.dumps(_tables(values))))
        context.eval(source)
        result = dict(_flat(json.loads(context.eval("JSON.stringify(constants)"))))
    except quickjs.JSException as error:
        raise modding.ModError(_message(str(error))) from error
    except (AttributeError, TypeError, ValueError, RecursionError) as error:
        raise modding.ModError("constants is not a table of values after the code ran") from error
    return {name: result.get(name) for name in {**values, **result} if result.get(name) != values.get(name)}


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


def _message(error):
    """What went wrong, with its line. QuickJS puts the message first and then each place in the code."""
    text = error.partition("\n")[0][:_MAX_MESSAGE_LENGTH]
    if text == "InternalError: interrupted":
        text = f"the code ran for more than {TIME_LIMIT_SECONDS} second"
    line = re.search(r"<input>:(\d+)", error)
    return f"line {line.group(1)}: {text}" if line else text
