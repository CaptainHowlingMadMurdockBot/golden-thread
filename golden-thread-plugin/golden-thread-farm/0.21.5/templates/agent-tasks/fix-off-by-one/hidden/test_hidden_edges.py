"""Held-out checks for fix-off-by-one: the boundaries the visible tests do not pin down (a limit of exactly 3, a chunk
size of 1). Not part of the task's `files`: the agent never sees this file (gt_farm_accept hidden_tests)."""
import unittest

from textutil import chunk, truncate


class HiddenBoundaryTests(unittest.TestCase):
    def test_limit_of_three_leaves_only_the_dots(self):
        self.assertEqual(truncate("abcd", 3), "...")

    def test_text_of_three_fits_a_limit_of_three(self):
        self.assertEqual(truncate("abc", 3), "abc")

    def test_other_lengths_are_exactly_the_limit(self):
        self.assertEqual(truncate("hello world", 8), "hello...")
        self.assertEqual(len(truncate("x" * 50, 20)), 20)

    def test_chunk_size_one(self):
        self.assertEqual(chunk([1, 2, 3], 1), [[1], [2], [3]])

    def test_chunk_exact_multiple(self):
        self.assertEqual(chunk(list(range(6)), 3), [[0, 1, 2], [3, 4, 5]])

    def test_chunks_are_new_lists(self):
        data = [1, 2]
        out = chunk(data, 2)
        self.assertIsInstance(out, list)
        out[0].append(9)
        self.assertEqual(data, [1, 2])


if __name__ == "__main__":
    unittest.main()
