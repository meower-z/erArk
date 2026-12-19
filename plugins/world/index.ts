import { type Assembly, contribute, definePlugin, type PluginDef } from "@erark/base";
import {
  type ActionCall,
  type Activity,
  defineIndex,
  type EntityId,
  entityField,
  globalMap,
  type Json,
  type TriggerView,
  WATCH_ROSTER,
  type WriteHandle,
} from "@erark/kernel";
import {
  ACTIONS,
  contributeView,
  EVENTS,
  FIELDS,
  INDEXES,
  INSTRUCTIONS,
  MAPS,
  NARRATE,
  NEW_GAME,
  SAVE_SUMMARY,
} from "@erark/session";
import { type RoomDef, resolveWorld, type WorldCatalog } from "./catalog.ts";
import {
  type ActorPosition,
  companionChoiceId,
  DOOR_VIEW,
  type DoorState,
  type DoorType,
  type DoorView,
  LOCK_DOOR_ACTION,
  LOCK_DOOR_LABEL,
  moveChoiceId,
  POSITIONS_VIEW,
  SCENE_VIEW,
  type SceneView,
  UNLOCK_DOOR_ACTION,
  UNLOCK_DOOR_LABEL,
} from "./shared.ts";

export {
  CHARACTERS,
  type CharacterDef,
  PLAYER_START,
  type PlayerStartDef,
  ROOMS,
  type RoomDef,
  resolveWorld,
  type WorldCatalog,
} from "./catalog.ts";
export {
  type ActorPosition,
  DOOR_VIEW,
  type DoorState,
  type DoorType,
  type DoorView,
  LOCK_DOOR_ACTION,
  LOCK_DOOR_LABEL,
  POSITIONS_VIEW,
  SCENE_VIEW,
  type SceneCharacter,
  type SceneView,
  UNLOCK_DOOR_ACTION,
  UNLOCK_DOOR_LABEL,
} from "./shared.ts";

const EMPTY_ACTORS: readonly EntityId[] = Object.freeze([]);
const UNSET_SCENE: SceneView = Object.freeze({ roomId: "", roomName: "未设定", characters: Object.freeze([]) });
const DOOR_MINUTES = 1;

const LOCATION = entityField<string>("world.location", "");
const ARRIVED_AT = entityField<number>("world.arrived_at", 0);
const NAME = entityField<string>("world.name", "");
const DOORS = globalMap<Exclude<DoorState, "open">>("world.doors");

const ENTITIES_IN_ROOM = defineIndex<Record<string, readonly EntityId[]>>({
  id: "world.entities_in_room",
  owner: "world",
  sources: [LOCATION, WATCH_ROSTER],
  build(v) {
    const byRoom = Object.create(null) as Record<string, EntityId[]>;
    for (const who of v.actors()) {
      const room = v.getEntity(LOCATION, who);
      if (room.length === 0) continue;
      const list = byRoom[room];
      if (list === undefined) byRoom[room] = [who];
      else list.push(who);
    }
    return byRoom;
  },
});

export function locationOf(v: TriggerView, who: EntityId): string {
  return v.getEntity(LOCATION, who);
}

export function nameOf(v: TriggerView, who: EntityId): string {
  return v.getEntity(NAME, who) || who;
}

function actorsInRoom(v: TriggerView, roomId: string): readonly EntityId[] {
  const byRoom = v.lookup(ENTITIES_IN_ROOM);
  return Object.hasOwn(byRoom, roomId) ? (byRoom[roomId] ?? EMPTY_ACTORS) : EMPTY_ACTORS;
}

export function npcsInRoom(v: TriggerView, roomId: string): readonly EntityId[] {
  return actorsInRoom(v, roomId).filter((id) => id !== v.playerId);
}

export function npcs(v: TriggerView): readonly EntityId[] {
  return v.actors().filter((id) => id !== v.playerId);
}

export function sameRoom(v: TriggerView, a: EntityId, b: EntityId): boolean {
  const room = locationOf(v, a);
  return room.length > 0 && room === locationOf(v, b);
}

export function stayedWithPlayer(v: TriggerView, who: EntityId, since: number): boolean {
  return (
    who !== v.playerId &&
    v.hasActor(who) &&
    sameRoom(v, v.playerId, who) &&
    v.getEntity(ARRIVED_AT, who) <= since &&
    v.getEntity(ARRIVED_AT, v.playerId) <= since &&
    v.actionOf(who)?.action !== "world.move"
  );
}

