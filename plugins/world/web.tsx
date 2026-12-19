import { contribute, definePlugin, definePoint, type PluginDef } from "@erark/base";
import { type Command, PLAY_LAYOUT, TailPanel, useGame, usePoint, useView } from "@erark/web-kit";
import type { ComponentChildren, ComponentType } from "preact";
import { useLayoutEffect, useRef, useState } from "preact/hooks";
import { moveChoiceId, type RoomMap, routesFrom, SCENE_VIEW, type SceneCharacter } from "./shared.ts";
import "./scene.css";

export { SCENE_VIEW, type SceneCharacter, type SceneView } from "./shared.ts";

export interface CharacterBadgeProps {
  readonly character: SceneCharacter;
}

export const CHARACTER_BADGES = definePoint<ComponentType<CharacterBadgeProps>>("world.character_badges");
export const CHARACTER_CHOICES = definePoint<{ id: (actor: string) => string; label: string; solo?: string }>(
  "world.character_choices",
);
export const CHARACTER_PORTRAITS = definePoint<string>("world.character_portraits");
export const ROOM_IMAGES = definePoint<string>("world.room_images");
export interface RoomMapProps {
  readonly roomId: string;
  readonly waiting: boolean;
  destination(id: string): { minutes: number; go(): void } | undefined;
}

export const ROOM_MAPS = definePoint<{ Panel: ComponentType<RoomMapProps>; rooms: RoomMap }>("world.room_maps");

function ScenePanel() {
  const scene = useView(SCENE_VIEW);
  const { assembly, snapshot, waiting, act, result, dismissResult } = useGame();
  const badges = usePoint(CHARACTER_BADGES);
  const interactions = usePoint(CHARACTER_CHOICES);
  const [selection, select] = useState<{ room: string; id: string | null }>();
  const selected = selection?.room === scene.roomId ? selection.id : undefined;
  const target = selected === undefined ? scene.characters[0] : scene.characters.find((c) => c.id === selected);
  useLayoutEffect(() => {
    if (selected === undefined) select(target && { room: scene.roomId, id: target.id });
    else if (selected !== null && !target) select({ room: scene.roomId, id: null });
  }, [scene.roomId, selected, target?.id]);
  const map = assembly.get(ROOM_MAPS, scene.roomId);
  const image = assembly.get(ROOM_IMAGES, scene.roomId);
  const available = new Map(snapshot.choices.map((choice) => [choice.id, choice]));
  let side: ComponentChildren;
  if (map) {
    const routes = routesFrom(map.rooms, scene.roomId);
    const exits = new Set<string>();
    for (const id of map.rooms.keys()) {
      if (available.delete(moveChoiceId(id))) exits.add(id);
    }
    side = (
      <map.Panel
        roomId={scene.roomId}
        waiting={waiting}
        destination={(id) => {
          const first = routes.firstExit(id);
          const minutes = routes.minutesTo(id);
          if (!first || minutes === undefined || !exits.has(first)) return undefined;
          return { minutes, go: () => act(...routes.pathTo(id).map(moveChoiceId)) };
        }}
      />
    );
  }
  const previous = useRef<{ room: string; slots: Map<string, Command> }>();
  const slots = new Map<string, Command>();
  if (previous.current?.room === scene.roomId && (waiting || result.length > 0)) {
    for (const [key, { label }] of previous.current.slots) slots.set(key, { label, id: null });
  }
  useLayoutEffect(() => {
    if (!waiting) previous.current = { room: scene.roomId, slots };
  });
  const interrupted = result
    .at(-1)
    ?.find(
      (packet) =>
        packet.kind === "story" &&
        packet.facts.target !== undefined &&
        !scene.characters.some((character) => character.id === packet.facts.target),
    );
  const interruptedAction = interrupted?.kind === "story" && interrupted.facts.action;
  for (const [key, interaction] of interactions) {
    const choice = target && available.get(interaction.id(target.id));
    for (const character of scene.characters) available.delete(interaction.id(character.id));
    if (interaction.solo) {
      const solo = available.get(interaction.solo);
      available.delete(interaction.solo);
      if (interaction.solo === interruptedAction) slots.set(key, { label: interaction.label, id: null });
      else if (choice) slots.set(key, choice);
      else if (solo) slots.set(key, target ? { label: solo.label, id: null } : solo);
    } else if (choice) slots.set(key, { ...choice, primary: true });
    else if (selected !== undefined) slots.set(key, { label: interaction.label, id: null });
  }
  for (const [id, choice] of available) slots.set(id, choice);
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
      commands={[...slots.values()]}
    >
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
                select({ room: scene.roomId, id: target?.id === id ? null : id });
                dismissResult();
              }}
            >
              {src && <img src={src} alt="" />}
              <span class="er-scene-name">{name}</span>
            </button>
          );
        })}
      </section>
    </TailPanel>
  );
}

export const worldWebPlugin: PluginDef = definePlugin({
  id: "world",
  contributions: [contribute(PLAY_LAYOUT, "world.scene", ScenePanel)],
});

export default worldWebPlugin;
