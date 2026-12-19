import { defineView, type ViewKey } from "@erark/protocol";

export type DoorType = "none" | "room" | "cubicle";
export type DoorState = "open" | "room" | "cubicle";

export const LOCK_DOOR_ACTION = "world.lock_door";
export const UNLOCK_DOOR_ACTION = "world.unlock_door";
export const LOCK_DOOR_LABEL = "锁上门内侧锁";
export const UNLOCK_DOOR_LABEL = "解开门内侧锁";

export type SceneCharacter = {
  readonly id: string;
  readonly name: string;
};

export type SceneView = {
  readonly roomId: string;
  readonly roomName: string;
  readonly characters: readonly SceneCharacter[];
};

export type DoorView = {
  readonly roomId: string;
  readonly type: DoorType;
  readonly state: DoorState;
  readonly blockedRooms: readonly string[];
};

export type ActorPosition = {
  readonly id: string;
  readonly name: string;
  readonly roomId: string;
  readonly roomName: string;
};

export const SCENE_VIEW: ViewKey<SceneView> = defineView<SceneView>("world.scene");
export const DOOR_VIEW: ViewKey<DoorView> = defineView<DoorView>("world.door");
export const POSITIONS_VIEW: ViewKey<readonly ActorPosition[]> =
  defineView<readonly ActorPosition[]>("world.positions");

export function companionChoiceId(action: string, actor: string) {
  return `${action}.${actor}`;
}

export function moveChoiceId(roomId: string): string {
  return `world.move.${roomId}`;
}

export interface RoomDef {
  readonly id: string;
  readonly name: string;
  readonly exits: readonly (readonly [to: string, minutes: number])[];
  readonly door?: DoorType;
  readonly owner?: string;
}

export type RoomMap = ReadonlyMap<string, Omit<RoomDef, "id">>;

export function routesFrom(rooms: RoomMap, from: string, blocked?: ReadonlySet<string>) {
  const routes = new Map<string, { minutes: number; first?: string; previous?: string }>([[from, { minutes: 0 }]]);
  const pending = new Set([from]);
  while (pending.size) {
    let room = from;
    let shortest = Infinity;
    for (const id of pending) {
      const minutes = routes.get(id)?.minutes ?? Infinity;
      if (minutes < shortest) {
        shortest = minutes;
        room = id;
      }
    }
    pending.delete(room);
    for (const [exit, cost] of rooms.get(room)?.exits ?? []) {
      if (blocked?.has(exit)) continue;
      const minutes = shortest + cost;
      if (minutes >= (routes.get(exit)?.minutes ?? Infinity)) continue;
      routes.set(exit, { minutes, first: routes.get(room)?.first ?? exit, previous: room });
      pending.add(exit);
    }
  }
  return {
    firstExit: (target: string) => routes.get(target)?.first,
    minutesTo: (target: string) => routes.get(target)?.minutes,
    pathTo(target: string) {
      const path: string[] = [];
      let room = target;
      for (let step = routes.get(room); step?.previous; step = routes.get(room)) {
        path.push(room);
        room = step.previous;
      }
      return path.reverse();
    },
  };
}
