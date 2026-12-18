import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin, getDayClock } from "@erark/plugin-day-cycle";
import { ROOMS, worldPlugin } from "@erark/plugin-world";
import { ACTIONS, CLAMP_TIME_ELAPSE, createSession, INSTRUCTIONS, type Session } from "@erark/session";
import { STAMINA_ROOMS, STAMINA_VIEW, type StaminaRoomDef, type StaminaView, staminaPlugin } from "../index.ts";

function start(...rooms: StaminaRoomDef[]) {
  const fixture = definePlugin({
    id: "fixture",
    contributions: [
      contribute(ROOMS, "fixture.room", { id: "room", name: "Room", exits: [] }),
      ...rooms.map((room, i) => contribute(STAMINA_ROOMS, `fixture.room${i}`, room)),
      contribute(CLAMP_TIME_ELAPSE, "fixture.split", (_, from, to) => Math.min(from + 3, to)),
      contribute(ACTIONS, "fixture.step", { duration: () => 5, end: () => {} }),
      contribute(INSTRUCTIONS, "fixture.step", () => [{ id: "step", label: "step", action: "fixture.step" }]),
    ],
  });
  return createSession({ assembly: assemble([worldPlugin, dayCyclePlugin, staminaPlugin, fixture]) });
}

function status(session: Session) {
  return session.snapshot.views[STAMINA_VIEW.id] as StaminaView;
}

function act(session: Session, choice: string, count = 1) {
  for (let i = 0; i < count; i++) {
    const result = session.handle({ t: "act", rev: session.snapshot.rev, choice });
    assert.equal(result.status, 200, choice);
  }
}

function canSleep(session: Session) {
  return session.snapshot.choices.some((choice) => choice.id === "stamina.sleep");
}

test("stamina only offers actions for registered rooms and rejects invalid contributions", () => {
  const room = { roomId: "room", activities: ["work"] } as const;
  assert.throws(() => start({ ...room, roomId: "missing" }), /Unknown stamina room/);
  assert.throws(() => start(room, room), /Duplicate stamina room/);
  assert.throws(() => start({ ...room, activities: ["work", "work"] }), /Duplicate activity/);
  const session = start();
  assert.equal(
    session.snapshot.choices.some((c) => c.id.startsWith("stamina.")),
    false,
  );
  act(session, "day_cycle.wait");
  assert.equal(status(session).energy, 94);
});

test("awake time drains across split steps and reports fatigue thresholds and exhaustion once", () => {
  const session = start({ roomId: "room", activities: ["work", "sleep"] });
  act(session, "stamina.work", 3);
  act(session, "step", 4);
  assert.equal(session.snapshot.now, 200);
  assert.deepEqual(status(session), {
    energy: 60,
    maxEnergy: 100,
    level: "fresh",
    fatigueLabel: "精力充沛",
    sleepCount: 0,
  });
  act(session, "step");
  assert.equal(status(session).level, "tired");
  act(session, "stamina.work", 2);
  act(session, "step", 4);
  assert.equal(status(session).energy, 31);
  assert.equal(canSleep(session), false);
  act(session, "step");
  assert.equal(canSleep(session), true);
  act(session, "step", 5);
  assert.equal(status(session).energy, 25);
  assert.equal(status(session).fatigueLabel, "略显疲惫");
  act(session, "step");
  assert.equal(status(session).level, "exhausted");
  assert.equal(status(session).fatigueLabel, "精疲力竭");
  act(session, "stamina.work", 3);
  assert.equal(status(session).energy, 0);
  const notices = session.history.flatMap((p) => (p.kind === "story" ? (p.notice ?? []) : []));
  assert.equal(notices.filter((n) => n.text === "你已经精疲力竭，最好尽早回宿舍休息。").length, 1);
  act(session, "stamina.sleep");
  assert.equal(session.snapshot.now, 1440);
  assert.equal(status(session).energy, 100);
  assert.equal(status(session).sleepCount, 1);
});

test("rest and meals restore energy without drain, capped at full", () => {
  const session = start({ roomId: "room", activities: ["rest", "meal"] });
  act(session, "day_cycle.wait", 10);
  act(session, "stamina.rest");
  assert.equal(status(session).energy, 60);
  act(session, "stamina.meal");
  assert.equal(status(session).energy, 95);
  act(session, "stamina.meal");
  assert.equal(status(session).energy, 100);
  assert.equal(session.snapshot.now, 390);
  assert.equal(
    session.snapshot.choices.some((c) => c.id.startsWith("stamina.")),
    false,
  );
  assert.deepEqual(session.history.at(-1), {
    kind: "summary",
    now: 390,
    deltas: [
      {
        target: "player",
        targetName: "player",
        stat: "stamina.energy",
        label: "体力",
        before: 95,
        after: 100,
        delta: 5,
      },
    ],
  });
});

test("sleep opens at 19:00, closes at 05:00 and always ends at the next 07:00", () => {
  const session = start({ roomId: "room", activities: ["rest", "sleep"] });
  function passHours(hours: number) {
    for (let hour = 0; hour < hours; hour++) {
      act(session, "day_cycle.wait");
      act(session, "stamina.rest");
    }
  }
  passHours(11);
  act(session, "day_cycle.wait");
  assert.equal(canSleep(session), false);
  act(session, "stamina.rest");
  assert.equal(canSleep(session), true);
  act(session, "stamina.sleep");
  assert.equal(session.snapshot.now, 1440);

  passHours(18);
  assert.equal(getDayClock(session.snapshot.now).minuteOfDay, 60);
  act(session, "stamina.sleep");
  assert.equal(session.snapshot.now, 2880);
  assert.equal(status(session).sleepCount, 2);

  passHours(21);
  act(session, "day_cycle.wait");
  assert.equal(canSleep(session), true);
  act(session, "stamina.rest");
  assert.equal(canSleep(session), false);
});
