import { defineView, type ViewKey } from "@erark/protocol";

const DAY_START_MINUTE = 7 * 60;
const MINUTES_PER_DAY = 24 * 60;
const PERIODS = [
  [6, "清晨"],
  [9, "上午"],
  [12, "下午"],
  [18, "傍晚"],
  [21, "夜晚"],
] as const;

export const WAIT_ACTION = "day_cycle.wait";
export const WAIT_HOUR = "day_cycle.wait_1_hour";

export function getDayClock(now: number) {
  const minutes = DAY_START_MINUTE + now;
  const minuteOfDay = minutes % MINUTES_PER_DAY;
  const period = PERIODS.findLast(([hour]) => hour * 60 <= minuteOfDay)?.[1] ?? "深夜";
  return { day: Math.floor(minutes / MINUTES_PER_DAY) + 1, minuteOfDay, period } as const;
}

export type DayClockView = ReturnType<typeof getDayClock>;
export const DAY_CLOCK_VIEW: ViewKey<DayClockView> = defineView<DayClockView>("day_cycle.clock");

export function minutesUntilNextMorning(now: number): number {
  return MINUTES_PER_DAY - (now % MINUTES_PER_DAY);
}

export function dayClockParts({ day, minuteOfDay, period }: DayClockView) {
  const hh = String(Math.floor(minuteOfDay / 60)).padStart(2, "0");
  const mm = String(minuteOfDay % 60).padStart(2, "0");
  return [`第${day}天`, `${hh}:${mm}`, `· ${period}`] as const;
}

export function formatDayClock(clock: DayClockView): string {
  return dayClockParts(clock).join(" ");
}
