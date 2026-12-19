import { type Assembly, definePoint, type Point } from "@erark/base";
import {
  type Activity,
  type EntityId,
  entityField,
  entityMap,
  globalField,
  globalMap,
  type ReadView,
  type TriggerView,
  type WriteHandle,
} from "@erark/kernel";
import { type DayClockView, dayCyclePlugin, getDayClock } from "@erark/plugin-day-cycle";
import { favorabilityOf, favorabilityPlugin } from "@erark/plugin-favorability";
import { lastReadChapter, staminaPlugin, staminaView } from "@erark/plugin-stamina";
import { companionOf, locationOf, npcsInRoom, sameRoom, stayedWithPlayer } from "@erark/plugin-world";
import type { NarrativePiece } from "@erark/protocol";
import { chooseKojo, renderKojo, resolveKojoCatalog } from "./kojo.ts";
import { moodOf, relationshipStageOf } from "./relation-state.ts";
import { targetFromArgs } from "./relations.ts";
import { type InteractionOutcome, type MoodState, type RelationshipStage, TALK_ACTION } from "./shared.ts";

interface Conditions {
  readonly rooms?: readonly string[];
  readonly periods?: readonly DayClockView["period"][];
  readonly minDay?: number;
  readonly tired?: boolean;
  readonly minFavorability?: number;
  readonly maxFavorability?: number;
  readonly stages?: readonly RelationshipStage[];
  readonly moods?: readonly MoodState[];
}

export interface DialogueEntry extends Conditions {
  readonly together?: boolean;
  readonly chapter?: { readonly bookId: string; readonly index: number };
  readonly outcome?: InteractionOutcome;
  readonly characterId: EntityId;
  readonly action: string;
  readonly pieces: readonly NarrativePiece[];
}

export interface StoryEventDef extends Conditions {
  readonly characterId?: EntityId;
  readonly notice: string;
  readonly story: readonly NarrativePiece[];
}

export type ReactionLine = { readonly id: string; readonly target: EntityId | null };

export interface LineFilter {
  readonly together?: boolean;
  readonly outcome?: InteractionOutcome;
  readonly clock?: number;
  readonly intimateConsented?: boolean;
}

export interface LineActivityWindow {
  readonly action: string;
  readonly start: number;
  readonly end: number;
}

export const DIALOGUES: Point<DialogueEntry> = definePoint<DialogueEntry>("talk.dialogues");
export const STORY_EVENTS: Point<StoryEventDef> = definePoint<StoryEventDef>("talk.story_events");
export const LAST_TALK = entityField<string>("talk.last_line", "");
export const RECENT_LINES = entityMap<readonly string[] | string>("talk.last_action_line");
export const TURN_REACTIONS = globalField<readonly ReactionLine[]>("talk.turn_reactions", []);
export const SEEN_EVENTS = globalMap<number>("talk.seen_events");

const RECENT_LINE_LIMIT = 4;

function matches(v: TriggerView, assembly: Assembly, rule: DialogueEntry | StoryEventDef, clock = v.clock): boolean {
  if (rule.rooms && !rule.rooms.includes(locationOf(v, v.playerId))) return false;
  if (rule.periods || rule.minDay !== undefined) {
    if (!assembly.plugins.includes(dayCyclePlugin)) return false;
    const { day, period } = getDayClock(clock);
    if (day < (rule.minDay ?? 1) || (rule.periods && !rule.periods.includes(period))) return false;
  }
  if (rule.tired !== undefined) {
    if (!assembly.plugins.includes(staminaPlugin) || (staminaView(v).level !== "fresh") !== rule.tired) return false;
  }
  if (rule.stages) {
    if (rule.characterId === undefined || !rule.stages.includes(relationshipStageOf(v, assembly, rule.characterId))) {
      return false;
    }
  }
  if (rule.moods) {
    if (rule.characterId === undefined || !rule.moods.includes(moodOf(v, rule.characterId))) return false;
  }
  if (rule.minFavorability === undefined && rule.maxFavorability === undefined) return true;
  if (rule.characterId === undefined) return false;
  const value = assembly.plugins.includes(favorabilityPlugin) ? favorabilityOf(v, rule.characterId) : 0;
  return value >= (rule.minFavorability ?? -Infinity) && value <= (rule.maxFavorability ?? Infinity);
}

function specificity(line: DialogueEntry) {
  return (
    Number(!!line.rooms) +
    Number(!!line.periods) +
    Number(line.tired !== undefined) +
    Number(line.minDay !== undefined) +
    Number(!!line.stages) +
    Number(!!line.moods) * 2
  );
}

function recentLineIds(r: ReadView, entity: EntityId, action: string): readonly string[] {
  const stored = r.getEntityMap(RECENT_LINES, entity, action) ?? r.getEntity(LAST_TALK, entity);
  if (typeof stored !== "string") return stored;
  return stored ? [stored] : [];
}

