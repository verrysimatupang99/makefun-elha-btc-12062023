# make.fun BTC Ledger entry

A deterministic Node 22 paper-trading bot using rare-conviction momentum pyramiding plus a strict stabilized-dip admission: exact integer ledger mirroring, sparse 60/80% regime entries, one confirmation add, wide trailing protection, and zero rejected decisions in the verified practice replay.

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/verrysimatupang99/makefun-elha-btc-12062023/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/verrysimatupang99/makefun-elha-btc-12062023/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

## Deliverable

- `main.ts` — complete stdin/stdout trading program, runnable directly with Node 22.
- `STRATEGY.md` — trading thesis, exact rules, falsification evidence, and measured practice result.
- `tools/` — exact local replay and research laboratories used to compare interpretable candidates; the bot itself is self-contained and reads no files.

## Run

```sh
node main.ts < candles.ndjson > decisions.ndjson
```

Each input line receives exactly one output line. The program emits no diagnostics and exits at EOF.

Latest official local kit verification: score **1,036,114,369,725 pBTC**, final **1,072,354,538,574 pBTC**, worst drawdown **3.3794%**, two real RAY pyramid fills, **0/864 rejected decisions**, deterministic two-execution and byte-for-byte L1 reproduction. Direct Node 22 runtime was about **0.23 seconds** for the full practice replay.
