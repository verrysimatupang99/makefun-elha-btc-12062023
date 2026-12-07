#!/usr/bin/env python3
"""Exact local research replay for the BTC Ledger practice window.

The competition bot is the deliverable; this laboratory exists to falsify design
choices before they are put into it. It independently implements the integer
market rules from the kit, loads the frozen USD candles, derives BTC-quoted
candles, and replays decisions without rounding anywhere.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import statistics
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator, Literal, Sequence

PBTC_PER_BTC = 10**12
START_PBTC = PBTC_PER_BTC
QTY_PER_UNIT = 10**12
FEE_BPS = 30
BPS = 10_000
STEP_MS = 15 * 60_000
UNIVERSE = ("ETH", "SOL", "RAY")
KIT = Path("/root/kits/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-kit")


@dataclass(frozen=True)
class Candle:
    asset: str
    t: int
    o: int
    h: int
    l: int
    c: int
    v: int = 0


@dataclass(frozen=True)
class Fill:
    step: int
    asset: str
    side: Literal["buy", "sell"]
    price: int
    qty: int
    btc: int
    fee: int
    decided: int


@dataclass(frozen=True)
class Rejection:
    step: int
    asset: str
    reason: str


@dataclass(frozen=True)
class Result:
    score: int
    final: int
    keep_num: int
    keep_den: int
    drawdown_ppm: int
    trades: int
    rejected: int
    fees: int
    curve: tuple[int, ...]
    fills: tuple[Fill, ...]
    rejections: tuple[Rejection, ...]

    @property
    def score_btc(self) -> float:
        return self.score / PBTC_PER_BTC

    @property
    def final_btc(self) -> float:
        return self.final / PBTC_PER_BTC

    @property
    def drawdown(self) -> float:
        return self.drawdown_ppm / 1_000_000


def after_fee(x: int) -> int:
    return x * (BPS - FEE_BPS) // BPS


def value(qty: int, price: int) -> int:
    return qty * price // QTY_PER_UNIT


def read_gzip_jsonl(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def load_practice(kit: Path = KIT) -> list[list[Candle]]:
    manifest = json.loads((kit / "dataset" / "manifest.json").read_text())
    window = manifest["window"]
    raw: dict[str, list[dict]] = {}
    for series in ("BTC",) + UNIVERSE:
        raw[series] = read_gzip_jsonl(kit / "dataset" / "candles" / f"{series}.ndjson.gz")

    btc = {row["t"]: row for row in raw["BTC"]}
    assets = {asset: {row["t"]: row for row in raw[asset]} for asset in UNIVERSE}
    steps: list[list[Candle]] = []
    for k in range(window["steps"]):
        t = window["start_ms"] + (k + 1) * STEP_MS
        b = btc.get(t)
        step: list[Candle] = []
        if b is not None:
            bo, bh, bl, bc = (int(b[key]) for key in ("o", "h", "l", "c"))
            for asset in UNIVERSE:
                a = assets[asset].get(t)
                if a is None:
                    continue
                ao, ah, al, ac = (int(a[key]) for key in ("o", "h", "l", "c"))
                o = ao * PBTC_PER_BTC // bo
                c = ac * PBTC_PER_BTC // bc
                h = max(o, c, ah * PBTC_PER_BTC // bl)
                l = min(o, c, al * PBTC_PER_BTC // bh)
                step.append(Candle(asset, t, o, h, l, c, 0))
        steps.append(step)
    return steps


def line_json(candle: Candle) -> str:
    return (
        '{"asset":' + json.dumps(candle.asset, separators=(",", ":")) +
        f',"t":{candle.t},"open":"{candle.o}","high":"{candle.h}","low":"{candle.l}",' +
        f'"close":"{candle.c}","volume":"{candle.v}"' + '}'
    )


def input_text(steps: Sequence[Sequence[Candle]]) -> str:
    return "".join(line_json(candle) + "\n" for step in steps for candle in step)


def parse_decision_obj(x: object) -> tuple[str, int] | None:
    if not isinstance(x, dict):
        return None
    if x.get("action") == "hold" and set(x) == {"action"}:
        return ("hold", 0)
    if x.get("action") not in ("buy", "sell") or set(x) != {"action", "pct"}:
        return None
    pct = x.get("pct")
    if not isinstance(pct, int) or isinstance(pct, bool) or pct < 20 or pct > 100:
        return None
    return (x["action"], pct)


class ExactLedger:
    """Integer-exact replay of the published market rules."""

    def __init__(self, steps: Sequence[Sequence[Candle]]):
        self.steps = steps
        self.btc = START_PBTC
        self.qty = {asset: 0 for asset in UNIVERSE}
        self.latest: dict[str, int] = {}
        self.pending: list[dict] = []
        self.curve = [START_PBTC]
        self.fills: list[Fill] = []
        self.rejections: list[Rejection] = []
        self.holds = 0
        self.malformed = 0
        self.trades = 0

    def equity(self) -> int:
        total = self.btc
        for asset, qty in self.qty.items():
            if qty:
                total += value(qty, self.latest[asset])
        return total

    def run(self, decide: Callable[[int, Candle], object]) -> None:
        last = len(self.steps) - 1
        for k, step in enumerate(self.steps):
            self.fill(k, step)
            for candle in step:
                self.latest[candle.asset] = candle.c
                self.decide_one(k, candle, decide(k, candle), k == last)
            self.curve.append(self.equity())
        for order in self.pending:
            self.rejections.append(Rejection(last, order["asset"], "after_end"))
        self.pending.clear()
        for asset in UNIVERSE:
            qty = self.qty[asset]
            if qty == 0:
                continue
            gross = value(qty, self.latest[asset])
            proceeds = after_fee(gross)
            self.btc += proceeds
            self.qty[asset] = 0
            self.fills.append(Fill(last, asset, "sell", self.latest[asset], qty, proceeds, gross - proceeds, -1))
        self.curve.append(self.btc)

    def decide_one(self, k: int, candle: Candle, answer: object, is_last: bool) -> None:
        parsed = parse_decision_obj(answer)
        if parsed is None:
            self.rejections.append(Rejection(k, candle.asset, "malformed"))
            self.malformed += 1
            return
        action, pct = parsed
        if action == "hold":
            self.holds += 1
            return
        if is_last:
            self.rejections.append(Rejection(k, candle.asset, "after_end"))
            return
        want = self.equity() * pct // 100
        if action == "buy":
            waiting = sum(order["amount"] for order in self.pending if order["side"] == "buy")
            if want > self.btc - waiting:
                self.rejections.append(Rejection(k, candle.asset, "insufficient_btc"))
                return
            self.pending.append({"asset": candle.asset, "side": "buy", "amount": want, "step": k})
            return
        selling = sum(order["amount"] for order in self.pending if order["side"] == "sell" and order["asset"] == candle.asset)
        left = self.qty[candle.asset] - selling
        if left <= 0:
            self.rejections.append(Rejection(k, candle.asset, "no_position"))
            return
        qty = want * QTY_PER_UNIT // candle.c
        if qty == 0:
            self.rejections.append(Rejection(k, candle.asset, "zero_qty"))
            return
        self.pending.append({"asset": candle.asset, "side": "sell", "amount": min(qty, left), "step": k})

    def fill(self, k: int, step: Sequence[Candle]) -> None:
        opens = {candle.asset: candle.o for candle in step}
        for order in self.pending:
            open_price = opens.get(order["asset"])
            if open_price is None:
                self.rejections.append(Rejection(k, order["asset"], "no_candle"))
                continue
            if order["side"] == "buy":
                qty = after_fee(order["amount"]) * QTY_PER_UNIT // open_price
                if qty == 0:
                    self.rejections.append(Rejection(k, order["asset"], "zero_qty"))
                    continue
                self.btc -= order["amount"]
                self.qty[order["asset"]] += qty
                fee = order["amount"] - after_fee(order["amount"])
                self.fills.append(Fill(k, order["asset"], "buy", open_price, qty, order["amount"], fee, order["step"]))
            else:
                gross = value(order["amount"], open_price)
                proceeds = after_fee(gross)
                self.btc += proceeds
                self.qty[order["asset"]] -= order["amount"]
                self.fills.append(Fill(k, order["asset"], "sell", open_price, order["amount"], proceeds, gross - proceeds, order["step"]))
            self.trades += 1
        self.pending.clear()

    def result(self) -> Result:
        peak = self.curve[0]
        num, den = 1, 1
        for equity in self.curve:
            peak = max(peak, equity)
            if equity * den < num * peak:
                num, den = equity, peak
        final = self.curve[-1]
        score = final * num // den
        fees = sum(fill.fee for fill in self.fills)
        return Result(
            score=score,
            final=final,
            keep_num=num,
            keep_den=den,
            drawdown_ppm=(den - num) * 1_000_000 // den,
            trades=self.trades,
            rejected=len(self.rejections),
            fees=fees,
            curve=tuple(self.curve),
            fills=tuple(self.fills),
            rejections=tuple(self.rejections),
        )


def replay_decisions(steps: Sequence[Sequence[Candle]], decisions: Sequence[object]) -> Result:
    ordered = [decisions.pop(0) if isinstance(decisions, list) else decisions[0] for _ in ()]
    index = 0

    def next_decision(_step: int, _candle: Candle) -> object:
        nonlocal index
        if index >= len(decisions):
            raise ValueError("not enough decisions")
        answer = decisions[index]
        index += 1
        return answer

    engine = ExactLedger(steps)
    engine.run(next_decision)
    if index != len(decisions):
        raise ValueError(f"{len(decisions) - index} extra decisions")
    return engine.result()


def evaluate(steps: Sequence[Sequence[Candle]], decide: Callable[[int, Candle], object]) -> Result:
    engine = ExactLedger(steps)
    engine.run(decide)
    return engine.result()


def pct(x: int) -> float:
    return x / PBTC_PER_BTC


def brief(name: str, result: Result) -> str:
    return (
        f"{name:24s} score {result.score_btc:.6f} final {result.final_btc:.6f} "
        f"dd {result.drawdown * 100:5.2f}% trades {result.trades:3d} "
        f"rej {result.rejected:2d} fees {result.fees / PBTC_PER_BTC:.4f}"
    )


def buy_and_hold(asset: str, pct_of_holdings: int = 100) -> Result:
    steps = load_practice()
    done = False

    def decide(_step: int, candle: Candle) -> object:
        nonlocal done
        if not done and candle.asset == asset:
            done = True
            return {"action": "buy", "pct": pct_of_holdings}
        return {"action": "hold"}

    return evaluate(steps, decide)


def run_external_bot(bot: Path, kit: Path = KIT, node: str = "/opt/node22/bin/node") -> tuple[Result, list[str], str]:
    steps = load_practice(kit)
    wire = input_text(steps)
    proc = subprocess.run(
        [node, str(bot / "main.ts")],
        input=wire,
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"bot exited {proc.returncode}: {proc.stderr[-2000:]}")
    lines = proc.stdout.splitlines()
    answers: list[object] = []
    bad: list[str] = []
    for line in lines:
        try:
            answers.append(json.loads(line))
        except json.JSONDecodeError:
            answers.append(None)
            bad.append(line)
    result = replay_decisions(steps, answers)
    return result, lines, proc.stderr


def series_arrays(steps: Sequence[Sequence[Candle]]) -> dict[str, list[Candle]]:
    out = {asset: [] for asset in UNIVERSE}
    for step in steps:
        for candle in step:
            out[candle.asset].append(candle)
    return out


def returns(closes: Sequence[int], back: int) -> list[float]:
    return [closes[i] / closes[i - back] - 1.0 for i in range(back, len(closes))]


def quantile(xs: Sequence[float], q: float) -> float:
    if not xs:
        return float("nan")
    ys = sorted(xs)
    pos = (len(ys) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ys) - 1)
    frac = pos - lo
    return ys[lo] * (1 - frac) + ys[hi] * frac


def cmd_summary() -> None:
    steps = load_practice()
    print(f"steps={len(steps)} lines={sum(len(s) for s in steps)}")
    for asset, rows in series_arrays(steps).items():
        closes = [x.c for x in rows]
        one = returns(closes, 1)
        eight = returns(closes, 8)
        day = returns(closes, 96)
        print(
            f"{asset}: close return {closes[-1] / closes[0] - 1:+.3%}, "
            f"15m mean abs {statistics.mean(abs(x) for x in one):.3%}, "
            f"8-step mean abs {statistics.mean(abs(x) for x in eight):.3%}, "
            f"day move count {len(day)} last {day[-1]:+.3%}"
        )
    for asset in UNIVERSE:
        print(brief(f"buyhold {asset} 100", buy_and_hold(asset, 100)))
        print(brief(f"buyhold {asset} 60", buy_and_hold(asset, 60)))


def cmd_run_bot(args: argparse.Namespace) -> None:
    result, lines, stderr = run_external_bot(Path(args.bot))
    print(brief("external bot", result))
    print(f"output_lines={len(lines)} stderr_bytes={len(stderr.encode())}")
    for fill in result.fills:
        print(f"fill step {fill.step:3d} {fill.side:4s} {fill.asset:3s} price {fill.price} qty {fill.qty} btc {fill.btc / PBTC_PER_BTC:.6f} fee {fill.fee / PBTC_PER_BTC:.6f} decided {fill.decided}")
    if result.rejections:
        print("rejections:")
        for rejection in result.rejections[:30]:
            print(f"  step {rejection.step} {rejection.asset} {rejection.reason}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("summary")
    run = sub.add_parser("run-bot")
    run.add_argument("--bot", default=".")
    args = parser.parse_args(argv)
    if args.cmd == "summary":
        cmd_summary()
    elif args.cmd == "run-bot":
        cmd_run_bot(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
