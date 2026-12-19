import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin, getDayClock } from "@erark/plugin-day-cycle";
import { CHARACTERS, PLAYER_START, ROOMS, worldPlugin } from "@erark/plugin-world";
import { ACTIONS, CLAMP_TIME_ELAPSE, createSession, DECIDE_NPC, INSTRUCTIONS, type Session } from "@erark/session";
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
  act(session, "day_cycle.wait", 6);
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
    satiety: 0,
    maxSatiety: 100,
    satietyLabel: "饥肠辘辘",
    level: "fresh",
    fatigueLabel: "精力充沛",
    sleepCount: 0,
    pendingWork: 1,
  });
  act(session, "step");
  assert.equal(status(session).level, "tired");
  act(session, "day_cycle.wait_1_hour", 2);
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
  act(session, "day_cycle.wait_1_hour", 3);
  assert.equal(status(session).energy, 0);
  const notices = session.history.flatMap((p) => (p.kind === "story" ? (p.notice ?? []) : []));
  assert.equal(notices.filter((n) => n.text === "你已经精疲力竭，最好尽早回宿舍休息。").length, 1);
  act(session, "stamina.sleep");
  assert.equal(session.snapshot.now, 1440);
  assert.equal(status(session).energy, 100);
  assert.equal(status(session).sleepCount, 1);
});

function label(session: Session, kind: string) {
  return session.snapshot.choices.find((choice) => choice.id === `stamina.${kind}`)?.label;
}

test("breakfast is available at full energy, then lunch, dinner and a late snack follow elapsed time", () => {
  const session = start({ roomId: "room", activities: ["meal", "sleep"] });
  assert.equal(status(session).satiety, 35);
  assert.equal(label(session, "meal"), "品尝美食");
  act(session, "stamina.meal");
  assert.equal(status(session).satiety, 100);
  assert.equal(label(session, "meal"), undefined);
  act(session, "day_cycle.wait_1_hour", 4);
  act(session, "day_cycle.wait", 6);
  assert.equal(status(session).satiety, 33);
  assert.equal(label(session, "meal"), "品尝美食");
  act(session, "stamina.meal");
  assert.equal(status(session).energy, 81);
  act(session, "day_cycle.wait_1_hour", 5);
  act(session, "day_cycle.wait", 6);
  assert.equal(label(session, "meal"), "品尝美食");
  act(session, "stamina.meal");
  act(session, "day_cycle.wait_1_hour", 4);
  assert.equal(label(session, "meal"), "品尝美食");
  act(session, "stamina.meal");
  assert.equal(status(session).energy, 37);
  assert.equal(status(session).satiety, 65);
  const meals = session.history.flatMap((p) => (p.kind === "story" ? (p.notice?.map((n) => n.text) ?? []) : []));
  assert.match(meals.join(""), /早餐.*午餐.*晚餐.*简餐/);
  assert.equal(label(session, "meal"), undefined);
  act(session, "stamina.sleep");
  assert.equal(session.snapshot.now, 1440);
  assert.equal(status(session).energy, 100);
  assert.equal(status(session).satiety, 35);
  assert.equal(label(session, "meal"), "品尝美食");
});

test("hunger follows elapsed minutes across short steps and returns after each meal", () => {
  const room = { roomId: "room", activities: ["meal", "work"] } as const;
  const short = start(room);
  const long = start(room);
  act(short, "step", 12);
  act(long, "stamina.work");
  assert.equal(status(short).satiety, 20);
  assert.deepEqual(status(short), { ...status(long), pendingWork: 4 });
  act(short, "stamina.meal");
  act(short, "stamina.work", 4);
  act(short, "day_cycle.wait_1_hour");
  assert.equal(status(short).satiety, 25);
  const warnings = short.history.flatMap((p) => (p.kind === "story" ? (p.notice ?? []) : []));
  assert.equal(warnings.filter((n) => n.text === "肚子有些饿了，该去吃点东西。").length, 2);
});

