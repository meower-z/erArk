import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import { FAVORABILITY_VIEW, favorabilityPlugin } from "@erark/plugin-favorability";
import { CHARACTERS, ROOMS, worldPlugin } from "@erark/plugin-world";
import { ACTIONS, createSession, DECIDE_NPC, type Session } from "@erark/session";
import { STAMINA_ROOMS, STAMINA_VIEW, type StaminaView, staminaPlugin } from "../index.ts";

function memorySaves() {
  const slots = new Map<string, string>();
  const storage = {
    read: (slot: string) => slots.get(slot) ?? null,
    write: (slot: string, content: string) => void slots.set(slot, content),
    delete: (slot: string) => slots.delete(slot),
  };
  return { slots, storage };
}

function play({
  leave = false,
  saveStorage,
}: {
  leave?: boolean;
  saveStorage?: ReturnType<typeof memorySaves>["storage"];
} = {}) {
  const fixture = definePlugin({
    id: "fixture",
    contributions: [
      contribute(ROOMS, "fixture.dummy", { id: "dummy", name: "木桩房", exits: [["range", 5]] }),
      contribute(ROOMS, "fixture.range", { id: "range", name: "射击房", exits: [["dummy", 5]] }),
      contribute(STAMINA_ROOMS, "fixture.dummy", {
        roomId: "dummy",
        activities: [
          "training",
          "swimming",
          "photography",
          "play_water",
          "rehearse_dance",
          "play_arcade_game",
          "play_house",
          "exercise",
          "meal",
          "rest",
          "sleep",
        ],
      }),
      contribute(STAMINA_ROOMS, "fixture.range", { roomId: "range", activities: ["training"] }),
      ...["a", "b"].map((id) => contribute(CHARACTERS, `fixture.${id}`, { id, name: id, startRoom: "dummy" })),
      contribute(ACTIONS, "fixture.pause", { duration: () => 5, end: () => {} }),
      contribute(DECIDE_NPC, "fixture.leave", (r, actor) => {
        if (!leave || actor !== "a" || r.clock >= 15) return null;
        if (r.clock === 0) return { action: "fixture.pause" };
        return { action: "world.move", args: { to: r.clock === 5 ? "range" : "dummy" } };
      }),
    ],
  });
  const assembly = assemble([worldPlugin, dayCyclePlugin, staminaPlugin, favorabilityPlugin, fixture]);
  return createSession({ assembly, ...(saveStorage && { saveStorage }) });
}

function act(session: Session, choice: string, times = 1) {
  let packets = "";
  for (let i = 0; i < times; i++) {
    const res = session.handle({ t: "act", rev: session.snapshot.rev, choice });
    assert.equal(res.status, 200, choice);
    packets = JSON.stringify(res.frame.packets);
  }
  return packets;
}

function status(session: Session) {
  return session.snapshot.views[STAMINA_VIEW.id] as StaminaView;
}

function label(session: Session, kind: string) {
  return session.snapshot.choices.find((choice) => choice.id === `stamina.${kind}`)?.label;
}

