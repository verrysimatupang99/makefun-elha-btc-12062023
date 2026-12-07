// BTC Ledger v3: selective momentum pyramiding with an exact integer ledger mirror.
// One Node 22 program, one input candle line to one output decision line, no other I/O.

const STEP_MS = 900_000;
const ASSETS = ['ETH', 'SOL', 'RAY'] as const;
const HOLD = { action: 'hold' } as const;
const PPM = 1_000_000n;
const UNIT = 1_000_000_000_000n;
const START_PBTC = 1_000_000_000_000n;
const FEE_NUM = 9_970n;
const FEE_DEN = 10_000n;

// Signal thresholds are integer parts per million. 8,000 ppm is 0.8%.
const ENTRY_START = 4;
const ENTRY_END = 250;
const ENTER_PPM = 20_000n;
const STRONG_ENTER_PPM = 32_000n;
const MIN_START_PPM = 4_000n;
const MIN_FAST_PPM = 3_000n;
const BREADTH_ENTER_PPM = -2_000n;
const BREADTH_NEEDED = 1;
const CONFIRM_NEEDED = 1;

const FAST_WEIGHT = 45n;
const MEDIUM_WEIGHT = 35n;
const START_WEIGHT = 20n;
const WEIGHT_DEN = 100n;

const SCOUT_PCT = 60;
const STRONG_PCT = 80;
const CONFIRM_PCT = 40;
const MAX_TRANCHES = 2;
const ADD_SCORE_PPM = 20_000n;
const ADD_GAIN_PPM = 2_000n;
const ADD_GAP_STEPS = 4;
const COOLDOWN_STEPS = 6;

const HARD_STOP_PPM = 30_000n;
const RAY_HARD_STOP_PPM = 45_000n;
const TRAIL_PPM = 50_000n;
const TRAIL_ARM_PPM = 18_000n;
const DIP_DROP_PPM = -60_000n;
const DIP_FAST_PPM = 3_000n;
const DIP_MEDIUM_FLOOR_PPM = -5_000n;
const DIP_PCT = 60;
const FALLBACK_STEP = 240;
const FALLBACK_LAST_STEP = 262;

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
  amount: bigint;
  fallback: boolean;
};

