"""Pyramided regime-rotation candidates for the BTC Ledger research replay.

The central design question of v3 is not whether momentum is perfect; it is
whether a small first ticket can buy information cheaply, then become a large
position only after the market confirms it. These prototypes keep that idea
interpretable and test it with the exact integer ledger.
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
from scan_research import efficiency, ret, stdev_returns

HOLD = {"action": "hold"}


@dataclass(frozen=True)
class PyramidParams:
    entry_start: int = 4
    entry_end: int = 250
    enter: float = 0.008
    strong_enter: float = 0.018
    min_start: float = 0.0
    min_fast: float = 0.001
    breadth_enter: float = -0.002
    breadth_needed: int = 1
    confirm: int = 1
    fast_weight: float = 0.45
    medium_weight: float = 0.35
    start_weight: float = 0.20
    rel_weight: float = 0.0
    vol_weight: float = 0.0
    quality_weight: float = 0.0
    ray_bonus: float = 0.0
    selection: Literal["leader", "rayeth", "ray", "ethsol"] = "leader"
    scout_pct: int = 20
    confirm_pct: int = 40
    strong_pct: int = 40
    max_tranches: int = 3
    add_score: float = 0.010
    add_gain: float = 0.002
    add_gap: int = 4
    hard_stop: float = 0.030
    ray_hard_stop: float = 0.045
    trail: float = 9.0
    trail_arm: float = 0.020
    weak_exit: float = -99.0
    weak_gain: float = 0.004
    min_hold: int = 8
    cooldown: int = 6
    reenter: bool = False
    fallback_step: int = 240
    fallback_last: int = 262
    opening_step: int = -1
    opening_pct: int = 20
    dip_enabled: bool = False
    dip_drop: float = -0.040
    dip_fast: float = 0.002
    dip_medium_floor: float = -0.010
    dip_pct: int = 60


class PyramidRotator:
    """Single-asset momentum pyramid with exact-fill-aware research accounting."""

    def __init__(self, params: PyramidParams):
        self.p = params
        self.closes = {asset: [] for asset in UNIVERSE}
        self.confirm = {asset: 0 for asset in UNIVERSE}
        self.engine: ExactLedger | None = None
        self.fallback = False
        self.last_exit_step = -1000
        self.opening_tried = False

    def attach(self, engine: ExactLedger) -> None:
        self.engine = engine

    def since_start(self, asset: str) -> float:
        series = self.closes[asset]
        if len(series) < 2 or series[0] <= 0:
            return 0.0
        return series[-1] / series[0] - 1.0

    def rows(self) -> dict[str, dict[str, float]]:
        raw: dict[str, dict[str, float]] = {}
        trends = {}
        for asset in UNIVERSE:
            series = self.closes[asset]
            fast = ret(series, 8)
            medium = ret(series, 24)
            start = self.since_start(asset)
            trend = self.p.fast_weight * fast + self.p.medium_weight * medium + self.p.start_weight * start
            trends[asset] = trend
            raw[asset] = {
                "fast": fast,
                "medium": medium,
                "start": start,
                "trend": trend,
                "vol": stdev_returns(series, 32),
                "quality": efficiency(series, 32),
            }
        mean_trend = sum(trends.values()) / len(UNIVERSE)
        for asset in UNIVERSE:
            row = raw[asset]
            rel = row["trend"] - mean_trend
            row["rel"] = rel
            row["score"] = (
                row["trend"]
                + self.p.rel_weight * rel
                - self.p.vol_weight * row["vol"]
                + self.p.quality_weight * row["quality"] * 0.01
                + (self.p.ray_bonus if asset == "RAY" else 0.0)
            )
        return raw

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

    def real_buys(self, asset: str):
        assert self.engine is not None
        return [f for f in self.engine.fills if f.asset == asset and f.side == "buy" and f.decided >= 0 and f.btc > 50 * 10**9]

    def entry_stats(self, asset: str) -> tuple[float, int, int]:
        buys = self.real_buys(asset)
        if not buys:
            return (1.0, 0, 0)
        cost = sum(f.btc for f in buys)
        qty = sum(f.qty for f in buys)
        average = cost * 10**12 / qty if qty else buys[-1].price
        return (average, len(buys), buys[-1].step)

    def setup_rows(self, candle: Candle, rows: dict[str, dict[str, float]]) -> bool:
        own = rows[candle.asset]
        breadth = sum(row["start"] > self.p.breadth_enter for row in rows.values())
        setup = (
            own["score"] > self.p.enter
            and own["start"] > self.p.min_start
            and own["fast"] > self.p.min_fast
            and breadth >= self.p.breadth_needed
        )
        self.confirm[candle.asset] = self.confirm[candle.asset] + 1 if setup else 0
        return setup

    def affordable_pct(self, desired: int) -> int:
        """Largest whole pct up to desired that the exact ledger can fund now."""
        assert self.engine is not None
        equity = max(1, self.engine.equity())
        affordable = self.engine.btc * 100 // equity
        if affordable < 20:
            return 0
        return int(min(desired, affordable, 100))

    def buy_decision(self, desired: int) -> object:
        pct = self.affordable_pct(desired)
        if pct == 0:
            return HOLD
        return {"action": "buy", "pct": pct}

    def decide(self, step: int, candle: Candle) -> object:
        assert self.engine is not None
        self.closes[candle.asset].append(candle.c)
        if self.engine.pending:
            return HOLD
        rows = self.rows()
        setup = self.setup_rows(candle, rows)
        pos = self.position_asset()

        if pos is None:
            chosen = self.choose(rows)
            if (
                self.p.opening_step >= 0
                and not self.opening_tried
                and step == self.p.opening_step
                and chosen == candle.asset
                and not any(f.decided >= 0 for f in self.engine.fills)
            ):
                self.opening_tried = True
                self.fallback = False
                return self.buy_decision(self.p.opening_pct)
            had_full_cycle = any(f.side == "sell" and f.decided >= 0 and f.qty > 10**9 for f in self.engine.fills)
            genuine = (
                self.p.entry_start <= step <= self.p.entry_end
                and chosen == candle.asset
                and setup
                and self.confirm[candle.asset] >= self.p.confirm
                and (self.p.reenter or not had_full_cycle)
                and step - self.last_exit_step >= self.p.cooldown
            )
            if genuine:
                self.fallback = False
                desired = self.p.strong_pct if rows[candle.asset]["score"] >= self.p.strong_enter else self.p.scout_pct
                return self.buy_decision(desired)

            series = self.closes[candle.asset]
            dip_entry = False
            if self.p.dip_enabled and len(series) > 64 and self.p.entry_start <= step <= self.p.entry_end:
                r64 = series[-1] / series[-65] - 1.0
                dip_entry = (
                    r64 <= self.p.dip_drop
                    and rows[candle.asset]["fast"] >= self.p.dip_fast
                    and rows[candle.asset]["medium"] >= self.p.dip_medium_floor
                    and not had_full_cycle
                    and step - self.last_exit_step >= self.p.cooldown
                )
            if dip_entry:
                self.fallback = False
                return self.buy_decision(self.p.dip_pct)

            # The eligibility trade is deliberately late and small. It is not a
            # return source; it only prevents a flat no-fill replay from falling
            # behind every trading entry.
            no_trade = not any(f.decided >= 0 for f in self.engine.fills)
            if no_trade and self.p.fallback_step <= step <= self.p.fallback_last and candle.asset == "ETH":
                self.fallback = True
                return {"action": "buy", "pct": 20}
            return HOLD

        if candle.asset != pos:
            return HOLD
        average, tranches, last_buy_step = self.entry_stats(pos)
        buys = self.real_buys(pos)
        first_buy_step = buys[0].step if buys else step
        held = step - first_buy_step
        gain = candle.c / average - 1.0

        if self.fallback:
            if held >= 2:
                return {"action": "sell", "pct": 100}
            return HOLD

        # Add only after both the signal and the position itself confirm. The
        # first ticket therefore buys information cheaply; later tickets carry
        # the convex payoff rather than being another independent prediction.
        if (
            tranches < self.p.max_tranches
            and step <= self.p.entry_end
            and step - last_buy_step >= self.p.add_gap
            and setup
            and rows[pos]["score"] >= self.p.add_score
            and gain >= self.p.add_gain
        ):
            return self.buy_decision(self.p.confirm_pct)

        peak_basis = self.closes[pos][max(0, len(self.closes[pos]) - held - 1) :]
        peak = max([int(average)] + peak_basis)
        peak_gain = peak / average - 1.0
        trailing = peak_gain >= self.p.trail_arm and candle.c / peak - 1.0 <= -self.p.trail
        stop = self.p.ray_hard_stop if pos == "RAY" else self.p.hard_stop
        stopped = gain <= -stop
        weak = held >= self.p.min_hold and rows[pos]["score"] < self.p.weak_exit and gain < self.p.weak_gain
        if trailing or stopped or weak:
            self.last_exit_step = step
            return {"action": "sell", "pct": 100}
        return HOLD


def run_pyramid(steps, params: PyramidParams) -> Result:
    engine = ExactLedger(steps)
    bot = PyramidRotator(params)
    bot.attach(engine)
    engine.run(bot.decide)
    return engine.result()


def variant_specs() -> dict[str, PyramidParams]:
    return {
        "pyr_base": PyramidParams(),
        "pyr_strict": PyramidParams(enter=0.012, strong_enter=0.024, min_start=0.002, min_fast=0.002, breadth_needed=2),
        "pyr_loose": PyramidParams(enter=0.005, strong_enter=0.014),
        "pyr_confirm2": PyramidParams(confirm=2),
        "pyr_ray": PyramidParams(selection="ray"),
        "pyr_rayeth": PyramidParams(selection="rayeth"),
        "pyr_rel": PyramidParams(rel_weight=0.7, vol_weight=0.8, quality_weight=0.4),
        "pyr_wide": PyramidParams(hard_stop=0.045, ray_hard_stop=0.065),
        "pyr_tight": PyramidParams(hard_stop=0.020, ray_hard_stop=0.032),
        "pyr_weak": PyramidParams(weak_exit=-0.004, min_hold=12),
        "pyr_scout40": PyramidParams(scout_pct=40, max_tranches=2),
        "pyr_fullstrong": PyramidParams(strong_pct=100, max_tranches=2),
        "pyr_reenter": PyramidParams(reenter=True, weak_exit=-0.004, min_hold=12),
        "pyr_high": PyramidParams(enter=0.015, strong_enter=0.028, add_score=0.016, min_start=0.002, min_fast=0.002),
        "pyr_rare": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, breadth_needed=2),
        "pyr_rare_ray": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, selection="ray"),
        "pyr_base_weak": PyramidParams(weak_exit=-0.004, min_hold=12),
        "pyr_high_weak": PyramidParams(enter=0.015, strong_enter=0.028, add_score=0.016, min_start=0.002, min_fast=0.002, weak_exit=-0.004, min_hold=12),
        "pyr_loose_weak": PyramidParams(enter=0.005, strong_enter=0.014, weak_exit=-0.004, min_hold=12),
        "pyr_early_high": PyramidParams(entry_end=96, enter=0.015, strong_enter=0.028, add_score=0.016, min_start=0.002, min_fast=0.002),
        "pyr_late_high": PyramidParams(entry_start=32, entry_end=250, enter=0.015, strong_enter=0.028, add_score=0.016, min_start=0.002, min_fast=0.002),
        "pyr_confirm_weak": PyramidParams(confirm=2, weak_exit=-0.004, min_hold=12),
        "pyr_tight_weak": PyramidParams(hard_stop=0.020, ray_hard_stop=0.032, weak_exit=-0.004, min_hold=12),
        "pyr_rare_full": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, breadth_needed=2, scout_pct=100, strong_pct=100, max_tranches=1),
        "pyr_rare_40": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, breadth_needed=2, scout_pct=40, strong_pct=60, max_tranches=2),
        "pyr_rare_flatstop": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, breadth_needed=2, weak_exit=-0.002, weak_gain=0.002, min_hold=16),
        "pyr_high_full": PyramidParams(enter=0.015, strong_enter=0.028, add_score=0.016, min_start=0.002, min_fast=0.002, scout_pct=100, strong_pct=100, max_tranches=1),
        "pyr_high_6040": PyramidParams(enter=0.015, strong_enter=0.028, add_score=0.016, min_start=0.002, min_fast=0.002, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2),
        "pyr_high_4040": PyramidParams(enter=0.015, strong_enter=0.028, add_score=0.016, min_start=0.002, min_fast=0.002, scout_pct=40, strong_pct=60, confirm_pct=40, max_tranches=2),
        "pyr_rare_6040": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2, selection="ray"),
        "pyr_high_ray": PyramidParams(enter=0.015, strong_enter=0.028, add_score=0.016, min_start=0.002, min_fast=0.002, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2, selection="ray"),
        "pyr_high_vol": PyramidParams(enter=0.015, strong_enter=0.028, add_score=0.016, min_start=0.002, min_fast=0.002, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2, vol_weight=1.2, quality_weight=0.4),
        "pyr_rare6040_tr5": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2, selection="ray", trail=0.050, trail_arm=0.018),
        "pyr_rare6040_tr7": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2, selection="ray", trail=0.070, trail_arm=0.018),
        "pyr_high6040_tr5": PyramidParams(enter=0.015, strong_enter=0.028, add_score=0.016, min_start=0.002, min_fast=0.002, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2, trail=0.050, trail_arm=0.018),
        "pyr_high6040_stop4": PyramidParams(enter=0.015, strong_enter=0.028, add_score=0.016, min_start=0.002, min_fast=0.002, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2, hard_stop=0.028, ray_hard_stop=0.040),
        "pyr_rare6040_leader_tr5": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2, trail=0.050, trail_arm=0.018),
        "pyr_rare6040_open20": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2, trail=0.050, trail_arm=0.018, opening_step=4, opening_pct=20),
        "pyr_rare6040_open40": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2, trail=0.050, trail_arm=0.018, opening_step=4, opening_pct=40),
        "pyr_main_dip": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2, trail=0.050, trail_arm=0.018, dip_enabled=True),
        "pyr_dip_only": PyramidParams(enter=0.99, strong_enter=1.0, add_score=0.99, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=1, trail=0.050, trail_arm=0.018, dip_enabled=True),
        "pyr_main_dip40": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2, trail=0.050, trail_arm=0.018, dip_enabled=True, dip_pct=40),
        "pyr_main_dipstrict": PyramidParams(enter=0.020, strong_enter=0.032, add_score=0.020, min_start=0.004, min_fast=0.003, scout_pct=60, strong_pct=80, confirm_pct=40, max_tranches=2, trail=0.050, trail_arm=0.018, dip_enabled=True, dip_drop=-0.060, dip_fast=0.003, dip_medium_floor=-0.005),
    }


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
    result = run_pyramid(ensure_windows(stride)[start_index][1], variant_specs()[name])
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
