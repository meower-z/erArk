import assert from "node:assert/strict";
import { test } from "node:test";
import { createKernel, type DirtyChange, defineIndex, globalField, type KernelSpec } from "@erark/kernel";
import { BUSY, COUNTS, calls, DAY, FAVOR, harness, LOCATION, makeKernel, ROOMS } from "./fixture.ts";

const open = (spec: Partial<KernelSpec>) => createKernel({ playerId: "p", actions: [], ...spec });

test("indexes build at startup in dependency order and stay in parity", () => {
  const { kernel } = makeKernel();
  kernel.read("world", (v) => {
    assert.deepEqual(v.lookup(ROOMS), { office: ["doctor"] });
    assert.deepEqual(v.lookup(COUNTS), { office: 1 });
    assert.deepEqual(v.lookup(BUSY), []);
  });
  kernel.verifyIndexes();
});

test("lookups see writes made earlier in the same scope", () => {
  const h = makeKernel();
  h.write((w) => {
    w.addActor("amiya");
    w.setEntity(LOCATION, "amiya", "hall");
    assert.deepEqual(w.lookup(ROOMS), { hall: ["amiya"], office: ["doctor"] });
    assert.deepEqual(w.lookup(COUNTS), { hall: 1, office: 1 });
  });
  h.kernel.verifyIndexes();
});

test("only indexes whose sources changed recompute, and unchanged values stop propagation", () => {
  const h = makeKernel();
  const before = { ...calls };
  h.write((w) => w.setEntity(FAVOR, "doctor", 5));
  h.write((w) => w.setGlobal(DAY, 3));
  assert.deepEqual(calls, before);

  h.write((w) => w.setEntity(LOCATION, "nobody", "office"));
  assert.equal(calls.rooms, before.rooms + 1);
  assert.equal(calls.counts, before.counts);

  h.takeChanges();
  h.write((w) => w.setEntity(LOCATION, "doctor", "hall"));
  const changes = h.takeChanges();
  assert.equal(calls.counts, before.counts + 1);
  assert.ok(changes.includes("world.counts||"));
  assert.ok(!changes.includes("world.busy||"));
  h.kernel.verifyIndexes();
});

test("update receives only the changes that match its sources", () => {
  const seen: DirtyChange[][] = [];
  const probe = defineIndex<number>({
    id: "probe.count",
    owner: "probe",
    sources: [DAY, FAVOR],
    build: () => 0,
    update(_v, prev, changed) {
      seen.push([...changed]);
      return prev + 1;
    },
  });
  const h = harness({ playerId: "p", fields: [DAY, FAVOR, LOCATION], indexes: [probe] });
  h.write((w) => {
    w.setEntity(FAVOR, "p", 1);
    w.setEntity(LOCATION, "p", "hall");
    w.setGlobal(DAY, 2);
  });
  assert.deepEqual(
    seen.map((batch) => batch.map((c) => c.target)),
    [[FAVOR, DAY]],
  );
  h.kernel.read("probe", (v) => assert.equal(v.lookup(probe), 1));
});

test("incremental update stays equal to a full rebuild", () => {
  const before = calls.busy;
  const { kernel } = makeKernel(
    7n,
    { decideNpc: (r, who) => (r.clock === 0 ? { action: "world.wait", args: who === "amiya" ? 5 : 2 } : null) },
    [
      {
        owner: "world",
        run(w) {
          w.addActor("amiya");
          w.addActor("kaltsit");
        },
      },
    ],
  );
  kernel.read("world", (v) => assert.deepEqual(v.lookup(BUSY), ["amiya", "kaltsit"]));
  kernel.play({ action: "world.wait", args: 2 });
  kernel.read("world", (v) => assert.deepEqual(v.lookup(BUSY), ["amiya"]));
  assert.equal(calls.busy, before + 5);
  kernel.verifyIndexes();
});

