// BTC Ledger v4: breadth-conditioned momentum allocation with exact integer accounting.
// One candle line in, one decision line out; no files, network, randomness, or diagnostics.

const STEP_MS = 900_000;
const ASSETS = ['ETH', 'SOL', 'RAY'] as const;
const HOLD = { action: 'hold' } as const;
const UNIT = 1_000_000_000_000n;
const START_PBTC = 1_000_000_000_000n;
const FEE_NUM = 9_970n;
const FEE_DEN = 10_000n;

const ENTRY_START = 8;
const ENTRY_END = 250;
const FAST_WEIGHT = 0.45;
const MEDIUM_WEIGHT = 0.35;
const START_WEIGHT = 0.20;
const REL_WEIGHT = 0.35;
const VOL_WEIGHT = 0.35;
const QUALITY_WEIGHT = 0.20;

const SOLO_ENTER = 0.020;
const BROAD_ENTER = 0.007;
const STRONG_ENTER = 0.032;
const BROAD_STRONG_ENTER = 0.020;
const MIN_FAST = 0.002;
const BROAD_MIN_FAST = 0.001;
const MIN_MEDIUM = -0.002;
const MIN_START_SOLO = 0.004;
const MIN_START_BROAD = -0.002;
const BREADTH_TREND = 0.0;
const BREADTH_NEEDED = 2;
const BROAD_MEAN = 0.002;
const SYNC_FAST = 0.003;
const SYNC_NEEDED = 2;
const CONFIRM_NEEDED = 1;

const SCOUT_PCT = 20;
const STRONG_PCT = 80;
const ADD_PCT = 30;
const MAX_TRANCHES = 3;
const ADD_SCORE = 0.018;
const ADD_GAIN = 0.002;
const ADD_GAP_STEPS = 6;

const HARD_STOP = 0.020;
const RAY_HARD_STOP = 0.032;
const TRAIL = 0.050;
const TRAIL_ARM = 0.018;
const WEAK_EXIT = -99.0;
const WEAK_GAIN = 0.002;
const MIN_HOLD = 12;
const MAX_CYCLES = 1;
const COOLDOWN_STEPS = 6;
const END_EXIT_STEP = 276;
const END_EXIT_SCORE = -99.0;
const END_TRAIL_STEP = 260;
const END_TRAIL = 0.015;
const PROFIT_ONE = 99.0;
const PROFIT_ONE_PCT = 20;
const PROFIT_TWO = 99.0;
const PROFIT_TWO_PCT = 20;

const DIP_ENABLED = true;
const DIP_DROP = -0.060;
const DIP_FAST = 0.003;
const DIP_MEDIUM_FLOOR = -0.005;
const DIP_PCT = 60;

const FALLBACK_STEP = 282;
const FALLBACK_LAST_STEP = 286;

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
  profitMark: 'one' | 'two' | null;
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
  tookOne: boolean;
  tookTwo: boolean;
};

