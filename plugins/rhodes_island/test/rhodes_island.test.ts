import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin, type PluginDef } from "@erark/base";
import { FAVORABILITY_VIEW, favorabilityPlugin } from "@erark/plugin-favorability";
import {
  chooseKojo,
  DIALOGUES,
  interpolateKojo,
  renderKojo,
  resolveKojoCatalog,
  TALK_ACTION,
  talkPlugin,
} from "@erark/plugin-talk";
import { resolveWorld, SCENE_VIEW, type SceneView, worldPlugin } from "@erark/plugin-world";
import { createSession, INSTRUCTIONS, type Session } from "@erark/session";
import { rhodesIslandPlugin } from "../index.ts";

function sessionOf(...plugins: PluginDef[]): Session {
  return createSession({ assembly: assemble([worldPlugin, ...plugins]) });
}

function scene(session: Session): SceneView {
  return session.snapshot.views[SCENE_VIEW.id] as SceneView;
}

function act(session: Session, choice: string) {
  const res = session.handle({ t: "act", rev: session.snapshot.rev, choice });
  assert.equal(res.status, 200, `choice ${choice}`);
  return res;
}

function walk(session: Session, ...rooms: string[]) {
  for (const room of rooms) act(session, `world.move.${room}`);
}

const toCanteen = ["core_gate", "medical_gate", "leisure_gate", "hall_a", "canteen"];

test("only open rooms are connected and every destination has a route back to the Doctor's room", () => {
  const world = resolveWorld(assemble([worldPlugin, rhodesIslandPlugin]));
  assert.equal(world.rooms.size, 87);
  assert.deepEqual(world.moveToward("training_gate", "canteen")?.args, { from: "training_gate", to: "bath_gate" });
  assert.deepEqual(world.moveToward("leisure_gate", "gym")?.args, { from: "leisure_gate", to: "bath_gate" });
  for (const id of world.rooms.keys()) {
    if (id === "dorm") continue;
    assert.ok(world.moveToward("dorm", id), id);
    assert.ok(world.moveToward(id, "dorm"), id);
  }
  assert.equal(world.playerName, "博士");
  assert.equal(world.playerStartRoom, "dorm");
});

test("travel follows ship entrances and connecting halls with the original minutes", () => {
  const session = sessionOf(rhodesIslandPlugin);
  walk(session, "corridor", "office");
  assert.equal(session.snapshot.now, 2);
  walk(session, "corridor", ...toCanteen);
  assert.equal(session.snapshot.now, 14);
  walk(session, "hall_a", "hall_b", "games");
  assert.equal(session.snapshot.now, 17);
  walk(session, "hall_b", "hall_a", "canteen");
  walk(session, "hall_a", "leisure_gate", "deck_gate", "deck");
  assert.equal(session.snapshot.now, 27);
  const library = sessionOf(rhodesIslandPlugin);
  walk(library, "corridor", "core_gate", "medical_gate", "leisure_gate", "garden_gate", "library_gate", "library");
  assert.equal(library.snapshot.now, 19);
});

test("the administrative corridor takes longer to enter than to leave", () => {
  const session = sessionOf(rhodesIslandPlugin);
  walk(session, "corridor", "core_gate", "medical_gate", "leisure_gate", "garden_gate", "admin_gate");
  assert.equal(session.snapshot.now, 18);
  walk(session, "admin_hall", "admin_restroom");
  assert.equal(session.snapshot.now, 21);
  walk(session, "admin_hall", "admin_gate", "trade_gate", "plaza", "food_street", "teahouse");
  assert.equal(session.snapshot.now, 30);
  assert.equal(scene(session).roomName, "山城茶馆");
});

test("rhodes_island registers Amiya and Kal'tsit in distinct rooms", () => {
  const world = resolveWorld(assemble([worldPlugin, rhodesIslandPlugin]));
  assert.deepEqual([...world.characters.keys()], ["amiya", "kaltsit"]);
  const amiya = world.characters.get("amiya");
  const kaltsit = world.characters.get("kaltsit");
  assert.deepEqual([amiya?.name, amiya?.startRoom], ["阿米娅", "canteen"]);
  assert.deepEqual([kaltsit?.name, kaltsit?.startRoom], ["凯尔希", "office"]);
});

