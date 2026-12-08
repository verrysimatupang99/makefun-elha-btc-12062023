// v5 allocation logic: broad-regime momentum with a cross-sectional catch-up
// sleeve, convex confirmation adds, and score-aware exposure reduction.

import { ASSETS, type AssetName, type Candle, type FeatureRow, type FeatureTracker } from './features.ts';
import { HOLD, UNIT, type Decision, type MirrorLedger } from './ledger.ts';

const ENTRY_START = 12;
const CATCHUP_ENTRY_START = 16;
const ENTRY_END = 96;
const MOMENTUM_ENTRY_END = 250;
const CONFIRM_NEEDED = 1;
const MAX_CYCLES = 1;
const COOLDOWN_STEPS = 6;

const SOLO_ENTER = 0.020;
const BROAD_ENTER = 0.007;
const STRONG_ENTER = 0.032;
const BROAD_STRONG_ENTER = 0.020;
const MIN_FAST = 0.002;
const BROAD_MIN_FAST = 0.001;
const MAX_FAST_ENTRY = 0.014;
const MIN_MEDIUM = -0.002;
const MIN_START_SOLO = 0.004;
const MIN_START_BROAD = -0.002;

const CATCHUP_ENTER = 0.0;
const CATCHUP_MIN_FAST = 0.0005;
const CATCHUP_MIN_MEDIUM = -0.003;
const CATCHUP_MIN_START = -0.010;
const CATCHUP_SPREAD = 0.006;
const CATCHUP_WIDE_SPREAD = 0.012;
const CATCHUP_CLOSE_POS = 0.32;
const MOMENTUM_OVERRIDE = 0.025;

const SCOUT_PCT = 30;
const STRONG_PCT = 80;
const CATCHUP_PCT = 40;
const CATCHUP_WIDE_PCT = 60;
const ADD_PCT = 30;
const MAX_TRANCHES = 3;
const ADD_SCORE = 0.018;
const ADD_TREND = 0.006;
const ADD_GAIN = 0.002;
const ADD_GAP_STEPS = 6;

const HARD_STOP = 0.020;
const RAY_HARD_STOP = 0.032;
const TRAIL = 0.045;
const RAY_TRAIL = 0.050;
const TRAIL_ARM = 0.018;
const PROFIT_ONE = 0.025;
const PROFIT_ONE_PCT = 20;
const PROFIT_TWO = 0.055;
const PROFIT_TWO_PCT = 20;
const PROFIT_MIN_POSITION = 0.35;
const END_TRAIL_STEP = 260;
const END_TRAIL = 0.015;
const TREND_BREAK_RETREAT = -0.030;
const TREND_BREAK_FAST = -0.0015;

const DIP_DROP = -0.060;
const DIP_FAST = 0.003;
const DIP_MEDIUM_FLOOR = -0.005;
const DIP_PCT = 60;

const FALLBACK_STEP = 282;
const FALLBACK_LAST_STEP = 286;

function positionFraction(ledger: MirrorLedger, asset: AssetName): number {
  const total = ledger.equity();
  if (total <= 0n) return 0;
  const price = ledger.latestClose.get(asset);
  const qty = ledger.quantities.get(asset)!;
  if (price === undefined || qty <= 0n) return 0;
  const value = (qty * price) / UNIT;
  return Number((value * 1_000_000n) / total) / 1_000_000;
}

export class V5Allocator {
  private readonly confirm = new Map<AssetName, number>(ASSETS.map((asset) => [asset, 0]));

  private readonly features: FeatureTracker;
  private readonly ledger: MirrorLedger;

  constructor(features: FeatureTracker, ledger: MirrorLedger) {
    this.features = features;
    this.ledger = ledger;
  }

  private leader(rows: Map<AssetName, FeatureRow>): AssetName {
    let best: AssetName = ASSETS[0];
    for (const asset of ASSETS.slice(1)) {
      if (rows.get(asset)!.score > rows.get(best)!.score) best = asset;
    }
    return best;
  }

  private laggard(rows: Map<AssetName, FeatureRow>): AssetName {
    let worst: AssetName = ASSETS[0];
    for (const asset of ASSETS.slice(1)) {
      const row = rows.get(asset)!;
      const bestRow = rows.get(worst)!;
      if (row.start < bestRow.start || (row.start === bestRow.start && row.trend < bestRow.trend)) worst = asset;
    }
    return worst;
  }

