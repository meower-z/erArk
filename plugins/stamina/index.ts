import { type Assembly, contribute, definePlugin, definePoint, type PluginDef, type Point } from "@erark/base";
import { entityField, globalField, type Json, type TriggerView } from "@erark/kernel";
import { dayCyclePlugin, getDayClock } from "@erark/plugin-day-cycle";
import { minutesUntilNextMorning } from "@erark/plugin-day-cycle/shared";
import { companionChoices, companionOf, locationOf, nameOf, resolveWorld, worldPlugin } from "@erark/plugin-world";
import {
  ACTIONS,
  AUTOSAVE_BEFORE,
  COMMANDS,
  contributeView,
  FIELDS,
  INSTRUCTIONS,
  NARRATE,
  ON_TIME_ELAPSE,
  STATS,
} from "@erark/session";
import { canEatPackedMeal, type FoodFacility, finishMeal, foodCommands } from "./food.ts";
import { finishLeisure, INITIAL_ENERGY, leisure, leisureFields, leisureNotice, maxEnergy } from "./leisure.ts";
import {
  type Book,
  createLibraryRuntime,
  type Library,
  type LibraryFacility,
  readChapter,
  readingResult,
} from "./library.ts";
import { HUNGRY, SHARED_ACTIVITIES, STAMINA_VIEW, type StaminaView } from "./shared.ts";

export type { Book, Library } from "./library.ts";
export { STAMINA_VIEW, type StaminaView } from "./shared.ts";

type Routine = (typeof ROUTINES)[number];
type Facility = Exclude<Routine["kind"], "eat"> | FoodFacility | LibraryFacility | "hotel" | "library";
export type StaminaActivity = Exclude<Facility, "read" | "library"> | Book | Library;

export interface StaminaRoomDef {
  readonly roomId: string;
  readonly activities: readonly StaminaActivity[];
}

export const STAMINA_ROOMS: Point<StaminaRoomDef> = definePoint<StaminaRoomDef>("stamina.rooms");

const ROOMS = new WeakMap<Assembly, ReadonlyMap<string, ReadonlyMap<Facility, StaminaActivity>>>();
const DAILY_WORK = 4;
const MAX_BACKLOG = 2 * DAILY_WORK;
const PENDING_WORK = globalField<number>("stamina.pending_work", DAILY_WORK);

const MAX_SATIETY = 100;
const MORNING_SATIETY = 35;
const MINUTES_PER_POINT = 4;
const MINUTES_PER_DRAIN = 5;
const EMPTY_AT = globalField<number>("stamina.empty_at", MORNING_SATIETY * MINUTES_PER_POINT);
const ENERGY = entityField<number>("stamina.energy", INITIAL_ENERGY);
const BOOK_ROOM = "stamina.order_hotel_room";
const HUNGER_NOTICE = "stamina.hunger";
const EXHAUSTION_NOTICE = "stamina.exhaustion";
const CHECKOUT_DAY = globalField<number>("stamina.checkout_day", 0);
const SLEEP_COUNT = globalField<number>("stamina.sleep_count", 0);

const meal = { minutes: 30, recovery: 35 } as const;
const ROUTINES = [
  {
    kind: "work",
    sharedNotice: (name: string) => `你和${name}并肩核完一批批文，推进得比平时顺手得多。`,
    notice: "你在桌前理清了一批文件，今日待办少了一项。",
    minutes: 60,
    recovery: 0,
  },
  { kind: "rest", label: "休息", notice: "你稍作歇息，精神缓和了些。", minutes: 30, recovery: 20 },
  { kind: "meal", ...meal },
  { kind: "eat", ...meal },
  {
    kind: "cook",
    label: "做饭",
    notice: "你做好两份家常菜，趁热吃了一份，把另一份便当收进食物背包。",
    minutes: 45,
    recovery: 45,
    satiety: MAX_SATIETY,
  },
  {
    kind: "coffee",
    label: "泡咖啡",
    notice: "你给自己冲了杯热咖啡，苦香很快驱散了些许困意。",
    minutes: 10,
    recovery: 8,
  },
  {
    kind: "shower",
    label: "淋浴",
    notice: "温热的水流冲去了浑身的疲惫与汗意，整个人清爽了许多。",
    minutes: 20,
    recovery: 15,
  },
  {
    kind: "sleep",
    label: "睡觉",
    notice: "你躺回床上沉沉睡去。次日清晨醒来时，体力已经完全恢复。",
    recovery: "full",
    satiety: MORNING_SATIETY,
  },
  ...leisure,
] as const;
const DRAIN = new Map<string, number>(
  ROUTINES.map((routine) => {
    const rate = "effort" in routine ? routine.effort : routine.recovery === 0 ? 1 : 0;
    return [`stamina.${routine.kind}`, rate] as const;
  }),
);

