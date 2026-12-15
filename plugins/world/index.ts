import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { defineIndex, type EntityId, entityField, type Json, type TriggerView, WATCH_ROSTER } from "@erark/kernel";
import { ACTIONS, contributeView, FIELDS, INDEXES, INSTRUCTIONS, NARRATE, NEW_GAME } from "@erark/session";
import { type RoomId, SCENE_VIEW, type SceneView } from "./shared.ts";

export { type RoomId, SCENE_VIEW, type SceneCharacter, type SceneView } from "./shared.ts";

export interface RoomDef {
  readonly id: RoomId;
  readonly name: string;
  readonly exits: readonly RoomId[];
}

export const AMIYA_ID: EntityId = "amiya";
export const OFFICE_ID: RoomId = "office";
export const CORRIDOR_ID: RoomId = "corridor";

export const ROOMS: Readonly<Record<RoomId, RoomDef>> = Object.freeze({
  office: Object.freeze({ id: "office", name: "博士办公室", exits: Object.freeze(["corridor"] as const) }),
  corridor: Object.freeze({ id: "corridor", name: "罗德岛走廊", exits: Object.freeze(["office"] as const) }),
});

const EMPTY_ACTORS: readonly EntityId[] = Object.freeze([]);
const EMPTY_EXITS: readonly RoomId[] = Object.freeze([]);

const LOCATION = entityField<string>("world.location", "");
const NAME = entityField<string>("world.name", "");

const ENTITIES_IN_ROOM = defineIndex<Record<string, readonly EntityId[]>>({
  id: "world.entities_in_room",
  owner: "world",
  sources: [LOCATION, WATCH_ROSTER],
  build(v) {
    const byRoom: Record<string, EntityId[]> = {};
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

export function roomDef(roomId: string): RoomDef | undefined {
  return Object.hasOwn(ROOMS, roomId) ? ROOMS[roomId as RoomId] : undefined;
}

export function roomName(roomId: string): string {
  return roomDef(roomId)?.name ?? roomId;
}

export function exitsFrom(roomId: string): readonly RoomId[] {
  return roomDef(roomId)?.exits ?? EMPTY_EXITS;
}

export function locationOf(v: TriggerView, who: EntityId): string {
  return v.getEntity(LOCATION, who);
}

export function nameOf(v: TriggerView, who: EntityId): string {
  return v.getEntity(NAME, who) || who;
}

export function actorsInRoom(v: TriggerView, roomId: string): readonly EntityId[] {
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

function parseMoveTarget(args: Json): RoomId {
  const to =
    typeof args === "object" && args !== null && !Array.isArray(args)
      ? (args as { readonly [key: string]: Json }).to
      : undefined;
  if (typeof to !== "string") {
    throw new TypeError("world.move requires { to: RoomId }");
  }
  const room = roomDef(to);
  if (room === undefined) throw new RangeError(`Unknown room "${to}"`);
  return room.id;
}

function assertReachable(v: TriggerView, actor: EntityId, to: RoomId): void {
  const from = locationOf(v, actor);
  if (!exitsFrom(from).includes(to)) {
    throw new RangeError(`Cannot move "${actor}" from "${from}" to "${to}"`);
  }
}

function buildSceneView(v: TriggerView): SceneView {
  const room = roomDef(locationOf(v, v.playerId));
  if (room === undefined) throw new Error(`Player "${v.playerId}" is not in a known room`);
  return {
    roomId: room.id,
    roomName: room.name,
    characters: npcsInRoom(v, room.id).map((id) => ({ id, name: nameOf(v, id) })),
  };
}

export const worldPlugin: PluginDef = definePlugin({
  id: "world",
  contributions: [
    contribute(FIELDS, "world.location", LOCATION),
    contribute(FIELDS, "world.name", NAME),
    contribute(INDEXES, "world.entities_in_room", ENTITIES_IN_ROOM),
    contribute(NEW_GAME, "world.init", (w) => {
      w.addActor(AMIYA_ID);
      w.setEntity(NAME, w.playerId, "博士");
      w.setEntity(NAME, AMIYA_ID, "阿米娅");
      w.setEntity(LOCATION, w.playerId, OFFICE_ID);
      w.setEntity(LOCATION, AMIYA_ID, OFFICE_ID);
    }),
    contribute(ACTIONS, "world.move", {
      id: "world.move",
      owner: "world",
      duration: (r, actor, args) => {
        assertReachable(r, actor, parseMoveTarget(args));
        return 5;
      },
      end: (w, actor, activity) => {
        const to = parseMoveTarget(activity.args);
        assertReachable(w, actor, to);
        w.setEntity(LOCATION, actor, to);
      },
    }),
    contribute(INSTRUCTIONS, "world.move", (r) =>
      exitsFrom(locationOf(r, r.playerId)).map((to) => ({
        id: `world.move.${to}`,
        label: `前往${roomName(to)}`,
        action: "world.move",
        args: { to },
      })),
    ),
    contribute(NARRATE, "world.move", (r, ctx) => {
      const settled = ctx.report.settled.find((s) => s.who === r.playerId && s.activity.action === "world.move");
      if (settled === undefined) return null;
      const to = parseMoveTarget(settled.activity.args);
      return {
        kind: "story",
        facts: { now: ctx.afterNow, actor: r.playerId, action: "world.move", room: to },
        notice: [{ kind: "text", text: `来到了${roomName(to)}。` }],
      };
    }),
    contributeView(SCENE_VIEW, buildSceneView),
  ],
});

export default worldPlugin;
