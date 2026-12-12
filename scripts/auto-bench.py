#!/usr/bin/env python3
"""
Automated hands-free world-entry, static baseline, and 360-degree camera-spin
profiler/benchmark for VODKA Linux + AMD.

Features:
- Creates virtual /dev/uinput Xbox 360 gamepad + keyboard BEFORE Wine launches.
- Shows live on-screen FPS / 1% low / 0.1% low / VRAM overlay (LARP_PERF_OVERLAY=1)
  by default (opt out with --no-overlay).
- Supports PortWatch Lab presets (--preset portwatch-rt, etc.) and FG (--fg 2x).
- Computes avg FPS, 1% low FPS, 0.1% low FPS, median/p95/worst frametimes,
  stability counters, and appends results to $LARP_DATA_LINUX/lab_runs.json.
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import io
import json
import math
import os
import platform
import re
import shutil
import signal
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

FORK_REPO_URL = "https://github.com/Andbal23/RadeonVI"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
# Startup pipeline compilation is over: v0.6.3 logs the first line when the
# startup hold ends; the second is the pre-v0.6.3 wording.
PIPELINES_DRAINED = (
    "pipelines: startup queue drained",
    "pipelines: every queued one is made",
)
# The title's render phases are built (not the end of startup compilation:
# since v0.6.3 menu input is no longer held while bursts compile).
PIPELINES_PHASES = "pipelines: the title's render phases are built"
# How long after the render phases (to start tapping) or after world entry
# (to start the measured window) to wait for the drained line before going on.
DRAIN_WAIT_SECS = 60.0

EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03
SYN_REPORT = 0x00

UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_SET_ABSBIT = 0x40045567
UI_DEV_SETUP = 0x405C5503
UI_ABS_SETUP = 0x401C5504

BUS_USB = 0x03

KEY_ESC = 1
KEY_ENTER = 28
KEY_F9 = 67
KEY_F10 = 68

BTN_SOUTH = 0x130
BTN_EAST = 0x131
BTN_START = 0x13B

ABS_X = 0x00
ABS_Y = 0x01
ABS_RX = 0x03
ABS_RY = 0x04

FPS_RE = re.compile(
    r"(?P<fps>\d+\.\d+)\s+fps,\s+(?P<ms>\d+\.\d+)\s+ms/frame\s+\((?P<prep>\d+\.\d+)\s+ms preparing:.*?\),\s+(?P<draws>\d+)\s+draws/frame;\s+dropped per frame:\s+(?P<dropped>\d+)\s+without a host pipeline\s+\((?P<making>\d+)\s+being made\)"
)
PRESENT_RE = re.compile(
    r"times between presents over \d+ frames:\s+shortest (?P<min>\d+\.\d+) ms, median (?P<med>\d+\.\d+), 95th percentile (?P<p95>\d+\.\d+), 99th (?P<p99>\d+\.\d+), longest (?P<max>\d+\.\d+)"
)
CRITICAL_RE = re.compile(r"ACO ERROR|GPUVM|device[ _](removed|lost|hung)|0x887A0005|sparse residency|unhandled exception|panic!", re.IGNORECASE)


class UInputDevice:
    def __init__(self, name: str, vendor: int, product: int, keys: list[int], abs_axes: list[int]):
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        if keys:
            fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
            for k in keys:
                fcntl.ioctl(self.fd, UI_SET_KEYBIT, k)
        if abs_axes:
            fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_ABS)
            for ax in abs_axes:
                fcntl.ioctl(self.fd, UI_SET_ABSBIT, ax)
                abs_setup = struct.pack("H2x6i", ax, 0, -32768, 32767, 16, 128, 0)
                fcntl.ioctl(self.fd, UI_ABS_SETUP, abs_setup)
        setup = struct.pack("HHHH80sI", BUS_USB, vendor, product, 0x0110, name.encode("utf-8")[:79], 0)
        fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
        fcntl.ioctl(self.fd, UI_DEV_CREATE)

    def emit(self, ev_type: int, code: int, value: int) -> None:
        t = time.time()
        sec = int(t)
        usec = int((t - sec) * 1_000_000)
        os.write(self.fd, struct.pack("llHHi", sec, usec, ev_type, code, value))

    def syn(self) -> None:
        self.emit(EV_SYN, SYN_REPORT, 0)

    def tap_key(self, code: int, hold: float = 0.08) -> None:
        self.emit(EV_KEY, code, 1)
        self.syn()
        time.sleep(hold)
        self.emit(EV_KEY, code, 0)
        self.syn()

    def set_abs(self, code: int, value: int) -> None:
        self.emit(EV_ABS, code, value)
        self.syn()

    def close(self) -> None:
        if self.fd >= 0:
            try:
                fcntl.ioctl(self.fd, UI_DEV_DESTROY)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = -1


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="VODKA Linux+AMD automated world-entry, 1%/0.1% low & PortWatch Lab benchmark")
    p.add_argument(
        "--preset",
        default="custom",
        choices=["custom", "portwatch-rt", "4k-hdr-balanced", "4k-hdr-fg", "1440p-hdr-quality"],
        help="Apply a standard benchmark preset",
    )
    res = p.add_mutually_exclusive_group()
    res.add_argument("--4k", dest="res", action="store_const", const="--4k")
    res.add_argument("--1440p", dest="res", action="store_const", const="--1440p")
    hdr = p.add_mutually_exclusive_group()
    hdr.add_argument("--hdr", dest="hdr", action="store_const", const="--hdr")
    hdr.add_argument("--sdr", dest="hdr", action="store_const", const="--sdr")
    p.add_argument("--profile", action="store_true", help="Enable LARP_CARD_TIMES=1 GPU breakdown")
    p.add_argument("--no-overlay", action="store_true", help="Hide the live on-screen FPS/1%%/0.1%% overlay")
    p.add_argument("--capture-screenshots", action="store_true", help="Capture full-res 4K screenshots via LARP_CAPTURE during static & spin")
    p.add_argument("--portwatch-evidence", action="store_true", help="Record at least 60 seconds of in-world, per-frame MangoHud telemetry and 4K screenshots")
    p.add_argument("--fps-cap", type=int, default=60, help="Frame-rate cap (default: 60)")
    p.add_argument("--upscaler", default=None, choices=["off", "fsr", "xess", "dlss"])
    p.add_argument("--mode", default=None, choices=["native", "ultra quality", "quality", "balanced", "performance", "ultra performance"])
    p.add_argument("--fg", default=None, choices=["off", "2x"], help="Frame generation override")
    p.add_argument("--spin-secs", type=int, default=20, help="Duration of 360° camera-spin phase")
    p.add_argument("--settle-secs", type=int, default=12, help="Duration of static baseline phase")
    p.add_argument("--timeout", type=int, default=900, help="Max wait for pipelines + world entry (s)")
    p.add_argument("--log", default="/tmp/vodka_autobench.log", help="Log output path")
    p.add_argument("--report", default="/tmp/vodka_autobench_report.json", help="JSON report output path")
    p.set_defaults(res=None, hdr=None)
    args = p.parse_args()

    preset_defaults = {
        "custom": ("--4k", "--hdr", "fsr", "balanced", "off"),
        "portwatch-rt": ("--4k", "--hdr", "fsr", "quality", "off"),
        "4k-hdr-balanced": ("--4k", "--hdr", "fsr", "balanced", "off"),
        "4k-hdr-fg": ("--4k", "--hdr", "fsr", "balanced", "2x"),
        "1440p-hdr-quality": ("--1440p", "--hdr", "fsr", "quality", "off"),
    }[args.preset]
    if args.res is None:
        args.res = preset_defaults[0]
    if args.hdr is None:
        args.hdr = preset_defaults[1]
    if args.upscaler is None:
        args.upscaler = preset_defaults[2]
    if args.mode is None:
        args.mode = preset_defaults[3]
    if args.fg is None:
        args.fg = preset_defaults[4]
    if args.preset == "portwatch-rt":
        args.capture_screenshots = True
    if args.portwatch_evidence:
        if (args.preset, args.res, args.hdr, args.upscaler, args.mode, args.fg) != (
            "portwatch-rt", "--4k", "--hdr", "fsr", "quality", "off"
        ) or args.no_overlay:
            p.error("--portwatch-evidence requires the 4K HDR10 portwatch-rt defaults and an overlay")
        if not shutil.which("mangohud"):
            p.error("--portwatch-evidence requires MangoHud")
        args.settle_secs = max(args.settle_secs, 70 - args.spin_secs)
    return args


def scale_for_mode(mode: str) -> str:
    return {
        "native": "1.0",
        "ultra quality": "0.77",
        "quality": "0.6666667",
        "balanced": "0.58",
        "performance": "0.5",
        "ultra performance": "0.33333334",
    }[mode]


def ms_to_fps(ms: float | None) -> float | None:
    if ms is None or ms <= 0:
        return None
    return round(1000.0 / ms, 2)


def summarize_phase(lines: list[str]) -> dict:
    fps_vals, ms_vals, prep_vals, draws_vals, dropped_vals, making_vals = [], [], [], [], [], []
    med_vals, p95_vals, p99_vals, max_vals = [], [], [], []
    card_times = []
    for raw_line in lines:
        line = ANSI_RE.sub("", raw_line)
        if m := FPS_RE.search(line):
            draws = int(m.group("draws"))
            if draws >= 500:
                fps_vals.append(float(m.group("fps")))
                ms_vals.append(float(m.group("ms")))
                prep_vals.append(float(m.group("prep")))
                draws_vals.append(draws)
                dropped_vals.append(int(m.group("dropped")))
                making_vals.append(int(m.group("making")))
        if m := PRESENT_RE.search(line):
            med_vals.append(float(m.group("med")))
            p95_vals.append(float(m.group("p95")))
            p99_vals.append(float(m.group("p99")))
            max_vals.append(float(m.group("max")))
        if "LARP_CARD_TIMES" in line:
            card_times.append(line.strip())
    avg = lambda xs: round(sum(xs) / len(xs), 2) if xs else None
    med_ms = avg(med_vals)
    p95_ms = max(p95_vals) if p95_vals else None
    p99_ms = max(p99_vals) if p99_vals else None
    worst_ms = max(max_vals) if max_vals else None
    return {
        "samples": len(fps_vals),
        "avg_fps": avg(fps_vals),
        "min_fps": min(fps_vals) if fps_vals else None,
        "max_fps": max(fps_vals) if fps_vals else None,
        "median_fps": ms_to_fps(med_ms),
        "p95_fps": ms_to_fps(p95_ms),
        "p1_low_fps": ms_to_fps(p99_ms),
        "p01_low_fps": ms_to_fps(worst_ms),
        "avg_ms": avg(ms_vals),
        "avg_prep_ms": avg(prep_vals),
        "avg_draws": round(sum(draws_vals) / len(draws_vals)) if draws_vals else None,
        "max_dropped_no_pipe": max(dropped_vals) if dropped_vals else None,
        "max_making": max(making_vals) if making_vals else None,
        "median_present_ms": med_ms,
        "p95_present_ms": p95_ms,
        "p99_present_ms": p99_ms,
        "worst_present_ms": worst_ms,
        "card_times": card_times[-8:],
    }


def _read_env_key(root: Path, key: str) -> str:
    if key in os.environ and os.environ[key]:
        return os.environ[key]
    env_file = root / "linux.env"
    if env_file.exists():
        for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            s = raw.strip()
            if s.startswith("export "):
                s = s[7:].strip()
            if s.startswith(f"{key}="):
                return s.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _detect_git_meta(root: Path) -> dict[str, str]:
    commit = ""
    branch = ""
    try:
        commit = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
        ).stdout.strip()
        branch = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
        ).stdout.strip()
    except Exception:
        pass
    return {"repo_url": FORK_REPO_URL, "git_commit": commit, "git_branch": branch}


def detect_hardware(root: Path | None = None, log_health: dict | None = None) -> dict:
    cpu = "Unknown CPU"
    try:
        for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    ram_gb = 0
    try:
        for line in Path("/proc/meminfo").read_text(errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                kb = int(line.split()[1])
                ram_gb = round(kb / (1024 * 1024))
                break
    except OSError:
        pass
    vram_gb = 0
    for p in sorted(Path("/sys/class/drm").glob("card*/device/mem_info_vram_total")):
        try:
            b = int(p.read_text().strip())
            if b > 0:
                vram_gb = round(b / (1024**3))
                break
        except Exception:
            pass
    gpu = "AMD Radeon GPU"
    driver = ""
    try:
        vk_env = os.environ.copy()
        if root is not None:
            mesa_icd = _read_env_key(root, "MESA_ICD")
            if mesa_icd and Path(mesa_icd).is_file():
                vk_env["VK_DRIVER_FILES"] = mesa_icd
        vk_out = subprocess.run(["vulkaninfo", "--summary"], capture_output=True, text=True, timeout=4, env=vk_env).stdout
        cur_dev = ""
        cur_drv = ""
        cur_info = ""
        for line in vk_out.splitlines():
            s = line.strip()
            if s.startswith("deviceName"):
                cur_dev = s.split("=", 1)[1].strip()
                cur_drv = ""
                cur_info = ""
            elif s.startswith("driverName"):
                cur_drv = s.split("=", 1)[1].strip()
            elif s.startswith("driverInfo"):
                cur_info = s.split("=", 1)[1].strip()
                if cur_drv.lower() == "radv" or "radeon" in cur_dev.lower() or "amd" in cur_dev.lower():
                    if cur_dev:
                        gpu = cur_dev
                    driver = f"{cur_drv} ({cur_info})" if cur_drv and cur_info else (cur_info or cur_drv)
                    break
    except Exception:
        pass
    if gpu == "AMD Radeon GPU":
        try:
            out = subprocess.run(["lspci"], capture_output=True, text=True, timeout=3).stdout
            for line in out.splitlines():
                if "VGA compatible controller" in line or "Display controller" in line:
                    if "AMD" in line or "ATI" in line or "Radeon" in line:
                        gpu = line.split(":", 2)[-1].strip()
                        break
        except Exception:
            pass
    if log_health and log_health.get("radv_driver"):
        radv_ver = log_health["radv_driver"].split()[-1]
        if not driver:
            driver = log_health["radv_driver"]
        elif radv_ver not in driver:
            driver = f"{log_health['radv_driver']} (vulkaninfo: {driver})"

    os_name = "Linux"
    try:
        for line in Path("/etc/os-release").read_text(errors="replace").splitlines():
            if line.startswith("PRETTY_NAME="):
                os_name = line.split("=", 1)[1].strip().strip('"')
                break
    except OSError:
        pass

    kernel = platform.release() or "unknown"
    proton = "unknown"
    if root is not None:
        pdir = _read_env_key(root, "PROTON_DIR")
        if pdir:
            proton = Path(os.path.expandvars(os.path.expanduser(pdir))).name
        else:
            compat = Path.home() / ".local" / "share" / "Steam" / "compatibilitytools.d"
            for cand in sorted(compat.glob("GE-Proton*")):
                if (cand / "files" / "bin" / "wine").is_file():
                    proton = cand.name
                    break

    vkd3d = (log_health or {}).get("vkd3d_version") or (
        "custom-vkd3d" if (root is not None and _read_env_key(root, "VKD3D_DLL_DIR")) else "proton-builtin"
    )

    if os.environ.get("WAYLAND_DISPLAY"):
        session = "Wayland"
    elif os.environ.get("DISPLAY"):
        session = "X11"
    else:
        session = "Headless"
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").strip()
    display_session = f"{session} ({desktop})" if desktop else session

    return {
        "gpu": gpu,
        "vram_gb": vram_gb,
        "driver": driver or "Mesa RADV",
        "cpu": cpu,
        "ram_gb": ram_gb,
        "os": os_name,
        "kernel": kernel,
        "proton": proton,
        "vkd3d": vkd3d,
        "display_session": display_session,
    }


def parse_log_health(log_path: Path) -> dict:
    raw_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    text = ANSI_RE.sub("", raw_text)
    lines = text.splitlines()
    critical = sum(1 for l in lines if CRITICAL_RE.search(l))
    untrans = sum(1 for l in lines if "shader: does not translate" in l)
    quad_miss = sum(1 for l in lines if "quad mask variant: none" in l)
    hdr_active = any("swap chain: HDR10" in l for l in lines)
    fg_active = any("FSR frame generation: context made" in l for l in lines)
    build_id = "vodka-linux-amd"
    for l in lines:
        if m := re.search(r'build="([^"]+)"', l):
            build_id = m.group(1).rstrip(";")
            break
        if m := re.search(r"(VODKA-BUILD-ID:[^;\"\s]+)", l):
            build_id = m.group(1).rstrip(";")
            break
    mip_bias = next((l.split("LARP_MIP_BIAS:", 1)[1].strip() for l in lines if "LARP_MIP_BIAS:" in l), "")
    vkd3d_version = ""
    radv_driver = ""
    for l in lines:
        if not vkd3d_version:
            if m := re.search(r"vkd3d-proton\s*-\s*build:\s*([^\r\n]+?)\.?\s*$", l):
                vkd3d_version = m.group(1).strip()
        if not radv_driver:
            if m := re.search(r"Found device:.*?\((radv\s+[^)]+)\)", l, re.IGNORECASE):
                radv_driver = m.group(1).strip()
        if vkd3d_version and radv_driver:
            break
    return {
        "critical_errors": critical,
        "untranslated_shaders": untrans,
        "quad_mask_missing": quad_miss,
        "hdr_active": hdr_active,
        "fg_active": fg_active,
        "build_id": build_id,
        "mip_bias": mip_bias,
        "vkd3d_version": vkd3d_version,
        "radv_driver": radv_driver,
    }


def resolve_data_dir(root: Path) -> Path:
    data_dir = Path(os.environ.get("LARP_DATA_LINUX", Path.home() / ".local" / "share" / "vodka-linux-amd" / "data"))
    env_file = root / "linux.env"
    if "LARP_DATA_LINUX" not in os.environ and env_file.exists():
        for raw in env_file.read_text(errors="replace").splitlines():
            s = raw.strip()
            if s.startswith("LARP_DATA_LINUX="):
                val = s.split("=", 1)[1].strip().strip('"').strip("'")
                data_dir = Path(os.path.expandvars(os.path.expanduser(val)))
                break
    return data_dir


def append_lab_run(root: Path, run_record: dict) -> Path:
    data_dir = resolve_data_dir(root)
    data_dir.mkdir(parents=True, exist_ok=True)
    lab_path = data_dir / "lab_runs.json"
    runs: list[dict] = []
    if lab_path.exists():
        try:
            loaded = json.loads(lab_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                runs = loaded
        except Exception:
            runs = []
    runs.insert(0, run_record)
    lab_path.write_text(json.dumps(runs[:50], indent=2), encoding="utf-8")
    return lab_path


def update_status_fps(overall: dict, path_label: str) -> None:
    """Record the latest run in the local progress file
    ($XDG_STATE_HOME/vodka-linux-amd/milestones.json).
    Best effort: never fails the benchmark."""
    state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    path = state_home / "vodka-linux-amd" / "milestones.json"
    try:
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        fps = state.setdefault("fps", {})

        def fmt(v):
            return None if v is None else f"{v:.1f}"

        fps["latest"] = fmt(overall.get("avg_fps"))
        fps["latest_low1"] = fmt(overall.get("p1_low_fps"))
        fps["latest_low01"] = fmt(overall.get("p01_low_fps"))
        fps["latest_path"] = path_label
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except (OSError, ValueError) as e:
        print(f"warning: could not update status file {path}: {e}", file=sys.stderr)


def mango_frames(path: Path, world_offset: int = 0, dest: Path | None = None) -> dict:
    header_bytes = bytearray()
    with path.open("rb") as fh:
        for line in iter(fh.readline, b""):
            header_bytes.extend(line)
            header = next(csv.reader([line.decode("utf-8", errors="replace")]))
            if {"frametime", "elapsed"} <= set(header):
                break
        else:
            return {}
        if world_offset > fh.tell():
            fh.seek(world_offset - 1)
            if fh.read(1) != b"\n":
                fh.readline()
        payload = fh.read()
    # MangoHud flushes completed rows as it writes them. Omit a trailing
    # partial row if the game exited while it was writing.
    payload = payload[:payload.rfind(b"\n") + 1]
    rows = csv.reader(io.StringIO(payload.decode("utf-8", errors="replace")))
    frametime, elapsed = header.index("frametime"), header.index("elapsed")
    samples = []
    for row in rows:
        try:
            ms, ns = float(row[frametime]), int(row[elapsed])
        except (ValueError, IndexError):
            continue
        if ms > 0 and math.isfinite(ms) and ns >= 0:
            samples.append((ns, ms))
    if not samples:
        return {}
    duration = (samples[-1][0] - samples[0][0]) / 1e9
    if duration < 60:
        return {}
    slowest = sorted((ms for _, ms in samples), reverse=True)
    avg_ms = statistics.fmean(slowest)
    if dest is not None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(header_bytes + payload)
    return {
        "duration_secs": round(duration, 3),
        "frames": len(samples),
        "avg_fps": round(1000 / avg_ms, 2),
        "avg_ms": round(avg_ms, 2),
        "p1_low_fps": round(1000 / statistics.fmean(slowest[:math.ceil(len(slowest) * .01)]), 2),
        "p01_low_fps": round(1000 / statistics.fmean(slowest[:math.ceil(len(slowest) * .001)]), 2),
    }


def main() -> int:
    args = parse_args()
    root = Path(__file__).resolve().parent.parent
    run_sh = root / "scripts" / "run-linux.sh"
    log_path = Path(args.log)
    log_path.write_text("", encoding="utf-8")

    pad = UInputDevice(
        "Microsoft X-Box 360 pad",
        0x045E,
        0x028E,
        [BTN_SOUTH, BTN_EAST, BTN_START],
        [ABS_X, ABS_Y, ABS_RX, ABS_RY],
    )
    kbd = UInputDevice("VODKA AutoBench Keyboard", 0x1234, 0x5678, [KEY_ESC, KEY_ENTER, KEY_F9, KEY_F10], [])

    env = os.environ.copy()
    # World entry and frame statistics are reported at info level.
    env.setdefault("LARP_LOG", "info")
    env["LARP_FRAME_RATE"] = str(args.fps_cap)
    env["LARP_UPSCALER"] = args.upscaler
    env["LARP_UPSCALER_SCALE"] = scale_for_mode(args.mode)
    env["LARP_FRAME_GENERATION"] = args.fg
    if args.fg != "off":
        env.setdefault("LARP_FRAME_GENERATOR", "fsr")
    if not args.no_overlay:
        env.setdefault("LARP_PERF_OVERLAY", "1")
    if args.preset == "portwatch-rt":
        env["LARP_D3D12_DRED"] = "0"

    cap_dir: Path | None = None
    if args.capture_screenshots:
        cap_dir = Path(tempfile.mkdtemp(prefix="vodka_cap_", dir="/tmp"))
        env["LARP_CAPTURE"] = "Z:" + str(cap_dir).replace("/", "\\")
        env["LARP_CAPTURE_FULLRES"] = "1"
        env["LARP_CAPTURE_ON_DEMAND"] = "1"

    cmd = [str(run_sh), args.res, args.hdr, "--log", str(log_path)]
    if args.profile:
        cmd.append("--card-times")

    mango_tmp = None
    mango_world_offsets = {}
    if args.portwatch_evidence:
        mango_tmp = tempfile.TemporaryDirectory(prefix="vodka_mango_")
        mango_dir = Path(mango_tmp.name)
        config = mango_dir / "MangoHud.conf"
        config.write_text(
            (root / "config" / "mangohud.conf").read_text(encoding="utf-8")
            + f"\noutput_folder={mango_dir}\nautostart_log=1\nlog_interval=0\n",
            encoding="utf-8",
        )
        env.pop("MANGOHUD_CONFIG", None)
        env["MANGOHUD_CONFIGFILE"] = str(config)
        env["LARP_CAPTURE_SCENE"] = "0"
        env["LARP_PERF_OVERLAY"] = "1"
        cmd.append("--hud")

    started_at = int(time.time())
    print(f"==> Starting auto-bench (preset={args.preset}): {' '.join(cmd)}")
    proc = subprocess.Popen(cmd, env=env, start_new_session=True)

    static_lines: list[str] = []
    spin_lines: list[str] = []
    pipelines_ready = False
    pipelines_drained = False
    phases_built_at: float | None = None
    in_world = False
    last_status = time.monotonic()
    last_tap = 0.0
    pos = 0
    phase = "boot"
    phase_start = time.monotonic()
    start = phase_start
    exit_code = 0
    static_cap_done = False
    spin_cap_done = False

    try:
        while True:
            if proc.poll() is not None:
                exit_code = proc.returncode or 0
                print(f"==> Game exited early with code {exit_code}")
                break

            now = time.monotonic()
            if phase == "boot" and now - start > args.timeout:
                print(f"==> Timeout ({args.timeout}s) waiting for world entry")
                break

            if log_path.exists():
                with log_path.open("r", encoding="utf-8", errors="replace") as f:
                    f.seek(pos)
                    chunk = f.read()
                    pos = f.tell()
            else:
                chunk = ""

            for line in chunk.splitlines():
                if not pipelines_drained and any(s in line for s in PIPELINES_DRAINED):
                    pipelines_drained = True
                    print(f"[{now - start:6.1f}s] Startup pipeline queue drained.")
                if phases_built_at is None and PIPELINES_PHASES in line:
                    phases_built_at = now
                if m := FPS_RE.search(line):
                    draws = int(m.group("draws"))
                    if draws >= 1000 and not in_world:
                        in_world = True
                        # The measured window starts once startup compilation
                        # is over, so its bursts stay out of the 1%/0.1% lows.
                        phase = "warm"
                        phase_start = now
                        print(f"[{now - start:6.1f}s] Entered world ({draws} draws/frame).")
                if phase == "static":
                    static_lines.append(line)
                elif phase == "spin":
                    spin_lines.append(line)

            if not pipelines_ready and (
                pipelines_drained
                or (phases_built_at is not None and now - phases_built_at >= DRAIN_WAIT_SECS)
            ):
                pipelines_ready = True
                print(f"[{now - start:6.1f}s] Pipelines ready; tapping A/Enter to enter world...")

            if phase == "warm" and (pipelines_drained or now - phase_start >= DRAIN_WAIT_SECS):
                if mango_tmp:
                    mango_world_offsets = {p: p.stat().st_size for p in mango_dir.glob("*.csv")}
                if not pipelines_drained:
                    print(f"[{now - start:6.1f}s] No drained line {DRAIN_WAIT_SECS:.0f}s after world entry; measuring anyway.")
                phase = "static"
                phase_start = now
                print(f"[{now - start:6.1f}s] Starting {args.settle_secs}s static baseline...")

            if pipelines_ready and not in_world and now - last_tap >= 2.5:
                pad.tap_key(BTN_SOUTH, 0.1)
                kbd.tap_key(KEY_ENTER, 0.1)
                last_tap = now

            if phase == "boot" and now - last_status >= 15.0:
                print(f"[{now - start:6.1f}s] Waiting (pipelines_ready={pipelines_ready}, in_world={in_world})...")
                last_status = now
            elif phase == "static":
                if cap_dir and not static_cap_done and now - phase_start >= args.settle_secs / 2.0:
                    (cap_dir / "now").touch()
                    static_cap_done = True
                    print(f"[{now - start:6.1f}s] Triggered static 4K screenshot capture...")
                if now - phase_start >= args.settle_secs:
                    phase = "spin"
                    phase_start = now
                    print(f"[{now - start:6.1f}s] Starting {args.spin_secs}s 360° camera-spin phase (ABS_RX=22000)...")
                    for step in (6000, 14000, 22000):
                        pad.set_abs(ABS_RX, step)
                        time.sleep(0.05)
            elif phase == "spin":
                if cap_dir and not spin_cap_done and now - phase_start >= args.spin_secs / 2.0:
                    (cap_dir / "now").touch()
                    spin_cap_done = True
                    print(f"[{now - start:6.1f}s] Triggered camera-spin 4K screenshot capture...")
                if now - phase_start >= args.spin_secs:
                    pad.set_abs(ABS_RX, 0)
                    print(f"[{now - start:6.1f}s] Camera-spin complete.")
                    break
                pad.set_abs(ABS_RX, 22000)

            time.sleep(0.25)
    finally:
        pad.set_abs(ABS_RX, 0)
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=8)
            except Exception:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except Exception:
                    pass
        pad.close()
        kbd.close()

    ended_at = int(time.time())
    run_id = f"lab-{ended_at}-{uuid.uuid4().hex[:6]}"
    saved_shots: list[str] = []
    shot_dir = resolve_data_dir(root) / "screenshots" / run_id
    if cap_dir and cap_dir.exists():
        pngs = sorted(cap_dir.glob("frame-*.png"))
        if args.portwatch_evidence:
            valid_pngs = []
            dimensions = struct.pack(">II", 3840, 2160)
            for path in pngs:
                with path.open("rb") as fh:
                    header = fh.read(24)
                if header[:8] == b"\x89PNG\r\n\x1a\n" and header[16:24] == dimensions:
                    valid_pngs.append(path)
            pngs = valid_pngs
        if pngs:
            shot_dir.mkdir(parents=True, exist_ok=True)
            for p in pngs:
                dst = shot_dir / p.name
                shutil.copy2(p, dst)
                saved_shots.append(str(dst))
        shutil.rmtree(cap_dir, ignore_errors=True)

    mango = {}
    if mango_tmp:
        for csv_path in sorted(mango_dir.glob("*.csv")):
            dest = shot_dir / "mangohud-frames.csv"
            if mango := mango_frames(csv_path, mango_world_offsets.get(csv_path, 0), dest):
                mango["path"] = str(dest)
                break
        mango_tmp.cleanup()

    static_sum = summarize_phase(static_lines)
    spin_sum = summarize_phase(spin_lines)
    health = parse_log_health(log_path)
    hw = detect_hardware(root=root, log_health=health)
    git_meta = _detect_git_meta(root)

    # Combined performance summary across static + spin
    all_lines = static_lines + spin_lines
    overall = summarize_phase(all_lines)
    report = {
        "run_id": run_id,
        "preset": args.preset,
        "repo_url": git_meta["repo_url"],
        "git_commit": git_meta["git_commit"],
        "git_branch": git_meta["git_branch"],
        "res": args.res,
        "hdr": args.hdr,
        "upscaler": args.upscaler,
        "mode": args.mode,
        "fg": args.fg,
        "fps_cap": args.fps_cap,
        "overlay": not args.no_overlay,
        "in_world": in_world,
        "screenshots": saved_shots,
        "hardware": hw,
        "health": health,
        "mangohud": mango,
        "overall": overall,
        "static": static_sum,
        "spin": spin_sum,
    }
    Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")

    evidence_ok = not args.portwatch_evidence or bool(
        mango and saved_shots and health["hdr_active"] and not health["fg_active"]
        and not health["critical_errors"] and not health["untranslated_shaders"]
        and static_sum["samples"] and spin_sum["samples"] and exit_code == 0
    )
    if not evidence_ok:
        print("error: PortWatch evidence requires a clean HDR10 run, 4K screenshots and at least 60 seconds of MangoHud frames", file=sys.stderr)
    if in_world and evidence_ok:
        performance = mango or overall
        lab_log = log_path
        if args.portwatch_evidence:
            lab_log = shot_dir / "play.log"
            shutil.copy2(log_path, lab_log)
        lab_record = {
            "id": run_id,
            "started_at": started_at,
            "ended_at": ended_at,
            "preset": args.preset,
            "layer_version": health["build_id"],
            "repo_url": git_meta["repo_url"],
            "git_commit": git_meta["git_commit"],
            "git_branch": git_meta["git_branch"],
            "hardware": hw,
            "settings_summary": {
                "console": "series-x",
                "resolution": "4K (3840x2160)" if args.res == "--4k" else "1440p (2560x1440)",
                "display": "HDR10" if health["hdr_active"] else "SDR",
                "upscaler": f"{args.upscaler.upper()} {args.mode.title()}",
                "frame_gen": "FSR 3.1.6 (2x)" if args.fg != "off" else "Off",
                "ray_tracing": "HW-RT",
            },
            "performance": {
                "source": "mangohud-frames" if mango else "vodka-autobench",
                "session_duration_secs": mango.get("duration_secs", ended_at - started_at),
                "avg_fps": performance["avg_fps"],
                "p1_low_fps": performance["p1_low_fps"],
                "p01_low_fps": performance["p01_low_fps"],
                "min_fps": overall["min_fps"],
                "max_fps": overall["max_fps"],
                "avg_frametime_ms": performance["avg_ms"],
                "cpu_submit_ms": overall["avg_prep_ms"],
                "avg_draws_per_frame": overall["avg_draws"],
                "static": static_sum,
                "spin": spin_sum,
            },
            "stability": {
                "exit_code": exit_code,
                "critical_errors": health["critical_errors"],
                "untranslated_shaders": health["untranslated_shaders"],
                "quad_mask_missing": health["quad_mask_missing"],
            },
            "attachments": {
                "screenshots": saved_shots,
                "has_4k_evidence": len(saved_shots) > 0,
            },
            "log_path": str(lab_log),
        }
        if mango:
            lab_record["attachments"]["mangohud"] = mango
        update_status_fps(performance, os.environ.get("VODKA_BACKEND", "wine+vkd3d"))
        # Experiment harnesses set VODKA_LAB_RECORD=0 so A/B runs do not push the
        # user's real PortWatch runs out of the 50-entry history.
        if os.environ.get("VODKA_LAB_RECORD", "1") != "0":
            lab_path = append_lab_run(root, lab_record)
            print(f"==> Saved Lab Run {run_id} to {lab_path}")
        else:
            print(f"==> Lab run {run_id} not recorded (VODKA_LAB_RECORD=0)")

    print("==> Auto-Bench Report:")
    print(json.dumps(report, indent=2))
    return 0 if in_world and evidence_ok else 1


if __name__ == "__main__":
    sys.exit(main())
