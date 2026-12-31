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
_SIGNS = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv}
_TOKEN = re.compile(r"\s*(?:(?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)|(?P<word>[A-Za-z_]\w*)|(?P<sign>.))", re.DOTALL)


class FormulaError(ValueError):
    """A formula that has a mistake, or no result."""


class Formula:
    """A formula without mistakes. `words` has the words that it uses."""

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
        if word in FUNCTIONS:
            return self._function(word)
        if word not in self._known_words:
            raise FormulaError(f'there is no "{token}"')
        self.words.add(word)
        return lambda words: float(words[word])

    def _function(self, name):
        function, fewest, most = FUNCTIONS[name]
        if not self._take("("):
            raise FormulaError(f'{name} needs a "(" after it')
        parts = [self._sum()]
        while self._take(","):
            parts.append(self._sum())
        self._close()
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
