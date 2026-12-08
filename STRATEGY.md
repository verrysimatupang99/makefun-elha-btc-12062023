# BTC Ledger v4 strategy: breadth-conditioned convex pyramiding

`main.ts` is the complete runtime entry. It is a deterministic Node 22
line-protocol program: one candle object in, exactly one decision object out,
then exit at EOF. It uses no network, files, environment variables, randomness,
external data, or diagnostics.

The accounting layer is exact integer arithmetic. BTC cash, asset quantities,
weighted entry cost, fills, fees, and affordable order percentages are `BigInt`
values in the same integer units as the exchange harness. Signal features
convert those exact closes to deterministic IEEE-754 numbers only for returns
and ratios; no order quantity or fee is rounded through a float.

## Objective-shaped design

The rank key is not ordinary trading profit. It is

> final BTC × (1 − worst equity drawdown)

with only the top three entries paid and a 0.3% fee on every fill. A fill-free
entry is below every trading entry. This creates a narrow design space:

- frequent rotation is mathematically fatal because round-trip fees compound;
- permanent full exposure has poor median score and large drawdown;
- no exposure cannot win a several-thousand-entry field;
- the useful shape is therefore **sparse convexity**: stay in BTC most of the
  time, commit only to rare continuation regimes, pyramid after confirmation,
  and protect the drawdown multiplier without paying for constant rotation.

v4 deliberately differs from the prior version. v3 was a mostly solo-asset
momentum pyramid. Rolling-window falsification showed that its best outcomes
came when the whole alt/BTC complex moved together, not when one noisy series
moved alone. v4 therefore makes **market breadth** a first-class gate and uses
asymmetric sizing: a small ordinary scout, a large rare strong-regime ticket,
and limited confirmation adds.

## Causal feature construction

The bot keeps only closes that have already arrived in the input stream. It
never uses a same-step candle before that asset's line has been read.

For each asset:

- `fast` is the return over 8 closes (two hours);
- `medium` is the return over 24 closes (six hours);
- `start` is the return since the first observed close;
- raw trend is `0.45 fast + 0.35 medium + 0.20 start`;
- relative trend is the asset trend minus the three-asset mean trend;
- volatility is the mean absolute close-to-close move over 32 closes;
- quality is a 32-close efficiency ratio: signed net travel divided by total
  absolute travel.

The selection score is

```text
score = trend + 0.35 × relative - 0.35 × volatility + 0.20 × quality × 0.01
```

The volatility and quality terms are small compared with raw momentum. They
exist to prefer a clean leader over a chaotic series whose large measured move
is mostly two-sided noise.

## Breadth gate

Broad regime state is active when either:

1. at least two of ETH, SOL, and RAY have positive trend and the mean trend is
   at least 0.2%; or
2. at least two assets have fast returns above 0.3%.

A synchronized move can therefore activate breadth before the slower trend
average has caught up. Stricter “both conditions” and all-three-asset variants
were tested and rejected: they reduced participation without improving the
upper-tail distribution.

## Exact trading rules

### Regime entry

Entries are considered from observed step 8 through step 250. The bot selects
the highest-scoring asset and enters only when that asset's own setup is valid:

- broad regime active: score above **0.7%**, fast above **0.1%**, and
  since-start above **-0.2%**;
- solo regime: score above **2.0%**, fast above **0.2%**, and since-start
  above **0.4%**;
- in both cases medium must be above **-0.2%**;
- the setup must have been observed at least once, the bot must still have its
  single cycle available, and the post-exit cooldown must have elapsed.

An ordinary qualifying entry buys **20%** of total holdings. A rare strong
impulse buys **80%**: the strong score threshold is 2.0% in a broad regime and
3.2% in a solo regime. This asymmetry is intentional. The 20% scout keeps fee
and drawdown damage small when the impulse fails; the 80% ticket preserves
convexity when the evidence is exceptional.

The exact ledger caps the emitted percent at what current BTC cash can fund.
If even the protocol minimum 20% cannot be funded, the bot emits `hold` rather
than an impossible order.

### Stabilized-dip admission

A separate strict branch handles deep flushes that rebound before they satisfy
trend entry. If an asset is down at least **6.0%** over 64 closes, its fast
return has recovered to at least **0.3%**, and its medium return is no worse
than **-0.5%**, the bot buys **60%**. This branch is rare and secondary; a
valid regime entry takes priority.

The dip branch is not a loose buy-the-dip rule. Research showed that shallow or
still-falling dips were fee traps. The deep-drop plus stabilization combination
was retained because removing the branch reduced rolling-window performance.

### Confirmation pyramid

A position may contain at most three tranches total: the initial ticket plus
two adds. Each add is **30%** of total holdings and requires all of:

- at least six observed steps since the previous tranche;
- the entry setup still active;
- broad regime still active;
- position score at least **1.8%**;
- position gain since weighted gross entry cost at least **0.2%**;
- still inside the entry window.

The six-step spacing was a late v4 revision. It slightly reduced fee intensity
and median drawdown while preserving the same upper-tail maximum in the rolling
scan. Requiring breadth for adds prevented the bot from pyramiding into a
single asset after the complex-wide impulse had already disappeared.

### Risk exits

The preferred exit is the competition's final liquidation, because active sells
cost fees and rotation generally lost more than it gained. There are three
active protections:

- **hard stop:** sell all at a 2.0% loss for ETH/SOL or 3.2% for RAY;
- **trailing reversal:** after a 1.8% gain from weighted cost, sell all if the
  close retreats 5.0% from the post-entry peak;
