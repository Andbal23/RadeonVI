#!/usr/bin/env python3
"""A/B benchmark harness for vodka-linux-amd layer experiments.

Runs `scripts/auto-bench.py` several times for one configuration (an env-var
set), aggregates avg FPS / 1% low / 0.1% low (overall, static, spin) plus the
LARP_CARD_TIMES queue counters when profiling, and compares configurations
with a simple noise test (|delta| > 2 x combined standard error).

Experiment runs are not added to the PortWatch Lab history
(VODKA_LAB_RECORD=0), so real runs are never pushed out of lab_runs.json.

Examples:
  scripts/ab-bench.py run --label base --runs 3 --preset portwatch-rt
  scripts/ab-bench.py run --label ntsync --runs 3 --preset portwatch-rt --env PROTON_USE_NTSYNC=1
  scripts/ab-bench.py compare base ntsync
  scripts/ab-bench.py list
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "vodka-linux-amd" / "ab-bench"

METRICS = ["avg_fps", "p1_low_fps", "p01_low_fps", "avg_ms", "avg_prep_ms"]
PHASES = ["overall", "static", "spin"]

ANSI = re.compile(r"\x1b\[[0-9;]*m")
CARD_RES = {
    "gfx_queue_ms": re.compile(r"graphics queue ([\d.]+) ms in \d+ kinds"),
    "compute_queue_ms": re.compile(r"compute queue ([\d.]+) ms in \d+ kinds"),
    "between_lists_ms": re.compile(r"the longest stretch in ms\): between lists ([\d.]+) \("),
    "copy_wait_ms": re.compile(r"between lists: a submission sent and not begun, behind a wait for the copy queue ([\d.]+) \("),
    "ecl_cpu_ms": re.compile(r"its calls as ms inside \(calls a frame, the longest in ms\): ExecuteCommandLists ([\d.]+) \("),
}


def card_counters(log_text: str, last: int = 3) -> dict[str, float]:
    """Mean of each LARP_CARD_TIMES counter over the last `last` report blocks
    of the game log (the run ends in the world, so these are in-world frames)."""
    found: dict[str, list[float]] = {k: [] for k in CARD_RES}
    for raw in log_text.splitlines():
        if "LARP_CARD_TIMES" not in raw:
            continue
        line = ANSI.sub("", raw)
        for key, rx in CARD_RES.items():
            if m := rx.search(line):
                found[key].append(float(m.group(1)))
    return {k: statistics.fmean(v[-last:]) for k, v in found.items() if v}


def run_once(args: argparse.Namespace, env: dict[str, str], out_dir: Path, idx: int) -> dict | None:
    report = out_dir / f"run{idx}.json"
    log = out_dir / f"run{idx}.log"
    cmd = [sys.executable, "-u", str(ROOT / "scripts" / "auto-bench.py"), "--preset", args.preset,
           "--settle-secs", str(args.settle_secs), "--spin-secs", str(args.spin_secs), "--timeout", str(args.timeout),
           "--log", str(log), "--report", str(report)]
    if args.profile:
        cmd.append("--profile")
    if args.no_overlay:
        cmd.append("--no-overlay")
    print(f"  run {idx + 1}/{args.runs}: {' '.join(cmd[2:4])} ...", flush=True)
    with (out_dir / f"run{idx}.out").open("w") as fh:
        rc = subprocess.call(cmd, env=env, stdout=fh, stderr=subprocess.STDOUT)
    if not report.exists():
        print(f"  run {idx + 1}: no report (exit {rc})")
        return None
    r = json.loads(report.read_text())
    res = {ph: {m: (r.get(ph) or {}).get(m) for m in METRICS} for ph in PHASES}
    res["health"] = r.get("health", {})
    res["card"] = card_counters(log.read_text(errors="replace")) if args.profile and log.exists() else {}
    ok = r.get("overall", {}).get("avg_fps") is not None
    print(f"  run {idx + 1}: avg {res['overall']['avg_fps']} | 1% {res['overall']['p1_low_fps']} | "
          f"0.1% {res['overall']['p01_low_fps']} | critical {res['health'].get('critical_errors')}"
          + ("" if ok else " (did not reach the world)"))
    return res if ok else None


def aggregate(runs: list[dict]) -> dict:
    agg: dict = {}
    for ph in PHASES:
        agg[ph] = {}
        for m in METRICS:
            vals = [r[ph][m] for r in runs if r[ph].get(m) is not None]
            if vals:
                agg[ph][m] = {"mean": statistics.fmean(vals), "sd": statistics.stdev(vals) if len(vals) > 1 else 0.0, "n": len(vals)}
    keys = sorted({k for r in runs for k in r.get("card", {})})
    agg["card"] = {k: statistics.fmean([r["card"][k] for r in runs if k in r["card"]]) for k in keys}
    agg["critical_errors"] = max((r["health"].get("critical_errors") or 0) for r in runs)
    return agg


def cmd_run(args: argparse.Namespace) -> int:
    out_dir = STATE / args.label
    out_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["VODKA_LAB_RECORD"] = "0"
    env["VODKA_BACKEND"] = f"ab:{args.label}"
    extra = {}
    for kv in args.env:
        k, _, v = kv.partition("=")
        env[k] = v
        extra[k] = v
    print(f"==> {args.label}: {args.runs} x {args.preset} env={extra or '{}'}")
    runs = []
    for i in range(args.runs):
        load1 = os.getloadavg()[0]
        if load1 > args.max_load:
            print(f"  warning: load average {load1:.1f} > {args.max_load} (background builds skew results)")
        if r := run_once(args, env, out_dir, i):
            runs.append(r)
        if i + 1 < args.runs:
            time.sleep(args.cooldown)
    if not runs:
        print("==> no valid runs")
        return 1
    result = {"label": args.label, "preset": args.preset, "env": extra, "profile": args.profile,
              "time": int(time.time()), "runs": runs, "agg": aggregate(runs)}
    (STATE / f"{args.label}.json").write_text(json.dumps(result, indent=2))
    show(result)
    return 0


def fmt(cell: dict | None) -> str:
    return "-" if not cell else f"{cell['mean']:6.2f} ±{cell['sd']:4.2f}"


def show(result: dict) -> None:
    agg = result["agg"]
    print(f"\n{result['label']} ({result['preset']}, n={len(result['runs'])}, env={result['env']})")
    print(f"{'phase':8s} {'avg FPS':>14s} {'1% low':>14s} {'0.1% low':>14s} {'CPU prep ms':>14s}")
    for ph in PHASES:
        a = agg.get(ph, {})
        print(f"{ph:8s} {fmt(a.get('avg_fps')):>14s} {fmt(a.get('p1_low_fps')):>14s} {fmt(a.get('p01_low_fps')):>14s} {fmt(a.get('avg_prep_ms')):>14s}")
    if agg.get("card"):
        print("card times: " + ", ".join(f"{k} {v:.2f}" for k, v in agg["card"].items()))
    print(f"critical errors (max): {agg.get('critical_errors')}")


def load(label: str) -> dict:
    return json.loads((STATE / f"{label}.json").read_text())


def cmd_compare(args: argparse.Namespace) -> int:
    a, b = load(args.a), load(args.b)
    show(a)
    show(b)
    print(f"\n{args.b} vs {args.a}:")
    for ph in PHASES:
        for m in ("avg_fps", "p1_low_fps", "p01_low_fps"):
            x, y = a["agg"].get(ph, {}).get(m), b["agg"].get(ph, {}).get(m)
            if not x or not y:
                continue
            d = y["mean"] - x["mean"]
            se = math.sqrt(x["sd"] ** 2 / x["n"] + y["sd"] ** 2 / y["n"])
            if min(x["n"], y["n"]) < 2:
                verdict = "n<2"
            else:
                verdict = "REAL" if se > 0 and abs(d) > 2 * se else "noise"
            pct = 100 * d / x["mean"] if x["mean"] else 0.0
            print(f"  {ph:8s} {m:12s} {d:+6.2f} ({pct:+5.1f}%)  [{verdict}]")
    return 0


def cmd_list(_: argparse.Namespace) -> int:
    for p in sorted(STATE.glob("*.json"), key=lambda p: p.stat().st_mtime):
        r = json.loads(p.read_text())
        o = r["agg"].get("overall", {})
        print(f"{r['label']:24s} {r['preset']:16s} n={len(r['runs'])} avg {fmt(o.get('avg_fps'))} "
              f"1% {fmt(o.get('p1_low_fps'))} 0.1% {fmt(o.get('p01_low_fps'))} env={r['env']}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run one configuration N times")
    r.add_argument("--label", required=True)
    r.add_argument("--runs", type=int, default=3)
    r.add_argument("--preset", default="portwatch-rt")
    r.add_argument("--env", action="append", default=[], metavar="KEY=VALUE")
    r.add_argument("--profile", action="store_true", help="LARP_CARD_TIMES (adds overhead; use for attribution only)")
    r.add_argument("--no-overlay", action="store_true")
    r.add_argument("--settle-secs", type=int, default=25)
    r.add_argument("--spin-secs", type=int, default=25)
    r.add_argument("--timeout", type=int, default=900, help="maximum seconds to reach the world in each run")
    r.add_argument("--cooldown", type=int, default=20, help="seconds between runs (GPU temperature)")
    r.add_argument("--max-load", type=float, default=3.0)
    r.set_defaults(func=cmd_run)
    c = sub.add_parser("compare", help="compare two labels")
    c.add_argument("a")
    c.add_argument("b")
    c.set_defaults(func=cmd_compare)
    sub.add_parser("list", help="list stored results").set_defaults(func=cmd_list)
    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
