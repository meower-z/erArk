import assert from "node:assert/strict";
import { test } from "node:test";
import {
  assemble,
  type Contribution,
  contribute,
  definePlugin,
  definePoint,
  type PluginDef,
  type Point,
} from "@erark/base";

test("definePoint creates frozen invariant point tokens and rejects invalid ids", () => {
  const numPoint = definePoint<number>("stats.num");
  const strPoint = definePoint<string>("stats.str");
  const unkPoint = definePoint<unknown>("stats.unk");

  assert.equal(numPoint.id, "stats.num");
  assert.ok(Object.isFrozen(numPoint));

  // @ts-expect-error Point is invariant: subtype cannot widen to supertype
  const widened: Point<unknown> = numPoint;
  // @ts-expect-error Point is invariant: supertype cannot narrow to subtype
  const narrowed: Point<number> = unkPoint;
  // @ts-expect-error contribute rejects mismatched value type
  const badContrib = () => contribute(numPoint, "k", "wrong");
  // @ts-expect-error contribute cannot widen Point<number> to unknown
  const badWideContrib = () => contribute<unknown>(numPoint, "k", "wrong");
  const badRawPlugin = () =>
    // @ts-expect-error Contribution is opaque: raw object literals cannot bypass contribute()
    definePlugin({ id: "bad_raw", contributions: [{ point: numPoint, key: "k", value: "wrong" }] });
  // @ts-expect-error Point is opaque: raw object literals cannot forge a Point
  const badRawPoint = () => contribute({ id: "stats.num" }, "k", 1);

  assert.equal(widened.id, numPoint.id);
  assert.equal(narrowed.id, unkPoint.id);
  assert.equal(typeof badContrib, "function");
  assert.equal(typeof badWideContrib, "function");
  assert.equal(typeof badRawPlugin, "function");
  assert.equal(typeof badRawPoint, "function");
  assert.notEqual(numPoint, strPoint);

  assert.throws(() => definePoint(""), /Invalid point id/);
  assert.throws(() => definePoint("   "), /Invalid point id/);
  assert.throws(() => definePoint(" leading"), /Invalid point id/);
  assert.throws(() => definePoint("trailing "), /Invalid point id/);
});

test("definePlugin validates ids, deep-freezes copies, and has no global side effects", () => {
  const p = definePoint<number>("test.values");
  const base = definePlugin({ id: "base_0" });
  const reqs = [base];
  const contribs: Contribution[] = [contribute(p, "a", 1)];

  const plugin = definePlugin({ id: "world_1", requires: reqs, contributions: contribs });

  reqs.push(plugin);
  contribs.push(contribute(p, "b", 2));

  assert.equal(plugin.id, "world_1");
  assert.ok(Object.isFrozen(plugin));
  assert.ok(Object.isFrozen(plugin.requires));
  assert.ok(Object.isFrozen(plugin.contributions));
  assert.ok(Object.isFrozen(plugin.contributions?.[0]));
  assert.equal(plugin.requires?.length, 1);
  assert.equal(plugin.contributions?.length, 1);

  for (const badId of ["", "World", "1world", "world-1", "world.1", "_world", "world "]) {
    assert.throws(() => definePlugin({ id: badId }), /Invalid plugin id/);
  }
  assert.throws(() => contribute(p, "", 1), /Invalid contribution key/);
  assert.throws(() => contribute(p, " a ", 1), /Invalid contribution key/);

  const asm0 = assemble([]);
  assert.deepEqual(asm0.plugins, []);
  assert.deepEqual(asm0.entries(p), []);
  assert.deepEqual(asm0.contributions(p), []);
  assert.equal(asm0.get(p, "a"), undefined);

  const forgedContrib = { point: p, key: "raw", value: "wrong" } as unknown as Contribution;
  assert.throws(() => definePlugin({ id: "raw_plugin", contributions: [forgedContrib] }), /Invalid contribution/);
  assert.throws(() => assemble([{ id: "raw_plugin", contributions: [forgedContrib] }]), /Invalid contribution/);
  assert.throws(() => contribute({ id: "stats.num" } as unknown as Point<number>, "k", 1), /Invalid point/);

  const asm1 = assemble([base]);
  const asm2 = assemble([base, plugin]);
  assert.deepEqual(
    asm1.plugins.map((item) => item.id),
    ["base_0"],
  );
  assert.deepEqual(
    asm2.plugins.map((item) => item.id),
    ["base_0", "world_1"],
  );
  assert.equal(asm1.get(p, "a"), undefined);
  assert.equal(asm2.get(p, "a"), 1);
});