function staminaRooms(assembly: Assembly) {
  const cached = ROOMS.get(assembly);
  if (cached !== undefined) return cached;
  const world = resolveWorld(assembly);
  const rooms = new Map<string, ReadonlyMap<Facility, StaminaActivity>>();
  for (const [, { roomId, activities }] of assembly.entries(STAMINA_ROOMS)) {
    if (!world.rooms.has(roomId)) throw new Error(`Unknown stamina room "${roomId}"`);
    if (rooms.has(roomId)) throw new Error(`Duplicate stamina room "${roomId}"`);
    const unique = new Map(activities.map((entry) => [typeof entry === "string" ? entry : entry.kind, entry] as const));
    if (unique.size !== activities.length) throw new Error(`Duplicate activity in room "${roomId}"`);
    rooms.set(roomId, unique);
  }
  ROOMS.set(assembly, rooms);
  return rooms;
}

function energyOf(r: TriggerView): number {
  return r.getEntity(ENERGY, r.playerId);
}

function satietyAt(r: TriggerView, now: number) {
  return Math.max(0, Math.ceil((r.getGlobal(EMPTY_AT) - now) / MINUTES_PER_POINT));
}

export function staminaView(r: TriggerView): StaminaView {
  const energy = energyOf(r);
  const satiety = satietyAt(r, r.clock);
  const status = {
    energy,
    maxEnergy: maxEnergy(r),
    pendingWork: r.getGlobal(PENDING_WORK),
    sleepCount: r.getGlobal(SLEEP_COUNT),
    satiety,
    maxSatiety: MAX_SATIETY,
    satietyLabel: satiety === 0 ? "饥肠辘辘" : satiety <= HUNGRY ? "有些饿" : satiety >= 75 ? "饱足" : "正常",
  };
  if (energy >= 60) return { ...status, level: "fresh", fatigueLabel: "精力充沛" };
  if (energy >= 25) return { ...status, level: "tired", fatigueLabel: "略显疲惫" };
  return { ...status, level: "exhausted", fatigueLabel: "精疲力竭" };
}

function canEat(r: TriggerView) {
  return satietyAt(r, r.clock) <= 50;
}

function mealAt(now: number) {
  const { minuteOfDay } = getDayClock(now);
  if (minuteOfDay >= 6 * 60 && minuteOfDay < 10 * 60)
    return {
      sharedNotice: (name: string) => `你和${name}坐在一起吃完了早餐，气氛轻松舒缓。`,
      notice: "你吃过一份温热的早餐，精神舒展了不少。",
      satiety: MAX_SATIETY,
    };
  if (minuteOfDay >= 11 * 60 && minuteOfDay < 14 * 60 + 30)
    return {
      sharedNotice: (name: string) => `你和${name}边吃午餐边聊起上午的见闻，胃口好了不少。`,
      notice: "你吃过一顿扎实的午餐，体力和饱腹都恢复了些。",
      satiety: MAX_SATIETY,
    };
  if (minuteOfDay >= 17 * 60 + 30 && minuteOfDay < 21 * 60)
    return {
      sharedNotice: (name: string) => `你和${name}在食堂慢悠悠地吃过晚餐，卸下了一天的紧绷。`,
      notice: "你在食堂吃过晚餐，一天的倦意散去不少。",
      satiety: MAX_SATIETY,
    };
  return {
    sharedNotice: (name: string) => `你和${name}一起吃过一顿简餐，状态缓和了不少。`,
    notice: "你吃过一份简餐，体力恢复了不少。",
    satiety: 65,
  };
}

