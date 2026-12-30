import unittest

from parse import parse_line, parse_lines
from report import summarize
from stats import median, percentile

# The timestamps are NOT in order: the first line is not the earliest and the last is not the latest.
SAMPLE = [
    "2026-01-02T10:00:03 INFO starting up",
    "2026-01-02T10:00:05 WARN low memory",
    "2026-01-02T10:00:02 ERROR disk full on /dev/sda1",
    "2026-01-02T10:00:10 INFO all good",
    "2026-01-02T10:00:01 FATAL system crash",
    "2026-01-02T10:00:08 WARN retry attempt",
]


class ParseTests(unittest.TestCase):
    def test_message_keeps_spaces(self):
        self.assertEqual(parse_line("2026-01-02T10:00:00 ERROR disk full on /dev/sda1"),
                         ("2026-01-02T10:00:00", "ERROR", "disk full on /dev/sda1"))

    def test_level_upper_cased(self):
        self.assertEqual(parse_line("T info msg")[1], "INFO")

    def test_short_line_raises(self):
        with self.assertRaises(ValueError):
            parse_line("T level")

    def test_blank_lines_skipped(self):
        self.assertEqual(parse_lines([" ", "\n", "T L M"]), [("T", "L", "M")])


class StatsTests(unittest.TestCase):
    def test_nearest_rank_even_count(self):
        self.assertEqual(percentile([1, 2, 3, 4], 50), 2)

    def test_nearest_rank_rounds_the_rank_up(self):
        self.assertEqual(percentile([1, 3, 10], 50), 3)
        self.assertEqual(percentile([1, 2, 3, 4, 5], 90), 5)

    def test_p100_is_max(self):
        self.assertEqual(percentile([1, 5, 10], 100), 10)

    def test_p0_is_min(self):
        self.assertEqual(percentile([4, 1, 5, 10], 0), 1)

    def test_input_list_unchanged(self):
        data = [3, 1, 2]
        percentile(data, 50)
        self.assertEqual(data, [3, 1, 2])

    def test_empty_raises(self):
        with self.assertRaises(ValueError):
            percentile([], 50)

    def test_p_out_of_range_raises(self):
        with self.assertRaises(ValueError):
            percentile([1, 2], 101)

    def test_median_odd(self):
        self.assertEqual(median([10, 1, 3]), 3)


class ReportTests(unittest.TestCase):
    def test_counts_by_level(self):
        self.assertEqual(summarize(SAMPLE)["count_by_level"], {"INFO": 2, "WARN": 2, "ERROR": 1, "FATAL": 1})

    def test_first_and_last_follow_input_order(self):
        res = summarize(SAMPLE)
        self.assertEqual(res["first"], "2026-01-02T10:00:03")
        self.assertEqual(res["last"], "2026-01-02T10:00:08")

    def test_errors_are_only_error_and_fatal(self):
        self.assertEqual(summarize(SAMPLE)["errors"], ["disk full on /dev/sda1", "system crash"])

    def test_median_length(self):
        # lengths in input order: 11, 10, 22, 8, 12, 13 -> sorted 8, 10, 11, 12, 13, 22; rank 3 -> 11
        self.assertEqual(summarize(SAMPLE)["median_length"], 11)

    def test_empty_input(self):
        self.assertEqual(summarize([]), {"count_by_level": {}, "first": None, "last": None, "errors": [],
                                         "median_length": 0})


if __name__ == "__main__":
    unittest.main()
