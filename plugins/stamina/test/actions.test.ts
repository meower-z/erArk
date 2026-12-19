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

test("all seven activities expose exact legacy titles, durations, energy rules and hunger halving", () => {
  const s = play();
  assert.equal(label(s, "training"), "战斗训练");
  assert.equal(label(s, "photography"), "摄影");
  assert.equal(label(s, "play_water"), "玩水");
  assert.equal(label(s, "rehearse_dance"), "排演舞剧");
  assert.equal(label(s, "play_arcade_game"), "玩街机游戏");
  assert.equal(label(s, "swimming"), "游泳");
  assert.equal(label(s, "play_house"), "过家家");

  // Combat training: 120 min, effort 2 (-48 energy), +2 maxEnergy
  const firstTrain = act(s, "stamina.training");
  assert.equal(s.snapshot.now, 120);
  assert.equal(status(s).energy, 52);
  assert.equal(status(s).maxEnergy, 102);
  assert.match(firstTrain, /你在木桩房.*累计完成 1 次战斗训练.*体力上限提升至 102/);

  // Second combat training on the same day drains remaining 48 energy without raising maxEnergy again
  act(s, "world.move.range");
  const secondTrain = act(s, "stamina.training");
  assert.equal(s.snapshot.now, 245);
  assert.equal(status(s).energy, 3);
  assert.equal(status(s).maxEnergy, 102);
  assert.match(secondTrain, /你在射击房.*累计完成 2 次战斗训练/);
  assert.doesNotMatch(secondTrain, /体力上限提升/);
  assert.equal(label(s, "training"), undefined);

  // Return to dummy room at 2 energy and hungry (satiety = 0): strenuous activities blocked, leisure halves recovery
  act(s, "world.move.dummy");
  assert.equal(status(s).energy, 2);
  assert.equal(status(s).satiety, 0);
  assert.equal(label(s, "training"), undefined);
  assert.equal(label(s, "swimming"), undefined);
  assert.equal(label(s, "exercise"), undefined);

  // Hungry recreation recovers half (+6, +7, +10, +6, +6) and advances legacy minutes (60 / 120)
  assert.match(act(s, "stamina.photography"), /相册进度 1\/4/);
  assert.equal(s.snapshot.now, 310);
  assert.equal(status(s).energy, 8);

  assert.match(act(s, "stamina.play_water"), /累计玩水 1 次/);
  assert.equal(s.snapshot.now, 370);
  assert.equal(status(s).energy, 15);

  // Now energy >= 12 unlocks swimming (60 min, -12 energy, +1 maxEnergy)
  assert.equal(label(s, "swimming"), "游泳");
  const firstSwim = act(s, "stamina.swimming");
  assert.equal(s.snapshot.now, 430);
  assert.equal(status(s).energy, 3);
  assert.equal(status(s).maxEnergy, 103);
  assert.match(firstSwim, /累计游泳 1 次.*体力上限提升至 103/);

  assert.match(act(s, "stamina.rehearse_dance"), /排演进度 1\/4/);
  assert.equal(s.snapshot.now, 550);
  assert.equal(status(s).energy, 13);

  // Eat to remove hunger, then arcade (+12) and play_house (+12) give full recovery
  act(s, "stamina.meal");
  assert.equal(status(s).energy, 48);
  assert.match(act(s, "stamina.play_arcade_game"), /街机纪录：第 1 阶段/);
  assert.equal(s.snapshot.now, 640);
  assert.equal(status(s).energy, 60);

  assert.match(act(s, "stamina.play_house"), /小剧场第 1 幕/);
  assert.equal(s.snapshot.now, 700);
  assert.equal(status(s).energy, 72);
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
  assert.equal(s.handle({ t: "new_game" }).status, 200);
  assert.equal(s.handle({ t: "save", slot: "slot-1" }).status, 200);

  // Advance dance rehearsal through 4 acts and into round 2
  assert.match(act(s, "stamina.rehearse_dance"), /第一幕.*排演进度 1\/4/);
  assert.match(act(s, "stamina.rehearse_dance"), /第二幕.*排演进度 2\/4/);
  assert.equal(s.handle({ t: "save", slot: "slot-2" }).status, 200);
  assert.match(act(s, "stamina.rehearse_dance"), /第三幕.*排演进度 3\/4/);
  assert.match(act(s, "stamina.rehearse_dance"), /排演进度 4\/4（已完成整场彩排）/);
  assert.match(act(s, "stamina.rehearse_dance"), /第 2 轮排演进度 1\/4/);

  // Advance arcade through top of leaderboard and winning streak
  assert.match(act(s, "stamina.play_arcade_game"), /街机纪录：第 1 阶段/);
  assert.match(act(s, "stamina.play_arcade_game"), /街机纪录：第 2 阶段/);
  assert.match(act(s, "stamina.play_arcade_game"), /街机纪录：第 3 阶段/);
  assert.match(act(s, "stamina.play_arcade_game"), /街机纪录：登顶榜首/);
  assert.match(act(s, "stamina.play_arcade_game"), /守住机台榜首.*榜首连胜第 2 次/);

  // Advance photography through a full roll into roll 2
  for (let i = 1; i <= 4; i++) act(s, "stamina.photography");
  assert.match(act(s, "stamina.photography"), /第 2 卷相册进度 1\/4/);

  // Load mid save: rehearsal resumes at act 3, arcade & photography reset cleanly
  assert.equal(s.handle({ t: "load", slot: "slot-2" }).status, 200);
  assert.match(act(s, "stamina.rehearse_dance"), /排演进度 3\/4/);
  assert.match(act(s, "stamina.play_arcade_game"), /街机纪录：第 1 阶段/);

  // Load baseline save (before any conditioning/progress keys existed) and continue into Day 2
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
