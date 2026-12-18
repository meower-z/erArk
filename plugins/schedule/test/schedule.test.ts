import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import { CHARACTERS, ROOMS, SCENE_VIEW, worldPlugin } from "@erark/plugin-world";
import { ACTIONS, createSession, INSTRUCTIONS, type Session } from "@erark/session";
import { type CharacterSchedule, NPC_ACTIVITY_VIEW, SCHEDULES, schedulePlugin } from "../index.ts";

const slot = { from: 420, to: 455, room: "office", label: "Work" };
const entry = { characterId: "npc", days: [[slot]] };

function start(...entries: CharacterSchedule[]) {
  const fixture = definePlugin({
    id: "fixture",
    contributions: [
      contribute(ROOMS, "fixture.hall", {
        id: "hall",
        name: "Hall",
        exits: [
          ["home", 5],
          ["office", 5],
          ["annex", 5],
        ],
      }),
      contribute(ROOMS, "fixture.home", {
        id: "home",
        name: "Home",
        exits: [
          ["detour", 5],
          ["hall", 5],
        ],
      }),
      contribute(ROOMS, "fixture.detour", {
        id: "detour",
        name: "Detour",
        exits: [
          ["home", 5],
          ["hall", 5],
          ["annex", 5],
        ],
      }),
      contribute(ROOMS, "fixture.annex", { id: "annex", name: "Annex", exits: [] }),
      contribute(ROOMS, "fixture.office", { id: "office", name: "Office", exits: [["hall", 5]] }),
      contribute(CHARACTERS, "fixture.npc", { id: "npc", name: "A", startRoom: "home" }),
      ...entries.map((value, i) => contribute(SCHEDULES, `fixture.entry${i}`, value)),
      ...[5, 60, 61].flatMap((minutes) => {
        const id = `fixture.wait${minutes}`;
        return [
          contribute(ACTIONS, id, { duration: () => minutes, end: () => {} }),
          contribute(INSTRUCTIONS, id, () => [{ id, label: id, action: id }]),
        ];
      }),
    ],
  });
  return createSession({ assembly: assemble([worldPlugin, dayCyclePlugin, schedulePlugin, fixture]) });
}

function act(session: Session, choice: string) {
  const result = session.handle({ t: "act", rev: session.snapshot.rev, choice });
  assert.equal(result.status, 200);
  return result.frame.packets.flatMap((packet) =>
    packet.kind === "story" ? (packet.notice ?? []).map(({ text }) => text) : [],
  );
}

test("schedules reject unknown actors, duplicates, empty lists and invalid slots", () => {
  assert.throws(() => start({ ...entry, characterId: "missing" }), /Unknown schedule character/);
  assert.throws(() => start(entry, entry), /Duplicate schedule/);
  assert.throws(() => start({ ...entry, days: [] }), /Empty schedule/);
  for (const slots of [
    [{ ...slot, from: -1 }],
    [{ ...slot, from: 420.5 }],
    [{ ...slot, to: Number.NaN }],
    [{ ...slot, to: 1441 }],
    [{ ...slot, to: 420 }],
    [slot, { ...slot, from: 454, to: 470 }],
    [slot, { ...slot, from: 300, to: 310 }],
  ]) {
    assert.throws(() => start({ ...entry, days: [slots] }), RangeError);
  }
  assert.throws(() => start({ ...entry, days: [[{ ...slot, room: "missing" }]] }), /Unknown schedule room/);
  for (const label of ["", " ", " Work", "Work "]) {
    assert.throws(() => start({ ...entry, days: [[{ ...slot, label }]] }), /Invalid schedule label/);
  }
});

test("an NPC follows the shortest path one exit at a time and leaves at the slot boundary", () => {
  const session = start({ ...entry, days: [[slot, { from: 455, to: 480, room: "home", label: "Rest" }]] });
  assert.deepEqual(act(session, "fixture.wait5"), ["A来到了Hall。"]);
  assert.deepEqual(session.snapshot.views[NPC_ACTIVITY_VIEW.id], { npc: "移动中" });
  assert.deepEqual(act(session, "fixture.wait5"), ["A离开了Hall。"]);
  assert.deepEqual(session.snapshot.views[NPC_ACTIVITY_VIEW.id], {});
  assert.deepEqual(act(session, "world.move.office"), ["来到了Office。"]);
  assert.deepEqual(session.snapshot.views[NPC_ACTIVITY_VIEW.id], { npc: "Work" });
  for (let i = 0; i < 4; i++) assert.deepEqual(act(session, "fixture.wait5"), []);
  assert.equal(session.snapshot.now, 35);
  assert.deepEqual(session.snapshot.views[NPC_ACTIVITY_VIEW.id], { npc: "移动中" });
  assert.deepEqual(act(session, "fixture.wait5"), ["A离开了Office。"]);
  session.verifyIndexes();
});

test("equal routes follow exit order and a one-way exit cannot be retraced", () => {
  const session = start({
    ...entry,
    days: [
      [
        { ...slot, room: "annex", to: 435 },
        { ...slot, from: 435 },
      ],
    ],
  });
  assert.deepEqual(act(session, "fixture.wait5"), []);
  assert.deepEqual(act(session, "world.move.annex"), ["来到了Annex。", "A来到了Annex。"]);
  assert.deepEqual(session.snapshot.views[NPC_ACTIVITY_VIEW.id], { npc: "Work" });
  assert.deepEqual(act(session, "fixture.wait60"), []);
  assert.deepEqual(session.snapshot.views[SCENE_VIEW.id], {
    roomId: "annex",
    roomName: "Annex",
    characters: [{ id: "npc", name: "A" }],
  });
});

test("a pass through the player's room is narrated in order only on turns of at most an hour", () => {
  assert.deepEqual(act(start(entry), "fixture.wait60"), ["A来到了Hall。", "A离开了Hall。"]);
  const session = start(entry);
  assert.deepEqual(act(session, "fixture.wait61"), []);
  act(session, "world.move.office");
  assert.deepEqual(session.snapshot.views[SCENE_VIEW.id], {
    roomId: "office",
    roomName: "Office",
    characters: [{ id: "npc", name: "A" }],
  });
  assert.deepEqual(session.snapshot.views[NPC_ACTIVITY_VIEW.id], {});
});

test("unscheduled actors stay put without an activity badge", () => {
  const session = start();
  assert.deepEqual(act(session, "day_cycle.wait"), ["你在原地消磨了一会儿时间。"]);
  act(session, "world.move.home");
  assert.deepEqual(session.snapshot.views[SCENE_VIEW.id], {
    roomId: "home",
    roomName: "Home",
    characters: [{ id: "npc", name: "A" }],
  });
  assert.deepEqual(session.snapshot.views[NPC_ACTIVITY_VIEW.id], {});
});

test("an operator follows each day of the rotation and starts the first schedule again on day three", () => {
  const days = ["Study", "Play"].map((label) => [{ ...slot, room: "hall", label }]);
  const session = start({ ...entry, days });
  act(session, "fixture.wait5");
  for (const label of ["Study", "Play", "Study"]) {
    assert.deepEqual(session.snapshot.views[NPC_ACTIVITY_VIEW.id], { npc: label });
    for (let i = 0; i < 24; i++) act(session, "fixture.wait60");
  }
  assert.throws(() => start({ ...entry, days: [[slot], [{ ...slot, to: 1441 }]] }), RangeError);
});