test("hunger warns once per crossing and reduces rest without blocking recovery", () => {
  const session = start({ roomId: "room", activities: ["rest", "meal"] });
  act(session, "day_cycle.wait_1_hour", 5);
  act(session, "stamina.rest");
  assert.equal(status(session).energy, 50);
  act(session, "stamina.meal");
  assert.equal(status(session).energy, 85);
  assert.equal(session.snapshot.now, 360);
  assert.equal(label(session, "meal"), undefined);
  act(session, "stamina.rest");
  assert.equal(status(session).energy, 100);
  assert.equal(label(session, "rest"), undefined);
  const notices = session.history.flatMap((p) => (p.kind === "story" ? (p.notice ?? []) : []));
  assert.equal(notices.filter((n) => n.text === "肚子有些饿了，该去吃点东西。").length, 1);
  assert.deepEqual(session.history.at(-1), {
    kind: "summary",
    now: 390,
    deltas: [
      {
        target: "player",
        targetName: "player",
        stat: "stamina.energy",
        label: "体力",
        before: 85,
        after: 100,
        delta: 15,
      },
    ],
  });
});

test("meal text follows the start time even if the meal crosses the breakfast cutoff", () => {
  const session = start({ roomId: "room", activities: ["meal"] });
  act(session, "day_cycle.wait_1_hour", 2);
  act(session, "day_cycle.wait", 6);
  act(session, "step", 5);
  assert.equal(label(session, "meal"), "品尝美食");
  act(session, "stamina.meal");
  const story = session.history.at(-2);
  assert.ok(story?.kind === "story" && story.notice?.[0]?.text.includes("早餐"));
  assert.equal(status(session).energy, 100);
});

test("facility actions cost time and cannot be repeated at full capacity", () => {
  const session = start({ roomId: "room", activities: ["cook", "coffee", "shower", "work"] });
  assert.equal(label(session, "coffee"), undefined);
  assert.equal(label(session, "shower"), undefined);
  act(session, "stamina.work", 4);
  act(session, "stamina.cook");
  assert.equal(session.snapshot.now, 285);
  assert.equal(status(session).energy, 97);
  assert.equal(status(session).satiety, 100);
  assert.equal(label(session, "cook"), undefined);
  act(session, "day_cycle.wait_1_hour", 2);
  act(session, "stamina.coffee");
  assert.equal(session.snapshot.now, 415);
  assert.equal(status(session).energy, 81);
  act(session, "stamina.shower");
  assert.equal(session.snapshot.now, 435);
  assert.equal(status(session).energy, 96);
  act(session, "stamina.shower");
  assert.equal(status(session).energy, 100);
  assert.equal(label(session, "coffee"), undefined);
  assert.equal(label(session, "shower"), undefined);
});

test("sleep opens at 19:00, closes at 05:00 and always ends at the next 07:00", () => {
  const session = start({ roomId: "room", activities: ["rest", "sleep"] });
  function passHours(hours: number) {
    for (let hour = 0; hour < hours; hour++) {
      act(session, "day_cycle.wait", 6);
      act(session, "stamina.rest");
    }
  }
  passHours(11);
  act(session, "day_cycle.wait", 6);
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
  act(session, "day_cycle.wait", 6);
  assert.equal(canSleep(session), true);
  act(session, "stamina.rest");
  assert.equal(canSleep(session), false);
});

test("midnight carries over unfinished work only once, caps the backlog, and leaves exhausted players free to rest", () => {
  const session = start({ roomId: "room", activities: ["work", "sleep", "rest"] });
  assert.equal(status(session).pendingWork, 4);
  act(session, "stamina.work");
  act(session, "day_cycle.wait_1_hour", 15);
  act(session, "day_cycle.wait", 6);
  assert.equal(status(session).pendingWork, 3);
  assert.equal(status(session).energy, 0);
  assert.equal(label(session, "work"), undefined);
  act(session, "day_cycle.wait", 6);
  assert.equal(status(session).pendingWork, 7);
  act(session, "stamina.sleep");
  assert.equal(status(session).pendingWork, 7);
  assert.ok(label(session, "work"));
  act(session, "day_cycle.wait_1_hour", 12);
  act(session, "stamina.sleep");
  assert.equal(status(session).pendingWork, 8);
});

