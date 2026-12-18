import { contribute, definePlugin, definePoint, type PluginDef, type Point } from "@erark/base";
import { DividerRule, PANELS, SectionRule, useGame, usePoint, useView } from "@erark/web-kit";
import type { ComponentType } from "preact";
import { moveChoiceId, SCENE_VIEW, type SceneCharacter } from "./shared.ts";
import "./scene.css";

export { SCENE_VIEW, type SceneCharacter, type SceneView } from "./shared.ts";

export interface CharacterBadgeProps {
  readonly character: SceneCharacter;
}

export const CHARACTER_BADGES: Point<ComponentType<CharacterBadgeProps>> =
  definePoint<ComponentType<CharacterBadgeProps>>("world.character_badges");

export const ROOM_MAPS = definePoint<ComponentType>("world.room_maps");
export const CHARACTER_PORTRAITS = definePoint<string>("world.character_portraits");

export function RoomButton({ id, name }: { id: string; name: string }) {
  const { snapshot, waiting, crashed, act } = useGame();
  const { roomId } = useView(SCENE_VIEW);
  const choice = snapshot.choices.find((item) => item.id === moveChoiceId(id));
  return (
    <button
      type="button"
      aria-current={id === roomId ? "location" : undefined}
      disabled={!choice || waiting || crashed}
      onClick={choice && (() => act(choice.id))}
    >
      {name}
    </button>
  );
}

function ScenePanel() {
  const scene = useView(SCENE_VIEW);
  const badges = usePoint(CHARACTER_BADGES);
  const { assembly } = useGame();
  const FloorMap = assembly.get(ROOM_MAPS, scene.roomId);
  return (
    <div class="er-scene" data-room={scene.roomId}>
      <SectionRule title="场景" />
      <div class="er-scene-body">
        <div>
          <p class="er-scene-location">
            当前位置：<span class="er-scene-room">{scene.roomName}</span>
          </p>
          <p class="er-scene-roster-title">当前位置的角色一览：</p>
          {scene.characters.length > 0 ? (
            <ul class="er-scene-roster">
              {scene.characters.map((character) => (
                <li key={character.id} data-actor={character.id}>
                  <span class="er-scene-name">{character.name}</span>
                  {badges.map(([key, Badge]) => (
                    <Badge key={key} character={character} />
                  ))}
                </li>
              ))}
            </ul>
          ) : (
            <p class="er-scene-empty">（这里没有其他角色）</p>
          )}
        </div>
        <div class="er-scene-portraits">
          {scene.characters.map(({ id, name }) => {
            const src = assembly.get(CHARACTER_PORTRAITS, id);
            return src && <img key={id} src={src} alt={name} />;
          })}
        </div>
        {FloorMap && <FloorMap />}
      </div>
      <DividerRule />
    </div>
  );
}

export const worldWebPlugin: PluginDef = definePlugin({
  id: "world",
  contributions: [contribute(PANELS, "world.scene", ScenePanel)],
});

export default worldWebPlugin;