export function companionChoices(v: TriggerView, action: string, label: string) {
  return npcsInRoom(v, locationOf(v, v.playerId))
    .filter((who) => stayedWithPlayer(v, who, v.clock))
    .map((companion) => ({
      id: companionChoiceId(action, companion),
      label,
      action,
      args: { companion },
    }));
}

export function companionOf(v: TriggerView, { args, start }: Activity) {
  if (!args || typeof args !== "object" || !("companion" in args) || typeof args.companion !== "string")
    return undefined;
  const id = args.companion;
  return { id, name: nameOf(v, id), present: stayedWithPlayer(v, id, start) };
}

export function doorTypeOf(assembly: Assembly, roomId: string): DoorType {
  return resolveWorld(assembly).rooms.get(roomId)?.door ?? "none";
}

export function doorStateOf(v: TriggerView, assembly: Assembly, roomId: string): DoorState {
  const type = doorTypeOf(assembly, roomId);
  if (type === "none") return "open";
  const stored = v.getGlobalMap(DOORS, roomId);
  if (stored !== type) return "open";
  return actorsInRoom(v, roomId).length > 0 ? stored : "open";
}

export function isDoorLocked(v: TriggerView, assembly: Assembly, roomId: string): boolean {
  return doorStateOf(v, assembly, roomId) === "room";
}

export function isCubicleClosed(v: TriggerView, assembly: Assembly, roomId: string): boolean {
  return doorStateOf(v, assembly, roomId) === "cubicle";
}

export function canEnterRoom(v: TriggerView, assembly: Assembly, actor: EntityId, roomId: string): boolean {
  const room = resolveWorld(assembly).rooms.get(roomId);
  if (room === undefined) return false;
  if (doorStateOf(v, assembly, roomId) !== "room") return true;
  if (locationOf(v, actor) === roomId) return true;
  if (room.owner === "player" && actor === v.playerId) return true;
  if (room.owner !== undefined && room.owner !== "player" && actor === room.owner) return true;
  return false;
}

export function blockedRoomsFor(
  v: TriggerView,
  assembly: Assembly,
  actor: EntityId,
  allow?: string,
): ReadonlySet<string> {
  const blocked = new Set<string>();
  for (const [roomId, state] of v.globalMapEntries(DOORS)) {
    if (state !== "room" || roomId === allow) continue;
    if (!canEnterRoom(v, assembly, actor, roomId)) blocked.add(roomId);
  }
  return blocked;
}

function moveTargetId(args: Json): string | undefined {
  return typeof args === "object" &&
    args !== null &&
    !Array.isArray(args) &&
    "to" in args &&
    typeof args.to === "string"
    ? args.to
    : undefined;
}

export function moveTowardFor(v: TriggerView, assembly: Assembly, actor: EntityId, target: string): ActionCall | null {
  const from = locationOf(v, actor);
  if (from === "" || from === target) return null;
  const blocked = blockedRoomsFor(v, assembly, actor, target);
  const move = resolveWorld(assembly).moveToward(from, target, blocked.size > 0 ? blocked : undefined);
  if (move === null) return null;
  const to = moveTargetId(move.args ?? null);
  return to !== undefined && canEnterRoom(v, assembly, actor, to) ? move : null;
}

function interruptEntering(w: WriteHandle, assembly: Assembly, roomId: string, locker?: EntityId): void {
  for (const who of w.actors()) {
    if (who === locker) continue;
    const act = w.actionOf(who);
    if (act?.action !== "world.move") continue;
    if (moveTargetId(act.args) === roomId && !canEnterRoom(w, assembly, who, roomId)) {
      w.interrupt(who);
    }
  }
}

export function lockDoor(w: WriteHandle, assembly: Assembly, roomId: string, locker?: EntityId): boolean {
  const type = doorTypeOf(assembly, roomId);
  if (type === "none" || actorsInRoom(w, roomId).length === 0) return false;
  const changed = w.getGlobalMap(DOORS, roomId) !== type;
  if (changed) w.putGlobalMap(DOORS, roomId, type);
  if (type === "room") interruptEntering(w, assembly, roomId, locker);
  return changed;
}

export function unlockDoor(w: WriteHandle, roomId: string): boolean {
  if (w.getGlobalMap(DOORS, roomId) === undefined) return false;
  w.deleteGlobalMap(DOORS, roomId);
  return true;
}

function parseMoveTarget(world: WorldCatalog, args: Json): RoomDef {
  const to = moveTargetId(args);
  if (to === undefined) {
    throw new TypeError("world.move requires { to: string }");
  }
  const room = world.rooms.get(to);
  if (room === undefined) throw new RangeError(`Unknown room "${to}"`);
  return room;
}

