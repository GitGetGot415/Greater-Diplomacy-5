"""Small numeric normalizers shared by rules that use bounded values.

Keep conversion policy explicit at the call site: ``clamp`` preserves a
numeric value's type, while ``clamp_float`` is for persisted/user supplied
values that must be safely coerced first.  Game-rule-specific rounding still
belongs with that rule (for example, the politics axis rounds to integers).
"""


def clamp(value, minimum, maximum):
    """Limits a comparable numeric value to an inclusive range."""
    return max(minimum, min(maximum, value))


def clamp01(value):
    """Limits an already-numeric score to the standard 0.0..1.0 range."""
    return clamp(value, 0.0, 1.0)


def clamp_float(value, minimum, maximum, default):
    """Coerces a persisted value to float, falling back when it is invalid."""
    try:
        return clamp(float(value), minimum, maximum)
    except (TypeError, ValueError):
        return default


def to_int(value, default=0):
    """Coerces a value to int, falling back when it is not a number."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def non_negative_int(value):
    """Coerces a number or its text to a whole number of 0 or more. Other values give 0."""
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


def count_label(count, singular, plural=None):
    """Join a count and its noun: "1 turn", "3 turns". The plural defaults to the singular plus "s"."""
    return f"{count} {singular if count == 1 else plural or singular + 's'}"


SIZE_UNITS = ("B", "KB", "MB", "GB", "TB")


def format_size(size):
    """Format a byte count for players: "512 B", "1.5 KB". None gives an empty label."""
    if size is None:
        return ""
    value = float(size)
    for unit in SIZE_UNITS:
        if value < 1024 or unit == SIZE_UNITS[-1]:
            return f"{int(value)} {unit}" if unit == SIZE_UNITS[0] else f"{value:.1f} {unit}"
        value /= 1024
