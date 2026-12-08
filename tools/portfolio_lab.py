"""Portfolio-level v5 research laboratory.

This module is development tooling, not the deliverable runtime.  It extends the
single-position v4 research frame with causal multi-asset allocation, discrete
20..100 percent orders, cost-aware pyramiding, scale-outs, and risk exits.  The
exact integer replay in ledger_lab.py remains the final validation layer.
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import statistics
import time
from dataclasses import dataclass
from typing import Literal, Sequence

from external_market import load_external_series, rolling_windows
from ledger_lab import Candle, UNIVERSE, load_practice, quantile
from regime_lab import FastLedger, FastResult, efficiency, returns, stdev_returns

HOLD = {"action": "hold"}


@dataclass(frozen=True)
class PortfolioParams:
    entry_start: int = 8
    entry_end: int = 250
    fast_weight: float = 0.45
    medium_weight: float = 0.35
    start_weight: float = 0.20
    rel_weight: float = 0.30
    vol_weight: float = 0.30
    quality_weight: float = 0.20
    entry_mode: Literal["leader", "each", "basket"] = "leader"
    selection_mode: Literal["score", "laggard", "catchup", "hybrid"] = "score"
    momentum_override: float = 99.0
    laggard_min_start: float = -99.0
    catchup_enter: float = 0.0
    spread_min: float = 0.0
    solo_enter: float = 0.020
    broad_enter: float = 0.007
    strong_enter: float = 0.032
    broad_strong_enter: float = 0.020
    min_fast: float = 0.002
    broad_min_fast: float = 0.001
    max_fast: float = 99.0
    min_medium: float = -0.002
    min_start_solo: float = 0.004
    min_start_broad: float = -0.002
    breadth_trend: float = 0.0
    breadth_needed: int = 2
    broad_mean: float = 0.002
    sync_fast: float = 0.003
    sync_needed: int = 2
    broad_mode: Literal["either", "both", "trend", "sync"] = "either"
    confirm: int = 1
    scout_pct: int = 20
    strong_pct: int = 80
    basket_pct: int = 20
    max_gross: float = 1.0
    max_positions: int = 1
    concurrent_pending: bool = False
    max_tranches: int = 3
    add_pct: int = 30
    add_score: float = 0.018
    add_gain: float = 0.002
    add_gap: int = 6
    add_requires_broad: bool = True
    hard_stop: float = 0.020
    ray_hard_stop: float = 0.032
    trail: float = 0.050
    ray_trail: float = 0.050
    trail_arm: float = 0.018
    weak_exit: float = -99.0
    weak_gain: float = 0.002
    min_hold: int = 12
    cooldown: int = 6
    max_cycles: int = 1
    end_exit_step: int = 276
    end_exit_score: float = -99.0
    end_trail_step: int = 260
    end_trail: float = 0.015
    profit_one: float = 99.0
    profit_one_pct: int = 20
    profit_two: float = 99.0
    profit_two_pct: int = 20
    profit_min_position: float = 0.0
    breakout_width: int = 0
    min_breakout: float = -99.0
    close_pos_min: float = 0.0
    vol_cap: float = 99.0
    dip_enabled: bool = True
    dip_drop: float = -0.060
    dip_fast: float = 0.003
    dip_medium_floor: float = -0.005
    dip_pct: int = 60
    fallback_step: int = 282
    fallback_last: int = 286
    selection: tuple[str, ...] = UNIVERSE


def local_drawdown(series: Sequence[int], width: int) -> float:
    if not series:
        return 0.0
    segment = series[-width:]
    return series[-1] / max(segment) - 1.0


def close_position(candle: Candle) -> float:
    if candle.h <= candle.l:
        return 0.5
    return (candle.c - candle.l) / (candle.h - candle.l)


class PortfolioAllocator:
    """Causal multi-asset regime allocator used to test v5 hypotheses."""

    def __init__(self, params: PortfolioParams):
        self.p = params
        self.candles: dict[str, list[Candle]] = {asset: [] for asset in UNIVERSE}
        self.closes: dict[str, list[int]] = {asset: [] for asset in UNIVERSE}
        self.confirm = {asset: 0 for asset in UNIVERSE}
        self.engine: FastLedger | None = None
        self.last_exit_step = -1000
        self.cycles = 0
        self.fallback = False
        self.costs: dict[str, dict[str, float]] = {}
        self.processed_fills = 0

    def attach(self, engine: FastLedger) -> None:
        self.engine = engine

    def since_start(self, asset: str) -> float:
        series = self.closes[asset]
        if len(series) < 2 or series[0] <= 0:
            return 0.0
        return series[-1] / series[0] - 1.0

    def breakout(self, asset: str) -> float:
        width = self.p.breakout_width
        series = self.closes[asset]
        if width <= 1 or len(series) <= width:
            return 0.0
        prior = max(series[-width - 1 : -1])
        return series[-1] / prior - 1.0 if prior > 0 else 0.0

    def rows(self) -> dict[str, dict[str, float]]:
        raw: dict[str, dict[str, float]] = {}
        trends: dict[str, float] = {}
        for asset in UNIVERSE:
            series = self.closes[asset]
            fast = returns(series, 8)
            medium = returns(series, 24)
            start = self.since_start(asset)
            trend = self.p.fast_weight * fast + self.p.medium_weight * medium + self.p.start_weight * start
            trends[asset] = trend
            rows = self.candles[asset]
            raw[asset] = {
                "fast": fast,
                "medium": medium,
                "start": start,
                "trend": trend,
                "vol": stdev_returns(series, 32),
                "quality": efficiency(series, 32),
                "dd32": local_drawdown(series, 32),
                "breakout": self.breakout(asset),
                "close_pos": close_position(rows[-1]) if rows else 0.5,
            }
        mean_trend = sum(trends.values()) / len(UNIVERSE)
        for asset in UNIVERSE:
            row = raw[asset]
            row["rel"] = row["trend"] - mean_trend
            row["score"] = (
                row["trend"]
                + self.p.rel_weight * row["rel"]
                - self.p.vol_weight * row["vol"]
                + self.p.quality_weight * row["quality"] * 0.01
            )
        return raw

    def breadth(self, rows: dict[str, dict[str, float]]) -> tuple[int, int, float]:
        count = sum(row["trend"] > self.p.breadth_trend for row in rows.values())
        sync = sum(row["fast"] > self.p.sync_fast for row in rows.values())
        mean = sum(row["trend"] for row in rows.values()) / len(UNIVERSE)
        return count, sync, mean

    def broad_active(self, rows: dict[str, dict[str, float]]) -> bool:
        count, sync, mean = self.breadth(rows)
        trend_ok = count >= self.p.breadth_needed and mean >= self.p.broad_mean
        sync_ok = sync >= self.p.sync_needed
        if self.p.broad_mode == "both":
            return trend_ok and sync_ok
        if self.p.broad_mode == "trend":
            return trend_ok
        if self.p.broad_mode == "sync":
            return sync_ok
        return trend_ok or sync_ok

    def update_costs(self) -> None:
        assert self.engine is not None
        for fill in self.engine.fills[self.processed_fills :]:
            if fill.decided < 0:
                continue
            if fill.side == "buy":
                cost = self.costs.setdefault(
                    fill.asset,
                    {
                        "spend": 0.0,
                        "qty": 0.0,
                        "tranches": 0.0,
                        "first": float(fill.step),
                        "last": float(fill.step),
                        "peak": float(fill.price),
                        "took_one": 0.0,
                        "took_two": 0.0,
                        "fallback": 1.0 if self.fallback else 0.0,
                    },
                )
                cost["spend"] += fill.amount
                cost["qty"] += fill.qty
                cost["tranches"] += 1.0
                cost["last"] = float(fill.step)
                cost["peak"] = max(cost["peak"], float(fill.price))
            else:
                cost = self.costs.get(fill.asset)
                if cost is not None and cost["qty"] > 0 and fill.qty > 0:
                    fraction = min(1.0, fill.qty / cost["qty"])
                    cost["spend"] *= 1.0 - fraction
                    cost["qty"] *= 1.0 - fraction
                if self.engine.units[fill.asset] <= 1e-14:
                    # A cycle is a round trip from flat to exposed and back to
                    # flat.  In a multi-asset sleeve, closing one leg while
                    # another remains invested must not consume the cycle.
                    if not self.fallback and all(self.engine.units[name] <= 1e-14 for name in UNIVERSE):
                        self.cycles += 1
                        self.last_exit_step = float(fill.step)
                    self.costs.pop(fill.asset, None)
        self.processed_fills = len(self.engine.fills)

    def position_value(self, asset: str) -> float:
        assert self.engine is not None
        return self.engine.position_value(asset)

    def meaningful_positions(self) -> list[str]:
        assert self.engine is not None
        equity = max(1e-15, self.engine.equity())
        return [
            asset
            for asset in UNIVERSE
            if self.engine.units[asset] > 0 and self.position_value(asset) * 1000 >= equity
        ]

    def pending_buys(self) -> float:
        assert self.engine is not None
        return sum(order["amount"] for order in self.engine.pending if order["side"] == "buy")

    def gross_exposure(self) -> float:
        assert self.engine is not None
        equity = max(1e-15, self.engine.equity())
        invested = sum(self.position_value(asset) for asset in UNIVERSE)
        return (invested + self.pending_buys()) / equity

    def affordable_pct(self, desired: int) -> int:
        assert self.engine is not None
        equity = max(1e-15, self.engine.equity())
        cash_available = max(0.0, self.engine.cash - self.pending_buys())
        affordable = int(cash_available * 100.0 / equity)
        if affordable < 20:
            return 0
        return max(20, min(desired, affordable, 100))

    def buy(self, desired: int) -> object:
        pct = self.affordable_pct(desired)
        if pct < 20:
            return HOLD
        assert self.engine is not None
        amount = self.engine.equity() * pct / 100.0
        if amount > self.engine.cash - self.pending_buys() + 1e-15:
            return HOLD
        return {"action": "buy", "pct": pct}

    def entry_setup(self, candle: Candle, rows: dict[str, dict[str, float]]) -> tuple[bool, bool]:
        own = rows[candle.asset]
        broad = self.broad_active(rows)
        threshold = self.p.broad_enter if broad else self.p.solo_enter
        min_fast = self.p.broad_min_fast if broad else self.p.min_fast
        min_start = self.p.min_start_broad if broad else self.p.min_start_solo
        # Catch-up entries are cross-sectional, not relative-strength entries:
        # their raw trend must be real, but the relative-strength penalty that
        # selects the momentum leader must not disqualify the laggard itself.
        signal = own["score"] if self.p.selection_mode == "score" else own["trend"]
        if self.p.selection_mode != "score":
            threshold = self.p.catchup_enter if broad else self.p.solo_enter
        setup = (
            signal > threshold
            and own["fast"] > min_fast
            and own["fast"] <= self.p.max_fast
            and own["medium"] > self.p.min_medium
            and own["start"] > min_start
            and own["start"] > self.p.laggard_min_start
            and own["breakout"] >= self.p.min_breakout
            and own["close_pos"] >= self.p.close_pos_min
            and own["vol"] <= self.p.vol_cap
        )
        if self.p.selection_mode in ("laggard", "catchup") and not broad:
            setup = False
        self.confirm[candle.asset] = self.confirm[candle.asset] + 1 if setup else 0
        return setup, broad

    def catchup_choice(self, rows: dict[str, dict[str, float]]) -> str:
        return min(self.p.selection, key=lambda asset: (rows[asset]["start"], rows[asset]["trend"]))

    def choose(self, rows: dict[str, dict[str, float]]) -> str:
        leader = max(self.p.selection, key=lambda asset: rows[asset]["score"])
        if self.p.selection_mode == "score":
            return leader
        laggard = self.catchup_choice(rows)
        if self.p.selection_mode == "laggard":
            return laggard
        if self.p.selection_mode == "catchup":
            return laggard if rows[laggard]["fast"] > self.p.broad_min_fast else leader
        if rows[leader]["score"] >= self.p.momentum_override:
            return leader
        return laggard if rows[laggard]["trend"] > self.p.broad_enter else leader

    def entry_allowed_asset(self, candle: Candle, rows: dict[str, dict[str, float]]) -> bool:
        if candle.asset not in self.p.selection:
            return False
        if self.p.entry_mode == "leader":
            chosen = self.choose(rows)
            if chosen != candle.asset:
                return False
            if self.p.selection_mode != "score" and chosen == self.catchup_choice(rows):
                starts = [rows[asset]["start"] for asset in self.p.selection]
                return max(starts) - min(starts) >= self.p.spread_min
            return True
        if self.p.entry_mode == "basket":
            positions = set(self.meaningful_positions())
            if candle.asset in positions:
                return False
            ranked = sorted(self.p.selection, key=lambda asset: rows[asset]["score"], reverse=True)
            open_slots = max(0, self.p.max_positions - len(positions))
            return candle.asset in ranked[: max(1, open_slots)]
        return True

    def genuine_entry(self, step: int, candle: Candle, rows: dict[str, dict[str, float]], setup: bool, broad: bool) -> object:
        if not (
            self.p.entry_start <= step <= self.p.entry_end
            and setup
            and self.confirm[candle.asset] >= self.p.confirm
            and self.cycles < self.p.max_cycles
            and step - self.last_exit_step >= self.p.cooldown
            and self.entry_allowed_asset(candle, rows)
        ):
            return HOLD
        positions = self.meaningful_positions()
        if candle.asset in positions or len(positions) >= self.p.max_positions:
            return HOLD
        if self.gross_exposure() >= self.p.max_gross - 1e-12:
            return HOLD
        strong_limit = self.p.broad_strong_enter if broad else self.p.strong_enter
        strength = rows[candle.asset]["score"]
        if self.p.entry_mode == "basket":
            desired = self.p.basket_pct
        else:
            desired = self.p.strong_pct if strength >= strong_limit else self.p.scout_pct
        remaining = self.p.max_gross - self.gross_exposure()
        assert self.engine is not None
        desired = min(desired, int(remaining * 100))
        return self.buy(desired)

    def dip_entry(self, step: int, candle: Candle, rows: dict[str, dict[str, float]]) -> object:
        if not self.p.dip_enabled or not (self.p.entry_start <= step <= self.p.entry_end):
            return HOLD
        series = self.closes[candle.asset]
        if len(series) <= 64 or self.cycles >= self.p.max_cycles or step - self.last_exit_step < self.p.cooldown:
            return HOLD
        if candle.asset in self.meaningful_positions() or len(self.meaningful_positions()) >= self.p.max_positions:
            return HOLD
        deep = returns(series, 64) <= self.p.dip_drop
        own = rows[candle.asset]
        stabilizing = own["fast"] >= self.p.dip_fast and own["medium"] >= self.p.dip_medium_floor
        if deep and stabilizing:
            return self.buy(self.p.dip_pct)
        return HOLD

    def fallback_entry(self, step: int, candle: Candle, rows: dict[str, dict[str, float]]) -> object:
        assert self.engine is not None
        no_trade = not any(fill.decided >= 0 for fill in self.engine.fills)
        if not (no_trade and self.p.fallback_step <= step <= self.p.fallback_last):
            return HOLD
        calmest = min(UNIVERSE, key=lambda asset: rows[asset]["vol"])
        if candle.asset == calmest or step >= self.p.fallback_last:
            self.fallback = True
            return {"action": "buy", "pct": 20}
        return HOLD

    def exit_or_add(self, step: int, candle: Candle, rows: dict[str, dict[str, float]], setup: bool) -> object:
        assert self.engine is not None
        asset = candle.asset
        if asset not in self.meaningful_positions():
            return HOLD
        self.update_costs()
        cost = self.costs.get(asset)
        if cost is None or cost["qty"] <= 0:
            return HOLD
        held = step - int(cost["first"])
        average = cost["spend"] / cost["qty"]
        gain = candle.c / average - 1.0
        own = rows[asset]

        if self.fallback or cost.get("fallback", 0.0):
            return {"action": "sell", "pct": 100}

        equity = max(1e-15, self.engine.equity())
        large_enough_to_scale = self.position_value(asset) / equity >= self.p.profit_min_position
        if large_enough_to_scale and gain >= self.p.profit_one and not cost.get("took_one", 0.0):
            cost["took_one"] = 1.0
            return {"action": "sell", "pct": self.p.profit_one_pct}
        if large_enough_to_scale and gain >= self.p.profit_two and not cost.get("took_two", 0.0):
            cost["took_two"] = 1.0
            return {"action": "sell", "pct": self.p.profit_two_pct}

        if (
            cost["tranches"] < self.p.max_tranches
            and step <= self.p.entry_end
            and step - int(cost["last"]) >= self.p.add_gap
            and setup
            and (not self.p.add_requires_broad or self.broad_active(rows))
            and own["score"] >= self.p.add_score
            and gain >= self.p.add_gain
            and self.gross_exposure() < self.p.max_gross - 0.19
        ):
            return self.buy(self.p.add_pct)

        cost["peak"] = max(cost["peak"], float(candle.c))
        peak_gain = cost["peak"] / average - 1.0
        retreat = candle.c / cost["peak"] - 1.0
        trail_width = self.p.ray_trail if asset == "RAY" else self.p.trail
        trailing = peak_gain >= self.p.trail_arm and retreat <= -trail_width
        stop = self.p.ray_hard_stop if asset == "RAY" else self.p.hard_stop
        stopped = gain <= -stop
        weak = held >= self.p.min_hold and own["score"] < self.p.weak_exit and gain < self.p.weak_gain
        endgame = step >= self.p.end_exit_step and own["score"] < self.p.end_exit_score
        end_trailing = step >= self.p.end_trail_step and retreat <= -self.p.end_trail
        if trailing or stopped or weak or endgame or end_trailing:
            return {"action": "sell", "pct": 100}
        return HOLD

    def decide(self, step: int, candle: Candle) -> object:
        assert self.engine is not None
        self.candles[candle.asset].append(candle)
        self.closes[candle.asset].append(candle.c)
        self.update_costs()
        if self.engine.pending and not self.p.concurrent_pending:
            return HOLD
        rows = self.rows()
        setup, broad = self.entry_setup(candle, rows)
        answer = self.exit_or_add(step, candle, rows, setup)
        if answer is not HOLD:
            return answer
        answer = self.genuine_entry(step, candle, rows, setup, broad)
        if answer is not HOLD:
            self.fallback = False
            return answer
        answer = self.dip_entry(step, candle, rows)
        if answer is not HOLD:
            self.fallback = False
            return answer
        return self.fallback_entry(step, candle, rows)


def run_portfolio(steps: Sequence[Sequence[Candle]], params: PortfolioParams) -> FastResult:
    engine = FastLedger(steps)
    bot = PortfolioAllocator(params)
    bot.attach(engine)
    engine.run(bot.decide)
    return engine.result()


def spec(**changes) -> PortfolioParams:
    base = PortfolioParams()
    values = dict(base.__dict__)
    values.update(changes)
    return PortfolioParams(**values)


def variant_specs() -> dict[str, PortfolioParams]:
    # The dataclass defaults are the validated v4 final core.  Variants below
    # change one hypothesis at a time so the scan reads as an ablation rather
    # than as a bag of tuned constants.
    core: dict[str, object] = {}
    return {
        "v5_single_core": spec(**core),
        "v5_single_profit": spec(**core, profit_one=0.025, profit_one_pct=20, profit_two=0.055, profit_two_pct=20),
        "v5_single_trail35": spec(**core, trail=0.035, ray_trail=0.045),
        "v5_single_maxfast": spec(**core, max_fast=0.018),
        "v5_single_breakout": spec(**core, breakout_width=24, min_breakout=-0.001, close_pos_min=0.45),
        "v5_each20x3": spec(**core, entry_mode="each", scout_pct=20, strong_pct=20, max_positions=3, max_gross=0.60, concurrent_pending=True),
        "v5_basket20x3": spec(**core, entry_mode="basket", basket_pct=20, max_positions=3, max_gross=0.60, concurrent_pending=True),
        "v5_basket20x3_profit": spec(**core, entry_mode="basket", basket_pct=20, max_positions=3, max_gross=0.60, concurrent_pending=True, profit_one=0.025, profit_one_pct=20),
        "v5_basket20x3_trail35": spec(**core, entry_mode="basket", basket_pct=20, max_positions=3, max_gross=0.60, concurrent_pending=True, trail=0.035, ray_trail=0.045),
        "v5_basket20x3_breakout": spec(**core, entry_mode="basket", basket_pct=20, max_positions=3, max_gross=0.60, concurrent_pending=True, breakout_width=24, min_breakout=-0.001, close_pos_min=0.45),
        "v5_basket20x3_nodip": spec(**core, entry_mode="basket", basket_pct=20, max_positions=3, max_gross=0.60, concurrent_pending=True, dip_enabled=False),
        "v5_laggard20": spec(selection_mode="laggard", entry_start=16, entry_end=96),
        "v5_laggard40": spec(selection_mode="laggard", entry_start=16, entry_end=96, scout_pct=40),
        "v5_laggard60": spec(selection_mode="laggard", entry_start=16, entry_end=96, scout_pct=60),
        "v5_catchup40": spec(selection_mode="catchup", entry_start=16, entry_end=96, scout_pct=40),
        "v5_hybrid40": spec(selection_mode="hybrid", momentum_override=0.025, entry_start=16, entry_end=96, scout_pct=40),
        "v5_laggard40_trail3": spec(selection_mode="laggard", entry_start=16, entry_end=96, scout_pct=40, trail=0.030, ray_trail=0.040),
        "v5_laggard40_profit": spec(selection_mode="laggard", entry_start=16, entry_end=96, scout_pct=40, profit_one=0.025, profit_two=0.055, profit_min_position=0.35),
        "v5_laggard40_cycles2": spec(selection_mode="laggard", entry_start=16, entry_end=160, scout_pct=40, max_cycles=2),
        "v5_lag_open40": spec(selection_mode="laggard", entry_start=16, entry_end=96, scout_pct=40, min_start_broad=-0.010, laggard_min_start=-0.020),
        "v5_lag_spread40": spec(selection_mode="laggard", entry_start=16, entry_end=96, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020),
        "v5_lag_deep40": spec(selection_mode="laggard", entry_start=16, entry_end=96, scout_pct=40, spread_min=0.010, min_start_broad=-0.015, laggard_min_start=-0.030, catchup_enter=-0.002),
        "v5_catch_open40": spec(selection_mode="catchup", entry_start=16, entry_end=96, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020),
        "v5_hybrid_open40": spec(selection_mode="hybrid", momentum_override=0.025, entry_start=16, entry_end=96, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020),
        "v5_lag_spread40_t3": spec(selection_mode="laggard", entry_start=16, entry_end=96, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020, trail=0.030, ray_trail=0.040),
        "v5_lag_spread40_t3h4": spec(selection_mode="laggard", entry_start=16, entry_end=96, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020, trail=0.030, ray_trail=0.040, hard_stop=0.025, ray_hard_stop=0.040),
        "v5_hyb_ov20": spec(selection_mode="hybrid", momentum_override=0.020, entry_start=16, entry_end=96, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020),
        "v5_hyb_ov30": spec(selection_mode="hybrid", momentum_override=0.030, entry_start=16, entry_end=96, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020),
        "v5_hyb_ov40": spec(selection_mode="hybrid", momentum_override=0.040, entry_start=16, entry_end=96, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020),
        "v5_hyb_mf18": spec(selection_mode="hybrid", momentum_override=0.025, max_fast=0.018, entry_start=16, entry_end=96, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020),
        "v5_hyb_mf14": spec(selection_mode="hybrid", momentum_override=0.025, max_fast=0.014, entry_start=16, entry_end=96, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020),
        "v5_hyb_profit": spec(selection_mode="hybrid", momentum_override=0.025, entry_start=16, entry_end=96, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020, profit_one=0.025, profit_two=0.055, profit_min_position=0.35),
        "v5_hyb_wide": spec(selection_mode="hybrid", momentum_override=0.025, entry_start=16, entry_end=120, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020, hard_stop=0.025, ray_hard_stop=0.040),
        "v5_hyb_c2": spec(selection_mode="hybrid", momentum_override=0.025, entry_start=16, entry_end=140, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020, max_cycles=2),
        "v5_hyb_mf14_c2": spec(selection_mode="hybrid", momentum_override=0.025, max_fast=0.014, entry_start=16, entry_end=140, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020, max_cycles=2),
        "v5_hyb_mf18_c2": spec(selection_mode="hybrid", momentum_override=0.025, max_fast=0.018, entry_start=16, entry_end=140, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020, max_cycles=2),
        "v5_hyb_mf14_c2_profit": spec(selection_mode="hybrid", momentum_override=0.025, max_fast=0.014, entry_start=16, entry_end=140, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020, max_cycles=2, profit_one=0.025, profit_two=0.055, profit_min_position=0.35),
        "v5_hyb_mf14_profit": spec(selection_mode="hybrid", momentum_override=0.025, max_fast=0.014, entry_start=16, entry_end=96, scout_pct=40, spread_min=0.006, min_start_broad=-0.010, laggard_min_start=-0.020, profit_one=0.025, profit_two=0.055, profit_min_position=0.35),
    }


SERIES = None
WINDOWS: dict[int, list[tuple[int, list[list[Candle]]]]] = {}


def ensure_windows(stride: int):
    global SERIES
    if SERIES is None:
        SERIES = load_external_series()
    if stride not in WINDOWS:
        WINDOWS[stride] = rolling_windows(SERIES, stride=stride)
    return WINDOWS[stride]


def run_one(task: tuple[str, int, int]) -> tuple[str, int, tuple[float, float, float, int, int, float]]:
    name, stride, start_index = task
    result = run_portfolio(ensure_windows(stride)[start_index][1], variant_specs()[name])
    return name, start_index, (result.score, result.final, result.drawdown, result.trades, result.rejected, result.fees)


def percentile_rows(name: str, rows: list[tuple[float, float, float, int, int, float]]) -> str:
    score = [row[0] for row in rows]
    final = [row[1] for row in rows]
    dd = [row[2] for row in rows]
    trades = [row[3] for row in rows]
    rejected = sum(row[4] for row in rows)
    fees = sum(row[5] for row in rows) / len(rows)
    return (
        f"{name:24s} mean {sum(score)/len(score):.4f} med {quantile(score,.5):.4f} "
        f"p10 {quantile(score,.1):.4f} p90 {quantile(score,.9):.4f} p97 {quantile(score,.97):.4f} max {max(score):.4f} "
        f"pos {sum(x > 1 for x in score):3d} s105 {sum(x > 1.05 for x in score):3d} s110 {sum(x > 1.10 for x in score):3d} "
        f"finalmed {quantile(final,.5):.4f} ddmed {quantile(dd,.5):6.2%} trmed {quantile(trades,.5):2.0f} rej {rejected} fees {fees:.4f}"
    )


def practice_row(name: str, params: PortfolioParams) -> str:
    result = run_portfolio(load_practice(), params)
    return (
        f"{name:24s} practice score {result.score:.6f} final {result.final:.6f} "
        f"dd {result.drawdown:.2%} trades {result.trades} rej {result.rejected}"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stride", type=int, default=96)
    parser.add_argument("--variants", nargs="*", default=None)
    parser.add_argument("--practice", action="store_true")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    specs = variant_specs()
    names = args.variants or list(specs)
    if args.practice:
        for name in names:
            print(practice_row(name, specs[name]))
        return 0
    windows = ensure_windows(args.stride)
    tasks = [(name, args.stride, start_index) for name in names for start_index in range(len(windows))]
    began = time.time()
    with mp.Pool(processes=min(args.jobs, mp.cpu_count())) as pool:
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
