import { type Assembly, definePoint, type Point } from "@erark/base";
import type { EntityId, ReadView } from "@erark/kernel";
import { currentBookTitle, foodNameFor } from "@erark/plugin-stamina";
import { locationOf, nameOf, npcsInRoom, resolveWorld } from "@erark/plugin-world";
import type { NarrativePiece } from "@erark/protocol";
import { interpolateKojo, parseKojoPieces } from "./format.ts";
import { evaluatePremises } from "./premises.ts";
import { hasIntimateConsent, isAdultRomanceEligible, isPlayerAdult } from "./relation-state.ts";
import { type InteractionOutcome, isAdultRelationAction, isIntimateAction } from "./shared.ts";

export interface KojoEntry {
  readonly id: string;
  readonly action: string;
  readonly outcome?: InteractionOutcome;
  readonly characterId?: EntityId;
  readonly requiresTarget?: boolean;
  readonly soloOnly?: boolean;
  readonly togetherOnly?: boolean;
  readonly adultOnly?: boolean;
  readonly premises: readonly string[];
  readonly template: string;
}

export interface KojoBank {
  readonly id: string;
  readonly entries: readonly KojoEntry[];
}

export const KOJO_BANKS: Point<KojoBank> = definePoint<KojoBank>("talk.kojo_banks");

const CHARACTER_WEIGHT_MULTIPLIER = 10;

export interface KojoCatalog {
  readonly byId: ReadonlyMap<string, KojoEntry>;
  readonly byAction: ReadonlyMap<string, readonly KojoEntry[]>;
}

const CATALOG_CACHE = new WeakMap<Assembly, KojoCatalog>();

export function resolveKojoCatalog(assembly: Assembly): KojoCatalog {
  const cached = CATALOG_CACHE.get(assembly);
  if (cached !== undefined) return cached;
  const byId = new Map<string, KojoEntry>();
  const byAction = new Map<string, KojoEntry[]>();
  for (const [, bank] of assembly.entries(KOJO_BANKS)) {
    for (const entry of bank.entries) {
      if (byId.has(entry.id)) {
        throw new Error(`Duplicate kojo entry id "${entry.id}" in bank "${bank.id}"`);
      }
      byId.set(entry.id, entry);
      let list = byAction.get(entry.action);
      if (list === undefined) {
        list = [];
        byAction.set(entry.action, list);
      }
      list.push(entry);
    }
  }
  const catalog: KojoCatalog = { byId, byAction };
  CATALOG_CACHE.set(assembly, catalog);
  return catalog;
}

const VALID_OUTCOMES = new Set<string>(["accept", "refuse", "leave"]);

function isStringArray(value: unknown): value is readonly string[] {
  return Array.isArray(value) && value.every((item) => typeof item === "string");
}

export function parseKojoJsonl(jsonl: string): readonly KojoEntry[] {
  const entries: KojoEntry[] = [];
  for (const rawLine of jsonl.split("\n")) {
    const line = rawLine.trim();
    if (line.length === 0) continue;
    const parsed: unknown = JSON.parse(line);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      throw new TypeError("Kojo JSONL line must be an object");
    }
    const obj = parsed as Record<string, unknown>;
    if (
      typeof obj.id !== "string" ||
      typeof obj.action !== "string" ||
      typeof obj.template !== "string" ||
      !isStringArray(obj.premises)
    ) {
      throw new TypeError(`Invalid kojo entry: ${line.slice(0, 120)}`);
    }
    const outcome =
      typeof obj.outcome === "string" && VALID_OUTCOMES.has(obj.outcome)
        ? (obj.outcome as InteractionOutcome)
        : undefined;
    entries.push({
      id: obj.id,
      action: obj.action,
      premises: obj.premises,
      template: obj.template,
      ...(outcome !== undefined ? { outcome } : {}),
      ...(typeof obj.characterId === "string" ? { characterId: obj.characterId } : {}),
      ...(obj.requiresTarget === true ? { requiresTarget: true } : {}),
      ...(obj.soloOnly === true ? { soloOnly: true } : {}),
      ...(obj.togetherOnly === true ? { togetherOnly: true } : {}),
      ...(obj.adultOnly === true ? { adultOnly: true } : {}),
    });
  }
  return entries;
}

export interface KojoQuery {
  readonly action: string;
  readonly outcome?: InteractionOutcome;
  readonly target?: EntityId;
  readonly together?: boolean;
  readonly recentIds?: readonly string[];
  readonly perspective?: "player" | "npc";
  readonly clock?: number;
  readonly intimateConsented?: boolean;
}

interface WeightedKojo {
  readonly entry: KojoEntry;
  readonly weight: number;
}

