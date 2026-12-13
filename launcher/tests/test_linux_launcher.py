"""Run under Xvfb. No user settings, external processes or game files are used."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from launcher import vodka_launcher as ui


class LauncherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ui.Adw.init()
        cls.app = ui.Adw.Application(application_id="org.example.RadeonVITest",
                                     flags=ui.Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.env = root / "linux.env"
        self.env.write_text("export LARP_RESOLUTION=3440x1440\nLARP_HDR=0\n")
        patches = [
            patch.multiple(ui, LINUX_ENV_PATH=self.env, USER_ENV_PATH=root / "user.env",
                           DEFAULT_DATA_DIR=root / "game", DEFAULT_LOG_PATH=root / "log"),
            patch.object(ui.VodkaLauncherWindow, "_refresh_checks"),
            patch.object(ui.GLib, "timeout_add"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.win = ui.VodkaLauncherWindow(self.app)
        self.addCleanup(self.win.destroy)
        self.win._show_checks({"res": "3840x2160", "rebar": "1"}, True, "Ready")

    def test_graphics_preview_and_save(self):
        w = self.win
        self.assertIn("2288 × 960", w.res_row.get_subtitle())
        w._set_combo_value(w.res_row, w.res_opts, "5120x1440")
        self.assertIn("3408 × 960", w.res_row.get_subtitle())
        w._save_display(None)
        self.assertIn("export LARP_RESOLUTION=5120x1440", self.env.read_text())
        w._apply_fsr(None, "quality")
        self.assertEqual(w._get_combo_value(w.aniso_row, w.aniso_opts), "off")
        w._set_combo_value(w.aniso_row, w.aniso_opts, "16")
        w.direct_switch.set_active(True)
        self.assertFalse(w._settings_ini_path().exists())
        w._on_save_graphics(None)
        self.assertEqual(ui.parse_settings_ini(w._settings_ini_path())["upscaler_sharpening"], "0.2")
        self.assertEqual(ui.effective_env()["LARP_MIP_BIAS"], "auto-soft")
        self.assertEqual(ui.effective_env()["LARP_ANISO_MIN"], "16")
        self.assertEqual(ui.effective_env()["LARP_OBJECT_DIRECT"], "1")

    def test_auto_overrides_saved_size_for_play_and_bench(self):
        w = self.win
        w.res_row.set_selected(0)
        with patch.object(w, "_on_run_lab_preset") as bench:
            w._on_launch_action(None, ["__bench__"])
            self.assertEqual(bench.call_args.args[1][:3], ["--resolution", "3840x2160", "--sdr"])
        with patch.object(ui.subprocess, "Popen") as run:
            w._on_launch_action(None, [])
            self.assertEqual(run.call_args.args[0][1:4], ["--sdr", "--resolution", "auto"])

    def test_paths_with_quotes_and_spaces(self):
        value = "/tmp/Rock 'n' Roll #1"
        ui.save_env_file(self.env, {"GAME_DIR": value})
        self.assertEqual(ui.effective_env()["GAME_DIR"], value)
