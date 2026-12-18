import { type Assembly, contribute, definePlugin, definePoint, type PluginDef, type Point } from "@erark/base";
import { entityField, globalField, type TriggerView } from "@erark/kernel";
import { dayCyclePlugin, getDayClock } from "@erark/plugin-day-cycle";
import { minutesUntilNextMorning } from "@erark/plugin-day-cycle/shared";
import { locationOf, nameOf, resolveWorld, worldPlugin } from "@erark/plugin-world";
import {
  ACTIONS,
  AUTOSAVE_BEFORE,
  contributeView,
  FIELDS,
  INSTRUCTIONS,
  NARRATE,
  ON_TIME_ELAPSE,
  STATS,
} from "@erark/session";
import { STAMINA_VIEW, type StaminaView } from "./shared.ts";

export { STAMINA_VIEW, type StaminaView } from "./shared.ts";

export type StaminaActivity = "work" | "rest" | "meal" | "sleep";

export interface StaminaRoomDef {
  readonly roomId: string;
  readonly activities: readonly StaminaActivity[];
}

export const STAMINA_ROOMS: Point<StaminaRoomDef> = definePoint<StaminaRoomDef>("stamina.rooms");

const ROOMS = new WeakMap<Assembly, ReadonlyMap<string, ReadonlySet<StaminaActivity>>>();
const MAX_ENERGY = 100;
const ENERGY = entityField<number>("stamina.energy", MAX_ENERGY);
const SLEEP_COUNT = globalField<number>("stamina.sleep_count", 0);

function staminaRooms(assembly: Assembly) {
  const cached = ROOMS.get(assembly);
  if (cached !== undefined) return cached;
  const world = resolveWorld(assembly);
  const rooms = new Map<string, ReadonlySet<StaminaActivity>>();
  for (const [, { roomId, activities }] of assembly.entries(STAMINA_ROOMS)) {
    if (!world.rooms.has(roomId)) throw new Error(`Unknown stamina room "${roomId}"`);
    if (rooms.has(roomId)) throw new Error(`Duplicate stamina room "${roomId}"`);
    const unique = new Set(activities);
    if (unique.size !== activities.length) throw new Error(`Duplicate activity in room "${roomId}"`);
    rooms.set(roomId, unique);
  }
  ROOMS.set(assembly, rooms);
  return rooms;
}

function energyOf(r: TriggerView): number {
  return r.getEntity(ENERGY, r.playerId);
}

export function staminaView(r: TriggerView): StaminaView {
  const energy = energyOf(r);
  const status = { energy, maxEnergy: MAX_ENERGY, sleepCount: r.getGlobal(SLEEP_COUNT) };
  if (energy >= 60) return { ...status, level: "fresh", fatigueLabel: "精力充沛" };
  if (energy >= 25) return { ...status, level: "tired", fatigueLabel: "略显疲惫" };
  return { ...status, level: "exhausted", fatigueLabel: "精疲力竭" };
}

function activity(kind: StaminaActivity, label: string, notice: string, recovery: number) {
  const id = `stamina.${kind}`;
  function available(r: TriggerView, assembly: Assembly) {
    if (!staminaRooms(assembly).get(locationOf(r, r.playerId))?.has(kind)) return false;
    if (kind === "sleep") {
      const { minuteOfDay } = getDayClock(r.clock);
      return minuteOfDay >= 19 * 60 || minuteOfDay < 5 * 60 || energyOf(r) <= 30;
    }
    return kind === "work" || energyOf(r) < MAX_ENERGY;
  }
  return [
    contribute(INSTRUCTIONS, id, (r, assembly) => (available(r, assembly) ? [{ id, label, action: id }] : [])),
    contribute(ACTIONS, id, {
      duration(r, actor, _args, assembly) {
        if (actor !== r.playerId || !available(r, assembly)) throw new RangeError(`Cannot perform "${id}"`);
        if (kind === "sleep") return minutesUntilNextMorning(r.clock);
        return kind === "work" ? 60 : 30;
      },
      end(w, actor) {
        if (recovery > 0) w.setEntity(ENERGY, actor, Math.min(MAX_ENERGY, energyOf(w) + recovery));
        if (kind === "sleep") w.setGlobal(SLEEP_COUNT, w.getGlobal(SLEEP_COUNT) + 1);
      },
    }),
    contribute(NARRATE, id, (r, ctx) => {
      if (!ctx.report.settled.some((s) => s.who === r.playerId && s.activity.action === id)) return null;
      return {
        kind: "story",
        facts: { now: ctx.afterNow, actor: r.playerId, action: id },
        notice: [{ kind: "text", text: notice }],
      };
    }),
  ];
}

export const staminaPlugin: PluginDef = definePlugin({
  id: "stamina",
  requires: [worldPlugin, dayCyclePlugin],
  contributions: [
    contribute(AUTOSAVE_BEFORE, "stamina.sleep", "stamina.sleep"),
    contribute(FIELDS, ENERGY.id, ENERGY),
    contribute(FIELDS, SLEEP_COUNT.id, SLEEP_COUNT),
    contributeView(STAMINA_VIEW, staminaView),
    contribute(STATS, ENERGY.id, (r) => [
      { target: r.playerId, targetName: nameOf(r, r.playerId), stat: ENERGY.id, label: "体力", value: energyOf(r) },
    ]),
    contribute(ON_TIME_ELAPSE, "stamina.drain", (w, from, to) => {
      const action = w.actionOf(w.playerId)?.action;
      if (action === "stamina.sleep" || action === "stamina.rest" || action === "stamina.meal") return;
      const drain = Math.floor(to / 5) - Math.floor(from / 5);
      if (drain > 0) w.setEntity(ENERGY, w.playerId, Math.max(0, energyOf(w) - drain));
    }),
    ...activity("work", "处理日常事务", "你在桌前处理了一阵日常事务。", 0),
    ...activity("rest", "小憩片刻", "你稍作歇息，精神缓和了些。", 20),
    ...activity("meal", "享用简餐", "你吃过一份简餐，体力恢复了不少。", 35),
    ...activity(
      "sleep",
      "回床睡觉（至次日 07:00）",
      "你躺回床上沉沉睡去。次日清晨醒来时，体力已经完全恢复。",
      MAX_ENERGY,
    ),
    contribute(NARRATE, "stamina.exhaustion", (r, { instruction, afterNow, deltas }) => {
      if (instruction.kind === "command" || instruction.action === "stamina.sleep") return null;
      if (!deltas.some((d) => d.target === r.playerId && d.stat === ENERGY.id && d.before > 0 && d.after === 0))
        return null;
      return {
        kind: "story",
        facts: { now: afterNow, actor: r.playerId, action: instruction.action },
        notice: [{ kind: "text", text: "你已经精疲力竭，最好尽早回宿舍休息。" }],
      };
    }),
  ],
});

export default staminaPlugin;
