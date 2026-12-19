import { type Assembly, contribute, definePlugin, definePoint, type PluginDef, type Point } from "@erark/base";
import {
  type Activity,
  type EntityId,
  entityField,
  globalMap,
  type Json,
  type ReadView,
  type TriggerView,
  WATCH_ACTIONS,
  WATCH_CLOCK,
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
import { ACTIONS, DECIDE_NPC, EVENTS, FIELDS, INSTRUCTIONS, MAPS, NARRATE, ON_TIME_ELAPSE } from "@erark/session";
import { chooseKojo, renderKojo, resolveKojoCatalog } from "./kojo.ts";
import {
  COOL_OFF_ACTION,
  clearLeave,
  coolOffDuration,
  decideLeave,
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
  isAdultRomanceEligible,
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

export const DIALOGUES: Point<DialogueEntry> = definePoint<DialogueEntry>("talk.dialogues");
export const STORY_EVENTS: Point<StoryEventDef> = definePoint<StoryEventDef>("talk.story_events");
const LAST_TALK = entityField<string>("talk.last_line", "");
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

function matches(v: TriggerView, assembly: Assembly, rule: DialogueEntry | StoryEventDef): boolean {
  if (rule.rooms && !rule.rooms.includes(locationOf(v, v.playerId))) return false;
  if (rule.periods || rule.minDay !== undefined) {
    if (!assembly.plugins.includes(dayCyclePlugin)) return false;
    const { day, period } = getDayClock(v.clock);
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
  readonly requireMoodMatch?: boolean;
}

function chooseLine(r: ReadView, assembly: Assembly, target: EntityId, action: string, filter: LineFilter = {}) {
  const { together = false, outcome, requireMoodMatch = false } = filter;
  const matchesAction = assembly
    .entries(DIALOGUES)
    .filter(
      ([, line]) =>
        line.action === action &&
        line.characterId === target &&
        !!line.together === together &&
        (outcome ? line.outcome === outcome : line.outcome === undefined) &&
        (!requireMoodMatch || Boolean(line.moods?.length)) &&
        (!line.chapter || lastReadChapter(r, assembly, line.chapter.bookId) === line.chapter.index) &&
        matches(r, assembly, line),
    );
  if (matchesAction.length < 2) return matchesAction[0];
  const previous = r.getEntity(LAST_TALK, target);
  const alternatives = matchesAction.filter(([id]) => id !== previous);
  const context = Math.max(...alternatives.map(([, line]) => specificity(line)));
  const best = alternatives.filter(([, line]) => specificity(line) === context);
  const stage = Math.max(...best.map(([, line]) => line.minFavorability ?? 0));
  return r.rng("talk.line", target).choice(best.filter(([, line]) => (line.minFavorability ?? 0) === stage));
}

function resolveLinePieces(
  r: ReadView,
  assembly: Assembly,
  lineId: string,
  activity: Activity,
  room: string,
  target: EntityId,
): readonly NarrativePiece[] | undefined {
  const dialogue = assembly.get(DIALOGUES, lineId);
  if (dialogue) return dialogue.pieces;
  const entry = resolveKojoCatalog(assembly).byId.get(lineId);
  if (!entry) return undefined;
  return renderKojo(r, assembly, entry, {
    room,
    target,
    action: activity.action,
    startClock: activity.start,
    duration: activity.end - activity.start,
  });
}

function chooseTargetActionPieces(
  r: ReadView,
  assembly: Assembly,
  activity: Activity,
  room: string,
  target: EntityId,
  together: boolean,
): readonly NarrativePiece[] | undefined {
  const dialogue = chooseLine(r, assembly, target, activity.action, { together })?.[1];
  if (dialogue) return dialogue.pieces;
  const entry = chooseKojo(r, assembly, { action: activity.action, target, together });
  if (!entry) return undefined;
  return renderKojo(r, assembly, entry, {
    room,
    target,
    action: activity.action,
    startClock: activity.start,
    duration: activity.end - activity.start,
  });
}

function chooseSoloActionPieces(
  r: ReadView,
  assembly: Assembly,
  activity: Activity,
  room: string,
): readonly NarrativePiece[] | undefined {
  const entry = chooseKojo(r, assembly, { action: activity.action });
  if (!entry) return undefined;
  return renderKojo(r, assembly, entry, {
    room,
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
    ...RELATION_FIELDS.map((field) => contribute(FIELDS, field.id, field)),
    contribute(MAPS, SEEN_EVENTS.id, SEEN_EVENTS),
    contribute(ON_TIME_ELAPSE, "talk.mood_cycle", (w, from, to, assembly) =>
      onRelationTimeElapse(w, from, to, assembly),
    ),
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
        if (!angry && assembly.plugins.includes(favorabilityPlugin)) addFavorability(w, target, 1);
        const dialogueId = chooseLine(w, assembly, target, TALK_ACTION, { requireMoodMatch: angry })?.[0];
        const kojoId =
          dialogueId ??
          chooseKojo(w, assembly, {
            action: TALK_ACTION,
            ...(angry ? { outcome: "refuse" as const } : {}),
            target,
            previousId: w.getEntity(LAST_TALK, target),
          })?.id;
        w.setEntity(LAST_TALK, target, kojoId ?? "");
      },
    }),
    ...RELATION_ACTIONS.map(({ action }) =>
      contribute(ACTIONS, action, {
        duration: (r, actor, args, assembly) => relationDuration(r, actor, args, assembly, action),
        start: (w, _actor, activity, assembly) => startRelationAction(w, activity, assembly, action),
        end: (w, _actor, activity, assembly) =>
          endRelationAction(w, activity, assembly, action, (target, outcome) => {
            if (!outcome) {
              w.setEntity(LAST_TALK, target, "");
              return;
            }
            const dialogueId = chooseLine(w, assembly, target, action, { outcome })?.[0];
            const kojoId =
              dialogueId ??
              chooseKojo(w, assembly, {
                action,
                outcome,
                target,
                previousId: w.getEntity(LAST_TALK, target),
              })?.id;
            w.setEntity(LAST_TALK, target, kojoId ?? "");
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
      const explicitTarget = targetFromArgs(args);
      if (typeof explicitTarget === "string") {
        if (!stayedWithPlayer(r, explicitTarget, settled.activity.start)) return null;
        const pieces = chooseTargetActionPieces(r, assembly, settled.activity, room, explicitTarget, true);
        return pieces ? [{ kind: "story", facts: { ...facts, target: explicitTarget }, story: pieces }] : [];
      }
      const companion = companionOf(r, settled.activity);
      if (companion && !companion.present) return null;
      const targets = companion
        ? [companion.id]
        : npcsInRoom(r, room).filter((id) => stayedWithPlayer(r, id, settled.activity.start));
      const reactions: StoryPacket[] = [];
      for (const target of targets) {
        const pieces = chooseTargetActionPieces(r, assembly, settled.activity, room, target, !!companion);
        if (pieces) reactions.push({ kind: "story", facts: { ...facts, target }, story: pieces });
      }
      if (reactions.length === 0 && !companion) {
        const solo = chooseSoloActionPieces(r, assembly, settled.activity, room);
        if (solo) reactions.push({ kind: "story", facts, story: solo });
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
