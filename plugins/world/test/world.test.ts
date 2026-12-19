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
  POSITIONS_VIEW,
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
    contribute(ROOMS, "tiny.office", { id: "office", name: "博士办公室", exits: [["corridor", 5]] }),
    contribute(ROOMS, "tiny.corridor", { id: "corridor", name: "罗德岛走廊", exits: [["office", 5]] }),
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
    playerName: "player",
    amiyaName: "阿米娅",
    playerRoom: "office",
    inheritedActors: [],
    officeNpcs: ["amiya"],
    corridorNpcs: [],
    allNpcs: ["amiya"],
    together: true,
  });
  assert.deepEqual(snapshots[1], {
    playerName: "player",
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
      { id: "constructor", name: "构造间", exits: [["toString", 5]] },
      { id: "toString", name: "字符间", exits: [["constructor", 5]] },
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

test("resolveWorld memoizes one catalog per assembly and collects rooms and characters", () => {
  const assembly = worldOf(
    mapPlugin(
      [
        {
          id: "a",
          name: "甲",
          exits: [
            ["b", 5],
            ["c", 5],
          ],
        },
        {
          id: "b",
          name: "乙",
          exits: [
            ["a", 5],
            ["d", 5],
          ],
        },
        {
          id: "c",
          name: "丙",
          exits: [
            ["a", 5],
            ["d", 5],
          ],
        },
        {
          id: "d",
          name: "丁",
          exits: [
            ["b", 5],
            ["c", 5],
            ["e", 5],
          ],
        },
        { id: "e", name: "戊", exits: [] },
        { id: "f", name: "己", exits: [["a", 5]] },
      ],
      [{ id: "npc", name: "路人", startRoom: "c" }],
    ),
  );
  const world = resolveWorld(assembly);
  assert.equal(resolveWorld(assembly), world);
  assert.notEqual(resolveWorld(assemble([worldPlugin])), world);
  assert.deepEqual([...world.rooms.keys()], ["a", "b", "c", "d", "e", "f"]);
  assert.equal(world.playerName, "");
  assert.equal(world.playerStartRoom, "a");
  assert.deepEqual(world.rooms.get("a")?.exits, [
    ["b", 5],
    ["c", 5],
  ]);
  assert.equal(world.characters.get("npc")?.startRoom, "c");
});

test("resolveWorld picks the player start from the last PLAYER_START, then the first room", () => {
  const rooms: readonly RoomDef[] = [
    { id: "a", name: "甲", exits: [["b", 5]] },
    { id: "b", name: "乙", exits: [["a", 5]] },
  ];
  assert.equal(resolveWorld(worldOf(mapPlugin(rooms))).playerStartRoom, "a");
  const overridden = resolveWorld(
    worldOf(mapPlugin(rooms, [], [{ name: "旅人", startRoom: "b" }, { startRoom: "a" }, { name: "访客" }])),
  );
  assert.equal(overridden.playerStartRoom, "a");
  assert.equal(overridden.playerName, "访客");

  const session = createSession({ assembly: worldOf(mapPlugin(rooms, [], [{ name: "访客", startRoom: "a" }])) });
  assert.equal((session.snapshot.views[SCENE_VIEW.id] as SceneView).roomId, "a");
});

test("resolveWorld fails loudly on invalid rooms, characters, and player starts", () => {
  const room = (id: string, exits: readonly string[] = []): RoomDef => ({
    id,
    name: id,
    exits: exits.map((to) => [to, 5]),
  });
  const ok = [room("a", ["b"]), room("b", ["a"])];
  const npc = (extra: Partial<CharacterDef>): CharacterDef => ({ id: "npc", name: "路人", startRoom: "a", ...extra });
  const cases: readonly (readonly [PluginDef, RegExp])[] = [
    [mapPlugin([room("")]), /room id/],
    [mapPlugin([{ id: "a", name: " 甲", exits: [] }]), /room name/],
    [mapPlugin([room("a"), room("a")]), /Duplicate room id "a"/],
    [mapPlugin([room("a", ["zzz"])]), /unknown room "zzz"/],
    [mapPlugin([room("a", ["a"])]), /cannot exit to itself/],
    [mapPlugin([room("a", ["b", "b"]), room("b")]), /exit twice/],
    [mapPlugin([{ id: "a", name: "甲", exits: [["b", 0]] }, room("b")]), /minutes/],
    [mapPlugin(ok, [npc({ id: "" })]), /character id/],
    [mapPlugin(ok, [npc({ name: "" })]), /character name/],
    [mapPlugin(ok, [npc({}), npc({})]), /Duplicate character id "npc"/],
    [mapPlugin(ok, [npc({ startRoom: "zzz" })]), /unknown room "zzz"/],
    [mapPlugin(ok, [], [{ startRoom: "zzz" }]), /unknown room "zzz"/],
    [mapPlugin(ok, [], [{ name: "" }]), /player name/],
  ];
  for (const [plugin, pattern] of cases) {
    assert.throws(() => resolveWorld(worldOf(plugin)), pattern);
    assert.throws(() => createSession({ assembly: worldOf(plugin) }), pattern);
  }
});

test("map moves describe only the next exit and its two rooms", () => {
  const world = resolveWorld(
    worldOf(
      mapPlugin([
        { id: "a", name: "A", exits: [["b", 5]] },
        {
          id: "b",
          name: "B",
          exits: [
            ["a", 5],
            ["c", 5],
          ],
        },
        { id: "c", name: "C", exits: [] },
      ]),
    ),
  );
  const move = world.moveToward("a", "c");
  assert.ok(move);
  assert.deepEqual(world.movementAt("a", move), { roomName: "A", direction: "departure" });
  assert.deepEqual(world.movementAt("b", move), { roomName: "B", direction: "arrival" });
  assert.equal(world.movementAt("c", move), null);
  assert.equal(world.moveToward("a", "a"), null);
  assert.equal(world.moveToward("c", "a"), null);
});

test("movement prioritizes the shortest route then the declared exit order", () => {
  const world = resolveWorld(
    worldOf(
      mapPlugin([
        {
          id: "a",
          name: "A",
          exits: [
            ["c", 5],
            ["b", 5],
            ["e", 5],
          ],
        },
        { id: "b", name: "B", exits: [["d", 5]] },
        {
          id: "c",
          name: "C",
          exits: [
            ["a", 5],
            ["d", 5],
            ["e", 5],
          ],
        },
        { id: "d", name: "D", exits: [] },
        { id: "e", name: "E", exits: [] },
      ]),
    ),
  );
  assert.deepEqual(world.moveToward("a", "d")?.args, { from: "a", to: "c" });
  assert.deepEqual(world.moveToward("a", "e")?.args, { from: "a", to: "e" });
  assert.equal(world.moveToward("d", "a"), null);
});

test("travel uses the fastest directed route and charges the actual minutes of each exit", () => {
  const assembly = worldOf(
    mapPlugin([
      {
        id: "a",
        name: "A",
        exits: [
          ["c", 8],
          ["b", 1],
        ],
      },
      { id: "b", name: "B", exits: [["c", 2]] },
      { id: "c", name: "C", exits: [["a", 4]] },
    ]),
  );
  assert.deepEqual(resolveWorld(assembly).moveToward("a", "c")?.args, { from: "a", to: "b" });
  const session = createSession({ assembly });
  for (const [to, now] of [
    ["b", 1],
    ["c", 3],
    ["a", 7],
    ["c", 15],
  ] as const) {
    const result = session.handle({ t: "act", choice: `world.move.${to}`, rev: session.snapshot.rev });
    assert.equal(result.status, 200);
    assert.equal(result.frame.snapshot.now, now);
  }
});

test("POSITIONS_VIEW reports every NPC room from world state and stays empty without characters", () => {
  const empty = createSession({ assembly: assemble([worldPlugin]) });
  assert.deepEqual(empty.snapshot.views[POSITIONS_VIEW.id], []);

  const session = createSession({
    assembly: worldOf(
      mapPlugin(
        [
          { id: "office", name: "博士办公室", exits: [["corridor", 5]] },
          { id: "corridor", name: "罗德岛走廊", exits: [["office", 5]] },
        ],
        [
          { id: "amiya", name: "阿米娅", startRoom: "office" },
          { id: "kaltsit", name: "凯尔希", startRoom: "corridor" },
        ],
      ),
    ),
  });
  assert.deepEqual(session.snapshot.views[POSITIONS_VIEW.id], [
    { id: "amiya", name: "阿米娅", roomId: "office", roomName: "博士办公室" },
    { id: "kaltsit", name: "凯尔希", roomId: "corridor", roomName: "罗德岛走廊" },
  ]);
});
