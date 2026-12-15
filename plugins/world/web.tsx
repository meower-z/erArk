import { contribute, definePlugin, definePoint, type PluginDef, type Point } from "@erark/base";
import { DividerRule, PANELS, SectionRule, usePoint, useView } from "@erark/web-kit";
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
    <div class="er-scene" data-room={scene.roomId} style={{ display: "flex", flexDirection: "column", gap: "0.25rem" }}>
      <SectionRule title="场景" />
      <p class="er-scene-location" style={{ margin: 0 }}>
        当前位置：
        <span class="er-scene-room" style={{ color: "var(--accent-gold)" }}>
          {scene.roomName}
        </span>
      </p>
      <p class="er-scene-roster-title" style={{ margin: 0 }}>
        当前位置的角色一览：
      </p>
      {scene.characters.length > 0 ? (
        <ul
          class="er-scene-roster"
          style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: "0.25rem" }}
        >
          {scene.characters.map((character) => (
            <li
              key={character.id}
              data-actor={character.id}
              style={{ display: "flex", flexWrap: "wrap", alignItems: "baseline", columnGap: "1em" }}
            >
              <span class="er-scene-name">{character.name}</span>
              {badges.map(([key, Badge]) => (
                <Badge key={key} character={character} />
              ))}
            </li>
          ))}
        </ul>
      ) : (
        <p class="er-scene-empty" style={{ margin: 0, color: "var(--text-muted)" }}>
          （这里没有其他角色）
        </p>
      )}
      <DividerRule />
    </div>
  );
}

export const worldWebPlugin: PluginDef = definePlugin({
  id: "world",
  contributions: [contribute(PANELS, "world.scene", ScenePanel)],
});

export default worldWebPlugin;
