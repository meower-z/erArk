import { contribute, definePlugin, definePoint, type PluginDef } from "@erark/base";
import { PLAY_LAYOUT, type Placement, TailPanel, useGame, usePoint, useView } from "@erark/web-kit";
import type { ComponentType } from "preact";
import { useLayoutEffect, useState } from "preact/hooks";
import { moveChoiceId, type RoomMap, routesFrom, SCENE_VIEW, type SceneCharacter } from "./shared.ts";
import "./scene.css";

export { SCENE_VIEW, type SceneCharacter, type SceneView } from "./shared.ts";

export interface CharacterBadgeProps {
  readonly character: SceneCharacter;
}

export const CHARACTER_BADGES = definePoint<ComponentType<CharacterBadgeProps>>("world.character_badges");
export const CHARACTER_CHOICES = definePoint<(id: string) => string>("world.character_choices");
export const CHARACTER_PORTRAITS = definePoint<string>("world.character_portraits");
export const ROOM_IMAGES = definePoint<string>("world.room_images");
export const ROOM_MAPS = definePoint<{ className: string; rooms: RoomMap }>("world.room_maps");

function ScenePanel() {
  const scene = useView(SCENE_VIEW);
  const { assembly, snapshot, waiting, act } = useGame();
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
  for (const id of map?.rooms.keys() ?? []) placements.set(moveChoiceId(id), "hidden");
  const routes = map && routesFrom(map.rooms, scene.roomId);
  const available = new Set(snapshot.choices.map(({ id }) => id));
  const side = map && routes && (
    <nav class={map.className} aria-label="地图">
      {Array.from(map.rooms, ([id, { name }]) => {
        const current = scene.roomId === id;
        const first = routes.firstExit(id);
        const reachable = first !== undefined && available.has(moveChoiceId(first));
        return (
          <button
            key={id}
            type="button"
            disabled={waiting || !reachable}
            aria-label={reachable ? `前往${name}` : `${name}，${current ? "当前位置" : "不可直达"}`}
            aria-current={current ? "location" : undefined}
            onClick={() => act(...routes.pathTo(id).map(moveChoiceId))}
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
                disabled={waiting}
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
