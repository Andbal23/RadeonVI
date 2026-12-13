#!/usr/bin/env python3
"""Compare whole engine Present batches from one run. Local diagnostics only."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import sys
from pathlib import Path
from typing import Iterable

from portwatch_log import ANSI_RE, frame_stats

RAW = "engine present intervals (us): "
SUMMARY = re.compile(r"times between presents over (\d+) frames: .*total interval (\d+) us")


def summarize(lines: Iterable[str], start: float, end: float) -> dict:
    """Select complete reports relative to startup, without trimming individual hitches."""
    if not 0 <= start < end:
        raise ValueError("expected 0 <= start < end")
    origin = None
    samples = []
    pending = None
    frames = duration = batches = 0
    for line in lines:
        line = ANSI_RE.sub("", line)
        if "vodka build build=" in line:
            if origin is not None:
                raise ValueError("multiple builds in log, supply one run at a time")
            origin = dt.datetime.fromisoformat(line.split()[0].replace("Z", "+00:00"))
        elif RAW in line:
            pending = json.loads(line.split(RAW, 1)[1])
            if not isinstance(pending, list) or not all(type(v) is int and v > 0 for v in pending):
                raise ValueError("invalid Present interval batch")
        elif match := SUMMARY.search(line):
            if origin is None:
                raise ValueError("missing timestamped build line")
            stamp = dt.datetime.fromisoformat(line.split()[0].replace("Z", "+00:00"))
            seconds = (stamp - origin).total_seconds()
            count, us = map(int, match.groups())
            if pending is not None and (len(pending) != count or sum(pending) != us):
                raise ValueError("intervals disagree with engine summary")
            if seconds - us / 1e6 >= start and seconds <= end:
                batches += 1
                frames += count
                duration += us
                if pending:
                    samples.extend(pending)
            pending = None
    if not frames or not duration:
        raise ValueError("no complete Present batches in this time range")
    result = {
        "source": "engine Present", "batches": batches, "frames": frames,
        "duration_secs": round(duration / 1e6, 3),
        "avg_fps": round(frames * 1e6 / duration, 2),
        "raw_intervals": len(samples) == frames,
    }
    # Never infer lows from a percentile of percentiles or a subset of frames.
    if len(samples) == frames:
        result.update(frame_stats([us / 1000 for us in samples]))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--start", type=float, default=0, help="seconds from the engine build line")
    parser.add_argument("--end", type=float, default=math.inf, help="seconds from the engine build line")
    args = parser.parse_args()
    try:
        with args.log.open(encoding="utf-8", errors="replace") as log:
            print(json.dumps(summarize(log, args.start, args.end), indent=2))
    except (OSError, ValueError, TypeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
