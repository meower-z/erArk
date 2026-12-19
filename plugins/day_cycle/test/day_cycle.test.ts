import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { globalField } from "@erark/kernel";
import { CHARACTERS, PLAYER_START, ROOMS, worldPlugin } from "@erark/plugin-world";
import type { SaveSlot } from "@erark/protocol";
import { ACTIONS, createSession, FIELDS, INSTRUCTIONS, NEW_GAME, type SlotStorage } from "@erark/session";
import {
  DAY_CLOCK_VIEW,
  DIARY_COMMAND,
  DIARY_LABEL,
  DIARY_ROOMS,
  DIARY_VIEW,
  type DiaryView,
  dayCyclePlugin,
  diaryExportFilename,
  formatDayClock,
  formatDiaryExport,
  getDayClock,
} from "../index.ts";

function memorySaves(): SlotStorage {
  const slots = new Map<SaveSlot, string>();
  return {
    read: (slot) => slots.get(slot) ?? null,
    write: (slot, content) => {
      slots.set(slot, content);
    },
    delete: (slot) => slots.delete(slot),
  };
}

function makeWorldFixture() {
  return definePlugin({
    id: "fixture",
    requires: [worldPlugin, dayCyclePlugin],
    contributions: [
      contribute(PLAYER_START, "fixture.start", { name: "博士", startRoom: "dorm" }),
      contribute(ROOMS, "fixture.dorm", { id: "dorm", name: "博士房间", exits: [["corridor", 1]] }),
      contribute(ROOMS, "fixture.corridor", {
        id: "corridor",
        name: "走廊",
        exits: [
          ["dorm", 1],
          ["canteen", 2],
          ["hotel", 3],
        ],
      }),
      contribute(ROOMS, "fixture.canteen", { id: "canteen", name: "食堂", exits: [["corridor", 2]] }),
      contribute(ROOMS, "fixture.hotel", { id: "hotel", name: "旅馆房间", exits: [["corridor", 3]] }),
      contribute(DIARY_ROOMS, "fixture.hotel", "hotel"),
      contribute(CHARACTERS, "fixture.amiya", { id: "amiya", name: "阿米娅", startRoom: "canteen" }),
      contribute(ACTIONS, "fixture.chat", { duration: () => 10, end: () => {} }),
      contribute(ACTIONS, "fixture.meal", { duration: () => 20, end: () => {} }),
      contribute(INSTRUCTIONS, "fixture.actions", () => [
        { id: "fixture.chat.amiya", label: "聊天", action: "fixture.chat", args: { target: "amiya" } },
        { id: "fixture.meal", label: "品尝美食", action: "fixture.meal" },
        { id: "fixture.meal.amiya", label: "品尝美食", action: "fixture.meal", args: { companion: "amiya" } },
      ]),
    ],
  });
}

function act(session: ReturnType<typeof createSession>, choice: string) {
  const res = session.handle({ t: "act", rev: session.snapshot.rev, choice });
  assert.equal(res.status, 200, `expected 200 for ${choice}`);
  return res.frame;
}

function diaryOf(session: ReturnType<typeof createSession>): DiaryView {
  return session.snapshot.views[DIARY_VIEW.id] as DiaryView;
}

test("the day starts at 07:00 and the calendar rolls over at midnight", () => {
  for (const [elapsed, label] of [
    [0, "第1天 07:00 · 清晨"],
    [119, "第1天 08:59 · 清晨"],
    [120, "第1天 09:00 · 上午"],
    [299, "第1天 11:59 · 上午"],
    [300, "第1天 12:00 · 下午"],
    [659, "第1天 17:59 · 下午"],
    [660, "第1天 18:00 · 傍晚"],
    [839, "第1天 20:59 · 傍晚"],
    [840, "第1天 21:00 · 夜晚"],
    [1019, "第1天 23:59 · 夜晚"],
    [1020, "第2天 00:00 · 深夜"],
    [1379, "第2天 05:59 · 深夜"],
    [1380, "第2天 06:00 · 清晨"],
    [1440, "第2天 07:00 · 清晨"],
  ] as const) {
    assert.equal(formatDayClock(getDayClock(elapsed)), label);
  }
});

test("waiting five minutes or an hour works without other plugins", () => {
  const session = createSession({ assembly: assemble([dayCyclePlugin]) });
  assert.deepEqual(session.snapshot.choices, [
    { id: "day_cycle.wait", label: "等待五分钟" },
    { id: "day_cycle.wait_1_hour", label: "等待一个小时" },
  ]);
  for (const [choice, now] of [
    ["day_cycle.wait", 5],
    ["day_cycle.wait_1_hour", 65],
  ] as const) {
    const { frame } = session.handle({ t: "act", choice, rev: session.snapshot.rev });
    assert.equal(frame.snapshot.now, now);
    assert.deepEqual(frame.snapshot.views[DAY_CLOCK_VIEW.id], { day: 1, minuteOfDay: 420 + now, period: "清晨" });
    assert.deepEqual(frame.packets, [
      {
        kind: "story",
        facts: { now, actor: "player", action: "day_cycle.wait" },
        notice: [{ kind: "text", text: "你在原地消磨了一会儿时间。" }],
      },
    ]);
  }
});

