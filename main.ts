// BTC Ledger entry: convex opening rotation with exact decimal parsing.
// One self-contained Node 22 program. It speaks only the candle/decision line protocol.

const STEP_MS = 900_000;
const ASSETS = ['ETH', 'SOL', 'RAY'] as const;
const HOLD = { action: 'hold' } as const;
const PPM = 1_000_000n;

const SCOUT_STEP = 4;
const OPENING_WINDOW_END = 12;
const CORE_BUY_PCT = 100;
const FALLBACK_STEP = 240;
const FALLBACK_LAST_STEP = 262;
const TRAIL_PPM = 60_000n; // 6% retreat from the post-entry close peak.
const TRAIL_ARM_PPM = 15_000n; // Arm that exit only after a 1.5% gain.
const HARD_STOP_MAJOR_PPM = 80_000n; // Catastrophe-only ETH/SOL exit.
const HARD_STOP_RAY_PPM = 100_000n; // RAY's ordinary noise band is wider.

type AssetName = (typeof ASSETS)[number];
type Decision = { action: 'hold' } | { action: 'buy' | 'sell'; pct: number };

type Candle = {
  asset: AssetName;
  t: number;
  open: bigint;
  high: bigint;
  low: bigint;
  close: bigint;
};

type PendingOrder = {
  asset: AssetName;
  side: 'buy' | 'sell';
  t: number;
  fallback: boolean;
};

type Position = {
  asset: AssetName;
  entryOpen: bigint;
  entryStep: number;
  peakClose: bigint;
  fallback: boolean;
};

const assetOrder = new Map<AssetName, number>(ASSETS.map((asset, index) => [asset, index]));

function integerText(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9]{1,24}$/.test(value);
}

function parseCandle(line: string): Candle | null {
  try {
    const value = JSON.parse(line) as Record<string, unknown> | null;
    if (value === null || typeof value !== 'object') return null;
    if (!ASSETS.includes(value.asset as AssetName)) return null;
    if (!Number.isSafeInteger(value.t)) return null;
    if (!integerText(value.open) || !integerText(value.high) || !integerText(value.low) || !integerText(value.close)) return null;
    return {
      asset: value.asset as AssetName,
      t: value.t as number,
      open: BigInt(value.open),
      high: BigInt(value.high),
      low: BigInt(value.low),
      close: BigInt(value.close),
    };
  } catch {
    return null;
  }
}

function returnPpm(now: bigint, then: bigint): bigint {
  if (then <= 0n) return 0n;
  return ((now - then) * PPM) / then;
}

async function* stdinLines(): AsyncGenerator<string> {
  let rest: Buffer = Buffer.alloc(0);
  for await (const chunk of process.stdin as AsyncIterable<Buffer>) {
    rest = rest.length === 0 ? chunk : Buffer.concat([rest, chunk]);
    for (let nl = rest.indexOf(0x0a); nl !== -1; nl = rest.indexOf(0x0a)) {
      yield rest.subarray(0, nl).toString('utf8');
      rest = rest.subarray(nl + 1);
    }
  }
  if (rest.length > 0) yield rest.toString('utf8');
}

