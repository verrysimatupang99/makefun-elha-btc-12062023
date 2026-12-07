# BTC Ledger v3 strategy: rare-conviction momentum pyramiding

`main.ts` is the entire runtime entry: a deterministic Node 22 line-protocol
program. It reads one candle object, writes exactly one valid decision object,
and exits at EOF. Prices, quantities, cash, fees, and equity are mirrored with
`BigInt` integer arithmetic; no float ever determines an order. The bot has no
network, file, environment, random, or external-data dependency.

## Thesis

The contest is not scored like an ordinary trading account. The rank key is
final BTC multiplied by one minus the worst drawdown, only the first three
places are paid, and every filled order pays 0.3%. A strategy that trades often
therefore starts with a large negative edge, while a strategy that never takes
risk cannot reach the upper tail needed to win a several-thousand-entry field.

The design consequence is sparse convexity:

1. stay in BTC while the market provides no fee-covering impulse;
2. when a rare impulse appears, take a substantial but not yet full position;
3. add only after both the signal and the position confirm;
4. protect the score multiplier with a wide trailing reversal exit and a wider
   catastrophe stop;
5. otherwise leave the position to the end-of-run liquidation rather than pay
   for noise-driven rotation.

This is deliberately not a high-frequency predictor. It is a regime allocator
built around the observation that, in the development research sample, RAY and
the other alt/BTC series occasionally enter short convex continuation regimes.
Those regimes are rare, but they are exactly the outcomes that matter in a
top-three payout structure.

## Exact decision rules

### Features

For each asset the bot maintains only causally available closes. On a line it
computes integer parts-per-million returns:

- `fast`: return over the last 8 closes (two hours);
- `medium`: return over the last 24 closes (six hours), or zero before enough
  history exists;
- `start`: return since that asset's first observed close in the replay.

The momentum score is `0.45 fast + 0.35 medium + 0.20 start`, evaluated in
integer ppm. Because candles arrive in ETH, SOL, RAY order, the bot never uses
a same-step candle before that candle has actually arrived.

### Rare entry

While flat, the bot considers entries from observed step 4 through step 250.
It selects the highest-scoring asset and enters only when that asset itself
has:

- score above **2.0%**;
- since-start return above **0.4%**;
- fast return above **0.3%**;
- at least one asset above the very loose breadth floor.

An ordinary qualifying impulse buys **60%** of total holdings. A particularly
strong impulse, score at least **3.2%**, buys **80%**. The exact ledger mirror
caps the emitted percent at what the BTC balance can actually fund; if even 20%
is not fundable it holds instead of emitting a rejected order.

A second, deliberately strict mean-reversion admission exists because the
forward-return study found that very deep alt/BTC flushes sometimes rebound
without first becoming momentum entries. If an asset is down at least **6.0%**
over 64 closes, but its fast return has recovered to at least **0.3%** and its
medium return is no worse than **-0.5%**, the bot buys **60%**. This branch is
secondary: a valid momentum impulse always takes priority, and the same
single-cycle, stop, and trailing rules apply.

### Confirmation pyramid

A position can be increased once, to at most two tranches. The add is 40% of
total holdings and requires all of the following:

- at least four steps since the previous tranche;
- the entry signal still present;
- score at least 2.0%;
- position gain since weighted gross entry cost of at least 0.2%.

This structure is the central v3 change. The first ticket is large enough to
matter but small enough that a failed impulse does not decide the contest; the
second ticket is bought only with market confirmation. The exact mirror tracks
cash, asset quantity, weighted cost, tranche count, and pending-fill state.

### Exit logic

The normal preference is to hold into final liquidation. There are two active
risk exits:

- **trailing reversal:** after a position has gained at least 1.8% from its
  weighted cost, sell everything if the close retreats 5.0% from the post-entry
  peak;
- **catastrophe stop:** sell everything at a 3.0% loss for ETH/SOL or a 4.5%
  loss for RAY.

