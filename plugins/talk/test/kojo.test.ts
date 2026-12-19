import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import { addFavorability, favorabilityPlugin } from "@erark/plugin-favorability";
import { STAMINA_ROOMS, staminaPlugin } from "@erark/plugin-stamina";
import { CHARACTERS, PLAYER_START, ROOMS, worldPlugin } from "@erark/plugin-world";
import { COMMANDS, createSession, INSTRUCTIONS, type Session } from "@erark/session";
import {
  chooseKojo,
  evaluatePremises,
  interpolateKojo,
  KOJO_BANKS,
  KOJO_ROOM_TAGS,
  type KojoEntry,
  parseKojoJsonl,
  parseKojoPieces,
  RELATION_PROFILES,
  RELATION_ROOMS,
  renderKojo,
  STROKE_ACTION,
  TALK_ACTION,
  talkPlugin,
} from "../index.ts";

function act(session: Session, choice: string) {
  const res = session.handle({ t: "act", rev: session.snapshot.rev, choice });
  assert.equal(res.status, 200, `expected 200 for ${choice}`);
  return res;
}

test("interpolateKojo substitutes placeholders, normalizes newlines, and avoids duplicated Doctor titles", () => {
  const text = interpolateKojo(
    "\\n{Name}博士在{SceneName}与{TargetName}读{BookName}，吃着{FoodName}，旁边是{SceneOneCharaName}。",
    {
      name: "博士",
      targetName: "阿米娅",
      playerName: "博士",
      sceneName: "图书馆",
      sceneOtherName: "凯尔希",
      bookName: "《罗德岛慢行札记》",
      foodName: "早餐",
    },
  );
  assert.equal(text, "\n博士在图书馆与阿米娅读《罗德岛慢行札记》，吃着早餐，旁边是凯尔希。");
});

test("parseKojoPieces preserves verbatim lines and quotation marks without fabricating speakers", () => {
  const sample = [
    "",
    "“W向你提起了‘特蕾西娅’这个名字？”",
    "凯尔希放下医疗报告，她的表情最初是惊讶，三秒之后是悲伤，一秒之后又变成镇定。",
    "“博士，现在你还不需要知道她，知道也没用……我不是在骗你。”",
    "“她是谁？”你问。",
    "“对罗德岛，对你我都很重要的人。”",
    "“对W也是吗？”",
    "“她？”凯尔希露出一丝轻蔑，“她对特蕾西娅一无所知，只是为王者着迷。”",
    "   ",
  ].join("\n");
  const pieces = parseKojoPieces(sample);
  assert.deepEqual(pieces, [
    { kind: "text", text: "“W向你提起了‘特蕾西娅’这个名字？”" },
    { kind: "text", text: "凯尔希放下医疗报告，她的表情最初是惊讶，三秒之后是悲伤，一秒之后又变成镇定。" },
    { kind: "text", text: "“博士，现在你还不需要知道她，知道也没用……我不是在骗你。”" },
    { kind: "text", text: "“她是谁？”你问。" },
    { kind: "text", text: "“对罗德岛，对你我都很重要的人。”" },
    { kind: "text", text: "“对W也是吗？”" },
    { kind: "text", text: "“她？”凯尔希露出一丝轻蔑，“她对特蕾西娅一无所知，只是为王者着迷。”" },
  ]);
  assert.equal(
    pieces.some((piece) => piece.kind === "speech"),
    false,
  );
});

test("parseKojoJsonl parses valid entries and rejects malformed input", () => {
  const row = JSON.stringify({
    id: "k:1",
    action: TALK_ACTION,
    premises: ["sys_0", "high_5"],
    template: "“你好。”",
    characterId: "amiya",
    requiresTarget: true,
  });
  const entries = parseKojoJsonl(`${row}\n`);
  assert.equal(entries.length, 1);
  assert.equal(entries[0]?.id, "k:1");
  assert.equal(entries[0]?.characterId, "amiya");
  assert.throws(() => parseKojoJsonl('{"id":"bad"}'), TypeError);
});

