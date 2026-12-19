import type { Assembly } from "@erark/base";
import {
  type ActionCall,
  type Activity,
  type EntityId,
  entityField,
  globalField,
  type Json,
  type ReadView,
  type TriggerView,
  type WriteHandle,
} from "@erark/kernel";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import { WAIT_ACTION } from "@erark/plugin-day-cycle/shared";
import { staminaPlugin, staminaView } from "@erark/plugin-stamina";
import { locationOf, nameOf, npcs, npcsInRoom, sameRoom, stayedWithPlayer } from "@erark/plugin-world";
import type { NarrativePiece, StoryPacket } from "@erark/protocol";
import type { Instruction, NarrateContext } from "@erark/session";
import type { LineActivityWindow } from "./dialogue.ts";
import {
  endNotice,
  type IntimateEndReason,
  type IntimateRefuseReason,
  inviteNotice,
  waitStepNotice,
} from "./intimate-fallbacks.ts";
import {
  adjustFavorability,
  currentDay,
  isAdultRomanceEligible,
  isPlayerAdult,
  MOOD,
  relationOf,
  roomPrivacyOf,
} from "./relation-state.ts";
import { targetFromArgs } from "./relations.ts";
import {
  END_H_ACTION,
  END_H_LABEL,
  endHChoiceId,
  H_WAIT_ACTION,
  H_WAIT_LABEL,
  hWaitChoiceId,
  INVITE_H_ACTION,
  INVITE_H_LABEL,
  type IntimateView,
  inviteHChoiceId,
} from "./shared.ts";

export const H_STAY_ACTION = "talk.h_stay";

type IntimateEvent = { readonly clock: number; readonly source: string; readonly target: EntityId } & (
  | { readonly kind: "pending_invite"; readonly start: number }
  | { readonly kind: "pending_wait"; readonly start: number }
  | { readonly kind: "accept"; readonly lineId: string }
  | { readonly kind: "refuse"; readonly reason: IntimateRefuseReason; readonly lineId: string }
  | { readonly kind: "interrupted" }
  | { readonly kind: "continue"; readonly step: number; readonly lineId: string }
  | { readonly kind: "end"; readonly reason: IntimateEndReason; readonly lineId: string }
);

export const H_PARTNER = globalField<string>("talk.h_partner", "");
const H_ROOM = globalField<string>("talk.h_room", "");
const H_STEPS = globalField<number>("talk.h_steps", 0);
const H_LAST_TICK = globalField<number>("talk.h_last_tick", -1);
export const H_LAST_EVENT = globalField<IntimateEvent | null>("talk.h_last_event", null);
const H_FAV_DAY = entityField<number>("talk.h_fav_day", 0);
const H_FAV_COUNT = entityField<number>("talk.h_fav_count", 0);

export const INTIMATE_FIELDS = [H_PARTNER, H_ROOM, H_STEPS, H_LAST_TICK, H_LAST_EVENT, H_FAV_DAY, H_FAV_COUNT] as const;

const H_MINUTES = 5;
const MIN_H_FAVORABILITY = 10;
const MAX_H_STEPS = 6;
const MAX_DAILY_H_FAV = 2;

export type LinePicker = (
  w: WriteHandle,
  target: EntityId,
  action: string,
  outcome: "accept" | "refuse",
  clock?: number,
) => string;

export type DialogueResolver = (
  id: string,
  activity: LineActivityWindow,
  room: string,
  target: EntityId,
) => readonly NarrativePiece[] | undefined;

function isPlayerExhausted(v: TriggerView, assembly: Assembly): boolean {
  return assembly.plugins.includes(staminaPlugin) && staminaView(v).level === "exhausted";
}

function isPartnerStillConsensual(v: TriggerView, assembly: Assembly, partner: EntityId): boolean {
  if (!isPlayerAdult(v, assembly) || !isAdultRomanceEligible(assembly, partner)) return false;
  const rel = relationOf(v, assembly, partner);
  return (
    rel.stage === "lover" && (rel.mood === "good" || rel.mood === "calm") && rel.favorability >= MIN_H_FAVORABILITY
  );
}

