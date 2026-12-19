import { contribute, definePlugin, definePoint, type PluginDef } from "@erark/base";
import type { Snapshot } from "@erark/protocol";
import { type Command, PLAY_LAYOUT, TailPanel, useGame, usePoint, useView } from "@erark/web-kit";
import type { ComponentChildren, ComponentType } from "preact";
import { useLayoutEffect, useRef, useState } from "preact/hooks";
import {
  DOOR_VIEW,
  type DoorView,
  LOCK_DOOR_ACTION,
  moveChoiceId,
  POSITIONS_VIEW,
  type RoomMap,
  routesFrom,
  SCENE_VIEW,
  type SceneCharacter,
  UNLOCK_DOOR_ACTION,
} from "./shared.ts";
import "./scene.css";

export {
  type ActorPosition,
  DOOR_VIEW,
  type DoorState,
  type DoorType,
  type DoorView,
  LOCK_DOOR_ACTION,
  LOCK_DOOR_LABEL,
  POSITIONS_VIEW,
  SCENE_VIEW,
  type SceneCharacter,
  type SceneView,
  UNLOCK_DOOR_ACTION,
  UNLOCK_DOOR_LABEL,
} from "./shared.ts";

export interface CharacterBadgeProps {
  readonly character: SceneCharacter;
}

export interface CharacterChoiceDef {
  readonly id: (actor: string) => string;
  readonly label: string;
  readonly solo?: string;
  readonly optional?: boolean;
  readonly group?: string;
}

export interface ActorStatus {
  readonly label: string;
  readonly active?: boolean;
}

export const CHARACTER_BADGES = definePoint<ComponentType<CharacterBadgeProps>>("world.character_badges");
export const CHARACTER_CHOICES = definePoint<CharacterChoiceDef>("world.character_choices");
export const CHARACTER_PORTRAITS = definePoint<string>("world.character_portraits");
export const ACTOR_STATUS =
  definePoint<(views: Snapshot["views"], actorId: string) => ActorStatus | undefined>("world.actor_status");
export const PREFERRED_TARGET =
  definePoint<(views: Snapshot["views"]) => string | null | undefined>("world.preferred_target");
export const ROOM_IMAGES = definePoint<string>("world.room_images");
export interface RoomMapProps {
  readonly roomId: string;
  readonly waiting: boolean;
  destination(id: string): { minutes: number; go(): void } | undefined;
}

export const ROOM_MAPS = definePoint<{ Panel: ComponentType<RoomMapProps>; rooms: RoomMap }>("world.room_maps");

