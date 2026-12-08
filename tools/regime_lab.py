"""Fast rolling-window research for the v4 breadth-conditioned regime allocator.

The exact integer replay in ledger_lab.py is the final arbiter. This laboratory uses
floating-point value fractions so hundreds of interpretable candidates can be
falsified across overlapping historical windows before any rule reaches main.ts.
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

HOLD = {"action": "hold"}
FEE = 0.003
KEEP = 1.0 - FEE


@dataclass(frozen=True)
class RegimeParams:
    entry_start: int = 8
    entry_end: int = 250
    fast_weight: float = 0.45
    medium_weight: float = 0.35
    start_weight: float = 0.20
    rel_weight: float = 0.35
    vol_weight: float = 0.35
    quality_weight: float = 0.20
    ray_bonus: float = 0.0
    entry_uses_score: bool = True
    solo_enter: float = 0.020
    broad_enter: float = 0.010
    strong_enter: float = 0.032
    broad_strong_enter: float = 0.020
    min_fast: float = 0.002
    broad_min_fast: float = 0.001
    min_medium: float = -0.002
    min_start_solo: float = 0.004
    min_start_broad: float = -0.002
    breadth_trend: float = 0.0
    breadth_needed: int = 2
    broad_mean: float = 0.003
    sync_fast: float = 0.004
    sync_needed: int = 2
    broad_mode: Literal["either", "both", "trend", "sync"] = "either"
    confirm: int = 1
    scout_pct: int = 60
    strong_pct: int = 80
    max_tranches: int = 2
    add_pct: int = 40
    add_score: float = 0.018
    add_gain: float = 0.002
    add_gap: int = 4
    add_requires_broad: bool = False
    hard_stop: float = 0.030
    ray_hard_stop: float = 0.045
    trail: float = 0.050
    trail_arm: float = 0.018
    weak_exit: float = -99.0
    weak_gain: float = 0.002
    min_hold: int = 12
    cooldown: int = 6
    max_cycles: int = 1
    rotate: bool = False
    rotate_edge: float = 0.018
    rotate_enter: float = 0.012
    rotate_min_hold: int = 16
    dip_enabled: bool = True
    dip_drop: float = -0.060
    dip_fast: float = 0.003
    dip_medium_floor: float = -0.005
    dip_pct: int = 60
    end_exit_step: int = 276
    end_exit_score: float = -99.0
    end_trail_step: int = 260
    end_trail: float = 99.0
    profit_one: float = 99.0
    profit_one_pct: int = 20
    profit_two: float = 99.0
    profit_two_pct: int = 20
    fallback_step: int = 282
    fallback_last: int = 286
    selection: Literal["leader", "rayeth", "ethsol", "ray"] = "leader"


@dataclass(frozen=True)
class FastFill:
    step: int
    asset: str
    side: str
    amount: float
    price: int
    decided: int
    qty: float = 0.0


@dataclass(frozen=True)
class FastResult:
    score: float
    final: float
    drawdown: float
    trades: int
    rejected: int
    fees: float
    curve: tuple[float, ...]
    fills: tuple[FastFill, ...]


class FastLedger:
    """Small float ledger for ranking candidates before exact integer validation."""

    def __init__(self, steps: Sequence[Sequence[Candle]]):
        self.steps = steps
        self.cash = 1.0
        self.units = {asset: 0.0 for asset in UNIVERSE}
        self.latest: dict[str, int] = {}
        self.pending: list[dict] = []
        self.curve = [1.0]
        self.fills: list[FastFill] = []
        self.rejected = 0
        self.fees = 0.0
        self.trades = 0

    def equity(self) -> float:
        total = self.cash
        for asset, units in self.units.items():
            if units:
                total += units * self.latest[asset]
        return total

    def position_value(self, asset: str) -> float:
        units = self.units[asset]
        return units * self.latest[asset] if units else 0.0

    def run(self, decide) -> None:
        last = len(self.steps) - 1
        for step_index, step in enumerate(self.steps):
            self.fill(step_index, step)
            for candle in step:
                self.latest[candle.asset] = candle.c
                self.decide_one(step_index, candle, decide(step_index, candle), step_index == last)
            self.curve.append(self.equity())
        self.pending.clear()
        for asset in UNIVERSE:
            units = self.units[asset]
            if units <= 0:
                continue
            gross = units * self.latest[asset]
            proceeds = gross * KEEP
            self.cash += proceeds
            self.fees += gross - proceeds
            self.units[asset] = 0.0
            self.fills.append(FastFill(last, asset, "sell", gross, self.latest[asset], -1, units))
        self.curve.append(self.cash)

    def decide_one(self, step: int, candle: Candle, answer: object, is_last: bool) -> None:
        if not isinstance(answer, dict):
            self.rejected += 1
            return
        action = answer.get("action")
        if action == "hold":
            return
        pct = answer.get("pct")
        if action not in ("buy", "sell") or not isinstance(pct, int) or pct < 20 or pct > 100 or is_last:
            self.rejected += 1
            return
        amount = self.equity() * pct / 100.0
        if action == "buy":
            waiting = sum(order["amount"] for order in self.pending if order["side"] == "buy")
            if amount > self.cash - waiting + 1e-15:
                self.rejected += 1
                return
            self.pending.append({"asset": candle.asset, "side": "buy", "amount": amount, "step": step})
            return
        waiting_sell = sum(order["qty"] for order in self.pending if order["side"] == "sell" and order["asset"] == candle.asset)
        left = self.units[candle.asset] - waiting_sell
        if left <= 0 or candle.c <= 0:
            self.rejected += 1
            return
        qty = amount / candle.c
        if qty <= 0:
            self.rejected += 1
            return
        self.pending.append({"asset": candle.asset, "side": "sell", "qty": min(qty, left), "step": step})

    def fill(self, step: int, row: Sequence[Candle]) -> None:
        opens = {candle.asset: candle.o for candle in row}
        for order in self.pending:
            open_price = opens.get(order["asset"])
            if open_price is None or open_price <= 0:
                self.rejected += 1
                continue
            if order["side"] == "buy":
                amount = order["amount"]
                qty = amount * KEEP / open_price
                if qty <= 0:
                    self.rejected += 1
                    continue
                self.cash -= amount
                self.units[order["asset"]] += qty
                self.fees += amount * FEE
                self.fills.append(FastFill(step, order["asset"], "buy", amount, open_price, order["step"], qty))
            else:
                qty = min(order["qty"], self.units[order["asset"]])
                gross = qty * open_price
                proceeds = gross * KEEP
                self.units[order["asset"]] -= qty
                self.cash += proceeds
                self.fees += gross - proceeds
                self.fills.append(FastFill(step, order["asset"], "sell", gross, open_price, order["step"], qty))
            self.trades += 1
        self.pending.clear()

    def result(self) -> FastResult:
        peak = self.curve[0]
        worst = 1.0
        for equity in self.curve:
            peak = max(peak, equity)
            worst = min(worst, equity / peak)
        final = self.curve[-1]
        return FastResult(
            score=final * worst,
            final=final,
            drawdown=1.0 - worst,
            trades=self.trades,
            rejected=self.rejected,
            fees=self.fees,
            curve=tuple(self.curve),
            fills=tuple(self.fills),
        )


def returns(series: Sequence[int], back: int) -> float:
    if len(series) <= back or series[-1 - back] <= 0:
        return 0.0
    return series[-1] / series[-1 - back] - 1.0


def stdev_returns(series: Sequence[int], width: int) -> float:
    if len(series) < 3:
        return 0.0
    first = max(1, len(series) - width)
    rows = [series[i] / series[i - 1] - 1.0 for i in range(first, len(series)) if series[i - 1] > 0]
    return statistics.pstdev(rows) if len(rows) > 1 else 0.0


def efficiency(series: Sequence[int], width: int) -> float:
    if len(series) < 3:
        return 0.0
    segment = series[max(0, len(series) - 1 - width) :]
    travel = sum(abs(segment[i] - segment[i - 1]) for i in range(1, len(segment)))
    if travel <= 0:
        return 0.0
    return (segment[-1] - segment[0]) / travel


def local_drawdown(series: Sequence[int], width: int) -> float:
    if not series:
        return 0.0
    segment = series[-width:]
    return series[-1] / max(segment) - 1.0


class RegimeAllocator:
    """Breadth-conditioned sparse momentum allocator used by the v4 research scan."""

    def __init__(self, params: RegimeParams):
        self.p = params
        self.closes = {asset: [] for asset in UNIVERSE}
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

    def rows(self) -> dict[str, dict[str, float]]:
        raw = {}
        trends = {}
        for asset in UNIVERSE:
            series = self.closes[asset]
            fast = returns(series, 8)
            medium = returns(series, 24)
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
                "dd32": local_drawdown(series, 32),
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
                + (self.p.ray_bonus if asset == "RAY" else 0.0)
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

    def allowed(self) -> tuple[str, ...]:
        if self.p.selection == "rayeth":
            return ("RAY", "ETH")
        if self.p.selection == "ethsol":
            return ("ETH", "SOL")
        if self.p.selection == "ray":
            return ("RAY",)
        return UNIVERSE

    def choose(self, rows: dict[str, dict[str, float]]) -> str:
        return max(self.allowed(), key=lambda asset: rows[asset]["score"])

    def meaningful_position(self) -> str | None:
        assert self.engine is not None
        equity = max(1e-15, self.engine.equity())
        for asset in UNIVERSE:
            if self.engine.position_value(asset) * 1000 >= equity:
                return asset
        return None

    def update_costs(self) -> None:
        assert self.engine is not None
        for fill in self.engine.fills[self.processed_fills :]:
            if fill.decided < 0:
                continue
            if fill.side == "buy":
                cost = self.costs.setdefault(fill.asset, {"spend": 0.0, "qty": 0.0, "tranches": 0.0, "first": float(fill.step), "last": float(fill.step), "peak": float(fill.price), "took_one": 0.0, "took_two": 0.0})
                qty = fill.qty
                cost["spend"] += fill.amount
                cost["qty"] += qty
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
                    self.costs.pop(fill.asset, None)
        self.processed_fills = len(self.engine.fills)

    def cost_row(self, asset: str) -> dict[str, float] | None:
        self.update_costs()
        return self.costs.get(asset)

    def affordable_pct(self, desired: int) -> int:
        assert self.engine is not None
        equity = max(1e-15, self.engine.equity())
        affordable = int(self.engine.cash * 100.0 / equity)
        if affordable < 20:
            return 0
        return max(20, min(desired, affordable, 100))

    def buy(self, desired: int) -> object:
        pct = self.affordable_pct(desired)
        return {"action": "buy", "pct": pct} if pct >= 20 else HOLD

    def entry_setup(self, candle: Candle, rows: dict[str, dict[str, float]]) -> tuple[bool, bool]:
        own = rows[candle.asset]
        broad = self.broad_active(rows)
        threshold = self.p.broad_enter if broad else self.p.solo_enter
        min_fast = self.p.broad_min_fast if broad else self.p.min_fast
        min_start = self.p.min_start_broad if broad else self.p.min_start_solo
        signal = own["score"] if self.p.entry_uses_score else own["trend"]
        setup = (
            signal > threshold
            and own["fast"] > min_fast
            and own["medium"] > self.p.min_medium
            and own["start"] > min_start
        )
        self.confirm[candle.asset] = self.confirm[candle.asset] + 1 if setup else 0
        return setup, broad

    def genuine_entry(self, step: int, candle: Candle, rows: dict[str, dict[str, float]], setup: bool, broad: bool) -> object:
        chosen = self.choose(rows)
        if not (
            self.p.entry_start <= step <= self.p.entry_end
            and chosen == candle.asset
            and setup
            and self.confirm[candle.asset] >= self.p.confirm
            and self.cycles < self.p.max_cycles
            and step - self.last_exit_step >= self.p.cooldown
        ):
            return HOLD
        strong_limit = self.p.broad_strong_enter if broad else self.p.strong_enter
        strength = rows[candle.asset]["score"] if self.p.entry_uses_score else rows[candle.asset]["trend"]
        desired = self.p.strong_pct if strength >= strong_limit else self.p.scout_pct
        return self.buy(desired)

    def dip_entry(self, step: int, candle: Candle, rows: dict[str, dict[str, float]]) -> object:
        if not self.p.dip_enabled or not (self.p.entry_start <= step <= self.p.entry_end):
            return HOLD
        series = self.closes[candle.asset]
        if len(series) <= 64 or self.cycles >= self.p.max_cycles or step - self.last_exit_step < self.p.cooldown:
            return HOLD
        deep = returns(series, 64) <= self.p.dip_drop
        own = rows[candle.asset]
        stabilizing = own["fast"] >= self.p.dip_fast and own["medium"] >= self.p.dip_medium_floor
        if deep and stabilizing:
            return self.buy(self.p.dip_pct)
        return HOLD

    def fallback_entry(self, step: int, candle: Candle) -> object:
        assert self.engine is not None
        no_trade = not any(fill.decided >= 0 for fill in self.engine.fills)
        if no_trade and self.p.fallback_step <= step <= self.p.fallback_last and candle.asset == "ETH":
            self.fallback = True
            return {"action": "buy", "pct": 20}
        return HOLD

    def exit_or_add(self, step: int, candle: Candle, rows: dict[str, dict[str, float]], setup: bool, pos: str) -> object:
        assert self.engine is not None
        if candle.asset != pos:
            return HOLD
        cost = self.cost_row(pos)
        if cost is None or cost["qty"] <= 0:
            return HOLD
        held = step - int(cost["first"])
        average = cost["spend"] / cost["qty"]
        gain = candle.c / average - 1.0

        if self.fallback:
            if held >= 0:
                return {"action": "sell", "pct": 100}
            return HOLD

        if gain >= self.p.profit_one and not cost.get("took_one", 0.0):
            cost["took_one"] = 1.0
            return {"action": "sell", "pct": self.p.profit_one_pct}
        if gain >= self.p.profit_two and not cost.get("took_two", 0.0):
            cost["took_two"] = 1.0
            return {"action": "sell", "pct": self.p.profit_two_pct}

        own = rows[pos]
        if (
            cost["tranches"] < self.p.max_tranches
            and step <= self.p.entry_end
            and step - int(cost["last"]) >= self.p.add_gap
            and setup
            and (not self.p.add_requires_broad or self.broad_active(rows))
            and own["score"] >= self.p.add_score
            and gain >= self.p.add_gain
        ):
            return self.buy(self.p.add_pct)

        cost["peak"] = max(cost["peak"], float(candle.c))
        peak_gain = cost["peak"] / average - 1.0
        retreat = candle.c / cost["peak"] - 1.0
        trailing = peak_gain >= self.p.trail_arm and retreat <= -self.p.trail
        stop = self.p.ray_hard_stop if pos == "RAY" else self.p.hard_stop
        stopped = gain <= -stop
        weak = held >= self.p.min_hold and own["score"] < self.p.weak_exit and gain < self.p.weak_gain
        endgame = step >= self.p.end_exit_step and own["score"] < self.p.end_exit_score
        end_trailing = step >= self.p.end_trail_step and retreat <= -self.p.end_trail

        best = self.choose(rows)
        rotate = (
            self.p.rotate
            and held >= self.p.rotate_min_hold
            and best != pos
            and rows[best]["score"] - own["score"] > self.p.rotate_edge
            and rows[best]["score"] > self.p.rotate_enter
            and self.cycles + 1 < self.p.max_cycles
        )
        if trailing or stopped or weak or endgame or end_trailing or rotate:
            self.last_exit_step = step
            self.cycles += 1
            return {"action": "sell", "pct": 100}
        return HOLD

    def decide(self, step: int, candle: Candle) -> object:
        assert self.engine is not None
        self.closes[candle.asset].append(candle.c)
        if self.engine.pending:
            return HOLD
        rows = self.rows()
        setup, broad = self.entry_setup(candle, rows)
        pos = self.meaningful_position()
        if pos is None:
            answer = self.genuine_entry(step, candle, rows, setup, broad)
            if answer is not HOLD:
                self.fallback = False
                return answer
            answer = self.dip_entry(step, candle, rows)
            if answer is not HOLD:
                self.fallback = False
                return answer
            return self.fallback_entry(step, candle)
        return self.exit_or_add(step, candle, rows, setup, pos)


def run_regime(steps: Sequence[Sequence[Candle]], params: RegimeParams) -> FastResult:
    engine = FastLedger(steps)
    bot = RegimeAllocator(params)
    bot.attach(engine)
    engine.run(bot.decide)
    return engine.result()


def variant_specs() -> dict[str, RegimeParams]:
    base = RegimeParams()
    return {
        "v4_base": base,
        "v3_like": RegimeParams(**{**base.__dict__, "rel_weight": 0.0, "vol_weight": 0.0, "quality_weight": 0.0, "broad_enter": 0.99, "broad_mean": 0.99, "sync_fast": 0.99, "fallback_step": 240, "fallback_last": 262}),
        "v4_rawtrigger": RegimeParams(**{**base.__dict__, "entry_uses_score": False}),
        "v4_raw_broadonly": RegimeParams(**{**base.__dict__, "entry_uses_score": False, "rel_weight": 0.0, "vol_weight": 0.0, "quality_weight": 0.0, "solo_enter": 0.024, "min_start_solo": 0.006}),
        "v4_norel": RegimeParams(**{**base.__dict__, "rel_weight": 0.0}),
        "v4_noquality": RegimeParams(**{**base.__dict__, "rel_weight": 0.0, "vol_weight": 0.0, "quality_weight": 0.0}),
        "v4_broad2": RegimeParams(**{**base.__dict__, "breadth_needed": 2, "sync_needed": 2}),
        "v4_broad3": RegimeParams(**{**base.__dict__, "breadth_needed": 3, "sync_needed": 3}),
        "v4_strictsolo": RegimeParams(**{**base.__dict__, "solo_enter": 0.024, "min_start_solo": 0.006}),
        "v4_loosebroad": RegimeParams(**{**base.__dict__, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003}),
        "v4_rotate": RegimeParams(**{**base.__dict__, "rotate": True, "max_cycles": 3}),
        "v4_rotate_wide": RegimeParams(**{**base.__dict__, "rotate": True, "max_cycles": 3, "rotate_edge": 0.025, "rotate_enter": 0.018}),
        "v4_weak": RegimeParams(**{**base.__dict__, "weak_exit": -0.004, "min_hold": 12}),
        "v4_fullstrong": RegimeParams(**{**base.__dict__, "strong_pct": 100, "scout_pct": 60, "max_tranches": 2}),
        "v4_small": RegimeParams(**{**base.__dict__, "scout_pct": 40, "strong_pct": 60, "add_pct": 40}),
        "v4_three": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30}),
        "v4_rayeth": RegimeParams(**{**base.__dict__, "selection": "rayeth"}),
        "v4_ethsol": RegimeParams(**{**base.__dict__, "selection": "ethsol"}),
        "v4_rayonly": RegimeParams(**{**base.__dict__, "selection": "ray"}),
        "v4_three_ray": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "selection": "ray"}),
        "v4_three_rayeth": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "selection": "rayeth"}),
        "v4_three_raw": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "entry_uses_score": False, "rel_weight": 0.0, "vol_weight": 0.0, "quality_weight": 0.0}),
        "v4_three_loose": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003}),
        "v4_three_profitlate": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "profit_one": 0.045, "profit_one_pct": 20}),
        "v4_three_raybonus1": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "ray_bonus": 0.001}),
        "v4_three_raybonus3": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "ray_bonus": 0.003}),
        "v4_three_confirm2": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "confirm": 2}),
        "v4_three_start24": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "entry_start": 24}),
        "v4_three_addbroad": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "add_requires_broad": True}),
        "v4_three_loose_addbroad": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "add_requires_broad": True}),
        "v4_three_loose_5070": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 50, "strong_pct": 70, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003}),
        "v4_three_loose_6080": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 60, "strong_pct": 80, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003}),
        "v4_three_loose_3040": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 30, "strong_pct": 40, "add_pct": 20, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003}),
        "v4_three_loose_40100": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 100, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003}),
        "v4_three_loose_both2": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "broad_mode": "both"}),
        "v4_three_loose_both3": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "breadth_needed": 3, "sync_needed": 3, "broad_mode": "both"}),
        "v4_three_sync3": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "sync_needed": 3, "broad_mode": "sync"}),
        "v4_three_loose_nostop": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 99.0, "ray_hard_stop": 99.0}),
        "v4_three_loose_tight": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032}),
        "v4_three_loose_wide": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.045, "ray_hard_stop": 0.065}),
        "v4_three_loose_trail35": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "trail": 0.035}),
        "v4_three_loose_notrail": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "trail": 99.0}),
        "v4_three_loose_30s80": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 30, "strong_pct": 80, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003}),
        "v4_three_loose_30s100": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 30, "strong_pct": 100, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003}),
        "v4_three_loose_20s80": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003}),
        "v4_three_loose_20s100": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 100, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003}),
        "v4_three_loose_30s80_addbroad": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 30, "strong_pct": 80, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "add_requires_broad": True}),
        "v4_three_loose_end15": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "end_trail": 0.015}),
        "v4_three_loose_end25": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "end_trail": 0.025}),
        "v4_three_loose_end15_score": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 40, "strong_pct": 60, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "end_trail": 0.015, "end_exit_score": -0.002}),
        "v4_mix_20s80_tight": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032}),
        "v4_mix_20s80_tight_addbroad": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "add_requires_broad": True}),
        "v4_mix_30s80_tight_addbroad": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 30, "strong_pct": 80, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "add_requires_broad": True}),
        "v4_mix_20s80_addbroad": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "add_requires_broad": True}),
        "v4_mix_20s80_tight_end15": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015}),
        "v4_mix_20s80_tight_trail35": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "trail": 0.035}),
        "v4_finalmix": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_final_broad005": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "broad_enter": 0.005, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_final_broad010": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "broad_enter": 0.010, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_final_solo016": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "solo_enter": 0.016, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_final_solo024": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "solo_enter": 0.024, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_final_add12": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "add_score": 0.012, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_final_add25": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "add_score": 0.025, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_final_gap3": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "add_gap": 3, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_final_gap6": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "add_gap": 6, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_final_end220": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "entry_end": 220, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_final_end260": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "entry_end": 260, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_final_vol25": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "vol_weight": 0.25, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_final_vol50": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "vol_weight": 0.50, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_combo_gap6_add25": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "add_score": 0.025, "add_gap": 6, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_combo_gap6_add25_vol25": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "add_score": 0.025, "add_gap": 6, "vol_weight": 0.25, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_combo_gap6_vol25": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "add_gap": 6, "vol_weight": 0.25, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_combo_gap6_add25_end220": RegimeParams(**{**base.__dict__, "max_tranches": 3, "scout_pct": 20, "strong_pct": 80, "add_pct": 30, "add_score": 0.025, "add_gap": 6, "entry_end": 220, "broad_enter": 0.007, "broad_mean": 0.002, "sync_fast": 0.003, "hard_stop": 0.020, "ray_hard_stop": 0.032, "end_trail": 0.015, "add_requires_broad": True}),
        "v4_nodip": RegimeParams(**{**base.__dict__, "dip_enabled": False}),
        "v4_endrisk": RegimeParams(**{**base.__dict__, "end_exit_score": -0.002}),
        "v4_profit20": RegimeParams(**{**base.__dict__, "profit_one": 0.020, "profit_one_pct": 20}),
        "v4_profit2040": RegimeParams(**{**base.__dict__, "profit_one": 0.018, "profit_one_pct": 20, "profit_two": 0.040, "profit_two_pct": 20}),
        "v4_small_profit": RegimeParams(**{**base.__dict__, "scout_pct": 40, "strong_pct": 60, "add_pct": 40, "profit_one": 0.020, "profit_one_pct": 20}),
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
    result = run_regime(ensure_windows(stride)[start_index][1], variant_specs()[name])
    return name, start_index, (result.score, result.final, result.drawdown, result.trades, result.rejected, result.fees)


def percentile_rows(name: str, rows: list[tuple[float, float, float, int, int, float]]) -> str:
    score = [row[0] for row in rows]
    final = [row[1] for row in rows]
    dd = [row[2] for row in rows]
    trades = [row[3] for row in rows]
    rejected = sum(row[4] for row in rows)
    fees = sum(row[5] for row in rows) / len(rows)
    return (
        f"{name:20s} mean {sum(score)/len(score):.4f} med {quantile(score,.5):.4f} "
        f"p10 {quantile(score,.1):.4f} p90 {quantile(score,.9):.4f} p97 {quantile(score,.97):.4f} max {max(score):.4f} "
        f"pos {sum(x > 1 for x in score):3d} s105 {sum(x > 1.05 for x in score):3d} s110 {sum(x > 1.10 for x in score):3d} "
        f"finalmed {quantile(final,.5):.4f} ddmed {quantile(dd,.5):6.2%} trmed {quantile(trades,.5):2.0f} rej {rejected} fees {fees:.4f}"
    )


def practice_row(name: str, params: RegimeParams) -> str:
    result = run_regime(load_practice(), params)
    return (
        f"{name:20s} practice score {result.score:.6f} final {result.final:.6f} "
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
