"""Read and calculate the formulas that a mod can use for the values of a unit or building.

    first * 1.05 ^ (level - 1)

A formula knows only numbers, signs, brackets, the words of its caller, and FUNCTIONS. It is never run as code, so a mod
without code stays safe. data/mod_changes.py chooses the words and uses the results.
"""

import functools
import math
import operator
import re

from data.number_utils import count_label

MAX_LENGTH = 200
#: The most brackets inside each other. Each one needs more of Python's call stack.
MAX_DEPTH = 20
#: Larger results are mistakes, and no screen has space for them.
MAX_RESULT = 1_000_000_000_000
#: {name: (function, fewest values, most values)}
FUNCTIONS = {
    "min": (min, 2, None), "max": (max, 2, None), "abs": (abs, 1, 1),
    "round": (round, 1, 1), "floor": (math.floor, 1, 1), "ceil": (math.ceil, 1, 1),
    "sqrt": (math.sqrt, 1, 1), "log": (math.log, 1, 2), "exp": (math.exp, 1, 1), "sin": (math.sin, 1, 1),
}
#: piecewise((1, 50, 2), (18, 84, 3)) starts at 50 on level 1 and adds 2 for each level. From level 18 it is 84 and adds 3.
#: data/generators/recipes.py makes the values of the game in the same way, but it counts the levels from zero.
PIECEWISE = "piecewise"
#: One word of a formula, but not the "e" in 1e3.
WORD = re.compile(r"(?<!\w)[^\W\d]\w*")
_SIGNS = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv}
_TOKEN = re.compile(r"\s*(?:(?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)|(?P<word>[^\W\d]\w*)|(?P<sign>.))", re.DOTALL)


def game_formula(values):
    """The formula that gives these values from level 1 on: one number, one straight line, or a line for each stage of a unit.

    Values with too many different steps get "game", the word for the value of the game itself.
    """
    steps = [round(after - before, 10) for before, after in zip(values, values[1:])]
    parts, start = [], 0
    while start < len(values):
        step = steps[start] if start < len(steps) else 0
        end = start
        while end < len(steps) and steps[end] == step:
            end += 1
        parts.append((start + 1, values[start], step))
        if end >= len(steps):
            break
        # The next line starts at the end of this one. After a jump, it starts one level later.
        start = end if steps[end:end + 2] == [steps[end]] * 2 else end + 1
    if len(parts) > 1:
        text = f"{PIECEWISE}({', '.join(f'({level}, {_number_text(value)}, {_number_text(step)})' for level, value, step in parts)})"
        return text if len(text) <= MAX_LENGTH else "game"
    _level, value, step = parts[0]
    sign = "-" if step < 0 else "+"
    return f"{_number_text(value)} {sign} {_number_text(abs(step))} * (level - 1)" if step else _number_text(value)


def word(name):
    """The word for a unit or building: "Jet Fighter" is jet_fighter."""
    text = re.sub(r"\W+", "_", name.lower()).strip("_")
    return text if re.match(r"[^\W\d]", text) else f"_{text}"


def _number_text(value):
    return str(int(value)) if value == int(value) else str(value)


class FormulaError(ValueError):
    """A formula that has a mistake, or no result."""


