import assert from "node:assert/strict";
import { test } from "node:test";
import { type DirtyChange, defineIndex, globalField, WATCH_CLOCK } from "@erark/kernel";
import { Store } from "../src/store.ts";
import { activity, BUSY, COUNTS, calls, DAY, FAVOR, LOCATION, makeStore, ROOMS } from "./fixture.ts";

test("indexes build at startup in dependency order and stay in parity", () => {
  const store = makeStore();
  store.trigger((v) => {
    assert.deepEqual(v.lookup(ROOMS), { office: ["doctor"] });
    assert.deepEqual(v.lookup(COUNTS), { office: 1 });
    assert.deepEqual(v.lookup(BUSY), []);
  });
  store.verifyIndexes();
});

test("lookups see writes made earlier in the same scope", () => {
  const store = makeStore();
  store.write("world", (w) => {
    w.addActor("amiya");
    w.setEntity(LOCATION, "amiya", "hall");
    assert.deepEqual(w.lookup(ROOMS), { hall: ["amiya"], office: ["doctor"] });
    assert.deepEqual(w.lookup(COUNTS), { hall: 1, office: 1 });
  });
  store.verifyIndexes();
});

test("only indexes whose sources changed recompute, and unchanged values stop propagation", () => {
  const store = makeStore();
  store.takeChanges();
  const before = { ...calls };
  store.write("favor", (w) => w.setEntity(FAVOR, "doctor", 5));
  store.write("world", (w) => w.setGlobal(DAY, 3));
  store.refreshIndexes();
  assert.deepEqual(calls, before);

  store.write("world", (w) => w.setEntity(LOCATION, "nobody", "office"));
  store.refreshIndexes();
  assert.equal(calls.rooms, before.rooms + 1);
  assert.equal(calls.counts, before.counts);

  store.write("world", (w) => w.setEntity(LOCATION, "doctor", "hall"));
  const changes = store.takeChanges();
  assert.equal(calls.counts, before.counts + 1);
  assert.ok([...changes].some((c) => c.target === COUNTS));
  assert.ok(![...changes].some((c) => c.target === BUSY));
  store.verifyIndexes();
});

test("update receives only the changes that match its sources", () => {
  const seen: DirtyChange[][] = [];
  const probe = defineIndex<number>({
    id: "probe.count",
    owner: "probe",
    sources: [WATCH_CLOCK, DAY],
    build: (v) => v.clock,
    update(v, _prev, changed) {
      seen.push([...changed]);
      return v.clock;
    },
  });
  const other = new Store({ playerId: "p", fields: [DAY, FAVOR], indexes: [probe] });
  other.write("probe", (w) => w.setEntity(FAVOR, "p", 1));
  other.setClock(4);
  other.write("probe", (w) => w.setGlobal(DAY, 2));
  other.refreshIndexes();
  assert.deepEqual(
    seen.map((batch) => batch.map((c) => c.target)),
    [[WATCH_CLOCK, DAY]],
  );
  other.trigger((v) => assert.equal(v.lookup(probe), 4));
});

test("incremental update stays equal to a full rebuild", () => {
  const store = makeStore();
  store.write("world", (w) => {
    w.addActor("amiya");
    w.addActor("kaltsit");
  });
  const before = calls.busy;
  store.setActivity("amiya", activity(0, 5));
  store.setActivity("kaltsit", activity(0, 2));
  store.trigger((v) => assert.deepEqual(v.lookup(BUSY), ["amiya", "kaltsit"]));
  store.setActivity("kaltsit", undefined);
  store.trigger((v) => assert.deepEqual(v.lookup(BUSY), ["amiya"]));
  assert.equal(calls.busy, before + 2);
  store.verifyIndexes();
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
  const store = new Store({ playerId: "p", fields: [COUNTER], indexes: [drifting] });
  store.write("drift", (w) => w.setGlobal(COUNTER, 1));
  assert.throws(() => store.verifyIndexes(), /drift.value drifted/);
  assert.equal(
    store.read("drift", (r) => r.getGlobal(COUNTER)),
    1,
  );
});

test("index crash latches the store even if caught in caller, and unbuilt index lookup throws", () => {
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
  const store = new Store({ playerId: "p", fields: [TRIGGER], indexes: [unstable] });
  explode = true;
  store.write("boom", (w) => {
    w.setGlobal(TRIGGER, 1);
    assert.throws(() => w.lookup(unstable), /index boom/);
    assert.throws(() => w.getGlobal(TRIGGER), /crashed/);
  });
  assert.throws(() => store.read("boom", () => 0), /busy or crashed/);

  const later = defineIndex<number>({ id: "order.later", owner: "order", sources: [TRIGGER], build: () => 1 });
  const early = defineIndex<number>({
    id: "order.early",
    owner: "order",
    sources: [TRIGGER],
    build: (v) => v.lookup(later),
  });
  assert.throws(() => new Store({ playerId: "p", fields: [TRIGGER], indexes: [early, later] }), /not initialized/);
});

test("index definitions are validated at definition and startup", () => {
  assert.throws(() => defineIndex({ id: "g.none", owner: "g", sources: [], build: () => 1 }), TypeError);
  assert.throws(() => defineIndex({ id: "g.owner", owner: "G", sources: [DAY], build: () => 1 }), TypeError);
  assert.throws(() => defineIndex({ id: "nodot", owner: "g", sources: [DAY], build: () => 1 }), TypeError);
  const a = defineIndex<number>({ id: "g.a", owner: "g", sources: [DAY], build: () => 1 });
  const b = defineIndex<number>({ id: "g.b", owner: "g", sources: [a], build: (v) => v.lookup(a) + 1 });
  assert.ok(Object.isFrozen(a) && Object.isFrozen(a.sources));
  assert.throws(() => new Store({ playerId: "p", indexes: [a] }), /unregistered/);
  assert.throws(() => new Store({ playerId: "p", fields: [DAY], indexes: [b] }), /unregistered/);
  const store = new Store({ playerId: "p", fields: [DAY], indexes: [b, a] });
  store.trigger((v) => assert.equal(v.lookup(b), 2));
});

test("self and cyclic index dependencies are rejected", () => {
  const self = defineIndex<number>({ id: "c.self", owner: "c", sources: [DAY], build: () => 1 });
  const loopSources: unknown[] = [];
  const a = { ...defineIndex<number>({ id: "c.a", owner: "c", sources: [DAY], build: () => 1 }), sources: loopSources };
  const b = { ...defineIndex<number>({ id: "c.b", owner: "c", sources: [DAY], build: () => 1 }), sources: [a] };
  loopSources.push(b);
  const selfLoop = { ...self, sources: [] as unknown[] };
  selfLoop.sources.push(selfLoop);
  assert.throws(() => new Store({ playerId: "p", fields: [DAY], indexes: [selfLoop as never] }), /depends on itself/);
  assert.throws(
    () => new Store({ playerId: "p", fields: [DAY], indexes: [a as never, b as never] }),
    /cyclic.*c\.a, c\.b/,
  );
});