  private leaderSetup(row: FeatureRow, broad: boolean): boolean {
    const threshold = broad ? BROAD_ENTER : SOLO_ENTER;
    const minFast = broad ? BROAD_MIN_FAST : MIN_FAST;
    const minStart = broad ? MIN_START_BROAD : MIN_START_SOLO;
    return (
      row.score > threshold &&
      row.fast > minFast &&
      row.fast <= MAX_FAST_ENTRY &&
      row.medium > MIN_MEDIUM &&
      row.start > minStart
    );
  }

  private catchupSetup(row: FeatureRow, broad: boolean): boolean {
    return (
      broad &&
      row.trend > CATCHUP_ENTER &&
      row.fast >= CATCHUP_MIN_FAST &&
      row.fast <= MAX_FAST_ENTRY &&
      row.medium >= CATCHUP_MIN_MEDIUM &&
      row.start >= CATCHUP_MIN_START &&
      row.closePos >= CATCHUP_CLOSE_POS
    );
  }

  private spread(rows: Map<AssetName, FeatureRow>): number {
    const starts = ASSETS.map((asset) => rows.get(asset)!.start);
    return Math.max(...starts) - Math.min(...starts);
  }

  private genuineEntry(candle: Candle, rows: Map<AssetName, FeatureRow>, broad: boolean): Decision {
    const step = this.ledger.stepIndex;
    if (step < ENTRY_START || step > MOMENTUM_ENTRY_END) return HOLD;
    if (this.ledger.cycles >= MAX_CYCLES || step - this.ledger.lastExitStep < COOLDOWN_STEPS) return HOLD;
    if (this.confirm.get(candle.asset)! < CONFIRM_NEEDED) return HOLD;

    const leader = this.leader(rows);
    const laggard = this.laggard(rows);
    const spread = this.spread(rows);
    const leaderRow = rows.get(leader)!;
    const laggardRow = rows.get(laggard)!;

    let chosen: AssetName | null = null;
    let desired = SCOUT_PCT;
    if (this.leaderSetup(leaderRow, broad) && leaderRow.score >= MOMENTUM_OVERRIDE && step <= MOMENTUM_ENTRY_END) {
      chosen = leader;
      const strongLimit = broad ? BROAD_STRONG_ENTER : STRONG_ENTER;
      desired = leaderRow.score >= strongLimit ? STRONG_PCT : SCOUT_PCT;
    } else if (step >= CATCHUP_ENTRY_START && step <= ENTRY_END && broad && spread >= CATCHUP_SPREAD && this.catchupSetup(laggardRow, broad)) {
      chosen = laggard;
      desired = spread >= CATCHUP_WIDE_SPREAD ? CATCHUP_WIDE_PCT : CATCHUP_PCT;
    } else if (this.leaderSetup(leaderRow, broad)) {
      chosen = leader;
      const strongLimit = broad ? BROAD_STRONG_ENTER : STRONG_ENTER;
      desired = leaderRow.score >= strongLimit ? STRONG_PCT : SCOUT_PCT;
    }

    if (chosen !== candle.asset) return HOLD;
    return this.ledger.buyDecision(candle.asset, candle.t, desired, false);
  }

  private dipEntry(candle: Candle, rows: Map<AssetName, FeatureRow>): Decision {
    const step = this.ledger.stepIndex;
    if (step < ENTRY_START || step > ENTRY_END) return HOLD;
    if (this.ledger.cycles >= MAX_CYCLES || step - this.ledger.lastExitStep < COOLDOWN_STEPS) return HOLD;
    if (this.features.return(candle.asset, 64) <= DIP_DROP) {
      const own = rows.get(candle.asset)!;
      if (own.fast >= DIP_FAST && own.medium >= DIP_MEDIUM_FLOOR) {
        return this.ledger.buyDecision(candle.asset, candle.t, DIP_PCT, false);
      }
    }
    return HOLD;
  }