test("diary command appears only in dormitory or configured diary rooms and takes no game time", () => {
  const session = createSession({ assembly: assemble([worldPlugin, dayCyclePlugin, makeWorldFixture()]) });
  const hasDiary = () =>
    session.snapshot.choices.some((choice) => choice.id === DIARY_COMMAND && choice.label === DIARY_LABEL);

  assert.equal(hasDiary(), true);
  act(session, "world.move.corridor");
  assert.equal(hasDiary(), false);
  act(session, "world.move.canteen");
  assert.equal(hasDiary(), false);
  act(session, "world.move.corridor");
  act(session, "world.move.hotel");
  assert.equal(hasDiary(), true);

  const beforeNow = session.snapshot.now;
  const frame = act(session, DIARY_COMMAND);
  assert.equal(frame.snapshot.now, beforeNow);
  assert.equal(frame.packets.length, 1);
  assert.equal(frame.packets[0]?.kind, "story");
  if (frame.packets[0]?.kind === "story") {
    assert.match(frame.packets[0].notice?.[0]?.text ?? "", /第1天（博士）[\s\S]*【今日经历】/);
  }
});

test("diary records moves with multi-hop coalescing, solo actions, partner actions, and resets on a new day", () => {
  const session = createSession({ assembly: assemble([worldPlugin, dayCyclePlugin, makeWorldFixture()]) });
  assert.deepEqual(diaryOf(session).entries, []);

  // Multi-hop dorm -> corridor -> canteen coalesces into one move entry
  act(session, "world.move.corridor");
  act(session, "world.move.canteen");
  // Partner actions (target and companion) and solo action
  act(session, "fixture.chat.amiya");
  act(session, "fixture.meal.amiya");
  act(session, "fixture.meal");
  // Non-contiguous moves separated by waiting stay distinct
  act(session, "world.move.corridor");
  act(session, "day_cycle.wait");
  act(session, "world.move.dorm");
  // Immediate round-trip dorm -> corridor -> dorm does not collapse into dorm -> dorm
  act(session, "world.move.corridor");
  act(session, "world.move.dorm");

  const day1 = diaryOf(session);
  assert.equal(day1.day, 1);
  assert.equal(day1.playerName, "博士");
  assert.deepEqual(day1.entries, [
    { minuteOfDay: 420, text: "博士房间 → 食堂" },
    { minuteOfDay: 423, text: "聊天 · 阿米娅" },
    { minuteOfDay: 433, text: "品尝美食 · 阿米娅" },
    { minuteOfDay: 453, text: "品尝美食" },
    { minuteOfDay: 473, text: "食堂 → 走廊" },
    { minuteOfDay: 475, text: "等待五分钟" },
    { minuteOfDay: 480, text: "走廊 → 博士房间" },
    { minuteOfDay: 481, text: "博士房间 → 走廊" },
    { minuteOfDay: 482, text: "走廊 → 博士房间" },
  ]);

  // Advance past midnight into day 2 (483 + 16*60 = 1443 => day 2, 00:03)
  for (let i = 0; i < 16; i += 1) act(session, "day_cycle.wait_1_hour");
  assert.equal(diaryOf(session).day, 2);
  assert.deepEqual(diaryOf(session).entries, []);

  act(session, "day_cycle.wait");
  assert.deepEqual(diaryOf(session).entries, [{ minuteOfDay: 3, text: "等待五分钟" }]);
});

