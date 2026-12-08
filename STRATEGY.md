# BTC Ledger v5 strategy: hybrid momentum/catch-up convexity

`main.ts` is the runtime entry. It is a deterministic Node 22 line-protocol
program: one candle JSON object in, exactly one decision JSON object out, then
exit at EOF. It uses no network, files, environment variables, randomness,
external data, or diagnostics.

The implementation is deliberately split into three small modules:

- `src/features.ts` — causal per-asset candle history and regime features;
- `src/ledger.ts` — an exact BigInt mirror of cash, quantities, pending orders,
  fees, weighted cost and affordable percentages;
- `src/strategy.ts` — the allocation policy.

A series is updated only when that asset's own input line arrives. The bot never
uses another asset's same-step close before that line has been seen.

## Objective-shaped design

The rank key is

> final BTC × (1 − worst equity drawdown)

with a 0.3% fee on every fill and only the top three entries paid. A fill-free
entry ranks below every entry with a fill. This makes ordinary frequent trading
unattractive: each round trip costs about 0.6% of traded notional, while doing
nothing cannot win. The design goal is therefore **sparse convexity**:

1. remain in BTC when the tape is mixed;
2. enter only when either momentum is unusually strong or a broad move creates
   a measurable cross-sectional catch-up opportunity;
3. use discrete 30/40/60/80% commitments rather than continuous churn;
4. pyramid only after the position is already working;
5. protect the drawdown multiplier with asymmetric exits; and
6. guarantee one small round trip only if no genuine signal ever appears.

v5 keeps the exact integer accounting and sparse pyramiding that validated in
v4, but replaces the single relative-strength entry with a hybrid entry. This
is aimed specifically at tournament value, not median comfort: the accepted
cost is a somewhat worse median/drawdown profile in exchange for more
independent windows with very large positive scores.

## Exact market mirror

`src/ledger.ts` reproduces the harness semantics in integer units:

- buy spend is `floor(equity × pct / 100)`;
- a buy fills at the asset's next open, paying the 0.3% fee before converting
  pBTC into asset quantity;
- a sell's quantity is derived from total equity at the latest close, capped to
  the whole position, then fills at the next open;
- only one order is ever pending, so pending exposure is trivially consistent;
- a decision on the final step is suppressed because it cannot fill;
- weighted cost is reduced proportionally on partial exits;
- force liquidation is not simulated as a decision, because the harness performs
  it after the input ends.

This mirror is used to reject unaffordable or empty orders before they are
emitted. Signal ratios use deterministic floating-point arithmetic, but no fee,
quantity, spend, equity value or order cap is rounded through a float.

## Features and breadth

For each asset the causal close history produces:

- fast return: 8 closes;
- medium return: 24 closes;
- slow return: 64 closes;
- since-start return from the first close of the replay;
- blended trend `0.45×fast + 0.35×medium + 0.20×start`;
- relative strength: blended trend minus the three-asset mean trend;
- volatility: mean absolute one-step move over up to 32 closes;
- quality: net travel divided by total travel over up to 32 closes;
- score: `trend + 0.30×relative − 0.30×volatility + 0.002×quality`;
- close position inside the latest high/low candle range.

The market is broad when either at least two assets have positive blended trend
and mean blended trend is at least 0.2%, or at least two assets have fast return
above 0.3%.

## Entry logic

No genuine entry is allowed before step 12. Ordinary momentum entries may occur
through step 250; catch-up entries are restricted to the earlier regime window
from step 16 through step 96. Only one full investment cycle is allowed. After a complete
exit, six steps must elapse before another entry.

### Momentum leader

The momentum leader is the highest-score asset. Its normal admission rule is:

- score above 0.7% in a broad market or 2.0% without breadth;
- fast return above 0.1% broad or 0.2% solo;
- fast return no more than 1.4% (a climax-entry filter);
- medium return above −0.2%;
- since-start return above −0.2% broad or +0.4% solo.

A broad ordinary momentum entry is 30%. A particularly strong score — 2.0%
broad or 3.2% solo — uses 80%. If the leader's score is at least 2.5%, it is
treated as a momentum override and selected before the catch-up sleeve.

### Cross-sectional catch-up

The catch-up candidate is the asset with the weakest since-start return. It is
considered only when the market is broad and the spread between strongest and
weakest since-start returns is at least 0.6%. The laggard itself must show
stabilization rather than continued collapse:

- blended trend positive;
- fast return at least 0.05% and no more than 1.4%;
- medium return at least −0.3%;
- since-start return at least −1.0%;
- latest close at least 32% of the way through its candle range.

The normal catch-up tranche is 40%. If the cross-sectional spread is at least
1.2%, the tranche is 60%. This is not a reversion-at-any-price rule: the broad
tape must already be moving, and the laggard must have started to turn.

### Stabilized deep dip

A separate strict branch can buy 60% when an asset is at least 6% below its
64-close reference, its fast return is at least +0.3%, and its medium return is
at least −0.5%. It uses the same early entry window ending at step 96. This
branch is intentionally rare; it did not fire in the verified practice replay.

## Position management

A position can pyramid to at most three tranches. An add buys 30% of total
holdings, subject to exact cash affordability, only when all of the following
hold:

