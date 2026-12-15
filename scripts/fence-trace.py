#!/usr/bin/env python3
"""Summarize LARP_FENCE_TRACE=1 logs. Times are CPU elapsed or GPU spans, never utilization.

Run with LARP_FENCE_TRACE=1, then pass the game log to this script.
Use --min-draws 9000 --max-draws 12000 to select heavy reporting seconds.
Windows are grouped by completion, so a wait may begin in a prior window.
The first five stage totals partition matched waits only. "queued" includes
earlier work. "graphics_overlap" is a separate intersection of all waits
with the union of measured graphics spans, including earlier submissions.
These spans can include stalls and omit compute, copies and FG work.
"outside_graphics" is not necessarily idle time. Threads may overlap.
The CPU send time is just before list insertion and group submission.
Clock calibration uses the midpoint around the host queue clock query.
Only late graphics flights with a nonempty list get GPU timestamps.
Exact address/value pairs only. Missing or ambiguous signals, flights
without a probe and inconsistent clocks are reported as misses.

Rows are [kind, ...] in microseconds on the same monotonic clock.
1 address, expected value, wait start, wake
2 submission, CPU send, GPU begin, GPU end
3 address, signal value, last flight in relay batch before signal, publication attempt
4 submission, mip recording duration, 0, 0
5 submission, texture duration (includes mip), preceding pieces and pool duration, 0
6 frame count, draw count, end of reporting second, 0
"""
import argparse
from bisect import bisect_right
import json
import re
from collections import defaultdict
from pathlib import Path


def load(path):
    events = []
    with path.open(errors="replace") as log:
        for line in log:
            if "fence trace us: " in line:
                clean = re.sub(r"\x1b\[[0-9;]*m", "", line)
                events.extend(json.loads(clean.split("fence trace us: ", 1)[1]))
    return events


def split_wait(start, wake, sent, begin, end, publish):
    """Clip each stage of the final submission to the observed wait."""
    if not (sent <= begin <= end <= publish <= wake and start < wake):
        return None
    marks = [start, *(max(start, t) for t in (sent, begin, end, publish)), wake]
    return [b - a for a, b in zip(marks, marks[1:])]


def summarize(events, minimum, maximum=None):
    signals = defaultdict(list)
    gpu = {}
    selected = []
    batch = []
    frames = draws = seconds = 0
    for row in events:
        kind, a, b, c, d = row
        if kind == 2:
            gpu[a] = (b, c, d)
        elif kind == 3:
            signals[a, b].append((c, d))
        elif kind == 6:
            if a and b / a >= minimum and (maximum is None or b / a < maximum):
                selected.extend(batch)
                frames += a
                draws += b
                seconds += 1
            batch = []
        else:
            batch.append(row)
    if not frames:
        raise ValueError("no complete reporting seconds above draw threshold")
    # Other graphics submissions can run while the final one is queued.
    # Merge overlapping calibrated spans so the intersection counts once.
    spans = []
    for begin, end in sorted((b, e) for sent, b, e in gpu.values() if sent <= b <= e):
        if spans and begin <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(end, spans[-1][1]))
        else:
            spans.append((begin, end))
    ends = [end for _, end in spans]
    covered = 0
    parts = [0] * 5
    waits = paired = total = mip = texture = pieces = 0
    misses = defaultdict(int)
    for kind, a, b, c, d in selected:
        if kind == 4:
            mip += b
        elif kind == 5:
            texture += b
            pieces += c
        elif kind == 1:
            waits += 1
            total += d - c
            for i in range(bisect_right(ends, c), len(spans)):
                begin, end = spans[i]
                if begin >= d:
                    break
                covered += min(end, d) - max(begin, c)
            matches = [(n, t) for n, t in signals[a, b] if c <= t <= d]
            if len(matches) != 1:
                misses["signal"] += 1
                continue
            number, publish = matches[0]
            if number not in gpu:
                misses["gpu"] += 1
                continue
            stage = split_wait(c, d, *gpu[number], publish)
            if stage is None:
                misses["clock_order"] += 1
                continue
            paired += 1
            parts = [x + y for x, y in zip(parts, stage)]
    names = ["before_send", "queued", "gpu_span", "after_gpu", "wake"]
    times = dict(zip(names, parts))
    times.update(graphics_overlap=covered, outside_graphics=total - covered,
                 wait_total=total, unmatched=total - sum(parts), mips=mip,
                 texture_other=texture - mip, pieces_pool=pieces)
    return dict(windows=seconds, frames=frames, draws_per_frame=round(draws / frames),
                waits=waits, paired=paired, misses=dict(misses),
                ms_per_frame={k: round(v / frames / 1000, 3) for k, v in times.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--min-draws", type=int, default=3000)
    parser.add_argument("--max-draws", type=int, help="exclusive upper bound")
    args = parser.parse_args()
    print(json.dumps(summarize(load(args.log), args.min_draws, args.max_draws), indent=2))