function invalidReason(
  v: TriggerView,
  assembly: Assembly,
  partner: EntityId,
): Exclude<IntimateEndReason, "voluntary" | "daily"> | null {
  const roomId = v.getGlobal(H_ROOM);
  if (!partner || !v.hasActor(partner) || !sameRoom(v, v.playerId, partner) || locationOf(v, v.playerId) !== roomId) {
    return "left";
  }
  const room = roomPrivacyOf(v, assembly, roomId);
  if (!room.alone || room.effective !== "private") return "privacy";
  if (!isPartnerStillConsensual(v, assembly, partner)) return "mood";
  if (isPlayerExhausted(v, assembly)) return "tired";
  if (v.getGlobal(H_STEPS) >= MAX_H_STEPS) return "limit";
  return null;
}

export function intimateStateOf(v: TriggerView, assembly: Assembly): IntimateView {
  const partner = v.getGlobal(H_PARTNER);
  if (!partner || invalidReason(v, assembly, partner) !== null) {
    return { partner: null, roomId: null, steps: 0 };
  }
  return {
    partner,
    roomId: v.getGlobal(H_ROOM),
    steps: v.getGlobal(H_STEPS),
  };
}

export function isInIntimateSession(v: TriggerView, assembly: Assembly, target?: EntityId): boolean {
  const state = intimateStateOf(v, assembly);
  if (state.partner === null) return false;
  return target === undefined ? true : state.partner === target;
}

export function hasIntimateEventAt(v: TriggerView, clock: number, source?: string): boolean {
  const event = v.getGlobal(H_LAST_EVENT);
  if (!event || event.clock !== clock) return false;
  return source === undefined || event.source === source;
}

export function resetIntimateOnLoad(w: WriteHandle): void {
  const partner = w.getGlobal(H_PARTNER);
  w.setGlobal(H_PARTNER, "");
  w.setGlobal(H_ROOM, "");
  w.setGlobal(H_STEPS, 0);
  w.setGlobal(H_LAST_TICK, -1);
  w.setGlobal(H_LAST_EVENT, null);
  if (partner && w.hasActor(partner) && w.actionOf(partner)?.action === H_STAY_ACTION) {
    w.interrupt(partner);
  }
}

function isHModeAction(activity: Activity): boolean {
  if (activity.action === INVITE_H_ACTION || activity.action === H_WAIT_ACTION || activity.action === END_H_ACTION) {
    return true;
  }
  return activity.action === WAIT_ACTION && activity.args === null;
}

function allDueNpcsSettled(v: TriggerView): boolean {
  for (const id of npcs(v)) {
    const act = v.actionOf(id);
    if (act !== undefined && act.end <= v.clock) return false;
  }
  return true;
}

function grantHBonus(w: WriteHandle, assembly: Assembly, target: EntityId): void {
  const day = currentDay(w, assembly);
  const used = w.getEntity(H_FAV_DAY, target) === day ? w.getEntity(H_FAV_COUNT, target) : 0;
  if (used >= MAX_DAILY_H_FAV) return;
  adjustFavorability(w, assembly, target, 1);
  w.setEntity(H_FAV_DAY, target, day);
  w.setEntity(H_FAV_COUNT, target, used + 1);
}

function clearHSession(
  w: WriteHandle,
  target: EntityId,
  source: string,
  reason: IntimateEndReason,
  pickLine: LinePicker,
  startClock = w.clock,
): void {
  w.setGlobal(H_PARTNER, "");
  w.setGlobal(H_ROOM, "");
  w.setGlobal(H_STEPS, 0);
  w.setGlobal(H_LAST_TICK, w.clock);
  if (w.hasActor(target) && w.actionOf(target)?.action === H_STAY_ACTION) {
    w.interrupt(target);
  }
  const lineId =
    reason === "daily" || reason === "left" || reason === "limit" || !w.hasActor(target)
      ? ""
      : reason === "voluntary"
        ? pickLine(w, target, END_H_ACTION, "accept", startClock)
        : pickLine(w, target, `${END_H_ACTION}.${reason}`, "accept", startClock);
  w.setGlobal(H_LAST_EVENT, { clock: w.clock, source, target, kind: "end", reason, lineId });
}

function refuseReasonForInvite(v: TriggerView, assembly: Assembly, target: EntityId): IntimateRefuseReason | null {
  if (!isPlayerAdult(v, assembly) || !isAdultRomanceEligible(assembly, target)) return "trust";
  const room = roomPrivacyOf(v, assembly, locationOf(v, v.playerId));
  if (!room.alone || room.effective !== "private") return "not_alone";
  const rel = relationOf(v, assembly, target);
  if (rel.stage !== "lover" || rel.favorability < MIN_H_FAVORABILITY) return "trust";
  if (rel.mood !== "good" && rel.mood !== "calm") return "mood";
  if (isPlayerExhausted(v, assembly)) return "tired";
  return null;
}