test("kojo engine enforces premise fail-closed rules, weights, room tags, interpolation, and adult boundaries", () => {
  const book = {
    kind: "read",
    id: "test.book",
    title: "《测试典籍》",
    chapters: [["第一章", "正文"]],
  } as const;

  const entries: readonly KojoEntry[] = [
    {
      id: "char.unimpl",
      action: TALK_ACTION,
      characterId: "amiya",
      requiresTarget: true,
      premises: ["sys_0", "is_assistant", "high_999"],
      template: "“绝不应触发未实现系统的前提。”",
    },
    {
      id: "char.amiya.high",
      action: TALK_ACTION,
      characterId: "amiya",
      requiresTarget: true,
      premises: ["sys_0", "in_dr_off", "high_10"],
      template: "“{PlayerName}，我们在{SceneName}核对文件吧。”\n{TargetName}递来文件夹。",
    },
    {
      id: "char.amiya.alt",
      action: TALK_ACTION,
      characterId: "amiya",
      requiresTarget: true,
      premises: ["sys_0", "high_1"],
      template: "“{PlayerName}，今天也要加油哦。”",
    },
    {
      id: "char.amiya.adult_blocked",
      action: TALK_ACTION,
      characterId: "amiya",
      requiresTarget: true,
      adultOnly: true,
      premises: ["sys_0", "high_999"],
      template: "“未成年角色绝不应匹配成人条目。”",
    },
    {
      id: "char.amiya.love_blocked",
      action: TALK_ACTION,
      characterId: "amiya",
      requiresTarget: true,
      premises: ["sys_0", "love_ge_1", "high_999"],
      template: "“未成年角色绝不应匹配爱恋前提。”",
    },
    {
      id: "char.amiya.read",
      action: "stamina.read",
      characterId: "amiya",
      requiresTarget: true,
      togetherOnly: true,
      premises: ["sys_0"],
      template: "“博士在读{BookName}吗？”",
    },
    {
      id: "char.amiya.meal",
      action: "stamina.meal",
      characterId: "amiya",
      requiresTarget: true,
      togetherOnly: true,
      premises: ["sys_0"],
      template: "“今天的{FoodName}很香呢。”",
    },
    {
      id: "generic.chat.office",
      action: TALK_ACTION,
      requiresTarget: true,
      premises: ["sys_0", "in_dr_off"],
      template: "{Name}在{SceneName}与{TargetName}聊了一会儿。",
    },
    {
      id: "generic.work.solo",
      action: "stamina.work",
      soloOnly: true,
      premises: ["high_1"],
      template: "{Name}翻开了工作日志，开始处理积压的公务。",
    },
    {
      id: "char.kaltsit.stroke",
      action: STROKE_ACTION,
      outcome: "accept",
      characterId: "kaltsit",
      requiresTarget: true,
      adultOnly: true,
      premises: ["sys_0", "love_ge_1"],
      template: "凯尔希淡淡地瞥了你一眼。\n“规矩一点，博士。”",
    },
  ];

  const fixture = definePlugin({
    id: "kojo_fixture",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "kf.office", { id: "office", name: "博士办公室", exits: [["canteen", 1]] }),
      contribute(ROOMS, "kf.canteen", { id: "canteen", name: "食堂", exits: [["office", 1]] }),
      contribute(PLAYER_START, "kf.start", { name: "博士", startRoom: "office" }),
      contribute(STAMINA_ROOMS, "kf.office.act", { roomId: "office", activities: ["work", "meal", book] }),
      contribute(STAMINA_ROOMS, "kf.canteen.act", { roomId: "canteen", activities: ["meal"] }),
      contribute(RELATION_ROOMS, "kf.office.priv", { roomId: "office", privacy: "private" }),
      contribute(KOJO_ROOM_TAGS, "kf.office.tags", { roomId: "office", tags: ["in_dr_off"] }),
      contribute(CHARACTERS, "kf.amiya", { id: "amiya", name: "阿米娅", startRoom: "office" }),
      contribute(CHARACTERS, "kf.kaltsit", { id: "kaltsit", name: "凯尔希", startRoom: "office" }),
      contribute(CHARACTERS, "kf.guest", { id: "guest", name: "访客", startRoom: "office" }),
      contribute(RELATION_PROFILES, "kf.p.amiya", {
        characterId: "amiya",
        advId: 1,
        adult: false,
        romanceEligible: false,
      }),
      contribute(RELATION_PROFILES, "kf.p.kaltsit", {
        characterId: "kaltsit",
        advId: 3,
        adult: true,
        romanceEligible: true,
      }),
      contribute(KOJO_BANKS, "kf.bank", { id: "kf.bank", entries }),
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

  const talk1 = act(session, `${TALK_ACTION}.amiya`);
  const s1 = talk1.frame.packets.find((p) => p.kind === "story");
  assert.ok(s1?.kind === "story");
  const text1 = s1.story?.map((p) => p.text).join("\n") ?? "";
  assert.doesNotMatch(text1, /未实现系统|成人条目|爱恋前提|\{/);
  assert.match(text1, /阿米娅/);

  const talk2 = act(session, `${TALK_ACTION}.amiya`);
  const s2 = talk2.frame.packets.find((p) => p.kind === "story");
  assert.ok(s2?.kind === "story");
  assert.notDeepEqual(s2.story, s1.story);

  const guestTalk = act(session, `${TALK_ACTION}.guest`);
  const sg = guestTalk.frame.packets.find((p) => p.kind === "story");
  assert.deepEqual(sg?.story, [{ kind: "text", text: "博士在博士办公室与访客聊了一会儿。" }]);

  const read = act(session, "stamina.read.amiya");
  const readStory = read.frame.packets.find(
    (p) => p.kind === "story" && p.facts.target === "amiya" && p.story?.some((x) => x.text.includes("测试典籍")),
  );
  assert.ok(readStory?.kind === "story");
  assert.deepEqual(readStory.story, [{ kind: "text", text: "“博士在读《测试典籍》吗？”" }]);

  assert.equal(session.handle({ t: "save", slot: "slot-1" }).status, 200);
  const beforeReload = act(session, `${TALK_ACTION}.amiya`).frame.packets.find((p) => p.kind === "story")?.story;
  const reloaded = createSession({ assembly, saveStorage });
  assert.equal(reloaded.handle({ t: "load", slot: "slot-1" }).status, 200);
  const afterReload = act(reloaded, `${TALK_ACTION}.amiya`).frame.packets.find((p) => p.kind === "story")?.story;
  assert.deepEqual(afterReload, beforeReload);

  const meal = act(session, "stamina.meal.amiya");
  const mealStory = meal.frame.packets.find(
    (p) => p.kind === "story" && p.facts.target === "amiya" && p.story?.some((x) => x.text.includes("早餐")),
  );
  assert.ok(mealStory?.kind === "story");
  assert.deepEqual(mealStory.story, [{ kind: "text", text: "“今天的早餐很香呢。”" }]);

  const soloRoom = definePlugin({
    id: "solo_room",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "sr.office", { id: "office", name: "博士办公室", exits: [] }),
      contribute(STAMINA_ROOMS, "sr.office.act", { roomId: "office", activities: ["work"] }),
      contribute(KOJO_BANKS, "sr.bank", { id: "sr.bank", entries }),
    ],
  });
  const workSolo = createSession({
    assembly: assemble([worldPlugin, dayCyclePlugin, staminaPlugin, talkPlugin, soloRoom]),
  });
  const soloRes = act(workSolo, "stamina.work");
  assert.ok(
    soloRes.frame.packets.some(
      (p) => p.kind === "story" && p.story?.some((piece) => piece.text.includes("翻开了工作日志")),
    ),
  );

  let checkedFailClosed = false;
  const probe = definePlugin({
    id: "kojo_probe",
    requires: [worldPlugin, talkPlugin],
    contributions: [
      contribute(INSTRUCTIONS, "kojo_probe.check", (r, a) => {
        assert.equal(
          evaluatePremises(["time_day"], {
            view: r,
            assembly: a,
            room: "office",
            target: "amiya",
            perspective: "player",
          }),
          0,
        );
        assert.equal(
          evaluatePremises(["obey_1"], {
            view: r,
            assembly: a,
            room: "office",
            target: "kaltsit",
            perspective: "player",
          }),
          0,
        );
        assert.equal(
          evaluatePremises(["favorability_ge_3"], {
            view: r,
            assembly: a,
            room: "office",
            target: "kaltsit",
            perspective: "player",
          }),
          0,
        );
        assert.equal(
          chooseKojo(r, a, {
            action: STROKE_ACTION,
            outcome: "accept",
            target: "amiya",
          }),
          undefined,
        );
        checkedFailClosed = true;
        return [];
      }),
    ],
  });
  const noTimeSession = createSession({ assembly: assemble([worldPlugin, talkPlugin, fixture, probe]) });
  noTimeSession.handle({ t: "hello" });
  assert.equal(checkedFailClosed, true);
  session.verifyIndexes();
});

