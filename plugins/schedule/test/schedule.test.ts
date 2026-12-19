import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import {
  CHARACTERS,
  companionChoices,
  companionOf,
  POSITIONS_VIEW,
  ROOMS,
  SCENE_VIEW,
  worldPlugin,
} from "@erark/plugin-world";
import type { SaveSlot } from "@erark/protocol";
import {
  ACTIONS,
  AUTOSAVE_BEFORE,
  createSession,
  INSTRUCTIONS,
  NARRATE,
  type Session,
  type SlotStorage,
} from "@erark/session";
import {
  type CharacterSchedule,
  END_FOLLOW_LABEL,
  END_FOLLOW_ON,
  endFollowChoiceId,
  FOLLOW_LABEL,
  FOLLOW_VIEW,
  FOLLOWING_STATUS,
  type FollowView,
  followChoiceId,
  NPC_ACTIVITY_VIEW,
  SCHEDULES,
  schedulePlugin,
} from "../index.ts";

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

function memoryStorage(): SlotStorage {
  const slots = new Map<SaveSlot, string>();
  return {
    read: (id) => slots.get(id) ?? null,
    write: (id, content) => {
      slots.set(id, content);
    },
    delete: (id) => slots.delete(id),
  };
}

function startFollow(storage?: SlotStorage) {
  const fixture = definePlugin({
    id: "fixture",
    contributions: [
      contribute(ROOMS, "fixture.hall", {
        id: "hall",
        name: "Hall",
        exits: [
          ["home", 5],
          ["office", 5],
        ],
      }),
      contribute(ROOMS, "fixture.home", { id: "home", name: "Home", exits: [["hall", 5]] }),
      contribute(ROOMS, "fixture.office", { id: "office", name: "Office", exits: [["hall", 5]] }),
      contribute(CHARACTERS, "fixture.npc1", { id: "npc1", name: "A", startRoom: "hall" }),
      contribute(CHARACTERS, "fixture.npc2", { id: "npc2", name: "B", startRoom: "office" }),
      contribute(SCHEDULES, "fixture.s1", {
        characterId: "npc1",
        days: [
          [
            { from: 420, to: 450, room: "hall", label: "Morning" },
            { from: 450, to: 1440, room: "home", label: "HomeSlot" },
          ],
        ],
      }),
      contribute(SCHEDULES, "fixture.s2", {
        characterId: "npc2",
        days: [[{ from: 420, to: 1440, room: "office", label: "OfficeSlot" }]],
      }),
      contribute(END_FOLLOW_ON, "fixture.sleep", true),
      contribute(AUTOSAVE_BEFORE, "fixture.wait5", "fixture.wait5"),
      contribute(AUTOSAVE_BEFORE, "fixture.sleep", "fixture.sleep"),
      contribute(ACTIONS, "fixture.sleep", { duration: () => 60, end: () => {} }),
      contribute(INSTRUCTIONS, "fixture.sleep", () => [
        { id: "fixture.sleep", label: "Sleep", action: "fixture.sleep" },
      ]),
      contribute(ACTIONS, "fixture.shared", { duration: () => 35, end: () => {} }),
      contribute(INSTRUCTIONS, "fixture.shared", (r) => companionChoices(r, "fixture.shared", "Shared")),
      contribute(NARRATE, "fixture.shared", (r, ctx) => {
        const settled = ctx.report.settled.find((s) => s.who === r.playerId && s.activity.action === "fixture.shared");
        if (!settled) return null;
        const companion = companionOf(r, settled.activity);
        return {
          kind: "story",
          facts: { now: ctx.afterNow, actor: r.playerId, action: "fixture.shared" },
          notice: [{ kind: "text", text: companion?.present ? `with:${companion.id}` : "alone" }],
        };
      }),
      contribute(ACTIONS, "fixture.wait5", { duration: () => 5, end: () => {} }),
      contribute(INSTRUCTIONS, "fixture.wait5", () => [
        { id: "fixture.wait5", label: "Wait5", action: "fixture.wait5" },
      ]),
    ],
  });
  return createSession({
    assembly: assemble([worldPlugin, dayCyclePlugin, schedulePlugin, fixture]),
    ...(storage ? { saveStorage: storage } : {}),
  });
}