function requireTarget(v: TriggerView, actor: EntityId, args: Json, action: string): EntityId {
  const target = targetFromArgs(args);
  if (typeof target !== "string") throw new TypeError(`${action} requires { target: EntityId }`);
  if (actor !== v.playerId || target === actor || !v.hasActor(target) || !sameRoom(v, actor, target)) {
    throw new RangeError(`"${actor}" cannot run "${action}" on "${target}"`);
  }
  return target;
}

export function inviteHDuration(r: ReadView, actor: EntityId, args: Json, assembly: Assembly): number {
  const target = requireTarget(r, actor, args, INVITE_H_ACTION);
  if (!isPlayerAdult(r, assembly)) {
    throw new RangeError("Player is not explicitly configured as adult for intimate interaction");
  }
  if (!isAdultRomanceEligible(assembly, target)) {
    throw new RangeError(`"${target}" is not eligible for adult intimate interaction`);
  }
  if (intimateStateOf(r, assembly).partner !== null) {
    throw new RangeError("An intimate session is already active");
  }
  const rel = relationOf(r, assembly, target);
  const room = roomPrivacyOf(r, assembly, locationOf(r, actor));
  if (rel.stage !== "lover" || rel.mood === "angry" || room.configured !== "private") {
    throw new RangeError(`"${INVITE_H_ACTION}" is not currently available for "${target}"`);
  }
  return H_MINUTES;
}

function settleInviteH(
  w: WriteHandle,
  target: EntityId,
  start: number,
  assembly: Assembly,
  pickLine: LinePicker,
): void {
  if (!stayedWithPlayer(w, target, start)) {
    w.setGlobal(H_LAST_EVENT, { clock: w.clock, source: INVITE_H_ACTION, target, kind: "interrupted" });
    return;
  }
  const refused = refuseReasonForInvite(w, assembly, target);
  if (refused !== null) {
    const lineId =
      pickLine(w, target, `${INVITE_H_ACTION}.${refused}`, "refuse", start) ||
      (refused === "trust" ? pickLine(w, target, INVITE_H_ACTION, "refuse", start) : "");
    w.setGlobal(H_LAST_EVENT, {
      clock: w.clock,
      source: INVITE_H_ACTION,
      target,
      kind: "refuse",
      reason: refused,
      lineId,
    });
    return;
  }
  w.setGlobal(H_PARTNER, target);
  w.setGlobal(H_ROOM, locationOf(w, w.playerId));
  w.setGlobal(H_STEPS, 0);
  w.setGlobal(H_LAST_TICK, w.clock);
  grantHBonus(w, assembly, target);
  if (w.getEntity(MOOD, target) === "calm") w.setEntity(MOOD, target, "good");
  if (w.actionOf(target) !== undefined) w.interrupt(target);
  const lineId = pickLine(w, target, INVITE_H_ACTION, "accept", start);
  w.setGlobal(H_LAST_EVENT, { clock: w.clock, source: INVITE_H_ACTION, target, kind: "accept", lineId });
}

export function endInviteH(w: WriteHandle, activity: Activity, assembly: Assembly, pickLine: LinePicker): void {
  const target = targetFromArgs(activity.args);
  if (typeof target !== "string") return;
  if (!allDueNpcsSettled(w)) {
    w.setGlobal(H_LAST_EVENT, {
      clock: w.clock,
      source: INVITE_H_ACTION,
      target,
      kind: "pending_invite",
      start: activity.start,
    });
    return;
  }
  settleInviteH(w, target, activity.start, assembly, pickLine);
}

export function endHWait(w: WriteHandle, activity: Activity, assembly: Assembly, pickLine: LinePicker): void {
  const partner = w.getGlobal(H_PARTNER);
  if (!partner) return;
  if (!allDueNpcsSettled(w)) {
    w.setGlobal(H_LAST_EVENT, {
      clock: w.clock,
      source: H_WAIT_ACTION,
      target: partner,
      kind: "pending_wait",
      start: activity.start,
    });
    return;
  }
  advanceHStep(w, assembly, H_WAIT_ACTION, pickLine, activity.start);
}

