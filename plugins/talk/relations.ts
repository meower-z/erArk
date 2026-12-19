import type { Assembly } from "@erark/base";
import type { Activity, EntityId, Json, ReadView, TriggerView, WriteHandle } from "@erark/kernel";
import { locationOf, nameOf, npcsInRoom, resolveWorld, sameRoom, stayedWithPlayer } from "@erark/plugin-world";
import type { NarrativePiece, StoryPacket } from "@erark/protocol";
import { fallbackStoryFor } from "./fallbacks.ts";
import {
  ANGER,
  adjustFavorability,
  applyAnger,
  applyMildStress,
  COMFORTED_DAY,
  COOL_OFF_ACTION,
  clamp,
  clearLeave,
  currentDay,
  isAdultRomanceEligible,
  LAST_GIFT_DAY,
  LAST_OUTCOME,
  LEAVE_TARGET,
  LOVER,
  MOOD,
  parseOutcome,
  profilesOf,
  RELATIONSHIP_NOTICE_ACTION,
  type RelationshipSnapshot,
  type RoomContext,
  relationOf,
  roomPrivacyOf,
  STRESS,
} from "./relation-state.ts";
import {
  APOLOGIZE_ACTION,
  CONFESSION_ACTION,
  EMBRACE_ACTION,
  GIVE_GIFT_ACTION,
  HAND_IN_HAND_ACTION,
  type InteractionOutcome,
  KISS_ACTION,
  LISTEN_COMPLAINT_ACTION,
  MASSAGE_ACTION,
  RELATION_ACTIONS,
  type RelationActionId,
  relationChoiceId,
  STROKE_ACTION,
} from "./shared.ts";

interface EvalContext {
  readonly view: TriggerView;
  readonly assembly: Assembly;
  readonly target: EntityId;
  readonly rel: RelationshipSnapshot;
  readonly room: RoomContext;
  readonly day: number;
}

interface ActionSpec {
  readonly duration: number;
  readonly adultOnly: boolean;
  readonly visible: (ctx: EvalContext) => boolean;
  readonly evaluate: (ctx: EvalContext) => InteractionOutcome;
  readonly apply: (w: WriteHandle, ctx: EvalContext, outcome: InteractionOutcome) => string;
}