test("favorability_ge_3 requires favorability grade level >= 3 (>= 1000 points)", () => {
  let checked = false;
  let assembly: ReturnType<typeof assemble> | undefined;
  const probe = definePlugin({
    id: "fav_ge_3_probe",
    requires: [worldPlugin, favorabilityPlugin, talkPlugin],
    contributions: [
      contribute(ROOMS, "fav_ge_3_probe.office", { id: "office", name: "博士办公室", exits: [] }),
      contribute(CHARACTERS, "fav_ge_3_probe.kaltsit", { id: "kaltsit", name: "凯尔希", startRoom: "office" }),
      contribute(COMMANDS, "fav_ge_3_probe.check", {
        run: (w) => {
          assert.ok(assembly !== undefined);
          const resolvedAssembly = assembly;
          const evalGe3 = () =>
            evaluatePremises(["favorability_ge_3"], {
              view: w,
              assembly: resolvedAssembly,
              room: "office",
              target: "kaltsit",
              perspective: "player",
            });
          assert.equal(evalGe3(), 0);
          addFavorability(w, "kaltsit", 999);
          assert.equal(evalGe3(), 0);
          addFavorability(w, "kaltsit", 1);
          assert.equal(evalGe3(), 1);
          addFavorability(w, "kaltsit", 1500);
          assert.equal(evalGe3(), 1);
          checked = true;
        },
      }),
      contribute(INSTRUCTIONS, "fav_ge_3_probe.choices", () => [
        { id: "fav_ge_3_probe.run", label: "检查", kind: "command", command: "fav_ge_3_probe.check" },
      ]),
    ],
  });
  assembly = assemble([worldPlugin, favorabilityPlugin, talkPlugin, probe]);
  const session = createSession({ assembly });
  assert.equal(session.handle({ t: "hello" }).status, 200);
  act(session, "fav_ge_3_probe.run");
  assert.equal(checked, true);
  session.verifyIndexes();
});

