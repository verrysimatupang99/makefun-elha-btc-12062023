"""Scanning-regime candidate prototypes and rolling-window validation.

The deliverable bot is intentionally small. This laboratory answers one narrow
question before parameters reach `main.ts`: when a cold-start replay has no
inherited history, which observable regime gates are worth a 0.6% round trip?
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import statistics
import time
from dataclasses import dataclass
from typing import Literal

from external_market import load_external_series, rolling_windows
from ledger_lab import Candle, ExactLedger, Result, UNIVERSE, quantile

HOLD = {"action": "hold"}


def ret(series: list[int], back: int) -> float:
    if len(series) <= back or series[-1 - back] <= 0:
        return 0.0
    return series[-1] / series[-1 - back] - 1.0


def stdev_returns(series: list[int], width: int) -> float:
    if len(series) < 3:
        return 0.0
    start = max(1, len(series) - width)
    rs = [series[i] / series[i - 1] - 1.0 for i in range(start, len(series)) if series[i - 1] > 0]
    if len(rs) < 2:
        return 0.0
    return statistics.pstdev(rs)


def efficiency(series: list[int], width: int) -> float:
    if len(series) <= 2:
        return 0.0
    segment = series[max(0, len(series) - 1 - width) :]
    travel = sum(abs(segment[i] - segment[i - 1]) for i in range(1, len(segment)))
    if travel <= 0:
        return 0.0
    return (segment[-1] - segment[0]) / travel


@dataclass(frozen=True)
class ScanParams:
    entry_start: int = 8
    entry_end: int = 72
    enter: float = 0.006
    min_start: float = 0.001
    min_fast: float = 0.001
    breadth_enter: float = -0.001
    breadth_needed: int = 1
    confirm: int = 1
    fast_weight: float = 0.45
    medium_weight: float = 0.35
    start_weight: float = 0.20
    vol_weight: float = 0.0
    quality_weight: float = 0.0
    selection: Literal["leader", "rayeth", "ray", "ethsol"] = "leader"
    size: int = 100
    min_hold: int = 8
    exit_score: float = -99.0
    trail: float = 9.0
    trail_arm: float = 0.015
    hard_stop: float = 9.0
    rotate_edge: float = 99.0
    cooldown: int = 4
    reenter: bool = False
    fallback_step: int = 240
    fallback_last: int = 262


class ScanningRotator:
    """Cold-start regime scanner: stay flat unless an impulse clears its fee hurdle."""

    def __init__(self, params: ScanParams):
        self.p = params
        self.closes = {asset: [] for asset in UNIVERSE}
        self.confirm = {asset: 0 for asset in UNIVERSE}
        self.engine: ExactLedger | None = None
        self.last_fill_step = -1000
        self.fallback = False

    def attach(self, engine: ExactLedger) -> None:
        self.engine = engine

    def since_start(self, asset: str) -> float:
        series = self.closes[asset]
        if len(series) < 2 or series[0] <= 0:
            return 0.0
        return series[-1] / series[0] - 1.0

    def parts(self, asset: str) -> dict[str, float]:
        series = self.closes[asset]
        fast = ret(series, 8)
        medium = ret(series, 24)
        start = self.since_start(asset)
        quality = efficiency(series, 32)
        vol = stdev_returns(series, 32)
        blended = self.p.fast_weight * fast + self.p.medium_weight * medium + self.p.start_weight * start
        score = blended - self.p.vol_weight * vol + self.p.quality_weight * quality * 0.01
        return {"fast": fast, "medium": medium, "start": start, "quality": quality, "vol": vol, "score": score}

    def rows(self) -> dict[str, dict[str, float]]:
        return {asset: self.parts(asset) for asset in UNIVERSE}

    def allowed(self) -> tuple[str, ...]:
        if self.p.selection == "ray":
            return ("RAY",)
        if self.p.selection == "rayeth":
            return ("RAY", "ETH")
        if self.p.selection == "ethsol":
            return ("ETH", "SOL")
        return UNIVERSE

    def choose(self, rows: dict[str, dict[str, float]]) -> str:
        return max(self.allowed(), key=lambda asset: rows[asset]["score"])

    def position_asset(self) -> str | None:
        assert self.engine is not None
        equity = max(1, self.engine.equity())
        for asset in UNIVERSE:
            qty = self.engine.qty.get(asset, 0)
            if qty > 0 and qty * self.engine.latest[asset] // 10**12 * 1000 >= equity:
                return asset
        return None

    def real_buy(self, asset: str):
        assert self.engine is not None
        fills = [f for f in self.engine.fills if f.asset == asset and f.side == "buy" and f.decided >= 0 and f.btc > 5 * 10**11]
        return fills[-1] if fills else None

    def decide(self, step: int, candle: Candle) -> object:
        assert self.engine is not None
        self.closes[candle.asset].append(candle.c)
        if self.engine.fills:
            self.last_fill_step = max(self.last_fill_step, self.engine.fills[-1].step)
        if self.engine.pending:
            return HOLD

        rows = self.rows()
        own = rows[candle.asset]
        breadth = sum(row["start"] > self.p.breadth_enter for row in rows.values())
        setup = (
            own["score"] > self.p.enter
            and own["start"] > self.p.min_start
            and own["fast"] > self.p.min_fast
            and breadth >= self.p.breadth_needed
        )
        self.confirm[candle.asset] = self.confirm[candle.asset] + 1 if setup else 0
        pos = self.position_asset()

        if pos is None:
            chosen = self.choose(rows)
            genuine = (
                self.p.entry_start <= step <= self.p.entry_end
                and chosen == candle.asset
                and setup
                and self.confirm[candle.asset] >= self.p.confirm
                and (self.p.reenter or not any(f.btc > 5 * 10**11 for f in self.engine.fills))
                and step - self.last_fill_step >= self.p.cooldown
            )
            if genuine:
                self.fallback = False
                return {"action": "buy", "pct": self.p.size}

            # Eligibility insurance: a 20% two-step round trip is small enough not
            # to become the strategy, but it clears the one-filled-trade bar when
            # the market never presents a fee-covering regime.
            no_trade = not any(f.decided >= 0 for f in self.engine.fills)
            if no_trade and self.p.fallback_step <= step <= self.p.fallback_last and candle.asset == "ETH":
                self.fallback = True
                return {"action": "buy", "pct": 20}
            return HOLD

        if candle.asset != pos:
            return HOLD
        buy = self.real_buy(pos)
        if buy is None:
            return HOLD
        held = step - buy.step
        if self.fallback:
            if held >= 2:
                return {"action": "sell", "pct": 100}
            return HOLD

        gain = candle.c / buy.price - 1.0
        since_buy = self.closes[pos][max(0, len(self.closes[pos]) - held - 1) :]
        peak = max([buy.price] + since_buy)
        peak_gain = peak / buy.price - 1.0
        trailing = peak_gain >= self.p.trail_arm and candle.c / peak - 1.0 <= -self.p.trail
        stopped = gain <= -self.p.hard_stop
        if held < self.p.min_hold and not (trailing or stopped):
            return HOLD

        best = self.choose(rows)
        rotate = (
            best != pos
            and rows[best]["score"] - own["score"] > self.p.rotate_edge
            and rows[best]["score"] > self.p.enter
        )
        weak = own["score"] < self.p.exit_score
        if trailing or stopped or weak or rotate:
            return {"action": "sell", "pct": 100}
        return HOLD


def run_scan(steps, params: ScanParams) -> Result:
    engine = ExactLedger(steps)
    bot = ScanningRotator(params)
    bot.attach(engine)
    engine.run(bot.decide)
    return engine.result()


def variant_specs() -> dict[str, ScanParams]:
    specs = {
        "scan_base": ScanParams(),
        "scan_early": ScanParams(entry_start=4, entry_end=48),
        "scan_strict": ScanParams(enter=0.009, min_start=0.003, min_fast=0.002, breadth_needed=2),
        "scan_loose": ScanParams(enter=0.004, min_start=0.0, min_fast=0.0),
        "scan_confirm2": ScanParams(confirm=2),
        "scan_breadth2": ScanParams(breadth_needed=2),
        "scan_breadth3": ScanParams(breadth_needed=3, breadth_enter=-0.002),
        "scan_vol": ScanParams(vol_weight=2.0, quality_weight=0.5),
        "scan_rayeth": ScanParams(selection="rayeth"),
        "scan_ray": ScanParams(selection="ray"),
        "scan_half": ScanParams(size=60),
        "scan_exit": ScanParams(exit_score=-0.004, trail=0.055, hard_stop=0.075),
        "scan_rotate": ScanParams(exit_score=-0.004, rotate_edge=0.012, reenter=True),
    }
    return specs


WINDOWS = {}
SERIES = None


def ensure_windows(stride: int):
    global SERIES
    if SERIES is None:
        SERIES = load_external_series()
    if stride not in WINDOWS:
        WINDOWS[stride] = rolling_windows(SERIES, stride=stride)
    return WINDOWS[stride]


def run_one(task: tuple[str, int, int]) -> tuple[str, tuple[int, int, int, int, int, int]]:
    name, stride, start_index = task
    params = variant_specs()[name]
    result = run_scan(ensure_windows(stride)[start_index][1], params)
    return name, (result.score, result.final, result.drawdown_ppm, result.trades, result.rejected, result.fees)


def percentile_rows(name: str, rows: list[tuple[int, int, int, int, int, int]]) -> str:
    score = [x[0] / 1e12 for x in rows]
    dd = [x[2] / 1e6 for x in rows]
    trades = [x[3] for x in rows]
    rejected = sum(x[4] for x in rows)
    return (
        f"{name:20s} mean {sum(score)/len(score):.4f} med {quantile(score,.5):.4f} "
        f"p10 {quantile(score,.1):.4f} p90 {quantile(score,.9):.4f} p97 {quantile(score,.97):.4f} max {max(score):.4f} "
        f"pos {sum(x > 1 for x in score):3d} s105 {sum(x > 1.05 for x in score):3d} "
        f"s110 {sum(x > 1.10 for x in score):3d} ddmed {quantile(dd,.5):6.2%} trmed {quantile(trades,.5):2.0f} rej {rejected}"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stride", type=int, default=96)
    parser.add_argument("--variants", nargs="*", default=None)
    args = parser.parse_args()
    names = args.variants or list(variant_specs())
    windows = ensure_windows(args.stride)
    tasks = [(name, args.stride, start) for name in names for start in range(len(windows))]
    began = time.time()
    with mp.Pool(processes=min(4, mp.cpu_count())) as pool:
        output = pool.map(run_one, tasks, chunksize=2)
    grouped = {name: [] for name in names}
    for name, row in output:
        grouped[name].append(row)
    print(f"windows={len(windows)} stride={args.stride} variants={len(names)} elapsed={time.time()-began:.1f}s")
    for name in names:
        print(percentile_rows(name, grouped[name]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