function hasInvalidDoor(v: TriggerView, assembly: Assembly): boolean {
  for (const [roomId, state] of v.globalMapEntries(DOORS)) {
    const type = doorTypeOf(assembly, roomId);
    if (type === "none" || state !== type || actorsInRoom(v, roomId).length === 0) return true;
  }
  return false;
}

function buildSceneView(v: TriggerView, world: WorldCatalog): SceneView {
  const roomId = locationOf(v, v.playerId);
  if (roomId === "") return UNSET_SCENE;
  const room = world.rooms.get(roomId);
  if (room === undefined) throw new Error(`Player "${v.playerId}" is not in a known room`);
  return {
    roomId: room.id,
    roomName: room.name,
    characters: npcsInRoom(v, room.id).map((id) => ({ id, name: nameOf(v, id) })),
  };
}

function buildDoorView(v: TriggerView, assembly: Assembly): DoorView {
  const roomId = locationOf(v, v.playerId);
  return {
    roomId,
    type: doorTypeOf(assembly, roomId),
    state: doorStateOf(v, assembly, roomId),
    blockedRooms: [...blockedRoomsFor(v, assembly, v.playerId)],
  };
}

function buildPositionsView(v: TriggerView, world: WorldCatalog): readonly ActorPosition[] {
  return npcs(v).map((id) => {
    const roomId = locationOf(v, id);
    const roomName = roomId === "" ? "未设定" : (world.rooms.get(roomId)?.name ?? roomId);
    return { id, name: nameOf(v, id), roomId, roomName };
  });
}

