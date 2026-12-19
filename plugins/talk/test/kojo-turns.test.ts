import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import { favorabilityPlugin } from "@erark/plugin-favorability";
import { STAMINA_ROOMS, staminaPlugin } from "@erark/plugin-stamina";
import { CHARACTERS, PLAYER_START, ROOMS, worldPlugin } from "@erark/plugin-world";
import { createSession, INSTRUCTIONS, type Session } from "@erark/session";
import {
  chooseKojo,
  DIALOGUES,
  evaluatePremises,
  KOJO_BANKS,
  type KojoEntry,
  RELATION_PROFILES,
  TALK_ACTION,
  talkPlugin,
} from "../index.ts";

function act(session: Session, choice: string) {
  const res = session.handle({ t: "act", rev: session.snapshot.rev, choice });
  assert.equal(res.status, 200, `expected 200 for ${choice}`);
  return res;
}

function storyTexts(res: ReturnType<typeof act>, filter?: (action: string, target?: string) => boolean): string[] {
  return res.frame.packets.flatMap((packet) => {
    if (packet.kind !== "story") return [];
    if (filter && !filter(packet.facts.action, packet.facts.target)) return [];
    return [(packet.story ?? []).map((piece) => piece.text).join("\n")].filter(Boolean);
  });
}

test("time-of-day premises evaluate against pre-action start clock for sleep and dialogues", () => {
  const entries: readonly KojoEntry[] = [
    {
      id: "sleep.night.1",
      action: "stamina.sleep",
      soloOnly: true,
      premises: ["sleep_time"],
      template: "夜色静谧，{Name}关灯入睡。",
    },
    {
      id: "sleep.night.2",
      action: "stamina.sleep",
      soloOnly: true,
      premises: ["sleep_time"],
      template: "窗外星光点点，{Name}沉沉睡去。",
    },
    {
      id: "sleep.day.1",
      action: "stamina.sleep",
      soloOnly: true,
      premises: ["time_day", "high_10"],
      template: "白天阳光洒进房间，{Name}小睡片刻。",
    },
    {
      id: "sleep.day.2",
      action: "stamina.sleep",
      soloOnly: true,
      premises: ["time_day", "high_10"],
      template: "正午明亮的房间里，{Name}闭目补觉。",
    },
  ];

  const fixture = definePlugin({
    id: "sleep_clock_fixture",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "sc.dorm", { id: "dorm", name: "博士房间", exits: [] }),
      contribute(PLAYER_START, "sc.start", { name: "博士", startRoom: "dorm" }),
      contribute(STAMINA_ROOMS, "sc.dorm.act", { roomId: "dorm", activities: ["sleep"] }),
      contribute(CHARACTERS, "sc.amiya", { id: "amiya", name: "阿米娅", startRoom: "dorm" }),
      contribute(KOJO_BANKS, "sc.bank", { id: "sc.bank", entries }),
      contribute(DIALOGUES, "sc.night_dialogue", {
        characterId: "amiya",
        action: "stamina.sleep",
        periods: ["夜晚"],
        pieces: [{ kind: "text", text: "夜晚入睡回应" }],
      }),
      contribute(DIALOGUES, "sc.day_dialogue", {
        characterId: "amiya",
        action: "stamina.sleep",
        periods: ["清晨", "上午", "下午"],
        pieces: [{ kind: "text", text: "白天入睡回应" }],
      }),
    ],
  });

  const soloFixture = definePlugin({
    id: "sleep_clock_solo",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "scs.dorm", { id: "dorm", name: "博士房间", exits: [] }),
      contribute(PLAYER_START, "scs.start", { name: "博士", startRoom: "dorm" }),
      contribute(STAMINA_ROOMS, "scs.dorm.act", { roomId: "dorm", activities: ["sleep"] }),
      contribute(KOJO_BANKS, "scs.bank", { id: "scs.bank", entries }),
    ],
  });

  const soloSession = createSession({
    assembly: assemble([worldPlugin, dayCyclePlugin, staminaPlugin, talkPlugin, soloFixture]),
  });
  const nightLines: string[] = [];
  for (let day = 0; day < 6; day++) {
    for (let h = 0; h < 15; h++) act(soloSession, "day_cycle.wait_1_hour");
    const texts = storyTexts(act(soloSession, "stamina.sleep"), (action) => action === "stamina.sleep");
    assert.equal(texts.length, 1);
    const text = texts[0] ?? "";
    assert.doesNotMatch(text, /白天|阳光|正午|明亮/);
    assert.match(text, /夜色|星光/);
    if (nightLines.length > 0) assert.notEqual(text, nightLines[nightLines.length - 1]);
    nightLines.push(text);
  }
  assert.equal(new Set(nightLines).size, 2);

  const daySession = createSession({
    assembly: assemble([worldPlugin, dayCyclePlugin, staminaPlugin, talkPlugin, soloFixture]),
  });
  for (let h = 0; h < 6; h++) act(daySession, "day_cycle.wait_1_hour");
  const dayTexts = storyTexts(act(daySession, "stamina.sleep"), (action) => action === "stamina.sleep");
  assert.equal(dayTexts.length, 1);
  assert.match(dayTexts[0] ?? "", /白天|正午/);
  assert.doesNotMatch(dayTexts[0] ?? "", /夜色|星光/);

  const dialogueSession = createSession({
    assembly: assemble([worldPlugin, dayCyclePlugin, staminaPlugin, talkPlugin, fixture]),
  });
  for (let h = 0; h < 15; h++) act(dialogueSession, "day_cycle.wait_1_hour");
  const targetTexts = storyTexts(
    act(dialogueSession, "stamina.sleep"),
    (action, target) => action === "stamina.sleep" && target === "amiya",
  );
  assert.deepEqual(targetTexts, ["夜晚入睡回应"]);

  let checkedOverride = false;
  const clockProbe = definePlugin({
    id: "clock_override_probe",
    requires: [worldPlugin, dayCyclePlugin, talkPlugin],
    contributions: [
      contribute(INSTRUCTIONS, "clock_override_probe.check", (r, asm) => {
        assert.equal(
          evaluatePremises(["time_day"], { view: r, assembly: asm, room: "dorm", perspective: "player" }),
          1,
        );
        assert.equal(
          evaluatePremises(["time_day"], { view: r, assembly: asm, room: "dorm", perspective: "player", clock: 900 }),
          0,
        );
        assert.equal(
          evaluatePremises(["sleep_time"], { view: r, assembly: asm, room: "dorm", perspective: "player", clock: 900 }),
          1,
        );
        assert.match(chooseKojo(r, asm, { action: "stamina.sleep", clock: 900 })?.id ?? "", /^sleep\.night\./);
        checkedOverride = true;
        return [];
      }),
    ],
  });
  const probeSession = createSession({
    assembly: assemble([worldPlugin, dayCyclePlugin, talkPlugin, soloFixture, clockProbe]),
  });
  probeSession.handle({ t: "hello" });
  assert.equal(checkedOverride, true);
  soloSession.verifyIndexes();
  daySession.verifyIndexes();
  dialogueSession.verifyIndexes();
});

