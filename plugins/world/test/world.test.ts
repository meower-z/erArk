import assert from "node:assert/strict";
import test from "node:test";
import { type Assembly, assemble, contribute, definePlugin, type PluginDef } from "@erark/base";
import type { EntityField } from "@erark/kernel";
import { createSession, FIELDS, ON_TIME_ELAPSE, STATS } from "@erark/session";
import {
  CHARACTERS,
  type CharacterDef,
  locationOf,
  nameOf,
  npcs,
  npcsInRoom,
  PLAYER_START,
  ROOMS,
  type RoomDef,
  resolveWorld,
  SCENE_VIEW,
  type SceneView,
  sameRoom,
  worldPlugin,
} from "../index.ts";

const tinyMap = definePlugin({
  id: "tiny",
  requires: [worldPlugin],
  contributions: [
    contribute(ROOMS, "tiny.office", { id: "office", name: "博士办公室", exits: ["corridor"], tags: ["start"] }),
    contribute(ROOMS, "tiny.corridor", { id: "corridor", name: "罗德岛走廊", exits: ["office"] }),
    contribute(CHARACTERS, "tiny.amiya", { id: "amiya", name: "阿米娅", startRoom: "office" }),
  ],
});

function mapPlugin(
  rooms: readonly RoomDef[],
  characters: readonly CharacterDef[] = [],
  starts: readonly { readonly name?: string; readonly startRoom?: string }[] = [],
): PluginDef {
  return definePlugin({
    id: "map",
    requires: [worldPlugin],
    contributions: [
      ...rooms.map((room, i) => contribute(ROOMS, `map.room${i}`, room)),
      ...characters.map((c, i) => contribute(CHARACTERS, `map.char${i}`, c)),
      ...starts.map((start, i) => contribute(PLAYER_START, `map.start${i}`, start)),
    ],
  });
}

function worldOf(...plugins: PluginDef[]): Assembly {
  return assemble([worldPlugin, ...plugins]);
}

test("world loads a custom tiny map and supports 5-minute moves between its rooms", () => {
  const session = createSession({ assembly: worldOf(tinyMap) });
  session.verifyIndexes();

  const initial = session.handle({ t: "hello" });
  assert.equal(initial.status, 200);
  assert.deepEqual(initial.frame.enabledPlugins, ["world", "tiny"]);
  assert.equal(initial.frame.snapshot.now, 0);
  assert.deepEqual(initial.frame.snapshot.views[SCENE_VIEW.id], {
    roomId: "office",
    roomName: "博士办公室",
    characters: [{ id: "amiya", name: "阿米娅" }],
  } satisfies SceneView);
  assert.deepEqual(initial.frame.snapshot.choices, [{ id: "world.move.corridor", label: "前往罗德岛走廊" }]);

  const toCorridor = session.handle({ t: "act", rev: 0, choice: "world.move.corridor" });
  assert.equal(toCorridor.status, 200);
  assert.equal(toCorridor.frame.snapshot.rev, 1);
  assert.equal(toCorridor.frame.snapshot.now, 5);
  assert.deepEqual(toCorridor.frame.snapshot.views[SCENE_VIEW.id], {
    roomId: "corridor",
    roomName: "罗德岛走廊",
    characters: [],
  } satisfies SceneView);
  assert.deepEqual(toCorridor.frame.snapshot.choices, [{ id: "world.move.office", label: "前往博士办公室" }]);
  assert.deepEqual(toCorridor.frame.packets, [
    {
      kind: "story",
      facts: { now: 5, actor: "player", action: "world.move", room: "corridor" },
      notice: [{ kind: "text", text: "来到了罗德岛走廊。" }],
    },
  ]);
  session.verifyIndexes();

  const backToOffice = session.handle({ t: "act", rev: 1, choice: "world.move.office" });
  assert.equal(backToOffice.status, 200);
  assert.equal(backToOffice.frame.snapshot.rev, 2);
  assert.equal(backToOffice.frame.snapshot.now, 10);
  assert.deepEqual(backToOffice.frame.snapshot.views[SCENE_VIEW.id], {
    roomId: "office",
    roomName: "博士办公室",
    characters: [{ id: "amiya", name: "阿米娅" }],
  } satisfies SceneView);
  session.verifyIndexes();
});

