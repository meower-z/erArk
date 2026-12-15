import assert from "node:assert/strict";
import { test } from "node:test";
import {
  type ActionDef,
  createKernel,
  defineIndex,
  EVENT_LIMIT,
  type EventDef,
  entityField,
  globalField,
  globalMap,
  type KernelSpec,
  type ReadView,
  type TriggerView,
  WATCH_ACTIONS,
  type WriteHandle,
} from "@erark/kernel";

const ROOM = entityField<string>("world.room", "office");
const TALKS = entityField<number>("talk.count", 0);
const ALARM = globalField<boolean>("world.alarm", false);
const TICKS = globalField<number>("clock.ticks", 0);
const DONE = globalMap<boolean>("world.done");
const BUSY = defineIndex<readonly string[]>({
  id: "world.busy",
  owner: "world",
  sources: [WATCH_ACTIONS],
  build: (v) => v.actors().filter((who) => v.actionOf(who) !== undefined),
});

function build(extra: Partial<KernelSpec> = {}) {
  const trace: string[] = [];
  const at = (r: ReadView, tag: string) => trace.push(`${tag}@${r.clock}.${r.sub}`);
  const wait: ActionDef = {
    id: "world.wait",
    owner: "world",
    duration: (_r, _who, args) => args as number,
    start: (w, who) => at(w, `start:${who}`),
    end: (w, who) => {
      assert.equal(w.actionOf(who), undefined);
      at(w, `end:${who}`);
    },
  };
  const shout: ActionDef = {
    id: "world.shout",
    owner: "world",
    duration: () => 2,
    end: (w) => w.setGlobal(ALARM, true),
  };
  const kernel = createKernel({
    playerId: "doctor",
    seed: 7n,
    fields: [ROOM, TALKS, ALARM, TICKS],
    maps: [DONE],
    indexes: [BUSY],
    actions: [wait, shout],
    commands: [{ id: "world.tick", owner: "world", run: (w) => w.setGlobal(TICKS, w.getGlobal(TICKS) + 1) }],
    onTimeElapse: [{ owner: "clock", run: (w, from, to) => at(w, `elapse:${from}-${to}`) }],
    decideNpc: (_r, who) => (who === "amiya" ? { action: "world.wait", args: 3 } : null),
    ...extra,
  });
  const hooks = [
    {
      owner: "world",
      run(w: WriteHandle) {
        at(w, "init");
        w.addActor("kal");
        w.addActor("amiya");
      },
    },
  ];
  return { kernel, trace, hooks };
}

test("setup runs init hooks at sub 0, boots events and lets NPCs pick", () => {
  const boot: EventDef = {
    id: "clock.boot",
    owner: "clock",
    priority: 0,
    scope: "global",
    watch: [TICKS],
    trigger: (v) => v.getGlobal(TICKS) === 0,
    handle: (w) => w.setGlobal(TICKS, 1),
  };
  const { kernel, trace, hooks } = build({ events: [boot] });
  const report = kernel.setup(hooks);
  assert.deepEqual(trace, ["init@0.0", "start:amiya@0.3"]);
  assert.deepEqual(report.started, [{ who: "amiya", activity: { action: "world.wait", args: 3, start: 0, end: 3 } }]);
  assert.equal(
    kernel.read("world", (r) => r.getGlobal(TICKS)),
    1,
  );
  assert.throws(() => kernel.setup(), /already set up/);
  assert.equal(kernel.crashed, false);
});

test("play runs every actor on one clock until the player is idle", () => {
  const { kernel, trace, hooks } = build();
  kernel.setup(hooks);
  trace.length = 0;
  const report = kernel.play({ action: "world.wait", args: 5 });
  assert.deepEqual(trace, [
    "start:doctor@0.4",
    "elapse:0-3@3.0",
    "end:amiya@3.1",
    "start:amiya@3.3",
    "elapse:3-5@5.0",
    "end:doctor@5.1",
  ]);
  assert.deepEqual(
    report.started.map((s) => `${s.who}:${s.activity.start}-${s.activity.end}`),
    ["doctor:0-5", "amiya:3-6"],
  );
  assert.deepEqual(
    report.settled.map((s) => `${s.who}:${s.activity.end}`),
    ["amiya:3", "doctor:5"],
  );
  const raw = kernel.exportState();
  assert.deepEqual([raw.clock, raw.sub, Object.keys(raw.actions)], [5, 2, ["amiya"]]);
  assert.deepEqual(
    kernel.read("world", (r) => r.lookup(BUSY)),
    ["amiya"],
  );
  kernel.verifyIndexes();
});