test("non-talk kojo varies across consecutive turns, isolates per-action history, and preserves legacy saves", () => {
  const book = {
    kind: "read",
    id: "test.book",
    title: "《罗德岛慢行札记》",
    chapters: [
      ["一", "第一章"],
      ["二", "第二章"],
      ["三", "第三章"],
    ],
  } as const;

  const entries: readonly KojoEntry[] = [
    {
      id: "amiya:71",
      action: "stamina.read",
      characterId: "amiya",
      requiresTarget: true,
      togetherOnly: true,
      premises: ["sys_0"],
      template: "“博士在看什么书呢？{BookName}？”",
    },
    {
      id: "amiya:72",
      action: "stamina.read",
      characterId: "amiya",
      requiresTarget: true,
      togetherOnly: true,
      premises: ["sys_0"],
      template: "“{BookName}？看起来好难……”",
    },
    {
      id: "amiya:73",
      action: "stamina.read",
      characterId: "amiya",
      requiresTarget: true,
      togetherOnly: true,
      premises: ["sys_0"],
      template: "“咦？{BookName}？这本我读过！”",
    },
    {
      id: "amiya:74",
      action: "stamina.read",
      characterId: "amiya",
      requiresTarget: true,
      togetherOnly: true,
      premises: ["sys_0", "high_5"],
      template: "读书的时候，{TargetName}只是静静的盯着这边发呆。",
    },
    {
      id: "amiya:talk.1",
      action: TALK_ACTION,
      characterId: "amiya",
      requiresTarget: true,
      premises: ["sys_0"],
      template: "“博士，今天也请多指教。”",
    },
    {
      id: "amiya:talk.2",
      action: TALK_ACTION,
      characterId: "amiya",
      requiresTarget: true,
      premises: ["sys_0"],
      template: "“工作的时候要全神贯注。”",
    },
  ];

  const fixture = definePlugin({
    id: "read_variety_fixture",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "rv.library", { id: "library", name: "图书馆", exits: [] }),
      contribute(PLAYER_START, "rv.start", { name: "博士", startRoom: "library" }),
      contribute(STAMINA_ROOMS, "rv.library.act", { roomId: "library", activities: [book] }),
      contribute(CHARACTERS, "rv.amiya", { id: "amiya", name: "阿米娅", startRoom: "library" }),
      contribute(KOJO_BANKS, "rv.bank", { id: "rv.bank", entries }),
    ],
  });

  const storage = new Map<string, string>();
  const saveStorage = {
    read: (slot: string) => storage.get(slot) ?? null,
    write: (slot: string, content: string) => {
      storage.set(slot, content);
    },
    delete: (slot: string) => storage.delete(slot),
  };

  const assembly = assemble([worldPlugin, dayCyclePlugin, staminaPlugin, favorabilityPlugin, talkPlugin, fixture]);
  const session = createSession({ assembly, saveStorage });
  assert.equal(session.handle({ t: "new_game" }).status, 200);

  const readReply = (s: Session) => {
    const res = act(s, "stamina.read.amiya");
    const lines = storyTexts(res, (action, target) => action === "stamina.read" && target === "amiya");
    return lines[lines.length - 1] ?? "";
  };

  const seen: string[] = [];
  for (let i = 0; i < 7; i++) {
    const line = readReply(session);
    assert.ok(line.length > 0);
    if (seen.length > 0) assert.notEqual(line, seen[seen.length - 1]);
    seen.push(line);
  }
  assert.ok(new Set(seen).size >= 2);

  const beforeTalkRead = readReply(session);
  act(session, `${TALK_ACTION}.amiya`);
  const afterTalkRead = readReply(session);
  assert.notEqual(afterTalkRead, beforeTalkRead);

  assert.equal(session.handle({ t: "save", slot: "slot-1" }).status, 200);
  const nextBeforeReload = readReply(session);

  const reloaded = createSession({ assembly, saveStorage });
  assert.equal(reloaded.handle({ t: "load", slot: "slot-1" }).status, 200);
  assert.equal(readReply(reloaded), nextBeforeReload);

  const rawSave = JSON.parse(storage.get("slot-1") ?? "{}") as {
    state: { globals: Record<string, unknown>; entityMaps: Record<string, unknown> };
  };
  delete rawSave.state.globals["talk.turn_reactions"];
  delete rawSave.state.entityMaps["talk.last_action_line"];
  storage.set("slot-2", JSON.stringify(rawSave));

  const legacySession = createSession({ assembly, saveStorage });
  assert.equal(legacySession.handle({ t: "load", slot: "slot-2" }).status, 200);
  const legacyRead1 = readReply(legacySession);
  const legacyRead2 = readReply(legacySession);
  assert.notEqual(legacyRead2, legacyRead1);
  session.verifyIndexes();
  reloaded.verifyIndexes();
  legacySession.verifyIndexes();
});

