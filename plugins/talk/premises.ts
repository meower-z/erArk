import { type Assembly, definePoint, type Point } from "@erark/base";
import type { EntityId, TriggerView } from "@erark/kernel";
import { dayCyclePlugin, getDayClock } from "@erark/plugin-day-cycle";
import { favorabilityOf, favorabilityPlugin } from "@erark/plugin-favorability";
import { staminaPlugin, staminaView } from "@erark/plugin-stamina";
import { npcsInRoom } from "@erark/plugin-world";
import { characterIdByAdv, isAdultRomanceEligible, moodOf, relationshipStageOf } from "./relation-state.ts";

export interface KojoRoomTagsDef {
  readonly roomId: string;
  readonly tags: readonly string[];
}

export const KOJO_ROOM_TAGS: Point<KojoRoomTagsDef> = definePoint<KojoRoomTagsDef>("talk.kojo_room_tags");

const ROOM_TAG_CACHE = new WeakMap<Assembly, ReadonlyMap<string, ReadonlySet<string>>>();

function roomTagsOf(assembly: Assembly): ReadonlyMap<string, ReadonlySet<string>> {
  const cached = ROOM_TAG_CACHE.get(assembly);
  if (cached !== undefined) return cached;
  const map = new Map<string, Set<string>>();
  for (const [, def] of assembly.entries(KOJO_ROOM_TAGS)) {
    let set = map.get(def.roomId);
    if (set === undefined) {
      set = new Set<string>();
      map.set(def.roomId, set);
    }
    for (const tag of def.tags) set.add(tag);
  }
  ROOM_TAG_CACHE.set(assembly, map);
  return map;
}

export interface PremiseContext {
  readonly view: TriggerView;
  readonly assembly: Assembly;
  readonly room: string;
  readonly target?: EntityId;
  readonly perspective: "player" | "npc";
  readonly clock?: number;
}

function compareOp(actual: number, op: string, threshold: number): boolean {
  switch (op) {
    case "G":
      return actual > threshold;
    case "L":
      return actual < threshold;
    case "E":
      return actual === threshold;
    case "GE":
      return actual >= threshold;
    case "LE":
      return actual <= threshold;
    case "NE":
      return actual !== threshold;
    default:
      return false;
  }
}

function loveLevelOf(ctx: PremiseContext, who: EntityId): number {
  if (!isAdultRomanceEligible(ctx.assembly, who)) return 0;
  const stage = relationshipStageOf(ctx.view, ctx.assembly, who);
  switch (stage) {
    case "colleague":
      return 0;
    case "close":
      return 1;
    case "affection":
      return 2;
    case "lover":
      return 3;
    default:
      return 0;
  }
}

function favorabilityGradeLevel(value: number): number {
  if (value >= 100000) return 8;
  if (value >= 50000) return 7;
  if (value >= 10000) return 6;
  if (value >= 5000) return 5;
  if (value >= 2500) return 4;
  if (value >= 1000) return 3;
  if (value >= 500) return 2;
  if (value >= 100) return 1;
  return 0;
}