test("finishing the last task clears the work command until the next day", () => {
  const session = start({ roomId: "room", activities: ["work"] });
  act(session, "stamina.work", 4);
  assert.equal(status(session).pendingWork, 0);
  assert.equal(label(session, "work"), undefined);
  assert.ok(session.history.some((p) => p.kind === "story" && p.notice?.some((n) => n.text.includes("全部清空"))));
  act(session, "day_cycle.wait_1_hour", 13);
  assert.equal(status(session).pendingWork, 4);
});

test("a companion who leaves and returns cannot stand in for an uninterrupted work session or meal", () => {
  const fixture = definePlugin({
    id: "fixture",
    contributions: [
      contribute(ROOMS, "fixture.room", { id: "room", name: "Room", exits: [["hall", 5]] }),
      contribute(ROOMS, "fixture.hall", { id: "hall", name: "Hall", exits: [["room", 5]] }),
      contribute(STAMINA_ROOMS, "fixture.room", { roomId: "room", activities: ["work", "meal"] }),
      contribute(CHARACTERS, "fixture.a", { id: "a", name: "A", startRoom: "room" }),
      contribute(CHARACTERS, "fixture.b", { id: "b", name: "B", startRoom: "room" }),
      contribute(ACTIONS, "fixture.pause", { duration: () => 5, end: () => {} }),
      contribute(DECIDE_NPC, "fixture.walk", (v, actor) => {
        if (actor !== "a" || v.clock >= 15) return null;
        if (v.clock === 0) return { action: "fixture.pause" };
        return { action: "world.move", args: { to: v.clock === 5 ? "hall" : "room" } };
      }),
    ],
  });
  const assembly = assemble([worldPlugin, dayCyclePlugin, staminaPlugin, fixture]);
  const work = createSession({ assembly });
  act(work, "stamina.work.a");
  assert.equal(status(work).pendingWork, 3);
  assert.match(JSON.stringify(work.history), /A中途离开/);
  act(work, "stamina.work.a");
  assert.equal(status(work).pendingWork, 1);
  act(work, "stamina.work.b");
  assert.equal(status(work).pendingWork, 0);
  assert.match(JSON.stringify(work.history), /在B的配合下/);
  const meal = createSession({ assembly });
  act(meal, "stamina.meal.a");
  assert.equal(status(meal).satiety, 100);
  assert.match(JSON.stringify(meal.history), /A中途先行离开/);
});

test("the counter takes the entire bag, runs out and restocks after midnight", () => {
  const session = start({ roomId: "room", activities: ["counter", "meal"] });
  assert.equal(label(session, "food_bag"), undefined);
  assert.equal(label(session, "fridge"), undefined);
  act(session, "stamina.buy_food", 3);
  assert.equal(label(session, "buy_food"), undefined);
  assert.equal(label(session, "meal"), "品尝美食");
  act(session, "stamina.put_food");
  assert.equal(label(session, "food_bag"), undefined);
  assert.equal(label(session, "put_food"), undefined);
  act(session, "stamina.buy_food", 3);
  assert.equal(session.snapshot.now, 0);
  act(session, "day_cycle.wait_1_hour", 17);
  assert.equal(label(session, "buy_food"), "购买食物");
  act(session, "stamina.buy_food");
  act(session, "stamina.food_bag");
  const story = session.history.at(-1);
  assert.ok(story?.kind === "story" && story.notice?.[0]?.text.includes("4份"));
});

test("cooking packs a spare portion, which can feed the Doctor once when hungry again", () => {
  const session = start({ roomId: "room", activities: ["cook", "fridge"] });
  act(session, "stamina.cook");
  assert.equal(label(session, "food_bag"), "食物背包");
  assert.equal(label(session, "eat"), undefined);
  assert.equal(label(session, "fridge"), "查看冰箱");
  assert.equal(label(session, "store_food"), "放入正常食物");
  assert.equal(label(session, "take_food"), undefined);
  act(session, "stamina.store_food");
  assert.equal(label(session, "food_bag"), undefined);
  assert.equal(label(session, "store_food"), undefined);
  assert.equal(label(session, "take_food"), "带走");
  act(session, "stamina.take_food");
  act(session, "day_cycle.wait_1_hour", 5);
  assert.equal(label(session, "eat"), "食用");
  act(session, "stamina.eat");
  assert.equal(session.snapshot.now, 375);
  assert.equal(status(session).energy, 75);
  assert.equal(status(session).satiety, 100);
  assert.equal(label(session, "food_bag"), undefined);
  assert.equal(label(session, "fridge"), undefined);
  assert.equal(label(session, "take_food"), undefined);
  assert.equal(label(session, "store_food"), undefined);
});

