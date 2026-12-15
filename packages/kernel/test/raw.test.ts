import assert from "node:assert/strict";
import { test } from "node:test";
import type { Json, RawGameState } from "@erark/kernel";
import { activity, BAG, BUSY, DAY, FAVOR, LOCATION, makeKernel, NOTES, ROOMS } from "./fixture.ts";

function populated() {
  const h = makeKernel(2n ** 64n - 1n, {
    decideNpc: (r, who) => (who === "amiya" && r.clock === 8 ? { action: "world.move", args: { to: "office" } } : null),
  });
  h.write((w) => {
    w.addActor("amiya");
    w.setEntity(LOCATION, "amiya", "hall");
    w.setEntity(FAVOR, "amiya", 2);
    w.setGlobal(DAY, 4);
    w.putGlobalMap(NOTES, "b", { text: "two" });
    w.putGlobalMap(NOTES, "a", { text: "one" });
    w.putEntityMap(BAG, "amiya", "apple", 3);
  });
  h.kernel.play({ action: "world.wait", args: 8 });
  h.kernel.play({ action: "world.wait", args: 2 });
  return h.kernel;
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
  const target = makeKernel();
  target.kernel.restoreState(JSON.parse(JSON.stringify(raw)) as Json);
  assert.deepEqual(target.kernel.exportState(), raw);
  assert.equal(
    target.kernel.read("talk", (r) => r.rng("mood", "amiya").nextU64()),
    draw,
  );
  target.kernel.read("world", (v) => {
    assert.deepEqual(v.lookup(ROOMS), { hall: ["amiya"], office: ["doctor"] });
    assert.deepEqual(v.lookup(BUSY), ["amiya"]);
    assert.deepEqual(v.actionOf("amiya"), activity(8, 15, { to: "office" }));
  });
  target.kernel.verifyIndexes();
  assert.deepEqual(target.takeChanges(), []);
  assert.deepEqual(
    target.write(() => {}),
    { started: [], settled: [], interrupted: [] },
  );
  assert.deepEqual(target.takeChanges(), []);
});

test("restoreState drops empty containers", () => {
  const { kernel } = makeKernel();
  const raw = { ...kernel.exportState(), entities: { "favor.value": {} }, entityMaps: { "items.bag": { amiya: {} } } };
  kernel.restoreState(raw);
  assert.deepEqual(kernel.exportState().entities, {});
  assert.deepEqual(kernel.exportState().entityMaps, {});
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
    ["activity extra", (raw) => ({ ...raw, actions: { amiya: { ...activity(8, 15), extra: 1 } } })],
    ["globals", (raw) => ({ ...raw, globals: { "world.unknown": 1 } })],
    ["globals", (raw) => ({ ...raw, globals: { "favor.value": 1 } })],
    ["entities", (raw) => ({ ...raw, entities: { "world.location": [] } })],
    ["key", (raw) => ({ ...raw, entities: { "world.location": { "": "x" } } })],
    ["globalMaps", (raw) => ({ ...raw, globalMaps: { "items.bag": {} } })],
    ["entityMaps", (raw) => ({ ...raw, entityMaps: { "items.bag": { amiya: 3 } } })],
  ];
  for (const [label, mutate] of bad) {
    assert.throws(() => makeKernel().kernel.restoreState(mutate(good)), TypeError, label);
  }
  assert.throws(() => makeKernel().kernel.restoreState(Number.NaN), TypeError);
  assert.throws(() => makeKernel().kernel.restoreState([] as Json), TypeError);
});