const ACTION_SPECS: Record<RelationActionId, ActionSpec> = {
  [GIVE_GIFT_ACTION]: {
    duration: 5,
    adultOnly: false,
    visible: ({ rel, view, target, day }) =>
      rel.mood !== "angry" && rel.favorability >= 3 && view.getEntity(LAST_GIFT_DAY, target) < day,
    evaluate: () => "accept",
    apply: (w, { assembly, target, rel, day }) => {
      adjustFavorability(w, assembly, target, 2);
      w.setEntity(LAST_GIFT_DAY, target, day);
      w.setEntity(STRESS, target, 0);
      w.setEntity(COMFORTED_DAY, target, day);
      w.setEntity(MOOD, target, rel.mood === "upset" ? "calm" : "good");
      return "";
    },
  },
  [LISTEN_COMPLAINT_ACTION]: {
    duration: 25,
    adultOnly: false,
    visible: ({ rel }) => rel.mood === "upset" && rel.anger === 0,
    evaluate: () => "accept",
    apply: (w, { assembly, target, day }) => {
      adjustFavorability(w, assembly, target, 1);
      w.setEntity(STRESS, target, 0);
      w.setEntity(COMFORTED_DAY, target, day);
      w.setEntity(MOOD, target, "good");
      return "calmed";
    },
  },
  [APOLOGIZE_ACTION]: {
    duration: 20,
    adultOnly: false,
    visible: ({ rel }) => rel.mood === "angry",
    evaluate: ({ rel }) => (Math.max(0, rel.anger - 40) <= 20 ? "accept" : "refuse"),
    apply: (w, { target, rel }, outcome) => {
      const nextAnger = clamp(rel.anger - 40, 0, 100);
      if (outcome === "accept") {
        w.setEntity(ANGER, target, 0);
        w.setEntity(STRESS, target, 0);
        w.setEntity(MOOD, target, "calm");
        clearLeave(w, target);
        if (w.actionOf(target)?.action === COOL_OFF_ACTION) w.interrupt(target);
        return "forgiven";
      }
      w.setEntity(ANGER, target, nextAnger);
      w.setEntity(MOOD, target, "angry");
      return "";
    },
  },
  [STROKE_ACTION]: {
    duration: 10,
    adultOnly: true,
    visible: ({ rel }) => rel.romanceEligible && rel.mood !== "angry" && rel.stage !== "colleague",
    evaluate: ({ rel, room }) => {
      if (rel.mood === "upset" && (room.effective === "public" || rel.stage === "close")) return "leave";
      if (rel.stage === "lover" && rel.mood !== "upset") return "accept";
      if (rel.stage === "affection" && room.effective !== "public" && rel.mood !== "upset") return "accept";
      if (rel.stage === "close" && room.effective === "private" && rel.mood === "good") return "accept";
      return "refuse";
    },
    apply: (w, { assembly, target, rel, room }, outcome) => {
      if (outcome === "accept") {
        adjustFavorability(w, assembly, target, 1);
        if (rel.mood === "calm") w.setEntity(MOOD, target, "good");
      } else if (outcome === "leave") {
        applyAnger(w, target, 45, -1, assembly);
      } else {
        applyMildStress(w, target, 25, room.effective === "public");
      }
      return "";
    },
  },
  [MASSAGE_ACTION]: {
    duration: 30,
    adultOnly: true,
    visible: ({ rel, room }) =>
      rel.romanceEligible && rel.mood !== "angry" && rel.stage !== "colleague" && room.configured !== "public",
    evaluate: ({ rel, room }) => {
      if (!room.alone) return "refuse";
      if (room.configured === "private") return "accept";
      if (rel.stage === "affection" || rel.stage === "lover" || rel.mood === "good" || rel.mood === "upset") {
        return "accept";
      }
      return "refuse";
    },
    apply: (w, { assembly, target, rel, day }, outcome) => {
      if (outcome === "accept") {
        adjustFavorability(w, assembly, target, rel.mood === "upset" ? 2 : 1);
        w.setEntity(STRESS, target, 0);
        w.setEntity(COMFORTED_DAY, target, day);
        w.setEntity(MOOD, target, "good");
        return rel.mood === "upset" ? "calmed" : "";
      }
      return "";
    },
  },
  [HAND_IN_HAND_ACTION]: {
    duration: 10,
    adultOnly: true,
    visible: ({ rel }) => rel.romanceEligible && rel.mood !== "angry" && rel.favorability >= 5,
    evaluate: ({ rel, room }) => {
      if (rel.mood === "upset" && room.effective === "public") return "leave";
      if (rel.stage === "lover" && rel.mood !== "upset") return "accept";
      if (rel.stage === "affection" && room.effective !== "public" && rel.mood !== "upset") return "accept";
      return "refuse";
    },
    apply: (w, { assembly, target, rel, room }, outcome) => {
      if (outcome === "accept") {
        adjustFavorability(w, assembly, target, 1);
        if (rel.mood === "calm") w.setEntity(MOOD, target, "good");
      } else if (outcome === "leave") {
        applyAnger(w, target, 50, -1, assembly);
      } else {
        applyMildStress(w, target, 20, room.effective === "public");
      }
      return "";
    },
  },
  [EMBRACE_ACTION]: {
    duration: 5,
    adultOnly: true,
    visible: ({ rel }) =>
      rel.romanceEligible && rel.mood !== "angry" && (rel.stage === "affection" || rel.stage === "lover"),
    evaluate: ({ rel, room }) => {
      if (room.effective === "public" && (rel.stage === "affection" || rel.mood === "upset")) return "leave";
      if (rel.stage === "lover" && (room.effective !== "public" || rel.mood === "good")) return "accept";
      if (rel.stage === "affection" && room.effective === "private" && rel.mood !== "upset") return "accept";
      return "refuse";
    },
    apply: (w, { assembly, target, rel, day }, outcome) => {
      if (outcome === "accept") {
        adjustFavorability(w, assembly, target, 1);
        if (rel.mood === "upset") {
          w.setEntity(STRESS, target, 0);
          w.setEntity(COMFORTED_DAY, target, day);
          w.setEntity(MOOD, target, "calm");
          return "calmed";
        }
        if (rel.mood === "calm") w.setEntity(MOOD, target, "good");
      } else if (outcome === "leave") {
        applyAnger(w, target, 50, -1, assembly);
      } else {
        applyMildStress(w, target, 20, true);
      }
      return "";
    },
  },
  [KISS_ACTION]: {
    duration: 5,
    adultOnly: true,
    visible: ({ rel, room }) =>
      rel.romanceEligible &&
      rel.mood !== "angry" &&
      (rel.stage === "affection" || rel.stage === "lover") &&
      room.configured !== "public",
    evaluate: ({ rel, room }) => {
      if (!room.alone || rel.mood === "upset" || (rel.stage === "affection" && room.effective !== "private")) {
        return "leave";
      }
      if (
        room.effective === "private" &&
        (rel.stage === "lover" || (rel.stage === "affection" && rel.favorability >= 8 && rel.mood === "good"))
      ) {
        return "accept";
      }
      return "refuse";
    },
    apply: (w, { assembly, target, rel }, outcome) => {
      if (outcome === "accept") {
        adjustFavorability(w, assembly, target, 2);
        if (rel.mood === "calm") w.setEntity(MOOD, target, "good");
      } else if (outcome === "leave") {
        applyAnger(w, target, 65, -2, assembly);
      } else {
        applyMildStress(w, target, 25, true);
      }
      return "";
    },
  },
  [CONFESSION_ACTION]: {
    duration: 10,
    adultOnly: true,
    visible: ({ rel }) => rel.romanceEligible && rel.mood !== "angry" && rel.stage === "affection",
    evaluate: ({ rel, room }) =>
      room.effective === "private" && rel.favorability >= 8 && rel.mood === "good" ? "accept" : "refuse",
    apply: (w, { assembly, target }, outcome) => {
      if (outcome === "accept") {
        w.setEntity(LOVER, target, true);
        w.setEntity(MOOD, target, "good");
        adjustFavorability(w, assembly, target, 3);
        return "lover";
      }
      return "";
    },
  },
};

