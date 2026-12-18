import { type Assembly, contribute, definePlugin, definePoint, type PluginDef, type Point } from "@erark/base";
import type { EntityId } from "@erark/kernel";
import { dayCyclePlugin, getDayClock } from "@erark/plugin-day-cycle";
import { locationOf, nameOf, npcsInRoom, resolveWorld, type WorldCatalog, worldPlugin } from "@erark/plugin-world";
import type { StoryPacket } from "@erark/protocol";
import { ACTIONS, contributeView, DECIDE_NPC, NARRATE } from "@erark/session";
import { NPC_ACTIVITY_VIEW } from "./shared.ts";

export { NPC_ACTIVITY_VIEW, type NpcActivityView } from "./shared.ts";

export interface ScheduleSlot {
  readonly from: number;
  readonly to: number;
  readonly room: string;
  readonly label: string;
}

export interface CharacterSchedule {
  readonly characterId: EntityId;
  readonly slots: readonly ScheduleSlot[];
}

export const SCHEDULES: Point<CharacterSchedule> = definePoint<CharacterSchedule>("schedule.entries");
const SCHEDULE_CACHE = new WeakMap<Assembly, ReadonlyMap<EntityId, readonly ScheduleSlot[]>>();
const ROUTINE = "schedule.routine";

function schedules(assembly: Assembly) {
  const cached = SCHEDULE_CACHE.get(assembly);
  if (cached !== undefined) return cached;
  const world = resolveWorld(assembly);
  const entries = new Map<EntityId, readonly ScheduleSlot[]>();
  for (const [, { characterId, slots }] of assembly.entries(SCHEDULES)) {
    if (!world.characters.has(characterId)) throw new Error(`Unknown schedule character "${characterId}"`);
    if (entries.has(characterId)) throw new Error(`Duplicate schedule for "${characterId}"`);
    if (slots.length === 0) throw new Error(`Empty schedule for "${characterId}"`);
    let previousEnd = 0;
    for (const { from, to, room, label } of slots) {
      if (!Number.isInteger(from) || !Number.isInteger(to) || from < previousEnd || from >= to || to > 1440) {
        throw new RangeError(`Invalid schedule interval [${from}, ${to}) for "${characterId}"`);
      }
      if (!world.rooms.has(room)) throw new Error(`Unknown schedule room "${room}" for "${characterId}"`);
      if (!label || label.trim() !== label) throw new Error(`Invalid schedule label for "${characterId}"`);
      previousEnd = to;
    }
    entries.set(characterId, slots);
  }
  SCHEDULE_CACHE.set(assembly, entries);
  return entries;
}

function activeSlot(slots: readonly ScheduleSlot[] | undefined, minute: number) {
  return slots?.find(({ from, to }) => from <= minute && minute < to);
}

function firstHop(world: WorldCatalog, from: string, target: string): string | undefined {
  const seen = new Set([from]);
  const queue = [{ room: from, first: "" }];
  for (const { room, first } of queue) {
    for (const next of world.rooms.get(room)?.exits ?? []) {
      if (seen.has(next)) continue;
      const hop = first || next;
      if (next === target) return hop;
      seen.add(next);
      queue.push({ room: next, first: hop });
    }
  }
  return undefined;
}

export const schedulePlugin: PluginDef = definePlugin({
  id: "schedule",
  requires: [worldPlugin, dayCyclePlugin],
  contributions: [
    contribute(DECIDE_NPC, "schedule.decide", (r, actor, assembly) => {
      const slot = activeSlot(schedules(assembly).get(actor), getDayClock(r.clock).minuteOfDay);
      if (!slot) return null;
      const from = locationOf(r, actor);
      if (from === slot.room) return { action: ROUTINE };
      const to = firstHop(resolveWorld(assembly), from, slot.room);
      return to === undefined ? null : { action: "world.move", args: { from, to } };
    }),
    contribute(ACTIONS, ROUTINE, {
      duration(r, actor, _args, assembly) {
        const { minuteOfDay } = getDayClock(r.clock);
        const slot = activeSlot(schedules(assembly).get(actor), minuteOfDay);
        if (!slot || slot.room !== locationOf(r, actor)) throw new RangeError(`No routine here for "${actor}"`);
        return Math.max(5, Math.min(30, slot.to - minuteOfDay));
      },
      end: () => {},
    }),
    contributeView(NPC_ACTIVITY_VIEW, (r, assembly) => {
      const room = locationOf(r, r.playerId);
      const { minuteOfDay } = getDayClock(r.clock);
      const entries = schedules(assembly);
      const activities = Object.create(null) as Record<string, string>;
      for (const actor of npcsInRoom(r, room)) {
        const slot = activeSlot(entries.get(actor), minuteOfDay);
        if (slot) activities[actor] = slot.room === room ? slot.label : "移动中";
      }
      return activities;
    }),
    contribute(NARRATE, "schedule.move", (r, ctx, assembly) => {
      if (ctx.afterNow - ctx.beforeNow > 60) return null;
      const room = resolveWorld(assembly).rooms.get(locationOf(r, r.playerId));
      if (!room) return null;
      const stories: StoryPacket[] = [];
      for (const { who, activity } of ctx.report.settled) {
        if (who === r.playerId || activity.action !== "world.move") continue;
        const { args } = activity;
        if (typeof args !== "object" || args === null || !("from" in args) || !("to" in args)) continue;
        if (args.from !== room.id && args.to !== room.id) continue;
        const verb = args.to === room.id ? "来到了" : "离开了";
        stories.push({
          kind: "story",
          facts: { now: activity.end, actor: who, action: activity.action, room: room.id },
          notice: [{ kind: "text", text: `${nameOf(r, who)}${verb}${room.name}。` }],
        });
      }
      return stories;
    }),
  ],
});

export default schedulePlugin;
