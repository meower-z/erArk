import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin, type PluginDef } from "@erark/base";
import { defineView, type SaveSlot } from "@erark/protocol";
import { ACTIONS, contributeView, createSession, INSTRUCTIONS, type Session, type SlotStorage } from "@erark/session";
import {
  CHARACTERS,
  canEnterRoom,
  DOOR_VIEW,
  type DoorView,
  doorStateOf,
  doorTypeOf,
  isCubicleClosed,
  isDoorLocked,
  LOCK_DOOR_ACTION,
  LOCK_DOOR_LABEL,
  lockDoor,
  moveTowardFor,
  PLAYER_START,
  ROOMS,
  type RoomDef,
  resolveWorld,
  SCENE_VIEW,
  type SceneView,
  UNLOCK_DOOR_ACTION,
  UNLOCK_DOOR_LABEL,
  unlockDoor,
  worldPlugin,
} from "../index.ts";

function memoryStorage(): SlotStorage {
  const slots = new Map<SaveSlot, string>();
  return {
    read: (id) => slots.get(id) ?? null,
    write: (id, content) => {
      slots.set(id, content);
    },
    delete: (id) => slots.delete(id),
  };
}

function act(session: Session, choice: string) {
  const res = session.handle({ t: "act", rev: session.snapshot.rev, choice });
  assert.equal(res.status, 200, `choice ${choice}`);
  return res.frame;
}

function doorView(session: Session): DoorView {
  return session.snapshot.views[DOOR_VIEW.id] as DoorView;
}

type ProbeView = {
  readonly loungeState: string;
  readonly loungeCubicleClosed: boolean;
  readonly loungeLocked: boolean;
  readonly npcCanEnterLounge: boolean;
  readonly playerCanEnterLounge: boolean;
  readonly playerCanEnterKitchen: boolean;
  readonly detourNextTo: string | null;
  readonly dormLocked: boolean;
  readonly npcCanEnterDorm: boolean;
  readonly playerCanEnterDorm: boolean;
};

const PROBE_VIEW = defineView<ProbeView>("door_fixture.probe");

function probe(session: Session): ProbeView {
  return session.snapshot.views[PROBE_VIEW.id] as ProbeView;
}

