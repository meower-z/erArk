import { type Assembly, contribute, definePlugin, definePoint, type PluginDef, type Point } from "@erark/base";
import {
  type Activity,
  type EntityId,
  entityField,
  entityMap,
  globalField,
  globalMap,
  type Json,
  type ReadView,
  type TriggerView,
  WATCH_ACTIONS,
  WATCH_CLOCK,
  type WriteHandle,
} from "@erark/kernel";
import { type DayClockView, dayCyclePlugin, getDayClock } from "@erark/plugin-day-cycle";
import { addFavorability, favorabilityOf, favorabilityPlugin } from "@erark/plugin-favorability";
import { lastReadChapter, staminaPlugin, staminaView } from "@erark/plugin-stamina";
import {
  companionOf,
  locationOf,
  nameOf,
  npcsInRoom,
  sameRoom,
  stayedWithPlayer,
  worldPlugin,
} from "@erark/plugin-world";
import type { NarrativePiece, StoryPacket } from "@erark/protocol";
import {
  ACTIONS,
  DECIDE_NPC,
  EVENTS,
  FIELDS,
  INSTRUCTIONS,
  MAPS,
  NARRATE,
  ON_TIME_ELAPSE,
  ON_TURN,
} from "@erark/session";
import { chooseKojo, renderKojo, resolveKojoCatalog } from "./kojo.ts";
import {
  COOL_OFF_ACTION,
  clearLeave,
  coolOffDuration,
  decideLeave,
  hasIntimateConsent,
  isTalkInterrupted,
  moodOf,
  onRelationTimeElapse,
  RELATION_FIELDS,
  relationshipStageOf,
  setTalkInterrupted,
} from "./relation-state.ts";
import {
  endRelationAction,
  isRelationAction,
  narrateRelationAction,
  relationDuration,
  relationInstructions,
  startRelationAction,
  targetFromArgs,
} from "./relations.ts";
import {
  type InteractionOutcome,
  type MoodState,
  RELATION_ACTIONS,
  type RelationshipStage,
  TALK_ACTION,
  TALK_LABEL,
  talkChoiceId,
} from "./shared.ts";

export { interpolateKojo, type KojoTemplateVars, parseKojoPieces } from "./format.ts";
export {
  chooseKojo,
  KOJO_BANKS,
  type KojoBank,
  type KojoCatalog,
  type KojoEntry,
  type KojoQuery,
  type KojoRenderContext,
  parseKojoJsonl,
  renderKojo,
  resolveKojoCatalog,
} from "./kojo.ts";
export { evaluatePremises, KOJO_ROOM_TAGS, type KojoRoomTagsDef, type PremiseContext } from "./premises.ts";
export {
  characterIdByAdv,
  hasIntimateConsent,
  isAdultRomanceEligible,
  isIntimateWilling,
  moodOf,
  RELATION_PROFILES,
  RELATION_ROOMS,
  type RelationProfile,
  type RelationRoomDef,
  type RelationshipSnapshot,
  type RoomContext,
  relationOf,
  relationshipStageOf,
  roomPrivacyOf,
  takingSpace,
} from "./relation-state.ts";
export {
  APOLOGIZE_ACTION,
  CONFESSION_ACTION,
  EMBRACE_ACTION,
  GIVE_GIFT_ACTION,
  HAND_IN_HAND_ACTION,
  type InteractionOutcome,
  isAdultRelationAction,
  KISS_ACTION,
  LISTEN_COMPLAINT_ACTION,
  MASSAGE_ACTION,
  type MoodState,
  type RelationActionId,
  type RelationshipStage,
  type RoomPrivacy,
  STROKE_ACTION,
  TALK_ACTION,
} from "./shared.ts";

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

type ReactionLine = { readonly id: string; readonly target: EntityId | null };

export const DIALOGUES: Point<DialogueEntry> = definePoint<DialogueEntry>("talk.dialogues");
export const STORY_EVENTS: Point<StoryEventDef> = definePoint<StoryEventDef>("talk.story_events");
const LAST_TALK = entityField<string>("talk.last_line", "");
const LAST_ACTION_LINE = entityMap<string>("talk.last_action_line");
const TURN_REACTIONS = globalField<readonly ReactionLine[]>("talk.turn_reactions", []);
const SEEN_EVENTS = globalMap<number>("talk.seen_events");

const FALLBACK_LINE = "谢谢您抽空陪我聊一会儿，博士。";
const ANGRY_FALLBACK_LINE = "现在我没什么心情闲聊，博士。";