function evaluateTimePremise(token: string, ctx: PremiseContext): boolean | undefined {
  if (!ctx.assembly.plugins.includes(dayCyclePlugin)) {
    if (
      token.startsWith("time_") ||
      token === "eat_time" ||
      token === "breakfast_time" ||
      token === "lunch_time" ||
      token === "dinner_time" ||
      token === "sleep_time" ||
      token === "work_time"
    ) {
      return false;
    }
    return undefined;
  }
  const { day, minuteOfDay } = getDayClock(ctx.clock ?? ctx.view.clock);
  const hour = Math.floor(minuteOfDay / 60);
  switch (token) {
    case "time_day":
      return hour >= 6 && hour <= 17;
    case "time_night":
      return hour <= 5 || hour >= 18;
    case "time_midnight":
      return hour <= 1 || hour >= 22;
    case "time_morning":
      return hour >= 4 && hour <= 7;
    case "time_moon":
      return hour >= 10 && hour <= 13;
    case "time_aftermoon":
      return hour >= 15 && hour <= 17;
    case "time_0_to_9":
      return hour >= 0 && hour <= 9;
    case "time_18_to_23":
      return hour >= 18 && hour <= 23;
    case "eat_time":
      return hour === 7 || hour === 8 || hour === 12 || hour === 13 || hour === 18 || hour === 19;
    case "breakfast_time":
      return hour === 7 || hour === 8;
    case "lunch_time":
      return hour === 12 || hour === 13;
    case "dinner_time":
      return hour === 18 || hour === 19;
    case "sleep_time":
      return hour >= 22 || hour <= 5;
    case "work_time":
      return (hour >= 9 && hour < 12) || (hour >= 14 && hour < 18);
    case "time_over_a_year":
      return day > 365;
    default:
      return undefined;
  }
}

function evaluateStaminaPremise(token: string, ctx: PremiseContext): boolean | undefined {
  const isStaminaToken =
    token === "hp_or_mp_low" ||
    token === "hp_or_mp_ge_80" ||
    token === "tired_100" ||
    token === "have_office_work_need_to_do" ||
    token === "not_have_office_work_need_to_do" ||
    token === "t_mp_low";
  if (!isStaminaToken) return undefined;
  if (!ctx.assembly.plugins.includes(staminaPlugin)) return false;
  const status = staminaView(ctx.view);
  const ratio = status.maxEnergy > 0 ? status.energy / status.maxEnergy : 0;
  switch (token) {
    case "hp_or_mp_low":
      return ctx.perspective === "player" && ratio < 0.3;
    case "hp_or_mp_ge_80":
      return ctx.perspective === "player" && ratio < 0.8;
    case "tired_100":
      return ctx.perspective === "player" && status.level === "exhausted";
    case "have_office_work_need_to_do":
      return status.pendingWork > 0;
    case "not_have_office_work_need_to_do":
      return status.pendingWork === 0;
    case "t_mp_low":
      return ctx.perspective === "npc" && ctx.target !== undefined && ratio < 0.3;
    default:
      return false;
  }
}

function evaluateRelationPremise(token: string, ctx: PremiseContext): boolean | undefined {
  const isRelToken =
    token === "good_mood" ||
    token === "normal_mood" ||
    token === "bad_mood" ||
    token === "favorability_ge_3" ||
    token === "not_fall" ||
    token.startsWith("love_");
  if (!isRelToken) return undefined;
  if (ctx.target === undefined) return false;
  const target = ctx.target;
  const mood = moodOf(ctx.view, target);
  const love = loveLevelOf(ctx, target);
  switch (token) {
    case "good_mood":
      return mood === "good" || mood === "calm";
    case "normal_mood":
      return mood === "calm" || mood === "upset";
    case "bad_mood":
      return mood === "upset" || mood === "angry";
    case "favorability_ge_3": {
      if (!ctx.assembly.plugins.includes(favorabilityPlugin)) return false;
      return favorabilityGradeLevel(favorabilityOf(ctx.view, target)) >= 3;
    }
    case "not_fall":
      return love === 0;
    case "love_ge_1":
      return love >= 1;
    case "love_ge_2":
      return love >= 2;
    case "love_ge_3":
      return love >= 3;
    case "love_le_2":
      return love === 1 || love === 2;
    case "love_0_or_le_1":
      return love <= 1;
    case "love_0_or_le_2":
      return love <= 2;
    default:
      return false;
  }
}

const CVP_FAV_RE = /^CVP_(A2|A3\|(\d+))_F_(G|L|E|GE|LE|NE)_(\d+)$/;
const CVP_STAGE_RE = /^CVP_A2_G_(G|L|E|GE|LE|NE)_([0-3])$/;

