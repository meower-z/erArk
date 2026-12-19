import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import {
  CHARACTERS,
  DOOR_VIEW,
  type DoorView,
  LOCK_DOOR_ACTION,
  lockDoor,
  POSITIONS_VIEW,
  ROOMS,
  SCENE_VIEW,
  type SceneView,
  UNLOCK_DOOR_ACTION,
  worldPlugin,
} from "@erark/plugin-world";
import { ACTIONS, createSession, INSTRUCTIONS, type Session } from "@erark/session";
import { FOLLOW_VIEW, type FollowView, followChoiceId, SCHEDULES, schedulePlugin } from "../index.ts";

function act(session: Session, choice: string) {
  const result = session.handle({ t: "act", rev: session.snapshot.rev, choice });
  assert.equal(result.status, 200, `choice ${choice}`);
  return result.frame.packets.flatMap((packet) =>
    packet.kind === "story" ? (packet.notice ?? []).map(({ text }) => text) : [],
  );
}

function sceneOf(session: Session): SceneView {
  return session.snapshot.views[SCENE_VIEW.id] as SceneView;
}

function doorOf(session: Session): DoorView {
  return session.snapshot.views[DOOR_VIEW.id] as DoorView;
}

function makeScheduleDoorFixture() {
  const fixture = definePlugin({
    id: "sched_door",
    requires: [worldPlugin, dayCyclePlugin, schedulePlugin],
    contributions: [
      contribute(ROOMS, "sched_door.office", {
        id: "office",
        name: "办公室",
        exits: [["corridor", 1]],
        door: "room",
        owner: "player",
      }),
      contribute(ROOMS, "sched_door.corridor", {
        id: "corridor",
        name: "走廊",
        exits: [
          ["office", 1],
          ["kitchen", 1],
          ["lounge", 1],
          ["detour", 2],
        ],
      }),
      contribute(ROOMS, "sched_door.kitchen", {
        id: "kitchen",
        name: "厨房",
        exits: [
          ["corridor", 1],
          ["pantry", 1],
        ],
        door: "room",
      }),
      contribute(ROOMS, "sched_door.detour", {
        id: "detour",
        name: "侧廊",
        exits: [
          ["corridor", 2],
          ["pantry", 2],
        ],
      }),
      contribute(ROOMS, "sched_door.pantry", {
        id: "pantry",
        name: "茶水间",
        exits: [
          ["kitchen", 1],
          ["detour", 2],
        ],
        door: "room",
      }),
      contribute(ROOMS, "sched_door.lounge", {
        id: "lounge",
        name: "休息室",
        exits: [["corridor", 1]],
        door: "cubicle",
      }),
      contribute(CHARACTERS, "sched_door.visitor", { id: "visitor", name: "访客", startRoom: "pantry" }),
      contribute(CHARACTERS, "sched_door.insider", { id: "insider", name: "值班员", startRoom: "office" }),
      contribute(SCHEDULES, "sched_door.visitor", {
        characterId: "visitor",
        days: [
          [
            { from: 420, to: 440, room: "office", label: "报到" },
            { from: 440, to: 460, room: "lounge", label: "休息" },
            { from: 460, to: 1440, room: "pantry", label: "整理" },
          ],
        ],
      }),
      contribute(SCHEDULES, "sched_door.insider", {
        characterId: "insider",
        days: [
          [
            { from: 420, to: 430, room: "office", label: "值班" },
            { from: 430, to: 1440, room: "lounge", label: "换班" },
          ],
        ],
      }),
      contribute(ACTIONS, "sched_door.close_lounge", {
        duration: () => 1,
        end: (w, _actor, _activity, assembly) => {
          lockDoor(w, assembly, "lounge");
        },
      }),
      contribute(INSTRUCTIONS, "sched_door.close_lounge", () => [
        { id: "sched_door.close_lounge", label: "关闭休息室隔间", action: "sched_door.close_lounge" },
      ]),
    ],
  });
  return createSession({ assembly: assemble([worldPlugin, dayCyclePlugin, schedulePlugin, fixture]) });
}

