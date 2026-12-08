"""Evaluate the real Node entrypoint over practice and rolling research windows.

The bot never reads these files; this harness merely feeds candle lines to the
same stdin/stdout program the grader runs and replays its decisions exactly.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import subprocess
import time
from pathlib import Path
from typing import Sequence

from external_market import load_external_series, rolling_windows
from ledger_lab import Candle, input_text, load_practice, quantile, replay_decisions

ROOT = Path(__file__).resolve().parents[1]
NODE = "/opt/node22/bin/node"


def run_bot_steps(steps: Sequence[Sequence[Candle]], bot: Path = ROOT) -> tuple[object, int]:
    wire = input_text(steps)
    proc = subprocess.run(
        [NODE, str(bot / "main.ts")],
        input=wire,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-2000:])
    answers = []
    for line in proc.stdout.splitlines():
        try:
            answers.append(json.loads(line))
        except json.JSONDecodeError:
            answers.append(None)
    return replay_decisions(steps, answers), len(proc.stderr.encode())


def one(task: tuple[int, str]) -> tuple[int, tuple[int, int, int, int, int, int], int]:
    index, _key = task
    steps = WINDOWS[index][1]
    result, stderr_bytes = run_bot_steps(steps)
    return index, (result.score, result.final, result.drawdown_ppm, result.trades, result.rejected, result.fees), stderr_bytes


SERIES = None
WINDOWS = []


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stride", type=int, default=96)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--practice", action="store_true")
    args = parser.parse_args()

    if args.practice:
        result, stderr_bytes = run_bot_steps(load_practice())
        print(f"practice score {result.score/1e12:.6f} final {result.final/1e12:.6f} dd {result.drawdown:.2%} trades {result.trades} rej {result.rejected} stderr {stderr_bytes}")
        for fill in result.fills:
            print(f"fill {fill.step} {fill.side} {fill.asset} decided {fill.decided}")
        return 0

    global SERIES, WINDOWS
    SERIES = load_external_series()
    WINDOWS = rolling_windows(SERIES, stride=args.stride)
    if args.limit:
        WINDOWS = WINDOWS[-args.limit:]
    began = time.time()
    with mp.Pool(min(args.jobs, mp.cpu_count())) as pool:
        output = pool.map(one, [(i, str(start)) for i, (start, _steps) in enumerate(WINDOWS)], chunksize=1)
    rows = [row for _i, row, _stderr in output]
    stderr = sum(x[2] for x in output)
    score = [x[0] / 1e12 for x in rows]
    final = [x[1] / 1e12 for x in rows]
    dd = [x[2] / 1e6 for x in rows]
    trades = [x[3] for x in rows]
    rejected = sum(x[4] for x in rows)
    fees = sum(x[5] for x in rows) / len(rows) / 1e12
    print(
        f"nodebot windows={len(rows)} stride={args.stride} elapsed={time.time()-began:.1f}s "
        f"mean {sum(score)/len(score):.4f} med {quantile(score,.5):.4f} p10 {quantile(score,.1):.4f} "
        f"p90 {quantile(score,.9):.4f} p97 {quantile(score,.97):.4f} max {max(score):.4f} "
        f"pos {sum(x>1 for x in score)} s105 {sum(x>1.05 for x in score)} s110 {sum(x>1.10 for x in score)} "
        f"finalmed {quantile(final,.5):.4f} ddmed {quantile(dd,.5):.2%} trmed {quantile(trades,.5):.0f} rej {rejected} fees {fees:.4f} stderr {stderr}"
    )
    worst = sorted(zip(score, final, dd, trades, range(len(rows))))[:5]
    best = sorted(zip(score, final, dd, trades, range(len(rows))), reverse=True)[:5]
    print("worst", " ".join(f"{i}:{x:.3f}" for x, _f, _d, _t, i in worst))
    print("best", " ".join(f"{i}:{x:.3f}" for x, _f, _d, _t, i in best))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
