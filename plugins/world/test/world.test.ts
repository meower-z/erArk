import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import type { EntityField } from "@erark/kernel";
import { createSession, FIELDS, ON_TIME_ELAPSE, STATS } from "@erark/session";
import {
  AMIYA_ID,
  actorsInRoom,
  CORRIDOR_ID,
  exitsFrom,
  locationOf,
  nameOf,
  npcs,
  npcsInRoom,
  OFFICE_ID,
  roomDef,
  roomName,
  SCENE_VIEW,
  type SceneView,
  sameRoom,
  worldPlugin,
} from "../index.ts";

test("world initializes 博士 and 阿米娅 in 博士办公室 and supports 5-minute moves between rooms", () => {
  const session = createSession({ assembly: assemble([worldPlugin]) });
  session.verifyIndexes();

  const initial = session.handle({ t: "hello" });
  assert.equal(initial.status, 200);
  assert.deepEqual(initial.frame.enabledPlugins, ["world"]);
  assert.equal(initial.frame.snapshot.now, 0);
  assert.deepEqual(initial.frame.snapshot.views[SCENE_VIEW.id], {
    roomId: OFFICE_ID,
    roomName: "博士办公室",
    characters: [{ id: AMIYA_ID, name: "阿米娅" }],
  } satisfies SceneView);
  assert.deepEqual(initial.frame.snapshot.choices, [{ id: "world.move.corridor", label: "前往罗德岛走廊" }]);

  const toCorridor = session.handle({ t: "act", rev: 0, choice: "world.move.corridor" });
  assert.equal(toCorridor.status, 200);
  assert.equal(toCorridor.frame.snapshot.rev, 1);
  assert.equal(toCorridor.frame.snapshot.now, 5);
  assert.deepEqual(toCorridor.frame.snapshot.views[SCENE_VIEW.id], {
    roomId: CORRIDOR_ID,
    roomName: "罗德岛走廊",
    characters: [],
  } satisfies SceneView);
  assert.deepEqual(toCorridor.frame.snapshot.choices, [{ id: "world.move.office", label: "前往博士办公室" }]);
  assert.deepEqual(toCorridor.frame.packets, [
    {
      kind: "story",
      facts: { now: 5, actor: "player", action: "world.move", room: CORRIDOR_ID },
      notice: [{ kind: "text", text: "来到了罗德岛走廊。" }],
    },
  ]);
  session.verifyIndexes();

  const backToOffice = session.handle({ t: "act", rev: 1, choice: "world.move.office" });
  assert.equal(backToOffice.status, 200);
  assert.equal(backToOffice.frame.snapshot.rev, 2);
  assert.equal(backToOffice.frame.snapshot.now, 10);
  assert.deepEqual(backToOffice.frame.snapshot.views[SCENE_VIEW.id], {
    roomId: OFFICE_ID,
    roomName: "博士办公室",
    characters: [{ id: AMIYA_ID, name: "阿米娅" }],
  } satisfies SceneView);
  session.verifyIndexes();
});

test("world read helpers expose room, actor, and index queries for downstream plugins", () => {
  const snapshots: Array<{
    readonly playerName: string;
    readonly amiyaName: string;
    readonly officeActors: readonly string[];
    readonly corridorActors: readonly string[];
    readonly inheritedActors: readonly string[];
    readonly officeNpcs: readonly string[];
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
          amiyaName: nameOf(r, AMIYA_ID),
          officeActors: [...actorsInRoom(r, OFFICE_ID)],
          corridorActors: [...actorsInRoom(r, CORRIDOR_ID)],
          inheritedActors: ["toString", "constructor", "__proto__"].flatMap((id) => [...npcsInRoom(r, id)]),
          officeNpcs: [...npcsInRoom(r, OFFICE_ID)],
          allNpcs: [...npcs(r)],
          together: sameRoom(r, r.playerId, AMIYA_ID),
        });
        assert.equal(locationOf(r, AMIYA_ID), OFFICE_ID);
        return [];
      }),
    ],
  });

  const session = createSession({ assembly: assemble([worldPlugin, observer]) });
  session.handle({ t: "act", rev: 0, choice: "world.move.corridor" });

  assert.equal(snapshots.length, 2);
  assert.deepEqual(snapshots[0], {
    playerName: "博士",
    amiyaName: "阿米娅",
    officeActors: [AMIYA_ID, "player"],
    corridorActors: [],
    inheritedActors: [],
    officeNpcs: [AMIYA_ID],
    allNpcs: [AMIYA_ID],
    together: true,
  });
  assert.deepEqual(snapshots[1], {
    playerName: "博士",
    amiyaName: "阿米娅",
    officeActors: [AMIYA_ID],
    corridorActors: ["player"],
    inheritedActors: [],
    officeNpcs: [AMIYA_ID],
    allNpcs: [AMIYA_ID],
    together: false,
  });

  assert.equal(roomDef(OFFICE_ID)?.name, "博士办公室");
  assert.equal(roomDef("missing"), undefined);
  assert.equal(roomName(CORRIDOR_ID), "罗德岛走廊");
  assert.equal(roomName("unknown"), "unknown");
  assert.deepEqual(exitsFrom(OFFICE_ID), [CORRIDOR_ID]);
  assert.deepEqual(exitsFrom("unknown"), []);
});

test("world rejects unreachable move targets and stale choices", () => {
  const session = createSession({ assembly: assemble([worldPlugin]) });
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
  const assembly = assemble([worldPlugin, relocator]);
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