test("the default daily map starts the player in the dorm and lets them talk to Amiya and Kal'tsit", () => {
  const session = sessionOf(rhodesIslandPlugin, favorabilityPlugin, talkPlugin);
  assert.deepEqual(scene(session), { roomId: "dorm", roomName: "博士房间", characters: [] });
  assert.deepEqual(session.snapshot.choices, [
    { id: "world.move.corridor", label: "前往走廊" },
    { id: "world.lock_door", label: "锁上门内侧锁" },
  ]);
  assert.deepEqual(session.snapshot.views[FAVORABILITY_VIEW.id], { amiya: 0, kaltsit: 0 });

  act(session, "world.move.corridor");
  assert.deepEqual(
    session.snapshot.choices.map((c) => c.label),
    ["前往控制中枢入口", "前往博士房间", "前往博士办公室", "前往指挥室", "前往男士洗手间"],
  );
  walk(session, ...toCanteen);
  assert.deepEqual(scene(session).characters, [{ id: "amiya", name: "阿米娅" }]);
  const amiyaTalk = act(session, `${TALK_ACTION}.amiya`);
  const amiyaStory = amiyaTalk.frame.packets[0]?.kind === "story" ? amiyaTalk.frame.packets[0].story : undefined;
  assert.ok(amiyaStory && amiyaStory.length > 0);
  assert.equal(
    amiyaStory.every((piece) => piece.kind === "text"),
    true,
  );
  const amiyaText = amiyaStory.map((piece) => piece.text).join("\n");
  assert.match(amiyaText, /阿米娅|罗德岛的领导者/);
  assert.doesNotMatch(amiyaText, /\{[^}]+\}/);

  walk(session, "hall_a", "leisure_gate", "medical_gate", "core_gate", "corridor", "office");
  assert.deepEqual(scene(session), {
    roomId: "office",
    roomName: "博士办公室",
    characters: [{ id: "kaltsit", name: "凯尔希" }],
  });
  const events: string[] = [];
  let previous: string | undefined;
  for (let i = 1; i <= 7; i++) {
    const { packets } = act(session, `${TALK_ACTION}.kaltsit`).frame;
    const [talk, event] = packets;
    assert.ok(talk?.kind === "story");
    const serialized = JSON.stringify(talk.story);
    assert.ok(talk.story && talk.story.length > 0);
    const rendered = talk.story.map((piece) => piece.text).join("\n");
    assert.match(serialized, /凯尔希/);
    assert.doesNotMatch(rendered, /\{[^}]+\}/);
    assert.notEqual(serialized, previous);
    previous = serialized;
    if (event?.kind === "story") events.push(`${i}:${event.notice?.[0]?.text}`);
  }
  assert.deepEqual(events, ["3:【干员事件】凯尔希的医嘱", "6:【干员事件】并肩而行"]);
  assert.deepEqual(session.snapshot.views[FAVORABILITY_VIEW.id], { amiya: 1, kaltsit: 7 });
  assert.equal(session.snapshot.now, 104);
  assert.equal(session.crashed, false);
  session.verifyIndexes();
});

