"""Formulas must calculate like normal math, never run code, and explain each mistake."""

import unittest

from data import formulas

WORDS = {"level": 3, "game": 100}


def value(text):
    return formulas.Formula(text, WORDS).value(WORDS)


class FormulaTests(unittest.TestCase):
    def test_signs_follow_the_order_of_normal_math(self):
        for text, result in (("1 + 2 * 3", 7), ("(1 + 2) * 3", 9), ("8 - 4 - 2", 2), ("8 / 4 / 2", 1), ("2 ^ 3 ^ 2", 512), ("2 ** 3", 8),
                             ("-2 ^ 2", -4), ("(-2) ^ 2", 4), ("2 ^ -1", 0.5), ("2 * -3", -6), ("--3", 3), ("+3", 3), (".5 + 1.", 1.5), ("1e3", 1000)):
            with self.subTest(text=text):
                self.assertAlmostEqual(value(text), result)

    def test_words_and_functions_ignore_capital_letters_and_spaces(self):
        for text, result in (("game*LEVEL", 300), (" Min( game , 5 ) ", 5), ("max(1, 2, 3)", 3), ("round(2.6)", 3), ("floor(2.6)", 2), ("ceil(2.1)", 3),
                             ("abs(-4)", 4), ("sqrt(16)", 4), ("log(8, 2)", 3), ("log(exp(2))", 2), ("sin(0)", 0)):
            with self.subTest(text=text):
                self.assertAlmostEqual(value(text), result)

    def test_a_formula_knows_the_words_that_it_uses(self):
        self.assertEqual(formulas.Formula("Level + 1", WORDS).words, {"level"})

    def test_a_mistake_says_what_is_wrong(self):
        for text, part in (("", "empty"), ("  ", "empty"), (5, "empty"), ("1 +", "too early"), ("(1 + 2", '")" is missing'), ("1 + 2)", 'without a "("'),
                           ("2 level", 'missing before "level"'), ("2 (3)", 'missing before "("'), ("* 3", 'missing before "*"'), ("()", 'missing before ")"'),
                           ("speed", 'no "speed"'), ("sqrt 4", 'needs a "("'), ("min(1)", "1 value"), ("round(1, 2)", "2 values"), ("2 $ 3", '"$"')):
            with self.subTest(text=text), self.assertRaises(formulas.FormulaError) as caught:
                value(text)
            self.assertIn(part, str(caught.exception))

    def test_a_formula_without_a_usable_result_is_a_mistake(self):
        for text, part in (("1 / (level - 3)", "zero"), ("0 ^ -1", "zero"), ("sqrt(-1)", "not a number"), ("(-8) ^ 0.5", "not a number"),
                           ("log(0)", "not a number"), ("round((-8) ^ 0.5)", "not a number"), ("9 ^ 9 ^ 9", "too large"), ("exp(1000)", "too large"),
                           ("1e999", "too large"), ("1e999 - 1e999", "not a number"), ("floor(1e999)", "too large"), (f"-{formulas.MAX_RESULT} * 2", "too large")):
            with self.subTest(text=text), self.assertRaises(formulas.FormulaError) as caught:
                value(text)
            self.assertIn(part, str(caught.exception))

    def test_long_and_deep_formulas_are_refused_before_they_can_stop_the_game(self):
        for text in ("1" * (formulas.MAX_LENGTH + 1), "(" * (formulas.MAX_LENGTH - 1) + "1", "sqrt(" * (formulas.MAX_LENGTH // 5)):
            with self.subTest(text=text[:10]), self.assertRaises(formulas.FormulaError):
                value(text)
        self.assertEqual(value("-" * (formulas.MAX_LENGTH - 1) + "1"), -1 if formulas.MAX_LENGTH % 2 == 0 else 1)

    def test_a_formula_cannot_reach_code(self):
        for text in ("__import__('os')", "level.real", "level[0]", "lambda: 1", "print(1)", "level = 5"):
            with self.subTest(text=text), self.assertRaises(formulas.FormulaError):
                value(text)


if __name__ == "__main__":
    unittest.main()
