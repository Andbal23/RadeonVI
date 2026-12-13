"""Regression cases for complete, comparable Present batches."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from present_stats import summarize


BUILD = "2026-01-01T10:00:00Z INFO vodka: vodka build build=abc"
RAW = "2026-01-01T10:00:05Z INFO engine present intervals (us): [10000, 30000]"
FIRST = "2026-01-01T10:00:05Z INFO times between presents over 2 frames: ... total interval 40000 us"
SECOND = "2026-01-01T10:00:10Z INFO times between presents over 3 frames: ... total interval 90000 us"


class PresentTests(unittest.TestCase):
    def test_select_whole_batches_without_trimming_frames(self):
        result = summarize([BUILD, RAW, FIRST, SECOND], 4.95, 5)
        self.assertEqual(result["frames"], 2)
        self.assertEqual(result["avg_fps"], 50)
        self.assertEqual(result["p1_low_fps"], 33.33)
        result = summarize([BUILD, RAW, FIRST, SECOND], 4.97, 10)
        self.assertEqual(result["frames"], 3)
        self.assertFalse(result["raw_intervals"])

    def test_weight_by_duration_and_omit_lows_if_any_raw_data_missing(self):
        for log in [[BUILD, FIRST, SECOND], [BUILD, RAW, FIRST, SECOND]]:
            result = summarize(log, 0, 10)
            self.assertEqual(result["avg_fps"], round(5 / 0.13, 2))
            self.assertNotIn("p1_low_fps", result)

    def test_reject_incomplete_or_inconsistent_logs(self):
        for lines in [[BUILD, RAW], [FIRST], [BUILD, FIRST, BUILD],
                      [BUILD, RAW, SECOND], [BUILD, RAW.replace("10000", "1"), FIRST],
                      [BUILD, RAW.replace("10000", "0"), FIRST]]:
            with self.subTest(lines=lines), self.assertRaises(ValueError):
                summarize(lines, 0, 10)