test("assemble sorts plugins in deterministic DFS DAG order with enabled-list tie-breaking", () => {
  const orderPoint = definePoint<string>("hook.order");
  const a = definePlugin({ id: "a", contributions: [contribute(orderPoint, "a", "A")] });
  const b = definePlugin({ id: "b", requires: [a], contributions: [contribute(orderPoint, "b", "B")] });
  const c = definePlugin({ id: "c", requires: [a], contributions: [contribute(orderPoint, "c", "C")] });
  const d = definePlugin({
    id: "d",
    requires: [b, c],
    contributions: [contribute(orderPoint, "d1", "D1"), contribute(orderPoint, "d2", "D2")],
  });
  const indie = definePlugin({ id: "indie", contributions: [contribute(orderPoint, "i", "I")] });

  const diamond = assemble([d, c, b, a]);
  assert.deepEqual(
    diamond.plugins.map((item) => item.id),
    ["a", "b", "c", "d"],
  );
  assert.deepEqual(diamond.entries(orderPoint), [
    ["a", "A"],
    ["b", "B"],
    ["c", "C"],
    ["d1", "D1"],
    ["d2", "D2"],
  ]);
  assert.deepEqual(diamond.contributions(orderPoint), [
    { owner: "a", key: "a", value: "A" },
    { owner: "b", key: "b", value: "B" },
    { owner: "c", key: "c", value: "C" },
    { owner: "d", key: "d1", value: "D1" },
    { owner: "d", key: "d2", value: "D2" },
  ]);
  const values: string[] = diamond.contributions(orderPoint).map((item) => item.value);
  // @ts-expect-error contributions keeps the point's value type
  const wrongValues: number[] = diamond.contributions(orderPoint).map((item) => item.value);
  assert.equal(values.length, wrongValues.length);

  const tieBreak = assemble([indie, c, a]);
  assert.deepEqual(
    tieBreak.plugins.map((item) => item.id),
    ["indie", "a", "c"],
  );
  assert.deepEqual(tieBreak.entries(orderPoint), [
    ["i", "I"],
    ["a", "A"],
    ["c", "C"],
  ]);
});

test("assemble throws on missing dependency, wrong plugin instance, or cycle", () => {
  const a1 = definePlugin({ id: "world" });
  const a2 = definePlugin({ id: "world" });
  const b = definePlugin({ id: "favorability", requires: [a1] });
  const c = definePlugin({ id: "talk", requires: [b] });

  assert.throws(
    () => assemble([b]),
    (err: unknown) => err instanceof Error && err.message.includes("favorability") && err.message.includes("world"),
  );
  assert.throws(
    () => assemble([b, c]),
    (err: unknown) => err instanceof Error && err.message.includes("favorability") && err.message.includes("world"),
  );
  assert.throws(
    () => assemble([a2, b]),
    (err: unknown) => err instanceof Error && err.message.includes("favorability") && err.message.includes("world"),
  );

  const cycleA: { id: string; requires: PluginDef[] } = { id: "cycle_a", requires: [] };
  const cycleB: { id: string; requires: PluginDef[] } = { id: "cycle_b", requires: [cycleA] };
  cycleA.requires.push(cycleB);
  assert.throws(() => assemble([cycleA, cycleB]), /Circular plugin dependency: cycle_a -> cycle_b -> cycle_a/);
});

test("assemble enforces uniform duplicate rules naming both owners", () => {
  const p1 = definePoint<number>("shared.point");
  const p2 = definePoint<number>("shared.point");

  const dupA = definePlugin({ id: "dup" });
  const dupB = definePlugin({ id: "dup" });
  assert.throws(() => assemble([dupA, dupA]), /Duplicate plugin id "dup"/);
  assert.throws(() => assemble([dupA, dupB]), /Duplicate plugin id "dup"/);

  const ownerOne = definePlugin({ id: "owner_one", contributions: [contribute(p1, "k1", 1)] });
  const ownerTwo = definePlugin({ id: "owner_two", contributions: [contribute(p2, "k2", 2)] });
  assert.throws(
    () => assemble([ownerOne, ownerTwo]),
    (err: unknown) =>
      err instanceof Error &&
      err.message.includes("shared.point") &&
      err.message.includes("owner_one") &&
      err.message.includes("owner_two"),
  );

  const sameKeyA = definePlugin({ id: "alpha", contributions: [contribute(p1, "same", 1)] });
  const sameKeyB = definePlugin({ id: "beta", contributions: [contribute(p1, "same", 2)] });
  assert.throws(
    () => assemble([sameKeyA, sameKeyB]),
    (err: unknown) =>
      err instanceof Error &&
      err.message.includes("same") &&
      err.message.includes("shared.point") &&
      err.message.includes("alpha") &&
      err.message.includes("beta"),
  );

  const undefPoint = definePoint<number | undefined>("nullable.point");
  const undefDup = definePlugin({
    id: "gamma",
    contributions: [contribute(undefPoint, "k", undefined), contribute(undefPoint, "k", 42)],
  });
  assert.throws(
    () => assemble([undefDup]),
    (err: unknown) => err instanceof Error && err.message.includes("gamma") && err.message.includes("nullable.point"),
  );
});

