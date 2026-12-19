import type { Assembly, OwnedContribution, Point } from "@erark/base";
import { type EventDef, freezeJson, type Json, type ReadView, type TurnReport } from "@erark/kernel";
import { type DeltaEntry, SAVE_SLOTS, type StoryPacket } from "@erark/protocol";
import type { EventContribution, Instruction, LoadContext, StatCollector, StatReading } from "./points.ts";

export function checkKey(pid: string, key: string, pointId: string): void {
  if (key !== pid && !key.startsWith(`${pid}.`)) {
    throw new Error(`Plugin "${pid}" contributed key "${key}" to "${pointId}" without "${pid}." prefix`);
  }
}

export function checkDesc(pid: string, key: string, id: string, pointId: string): void {
  checkKey(pid, key, pointId);
  if (!id.startsWith(`${pid}.`)) {
    throw new Error(`Plugin "${pid}" contributed "${id}" to "${pointId}" without "${pid}." prefix`);
  }
}

export function collect<T>(
  assembly: Assembly,
  point: Point<T>,
  validate: (pid: string, key: string, pointId: string, value: NoInfer<T>) => void,
): readonly OwnedContribution<T>[] {
  const entries = assembly.contributions(point);
  for (const { owner, key, value } of entries) validate(owner, key, point.id, value);
  return entries;
}

export function collectStats(
  r: ReadView,
  collectors: readonly OwnedContribution<StatCollector>[],
  assembly: Assembly,
): Map<string, StatReading> {
  const out = new Map<string, StatReading>();
  for (const { owner, value } of collectors) {
    for (const reading of value(r.forPlugin(owner), assembly)) {
      if (!Number.isFinite(reading.value)) throw new TypeError(`Non-finite stat ${reading.target}:${reading.stat}`);
      const key = `${reading.target}\0${reading.stat}`;
      if (out.has(key)) throw new Error(`Duplicate stat reading for ${reading.target}:${reading.stat}`);
      out.set(key, reading);
    }
  }
  return out;
}

export function diffStats(
  before: ReadonlyMap<string, StatReading>,
  after: ReadonlyMap<string, StatReading>,
): DeltaEntry[] {
  const deltas: DeltaEntry[] = [];
  for (const [key, cur] of after) {
    const prev = before.get(key);
    if (prev !== undefined && prev.value !== cur.value) {
      deltas.push({
        target: cur.target,
        targetName: cur.targetName,
        stat: cur.stat,
        label: cur.label,
        before: prev.value,
        after: cur.value,
        delta: cur.value - prev.value,
      });
    }
  }
  return deltas;
}

export function normalizeStories(raw: StoryPacket | readonly StoryPacket[] | null | undefined): StoryPacket[] {
  if (raw === null || raw === undefined) return [];
  return (Array.isArray(raw) ? raw : [raw]).map((item) => {
    const frozen = freezeJson(item as unknown as Json) as unknown as StoryPacket;
    if (frozen.kind !== "story" || ((frozen.notice?.length ?? 0) === 0 && (frozen.story?.length ?? 0) === 0)) {
      throw new Error("NARRATE must return a StoryPacket with non-empty notice or story");
    }
    return frozen;
  });
}

export function bindEvent(owner: string, key: string, value: EventContribution, assembly: Assembly): EventDef {
  const { priority, watch } = value;
  return value.scope === "global"
    ? {
        id: key,
        owner,
        priority,
        watch,
        scope: "global",
        trigger: (v) => value.trigger(v, assembly),
        handle: (w) => value.handle(w, assembly),
      }
    : {
        id: key,
        owner,
        priority,
        watch,
        scope: "per-actor",
        trigger: (v, actor) => value.trigger(v, actor, assembly),
        handle: (w, actor) => value.handle(w, actor, assembly),
      };
}

export type TurnPayload = {
  readonly instruction: Instruction;
  readonly report: TurnReport;
  readonly beforeNow: number;
  readonly prepared: readonly Json[];
};

function isRecord(value: Json): value is { readonly [key: string]: Json } {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function parseLoadContext(params: Json): LoadContext {
  if (!isRecord(params)) throw new TypeError("Invalid load hook payload");
  const { slot, savedAt, now, summary } = params;
  const validSlot = SAVE_SLOTS.find((id) => id === slot);
  if (!validSlot || typeof savedAt !== "string" || typeof now !== "number" || typeof summary !== "string") {
    throw new TypeError("Invalid load hook payload");
  }
  return Object.freeze({ slot: validSlot, savedAt, now, summary });
}

export function encodeTurnPayload(
  inst: Instruction,
  report: TurnReport,
  beforeNow: number,
  prepared: readonly Json[],
): Json {
  const instruction: Instruction =
    inst.kind === "command"
      ? {
          id: inst.id,
          label: inst.label,
          kind: "command",
          command: inst.command,
          ...(inst.params === undefined ? {} : { params: inst.params }),
        }
      : {
          id: inst.id,
          label: inst.label,
          ...(inst.kind === undefined ? {} : { kind: inst.kind }),
          action: inst.action,
          ...(inst.args === undefined ? {} : { args: inst.args }),
        };
  return { instruction, report, beforeNow, prepared } as unknown as Json;
}