test("clampTimeElapse stops the clock early and a bad clamp latches the kernel", () => {
  const { kernel, trace } = build({ clampTimeElapse: [(_v, from, to) => Math.min(to, from - (from % 2) + 2)] });
  kernel.setup();
  kernel.play({ action: "world.wait", args: 5 });
  assert.deepEqual(
    trace.filter((t) => t.startsWith("elapse")),
    ["elapse:0-2@2.0", "elapse:2-4@4.0", "elapse:4-5@5.0"],
  );
  const bad = build({ clampTimeElapse: [(_v, from) => from] }).kernel;
  bad.setup();
  assert.throws(() => bad.play({ action: "world.wait", args: 5 }), /clampTimeElapse/);
  assert.equal(bad.crashed, true);
  assert.throws(() => bad.exportState(), /crashed/);
});

test("an event can interrupt the player mid-action", () => {
  const halt: EventDef = {
    id: "world.halt",
    owner: "world",
    priority: 0,
    scope: "global",
    watch: [ALARM],
    trigger: (v) => v.getGlobal(ALARM),
    handle(w) {
      w.interrupt(w.playerId);
      w.setGlobal(ALARM, false);
    },
  };
  const { kernel, trace, hooks } = build({
    events: [halt],
    decideNpc: (r, who) => (who === "amiya" && r.clock === 0 ? { action: "world.shout" } : null),
  });
  kernel.setup(hooks);
  const report = kernel.play({ action: "world.wait", args: 10 });
  assert.deepEqual(report.interrupted, [
    { who: "doctor", activity: { action: "world.wait", args: 10, start: 0, end: 10 } },
  ]);
  assert.deepEqual(
    report.settled.map((s) => s.who),
    ["amiya"],
  );
  assert.ok(!trace.some((t) => t.startsWith("end:doctor")));
  assert.equal(kernel.exportState().clock, 2);
  assert.equal(kernel.play({ action: "world.wait", args: 1 }).settled.length, 1);
});

test("NPCs stop picking once an event leaves the player idle", () => {
  const halt: EventDef = {
    id: "world.halt",
    owner: "world",
    priority: 0,
    scope: "global",
    watch: [ALARM],
    trigger: (v) => v.getGlobal(ALARM),
    handle(w) {
      w.interrupt(w.playerId);
      w.setGlobal(ALARM, false);
    },
  };
  const yell: ActionDef = {
    id: "world.yell",
    owner: "world",
    duration: () => 1,
    start: (w) => w.setGlobal(ALARM, true),
    end() {},
  };
  const { kernel, hooks } = build({
    events: [halt],
    actions: [yell, { id: "world.wait", owner: "world", duration: () => 10, end() {} }],
    decideNpc: (r) => (r.getGlobal(TICKS) === 1 ? { action: "world.yell" } : null),
  });
  kernel.setup(hooks);
  kernel.runCommand("world.tick");
  const report = kernel.play({ action: "world.wait" });
  assert.deepEqual(
    report.started.map((s) => s.who),
    ["doctor", "amiya"],
  );
  assert.deepEqual(
    report.interrupted.map((s) => s.who),
    ["doctor"],
  );
  assert.equal(
    kernel.read("world", (r) => r.actionOf("kal")),
    undefined,
  );
});

test("events fire by priority then id, wake only on watched changes, and visit actors in order", () => {
  const order: string[] = [];
  let checks = 0;
  const flag = (id: string, priority: number): EventDef => ({
    id,
    owner: "world",
    priority,
    scope: "global",
    watch: [ALARM, DONE],
    trigger: (v) => v.getGlobal(ALARM) && v.getGlobalMap(DONE, id) === undefined,
    handle(w) {
      order.push(id);
      w.putGlobalMap(DONE, id, true);
    },
  });
  const cheer: EventDef = {
    id: "talk.cheer",
    owner: "talk",
    priority: 0,
    scope: "per-actor",
    watch: [ROOM, TALKS],
    trigger(v, actor) {
      checks++;
      return v.getEntity(ROOM, actor) === "hall" && v.getEntity(TALKS, actor) === 0;
    },
    handle(w, actor) {
      order.push(`cheer:${actor}`);
      w.setEntity(TALKS, actor, 1);
    },
  };
  const { kernel, hooks } = build({
    events: [flag("x.a", 1), flag("x.c", 5), flag("x.b", 5), cheer],
    commands: [
      { id: "world.alarm", owner: "world", run: (w) => w.setGlobal(ALARM, true) },
      { id: "world.tick", owner: "world", run: (w) => w.setGlobal(TICKS, 1) },
      {
        id: "world.hall",
        owner: "world",
        run(w) {
          for (const who of ["kal", "amiya", "doctor"]) w.setEntity(ROOM, who, who === "doctor" ? "office" : "hall");
        },
      },
    ],
  });
  kernel.setup(hooks);
  kernel.runCommand("world.alarm");
  assert.deepEqual(order, ["x.b", "x.c", "x.a"]);
  const before = checks;
  kernel.runCommand("world.tick");
  assert.equal(checks, before);
  kernel.runCommand("world.hall");
  assert.deepEqual(order.slice(3), ["cheer:amiya", "cheer:kal"]);
});

