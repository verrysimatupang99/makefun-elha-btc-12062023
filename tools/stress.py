#!/usr/bin/env python3
"""Deterministic falsification windows for the sparse rotator.

The practice window is one draw, so this file builds synthetic BTC-quoted windows
from its own return vectors: sign flips, time reversal, block bootstrap samples,
and simple regime shapes. They are not forecasts; they exist to expose parameter
fragility and drawdown behavior.
"""

import random
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from backtest import ASSETS, STEP_MS, Candle, evaluate, load_steps  # noqa: E402
from study import make_breadth_rotator  # noqa: E402

KIT_DATASET = Path("/root/kits/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-kit/dataset")
BASE_PRICE = {"ETH": 28_000_000_000, "SOL": 1_200_000_000, "RAY": 22_000_000}


def close_matrix(steps):
    series = {asset: [] for asset in ASSETS}
    for step in steps:
        for candle in step:
            series[candle.asset].append(candle.c)
    return series


def practice_return_vectors(steps):
    closes = close_matrix(steps)
    rows = []
    count = len(closes["ETH"])
    for i in range(1, count):
        rows.append({asset: closes[asset][i] / closes[asset][i - 1] - 1 for asset in ASSETS})
    return rows


def synthetic_steps(return_rows, start_t=1_800_000_000_000):
    current = dict(BASE_PRICE)
    steps = []
    first = {asset: current[asset] for asset in ASSETS}
    for index in range(len(return_rows) + 1):
        step = []
        t = start_t + (index + 1) * STEP_MS
        for asset in ASSETS:
            open_price = current[asset]
            if index > 0:
                move = return_rows[index - 1][asset]
                close_price = max(1, int(round(open_price * (1 + move))))
            else:
                close_price = open_price
            high = max(open_price, close_price)
            low = min(open_price, close_price)
            step.append(Candle(asset, t, open_price, high, low, close_price))
            current[asset] = close_price
        steps.append(step)
    return steps


def block_bootstrap(rows, seed, block=12, count=287):
    rng = random.Random(seed)
    out = []
    while len(out) < count:
        start = rng.randrange(0, max(1, len(rows) - block))
        out.extend(rows[start:start + block])
    return out[:count]


def shaped_window(kind, count=287):
    rows = []
    for i in range(count):
        row = {}
        for asset in ASSETS:
            beta = {"ETH": 0.8, "SOL": 1.0, "RAY": 1.25}[asset]
            noise = ((i * 17 + len(asset) * 13) % 11 - 5) / 100000
            if kind == "uptrend":
                move = 0.00035 * beta + noise / 4
            elif kind == "downtrend":
                move = -0.00035 * beta + noise / 4
            elif kind == "pump_dump":
                move = (0.0012 if i < 150 else -0.0008) * beta + noise / 3
            elif kind == "dump_pump":
                move = (-0.0008 if i < 150 else 0.0011) * beta + noise / 3
            elif kind == "chop":
                move = (0.0008 if (i // 12) % 2 == 0 else -0.00075) * beta + noise
            else:
                move = noise
            row[asset] = move
        rows.append(row)
    return rows


def summarize_results(label, results):
    scores = sorted(result["score"] / 1e12 for result in results)
    finals = [result["final"] / 1e12 for result in results]
    dds = [result["drawdown_ppm"] / 1e4 for result in results]
    trades = [result["trades"] for result in results]

    def pctile(p):
        return scores[min(len(scores) - 1, int(len(scores) * p))]

    print(
        f"{label:24s} p10 {pctile(0.10):.3f} med {pctile(0.50):.3f} p90 {pctile(0.90):.3f} "
        f"mean {statistics.mean(scores):.3f} finalmed {statistics.median(finals):.3f} "
        f"ddmed {statistics.median(dds):.2f}% trmed {statistics.median(trades):.1f}"
    )


def evaluate_variant(steps_set, params):
    return [evaluate(steps, make_breadth_rotator(**params)) for steps in steps_set]


def main():
    practice_steps = load_steps(KIT_DATASET)
    rows = practice_return_vectors(practice_steps)
    windows = {
        "sign_flip": synthetic_steps([{asset: -row[asset] for asset in ASSETS} for row in rows]),
        "time_reverse": synthetic_steps(list(reversed(rows))),
        "uptrend": synthetic_steps(shaped_window("uptrend")),
        "downtrend": synthetic_steps(shaped_window("downtrend")),
        "pump_dump": synthetic_steps(shaped_window("pump_dump")),
        "dump_pump": synthetic_steps(shaped_window("dump_pump")),
        "chop": synthetic_steps(shaped_window("chop")),
    }
    bootstraps = [synthetic_steps(block_bootstrap(rows, seed)) for seed in range(40)]

    base = dict(enter=0.012, breadth_th=0.001, breadth_n=2, size=99, minhold=8, cooldown=8, risk=3, climax=0.025, exit_th=0, last_entry_step=264, fallback=True)
    variants = {
        "current": base.copy(),
        "trail2": dict(base, trail=0.02, trail_arm=0),
        "trail2_armed": dict(base, trail=0.02, trail_arm=0.01),
        "size80": dict(base, size=80),
        "selective": dict(base, enter=0.016),
    }

    print("practice reference")
    for name, params in variants.items():
        result = evaluate(practice_steps, make_breadth_rotator(**params))
        print(f"{name:24s} score {result['score'] / 1e12:.6f} final {result['final'] / 1e12:.6f} dd {result['drawdown_ppm'] / 1e4:.2f}% trades {result['trades']}")

    print("\nshaped windows")
    for window_name, steps in windows.items():
        print(window_name)
        for name, params in variants.items():
            result = evaluate(steps, make_breadth_rotator(**params))
            print(f"  {name:20s} score {result['score'] / 1e12:.4f} final {result['final'] / 1e12:.4f} dd {result['drawdown_ppm'] / 1e4:.2f}% trades {result['trades']}")

    print("\nblock bootstrap, 40 deterministic copies")
    for name, params in variants.items():
        summarize_results(name, evaluate_variant(bootstraps, params))


if __name__ == "__main__":
    main()