function ScenePanel() {
  const scene = useView(SCENE_VIEW);
  const positions = useView(POSITIONS_VIEW);
  const { assembly, snapshot, waiting, act, result, dismissResult } = useGame();
  const badges = usePoint(CHARACTER_BADGES);
  const interactions = usePoint(CHARACTER_CHOICES);
  const actorStatuses = usePoint(ACTOR_STATUS);
  const preferredTargets = usePoint(PREFERRED_TARGET);
  const rosterDialog = useRef<HTMLDialogElement>(null);
  const pendingTarget = useRef<string | undefined>();
  const [selection, select] = useState<{ room: string; id: string | null }>();
  const selected = selection?.room === scene.roomId ? selection.id : undefined;
  let target: SceneCharacter | undefined;
  if (selected === undefined) {
    const wanted = pendingTarget.current;
    if (wanted !== undefined) target = scene.characters.find((c) => c.id === wanted);
    if (!target) {
      for (const [, pick] of preferredTargets) {
        const id = pick(snapshot.views);
        if (!id) continue;
        target = scene.characters.find((c) => c.id === id);
        if (target) break;
      }
    }
    target ??= scene.characters[0];
  } else {
    target = scene.characters.find((c) => c.id === selected);
  }
  useLayoutEffect(() => {
    if (selected === undefined) {
      if (!waiting) pendingTarget.current = undefined;
      select(target && { room: scene.roomId, id: target.id });
    } else if (selected !== null && !target) {
      select({ room: scene.roomId, id: null });
    }
  }, [scene.roomId, selected, target?.id, waiting]);
  const map = assembly.get(ROOM_MAPS, scene.roomId);
  const image = assembly.get(ROOM_IMAGES, scene.roomId);
  const door = snapshot.views[DOOR_VIEW.id] as DoorView | undefined;
  const blockedRooms = door?.blockedRooms.length ? new Set(door.blockedRooms) : undefined;
  const available = new Map(snapshot.choices.map((choice) => [choice.id, choice]));
  let destination: (id: string) => { minutes: number; go(): void } | undefined;
  let mapPanel: ComponentChildren;
  if (map) {
    const routes = routesFrom(map.rooms, scene.roomId, blockedRooms);
    const exits = new Set<string>();
    for (const id of map.rooms.keys()) {
      if (available.delete(moveChoiceId(id))) exits.add(id);
    }
    destination = (id) => {
      const first = routes.firstExit(id);
      const minutes = routes.minutesTo(id);
      if (!first || minutes === undefined || !exits.has(first)) return undefined;
      return { minutes, go: () => act(...routes.pathTo(id).map(moveChoiceId)) };
    };
    mapPanel = <map.Panel roomId={scene.roomId} waiting={waiting} destination={destination} />;
  } else {
    destination = (id) => {
      const choiceId = moveChoiceId(id);
      if (!available.has(choiceId)) return undefined;
      return { minutes: 0, go: () => act(choiceId) };
    };
  }
  const side =
    mapPanel || positions.length > 0 ? (
      <div class="er-side">
        {mapPanel}
        {positions.length > 0 && (
          <button
            type="button"
            class="er-roster-open"
            aria-haspopup="dialog"
            disabled={waiting}
            onClick={() => rosterDialog.current?.showModal()}
          >
            干员位置一览
          </button>
        )}
      </div>
    ) : undefined;
  const frozen = useRef<{ room: string; slots: Map<string, Command> }>();
  const latest = useRef<{ room: string; slots: Map<string, Command> }>();
  const wasWaiting = useRef(false);
  if (waiting && !wasWaiting.current && latest.current) frozen.current = latest.current;
  wasWaiting.current = waiting;
  const previous = frozen.current?.room === scene.roomId && (waiting || result.length > 0) ? frozen.current : undefined;
  const slots = new Map<string, Command>();
  if (previous) {
    for (const [key, { label }] of previous.slots) slots.set(key, { label, id: null });
  }
  useLayoutEffect(() => {
    if (!waiting) latest.current = { room: scene.roomId, slots };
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
    const slotKey = interaction.group ?? key;
    const choice = target && available.get(interaction.id(target.id));
    for (const character of scene.characters) available.delete(interaction.id(character.id));
    if (interaction.solo) {
      const solo = available.get(interaction.solo);
      available.delete(interaction.solo);
      if (interaction.solo === interruptedAction) slots.set(slotKey, { label: interaction.label, id: null });
      else if (choice) slots.set(slotKey, choice);
      else if (solo) slots.set(slotKey, target ? { label: solo.label, id: null } : solo);
    } else if (interaction.optional) {
      if (choice) {
        const prior = previous?.slots.get(slotKey);
        if (prior && prior.id !== null && prior.id !== choice.id) continue;
        slots.set(slotKey, choice);
      }
    } else if (choice) slots.set(slotKey, { ...choice, primary: true });
    else if (selected !== undefined) slots.set(slotKey, { label: interaction.label, id: null });
  }
  const doorChoice = available.get(LOCK_DOOR_ACTION) ?? available.get(UNLOCK_DOOR_ACTION);
  available.delete(LOCK_DOOR_ACTION);
  available.delete(UNLOCK_DOOR_ACTION);
  if (doorChoice) {
    const prior = previous?.slots.get("world.door");
    if (!prior || prior.id === null || prior.id === doorChoice.id) {
      slots.set("world.door", doorChoice);
    }
  }
  for (const [id, choice] of available) slots.set(id, choice);
  const targetTags = target
    ? actorStatuses
        .map(([, read]) => read(snapshot.views, target.id))
        .filter((entry): entry is ActorStatus => entry !== undefined && entry.active === true)
    : [];
  const status = target && (badges.length > 0 || targetTags.length > 0) && (
    <section class="er-target" data-actor={target.id} aria-label={`${target.name}状态`}>
      <h2>
        {target.name}
        {targetTags.map(({ label }) => (
          <small key={label} class="er-actor-tag">
            {label}
          </small>
        ))}
      </h2>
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
      <section class="er-scene" data-room={scene.roomId} data-door={door?.state} aria-label="同房角色">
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
      {positions.length > 0 && (
        <dialog class="er-roster" ref={rosterDialog} aria-labelledby="er-roster-title">
          <header>
            <h2 id="er-roster-title">干员位置一览</h2>
            <button type="button" onClick={() => rosterDialog.current?.close()}>
              关闭
            </button>
          </header>
          <ul class="er-roster-list">
            {positions.map((actor) => {
              const statuses = actorStatuses
                .map(([, read]) => read(snapshot.views, actor.id))
                .filter((entry): entry is ActorStatus => entry !== undefined);
              const here = actor.roomId === scene.roomId;
              const trip = here ? undefined : destination(actor.roomId);
              return (
                <li key={actor.id} data-actor={actor.id}>
                  <div class="er-roster-info">
                    <div class="er-roster-head">
                      <strong>{actor.name}</strong>
                      {statuses.map(({ label, active }) => (
                        <span key={label} class="er-roster-status" data-active={active || undefined}>
                          {label}
                        </span>
                      ))}
                    </div>
                    <span class="er-roster-room">{actor.roomName}</span>
                  </div>
                  {here ? (
                    <button
                      type="button"
                      aria-label={`选择${actor.name}`}
                      disabled={waiting}
                      onClick={() => {
                        select({ room: scene.roomId, id: actor.id });
                        dismissResult();
                        rosterDialog.current?.close();
                      }}
                    >
                      同房
                    </button>
                  ) : (
                    <button
                      type="button"
                      aria-label={trip ? `前往${actor.name}所在的${actor.roomName}` : `${actor.name}所在位置不可直达`}
                      disabled={waiting || !trip}
                      onClick={() => {
                        if (!trip) return;
                        pendingTarget.current = actor.id;
                        rosterDialog.current?.close();
                        trip.go();
                      }}
                    >
                      {trip ? "前往" : "不可达"}
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        </dialog>
      )}
    </TailPanel>
  );
}

export const worldWebPlugin: PluginDef = definePlugin({
  id: "world",
  contributions: [contribute(PLAY_LAYOUT, "world.scene", ScenePanel)],
});

export default worldWebPlugin;
