# make.fun BTC Ledger entry

A deterministic Node 22 paper-trading bot using breadth-conditioned momentum pyramiding: exact integer ledger mirroring, sparse 20/80% regime entries, strict stabilized-dip admission, confirmation adds, shallow endgame protection, and zero rejected decisions in the verified practice replay.

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/verrysimatupang99/makefun-elha-btc-12062023/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/verrysimatupang99/makefun-elha-btc-12062023/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

## Deliverable

- `main.ts` — complete self-contained stdin/stdout trading program, runnable directly with Node 22.
- `STRATEGY.md` — exact rules, rolling-window falsification evidence, negative results, and verified metrics.
- `tools/` — local exact replay and research laboratories used during development; the bot itself reads no files.

## Run

```sh
node main.ts < candles.ndjson > decisions.ndjson
```

Each input line receives exactly one output line. The program emits no diagnostics and exits at EOF.

Latest official local kit verification of the final worktree: score **1,027,404,692,913 pBTC**, final **1,044,548,665,759 pBTC**, worst drawdown **1.6412%**, **4 counted ETH trades**, **0/864 rejected decisions**, deterministic two-execution and byte-for-byte L1 reproduction. Direct pinned Node 22 runtime was about **0.26 seconds** for the full practice replay, with zero bot stderr bytes.
