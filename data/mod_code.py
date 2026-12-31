"""Helps a player write the Python or JavaScript code of a mod.

It lists the events, functions, and constants that a mod can use, writes the code that uses one of them, and holds the code
that the player edits until the Mod Maker saves it. mod_loader.py finds and checks the functions, so the editor and
the game use the same rules. This module never runs a mod's Python code. script_problem runs JavaScript in its own engine.
"""

import ast
import functools
import json
import keyword
import os
import re
import shutil
import symtable
from typing import NamedTuple

import mod_javascript
import mod_loader
import modding
from data import mod_changes
from data.platform import LoadingSteps

MAIN_FILE = f"{mod_loader.CODE_START}.py"
SCRIPT_FILE = mod_loader.SCRIPT_FILE
#: The editor looks for mistakes while the player types, so an endless loop must stop sooner than in the game.
SCRIPT_CHECK_SECONDS = 0.3
#: The game does not run a larger file of another type, so the player does not need it in the editor.
MAX_TEXT_BYTES = 1_000_000
NEW_FILE_CODE = f'"""Code of this mod. {MAIN_FILE} imports this file."""\n'

#: {target: what it does} for the functions that a mod changes most often. The search shows them first.
USEFUL_FUNCTIONS = {
    "data.queries.economy.calculate_all_economies": "The income and costs of every country. The top bar, the economy screen, the AI, and the turn all use this result.",
    "data.queries.economy.get_unit_upkeep": "What a unit costs its country each turn.",
    "data.queries.economy.get_building_cost": "The price of a building.",
    "data.queries.economy.get_building_output": "What a building produces, before the province lowers it.",
    "data.queries.economy.get_core_cost": "The price of making a province a core.",
    "data.queries.economy.get_country_damage_multiplier": "How much a country's politics change the damage of its units.",
    "data.queries.economy.generate_rebellion_name": "The name of a new rebellion.",
    "data.queries.tech.get_unmodified_research_points": "Research points for each slot, before any bonus.",
    "data.queries.tech.get_base_research_points": "Research points for each slot of one country.",
    "data.queries.tech.get_project_research_rate": "How fast one country researches one technology.",
    "data.queries.tech.research_start_error": "Whether a country can start a technology. It returns the reason if it cannot.",
    "data.queries.unit_info.is_unit_unlocked": "Whether a country's research lets it build a unit.",
    "data.queries.unit_info.get_bombardment_range": "How many provinces away a unit can bombard.",
    "data.queries.units.generate_unit_custom_name": "The name of a new unit.",
    "data.queries.units.apply_unit_health_loss": "Removes health from a unit after damage.",
    "data.queries.units.unit_target_damage_multiplier": "Extra or lower damage of a unit against one type of target.",
    "data.queries.supply.unit_movement_speed": "How far a unit can move in one turn with its supply.",
    "data.queries.supply.unit_supply_multiplier": "How much low supply weakens a unit.",
    "data.queries.supply.apply_supply_attrition": "Damages units that have no supply.",
    "data.queries.forts.get_fort_defense_bonus": "The defense that a fort gives to a unit.",
    "map_logic.system32.combat_rules.combat_width_for_terrain": "How many units can fight at the same time on a type of terrain.",
    "map_logic.system32.combat_rules.terrain_damage_multiplier": "How much the terrain changes a unit's damage.",
    "map_logic.system32.combat_rules.health_damage_multiplier": "How much lost health lowers a unit's attack.",
    "map_logic.system32.combat_rules.damage_after_defense": "The damage that is left after a unit's defense.",
    "map_logic.system32.combat_processor.process_combat": "Fights every battle of the turn.",
    "map_logic.system32.combat_processor.check_for_post_combat_captures": "Gives provinces to the units that took them.",
    "map_logic.system32.movement_processor.process_movement": "Moves every unit for the turn.",
    "map_logic.system32.economy_processor.process_economy": "Adds income and removes costs for the turn.",
    "map_logic.system32.economy_processor.process_queues": "Continues the production of units and buildings.",
    "map_logic.system32.research_processor.process_national_research": "Continues every country's research for the turn.",
    "data.queries.relations.get_relation_score": "One country's opinion of another country.",
    "data.queries.relations.add_temporary_modifier": "Changes one country's opinion of another country for some turns.",
    "data.queries.diplomacy.has_military_access": "Whether a country's units can enter another country.",
    "data.queries.strength.get_military_strength": "How strong a country's army is.",
    "data.queries.strength.get_economic_power": "How strong a country's economy is.",
    "map_logic.diplomacy.war_actions.link_war": "Puts two countries at war with each other.",
    "map_logic.diplomacy.faction_actions.finalize_faction_join": "Adds a country to a faction.",
    "map_logic.ai.ai_opinion.war_desire": "How much an AI country wants a war with another country, from 0 to 1.",
    "map_logic.ai.ai_opinion.peace_appetite": "How much an AI country wants peace with an enemy, from 0 to 1.",
    "map_logic.ai.ai_opinion.alliance_appetite": "How much an AI country wants a faction with another country, from 0 to 1.",
    "map_logic.ai.ai_opinion.trade_verdict": "Whether an AI country accepts a trade.",
    "map_logic.ai.ai_politics.decide": "How an AI country changes its politics.",
}


#: The module that a mod's code imports as `c`, as the game does.
CONSTANTS_MODULE = "data.constants"
_CONSTANT_NAME = re.compile(r"_?[A-Z][A-Z0-9_]*")
#: The most files that the comment about copies of a constant names.
_MAX_NAMED_FILES = 5


class CodeItem(NamedTuple):
    """An event, a function, or a constant of the game that a mod's code can use."""
    #: The text in the decorator, or the place of a constant.
    target: str
    #: The function's name, with its class. An event uses its own name. A constant in a table has its keys: TABLE["key"].
    name: str
    description: str
    #: The game module that has the function or the constant, or "" for an event.
    module: str = ""
    is_constant: bool = False

    @property
    def is_event(self):
        return not self.module


#: [CodeItem] of every game function, and {bare name of a function: targets of the functions that call it}. The
#: game's files do not change while it runs, so the list is made one time.
_functions, _callers = [], {}
#: [CodeItem] of the rules in data/mod_changes.py, and of every game constant.
_rules, _constants = [], []
#: {target of a constant: targets of the functions that read it}, and {target of a constant: modules that read it while
#: they load}. A mod's code runs later, so such a module keeps the old value.
_readers, _early_readers = {}, {}