function makeDoorMap(): PluginDef {
  const rooms: readonly RoomDef[] = [
    { id: "dorm", name: "博士房间", exits: [["corridor", 1]], door: "room", owner: "player" },
    {
      id: "corridor",
      name: "走廊",
      exits: [
        ["dorm", 1],
        ["kitchen", 1],
        ["lounge", 1],
        ["detour", 2],
      ],
    },
    {
      id: "kitchen",
      name: "厨房",
      exits: [
        ["corridor", 1],
        ["pantry", 1],
      ],
      door: "room",
    },
    {
      id: "detour",
      name: "侧廊",
      exits: [
        ["corridor", 2],
        ["pantry", 2],
      ],
    },
    {
      id: "pantry",
      name: "茶水间",
      exits: [
        ["kitchen", 1],
        ["detour", 2],
      ],
      door: "room",
    },
    { id: "lounge", name: "休息室", exits: [["corridor", 1]], door: "cubicle" },
  ];
  return definePlugin({
    id: "door_fixture",
    requires: [worldPlugin],
    contributions: [
      contribute(PLAYER_START, "door_fixture.start", { name: "博士", startRoom: "dorm" }),
      ...rooms.map((room) => contribute(ROOMS, `door_fixture.${room.id}`, room)),
      contribute(CHARACTERS, "door_fixture.npc", { id: "npc", name: "干员", startRoom: "kitchen" }),
      contribute(ACTIONS, "door_fixture.lock_room", {
        duration: () => 1,
        end: (w, _actor, activity, assembly) => {
          const roomId =
            activity.args && typeof activity.args === "object" && "room" in activity.args
              ? String(activity.args.room)
              : "";
          lockDoor(w, assembly, roomId);
        },
      }),
      contribute(ACTIONS, "door_fixture.unlock_room", {
        duration: () => 1,
        end: (w, _actor, activity) => {
          const roomId =
            activity.args && typeof activity.args === "object" && "room" in activity.args
              ? String(activity.args.room)
              : "";
          unlockDoor(w, roomId);
        },
      }),
      contribute(ACTIONS, "door_fixture.remove_npc", {
        duration: () => 1,
        end: (w) => {
          w.removeActor("npc");
        },
      }),
      contribute(INSTRUCTIONS, "door_fixture.ops", () => [
        {
          id: "door_fixture.lock_kitchen",
          label: "锁厨房",
          action: "door_fixture.lock_room",
          args: { room: "kitchen" },
        },
        {
          id: "door_fixture.lock_lounge",
          label: "关休息室隔间",
          action: "door_fixture.lock_room",
          args: { room: "lounge" },
        },
        {
          id: "door_fixture.lock_corridor",
          label: "锁走廊",
          action: "door_fixture.lock_room",
          args: { room: "corridor" },
        },
        {
          id: "door_fixture.unlock_kitchen",
          label: "解厨房",
          action: "door_fixture.unlock_room",
          args: { room: "kitchen" },
        },
        { id: "door_fixture.remove_npc", label: "移除干员", action: "door_fixture.remove_npc" },
      ]),
      contributeView(PROBE_VIEW, (r, assembly) => {
        const next = moveTowardFor(r, assembly, r.playerId, "pantry");
        const nextTo =
          next?.args && typeof next.args === "object" && !Array.isArray(next.args) && "to" in next.args
            ? String(next.args.to)
            : null;
        return {
          loungeState: doorStateOf(r, assembly, "lounge"),
          loungeCubicleClosed: isCubicleClosed(r, assembly, "lounge"),
          loungeLocked: isDoorLocked(r, assembly, "lounge"),
          npcCanEnterLounge: canEnterRoom(r, assembly, "npc", "lounge"),
          playerCanEnterLounge: canEnterRoom(r, assembly, r.playerId, "lounge"),
          playerCanEnterKitchen: canEnterRoom(r, assembly, r.playerId, "kitchen"),
          detourNextTo: nextTo,
          dormLocked: isDoorLocked(r, assembly, "dorm"),
          npcCanEnterDorm: canEnterRoom(r, assembly, "npc", "dorm"),
          playerCanEnterDorm: canEnterRoom(r, assembly, r.playerId, "dorm"),
        };
      }),
    ],
  });
}

test("resolveWorld validates room door types and owners", () => {
  const badDoor = definePlugin({
    id: "bad_door",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "bad_door.a", {
        id: "a",
        name: "甲",
        exits: [],
        door: "vault" as unknown as "room",
      }),
    ],
  });
  const badOwner = definePlugin({
    id: "bad_owner",
    requires: [worldPlugin],
    contributions: [contribute(ROOMS, "bad_owner.a", { id: "a", name: "甲", exits: [], door: "room", owner: " " })],
  });
  assert.throws(() => resolveWorld(assemble([worldPlugin, badDoor])), /Invalid door type/);
  assert.throws(() => resolveWorld(assemble([worldPlugin, badOwner])), /room owner/);
});

