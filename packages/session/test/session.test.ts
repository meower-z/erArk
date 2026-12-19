import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { defineIndex, entityField, globalField, globalMap, type Json as KernelJson, WATCH_CLOCK } from "@erark/kernel";
import { defineView, type Json as ProtocolJson, type SaveSlot } from "@erark/protocol";
import {
  ACTIONS,
  CLAMP_TIME_ELAPSE,
  COMMANDS,
  contributeView,
  createSession,
  DECIDE_NPC,
  EVENTS,
  FIELDS,
  INDEXES,
  INSTRUCTIONS,
  MAPS,
  NARRATE,
  NEW_GAME,
  ON_LOAD,
  ON_TIME_ELAPSE,
  ON_TURN,
  type SlotStorage,
  STATS,
  VIEWS,
} from "../src/index.ts";

function makeFixturePlugin() {
  const score = entityField<number>("alpha.score", 0);
  const step = globalField<number>("alpha.step", 0);
  const notes = globalMap<string>("alpha.notes");
  const total = defineIndex<number>({
    id: "alpha.total",
    owner: "alpha",
    sources: [score],
    build: (v) => v.entityEntries(score).reduce((acc, [, val]) => acc + val, 0),
  });
  const stateView = defineView<{
    readonly step: number;
    readonly total: number;
    readonly clamped: boolean;
    readonly actorTick: string | null;
  }>("alpha.state");

  const plugin = definePlugin({
    id: "alpha",
    contributions: [
      contribute(FIELDS, score.id, score),
      contribute(FIELDS, step.id, step),
      contribute(MAPS, notes.id, notes),
      contribute(INDEXES, total.id, total),
      contribute(NEW_GAME, "alpha.init", (w) => {
        w.addActor("npc1");
        w.setEntity(score, "npc1", 1);
      }),
      contribute(ACTIONS, "alpha.bump", {
        duration: () => 5,
        end: (w, _who, act) => {
          const delta = typeof act.args === "number" ? act.args : 1;
          w.setEntity(score, "npc1", w.getEntity(score, "npc1") + delta);
          w.setGlobal(step, w.getGlobal(step) + 1);
        },
      }),
      contribute(ACTIONS, "alpha.boom", {
        duration: () => 1,
        end: () => {
          throw new Error("boom");
        },
      }),
      contribute(COMMANDS, "alpha.ping", {
        run: (w) => {
          w.setGlobal(step, w.getGlobal(step) + 1);
        },
      }),
      contribute(ON_TIME_ELAPSE, "alpha.elapse", (w, from, to) => {
        w.putGlobalMap(notes, `${from}-${to}`, "ok");
      }),
      contribute(CLAMP_TIME_ELAPSE, "alpha.clamp", (_v, from, to) => Math.min(to, from + 3)),
      contribute(EVENTS, "alpha.tick", {
        priority: 10,
        scope: "global",
        watch: [WATCH_CLOCK],
        trigger: (v) => v.clock >= 3 && v.getGlobalMap(notes, "clamped") === undefined,
        handle: (w) => {
          w.putGlobalMap(notes, "clamped", "yes");
        },
      }),
      contribute(EVENTS, "alpha.actor_tick", {
        priority: 20,
        scope: "per-actor",
        watch: [score],
        trigger: (v, who) =>
          who === "npc1" && v.getEntity(score, who) >= 3 && v.getGlobalMap(notes, "actor_tick") === undefined,
        handle: (w, who) => {
          w.putGlobalMap(notes, "actor_tick", who);
        },
      }),
      contribute(DECIDE_NPC, "alpha.npc", () => null),
      contributeView(stateView, (r) => ({
        step: r.getGlobal(step),
        total: r.lookup(total),
        clamped: r.getGlobalMap(notes, "clamped") === "yes",
        actorTick: r.getGlobalMap(notes, "actor_tick") ?? null,
      })),
      contribute(INSTRUCTIONS, "alpha.choices", () => [
        { id: "bump", label: "Bump", action: "alpha.bump", args: 2 },
        { id: "ping", label: "Ping", kind: "command", command: "alpha.ping" },
        { id: "boom", label: "Boom", action: "alpha.boom" },
      ]),
      contribute(STATS, "alpha.stats", (r) => [
        {
          target: "npc1",
          targetName: "Unit 1",
          stat: "alpha.score",
          label: "Score",
          value: r.getEntity(score, "npc1"),
        },
      ]),
      contribute(NARRATE, "alpha.narrate", (r, ctx) => {
        const hit = ctx.report.settled.find((s) => s.who === r.playerId && s.activity.action === "alpha.bump");
        if (!hit) return null;
        return {
          kind: "story",
          facts: { now: ctx.afterNow, actor: r.playerId, action: "alpha.bump", target: "npc1" },
          notice: [{ kind: "text", text: "Bumped." }],
          story: [{ kind: "speech", speaker: "Unit 1", text: "Acknowledged." }],
        };
      }),
    ],
  });

  return { plugin, stateView };
}