def events():
    descriptions = {name: text.partition(": ")[2] for name, text in modding.EVENTS.items()}
    return [CodeItem(name, name, f"{text[:1].upper()}{text[1:].rstrip('.')}.") for name, text in descriptions.items()]


def useful_functions():
    return [CodeItem(target, _function_name(target), description, _module(target))
            for target, description in USEFUL_FUNCTIONS.items()]


def all_functions():
    """Every game function, after function_steps finished."""
    return _functions


def useful_constants():
    """The rules, which are the constants that every reader takes from their module, after function_steps finished."""
    return _rules


def all_constants():
    """Every game constant, after function_steps finished."""
    return _constants


def function_steps():
    """Read every game function and constant. Each stage is one file."""
    files = list(mod_loader.game_files())

    def steps():
        found, callers, constants, readers, early_readers = {}, {}, {}, {}, {}
        for module, path in files:
            yield "Reading Code..."
            source = mod_loader.read_source(path)
            tree = ast.parse(source)
            for name, statement, _value in _constant_nodes(tree):
                target = f"{module}.{name}"
                constants.setdefault(target, CodeItem(target, name, _comment(source, statement), module, True))
            imports = _imported_targets(tree)
            for target in _constants_read(_nodes_at_load(tree), module, imports):
                early_readers.setdefault(target, {})[module] = True
            for name, node in mod_loader.functions(tree.body):
                target = f"{module}.{name}"
                description = USEFUL_FUNCTIONS.get(target) or " ".join((ast.get_docstring(node) or "").split("\n\n")[0].split())
                found.setdefault(target, CodeItem(target, name, description, module))
                for call in ast.walk(node):
                    if isinstance(call, ast.Call):
                        called = getattr(call.func, "attr", getattr(call.func, "id", None))
                        callers.setdefault(called, {})[target] = True
                for constant in _constants_read(ast.walk(node), module, imports):
                    readers.setdefault(constant, {})[target] = True
        _functions[:] = sorted(found.values(), key=lambda item: (item.name.lstrip("_").casefold(), item.module))
        _rules[:] = [_rule_item(name, rule, constants) for name, rule in mod_changes.RULES.items()]
        constants.update((item.target, item) for item in _rules)
        _constants[:] = sorted(constants.values(), key=lambda item: (item.name.lstrip("_").casefold(), item.module))
        for kept, new in ((_callers, callers), (_readers, readers), (_early_readers, early_readers)):
            kept.clear()
            kept.update(new)
    return LoadingSteps(steps(), len(files))


def _constant_nodes(tree):
    """(name, statement, value) of every constant that a module defines."""
    for statement in tree.body:
        if not isinstance(statement, (ast.Assign, ast.AnnAssign)) or statement.value is None:
            continue
        for target in statement.targets if isinstance(statement, ast.Assign) else [statement.target]:
            pairs = [(target, statement.value)]
            if isinstance(target, ast.Tuple) and isinstance(statement.value, ast.Tuple) and len(target.elts) == len(statement.value.elts):
                pairs = zip(target.elts, statement.value.elts)
            for name, value in pairs:
                if isinstance(name, ast.Name) and _CONSTANT_NAME.fullmatch(name.id):
                    yield name.id, statement, value


def _comment(source, statement):
    """The comment above a statement and the one after it on its line, as one text."""
    lines, comments = source.split("\n"), []
    for line in reversed(lines[:statement.lineno - 1]):
        text = line.lstrip("#: ").rstrip()
        # A line of a heading is not part of the comment.
        if not line.startswith("#") or text.startswith(("---", "===")):
            break
        comments.insert(0, text)
    # Python counts the columns of a line in bytes.
    after = lines[statement.end_lineno - 1].encode("utf-8")[statement.end_col_offset:].decode("utf-8").strip()
    if statement.lineno == statement.end_lineno and after.startswith("#"):
        comments.append(after.lstrip("#: "))
    return " ".join(filter(None, comments))


def _rule_item(name, rule, constants):
    constant, *keys = name.split(".")
    comment = constants[f"{CONSTANTS_MODULE}.{constant}"].description
    keys = "".join(f"[{key}]" if key.isdigit() else f'["{key}"]' for key in keys)
    return CodeItem(f"{CONSTANTS_MODULE}.{name}", constant + keys, f"{rule.category}: {rule.label}. {comment}".rstrip(), CONSTANTS_MODULE, True)


def _imported_targets(tree):
    """{name in this file: the module or the constant that it imports}"""
    return {alias.asname or alias.name: alias.name if isinstance(node, ast.Import) else f"{node.module}.{alias.name}"
            for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names}


def _nodes_at_load(node):
    """Every part of a module that runs when the module loads, so not the body of a function."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for part in (*getattr(child, "decorator_list", ()), *child.args.defaults, *filter(None, child.args.kw_defaults)):
                yield part
                yield from _nodes_at_load(part)
        else:
            yield child
            yield from _nodes_at_load(child)


def _constants_read(nodes, module, imports):
    """The targets of the constants that this code reads or imports."""
    for node in nodes:
        if isinstance(node, ast.ImportFrom):
            yield from (f"{node.module}.{alias.name}" for alias in node.names if _CONSTANT_NAME.fullmatch(alias.name))
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and _CONSTANT_NAME.fullmatch(node.attr):
            if isinstance(node.ctx, ast.Load) and node.value.id in imports:
                yield f"{imports[node.value.id]}.{node.attr}"
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and _CONSTANT_NAME.fullmatch(node.id):
            yield imports.get(node.id, f"{module}.{node.id}")


def _constant_target(item):
    """The target of a constant without the keys of a table."""
    return f"{item.module}.{item.name.partition('[')[0]}"


def readers(item):
    """The functions that read this constant."""
    return list(_readers.get(_constant_target(item), ()))


def callers(item):
    """The functions that call this function, or None if other functions have the same name."""
    bare_name = item.name.rpartition(".")[2]
    if sum(other.name.rpartition(".")[2] == bare_name for other in _functions) != 1:
        return None
    return [target for target in _callers.get(bare_name, ()) if target != item.target]


def search(items, text):
    """The items with every word of the text in their name, module, or description. Matches in the name come first."""
    words = text.casefold().split()
    if not words:
        return items
    found = [item for item in items if all(word in f"{item.target} {item.description}".casefold() for word in words)]
    return sorted(found, key=lambda item: not all(word in item.name.casefold() for word in words))


# ============================================================================ #
#                                WRITING CODE                                  #
# ============================================================================ #

def _module(target):
    return mod_loader.split_target(target)[0]


def _function_name(target):
    return mod_loader.split_target(target)[1]


def _read_function(item):
    """(source of the module, node of the function)"""
    source = mod_loader.read_source(mod_loader.module_file(item.module))
    return source, next(node for name, node in mod_loader.functions(ast.parse(source).body) if name == item.name)


def function_source(item):
    """The game's code of a function, without the indentation of its class."""
    source, node = _read_function(item)
    return _own_source(source, node)


