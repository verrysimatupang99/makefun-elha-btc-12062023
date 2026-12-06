// BTC Ledger entry: a deterministic breadth-and-risk rotation bot.
// One self-contained Node 22 program: no network, no files, no randomness.

import { createInterface } from 'node:readline';
import { pathToFileURL } from 'node:url';

const STEP_MS = 900_000;
const ASSETS = ['ETH', 'SOL', 'RAY'] as const;
const HOLD = { action: 'hold' } as const;
const SCALE = 1_000_000n;

// Indicator and threshold units are parts per million of price: 10_000 ppm is 1%.
const ENTER_SCORE_PPM = 12_000n;
const BREADTH_SCORE_PPM = 1_000n;
const ROTATE_EDGE_PPM = 6_000n;
const CLIMAX_FAST_PPM = 25_000n;
const CLIMAX_GAIN_PPM = 5_000n;
const MAX_ENTRY_FAST_PPM = 35_000n;
const MIN_HOLD_STEPS = 8;
const COOLDOWN_STEPS = 8;
const LAST_ENTRY_STEP = 264;
const FALLBACK_STEP = 236;
const FALLBACK_HOLD_STEPS = 8;
const CONFIRMATION_STEPS = 2;
const TRAIL_PPM = 25_000n;
const WEAK_BUY_PCT = 80;
const STRONG_BUY_PCT = 99;

type AssetName = (typeof ASSETS)[number];

type History = {
  opens: bigint[];
  closes: bigint[];
};

type PendingOrder = {
  asset: AssetName;
  side: 'buy' | 'sell';
  pct: number;
  t: number;
};

type Position = {
  asset: AssetName;
  entryOpen: bigint;
  entryStep: number;
  peak: bigint;
  fallback: boolean;
};

const assetRank = new Map<AssetName, number>(ASSETS.map((asset, index) => [asset, index]));

function isIntegerString(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9]{1,20}$/.test(value);
}

function returnPpm(closes: bigint[], back: number): bigint {
  if (closes.length <= back) return 0n;
  const now = closes[closes.length - 1];
  const then = closes[closes.length - 1 - back];
  if (then <= 0n) return 0n;
  return ((now - then) * SCALE) / then;
}

function priceReturnPpm(now: bigint, then: bigint): bigint {
  if (then <= 0n) return 0n;
  return ((now - then) * SCALE) / then;
}

function volatilityPpm(closes: bigint[], width = 32): bigint {
  if (closes.length < 3) return 0n;
  const first = Math.max(1, closes.length - width);
  const returns: bigint[] = [];
  for (let i = first; i < closes.length; i += 1) {
    const before = closes[i - 1];
    if (before > 0n) returns.push(((closes[i] - before) * SCALE) / before);
  }
  if (returns.length < 2) return 0n;
  const count = BigInt(returns.length);
  const mean = returns.reduce((sum, x) => sum + x, 0n) / count;
  const variance = returns.reduce((sum, x) => sum + (x - mean) * (x - mean), 0n) / count;
  return BigInt(Math.floor(Math.sqrt(Number(variance))));
}

function momentumScorePpm(closes: bigint[]): bigint {
  const fast = returnPpm(closes, 8);
  const medium = returnPpm(closes, 24);
  const slow = returnPpm(closes, 48);
  const blended = (40n * fast + 35n * medium + 25n * slow) / 100n;
  return blended - 3n * volatilityPpm(closes);
}

function parseCandle(line: string): { asset: AssetName; t: number; open: bigint; close: bigint } | null {
  try {
    const candle = JSON.parse(line);
    if (candle === null || typeof candle !== 'object') return null;
    if (!ASSETS.includes(candle.asset)) return null;
    if (!Number.isSafeInteger(candle.t)) return null;
    if (!isIntegerString(candle.open) || !isIntegerString(candle.close)) return null;
    return {
      asset: candle.asset,
      t: candle.t,
      open: BigInt(candle.open),
      close: BigInt(candle.close),
    };
  } catch {
    return null;
  }
}

