"""Comparison and scenario variable rules for focus trees and scripted events."""

import operator


_ALL_COMPARISONS = {"==": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt,
                    ">=": operator.ge, "<=": operator.le}
COMPARISON_OPERATORS = tuple(_ALL_COMPARISONS)
TEXT_COMPARISON_OPERATORS = ("==", "!=")
RANGE_OPERATORS = ("BETWEEN (INC)", "BETWEEN (EXC)")


def compare_values(current, op, target):
    compare = _ALL_COMPARISONS.get(op)
    return compare(current, target) if compare else False


def int_value(text):
    return int(float(text))


def compare_number(current, op, value, parse):
    """Compare a number to a single value or a comma-separated BETWEEN range."""
    text = str(value)
    try:
        if "BETWEEN" in op:
            parts = text.split(",")
            if len(parts) < 2:
                return False
            low, high = parse(parts[0].strip()), parse(parts[1].strip())
            return low <= current <= high if op == "BETWEEN (INC)" else low < current < high
        target = parse(text.strip())
    except ValueError:
        return False
    return compare_values(current, op, target)


_VARIABLE_MATH = {
    "Set": lambda _current, change: change,
    "Add": operator.add,
    "Subtract": operator.sub,
    "Multiply": operator.mul,
    "Divide": lambda current, change: current / change if change != 0 else current,
}
VARIABLE_MATH_OPERATORS = tuple(_VARIABLE_MATH)


def script_variable(world, name):
    return next((item for item in world.script_variables if item["name"] == name), None)


def script_variable_names(world):
    return [record["name"] for record in world.script_variables]


def variable_math_operators(record):
    return VARIABLE_MATH_OPERATORS if record and record["type"] in ("int", "double") else ("Set",)


def update_script_variable(world, name, op, value):
    """Apply the shared scenario variable operation and return its result."""
    record = script_variable(world, name)
    if record is None:
        return "Scenario variable is unavailable."
    if record["type"] not in ("int", "double"):
        if op != "Set":
            return "Text variables support Set."
        revised = str(value)
    else:
        try:
            current = float(record["value"])
            change = float(value)
            math = _VARIABLE_MATH.get(op)
            if math:
                current = math(current, change)
            revised = str(int(current)) if record["type"] == "int" else str(current)
        except (ValueError, OverflowError):
            return "Invalid scenario variable value."
    if revised == record["value"]:
        return "Scenario variable already has this value."
    record["value"] = revised
    return ""


def variable_operators(record):
    return COMPARISON_OPERATORS if record and record["type"] in ("int", "double") else TEXT_COMPARISON_OPERATORS


def compare_script_variable(record, op, value):
    if op not in variable_operators(record):
        return False
    kind, current = (record["type"], record["value"]) if record else ("string", "0")
    if kind not in ("int", "double"):
        return compare_values(str(current), op, str(value))
    parse = int_value if kind == "int" else float
    try:
        return compare_values(parse(current), op, parse(str(value).strip()))
    except (ValueError, OverflowError):
        return False
