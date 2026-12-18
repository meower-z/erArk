import { defineView, type ViewKey } from "@erark/protocol";

export type SceneCharacter = {
  readonly id: string;
  readonly name: string;
};

export type SceneView = {
  readonly roomId: string;
  readonly roomName: string;
  readonly characters: readonly SceneCharacter[];
};

export const SCENE_VIEW: ViewKey<SceneView> = defineView<SceneView>("world.scene");

export function moveChoiceId(roomId: string): string {
  return `world.move.${roomId}`;
}

export interface RoomDef {
  readonly id: string;
  readonly name: string;
  readonly exits: readonly string[];
}

export type RoomMap = ReadonlyMap<string, Omit<RoomDef, "id">>;

export function routesFrom(rooms: RoomMap, from: string) {
  const routes = new Map<string, { first: string; previous: string } | undefined>([[from, undefined]]);
  for (const [room, path] of routes) {
    for (const exit of rooms.get(room)?.exits ?? []) {
      if (!routes.has(exit)) routes.set(exit, { first: path?.first ?? exit, previous: room });
    }
  }
  return {
    firstExit: (target: string) => routes.get(target)?.first,
    pathTo(target: string) {
      const path: string[] = [];
      let room = target;
      for (let step = routes.get(room); step; step = routes.get(room)) {
        path.push(room);
        room = step.previous;
      }
      return path.reverse();
    },
  };
}