test("all seven activities expose exact legacy titles, durations, stamina drain and fatigue gates", () => {
  const s = play();
  const seven = [
    "training",
    "photography",
    "play_water",
    "rehearse_dance",
    "play_arcade_game",
    "swimming",
    "play_house",
  ] as const;
  assert.equal(label(s, "training"), "战斗训练");
  assert.equal(label(s, "photography"), "摄影");
  assert.equal(label(s, "play_water"), "玩水");
  assert.equal(label(s, "rehearse_dance"), "排演舞剧");
  assert.equal(label(s, "play_arcade_game"), "玩街机游戏");
  assert.equal(label(s, "swimming"), "游泳");
  assert.equal(label(s, "play_house"), "过家家");

  const firstTrain = act(s, "stamina.training");
  assert.equal(s.snapshot.now, 120);
  assert.equal(status(s).energy, 52);
  assert.equal(status(s).maxEnergy, 102);
  assert.match(firstTrain, /你在木桩房.*累计完成 1 次战斗训练.*体力上限提升至 102/);

  act(s, "world.move.range");
  const secondTrain = act(s, "stamina.training");
  assert.equal(s.snapshot.now, 245);
  assert.equal(status(s).energy, 3);
  assert.equal(status(s).maxEnergy, 102);
  assert.match(secondTrain, /你在射击房.*累计完成 2 次战斗训练/);
  assert.doesNotMatch(secondTrain, /体力上限提升/);
  assert.equal(label(s, "training"), undefined);

  act(s, "world.move.dummy");
  act(s, "day_cycle.wait", 2);
  assert.equal(status(s).energy, 0);
  assert.equal(status(s).satiety, 0);
  for (const kind of seven) assert.equal(label(s, kind), undefined, `${kind} at 0 energy`);
  assert.equal(label(s, "exercise"), undefined);

  act(s, "stamina.rest");
  assert.equal(status(s).energy, 10);
  for (const kind of seven) assert.equal(label(s, kind), undefined, `${kind} at 10 energy`);

  act(s, "stamina.rest");
  assert.equal(status(s).energy, 20);
  assert.equal(label(s, "training"), undefined);
  assert.equal(label(s, "rehearse_dance"), undefined);
  assert.equal(label(s, "photography"), "摄影");
  assert.equal(label(s, "play_water"), "玩水");
  assert.equal(label(s, "play_arcade_game"), "玩街机游戏");
  assert.equal(label(s, "swimming"), "游泳");
  assert.equal(label(s, "play_house"), "过家家");

  assert.match(act(s, "stamina.photography"), /相册进度 1\/4/);
  assert.equal(s.snapshot.now, 380);
  assert.equal(status(s).energy, 8);
  for (const kind of seven) assert.equal(label(s, kind), undefined, `${kind} at 8 energy`);

  act(s, "stamina.meal");
  assert.equal(s.snapshot.now, 410);
  assert.equal(status(s).energy, 43);
  assert.equal(label(s, "training"), undefined);
  assert.equal(label(s, "rehearse_dance"), "排演舞剧");

  assert.match(act(s, "stamina.rehearse_dance"), /排演进度 1\/4/);
  assert.equal(s.snapshot.now, 530);
  assert.equal(status(s).energy, 19);
  assert.equal(label(s, "rehearse_dance"), undefined);

  assert.match(act(s, "stamina.play_water"), /累计玩水 1 次/);
  assert.equal(s.snapshot.now, 590);
  assert.equal(status(s).energy, 7);

  act(s, "stamina.rest", 2);
  assert.equal(status(s).energy, 47);
  const firstSwim = act(s, "stamina.swimming");
  assert.equal(s.snapshot.now, 710);
  assert.equal(status(s).energy, 35);
  assert.equal(status(s).maxEnergy, 103);
  assert.match(firstSwim, /累计游泳 1 次.*体力上限提升至 103/);

  assert.match(act(s, "stamina.play_arcade_game"), /街机纪录：第 1 阶段/);
  assert.equal(s.snapshot.now, 770);
  assert.equal(status(s).energy, 23);

  assert.match(act(s, "stamina.play_house"), /小剧场第 1 幕/);
  assert.equal(s.snapshot.now, 830);
  assert.equal(status(s).energy, 11);
  for (const kind of seven) assert.equal(label(s, kind), undefined, `${kind} at 11 energy`);
});

test("combat training, swimming and gym exercise stack conditioning caps independently across days", () => {
  const s = play();
  for (let day = 1; day <= 12; day++) {
    act(s, "stamina.training");
    act(s, "stamina.swimming");
    act(s, "stamina.exercise");
    act(s, "stamina.meal");
    act(s, "day_cycle.wait_1_hour", 9);
    act(s, "stamina.sleep");
    assert.equal(status(s).energy, status(s).maxEnergy);
  }
  // Base 100 + exercise(10) + training(10) + swimming(5) = 125
  assert.equal(status(s).maxEnergy, 125);
  const capped = act(s, "stamina.training");
  assert.doesNotMatch(capped, /体力上限提升/);
});

