import assert from "node:assert/strict";
import { test } from "node:test";
import { deriveKeyedRng } from "@erark/kernel";
import { KeyedRng } from "../src/rng.ts";

test("KeyedRng matches the SplitMix64-seeded Xoshiro256** reference", () => {
  const vectors: [bigint, bigint[]][] = [
    [0n, [0x99ec5f36cb75f2b4n, 0xbf6e1f784956452an, 0x1a5f849d4933e6e0n, 0x6aa594f1262d2d2cn]],
    [0x123456789abcdef0n, [0xe01d6fafc557f1b9n, 0xbd627ebe4406b404n, 0x2c23132b578b57dbn, 0x2e8b319d4d1f276an]],
    [(1n << 64n) - 1n, [0x8f5520d52a7ead08n, 0xc476a018caa1802dn, 0x81de31c0d260469en, 0xbf658d7e065f3c2fn]],
  ];
  for (const [seed, expected] of vectors) {
    const rng = new KeyedRng(seed);
    assert.deepEqual(
      expected.map(() => rng.nextU64()),
      expected,
    );
  }
  const rng = new KeyedRng(42n);
  assert.deepEqual(
    Array.from({ length: 8 }, () => rng.randBelow(10)),
    [2, 2, 9, 3, 6, 4, 4, 7],
  );
  assert.deepEqual(
    Array.from({ length: 8 }, () => rng.randint(-5, 5)),
    [-5, -1, -1, -1, -4, 2, 1, -1],
  );
  assert.equal(rng.uniform(), 0.6167615425898593);
});

test("KeyedRng validates bounds and handles empty choice without drawing", () => {
  const rng = new KeyedRng(7n);
  assert.throws(() => rng.randBelow(0), RangeError);
  assert.throws(() => rng.randBelow(1.5), RangeError);
  assert.throws(() => rng.randint(2, 1), RangeError);
  assert.throws(() => new KeyedRng(-1n), RangeError);
  assert.throws(() => new KeyedRng(1n << 64n), RangeError);
  const twin = new KeyedRng(7n);
  assert.equal(rng.choice([]), undefined);
  assert.equal(rng.nextU64(), twin.nextU64());
  const wide = rng.randint(-Number.MAX_SAFE_INTEGER, Number.MAX_SAFE_INTEGER);
  assert.ok(Number.isSafeInteger(wide));
  for (let i = 0; i < 100; i++) {
    const u = rng.uniform();
    assert.ok(u >= 0 && u < 1);
    assert.ok(["a", "b"].includes(rng.choice(["a", "b"]) as string));
  }
});

test("deriveKeyedRng is deterministic and isolated per key part", () => {
  const draw = (...args: Parameters<typeof deriveKeyedRng>) => deriveKeyedRng(...args).nextU64();
  const base = draw(1n, 10, 0, "talk", "mood");
  assert.equal(draw(1n, 10, 0, "talk", "mood"), base);
  const variants = [
    draw(2n, 10, 0, "talk", "mood"),
    draw(1n, 11, 0, "talk", "mood"),
    draw(1n, 10, 1, "talk", "mood"),
    draw(1n, 10, 0, "world", "mood"),
    draw(1n, 10, 0, "talk", "mood2"),
    draw(1n, 10, 0, "talk", "mood", "amiya"),
    draw(1n, 10, 0, "talkm", "ood"),
    draw(1n, 10, 0, "talk", "mood", ""),
  ];
  assert.equal(new Set([base, ...variants]).size, variants.length + 1);
  assert.throws(() => deriveKeyedRng(-1n, 0, 0, "p", "t"), RangeError);
  assert.throws(() => deriveKeyedRng(0n, 0.5, 0, "p", "t"), RangeError);
});
