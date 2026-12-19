import { type Assembly, definePoint, type Point } from "@erark/base";
import {
  type ActionCall,
  type EntityId,
  entityField,
  type Json,
  type ReadView,
  type TriggerView,
  type WriteHandle,
} from "@erark/kernel";
import { dayCyclePlugin, getDayClock } from "@erark/plugin-day-cycle";
import { addFavorability, favorabilityOf, favorabilityPlugin } from "@erark/plugin-favorability";
import { locationOf, npcs, npcsInRoom, resolveWorld } from "@erark/plugin-world";
import type { InteractionOutcome, MoodState, RelationshipStage, RoomPrivacy } from "./shared.ts";

export interface RelationProfile {
  readonly characterId: EntityId;
  readonly adult: boolean;
  readonly romanceEligible?: boolean;
  readonly giftItem?: string;
  readonly advId?: number;
}

export interface RelationRoomDef {
  readonly roomId: string;
  readonly privacy: RoomPrivacy;
}

export interface RoomContext {
  readonly configured: RoomPrivacy;
  readonly effective: RoomPrivacy;
  readonly alone: boolean;
}

export interface RelationshipSnapshot {
  readonly characterId: EntityId;
  readonly adult: boolean;
  readonly romanceEligible: boolean;
  readonly stage: RelationshipStage;
  readonly mood: MoodState;
  readonly anger: number;
  readonly stress: number;
  readonly favorability: number;
  readonly intimateReady: boolean;
}

export const RELATION_PROFILES: Point<RelationProfile> = definePoint<RelationProfile>("talk.relation_profiles");
export const RELATION_ROOMS: Point<RelationRoomDef> = definePoint<RelationRoomDef>("talk.relation_rooms");
export const COOL_OFF_ACTION = "talk.cool_off";
export const RELATIONSHIP_NOTICE_ACTION = "talk.relationship";

export const MOOD = entityField<MoodState>("talk.mood", "calm");
export const ANGER = entityField<number>("talk.anger", 0);
export const STRESS = entityField<number>("talk.stress", 0);
export const LOVER = entityField<boolean>("talk.lover", false);
export const LAST_GIFT_DAY = entityField<number>("talk.last_gift_day", 0);
export const COMFORTED_DAY = entityField<number>("talk.comforted_day", 0);
const UPSET_DAY = entityField<number>("talk.upset_day", 0);
type Outcome = { readonly action: string; readonly outcome: InteractionOutcome | "interrupted"; readonly tag?: string };
type Departure = { readonly from: string; readonly to: string; readonly until: number };
export const LAST_OUTCOME = entityField<Outcome | null>("talk.last_outcome", null);
export const LEAVE_TARGET = entityField<Departure | null>("talk.leave_target", null);

export const RELATION_FIELDS = [
  MOOD,
  ANGER,
  STRESS,
  LOVER,
  LAST_GIFT_DAY,
  COMFORTED_DAY,
  UPSET_DAY,
  LAST_OUTCOME,
  LEAVE_TARGET,
] as const;

const PROFILE_CACHE = new WeakMap<Assembly, ReadonlyMap<EntityId, RelationProfile>>();
const ROOM_CACHE = new WeakMap<Assembly, ReadonlyMap<string, RoomPrivacy>>();

export function profilesOf(assembly: Assembly): ReadonlyMap<EntityId, RelationProfile> {
  const cached = PROFILE_CACHE.get(assembly);
  if (cached !== undefined) return cached;
  const map = new Map<EntityId, RelationProfile>();
  for (const [, profile] of assembly.entries(RELATION_PROFILES)) {
    if (map.has(profile.characterId)) {
      throw new Error(`Duplicate relation profile for "${profile.characterId}"`);
    }
    map.set(profile.characterId, profile);
  }
  PROFILE_CACHE.set(assembly, map);
  return map;
}

const ADV_ID_CACHE = new WeakMap<Assembly, ReadonlyMap<number, EntityId>>();