export function recordLineId(w: WriteHandle, entity: EntityId, action: string, id: string | undefined): void {
  if (!id) return;
  const prior = recentLineIds(w, entity, action).filter((seen) => seen !== id);
  w.putEntityMap(RECENT_LINES, entity, action, [...prior, id].slice(-RECENT_LINE_LIMIT));
}

export function chooseLineId(
  r: ReadView,
  assembly: Assembly,
  target: EntityId,
  action: string,
  filter: LineFilter = {},
) {
  const { together = false, outcome, clock = r.clock, intimateConsented } = filter;
  const angry = action === TALK_ACTION && moodOf(r, target) === "angry";
  const recent = recentLineIds(r, target, action);
  const previous = recent.at(-1);
  const entry = chooseKojo(r, assembly, {
    action,
    target,
    recentIds: recent,
    clock,
    ...(intimateConsented !== undefined ? { intimateConsented } : {}),
    ...(angry ? { outcome: "refuse" as const } : { together, ...(outcome !== undefined ? { outcome } : {}) }),
  });
  if (entry) return entry.id;
  const matchesAction = assembly
    .entries(DIALOGUES)
    .filter(
      ([, line]) =>
        line.action === action &&
        line.characterId === target &&
        !!line.together === together &&
        (outcome ? line.outcome === outcome : line.outcome === undefined) &&
        (!angry || Boolean(line.moods?.length)) &&
        (!line.chapter || lastReadChapter(r, assembly, line.chapter.bookId) === line.chapter.index) &&
        matches(r, assembly, line, clock),
    );
  if (matchesAction.length < 2) return matchesAction[0]?.[0];
  const alternatives = matchesAction.filter(([id]) => id !== previous);
  const context = Math.max(...alternatives.map(([, line]) => specificity(line)));
  const best = alternatives.filter(([, line]) => specificity(line) === context);
  const stage = Math.max(...best.map(([, line]) => line.minFavorability ?? 0));
  return r.rng("talk.line", target).choice(best.filter(([, line]) => (line.minFavorability ?? 0) === stage))?.[0];
}

export function selectReactions(
  w: WriteHandle,
  activity: Activity,
  assembly: Assembly,
  preConsented: ReadonlySet<EntityId>,
): readonly ReactionLine[] {
  const { action, args, start } = activity;
  const room = locationOf(w, w.playerId);
  const explicitTarget = targetFromArgs(args);
  const companion =
    typeof explicitTarget === "string"
      ? { id: explicitTarget, present: stayedWithPlayer(w, explicitTarget, start) }
      : companionOf(w, activity);
  if (companion && !companion.present) return [];
  const targets = companion ? [companion.id] : npcsInRoom(w, room).filter((id) => stayedWithPlayer(w, id, start));
  const reactions: ReactionLine[] = [];
  let hasTargetKojo = false;
  for (const target of targets) {
    const id = chooseLineId(w, assembly, target, action, {
      together: !!companion,
      clock: start,
      intimateConsented: preConsented.has(target),
    });
    if (!id) continue;
    recordLineId(w, target, action, id);
    if (resolveKojoCatalog(assembly).byId.has(id)) hasTargetKojo = true;
    reactions.push({ target, id });
  }
  if (!hasTargetKojo && !companion) {
    const id = chooseKojo(w, assembly, {
      action,
      clock: start,
      recentIds: recentLineIds(w, w.playerId, action),
    })?.id;
    if (id) {
      recordLineId(w, w.playerId, action, id);
      reactions.unshift({ target: null, id });
    }
  }
  return reactions;
}

export function resolveLinePieces(
  r: ReadView,
  assembly: Assembly,
  lineId: string | undefined,
  activity: LineActivityWindow,
  room: string,
  target?: EntityId,
): readonly NarrativePiece[] | undefined {
  if (!lineId) return undefined;
  const entry = resolveKojoCatalog(assembly).byId.get(lineId);
  if (!entry) return assembly.get(DIALOGUES, lineId)?.pieces;
  return renderKojo(r, assembly, entry, {
    room,
    ...(target !== undefined ? { target } : {}),
    action: activity.action,
    startClock: activity.start,
    duration: activity.end - activity.start,
  });
}

export function nextEvent(v: TriggerView, assembly: Assembly) {
  return assembly
    .entries(STORY_EVENTS)
    .find(
      ([id, event]) =>
        v.getGlobalMap(SEEN_EVENTS, id) === undefined &&
        (event.characterId === undefined ||
          (v.hasActor(event.characterId) && sameRoom(v, v.playerId, event.characterId))) &&
        matches(v, assembly, event),
    );
}
