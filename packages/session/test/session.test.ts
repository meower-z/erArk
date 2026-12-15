import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { defineIndex, entityField, globalField, globalMap, WATCH_CLOCK } from "@erark/kernel";
import { defineView } from "@erark/protocol";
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
  const stateView = defineView<{ readonly step: number; readonly total: number; readonly clamped: boolean }>(
    "alpha.state",
  );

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
        id: "alpha.bump",
        owner: "alpha",
        duration: () => 5,
        end: (w, _who, act) => {
          const delta = typeof act.args === "number" ? act.args : 1;
          w.setEntity(score, "npc1", w.getEntity(score, "npc1") + delta);
          w.setGlobal(step, w.getGlobal(step) + 1);
        },
      }),
      contribute(ACTIONS, "alpha.boom", {
        id: "alpha.boom",
        owner: "alpha",
        duration: () => 1,
        end: () => {
          throw new Error("boom");
        },
      }),
      contribute(COMMANDS, "alpha.ping", {
        id: "alpha.ping",
        owner: "alpha",
        run: (w) => {
          w.setGlobal(step, w.getGlobal(step) + 1);
        },
      }),
      contribute(ON_TIME_ELAPSE, "alpha.elapse", (w, from, to) => {
        w.putGlobalMap(notes, `${from}-${to}`, "ok");
      }),
      contribute(CLAMP_TIME_ELAPSE, "alpha.clamp", (_v, from, to) => Math.min(to, from + 3)),
      contribute(EVENTS, "alpha.tick", {
        id: "alpha.tick",
        owner: "alpha",
        priority: 10,
        scope: "global",
        watch: [WATCH_CLOCK],
        trigger: (v) => v.clock >= 3 && v.getGlobalMap(notes, "clamped") === undefined,
        handle: (w) => {
          w.putGlobalMap(notes, "clamped", "yes");
        },
      }),
      contribute(DECIDE_NPC, "alpha.npc", () => null),
      contributeView(stateView, (r) => ({
        step: r.getGlobal(step),
        total: r.lookup(total),
        clamped: r.getGlobalMap(notes, "clamped") === "yes",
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
  assert.deepEqual(hello0.frame.snapshot.views[stateView.id], { step: 0, total: 1, clamped: false });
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
  assert.deepEqual(act1.frame.snapshot.views[stateView.id], { step: 1, total: 3, clamped: true });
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
  assert.deepEqual(act2.frame.snapshot.views[stateView.id], { step: 2, total: 3, clamped: true });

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
  assert.equal(session.exportState().clock, 10);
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

test("session rejects plugin-ID prefix violations and owner mismatches at startup", () => {
  const badField = definePlugin({
    id: "alpha",
    contributions: [contribute(FIELDS, "beta.x", globalField("beta.x", 0))],
  });
  assert.throws(() => createSession({ assembly: assemble([badField]) }), /without "alpha\." prefix/);

  const badOwner = definePlugin({
    id: "alpha",
    contributions: [
      contribute(ACTIONS, "alpha.act", {
        id: "alpha.act",
        owner: "beta",
        duration: () => 1,
        end: () => {},
      }),
    ],
  });
  assert.throws(() => createSession({ assembly: assemble([badOwner]) }), /mismatched owner/);

  const badView = definePlugin({
    id: "alpha",
    contributions: [contribute(VIEWS, "beta.view", () => null)],
  });
  assert.throws(() => createSession({ assembly: assemble([badView]) }), /without "alpha\." prefix/);
});