test("a runaway event fixpoint latches the kernel", () => {
  const loop: EventDef = {
    id: "clock.loop",
    owner: "clock",
    priority: 0,
    scope: "global",
    watch: [TICKS],
    trigger: () => true,
    handle: (w) => w.setGlobal(TICKS, w.getGlobal(TICKS) + 1),
  };
  const { kernel } = build({ events: [loop] });
  assert.throws(() => kernel.setup(), new RegExp(`after ${EVENT_LIMIT} firings`));
  assert.equal(kernel.crashed, true);
});

test("runCommand is idle-only and zero-time, and only validation errors leave the kernel usable", () => {
  let leaked: WriteHandle | undefined;
  const { kernel, hooks } = build({
    commands: [
      { id: "world.tick", owner: "world", run: (w) => w.setGlobal(TICKS, w.getGlobal(TICKS) + 1) },
      {
        id: "world.leak",
        owner: "world",
        run(w) {
          leaked = w;
        },
      },
      {
        id: "world.nest",
        owner: "world",
        run() {
          kernel.play({ action: "world.wait", args: 1 });
        },
      },
    ],
  });
  assert.throws(() => kernel.runCommand("world.tick"), /setup/);
  kernel.setup(hooks);
  assert.throws(() => kernel.runCommand("world.nope"), /unknown command/);
  assert.throws(() => kernel.play({ action: "world.nope" }), /unknown action/);
  assert.equal(kernel.crashed, false);
  const before = kernel.exportState();
  const report = kernel.runCommand("world.tick");
  const after = kernel.exportState();
  assert.deepEqual(report, { started: [], settled: [], interrupted: [] });
  assert.deepEqual([after.clock, after.sub, after.globals["clock.ticks"]], [before.clock, before.sub + 1, 1]);
  kernel.runCommand("world.leak");
  assert.throws(() => leaked?.setGlobal(TICKS, 9), /scope ended/);
  assert.throws(() => kernel.runCommand("world.nest"), /busy/);
  assert.equal(kernel.crashed, true);
  assert.throws(() => kernel.read("world", (r) => r.clock), /crashed/);
});

test("non-integer or zero durations fail fast", () => {
  for (const args of [0, 1.5]) {
    const { kernel } = build();
    kernel.setup();
    assert.throws(() => kernel.play({ action: "world.wait", args }), /duration/);
    assert.equal(kernel.crashed, true);
  }
});

test("time elapse draws at (T, 0) and the next step at (T, 1) use distinct deterministic streams", () => {
  const run = (seed: bigint) => {
    const rolls: string[] = [];
    const roll = (w: WriteHandle, tag: string) => rolls.push(`${tag}@${w.clock}.${w.sub}:${w.rng("roll").nextU64()}`);
    const { kernel } = build({
      seed,
      actions: [{ id: "world.dice", owner: "world", duration: () => 3, end: (w) => roll(w, "end") }],
      onTimeElapse: [{ owner: "world", run: (w) => roll(w, "elapse") }],
      decideNpc: () => null,
    });
    kernel.setup();
    kernel.play({ action: "world.dice" });
    return { rolls, raw: kernel.exportState() };
  };
  const a = run(7n);
  assert.deepEqual(
    a.rolls.map((r) => r.split(":")[0]),
    ["elapse@3.0", "end@3.1"],
  );
  assert.notEqual(a.rolls[0]?.split(":")[1], a.rolls[1]?.split(":")[1]);
  assert.equal(a.raw.sub, 2);
  assert.deepEqual(run(7n), a);
  assert.notDeepEqual(run(8n).rolls, a.rolls);
});

