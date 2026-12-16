"""Resolution handling from the CLI through the benchmark report."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("bench", ROOT / "scripts/auto-bench.py")
bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bench)


class ResolutionTests(unittest.TestCase):
    def test_sizes_match_the_title_menu(self):
        src = (ROOT / "crates/larp-game/src/settings.rs").read_text()
        menu = re.findall(r'c\("(\d+x\d+)", size\(', src)
        sizes = (ROOT / "scripts/lib/resolutions.txt").read_text().split()
        self.assertEqual(menu, sizes)
        for size in sizes:
            with patch.object(sys, "argv", ["bench", "--resolution", size.upper()]):
                self.assertEqual(bench.parse_args().res, size)

    def test_wide_output_is_not_portwatch_evidence(self):
        args = ["bench", "--preset", "portwatch-rt", "--resolution", "3440x1440", "--portwatch-evidence"]
        with patch.object(sys, "argv", args), contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit):
                bench.parse_args()
            self.assertIn("requires the 4K", err.getvalue())

    def test_last_actual_output_and_render_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "game.log"
            log.write_text("swap chain: presenting to a window width=3840 height=2160 format=28\n"
                           "swap chain: presenting to a window width=3440 height=1440 format=28\n"
                           "FSR: max_render=2288x960 max_upscale=3440x1440\n")
            health = bench.parse_log_health(log)
            self.assertEqual(health["output_size"], "3440x1440")
            self.assertEqual(health["max_render"], "2288x960")

    def test_saved_settings_shortcuts_auto_and_invalid_sizes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / "scripts"
            shutil.copytree(ROOT / "scripts/lib", scripts / "lib")
            run = shutil.copy(ROOT / "scripts/run-linux.sh", scripts)
            (root / "linux.env").write_text("LARP_RESOLUTION=3440X1440\nLARP_OBJECT_DIRECT=1\nLARP_PERF_OVERLAY=simple\nLARP_ANISO_MIN=8\n")
            env = dict(PATH=os.environ["PATH"], HOME=tmp, LARP_HW_TIER="t2", HW_MESA_VERSION="26.3.2")
            def launch(*args):
                return subprocess.run([run, "--print-env", *args], env=env, text=True, capture_output=True)
            profile = launch("--4k-30")
            for setting in ("RESOLUTION=3840x2160", "UPSCALER=fsr", "UPSCALER_SCALE=0.5",
                            "FRAME_RATE=30", "FRAME_GENERATION=off"):
                self.assertIn(f"LARP_{setting}\n", profile.stdout, profile.stderr)
            paced = launch("--4k-30-fg")
            for setting in ("RESOLUTION=3840x2160", "UPSCALER=fsr", "UPSCALER_SCALE=0.5",
                            "FRAME_RATE=30", "FRAME_GENERATION=2x", "FRAME_GENERATOR=fsr", "FSR_SWAPCHAIN=0"):
                self.assertIn(f"LARP_{setting}\n", paced.stdout, paced.stderr)
            saved = launch()
            self.assertNotIn("LARP_FSR_SWAPCHAIN=0\n", saved.stdout)
            self.assertIn("LARP_RESOLUTION=3440x1440\n", saved.stdout, saved.stderr)
            self.assertIn("LARP_OBJECT_DIRECT=1\n", saved.stdout)
            self.assertIn("LARP_PERF_OVERLAY=simple\n", saved.stdout)
            self.assertIn("LARP_ANISO_MIN=8\n", saved.stdout)
            self.assertIn("LARP_ANISO_MIN=16\n", launch("--aniso", "16").stdout)
            self.assertNotIn("LARP_ANISO_MIN=", launch("--aniso", "off").stdout)
            self.assertEqual(launch("--aniso", "32").returncode, 2)
            for args, size in [(("--4k",), "3840x2160"), (("--1440p",), "2560x1440"),
                               (("--resolution", "auto"), "2560x1440"),
                               (("--resolution", "5120X1440", "--", "--4k"), "5120x1440")]:
                self.assertIn(f"LARP_RESOLUTION={size}\n", launch(*args).stdout)
            self.assertEqual(launch("--resolution", "5000x1111").returncode, 2)