test("locked whole-room door keeps scheduled outsiders waiting outside without crashing, allows insiders to leave, and lets outsiders enter once unlocked", () => {
  const session = makeScheduleDoorFixture();
  assert.equal(sceneOf(session).roomId, "office");

  // Lock office immediately at 07:00 (t=0 -> t=1)
  assert.deepEqual(act(session, LOCK_DOOR_ACTION), ["你锁上了办公室的内侧门锁。"]);
  assert.equal(doorOf(session).state, "room");

  // Wait 5 minutes (07:01 -> 07:06): visitor travels pantry -> kitchen -> corridor (2 min) and stops outside locked office
  act(session, "day_cycle.wait");
  assert.equal(
    sceneOf(session).characters.some((c) => c.id === "visitor"),
    false,
  );
  assert.equal(
    (session.snapshot.views[POSITIONS_VIEW.id] as readonly { id: string; roomId: string }[]).find(
      (p) => p.id === "visitor",
    )?.roomId,
    "corridor",
  );
  assert.equal(session.crashed, false);

  // At 07:10 (t=10), insider's schedule ends in office and moves to lounge: lock MUST NOT block insider from leaving!
  const notices = act(session, "day_cycle.wait"); // 07:06 -> 07:11
  assert.ok(notices.includes("值班员离开了办公室。"));
  assert.equal(
    sceneOf(session).characters.some((c) => c.id === "insider"),
    false,
  );
  // Insider opening the door from inside unlocks office, so visitor outside in corridor enters next
  assert.equal(doorOf(session).state, "open");
  act(session, "day_cycle.wait"); // 07:11 -> 07:16
  assert.equal(
    sceneOf(session).characters.some((c) => c.id === "visitor"),
    true,
  );
  session.verifyIndexes();
});

test("locking a room mid-turn interrupts an NPC currently walking through the doorway", () => {
  const session = makeScheduleDoorFixture();
  // Walk visitor into corridor first? At t=0 visitor starts pantry -> kitchen (t=0..1), then kitchen -> corridor (t=1..2), then corridor -> office (t=2..3).
  // Use lock + unlock + lock right when visitor starts corridor -> office!
  act(session, LOCK_DOOR_ACTION); // t=0..1, visitor moves pantry->kitchen
  act(session, UNLOCK_DOOR_ACTION); // t=1..2, visitor moves kitchen->corridor
  // Now at t=2, visitor is in corridor and next turn will start corridor->office (t=2..3) at the same time player locks office (t=2..3)!
  const notices = act(session, LOCK_DOOR_ACTION);
  assert.deepEqual(notices, ["你锁上了办公室的内侧门锁。"]);
  assert.equal(doorOf(session).state, "room");
  assert.equal(
    sceneOf(session).characters.some((c) => c.id === "visitor"),
    false,
  );
  assert.equal(
    (session.snapshot.views[POSITIONS_VIEW.id] as readonly { id: string; roomId: string }[]).find(
      (p) => p.id === "visitor",
    )?.roomId,
    "corridor",
  );
  session.verifyIndexes();
});

test("a closed cubicle does not block scheduled NPCs from entering the room", () => {
  const session = makeScheduleDoorFixture();
  // Move to lounge and wait until visitor's lounge slot (07:20 = t=20)
  act(session, "world.move.corridor");
  act(session, "world.move.lounge");
  act(session, "sched_door.close_lounge");
  assert.equal(doorOf(session).state, "cubicle");
  assert.equal(
    session.snapshot.choices.some((c) => c.id === LOCK_DOOR_ACTION || c.id === UNLOCK_DOOR_ACTION),
    false,
  );

  // Wait 25 minutes -> visitor arrives in lounge even while cubicle is closed
  for (let i = 0; i < 5; i++) act(session, "day_cycle.wait");
  assert.equal(
    sceneOf(session).characters.some((c) => c.id === "visitor"),
    true,
  );
  session.verifyIndexes();
});