def _own_source(source, node):
    # The lines inside a long string keep their spaces, because these are part of the string.
    string_lines = {line for part in ast.walk(node)
                    if isinstance(part, (ast.JoinedStr, ast.Constant)) and part is not _docstring_node(node)
                    and (isinstance(part, ast.JoinedStr) or isinstance(part.value, (str, bytes)))
                    for line in range(part.lineno + 1, part.end_lineno + 1)}
    lines = source.split("\n")[node.lineno - 1:node.end_lineno]
    indent = " " * node.col_offset
    return "\n".join(line if number in string_lines else line.removeprefix(indent) if line.strip() else ""
                     for number, line in enumerate(lines, node.lineno))


def _docstring_node(node):
    return node.body[0].value if ast.get_docstring(node) is not None else None


@functools.lru_cache(maxsize=1)
def _read_module(module):
    """(source of the module, {constant: (statement, value)}, every name of the module)"""
    source = mod_loader.read_source(mod_loader.module_file(module))
    constants = {}
    for name, statement, value in _constant_nodes(ast.parse(source)):
        constants.setdefault(name, (statement, value))
    return source, constants, _module_names(source, module)


def _read_constant(item):
    """(source of the module, statement that defines the constant, its value or the value under its keys)"""
    source, constants, _names = _read_module(item.module)
    statement, value = constants[item.name.partition("[")[0]]
    for key in item.target.removeprefix(_constant_target(item)).split(".")[1:]:
        value = (next(entry for name, entry in zip(value.keys, value.values) if name.value == key) if isinstance(value, ast.Dict)
                 else value.elts[int(key)])
    return source, statement, value


def constant_source(item):
    """The game's code of a constant, and the place of its value there."""
    source, statement, value = _read_constant(item)
    lines = source.split("\n")[statement.lineno - 1:statement.end_lineno]
    line = value.lineno - statement.lineno
    return "\n".join(lines), sum(len(text) + 1 for text in lines[:line]) + len(lines[line].encode("utf-8")[:value.col_offset].decode("utf-8"))


def _value_code(item, module_name):
    """The code of a constant's value. The names from its file get the name of the module in front of them."""
    source, _statement, value = _read_constant(item)
    module_names = _read_module(item.module)[2] | {"__file__", "__name__"}
    own_names = {part.id for part in ast.walk(value) if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store)}
    own_names |= {part.arg for part in ast.walk(value) if isinstance(part, ast.arg)}
    lines = [line.encode("utf-8") for line in source.split("\n")]
    place = lambda line, column: sum(len(text) + 1 for text in lines[:line - 1]) + column
    start, code = place(value.lineno, value.col_offset), b"\n".join(lines)[:place(value.end_lineno, value.end_col_offset)]
    names = {place(part.lineno, part.col_offset) for part in ast.walk(value)
             if isinstance(part, ast.Name) and part.id in module_names - own_names}
    for position in sorted(names, reverse=True):
        code = code[:position] + f"{module_name}.".encode("utf-8") + code[position:]
    text = code[start:].decode("utf-8")
    try:
        ast.parse(text, mode="eval")
    except SyntaxError:
        # The value continues on another line inside brackets that are not part of it.
        return f"({text})"
    return text


def can_replace(item):
    """Whether a copy of the function works in a mod. These functions need their own file or class."""
    if item.is_event:
        return False
    _source, node = _read_function(item)
    for part in ast.walk(node):
        name = getattr(part, "attr", None) or getattr(part, "id", None) or ""
        if isinstance(part, ast.Global) or name in ("super", "__class__") or name.startswith("__") and not name.endswith("__"):
            return False
    return True


def snippet(item, kind, source=""):
    """The code that uses an event ("on") or changes a function ("before", "after", "wrap", or "replace").

    `source` is the code that the snippet joins. Its functions keep their names.
    """
    new_name = f"{kind}_{item.name.rpartition('.')[2].strip('_')}"
    name, number = new_name, 1
    while re.search(rf"\bdef\s+{name}\b", source):
        number += 1
        name = f"{new_name}_{number}"
    if kind == "on":
        inputs, _colon, _description = modding.EVENTS[item.target].partition(":")
        return f'@on("{item.target}")\ndef {name}({inputs}):\n    # {item.description}\n    pass\n'
    decorator = f'@{kind}("{item.target}")\n'
    if kind == "replace":
        return _replacement(item, decorator, name)
    if kind == "wrap":
        return (f"{decorator}def {name}(original, *args, **kwargs):\n"
                "    # original is the game's function. You can change its inputs, change its result, or not call it.\n"
                "    result = original(*args, **kwargs)\n"
                "    return result\n")
    _source, node = _read_function(item)
    arguments, unknown = _simple_arguments(node.args)
    note = f"    # {', '.join(unknown)}: None here means that the game uses its own default.\n" if unknown else ""
    if kind == "before":
        return (f"{decorator}def {name}({ast.unparse(arguments)}):\n"
                "    # This runs before the game's function, with the same inputs.\n"
                f"{note}    pass\n")
    names = {part.arg for part in ast.walk(arguments) if isinstance(part, ast.arg)}
    result = "game_result" if "result" in names else "result"
    first = arguments.posonlyargs or arguments.args
    first.insert(0, ast.arg(result))
    return (f"{decorator}def {name}({ast.unparse(arguments)}):\n"
            f"    # {result} is what the game's function returned. Return a new value to change it.\n"
            f"{note}    return {result}\n")


