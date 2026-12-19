import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import {
  FAVORABILITY_LABEL,
  FAVORABILITY_STAT,
  FAVORABILITY_VIEW,
  favorabilityPlugin,
} from "@erark/plugin-favorability";
import { staminaPlugin } from "@erark/plugin-stamina";
import { CHARACTERS, locationOf, ROOMS, SCENE_VIEW, worldPlugin } from "@erark/plugin-world";
import { createSession, DECIDE_NPC, INSTRUCTIONS } from "@erark/session";
import { DIALOGUES, STORY_EVENTS, TALK_ACTION, talkPlugin } from "../index.ts";

const TALK_AMIYA = `${TALK_ACTION}.amiya`;

const tinyMap = definePlugin({
  id: "tiny",
  requires: [worldPlugin],
  contributions: [
    contribute(ROOMS, "tiny.office", { id: "office", name: "博士办公室", exits: [["corridor", 5]] }),
    contribute(ROOMS, "tiny.corridor", { id: "corridor", name: "罗德岛走廊", exits: [["office", 5]] }),
    contribute(CHARACTERS, "tiny.amiya", {
      id: "amiya",
      name: "阿米娅",
      startRoom: "office",
    }),
    contribute(DIALOGUES, "tiny.office", {
      characterId: "amiya",
      action: TALK_ACTION,
      rooms: ["office"],
      maxFavorability: 2,
      pieces: [{ kind: "speech", speaker: "阿米娅", text: "office" }],
    }),
    contribute(DIALOGUES, "tiny.general", {
      characterId: "amiya",
      action: TALK_ACTION,
      pieces: [{ kind: "text", text: "general" }],
    }),
    contribute(DIALOGUES, "tiny.warm", {
      characterId: "amiya",
      action: TALK_ACTION,
      minFavorability: 3,
      pieces: [{ kind: "text", text: "warm" }],
    }),
  ],
});

function demoSession() {
  return createSession({ assembly: assemble([worldPlugin, tinyMap, favorabilityPlugin, talkPlugin]) });
}

test("talking to Amiya takes 10 minutes, adds 1 favorability, and co-packages story with summary", () => {
  const session = demoSession();
  const hello = session.handle({ t: "hello" });
  assert.ok(hello.frame.snapshot.choices.some((c) => c.id === TALK_AMIYA && c.label === "聊天"));

  const r1 = session.handle({ t: "act", rev: 0, choice: TALK_AMIYA });
  assert.equal(r1.status, 200);
  assert.equal(r1.frame.snapshot.now, 10);
  assert.deepEqual(r1.frame.snapshot.views[FAVORABILITY_VIEW.id], { amiya: 1 });
  assert.deepEqual(r1.frame.packets, [
    {
      kind: "story",
      facts: { now: 10, actor: "player", action: TALK_ACTION, target: "amiya", room: "office" },
      notice: [{ kind: "text", text: "你与阿米娅交谈了一会儿。" }],
      story: [{ kind: "speech", speaker: "阿米娅", text: "office" }],
    },
    {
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
    },
  ]);

  const speeches: string[] = [];
  for (let rev = 1; rev <= 3; rev += 1) {
    const r = session.handle({ t: "act", rev, choice: TALK_AMIYA });
    const story = r.frame.packets.find((p) => p.kind === "story");
    const piece = story?.story?.[0];
    speeches.push(piece?.text ?? "");
  }
  assert.deepEqual(speeches, ["general", "warm", "general"]);
  assert.deepEqual(session.snapshot.views[FAVORABILITY_VIEW.id], { amiya: 4 });
  assert.equal(session.history.length, 8);
  session.verifyIndexes();
});

test("talk is only offered for NPCs in the player's room", () => {
  const session = demoSession();
  const moved = session.handle({ t: "act", rev: 0, choice: "world.move.corridor" });
  assert.equal(
    moved.frame.snapshot.choices.some((c) => c.id.startsWith(TALK_ACTION)),
    false,
  );
  assert.equal(session.handle({ t: "act", rev: 1, choice: TALK_AMIYA }).status, 409);
  const back = session.handle({ t: "act", rev: 1, choice: "world.move.office" });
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
    const session = createSession({
      assembly: assemble([worldPlugin, tinyMap, favorabilityPlugin, talkPlugin, probe]),
    });
    assert.throws(() => session.handle({ t: "act", rev: 0, choice: "probe.bad" }), /talk/);
    assert.equal(session.crashed, true);
  }
});

