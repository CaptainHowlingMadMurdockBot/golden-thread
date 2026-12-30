import unittest
from wordfreq import top_words

class TopWordsTests(unittest.TestCase):
    def test_counts_and_orders_by_frequency(self):
        self.assertEqual(top_words("apple banana apple cherry banana apple", 2), [("apple", 3), ("banana", 2)])

    def test_case_is_ignored(self):
        self.assertEqual(top_words("Apple apple APPLE", 1), [("apple", 3)])

    def test_ties_broken_alphabetically(self):
        self.assertEqual(top_words("b a c b a c", 3), [("a", 2), ("b", 2), ("c", 2)])

    def test_punctuation_separates_words(self):
        self.assertEqual(top_words("hello,world! hello...world", 2), [("hello", 2), ("world", 2)])

    def test_apostrophe_inside_word_kept(self):
        self.assertEqual(top_words("don't won't don't", 1), [("don't", 2)])

    def test_quotes_around_word_dropped(self):
        self.assertEqual(top_words('"word" word', 1), [("word", 2)])

    def test_single_quotes_around_word_dropped(self):
        self.assertEqual(top_words("'hello' hello 'don't'", 2), [("hello", 2), ("don't", 1)])

    def test_digits_and_underscores_separate_words(self):
        self.assertEqual(top_words("a1b a_b", 3), [("a", 2), ("b", 2)])

    def test_n_larger_than_vocabulary(self):
        self.assertEqual(top_words("a b c", 5), [("a", 1), ("b", 1), ("c", 1)])

    def test_n_zero_and_negative(self):
        self.assertEqual(top_words("a b c", 0), [])
        self.assertEqual(top_words("a b c", -1), [])

    def test_empty_text(self):
        self.assertEqual(top_words("", 5), [])

if __name__ == "__main__":
    unittest.main()