class Formula:
    """A formula without mistakes. `words` has the words that it uses, in small letters."""

    def __init__(self, text, known_words):
        if not isinstance(text, str) or not text.strip():
            raise FormulaError("the formula is empty")
        if len(text) > MAX_LENGTH:
            raise FormulaError(f"the formula can have {MAX_LENGTH} characters")
        self.words = set()
        self._known_words = known_words
        # Many languages write a power as "**".
        self._tokens = [(match.lastgroup, match[match.lastgroup]) for match in _TOKEN.finditer(text.strip().replace("**", "^"))]
        self._place = self._depth = 0
        self._result = self._sum()
        kind, token = self._next()
        if token == ")":
            raise FormulaError('there is a ")" without a "("')
        if kind in ("number", "word") or token == "(":
            raise FormulaError(f'a sign such as * is missing before "{token}"')
        if kind:
            raise FormulaError(f'"{token}" does not fit here')

    def value(self, words):
        """The result for {word: number}. Raises FormulaError when there is none."""
        try:
            result = self._result(words)
            # A power of a negative number can be a complex number.
            if isinstance(result, complex) or math.isnan(result):
                raise FormulaError("the result is not a number")
        except ZeroDivisionError:
            raise FormulaError("division by zero") from None
        except OverflowError:
            raise FormulaError("the result is too large") from None
        except (ValueError, TypeError) as error:
            raise error if isinstance(error, FormulaError) else FormulaError("the result is not a number") from None
        if abs(result) > MAX_RESULT:
            raise FormulaError("the result is too large")
        return result

    # Each method below reads one part of the formula and returns its function: {word: number} -> number.

    def _next(self):
        return self._tokens[self._place] if self._place < len(self._tokens) else (None, "")

    def _take(self, *signs):
        """Take the next token if it is one of these signs."""
        kind, token = self._next()
        if kind != "sign" or token not in signs:
            return None
        self._place += 1
        return token

    def _chain(self, part, *signs):
        result = part()
        while sign := self._take(*signs):
            result = functools.partial(_calculate, _SIGNS[sign], result, part())
        return result

    def _sum(self):
        self._depth += 1
        if self._depth > MAX_DEPTH:
            raise FormulaError("there are too many brackets inside each other")
        result = self._chain(self._product, "+", "-")
        self._depth -= 1
        return result

    def _product(self):
        return self._chain(self._signed, "*", "/")

    def _signed(self):
        if self._take("-"):
            return functools.partial(_calculate, operator.mul, _number(-1.0), self._signed())
        self._take("+")
        return self._power()

    def _power(self):
        base = self._single()
        # A power comes before a sign, and 2 ^ 3 ^ 2 is 2 ^ (3 ^ 2).
        return functools.partial(_calculate, operator.pow, base, self._signed()) if self._take("^") else base

    def _single(self):
        if self._take("("):
            result = self._sum()
            self._close()
            return result
        kind, token = self._next()
        if kind is None:
            raise FormulaError("the formula stops too early")
        if kind == "sign":
            raise FormulaError(f'a number or a word is missing before "{token}"')
        self._place += 1
        if kind == "number":
            return _number(float(token))
        word = token.lower()
        if word == PIECEWISE:
            return self._piecewise()
        if word in FUNCTIONS:
            return self._function(word)
        if word not in self._known_words:
            raise FormulaError(f'there is no "{token}"')
        self.words.add(word)
        return lambda words: float(words[word])

    def _values(self, name, read):
        """The values between the brackets after the name of a function."""
        if not self._take("("):
            raise FormulaError(f'{name} needs a "(" after it')
        values = [read()]
        while self._take(","):
            values.append(read())
        self._close()
        return values

    def _piecewise(self):
        parts = self._values(PIECEWISE, lambda: self._values("each part of piecewise", self._sum))
        if any(len(part) != 3 for part in parts):
            raise FormulaError("each part of piecewise needs a level, a value, and what each level adds")
        self.words.add("level")

        def result(words):
            lines = sorted((tuple(number(words) for number in part) for part in parts), key=operator.itemgetter(0))
            start, value, step = next((line for line in reversed(lines) if line[0] <= words["level"]), lines[0])
            return value + step * (words["level"] - start)
        return result

    def _function(self, name):
        function, fewest, most = FUNCTIONS[name]
        parts = self._values(name, self._sum)
        if len(parts) < fewest or most is not None and len(parts) > most:
            raise FormulaError(f"{name} cannot use {count_label(len(parts), 'value')}")
        return lambda words: function(*(part(words) for part in parts))

    def _close(self):
        kind, token = self._next()
        if self._take(")"):
            return
        if kind is None:
            raise FormulaError('a ")" is missing')
        raise FormulaError(f'a sign such as * is missing before "{token}"' if kind != "sign" or token == "(" else f'"{token}" does not fit here')


def _number(value):
    return lambda _words: value


def _calculate(sign, left, right, words):
    return sign(left(words), right(words))
