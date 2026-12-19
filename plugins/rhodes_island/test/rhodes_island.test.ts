import assert from "node:assert/strict";
import test from "node:test";
import { assemble, type PluginDef } from "@erark/base";
import { FAVORABILITY_VIEW, favorabilityPlugin } from "@erark/plugin-favorability";
import { DIALOGUES, resolveKojoCatalog, TALK_ACTION, talkPlugin } from "@erark/plugin-talk";
import { resolveWorld, SCENE_VIEW, type SceneView, worldPlugin } from "@erark/plugin-world";
import { createSession, type Session } from "@erark/session";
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
  assert.match(amiyaText, /“.*(全神贯注|罗德岛的领导者)/);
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
  const coveredPairs = new Set([...catalog.byId.values()].map((entry) => `${entry.action}:${entry.outcome ?? "*"}`));
  for (const [id, line] of assembly.entries(DIALOGUES)) {
    assert.equal(
      coveredPairs.has(`${line.action}:${line.outcome ?? "*"}`),
      false,
      `Hand-written dialogue ${id} must not shadow KOJO_BANKS`,
    );
  }
  const giftLines = assembly
    .entries(DIALOGUES)
    .filter(([, line]) => line.action === "talk.give_gift" && line.outcome === "accept" && !line.stages);
  const byChar = new Map(giftLines.map(([, line]) => [line.characterId, line.pieces.map((p) => p.text).join("")]));
  assert.match(byChar.get("amiya") ?? "", /日程本/);
  assert.match(byChar.get("kaltsit") ?? "", /烘焙度/);
  assert.notEqual(byChar.get("amiya"), byChar.get("kaltsit"));
  for (const excluded of ["amiya:68", "amiya:69", "amiya:70", "kaltsit:19"]) {
    assert.equal(catalog.byId.has(excluded), false, `ask_make_coffee entry ${excluded} must not map to stamina.coffee`);
  }
  const kaltsitLoverHand = catalog.byId.get("kaltsit:50");
  assert.ok(kaltsitLoverHand);
  assert.equal(kaltsitLoverHand.action, "talk.hand_in_hand");
  assert.equal(kaltsitLoverHand.adultOnly, true);
  assert.ok(kaltsitLoverHand.premises.includes("love_ge_3"));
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