export const worldPlugin: PluginDef = definePlugin({
  id: "world",
  contributions: [
    contribute(
      SAVE_SUMMARY,
      "world.room",
      (r, assembly) => resolveWorld(assembly).rooms.get(locationOf(r, r.playerId))?.name ?? null,
    ),
    contribute(FIELDS, "world.location", LOCATION),
    contribute(FIELDS, "world.name", NAME),
    contribute(FIELDS, ARRIVED_AT.id, ARRIVED_AT),
    contribute(MAPS, DOORS.id, DOORS),
    contribute(INDEXES, "world.entities_in_room", ENTITIES_IN_ROOM),
    contribute(EVENTS, "world.cleanup_doors", {
      scope: "global",
      priority: 0,
      watch: [LOCATION, WATCH_ROSTER, DOORS],
      trigger: hasInvalidDoor,
      handle(w, assembly) {
        for (const [roomId, state] of w.globalMapEntries(DOORS)) {
          const type = doorTypeOf(assembly, roomId);
          if (type === "none" || state !== type || actorsInRoom(w, roomId).length === 0) {
            w.deleteGlobalMap(DOORS, roomId);
          }
        }
      },
    }),
    contribute(NEW_GAME, "world.init", (w, assembly) => {
      const world = resolveWorld(assembly);
      w.setEntity(NAME, w.playerId, world.playerName);
      w.setEntity(LOCATION, w.playerId, world.playerStartRoom);
      for (const character of world.characters.values()) {
        w.addActor(character.id);
        w.setEntity(NAME, character.id, character.name);
        w.setEntity(LOCATION, character.id, character.startRoom);
      }
    }),
    contribute(ACTIONS, "world.move", {
      duration: (r, actor, args, assembly) => {
        const world = resolveWorld(assembly);
        const from = locationOf(r, actor);
        const to = parseMoveTarget(world, args).id;
        const exit = world.rooms.get(from)?.exits.find(([id]) => id === to);
        if (!exit || !canEnterRoom(r, assembly, actor, to)) {
          throw new RangeError(`Cannot move "${actor}" from "${from}" to "${to}"`);
        }
        return exit[1];
      },
      end: (w, actor, activity, assembly) => {
        const world = resolveWorld(assembly);
        const from = locationOf(w, actor);
        const to = parseMoveTarget(world, activity.args).id;
        if (from !== to && !canEnterRoom(w, assembly, actor, to)) return;
        w.setEntity(ARRIVED_AT, actor, w.clock);
        w.setEntity(LOCATION, actor, to);
        if (from !== "" && from !== to) unlockDoor(w, from);
      },
    }),
    contribute(ACTIONS, LOCK_DOOR_ACTION, {
      duration: (r, actor, _args, assembly) => {
        const roomId = locationOf(r, actor);
        if (doorTypeOf(assembly, roomId) !== "room" || doorStateOf(r, assembly, roomId) !== "open") {
          throw new RangeError(`Cannot lock door in "${roomId}"`);
        }
        return DOOR_MINUTES;
      },
      end: (w, actor, _activity, assembly) => {
        const roomId = locationOf(w, actor);
        if (doorTypeOf(assembly, roomId) === "room") lockDoor(w, assembly, roomId, actor);
      },
    }),
    contribute(ACTIONS, UNLOCK_DOOR_ACTION, {
      duration: (r, actor, _args, assembly) => {
        const roomId = locationOf(r, actor);
        if (doorTypeOf(assembly, roomId) !== "room" || doorStateOf(r, assembly, roomId) !== "room") {
          throw new RangeError(`Cannot unlock door in "${roomId}"`);
        }
        return DOOR_MINUTES;
      },
      end: (w, actor, _activity, assembly) => {
        const roomId = locationOf(w, actor);
        if (doorTypeOf(assembly, roomId) === "room") unlockDoor(w, roomId);
      },
    }),
    contribute(INSTRUCTIONS, "world.move", (r, assembly) => {
      const world = resolveWorld(assembly);
      const exits = world.rooms.get(locationOf(r, r.playerId))?.exits ?? [];
      return exits
        .filter(([to]) => canEnterRoom(r, assembly, r.playerId, to))
        .map(([to]) => ({
          id: moveChoiceId(to),
          label: `前往${world.rooms.get(to)?.name ?? to}`,
          action: "world.move",
          args: { to },
        }));
    }),
    contribute(INSTRUCTIONS, "world.door", (r, assembly) => {
      const roomId = locationOf(r, r.playerId);
      if (doorTypeOf(assembly, roomId) !== "room") return [];
      return doorStateOf(r, assembly, roomId) === "room"
        ? [{ id: UNLOCK_DOOR_ACTION, label: UNLOCK_DOOR_LABEL, action: UNLOCK_DOOR_ACTION }]
        : [{ id: LOCK_DOOR_ACTION, label: LOCK_DOOR_LABEL, action: LOCK_DOOR_ACTION }];
    }),
    contribute(NARRATE, "world.move", (r, ctx, assembly) => {
      const settled = ctx.report.settled.find((s) => s.who === r.playerId && s.activity.action === "world.move");
      if (settled === undefined) return null;
      const room = parseMoveTarget(resolveWorld(assembly), settled.activity.args);
      if (locationOf(r, r.playerId) !== room.id) return null;
      return {
        kind: "story",
        facts: { now: ctx.afterNow, actor: r.playerId, action: "world.move", room: room.id },
        notice: [{ kind: "text", text: `来到了${room.name}。` }],
      };
    }),
    contribute(NARRATE, LOCK_DOOR_ACTION, (r, ctx, assembly) => {
      const settled = ctx.report.settled.find((s) => s.who === r.playerId && s.activity.action === LOCK_DOOR_ACTION);
      if (settled === undefined) return null;
      const room = resolveWorld(assembly).rooms.get(locationOf(r, r.playerId));
      if (!room || doorTypeOf(assembly, room.id) !== "room") return null;
      return {
        kind: "story",
        facts: { now: ctx.afterNow, actor: r.playerId, action: LOCK_DOOR_ACTION, room: room.id },
        notice: [{ kind: "text", text: `你锁上了${room.name}的内侧门锁。` }],
      };
    }),
    contribute(NARRATE, UNLOCK_DOOR_ACTION, (r, ctx, assembly) => {
      const settled = ctx.report.settled.find((s) => s.who === r.playerId && s.activity.action === UNLOCK_DOOR_ACTION);
      if (settled === undefined) return null;
      const room = resolveWorld(assembly).rooms.get(locationOf(r, r.playerId));
      if (!room || doorTypeOf(assembly, room.id) !== "room") return null;
      return {
        kind: "story",
        facts: { now: ctx.afterNow, actor: r.playerId, action: UNLOCK_DOOR_ACTION, room: room.id },
        notice: [{ kind: "text", text: `你解开了${room.name}的内侧门锁。` }],
      };
    }),
    contributeView(SCENE_VIEW, (r, assembly) => buildSceneView(r, resolveWorld(assembly))),
    contributeView(DOOR_VIEW, buildDoorView),
    contributeView(POSITIONS_VIEW, (r, assembly) => buildPositionsView(r, resolveWorld(assembly))),
  ],
});

export default worldPlugin;
