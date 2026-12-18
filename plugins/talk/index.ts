import { type Assembly, contribute, definePlugin, definePoint, type PluginDef, type Point } from "@erark/base";
import {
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
import { ACTIONS, EVENTS, FIELDS, INSTRUCTIONS, MAPS, NARRATE } from "@erark/session";
import { TALK_ACTION, talkChoiceId } from "./shared.ts";

interface Conditions {
  readonly rooms?: readonly string[];
  readonly periods?: readonly DayClockView["period"][];
  readonly minDay?: number;
  readonly tired?: boolean;
  readonly minFavorability?: number;
  readonly maxFavorability?: number;
}

export interface DialogueEntry extends Conditions {
  readonly together?: boolean;
  readonly chapter?: { readonly bookId: string; readonly index: number };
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

export { TALK_ACTION };

const FALLBACK_LINE = "谢谢您抽空陪我聊一会儿，博士。";

function talkTarget(args: Json): Json | undefined {
  return typeof args === "object" && args !== null && !Array.isArray(args)
    ? (args as { readonly [key: string]: Json }).target
    : undefined;
}

function parseTalkTarget(v: TriggerView, actor: EntityId, args: Json): EntityId {
  const target = talkTarget(args);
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
  if (rule.minFavorability === undefined && rule.maxFavorability === undefined) return true;
  if (rule.characterId === undefined) return false;
  const value = assembly.plugins.includes(favorabilityPlugin) ? favorabilityOf(v, rule.characterId) : 0;
  return value >= (rule.minFavorability ?? -Infinity) && value <= (rule.maxFavorability ?? Infinity);
}

function specificity(line: DialogueEntry) {
  return (
    Number(!!line.rooms) + Number(!!line.periods) + Number(line.tired !== undefined) + Number(line.minDay !== undefined)
  );
}

function chooseLine(r: ReadView, assembly: Assembly, target: EntityId, action: string, together = false) {
  const matchesAction = assembly
    .entries(DIALOGUES)
    .filter(
      ([, line]) =>
        line.action === action &&
        line.characterId === target &&
        !!line.together === together &&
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
    contribute(MAPS, SEEN_EVENTS.id, SEEN_EVENTS),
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
    contribute(ACTIONS, TALK_ACTION, {
      duration: (r, actor, args) => {
        parseTalkTarget(r, actor, args);
        return 10;
      },
      end: (w, _actor, activity, assembly) => {
        const target = talkTarget(activity.args);
        if (typeof target !== "string") return;
        if (assembly.plugins.includes(favorabilityPlugin)) addFavorability(w, target, 1);
        w.setEntity(LAST_TALK, target, chooseLine(w, assembly, target, TALK_ACTION)?.[0] ?? "");
      },
    }),
    contribute(INSTRUCTIONS, TALK_ACTION, (r) =>
      npcsInRoom(r, locationOf(r, r.playerId)).map((target) => ({
        id: talkChoiceId(target),
        label: `与${nameOf(r, target)}交谈`,
        action: TALK_ACTION,
        args: { target },
      })),
    ),
    contribute(NARRATE, TALK_ACTION, (r, ctx, assembly) => {
      const settled = ctx.report.settled.find((s) => s.who === r.playerId);
      if (!settled) return null;
      const { action, args } = settled.activity;
      const room = locationOf(r, r.playerId);
      const facts = { now: ctx.afterNow, actor: r.playerId, action, room };
      if (action === TALK_ACTION) {
        const target = talkTarget(args);
        if (typeof target !== "string") return null;
        const speaker = nameOf(r, target);
        const line = assembly.get(DIALOGUES, r.getEntity(LAST_TALK, target));
        return {
          kind: "story",
          facts: { ...facts, target },
          notice: [{ kind: "text", text: `你与${speaker}交谈了一会儿。` }],
          story: line?.pieces ?? [{ kind: "speech", speaker, text: FALLBACK_LINE }],
        };
      }
      const companion = companionOf(r, settled.activity);
      if (companion && !companion.present) return null;
      const targets = companion
        ? [companion.id]
        : npcsInRoom(r, room).filter((id) => stayedWithPlayer(r, id, settled.activity.start));
      const reactions: StoryPacket[] = [];
      for (const target of targets) {
        const line = chooseLine(r, assembly, target, action, !!companion)?.[1];
        if (line) reactions.push({ kind: "story", facts: { ...facts, target }, story: line.pieces });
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
