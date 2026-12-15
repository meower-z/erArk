import { defineView, type ViewKey } from "@erark/protocol";

export type RoomId = "office" | "corridor";

export type SceneCharacter = {
  readonly id: string;
  readonly name: string;
};

export type SceneView = {
  readonly roomId: RoomId;
  readonly roomName: string;
  readonly characters: readonly SceneCharacter[];
};

export const SCENE_VIEW: ViewKey<SceneView> = defineView<SceneView>("world.scene");