def _simple_arguments(arguments):
    """The arguments without types, and the names whose default a mod cannot write. Those get None."""
    unknown = []

    def default(argument, value):
        if value is None:
            return None
        try:
            ast.literal_eval(value)
        except ValueError:
            unknown.append(argument.arg)
            return ast.Constant(None)
        return value

    plain = lambda argument: argument and ast.arg(argument.arg)
    positional = [*arguments.posonlyargs, *arguments.args]
    with_default = positional[len(positional) - len(arguments.defaults):]
    return ast.arguments(
        posonlyargs=[plain(argument) for argument in arguments.posonlyargs],
        args=[plain(argument) for argument in arguments.args],
        vararg=plain(arguments.vararg),
        kwonlyargs=[plain(argument) for argument in arguments.kwonlyargs],
        kw_defaults=[default(*pair) for pair in zip(arguments.kwonlyargs, arguments.kw_defaults)],
        kwarg=plain(arguments.kwarg),
        defaults=[default(*pair) for pair in zip(with_default, arguments.defaults)]), unknown


def _replacement(item, decorator, name):
    """A copy of the function. It imports the names of the original file in its body, so two copies cannot mix them up."""
    source, node = _read_function(item)
    copy = _own_source(source, node)
    module_names = _module_names(source, item.module)
    node = ast.parse(copy).body[0]
    outer = symtable.symtable(copy, item.module, "exec")
    used = _global_names(next(table for table in outer.get_children() if table.get_name() == node.name)) & module_names
    header_parts = [node.args, node.returns] if node.returns else [node.args]
    in_header = {part.id for whole in header_parts for part in ast.walk(whole) if isinstance(part, ast.Name)} & module_names
    lines = copy.split("\n")
    body = node.body[1:] if _docstring_node(node) else node.body
    if used and body:
        first = body[0]
        line = min([first.lineno, *(part.lineno for part in getattr(first, "decorator_list", ()))]) - 1
        names = f"    from {item.module} import {', '.join(sorted(used))}"
        if line == 0:
            # The body is on the line of the header.
            text = lines[0].encode("utf-8")
            lines[0] = text[:first.col_offset].decode("utf-8").rstrip()
            lines.insert(1, "    " + text[first.col_offset:].decode("utf-8"))
            line = 1
        lines.insert(line, names)
    copy = re.sub(r"def\s+\w+", f"def {name}", "\n".join(lines), count=1)
    header = f"from {item.module} import {', '.join(sorted(in_header))}\n\n\n" if in_header else ""
    return f"{header}{decorator}{copy}\n"


def _module_names(source, module):
    return {symbol.get_name() for symbol in symtable.symtable(source, module, "exec").get_symbols()
            if symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace()}


def _global_names(table):
    return ({symbol.get_name() for symbol in table.get_symbols() if symbol.is_global()}
            | {name for child in table.get_children() for name in _global_names(child)})


def add_snippet(source, item, kind):
    """Add the code of an event or a function change to a file. Returns the new text and the place of the new code."""
    source = _add_import(source, "modding", kind)
    code = snippet(item, kind, source)
    start = source.rstrip() + "\n\n\n"
    return start + code, len(start)


def add_constant(source, item, kind, selection):
    """Use a constant in a file. Returns the new text and the place of the caret.

    "insert" puts its name in the place of the selection (start, end). "change" adds a line that sets its value to the
    end of the file, and the caret goes to the value.
    """
    module_name = _imported_name(source, item.module)
    package, _dot, stem = item.module.rpartition(".")
    imported = ()
    if module_name is None:
        is_constants = item.module == CONSTANTS_MODULE
        choices = ("c", "constants", "game_constants") if is_constants else (stem, f"game_{stem}")
        module_name = next((name for name in choices if not re.search(rf"\b{name}\b", source)), choices[-1])
        imported = ("", f"{item.module} as {module_name}") if is_constants else (package, stem if module_name == stem else f"{stem} as {module_name}")
    code = f"{module_name}.{item.name}"
    if kind == "insert":
        start, end = selection
        source, caret = source[:start] + code + source[end:], start + len(code)
        if not imported:
            return source, caret
        position, text = _import_edit(source, *imported)
        return source[:position] + text + source[position:], caret + len(text) if position <= start else caret
    if imported:
        source = _add_import(source, *imported)
    source = source.rstrip()
    last_line = source.rpartition("\n")[2]
    gap = "" if not source else "\n\n\n" if last_line[:1].isspace() else "\n\n" if last_line.startswith(("import ", "from ", '"""')) else "\n"
    start = f"{source}{gap}{_early_readers_note(item)}{code} = "
    return f"{start}{_value_code(item, module_name)}\n", len(start)


def _early_readers_note(item):
    # Every reader of a rule takes it from its module, which a test of mod_changes.RULES checks.
    files = [] if item in _rules else [f"{module.replace('.', '/')}.py" for module in _early_readers.get(_constant_target(item), ())]
    if not files:
        return ""
    more = f", and {len(files) - _MAX_NAMED_FILES} more" if len(files) > _MAX_NAMED_FILES else ""
    return f"# These files read this value before the code of a mod runs, so they can keep the old value: {', '.join(files[:_MAX_NAMED_FILES])}{more}\n"


def _imported_name(source, module):
    """The name that a file already uses for a game module, or None. Other parts of the file can be incomplete."""
    for line in source.split("\n"):
        if not line.startswith(("import ", "from ")):
            continue
        try:
            node = ast.parse(line).body[0]
        except SyntaxError:
            continue
        prefix = f"{node.module}." if isinstance(node, ast.ImportFrom) and not node.level else ""
        for alias in node.names:
            if f"{prefix}{alias.name}" == module:
                return alias.asname or alias.name
    return None


def _add_import(source, module, name):
    """Import a name from the modding module, or from a folder such as "." for another file of the mod."""
    position, text = _import_edit(source, module, name)
    return source[:position] + text + source[position:]


def _import_edit(source, module, name):
    """(place, text) of the change that imports a name from a module, or a whole module if `module` is ""."""
    line = module and re.search(rf"^from {re.escape(module)} import ([\w ,]+)$", source, re.MULTILINE)
    if line:
        names = [part.strip() for part in line[1].split(",")]
        return line.start() + len(line[0].rstrip()), "" if name in names else f", {name}"
    # The import goes below the description of the file and its first imports.
    last_line, gap = 0, []
    try:
        for index, node in enumerate(ast.parse(source).body):
            is_description = index == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
            if not is_description and not isinstance(node, (ast.Import, ast.ImportFrom)):
                break
            last_line, gap = node.end_lineno, [""] if is_description else []
    except (SyntaxError, ValueError):
        # The player can add code while another part of the file is not complete.
        pass
    text = "\n".join([*gap, f"from {module} import {name}" if module else f"import {name}"])
    position = sum(len(line) + 1 for line in source.split("\n")[:last_line])
    return (position, f"{text}\n") if position <= len(source) else (len(source), f"\n{text}")


