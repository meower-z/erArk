import { contribute, definePlugin, definePoint, type PluginDef, type Point } from "@erark/base";
import { PANELS, usePoint, useView } from "@erark/web-kit";
import type { ComponentType } from "preact";
import { SCENE_VIEW, type SceneCharacter } from "./shared.ts";

export { type RoomId, SCENE_VIEW, type SceneCharacter, type SceneView } from "./shared.ts";

export interface CharacterBadgeProps {
  readonly character: SceneCharacter;
}

export const CHARACTER_BADGES: Point<ComponentType<CharacterBadgeProps>> =
  definePoint<ComponentType<CharacterBadgeProps>>("world.character_badges");

function ScenePanel() {
  const scene = useView(SCENE_VIEW);
  const badges = usePoint(CHARACTER_BADGES);
  return (
    <div class="er-scene" data-room={scene.roomId}>
      <h2 style={{ margin: 0, fontSize: "1.125rem", fontWeight: 600 }}>{scene.roomName}</h2>
      {scene.characters.length > 0 && (
        <ul
          style={{
            listStyle: "none",
            margin: "0.5rem 0 0",
            padding: 0,
            display: "flex",
            flexDirection: "column",
            gap: "0.375rem",
          }}
        >
          {scene.characters.map((character) => (
            <li
              key={character.id}
              data-actor={character.id}
              style={{ display: "flex", flexWrap: "wrap", alignItems: "baseline", gap: "0.5rem" }}
            >
              <span>{character.name}</span>
              {badges.map(([key, Badge]) => (
                <Badge key={key} character={character} />
              ))}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export const worldWebPlugin: PluginDef = definePlugin({
  id: "world",
  contributions: [contribute(PANELS, "world.scene", ScenePanel)],
});
