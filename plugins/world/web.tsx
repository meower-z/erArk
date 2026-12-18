import { contribute, definePlugin, definePoint, type PluginDef } from "@erark/base";
import { ChoiceButton, PLAY_LAYOUT, type Placement, TailPanel, useGame, usePoint, useView } from "@erark/web-kit";
import type { ComponentType } from "preact";
import { useLayoutEffect, useState } from "preact/hooks";
import { moveChoiceId, SCENE_VIEW, type SceneCharacter } from "./shared.ts";
import "./scene.css";

export { SCENE_VIEW, type SceneCharacter, type SceneView } from "./shared.ts";

export interface CharacterBadgeProps {
  readonly character: SceneCharacter;
}

export const CHARACTER_BADGES = definePoint<ComponentType<CharacterBadgeProps>>("world.character_badges");
export const CHARACTER_CHOICES = definePoint<(id: string) => string>("world.character_choices");
export const CHARACTER_PORTRAITS = definePoint<string>("world.character_portraits");
export const ROOM_IMAGES = definePoint<string>("world.room_images");
export const ROOM_MAPS = definePoint<{ className: string; rooms: readonly { id: string; name: string }[] }>(
  "world.room_maps",
);

function ScenePanel() {
  const scene = useView(SCENE_VIEW);
  const { assembly, snapshot } = useGame();
  const badges = usePoint(CHARACTER_BADGES);
  const interactions = usePoint(CHARACTER_CHOICES);
  const [selected, select] = useState<string>();
  const target = scene.characters.find((c) => c.id === selected) ?? scene.characters[0];
  useLayoutEffect(() => select(target?.id), [target?.id]);
  const map = assembly.get(ROOM_MAPS, scene.roomId);
  const image = assembly.get(ROOM_IMAGES, scene.roomId);
  const placements = new Map<string, Placement>();
  for (const character of scene.characters) {
    for (const [, choiceId] of interactions)
      placements.set(choiceId(character.id), character === target ? "primary" : "hidden");
  }
  const indexes = new Map(snapshot.choices.map(({ id }, index) => [id, index]));
  const rooms = map?.rooms.map(({ id, name }) => {
    const move = moveChoiceId(id);
    const index = indexes.get(move);
    if (index !== undefined) placements.set(move, "inline");
    return { id, name, index };
  });
  const side = map && (
    <nav class={map.className} aria-label="地图">
      {rooms?.map(({ id, name, index }) => {
        if (index !== undefined) {
          return (
            <ChoiceButton key={id} index={index}>
              {name}
            </ChoiceButton>
          );
        }
        const current = scene.roomId === id;
        return (
          <button
            key={id}
            type="button"
            disabled
            aria-label={`${name}，${current ? "当前位置" : "不可直达"}`}
            aria-current={current ? "location" : undefined}
          >
            {name}
          </button>
        );
      })}
    </nav>
  );
  const status = target && badges.length > 0 && (
    <section class="er-target" data-actor={target.id} aria-label={`${target.name}状态`}>
      <h2>{target.name}</h2>
      {badges.map(([key, Badge]) => (
        <Badge key={key} character={target} />
      ))}
    </section>
  );
  return (
    <TailPanel
      title={<h1 class="er-scene-room">{scene.roomName}</h1>}
      backdrop={image && <img class="er-backdrop" src={image} alt="" />}
      side={side}
      status={status}
      placements={placements}
    >
      {(dismissResult) => (
        <section class="er-scene" data-room={scene.roomId} aria-label="同房角色">
          {scene.characters.map(({ id, name }) => {
            const src = assembly.get(CHARACTER_PORTRAITS, id);
            return (
              <button
                type="button"
                class="er-person"
                key={id}
                aria-pressed={id === target?.id}
                onClick={() => {
                  select(id);
                  dismissResult();
                }}
              >
                {src && <img src={src} alt="" />}
                <span class="er-scene-name">{name}</span>
              </button>
            );
          })}
        </section>
      )}
    </TailPanel>
  );
}

export const worldWebPlugin: PluginDef = definePlugin({
  id: "world",
  contributions: [contribute(PLAY_LAYOUT, "world.scene", ScenePanel)],
});

export default worldWebPlugin;