- **endgame trailing stop:** after step 260, sell all if price retreats 1.5%
  from the post-entry peak.

The endgame stop exists because the score multiplier remembers the worst equity
point even if the market later recovers. Earlier weak-momentum exits and tight
ordinary trailing stops were tested but rejected: they did not improve the
combined mean, drawdown, and upper-tail profile that matters for a top-three
payout.

After a full real exit the bot does not re-enter. This one-cycle rule avoids a
fee-paying sequence of whipsaws after a failed regime read.

### Eligibility insurance

If no genuine order has filled, the bot uses a late 20% fallback between steps
282 and 286, choosing the calmest asset when its line is available. If it fills
early enough, the bot closes it at the next opportunity; if it fills only on
the final open, the end-of-run liquidation closes it. This branch is insurance
against the no-filled-trade eligibility bar, not a profit center. In a flat
synthetic practice input the final bot emitted exactly one 20% buy and one
100% sell while still producing 864 lines and zero stderr.

## Falsification evidence

The practice window is a single favorable sample. The research harness therefore
also used a development-only aligned BTC/ETH/SOL/RAY extract outside the
repository and replayed cold-start 288-step windows. External candles are only
research evidence; the deliverable bot reads nothing external.

Final v4 (`v4_final_gap6`) over **148 overlapping windows**, stride 96:

- mean score **0.9826**, median **0.9859**;
- p10 **0.9353**, p90 **0.9995**, p97 **1.0971**, maximum **1.2020**;
- 14 positive-score windows, 7 above 1.05, 5 above 1.10;
- median drawdown **0.92%**, median two counted trades, zero rejected decisions;
- mean fees about 0.0030 BTC.

On **50 non-overlapping windows**, stride 288:

- mean **0.9795**, median **0.9860**, p10 **0.9360**;
- p97 **1.0492**, maximum **1.0903**;
- median drawdown **0.94%**, median two trades, zero rejected decisions.

On the most recent 40 overlapping research windows:

- mean **0.9818**, median **0.9859**;
- maximum **1.1018**, median drawdown **0.97%**.

Important negative results:

- rotation degraded both practice score and rolling behavior; the final bot
  does not rotate;
- strict all-three breadth or requiring both trend-breadth and synchronization
  reduced the upper tail;
- 60%/80% ordinary initial sizing increased drawdown and reduced mean score;
  20%/80% asymmetric sizing was more robust;
- removing hard stops raised the maximum slightly but worsened mean score and
  materially increased median drawdown;
- removing the trailing reversal reduced mean score to about 0.963 in the
  comparable scan;
- a looser 1.2% add threshold increased fees and drawdown; a stricter 2.5%
  threshold slightly improved mean but cut the prize-relevant p97/maximum tail,
  so the middle 1.8% threshold was retained;
- static fixed-asset exposure was inferior even when the oracle-best asset was
  chosen after the fact, reinforcing that timing rather than permanent alt
  exposure is the edge being tested.

These are research estimates, not a claim of positive expectation in every
regime. Most historical three-day windows in the extract were alt-negative.
The bot is intentionally selective: flat or modestly negative in many windows,
but positioned to participate in rare broad continuation windows with shallow
drawdown.

## Verified practice replay

The final exact `main.ts` was run through the official kit in Docker using the
uncommitted worktree:

- score **1,027,404,692,913 pBTC**;
- final BTC **1,044,548,665,759 pBTC**;
- worst drawdown **16,412 millionths** = **1.6412%**;
- **4 counted trades**, all ETH;
- **0 of 864 decisions rejected**;
- fees **4,955,101,304 pBTC**;
- action log `63554d74346390f0c6077c9924828f692f20902462f3beed6c2334ba137d14a8`;
- kit L1 regrade **reproduced byte for byte**.

The exact practice fills were:

1. decision at step 14, fill at step 15: ETH buy 20%;
2. decision at step 230, fill at step 231: ETH add about 30%;
3. decision at step 237, fill at step 238: ETH add about 30%;
4. decision at step 277, fill at step 278: ETH sell 100% under the endgame
   trailing rule.

Independent exact replay matched those figures: score **1.027405**, final
**1.044549 BTC**, worst drawdown **1.64%**, four counted trades, zero rejected
decisions, and exactly 864 output lines.

For comparison on this unusually favorable practice window, the prior v3
artifact scored about 1.0361 and an earlier looser v4 prototype scored about
1.0501. v4 final intentionally gives up some practice-window score because the
rolling and non-overlapping evidence favored lower drawdown and fewer weak
adds. The practice window is evidence of protocol correctness and regime
participation, not the optimization target.

## Protocol and determinism verification

Direct pinned Node 22 execution of the final file:

- runtime about **0.26 seconds** for all 864 practice lines;
- peak RSS about **83 MB**;
- exit status 0;
- exactly **864** output lines;
- zero bot stderr bytes;
- repeated output SHA-256
  `378df2ccdcff19bdacf77f2f4185643c583ac3960a1b7e1a2648b64cbf424781`.

Output is only `{"action":"hold"}`, `{"action":"buy","pct":N}`, or
`{"action":"sell","pct":N}` with integer `N` in the allowed 20..100 range.
Malformed input receives `hold`, preserving one-output-per-input lockstep.
Pending fills are resolved only at the causally correct next candle open; if
that candle is missing, the order is abandoned rather than filled
impossibly. Decisions are pure functions of prior input and deterministic local
state.