test("sys_0 through sys_4 enforce initiator and target perspective without inverting placeholders", () => {
  let checked = false;
  const entries: readonly KojoEntry[] = [
    {
      id: "coffee.npc_only",
      action: "stamina.coffee",
      requiresTarget: true,
      premises: ["sys_1", "high_999"],
      template: "{Name}为{TargetName}博士端来咖啡。",
    },
    {
      id: "coffee.target_player",
      action: "stamina.coffee",
      requiresTarget: true,
      premises: ["sys_4", "high_999"],
      template: "{Name}把咖啡递给{TargetName}博士。",
    },
    {
      id: "coffee.player",
      action: "stamina.coffee",
      requiresTarget: true,
      premises: ["sys_0"],
      template: "{Name}博士为{TargetName}冲了杯咖啡。",
    },
    {
      id: "dance.npc_solo",
      action: "stamina.rehearse_dance",
      premises: ["sys_1"],
      template: "{Name}在舞台上练习舞步。",
    },
  ];
  const probe = definePlugin({
    id: "sys_probe",
    requires: [worldPlugin, talkPlugin],
    contributions: [
      contribute(ROOMS, "sys_probe.office", { id: "office", name: "博士办公室", exits: [] }),
      contribute(PLAYER_START, "sys_probe.start", { name: "博士", startRoom: "office" }),
      contribute(CHARACTERS, "sys_probe.amiya", { id: "amiya", name: "阿米娅", startRoom: "office" }),
      contribute(KOJO_BANKS, "sys_probe.bank", { id: "sys_probe.bank", entries }),
      contribute(INSTRUCTIONS, "sys_probe.check", (r, a) => {
        const check = (token: string, perspective: "player" | "npc", target?: string) =>
          evaluatePremises([token], {
            view: r,
            assembly: a,
            room: "office",
            perspective,
            ...(target !== undefined ? { target } : {}),
          });

        assert.equal(check("sys_0", "player"), 1);
        assert.equal(check("sys_0", "player", "amiya"), 1);
        assert.equal(check("sys_0", "npc", "amiya"), 0);

        assert.equal(check("sys_1", "player"), 0);
        assert.equal(check("sys_1", "player", "amiya"), 0);
        assert.equal(check("sys_1", "npc"), 1);
        assert.equal(check("sys_1", "npc", "amiya"), 1);

        assert.equal(check("sys_2", "player"), 0);
        assert.equal(check("sys_2", "player", "amiya"), 1);
        assert.equal(check("sys_2", "npc", "amiya"), 1);

        assert.equal(check("sys_3", "player"), 1);
        assert.equal(check("sys_3", "player", "amiya"), 0);
        assert.equal(check("sys_3", "npc"), 1);

        assert.equal(check("sys_4", "player"), 0);
        assert.equal(check("sys_4", "player", "amiya"), 0);
        assert.equal(check("sys_4", "npc"), 0);
        assert.equal(check("sys_4", "npc", "amiya"), 1);

        const playerPick = chooseKojo(r, a, { action: "stamina.coffee", target: "amiya" });
        assert.equal(playerPick?.id, "coffee.player");
        assert.ok(playerPick);
        assert.deepEqual(
          renderKojo(r, a, playerPick, { room: "office", target: "amiya", action: "stamina.coffee", startClock: 0 }),
          [{ kind: "text", text: "博士为阿米娅冲了杯咖啡。" }],
        );

        const npcPick = chooseKojo(r, a, { action: "stamina.coffee", target: "amiya", perspective: "npc" });
        assert.ok(npcPick && (npcPick.id === "coffee.npc_only" || npcPick.id === "coffee.target_player"));
        const npcRendered = renderKojo(r, a, npcPick, {
          room: "office",
          target: "amiya",
          action: "stamina.coffee",
          startClock: 0,
          perspective: "npc",
        });
        assert.match(npcRendered[0]?.text ?? "", /^阿米娅.*博士/);
        assert.doesNotMatch(npcRendered[0]?.text ?? "", /阿米娅博士|博士博士/);

        assert.equal(
          chooseKojo(r, a, { action: "stamina.rehearse_dance", target: "amiya", together: true }),
          undefined,
        );
        const npcDance = chooseKojo(r, a, { action: "stamina.rehearse_dance", target: "amiya", perspective: "npc" });
        assert.equal(npcDance?.id, "dance.npc_solo");
        assert.ok(npcDance);
        assert.deepEqual(
          renderKojo(r, a, npcDance, {
            room: "office",
            target: "amiya",
            action: "stamina.rehearse_dance",
            startClock: 0,
            perspective: "npc",
          }),
          [{ kind: "text", text: "阿米娅在舞台上练习舞步。" }],
        );

        checked = true;
        return [];
      }),
    ],
  });
  const session = createSession({ assembly: assemble([worldPlugin, talkPlugin, probe]) });
  assert.equal(session.handle({ t: "hello" }).status, 200);
  assert.equal(checked, true);
  session.verifyIndexes();
});