test("session handles hello, action/command turns, StoryPacket + SummaryPacket diff, and replay", () => {
  const { plugin, stateView } = makeFixturePlugin();
  const session = createSession({ assembly: assemble([plugin]), playerId: "p1", seed: 7n });

  const hello0 = session.handle({ t: "hello" });
  assert.equal(hello0.status, 200);
  assert.deepEqual(hello0.frame.enabledPlugins, ["alpha"]);
  assert.equal(hello0.frame.snapshot.rev, 0);
  assert.equal(hello0.frame.snapshot.now, 0);
  assert.deepEqual(hello0.frame.snapshot.views[stateView.id], { step: 0, total: 1, clamped: false, actorTick: null });
  assert.deepEqual(
    hello0.frame.snapshot.choices.map((c) => c.id),
    ["bump", "ping", "boom"],
  );
  assert.deepEqual(hello0.frame.packets, []);
  assert.deepEqual(hello0.frame.packetTurns, []);
  assert.equal(hello0.frame.offset, 0);

  const act1 = session.handle({ t: "act", rev: 0, choice: "bump" });
  assert.equal(act1.status, 200);
  assert.equal(act1.frame.snapshot.rev, 1);
  assert.equal(act1.frame.snapshot.now, 5);
  assert.equal(act1.frame.offset, 0);
  assert.deepEqual(act1.frame.snapshot.views[stateView.id], { step: 1, total: 3, clamped: true, actorTick: "npc1" });
  assert.equal(act1.frame.packets.length, 2);
  assert.deepEqual(act1.frame.packetTurns, [1, 1]);
  assert.equal(act1.frame.packets[0]?.kind, "story");
  assert.deepEqual(act1.frame.packets[1], {
    kind: "summary",
    now: 5,
    deltas: [
      { target: "npc1", targetName: "Unit 1", stat: "alpha.score", label: "Score", before: 1, after: 3, delta: 2 },
    ],
  });

  const act2 = session.handle({ t: "act", rev: 1, choice: "ping" });
  assert.equal(act2.status, 200);
  assert.equal(act2.frame.snapshot.rev, 2);
  assert.equal(act2.frame.snapshot.now, 5);
  assert.equal(act2.frame.offset, 2);
  assert.deepEqual(act2.frame.packets, []);
  assert.deepEqual(act2.frame.packetTurns, []);
  assert.deepEqual(act2.frame.snapshot.views[stateView.id], { step: 2, total: 3, clamped: true, actorTick: "npc1" });

  const act3 = session.handle({ t: "act", rev: 2, choice: "bump" });
  assert.equal(act3.status, 200);
  assert.equal(act3.frame.snapshot.rev, 3);
  assert.equal(act3.frame.offset, 2);
  assert.deepEqual(act3.frame.packetTurns, [3, 3]);

  const replay = session.handle({ t: "hello" });
  assert.equal(replay.status, 200);
  assert.equal(replay.frame.offset, 0);
  assert.equal(replay.frame.packets.length, 4);
  assert.deepEqual(replay.frame.packetTurns, [1, 1, 3, 3]);
  session.verifyIndexes();
});

test("session returns 409 full resync on stale rev or unavailable choice without mutating state", () => {
  const { plugin } = makeFixturePlugin();
  const session = createSession({ assembly: assemble([plugin]) });
  session.handle({ t: "act", rev: 0, choice: "bump" });

  const stale = session.handle({ t: "act", rev: 0, choice: "bump" });
  assert.equal(stale.status, 409);
  assert.equal(stale.frame.snapshot.rev, 1);
  assert.equal(stale.frame.offset, 0);
  assert.equal(stale.frame.packets.length, 2);
  assert.deepEqual(stale.frame.packetTurns, [1, 1]);

  const badChoice = session.handle({ t: "act", rev: 1, choice: "nonexistent" });
  assert.equal(badChoice.status, 409);
  assert.equal(badChoice.frame.snapshot.rev, 1);
  assert.equal(badChoice.frame.offset, 0);
  assert.equal(badChoice.frame.packets.length, 2);
  assert.deepEqual(badChoice.frame.packetTurns, [1, 1]);
});