test("every init hook, time hook and event trigger gets a view that closes when it returns", () => {
  const leaked: WriteHandle[] = [];
  let seen: ReadView | undefined;
  const hooks = (owner: string) => [
    { owner, run: (w: WriteHandle) => void leaked.push(w) },
    { owner, run: () => assert.throws(() => leaked.at(-1)?.setGlobal(TICKS, 9), /scope ended/) },
  ];
  const watcher = (id: string): EventDef => ({
    id,
    owner: "world",
    priority: 0,
    scope: "per-actor",
    watch: [ALARM],
    trigger(v) {
      if (seen !== undefined) assert.throws(() => seen?.clock, /scope ended/);
      seen = v as ReadView;
      return false;
    },
    handle() {},
  });
  const { kernel } = build({
    onTimeElapse: hooks("clock"),
    events: [watcher("world.a"), watcher("world.b")],
    decideNpc: () => null,
  });
  kernel.setup([...hooks("world"), { owner: "world", run: (w) => w.addActor("kal") }]);
  kernel.play({ action: "world.shout" });
  assert.equal(leaked.length, 2);
  assert.equal(
    kernel.read("world", (r) => r.getGlobal(TICKS)),
    0,
  );
});

test("read-only callbacks, index builds and action ends get views that close when they return", () => {
  const leaked: TriggerView[] = [];
  const PEEK = defineIndex<number>({
    id: "world.peek",
    owner: "world",
    sources: [TICKS],
    build: (v) => leaked.push(v),
  });
  const { kernel, hooks } = build({
    indexes: [BUSY, PEEK],
    actions: [
      {
        id: "world.look",
        owner: "world",
        duration: (r) => leaked.push(r),
        end: (w) => void leaked.push(w, w.forPlugin("talk")),
      },
    ],
    clampTimeElapse: [
      (v, _from, to) => {
        leaked.push(v);
        return to;
      },
    ],
    decideNpc: (r) => {
      leaked.push(r);
      return null;
    },
  });
  kernel.setup(hooks);
  kernel.read("world", (r) => void leaked.push(r));
  kernel.play({ action: "world.look" });
  assert.ok(leaked.length >= 7);
  for (const view of leaked) assert.throws(() => view.clock, /scope ended/);
});

test("an action draws its duration and its start effect from distinct streams", () => {
  const draws: bigint[] = [];
  const { kernel } = build({
    actions: [
      {
        id: "world.dice",
        owner: "world",
        duration: (r) => draws.push(r.rng("roll").nextU64()),
        start: (w) => void draws.push(w.rng("roll").nextU64()),
        end() {},
      },
    ],
    decideNpc: () => null,
  });
  kernel.setup();
  kernel.play({ action: "world.dice" });
  assert.equal(draws.length, 2);
  assert.notEqual(draws[0], draws[1]);
});

test("raw state round-trips mid-game and restore rejects states the kernel cannot run", () => {
  const first = build();
  first.kernel.setup(first.hooks);
  first.kernel.play({ action: "world.wait", args: 5 });
  const raw = first.kernel.exportState();
  const second = build().kernel;
  assert.throws(() => second.restoreState({ ...raw, actions: { doctor: raw.actions.amiya ?? null } }), /idle player/);
  assert.throws(
    () => second.restoreState({ ...raw, actions: { amiya: { action: "world.gone", args: null, start: 3, end: 6 } } }),
    /unknown action/,
  );
  assert.equal(second.crashed, false);
  second.restoreState(raw);
  assert.throws(() => second.setup(), /already set up/);
  const call = { action: "world.wait", args: 4 } as const;
  assert.deepEqual(second.play(call), first.kernel.play(call));
  assert.deepEqual(second.exportState(), first.kernel.exportState());
  second.verifyIndexes();
});

test("kernel specs are validated at creation", () => {
  const wait = { id: "world.wait", owner: "world", duration: () => 1, end() {} };
  const event = (watch: EventDef["watch"]): EventDef => ({
    id: "world.e",
    owner: "world",
    priority: 0,
    scope: "global",
    watch,
    trigger: () => false,
    handle() {},
  });
  assert.throws(() => build({ actions: [wait, wait] }), /duplicate action/);
  assert.throws(() => build({ actions: [{ ...wait, owner: "Bad" }] }), /plugin id/);
  assert.throws(() => build({ events: [event([])] }), /at least one/);
  assert.throws(() => build({ events: [event([globalField("other.x", 0)])] }), /unregistered/);
  assert.throws(() => build({ events: [event([ALARM]), event([ALARM])] }), /duplicate event/);
});
