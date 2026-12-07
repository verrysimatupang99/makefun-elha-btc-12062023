# BTC Ledger strategy: convex opening rotation

`main.ts` is a self-contained Node 22 line-protocol bot. It consumes one candle
object, emits exactly one valid decision object, and exits at EOF. All candle
quantities are parsed as decimal integer strings with `BigInt`; signal
comparisons are integer parts-per-million arithmetic. The program has no
network, file, environment, random, or external-data dependency.

## Trading thesis

The rank key is not expected trading PnL. It is final BTC multiplied by one
minus the worst equity drawdown, and only the top few entries are paid. That
makes the problem asymmetric:

1. **Fees dominate active trading.** Every completed round trip costs about
   0.6%. The bundled aggressive momentum baseline makes hundreds of fills and
   loses roughly a quarter of its equity to fees and noise.
2. **A three-day window is too short for slow regime estimates.** Waiting for
   multi-day moving averages means the move being measured is often already
   over.
3. **The useful prize-seeking asset is convexity, not a slightly better
   median.** In rolling historical falsification windows, the largest scores
   came from being fully exposed early to the asset that became the window's
   trend leader. Adding frequent rotation, profit-taking, dip-buying, or broad
   re-entry rules generally raised trade count and lowered the upper tail.

The bot therefore behaves like a sparse conviction allocator rather than a
market-making or candle-prediction system.

## Decision rules

### Opening allocation

- The first hour is a scouting period. At the fifth candle step the bot ranks
  ETH, SOL, and RAY by their exact return since their first observed close in
  the replay.
- It buys the current leader with **100% of holdings** at that asset's next
  open.
- The selection intentionally uses only information already visible for the
  line being answered. It never uses a future candle or a same-step candle
  that has not yet arrived.
- Only one real position is taken. There is no martingale averaging and no
  overlapping pending order.

The 100% allocation is deliberate. Validation with 90%, 80%, and 60% sizes
improved the mean slightly in quiet windows but gave up the upper-tail scores
that matter in a top-three payout field. Because the bot does not re-enter
after the core position, a full first allocation also avoids the dust-related
`insufficient_btc` failure mode that affected the initial checkpoint.

### Drawdown control

The position is normally held into the end-of-run liquidation. Two rare,
intentionally wide overrides exist:

- a trailing reversal exit after the position has first gained at least 1.5%
  and then retreats 6% from its post-entry close peak;
- a catastrophe stop at an 8% loss for ETH/SOL or 10% for RAY.

Tighter trailing stops, fast profit targets, and active rotation were tested
and rejected: they converted ordinary 15-minute noise into extra 0.6% round
trips without improving the prize-relevant upper tail. If an override sells,
the bot stays flat rather than immediately paying another round-trip fee to
re-enter a noisy market.

### Eligibility insurance

A trading entry must have at least one real fill. On a complete feed the
opening order fills near step five, so the insurance branch should never be
used. If candle gaps prevent every opening attempt, the bot makes a small 20%
ETH round trip late in the window (with enough time remaining for both fills)
solely to clear the eligibility bar.

Orders are not placed while another order is pending. Missing candles are
inferred from timestamp and line order; a failed opening attempt may be
retried during the short opening window, but malformed input always receives
`hold` and never breaks lockstep output.

## Measured evidence

Current practice-window replay, verified through the official kit in Docker
with two executions and byte-for-byte L1 reproduction:

- score: **1,070,266,547,241 pBTC** (about 1.070266 BTC-equivalent)
- final BTC: **1,089,997,344,719 pBTC**
- worst drawdown: **18,101 millionths** = 1.8101%
- real opening fills: **1** (ETH), plus end-of-run liquidation
- rejected decisions: **0 of 864**
- bot runtime: about 0.2 seconds per local process run, far below the 300
  second budget

Important comparisons on the same practice window:

- pure BTC hold: score 1.0 but no fill, so prize-ineligible;
- prior farm v1 sparse rotator: about 1.0652 score with four fills;
- 100% ETH buy-and-hold: about 1.0689;
- the initial v2 checkpoint: about 1.0065 with eighteen fills and fee drag;
- bundled naive momentum baseline: about 0.6209 after hundreds of fills.

The practice window is unusually favorable because all three alt/BTC series
rally late. It was therefore used as a sanity check, not as the sole design
target. Research tooling also replayed 148 overlapping three-day windows from
a longer aligned ETH/SOL/RAY/BTC history. Those windows showed why the design
is intentionally sparse:

- early-leader commitment at step four had the strongest upper tail of the
  tested cold-start variants, with a 97th-percentile score around 1.11;
- frequent thrust rotation, laggard rotation, and quick dip-buying had better
  looking isolated trades but worse mean and usually worse tail after fees;
- tight trailing exits reduced positive-tail frequency by turning noise into
  whipsaws;
- fixed RAY exposure had similar extreme upside but materially deeper typical
  drawdown, so the bot does not hard-code RAY as the winner.

This strategy is not presented as a positive-expectation median forecaster.
It is deliberately prize-seeking: accept many flat or negative neutral
windows in exchange for retaining the rare large trend windows that decide a
top-three contest, while controlling the drawdown multiplier enough to keep
those gains visible in the final rank key.

## Protocol and determinism notes

- valid outputs are exactly `{"action":"hold"}`,
  `{"action":"buy","pct":N}`, or `{"action":"sell","pct":N}`;
- pct values are whole numbers in the required 20..100 range;
- one output line is written for every input line, including malformed lines;
- no diagnostics are written to stdout or stderr;
- missing final newline, CRLF input, empty input, malformed input, and sparse
  missing-candle feeds were exercised locally;
- repeated identical input produced byte-identical output in direct Node 22
  tests and in the kit's two-execution/L1 verification.