export function characterIdByAdv(assembly: Assembly, advId: number): EntityId | undefined {
  let cached = ADV_ID_CACHE.get(assembly);
  if (cached === undefined) {
    const map = new Map<number, EntityId>();
    for (const profile of profilesOf(assembly).values()) {
      if (profile.advId !== undefined) map.set(profile.advId, profile.characterId);
    }
    ADV_ID_CACHE.set(assembly, map);
    cached = map;
  }
  return cached.get(advId);
}

function roomsOf(assembly: Assembly): ReadonlyMap<string, RoomPrivacy> {
  const cached = ROOM_CACHE.get(assembly);
  if (cached !== undefined) return cached;
  const map = new Map<string, RoomPrivacy>();
  for (const [, def] of assembly.entries(RELATION_ROOMS)) {
    if (map.has(def.roomId)) {
      throw new Error(`Duplicate relation room privacy for "${def.roomId}"`);
    }
    map.set(def.roomId, def.privacy);
  }
  ROOM_CACHE.set(assembly, map);
  return map;
}

export function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

export function currentDay(v: TriggerView, assembly: Assembly): number {
  return assembly.plugins.includes(dayCyclePlugin) ? getDayClock(v.clock).day : Math.floor(v.clock / 1440) + 1;
}

export function adjustFavorability(w: WriteHandle, assembly: Assembly, who: EntityId, delta: number): void {
  if (delta !== 0 && assembly.plugins.includes(favorabilityPlugin)) {
    addFavorability(w, who, delta);
  }
}

export function applyAnger(
  w: WriteHandle,
  target: EntityId,
  delta: number,
  favDelta: number,
  assembly: Assembly,
): void {
  const nextAnger = clamp(w.getEntity(ANGER, target) + delta, 0, 100);
  w.setEntity(ANGER, target, nextAnger);
  w.setEntity(MOOD, target, "angry");
  adjustFavorability(w, assembly, target, favDelta);
}

export function applyMildStress(w: WriteHandle, target: EntityId, delta: number, forceUpset: boolean): void {
  const nextStress = clamp(w.getEntity(STRESS, target) + delta, 0, 100);
  w.setEntity(STRESS, target, nextStress);
  const current = w.getEntity(MOOD, target);
  if (current !== "angry" && (forceUpset || nextStress >= 40)) {
    w.setEntity(MOOD, target, "upset");
  }
}

export function isPlayerAdult(v: TriggerView, assembly: Assembly): boolean {
  return profilesOf(assembly).get(v.playerId)?.adult === true;
}

export function isAdultRomanceEligible(assembly: Assembly, who: EntityId): boolean {
  const profile = profilesOf(assembly).get(who);
  return profile?.adult === true && profile.romanceEligible === true;
}

export function moodOf(v: TriggerView, who: EntityId): MoodState {
  return v.getEntity(MOOD, who);
}

export function relationshipStageOf(v: TriggerView, assembly: Assembly, who: EntityId): RelationshipStage {
  const eligible = isAdultRomanceEligible(assembly, who);
  if (eligible && v.getEntity(LOVER, who)) return "lover";
  const fav = assembly.plugins.includes(favorabilityPlugin) ? favorabilityOf(v, who) : 0;
  if (eligible && fav >= 6) return "affection";
  if (fav >= 3) return "close";
  return "colleague";
}

export function roomPrivacyOf(v: TriggerView, assembly: Assembly, roomId: string): RoomContext {
  const configured = roomsOf(assembly).get(roomId) ?? "public";
  const alone = npcsInRoom(v, roomId).length === 1;
  const effective: RoomPrivacy = alone ? configured : "public";
  return { configured, effective, alone };
}

export function relationOf(v: TriggerView, assembly: Assembly, who: EntityId): RelationshipSnapshot {
  const profile = profilesOf(assembly).get(who);
  const adult = profile?.adult === true;
  const romanceEligible = adult && profile.romanceEligible === true;
  const stage = relationshipStageOf(v, assembly, who);
  const mood = moodOf(v, who);
  const anger = v.getEntity(ANGER, who);
  const stress = v.getEntity(STRESS, who);
  const favorability = assembly.plugins.includes(favorabilityPlugin) ? favorabilityOf(v, who) : 0;
  const intimateReady =
    romanceEligible && (stage === "affection" || stage === "lover") && mood !== "angry" && mood !== "upset";
  return {
    characterId: who,
    adult,
    romanceEligible,
    stage,
    mood,
    anger,
    stress,
    favorability,
    intimateReady,
  };
}