test("session latches crashed state permanently when kernel action throws", () => {
  const { plugin } = makeFixturePlugin();
  const session = createSession({ assembly: assemble([plugin]) });
  assert.throws(() => session.handle({ t: "act", rev: 0, choice: "boom" }), /boom/);
  assert.equal(session.crashed, true);
  assert.throws(() => session.handle({ t: "hello" }), /crashed/);
  assert.throws(() => session.handle({ t: "act", rev: 0, choice: "bump" }), /crashed/);
});

test("session rejects plugin-ID prefix violations at startup", () => {
  const badField = definePlugin({
    id: "alpha",
    contributions: [contribute(FIELDS, "beta.x", globalField("beta.x", 0))],
  });
  assert.throws(() => createSession({ assembly: assemble([badField]) }), /without "alpha\." prefix/);

  const foreignAction = definePlugin({
    id: "alpha",
    contributions: [contribute(ACTIONS, "beta.act", { duration: () => 1, end: () => {} })],
  });
  assert.throws(() => createSession({ assembly: assemble([foreignAction]) }), /without "alpha\." prefix/);

  const bareAction = definePlugin({
    id: "alpha",
    contributions: [contribute(ACTIONS, "alpha", { duration: () => 1, end: () => {} })],
  });
  assert.throws(() => createSession({ assembly: assemble([bareAction]) }), /without "alpha\." prefix/);

  const badView = definePlugin({
    id: "alpha",
    contributions: [contribute(VIEWS, "beta.view", () => null)],
  });
  assert.throws(() => createSession({ assembly: assemble([badView]) }), /without "alpha\." prefix/);
});

type AssertMutual<A, B> = [A] extends [B] ? ([B] extends [A] ? true : never) : never;

test("layer 0 packages keep Json type and plugin-id validation in parity", () => {
  const jsonParity: AssertMutual<KernelJson, ProtocolJson> = true;
  assert.equal(jsonParity, true);

  const cases: readonly (readonly [id: string, valid: boolean])[] = [
    ["a", true],
    ["z", true],
    ["alpha", true],
    ["a0", true],
    ["a_1", true],
    ["world_2", true],
    ["", false],
    [" ", false],
    ["A", false],
    ["Alpha", false],
    ["0a", false],
    ["_a", false],
    ["a-b", false],
    ["a.b", false],
    ["a b", false],
    [" a", false],
    ["a ", false],
    ["a\n", false],
    ["a$", false],
    ["../a", false],
    ["α", false],
  ];

  for (const [id, valid] of cases) {
    let baseOk = false;
    try {
      definePlugin({ id });
      baseOk = true;
    } catch {
      baseOk = false;
    }

    let kernelOk = false;
    try {
      defineIndex({ id: "a.b", owner: id, sources: [WATCH_CLOCK], build: () => 0 });
      kernelOk = true;
    } catch {
      kernelOk = false;
    }

    assert.equal(baseOk, valid, `@erark/base definePlugin mismatch for ${JSON.stringify(id)}`);
    assert.equal(kernelOk, valid, `@erark/kernel defineIndex mismatch for ${JSON.stringify(id)}`);
    assert.equal(baseOk, kernelOk, `plugin-id parity mismatch for ${JSON.stringify(id)}`);
  }
});

