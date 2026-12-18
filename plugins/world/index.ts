import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { defineIndex, type EntityId, entityField, type Json, type TriggerView, WATCH_ROSTER } from "@erark/kernel";
import {
  ACTIONS,
  contributeView,
  FIELDS,
  INDEXES,
  INSTRUCTIONS,
  NARRATE,
  NEW_GAME,
  SAVE_SUMMARY,
} from "@erark/session";
import { type RoomDef, resolveWorld, type WorldCatalog } from "./catalog.ts";
import { moveChoiceId, SCENE_VIEW, type SceneView } from "./shared.ts";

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
export { SCENE_VIEW, type SceneCharacter, type SceneView } from "./shared.ts";

const EMPTY_ACTORS: readonly EntityId[] = Object.freeze([]);
const UNSET_SCENE: SceneView = Object.freeze({ roomId: "", roomName: "未设定", characters: Object.freeze([]) });

const LOCATION = entityField<string>("world.location", "");
const NAME = entityField<string>("world.name", "");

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

function parseMoveTarget(world: WorldCatalog, args: Json): RoomDef {
  const to =
    typeof args === "object" && args !== null && !Array.isArray(args)
      ? (args as { readonly [key: string]: Json }).to
      : undefined;
  if (typeof to !== "string") {
    throw new TypeError("world.move requires { to: string }");
  }
  const room = world.rooms.get(to);
  if (room === undefined) throw new RangeError(`Unknown room "${to}"`);
  return room;
}

function assertReachable(world: WorldCatalog, v: TriggerView, actor: EntityId, to: string): void {
  const from = locationOf(v, actor);
  if (world.rooms.get(from)?.exits.includes(to) !== true) {
    throw new RangeError(`Cannot move "${actor}" from "${from}" to "${to}"`);
  }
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
    contribute(INDEXES, "world.entities_in_room", ENTITIES_IN_ROOM),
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
        assertReachable(world, r, actor, parseMoveTarget(world, args).id);
        return 5;
      },
      end: (w, actor, activity, assembly) => {
        w.setEntity(LOCATION, actor, parseMoveTarget(resolveWorld(assembly), activity.args).id);
      },
    }),
    contribute(INSTRUCTIONS, "world.move", (r, assembly) => {
      const world = resolveWorld(assembly);
      const exits = world.rooms.get(locationOf(r, r.playerId))?.exits ?? [];
      return exits.map((to) => ({
        id: moveChoiceId(to),
        label: `前往${world.rooms.get(to)?.name ?? to}`,
        action: "world.move",
        args: { to },
      }));
    }),
    contribute(NARRATE, "world.move", (r, ctx, assembly) => {
      const settled = ctx.report.settled.find((s) => s.who === r.playerId && s.activity.action === "world.move");
      if (settled === undefined) return null;
      const room = parseMoveTarget(resolveWorld(assembly), settled.activity.args);
      return {
        kind: "story",
        facts: { now: ctx.afterNow, actor: r.playerId, action: "world.move", room: room.id },
        notice: [{ kind: "text", text: `来到了${room.name}。` }],
      };
    }),
    contributeView(SCENE_VIEW, (r, assembly) => buildSceneView(r, resolveWorld(assembly))),
  ],
});

export default worldPlugin;