function avoidRecent(matched: readonly WeightedKojo[], recentIds: readonly string[]): readonly WeightedKojo[] {
  if (matched.length <= 1 || recentIds.length === 0) return matched;
  for (let start = 0; start < recentIds.length; start++) {
    const blocked = new Set(recentIds.slice(start));
    const fresh = matched.filter(({ entry }) => !blocked.has(entry.id));
    if (fresh.length > 0) return fresh;
  }
  return matched;
}

function weightedPickTier(r: ReadView, salt: string, tiers: readonly (readonly [number, readonly KojoEntry[]])[]) {
  const first = tiers[0];
  if (!first) return undefined;
  if (tiers.length === 1) {
    const entries = first[1];
    return entries.length === 1 ? entries[0] : r.rng("talk.line", salt).choice(entries);
  }
  const total = tiers.reduce((sum, [weight]) => sum + weight, 0);
  const rng = r.rng("talk.line", salt);
  let pick = rng.randBelow(total);
  for (const [weight, entries] of tiers) {
    if (pick < weight) {
      return entries.length === 1 ? entries[0] : rng.choice(entries);
    }
    pick -= weight;
  }
  const fallback = tiers[tiers.length - 1]?.[1];
  return fallback ? rng.choice(fallback) : undefined;
}

export function chooseKojo(r: ReadView, assembly: Assembly, query: KojoQuery): KojoEntry | undefined {
  const catalog = resolveKojoCatalog(assembly);
  const candidates = catalog.byAction.get(query.action);
  if (!candidates || candidates.length === 0) return undefined;

  const room = locationOf(r, r.playerId);
  const { target, outcome, together = false, perspective = "player" } = query;
  const adultAllowed =
    target !== undefined &&
    (isIntimateAction(query.action)
      ? isPlayerAdult(r, assembly) && isAdultRomanceEligible(assembly, target)
      : isAdultRelationAction(query.action)
        ? isAdultRomanceEligible(assembly, target)
        : query.intimateConsented !== false && hasIntimateConsent(r, assembly, target, room));

  const matched: WeightedKojo[] = [];
  for (const entry of candidates) {
    if (entry.outcome !== outcome) continue;
    if (entry.characterId !== undefined && entry.characterId !== target) continue;
    if (entry.requiresTarget && target === undefined) continue;
    if (entry.soloOnly && target !== undefined) continue;
    if (entry.togetherOnly && !together) continue;
    if (entry.adultOnly && !adultAllowed) continue;

    const baseWeight = evaluatePremises(entry.premises, {
      view: r,
      assembly,
      room,
      ...(target !== undefined ? { target } : {}),
      perspective,
      ...(query.clock !== undefined ? { clock: query.clock } : {}),
    });
    if (baseWeight <= 0) continue;

    const weight = entry.characterId !== undefined ? baseWeight * CHARACTER_WEIGHT_MULTIPLIER : baseWeight;
    matched.push({ entry, weight });
  }

  if (matched.length === 0) return undefined;
  const pool = avoidRecent(matched, query.recentIds ?? []);

  const byWeight = new Map<number, KojoEntry[]>();
  for (const { entry, weight } of pool) {
    let list = byWeight.get(weight);
    if (list === undefined) {
      list = [];
      byWeight.set(weight, list);
    }
    list.push(entry);
  }
  const tiers = [...byWeight.entries()].sort((a, b) => a[0] - b[0]);
  return weightedPickTier(r, target ?? query.action, tiers);
}

export interface KojoRenderContext {
  readonly room: string;
  readonly target?: EntityId;
  readonly action: string;
  readonly startClock: number;
  readonly duration?: number;
  readonly perspective?: "player" | "npc";
}

export function renderKojo(
  r: ReadView,
  assembly: Assembly,
  entry: KojoEntry,
  ctx: KojoRenderContext,
): readonly NarrativePiece[] {
  const playerName = nameOf(r, r.playerId);
  const targetDisplay = ctx.target !== undefined ? nameOf(r, ctx.target) : "";
  const perspective = ctx.perspective ?? "player";
  const actorName = perspective === "npc" && targetDisplay.length > 0 ? targetDisplay : playerName;
  const partnerName = perspective === "npc" ? playerName : targetDisplay;

  const sceneName = resolveWorld(assembly).rooms.get(ctx.room)?.name ?? ctx.room;
  const otherNpcId = npcsInRoom(r, ctx.room).find((id) => id !== ctx.target);
  const sceneOtherName = otherNpcId !== undefined ? nameOf(r, otherNpcId) : targetDisplay;
  const bookName = currentBookTitle(r, assembly);
  const foodName = foodNameFor(ctx.action, ctx.startClock, assembly);

  const text = interpolateKojo(entry.template, {
    name: actorName,
    targetName: partnerName,
    playerName,
    sceneName,
    sceneOtherName,
    ...(bookName !== undefined ? { bookName } : {}),
    ...(foodName !== undefined ? { foodName } : {}),
    ...(ctx.duration !== undefined ? { makeFoodTime: ctx.duration } : {}),
  });
  return parseKojoPieces(text);
}
