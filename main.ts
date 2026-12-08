// BTC Ledger v5 entrypoint: one candle JSON object in, one decision JSON object out.
// The implementation is split into causal features, an exact integer ledger mirror,
// and the allocation policy. No files, network, randomness, environment state, or diagnostics.

import { ASSETS, type Candle, FeatureTracker } from './src/features.ts';
import { MirrorLedger } from './src/ledger.ts';
import { V5Allocator } from './src/strategy.ts';

function integerText(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9]{1,24}$/.test(value);
}

function parseCandle(line: string): Candle | null {
  try {
    const value = JSON.parse(line) as Record<string, unknown> | null;
    if (value === null || typeof value !== 'object') return null;
    if (!ASSETS.includes(value.asset as (typeof ASSETS)[number])) return null;
    if (!Number.isSafeInteger(value.t)) return null;
    if (!integerText(value.open) || !integerText(value.high) || !integerText(value.low) || !integerText(value.close)) return null;
    return {
      asset: value.asset as (typeof ASSETS)[number],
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

const features = new FeatureTracker();
const ledger = new MirrorLedger();
const allocator = new V5Allocator(features, ledger);

for await (const line of stdinLines()) {
  const candle = parseCandle(line);
  let answer = { action: 'hold' } as const;
  if (candle !== null) {
    ledger.begin(candle);
    ledger.resolvePending(candle);
    features.push(candle);
    ledger.mark(candle);
    ledger.noteEquity();
    answer = allocator.decide(candle);
  }
  const wire = `${JSON.stringify(answer)}\n`;
  if (!process.stdout.write(wire)) {
    await new Promise<void>((resolve) => process.stdout.once('drain', resolve));
  }
}