test("diary splits multi-hop moves on reversal or backtracking while coalescing across same-named rooms", () => {
  const session = createSession({ assembly: assemble([worldPlugin, dayCyclePlugin, makeWorldFixture()]) });

  // Immediate multi-hop round-trip dorm -> corridor -> canteen -> corridor -> dorm keeps canteen
  act(session, "world.move.corridor");
  act(session, "world.move.canteen");
  act(session, "world.move.corridor");
  act(session, "world.move.dorm");
  // Immediate multi-hop detour dorm -> corridor -> hotel -> corridor -> canteen keeps hotel
  act(session, "world.move.corridor");
  act(session, "world.move.hotel");
  act(session, "world.move.corridor");
  act(session, "world.move.canteen");

  assert.deepEqual(diaryOf(session).entries, [
    { minuteOfDay: 420, text: "博士房间 → 食堂" },
    { minuteOfDay: 423, text: "食堂 → 博士房间" },
    { minuteOfDay: 426, text: "博士房间 → 旅馆房间" },
    { minuteOfDay: 430, text: "旅馆房间 → 食堂" },
  ]);

  const sameNameFixture = definePlugin({
    id: "same_name",
    requires: [worldPlugin, dayCyclePlugin],
    contributions: [
      contribute(PLAYER_START, "same_name.start", { name: "博士", startRoom: "dorm" }),
      contribute(ROOMS, "same_name.dorm", { id: "dorm", name: "博士房间", exits: [["hall_a", 1]] }),
      contribute(ROOMS, "same_name.hall_a", {
        id: "hall_a",
        name: "走廊",
        exits: [
          ["dorm", 1],
          ["hall_b", 1],
        ],
      }),
      contribute(ROOMS, "same_name.hall_b", {
        id: "hall_b",
        name: "走廊",
        exits: [
          ["hall_a", 1],
          ["canteen", 1],
        ],
      }),
      contribute(ROOMS, "same_name.canteen", { id: "canteen", name: "食堂", exits: [["hall_b", 1]] }),
    ],
  });
  const homonymSession = createSession({ assembly: assemble([worldPlugin, dayCyclePlugin, sameNameFixture]) });
  act(homonymSession, "world.move.hall_a");
  act(homonymSession, "world.move.hall_b");
  act(homonymSession, "world.move.canteen");
  act(homonymSession, "world.move.hall_b");
  act(homonymSession, "world.move.hall_a");
  act(homonymSession, "world.move.dorm");

  assert.deepEqual(diaryOf(homonymSession).entries, [
    { minuteOfDay: 420, text: "博士房间 → 食堂" },
    { minuteOfDay: 423, text: "食堂 → 博士房间" },
  ]);
});

test("save/load isolates playthrough journals and restores legacy saves without diary fields", () => {
  const storage = memorySaves();
  const session = createSession({
    assembly: assemble([worldPlugin, dayCyclePlugin, makeWorldFixture()]),
    saveStorage: storage,
  });

  assert.equal(session.handle({ t: "new_game" }).status, 200);
  const idA = diaryOf(session).journalId;
  assert.ok(idA.length > 0);
  act(session, "day_cycle.wait");
  assert.equal(session.handle({ t: "save", slot: "slot-1" }).status, 200);

  assert.equal(session.handle({ t: "new_game" }).status, 200);
  const idB = diaryOf(session).journalId;
  assert.ok(idB.length > 0);
  assert.notEqual(idB, idA);
  assert.deepEqual(diaryOf(session).entries, []);
  act(session, "day_cycle.wait_1_hour");
  assert.equal(session.handle({ t: "save", slot: "slot-2" }).status, 200);

  assert.equal(session.handle({ t: "load", slot: "slot-1" }).status, 200);
  assert.equal(diaryOf(session).journalId, idA);
  assert.deepEqual(diaryOf(session).entries, [{ minuteOfDay: 420, text: "等待五分钟" }]);

  assert.equal(session.handle({ t: "load", slot: "slot-2" }).status, 200);
  assert.equal(diaryOf(session).journalId, idB);
  assert.deepEqual(diaryOf(session).entries, [{ minuteOfDay: 420, text: "等待一个小时" }]);

  const rawA = JSON.parse(storage.read("slot-1") ?? "{}") as {
    state: { globals: Record<string, unknown> };
  };
  for (const key of Object.keys(rawA.state.globals)) {
    if (key.startsWith("day_cycle.")) delete rawA.state.globals[key];
  }
  storage.write("slot-3", JSON.stringify(rawA));

  const rawB = JSON.parse(storage.read("slot-2") ?? "{}") as {
    state: { globals: Record<string, unknown> };
  };
  for (const key of Object.keys(rawB.state.globals)) {
    if (key.startsWith("day_cycle.")) delete rawB.state.globals[key];
  }
  storage.write("slot-4", JSON.stringify(rawB));

  assert.equal(session.handle({ t: "load", slot: "slot-3" }).status, 200);
  const idLegacyA = diaryOf(session).journalId;
  assert.ok(idLegacyA.length > 0);
  assert.notEqual(idLegacyA, idA);
  assert.notEqual(idLegacyA, idB);
  assert.deepEqual(diaryOf(session).entries, []);

  // Reloading the same untouched legacy save keeps the same journal ID
  assert.equal(session.handle({ t: "load", slot: "slot-3" }).status, 200);
  assert.equal(diaryOf(session).journalId, idLegacyA);

  // Loading a different legacy save gets a distinct journal ID
  assert.equal(session.handle({ t: "load", slot: "slot-4" }).status, 200);
  const idLegacyB = diaryOf(session).journalId;
  assert.ok(idLegacyB.length > 0);
  assert.notEqual(idLegacyB, idLegacyA);
  assert.notEqual(idLegacyB, idA);
  assert.notEqual(idLegacyB, idB);
  assert.deepEqual(diaryOf(session).entries, []);

  // Returning to the untouched legacy save (even in a fresh session) restores its original journal ID
  assert.equal(session.handle({ t: "load", slot: "slot-3" }).status, 200);
  assert.equal(diaryOf(session).journalId, idLegacyA);
  const restarted = createSession({
    assembly: assemble([worldPlugin, dayCyclePlugin, makeWorldFixture()]),
    saveStorage: storage,
  });
  assert.equal(restarted.handle({ t: "load", slot: "slot-3" }).status, 200);
  assert.equal(diaryOf(restarted).journalId, idLegacyA);

  // Saving after playing preserves the legacy journal ID across updated metadata
  act(session, "day_cycle.wait");
  assert.deepEqual(diaryOf(session).entries, [{ minuteOfDay: 425, text: "等待五分钟" }]);
  assert.equal(session.handle({ t: "save", slot: "slot-3" }).status, 200);
  assert.equal(session.handle({ t: "load", slot: "slot-3" }).status, 200);
  assert.equal(diaryOf(session).journalId, idLegacyA);
  assert.deepEqual(diaryOf(session).entries, [{ minuteOfDay: 425, text: "等待五分钟" }]);

  // Replacing slot-4 with a different legacy save yields a new journal ID
  const rawC = { ...rawA, savedAt: "2026-12-19T05:00:00.000Z" };
  storage.write("slot-4", JSON.stringify(rawC));
  assert.equal(session.handle({ t: "load", slot: "slot-4" }).status, 200);
  assert.notEqual(diaryOf(session).journalId, idLegacyB);
  assert.notEqual(diaryOf(session).journalId, idLegacyA);
});

