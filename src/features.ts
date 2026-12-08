// Causal candle features for the v5 allocator. A series is updated only when
// that asset's own input line arrives, so no same-step future information is read.

export const ASSETS = ['ETH', 'SOL', 'RAY'] as const;
export type AssetName = (typeof ASSETS)[number];

export type Candle = {
  asset: AssetName;
  t: number;
  open: bigint;
  high: bigint;
  low: bigint;
  close: bigint;
};

export type FeatureRow = {
  fast: number;
  medium: number;
  slow: number;
  start: number;
  trend: number;
  rel: number;
  vol: number;
  quality: number;
  score: number;
  breakout: number;
  closePos: number;
};

export type Breadth = {
  count: number;
  sync: number;
  mean: number;
  broad: boolean;
};

const FAST_WEIGHT = 0.45;
const MEDIUM_WEIGHT = 0.35;
const START_WEIGHT = 0.20;
const REL_WEIGHT = 0.30;
const VOL_WEIGHT = 0.30;
const QUALITY_WEIGHT = 0.20;

function asNumber(x: bigint): number {
  return Number(x);
}

function ret(series: bigint[], back: number): number {
  if (series.length <= back) return 0;
  const then = asNumber(series[series.length - 1 - back]);
  if (then <= 0) return 0;
  return asNumber(series[series.length - 1]) / then - 1;
}

function meanAbsMove(series: bigint[], width: number): number {
  if (series.length < 3) return 0;
  const first = Math.max(1, series.length - width);
  let total = 0;
  let count = 0;
  for (let i = first; i < series.length; i += 1) {
    const previous = asNumber(series[i - 1]);
    if (previous > 0) {
      total += Math.abs(asNumber(series[i]) / previous - 1);
      count += 1;
    }
  }
  return count === 0 ? 0 : total / count;
}

function efficiency(series: bigint[], width: number): number {
  if (series.length < 3) return 0;
  const first = Math.max(0, series.length - 1 - width);
  let travel = 0;
  for (let i = first + 1; i < series.length; i += 1) {
    travel += Math.abs(asNumber(series[i]) - asNumber(series[i - 1]));
  }
  if (travel <= 0) return 0;
  return (asNumber(series[series.length - 1]) - asNumber(series[first])) / travel;
}

export class FeatureTracker {
  readonly closes = new Map<AssetName, bigint[]>(ASSETS.map((asset) => [asset, []]));
  readonly candles = new Map<AssetName, Candle[]>(ASSETS.map((asset) => [asset, []]));

  push(candle: Candle): void {
    this.candles.get(candle.asset)!.push(candle);
    this.closes.get(candle.asset)!.push(candle.close);
  }

  return(asset: AssetName, back: number): number {
    return ret(this.closes.get(asset)!, back);
  }

  sinceStart(asset: AssetName): number {
    const series = this.closes.get(asset)!;
    if (series.length < 2) return 0;
    const first = asNumber(series[0]);
    if (first <= 0) return 0;
    return asNumber(series[series.length - 1]) / first - 1;
  }

  breakout(asset: AssetName, width: number): number {
    const series = this.closes.get(asset)!;
    if (series.length <= width) return 0;
    let prior = series[series.length - width - 1];
    for (let i = series.length - width; i < series.length - 1; i += 1) {
      if (series[i] > prior) prior = series[i];
    }
    const base = asNumber(prior);
    return base <= 0 ? 0 : asNumber(series[series.length - 1]) / base - 1;
  }

  closePosition(asset: AssetName): number {
    const rows = this.candles.get(asset)!;
    if (rows.length === 0) return 0.5;
    const candle = rows[rows.length - 1];
    if (candle.high <= candle.low) return 0.5;
    return asNumber(candle.close - candle.low) / asNumber(candle.high - candle.low);
  }

  rows(): Map<AssetName, FeatureRow> {
    const raw = new Map<AssetName, FeatureRow>();
    let meanTrend = 0;
    for (const asset of ASSETS) {
      const series = this.closes.get(asset)!;
      const fast = ret(series, 8);
      const medium = ret(series, 24);
      const slow = ret(series, 64);
      const start = this.sinceStart(asset);
      const trend = FAST_WEIGHT * fast + MEDIUM_WEIGHT * medium + START_WEIGHT * start;
      meanTrend += trend / ASSETS.length;
      raw.set(asset, {
        fast,
        medium,
        slow,
        start,
        trend,
        rel: 0,
        vol: meanAbsMove(series, 32),
        quality: efficiency(series, 32),
        score: trend,
        breakout: this.breakout(asset, 24),
        closePos: this.closePosition(asset),
      });
    }
    for (const asset of ASSETS) {
      const row = raw.get(asset)!;
      row.rel = row.trend - meanTrend;
      row.score = row.trend + REL_WEIGHT * row.rel - VOL_WEIGHT * row.vol + QUALITY_WEIGHT * row.quality * 0.01;
    }
    return raw;
  }

  breadth(rows: Map<AssetName, FeatureRow>): Breadth {
    let count = 0;
    let sync = 0;
    let mean = 0;
    for (const asset of ASSETS) {
      const row = rows.get(asset)!;
      if (row.trend > 0) count += 1;
      if (row.fast > 0.003) sync += 1;
      mean += row.trend / ASSETS.length;
    }
    return {
      count,
      sync,
      mean,
      broad: (count >= 2 && mean >= 0.002) || sync >= 2,
    };
  }
}
