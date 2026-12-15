"""Frame generation status in the launcher and benchmark health report."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from portwatch_log import FG_ACTIVE_RE


class SwapchainTests(unittest.TestCase):
    def test_active(self):
        self.assertRegex("FSR swapchain: active (2x via FfxFrameInterpolationSwapChain)", FG_ACTIVE_RE)
        self.assertRegex("FSR frame generation: context made", FG_ACTIVE_RE)

    def test_available_only(self):
        self.assertNotRegex("FSR swapchain: FfxFrameInterpolationSwapChain initialized", FG_ACTIVE_RE)
        self.assertNotRegex("frame generation off at the start", FG_ACTIVE_RE)