test("diary records actions without re-running other plugins' instructions or leaking internal IDs", () => {
  const used = globalField<boolean>("probe.used", false);
  let instructionCalls = 0;
  const probe = definePlugin({
    id: "probe",
    requires: [worldPlugin, dayCyclePlugin],
    contributions: [
      contribute(FIELDS, used.id, used),
      contribute(PLAYER_START, "probe.start", { name: "博士", startRoom: "dorm" }),
      contribute(ROOMS, "probe.dorm", { id: "dorm", name: "博士房间", exits: [] }),
      contribute(NEW_GAME, "probe.npc", (w) => {
        w.addActor("npc_raw");
      }),
      contribute(ACTIONS, "probe.once", {
        duration: () => 10,
        start: (w) => w.setGlobal(used, true),
        end: () => {},
      }),
      contribute(INSTRUCTIONS, "probe.actions", (r) => {
        instructionCalls += 1;
        return r.getGlobal(used)
          ? []
          : [{ id: "probe.once", label: "整理资料", action: "probe.once", args: { target: "npc_raw" } }];
      }),
    ],
  });

  const session = createSession({ assembly: assemble([worldPlugin, dayCyclePlugin, probe]) });
  assert.equal(instructionCalls, 1);

  act(session, "probe.once");
  assert.equal(instructionCalls, 2);
  assert.deepEqual(diaryOf(session).entries, [{ minuteOfDay: 420, text: "整理资料" }]);

  const standalone = createSession({ assembly: assemble([dayCyclePlugin]) });
  assert.equal(diaryOf(standalone).playerName, "");
  assert.equal(diaryExportFilename(diaryOf(standalone)), "第1天_日记.txt");
  assert.match(formatDiaryExport(diaryOf(standalone), ""), /^第1天\n\n【今日经历】\n/);
});

test("formatDiaryExport separates automatic entries from personal notes and formats filename", () => {
  const diary: DiaryView = {
    journalId: "j-1",
    day: 2,
    playerName: "博士",
    entries: [
      { minuteOfDay: 420, text: "博士房间 → 食堂" },
      { minuteOfDay: 435, text: "聊天 · 阿米娅" },
    ],
  };
  assert.equal(diaryExportFilename(diary), "博士_第2天_日记.txt");
  assert.equal(
    formatDiaryExport(diary, "  今天天气不错。\n晚点去图书馆。  "),
    [
      "第2天（博士）",
      "",
      "【今日经历】",
      "07:00 博士房间 → 食堂",
      "07:15 聊天 · 阿米娅",
      "",
      "【个人附言】",
      "今天天气不错。",
      "晚点去图书馆。",
      "",
    ].join("\n"),
  );
  assert.equal(
    formatDiaryExport({ ...diary, entries: [] }, "   "),
    ["第2天（博士）", "", "【今日经历】", "今日暂无经历记录。", ""].join("\n"),
  );
});