test("whole-room inner lock locks, unlocks, narrates, and distinguishes room vs cubicle vs open rooms", () => {
  const assembly = assemble([worldPlugin, makeDoorMap()]);
  const session = createSession({ assembly });

  assert.equal(doorTypeOf(assembly, "dorm"), "room");
  assert.equal(doorTypeOf(assembly, "lounge"), "cubicle");
  assert.equal(doorTypeOf(assembly, "corridor"), "none");

  assert.deepEqual(doorView(session), { roomId: "dorm", type: "room", state: "open", blockedRooms: [] });
  assert.deepEqual(
    session.snapshot.choices.find((c) => c.id === LOCK_DOOR_ACTION),
    { id: LOCK_DOOR_ACTION, label: LOCK_DOOR_LABEL },
  );
  assert.equal(
    session.snapshot.choices.some((c) => c.id === UNLOCK_DOOR_ACTION),
    false,
  );

  const locked = act(session, LOCK_DOOR_ACTION);
  assert.equal(session.snapshot.now, 1);
  assert.deepEqual(doorView(session), { roomId: "dorm", type: "room", state: "room", blockedRooms: [] });
  assert.deepEqual(locked.packets, [
    {
      kind: "story",
      facts: { now: 1, actor: "player", action: LOCK_DOOR_ACTION, room: "dorm" },
      notice: [{ kind: "text", text: "你锁上了博士房间的内侧门锁。" }],
    },
  ]);
  assert.equal(
    session.snapshot.choices.some((c) => c.id === LOCK_DOOR_ACTION),
    false,
  );
  assert.deepEqual(
    session.snapshot.choices.find((c) => c.id === UNLOCK_DOOR_ACTION),
    { id: UNLOCK_DOOR_ACTION, label: UNLOCK_DOOR_LABEL },
  );
  assert.equal(session.handle({ t: "act", rev: session.snapshot.rev, choice: LOCK_DOOR_ACTION }).status, 409);

  const unlocked = act(session, UNLOCK_DOOR_ACTION);
  assert.equal(session.snapshot.now, 2);
  assert.deepEqual(doorView(session), { roomId: "dorm", type: "room", state: "open", blockedRooms: [] });
  assert.deepEqual(unlocked.packets, [
    {
      kind: "story",
      facts: { now: 2, actor: "player", action: UNLOCK_DOOR_ACTION, room: "dorm" },
      notice: [{ kind: "text", text: "你解开了博士房间的内侧门锁。" }],
    },
  ]);
  assert.equal(session.handle({ t: "act", rev: session.snapshot.rev, choice: UNLOCK_DOOR_ACTION }).status, 409);

  // Move to open corridor (door: "none"): no lock or unlock command
  act(session, "world.move.corridor");
  assert.deepEqual(doorView(session), { roomId: "corridor", type: "none", state: "open", blockedRooms: [] });
  assert.equal(
    session.snapshot.choices.some((c) => c.id === LOCK_DOOR_ACTION || c.id === UNLOCK_DOOR_ACTION),
    false,
  );

  // Move to cubicle lounge (door: "cubicle"): no inner whole-room lock/unlock command
  act(session, "world.move.lounge");
  assert.deepEqual(doorView(session), { roomId: "lounge", type: "cubicle", state: "open", blockedRooms: [] });
  assert.equal(
    session.snapshot.choices.some((c) => c.id === LOCK_DOOR_ACTION || c.id === UNLOCK_DOOR_ACTION),
    false,
  );

  // Closing a cubicle marks cubicle closed without blocking outside actors from entering
  act(session, "door_fixture.lock_lounge");
  assert.deepEqual(doorView(session), { roomId: "lounge", type: "cubicle", state: "cubicle", blockedRooms: [] });
  assert.equal(
    session.snapshot.choices.some((c) => c.id === LOCK_DOOR_ACTION || c.id === UNLOCK_DOOR_ACTION),
    false,
  );
  assert.equal(probe(session).loungeCubicleClosed, true);
  assert.equal(probe(session).loungeLocked, false);
  assert.equal(probe(session).npcCanEnterLounge, true);
  assert.equal(probe(session).playerCanEnterLounge, true);

  // Leaving a room with closed cubicle resets it to open
  act(session, "world.move.corridor");
  assert.equal(probe(session).loungeState, "open");
  assert.equal(probe(session).loungeCubicleClosed, false);
  session.verifyIndexes();
});