test("talk.talk settles as interrupted without favorability gain if the target leaves mid-talk", () => {
  const mover = definePlugin({
    id: "mover",
    requires: [worldPlugin, talkPlugin],
    contributions: [
      contribute(STORY_EVENTS, "mover.reunion", {
        characterId: "amiya",
        minFavorability: 1,
        notice: "reunion",
        story: [{ kind: "text", text: "reunion" }],
      }),
      contribute(DECIDE_NPC, "mover.leave", (r, actor) =>
        actor === "amiya" && locationOf(r, actor) === "office"
          ? { action: "world.move", args: { to: "corridor" } }
          : null,
      ),
    ],
  });
  const session = createSession({ assembly: assemble([worldPlugin, tinyMap, favorabilityPlugin, talkPlugin, mover]) });
  const res = session.handle({ t: "act", rev: 0, choice: "talk.talk.amiya" });
  assert.equal(res.status, 200);
  assert.equal(session.crashed, false);
  assert.equal(res.frame.snapshot.now, 10);
  assert.deepEqual(res.frame.snapshot.views[FAVORABILITY_VIEW.id], { amiya: 0 });
  assert.deepEqual(res.frame.snapshot.views[SCENE_VIEW.id], {
    roomId: "office",
    roomName: "博士办公室",
    characters: [],
  });
  assert.deepEqual(res.frame.packets, [
    {
      kind: "story",
      facts: { now: 10, actor: "player", action: TALK_ACTION, target: "amiya", room: "office" },
      notice: [{ kind: "text", text: "阿米娅中途离开了，交谈只好暂告一段落。" }],
    },
  ]);
  const moved = session.handle({ t: "act", rev: 1, choice: "world.move.corridor" });
  assert.equal(moved.frame.packets.length, 1);
  const reunion = session.handle({ t: "act", rev: 2, choice: "talk.talk.amiya" });
  assert.deepEqual(reunion.frame.snapshot.views[FAVORABILITY_VIEW.id], { amiya: 1 });
  const event = reunion.frame.packets.find((p) => p.kind === "story" && p.facts.action === "mover.reunion");
  assert.ok(event?.kind === "story" && event.facts.now === 25);
  session.verifyIndexes();
});

test("talk falls back to a generic line for characters without dialogue and stays character-agnostic", () => {
  const plain = definePlugin({
    id: "plain",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "plain.hall", { id: "hall", name: "大厅", exits: [] }),
      contribute(CHARACTERS, "plain.guest", { id: "guest", name: "访客", startRoom: "hall" }),
      contribute(CHARACTERS, "plain.quiet", { id: "quiet", name: "沉默者", startRoom: "hall" }),
    ],
  });
  const session = createSession({ assembly: assemble([worldPlugin, plain, favorabilityPlugin, talkPlugin]) });
  const choices = session.handle({ t: "hello" }).frame.snapshot.choices;
  assert.deepEqual(
    choices.map((c) => c.label),
    ["聊天", "聊天"],
  );
  for (const [rev, target] of [
    [0, "guest"],
    [1, "quiet"],
  ] as const) {
    const res = session.handle({ t: "act", rev, choice: `${TALK_ACTION}.${target}` });
    const story = res.frame.packets.find((p) => p.kind === "story");
    assert.deepEqual(story?.story?.[0], {
      kind: "speech",
      speaker: target === "guest" ? "访客" : "沉默者",
      text: "谢谢您抽空陪我聊一会儿，博士。",
    });
  }
  assert.equal(session.crashed, false);
});

test("story events check the settled room and favorability, and fire once each", () => {
  const story = [{ kind: "text", text: "event" }] as const;
  const events = definePlugin({
    id: "events",
    contributions: [
      contribute(STORY_EVENTS, "events.first", { characterId: "amiya", minFavorability: 1, notice: "first", story }),
      contribute(STORY_EVENTS, "events.second", { rooms: ["office"], notice: "second", story }),
      contribute(STORY_EVENTS, "events.disabled", { minDay: 1, notice: "no clock", story }),
      contribute(STORY_EVENTS, "events.away", { characterId: "amiya", rooms: ["corridor"], notice: "away", story }),
    ],
  });
  const session = createSession({ assembly: assemble([worldPlugin, tinyMap, talkPlugin, events, favorabilityPlugin]) });
  const notices = (choice: string) =>
    session
      .handle({ t: "act", rev: session.snapshot.rev, choice })
      .frame.packets.flatMap((packet) =>
        packet.kind === "story" && packet.facts.action.startsWith("events.")
          ? [[packet.facts.now, packet.notice?.[0]?.text]]
          : [],
      );
  assert.deepEqual(notices(TALK_AMIYA), [
    [10, "first"],
    [10, "second"],
  ]);
  assert.deepEqual(notices("world.move.corridor"), []);
  assert.deepEqual(notices("world.move.office"), []);
  assert.deepEqual(notices(TALK_AMIYA), []);
});