function advanceHStep(
  w: WriteHandle,
  assembly: Assembly,
  sourceAction: string,
  pickLine: LinePicker,
  startClock = w.clock,
): void {
  const partner = w.getGlobal(H_PARTNER);
  if (!partner) return;
  const invalid = invalidReason(w, assembly, partner);
  if (invalid !== null) {
    clearHSession(w, partner, sourceAction, invalid, pickLine, startClock);
    return;
  }
  const nextSteps = w.getGlobal(H_STEPS) + 1;
  if (nextSteps >= MAX_H_STEPS) {
    clearHSession(w, partner, sourceAction, "limit", pickLine, startClock);
    return;
  }
  w.setGlobal(H_STEPS, nextSteps);
  w.setGlobal(H_LAST_TICK, w.clock);
  grantHBonus(w, assembly, partner);
  if (w.getEntity(MOOD, partner) === "calm") w.setEntity(MOOD, partner, "good");
  const lineId = pickLine(w, partner, H_WAIT_ACTION, "accept", startClock);
  w.setGlobal(H_LAST_EVENT, {
    clock: w.clock,
    source: sourceAction,
    target: partner,
    kind: "continue",
    step: nextSteps,
    lineId,
  });
}

export function hWaitDuration(r: ReadView, actor: EntityId, args: Json, assembly: Assembly): number {
  const target = requireTarget(r, actor, args, H_WAIT_ACTION);
  if (!isInIntimateSession(r, assembly, target)) {
    throw new RangeError(`"${H_WAIT_ACTION}" requires an active intimate session with "${target}"`);
  }
  return H_MINUTES;
}

export function endHDuration(r: ReadView, actor: EntityId, args: Json, assembly: Assembly): number {
  const target = requireTarget(r, actor, args, END_H_ACTION);
  if (!isInIntimateSession(r, assembly, target)) {
    throw new RangeError(`"${END_H_ACTION}" requires an active intimate session with "${target}"`);
  }
  return H_MINUTES;
}

export function endHAction(w: WriteHandle, activity: Activity, pickLine: LinePicker): void {
  const target = targetFromArgs(activity.args);
  if (typeof target !== "string") return;
  clearHSession(w, target, END_H_ACTION, "voluntary", pickLine, activity.start);
}

export function decideHStay(r: ReadView, actor: EntityId, assembly: Assembly): ActionCall | null {
  if (r.getGlobal(H_PARTNER) !== actor) return null;
  if (invalidReason(r, assembly, actor) !== null) return null;
  return { action: H_STAY_ACTION };
}

export function shouldGuardIntimate(v: TriggerView, assembly: Assembly): boolean {
  const lastEvent = v.getGlobal(H_LAST_EVENT);
  if (
    (lastEvent?.kind === "pending_invite" || lastEvent?.kind === "pending_wait") &&
    v.actionOf(v.playerId) === undefined &&
    allDueNpcsSettled(v)
  ) {
    return true;
  }
  const partner = v.getGlobal(H_PARTNER);
  if (!partner) return false;
  const playerAction = v.actionOf(v.playerId);
  if (playerAction !== undefined) return !isHModeAction(playerAction);
  if (!allDueNpcsSettled(v)) return false;
  if (v.clock > v.getGlobal(H_LAST_TICK)) return true;
  return invalidReason(v, assembly, partner) !== null;
}

export function handleGuardIntimate(w: WriteHandle, assembly: Assembly, pickLine: LinePicker): void {
  const lastEvent = w.getGlobal(H_LAST_EVENT);
  if (lastEvent?.kind === "pending_invite") {
    if (w.actionOf(w.playerId) === undefined && allDueNpcsSettled(w)) {
      settleInviteH(w, lastEvent.target, lastEvent.start, assembly, pickLine);
    }
    return;
  }
  if (lastEvent?.kind === "pending_wait") {
    if (w.actionOf(w.playerId) === undefined && allDueNpcsSettled(w)) {
      advanceHStep(w, assembly, H_WAIT_ACTION, pickLine, lastEvent.start);
    }
    return;
  }
  const partner = w.getGlobal(H_PARTNER);
  if (!partner) return;
  const playerAction = w.actionOf(w.playerId);
  if (playerAction !== undefined) {
    if (!isHModeAction(playerAction)) clearHSession(w, partner, "talk.h_guard", "daily", pickLine);
    return;
  }
  if (!allDueNpcsSettled(w)) return;
  const lastTick = w.getGlobal(H_LAST_TICK);
  if (w.clock > lastTick) {
    const startClock = lastTick >= 0 ? lastTick : Math.max(0, w.clock - H_MINUTES);
    advanceHStep(w, assembly, WAIT_ACTION, pickLine, startClock);
    return;
  }
  const invalid = invalidReason(w, assembly, partner);
  if (invalid !== null) clearHSession(w, partner, "talk.h_guard", invalid, pickLine);
}