def _remove_file_import(source, module, name):
    """Remove a file from the import lines of its folder, such as "." or ".more"."""
    def without(line):
        names = [part.strip() for part in line[1].split(",")]
        kept = [part for part in names if part.split()[:1] != [name]]
        return line[0] if kept == names else f"from {module} import {', '.join(kept)}\n" if kept else ""
    return re.sub(rf"^from {re.escape(module)} import ([\w ,]+)(?:\n|\Z)", without, source, flags=re.MULTILINE)


def _import_base(node, file_name):
    """The folders and the file, as a list, that a relative import names, or None above the code folder."""
    folder = file_name.split("/")[:-1]
    if node.level - 1 > len(folder):
        return None
    return [*folder[:len(folder) - node.level + 1], *(node.module.split(".") if node.module else ())]


def _move_imports(source, old_name, new_name, modules):
    """Change the relative imports of a file after a move. The file itself can also have another place.

    `modules` has {the parts of each module of the mod: its parts after the move}.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return source
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    taken = used | {node.asname or node.name if isinstance(node, ast.alias) else node.name for node in ast.walk(tree)
                    if isinstance(node, (ast.alias, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    lines = source.split("\n")
    # Python counts the columns of a line in bytes.
    place = lambda line, column: sum(len(text) + 1 for text in lines[:line - 1]) + len(lines[line - 1].encode("utf-8")[:column].decode("utf-8"))
    folder = new_name.split("/")[:-1]

    def import_text(base):
        common = len(os.path.commonprefix([folder, list(base)]))
        return "." * (len(folder) - common + 1) + ".".join(base[common:])

    def name_text(alias, name):
        # The code can use the old name, or have something else with the new name.
        keep = alias.asname is None and name != alias.name and (alias.name in used or name in taken)
        return f"{name} as {alias.name}" if keep else name

    edits = []
    for node in ast.walk(tree):
        base = _import_base(node, old_name) if isinstance(node, ast.ImportFrom) and node.level else None
        if base is None:
            continue
        # Each name is a file of the mod, or something inside the module.
        targets = [(modules[parts][:-1], modules[parts][-1]) if (parts := (*base, alias.name)) in modules
                   else (modules.get(tuple(base), tuple(base)), alias.name) for alias in node.names]
        texts = [import_text(new_base) for new_base, _name in targets]
        start, end = place(node.lineno, node.col_offset), place(node.end_lineno, node.end_col_offset)
        if len(set(texts)) == 1:
            if texts[0] != "." * node.level + (node.module or ""):
                head = re.match(r"from\b[\s.\w\\]*?\bimport\b", source[start:end])
                edits.append((start, start + head.end(), f"from {texts[0]} import"))
            for alias, (_base, name) in zip(node.names, targets):
                if name != alias.name:
                    at = place(alias.lineno, alias.col_offset)
                    edits.append((at, at + len(alias.name), name_text(alias, name)))
            continue
        # The names of one line now come from different places.
        groups = {}
        for text, alias, (_base, name) in zip(texts, node.names, targets):
            groups.setdefault(text, []).append(f"{name} as {alias.asname}" if alias.asname else name_text(alias, name))
        before = lines[node.lineno - 1][:start - place(node.lineno, 0)]
        separator = "; " if before.strip() else f"\n{before}"
        edits.append((start, end, separator.join(f"from {text} import {', '.join(names)}" for text, names in groups.items())))
    for start, end, text in sorted(edits, reverse=True):
        source = source[:start] + text + source[end:]
    return source


def import_problem(source, file_name, file_names):
    """(line, message) of the first import of a mod file that does not exist, or None. The names are as in "more/names.py"."""
    file_names = [name for name in file_names if _is_code(name)]
    modules = {name.removesuffix(".py").removesuffix("/__init__") for name in file_names}
    folders = {name.rpartition("/")[0] for name in file_names}
    exists = lambda parts: "/".join(parts) in modules | folders
    try:
        nodes = [node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.ImportFrom) and node.level]
    except (SyntaxError, ValueError):
        # mod_loader.code_problem reports this.
        return None
    for node in sorted(nodes, key=lambda node: node.lineno):
        base = _import_base(node, file_name)
        if base is None:
            continue
        if not exists(base) and base:
            return node.lineno, f"This mod has no file {'/'.join(base)}.py."
        # Names from a folder are files, unless its __init__.py can define them. A module's own names are not checked.
        if "/".join(base) in modules or "/".join([*base, "__init__.py"]) in file_names:
            continue
        for alias in node.names:
            if alias.name != "*" and not exists([*base, alias.name]):
                return node.lineno, f"This mod has no file {'/'.join([*base, alias.name])}.py."
    return None


# ============================================================================ #
#                                JAVASCRIPT                                    #
# ============================================================================ #

def script_functions():
    """The functions that JavaScript can change."""
    return [CodeItem(function.target, name, USEFUL_FUNCTIONS[function.target], _module(function.target))
            for name, function in mod_javascript.FUNCTIONS.items()]


def _script_constant(item):
    """The name of a rule in JavaScript, such as constants.BASE_YIELDS.manpower."""
    return "constants." + re.sub(r'\["(\w+)"\]', r".\1", item.name)


def script_snippet(item):
    """The code that changes the result of a function, or that sets a rule to its value in the game."""
    if item.is_constant:
        value = mod_changes.base_rule(item.target.removeprefix(f"{CONSTANTS_MODULE}."))
        return f"{_script_constant(item)} = {json.dumps(value)};\n"
    function = mod_javascript.FUNCTIONS[item.name]
    if isinstance(function.result, mod_javascript.Number):
        note = "result is a number."
    else:
        *names, last = function.result
        note = f"result has {', '.join(names)}, and {last}."
    *parts, last = function.unit_parts or ("",)
    unit_note = f"    // unit has {', '.join(parts)}, and {last}.\n" if parts else ""
    return (f'after("{item.name}", ({", ".join(("result", *function.names))}) => {{\n'
            f"    // {note} Return a new value to change it.\n"
            f"{unit_note}"
            "    return result;\n"
            "});\n")


def add_script_code(source, item, kind, selection):
    """Use a function or a rule in JavaScript, as add_snippet and add_constant do in Python. Returns the new text and the place of the caret."""
    if kind == "insert":
        start, end = selection
        name = _script_constant(item)
        return source[:start] + name + source[end:], start + len(name)
    source, code = source.rstrip(), script_snippet(item)
    follows_constant = item.is_constant and source.rpartition("\n")[2].startswith("constants.")
    start = source + ("\n" if follows_constant else "\n\n" if source else "")
    return start + code, len(start) + (code.index(" = ") + 3 if item.is_constant else 0)


def script_problem(source):
    """(line, message) of the first mistake in the JavaScript of a mod, or None. The code of a function runs only in a game."""
    try:
        engine = mod_javascript.Engine(source, mod_changes.base_rules(), time_limit=SCRIPT_CHECK_SECONDS)
    except mod_javascript.JavaScriptError as error:
        return error.line or 1, error.text
    except ImportError:
        # The web version has no engine.
        return None
    for name, value in engine.changed_constants.items():
        problem = mod_changes.rule_problem(name, value)
        if problem:
            key = next((part for part in reversed(name.split(".")) if not part.isdigit()), name)
            lines = source.split("\n")
            return next((number for number, line in enumerate(lines, 1) if re.search(rf"\b{re.escape(key)}\b", line)), 1), problem
    return None


# ============================================================================ #
#                                 THE DRAFT                                    #
# ============================================================================ #

class TreeEntry(NamedTuple):
    """One row of the files in a mod's code folder."""
    #: The place below the code folder, such as "more/names.py".
    name: str
    is_folder: bool