test("world read helpers expose room, actor, and index queries for downstream plugins", () => {
  const snapshots: Array<{
    readonly playerName: string;
    readonly amiyaName: string;
    readonly playerRoom: string;
    readonly inheritedActors: readonly string[];
    readonly officeNpcs: readonly string[];
    readonly corridorNpcs: readonly string[];
    readonly allNpcs: readonly string[];
    readonly together: boolean;
  }> = [];

  const observer = definePlugin({
    id: "observer",
    requires: [worldPlugin],
    contributions: [
      contribute(STATS, "observer.capture", (r) => {
        snapshots.push({
          playerName: nameOf(r, r.playerId),
          amiyaName: nameOf(r, "amiya"),
          playerRoom: locationOf(r, r.playerId),
          inheritedActors: ["toString", "constructor", "__proto__"].flatMap((id) => [...npcsInRoom(r, id)]),
          officeNpcs: [...npcsInRoom(r, "office")],
          corridorNpcs: [...npcsInRoom(r, "corridor")],
          allNpcs: [...npcs(r)],
          together: sameRoom(r, r.playerId, "amiya"),
        });
        assert.equal(locationOf(r, "amiya"), "office");
        return [];
      }),
    ],
  });

  const session = createSession({ assembly: assemble([worldPlugin, tinyMap, observer]) });
  session.handle({ t: "act", rev: 0, choice: "world.move.corridor" });

  assert.equal(snapshots.length, 2);
  assert.deepEqual(snapshots[0], {
    playerName: "博士",
    amiyaName: "阿米娅",
    playerRoom: "office",
    inheritedActors: [],
    officeNpcs: ["amiya"],
    corridorNpcs: [],
    allNpcs: ["amiya"],
    together: true,
  });
  assert.deepEqual(snapshots[1], {
    playerName: "博士",
    amiyaName: "阿米娅",
    playerRoom: "corridor",
    inheritedActors: [],
    officeNpcs: ["amiya"],
    corridorNpcs: [],
    allNpcs: ["amiya"],
    together: false,
  });
});

test("world rejects unreachable move targets and stale choices", () => {
  const session = createSession({ assembly: worldOf(tinyMap) });
  const badChoice = session.handle({ t: "act", rev: 0, choice: "world.move.office" });
  assert.equal(badChoice.status, 409);
  assert.equal(session.snapshot.now, 0);
});

test("world.move completes without crashing if the player relocates mid-move", () => {
  let locationField: EntityField<string> | undefined;
  const relocator = definePlugin({
    id: "relocator",
    requires: [worldPlugin],
    contributions: [
      contribute(ON_TIME_ELAPSE, "relocator.move", (w) => {
        if (locationField !== undefined) w.setEntity(locationField, w.playerId, "corridor");
      }),
    ],
  });
  const assembly = assemble([worldPlugin, tinyMap, relocator]);
  const rawLocation = assembly.get(FIELDS, "world.location");
  assert.equal(rawLocation?.kind, "entityField");
  locationField = rawLocation as EntityField<string>;

  const session = createSession({ assembly });
  const moved = session.handle({ t: "act", rev: 0, choice: "world.move.corridor" });
  assert.equal(moved.status, 200);
  assert.equal(session.crashed, false);
  assert.equal(moved.frame.snapshot.now, 5);
  assert.deepEqual(moved.frame.snapshot.views[SCENE_VIEW.id], {
    roomId: "corridor",
    roomName: "罗德岛走廊",
    characters: [],
  } satisfies SceneView);
  assert.deepEqual(moved.frame.packets, [
    {
      kind: "story",
      facts: { now: 5, actor: "player", action: "world.move", room: "corridor" },
      notice: [{ kind: "text", text: "来到了罗德岛走廊。" }],
    },
  ]);
  session.verifyIndexes();
});