export function targetFromArgs(args: Json): Json | undefined {
  return typeof args === "object" && args !== null && !Array.isArray(args)
    ? (args as { readonly [key: string]: Json }).target
    : undefined;
}

function evalContext(v: TriggerView, assembly: Assembly, target: EntityId): EvalContext {
  return {
    view: v,
    assembly,
    target,
    rel: relationOf(v, assembly, target),
    room: roomPrivacyOf(v, assembly, locationOf(v, v.playerId)),
    day: currentDay(v, assembly),
  };
}

export function validateRelationTarget(
  v: TriggerView,
  actor: EntityId,
  args: Json,
  assembly: Assembly,
  action: RelationActionId,
): EntityId {
  const target = targetFromArgs(args);
  if (typeof target !== "string") throw new TypeError(`${action} requires { target: EntityId }`);
  if (target === actor || target === v.playerId || !v.hasActor(target) || !sameRoom(v, actor, target)) {
    throw new RangeError(`"${actor}" cannot run "${action}" on "${target}"`);
  }
  const spec = ACTION_SPECS[action];
  if (spec.adultOnly && !isAdultRomanceEligible(assembly, target)) {
    throw new RangeError(`"${target}" is not eligible for adult interaction "${action}"`);
  }
  if (!spec.visible(evalContext(v, assembly, target))) {
    throw new RangeError(`"${action}" is not currently available for "${target}"`);
  }
  return target;
}

export function relationDuration(
  r: ReadView,
  actor: EntityId,
  args: Json,
  assembly: Assembly,
  action: RelationActionId,
): number {
  validateRelationTarget(r, actor, args, assembly, action);
  return ACTION_SPECS[action].duration;
}

export function startRelationAction(
  w: WriteHandle,
  activity: Activity,
  assembly: Assembly,
  action: RelationActionId,
): void {
  const target = targetFromArgs(activity.args);
  if (typeof target !== "string") return;
  const spec = ACTION_SPECS[action];
  const outcome = spec.evaluate(evalContext(w, assembly, target));
  w.setEntity(LAST_OUTCOME, target, `${action}:${outcome}:`);
  if (outcome !== "leave") return;
  const from = locationOf(w, target);
  const exits = resolveWorld(assembly).rooms.get(from)?.exits ?? [];
  const duration = activity.end - activity.start;
  const exit = exits.find(([, minutes]) => minutes <= duration) ?? exits[0];
  if (!exit) return;
  w.setEntity(LEAVE_TARGET, target, `${from}|${exit[0]}|${w.clock + duration + exit[1] + 55}`);
  w.interrupt(target);
}