function facilitiesHere(r: TriggerView, assembly: Assembly) {
  return staminaRooms(assembly).get(locationOf(r, r.playerId));
}

function hasBooking(r: TriggerView, now: number) {
  const { day, minuteOfDay } = getDayClock(now);
  const checkout = r.getGlobal(CHECKOUT_DAY);
  return day < checkout || (day === checkout && minuteOfDay < 12 * 60);
}

const libraryRuntime = createLibraryRuntime(staminaRooms, facilitiesHere);

export function lastReadChapter(r: TriggerView, assembly: Assembly, bookId: string) {
  if (!assembly.plugins.includes(staminaPlugin)) return undefined;
  return libraryRuntime.lastReadChapterFor(r, assembly, bookId);
}

export function currentBookTitle(r: TriggerView, assembly: Assembly): string | undefined {
  if (!assembly.plugins.includes(staminaPlugin)) return undefined;
  return libraryRuntime.narratedBook(r, assembly, undefined)?.title;
}

export function foodNameFor(action: string, startClock: number, assembly: Assembly): string | undefined {
  if (!assembly.plugins.includes(staminaPlugin)) return undefined;
  if (action === "stamina.eat") return "便当";
  if (action === "stamina.cook") return "家常菜";
  if (action === "stamina.meal") {
    const { minuteOfDay } = getDayClock(startClock);
    if (minuteOfDay >= 6 * 60 && minuteOfDay < 10 * 60) return "早餐";
    if (minuteOfDay >= 11 * 60 && minuteOfDay < 14 * 60 + 30) return "午餐";
    if (minuteOfDay >= 17 * 60 + 30 && minuteOfDay < 21 * 60) return "晚餐";
    return "简餐";
  }
  return undefined;
}