test("locking a room with a companion still lets them leave together and unlocks the room for re-entry", () => {
  const session = makeScheduleDoorFixture();
  act(session, followChoiceId("insider"));
  assert.equal((session.snapshot.views[FOLLOW_VIEW.id] as FollowView).follower, "insider");
  act(session, LOCK_DOOR_ACTION);
  assert.equal(doorOf(session).state, "room");

  act(session, "world.move.corridor");
  assert.equal(sceneOf(session).roomId, "corridor");
  assert.equal(
    sceneOf(session).characters.some((c) => c.id === "insider"),
    true,
  );
  assert.equal(doorOf(session).blockedRooms.includes("office"), false);

  act(session, "world.move.office");
  assert.equal(sceneOf(session).roomId, "office");
  assert.equal(doorOf(session).state, "open");
  assert.equal(
    sceneOf(session).characters.some((c) => c.id === "insider"),
    true,
  );
  session.verifyIndexes();
});

test("scheduled NPC detours around a locked intermediate room instead of getting stuck or crashing", () => {
  const session = makeScheduleDoorFixture();
  // Move player to kitchen (shortcut between pantry and corridor) and lock kitchen before visitor leaves pantry
  act(session, "world.move.corridor"); // t=0..1, visitor moves pantry -> kitchen (already arriving at kitchen at t=1!)
  // Start fresh where player starts in kitchen directly so kitchen is locked before visitor leaves pantry
  const fixture = definePlugin({
    id: "detour_door",
    requires: [worldPlugin, dayCyclePlugin, schedulePlugin],
    contributions: [
      contribute(ROOMS, "detour_door.kitchen", {
        id: "kitchen",
        name: "厨房",
        exits: [
          ["corridor", 1],
          ["pantry", 1],
        ],
        door: "room",
      }),
      contribute(ROOMS, "detour_door.corridor", {
        id: "corridor",
        name: "走廊",
        exits: [
          ["kitchen", 1],
          ["detour", 2],
        ],
      }),
      contribute(ROOMS, "detour_door.detour", {
        id: "detour",
        name: "侧廊",
        exits: [
          ["corridor", 2],
          ["pantry", 2],
        ],
      }),
      contribute(ROOMS, "detour_door.pantry", {
        id: "pantry",
        name: "茶水间",
        exits: [
          ["kitchen", 1],
          ["detour", 2],
        ],
        door: "room",
      }),
      contribute(CHARACTERS, "detour_door.visitor", { id: "visitor", name: "访客", startRoom: "pantry" }),
      contribute(SCHEDULES, "detour_door.visitor", {
        characterId: "visitor",
        days: [[{ from: 420, to: 480, room: "corridor", label: "巡检" }]],
      }),
    ],
  });
  const s = createSession({ assembly: assemble([worldPlugin, dayCyclePlugin, schedulePlugin, fixture]) });
  assert.equal(sceneOf(s).roomId, "kitchen");
  // Lock kitchen at t=0..1 -> interrupts visitor's pantry->kitchen attempt at t=1!
  act(s, LOCK_DOOR_ACTION);
  assert.equal(doorOf(s).state, "room");
  // Wait 5 min -> visitor detours pantry -> detour -> corridor (4 min) without entering locked kitchen!
  act(s, "day_cycle.wait");
  assert.equal(
    (s.snapshot.views[POSITIONS_VIEW.id] as readonly { id: string; roomId: string }[]).find((p) => p.id === "visitor")
      ?.roomId,
    "corridor",
  );
  assert.equal(sceneOf(s).characters.length, 0);
  assert.equal(s.crashed, false);
  s.verifyIndexes();
  session.verifyIndexes();
});
