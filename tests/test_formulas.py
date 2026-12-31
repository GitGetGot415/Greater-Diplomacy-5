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

    def test_piecewise_uses_the_last_part_that_starts_at_or_before_the_level(self):
        text = "piecewise((4, 100, -1), (1, 10, 2))"
        formula = formulas.Formula(text, WORDS)
        self.assertEqual([formula.value({**WORDS, "level": level}) for level in range(1, 7)], [10, 12, 14, 100, 99, 98])
        self.assertEqual(formula.words, {"level"})
        self.assertEqual(value("2 * Piecewise((1, game, level + 1)) + 1"), 217)
        for text in ("piecewise", "piecewise(1, 2, 3)", "piecewise((1, 2))", "piecewise((1, 2, 3)", "piecewise()"):
            with self.subTest(text=text), self.assertRaises(formulas.FormulaError):
                value(text)

    def test_the_formula_of_the_game_gives_its_values(self):
        for values, text in (([7, 7, 7], "7"), ([5, 8, 11], "5 + 3 * (level - 1)"), ([5, 4, 3], "5 - 1 * (level - 1)"), ([1.5, 2, 2.5], "1.5 + 0.5 * (level - 1)"),
                             ([2, 2, 3, 3], "piecewise((1, 2, 0), (3, 3, 0))"), ([1, 2, 3, 5, 7, 9], "piecewise((1, 1, 1), (3, 3, 2))"),
                             ([4], None), ([4, 9], None), ([1, 5, 2, 9, 9, 0], None), ([0.1, 0.4, 0.7, 5], None)):
            with self.subTest(values=values):
                found = formulas.game_formula(values)
                self.assertEqual(found, text or found)
                formula = formulas.Formula(found, WORDS)
                for level, expected in enumerate(values, 1):
                    self.assertAlmostEqual(formula.value({**WORDS, "level": level}), expected)

    def test_values_without_a_short_formula_start_with_the_word_for_the_game(self):
        self.assertEqual(formulas.game_formula([level ** 3 for level in range(formulas.MAX_LENGTH)]), "game")

    def test_every_name_has_a_word_that_a_formula_can_read(self):
        for name, word in (("Jet Fighter", "jet_fighter"), ("Landkreuzer P.1000 Ratte", "landkreuzer_p_1000_ratte"), ("88 Gun", "_88_gun"), ("Éclair!", "éclair"), ("?", "_")):
            with self.subTest(name=name):
                self.assertEqual(formulas.word(name), word)
                self.assertEqual(formulas.Formula(f"{word} * 2", {word}).value({word: 4}), 8)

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
