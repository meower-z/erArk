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