class CodeDraft:
    """The files and folders in a mod's code folder as the player edits them. Another program can change them at the same time.

    A file can have any type, such as README.md. The game runs the Python files or main.js, and only Python files have imports.
    Every change, such as a new, moved, or deleted file, is only in the draft until write().
    """

    def __init__(self, folder, paths, order=()):
        """`paths` are the Python files. The draft finds the other files."""
        self.folder = folder
        #: Every file that the player can edit.
        self.paths = list(paths)
        #: {path: text} of the files that are readable.
        self.texts = {}
        self.errors = {}
        self._saved, self._times = {}, {}
        #: {file on the disk that write() deletes: (its text, its time), or None for a file that is not text}
        self._deleted = {}
        self.folders = set()
        #: {name of a file that is not text, such as an image: where it is on the disk}. The player can move it, but not edit it.
        self._others = {}
        for parent, folders, files in os.walk(folder):
            folders[:] = [name for name in folders if name != "__pycache__"]
            self.folders |= {self.name(os.path.join(parent, name)) for name in folders}
            for path in (os.path.join(parent, name) for name in files if not name.lower().endswith(".py")):
                if not _is_hidden(self.name(path)) and _is_text(path):
                    self.paths.append(path)
                else:
                    self._others[self.name(path)] = path
        self.paths.sort()
        self._saved_folders = set(self.folders)
        #: The names of the files and folders in the order that the player chose, or empty. A name that is not in it comes last.
        self.order = [name for name in order if isinstance(name, str)] if isinstance(order, (list, tuple)) else []
        self._saved_order = list(self.order)
        self.refresh()

    def add(self, path):
        self.paths.append(path)
        self.refresh()

    def name(self, path):
        """The name that the player sees, such as "more/names.py"."""
        return os.path.relpath(path, self.folder).replace(os.sep, "/")

    def path(self, name):
        return os.path.join(self.folder, *name.split("/"))

    @property
    def uses_javascript(self):
        return self.path(SCRIPT_FILE) in self.paths and self.path(MAIN_FILE) not in self.paths

    @property
    def main(self):
        """The file that the game starts."""
        return self.path(SCRIPT_FILE if self.uses_javascript else MAIN_FILE)

    @property
    def files(self):
        """The path of every file that the player sees. Another program's hidden files, such as .git, only move with their folder."""
        return [*self.paths, *(self.path(name) for name in self._others if not _is_hidden(name))]

    # ---------------------------------------------------------------- #
    #                         FOLDERS AND ORDER                        #
    # ---------------------------------------------------------------- #

    def children(self, folder):
        """The TreeEntry of each file and folder directly in a folder, in the player's order. The code folder itself is ""."""
        places = {name: index for index, name in enumerate(self.order)}
        entries = [TreeEntry(name, is_folder) for names, is_folder in ((self.folders, True), (map(self.name, self.files), False))
                   for name in names if _parent(name) == folder and not _is_hidden(name)]
        return sorted(entries, key=lambda entry: (places.get(entry.name, len(places)), not entry.is_folder, entry.name.casefold(), entry.name))

    def tree(self, folder=""):
        """The TreeEntry of everything in a folder. The content of each folder follows the folder."""
        return [entry for child in self.children(folder) for entry in (child, *(self.tree(child.name) if child.is_folder else ()))]

    def _name_error(self, name, folder, *, is_folder, renamed=None):
        """Why a file or a folder in a folder cannot have this name, or None."""
        is_module = is_folder or _is_code(name)
        if is_module and (not _stem(name).isidentifier() or keyword.iskeyword(_stem(name))):
            return "Use letters, numbers, and _. The name cannot start with a number or be a word of Python."
        if name != name.strip() or name.startswith(".") or name.endswith(".") or mod_loader.ILLEGAL_FILE_NAME_CHARS.search(name):
            return 'A file name cannot contain <>:"/\\|?*, or start or end with a period.'
        if mod_loader.is_reserved_file_name(name):
            return "The operating system reserves that name."
        others = [entry for entry in self.children(folder) if entry.name != renamed]
        # Python finds a folder and a Python file by the same name.
        if (name.casefold() in {_base(entry.name).casefold() for entry in others}
                or is_module and _stem(name).casefold() in {_stem(entry.name).casefold() for entry in others if entry.is_folder or _is_code(entry.name)}):
            return "This mod already has a file or folder with that name."
        return None

    def _language_error(self, name):
        """Why this mod cannot have a file because of its language, or None. A mod has Python or JavaScript, not both."""
        if self.uses_javascript:
            if _is_code(name):
                return "This mod uses JavaScript, so it cannot have Python files."
            if name.lower().endswith(".js"):
                return f"The game runs only {SCRIPT_FILE}."
        elif name.casefold() == SCRIPT_FILE and any(_is_code(path) for path in self.paths):
            return f"This mod uses Python, so it cannot have {SCRIPT_FILE}."
        return None

    @property
    def _new_extension(self):
        return ".js" if self.uses_javascript else ".py"

    def _new_code_error(self, name):
        """Why main.py cannot import a file that becomes Python code, or None."""
        if name == MAIN_FILE:
            return None
        if self.main not in self.paths:
            return f"Make {MAIN_FILE} first. The game starts this file."
        try:
            used = symtable.symtable(self.texts.get(self.main, ""), MAIN_FILE, "exec").get_identifiers()
        except (SyntaxError, ValueError):
            used = ()
        return f"{MAIN_FILE} already uses that name." if _stem(name) in used else None

    def new_folder(self, name, folder=""):
        """Add a folder. Returns its full name."""
        name = _join(folder, name)
        self.folders.add(name)
        return name

    def new_folder_error(self, name, folder=""):
        return self._name_error(name, folder, is_folder=True)

    def new_file_error(self, name, folder=""):
        """Why a new file cannot have this name, or None. A name without an extension becomes a code file."""
        name = _with_extension(name, self._new_extension)
        return (self._name_error(name, folder, is_folder=False) or self._language_error(name)
                or (self._new_code_error(name) if _is_code(name) else None))

    def new_file(self, name, folder=""):
        """Add a file. main.py imports a new Python file, because the game starts only main.py. Returns its path."""
        name = _join(folder, _with_extension(name, self._new_extension))
        self._place(self.path(name), NEW_FILE_CODE if _is_code(name) else "")
        self._import_in_main(name)
        return self.path(name)

    def _import_in_main(self, name):
        if _is_code(name) and name != MAIN_FILE and self.main in self.texts:
            self.texts[self.main] = _add_import(self.texts[self.main], _import_text(_parent(name)), _stem(name))

    def _remove_from_main(self, name):
        if _is_code(name) and self.main in self.texts:
            self.texts[self.main] = _remove_file_import(self.texts[self.main], _import_text(_parent(name)), _stem(name))

    def _place(self, path, text):
        """Put a file in the draft. Its place can have a file on the disk that the draft deleted or moved away."""
        self.paths = sorted([*self.paths, path])
        self.texts[path] = text
        saved = self._deleted.get(path)
        if saved is not None and saved[0] is not None:
            self._saved[path], self._times[path] = self._deleted.pop(path)

    def _take(self, path):
        """Remove a file from the draft, and from the disk when the player saves."""
        if os.path.isfile(path):
            self._deleted[path] = self._saved.get(path), self._times.get(path)
        self._forget(path)

    def files_in(self, name):
        """The paths of the files in a folder, at any depth."""
        return [path for path in self.files if _is_in(self.name(path), name)]

    def delete_file(self, path):
        """Delete one file, and its import in main.py. The mod needs main.py itself."""
        name = self.name(path)
        if name in self._others:
            self._deleted[self._others.pop(name)] = None
            return
        self._take(path)
        self._remove_from_main(name)

    def delete_folder(self, name):
        for path in self.files_in(name):
            self.delete_file(path)
        self.folders = {folder for folder in self.folders if folder != name and not _is_in(folder, name)}
        for other in [other for other in self._others if _is_in(other, name)]:
            self._deleted[self._others.pop(other)] = None

    # ---------------------------------------------------------------- #
    #                         MOVE AND RENAME                          #
    # ---------------------------------------------------------------- #

    def is_fixed(self, name):
        """Whether a file must keep its name and its folder: main.py or main.js starts the mod, and __init__.py belongs to its folder."""
        return name in (MAIN_FILE, SCRIPT_FILE) or name.endswith("/__init__.py")

    def move_error(self, name, folder):
        """Why a file or a folder cannot go to another folder, or None."""
        if folder == _parent(name):
            return None
        if self.is_fixed(name):
            return f"{name} must stay in its folder."
        if folder == name or _is_in(folder, name):
            return "A folder cannot go into itself."
        return self._read_error(name) or self._name_error(_base(name), folder, is_folder=name in self.folders)

    def rename_error(self, name, new_name):
        """Why a file or a folder cannot get this name, or None. A file keeps its extension if the new name has none."""
        is_folder = name in self.folders
        if not is_folder:
            new_name = _with_extension(new_name, os.path.splitext(name)[1])
        if not is_folder and name in self._others and _is_code(new_name):
            return "This file is not text, so it cannot be Python code."
        return (self._read_error(name) or self._name_error(new_name, _parent(name), is_folder=is_folder, renamed=name)
                or (None if is_folder else self._language_error(new_name))
                or (self._new_code_error(new_name) if _is_code(new_name) and not _is_code(name) else None))

    def _read_error(self, name):
        for path in self.paths:
            if path not in self.texts and (self.name(path) == name or _is_in(self.name(path), name)):
                return f"Could not read the file {self.name(path)}: {self.errors.get(path)}"
        return None

    def rename(self, name, new_name):
        """Rename a file or a folder. Returns {old path: new path} of every file that moved.

        A file that becomes Python code gets its import in main.py, and a file that is not code any more loses it.
        """
        if name in self.folders:
            return self._relocate(name, _join(_parent(name), new_name))
        new = _join(_parent(name), _with_extension(new_name, os.path.splitext(name)[1]))
        moved = self._relocate(name, new)
        if not _is_code(new):
            self._remove_from_main(name)
        elif not _is_code(name):
            self._import_in_main(new)
        return moved

    def move(self, name, folder, before=None, *, placed=True):
        """Move a file or a folder. Returns {old path: new path} of every file that moved.

        A placed item goes in front of the item `before`, or to the end. Another item goes to its usual place.
        """
        new = _join(folder, name.rsplit("/", 1)[-1])
        siblings = [entry.name for entry in self.children(folder)]
        moved = self._relocate(name, new)
        if not placed:
            self.order = [other for other in self.order if other != new]
            return moved
        names = [other for other in siblings if other != name]
        names.insert(names.index(before) if before in names else len(names), new)
        if names != siblings:
            self.order = [*(entry.name for entry in self.tree() if _parent(entry.name) != folder), *names]
            self.order = [entry.name for entry in self.tree()]
        return moved

    def _relocate(self, old, new):
        """Give a file or a folder another place, and change the imports of every file that the move affects."""
        if old == new:
            return {}
        place = lambda name: new + name[len(old):] if name == old or _is_in(name, old) else name
        names = {path: self.name(path) for path in self.paths}
        stays_code = lambda name: _is_code(name) and _is_code(place(name))
        modules = {_module_parts(name): _module_parts(place(name)) for name in (*filter(stays_code, names.values()), *self.folders)}
        texts = {self.path(place(name)): _move_imports(self.texts[path], name, place(name), modules) if stays_code(name) else self.texts[path]
                 for path, name in names.items() if path in self.texts}
        moved = {path: self.path(place(name)) for path, name in names.items() if place(name) != name}
        for path in moved:
            self._take(path)
        for path in moved.values():
            self._place(path, texts[path])
        self.texts = texts
        self.folders = {place(name) for name in self.folders}
        moved |= {self.path(name): self.path(place(name)) for name in self._others if place(name) != name}
        self._others = {place(name): path for name, path in self._others.items()}
        self.order = [place(name) for name in self.order]
        return moved

    # ---------------------------------------------------------------- #
    #                             THE DISK                             #
    # ---------------------------------------------------------------- #

    def _forget(self, path):
        self.paths.remove(path)
        for values in (self.texts, self.errors, self._saved, self._times):
            values.pop(path, None)

    def forget_deleted(self):
        """Remove the files and folders that are not on the disk."""
        self._deleted = {path: saved for path, saved in self._deleted.items() if os.path.isfile(path)}
        for path in [path for path in self.paths if not os.path.isfile(path)]:
            self._forget(path)
        self._others = {name: path for name, path in self._others.items() if os.path.isfile(path)}
        self.folders = {name for name in self.folders if os.path.isdir(self.path(name))}
        self._saved_folders = set(self.folders)

    def is_changed(self, path):
        name = self.name(path)
        if name in self._others:
            return self._others[name] != path
        return self.texts.get(path) != self._saved.get(path)

    def is_folder_changed(self, name):
        return name not in self._saved_folders or any(self.is_changed(path) for path in self.files_in(name))

    @property
    def changed(self):
        return (self.texts != self._saved or bool(self._deleted) or self.folders != self._saved_folders or self.order != self._saved_order
                or any(self.path(name) != path for name, path in self._others.items()))

    def refresh(self):
        """Load what another program changed. A file that the player also changed keeps the player's text."""
        for path in self.paths:
            try:
                time = os.path.getmtime(path)
                if time == self._times.get(path) or self.is_changed(path):
                    continue
                self.texts[path] = self._saved[path] = self._read(path)
                self._times[path] = time
                self.errors.pop(path, None)
            except (OSError, UnicodeDecodeError) as error:
                if not self.is_changed(path):
                    self.errors[path] = str(error)
                    for values in (self.texts, self._saved, self._times):
                        values.pop(path, None)
        self.folders |= {parent for path in self.paths for parent in _parents(self.name(path))}

    @staticmethod
    def _read(path):
        with open(path, encoding="utf-8-sig") as f:
            return f.read()

    def conflict(self):
        """A file that both the player and another program changed, or None."""
        # Windows ignores case in file names, so a file that only got other capital letters is also in the way of itself.
        deleted = {os.path.normcase(path) for path in (*self._deleted, *(path for name, path in self._others.items() if path != self.path(name)))}
        for path in self.paths:
            if (self.is_changed(path) and os.path.normcase(path) not in deleted and os.path.isfile(path)
                    and self._read(path) not in (self._saved.get(path), self.texts[path])):
                return path
        return None

    def resolve(self, path, keep_mine):
        """Choose the text of a file with a conflict."""
        self._saved[path] = self._read(path)
        if not keep_mine:
            self.texts[path] = self._saved[path]

    def write(self):
        self._write_folder_case()
        for path in sorted(self._deleted):
            if os.path.isfile(path):
                os.remove(path)
            del self._deleted[path]
        for name in sorted(self.folders):
            os.makedirs(self.path(name), exist_ok=True)
        moved = [name for name, path in self._others.items() if path != self.path(name)]
        # First out of the way, because one file can take the old place of another.
        for name in moved:
            os.replace(self._others[name], self.path(name) + ".moving")
            self._others[name] = self.path(name) + ".moving"
        for name in moved:
            os.replace(self._others[name], self.path(name))
            self._others[name] = self.path(name)
        for path, text in self.texts.items():
            if self.is_changed(path):
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                self._saved[path] = text
                self._times[path] = os.path.getmtime(path)
        # The deepest folders go first.
        for name in sorted(self._saved_folders - self.folders, reverse=True):
            shutil.rmtree(os.path.join(self.path(name), "__pycache__"), ignore_errors=True)
            try:
                os.rmdir(self.path(name))
            except OSError:
                # Another program deleted it, or put a file in it.
                pass
        self._saved_folders = set(self.folders)
        self._saved_order = list(self.order)

    def _write_folder_case(self):
        """Give the folders that only got other capital letters their new name, on a system that ignores case."""
        new = {name.casefold(): name for name in self.folders - self._saved_folders}
        for name in sorted(self._saved_folders - self.folders):
            target = self.path(new.get(name.casefold(), name))
            if target != self.path(name) and os.path.isdir(target):
                os.rename(self.path(name), target)


