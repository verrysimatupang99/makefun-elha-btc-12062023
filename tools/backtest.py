#!/usr/bin/env python3
"""Exact local research replay for the BTC Ledger practice dataset.

This is not used by the entry at runtime. It exists so strategy changes can be
measured against integer-exact market mechanics before running the slower docker
grader.
"""

import gzip
import json
import sys
from dataclasses import dataclass
from pathlib import Path

PBTC = 10**12
QTY = 10**12
START = 10**12
FEE_BPS = 30
BPS = 10_000
STEP_MS = 900_000
ASSETS = ("ETH", "SOL", "RAY")


@dataclass(frozen=True)
class Candle:
    asset: str
    t: int
    o: int
    h: int
    l: int
    c: int


@dataclass
class Pending:
    asset: str
    side: str
    amount: int
    step: int


def after_fee(x: int) -> int:
    return x * (BPS - FEE_BPS) // BPS


def value(qty: int, price: int) -> int:
    return qty * price // QTY


def load_steps(dataset: Path) -> list[list[Candle]]:
    raw = {}
    for series in ("BTC",) + ASSETS:
        path = dataset / "candles" / f"{series}.ndjson.gz"
        rows = [json.loads(line) for line in gzip.open(path, "rt")]
        raw[series] = {row["t"]: row for row in rows}
    times = sorted(raw["BTC"])
    steps = []
    for t in times:
        btc = raw["BTC"][t]
        step = []
        for asset in ASSETS:
            row = raw[asset].get(t)
            if row is None:
                continue
            o = int(row["o"]) * PBTC // int(btc["o"])
            c = int(row["c"]) * PBTC // int(btc["c"])
            h = max(o, c, int(row["h"]) * PBTC // int(btc["l"]))
            l = min(o, c, int(row["l"]) * PBTC // int(btc["h"]))
            step.append(Candle(asset, t, o, h, l, c))
        steps.append(step)
    return steps


class Engine:
    def __init__(self, steps: list[list[Candle]]):
        self.steps = steps
        self.btc = START
        self.qty = {a: 0 for a in ASSETS}
        self.latest = {}
        self.pending: list[Pending] = []
        self.curve = [START]
        self.trades = 0
        self.events = []
        self.rejected = 0

    def equity(self) -> int:
        total = self.btc
        for asset, qty in self.qty.items():
            if qty:
                total += value(qty, self.latest[asset])
        return total

    def fill(self, k: int, step: list[Candle]) -> None:
        opens = {candle.asset: candle.o for candle in step}
        for order in self.pending:
            open_price = opens.get(order.asset)
            if open_price is None:
                self.rejected += 1
                self.events.append((k, order.asset, "reject:no_candle"))
                continue
            if order.side == "buy":
                qty = after_fee(order.amount) * QTY // open_price
                if qty == 0:
                    self.rejected += 1
                    self.events.append((k, order.asset, "reject:zero_qty"))
                    continue
                self.btc -= order.amount
                self.qty[order.asset] += qty
                self.events.append((k, order.asset, f"buy:{order.amount}:{qty}:{open_price}"))
            else:
                gross = value(order.amount, open_price)
                proceeds = after_fee(gross)
                self.btc += proceeds
                self.qty[order.asset] -= order.amount
                self.events.append((k, order.asset, f"sell:{proceeds}:{order.amount}:{open_price}"))
            self.trades += 1
        self.pending = []

    def decide_one(self, k: int, candle: Candle, decision, is_last: bool) -> None:
        action, pct = decision
        if action == "hold":
            return
        if is_last:
            self.rejected += 1
            self.events.append((k, candle.asset, "reject:after_end"))
            return
        want = self.equity() * pct // 100
        if action == "buy":
            waiting = sum(p.amount for p in self.pending if p.side == "buy")
            if want > self.btc - waiting:
                self.rejected += 1
                self.events.append((k, candle.asset, "reject:insufficient_btc"))
                return
            self.pending.append(Pending(candle.asset, "buy", want, k))
            return
        selling = sum(p.amount for p in self.pending if p.side == "sell" and p.asset == candle.asset)
        left = self.qty[candle.asset] - selling
        if left <= 0:
            self.rejected += 1
            self.events.append((k, candle.asset, "reject:no_position"))
            return
        qty = want * QTY // candle.c
        if qty == 0:
            self.rejected += 1
            self.events.append((k, candle.asset, "reject:zero_qty"))
            return
        self.pending.append(Pending(candle.asset, "sell", left if qty >= left else qty, k))

    def run(self, decide) -> None:
        last = len(self.steps) - 1
        for k, step in enumerate(self.steps):
            self.fill(k, step)
            for candle in step:
                self.latest[candle.asset] = candle.c
                self.decide_one(k, candle, decide(k, candle), k == last)
            self.curve.append(self.equity())
        self.pending = []
        for asset in ASSETS:
            qty = self.qty[asset]
            if qty:
                gross = value(qty, self.latest[asset])
                proceeds = after_fee(gross)
                self.btc += proceeds
                self.qty[asset] = 0
                self.events.append((last, asset, f"close:{proceeds}"))
        self.curve.append(self.btc)


def score(curve: list[int], trades: int):
    peak = curve[0]
    num = den = 1
    worst_i = 0
    for i, equity in enumerate(curve):
        peak = max(peak, equity)
        if equity * den < num * peak:
            num, den, worst_i = equity, peak, i
    final = curve[-1]
    return {
        "final": final,
        "score": final * num // den,
        "drawdown_ppm": (den - num) * 1_000_000 // den,
        "trades": trades,
        "keep": (num, den),
        "worst_i": worst_i,
    }


def evaluate(steps, decide):
    engine = Engine(steps)
    engine.run(decide)
    result = score(engine.curve, engine.trades)
    result["rejected"] = engine.rejected
    result["events"] = engine.events
    result["curve"] = engine.curve
    return result


def baseline_momentum_factory():
    views = {}

    def decide(k, candle):
        view = views.setdefault(candle.asset, {"held": False, "pending": None})
        pending = view["pending"]
        if pending is not None and candle.t == pending[1] + STEP_MS:
            view["held"] = pending[0] == "buy"
        view["pending"] = None
        if candle.c > candle.o and not view["held"]:
            view["pending"] = ("buy", candle.t)
            return ("buy", 20)
        if candle.c < candle.o and view["held"]:
            view["pending"] = ("sell", candle.t)
            return ("sell", 100)
        return ("hold", 0)

    return decide


def fmt(x):
    return f"{x / PBTC:.6f}"


def summarize(name, result):
    print(
        f"{name:32s} score {fmt(result['score'])} final {fmt(result['final'])} "
        f"dd {result['drawdown_ppm'] / 10000:.3f}% trades {result['trades']:3d} rejects {result['rejected']}"
    )


def main():
    dataset = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/root/kits/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-kit/dataset")
    steps = load_steps(dataset)
    base = evaluate(steps, baseline_momentum_factory())
    summarize("baseline momentum", base)


if __name__ == "__main__":
    main()