function parseTalkTarget(v: TriggerView, actor: EntityId, args: Json): EntityId {
  const target = targetFromArgs(args);
  if (typeof target !== "string") throw new TypeError(`${TALK_ACTION} requires { target: EntityId }`);
  if (target === actor || target === v.playerId || !v.hasActor(target) || !sameRoom(v, actor, target)) {
    throw new RangeError(`"${actor}" cannot talk to "${target}"`);
  }
  return target;
}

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

interface LineFilter {
  readonly together?: boolean;
  readonly outcome?: InteractionOutcome;
  readonly clock?: number;
  readonly intimateConsented?: boolean;
}

const RECENT_LINE_LIMIT = 4;

function recentLineIds(r: ReadView, entity: EntityId, action: string): readonly string[] {
  const stored = r.getEntityMap(LAST_ACTION_LINE, entity, action);
  if (stored !== undefined) return stored.split("\n").filter((id) => id.length > 0);
  const legacy = r.getEntity(LAST_TALK, entity);
  return legacy.length > 0 ? [legacy] : [];
}

function recordLineId(w: WriteHandle, entity: EntityId, action: string, id: string | undefined): void {
  if (!id) return;
  const stored = w.getEntityMap(LAST_ACTION_LINE, entity, action);
  const prior = stored !== undefined ? stored.split("\n").filter((item) => item.length > 0) : [];
  const next = [...prior.filter((seen) => seen !== id), id].slice(-RECENT_LINE_LIMIT);
  w.putEntityMap(LAST_ACTION_LINE, entity, action, next.join("\n"));
}