function evaluateCvpPremise(token: string, ctx: PremiseContext): boolean {
  const favMatch = CVP_FAV_RE.exec(token);
  if (favMatch) {
    if (!ctx.assembly.plugins.includes(favorabilityPlugin)) return false;
    const subject = favMatch[1];
    const advRaw = favMatch[2];
    const op = favMatch[3];
    const valueRaw = favMatch[4];
    if (!subject || !op || !valueRaw) return false;
    const who =
      subject === "A2" ? ctx.target : advRaw !== undefined ? characterIdByAdv(ctx.assembly, Number(advRaw)) : undefined;
    if (who === undefined || !ctx.view.hasActor(who)) return false;
    return compareOp(favorabilityOf(ctx.view, who), op, Number(valueRaw));
  }
  const stageMatch = CVP_STAGE_RE.exec(token);
  if (stageMatch) {
    if (ctx.target === undefined) return false;
    const op = stageMatch[1];
    const valueRaw = stageMatch[2];
    if (!op || !valueRaw) return false;
    return compareOp(loveLevelOf(ctx, ctx.target), op, Number(valueRaw));
  }
  return false;
}

function evaluateSinglePremise(token: string, ctx: PremiseContext): boolean {
  switch (token) {
    case "sys_0":
      return ctx.perspective === "player";
    case "sys_1":
      return ctx.perspective === "npc";
    case "sys_2":
      return ctx.target !== undefined;
    case "sys_3":
      return ctx.target === undefined;
    case "sys_4":
      return ctx.perspective === "npc" && ctx.target !== undefined;
    case "place_10":
      return npcsInRoom(ctx.view, ctx.room).length === 1;
    case "place_11":
      return npcsInRoom(ctx.view, ctx.room).length >= 2;
    case "place_12":
      return npcsInRoom(ctx.view, ctx.room).length === 0;
    case "place_over_one":
      return npcsInRoom(ctx.view, ctx.room).length >= 1;
    default:
      break;
  }

  if (
    token.startsWith("in_") ||
    token === "place_covert" ||
    token === "place_furniture_ge_1" ||
    token === "place_furniture_2" ||
    token === "place_furniture_3"
  ) {
    return roomTagsOf(ctx.assembly).get(ctx.room)?.has(token) ?? false;
  }

  const timeResult = evaluateTimePremise(token, ctx);
  if (timeResult !== undefined) return timeResult;

  const staminaResult = evaluateStaminaPremise(token, ctx);
  if (staminaResult !== undefined) return staminaResult;

  const relationResult = evaluateRelationPremise(token, ctx);
  if (relationResult !== undefined) return relationResult;

  if (token.startsWith("CVP_")) return evaluateCvpPremise(token, ctx);

  return false;
}

const HIGH_RE = /^high_(\d+)$/;
const FIXED_WEIGHT_RE = /^CVP_[^_]+_Weight\|0_[^_]+_(\d+)$/;

export function evaluatePremises(premises: readonly string[], ctx: PremiseContext): number {
  if (premises.length === 0) return 1;
  let totalWeight = 0;
  let fixedWeight = 0;
  for (const token of premises) {
    const highMatch = HIGH_RE.exec(token);
    if (highMatch) {
      const value = Number(highMatch[1]);
      if (!Number.isSafeInteger(value) || value <= 0) return 0;
      totalWeight += value;
      continue;
    }
    const fixedMatch = FIXED_WEIGHT_RE.exec(token);
    if (fixedMatch) {
      const value = Number(fixedMatch[1]);
      if (!Number.isSafeInteger(value) || value <= 0) return 0;
      fixedWeight = Math.max(1, Math.min(999, value));
      continue;
    }
    if (!evaluateSinglePremise(token, ctx)) return 0;
    totalWeight += 1;
  }
  if (fixedWeight > 0) return fixedWeight;
  return Math.max(1, totalWeight);
}