After a real exit the bot does not re-enter. This avoids turning one failed
regime read into a sequence of fee-paying whipsaws. The exit thresholds are
intentionally wide: tighter versions improved median historical score but cut
off too much of the upper tail that decides prizes.

### Eligibility insurance

If no order has filled by late in the window, the bot makes one small 20% ETH
round trip between observed steps 240 and 262 and closes it after two steps.
This branch is not expected to be a profit source. It exists because an entry
with no filled trade ranks below every trading entry.

## Research evidence

The practice window is one favorable sample, not the design target. Research
therefore also used a development-only 150-day aligned ETH/SOL/RAY/BTC extract
outside the repository and replayed 148 overlapping cold-start 288-step windows
with the exact integer ledger. The deliverable bot never reads those files.

Important measurements from that falsification work:

- v2-style fixed early full commitment: mean about 0.967, median about 0.969,
  97th percentile about 1.109;
- the final v3 momentum-plus-strict-dip variant measured here: mean **0.9769**,
  median **0.9883**, p10 **0.9158**, p90 **1.0211**, p97 **1.1133**, maximum
  **1.2258**; 21 of 148 windows finished above 1.0 despite the strongly
  alt-negative sample, 9 exceeded 1.05 and 5 exceeded 1.10;
- the same v3 shape had median two real trades, median drawdown 3.37%, and zero
  rejected decisions;
- a pure random fixed-schedule tournament showed why practice-window DP/hill-
  climb tapes are not useful evidence: even hundreds of fixed random schedules
  usually could not exceed 1.0 in flat historical windows after fees, except in
  naturally strong windows where causal momentum also participates;
- unconditional opening scouts were tested. A 20% scout improved mean to about
  0.990 but reduced the prize-relevant upper tail; a 40% scout was intermediate.
  They were rejected because this entry is optimizing for top-three convexity,
  not median comfort;
- tight stops and weak-momentum exits likewise improved median score while
  cutting the frequency of scores above 1.10, so they were rejected.

The strongest single caveat is regime dependence: most historical three-day
windows in the research extract were bad for alt/BTC exposure. The bot therefore
does not claim a positive median edge. It is intentionally a selective convex
entry: flat or modestly negative in many windows, but positioned to retain the
rare large continuation windows that decide the contest.

## Verified practice replay

The exact current `main.ts` was run through the official kit in Docker with two
executions and L1 reproduction:

- score **1,036,114,369,725 pBTC**;
- final BTC **1,072,354,538,574 pBTC**;
- worst drawdown **33,794 millionths** = 3.3794%;
- **2** filled real trades (two RAY buy tranches), plus final liquidation;
- **0 of 864** decisions rejected;
- action log `71f2e5b3b90e2521904b1b83c999e58435ae094849f7d2b96593221256be4949`;
- result reproduced byte for byte by the kit's L1 regrade;
- direct Node 22 runtime about **0.23 seconds** for the practice replay, far
  under the 300-second budget;
- repeated direct runs produced byte-identical output and zero stderr bytes.

For comparison on the same practice window: the bundled hold baseline scores
1.0 but has no filled trade and is prize-ineligible, while the bundled naive
momentum baseline scores about 0.6209 after hundreds of fills and very large
fee drag. The prior farm v2 bot scored about 1.0703 on this unusually favorable
practice window but had weaker rolling-window median behavior and only one
undiversified all-in decision rule; v3 trades away a little practice-window
score for a more defensible rare-entry, pyramided final-window design.

## Protocol and determinism notes

- output is only `{"action":"hold"}`, `{"action":"buy","pct":N}`, or
  `{"action":"sell","pct":N}` with integer `N` in 20..100;
- malformed input is answered `hold`, preserving one-output-per-input lockstep;
- decisions are functions only of prior input lines and deterministic integer
  state;
- missing candles make a pending order impossible only after timestamp/order
  causality proves the fill candle did not exist;
- the bot writes no diagnostics to stdout or stderr and exits at EOF.
