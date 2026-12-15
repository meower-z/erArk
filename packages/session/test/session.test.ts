import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { defineIndex, entityField, globalField, globalMap, type Json as KernelJson, WATCH_CLOCK } from "@erark/kernel";
import { defineView, type Json as ProtocolJson } from "@erark/protocol";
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
  ON_TIME_ELAPSE,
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