def _parent(name):
    """The folder of "more/names.py", which is "more"."""
    return name.rpartition("/")[0]


def _parents(name):
    parts = name.split("/")[:-1]
    return ["/".join(parts[:count]) for count in range(1, len(parts) + 1)]


def _base(name):
    return name.rsplit("/", 1)[-1]


def _stem(name):
    """The name that an import uses for a Python file or a folder."""
    return _base(name).removesuffix(".py")


def _is_code(name):
    return name.endswith(".py")


def _is_hidden(name):
    return any(part.startswith(".") for part in name.split("/"))


def _is_text(path):
    """Whether the player can edit a file that is not Python."""
    try:
        if os.path.getsize(path) > MAX_TEXT_BYTES:
            return False
        with open(path, "rb") as f:
            text = f.read()
        text.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return b"\0" not in text


def _with_extension(name, extension):
    """The name that a player typed for a file, with an extension if it has none."""
    if "." not in name:
        return name + extension
    # The game finds only this spelling on every system.
    return name[:-3] + ".py" if name.lower().endswith(".py") else name


def _join(folder, name):
    return f"{folder}/{name}" if folder else name


def _is_in(name, folder):
    return name.startswith(f"{folder}/")


def _module_parts(name):
    """The parts of the module that a file or a folder is. A folder and its __init__.py are one module."""
    return tuple(name.removesuffix(".py").removesuffix("/__init__").split("/"))


def _import_text(folder):
    """What main.py writes after "from" to import a file in a folder."""
    return "." + folder.replace("/", ".")
