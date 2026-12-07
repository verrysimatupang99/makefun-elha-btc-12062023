"""Out-of-sample market windows built from public spot-kline research extracts.

The entry never reads these files. They exist only for development-time
falsification: the same cold-start 288-step replay is run over many independent
historical windows so a parameter choice cannot hide inside the single practice
window. Extracts are kept outside the repository and are never deliverable data.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Sequence

from ledger_lab import Candle, UNIVERSE

MARKET_DIR = Path("/tmp/btc-ledger-market")
SCALE = 10**12


def rows(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def load_external_series(market_dir: Path = MARKET_DIR) -> dict[str, list[Candle]]:
    eth = rows(market_dir / "ETHBTC.jsonl.gz")
    sol = rows(market_dir / "SOLBTC.jsonl.gz")
    rayu = {x["t"]: x for x in rows(market_dir / "RAYUSDT.jsonl.gz")}
    btcu = {x["t"]: x for x in rows(market_dir / "BTCUSDT.jsonl.gz")}

    times = sorted(set(x["t"] for x in eth) & set(x["t"] for x in sol) & set(rayu) & set(btcu))
    eth_at = {x["t"]: x for x in eth}
    sol_at = {x["t"]: x for x in sol}
    out = {asset: [] for asset in UNIVERSE}
    for t in times:
        for asset, direct in (("ETH", eth_at[t]), ("SOL", sol_at[t])):
            out[asset].append(Candle(asset, t, direct["o"], direct["h"], direct["l"], direct["c"], 0))
        r, b = rayu[t], btcu[t]
        # The source rows are USD x 1e12. Ratio arithmetic cancels that scale;
        # multiplying by 1e12 converts the ratio to the ledger's pBTC-per-unit.
        o = r["o"] * SCALE // b["o"]
        c = r["c"] * SCALE // b["c"]
        h = max(o, c, r["h"] * SCALE // b["l"])
        l = min(o, c, r["l"] * SCALE // b["h"])
        out["RAY"].append(Candle("RAY", t, o, h, l, c, 0))
    return out


def window_steps(series: dict[str, list[Candle]], start_index: int, steps: int = 288) -> list[list[Candle]]:
    result: list[list[Candle]] = []
    for k in range(start_index, start_index + steps):
        row = [series[asset][k] for asset in UNIVERSE if k < len(series[asset])]
        if len(row) != len(UNIVERSE):
            raise ValueError("window extends beyond the aligned series")
        result.append(row)
    return result


def rolling_windows(series: dict[str, list[Candle]], stride: int = 96, steps: int = 288) -> list[tuple[int, list[list[Candle]]]]:
    n = min(len(series[asset]) for asset in UNIVERSE)
    return [(start, window_steps(series, start, steps)) for start in range(0, n - steps, stride)]


def aligned_close_matrix(series: dict[str, list[Candle]]) -> dict[str, list[int]]:
    return {asset: [candle.c for candle in series[asset]] for asset in UNIVERSE}
