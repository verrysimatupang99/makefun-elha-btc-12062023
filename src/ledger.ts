// Exact integer mirror of the published BTC Ledger market rules.
// Signal code may inspect this state, but every quantity, fee and affordable
// order size is computed with BigInt in the harness's own units.

import { ASSETS, type AssetName, type Candle } from './features.ts';

export const STEP_MS = 900_000;
export const UNIT = 1_000_000_000_000n;
export const START_PBTC = 1_000_000_000_000n;
export const FEE_NUM = 9_970n;
export const FEE_DEN = 10_000n;

export type Decision = { action: 'hold' } | { action: 'buy' | 'sell'; pct: number };
export const HOLD: Decision = { action: 'hold' };

export type PendingOrder = {
  asset: AssetName;
  side: 'buy' | 'sell';
  t: number;
  amount: bigint;
  fallback: boolean;
  profitMark: 'one' | 'two' | null;
};

export type PositionCost = {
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

const assetOrder = new Map<AssetName, number>(ASSETS.map((asset, index) => [asset, index]));

export function valueOf(qty: bigint, price: bigint): bigint {
  return (qty * price) / UNIT;
}

export function afterFee(x: bigint): bigint {
  return (x * FEE_NUM) / FEE_DEN;
}

export class MirrorLedger {
  readonly quantities = new Map<AssetName, bigint>(ASSETS.map((asset) => [asset, 0n]));
  readonly latestClose = new Map<AssetName, bigint>();

  btc = START_PBTC;
  pending: PendingOrder | null = null;
  cost: PositionCost | null = null;
  filledTrades = 0;
  cycles = 0;
  lastExitStep = -1000;
  peakEquity = START_PBTC;

  private firstT: number | null = null;
  private lastT: number | null = null;
  stepIndex = -1;

  begin(candle: Candle): void {
    if (this.firstT === null) this.firstT = candle.t;
    if (this.lastT !== candle.t) {
      this.stepIndex = Math.max(0, Math.round((candle.t - this.firstT) / STEP_MS));
      this.lastT = candle.t;
    }
  }

  equity(): bigint {
    let total = this.btc;
    for (const asset of ASSETS) {
      const price = this.latestClose.get(asset);
      const qty = this.quantities.get(asset)!;
      if (price !== undefined && qty > 0n) total += valueOf(qty, price);
    }
    return total;
  }

  noteEquity(): void {
    const now = this.equity();
    if (now > this.peakEquity) this.peakEquity = now;
  }

  meaningfulPosition(): AssetName | null {
    const total = this.equity();
    if (total <= 0n) return null;
    for (const asset of ASSETS) {
      const price = this.latestClose.get(asset);
      const qty = this.quantities.get(asset)!;
      if (price !== undefined && qty > 0n && valueOf(qty, price) * 1_000n >= total) return asset;
    }
    return null;
  }

  affordablePct(desired: number): number {
    const total = this.equity();
    if (total <= 0n) return 0;
    const affordable = Number((this.btc * 100n) / total);
    return Math.max(0, Math.min(desired, affordable, 100));
  }

  buyDecision(asset: AssetName, t: number, desired: number, fallback: boolean): Decision {
    const pct = this.affordablePct(desired);
    if (pct < 20) return HOLD;
    const spend = (this.equity() * BigInt(pct)) / 100n;
    if (spend <= 0n || spend > this.btc) return HOLD;
    this.pending = { asset, side: 'buy', t, amount: spend, fallback, profitMark: null };
    return { action: 'buy', pct };
  }

  sellDecision(asset: AssetName, t: number, pct: number, fallback: boolean, profitMark: 'one' | 'two' | null = null): Decision {
    const qty = this.quantities.get(asset)!;
    const price = this.latestClose.get(asset);
    if (qty <= 0n || price === undefined || price <= 0n) return HOLD;
    const targetValue = (this.equity() * BigInt(pct)) / 100n;
    let sellQty = (targetValue * UNIT) / price;
    if (sellQty >= qty) sellQty = qty;
    if (sellQty <= 0n) return HOLD;
    this.pending = { asset, side: 'sell', t, amount: sellQty, fallback, profitMark };
    return { action: 'sell', pct };
  }

  private fillBuy(order: PendingOrder, open: bigint): void {
    const qty = (afterFee(order.amount) * UNIT) / open;
    if (qty <= 0n) return;
    this.btc -= order.amount;
    this.quantities.set(order.asset, this.quantities.get(order.asset)! + qty);
    if (this.cost === null || this.cost.asset !== order.asset) {
      this.cost = {
        asset: order.asset,
        spend: order.amount,
        qty,
        tranches: 1,
        firstStep: this.stepIndex,
        lastStep: this.stepIndex,
        peakClose: open,
        fallback: order.fallback,
        tookOne: false,
        tookTwo: false,
      };
    } else {
      this.cost.spend += order.amount;
      this.cost.qty += qty;
      this.cost.tranches += 1;
      this.cost.lastStep = this.stepIndex;
      if (open > this.cost.peakClose) this.cost.peakClose = open;
    }
  }

  private fillSell(order: PendingOrder, open: bigint): void {
    const before = this.quantities.get(order.asset)!;
    const sold = order.amount > before ? before : order.amount;
    if (sold <= 0n) return;
    const gross = valueOf(sold, open);
    this.btc += afterFee(gross);
    this.quantities.set(order.asset, before - sold);
    if (this.cost !== null && this.cost.asset === order.asset) {
      if (order.profitMark === 'one') this.cost.tookOne = true;
      if (order.profitMark === 'two') this.cost.tookTwo = true;
      if (sold >= before) {
        if (!this.cost.fallback) {
          this.cycles += 1;
          this.lastExitStep = this.stepIndex;
        }
        this.cost = null;
      } else {
        this.cost.spend -= (this.cost.spend * sold) / before;
        this.cost.qty -= (this.cost.qty * sold) / before;
      }
    }
  }

  resolvePending(candle: Candle): void {
    if (this.pending === null) return;
    const targetT = this.pending.t + STEP_MS;
    if (candle.t < targetT) return;

    let filled = false;
    let impossible = false;
    if (candle.t === targetT && candle.asset === this.pending.asset) {
      filled = true;
    } else if (candle.t > targetT) {
      impossible = true;
    } else if (candle.t === targetT && assetOrder.get(candle.asset)! > assetOrder.get(this.pending.asset)!) {
      impossible = true;
    }
    if (!filled && !impossible) return;

    const order = this.pending;
    this.pending = null;
    if (!filled) return;
    this.filledTrades += 1;
    if (order.side === 'buy') this.fillBuy(order, candle.open);
    else this.fillSell(order, candle.open);
  }

  mark(candle: Candle): void {
    this.latestClose.set(candle.asset, candle.close);
    if (this.cost !== null && this.cost.asset === candle.asset && candle.close > this.cost.peakClose) {
      this.cost.peakClose = candle.close;
    }
  }

  positionGain(close: bigint): number {
    if (this.cost === null || this.cost.qty <= 0n) return 0;
    const averageCost = (this.cost.spend * UNIT) / this.cost.qty;
    const base = Number(averageCost);
    if (base <= 0) return 0;
    return Number(close) / base - 1;
  }
}
