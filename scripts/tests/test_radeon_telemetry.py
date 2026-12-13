"""Offline checks for the optional amdgpu counters in A/B reports."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import portwatch_log as pw


class RadeonTelemetryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.device = Path(tmp.name)
        self.hwmon = self.device / "hwmon/hwmon4"
        self.hwmon.mkdir(parents=True)

    def test_optional_readings_by_label_and_units(self):
        (self.device / "mem_busy_percent").write_text("71")
        for path, value in {
            "temp2_label": "mem", "temp2_input": "73100",
            "temp4_label": "junction", "temp4_input": "85600",
            "freq3_label": "mclk", "freq3_input": "1990000000",
            "power1_average": "212300000", "power1_input": "215000000",
        }.items():
            (self.hwmon / path).write_text(value)
        sample = pw.GpuSampler(self.device).sample()
        self.assertEqual(sample, {
            "mem_temp_c": 73.1, "junction_c": 85.6, "mclk_mhz": 1990,
            "mem_busy_pct": 71, "power_w": 212.3,
        })

    def test_missing_and_invalid_readings_do_not_become_zero(self):
        (self.device / "mem_busy_percent").write_text("255")
        (self.hwmon / "power1_average").write_text("unavailable")
        gpu = pw.GpuSampler(self.device)
        self.assertEqual(gpu.sample(), {})
        (self.hwmon / "power1_input").write_text("130000000")
        self.assertEqual(gpu.sample(), {"power_w": 130.0})

    def test_only_measured_window_contributes(self):
        samples = [
            {"t": 1, "power_w": 40, "junction_c": 99},
            {"t": 2, "power_w": 200, "junction_c": 82, "mem_busy_pct": 80},
            {"t": 3, "power_w": 220, "junction_c": 85, "mclk_mhz": 1994},
        ]
        self.assertEqual(pw.summarize_samples(samples, 2, 3), {
            "samples": 2, "power_mean_w": 210, "junction_max_c": 85,
            "mem_busy_mean_pct": 80, "mclk_mean_mhz": 1994,
        })
