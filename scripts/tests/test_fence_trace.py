import runpy
import unittest
from pathlib import Path

trace = runpy.run_path(str(Path(__file__).resolve().parents[1] / "fence-trace.py"))
split_wait = trace["split_wait"]
summarize = trace["summarize"]


class FenceTraceTests(unittest.TestCase):
    def test_partial_wait(self):
        for start in range(10, 60):
            parts = split_wait(start, 60, 20, 30, 40, 50)
            self.assertEqual(sum(parts), 60 - start)
            self.assertGreaterEqual(min(parts), 0)
        self.assertEqual(split_wait(35, 60, 20, 30, 40, 50), [0, 0, 5, 10, 10])

    def test_graphics_union_includes_earlier_batches_without_double_counting(self):
        rows = [
            [2, 1, 0, 100, 2000], [2, 2, 1000, 1500, 3000],
            [2, 3, 1500, 4000, 5000], [3, 10, 7, 3, 5500],
            [1, 10, 7, 1000, 6000], [6, 1, 10000, 7000, 0],
        ]
        ms = summarize(rows, 9000)["ms_per_frame"]
        self.assertEqual(ms["graphics_overlap"], 3)
        self.assertEqual(ms["outside_graphics"], 2)
        self.assertEqual(ms["gpu_span"], 1)
        self.assertEqual(ms["queued"], 2.5)

    def test_reject_invalid_clock(self):
        self.assertIsNone(split_wait(10, 60, 20, 30, 51, 50))

    def test_matches_across_batches_and_counts_unmatched(self):
        rows = [
            [2, 8, 2000, 3000, 4000], [3, 10, 7, 8, 5000], [6, 1, 1, 5100, 0],
            [1, 10, 7, 1000, 6000], [1, 11, 7, 1000, 6000], [1, 10, 9, 1000, 6000],
            [4, 9, 200, 0, 0], [5, 9, 600, 400, 0], [6, 2, 20000, 7000, 0],
        ]
        result = summarize(rows, 9000)
        self.assertEqual(result["paired"], 1)
        self.assertEqual(result["misses"], {"signal": 2})
        ms = result["ms_per_frame"]
        self.assertEqual(ms["gpu_span"], 0.5)
        self.assertEqual(ms["texture_other"], 0.2)
        self.assertEqual(ms["unmatched"], 5)
        self.assertEqual(ms["wait_total"], 7.5)


if __name__ == "__main__":
    unittest.main()