function activity(routine: Routine) {
  const { kind, recovery } = routine;
  const id = `stamina.${kind}`;
  const leisureEntry = leisure.find((item) => item.kind === kind);
  const isLeisure = leisureEntry !== undefined;
  function details(r: TriggerView, assembly: Assembly, start: number, args?: Json) {
    if (routine.kind === "meal") return mealAt(start);
    if (routine.kind === "eat")
      return {
        satiety: mealAt(start).satiety,
        notice: "你打开饭盒，吃完了随身带的便当。",
        sharedNotice: (name: string) => `你和${name}分着吃完了一份便当。`,
      };
    return routine.kind === "read"
      ? (libraryRuntime.resolveReadingBook(r, assembly, args) ?? libraryRuntime.narratedBook(r, assembly, args))
      : routine;
  }
  function available(r: TriggerView, assembly: Assembly, args?: Json) {
    if (kind === "eat") return canEat(r) && canEatPackedMeal(r);
    if (kind === "read") return libraryRuntime.resolveReadingBook(r, assembly, args) !== undefined;
    const here = facilitiesHere(r, assembly);
    if (!here) return false;
    if (kind === "sleep") {
      const bed = here.has("sleep") || (here.has("hotel") && hasBooking(r, r.clock));
      const { minuteOfDay } = getDayClock(r.clock);
      return bed && (minuteOfDay >= 19 * 60 || minuteOfDay < 5 * 60 || energyOf(r) <= 30);
    }
    if (!here.has(kind)) return false;
    if (kind === "meal" || kind === "cook") return canEat(r);
    if (kind === "work") return energyOf(r) > 0 && r.getGlobal(PENDING_WORK) > 0;
    if ("effort" in routine) return energyOf(r) >= (routine.minutes / MINUTES_PER_DRAIN) * routine.effort;
    return isLeisure || energyOf(r) < maxEnergy(r);
  }
  return [
    ...(kind === "read"
      ? []
      : [
          contribute(INSTRUCTIONS, id, (r, assembly) => {
            if (!available(r, assembly)) return [];
            if ("label" in routine) return [{ id, label: routine.label, action: id }];
            const label = SHARED_ACTIVITIES[routine.kind];
            return [{ id, label, action: id }, ...companionChoices(r, id, label)];
          }),
        ]),
    contribute(ACTIONS, id, {
      duration(r, actor, args, assembly) {
        if (actor !== r.playerId || !available(r, assembly, args)) throw new RangeError(`Cannot perform "${id}"`);
        return routine.kind === "sleep" ? minutesUntilNextMorning(r.clock) : routine.minutes;
      },
      end(w, actor, performed, assembly) {
        const { start } = performed;
        const effect = details(w, assembly, start, performed.args);
        if (!effect) return;
        let gain: number = recovery === "full" ? maxEnergy(w) : recovery;
        if ("satiety" in effect) w.setGlobal(EMPTY_AT, w.clock + effect.satiety * MINUTES_PER_POINT);
        else if (satietyAt(w, start) <= HUNGRY) gain = Math.floor(gain / 2);
        if (gain > 0) w.setEntity(ENERGY, actor, Math.min(maxEnergy(w), energyOf(w) + gain));
        if (kind === "cook" || kind === "eat") finishMeal(w, kind);
        if ("chapters" in effect) readChapter(w, effect);
        if (isLeisure) finishLeisure(w, performed, assembly);
        if (kind === "work") {
          const tasks = companionOf(w, performed)?.present ? 2 : 1;
          w.setGlobal(PENDING_WORK, Math.max(0, w.getGlobal(PENDING_WORK) - tasks));
        }
        if (kind === "sleep") w.setGlobal(SLEEP_COUNT, w.getGlobal(SLEEP_COUNT) + 1);
      },
    }),
    contribute(NARRATE, id, (r, ctx, assembly) => {
      const turn = ctx.report.settled.find((s) => s.who === r.playerId && s.activity.action === id);
      if (!turn) return null;
      const companion = companionOf(r, turn.activity);
      const facts = { now: ctx.afterNow, actor: r.playerId, action: id, ...(companion && { target: companion.id }) };
      const effect =
        routine.kind === "read"
          ? libraryRuntime.narratedBook(r, assembly, turn.activity.args)
          : details(r, assembly, turn.activity.start, turn.activity.args);
      if (!effect) return null;
      if ("chapters" in effect) return { kind: "story", facts, ...readingResult(r, effect, companion) };
      if (leisureEntry && leisureEntry.kind !== "read") {
        const roomName = resolveWorld(assembly).rooms.get(locationOf(r, r.playerId))?.name;
        return {
          kind: "story",
          facts,
          notice: [{ kind: "text", text: leisureNotice(r, leisureEntry, turn.activity, companion, roomName) }],
        };
      }
      const finished = kind === "work" && !r.getGlobal(PENDING_WORK);
      let text: string = effect.notice;
      if (companion && "sharedNotice" in effect) {
        const { name, present } = companion;
        if (present)
          text = finished ? `在${name}的配合下，今天的待办公务已经全部处理完毕。` : effect.sharedNotice(name);
        else if (kind === "meal" || kind === "eat") text = `${name}中途先行离开，你独自吃完了剩下的餐点。`;
        else if (kind === "work") {
          text = `${name}中途离开去忙别的事务，你独自理完了手头这批文件。`;
          if (finished) text += "今天的待办公务已经全部处理完毕。";
        } else text = `${name}中途有事先行离开，你独自待了片刻便结束了。`;
      } else if (finished) text = "签完最后一份文件，今天的待办公务全部清空了。";
      return {
        kind: "story",
        facts,
        notice: [{ kind: "text", text }],
      };
    }),
  ];
}