test("world runs cleanly with zero registered rooms", () => {
  const assembly = assemble([worldPlugin]);
  assert.equal(resolveWorld(assembly).rooms.size, 0);
  assert.equal(resolveWorld(assembly).playerStartRoom, "");
  const session = createSession({ assembly });
  const hello = session.handle({ t: "hello" });
  assert.equal(hello.status, 200);
  assert.deepEqual(hello.frame.snapshot.views[SCENE_VIEW.id], {
    roomId: "",
    roomName: "未设定",
    characters: [],
  } satisfies SceneView);
  assert.deepEqual(hello.frame.snapshot.choices, []);
  assert.equal(session.crashed, false);
  session.verifyIndexes();
});

test("world indexes actors in rooms whose ids shadow Object.prototype keys", () => {
  const map = mapPlugin(
    [
      { id: "constructor", name: "构造间", exits: ["toString"], tags: ["start"] },
      { id: "toString", name: "字符间", exits: ["constructor"] },
    ],
    [{ id: "amiya", name: "阿米娅", startRoom: "constructor" }],
  );
  const session = createSession({ assembly: worldOf(map) });
  assert.deepEqual(session.handle({ t: "hello" }).frame.snapshot.views[SCENE_VIEW.id], {
    roomId: "constructor",
    roomName: "构造间",
    characters: [{ id: "amiya", name: "阿米娅" }],
  } satisfies SceneView);
  const moved = session.handle({ t: "act", rev: 0, choice: "world.move.toString" });
  assert.equal(moved.status, 200);
  assert.deepEqual(moved.frame.snapshot.views[SCENE_VIEW.id], {
    roomId: "toString",
    roomName: "字符间",
    characters: [],
  } satisfies SceneView);
  assert.equal(session.crashed, false);
  session.verifyIndexes();
});

test("resolveWorld memoizes one catalog per assembly and answers room, tag, and character queries", () => {
  const assembly = worldOf(
    mapPlugin(
      [
        { id: "a", name: "甲", exits: ["b", "c"] },
        { id: "b", name: "乙", exits: ["a", "d"], tags: ["start", "rest"] },
        { id: "c", name: "丙", exits: ["a", "d"], tags: ["rest"] },
        { id: "d", name: "丁", exits: ["b", "c", "e"] },
        { id: "e", name: "戊", exits: [] },
        { id: "f", name: "己", exits: ["a"] },
      ],
      [{ id: "npc", name: "路人", startRoom: "c", homeRoom: "d", talkLines: ["你好。"] }],
    ),
  );
  const world = resolveWorld(assembly);
  assert.equal(resolveWorld(assembly), world);
  assert.notEqual(resolveWorld(assemble([worldPlugin])), world);
  assert.deepEqual([...world.rooms.keys()], ["a", "b", "c", "d", "e", "f"]);
  assert.equal(world.playerName, "博士");
  assert.equal(world.playerStartRoom, "b");
  assert.equal(world.roomDef("c")?.name, "丙");
  assert.equal(world.roomDef("zzz"), undefined);
  assert.equal(world.roomName("d"), "丁");
  assert.equal(world.roomName("zzz"), "zzz");
  assert.deepEqual(world.exitsFrom("a"), ["b", "c"]);
  assert.deepEqual(world.exitsFrom("zzz"), []);
  assert.equal(world.roomHasTag("c", "rest"), true);
  assert.equal(world.roomHasTag("a", "rest"), false);
  assert.equal(world.roomHasTag("zzz", "rest"), false);
  assert.deepEqual(world.roomsWithTag("rest"), ["b", "c"]);
  assert.deepEqual(world.roomsWithTag("none"), []);
  assert.equal(world.nextStepToward("a", "d"), "b");
  assert.equal(world.nextStepToward("a", "e"), "b");
  assert.equal(world.nextStepToward("c", "e"), "d");
  assert.equal(world.nextStepToward("f", "e"), "a");
  assert.equal(world.nextStepToward("a", "c"), "c");
  assert.equal(world.nextStepToward("a", "a"), undefined);
  assert.equal(world.nextStepToward("e", "a"), undefined);
  assert.equal(world.nextStepToward("a", "f"), undefined);
  assert.equal(world.nextStepToward("a", "zzz"), undefined);
  assert.equal(world.characterDef("npc")?.homeRoom, "d");
  assert.equal(world.characterDef("ghost"), undefined);
});

