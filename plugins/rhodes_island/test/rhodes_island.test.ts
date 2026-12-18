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

test("rhodes_island registers the 4-room core map and starts the player in the dorm", () => {
  const world = resolveWorld(assemble([worldPlugin, rhodesIslandPlugin]));
  assert.deepEqual(
    [...world.rooms.values()].map((r) => [r.id, r.name, r.exits]),
    [
      ["dorm", "博士宿舍", ["corridor"]],
      ["corridor", "罗德岛走廊", ["dorm", "office", "canteen"]],
      ["office", "博士办公室", ["corridor"]],
      ["canteen", "罗德岛食堂", ["corridor"]],
    ],
  );
  assert.equal(world.playerName, "博士");
  assert.equal(world.playerStartRoom, "dorm");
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
    { kind: "text", text: "食堂里飘着热腾腾的饭菜香气，阿米娅端着餐盘向你挥了挥手。" },
    { kind: "speech", speaker: "阿米娅", text: "博士也来吃饭吗？食堂的厨师们最近换了新菜式，趁热吃才好补充体力哦。" },
  ]);

  act(session, "world.move.corridor");
  act(session, "world.move.office");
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
    const line = talk.story?.find((piece) => piece.kind === "speech");
    assert.equal(line?.speaker, "凯尔希");
    assert.notEqual(line?.text, previous);
    previous = line?.text;
    if (event?.kind === "story") events.push(`${i}:${event.notice?.[0]?.text}`);
  }
  assert.deepEqual(events, ["3:【干员事件】凯尔希的医嘱", "6:【干员事件】并肩而行"]);
  assert.deepEqual(session.snapshot.views[FAVORABILITY_VIEW.id], { amiya: 1, kaltsit: 7 });
  assert.equal(session.snapshot.now, 100);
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