export function endRelationAction(
  w: WriteHandle,
  activity: Activity,
  assembly: Assembly,
  action: RelationActionId,
  setLineId: (target: EntityId, outcome: InteractionOutcome | null) => void,
): void {
  const target = targetFromArgs(activity.args);
  if (typeof target !== "string") return;
  const spec = ACTION_SPECS[action];
  const stored = parseOutcome(w.getEntity(LAST_OUTCOME, target));
  const outcome: InteractionOutcome =
    stored && stored.action === action && stored.outcome !== "interrupted"
      ? stored.outcome
      : spec.evaluate(evalContext(w, assembly, target));
  if (outcome !== "leave" && !stayedWithPlayer(w, target, activity.start)) {
    w.setEntity(LAST_OUTCOME, target, `${action}:interrupted:`);
    setLineId(target, null);
    return;
  }
  const tag = spec.apply(w, evalContext(w, assembly, target), outcome);
  w.setEntity(LAST_OUTCOME, target, `${action}:${outcome}:${tag}`);
  setLineId(target, outcome);
}

export function relationInstructions(r: TriggerView, assembly: Assembly) {
  const room = locationOf(r, r.playerId);
  const targets = npcsInRoom(r, room);
  const choices: {
    readonly id: string;
    readonly label: string;
    readonly action: RelationActionId;
    readonly args: { readonly target: EntityId };
  }[] = [];
  for (const target of targets) {
    const ctx = evalContext(r, assembly, target);
    for (const { action, label } of RELATION_ACTIONS) {
      if (ACTION_SPECS[action].visible(ctx)) {
        choices.push({ id: relationChoiceId(action, target), label, action, args: { target } });
      }
    }
  }
  return choices;
}

export function isRelationAction(action: string): action is RelationActionId {
  return Object.hasOwn(ACTION_SPECS, action);
}

export function narrateRelationAction(
  r: ReadView,
  assembly: Assembly,
  action: RelationActionId,
  target: EntityId,
  now: number,
  room: string,
  customPieces: readonly NarrativePiece[] | undefined,
): StoryPacket[] {
  const parsed = parseOutcome(r.getEntity(LAST_OUTCOME, target));
  const speaker = nameOf(r, target);
  if (parsed && parsed.action === action && parsed.outcome === "interrupted") {
    return [
      {
        kind: "story",
        facts: { now, actor: r.playerId, action, room, target },
        notice: [{ kind: "text", text: `${speaker}中途离开了，互动只好暂告一段落。` }],
      },
    ];
  }
  const outcome: InteractionOutcome =
    parsed && parsed.action === action && parsed.outcome !== "interrupted" ? parsed.outcome : "accept";
  const tag = parsed && parsed.action === action ? parsed.tag : "";
  const giftItem = profilesOf(assembly).get(target)?.giftItem;
  const fallback = fallbackStoryFor(action, speaker, outcome, giftItem);
  const packets: StoryPacket[] = [
    {
      kind: "story",
      facts: { now, actor: r.playerId, action, room, target },
      notice: [{ kind: "text", text: fallback.notice }],
      story: customPieces ?? fallback.story,
    },
  ];
  if (tag === "lover") {
    packets.push({
      kind: "story",
      facts: { now, actor: r.playerId, action: RELATIONSHIP_NOTICE_ACTION, room, target },
      notice: [{ kind: "text", text: `你与${speaker}成为了恋人。` }],
    });
  } else if (tag === "forgiven") {
    packets.push({
      kind: "story",
      facts: { now, actor: r.playerId, action: RELATIONSHIP_NOTICE_ACTION, room, target },
      notice: [{ kind: "text", text: `${speaker}的气消了下来。` }],
    });
  } else if (tag === "calmed") {
    packets.push({
      kind: "story",
      facts: { now, actor: r.playerId, action: RELATIONSHIP_NOTICE_ACTION, room, target },
      notice: [{ kind: "text", text: `${speaker}的心情好转了。` }],
    });
  }
  return packets;
}
