import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import {
  FAVORABILITY_LABEL,
  FAVORABILITY_STAT,
  FAVORABILITY_VIEW,
  favorabilityPlugin,
} from "@erark/plugin-favorability";
import { AMIYA_ID, CORRIDOR_ID, locationOf, OFFICE_ID, SCENE_VIEW, worldPlugin } from "@erark/plugin-world";
import { createSession, DECIDE_NPC, INSTRUCTIONS } from "@erark/session";
import { TALK_ACTION, talkPlugin } from "../index.ts";

const TALK_AMIYA = `${TALK_ACTION}.${AMIYA_ID}`;

function demoSession() {
  return createSession({ assembly: assemble([worldPlugin, favorabilityPlugin, talkPlugin]) });
}

test("talking to Amiya takes 10 minutes, adds 1 favorability, and co-packages story with summary", () => {
  const session = demoSession();
  const hello = session.handle({ t: "hello" });
  assert.ok(hello.frame.snapshot.choices.some((c) => c.id === TALK_AMIYA && c.label === "与阿米娅交谈"));

  const r1 = session.handle({ t: "act", rev: 0, choice: TALK_AMIYA });
  assert.equal(r1.status, 200);
  assert.equal(r1.frame.snapshot.now, 10);
  assert.deepEqual(r1.frame.snapshot.views[FAVORABILITY_VIEW.id], { [AMIYA_ID]: 1 });
  assert.deepEqual(r1.frame.packets, [
    {
      kind: "story",
      facts: { now: 10, actor: "player", action: TALK_ACTION, target: AMIYA_ID, room: OFFICE_ID },
      notice: [{ kind: "text", text: "你与阿米娅交谈了一会儿。" }],
      story: [{ kind: "speech", speaker: "阿米娅", text: "博士，刚才整理完今天的日程，正好能和您多聊一会儿。" }],
    },
    {
      kind: "summary",
      now: 10,
      deltas: [
        {
          target: AMIYA_ID,
          targetName: "阿米娅",
          stat: FAVORABILITY_STAT,
          label: FAVORABILITY_LABEL,
          before: 0,
          after: 1,
          delta: 1,
        },
      ],
    },
  ]);

  const speeches: string[] = [];
  for (let rev = 1; rev <= 3; rev += 1) {
    const r = session.handle({ t: "act", rev, choice: TALK_AMIYA });
    const story = r.frame.packets.find((p) => p.kind === "story");
    const piece = story?.story?.[0];
    speeches.push(piece?.kind === "speech" ? piece.text : "");
  }
  assert.deepEqual(speeches, [
    "博士，罗德岛的大家都很放心您坐镇在这里呢。",
    "博士，只要能和您这样聊聊天，再忙也不觉得累了。",
    "博士，只要能和您这样聊聊天，再忙也不觉得累了。",
  ]);
  assert.deepEqual(session.snapshot.views[FAVORABILITY_VIEW.id], { [AMIYA_ID]: 4 });
  assert.equal(session.history.length, 8);
  session.verifyIndexes();
});

test("talk is only offered for NPCs in the player's room", () => {
  const session = demoSession();
  const moved = session.handle({ t: "act", rev: 0, choice: `world.move.${CORRIDOR_ID}` });
  assert.equal(
    moved.frame.snapshot.choices.some((c) => c.id.startsWith(TALK_ACTION)),
    false,
  );
  assert.equal(session.handle({ t: "act", rev: 1, choice: TALK_AMIYA }).status, 409);
  const back = session.handle({ t: "act", rev: 1, choice: `world.move.${OFFICE_ID}` });
  assert.ok(back.frame.snapshot.choices.some((c) => c.id === TALK_AMIYA));
});

test("talk.talk rejects invalid targets", () => {
  for (const args of [null, { target: 1 }, { target: "player" }, { target: "ghost" }]) {
    const probe = definePlugin({
      id: "probe",
      requires: [talkPlugin],
      contributions: [
        contribute(INSTRUCTIONS, "probe.bad", () => [{ id: "probe.bad", label: "bad", action: TALK_ACTION, args }]),
      ],
    });
    const session = createSession({ assembly: assemble([worldPlugin, favorabilityPlugin, talkPlugin, probe]) });
    assert.throws(() => session.handle({ t: "act", rev: 0, choice: "probe.bad" }), /talk/);
    assert.equal(session.crashed, true);
  }
});

test("talk.talk completes without crashing if the target leaves the room mid-talk", () => {
  const mover = definePlugin({
    id: "mover",
    requires: [worldPlugin, talkPlugin],
    contributions: [
      contribute(DECIDE_NPC, "mover.leave", (r, actor) =>
        actor === "amiya" && locationOf(r, actor) === "office"
          ? { action: "world.move", args: { to: "corridor" } }
          : null,
      ),
    ],
  });
  const session = createSession({ assembly: assemble([worldPlugin, favorabilityPlugin, talkPlugin, mover]) });
  const res = session.handle({ t: "act", rev: 0, choice: "talk.talk.amiya" });
  assert.equal(res.status, 200);
  assert.equal(session.crashed, false);
  assert.equal(res.frame.snapshot.now, 10);
  assert.deepEqual(res.frame.snapshot.views[FAVORABILITY_VIEW.id], { amiya: 1 });
  assert.deepEqual(res.frame.snapshot.views[SCENE_VIEW.id], {
    roomId: "office",
    roomName: "博士办公室",
    characters: [],
  });
  assert.equal(res.frame.packets.length, 2);
  assert.equal(res.frame.packets[0]?.kind, "story");
  assert.deepEqual(res.frame.packets[1], {
    kind: "summary",
    now: 10,
    deltas: [
      {
        target: "amiya",
        targetName: "阿米娅",
        stat: FAVORABILITY_STAT,
        label: FAVORABILITY_LABEL,
        before: 0,
        after: 1,
        delta: 1,
      },
    ],
  });
  session.verifyIndexes();
});
