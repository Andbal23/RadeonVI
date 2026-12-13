#!/usr/bin/env python3
"""A/B benchmark harness for vodka-linux-amd layer experiments.

Runs `scripts/auto-bench.py` several times for one configuration (an env-var
set), aggregates per phase (overall, static, spin) the average FPS, true
1 % / 0.1 % lows and stability numbers from MangoHud's per-frame log
(frame-to-frame delta p95/max, spikes > 50 / 100 ms), GPU memory (VRAM
peak and slope, GTT peak, game-process RAM) and the GPU's temperature and
clock, plus the LARP_CARD_TIMES queue counters when profiling. Every run
keeps its per-frame CSV (runN.mangohud.csv) and its metadata (commit and
dirty flag, Proton, vkd3d-proton, Mesa, kernel, scrubbed env).

`ab` interleaves two configurations (ABAB...) so drift (temperature,
background load, shader caches) hits both alike; `compare` uses Welch's
t-test.

Experiment runs are not added to the PortWatch Lab history
(VODKA_LAB_RECORD=0), so real runs are never pushed out of lab_runs.json.

Examples:
  scripts/ab-bench.py run --label base --runs 3 --preset portwatch-rt
  scripts/ab-bench.py ab --label-a base --label-b dstorage5 --env-b LARP_DSTORAGE_WORKERS=5 --runs 3
  scripts/ab-bench.py compare base dstorage5
  scripts/ab-bench.py list

Note: PROTON_* variables do nothing here (run-linux.sh runs Proton's wine
directly, not the `proton` script); use the WINE* equivalents.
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
SCHEMA = 2

METRICS = [
    "avg_fps", "p1_low_fps", "p01_low_fps", "avg_ms", "avg_prep_ms",
    "delta_p95_ms", "delta_max_ms", "spikes_50", "spikes_100", "worst_ms",
]
# Higher is better for these; lower for the rest.
HIGHER_BETTER = {"avg_fps", "p1_low_fps", "p01_low_fps"}
PHASES = ["overall", "static", "spin"]
# Memory/thermal numbers of each run's measured window (auto-bench "gpu"
# section, MB unless named otherwise).
GPU_METRICS = [
    "vram_peak_mb", "vram_median_mb", "vram_slope_mb_min", "gtt_peak_mb", "rss_peak_mb",
    "gpu_temp_max_c", "sclk_mean_mhz", "gpu_busy_mean_pct",
    "junction_max_c", "mem_temp_max_c", "mem_busy_mean_pct", "power_mean_w", "mclk_mean_mhz",
]
META_KEYS = ["git_commit", "git_dirty", "proton_version", "vkd3d_proton", "mesa", "kernel", "fsr4", "fsr4_provider", "fsr_runs"]
COMPARE_METRICS = ["avg_fps", "p1_low_fps", "p01_low_fps", "delta_p95_ms", "spikes_50"]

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


# ---------------------------------------------------------------------------
# Welch's t-test (no SciPy): two-sided p from the regularised incomplete beta.
# ---------------------------------------------------------------------------


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta function (Lentz)."""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-12:
            break
    return h