test("follow moves the chosen companion in lockstep, sustains shared activities, switches cleanly, and returns to schedule on end", () => {
  const session = startFollow();
  const follow1 = session.snapshot.choices.find((c) => c.id === followChoiceId("npc1"));
  assert.deepEqual(follow1, { id: followChoiceId("npc1"), label: FOLLOW_LABEL });
  assert.equal(
    session.snapshot.choices.some((c) => c.id === followChoiceId("npc2")),
    false,
  );
  assert.equal(
    session.snapshot.choices.some((c) => c.id === endFollowChoiceId("npc1")),
    false,
  );

  assert.deepEqual(act(session, followChoiceId("npc1")), ["你邀请A同行，A点了点头，跟在你身旁。"]);
  assert.equal(session.snapshot.now, 5);
  assert.deepEqual(session.snapshot.views[FOLLOW_VIEW.id], {
    follower: "npc1",
    activities: { npc1: FOLLOWING_STATUS, npc2: "OfficeSlot" },
  } satisfies FollowView);
  assert.deepEqual(session.snapshot.views[NPC_ACTIVITY_VIEW.id], { npc1: FOLLOWING_STATUS });
  assert.equal(
    session.snapshot.choices.some((c) => c.id === followChoiceId("npc1")),
    false,
  );
  assert.deepEqual(
    session.snapshot.choices.find((c) => c.id === endFollowChoiceId("npc1")),
    { id: endFollowChoiceId("npc1"), label: END_FOLLOW_LABEL },
  );

  assert.deepEqual(act(session, "world.move.office"), ["来到了Office。"]);
  assert.deepEqual(session.snapshot.views[POSITIONS_VIEW.id], [
    { id: "npc1", name: "A", roomId: "office", roomName: "Office" },
    { id: "npc2", name: "B", roomId: "office", roomName: "Office" },
  ]);

  assert.deepEqual(act(session, "fixture.shared.npc1"), ["with:npc1"]);
  assert.equal(session.snapshot.now, 45);
  assert.deepEqual(session.snapshot.views[SCENE_VIEW.id], {
    roomId: "office",
    roomName: "Office",
    characters: [
      { id: "npc1", name: "A" },
      { id: "npc2", name: "B" },
    ],
  });

  assert.deepEqual(act(session, followChoiceId("npc2")), ["你邀请B同行，B点了点头，跟在你身旁。"]);
  assert.equal((session.snapshot.views[FOLLOW_VIEW.id] as FollowView).follower, "npc2");
  assert.deepEqual(act(session, "fixture.wait5"), ["A离开了Office。"]);
  assert.deepEqual(act(session, "world.move.hall"), ["来到了Hall。", "A离开了Hall。"]);
  assert.deepEqual(session.snapshot.views[POSITIONS_VIEW.id], [
    { id: "npc1", name: "A", roomId: "home", roomName: "Home" },
    { id: "npc2", name: "B", roomId: "hall", roomName: "Hall" },
  ]);

  assert.deepEqual(act(session, endFollowChoiceId("npc2")), ["你与B结束了同行。"]);
  assert.equal((session.snapshot.views[FOLLOW_VIEW.id] as FollowView).follower, null);
  assert.deepEqual(act(session, "fixture.wait5"), ["B离开了Hall。"]);
  assert.deepEqual(session.snapshot.views[POSITIONS_VIEW.id], [
    { id: "npc1", name: "A", roomId: "home", roomName: "Home" },
    { id: "npc2", name: "B", roomId: "office", roomName: "Office" },
  ]);
  session.verifyIndexes();
});

test("sleep separates the follower and saves preserve or upgrade follow state cleanly", () => {
  const storage = memoryStorage();
  const session = startFollow(storage);
  assert.equal(session.handle({ t: "new_game" }).status, 200);
  act(session, followChoiceId("npc1"));
  act(session, "world.move.office");
  assert.equal(session.handle({ t: "save", slot: "slot-1" }).status, 200);

  act(session, "fixture.wait5");
  assert.equal((session.snapshot.views[FOLLOW_VIEW.id] as FollowView).follower, "npc1");
  act(session, "fixture.sleep");
  assert.equal((session.snapshot.views[FOLLOW_VIEW.id] as FollowView).follower, null);
  assert.deepEqual(session.snapshot.views[POSITIONS_VIEW.id], [
    { id: "npc1", name: "A", roomId: "home", roomName: "Home" },
    { id: "npc2", name: "B", roomId: "office", roomName: "Office" },
  ]);

  assert.equal(session.handle({ t: "load", slot: "auto" }).status, 200);
  assert.equal((session.snapshot.views[FOLLOW_VIEW.id] as FollowView).follower, "npc1");
  assert.equal(session.handle({ t: "load", slot: "slot-1" }).status, 200);
  assert.equal((session.snapshot.views[FOLLOW_VIEW.id] as FollowView).follower, "npc1");
  act(session, "world.move.hall");
  assert.deepEqual(session.snapshot.views[POSITIONS_VIEW.id], [
    { id: "npc1", name: "A", roomId: "hall", roomName: "Hall" },
    { id: "npc2", name: "B", roomId: "office", roomName: "Office" },
  ]);

  const raw = storage.read("slot-1");
  assert.ok(raw);
  const parsed = JSON.parse(raw) as { state: { globals: Record<string, unknown> } };
  delete parsed.state.globals["schedule.follower"];
  storage.write("slot-2", JSON.stringify(parsed));
  assert.equal(session.handle({ t: "load", slot: "slot-2" }).status, 200);
  assert.equal((session.snapshot.views[FOLLOW_VIEW.id] as FollowView).follower, null);
  session.verifyIndexes();
});
