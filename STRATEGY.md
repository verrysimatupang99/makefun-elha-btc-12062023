# Strategy: confirmed breadth rotation with anti-chase and drawdown control

`main.ts` is a self-contained Node 22 program. It reads one BTC-quoted candle per stdin line and writes exactly one decision per line. It uses no network, files, secrets, randomness, external data, or floating-point price parsing.

## Market hypothesis

The 0.3% fee on every fill makes ordinary 15-minute noise untradable: a full round trip costs roughly 0.6% of the allocated capital before slippage in execution timing. The bot therefore trades only broad, persistent alt-versus-BTC regimes. In the practice data, short-term one-candle moves were noisy or mean-reverting, while 8- to 48-candle momentum in ETH and SOL carried useful forward information. RAY was more volatile and less reliable, so raw momentum alone is not enough.

The design consequence is deliberate scarcity: wait for a regime, enter once, leave into strength or when the thesis fails, and otherwise hold BTC.

## Indicators

For each asset the bot keeps exact integer close and open prices. Indicator units are parts per million (ppm) of price; 10,000 ppm is 1%.

- Blended momentum: 40% of the 8-candle return, 35% of the 24-candle return, and 25% of the 48-candle return.
- Risk penalty: three times the population volatility of the last up-to-32 close-to-close returns.
- Risk-adjusted score: blended momentum minus that volatility penalty.
- Breadth: how many of ETH, SOL and RAY score above 1,000 ppm.
- Fast extension: the current asset's 8-candle return.

BigInteger arithmetic is used for price differences and scaled returns, so repeated runs are byte-identical and input decimal strings are never rounded as floats.

## Entry rules

While flat, the bot may buy the current asset only when all of these hold:

1. it is the best risk-adjusted asset;
2. its score is above 12,000 ppm (1.2%);
3. at least two assets score above 1,000 ppm and the three-asset average is positive;
4. the setup has persisted for two separate candles for that asset;
5. the fast 8-candle move is no more than 35,000 ppm (3.5%), so the bot does not chase an already vertical leg;
6. the observed step is not later than step 264, leaving time for a trade to pay its fees;
7. no order is pending and the cooldown since the last fill has elapsed.

The order size is conviction-based: 99% of total holdings when all three assets confirm the regime, 80% when only two do. The bot holds at most one asset position at a time. This keeps the accounting simple and avoids hidden overlapping-buy rejections.

## Exit rules

A normal position is sold in full when any of these occurs after the applicable holding constraint:

- climax exit: the position is up at least 0.5% and its 8-candle move exceeds 2.5%, locking in a fast thrust rather than waiting for the round trip;
- thesis failure: the asset's risk-adjusted score turns negative;
- rotation: another asset beats it by more than 0.6% and itself clears the entry bar with breadth support;
- protection: the close is 2.5% below the highest price observed since entry. This trailing exit can trigger after three candles even before the normal eight-candle minimum hold.

The eight-candle minimum hold and eight-step post-fill cooldown are intentional anti-noise constraints. They sacrifice some peak timing in exchange for fewer fee-paying decisions.

## Eligibility fallback

An entry with no filled trade cannot take a prize. If step 236 arrives with no filled trade and no live momentum setup, the bot buys 20% of the historically calmest asset and sells it after eight candles. This is a deliberately small insurance trade, not part of the alpha thesis. In the practice run it never triggered because the normal system traded.

## Falsification work and measured practice result

The repository includes `tools/backtest.py`, an integer-exact local replay used to validate mechanics against the kit's momentum baseline; it reproduces the baseline's grader score exactly. `tools/study.py` compares interpretable parameter variants, and `tools/stress.py` tests sign-flipped, time-reversed, regime-shaped and deterministic block-bootstrap windows. Those windows are falsification tools, not forecasts.

The most important comparisons were:

- the house candle-momentum baseline overtrades badly: about 440 fills and a practice score near 0.621 BTC-equivalent;
- a first version of this rotator with 24 fills scored about 0.951;
- a sparse unconfirmed breadth rotator scored 1.07296 in practice but was more fragile in bootstrap falsification;
- the final confirmation/anti-chase version gives up a little practice upside for fewer and more persistent entries.

The final bot's local docker grader result on the practice window is:

- score: **1,065,223,676,744 pBTC** (1.065223676744 BTC-equivalent)
- final BTC: **1,077,873,027,681 pBTC**
- worst drawdown: **11,735 millionths** (1.1735%)
- filled trades: **4** (two round trips: RAY, then ETH)
- rejected decisions: **0 of 864**
- fees: **12,464,886,990 pBTC**
- deterministic two-execution replay: passed, with L1 regrade reproduced byte for byte

The practice result is evidence of plausibility, not a promise for the final unseen window. The parameters are intentionally few and interpretable; the bot prefers missing a noisy move to paying repeated fees.