  private fallbackEntry(candle: Candle, rows: Map<AssetName, FeatureRow>): Decision {
    const step = this.ledger.stepIndex;
    if (this.ledger.filledTrades !== 0 || step < FALLBACK_STEP || step > FALLBACK_LAST_STEP) return HOLD;
    let calmest: AssetName = candle.asset;
    for (const asset of ASSETS) {
      if (rows.get(asset)!.vol < rows.get(calmest)!.vol) calmest = asset;
    }
    if (candle.asset === calmest || step >= FALLBACK_LAST_STEP) {
      return this.ledger.buyDecision(candle.asset, candle.t, 20, true);
    }
    return HOLD;
  }

  private managePosition(candle: Candle, rows: Map<AssetName, FeatureRow>, broad: boolean, position: AssetName): Decision {
    if (position !== candle.asset || this.ledger.cost === null || this.ledger.cost.asset !== candle.asset) return HOLD;
    const ledger = this.ledger;
    const cost = ledger.cost;
    const step = ledger.stepIndex;
    const own = rows.get(candle.asset)!;
    const gain = ledger.positionGain(candle.close);

    if (cost.fallback) {
      if (step < 287) return ledger.sellDecision(candle.asset, candle.t, 100, true);
      return HOLD;
    }

    const fraction = positionFraction(ledger, candle.asset);
    if (fraction >= PROFIT_MIN_POSITION && gain >= PROFIT_ONE && !cost.tookOne) {
      return ledger.sellDecision(candle.asset, candle.t, PROFIT_ONE_PCT, false, 'one');
    }
    if (fraction >= PROFIT_MIN_POSITION && gain >= PROFIT_TWO && !cost.tookTwo) {
      return ledger.sellDecision(candle.asset, candle.t, PROFIT_TWO_PCT, false, 'two');
    }

    const confirmation = this.leaderSetup(own, broad) || this.catchupSetup(own, broad);
    if (
      cost.tranches < MAX_TRANCHES &&
      step <= MOMENTUM_ENTRY_END &&
      step - cost.lastStep >= ADD_GAP_STEPS &&
      confirmation &&
      broad &&
      (own.score >= ADD_SCORE || own.trend >= ADD_TREND) &&
      gain >= ADD_GAIN
    ) {
      return ledger.buyDecision(candle.asset, candle.t, ADD_PCT, false);
    }

    if (candle.close > cost.peakClose) cost.peakClose = candle.close;
    const averageCost = cost.qty > 0n ? (cost.spend * 1_000_000_000_000n) / cost.qty : candle.open;
    const peakGain = Number(cost.peakClose) / Number(averageCost) - 1;
    const retreat = Number(candle.close) / Number(cost.peakClose) - 1;
    const trailWidth = candle.asset === 'RAY' ? RAY_TRAIL : TRAIL;
    const trailing = peakGain >= TRAIL_ARM && retreat <= -trailWidth;
    const stop = candle.asset === 'RAY' ? RAY_HARD_STOP : HARD_STOP;
    const stopped = gain <= -stop;
    const endTrailing = step >= END_TRAIL_STEP && retreat <= -END_TRAIL;
    const trendBreak = gain <= 0.020 && retreat <= TREND_BREAK_RETREAT && own.fast <= TREND_BREAK_FAST && own.medium <= 0;
    if (trailing || stopped || endTrailing || trendBreak) {
      return ledger.sellDecision(candle.asset, candle.t, 100, false);
    }
    return HOLD;
  }

  decide(candle: Candle): Decision {
    if (this.ledger.pending !== null) return HOLD;
    // The final input line has no next open. Any order decided there can only
    // expire unfilled, while force liquidation still marks the position at close.
    if (this.ledger.stepIndex >= 287) return HOLD;
    const rows = this.features.rows();
    const breadth = this.features.breadth(rows);
    const broad = breadth.broad;
    const own = rows.get(candle.asset)!;
    const valid = this.leaderSetup(own, broad) || this.catchupSetup(own, broad);
    this.confirm.set(candle.asset, valid ? this.confirm.get(candle.asset)! + 1 : 0);

    const position = this.ledger.meaningfulPosition();
    if (position === null) {
      const genuine = this.genuineEntry(candle, rows, broad);
      if (genuine.action !== 'hold') return genuine;
      const dip = this.dipEntry(candle, rows);
      if (dip.action !== 'hold') return dip;
      return this.fallbackEntry(candle, rows);
    }
    return this.managePosition(candle, rows, broad, position);
  }
}