test("rhodes_island loads original kojo banks with strict content boundaries and no raw placeholder templates", () => {
  const assembly = assemble([worldPlugin, rhodesIslandPlugin, favorabilityPlugin, talkPlugin]);
  const catalog = resolveKojoCatalog(assembly);
  assert.ok(catalog.byId.size >= 500);
  const amiyaEntries = [...catalog.byId.values()].filter((e) => e.characterId === "amiya");
  const kaltsitEntries = [...catalog.byId.values()].filter((e) => e.characterId === "kaltsit");
  assert.ok(amiyaEntries.length >= 25);
  assert.ok(kaltsitEntries.length >= 25);
  const adultActions = new Set([
    "talk.stroke",
    "talk.massage",
    "talk.hand_in_hand",
    "talk.embrace",
    "talk.kiss",
    "talk.confession",
    "talk.invite_h",
    "talk.h_wait",
    "talk.end_h",
    "talk.end_h.tired",
    "talk.end_h.privacy",
  ]);
  for (const entry of amiyaEntries) {
    assert.equal(entry.adultOnly ?? false, false, `Amiya entry ${entry.id} must not be adultOnly`);
    assert.equal(adultActions.has(entry.action), false, `Amiya entry ${entry.id} uses adult action ${entry.action}`);
  }
  for (const entry of catalog.byId.values()) {
    if (adultActions.has(entry.action)) {
      assert.equal(entry.adultOnly, true, `Adult action entry ${entry.id} must declare adultOnly: true`);
    }
  }
  const giftLines = assembly
    .entries(DIALOGUES)
    .filter(([, line]) => line.action === "talk.give_gift" && line.outcome === "accept" && !line.stages);
  const byChar = new Map(giftLines.map(([, line]) => [line.characterId, line.pieces.map((p) => p.text).join("")]));
  assert.match(byChar.get("amiya") ?? "", /日程本/);
  assert.match(byChar.get("kaltsit") ?? "", /烘焙度/);
  assert.notEqual(byChar.get("amiya"), byChar.get("kaltsit"));
  for (const excluded of [
    "amiya:3",
    "amiya:5",
    "amiya:68",
    "amiya:69",
    "amiya:70",
    "chat:10006",
    "end_follow:7",
    "end_follow:9",
    "kaltsit:6",
    "kaltsit:11",
    "kaltsit:13",
    "kaltsit:16",
    "kaltsit:19",
    "kaltsit:34",
    "kaltsit:51",
    "kaltsit:52",
    "kaltsit:55",
    "make_coffee:10006",
    "play_water:12",
    "stroke:3",
    "stroke:4",
    "stroke:10001",
    "stroke:10002",
    "stroke:10003",
    "stroke:10005",
    "stroke:10006",
    "stroke:10007",
    "stroke:10008",
    "stroke:10009",
    "stroke:10010",
  ]) {
    assert.equal(catalog.byId.has(excluded), false, `excluded entry ${excluded} must not be loaded`);
  }
  const unperformedDeparture =
    /凯尔希离开了|转身离开|转身就跑|从凯尔希的视野里消失|被医疗干员叫走|决定让她离开|选择了独自前行/;
  const nonConsensualAccept =
    /强硬的把|发现落单.*袭击|飞快的啄了一下|以检查.*为由|图谋着|无法躲避|让她有些许不适|显示出她略微的不适|试图避开|强迫自己保持|杀气|掷出窗外/;
  const romanticOrIntimateContact =
    /握住了.*的手|抓住了.*的手|将头埋在.*肩上|勾勒出.*脸部轮廓|睫毛的颤动和唇间|曼妙的身姿|整理衣领|好太太|归拢耳边散乱的鬓发|甜腻的恋情|抚上她的脊背|湿润的吻痕/;
  for (const entry of catalog.byId.values()) {
    if (entry.outcome !== "leave") {
      assert.doesNotMatch(
        entry.template,
        unperformedDeparture,
        `state-contradicting departure in ${entry.id}: ${entry.template}`,
      );
    }
    if (adultActions.has(entry.action) && entry.outcome === "accept") {
      assert.doesNotMatch(
        entry.template,
        nonConsensualAccept,
        `non-consensual accept text in ${entry.id}: ${entry.template}`,
      );
    }
    if (!adultActions.has(entry.action) && !entry.adultOnly) {
      assert.doesNotMatch(
        entry.template,
        romanticOrIntimateContact,
        `unflagged intimate non-adult-relation entry ${entry.id}: ${entry.template}`,
      );
    }
  }
  for (const id of [
    "watch_movie:1",
    "watch_movie:4",
    "watch_movie:12",
    "photography:3",
    "photography:7",
    "photography:11",
    "kaltsit:4",
    "kaltsit:20",
    "kaltsit:22",
    "kaltsit:176",
  ]) {
    const entry = catalog.byId.get(id);
    assert.ok(entry, `expected audited entry ${id}`);
    assert.equal(entry.adultOnly, true, `audited intimate entry ${id} must declare adultOnly: true`);
  }
  assert.ok(catalog.byId.get("kaltsit:176")?.premises.includes("love_ge_3"));
  for (const entry of catalog.byId.values()) {
    const npcInitiated = entry.premises.includes("sys_1") || entry.premises.includes("sys_4");
    for (const npcName of ["阿米娅", "凯尔希"]) {
      const rendered = interpolateKojo(entry.template, {
        name: npcInitiated ? npcName : "博士",
        targetName: npcInitiated ? "博士" : npcName,
        playerName: "博士",
        sceneName: "博士办公室",
        sceneOtherName: npcName === "阿米娅" ? "凯尔希" : "阿米娅",
        bookName: "《罗德岛慢行札记》",
        foodName: "早餐",
        makeFoodTime: 20,
      });
      assert.doesNotMatch(rendered, /阿米娅博士|凯尔希博士|博士博士/, `invalid title in ${entry.id}: ${rendered}`);
      assert.doesNotMatch(rendered, /\{[^}]+\}/, `unresolved placeholder in ${entry.id}: ${rendered}`);
    }
  }
  const kaltsitLoverHand = catalog.byId.get("kaltsit:50");
  assert.ok(kaltsitLoverHand);
  assert.equal(kaltsitLoverHand.action, "talk.hand_in_hand");
  assert.equal(kaltsitLoverHand.adultOnly, true);
  assert.ok(kaltsitLoverHand.premises.includes("love_ge_3"));
  const kaltsitInvite = catalog.byId.get("kaltsit:27");
  assert.ok(kaltsitInvite);
  assert.equal(kaltsitInvite.action, "talk.invite_h");
  assert.equal(kaltsitInvite.outcome, "accept");
  assert.equal(kaltsitInvite.adultOnly, true);
  assert.deepEqual(kaltsitInvite.premises, ["sys_0", "love_ge_1"]);
  const kaltsitRefuse = catalog.byId.get("kaltsit:3");
  assert.ok(kaltsitRefuse);
  assert.equal(kaltsitRefuse.action, "talk.invite_h");
  assert.equal(kaltsitRefuse.outcome, "refuse");
  assert.deepEqual(kaltsitRefuse.premises, ["high_1", "sys_0", "love_0_or_le_2"]);
  assert.equal(catalog.byId.has("kaltsit:73"), false);
  assert.equal(catalog.byAction.get("talk.h_wait")?.length ?? 0, 0);
  assert.equal(catalog.byAction.get("talk.end_h.limit")?.length ?? 0, 0);
  for (const id of catalog.byId.keys()) {
    assert.equal(id.startsWith("making_out:"), false, `making_out entry ${id} must not be mapped to talk.h_wait`);
  }
  for (const action of ["talk.invite_h", "talk.end_h", "talk.end_h.tired", "talk.end_h.privacy"]) {
    assert.ok((catalog.byAction.get(action)?.length ?? 0) > 0, `expected original kojo for ${action}`);
  }
});