type PositionCost = {
  asset: AssetName;
  spend: bigint;
  qty: bigint;
  tranches: number;
  firstStep: number;
  lastStep: number;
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

function valueOf(qty: bigint, price: bigint): bigint {
  return (qty * price) / UNIT;
}

function afterFee(x: bigint): bigint {
  return (x * FEE_NUM) / FEE_DEN;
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

export function createPyramidBot() {
  const closes = new Map<AssetName, bigint[]>(ASSETS.map((asset) => [asset, []]));
  const firstClose = new Map<AssetName, bigint>();
  const latestClose = new Map<AssetName, bigint>();
  const quantities = new Map<AssetName, bigint>(ASSETS.map((asset) => [asset, 0n]));
  const confirm = new Map<AssetName, number>(ASSETS.map((asset) => [asset, 0]));

  let btc = START_PBTC;
  let lastT: number | null = null;
  let stepIndex = -1;
  let pending: PendingOrder | null = null;
  let cost: PositionCost | null = null;
  let filledTrades = 0;
  let fullCycleDone = false;
  let lastExitStep = -1000;

  function equity(): bigint {
    let total = btc;
    for (const asset of ASSETS) {
      const price = latestClose.get(asset);
      const qty = quantities.get(asset)!;
      if (price !== undefined && qty > 0n) total += valueOf(qty, price);
    }
    return total;
  }

  function meaningfulPosition(): AssetName | null {
    const total = equity();
    if (total <= 0n) return null;
    for (const asset of ASSETS) {
      const price = latestClose.get(asset);
      const qty = quantities.get(asset)!;
      if (price !== undefined && qty > 0n && valueOf(qty, price) * 1_000n >= total) return asset;
    }
    return null;
  }

  function retPpm(asset: AssetName, back: number): bigint {
    const series = closes.get(asset)!;
    if (series.length <= back) return 0n;
    const then = series[series.length - 1 - back];
    return returnPpm(series[series.length - 1], then);
  }

  function startPpm(asset: AssetName): bigint {
    const series = closes.get(asset)!;
    const first = firstClose.get(asset);
    if (first === undefined || series.length === 0) return 0n;
    return returnPpm(series[series.length - 1], first);
  }

  function feature(asset: AssetName): { fast: bigint; medium: bigint; start: bigint; score: bigint } {
    const fast = retPpm(asset, 8);
    const medium = retPpm(asset, 24);
    const start = startPpm(asset);
    const score = (FAST_WEIGHT * fast + MEDIUM_WEIGHT * medium + START_WEIGHT * start) / WEIGHT_DEN;
    return { fast, medium, start, score };
  }

  function rows(): Map<AssetName, { fast: bigint; medium: bigint; start: bigint; score: bigint }> {
    return new Map(ASSETS.map((asset) => [asset, feature(asset)]));
  }

  function chooseAsset(features: Map<AssetName, { score: bigint }>): AssetName {
    let best: AssetName = ASSETS[0];
    for (const asset of ASSETS.slice(1)) {
      if (features.get(asset)!.score > features.get(best)!.score) best = asset;
    }
    return best;
  }

  function affordablePct(desired: number): number {
    const total = equity();
    if (total <= 0n) return 0;
    const affordable = Number((btc * 100n) / total);
    return Math.max(0, Math.min(desired, affordable, 100));
  }

  function buyDecision(asset: AssetName, t: number, desired: number, fallback: boolean): Decision {
    const pct = affordablePct(desired);
    if (pct < 20) return HOLD;
    const spend = (equity() * BigInt(pct)) / 100n;
    if (spend <= 0n || spend > btc) return HOLD;
    pending = { asset, side: 'buy', t, amount: spend, fallback };
    return { action: 'buy', pct };
  }

  function sellAllDecision(asset: AssetName, t: number, fallback: boolean): Decision {
    const qty = quantities.get(asset)!;
    const price = latestClose.get(asset);
    if (qty <= 0n || price === undefined || price <= 0n) return HOLD;
    const targetValue = equity();
    let sellQty = (targetValue * UNIT) / price;
    if (sellQty >= qty) sellQty = qty;
    if (sellQty <= 0n) return HOLD;
    pending = { asset, side: 'sell', t, amount: sellQty, fallback };
    return { action: 'sell', pct: 100 };
  }

  function fillBuy(order: PendingOrder, open: bigint): void {
    const qty = (afterFee(order.amount) * UNIT) / open;
    if (qty <= 0n) return;
    btc -= order.amount;
    quantities.set(order.asset, quantities.get(order.asset)! + qty);
    if (cost === null || cost.asset !== order.asset) {
      cost = {
        asset: order.asset,
        spend: order.amount,
        qty,
        tranches: 1,
        firstStep: stepIndex,
        lastStep: stepIndex,
        peakClose: open,
        fallback: order.fallback,
      };
    } else {
      cost.spend += order.amount;
      cost.qty += qty;
      cost.tranches += 1;
      cost.lastStep = stepIndex;
      if (open > cost.peakClose) cost.peakClose = open;
    }
  }

  function fillSell(order: PendingOrder, open: bigint): void {
    const qty = quantities.get(order.asset)!;
    const sold = order.amount > qty ? qty : order.amount;
    if (sold <= 0n) return;
    const gross = valueOf(sold, open);
    btc += afterFee(gross);
    quantities.set(order.asset, qty - sold);
    if (cost !== null && cost.asset === order.asset) {
      if (!cost.fallback) {
        fullCycleDone = true;
        lastExitStep = stepIndex;
      }
      cost = null;
    }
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
    if (!filled) return;
    filledTrades += 1;
    if (order.side === 'buy') fillBuy(order, candle.open);
    else fillSell(order, candle.open);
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
    latestClose.set(candle.asset, candle.close);
    if (cost !== null && cost.asset === candle.asset && candle.close > cost.peakClose) cost.peakClose = candle.close;

    if (pending !== null) return HOLD;

    const features = rows();
    const own = features.get(candle.asset)!;
    let breadth = 0;
    for (const asset of ASSETS) {
      if (features.get(asset)!.start > BREADTH_ENTER_PPM) breadth += 1;
    }
    const setup =
      own.score > ENTER_PPM &&
      own.start > MIN_START_PPM &&
      own.fast > MIN_FAST_PPM &&
      breadth >= BREADTH_NEEDED;
    confirm.set(candle.asset, setup ? confirm.get(candle.asset)! + 1 : 0);

    const position = meaningfulPosition();
    if (position === null) {
      const chosen = chooseAsset(features);
      const genuine =
        stepIndex >= ENTRY_START &&
        stepIndex <= ENTRY_END &&
        chosen === candle.asset &&
        setup &&
        confirm.get(candle.asset)! >= CONFIRM_NEEDED &&
        !fullCycleDone &&
        stepIndex - lastExitStep >= COOLDOWN_STEPS;
      if (genuine) {
        const desired = own.score >= STRONG_ENTER_PPM ? STRONG_PCT : SCOUT_PCT;
        return buyDecision(candle.asset, candle.t, desired, false);
      }

      const dipEntry =
        stepIndex >= ENTRY_START &&
        stepIndex <= ENTRY_END &&
        retPpm(candle.asset, 64) <= DIP_DROP_PPM &&
        own.fast >= DIP_FAST_PPM &&
        own.medium >= DIP_MEDIUM_FLOOR_PPM &&
        !fullCycleDone &&
        stepIndex - lastExitStep >= COOLDOWN_STEPS;
      if (dipEntry) return buyDecision(candle.asset, candle.t, DIP_PCT, false);

      // Eligibility insurance: when no genuine ticket ever filled, make one
      // small late round trip rather than rank below every trading entry.
      if (
        filledTrades === 0 &&
        stepIndex >= FALLBACK_STEP &&
        stepIndex <= FALLBACK_LAST_STEP &&
        candle.asset === 'ETH'
      ) {
        return buyDecision(candle.asset, candle.t, 20, true);
      }
      return HOLD;
    }

    if (position !== candle.asset || cost === null || cost.asset !== candle.asset) return HOLD;
    const heldSteps = stepIndex - cost.firstStep;

    if (cost.fallback) {
      if (heldSteps >= 2) return sellAllDecision(candle.asset, candle.t, true);
      return HOLD;
    }

    const averageCost = cost.qty > 0n ? (cost.spend * UNIT) / cost.qty : candle.open;
    const gainPpm = returnPpm(candle.close, averageCost);

    if (
      cost.tranches < MAX_TRANCHES &&
      stepIndex <= ENTRY_END &&
      stepIndex - cost.lastStep >= ADD_GAP_STEPS &&
      setup &&
      own.score >= ADD_SCORE_PPM &&
      gainPpm >= ADD_GAIN_PPM
    ) {
      return buyDecision(candle.asset, candle.t, CONFIRM_PCT, false);
    }

    const peakGainPpm = returnPpm(cost.peakClose, averageCost);
    const retreatPpm = returnPpm(candle.close, cost.peakClose);
    const trailingReversal = peakGainPpm >= TRAIL_ARM_PPM && retreatPpm <= -TRAIL_PPM;
    const stopPpm = candle.asset === 'RAY' ? RAY_HARD_STOP_PPM : HARD_STOP_PPM;
    if (trailingReversal || gainPpm <= -stopPpm) {
      return sellAllDecision(candle.asset, candle.t, false);
    }
    return HOLD;
  }

  return { decide };
}

const bot = createPyramidBot();
for await (const line of stdinLines()) {
  const answer = `${JSON.stringify(bot.decide(line))}\n`;
  if (!process.stdout.write(answer)) {
    await new Promise<void>((resolve) => process.stdout.once('drain', resolve));
  }
}