test("solo kojo actions never share facts.action with stamina hunger or exhaustion warnings", () => {
  const entries: readonly KojoEntry[] = [
    {
      id: "solo.exercise.1",
      action: "stamina.exercise",
      premises: [],
      template: "{Name}完成了一组拉伸训练。",
    },
    {
      id: "solo.work.1",
      action: "stamina.work",
      premises: [],
      template: "{Name}整理完桌上的最后一批报告。",
    },
  ];
  const fixture = definePlugin({
    id: "solo_warning_fixture",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "sw.room", { id: "room", name: "训练办公室", exits: [] }),
      contribute(PLAYER_START, "sw.start", { name: "博士", startRoom: "room" }),
      contribute(STAMINA_ROOMS, "sw.room.act", { roomId: "room", activities: ["exercise", "work"] }),
      contribute(KOJO_BANKS, "sw.bank", { id: "sw.bank", entries }),
    ],
  });
  const session = createSession({
    assembly: assemble([worldPlugin, dayCyclePlugin, staminaPlugin, talkPlugin, fixture]),
  });

  for (let i = 0; i < 4; i++) act(session, "day_cycle.wait");
  const exercise = act(session, "stamina.exercise");
  const exerciseKojo = exercise.frame.packets.find(
    (p) => p.kind === "story" && p.story?.some((s) => s.text.includes("拉伸训练")),
  );
  const hungerNotice = exercise.frame.packets.find(
    (p) => p.kind === "story" && p.notice?.some((n) => n.text === "肚子有些饿了，该去吃点东西。"),
  );
  assert.ok(exerciseKojo?.kind === "story" && hungerNotice?.kind === "story");
  assert.equal(exerciseKojo.facts.action, "stamina.exercise");
  assert.equal(hungerNotice.facts.action, "stamina.hunger");
  assert.notEqual(hungerNotice.facts.action, exerciseKojo.facts.action);

  for (let i = 0; i < 6; i++) act(session, "day_cycle.wait_1_hour");
  for (let i = 0; i < 2; i++) act(session, "day_cycle.wait");
  const work = act(session, "stamina.work");
  const workKojo = work.frame.packets.find(
    (p) => p.kind === "story" && p.story?.some((s) => s.text.includes("最后一批报告")),
  );
  const exhaustionNotice = work.frame.packets.find(
    (p) => p.kind === "story" && p.notice?.some((n) => n.text === "你已经精疲力竭，最好尽早回宿舍休息。"),
  );
  assert.ok(workKojo?.kind === "story" && exhaustionNotice?.kind === "story");
  assert.equal(workKojo.facts.action, "stamina.work");
  assert.equal(exhaustionNotice.facts.action, "stamina.exhaustion");
  assert.notEqual(exhaustionNotice.facts.action, workKojo.facts.action);
  session.verifyIndexes();
});