test("resolveWorld picks the player start from PLAYER_START, then the start tag, then the first room", () => {
  const rooms: readonly RoomDef[] = [
    { id: "a", name: "甲", exits: ["b"] },
    { id: "b", name: "乙", exits: ["a"], tags: ["start"] },
  ];
  assert.equal(resolveWorld(worldOf(mapPlugin(rooms))).playerStartRoom, "b");
  assert.equal(resolveWorld(worldOf(mapPlugin([{ id: "a", name: "甲", exits: [] }]))).playerStartRoom, "a");
  const overridden = resolveWorld(
    worldOf(mapPlugin(rooms, [], [{ name: "旅人", startRoom: "b" }, { startRoom: "a" }, { name: "访客" }])),
  );
  assert.equal(overridden.playerStartRoom, "a");
  assert.equal(overridden.playerName, "访客");

  const session = createSession({ assembly: worldOf(mapPlugin(rooms, [], [{ name: "访客", startRoom: "a" }])) });
  assert.equal((session.snapshot.views[SCENE_VIEW.id] as SceneView).roomId, "a");
});

test("resolveWorld fails loudly on invalid rooms, characters, schedules, and player starts", () => {
  const room = (id: string, exits: readonly string[] = []): RoomDef => ({ id, name: id, exits });
  const ok = [room("a", ["b"]), room("b", ["a"])];
  const npc = (extra: Partial<CharacterDef>): CharacterDef => ({ id: "npc", name: "路人", startRoom: "a", ...extra });
  const slot = { startMinute: 0, endMinute: 60, room: "a", activity: "值守" };
  const cases: readonly (readonly [PluginDef, RegExp])[] = [
    [mapPlugin([room("")]), /room id/],
    [mapPlugin([{ id: "a", name: " 甲", exits: [] }]), /room name/],
    [mapPlugin([room("a"), room("a")]), /Duplicate room id "a"/],
    [mapPlugin([room("a", ["zzz"])]), /unknown room "zzz"/],
    [mapPlugin([room("a", ["a"])]), /cannot exit to itself/],
    [mapPlugin([room("a", ["b", "b"]), room("b")]), /exit twice/],
    [mapPlugin(ok, [npc({ id: "" })]), /character id/],
    [mapPlugin(ok, [npc({ name: "" })]), /character name/],
    [mapPlugin(ok, [npc({}), npc({})]), /Duplicate character id "npc"/],
    [mapPlugin(ok, [npc({ startRoom: "zzz" })]), /unknown room "zzz"/],
    [mapPlugin(ok, [npc({ homeRoom: "zzz" })]), /unknown room "zzz"/],
    [mapPlugin(ok, [npc({ schedule: [{ ...slot, room: "zzz" }] })]), /unknown room "zzz"/],
    [mapPlugin(ok, [npc({ schedule: [{ ...slot, startMinute: -1 }] })]), /invalid schedule slot/],
    [mapPlugin(ok, [npc({ schedule: [{ ...slot, startMinute: 60 }] })]), /invalid schedule slot/],
    [mapPlugin(ok, [npc({ schedule: [{ ...slot, endMinute: 1441 }] })]), /invalid schedule slot/],
    [mapPlugin(ok, [npc({ schedule: [{ ...slot, endMinute: Number.NaN }] })]), /invalid schedule slot/],
    [mapPlugin(ok, [npc({ schedule: [{ ...slot, activity: " " }] })]), /schedule activity/],
    [mapPlugin(ok, [], [{ startRoom: "zzz" }]), /unknown room "zzz"/],
    [mapPlugin(ok, [], [{ name: "" }]), /player name/],
  ];
  for (const [plugin, pattern] of cases) {
    assert.throws(() => resolveWorld(worldOf(plugin)), pattern);
    assert.throws(() => createSession({ assembly: worldOf(plugin) }), pattern);
  }
});