export function createConvictionBot() {
  const closes = new Map<AssetName, bigint[]>(ASSETS.map((asset) => [asset, []]));
  const firstClose = new Map<AssetName, bigint>();
  let lastT: number | null = null;
  let stepIndex = -1;
  let pending: PendingOrder | null = null;
  let position: Position | null = null;
  let openingDone = false;
  let openingFilled = false;
  let filledTrades = 0;

  function moveSinceStartPpm(asset: AssetName): bigint {
    const series = closes.get(asset)!;
    const first = firstClose.get(asset);
    if (first === undefined || series.length === 0) return 0n;
    return returnPpm(series[series.length - 1], first);
  }

  function openingLeader(): AssetName {
    let best: AssetName = ASSETS[0];
    let bestMove = moveSinceStartPpm(best);
    for (const asset of ASSETS.slice(1)) {
      const move = moveSinceStartPpm(asset);
      if (move > bestMove) {
        best = asset;
        bestMove = move;
      }
    }
    return best;
  }

  function resolvePending(candle: Candle): void {
    if (pending === null) return;
    const targetT = pending.t + STEP_MS;
    if (candle.t < targetT) return;

    let filled = false;
    let impossible = false;
    if (candle.t === targetT && candle.asset === pending.asset) {
      filled = true;
    } else if (candle.t > targetT) {
      impossible = true;
    } else if (candle.t === targetT && assetOrder.get(candle.asset)! > assetOrder.get(pending.asset)!) {
      impossible = true;
    }
    if (!filled && !impossible) return;

    const order = pending;
    pending = null;
    if (!filled) {
      if (!order.fallback && !openingFilled) openingDone = false;
      return;
    }

    filledTrades += 1;
    if (order.side === 'buy') {
      position = {
        asset: order.asset,
        entryOpen: candle.open,
        entryStep: stepIndex,
        peakClose: candle.open,
        fallback: order.fallback,
      };
      if (!order.fallback) openingFilled = true;
    } else {
      position = null;
    }
  }

  function decide(line: string): Decision {
    const candle = parseCandle(line);
    if (candle === null) return HOLD;

    if (lastT !== candle.t) {
      stepIndex += 1;
      lastT = candle.t;
    }
    resolvePending(candle);

    const series = closes.get(candle.asset)!;
    if (!firstClose.has(candle.asset)) firstClose.set(candle.asset, candle.close);
    series.push(candle.close);
    if (position !== null && position.asset === candle.asset && candle.close > position.peakClose) {
      position.peakClose = candle.close;
    }

    if (pending !== null) return HOLD;

    if (position === null) {
      // The core convex ticket: after one hour, commit fully to the strongest
      // asset visible in this window. The selection is intentionally early; in
      // a three-day scoring window, waiting for a textbook long moving average
      // sacrifices most of the move that matters.
      if (!openingDone && stepIndex >= SCOUT_STEP && stepIndex <= OPENING_WINDOW_END) {
        const leader = openingLeader();
        if (candle.asset === leader) {
          openingDone = true;
          pending = { asset: candle.asset, side: 'buy', t: candle.t, fallback: false };
          return { action: 'buy', pct: CORE_BUY_PCT };
        }
      }

      // Prize eligibility insurance. This branch is expected to be unreachable
      // on a complete feed, but a gap-created miss must never leave the entry
      // below the one-filled-trade bar.
      const noFillYet = filledTrades === 0 && position === null;
      if (noFillYet && stepIndex >= FALLBACK_STEP && stepIndex <= FALLBACK_LAST_STEP && candle.asset === 'ETH') {
        pending = { asset: candle.asset, side: 'buy', t: candle.t, fallback: true };
        return { action: 'buy', pct: 20 };
      }
      return HOLD;
    }

    if (position.asset !== candle.asset) return HOLD;
    const heldSteps = stepIndex - position.entryStep;

    if (position.fallback) {
      if (heldSteps >= 2) {
        pending = { asset: candle.asset, side: 'sell', t: candle.t, fallback: true };
        return { action: 'sell', pct: 100 };
      }
      return HOLD;
    }

    // Drawdown is part of the rank key, so the convex position is not a blind
    // buy-and-forget ticket. A very wide trailing exit protects only against a
    // genuine reversal; tighter stops were rejected in validation because they
    // convert ordinary crypto noise into fee-paying whipsaws.
    const gainPpm = returnPpm(candle.close, position.entryOpen);
    const peakGainPpm = returnPpm(position.peakClose, position.entryOpen);
    const retreatPpm = returnPpm(candle.close, position.peakClose);
    const trailingReversal = peakGainPpm >= TRAIL_ARM_PPM && retreatPpm <= -TRAIL_PPM;
    const disasterPpm = candle.asset === 'RAY' ? HARD_STOP_RAY_PPM : HARD_STOP_MAJOR_PPM;
    const disaster = gainPpm <= -disasterPpm;

    if (heldSteps >= 2 && (trailingReversal || disaster)) {
      pending = { asset: candle.asset, side: 'sell', t: candle.t, fallback: false };
      return { action: 'sell', pct: 100 };
    }
    return HOLD;
  }

  return { decide };
}

const bot = createConvictionBot();
for await (const line of stdinLines()) {
  const answer = `${JSON.stringify(bot.decide(line))}\n`;
  if (!process.stdout.write(answer)) {
    await new Promise<void>((resolve) => process.stdout.once('drain', resolve));
  }
}
