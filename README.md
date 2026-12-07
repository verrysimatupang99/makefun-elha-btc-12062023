# make.fun BTC Ledger entry

A deterministic Node 22 paper-trading bot for the BTC Ledger line protocol: sparse one-hour relative-momentum allocation, wide drawdown protection, exact integer parsing, and zero rejected decisions in the verified practice replay.

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&amp;utm_medium=readme&amp;utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/verrysimatupang99/makefun-elha-btc-12062023/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&amp;utm_medium=readme&amp;utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/verrysimatupang99/makefun-elha-btc-12062023/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&amp;utm_medium=readme&amp;utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

## Deliverable

- `main.ts` — complete stdin/stdout trading program, runnable directly with Node 22.
- `STRATEGY.md` — trading thesis, exact rules, falsification evidence, and measured practice result.
- `tools/` — local integer-exact replay and research tooling used for validation; the bot itself is self-contained and reads no files.

## Run

```sh
node main.ts < candles.ndjson > decisions.ndjson
```

Each input line must receive exactly one output line. The program emits no diagnostics and exits at EOF.

Latest official local kit verification: score **1,070,266,547,241 pBTC**, final **1,089,997,344,719 pBTC**, worst drawdown **1.8101%**, one real opening fill, **0/864 rejected decisions**, deterministic two-execution and L1 reproduction.
