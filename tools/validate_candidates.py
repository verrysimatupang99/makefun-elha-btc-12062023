#!/usr/bin/env python3
"""Parallel rolling-window validation for interpretable strategy candidates."""

from __future__ import annotations

import argparse
import multiprocessing as mp
import sys
import time
from dataclasses import dataclass
from typing import Callable

sys.path.insert(0, str(__file__).rsplit("/", 1)[0])

from candidates import DipParams, RotatorParams, ThrustParams, run_dip, run_rotator, run_thrust
from external_market import load_external_series, rolling_windows
from ledger_lab import Result, quantile

SERIES = None
WINDOWS = {}


def variant_specs() -> dict[str, tuple[str, object]]:
    return {
        "thrust_default": ("thrust", ThrustParams()),
        "thrust_hold": ("thrust", ThrustParams(blend_exit=-99, trail=9, hard_stop=9, min_hold=999)),
        "thrust_lag_hold": ("thrust", ThrustParams(selection="laggard", blend_exit=-99, trail=9, hard_stop=9, min_hold=999)),
        "thrust_lag_exit": ("thrust", ThrustParams(selection="laggard")),
        "thrust_strict3_hold": ("thrust", ThrustParams(breadth_needed=3, blend_exit=-99, trail=9, hard_stop=9, min_hold=999)),
        "thrust_hold_w48": ("thrust", ThrustParams(warmup=48, blend_exit=-99, trail=9, hard_stop=9, min_hold=999)),
        "thrust_hold_w32": ("thrust", ThrustParams(warmup=32, blend_exit=-99, trail=9, hard_stop=9, min_hold=999)),
        "thrust_hold_w24": ("thrust", ThrustParams(warmup=24, blend_exit=-99, trail=9, hard_stop=9, min_hold=999)),
        "thrust_exit_w32": ("thrust", ThrustParams(warmup=32)),
        "thrust_lag_w32": ("thrust", ThrustParams(warmup=32, selection="laggard")),
        "thrust_strict3_w32": ("thrust", ThrustParams(warmup=32, breadth_needed=3, blend_exit=-99, trail=9, hard_stop=9, min_hold=999)),
        "rot_priorish": ("rotator", RotatorParams(enter=.012, exit=0, vol_weight=3.0, breadth_enter=.001, confirm=2, cooldown=8, min_hold=8, trail=.025, trail_arm=0, size=99)),
        "dip_default": ("dip", DipParams()),
        "dip_quick": ("dip", DipParams(lookback=16, dip=-.018, high_dip=-.022, profit=.012, max_hold=48)),
        "dip_quick_full": ("dip", DipParams(lookback=16, dip=-.018, high_dip=-.022, profit=.012, max_hold=48, size=100)),
        "dip_quick60": ("dip", DipParams(lookback=16, dip=-.018, high_dip=-.022, profit=.012, max_hold=48, size=60)),
        "dip_deep": ("dip", DipParams(dip=-.035, high_dip=-.04)),
        "dip_ethsol": ("dip", DipParams(selection="ethsol")),
        "dip_long": ("dip", DipParams(lookback=48, dip=-.03, high_dip=-.035)),
    }


def ensure_windows(stride: int):
    global SERIES
    if SERIES is None:
        SERIES = load_external_series()
    if stride not in WINDOWS:
        WINDOWS[stride] = rolling_windows(SERIES, stride=stride)
    return WINDOWS[stride]


def run_one(task: tuple[str, int, int]) -> tuple[str, int, tuple[int, int, int, int, int, int]]:
    name, stride, start = task
    kind, params = variant_specs()[name]
    steps = ensure_windows(stride)[start][1]
    if kind == "thrust":
        result = run_thrust(steps, params)
    elif kind == "dip":
        result = run_dip(steps, params)
    else:
        result = run_rotator(steps, params)
    return name, start, (result.score, result.final, result.drawdown_ppm, result.trades, result.rejected, result.fees)


def percentile_rows(name: str, rows: list[tuple[int, int, int, int, int, int]]) -> str:
    score = [x[0] / 1e12 for x in rows]
    final = [x[1] / 1e12 for x in rows]
    dd = [x[2] / 1e6 for x in rows]
    trades = [x[3] for x in rows]
    rejected = sum(x[4] for x in rows)
    fees = sum(x[5] for x in rows) / 1e12 / len(rows)
    return (
        f"{name:24s} mean {sum(score)/len(score):.4f} med {quantile(score,.5):.4f} "
        f"p10 {quantile(score,.1):.4f} p25 {quantile(score,.25):.4f} p75 {quantile(score,.75):.4f} p90 {quantile(score,.9):.4f} "
        f"pos {sum(x > 1 for x in score):3d}/{len(score)} finalmed {quantile(final,.5):.4f} "
        f"ddmed {quantile(dd,.5):6.2%} trmed {quantile(trades,.5):3.0f} rej {rejected} fees {fees:.4f}"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stride", type=int, default=96)
    parser.add_argument("--variants", nargs="*", default=None)
    args = parser.parse_args()
    specs = variant_specs()
    names = args.variants or list(specs)
    windows = ensure_windows(args.stride)
    tasks = [(name, args.stride, start_index) for name in names for start_index in range(len(windows))]
    began = time.time()
    with mp.Pool(processes=min(4, mp.cpu_count())) as pool:
        output = pool.map(run_one, tasks, chunksize=4)
    grouped = {name: [] for name in names}
    for name, _start, row in output:
        grouped[name].append(row)
    print(f"windows={len(windows)} stride={args.stride} variants={len(names)} elapsed={time.time()-began:.1f}s")
    for name in names:
        print(percentile_rows(name, grouped[name]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
