#!/usr/bin/env python3
"""Parameter studies for interpretable sparse rotation variants."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from backtest import ASSETS, STEP_MS, evaluate, load_steps  # noqa: E402


def ret(xs, n):
    return xs[-1] / xs[-1 - n] - 1 if len(xs) > n else 0.0


def momentum_score(xs, look, weights):
    return sum(weight * ret(xs, n) for n, weight in zip(look, weights))


def close_volatility(xs, n=32):
    if len(xs) < 3:
        return 0.0
    first = max(1, len(xs) - n)
    returns = [xs[i] / xs[i - 1] - 1 for i in range(first, len(xs))]
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    variance = sum((x - mean) * (x - mean) for x in returns) / len(returns)
    return variance ** 0.5


def make_breadth_rotator(
    enter=0.006,
    breadth_th=0.002,
    breadth_n=2,
    exit_th=0.0,
    minhold=8,
    size=90,
    cooldown=2,
    look=(8, 24, 48),
    weights=(0.4, 0.35, 0.25),
    trail=0.0,
    trail_arm=0.0,
    rotate_edge=0.006,
    climax=0.0,
    take_profit=0.0,
    partial_take=0,
    breakout=0,
    breakout_buffer=0.0,
    sync_min=-1.0,
    sync_avg=-1.0,
    risk=0.0,
    strong_size=0,
    confirm=1,
    max_fast=1.0,
    last_entry_step=999,
    fallback=False,
):
    hist = {a: [] for a in ASSETS}
    pos = None
    pending = None
    last_fill = -999
    entry_index = -1
    first_t = None
    entered = False
    took_partial = False
    fallback_pos = False
    signal_counts = {asset: 0 for asset in ASSETS}

    def score(asset):
        return momentum_score(hist[asset], look, weights) - risk * close_volatility(hist[asset])

    def decide(k, candle):
        nonlocal pos, pending, last_fill, entry_index, first_t, entered, took_partial, fallback_pos
        if first_t is None:
            first_t = candle.t
        if pending and candle.asset == pending[0] and candle.t == pending[1] + STEP_MS:
            if pending[2] == "buy":
                pos = candle.asset
                entry_index = len(hist[candle.asset])
                took_partial = False
                fallback_pos = len(pending) > 3 and pending[3] == 20
            elif len(pending) > 3 and pending[3] < 100:
                pos = candle.asset
            else:
                pos = None
                fallback_pos = False
            last_fill = k
            pending = None
        hist[candle.asset].append(candle.c)
        if pending or k - last_fill < cooldown:
            return ("hold", 0)

        step_index = (candle.t - first_t) // STEP_MS
        if fallback and not entered and pos is None and 236 <= step_index <= last_entry_step:
            calmest = min(ASSETS, key=lambda asset: close_volatility(hist[asset]))
            if candle.asset == calmest:
                pending = (candle.asset, candle.t, "buy", 20)
                entered = True
                return ("buy", 20)

        scores = {asset: score(asset) for asset in ASSETS}
        best = max(ASSETS, key=lambda asset: scores[asset])
        own = scores[candle.asset]
        breadth = sum(x > breadth_th for x in scores.values())
        avg = sum(scores.values()) / len(scores)
        fast = {asset: ret(hist[asset], 8) for asset in ASSETS}
        fast_avg = sum(fast.values()) / len(fast)
        fast_ok = min(fast.values()) >= sync_min and fast_avg >= sync_avg
        current_closes = hist[candle.asset]
        breakout_ok = breakout == 0 or (
            len(current_closes) > breakout + 1
            and current_closes[-1] >= max(current_closes[-1 - breakout:-1]) * (1 + breakout_buffer)
        )
        if own > enter and breadth >= breadth_n and avg > breadth_th:
            signal_counts[candle.asset] += 1
        else:
            signal_counts[candle.asset] = 0

        if pos is None:
            if step_index <= last_entry_step and best == candle.asset and own > enter and breadth >= breadth_n and avg > breadth_th and fast_ok and breakout_ok and fast[candle.asset] <= max_fast and signal_counts[candle.asset] >= confirm:
                order_size = strong_size if strong_size and breadth >= 3 else size
                pending = (candle.asset, candle.t, "buy", order_size)
                entered = True
                for asset in ASSETS:
                    signal_counts[asset] = 0
                return ("buy", order_size)
            return ("hold", 0)

        if pos != candle.asset or k - last_fill < minhold:
            return ("hold", 0)

        if fallback_pos:
            pending = (candle.asset, candle.t, "sell", 100)
            return ("sell", 100)

        xs = hist[candle.asset]
        since_entry = xs[max(0, entry_index - 1):]
        peak = max(since_entry) if since_entry else xs[-1]
        gain = xs[-1] / since_entry[0] - 1 if since_entry else 0.0
        armed = trail_arm == 0.0 or gain > trail_arm
        trailing = trail != 0.0 and armed and xs[-1] < peak * (1 - trail)
        climaxing = climax != 0.0 and gain > 0.005 and ret(xs, 8) > climax
        profit_ready = take_profit != 0.0 and gain >= take_profit
        broken = own < exit_th or (avg < exit_th and breadth == 0)
        better = best != candle.asset and scores[best] - own > rotate_edge and scores[best] > enter and breadth >= breadth_n
        strength_exit = profit_ready or climaxing
        if strength_exit and partial_take and not took_partial and not broken and not trailing:
            took_partial = True
            pending = (candle.asset, candle.t, "sell", partial_take)
            return ("sell", partial_take)
        if broken or trailing or strength_exit or better:
            pending = (candle.asset, candle.t, "sell", 100)
            return ("sell", 100)
        return ("hold", 0)

    return decide


def scan(steps, grid):
    rows = []
    for params in grid:
        result = evaluate(steps, make_breadth_rotator(**params))
        rows.append((result["score"], result, params))
    rows.sort(reverse=True, key=lambda row: row[0])
    return rows


def print_rows(rows, count=15):
    for _, result, params in rows[:count]:
        print(
            f"{result['score'] / 1e12:.6f} final {result['final'] / 1e12:.6f} "
            f"dd {result['drawdown_ppm'] / 1e4:.2f}% tr {result['trades']:2d} "
            f"rej {result['rejected']} {params}"
        )


def main():
    kit = Path("/root/kits/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-kit")
    steps = load_steps(kit / "dataset")
    grid = []
    for enter in (0.004, 0.006, 0.009, 0.012):
        for breadth_th in (0.001, 0.002, 0.004):
            for breadth_n in (2, 3):
                for size in (60, 80, 90, 99):
                    for minhold in (4, 8, 16):
                        for trail in (0.0, 0.008, 0.012, 0.018):
                            grid.append(dict(enter=enter, breadth_th=breadth_th, breadth_n=breadth_n, size=size, minhold=minhold, trail=trail, trail_arm=0.01))
    print_rows(scan(steps, grid))


if __name__ == "__main__":
    main()
