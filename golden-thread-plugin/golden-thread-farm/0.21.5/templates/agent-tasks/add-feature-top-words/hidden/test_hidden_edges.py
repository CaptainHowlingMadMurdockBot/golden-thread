"""Held-out checks for add-feature-top-words: other texts than the visible tests, so an implementation that only knows
the visible inputs fails. Not part of the task's `files`: the agent never sees this file (gt_farm_accept hidden_tests)."""
import unittest

from wordfreq import top_words


class HiddenTopWordsTests(unittest.TestCase):
    def test_another_text(self):
        self.assertEqual(top_words("the cat and the hat and the bat", 2), [("the", 3), ("and", 2)])

    def test_case_and_punctuation_together(self):
        self.assertEqual(top_words("Go, go; GO! stop.", 2), [("go", 3), ("stop", 1)])

    def test_two_apostrophes_in_a_row_separate_words(self):
        self.assertEqual(top_words("rock''n roll", 3), [("n", 1), ("rock", 1), ("roll", 1)])

    def test_letters_outside_a_to_z_separate_words(self):
        self.assertEqual(top_words("café café", 2), [("caf", 2)])

    def test_the_result_is_a_list_of_tuples(self):
        out = top_words("a a b", 2)
        self.assertIsInstance(out, list)
        self.assertEqual([type(x) for x in out], [tuple, tuple])


if __name__ == "__main__":
    unittest.main()
