import { type Assembly, definePoint, type Point } from "@erark/base";
import type { ActionCall, EntityId } from "@erark/kernel";
import { type DoorType, type RoomDef, routesFrom } from "./shared.ts";

export type { DoorType, RoomDef } from "./shared.ts";

const DOOR_TYPES: ReadonlySet<string> = new Set<DoorType>(["none", "room", "cubicle"]);

export interface CharacterDef {
  readonly id: EntityId;
  readonly name: string;
  readonly startRoom: string;
}

export interface PlayerStartDef {
  readonly name?: string;
  readonly startRoom?: string;
}

export interface WorldCatalog {
  readonly rooms: ReadonlyMap<string, RoomDef>;
  readonly characters: ReadonlyMap<EntityId, CharacterDef>;
  readonly playerName: string;
  readonly playerStartRoom: string;
  moveToward(from: string, target: string, blocked?: ReadonlySet<string>): ActionCall | null;
  movementAt(
    roomId: string,
    move: ActionCall,
  ): { readonly roomName: string; readonly direction: "arrival" | "departure" } | null;
}

export const ROOMS: Point<RoomDef> = definePoint<RoomDef>("world.rooms");
export const CHARACTERS: Point<CharacterDef> = definePoint<CharacterDef>("world.characters");
export const PLAYER_START: Point<PlayerStartDef> = definePoint<PlayerStartDef>("world.player_start");

const CATALOGS = new WeakMap<Assembly, WorldCatalog>();

function assertToken(value: unknown, label: string): void {
  if (typeof value !== "string" || value.length === 0 || value.trim() !== value) {
    throw new Error(`Invalid ${label}: expected a non-empty trimmed string`);
  }
}

function collectRooms(assembly: Assembly): Map<string, RoomDef> {
  const rooms = new Map<string, RoomDef>();
  for (const [key, room] of assembly.entries(ROOMS)) {
    assertToken(room.id, `room id in "${key}"`);
    assertToken(room.name, `room name in "${key}"`);
    if (room.door !== undefined && !DOOR_TYPES.has(room.door)) {
      throw new Error(`Invalid door type "${String(room.door)}" in "${key}"`);
    }
    if (room.owner !== undefined) {
      assertToken(room.owner, `room owner in "${key}"`);
    }
    if (rooms.has(room.id)) throw new Error(`Duplicate room id "${room.id}" in "${key}"`);
    rooms.set(room.id, room);
  }
  for (const room of rooms.values()) {
    if (new Set(room.exits.map(([to]) => to)).size !== room.exits.length)
      throw new Error(`Room "${room.id}" lists an exit twice`);
    for (const [exit, minutes] of room.exits) {
      if (!Number.isSafeInteger(minutes) || minutes < 1)
        throw new RangeError(`Invalid minutes from "${room.id}" to "${exit}"`);
      if (exit === room.id) throw new Error(`Room "${room.id}" cannot exit to itself`);
      if (!rooms.has(exit)) throw new Error(`Room "${room.id}" exits to unknown room "${exit}"`);
    }
  }
  return rooms;
}

function collectCharacters(assembly: Assembly, rooms: ReadonlyMap<string, RoomDef>): Map<EntityId, CharacterDef> {
  const characters = new Map<EntityId, CharacterDef>();
  for (const [key, def] of assembly.entries(CHARACTERS)) {
    assertToken(def.id, `character id in "${key}"`);
    assertToken(def.name, `character name in "${key}"`);
    if (characters.has(def.id)) throw new Error(`Duplicate character id "${def.id}" in "${key}"`);
    if (!rooms.has(def.startRoom)) throw new Error(`Character "${def.id}" references unknown room "${def.startRoom}"`);
    characters.set(def.id, def);
  }
  return characters;
}

export function resolveWorld(assembly: Assembly): WorldCatalog {
  const cached = CATALOGS.get(assembly);
  if (cached) return cached;
  const rooms = collectRooms(assembly);
  const characters = collectCharacters(assembly, rooms);
  let playerName = "";
  let startRoom: string | undefined;
  for (const [key, start] of assembly.entries(PLAYER_START)) {
    if (start.name !== undefined) {
      assertToken(start.name, `player name in "${key}"`);
      playerName = start.name;
    }
    if (start.startRoom !== undefined) {
      if (!rooms.has(start.startRoom))
        throw new Error(`"${key}" starts the player in unknown room "${start.startRoom}"`);
      startRoom = start.startRoom;
    }
  }
  const catalog = Object.freeze<WorldCatalog>({
    rooms,
    characters,
    playerName,
    playerStartRoom: startRoom ?? rooms.keys().next().value ?? "",
    moveToward(from, target, blocked) {
      const to = routesFrom(rooms, from, blocked).firstExit(target);
      return to === undefined ? null : { action: "world.move", args: { from, to } };
    },
    movementAt(roomId, { action, args }) {
      if (action !== "world.move" || typeof args !== "object" || args === null) return null;
      if (!("from" in args) || !("to" in args)) return null;
      const room = rooms.get(roomId);
      if (!room) return null;
      if (args.to === roomId) return { roomName: room.name, direction: "arrival" };
      return args.from === roomId ? { roomName: room.name, direction: "departure" } : null;
    },
  });
  CATALOGS.set(assembly, catalog);
  return catalog;
}
