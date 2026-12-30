"""Held-out checks for example-fix-bug: other inputs than the visible tests, so a fix that only returns the visible
expected values fails. Not part of the task's `files`: the agent never sees this file (gt_farm_accept hidden_tests)."""
import unittest

from calc import average


class HiddenAverageTests(unittest.TestCase):
    def test_two_values(self):
        self.assertEqual(average([1, 2]), 1.5)

    def test_negative_and_float_values(self):
        self.assertAlmostEqual(average([-1.5, 0.5, 4.0]), 1.0)

    def test_many_values(self):
        self.assertEqual(average(list(range(1, 101))), 50.5)

    def test_the_result_is_a_number(self):
        self.assertIsInstance(average([3, 3]), (int, float))


if __name__ == "__main__":
    unittest.main()
