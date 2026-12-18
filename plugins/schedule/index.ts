import { type Assembly, contribute, definePlugin, definePoint, type PluginDef, type Point } from "@erark/base";
import type { EntityId } from "@erark/kernel";
import { dayCyclePlugin, getDayClock } from "@erark/plugin-day-cycle";
import { locationOf, nameOf, npcsInRoom, resolveWorld, worldPlugin } from "@erark/plugin-world";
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
  readonly days: readonly (readonly ScheduleSlot[])[];
}

export const SCHEDULES: Point<CharacterSchedule> = definePoint<CharacterSchedule>("schedule.entries");
const SCHEDULE_CACHE = new WeakMap<Assembly, ReadonlyMap<EntityId, CharacterSchedule["days"]>>();
const ROUTINE = "schedule.routine";

function schedules(assembly: Assembly) {
  const cached = SCHEDULE_CACHE.get(assembly);
  if (cached !== undefined) return cached;
  const world = resolveWorld(assembly);
  const entries = new Map<EntityId, CharacterSchedule["days"]>();
  for (const [, { characterId, days }] of assembly.entries(SCHEDULES)) {
    if (!world.characters.has(characterId)) throw new Error(`Unknown schedule character "${characterId}"`);
    if (entries.has(characterId)) throw new Error(`Duplicate schedule for "${characterId}"`);
    if (days.length === 0 || days.some((slots) => !slots.length))
      throw new Error(`Empty schedule for "${characterId}"`);
    for (const slots of days) {
      let previousEnd = 0;
      for (const { from, to, room, label } of slots) {
        if (!Number.isInteger(from) || !Number.isInteger(to) || from < previousEnd || from >= to || to > 1440) {
          throw new RangeError(`Invalid schedule interval [${from}, ${to}) for "${characterId}"`);
        }
        if (!world.rooms.has(room)) throw new Error(`Unknown schedule room "${room}" for "${characterId}"`);
        if (!label || label.trim() !== label) throw new Error(`Invalid schedule label for "${characterId}"`);
        previousEnd = to;
      }
    }
    entries.set(characterId, days);
  }
  SCHEDULE_CACHE.set(assembly, entries);
  return entries;
}

function activeSlot(
  days: CharacterSchedule["days"] | undefined,
  { day, minuteOfDay: minute }: ReturnType<typeof getDayClock>,
) {
  const slots = days?.[(day - 1) % days.length];
  return slots?.find(({ from, to }) => from <= minute && minute < to);
}

export const schedulePlugin: PluginDef = definePlugin({
  id: "schedule",
  requires: [worldPlugin, dayCyclePlugin],
  contributions: [
    contribute(DECIDE_NPC, "schedule.decide", (r, actor, assembly) => {
      const slot = activeSlot(schedules(assembly).get(actor), getDayClock(r.clock));
      if (!slot) return null;
      const from = locationOf(r, actor);
      return from === slot.room ? { action: ROUTINE } : resolveWorld(assembly).moveToward(from, slot.room);
    }),
    contribute(ACTIONS, ROUTINE, {
      duration(r, actor, _args, assembly) {
        const clock = getDayClock(r.clock);
        const slot = activeSlot(schedules(assembly).get(actor), clock);
        if (!slot || slot.room !== locationOf(r, actor)) throw new RangeError(`No routine here for "${actor}"`);
        return slot.to - clock.minuteOfDay;
      },
      end: () => {},
    }),
    contributeView(NPC_ACTIVITY_VIEW, (r, assembly) => {
      const room = locationOf(r, r.playerId);
      const clock = getDayClock(r.clock);
      const entries = schedules(assembly);
      const activities = Object.create(null) as Record<string, string>;
      for (const actor of npcsInRoom(r, room)) {
        const slot = activeSlot(entries.get(actor), clock);
        if (slot) activities[actor] = slot.room === room ? slot.label : "移动中";
      }
      return activities;
    }),
    contribute(NARRATE, "schedule.move", (r, ctx, assembly) => {
      if (ctx.afterNow - ctx.beforeNow > 60) return null;
      const world = resolveWorld(assembly);
      const roomId = locationOf(r, r.playerId);
      const stories: StoryPacket[] = [];
      for (const { who, activity } of ctx.report.settled) {
        if (who === r.playerId) continue;
        const movement = world.movementAt(roomId, activity);
        if (!movement) continue;
        const verb = movement.direction === "arrival" ? "来到了" : "离开了";
        stories.push({
          kind: "story",
          facts: { now: activity.end, actor: who, action: activity.action, room: roomId },
          notice: [{ kind: "text", text: `${nameOf(r, who)}${verb}${movement.roomName}。` }],
        });
      }
      return stories;
    }),
  ],
});

export default schedulePlugin;
