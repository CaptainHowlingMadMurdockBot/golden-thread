import unittest
from textutil import truncate, chunk

class TruncateTests(unittest.TestCase):
    def test_short_text_unchanged(self):
        self.assertEqual(truncate("abc", 5), "abc")

    def test_text_exactly_at_limit_unchanged(self):
        self.assertEqual(truncate("abcde", 5), "abcde")

    def test_one_over_the_limit_is_cut(self):
        self.assertEqual(truncate("abcdef", 5), "ab...")

    def test_long_text_ends_with_dots_and_fits(self):
        self.assertEqual(truncate("very long text", 10), "very lo...")

    def test_limit_below_three_raises(self):
        with self.assertRaises(ValueError):
            truncate("abc", 2)

class ChunkTests(unittest.TestCase):
    def test_even_split(self):
        self.assertEqual(chunk([1, 2, 3, 4], 2), [[1, 2], [3, 4]])

    def test_last_chunk_is_shorter(self):
        self.assertEqual(chunk([1, 2, 3, 4, 5], 2), [[1, 2], [3, 4], [5]])

    def test_size_larger_than_list(self):
        self.assertEqual(chunk([1, 2, 3], 5), [[1, 2, 3]])

    def test_empty_list(self):
        self.assertEqual(chunk([], 2), [])

    def test_size_zero_raises(self):
        with self.assertRaises(ValueError):
            chunk([1, 2], 0)

    def test_input_not_modified(self):
        original = [1, 2, 3]
        chunk(original, 2)
        self.assertEqual(original, [1, 2, 3])

if __name__ == "__main__":
    unittest.main()
