const MASK = (1n << 64n) - 1n;
const LIMIT = 1n << 64n;
const GOLDEN = 0x9e3779b97f4a7c15n;
const UNIT = 2 ** -53;

function rotl(x: bigint, k: bigint): bigint {
  return ((x << k) & MASK) | (x >> (64n - k));
}

function mix64(value: bigint): bigint {
  let z = value;
  z = ((z ^ (z >> 30n)) * 0xbf58476d1ce4e5b9n) & MASK;
  z = ((z ^ (z >> 27n)) * 0x94d049bb133111ebn) & MASK;
  return z ^ (z >> 31n);
}

export function checkSeed(seed: bigint): bigint {
  if (typeof seed !== "bigint" || seed < 0n || seed >= LIMIT)
    throw new RangeError("seed must be a bigint in [0, 2^64)");
  return seed;
}

export class KeyedRng {
  #s0: bigint;
  #s1: bigint;
  #s2: bigint;
  #s3: bigint;

  constructor(seed: bigint) {
    let state = checkSeed(seed);
    const words: bigint[] = [];
    for (let i = 0; i < 4; i++) {
      state = (state + GOLDEN) & MASK;
      words.push(mix64(state));
    }
    [this.#s0, this.#s1, this.#s2, this.#s3] = words as [bigint, bigint, bigint, bigint];
  }

  nextU64(): bigint {
    const result = (rotl((this.#s1 * 5n) & MASK, 7n) * 9n) & MASK;
    const t = (this.#s1 << 17n) & MASK;
    this.#s2 ^= this.#s0;
    this.#s3 ^= this.#s1;
    this.#s1 ^= this.#s2;
    this.#s0 ^= this.#s3;
    this.#s2 ^= t;
    this.#s3 = rotl(this.#s3, 45n);
    return result;
  }

  uniform(): number {
    return Number(this.nextU64() >> 11n) * UNIT;
  }

  #below(bound: bigint): bigint {
    const threshold = (LIMIT - bound) % bound;
    for (;;) {
      const r = this.nextU64();
      if (r >= threshold) return r % bound;
    }
  }

  randBelow(bound: number): number {
    if (!Number.isSafeInteger(bound) || bound < 1)
      throw new RangeError(`bound must be a positive safe integer: ${bound}`);
    return Number(this.#below(BigInt(bound)));
  }

  randint(low: number, high: number): number {
    if (!Number.isSafeInteger(low) || !Number.isSafeInteger(high) || low > high) {
      throw new RangeError(`randint needs safe integers low <= high: ${low}, ${high}`);
    }
    return Number(BigInt(low) + this.#below(BigInt(high) - BigInt(low) + 1n));
  }

  choice<T>(items: readonly T[]): T | undefined {
    return items.length === 0 ? undefined : items[this.randBelow(items.length)];
  }
}

const ENCODER = new TextEncoder();

function frame(parts: readonly string[]): Uint8Array {
  const encoded = parts.map((part) => ENCODER.encode(part));
  const out = new Uint8Array(encoded.reduce((n, bytes) => n + 4 + bytes.length, 0));
  const view = new DataView(out.buffer);
  let at = 0;
  for (const bytes of encoded) {
    view.setUint32(at, bytes.length, true);
    out.set(bytes, at + 4);
    at += 4 + bytes.length;
  }
  return out;
}

export function hash64(bytes: Uint8Array): bigint {
  const padded = new Uint8Array(Math.ceil(bytes.length / 8) * 8);
  padded.set(bytes);
  const view = new DataView(padded.buffer);
  let h = 0x243f6a8885a308d3n;
  for (let at = 0; at < padded.length; at += 8) {
    h = mix64(((h ^ view.getBigUint64(at, true)) + GOLDEN) & MASK);
  }
  return mix64((h ^ BigInt(bytes.length)) & MASK);
}

export function deriveKeyedRng(
  saveSeed: bigint,
  clock: number,
  sub: number,
  pluginId: string,
  tag: string,
  who?: string,
): KeyedRng {
  checkSeed(saveSeed);
  if (!Number.isSafeInteger(clock) || !Number.isSafeInteger(sub))
    throw new RangeError("clock and sub must be integers");
  const whoPart = who === undefined ? "" : `w:${who}`;
  return new KeyedRng(hash64(frame([String(saveSeed), String(clock), String(sub), pluginId, tag, whoPart])));
}