test("activity progressions persist across days and saves and cycle cleanly", () => {
  const { storage } = memorySaves();
  const s = play({ saveStorage: storage });
  const topUp = (needed: number) => {
    while (status(s).energy < needed) {
      if (label(s, "meal")) act(s, "stamina.meal");
      else if (label(s, "sleep")) act(s, "stamina.sleep");
      else act(s, "stamina.rest");
    }
  };
  assert.equal(s.handle({ t: "new_game" }).status, 200);
  assert.equal(s.handle({ t: "save", slot: "slot-1" }).status, 200);

  assert.match(act(s, "stamina.rehearse_dance"), /第一幕.*排演进度 1\/4/);
  assert.match(act(s, "stamina.rehearse_dance"), /第二幕.*排演进度 2\/4/);
  assert.equal(s.handle({ t: "save", slot: "slot-2" }).status, 200);
  topUp(24);
  assert.match(act(s, "stamina.rehearse_dance"), /第三幕.*排演进度 3\/4/);
  topUp(24);
  assert.match(act(s, "stamina.rehearse_dance"), /排演进度 4\/4（已完成整场彩排）/);
  topUp(24);
  assert.match(act(s, "stamina.rehearse_dance"), /第 2 轮排演进度 1\/4/);

  for (const pattern of [
    /街机纪录：第 1 阶段/,
    /街机纪录：第 2 阶段/,
    /街机纪录：第 3 阶段/,
    /街机纪录：登顶榜首/,
    /守住机台榜首.*榜首连胜第 2 次/,
  ]) {
    topUp(12);
    assert.match(act(s, "stamina.play_arcade_game"), pattern);
  }

  for (let i = 1; i <= 4; i++) {
    topUp(12);
    act(s, "stamina.photography");
  }
  topUp(12);
  assert.match(act(s, "stamina.photography"), /第 2 卷相册进度 1\/4/);

  assert.equal(s.handle({ t: "load", slot: "slot-2" }).status, 200);
  assert.match(act(s, "stamina.rehearse_dance"), /排演进度 3\/4/);
  assert.match(act(s, "stamina.play_arcade_game"), /街机纪录：第 1 阶段/);

  assert.equal(s.handle({ t: "load", slot: "slot-1" }).status, 200);
  assert.equal(status(s).maxEnergy, 100);
  act(s, "stamina.training");
  assert.equal(status(s).maxEnergy, 102);
  act(s, "day_cycle.wait_1_hour", 10);
  act(s, "stamina.sleep");
  assert.equal(status(s).energy, 102);
  assert.match(act(s, "stamina.training"), /累计完成 2 次战斗训练.*体力上限提升至 104/);
});

test("companions gain favor once per day only when uninterrupted, while departing early keeps Doctor progress", () => {
  const s = play({ leave: true });
  const interrupted = act(s, "stamina.training.a");
  assert.match(interrupted, /a中途有事先行离开，你独自在木桩房完成了剩余的战斗训练/);
  assert.match(interrupted, /累计完成 1 次战斗训练.*体力上限提升至 102/);
  const scores = () => s.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>;
  assert.deepEqual({ ...scores() }, { a: 0, b: 0 });

  const shared = act(s, "stamina.play_arcade_game.b");
  assert.match(shared, /你和b并排投币合作闯关.*街机纪录：第 1 阶段/);
  assert.deepEqual({ ...scores() }, { a: 0, b: 1 });

  // Second shared activity with b on the same day does not double-count favorability
  act(s, "stamina.play_house.b");
  assert.deepEqual({ ...scores() }, { a: 0, b: 1 });

  // Next day resets shared favorability cooldown
  act(s, "day_cycle.wait_1_hour", 9);
  act(s, "stamina.sleep");
  act(s, "stamina.photography.b");
  assert.deepEqual({ ...scores() }, { a: 0, b: 2 });
});