def betai(a: float, b: float, x: float) -> float:
    """Regularised incomplete beta I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1.0 - math.exp(lbt) * _betacf(b, a, 1.0 - x) / b


def welch(x: dict, y: dict) -> tuple[float, float, float] | None:
    """(t, df, two-sided p) for two {mean, sd, n} cells; None if n < 2."""
    if min(x["n"], y["n"]) < 2:
        return None
    vx, vy = x["sd"] ** 2 / x["n"], y["sd"] ** 2 / y["n"]
    se2 = vx + vy
    d = y["mean"] - x["mean"]
    if se2 <= 0:
        return (math.inf if d else 0.0), float(x["n"] + y["n"] - 2), (0.0 if d else 1.0)
    t = d / math.sqrt(se2)
    df = se2 ** 2 / (vx ** 2 / (x["n"] - 1) + vy ** 2 / (y["n"] - 1)) if (vx or vy) else float(x["n"] + y["n"] - 2)
    p = betai(df / 2.0, 0.5, df / (df + t * t))
    return t, df, p


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------


def run_once(args: argparse.Namespace, env: dict[str, str], out_dir: Path, idx: int, label: str, slot: str) -> dict | None:
    report = out_dir / f"run{idx}.json"
    log = out_dir / f"run{idx}.log"
    cmd = [sys.executable, "-u", str(ROOT / "scripts" / "auto-bench.py"), "--preset", args.preset,
           "--settle-secs", str(args.settle_secs), "--spin-secs", str(args.spin_secs), "--timeout", str(args.timeout),
           "--log", str(log), "--report", str(report)]
    if args.profile:
        cmd.append("--profile")
    if args.no_overlay:
        cmd.append("--no-overlay")
    if not args.no_frames:
        cmd += ["--frames", "--min-frame-secs", str(args.min_frame_secs)]
    if args.warmup_secs:
        cmd += ["--warmup-secs", str(args.warmup_secs)]
    print(f"  {label} run {slot}: {' '.join(cmd[2:4])} ...", flush=True)
    t0 = time.time()
    report.unlink(missing_ok=True)
    with (out_dir / f"run{idx}.out").open("w") as fh:
        rc = subprocess.call(cmd, env=env, stdout=fh, stderr=subprocess.STDOUT)
    if not report.exists():
        print(f"  {label} run {slot}: no report (exit {rc})")
        return None
    r = json.loads(report.read_text())
    res: dict = {ph: {m: (r.get(ph) or {}).get(m) for m in METRICS} for ph in PHASES}
    for ph in PHASES:
        res[ph]["lows_source"] = (r.get(ph) or {}).get("lows_source", "proxy-legacy")
    res["health"] = r.get("health", {})
    res["gpu"] = {m: (r.get("gpu") or {}).get(m) for m in GPU_METRICS}
    res["memory"] = r.get("memory", {})
    res["meta"] = r.get("meta", {})
    res["frames_path"] = r.get("frames_path", "")
    res["started"] = int(t0)
    res["load1"] = round(os.getloadavg()[0], 2)
    res["card"] = card_counters(log.read_text(errors="replace")) if args.profile and log.exists() else {}
    ok = r.get("overall", {}).get("avg_fps") is not None
    o = res["overall"]
    print(f"  {label} run {slot}: avg {o['avg_fps']} | 1% {o['p1_low_fps']} | 0.1% {o['p01_low_fps']} ({o['lows_source']}) | "
          f"d95 {o['delta_p95_ms']} | >50ms {o['spikes_50']} | VRAM peak {res['gpu'].get('vram_peak_mb')} MB | "
          f"critical {res['health'].get('critical_errors')}" + ("" if ok else " (did not reach the world)"))
    return res if ok else None


def _cell(vals: list[float]) -> dict:
    return {"mean": statistics.fmean(vals), "sd": statistics.stdev(vals) if len(vals) > 1 else 0.0, "n": len(vals)}


def aggregate(runs: list[dict]) -> dict:
    agg: dict = {}
    for ph in PHASES:
        agg[ph] = {}
        for m in METRICS:
            vals = [r[ph][m] for r in runs if r[ph].get(m) is not None]
            if vals:
                agg[ph][m] = _cell(vals)
        agg[ph]["lows_source"] = sorted({r[ph].get("lows_source") or "proxy-legacy" for r in runs})
    agg["gpu"] = {}
    for m in GPU_METRICS:
        vals = [r.get("gpu", {}).get(m) for r in runs]
        vals = [v for v in vals if v is not None]
        if vals:
            agg["gpu"][m] = _cell(vals)
    keys = sorted({k for r in runs for k in r.get("card", {})})
    agg["card"] = {k: statistics.fmean([r["card"][k] for r in runs if k in r["card"]]) for k in keys}
    agg["critical_errors"] = max((r["health"].get("critical_errors") or 0) for r in runs)
    return agg


def common_meta(runs: list[dict]) -> dict:
    """Metadata shared by every run; differing keys list their values."""
    out: dict = {}
    for k in META_KEYS:
        vals = sorted({json.dumps(r.get("meta", {}).get(k)) for r in runs})
        out[k] = json.loads(vals[0]) if len(vals) == 1 else [json.loads(v) for v in vals]
    return out


def base_env(label: str) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("FSR_WATERMARK", None)
    env.pop("FSR_FG_WATERMARK", None)
    env["VODKA_LAB_RECORD"] = "0"
    env["VODKA_BACKEND"] = f"ab:{label}"
    return env


def parse_env(pairs: list[str]) -> dict[str, str]:
    extra = {}
    for kv in pairs:
        k, sep, v = kv.partition("=")
        if not sep or not k:
            raise SystemExit(f"error: --env expects KEY=VALUE, got {kv!r}")
        extra[k] = v
    return extra


def run_series(args: argparse.Namespace, plan: list[tuple[str, dict[str, str]]], order: list[int]) -> dict[str, list[dict]]:
    """Run plan[i] for each i in order (one run each), cooling down between."""
    results: dict[str, list[dict]] = {label: [] for label, _ in plan}
    counts = {label: 0 for label, _ in plan}
    per_label = {label: order.count(i) for i, (label, _) in enumerate(plan)}
    for step, i in enumerate(order):
        label, extra = plan[i]
        out_dir = STATE / label
        out_dir.mkdir(parents=True, exist_ok=True)
        env = base_env(label)
        env.update(extra)
        load1 = os.getloadavg()[0]
        if load1 > args.max_load:
            print(f"  warning: load average {load1:.1f} > {args.max_load} (background builds skew results)")
        idx = counts[label]
        counts[label] += 1
        if r := run_once(args, env, out_dir, idx, label, f"{idx + 1}/{per_label[label]}"):
            r["order"] = step
            results[label].append(r)
        if step + 1 < len(order):
            time.sleep(args.cooldown)
    return results


def save(args: argparse.Namespace, label: str, extra: dict[str, str], runs: list[dict], interleaved_with: str = "") -> dict | None:
    if not runs:
        print(f"==> {label}: no valid runs")
        return None
    result = {"schema": SCHEMA, "label": label, "preset": args.preset, "env": extra, "profile": args.profile,
              "frames": not args.no_frames, "settle_secs": args.settle_secs, "spin_secs": args.spin_secs,
              "warmup_secs": args.warmup_secs, "interleaved_with": interleaved_with,
              "time": int(time.time()), "meta": common_meta(runs), "runs": runs, "agg": aggregate(runs)}
    (STATE / f"{label}.json").write_text(json.dumps(result, indent=2))
    show(result)
    return result


def cmd_run(args: argparse.Namespace) -> int:
    extra = parse_env(args.env)
    print(f"==> {args.label}: {args.runs} x {args.preset} env={extra or '{}'}")
    results = run_series(args, [(args.label, extra)], [0] * args.runs)
    return 0 if save(args, args.label, extra, results[args.label]) else 1


def cmd_ab(args: argparse.Namespace) -> int:
    if args.label_a == args.label_b:
        raise SystemExit("error: the two labels must differ")
    env_a, env_b = parse_env(args.env_a), parse_env(args.env_b)
    pattern = [0, 1] if args.order == "abab" else [0, 1, 1, 0]
    order = (pattern * args.runs)[: 2 * args.runs]
    print(f"==> interleaved {args.order.upper()}: {args.label_a} env={env_a or '{}'} vs {args.label_b} env={env_b or '{}'}, "
          f"{args.runs} runs each, order {''.join('AB'[i] for i in order)}")
    results = run_series(args, [(args.label_a, env_a), (args.label_b, env_b)], order)
    a = save(args, args.label_a, env_a, results[args.label_a], args.label_b)
    b = save(args, args.label_b, env_b, results[args.label_b], args.label_a)
    if not a or not b:
        return 1
    compare(a, b, args.alpha)
    return 0


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def fmt(cell: dict | None) -> str:
    return "-" if not cell else f"{cell['mean']:6.2f} ±{cell['sd']:4.2f}"


def show(result: dict) -> None:
    agg = result["agg"]
    print(f"\n{result['label']} ({result['preset']}, n={len(result['runs'])}, env={result['env']})")
    print(f"{'phase':8s} {'avg FPS':>14s} {'1% low':>14s} {'0.1% low':>14s} {'d95 ms':>14s} {'>50ms':>14s} {'CPU prep ms':>14s}  lows")
    for ph in PHASES:
        a = agg.get(ph, {})
        print(f"{ph:8s} {fmt(a.get('avg_fps')):>14s} {fmt(a.get('p1_low_fps')):>14s} {fmt(a.get('p01_low_fps')):>14s} "
              f"{fmt(a.get('delta_p95_ms')):>14s} {fmt(a.get('spikes_50')):>14s} {fmt(a.get('avg_prep_ms')):>14s}  "
              f"{','.join(a.get('lows_source') or ['proxy-legacy'])}")
    g = agg.get("gpu") or {}
    if g:
        print("gpu: " + ", ".join(f"{k} {fmt(v).strip()}" for k, v in g.items()))
    if agg.get("card"):
        print("card times: " + ", ".join(f"{k} {v:.2f}" for k, v in agg["card"].items()))
    meta = result.get("meta") or {}
    if meta:
        print("meta: " + ", ".join(f"{k}={meta.get(k)}" for k in META_KEYS))
    print(f"critical errors (max): {agg.get('critical_errors')}")


def load(label: str) -> dict:
    return json.loads((STATE / f"{label}.json").read_text())


def compare(a: dict, b: dict, alpha: float) -> None:
    la, lb = a["label"], b["label"]
    print(f"\n{lb} vs {la} (Welch's t-test, two-sided, alpha {alpha}):")
    warnings = []
    if a.get("schema", 1) != b.get("schema", 1):
        warnings.append("results come from different harness versions (lows were one-frame proxies before schema 2)")
    for ph in PHASES:
        sa = (a["agg"].get(ph) or {}).get("lows_source") or ["proxy-legacy"]
        sb = (b["agg"].get(ph) or {}).get("lows_source") or ["proxy-legacy"]
        if sa != sb:
            warnings.append(f"{ph}: lows from {','.join(sa)} vs {','.join(sb)}; 1%/0.1% are not comparable")
            break
    ma, mb = a.get("meta") or {}, b.get("meta") or {}
    for k in META_KEYS:
        if k in ("git_commit", "git_dirty"):
            continue
        if ma.get(k) != mb.get(k) and (ma.get(k) or mb.get(k)):
            warnings.append(f"{k} differs: {ma.get(k)} vs {mb.get(k)}")
    if a.get("preset") != b.get("preset"):
        warnings.append(f"preset differs: {a.get('preset')} vs {b.get('preset')}")
    if not a.get("interleaved_with") == lb:
        warnings.append("not interleaved (sequential blocks); run `ab` to cancel drift")
    for w in warnings:
        print(f"  warning: {w}")
    rows = [(ph, m, (a["agg"].get(ph) or {}).get(m), (b["agg"].get(ph) or {}).get(m)) for ph in PHASES for m in COMPARE_METRICS]
    rows += [("gpu", m, (a["agg"].get("gpu") or {}).get(m), (b["agg"].get("gpu") or {}).get(m)) for m in GPU_METRICS]
    for ph, m, x, y in rows:
        if not x or not y:
            continue
        d = y["mean"] - x["mean"]
        pct = 100 * d / x["mean"] if x["mean"] else 0.0
        w = welch(x, y)
        if w is None:
            verdict = "n<2"
        else:
            t, df, p = w
            verdict = f"p={p:.3f} {'REAL' if p < alpha else 'noise'}"
            if p < alpha and (m in HIGHER_BETTER or m.endswith(("_ms", "_mb", "_mb_min")) or m.startswith("spikes")):
                better = d > 0 if m in HIGHER_BETTER else d < 0
                verdict += " (better)" if better else " (worse)"
        print(f"  {ph:8s} {m:18s} {d:+9.2f} ({pct:+6.1f}%)  [{verdict}]")


def cmd_compare(args: argparse.Namespace) -> int:
    a, b = load(args.a), load(args.b)
    show(a)
    show(b)
    compare(a, b, args.alpha)
    return 0


def iq_compare_images(
    img_a: Path,
    img_b: Path,
    out_dir: Path,
    rois: list[tuple[str, str]] | None = None,
) -> dict:
    """Compare two PNGs with `magick compare -metric PSNR` and crop ROIs."""
    out_dir.mkdir(parents=True, exist_ok=True)
    diff_png = out_dir / "diff.png"
    proc = subprocess.run(
        ["magick", "compare", "-metric", "PSNR", str(img_a), str(img_b), str(diff_png)],
        capture_output=True,
        text=True,
    )
    # `magick compare` prints metric to stderr and exits 1 when images differ.
    psnr_raw = (proc.stderr or proc.stdout).strip().splitlines()[-1] if (proc.stderr or proc.stdout).strip() else ""
    roi_list = rois if rois is not None else [
        ("center", "640x640+1600+760"),
        ("face", "512x512+1664+420"),
        ("foliage", "640x640+320+400"),
        ("road", "640x640+1600+1400"),
    ]
    cropped: list[dict[str, str]] = []
    for name, geom in roi_list:
        out_a = out_dir / f"roi_{name}_a.png"
        out_b = out_dir / f"roi_{name}_b.png"
        subprocess.run(["magick", str(img_a), "-crop", geom, "+repage", str(out_a)], check=True)
        subprocess.run(["magick", str(img_b), "-crop", geom, "+repage", str(out_b)], check=True)
        cropped.append({"name": name, "geometry": geom, "a": out_a.name, "b": out_b.name})
    summary = {"img_a": str(img_a), "img_b": str(img_b), "psnr": psnr_raw, "diff": diff_png.name, "rois": cropped}
    (out_dir / "iq_ab.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def cmd_iq_ab(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir) if args.out_dir else (STATE / "iq-ab" / args.item)
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.img_a and args.img_b:
        summary = iq_compare_images(Path(args.img_a), Path(args.img_b), out_dir)
        print(f"IQ A/B ({args.item}): PSNR={summary['psnr']} -> {out_dir}")
        return 0

    args.runs = 1
    ea, eb = parse_env(args.env_a), parse_env(args.env_b)
    ea.setdefault("LARP_FRAME_GENERATION", "off")
    eb.setdefault("LARP_FRAME_GENERATION", "off")
    results = run_series(args, [(args.label_a, ea), (args.label_b, eb)], [0, 1])
    for label, env_map in ((args.label_a, ea), (args.label_b, eb)):
        if results[label]:
            save(label, args.preset, env_map, results[label])
    print(f"IQ A/B runs complete for {args.item}; compare static PNGs with: ab-bench.py iq-ab --item {args.item} --img-a <A.png> --img-b <B.png>")
    return 0


def cmd_list(_: argparse.Namespace) -> int:
    for p in sorted(STATE.glob("*.json"), key=lambda p: p.stat().st_mtime):
        r = json.loads(p.read_text())
        o = r["agg"].get("overall", {})
        g = (r["agg"].get("gpu") or {}).get("vram_peak_mb")
        print(f"{r['label']:24s} {r['preset']:16s} n={len(r['runs'])} avg {fmt(o.get('avg_fps'))} "
              f"1% {fmt(o.get('p1_low_fps'))} 0.1% {fmt(o.get('p01_low_fps'))} "
              f"lows={','.join(o.get('lows_source') or ['proxy-legacy'])}"
              + (f" VRAM {g['mean']:.0f} MB" if g else "") + f" env={r['env']}")
    return 0


def add_run_options(r: argparse.ArgumentParser) -> None:
    r.add_argument("--preset", default="portwatch-rt")
    r.add_argument("--profile", action="store_true", help="LARP_CARD_TIMES (adds overhead; use for attribution only)")
    r.add_argument("--no-overlay", action="store_true")
    r.add_argument("--no-frames", action="store_true", help="skip MangoHud per-frame logging (lows become window proxies)")
    r.add_argument("--min-frame-secs", type=float, default=30.0, help="least in-world seconds of frames for per-frame stats")
    r.add_argument("--warmup-secs", type=float, default=0.0, help="extra in-world seconds before measuring")
    r.add_argument("--settle-secs", type=int, default=25)
    r.add_argument("--spin-secs", type=int, default=25)
    r.add_argument("--timeout", type=int, default=900, help="maximum seconds to reach the world in each run")
    r.add_argument("--cooldown", type=int, default=20, help="seconds between runs (GPU temperature)")
    r.add_argument("--max-load", type=float, default=3.0)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run one configuration N times")
    r.add_argument("--label", required=True)
    r.add_argument("--runs", type=int, default=3)
    r.add_argument("--env", action="append", default=[], metavar="KEY=VALUE")
    add_run_options(r)
    r.set_defaults(func=cmd_run)
    x = sub.add_parser("ab", help="run two configurations interleaved (ABAB...) and compare them")
    x.add_argument("--label-a", required=True)
    x.add_argument("--label-b", required=True)
    x.add_argument("--env-a", action="append", default=[], metavar="KEY=VALUE")
    x.add_argument("--env-b", action="append", default=[], metavar="KEY=VALUE")
    x.add_argument("--runs", type=int, default=3, help="runs per configuration")
    x.add_argument("--order", choices=["abab", "abba"], default="abab")
    x.add_argument("--alpha", type=float, default=0.05)
    add_run_options(x)
    x.set_defaults(func=cmd_ab)
    c = sub.add_parser("compare", help="compare two labels")
    c.add_argument("a")
    c.add_argument("b")
    c.add_argument("--alpha", type=float, default=0.05)
    c.set_defaults(func=cmd_compare)
    iq = sub.add_parser("iq-ab", help="run 1x A/B or compare two PNGs (PSNR, diff, ROI crops)")
    iq.add_argument("--item", required=True, help="item folder name (e.g. IQ-1)")
    iq.add_argument("--label-a", default="arm-a")
    iq.add_argument("--label-b", default="arm-b")
    iq.add_argument("--env-a", action="append", default=[], metavar="KEY=VALUE")
    iq.add_argument("--env-b", action="append", default=[], metavar="KEY=VALUE")
    iq.add_argument("--img-a", help="compare existing PNG A instead of launching")
    iq.add_argument("--img-b", help="compare existing PNG B instead of launching")
    iq.add_argument("--out-dir", help="output folder for PSNR/diff/ROIs")
    add_run_options(iq)
    iq.set_defaults(func=cmd_iq_ab)
    sub.add_parser("list", help="list stored results").set_defaults(func=cmd_list)
    args = p.parse_args()
    STATE.mkdir(parents=True, exist_ok=True)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