export const staminaPlugin: PluginDef = definePlugin({
  id: "stamina",
  requires: [worldPlugin, dayCyclePlugin],
  contributions: [
    contribute(AUTOSAVE_BEFORE, "stamina.sleep", "stamina.sleep"),
    ...leisureFields,
    contribute(FIELDS, ENERGY.id, ENERGY),
    contribute(FIELDS, PENDING_WORK.id, PENDING_WORK),
    contribute(FIELDS, EMPTY_AT.id, EMPTY_AT),
    contribute(FIELDS, SLEEP_COUNT.id, SLEEP_COUNT),
    contribute(FIELDS, CHECKOUT_DAY.id, CHECKOUT_DAY),
    contributeView(STAMINA_VIEW, staminaView),
    contribute(STATS, ENERGY.id, (r) => [
      { target: r.playerId, targetName: nameOf(r, r.playerId), stat: ENERGY.id, label: "体力", value: energyOf(r) },
    ]),
    contribute(ON_TIME_ELAPSE, "stamina.work", (w, from, to) => {
      const days = getDayClock(to).day - getDayClock(from).day;
      if (days > 0) w.setGlobal(PENDING_WORK, Math.min(MAX_BACKLOG, w.getGlobal(PENDING_WORK) + days * DAILY_WORK));
    }),
    contribute(ON_TIME_ELAPSE, "stamina.drain", (w, from, to) => {
      const action = w.actionOf(w.playerId)?.action;
      const rate = action ? (DRAIN.get(action) ?? 1) : 1;
      const drain = (Math.floor(to / MINUTES_PER_DRAIN) - Math.floor(from / MINUTES_PER_DRAIN)) * rate;
      if (drain > 0) w.setEntity(ENERGY, w.playerId, Math.max(0, energyOf(w) - drain));
    }),
    contribute(INSTRUCTIONS, BOOK_ROOM, (r, assembly) =>
      facilitiesHere(r, assembly)?.has("hotel")
        ? [{ id: BOOK_ROOM, label: "预定房间", kind: "command", command: BOOK_ROOM }]
        : [],
    ),
    contribute(COMMANDS, BOOK_ROOM, {
      run(w) {
        if (!hasBooking(w, w.clock)) w.setGlobal(CHECKOUT_DAY, getDayClock(w.clock).day + 1);
      },
    }),
    contribute(NARRATE, BOOK_ROOM, (r, { instruction, beforeNow, afterNow }) => {
      let text: string;
      if (instruction.id === BOOK_ROOM) {
        text = `已预订标间，各处旅宿通用。第${r.getGlobal(CHECKOUT_DAY)}天12:00退房。`;
      } else if (hasBooking(r, beforeNow) && !hasBooking(r, afterNow)) {
        text = "已到中午，标间已自动退房。";
      } else return null;
      return {
        kind: "story",
        facts: { now: afterNow, actor: r.playerId, action: BOOK_ROOM },
        notice: [{ kind: "text", text }],
      };
    }),
    ...ROUTINES.flatMap(activity),
    ...libraryRuntime.contributions,
    ...foodCommands(facilitiesHere, canEat),
    contribute(NARRATE, HUNGER_NOTICE, (r, { instruction, beforeNow, afterNow }) => {
      const hungryAt = r.getGlobal(EMPTY_AT) - HUNGRY * MINUTES_PER_POINT;
      if (instruction.kind === "command" || beforeNow >= hungryAt || afterNow < hungryAt) return null;
      return {
        kind: "story",
        facts: { now: afterNow, actor: r.playerId, action: HUNGER_NOTICE },
        notice: [{ kind: "text", text: "肚子有些饿了，该去吃点东西。" }],
      };
    }),
    contribute(NARRATE, EXHAUSTION_NOTICE, (r, { instruction, afterNow, deltas }) => {
      if (instruction.kind === "command" || instruction.action === "stamina.sleep") return null;
      if (!deltas.some((d) => d.target === r.playerId && d.stat === ENERGY.id && d.before > 0 && d.after === 0))
        return null;
      return {
        kind: "story",
        facts: { now: afterNow, actor: r.playerId, action: EXHAUSTION_NOTICE },
        notice: [{ kind: "text", text: "你已经精疲力竭，最好尽早回宿舍休息。" }],
      };
    }),
  ],
});

export default staminaPlugin;
