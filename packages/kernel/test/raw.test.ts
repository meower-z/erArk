import assert from "node:assert/strict";
import { test } from "node:test";
import type { Json, RawGameState } from "@erark/kernel";
import { activity, BAG, BUSY, DAY, FAVOR, LOCATION, makeStore, NOTES, ROOMS } from "./fixture.ts";

function populated() {
  const store = makeStore(2n ** 64n - 1n);
  store.write("world", (w) => {
    w.addActor("amiya");
    w.setEntity(LOCATION, "amiya", "hall");
    w.setEntity(FAVOR, "amiya", 2);
    w.setGlobal(DAY, 4);
    w.putGlobalMap(NOTES, "b", { text: "two" });
    w.putGlobalMap(NOTES, "a", { text: "one" });
    w.putEntityMap(BAG, "amiya", "apple", 3);
  });
  store.setClock(10);
  store.setSub(2);
  store.setActivity("amiya", activity(8, 15, { to: "office" }));
  return store;
}

test("exportState is canonical frozen JSON with an exact u64 seed", () => {
  const raw = populated().exportState();
  assert.ok(Object.isFrozen(raw));
  assert.deepEqual(JSON.parse(JSON.stringify(raw)), raw);
  assert.deepEqual(raw, {
    seed: "18446744073709551615",
    clock: 10,
    sub: 2,
    playerId: "doctor",
    actors: ["amiya", "doctor"],
    actions: { amiya: activity(8, 15, { to: "office" }) },
    globals: { "world.day": 4 },
    entities: { "favor.value": { amiya: 2 }, "world.location": { amiya: "hall" } },
    globalMaps: { "world.notes": { a: { text: "one" }, b: { text: "two" } } },
    entityMaps: { "items.bag": { amiya: { apple: 3 } } },
  });
  assert.deepEqual(Object.keys(raw.globalMaps["world.notes"] ?? {}), ["a", "b"]);
});

test("restoreState round-trips state, rng streams and rebuilt indexes", () => {
  const source = populated();
  const raw = source.exportState();
  const draw = source.read("talk", (r) => r.rng("mood", "amiya").nextU64());
  const target = makeStore();
  target.restoreState(JSON.parse(JSON.stringify(raw)) as Json);
  assert.deepEqual(target.exportState(), raw);
  assert.equal(target.seed, 2n ** 64n - 1n);
  assert.equal(
    target.read("talk", (r) => r.rng("mood", "amiya").nextU64()),
    draw,
  );
  target.trigger((v) => {
    assert.deepEqual(v.lookup(ROOMS), { hall: ["amiya"], office: ["doctor"] });
    assert.deepEqual(v.lookup(BUSY), ["amiya"]);
    assert.deepEqual(v.actionOf("amiya"), activity(8, 15, { to: "office" }));
  });
  target.verifyIndexes();
  assert.equal(target.takeChanges().size, 0);
  assert.deepEqual(target.takeInterrupted(), []);
});

test("restoreState drops empty containers", () => {
  const store = makeStore();
  const raw = { ...store.exportState(), entities: { "favor.value": {} }, entityMaps: { "items.bag": { amiya: {} } } };
  store.restoreState(raw);
  assert.deepEqual(store.exportState().entities, {});
  assert.deepEqual(store.exportState().entityMaps, {});
});

test("restoreState rejects malformed state", () => {
  const good = populated().exportState();
  const bad: [string, (raw: RawGameState) => Json][] = [
    ["extra key", (raw) => ({ ...raw, extra: 1 })],
    ["missing key", ({ sub: _sub, ...rest }) => rest],
    ["seed", (raw) => ({ ...raw, seed: "18446744073709551616" })],
    ["seed", (raw) => ({ ...raw, seed: "01" })],
    ["clock", (raw) => ({ ...raw, clock: -1 })],
    ["sub", (raw) => ({ ...raw, sub: 1.5 })],
    ["playerId", (raw) => ({ ...raw, playerId: "amiya" })],
    ["actors", (raw) => ({ ...raw, actors: ["doctor", "amiya"] })],
    ["actors", (raw) => ({ ...raw, actors: ["amiya", "amiya", "doctor"] })],
    ["actors", (raw) => ({ ...raw, actors: ["amiya"], actions: {} })],
    ["actions.ghost", (raw) => ({ ...raw, actions: { ghost: activity(8, 15) } })],
    ["actions.amiya", (raw) => ({ ...raw, actions: { amiya: activity(1, 2) } })],
    ["activity", (raw) => ({ ...raw, actions: { amiya: { action: "x" } } })],
    ["globals", (raw) => ({ ...raw, globals: { "world.unknown": 1 } })],
    ["globals", (raw) => ({ ...raw, globals: { "favor.value": 1 } })],
    ["entities", (raw) => ({ ...raw, entities: { "world.location": [] } })],
    ["key", (raw) => ({ ...raw, entities: { "world.location": { "": "x" } } })],
    ["globalMaps", (raw) => ({ ...raw, globalMaps: { "items.bag": {} } })],
    ["entityMaps", (raw) => ({ ...raw, entityMaps: { "items.bag": { amiya: 3 } } })],
  ];
  for (const [label, mutate] of bad) {
    assert.throws(() => makeStore().restoreState(mutate(good)), TypeError, label);
  }
  assert.throws(() => makeStore().restoreState(Number.NaN), TypeError);
  assert.throws(() => makeStore().restoreState([] as Json), TypeError);
});

test("activity and clock invariants prevent un-restorable exports", () => {
  const store = makeStore();
  store.write("world", (w) => w.addActor("amiya"));
  assert.throws(() => store.setActivity("amiya", activity(2, 5)), RangeError);
  store.setActivity("amiya", activity(0, 5));
  assert.throws(() => store.setClock(6), RangeError);
  store.setClock(5);
  assert.throws(() => store.exportState(), /unsettled due action/);
  store.setActivity("amiya", undefined);
  const raw = store.exportState();
  const target = makeStore();
  target.restoreState(raw);
  assert.deepEqual(target.exportState(), raw);
});