- step no later than 250;
- at least six steps since the prior tranche;
- the broad regime remains active;
- the asset still passes either the momentum or catch-up setup;
- score is at least 1.8% or blended trend at least 0.6%;
- the position is at least 0.2% above weighted cost.

When a position represents at least 35% of equity, the bot takes two optional
scale-outs: 20% of total holdings once after +2.5% weighted gain and another
20% once after +5.5%. These are score-protection trims, not continuous profit
harvesting.

Full exits are caused by any of:

- hard stop: −2.0% for ETH/SOL or −3.2% for RAY versus weighted cost;
- trailing stop: after at least +1.8% peak gain, a retreat of 4.5% for ETH/SOL
  or 5.0% for RAY;
- endgame trailing exit: after step 260, a 1.5% retreat from the position peak;
- small-gain trend break: gain no more than +2.0%, retreat at least 3.0%, fast
  return no more than −0.15%, and medium return non-positive.

The trend-break gate is deliberately conditional on small gains. It cuts weak
catch-up entries that have rolled over, but does not strangle a large winner
during ordinary high-beta noise.

## Mandatory-fill fallback

If no order has filled by steps 282–286, the bot buys 20% of the historically
calmest asset (or the current asset on the final fallback step) and closes that
insurance position as soon as protocol timing permits. This is a fee-costly
fallback, but much cheaper than being ranked below every trading entry. It did
not trigger in the verified practice replay.

## Evidence

### Official practice replay, final worktree

The final worktree was graded through the kit's Docker sandbox with
`grade-local --worktree`:

- score: **1,032,121,541,133 pBTC**;
- final BTC: **1,043,499,300,790 pBTC**;
- worst drawdown: **10,903 millionths = 1.0903%**;
- counted fills: **6**, all ETH;
- rejected decisions: **0 of 864**;
- fees: **5,567,561,444 pBTC**;
- two executions reproduced the action log, and the independent L1 regrade was
  byte-for-byte identical;
- action log SHA-256: `098c218bae160ecf120b3409559abe49cd7dffed27c449ae5d6fa750996d2638`.

Practice fills were buys at steps 15, 233 and 240, then sells at steps 246, 264
and 278 (each decided one step earlier). The first two sells are the score-
protection scale-outs; the last is the endgame trailing exit.

For comparison, the preserved v4 artifact was previously graded at
**1,027,404,692,913 pBTC** with a 1.6412% worst drawdown and four fills. v5 is
therefore better on the actual practice replay on both score and drawdown.

### External rolling-window falsification

The external research tape is a public Binance BTC-quote proxy, not the exact
Solana pool recording. It is used only for falsification, never as final-market
truth. The exact Node entrypoint was run independently against rolling 288-step
windows through 2026-12-08.

Across 50 non-overlapping windows:

- v5 mean score **0.9892**, median **0.9854**, p10 **0.9530**, p90 **0.9991**,
  maximum **1.2603**;
- five positive-score windows, two above 1.05 and two above 1.10;
- median final BTC **0.9946**, median drawdown **1.48%**, median three trades,
  zero rejected decisions;
- exact v4 comparison on the same windows: mean **0.9840**, median **0.9889**,
  maximum **1.1857**, three positive windows and only one above 1.05/1.10.

Across 148 overlapping stride-96 windows, v5 had mean **0.9825**, median
**0.9813**, p10 **0.9516**, p90 **0.9981**, maximum **1.2603**, three windows
above 1.10, median drawdown **1.46%**, and zero rejections. Overlapping windows are not independent, so the
non-overlapping comparison is the more important evidence.

This is the intended tournament trade. v5 gives up some median comfort and some
drawdown smoothness relative to v4, but produces more independent large positive
outcomes while keeping the catastrophic-loss rate controlled. In a top-three-
only field, that convexity is worth more than a slightly better median loss.

### Negative results that shaped the final rules

- Requiring the laggard itself to pass a full momentum threshold made practice
  performance approximately 0.9964: confirmation arrived only after the move.
  The final rule requires stabilization, not complete momentum confirmation.
- A fixed 3% trailing stop cut the practice score to approximately 0.9548 in
  the catch-up prototype by exiting before the larger continuation. The final
  trend break therefore requires both price retreat and negative fast/medium
  trend, and it is disabled once the position has more than a small gain.
- Allowing a second investment cycle raised the overlapping maximum to about
  1.3136 but reduced mean to 0.9718, p10 to 0.9239 and raised median drawdown
  to 2.37%. The extra churn was not worth it.
- Multi-asset basket prototypes diversified entries but capped upside around
  the low 1.1s and introduced a rejected-order edge case. The final design
  keeps one concentrated idea at a time.
- Very early catch-up admission was fragile: delaying only that sleeve to step
  16 removed a cluster of weak first-hour RAY entries, while leaving the
  step-12 momentum branch available for genuine early leadership.
- A 1.4% fast-return ceiling was retained because it improved rolling p10 and
  mean relative to looser climax admission in the falsification scans.

## Runtime properties

The bot processes the 864-line practice input in well under one second on the
pinned Node 22 runtime, emits no stderr, uses no data beyond stdin, and exits
cleanly at EOF. Repeated invocations are byte-identical because there is no
clock, randomness, network, cache, filesystem input or environment-dependent
branch.