type FeatureRow = {
  fast: number;
  medium: number;
  start: number;
  trend: number;
  rel: number;
  vol: number;
  quality: number;
  score: number;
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

function valueOf(qty: bigint, price: bigint): bigint {
  return (qty * price) / UNIT;
}

function afterFee(x: bigint): bigint {
  return (x * FEE_NUM) / FEE_DEN;
}

function closeNumber(x: bigint): number {
  return Number(x);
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

export function createRegimeBot() {
  const closes = new Map<AssetName, bigint[]>(ASSETS.map((asset) => [asset, []]));
  const latestClose = new Map<AssetName, bigint>();
  const quantities = new Map<AssetName, bigint>(ASSETS.map((asset) => [asset, 0n]));
  const confirm = new Map<AssetName, number>(ASSETS.map((asset) => [asset, 0]));

  let btc = START_PBTC;
  let firstT: number | null = null;
  let lastT: number | null = null;
  let stepIndex = -1;
  let pending: PendingOrder | null = null;
  let cost: PositionCost | null = null;
  let filledTrades = 0;
  let cycles = 0;
  let lastExitStep = -1000;

  function observedStep(t: number): number {
    if (firstT === null) return 0;
    return Math.max(0, Math.round((t - firstT) / STEP_MS));
  }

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

  function ret(asset: AssetName, back: number): number {
    const series = closes.get(asset)!;
    if (series.length <= back) return 0;
    const then = closeNumber(series[series.length - 1 - back]);
    if (then <= 0) return 0;
    return closeNumber(series[series.length - 1]) / then - 1;
  }

  function sinceStart(asset: AssetName): number {
    const series = closes.get(asset)!;
    if (series.length < 2) return 0;
    const first = closeNumber(series[0]);
    if (first <= 0) return 0;
    return closeNumber(series[series.length - 1]) / first - 1;
  }

  function meanAbsMove(asset: AssetName, width: number): number {
    const series = closes.get(asset)!;
    if (series.length < 3) return 0;
    const first = Math.max(1, series.length - width);
    let total = 0;
    let count = 0;
    for (let i = first; i < series.length; i += 1) {
      const previous = closeNumber(series[i - 1]);
      if (previous > 0) {
        total += Math.abs(closeNumber(series[i]) / previous - 1);
        count += 1;
      }
    }
    return count === 0 ? 0 : total / count;
  }

  function efficiency(asset: AssetName, width: number): number {
    const series = closes.get(asset)!;
    if (series.length < 3) return 0;
    const first = Math.max(0, series.length - 1 - width);
    let travel = 0;
    for (let i = first + 1; i < series.length; i += 1) {
      travel += Math.abs(closeNumber(series[i]) - closeNumber(series[i - 1]));
    }
    if (travel <= 0) return 0;
    return (closeNumber(series[series.length - 1]) - closeNumber(series[first])) / travel;
  }

  function rows(): Map<AssetName, FeatureRow> {
    const raw = new Map<AssetName, FeatureRow>();
    let meanTrend = 0;
    for (const asset of ASSETS) {
      const fast = ret(asset, 8);
      const medium = ret(asset, 24);
      const start = sinceStart(asset);
      const trend = FAST_WEIGHT * fast + MEDIUM_WEIGHT * medium + START_WEIGHT * start;
      meanTrend += trend / ASSETS.length;
      raw.set(asset, {
        fast,
        medium,
        start,
        trend,
        rel: 0,
        vol: meanAbsMove(asset, 32),
        quality: efficiency(asset, 32),
        score: trend,
      });
    }
    for (const asset of ASSETS) {
      const row = raw.get(asset)!;
      row.rel = row.trend - meanTrend;
      row.score = row.trend + REL_WEIGHT * row.rel - VOL_WEIGHT * row.vol + QUALITY_WEIGHT * row.quality * 0.01;
    }
    return raw;
  }

  function breadth(rows: Map<AssetName, FeatureRow>): { count: number; sync: number; mean: number } {
    let count = 0;
    let sync = 0;
    let mean = 0;
    for (const asset of ASSETS) {
      const row = rows.get(asset)!;
      if (row.trend > BREADTH_TREND) count += 1;
      if (row.fast > SYNC_FAST) sync += 1;
      mean += row.trend / ASSETS.length;
    }
    return { count, sync, mean };
  }

  function broadActive(rows: Map<AssetName, FeatureRow>): boolean {
    const state = breadth(rows);
    return (state.count >= BREADTH_NEEDED && state.mean >= BROAD_MEAN) || state.sync >= SYNC_NEEDED;
  }

  function chooseAsset(rows: Map<AssetName, FeatureRow>): AssetName {
    let best: AssetName = ASSETS[0];
    for (const asset of ASSETS.slice(1)) {
      if (rows.get(asset)!.score > rows.get(best)!.score) best = asset;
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
    pending = { asset, side: 'buy', t, amount: spend, fallback, profitMark: null };
    return { action: 'buy', pct };
  }

  function sellDecision(asset: AssetName, t: number, pct: number, fallback: boolean, profitMark: 'one' | 'two' | null = null): Decision {
    const qty = quantities.get(asset)!;
    const price = latestClose.get(asset);
    if (qty <= 0n || price === undefined || price <= 0n) return HOLD;
    const targetValue = (equity() * BigInt(pct)) / 100n;
    let sellQty = (targetValue * UNIT) / price;
    if (sellQty >= qty) sellQty = qty;
    if (sellQty <= 0n) return HOLD;
    pending = { asset, side: 'sell', t, amount: sellQty, fallback, profitMark };
    return { action: 'sell', pct };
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
        tookOne: false,
        tookTwo: false,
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
    const before = quantities.get(order.asset)!;
    const sold = order.amount > before ? before : order.amount;
    if (sold <= 0n) return;
    const gross = valueOf(sold, open);
    btc += afterFee(gross);
    quantities.set(order.asset, before - sold);
    if (cost !== null && cost.asset === order.asset) {
      if (order.profitMark === 'one') cost.tookOne = true;
      if (order.profitMark === 'two') cost.tookTwo = true;
      if (sold >= before) {
        if (!cost.fallback) {
          cycles += 1;
          lastExitStep = stepIndex;
        }
        cost = null;
      } else {
        cost.spend -= (cost.spend * sold) / before;
        cost.qty -= (cost.qty * sold) / before;
      }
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

  function entrySetup(candle: Candle, features: Map<AssetName, FeatureRow>): { setup: boolean; broad: boolean } {
    const own = features.get(candle.asset)!;
    const broad = broadActive(features);
    const threshold = broad ? BROAD_ENTER : SOLO_ENTER;
    const minFast = broad ? BROAD_MIN_FAST : MIN_FAST;
    const minStart = broad ? MIN_START_BROAD : MIN_START_SOLO;
    const setup = own.score > threshold && own.fast > minFast && own.medium > MIN_MEDIUM && own.start > minStart;
    confirm.set(candle.asset, setup ? confirm.get(candle.asset)! + 1 : 0);
    return { setup, broad };
  }

  function genuineEntry(candle: Candle, features: Map<AssetName, FeatureRow>, setup: boolean, broad: boolean): Decision {
    const chosen = chooseAsset(features);
    if (
      stepIndex < ENTRY_START ||
      stepIndex > ENTRY_END ||
      chosen !== candle.asset ||
      !setup ||
      confirm.get(candle.asset)! < CONFIRM_NEEDED ||
      cycles >= MAX_CYCLES ||
      stepIndex - lastExitStep < COOLDOWN_STEPS
    ) {
      return HOLD;
    }
    const strongLimit = broad ? BROAD_STRONG_ENTER : STRONG_ENTER;
    const desired = features.get(candle.asset)!.score >= strongLimit ? STRONG_PCT : SCOUT_PCT;
    return buyDecision(candle.asset, candle.t, desired, false);
  }

  function dipEntry(candle: Candle, features: Map<AssetName, FeatureRow>): Decision {
    if (!DIP_ENABLED || stepIndex < ENTRY_START || stepIndex > ENTRY_END) return HOLD;
    if (cycles >= MAX_CYCLES || stepIndex - lastExitStep < COOLDOWN_STEPS) return HOLD;
    const own = features.get(candle.asset)!;
    if (ret(candle.asset, 64) <= DIP_DROP && own.fast >= DIP_FAST && own.medium >= DIP_MEDIUM_FLOOR) {
      return buyDecision(candle.asset, candle.t, DIP_PCT, false);
    }
    return HOLD;
  }

  function fallbackEntry(candle: Candle, features: Map<AssetName, FeatureRow>): Decision {
    if (filledTrades !== 0 || stepIndex < FALLBACK_STEP || stepIndex > FALLBACK_LAST_STEP) return HOLD;
    let calmest: AssetName = candle.asset;
    for (const asset of ASSETS) {
      if (features.get(asset)!.vol < features.get(calmest)!.vol) calmest = asset;
    }
    if (candle.asset === calmest || stepIndex >= FALLBACK_LAST_STEP) {
      return buyDecision(candle.asset, candle.t, 20, true);
    }
    return HOLD;
  }

  function managePosition(candle: Candle, features: Map<AssetName, FeatureRow>, setup: boolean, position: AssetName): Decision {
    if (position !== candle.asset || cost === null || cost.asset !== candle.asset) return HOLD;
    const heldSteps = stepIndex - cost.firstStep;
    const averageCost = cost.qty > 0n ? (cost.spend * UNIT) / cost.qty : candle.open;
    const gain = closeNumber(candle.close) / closeNumber(averageCost) - 1;
    const own = features.get(candle.asset)!;

    if (cost.fallback) {
      if (stepIndex < 287) return sellDecision(candle.asset, candle.t, 100, true);
      return HOLD;
    }

    if (gain >= PROFIT_ONE && !cost.tookOne) {
      cost.tookOne = true;
      return sellDecision(candle.asset, candle.t, PROFIT_ONE_PCT, false, 'one');
    }
    if (gain >= PROFIT_TWO && !cost.tookTwo) {
      cost.tookTwo = true;
      return sellDecision(candle.asset, candle.t, PROFIT_TWO_PCT, false, 'two');
    }

    if (
      cost.tranches < MAX_TRANCHES &&
      stepIndex <= ENTRY_END &&
      stepIndex - cost.lastStep >= ADD_GAP_STEPS &&
      setup &&
      broadActive(features) &&
      own.score >= ADD_SCORE &&
      gain >= ADD_GAIN
    ) {
      return buyDecision(candle.asset, candle.t, ADD_PCT, false);
    }

    if (candle.close > cost.peakClose) cost.peakClose = candle.close;
    const peakGain = closeNumber(cost.peakClose) / closeNumber(averageCost) - 1;
    const retreat = closeNumber(candle.close) / closeNumber(cost.peakClose) - 1;
    const trailing = peakGain >= TRAIL_ARM && retreat <= -TRAIL;
    const stop = candle.asset === 'RAY' ? RAY_HARD_STOP : HARD_STOP;
    const stopped = gain <= -stop;
    const weak = heldSteps >= MIN_HOLD && own.score < WEAK_EXIT && gain < WEAK_GAIN;
    const endgame = stepIndex >= END_EXIT_STEP && own.score < END_EXIT_SCORE;
    const endTrailing = stepIndex >= END_TRAIL_STEP && retreat <= -END_TRAIL;
    if (trailing || stopped || weak || endgame || endTrailing) {
      return sellDecision(candle.asset, candle.t, 100, false);
    }
    return HOLD;
  }

  function decide(line: string): Decision {
    const candle = parseCandle(line);
    if (candle === null) return HOLD;

    if (firstT === null) firstT = candle.t;
    if (lastT !== candle.t) {
      stepIndex = observedStep(candle.t);
      lastT = candle.t;
    }
    resolvePending(candle);

    const series = closes.get(candle.asset)!;
    series.push(candle.close);
    latestClose.set(candle.asset, candle.close);
    if (cost !== null && cost.asset === candle.asset && candle.close > cost.peakClose) cost.peakClose = candle.close;

    if (pending !== null) return HOLD;

    const features = rows();
    const { setup, broad } = entrySetup(candle, features);
    const position = meaningfulPosition();

    if (position === null) {
      const genuine = genuineEntry(candle, features, setup, broad);
      if (genuine.action !== 'hold') return genuine;
      const dip = dipEntry(candle, features);
      if (dip.action !== 'hold') return dip;
      return fallbackEntry(candle, features);
    }

    return managePosition(candle, features, setup, position);
  }

  return { decide };
}

const bot = createRegimeBot();
for await (const line of stdinLines()) {
  const answer = `${JSON.stringify(bot.decide(line))}\n`;
  if (!process.stdout.write(answer)) {
    await new Promise<void>((resolve) => process.stdout.once('drain', resolve));
  }
}