export function createBot() {
  const histories = new Map<AssetName, History>();
  for (const asset of ASSETS) histories.set(asset, { opens: [], closes: [] });

  let lastT: number | null = null;
  let stepIndex = -1;
  let pending: PendingOrder | null = null;
  let position: Position | null = null;
  let lastFillStep = -1_000;
  let filledTrades = 0;
  const signalCounts = new Map<AssetName, number>(ASSETS.map((asset) => [asset, 0]));

  function resolvePending(candle: { asset: AssetName; t: number; open: bigint }): void {
    if (pending === null) return;
    const targetT = pending.t + STEP_MS;
    if (candle.t < targetT) return;

    let filled = false;
    let missed = false;
    if (candle.t === targetT && candle.asset === pending.asset) {
      filled = true;
    } else if (candle.t > targetT) {
      missed = true;
    } else if (candle.t === targetT && assetRank.get(candle.asset)! > assetRank.get(pending.asset)!) {
      missed = true;
    }

    if (!filled && !missed) return;
    if (filled) {
      if (pending.side === 'buy') {
        position = {
          asset: pending.asset,
          entryOpen: candle.open,
          entryStep: stepIndex,
          peak: candle.open,
          fallback: pending.pct === 20,
        };
      } else {
        position = null;
      }
      lastFillStep = stepIndex;
      filledTrades += 1;
    }
    pending = null;
  }

  function scoresByAsset(): Map<AssetName, bigint> {
    const scores = new Map<AssetName, bigint>();
    for (const asset of ASSETS) scores.set(asset, momentumScorePpm(histories.get(asset)!.closes));
    return scores;
  }

  function decide(line: string): object {
    const candle = parseCandle(line);
    if (candle === null) return HOLD;

    if (lastT !== candle.t) {
      stepIndex += 1;
      lastT = candle.t;
    }
    resolvePending(candle);

    const history = histories.get(candle.asset)!;
    history.opens.push(candle.open);
    history.closes.push(candle.close);
    if (position !== null && position.asset === candle.asset && candle.close > position.peak) position.peak = candle.close;

    if (pending !== null) return HOLD;
    if (stepIndex - lastFillStep < COOLDOWN_STEPS) return HOLD;

    const scores = scoresByAsset();
    let bestAsset: AssetName = ASSETS[0];
    let bestScore = scores.get(bestAsset)!;
    for (const asset of ASSETS) {
      const score = scores.get(asset)!;
      if (score > bestScore) {
        bestAsset = asset;
        bestScore = score;
      }
    }
    const ownScore = scores.get(candle.asset)!;
    const breadth = ASSETS.reduce((count, asset) => count + (scores.get(asset)! > BREADTH_SCORE_PPM ? 1 : 0), 0);
    const scoreSum = ASSETS.reduce((sum, asset) => sum + scores.get(asset)!, 0n);
    const averageScore = scoreSum / BigInt(ASSETS.length);
    const setupActive = ownScore > ENTER_SCORE_PPM && breadth >= 2 && averageScore > BREADTH_SCORE_PPM;
    signalCounts.set(candle.asset, setupActive ? signalCounts.get(candle.asset)! + 1 : 0);

    if (position === null) {
      const regimePositive = breadth >= 2 && averageScore > BREADTH_SCORE_PPM;
      const entryFastPpm = returnPpm(history.closes, 8);
      const conviction = candle.asset === bestAsset && ownScore > ENTER_SCORE_PPM && entryFastPpm <= MAX_ENTRY_FAST_PPM && signalCounts.get(candle.asset)! >= CONFIRMATION_STEPS;
      if (stepIndex <= LAST_ENTRY_STEP && regimePositive && conviction) {
        const orderPct = breadth >= 3 ? STRONG_BUY_PCT : WEAK_BUY_PCT;
        pending = { asset: candle.asset, side: 'buy', pct: orderPct, t: candle.t };
        for (const asset of ASSETS) signalCounts.set(asset, 0);
        return { action: 'buy', pct: orderPct };
      }

      const noLiveSetup = ASSETS.every((asset) => signalCounts.get(asset) === 0);
      if (noLiveSetup && filledTrades === 0 && stepIndex >= FALLBACK_STEP && stepIndex <= LAST_ENTRY_STEP) {
        let calmest: AssetName = ASSETS[0];
        let calmestVol: bigint | null = null;
        for (const asset of ASSETS) {
          const vol = volatilityPpm(histories.get(asset)!.closes);
          if (calmestVol === null || vol < calmestVol) {
            calmest = asset;
            calmestVol = vol;
          }
        }
        if (candle.asset === calmest) {
          pending = { asset: candle.asset, side: 'buy', pct: 20, t: candle.t };
          return { action: 'buy', pct: 20 };
        }
      }
      return HOLD;
    }

    if (position.asset !== candle.asset) return HOLD;
    const heldSteps = stepIndex - position.entryStep;
    const closes = history.closes;
    const gainPpm = priceReturnPpm(candle.close, position.entryOpen);
    const fastPpm = returnPpm(closes, 8);
    const trailingExit = candle.close * SCALE < position.peak * (SCALE - TRAIL_PPM);

    if (heldSteps < MIN_HOLD_STEPS) {
      if (!position.fallback && heldSteps >= 3 && trailingExit) {
        pending = { asset: candle.asset, side: 'sell', pct: 100, t: candle.t };
        return { action: 'sell', pct: 100 };
      }
      return HOLD;
    }

    if (position.fallback) {
      if (heldSteps >= FALLBACK_HOLD_STEPS) {
        pending = { asset: candle.asset, side: 'sell', pct: 100, t: candle.t };
        return { action: 'sell', pct: 100 };
      }
      return HOLD;
    }

    const climaxExit = gainPpm > CLIMAX_GAIN_PPM && fastPpm > CLIMAX_FAST_PPM;
    const thesisBroken = ownScore < 0n;
    const rotate = bestAsset !== candle.asset && bestScore - ownScore > ROTATE_EDGE_PPM && bestScore > ENTER_SCORE_PPM && breadth >= 2;

    if (climaxExit || thesisBroken || rotate || trailingExit) {
      pending = { asset: candle.asset, side: 'sell', pct: 100, t: candle.t };
      return { action: 'sell', pct: 100 };
    }
    return HOLD;
  }

  return {
    decide,
    stats: () => ({ filledTrades, position, pending, stepIndex }),
  };
}

async function runStdinProtocol(): Promise<void> {
  const bot = createBot();
  const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
  for await (const line of lines) {
    const answer = `${JSON.stringify(bot.decide(line))}\n`;
    if (!process.stdout.write(answer)) {
      await new Promise<void>((resolve) => process.stdout.once('drain', resolve));
    }
  }
}

if (process.argv[1] !== undefined && import.meta.url === pathToFileURL(process.argv[1]).href) {
  await runStdinProtocol();
}
