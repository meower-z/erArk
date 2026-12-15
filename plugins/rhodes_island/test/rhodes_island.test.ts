import assert from "node:assert/strict";
import test from "node:test";
import { assemble, type PluginDef } from "@erark/base";
import { FAVORABILITY_VIEW, favorabilityPlugin } from "@erark/plugin-favorability";
import { TALK_ACTION, talkPlugin } from "@erark/plugin-talk";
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

test("rhodes_island registers the 4-room core map with tags and BFS routes", () => {
  const world = resolveWorld(assemble([worldPlugin, rhodesIslandPlugin]));
  assert.deepEqual(
    [...world.rooms.values()].map((r) => [r.id, r.name, r.exits, r.tags]),
    [
      ["dorm", "博士宿舍", ["corridor"], ["start", "sleep", "rest"]],
      ["corridor", "罗德岛走廊", ["dorm", "office", "canteen"], []],
      ["office", "博士办公室", ["corridor"], ["rest", "work"]],
      ["canteen", "罗德岛食堂", ["corridor"], ["rest", "meal"]],
    ],
  );
  assert.equal(world.playerName, "博士");
  assert.equal(world.playerStartRoom, "dorm");
  assert.deepEqual(world.roomsWithTag("rest"), ["dorm", "office", "canteen"]);
  assert.deepEqual(world.roomsWithTag("sleep"), ["dorm"]);
  assert.deepEqual(world.roomsWithTag("work"), ["office"]);
  assert.deepEqual(world.roomsWithTag("meal"), ["canteen"]);
  assert.equal(world.nextStepToward("dorm", "canteen"), "corridor");
  assert.equal(world.nextStepToward("canteen", "office"), "corridor");
  assert.equal(world.nextStepToward("corridor", "dorm"), "dorm");
  assert.equal(world.nextStepToward("office", "office"), undefined);
});

test("rhodes_island registers Amiya and Kal'tsit with day-covering schedules and distinct talk lines", () => {
  const world = resolveWorld(assemble([worldPlugin, rhodesIslandPlugin]));
  assert.deepEqual([...world.characters.keys()], ["amiya", "kaltsit"]);
  const amiya = world.characterDef("amiya");
  const kaltsit = world.characterDef("kaltsit");
  assert.deepEqual([amiya?.name, amiya?.startRoom, amiya?.homeRoom], ["阿米娅", "canteen", "office"]);
  assert.deepEqual([kaltsit?.name, kaltsit?.startRoom, kaltsit?.homeRoom], ["凯尔希", "office", "office"]);
  for (const def of [amiya, kaltsit]) {
    const slots = def?.schedule ?? [];
    assert.equal(slots.length, 8);
    assert.equal(slots[0]?.startMinute, 0);
    assert.equal(slots.at(-1)?.endMinute, 1440);
    for (let i = 1; i < slots.length; i += 1) assert.equal(slots[i]?.startMinute, slots[i - 1]?.endMinute);
    assert.equal(def?.talkLines?.length, 3);
  }
  assert.equal(new Set([...(amiya?.talkLines ?? []), ...(kaltsit?.talkLines ?? [])]).size, 6);
});

test("the default daily map starts the player in the dorm and lets them talk to Amiya and Kal'tsit", () => {
  const session = sessionOf(rhodesIslandPlugin, favorabilityPlugin, talkPlugin);
  assert.deepEqual(scene(session), { roomId: "dorm", roomName: "博士宿舍", characters: [] });
  assert.deepEqual(session.snapshot.choices, [{ id: "world.move.corridor", label: "前往罗德岛走廊" }]);
  assert.deepEqual(session.snapshot.views[FAVORABILITY_VIEW.id], { amiya: 0, kaltsit: 0 });

  act(session, "world.move.corridor");
  assert.deepEqual(
    session.snapshot.choices.map((c) => c.label),
    ["前往博士宿舍", "前往博士办公室", "前往罗德岛食堂"],
  );
  act(session, "world.move.canteen");
  assert.deepEqual(scene(session).characters, [{ id: "amiya", name: "阿米娅" }]);
  const amiyaTalk = act(session, `${TALK_ACTION}.amiya`);
  assert.deepEqual(amiyaTalk.frame.packets[0]?.kind === "story" ? amiyaTalk.frame.packets[0].story : undefined, [
    { kind: "speech", speaker: "阿米娅", text: "博士，刚才整理完今天的日程，正好能和您多聊一会儿。" },
  ]);

  act(session, "world.move.corridor");
  act(session, "world.move.office");
  assert.deepEqual(scene(session), {
    roomId: "office",
    roomName: "博士办公室",
    characters: [{ id: "kaltsit", name: "凯尔希" }],
  });
  const lines: string[] = [];
  for (let i = 0; i < 4; i += 1) {
    const packet = act(session, `${TALK_ACTION}.kaltsit`).frame.packets[0];
    const piece = packet?.kind === "story" ? packet.story?.[0] : undefined;
    lines.push(piece?.kind === "speech" ? `${piece.speaker}:${piece.text}` : "");
  }
  assert.deepEqual(lines, [
    "凯尔希:博士，各部门的常规报告已经汇总完毕，没有异常情况。",
    "凯尔希:罗德岛的运转需要保持规律的节奏，你也别忘了留意自己的精力。",
    "凯尔希:既然你抽空过来，那我们就把近期的值守安排再核对一遍吧。",
    "凯尔希:既然你抽空过来，那我们就把近期的值守安排再核对一遍吧。",
  ]);
  assert.deepEqual(session.snapshot.views[FAVORABILITY_VIEW.id], { amiya: 1, kaltsit: 4 });
  assert.equal(session.snapshot.now, 70);
  assert.equal(session.crashed, false);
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
    ["world.move.corridor"],
  );

  const noTalk = sessionOf(rhodesIslandPlugin, favorabilityPlugin);
  act(noTalk, "world.move.corridor");
  act(noTalk, "world.move.canteen");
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