test("leaving a locked room unlocks it for re-entry, locked non-owned rooms block outsiders, and empty locked rooms auto-clean", () => {
  const assembly = assemble([worldPlugin, makeDoorMap()]);
  const session = createSession({ assembly });

  // Lock non-owned kitchen from inside, leave, and re-enter freely
  act(session, "world.move.corridor");
  act(session, "world.move.kitchen");
  act(session, LOCK_DOOR_ACTION);
  assert.equal(doorView(session).state, "room");

  act(session, "world.move.corridor");
  assert.deepEqual(doorView(session).blockedRooms, []);
  assert.equal(
    session.snapshot.choices.some((c) => c.id === "world.move.kitchen"),
    true,
  );
  act(session, "world.move.kitchen");
  assert.equal((session.snapshot.views[SCENE_VIEW.id] as SceneView).roomId, "kitchen");
  assert.equal(doorView(session).state, "open");

  // Step outside to corridor while NPC remains in kitchen and locks it
  act(session, "world.move.corridor");
  act(session, "door_fixture.lock_kitchen");
  assert.deepEqual(doorView(session).blockedRooms, ["kitchen"]);
  assert.equal(
    session.snapshot.choices.some((c) => c.id === "world.move.kitchen"),
    false,
  );
  assert.equal(session.handle({ t: "act", rev: session.snapshot.rev, choice: "world.move.kitchen" }).status, 409);

  // Route to pantry detours around locked kitchen via detour
  assert.equal(probe(session).playerCanEnterKitchen, false);
  assert.equal(probe(session).detourNextTo, "detour");

  // Removing the only occupant in kitchen cleans up the lock automatically (PLACE-09)
  act(session, "door_fixture.remove_npc");
  assert.deepEqual(doorView(session).blockedRooms, []);
  assert.equal(
    session.snapshot.choices.some((c) => c.id === "world.move.kitchen"),
    true,
  );
  act(session, "world.move.kitchen");
  assert.equal((session.snapshot.views[SCENE_VIEW.id] as SceneView).roomId, "kitchen");
  session.verifyIndexes();
});

test("owner access lets the player enter their own locked room while blocking NPCs", () => {
  const assembly = assemble([worldPlugin, makeDoorMap()]);
  const session = createSession({ assembly });

  act(session, LOCK_DOOR_ACTION);
  assert.equal(probe(session).dormLocked, true);
  assert.equal(probe(session).npcCanEnterDorm, false);
  assert.equal(probe(session).playerCanEnterDorm, true);
  session.verifyIndexes();
});

test("saves preserve door lock state and older saves without world.doors load cleanly", () => {
  const storage = memoryStorage();
  const assembly = assemble([worldPlugin, makeDoorMap()]);
  const session = createSession({ assembly, saveStorage: storage });

  assert.equal(session.handle({ t: "new_game" }).status, 200);
  act(session, LOCK_DOOR_ACTION);
  assert.equal(doorView(session).state, "room");
  assert.equal(session.handle({ t: "save", slot: "slot-1" }).status, 200);

  act(session, UNLOCK_DOOR_ACTION);
  assert.equal(doorView(session).state, "open");

  assert.equal(session.handle({ t: "load", slot: "slot-1" }).status, 200);
  assert.equal(doorView(session).state, "room");
  assert.equal(
    session.snapshot.choices.some((c) => c.id === UNLOCK_DOOR_ACTION),
    true,
  );

  // Strip world.doors to simulate an older save before the doors feature
  const raw = storage.read("slot-1");
  assert.ok(raw);
  const oldSave = JSON.parse(raw) as { state: { globalMaps: Record<string, unknown> } };
  delete oldSave.state.globalMaps["world.doors"];
  storage.write("slot-2", JSON.stringify(oldSave));

  assert.equal(session.handle({ t: "load", slot: "slot-2" }).status, 200);
  assert.equal(doorView(session).state, "open");
  assert.equal(
    session.snapshot.choices.some((c) => c.id === LOCK_DOOR_ACTION),
    true,
  );

  // An empty locked room in a restored save does not trap anyone out
  const emptyLocked = JSON.parse(raw) as { state: { globalMaps: Record<string, Record<string, string>> } };
  emptyLocked.state.globalMaps["world.doors"] = { pantry: "room" };
  storage.write("slot-3", JSON.stringify(emptyLocked));
  assert.equal(session.handle({ t: "load", slot: "slot-3" }).status, 200);
  assert.deepEqual(doorView(session).blockedRooms, []);
  session.verifyIndexes();
});