function chooseLineId(r: ReadView, assembly: Assembly, target: EntityId, action: string, filter: LineFilter = {}) {
  const { together = false, outcome, clock = r.clock, intimateConsented } = filter;
  const angry = action === TALK_ACTION && moodOf(r, target) === "angry";
  const recent = recentLineIds(r, target, action);
  const previous = recent[recent.length - 1] ?? "";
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

function selectReactions(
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

function resolveLinePieces(
  r: ReadView,
  assembly: Assembly,
  lineId: string | undefined,
  activity: Activity,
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

function nextEvent(v: TriggerView, assembly: Assembly) {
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

export const talkPlugin: PluginDef = definePlugin({
  id: "talk",
  requires: [worldPlugin],
  contributions: [
    contribute(FIELDS, LAST_TALK.id, LAST_TALK),
    contribute(FIELDS, TURN_REACTIONS.id, TURN_REACTIONS),
    ...RELATION_FIELDS.map((field) => contribute(FIELDS, field.id, field)),
    contribute(MAPS, LAST_ACTION_LINE.id, LAST_ACTION_LINE),
    contribute(MAPS, SEEN_EVENTS.id, SEEN_EVENTS),
    contribute(ON_TIME_ELAPSE, "talk.mood_cycle", (w, from, to, assembly) =>
      onRelationTimeElapse(w, from, to, assembly),
    ),
    contribute(ON_TURN, "talk.reactions", {
      before(r, _instruction, assembly) {
        const room = locationOf(r, r.playerId);
        return npcsInRoom(r, room).filter((id) => hasIntimateConsent(r, assembly, id, room));
      },
      after(w, ctx, prepared, assembly) {
        const settled = ctx.report.settled.find((s) => s.who === w.playerId);
        if (!settled || settled.activity.action === TALK_ACTION || isRelationAction(settled.activity.action)) {
          w.setGlobal(TURN_REACTIONS, []);
          return;
        }
        const preConsented = new Set(
          Array.isArray(prepared) ? prepared.filter((id): id is EntityId => typeof id === "string") : [],
        );
        w.setGlobal(TURN_REACTIONS, selectReactions(w, settled.activity, assembly, preConsented));
      },
    }),
    contribute(DECIDE_NPC, "talk.leave", (r, actor, assembly) => decideLeave(r, actor, assembly)),
    contribute(EVENTS, "talk.events", {
      scope: "global",
      priority: 0,
      watch: [WATCH_CLOCK, WATCH_ACTIONS, SEEN_EVENTS],
      trigger: (v, assembly) =>
        v.clock > 0 && v.actionOf(v.playerId) === undefined && nextEvent(v, assembly) !== undefined,
      handle(w, assembly) {
        const event = nextEvent(w, assembly);
        if (event) w.putGlobalMap(SEEN_EVENTS, event[0], w.clock);
      },
    }),
    contribute(ACTIONS, COOL_OFF_ACTION, {
      duration: (r, _actor, args) => coolOffDuration(r, args),
      end: (w, actor) => clearLeave(w, actor),
    }),
    contribute(ACTIONS, TALK_ACTION, {
      duration: (r, actor, args) => {
        parseTalkTarget(r, actor, args);
        return 10;
      },
      end: (w, _actor, activity, assembly) => {
        const target = targetFromArgs(activity.args);
        if (typeof target !== "string") return;
        if (!stayedWithPlayer(w, target, activity.start)) {
          setTalkInterrupted(w, target, true);
          w.setEntity(LAST_TALK, target, "");
          return;
        }
        setTalkInterrupted(w, target, false);
        const angry = moodOf(w, target) === "angry";
        const consented = hasIntimateConsent(w, assembly, target, locationOf(w, w.playerId));
        if (!angry && assembly.plugins.includes(favorabilityPlugin)) addFavorability(w, target, 1);
        const id = chooseLineId(w, assembly, target, TALK_ACTION, {
          clock: activity.start,
          intimateConsented: consented,
        });
        w.setEntity(LAST_TALK, target, id ?? "");
        recordLineId(w, target, TALK_ACTION, id);
      },
    }),
    ...RELATION_ACTIONS.map(({ action }) =>
      contribute(ACTIONS, action, {
        duration: (r, actor, args, assembly) => relationDuration(r, actor, args, assembly, action),
        start: (w, _actor, activity, assembly) => startRelationAction(w, activity, assembly, action),
        end: (w, _actor, activity, assembly) =>
          endRelationAction(w, activity, assembly, action, (target, outcome) => {
            const id = outcome
              ? chooseLineId(w, assembly, target, action, { outcome, clock: activity.start })
              : undefined;
            w.setEntity(LAST_TALK, target, id ?? "");
            recordLineId(w, target, action, id);
          }),
      }),
    ),
    contribute(INSTRUCTIONS, TALK_ACTION, (r) =>
      npcsInRoom(r, locationOf(r, r.playerId)).map((target) => ({
        id: talkChoiceId(target),
        label: TALK_LABEL,
        action: TALK_ACTION,
        args: { target },
      })),
    ),
    contribute(INSTRUCTIONS, "talk.relations", (r, assembly) => relationInstructions(r, assembly)),
    contribute(NARRATE, TALK_ACTION, (r, ctx, assembly) => {
      const settled = ctx.report.settled.find((s) => s.who === r.playerId);
      if (!settled) return null;
      const { action, args } = settled.activity;
      const room = locationOf(r, r.playerId);
      const facts = { now: ctx.afterNow, actor: r.playerId, action, room };
      if (action === TALK_ACTION) {
        const target = targetFromArgs(args);
        if (typeof target !== "string") return null;
        const speaker = nameOf(r, target);
        if (isTalkInterrupted(r, target)) {
          return {
            kind: "story",
            facts: { ...facts, target },
            notice: [{ kind: "text", text: `${speaker}中途离开了，交谈只好暂告一段落。` }],
          };
        }
        const pieces = resolveLinePieces(r, assembly, r.getEntity(LAST_TALK, target), settled.activity, room, target);
        const angry = moodOf(r, target) === "angry";
        return {
          kind: "story",
          facts: { ...facts, target },
          notice: [{ kind: "text", text: `你与${speaker}交谈了一会儿。` }],
          story: pieces ?? [{ kind: "speech", speaker, text: angry ? ANGRY_FALLBACK_LINE : FALLBACK_LINE }],
        };
      }
      if (isRelationAction(action)) {
        const target = targetFromArgs(args);
        if (typeof target !== "string") return null;
        const pieces = resolveLinePieces(r, assembly, r.getEntity(LAST_TALK, target), settled.activity, room, target);
        return narrateRelationAction(r, assembly, action, target, ctx.afterNow, room, pieces);
      }
      const reactions: StoryPacket[] = [];
      for (const { target, id } of r.getGlobal(TURN_REACTIONS)) {
        const pieces = resolveLinePieces(r, assembly, id, settled.activity, room, target ?? undefined);
        if (pieces) reactions.push({ kind: "story", facts: target ? { ...facts, target } : facts, story: pieces });
      }
      return reactions;
    }),
    contribute(NARRATE, "talk.events", (r, { beforeNow, afterNow }, assembly) => {
      const stories: StoryPacket[] = [];
      for (const [id, event] of assembly.entries(STORY_EVENTS)) {
        const now = r.getGlobalMap(SEEN_EVENTS, id);
        if (now === undefined || now <= beforeNow || now > afterNow) continue;
        stories.push({
          kind: "story",
          facts: { now, actor: r.playerId, action: id },
          notice: [{ kind: "text", text: event.notice }],
          story: event.story,
        });
      }
      return stories;
    }),
  ],
});

export default talkPlugin;
