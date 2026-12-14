import assert from "node:assert/strict";
import { test } from "node:test";
import { freezeJson, type Json, sameJson } from "@erark/kernel";

test("freezeJson copies and deep-freezes plain JSON", () => {
  const source = { a: [1, { b: "x" }], c: null, d: true };
  const frozen = freezeJson<Json>(source);
  assert.deepEqual(frozen, source);
  assert.notEqual(frozen, source);
  assert.ok(Object.isFrozen(frozen));
  assert.ok(Object.isFrozen((frozen as { a: Json[] }).a[1]));
  assert.equal(freezeJson(frozen), frozen);
  assert.ok(Object.is(freezeJson(-0), 0));
});

test("freezeJson keeps __proto__ as a plain own key", () => {
  const source = JSON.parse('{"__proto__": {"x": 1}}');
  const frozen = freezeJson<Json>(source) as { readonly [key: string]: Json };
  assert.equal(Object.getPrototypeOf(frozen), Object.prototype);
  assert.deepEqual(Object.keys(frozen), ["__proto__"]);
});

test("freezeJson rejects values that are not strict JSON", () => {
  const cyclic: { self?: unknown } = {};
  cyclic.self = cyclic;
  const sparse: number[] = [];
  sparse[2] = 1;
  const extra = Object.assign([1], { x: 1 });
  const getter = Object.defineProperty({}, "x", { get: () => 1, enumerable: true });
  const hidden = Object.defineProperty({}, "x", { value: 1, enumerable: false });
  const bad: unknown[] = [
    Number.NaN,
    Number.POSITIVE_INFINITY,
    undefined,
    () => 1,
    Symbol("s"),
    1n,
    new Date(0),
    new Map(),
    { [Symbol("k")]: 1 },
    cyclic,
    sparse,
    extra,
    getter,
    hidden,
    { nested: [undefined] },
  ];
  for (const value of bad) assert.throws(() => freezeJson(value as Json), TypeError);
});

test("freezeJson accepts shared acyclic references and null-prototype objects", () => {
  const shared = { n: 1 };
  const nullProto = Object.assign(Object.create(null), { k: 2 });
  assert.deepEqual(freezeJson<Json>({ a: shared, b: shared, c: nullProto }), { a: { n: 1 }, b: { n: 1 }, c: { k: 2 } });
});

test("sameJson compares structure and ignores key order", () => {
  assert.ok(sameJson({ a: 1, b: [1, { c: null }] }, { b: [1, { c: null }], a: 1 }));
  assert.ok(!sameJson({ a: 1 }, { a: 1, b: 2 }));
  assert.ok(!sameJson({ a: undefined } as unknown as Json, { b: 1 }));
  assert.ok(!sameJson([1, 2], [2, 1]));
  assert.ok(!sameJson([], {}));
  assert.ok(!sameJson({}, []));
  assert.ok(!sameJson(null, {}));
  assert.ok(!sameJson(1, "1"));
});