test("time and fatigue refine room dialogue only when their plugins are enabled", () => {
  const office = { characterId: "amiya", action: TALK_ACTION, rooms: ["office"] };
  const lines = definePlugin({
    id: "context",
    contributions: [
      contribute(DIALOGUES, "context.tired", {
        ...office,
        tired: true,
        periods: ["上午"],
        pieces: [{ kind: "text", text: "tired" }],
      }),
      contribute(DIALOGUES, "context.night", {
        ...office,
        periods: ["夜晚"],
        pieces: [{ kind: "text", text: "night" }],
      }),
    ],
  });
  for (const stamina of [true, false]) {
    const assembly = assemble([
      worldPlugin,
      tinyMap,
      talkPlugin,
      lines,
      dayCyclePlugin,
      ...(stamina ? [staminaPlugin] : []),
    ]);
    const session = createSession({ assembly });
    const afterWaiting = (minutes: number) => {
      while (minutes > 0) {
        const hour = minutes >= 60;
        session.handle({
          t: "act",
          rev: session.snapshot.rev,
          choice: hour ? "day_cycle.wait_1_hour" : "day_cycle.wait",
        });
        minutes -= hour ? 60 : 5;
      }
      const reply = session.handle({ t: "act", rev: session.snapshot.rev, choice: TALK_AMIYA });
      const talk = reply.frame.packets[0];
      assert.ok(talk?.kind === "story");
      return talk.story?.[0]?.text;
    };
    assert.equal(afterWaiting(210), stamina ? "tired" : "office");
    assert.equal(afterWaiting(630), "night");
  }
});

test("companion reactions skip characters who arrive during the player action", () => {
  const arrival = definePlugin({
    id: "arrival",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "arrival.office", { id: "office", name: "博士办公室", exits: [["corridor", 5]] }),
      contribute(ROOMS, "arrival.corridor", { id: "corridor", name: "罗德岛走廊", exits: [["office", 5]] }),
      contribute(CHARACTERS, "arrival.amiya", { id: "amiya", name: "阿米娅", startRoom: "corridor" }),
      contribute(DIALOGUES, "arrival.wait", {
        characterId: "amiya",
        action: "day_cycle.wait",
        pieces: [{ kind: "text", text: "waited together" }],
      }),
      contribute(DECIDE_NPC, "arrival.walk", (r, actor) =>
        actor === "amiya" && locationOf(r, actor) === "corridor"
          ? { action: "world.move", args: { from: "corridor", to: "office" } }
          : null,
      ),
    ],
  });
  const session = createSession({ assembly: assemble([worldPlugin, dayCyclePlugin, talkPlugin, arrival]) });
  const wait = () =>
    session
      .handle({ t: "act", rev: session.snapshot.rev, choice: "day_cycle.wait" })
      .frame.packets.filter((packet) => packet.kind === "story" && packet.facts.target === "amiya");
  assert.equal(wait().length, 0);
  assert.equal(wait().length, 1);
  assert.equal(session.crashed, false);
  session.verifyIndexes();
});

test("upgraded saves narrate newly eligible story events on the next turn instead of swallowing them", () => {
  const storage = new Map<string, string>();
  const saveStorage = {
    read: (slot: string) => storage.get(slot) ?? null,
    write: (slot: string, content: string) => {
      storage.set(slot, content);
    },
    delete: (slot: string) => storage.delete(slot),
  };
  const before = createSession({
    assembly: assemble([worldPlugin, tinyMap, favorabilityPlugin, talkPlugin]),
    saveStorage,
  });
  before.handle({ t: "new_game" });
  for (let i = 0; i < 6; i++) before.handle({ t: "act", rev: before.snapshot.rev, choice: TALK_AMIYA });
  assert.equal(before.handle({ t: "save", slot: "slot-1" }).status, 200);

  const story = [{ kind: "text", text: "milestone" }] as const;
  const upgradedMap = definePlugin({
    id: tinyMap.id,
    requires: [worldPlugin],
    contributions: [
      ...(tinyMap.contributions ?? []),
      contribute(STORY_EVENTS, "tiny.fav3", { characterId: "amiya", minFavorability: 3, notice: "fav3", story }),
      contribute(STORY_EVENTS, "tiny.fav6", { characterId: "amiya", minFavorability: 6, notice: "fav6", story }),
    ],
  });
  const after = createSession({
    assembly: assemble([worldPlugin, upgradedMap, favorabilityPlugin, talkPlugin]),
    saveStorage,
  });
  assert.equal(after.handle({ t: "load", slot: "slot-1" }).status, 200);
  const first = after.handle({ t: "act", rev: after.snapshot.rev, choice: TALK_AMIYA });
  assert.deepEqual(
    first.frame.packets.flatMap((packet) =>
      packet.kind === "story" && packet.facts.action.startsWith("tiny.fav")
        ? [[packet.facts.now, packet.notice?.[0]?.text]]
        : [],
    ),
    [
      [70, "fav3"],
      [70, "fav6"],
    ],
  );
  const second = after.handle({ t: "act", rev: after.snapshot.rev, choice: TALK_AMIYA });
  assert.equal(
    second.frame.packets.some((packet) => packet.kind === "story" && packet.facts.action.startsWith("tiny.fav")),
    false,
  );
  assert.equal(after.crashed, false);
  after.verifyIndexes();
});
