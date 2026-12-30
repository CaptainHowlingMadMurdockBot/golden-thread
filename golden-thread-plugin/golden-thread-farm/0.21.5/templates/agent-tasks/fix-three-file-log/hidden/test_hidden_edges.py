"""Held-out checks for fix-three-file-log: other lines, ranks and levels than the visible tests, so a fix that fits only
the visible sample fails. Not part of the task's `files`: the agent never sees this file (gt_farm_accept
hidden_tests)."""
import unittest

from parse import parse_line
from report import summarize
from stats import median, percentile


class HiddenLogTests(unittest.TestCase):
    def test_lower_case_level_and_a_long_message(self):
        self.assertEqual(parse_line("2026-02-03T04:05:06 debug a b c"), ("2026-02-03T04:05:06", "DEBUG", "a b c"))

    def test_one_part_raises(self):
        with self.assertRaises(ValueError):
            parse_line("T")

    def test_more_nearest_ranks(self):
        self.assertEqual(percentile([5, 1, 4, 2, 3], 20), 1)
        self.assertEqual(percentile([10, 20, 30, 40], 75), 30)
        self.assertEqual(percentile([10, 20, 30, 40], 76), 40)
        self.assertEqual(percentile([1, 2, 3], 34), 2)
        self.assertEqual(percentile([7], 50), 7)
        self.assertEqual(median([4, 1, 3, 2]), 2)

    def test_another_log(self):
        res = summarize(["T3 info a", "T1 error disk", "T2 fatal x y"])
        self.assertIsInstance(res, dict)
        self.assertEqual(res["count_by_level"], {"INFO": 1, "ERROR": 1, "FATAL": 1})
        self.assertEqual((res["first"], res["last"]), ("T3", "T2"))
        self.assertEqual(res["errors"], ["disk", "x y"])
        self.assertEqual(res["median_length"], 3)

    def test_warn_and_debug_are_not_errors(self):
        self.assertEqual(summarize(["T1 WARN w", "T2 DEBUG d"])["errors"], [])


if __name__ == "__main__":
    unittest.main()