test("player-initiated follow, coffee, talk, and stroke never select sys_1 or invert titles", () => {
  let checked = false;
  const probe = definePlugin({
    id: "coffee_perspective_probe",
    requires: [worldPlugin, talkPlugin],
    contributions: [
      contribute(INSTRUCTIONS, "coffee_perspective_probe.check", (r, asm) => {
        if (checked) return [];
        for (const characterId of ["amiya", "kaltsit"] as const) {
          for (const action of ["stamina.coffee", "schedule.follow", "talk.talk"] as const) {
            const entry = chooseKojo(r, asm, { action, target: characterId });
            assert.ok(entry, `expected player kojo for ${action} with ${characterId}`);
            assert.equal(entry.premises.includes("sys_1"), false, `player ${action} matched sys_1 entry ${entry.id}`);
            assert.equal(entry.premises.includes("sys_4"), false, `player ${action} matched sys_4 entry ${entry.id}`);
            const text = renderKojo(r, asm, entry, {
              room: "lounge",
              target: characterId,
              action,
              startClock: 0,
            })
              .map((p) => p.text)
              .join("\n");
            assert.doesNotMatch(text, /阿米娅博士|凯尔希博士|博士博士|她能感受到清晨的凉意/);
          }
        }
        const kalStroke = chooseKojo(r, asm, { action: "talk.stroke", outcome: "accept", target: "kaltsit" });
        assert.ok(kalStroke);
        assert.equal(kalStroke.premises.includes("sys_1"), false, `player stroke matched sys_1 ${kalStroke.id}`);
        assert.equal(kalStroke.premises.includes("sys_4"), false, `player stroke matched sys_4 ${kalStroke.id}`);
        const strokeText = renderKojo(r, asm, kalStroke, {
          room: "office",
          target: "kaltsit",
          action: "talk.stroke",
          startClock: 0,
        })
          .map((p) => p.text)
          .join("\n");
        assert.doesNotMatch(strokeText, /凯尔希博士|博士博士/);
        checked = true;
        return [];
      }),
    ],
  });
  const session = sessionOf(rhodesIslandPlugin, favorabilityPlugin, talkPlugin, probe);
  assert.equal(checked, true);
  session.verifyIndexes();
});

test("rhodes_island, favorability, and talk each toggle off cleanly", () => {
  const mapOnly = sessionOf(rhodesIslandPlugin);
  assert.deepEqual(mapOnly.enabledPlugins, ["world", "rhodes_island"]);
  assert.equal(Object.hasOwn(mapOnly.snapshot.views, FAVORABILITY_VIEW.id), false);
  act(mapOnly, "world.move.corridor");
  act(mapOnly, "world.move.office");
  assert.deepEqual(
    mapOnly.snapshot.choices.map((c) => c.id),
    ["world.move.corridor", "world.lock_door"],
  );

  const noTalk = sessionOf(rhodesIslandPlugin, favorabilityPlugin);
  act(noTalk, "world.move.corridor");
  walk(noTalk, ...toCanteen);
  assert.equal(
    noTalk.snapshot.choices.some((c) => c.id.startsWith(TALK_ACTION)),
    false,
  );
  assert.deepEqual(noTalk.snapshot.views[FAVORABILITY_VIEW.id], { amiya: 0, kaltsit: 0 });

  const noMap = sessionOf(favorabilityPlugin, talkPlugin);
  assert.deepEqual(scene(noMap), { roomId: "", roomName: "未设定", characters: [] });
  assert.deepEqual(noMap.snapshot.choices, []);
  assert.deepEqual(noMap.snapshot.views[FAVORABILITY_VIEW.id], {});

  for (const session of [mapOnly, noTalk, noMap]) {
    assert.equal(session.crashed, false);
    session.verifyIndexes();
  }
});