export function intimateInstructions(r: TriggerView, assembly: Assembly): readonly Instruction[] {
  const active = intimateStateOf(r, assembly);
  if (active.partner !== null) {
    const out: Instruction[] = [];
    if (!assembly.plugins.includes(dayCyclePlugin)) {
      out.push({
        id: hWaitChoiceId(active.partner),
        label: H_WAIT_LABEL,
        action: H_WAIT_ACTION,
        args: { target: active.partner },
      });
    }
    out.push({
      id: endHChoiceId(active.partner),
      label: END_H_LABEL,
      action: END_H_ACTION,
      args: { target: active.partner },
    });
    return out;
  }
  if (!isPlayerAdult(r, assembly)) return [];
  const roomId = locationOf(r, r.playerId);
  if (roomPrivacyOf(r, assembly, roomId).configured !== "private") return [];
  const choices: Instruction[] = [];
  for (const target of npcsInRoom(r, roomId)) {
    if (!isAdultRomanceEligible(assembly, target)) continue;
    const rel = relationOf(r, assembly, target);
    if (rel.stage !== "lover" || rel.mood === "angry") continue;
    choices.push({
      id: inviteHChoiceId(target),
      label: INVITE_H_LABEL,
      action: INVITE_H_ACTION,
      args: { target },
    });
  }
  return choices;
}

export function narrateIntimate(
  r: ReadView,
  ctx: NarrateContext,
  resolveDialogue: DialogueResolver,
): StoryPacket | readonly StoryPacket[] | null {
  const event = r.getGlobal(H_LAST_EVENT);
  if (!event) return null;
  const isDailyExit =
    event.kind === "end" && event.reason === "daily" && event.clock === ctx.beforeNow && ctx.afterNow > ctx.beforeNow;
  const isSettledNow = event.clock > ctx.beforeNow && event.clock === ctx.afterNow;
  if (!isDailyExit && !isSettledNow) return null;

  const speaker = r.hasActor(event.target) ? nameOf(r, event.target) : event.target;
  const room = locationOf(r, r.playerId);
  const settled = ctx.report.settled.find((s) => s.who === r.playerId);
  const activity = settled?.activity ?? { action: event.source, start: ctx.beforeNow, end: event.clock };
  const custom =
    "lineId" in event && event.lineId && r.hasActor(event.target)
      ? resolveDialogue(event.lineId, activity, room, event.target)
      : undefined;
  const facts =
    event.source === WAIT_ACTION
      ? { now: event.clock, actor: r.playerId, action: WAIT_ACTION }
      : { now: event.clock, actor: r.playerId, action: event.source, room, target: event.target };

  switch (event.kind) {
    case "accept":
    case "interrupted": {
      if (event.source !== INVITE_H_ACTION) return null;
      const notice = inviteNotice(speaker, event.kind);
      const story = event.kind === "accept" ? custom : undefined;
      return { kind: "story", facts, notice: [{ kind: "text", text: notice }], ...(story ? { story } : {}) };
    }
    case "refuse": {
      if (event.source !== INVITE_H_ACTION) return null;
      const notice = inviteNotice(speaker, "refuse", event.reason);
      if (!custom) return { kind: "story", facts, notice: [{ kind: "text", text: notice }] };
      return [
        { kind: "story", facts, story: custom },
        {
          kind: "story",
          facts: { ...facts, action: `${INVITE_H_ACTION}.${event.reason}` },
          notice: [{ kind: "text", text: notice }],
        },
      ];
    }
    case "continue": {
      const notice = waitStepNotice(speaker);
      const story = custom;
      return { kind: "story", facts, notice: [{ kind: "text", text: notice }], ...(story ? { story } : {}) };
    }
    case "end": {
      const notice = endNotice(speaker, event.reason);
      const plain = event.reason === "daily" || event.reason === "left" || event.reason === "limit";
      const story = plain ? undefined : custom;
      return { kind: "story", facts, notice: [{ kind: "text", text: notice }], ...(story ? { story } : {}) };
    }
    default:
      return null;
  }
}
