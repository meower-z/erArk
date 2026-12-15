import assert from "node:assert/strict";
import { test } from "node:test";
import {
  type ActionDef,
  createKernel,
  defineIndex,
  globalField,
  type IndexDef,
  type Kernel,
  type WriteHandle,
} from "@erark/kernel";

const FUSE = globalField<number>("boom.fuse", 0);
const GO = globalField<boolean>("boom.go", false);
const BOOM = defineIndex<number>({
  id: "boom.index",
  owner: "boom",
  sources: [FUSE],
  build(v) {
    const fuse = v.getGlobal(FUSE);
    if (fuse > 0) throw new Error("index boom");
    return fuse;
  },
});

const SLOTS = ["setup", "command", "action.start", "action.end", "onTimeElapse", "event.handle"] as const;
type Slot = (typeof SLOTS)[number];

function crashIn(slot: Slot): { kernel: Kernel; run: () => unknown; late: string[] } {
  let swallowed = false;
  let handled = false;
  const late: string[] = [];
  const on = (name: Slot, w: WriteHandle) => {
    if (swallowed) late.push(name);
    if (slot !== name) return;
    w.setGlobal(FUSE, 1);
    assert.throws(() => w.lookup(BOOM), /index boom/);
    swallowed = true;
  };
  const kernel = createKernel({
    playerId: "doctor",
    fields: [FUSE, GO],
    indexes: [BOOM],
    actions: [
      {
        id: "boom.act",
        owner: "boom",
        duration: () => 1,
        start: (w) => on("action.start", w),
        end: (w) => on("action.end", w),
      },
    ],
    commands: [
      { id: "boom.run", owner: "boom", run: (w) => on("command", w) },
      { id: "boom.go", owner: "boom", run: (w) => w.setGlobal(GO, true) },
    ],
    onTimeElapse: [{ owner: "boom", run: (w) => on("onTimeElapse", w) }],
    events: [
      {
        id: "boom.event",
        owner: "boom",
        priority: 0,
        scope: "global",
        watch: [GO],
        trigger: (v) => slot === "event.handle" && !handled && v.getGlobal(GO),
        handle(w) {
          handled = true;
          on("event.handle", w);
        },
      },
    ],
  });
  const init = [{ owner: "boom", run: (w: WriteHandle) => on("setup", w) }];
  if (slot === "setup") return { kernel, run: () => kernel.setup(init), late };
  kernel.setup(init);
  if (slot === "command") return { kernel, run: () => kernel.runCommand("boom.run"), late };
  if (slot === "event.handle") return { kernel, run: () => kernel.runCommand("boom.go"), late };
  return { kernel, run: () => kernel.play({ action: "boom.act" }), late };
}

test("a write callback that swallows an index crash cannot return normally", () => {
  for (const slot of SLOTS) {
    const { kernel, run, late } = crashIn(slot);
    assert.throws(run, /kernel is crashed/, slot);
    assert.equal(kernel.crashed, true, slot);
    assert.deepEqual(late, [], slot);
    assert.throws(() => kernel.exportState(), /crashed/, slot);
  }
});

test("malformed index literals are rejected before any index builds", () => {
  const DAY = globalField<number>("g.day", 1);
  let builds = 0;
  const spy = defineIndex<number>({ id: "g.spy", owner: "g", sources: [DAY], build: () => ++builds });
  const literal: IndexDef<number> = { kind: "index", id: "g.lit", owner: "g", sources: [DAY], build: () => 1 };
  const { build: _build, ...noBuild } = literal;
  const bad: [string, unknown, RegExp][] = [
    ["bad id", { ...literal, id: "nodot" }, /index id must look like/],
    ["bad owner", { ...literal, owner: "G" }, /bad plugin id/],
    ["empty sources", { ...literal, sources: [] }, /index g\.lit needs at least one source/],
    ["non-array sources", { ...literal, sources: DAY }, /index g\.lit needs at least one source/],
    ["missing build", noBuild, /index g\.lit needs a build function/],
    ["non-function update", { ...literal, update: 1 }, /index g\.lit update must be a function/],
  ];
  for (const [label, index, message] of bad) {
    assert.throws(
      () => createKernel({ playerId: "p", fields: [DAY], indexes: [spy, index as never], actions: [] }),
      { name: "TypeError", message },
      label,
    );
  }
  for (const [label, index, message] of bad.slice(2)) {
    assert.throws(() => defineIndex(index as never), { name: "TypeError", message }, `defineIndex ${label}`);
  }
  const wait: ActionDef = { id: "g.wait", owner: "g", duration: () => 1, end() {} };
  assert.throws(
    () => createKernel({ playerId: "p", fields: [DAY], indexes: [spy], actions: [wait, wait] }),
    /duplicate action/,
  );
  assert.equal(builds, 0);
  const kernel = createKernel({ playerId: "p", fields: [DAY], indexes: [spy, literal], actions: [] });
  assert.equal(builds, 1);
  assert.equal(
    kernel.read("g", (r) => r.lookup(literal)),
    1,
  );
});

test("restoreState accepts an activity exactly when 0 <= start <= clock < end", () => {
  const values = [-1, 0, 1, Number.MAX_SAFE_INTEGER];
  const fresh = () =>
    createKernel({ playerId: "doctor", actions: [{ id: "g.wait", owner: "g", duration: () => 1, end() {} }] });
  const base = fresh();
  base.setup([{ owner: "g", run: (w) => w.addActor("amiya") }]);
  const raw = base.exportState();
  for (const clock of values) {
    for (const start of values) {
      for (const end of values) {
        const activity = { action: "g.wait", args: null, start, end };
        const input = { ...raw, clock, actions: { amiya: activity } };
        const label = `clock=${clock} start=${start} end=${end}`;
        const kernel = fresh();
        if (clock >= 0 && start >= 0 && start <= clock && clock < end) {
          kernel.restoreState(input);
          assert.deepEqual(kernel.exportState().actions, { amiya: activity }, label);
        } else {
          assert.throws(() => kernel.restoreState(input), label);
        }
        assert.equal(kernel.crashed, false, label);
      }
    }
  }
});