test("verifyIndexes catches an update that drifts from build", () => {
  const COUNTER = globalField<number>("drift.counter", 0);
  const drifting = defineIndex<number>({
    id: "drift.value",
    owner: "drift",
    sources: [COUNTER],
    build: (v) => v.getGlobal(COUNTER),
    update: (_v, prev) => prev + 2,
  });
  const h = harness({ playerId: "p", fields: [COUNTER], indexes: [drifting] });
  h.write((w) => w.setGlobal(COUNTER, 1));
  assert.throws(() => h.kernel.verifyIndexes(), /drift.value drifted/);
  assert.equal(
    h.kernel.read("drift", (r) => r.getGlobal(COUNTER)),
    1,
  );
});

test("index crash latches the kernel even if caught in the callback, and unbuilt index lookup throws", () => {
  const TRIGGER = globalField<number>("boom.trigger", 0);
  let explode = false;
  const unstable = defineIndex<number>({
    id: "boom.idx",
    owner: "boom",
    sources: [TRIGGER],
    build(v) {
      if (explode) throw new Error("index boom");
      return v.getGlobal(TRIGGER);
    },
  });
  const h = harness({ playerId: "p", fields: [TRIGGER], indexes: [unstable] });
  explode = true;
  assert.throws(
    () =>
      h.write((w) => {
        w.setGlobal(TRIGGER, 1);
        assert.throws(() => w.lookup(unstable), /index boom/);
        assert.throws(() => w.getGlobal(TRIGGER), /crashed/);
      }),
    /kernel is crashed/,
  );
  assert.equal(h.kernel.crashed, true);
  assert.throws(() => h.kernel.read("boom", () => 0), /crashed/);

  const later = defineIndex<number>({ id: "order.later", owner: "order", sources: [TRIGGER], build: () => 1 });
  const early = defineIndex<number>({
    id: "order.early",
    owner: "order",
    sources: [TRIGGER],
    build: (v) => v.lookup(later),
  });
  assert.throws(() => open({ fields: [TRIGGER], indexes: [early, later] }), /not initialized/);
});

test("index definitions are validated at definition and startup", () => {
  assert.throws(() => defineIndex({ id: "g.none", owner: "g", sources: [], build: () => 1 }), TypeError);
  assert.throws(() => defineIndex({ id: "g.owner", owner: "G", sources: [DAY], build: () => 1 }), TypeError);
  assert.throws(() => defineIndex({ id: "nodot", owner: "g", sources: [DAY], build: () => 1 }), TypeError);
  const a = defineIndex<number>({ id: "g.a", owner: "g", sources: [DAY], build: () => 1 });
  const b = defineIndex<number>({ id: "g.b", owner: "g", sources: [a], build: (v) => v.lookup(a) + 1 });
  assert.ok(Object.isFrozen(a) && Object.isFrozen(a.sources));
  assert.throws(() => open({ indexes: [a] }), /unregistered/);
  assert.throws(() => open({ fields: [DAY], indexes: [b] }), /unregistered/);
  const kernel = open({ fields: [DAY], indexes: [b, a] });
  kernel.read("g", (v) => assert.equal(v.lookup(b), 2));
});

test("self and cyclic index dependencies are rejected", () => {
  const self = defineIndex<number>({ id: "c.self", owner: "c", sources: [DAY], build: () => 1 });
  const loopSources: unknown[] = [];
  const a = { ...defineIndex<number>({ id: "c.a", owner: "c", sources: [DAY], build: () => 1 }), sources: loopSources };
  const b = { ...defineIndex<number>({ id: "c.b", owner: "c", sources: [DAY], build: () => 1 }), sources: [a] };
  loopSources.push(b);
  const selfLoop = { ...self, sources: [] as unknown[] };
  selfLoop.sources.push(selfLoop);
  assert.throws(() => open({ fields: [DAY], indexes: [selfLoop as never] }), /depends on itself/);
  assert.throws(() => open({ fields: [DAY], indexes: [a as never, b as never] }), /cyclic.*c\.a, c\.b/);
});
