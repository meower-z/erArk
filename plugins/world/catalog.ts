import { type Assembly, definePoint, type Point } from "@erark/base";
import type { EntityId } from "@erark/kernel";

export interface RoomDef {
  readonly id: string;
  readonly name: string;
  readonly exits: readonly string[];
}

export interface CharacterDef {
  readonly id: EntityId;
  readonly name: string;
  readonly startRoom: string;
  readonly talkLines?: readonly string[];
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
  roomDef(id: string): RoomDef | undefined;
  roomName(id: string): string;
  exitsFrom(id: string): readonly string[];
  characterDef(id: EntityId): CharacterDef | undefined;
}

export const ROOMS: Point<RoomDef> = definePoint<RoomDef>("world.rooms");
export const CHARACTERS: Point<CharacterDef> = definePoint<CharacterDef>("world.characters");
export const PLAYER_START: Point<PlayerStartDef> = definePoint<PlayerStartDef>("world.player_start");

const DEFAULT_PLAYER_NAME = "博士";
const EMPTY: readonly string[] = Object.freeze([]);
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
    if (rooms.has(room.id)) throw new Error(`Duplicate room id "${room.id}" in "${key}"`);
    rooms.set(room.id, room);
  }
  for (const room of rooms.values()) {
    if (new Set(room.exits).size !== room.exits.length) throw new Error(`Room "${room.id}" lists an exit twice`);
    for (const exit of room.exits) {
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

function buildCatalog(assembly: Assembly): WorldCatalog {
  const rooms = collectRooms(assembly);
  const characters = collectCharacters(assembly, rooms);
  let playerName = DEFAULT_PLAYER_NAME;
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
  return Object.freeze({
    rooms,
    characters,
    playerName,
    playerStartRoom: startRoom ?? rooms.keys().next().value ?? "",
    roomDef: (id: string) => rooms.get(id),
    roomName: (id: string) => rooms.get(id)?.name ?? id,
    exitsFrom: (id: string) => rooms.get(id)?.exits ?? EMPTY,
    characterDef: (id: EntityId) => characters.get(id),
  });
}

export function resolveWorld(assembly: Assembly): WorldCatalog {
  let catalog = CATALOGS.get(assembly);
  if (catalog === undefined) {
    catalog = buildCatalog(assembly);
    CATALOGS.set(assembly, catalog);
  }
  return catalog;
}