test("every session hook receives the single startup assembly as its trailing argument", () => {
  const seen = new Map<string, unknown>();
  const see =
    (hook: string) =>
    (assembly: unknown): void => {
      seen.set(hook, assembly);
    };
  const tick = globalField<number>("probe.tick", 0);
  const probe = definePlugin({
    id: "probe",
    contributions: [
      contribute(FIELDS, tick.id, tick),
      contribute(NEW_GAME, "probe.init", (w, assembly) => {
        see("new_game")(assembly);
        w.addActor("npc");
      }),
      contribute(ON_LOAD, "probe.load", (_w, _ctx, assembly) => see("on_load")(assembly)),
      contribute(ON_TURN, "probe.turn", {
        before: (_r, _inst, assembly) => {
          see("turn_before")(assembly);
          return "prep";
        },
        after: (_w, _ctx, prepared, assembly) => {
          assert.equal(prepared, "prep");
          see("turn_after")(assembly);
        },
      }),
      contribute(ACTIONS, "probe.act", {
        duration: (_r, _actor, _args, assembly) => {
          see("duration")(assembly);
          return 5;
        },
        start: (_w, _actor, _act, assembly) => see("start")(assembly),
        end: (w, _actor, _act, assembly) => {
          see("end")(assembly);
          w.setGlobal(tick, w.getGlobal(tick) + 1);
        },
      }),
      contribute(COMMANDS, "probe.cmd", { run: (_w, _params, assembly) => see("run")(assembly) }),
      contribute(EVENTS, "probe.global", {
        priority: 1,
        scope: "global",
        watch: [tick],
        trigger: (_v, assembly) => {
          see("global_trigger")(assembly);
          return !seen.has("global_handle");
        },
        handle: (_w, assembly) => see("global_handle")(assembly),
      }),
      contribute(EVENTS, "probe.actor", {
        priority: 1,
        scope: "per-actor",
        watch: [tick],
        trigger: (_v, _actor, assembly) => {
          see("actor_trigger")(assembly);
          return !seen.has("actor_handle");
        },
        handle: (_w, _actor, assembly) => see("actor_handle")(assembly),
      }),
      contribute(ON_TIME_ELAPSE, "probe.elapse", (_w, _from, _to, assembly) => see("on_time_elapse")(assembly)),
      contribute(CLAMP_TIME_ELAPSE, "probe.clamp", (_v, _from, to, assembly) => {
        see("clamp")(assembly);
        return to;
      }),
      contribute(DECIDE_NPC, "probe.npc", (_r, _actor, assembly) => {
        see("decide_npc")(assembly);
        return null;
      }),
      contribute(VIEWS, "probe.view", (_r, assembly) => {
        see("view")(assembly);
        return null;
      }),
      contribute(INSTRUCTIONS, "probe.choices", (_r, assembly) => {
        see("instructions")(assembly);
        return [
          { id: "act", label: "Act", action: "probe.act" },
          { id: "cmd", label: "Cmd", kind: "command", command: "probe.cmd" },
        ];
      }),
      contribute(STATS, "probe.stats", (_r, assembly) => {
        see("stats")(assembly);
        return [];
      }),
      contribute(NARRATE, "probe.narrate", (_r, _ctx, assembly) => {
        see("narrate")(assembly);
        return null;
      }),
    ],
  });
  const slots = new Map<SaveSlot, string>();
  const saveStorage: SlotStorage = {
    read: (slot) => slots.get(slot) ?? null,
    write: (slot, content) => {
      slots.set(slot, content);
    },
    delete: (slot) => slots.delete(slot),
  };
  const startup = assemble([probe]);
  const session = createSession({ assembly: startup, saveStorage });
  session.handle({ t: "new_game" });
  session.handle({ t: "act", rev: 1, choice: "act" });
  session.handle({ t: "act", rev: 2, choice: "cmd" });
  session.handle({ t: "save", slot: "slot-1" });
  assert.equal(seen.has("on_load"), false);
  session.handle({ t: "hello" });
  assert.equal(seen.has("on_load"), false);
  session.handle({ t: "load", slot: "slot-1" });
  assert.equal(session.crashed, false);
  assert.deepEqual([...seen.keys()].sort(), [
    "actor_handle",
    "actor_trigger",
    "clamp",
    "decide_npc",
    "duration",
    "end",
    "global_handle",
    "global_trigger",
    "instructions",
    "narrate",
    "new_game",
    "on_load",
    "on_time_elapse",
    "run",
    "start",
    "stats",
    "turn_after",
    "turn_before",
    "view",
  ]);
  for (const value of seen.values()) assert.equal(value, startup);
});

