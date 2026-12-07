"""Interpretable candidate strategy prototypes used by the local research replay.

These are not the deliverable. They let us falsify ideas quickly with the exact
ledger before committing a small, validated design to main.ts.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from typing import Literal

from ledger_lab import Candle, ExactLedger, Result, UNIVERSE, evaluate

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


def downside_stdev(series: list[int], width: int) -> float:
    if len(series) < 3:
        return 0.0
    start = max(1, len(series) - width)
    rs = [min(0.0, series[i] / series[i - 1] - 1.0) for i in range(start, len(series)) if series[i - 1] > 0]
    if len(rs) < 2:
        return 0.0
    return statistics.pstdev(rs)


def efficiency(series: list[int], width: int) -> float:
    """Net direction over total travel, 0 for noisy flat series."""
    if len(series) <= 2:
        return 0.0
    start = max(0, len(series) - 1 - width)
    segment = series[start:]
    travel = sum(abs(segment[i] - segment[i - 1]) for i in range(1, len(segment)))
    if travel <= 0:
        return 0.0
    return (segment[-1] - segment[0]) / travel


@dataclass
class RotatorParams:
    enter: float = 0.010
    exit: float = -0.001
    breadth_enter: float = 0.0
    breadth_needed: int = 2
    rotate_edge: float = 0.008
    min_hold: int = 10
    cooldown: int = 3
    confirm: int = 1
    trail: float = 0.022
    trail_arm: float = 0.006
    hard_stop: float = 0.024
    climax_fast: float = 0.025
    climax_gain: float = 0.006
    max_fast_entry: float = 0.040
    vol_weight: float = 1.5
    down_vol_weight: float = 0.0
    quality_weight: float = 0.0
    short_revert_weight: float = 0.0
    selection: Literal["leader", "laggard", "value", "current"] = "leader"
    size: int = 100
    last_entry: int = 266
    fallback_step: int = 238
    fallback_hold: int = 8
    end_exit_score: float = -0.002
    end_exit_step: int = 274


class SingleAssetRotator:
    """One-position time-series momentum rotator with exact-state-aware sizing."""

    def __init__(self, params: RotatorParams):
        self.p = params
        self.hist = {asset: {"o": [], "h": [], "l": [], "c": []} for asset in UNIVERSE}
        self.confirm = {asset: 0 for asset in UNIVERSE}
        self.peak: dict[str, int] = {}
        self.engine: ExactLedger | None = None
        self.last_fill_step = -1000
        self.fallback = False

    def attach(self, engine: ExactLedger) -> None:
        self.engine = engine

    def series(self, asset: str) -> list[int]:
        return self.hist[asset]["c"]

    def momentum_parts(self, asset: str) -> tuple[float, float, float, float]:
        c = self.series(asset)
        fast = ret(c, 8)
        medium = ret(c, 24)
        slow = ret(c, 64)
        blended = 0.45 * fast + 0.35 * medium + 0.20 * slow
        return fast, medium, slow, blended

    def score(self, asset: str) -> float:
        c = self.series(asset)
        fast, _medium, _slow, blended = self.momentum_parts(asset)
        quality = efficiency(c, 48)
        vol = stdev_returns(c, 32)
        down = downside_stdev(c, 32)
        return (
            blended
            - self.p.vol_weight * vol
            - self.p.down_vol_weight * down
            + self.p.quality_weight * quality * 0.01
            - self.p.short_revert_weight * fast
        )

    def raw_trend(self, asset: str) -> float:
        c = self.series(asset)
        return 0.35 * ret(c, 8) + 0.40 * ret(c, 24) + 0.25 * ret(c, 64)

    def feature_rows(self) -> dict[str, dict[str, float]]:
        rows = {}
        for asset in UNIVERSE:
            fast, medium, slow, blended = self.momentum_parts(asset)
            rows[asset] = {
                "fast": fast,
                "medium": medium,
                "slow": slow,
                "blended": blended,
                "trend": self.raw_trend(asset),
                "score": self.score(asset),
                "vol": stdev_returns(self.series(asset), 32),
            }
        return rows

    def choose_asset(self, rows: dict[str, dict[str, float]]) -> str:
        positive = [asset for asset in UNIVERSE if rows[asset]["trend"] > self.p.breadth_enter]
        candidates = positive or list(UNIVERSE)
        if self.p.selection == "laggard":
            return min(candidates, key=lambda asset: rows[asset]["fast"])
        if self.p.selection == "value":
            return max(candidates, key=lambda asset: rows[asset]["medium"] - 0.55 * rows[asset]["fast"] - 1.0 * rows[asset]["vol"])
        return max(candidates, key=lambda asset: rows[asset]["score"])

    def position_asset(self) -> str | None:
        assert self.engine is not None
        equity = max(1, self.engine.equity())
        held = []
        for asset in UNIVERSE:
            qty = self.engine.qty.get(asset, 0)
            if qty <= 0:
                continue
            # A 100% sale can leave a few atoms of integer dust because equity is
            # itself floor-valued before conversion back to quantity. Dust is not
            # an investment position; ignoring it is also what the final bot's
            # mirror does rather than wasting a second order on zero proceeds.
            if qty * self.engine.latest[asset] // 10**12 * 1000 >= equity:
                held.append(asset)
        return held[0] if held else None

    def last_buy(self, asset: str):
        assert self.engine is not None
        fills = [f for f in self.engine.fills if f.asset == asset and f.side == "buy" and f.decided >= 0]
        return fills[-1] if fills else None

    def decide(self, step: int, candle: Candle) -> object:
        assert self.engine is not None
        h = self.hist[candle.asset]
        h["o"].append(candle.o)
        h["h"].append(candle.h)
        h["l"].append(candle.l)
        h["c"].append(candle.c)
        if candle.c > self.peak.get(candle.asset, 0):
            self.peak[candle.asset] = candle.c
        if self.engine.fills:
            self.last_fill_step = max(self.last_fill_step, self.engine.fills[-1].step)
        if self.engine.pending:
            return HOLD

        rows = self.feature_rows()
        breadth = sum(rows[asset]["trend"] > self.p.breadth_enter for asset in UNIVERSE)
        avg_trend = sum(rows[asset]["trend"] for asset in UNIVERSE) / len(UNIVERSE)
        own = rows[candle.asset]
        setup = own["score"] > self.p.enter and breadth >= self.p.breadth_needed and avg_trend > self.p.breadth_enter
        self.confirm[candle.asset] = self.confirm[candle.asset] + 1 if setup else 0
        pos = self.position_asset()

        if pos is None:
            if step - self.last_fill_step < self.p.cooldown:
                return HOLD
            chosen = self.choose_asset(rows)
            enough_history = len(self.series(candle.asset)) >= 72
            conviction = (
                chosen == candle.asset
                and setup
                and self.confirm[candle.asset] >= self.p.confirm
                and own["fast"] <= self.p.max_fast_entry
                and enough_history
            )
            if step <= self.p.last_entry and conviction:
                self.fallback = False
                return {"action": "buy", "pct": self.p.size}

            # Prize eligibility insurance: one small round-trip if no genuine signal appeared.
            any_live_setup = any(self.confirm[asset] > 0 for asset in UNIVERSE)
            no_prior_trade = not any(f.decided >= 0 for f in self.engine.fills)
            if no_prior_trade and not any_live_setup and self.p.fallback_step <= step <= self.p.last_entry:
                calm = min(UNIVERSE, key=lambda asset: rows[asset]["vol"])
                if candle.asset == calm:
                    self.fallback = True
                    return {"action": "buy", "pct": 20}
            return HOLD

        if candle.asset != pos:
            return HOLD
        buy = self.last_buy(pos)
        held_steps = step - (buy.step if buy else 0)
        entry_price = buy.price if buy else candle.o
        gain = candle.c / entry_price - 1.0
        peak = self.peak.get(pos, candle.c)
        trail_active = peak / entry_price - 1.0 >= self.p.trail_arm
        trailing = trail_active and candle.c / peak - 1.0 <= -self.p.trail
        hard_stop = candle.c / entry_price - 1.0 <= -self.p.hard_stop

        if self.fallback:
            if held_steps >= self.p.fallback_hold:
                return {"action": "sell", "pct": 100}
            return HOLD

        if held_steps < self.p.min_hold and not hard_stop and not trailing:
            return HOLD

        best = self.choose_asset(rows)
        rotate = (
            best != pos
            and rows[best]["score"] - own["score"] > self.p.rotate_edge
            and rows[best]["score"] > self.p.enter
            and breadth >= self.p.breadth_needed
        )
        climax = gain > self.p.climax_gain and own["fast"] > self.p.climax_fast
        thesis = own["score"] < self.p.exit
        endgame = step >= self.p.end_exit_step and own["score"] < self.p.end_exit_score
        if trailing or hard_stop or climax or thesis or rotate or endgame:
            return {"action": "sell", "pct": 100}
        return HOLD


def run_rotator(steps, params: RotatorParams) -> Result:
    engine = ExactLedger(steps)
    bot = SingleAssetRotator(params)
    bot.attach(engine)
    engine.run(bot.decide)
    return engine.result()


@dataclass
class ThrustParams:
    fast: float = 0.010
    medium: float = 0.004
    breadth_fast: float = 0.006
    breadth_needed: int = 2
    blend_enter: float = 0.006
    blend_exit: float = -0.002
    leader_fast_weight: float = 0.35
    min_hold: int = 12
    cooldown: int = 2
    trail: float = 0.030
    hard_stop: float = 0.028
    max_fast_entry: float = 0.050
    size: int = 100
    confirm: int = 1
    selection: Literal["leader", "laggard", "ethsol"] = "leader"
    last_entry: int = 268
    fallback_step: int = 240
    warmup: int = 72


class ThrustRotator:
    """Sparse synchronized-thrust prototype.

    The research question is whether a broad impulse visible in several assets is
    a better regime gate than a continuously adjusted momentum score.
    """

    def __init__(self, p: ThrustParams):
        self.p = p
        self.c = {asset: [] for asset in UNIVERSE}
        self.confirm = {asset: 0 for asset in UNIVERSE}
        self.engine: ExactLedger | None = None
        self.last_fill = -1000
        self.entry_step = -1
        self.entry_price = 1
        self.peak = 1

    def attach(self, engine: ExactLedger) -> None:
        self.engine = engine

    def r(self, asset: str, back: int) -> float:
        return ret(self.c[asset], back)

    def blend(self, asset: str) -> float:
        return 0.50 * self.r(asset, 8) + 0.35 * self.r(asset, 24) + 0.15 * self.r(asset, 64)

    def position(self) -> str | None:
        assert self.engine is not None
        equity = max(1, self.engine.equity())
        for asset in UNIVERSE:
            qty = self.engine.qty[asset]
            if qty > 0 and qty * self.engine.latest[asset] // 10**12 * 1000 >= equity:
                return asset
        return None

    def choose(self) -> str:
        if self.p.selection == "laggard":
            return min(UNIVERSE, key=lambda a: self.r(a, 8) - 0.35 * self.r(a, 24))
        if self.p.selection == "ethsol":
            return max(("ETH", "SOL"), key=lambda a: self.blend(a))
        return max(UNIVERSE, key=lambda a: self.blend(a) + self.p.leader_fast_weight * self.r(a, 8))

    def decide(self, step: int, candle: Candle) -> object:
        assert self.engine is not None
        self.c[candle.asset].append(candle.c)
        if self.engine.fills:
            self.last_fill = max(self.last_fill, self.engine.fills[-1].step)
        if self.engine.pending:
            return HOLD

        pos = self.position()
        fasts = {a: self.r(a, 8) for a in UNIVERSE}
        breadth = sum(x > self.p.breadth_fast for x in fasts.values())
        blend = self.blend(candle.asset)
        thrust = (
            self.r(candle.asset, 8) > self.p.fast
            and self.r(candle.asset, 24) > self.p.medium
            and blend > self.p.blend_enter
            and breadth >= self.p.breadth_needed
        )
        self.confirm[candle.asset] = self.confirm[candle.asset] + 1 if thrust else 0

        if pos is None:
            if step - self.last_fill < self.p.cooldown or len(self.c[candle.asset]) < self.p.warmup:
                return HOLD
            chosen = self.choose()
            if (
                step <= self.p.last_entry
                and chosen == candle.asset
                and thrust
                and self.confirm[candle.asset] >= self.p.confirm
                and self.r(candle.asset, 8) <= self.p.max_fast_entry
            ):
                self.entry_step = -1
                self.entry_price = 1
                self.peak = 1
                return {"action": "buy", "pct": self.p.size}
            no_trade = not any(f.decided >= 0 for f in self.engine.fills)
            if no_trade and step >= self.p.fallback_step and step <= self.p.last_entry:
                calm = min(UNIVERSE, key=lambda a: abs(self.r(a, 8)) + abs(self.r(a, 24)))
                if candle.asset == calm:
                    return {"action": "buy", "pct": 20}
            return HOLD

        if candle.asset != pos:
            return HOLD
        buy = [f for f in self.engine.fills if f.asset == pos and f.side == "buy" and f.decided >= 0]
        if buy and self.entry_step < 0:
            self.entry_step = buy[-1].step
            self.entry_price = buy[-1].price
            self.peak = buy[-1].price
        self.peak = max(self.peak, candle.c)
        held = step - max(0, self.entry_step)
        gain = candle.c / self.entry_price - 1.0
        trailing = candle.c / self.peak - 1.0 < -self.p.trail
        stopped = candle.c / self.entry_price - 1.0 < -self.p.hard_stop
        if held < self.p.min_hold and not (trailing or stopped):
            return HOLD
        weak = blend < self.p.blend_exit and self.r(candle.asset, 24) < 0
        better = self.choose()
        rotate = better != pos and self.blend(better) - blend > 0.012 and self.blend(better) > self.p.blend_enter
        if trailing or stopped or weak or rotate:
            return {"action": "sell", "pct": 100}
        return HOLD


def run_thrust(steps, params: ThrustParams) -> Result:
    engine = ExactLedger(steps)
    bot = ThrustRotator(params)
    bot.attach(engine)
    engine.run(bot.decide)
    return engine.result()


@dataclass
class DipParams:
    lookback: int = 32
    dip: float = -0.025
    high_dip: float = -0.030
    stabilization: float = -0.002
    candle_floor: float = 0.35
    profit: float = 0.014
    max_hold: int = 72
    min_hold: int = 8
    hard_stop: float = 0.035
    trail: float = 0.025
    size: int = 80
    cooldown: int = 2
    selection: Literal["deepest", "current", "ethsol"] = "deepest"
    last_entry: int = 252
    fallback_step: int = 240


class DipRotator:
    """Large-pullback mean-reversion prototype.

    It asks whether a deep but stabilizing discount in one alt/BTC series is a
    better use of the fee budget than chasing momentum after it has already moved.
    """

    def __init__(self, p: DipParams):
        self.p = p
        self.rows = {asset: [] for asset in UNIVERSE}
        self.engine: ExactLedger | None = None
        self.last_fill = -1000
        self.fallback = False

    def attach(self, engine: ExactLedger) -> None:
        self.engine = engine

    def closes(self, asset: str) -> list[int]:
        return [x.c for x in self.rows[asset]]

    def r(self, asset: str, back: int) -> float:
        return ret(self.closes(asset), back)

    def high_dd(self, asset: str) -> float:
        c = self.closes(asset)
        if not c:
            return 0.0
        segment = c[-self.p.lookback:]
        return c[-1] / max(segment) - 1.0

    def dip_score(self, asset: str) -> float:
        # Negative is better: fixed-window return plus distance below the local high.
        return self.r(asset, self.p.lookback) + 0.65 * self.high_dd(asset)

    def position(self) -> str | None:
        assert self.engine is not None
        equity = max(1, self.engine.equity())
        for asset in UNIVERSE:
            qty = self.engine.qty[asset]
            if qty > 0 and qty * self.engine.latest[asset] // 10**12 * 1000 >= equity:
                return asset
        return None

    def choose(self) -> str:
        universe = ("ETH", "SOL") if self.p.selection == "ethsol" else UNIVERSE
        return min(universe, key=self.dip_score)

    def decide(self, step: int, candle: Candle) -> object:
        assert self.engine is not None
        self.rows[candle.asset].append(candle)
        if self.engine.fills:
            self.last_fill = max(self.last_fill, self.engine.fills[-1].step)
        if self.engine.pending:
            return HOLD
        pos = self.position()

        if pos is None:
            if step - self.last_fill < self.p.cooldown or len(self.rows[candle.asset]) < self.p.lookback + 4:
                return HOLD
            chosen = self.choose()
            range_pos = (candle.c - candle.l) / (candle.h - candle.l) if candle.h > candle.l else 0.5
            stabilizing = self.r(candle.asset, 4) >= self.p.stabilization or range_pos >= self.p.candle_floor
            deep = self.r(candle.asset, self.p.lookback) <= self.p.dip and self.high_dd(candle.asset) <= self.p.high_dip
            if step <= self.p.last_entry and chosen == candle.asset and deep and stabilizing:
                self.fallback = False
                return {"action": "buy", "pct": self.p.size}
            no_trade = not any(f.decided >= 0 for f in self.engine.fills)
            if no_trade and self.p.fallback_step <= step <= self.p.last_entry:
                calm = min(UNIVERSE, key=lambda a: abs(self.r(a, 8)) + abs(self.r(a, 24)))
                if candle.asset == calm:
                    self.fallback = True
                    return {"action": "buy", "pct": 20}
            return HOLD

        if candle.asset != pos:
            return HOLD
        buys = [f for f in self.engine.fills if f.asset == pos and f.side == "buy" and f.decided >= 0]
        if not buys:
            return HOLD
        entry = buys[-1]
        held = step - entry.step
        gain = candle.c / entry.price - 1.0
        peak = max([entry.price] + [x.c for x in self.rows[pos][-(held + 1):]])
        trailing = candle.c / peak - 1.0 <= -self.p.trail and peak / entry.price - 1.0 > 0.004
        stopped = gain <= -self.p.hard_stop
        if self.fallback:
            if held >= 2:
                return {"action": "sell", "pct": 100}
            return HOLD
        target = gain >= self.p.profit and self.r(pos, 4) <= 0.002
        aged = held >= self.p.max_hold
        if held >= self.p.min_hold and (target or aged or trailing or stopped):
            return {"action": "sell", "pct": 100}
        if (trailing or stopped) and held >= 2:
            return {"action": "sell", "pct": 100}
        return HOLD


def run_dip(steps, params: DipParams) -> Result:
    engine = ExactLedger(steps)
    bot = DipRotator(params)
    bot.attach(engine)
    engine.run(bot.decide)
    return engine.result()


@dataclass
class ColdParams:
    entry_step: int = 16
    mode: Literal["leader", "laggard", "ray", "eth", "sol"] = "leader"
    size: int = 100
    trail: float = 9.0
    hard_stop: float = 9.0
    profit: float = 9.0
    min_hold: int = 0
    ray_margin: float = -9.0
    ray_min: float = -9.0
    ray_needs_breadth: bool = False


class ColdStartRotator:
    """Minimal cold-start test: commit once to the early leader or laggard."""

    def __init__(self, p: ColdParams):
        self.p = p
        self.c = {asset: [] for asset in UNIVERSE}
        self.engine: ExactLedger | None = None
        self.entered = False

    def attach(self, engine: ExactLedger) -> None:
        self.engine = engine

    def move(self, asset: str) -> float:
        c = self.c[asset]
        return c[-1] / c[0] - 1.0 if len(c) > 1 else 0.0

    def position(self) -> str | None:
        assert self.engine is not None
        equity = max(1, self.engine.equity())
        for asset in UNIVERSE:
            qty = self.engine.qty[asset]
            if qty > 0 and qty * self.engine.latest[asset] // 10**12 * 1000 >= equity:
                return asset
        return None

    def choose(self) -> str:
        if self.p.mode in ("ray", "eth", "sol"):
            return self.p.mode.upper()
        ordered = sorted(UNIVERSE, key=self.move)
        if self.p.mode == "laggard":
            return ordered[0]
        leader = ordered[-1]
        if leader != "RAY":
            return leader
        large = max(("ETH", "SOL"), key=self.move)
        broad = all(self.move(asset) > 0 for asset in UNIVERSE)
        exceptional = self.move("RAY") - self.move(large) >= self.p.ray_margin and self.move("RAY") >= self.p.ray_min
        if exceptional and (broad or not self.p.ray_needs_breadth):
            return "RAY"
        return large

    def decide(self, step: int, candle: Candle) -> object:
        assert self.engine is not None
        self.c[candle.asset].append(candle.c)
        if self.engine.pending:
            return HOLD
        pos = self.position()
        if pos is None:
            if not self.entered and step == self.p.entry_step and candle.asset == self.choose():
                self.entered = True
                return {"action": "buy", "pct": self.p.size}
            # Eligibility insurance if the exact chosen line was missed.
            if not self.entered and step == 240 and candle.asset == "ETH":
                self.entered = True
                return {"action": "buy", "pct": 20}
            if self.entered and step == 241 and candle.asset == "ETH" and not any(f.side == "buy" and f.asset == "ETH" and f.btc > 5e11 for f in self.engine.fills):
                return {"action": "sell", "pct": 100}
            return HOLD
        if candle.asset != pos:
            return HOLD
        buys = [f for f in self.engine.fills if f.asset == pos and f.side == "buy" and f.decided >= 0]
        if not buys:
            return HOLD
        entry = buys[-1]
        if step - entry.step < self.p.min_hold:
            return HOLD
        gain = candle.c / entry.price - 1.0
        peak = max([entry.price] + self.c[pos][max(0, len(self.c[pos]) - (step - entry.step) - 1):])
        if gain >= self.p.profit or gain <= -self.p.hard_stop or candle.c / peak - 1.0 <= -self.p.trail:
            return {"action": "sell", "pct": 100}
        return HOLD


def run_cold(steps, params: ColdParams) -> Result:
    engine = ExactLedger(steps)
    bot = ColdStartRotator(params)
    bot.attach(engine)
    engine.run(bot.decide)
    return engine.result()


@dataclass
class ConvictionParams:
    scout_step: int = 4
    core_size: int = 90
    weak_size: int = 60
    weak_move: float = 0.001
    hard_stop_ethsol: float = 0.040
    hard_stop_ray: float = 0.060
    trail: float = 0.060
    climax_ethsol: float = 0.030
    climax_ray: float = 0.050
    climax_gain: float = 0.012
    min_hold: int = 12
    cooldown: int = 2
    thrust_fast: float = 0.008
    thrust_medium: float = 0.003
    dip: float = -0.020
    dip_high: float = -0.025
    reentry_size: int = 80
    last_entry: int = 252
    fallback_step: int = 240


class ConvictionRotator:
    """Convex early-commitment prototype with disaster and late-regime overlays."""

    def __init__(self, p: ConvictionParams):
        self.p = p
        self.c = {asset: [] for asset in UNIVERSE}
        self.rows = {asset: [] for asset in UNIVERSE}
        self.engine: ExactLedger | None = None
        self.last_fill = -1000
        self.entered_once = False
        self.fallback = False

    def attach(self, engine: ExactLedger) -> None:
        self.engine = engine

    def r(self, asset: str, back: int) -> float:
        return ret(self.c[asset], back)

    def move0(self, asset: str) -> float:
        c = self.c[asset]
        return c[-1] / c[0] - 1.0 if len(c) > 1 else 0.0

    def position(self) -> str | None:
        assert self.engine is not None
        equity = max(1, self.engine.equity())
        for asset in UNIVERSE:
            qty = self.engine.qty[asset]
            if qty > 0 and qty * self.engine.latest[asset] // 10**12 * 1000 >= equity:
                return asset
        return None

    def choose_leader(self) -> str:
        return max(UNIVERSE, key=self.move0)

    def choose_thrust(self) -> str:
        return max(UNIVERSE, key=lambda a: 0.55 * self.r(a, 8) + 0.30 * self.r(a, 24) + 0.15 * self.r(a, 48))

    def high_dd(self, asset: str, width: int) -> float:
        c = self.c[asset]
        if not c:
            return 0.0
        return c[-1] / max(c[-width:]) - 1.0

    def decide(self, step: int, candle: Candle) -> object:
        assert self.engine is not None
        self.c[candle.asset].append(candle.c)
        self.rows[candle.asset].append(candle)
        if self.engine.fills:
            self.last_fill = max(self.last_fill, self.engine.fills[-1].step)
        if self.engine.pending:
            return HOLD
        pos = self.position()

        if pos is None:
            if step - self.last_fill < self.p.cooldown:
                return HOLD
            # Convex opening commitment after one hour of evidence.
            if not self.entered_once and step == self.p.scout_step and candle.asset == self.choose_leader():
                self.entered_once = True
                size = self.p.core_size if self.move0(candle.asset) >= self.p.weak_move else self.p.weak_size
                return {"action": "buy", "pct": size}
            # Later broad-thrust re-entry.
            if step <= self.p.last_entry and len(self.c[candle.asset]) >= 24:
                fasts = [self.r(a, 8) for a in UNIVERSE]
                breadth = sum(x > self.p.thrust_fast * 0.65 for x in fasts)
                thrusting = self.r(candle.asset, 8) > self.p.thrust_fast and self.r(candle.asset, 24) > self.p.thrust_medium and breadth >= 2
                if candle.asset == self.choose_thrust() and thrusting:
                    return {"action": "buy", "pct": self.p.reentry_size}
                # Deep but stabilizing discount re-entry.
                range_pos = (candle.c - candle.l) / (candle.h - candle.l) if candle.h > candle.l else 0.5
                discount = self.r(candle.asset, 16) <= self.p.dip and self.high_dd(candle.asset, 24) <= self.p.dip_high
                stable = self.r(candle.asset, 4) >= -0.002 or range_pos >= 0.55
                if discount and stable and self.r(candle.asset, 48) > -0.035:
                    return {"action": "buy", "pct": max(60, self.p.reentry_size - 20)}
            # Guaranteed small eligibility round trip, closed two candles later.
            no_trade = not any(f.decided >= 0 for f in self.engine.fills)
            if no_trade and step == self.p.fallback_step and candle.asset == "ETH":
                self.fallback = True
                return {"action": "buy", "pct": 20}
            return HOLD

        if candle.asset != pos:
            return HOLD
        buys = [f for f in self.engine.fills if f.asset == pos and f.side == "buy" and f.decided >= 0]
        if not buys:
            return HOLD
        entry = buys[-1]
        held = step - entry.step
        gain = candle.c / entry.price - 1.0
        since = self.c[pos][max(0, len(self.c[pos]) - held - 1):]
        peak = max([entry.price] + since)
        fast = self.r(pos, 8)
        is_ray = pos == "RAY"
        hard = self.p.hard_stop_ray if is_ray else self.p.hard_stop_ethsol
        climax_fast = self.p.climax_ray if is_ray else self.p.climax_ethsol
        range_pos = (candle.c - candle.l) / (candle.h - candle.l) if candle.h > candle.l else 0.5
        climax = gain >= self.p.climax_gain and fast >= climax_fast and range_pos < 0.70
        disaster = gain <= -hard
        trailing = peak / entry.price - 1.0 > 0.015 and candle.c / peak - 1.0 <= -self.p.trail
        weak = held >= self.p.min_hold and self.r(pos, 24) < -0.006 and self.move0(pos) < -0.004
        if self.fallback:
            if held >= 2:
                return {"action": "sell", "pct": 100}
            return HOLD
        if disaster or trailing or (held >= 4 and climax) or weak:
            return {"action": "sell", "pct": 100}
        return HOLD


def run_conviction(steps, params: ConvictionParams) -> Result:
    engine = ExactLedger(steps)
    bot = ConvictionRotator(params)
    bot.attach(engine)
    engine.run(bot.decide)
    return engine.result()