test("opening food bag or fridge records no persistent open state and carries the selected companion", () => {
  const fixture = definePlugin({
    id: "fixture",
    requires: [worldPlugin, staminaPlugin],
    contributions: [
      contribute(ROOMS, "fixture.room", { id: "room", name: "厨房", exits: [] }),
      contribute(PLAYER_START, "fixture.start", { name: "博士", startRoom: "room" }),
      contribute(CHARACTERS, "fixture.a", { id: "a", name: "A", startRoom: "room" }),
      contribute(STAMINA_ROOMS, "fixture.stamina", { roomId: "room", activities: ["counter", "fridge"] }),
    ],
  });
  const saved = new Map<string, string>();
  const saveStorage = {
    read: (slot: string) => saved.get(slot) ?? null,
    write: (slot: string, content: string) => void saved.set(slot, content),
    delete: (slot: string) => saved.delete(slot),
  };
  const session = createSession({
    assembly: assemble([worldPlugin, dayCyclePlugin, staminaPlugin, fixture]),
    saveStorage,
  });
  assert.equal(session.handle({ t: "new_game" }).status, 200);
  act(session, "stamina.buy_food");
  assert.equal(session.handle({ t: "save", slot: "slot-1" }).status, 200);
  act(session, "stamina.food_bag.a");
  const bagPacket = session.history.at(-1);
  assert.ok(
    bagPacket?.kind === "story" && bagPacket.facts.action === "stamina.food_bag" && bagPacket.facts.target === "a",
  );
  act(session, "stamina.fridge");
  assert.equal(session.handle({ t: "save", slot: "slot-2" }).status, 200);
  const s1 = JSON.parse(saved.get("slot-1") ?? "{}") as { state: { globals: Record<string, unknown> } };
  const s2 = JSON.parse(saved.get("slot-2") ?? "{}") as { state: { globals: Record<string, unknown> } };
  assert.deepEqual(s2.state.globals, s1.state.globals);
  assert.deepEqual(
    Object.keys(s2.state.globals).filter((key) => key.startsWith("stamina.")),
    ["stamina.food"],
  );
});

test("hunger and exhaustion warnings carry their own alert action ids instead of the triggering action", () => {
  const session = start({ roomId: "room", activities: ["exercise", "work"] });
  act(session, "day_cycle.wait", 4);
  const exercise = session.handle({ t: "act", rev: session.snapshot.rev, choice: "stamina.exercise" });
  assert.equal(exercise.status, 200);
  const hungerPacket = exercise.frame.packets.find(
    (p) => p.kind === "story" && p.notice?.some((n) => n.text === "肚子有些饿了，该去吃点东西。"),
  );
  assert.ok(hungerPacket?.kind === "story");
  assert.equal(hungerPacket.facts.action, "stamina.hunger");
  assert.equal(hungerPacket.facts.target, undefined);

  act(session, "day_cycle.wait_1_hour", 6);
  act(session, "day_cycle.wait", 2);
  const work = session.handle({ t: "act", rev: session.snapshot.rev, choice: "stamina.work" });
  assert.equal(work.status, 200);
  assert.equal(status(session).energy, 0);
  const exhaustionPacket = work.frame.packets.find(
    (p) => p.kind === "story" && p.notice?.some((n) => n.text === "你已经精疲力竭，最好尽早回宿舍休息。"),
  );
  assert.ok(exhaustionPacket?.kind === "story");
  assert.equal(exhaustionPacket.facts.action, "stamina.exhaustion");
  assert.equal(exhaustionPacket.facts.target, undefined);
});