test("weighted kojo keeps general lines eligible with character lines and adult bounds", () => {
  const entries: readonly KojoEntry[] = [
    {
      id: "char.1",
      action: TALK_ACTION,
      characterId: "amiya",
      requiresTarget: true,
      premises: ["sys_0"],
      template: "“角色专属台词一。”",
    },
    {
      id: "char.2",
      action: TALK_ACTION,
      characterId: "amiya",
      requiresTarget: true,
      premises: ["sys_0"],
      template: "“角色专属台词二。”",
    },
    {
      id: "gen.1",
      action: TALK_ACTION,
      requiresTarget: true,
      premises: ["sys_0"],
      template: "{Name}和{TargetName}聊了聊今天的日程。",
    },
    {
      id: "gen.2",
      action: TALK_ACTION,
      requiresTarget: true,
      premises: ["sys_0"],
      template: "{Name}和{TargetName}聊起了食堂的新菜单。",
    },
    {
      id: "gen.3",
      action: TALK_ACTION,
      requiresTarget: true,
      premises: ["sys_0"],
      template: "{Name}和{TargetName}聊起了最近的音乐。",
    },
    {
      id: "gen.adult",
      action: TALK_ACTION,
      requiresTarget: true,
      adultOnly: true,
      premises: ["sys_0", "high_999"],
      template: "绝不应向非成年角色展示的成人台词。",
    },
  ];
  const fixture = definePlugin({
    id: "mixed_pool_fixture",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "mp.canteen", { id: "canteen", name: "食堂", exits: [] }),
      contribute(PLAYER_START, "mp.start", { name: "博士", startRoom: "canteen" }),
      contribute(CHARACTERS, "mp.amiya", { id: "amiya", name: "阿米娅", startRoom: "canteen" }),
      contribute(RELATION_PROFILES, "mp.amiya.profile", {
        characterId: "amiya",
        adult: false,
        romanceEligible: false,
      }),
      contribute(KOJO_BANKS, "mp.bank", { id: "mp.bank", entries }),
    ],
  });

  const storage = new Map<string, string>();
  const saveStorage = {
    read: (slot: string) => storage.get(slot) ?? null,
    write: (slot: string, content: string) => {
      storage.set(slot, content);
    },
    delete: (slot: string) => storage.delete(slot),
  };

  const assembly = assemble([worldPlugin, dayCyclePlugin, favorabilityPlugin, talkPlugin, fixture]);
  const session = createSession({ assembly, saveStorage });
  assert.equal(session.handle({ t: "new_game" }).status, 200);

  const lines: string[] = [];
  for (let i = 0; i < 6; i++) {
    const [line] = storyTexts(act(session, `${TALK_ACTION}.amiya`), (action) => action === TALK_ACTION);
    assert.ok(line);
    assert.doesNotMatch(line, /成人台词/);
    if (lines.length > 0) assert.notEqual(line, lines[lines.length - 1]);
    lines.push(line);
  }
  assert.ok(new Set(lines).size >= 4, `expected >= 4 distinct lines, got ${new Set(lines).size}`);
  assert.ok(lines.some((line) => line.includes("角色专属台词")));
  assert.ok(lines.some((line) => line.includes("博士和阿米娅")));

  assert.equal(session.handle({ t: "save", slot: "slot-1" }).status, 200);
  const [nextBeforeReload] = storyTexts(act(session, `${TALK_ACTION}.amiya`), (action) => action === TALK_ACTION);
  const reloaded = createSession({ assembly, saveStorage });
  assert.equal(reloaded.handle({ t: "load", slot: "slot-1" }).status, 200);
  const [nextAfterReload] = storyTexts(act(reloaded, `${TALK_ACTION}.amiya`), (action) => action === TALK_ACTION);
  assert.equal(nextAfterReload, nextBeforeReload);
  session.verifyIndexes();
  reloaded.verifyIndexes();
});