export function isIntimateWilling(rel: RelationshipSnapshot, room: RoomContext): boolean {
  return rel.intimateReady && (rel.stage === "lover" || room.effective !== "public");
}

export function hasIntimateConsent(v: TriggerView, assembly: Assembly, who: EntityId, roomId: string): boolean {
  return isIntimateWilling(relationOf(v, assembly, who), roomPrivacyOf(v, assembly, roomId));
}

export function setTalkInterrupted(w: WriteHandle, target: EntityId, interrupted: boolean): void {
  w.setEntity(LAST_OUTCOME, target, interrupted ? { action: "talk.talk", outcome: "interrupted" } : null);
}

export function isTalkInterrupted(r: TriggerView, target: EntityId): boolean {
  const parsed = r.getEntity(LAST_OUTCOME, target);
  return parsed !== null && parsed.action === "talk.talk" && parsed.outcome === "interrupted";
}

export function clearLeave(w: WriteHandle, actor: EntityId): void {
  w.setEntity(LEAVE_TARGET, actor, null);
}

export function takingSpace(v: TriggerView, actor: EntityId): boolean {
  return (v.getEntity(LEAVE_TARGET, actor)?.until ?? 0) > v.clock;
}

export function decideLeave(r: ReadView, actor: EntityId, assembly: Assembly): ActionCall | null {
  const leave = r.getEntity(LEAVE_TARGET, actor);
  if (!leave || r.clock >= leave.until) return null;
  const room = locationOf(r, actor);
  if (room === leave.from) {
    const canMove = resolveWorld(assembly)
      .rooms.get(leave.from)
      ?.exits.some(([id]) => id === leave.to);
    return canMove ? { action: "world.move", args: { to: leave.to } } : null;
  }
  if (room === leave.to) {
    return { action: COOL_OFF_ACTION, args: { until: leave.until } };
  }
  return null;
}

export function coolOffDuration(r: ReadView, args: Json): number {
  const until =
    typeof args === "object" && args !== null && !Array.isArray(args)
      ? (args as { readonly [key: string]: Json }).until
      : undefined;
  return typeof until === "number" && Number.isSafeInteger(until) ? Math.max(1, until - r.clock) : 1;
}

export function onRelationTimeElapse(w: WriteHandle, from: number, to: number, assembly: Assembly): void {
  for (const npc of npcs(w)) {
    const leave = w.getEntity(LEAVE_TARGET, npc);
    if (leave && to >= leave.until) w.setEntity(LEAVE_TARGET, npc, null);
  }
  if (!assembly.plugins.includes(dayCyclePlugin)) return;
  const before = getDayClock(from);
  const after = getDayClock(to);
  if (after.day > before.day) {
    const days = after.day - before.day;
    for (const npc of npcs(w)) {
      w.setEntity(STRESS, npc, 0);
      w.setEntity(LEAVE_TARGET, npc, null);
      const cooled = Math.max(0, w.getEntity(ANGER, npc) - 25 * days);
      if (cooled <= 20) {
        w.setEntity(ANGER, npc, 0);
        w.setEntity(MOOD, npc, "calm");
      } else {
        w.setEntity(ANGER, npc, cooled);
        w.setEntity(MOOD, npc, "angry");
      }
    }
  }
  if (after.minuteOfDay >= 810 && after.minuteOfDay < 1380) {
    for (const npc of npcs(w)) {
      if (
        w.getEntity(UPSET_DAY, npc) < after.day &&
        w.getEntity(COMFORTED_DAY, npc) < after.day &&
        w.getEntity(ANGER, npc) === 0 &&
        w.getEntity(MOOD, npc) === "calm"
      ) {
        w.setEntity(UPSET_DAY, npc, after.day);
        w.setEntity(STRESS, npc, 40);
        w.setEntity(MOOD, npc, "upset");
      }
    }
  }
}