test("ON_LOAD receives save metadata only on load, ON_TURN passes Json prepared values, and internal commands are blocked", () => {
  const loaded = globalField<readonly string[]>("hook.loaded", []);
  const log = globalField<readonly string[]>("hook.log", []);
  const hookView = defineView<{ readonly loaded: readonly string[]; readonly log: readonly string[] }>("hook.view");
  const slots = new Map<SaveSlot, string>();
  const saveStorage: SlotStorage = {
    read: (slot) => slots.get(slot) ?? null,
    write: (slot, content) => {
      slots.set(slot, content);
    },
    delete: (slot) => slots.delete(slot),
  };
  const plugin = definePlugin({
    id: "hook",
    contributions: [
      contribute(FIELDS, loaded.id, loaded),
      contribute(FIELDS, log.id, log),
      contribute(ACTIONS, "hook.step", { duration: () => 5, end: () => {} }),
      contribute(INSTRUCTIONS, "hook.choices", () => [{ id: "hook.step", label: "Step", action: "hook.step" }]),
      contribute(ON_LOAD, "hook.on_load", (w, ctx) => {
        w.setGlobal(loaded, [...w.getGlobal(loaded), `${ctx.slot}@${ctx.now}:${ctx.savedAt}`]);
      }),
      contribute(ON_TURN, "hook.on_turn", {
        before: (r, inst) => `${r.clock}:${inst.label}`,
        after: (w, ctx, prepared) => {
          w.setGlobal(log, [...w.getGlobal(log), `${String(prepared)}->${ctx.afterNow}`]);
        },
      }),
      contribute(ON_TURN, "hook.on_turn_default", {
        after: (w, ctx, prepared) => {
          assert.equal(prepared, null);
          w.setGlobal(log, [...w.getGlobal(log), `null:${ctx.beforeNow}->${ctx.afterNow}`]);
        },
      }),
      contributeView(hookView, (r) => ({ loaded: r.getGlobal(loaded), log: r.getGlobal(log) })),
    ],
  });

  const session = createSession({ assembly: assemble([plugin]), saveStorage });
  assert.equal(session.handle({ t: "new_game" }).status, 200);
  assert.deepEqual(session.snapshot.views[hookView.id], { loaded: [], log: [] });
  assert.equal(session.handle({ t: "act", rev: session.snapshot.rev, choice: "hook.step" }).status, 200);
  assert.deepEqual(session.snapshot.views[hookView.id], { loaded: [], log: ["0:Step->5", "null:0->5"] });
  const saved = session.handle({ t: "save", slot: "slot-1" });
  assert.equal(saved.status, 200);
  const savedAt = saved.frame.saves?.find((entry) => entry.id === "slot-1")?.savedAt;
  assert.ok(savedAt);
  assert.equal(session.handle({ t: "hello" }).status, 200);
  assert.deepEqual(session.snapshot.views[hookView.id], { loaded: [], log: ["0:Step->5", "null:0->5"] });
  assert.equal(session.handle({ t: "load", slot: "slot-1" }).status, 200);
  assert.deepEqual(session.snapshot.views[hookView.id], {
    loaded: [`slot-1@5:${savedAt}`],
    log: ["0:Step->5", "null:0->5"],
  });

  for (const command of ["session.on_load", "session.on_turn"]) {
    const rogue = definePlugin({
      id: "rogue",
      contributions: [
        contribute(INSTRUCTIONS, "rogue.bad", () => [{ id: "rogue.bad", label: "Bad", kind: "command", command }]),
      ],
    });
    assert.throws(() => createSession({ assembly: assemble([plugin, rogue]) }), /cannot invoke internal command/);
  }

  const hits = globalField<string[]>("session.hits", []);
  const sessionView = defineView<string[]>("session.hits_view");
  const sessionNamedPlugin = definePlugin({
    id: "session",
    contributions: [
      contribute(FIELDS, hits.id, hits),
      contribute(COMMANDS, "session.on_load", {
        run: (w) => w.setGlobal(hits, [...w.getGlobal(hits), "cmd:on_load"]),
      }),
      contribute(COMMANDS, "session.on_turn", {
        run: (w) => w.setGlobal(hits, [...w.getGlobal(hits), "cmd:on_turn"]),
      }),
      contribute(INSTRUCTIONS, "session.choices", () => [
        { id: "session.call_load", label: "CallLoad", kind: "command", command: "session.on_load" },
        { id: "session.call_turn", label: "CallTurn", kind: "command", command: "session.on_turn" },
      ]),
      contributeView(sessionView, (r) => r.getGlobal(hits)),
    ],
  });
  for (const withHooks of [false, true]) {
    const plugins = withHooks ? [sessionNamedPlugin, plugin] : [sessionNamedPlugin];
    const s = createSession({ assembly: assemble(plugins) });
    assert.equal(s.handle({ t: "act", rev: s.snapshot.rev, choice: "session.call_load" }).status, 200);
    assert.equal(s.handle({ t: "act", rev: s.snapshot.rev, choice: "session.call_turn" }).status, 200);
    assert.deepEqual(s.snapshot.views[sessionView.id], ["cmd:on_load", "cmd:on_turn"]);
    assert.equal(s.crashed, false);
  }
});