test("assembly hides mutable maps behind frozen closure methods and keys by point identity", () => {
  const p = definePoint<string>("ui.panels");
  const shadow = definePoint<string>("ui.panels");
  const unused = definePoint<string>("ui.unused");

  const plugin = definePlugin({
    id: "web",
    contributions: [
      contribute(p, "__proto__", "proto-val"),
      contribute(p, "constructor", "ctor-val"),
      contribute(p, "main", "main-val"),
    ],
  });

  const enabled = [plugin];
  const asm = assemble(enabled);
  enabled.pop();

  assert.equal(asm.plugins.length, 1);
  assert.deepEqual(Object.getOwnPropertyNames(asm).sort(), ["contributions", "entries", "get", "plugins"]);
  assert.deepEqual(Object.getOwnPropertySymbols(asm), []);
  assert.ok(Object.isFrozen(asm));
  assert.ok(Object.isFrozen(asm.plugins));

  const entries = asm.entries(p);
  assert.ok(Object.isFrozen(entries));
  assert.ok(entries.every((pair) => Object.isFrozen(pair)));
  const owned = asm.contributions(p);
  assert.ok(Object.isFrozen(owned));
  assert.ok(owned.every((item) => Object.isFrozen(item) && item.owner === "web"));
  assert.deepEqual(
    owned.map((item) => [item.key, item.value]),
    entries,
  );
  assert.equal(asm.get(p, "__proto__"), "proto-val");
  assert.equal(asm.get(p, "constructor"), "ctor-val");
  assert.equal(asm.get(p, "toString"), undefined);
  assert.equal(asm.get(p, "main"), "main-val");

  assert.deepEqual(asm.entries(shadow), []);
  assert.equal(asm.get(shadow, "main"), undefined);
  assert.deepEqual(asm.entries(unused), []);
  assert.ok(Object.isFrozen(asm.entries(unused)));
  assert.deepEqual(asm.contributions(shadow), []);
  assert.ok(Object.isFrozen(asm.contributions(unused)));

  assert.throws(() => {
    (asm.plugins as PluginDef[]).push(plugin);
  }, TypeError);
  assert.throws(() => {
    (entries as unknown[]).push(["x", "y"]);
  }, TypeError);
  assert.throws(() => {
    (entries[0] as unknown as string[])[1] = "mutated";
  }, TypeError);
  assert.throws(() => {
    (owned[0] as { owner: string }).owner = "forged";
  }, TypeError);
});

test("copies, prototype wrappers, and proxies of points and contributions are rejected (#1938)", () => {
  const p = definePoint<string>("forge.point");
  const valid = contribute(p, "ok", "v");
  const clones = <T extends object>(x: T): unknown[] => [
    { ...x },
    Object.assign({}, x),
    Object.create(x),
    structuredClone(x),
    JSON.parse(JSON.stringify(x)),
    new Proxy(x, {}),
  ];

  for (const fake of clones(p)) {
    assert.throws(() => contribute(fake as Point<string>, "k", "v"), /Invalid point/);
  }
  for (const fake of clones(valid)) {
    const contributions = [fake as Contribution];
    assert.throws(() => definePlugin({ id: "forged", contributions }), /Invalid contribution/);
    assert.throws(() => assemble([{ id: "forged", contributions }]), /Invalid contribution/);
  }
  assert.equal(assemble([definePlugin({ id: "real", contributions: [valid] })]).get(p, "ok"), "v");
});

test("definePlugin reads each field once in order and returns the exact contributions it validated", () => {
  const p = definePoint<string>("read.point");
  const valid = contribute(p, "k", "v");
  const forged = { ...valid };
  let elementReads = 0;
  const contributions: Contribution[] = [];
  Object.defineProperty(contributions, 0, {
    enumerable: true,
    get: () => (elementReads++ === 0 ? valid : forged),
  });
  const reads: string[] = [];
  const def = {
    get id() {
      reads.push("id");
      return "getter_plugin";
    },
    get requires() {
      reads.push("requires");
      return [];
    },
    get contributions() {
      reads.push("contributions");
      return contributions;
    },
  };

  const plugin = definePlugin(def);

  assert.deepEqual(reads, ["id", "requires", "contributions"]);
  assert.equal(plugin.id, "getter_plugin");
  assert.equal(plugin.contributions?.[0], valid);
  assert.equal(assemble([plugin]).get(p, "k"), "v");
});
