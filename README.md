# make.fun BTC Ledger entry

A deterministic Node 22 paper-trading bot using hybrid breadth momentum and cross-sectional catch-up entries: exact BigInt ledger mirroring, sparse 30/40/60/80% commitments, confirmation pyramiding, score-protection trims, small-gain trend-break exits, and zero rejected decisions in the verified practice replay.

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/verrysimatupang99/makefun-elha-btc-12062023/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/verrysimatupang99/makefun-elha-btc-12062023/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

## Deliverable

- `main.ts` — stdin/stdout trading entrypoint, runnable directly with Node 22.
- `src/features.ts` — causal per-asset regime features.
- `src/ledger.ts` — exact integer mirror of cash, quantities, fees, pending orders and cost.
- `src/strategy.ts` — allocation and risk policy.
- `STRATEGY.md` — exact rules, rolling-window falsification evidence, negative results and verified metrics.
- `tools/` — local exact replay and research laboratories used during development; the bot itself reads no files.

## Run

```sh
node main.ts < candles.ndjson > decisions.ndjson
```

Each input line receives exactly one output line. The program emits no diagnostics and exits at EOF.

Latest official local kit verification of the final worktree: score **1,032,121,541,133 pBTC**, final **1,043,499,300,790 pBTC**, worst drawdown **1.0903%**, **6 counted ETH trades**, **0/864 rejected decisions**, deterministic two-execution and byte-for-byte L1 reproduction. The v4 predecessor scored **1,027,404,692,913 pBTC** with **1.6412%** drawdown on the same practice replay.
