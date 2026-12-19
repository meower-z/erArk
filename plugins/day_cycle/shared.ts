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
export const DIARY_COMMAND = "day_cycle.diary";
export const DIARY_LABEL = "日记";

export function getDayClock(now: number) {
  const minutes = DAY_START_MINUTE + now;
  const minuteOfDay = minutes % MINUTES_PER_DAY;
  const period = PERIODS.findLast(([hour]) => hour * 60 <= minuteOfDay)?.[1] ?? "深夜";
  return { day: Math.floor(minutes / MINUTES_PER_DAY) + 1, minuteOfDay, period } as const;
}

export type DayClockView = ReturnType<typeof getDayClock>;
export const DAY_CLOCK_VIEW: ViewKey<DayClockView> = defineView<DayClockView>("day_cycle.clock");

export type DiaryEntry = {
  readonly minuteOfDay: number;
  readonly text: string;
};

export type DiaryView = {
  readonly journalId: string;
  readonly day: number;
  readonly playerName: string;
  readonly entries: readonly DiaryEntry[];
};

export const DIARY_VIEW: ViewKey<DiaryView> = defineView<DiaryView>("day_cycle.diary");

export function minutesUntilNextMorning(now: number): number {
  return MINUTES_PER_DAY - (now % MINUTES_PER_DAY);
}

export function formatDiaryTime(minuteOfDay: number): string {
  const hh = String(Math.floor(minuteOfDay / 60)).padStart(2, "0");
  const mm = String(minuteOfDay % 60).padStart(2, "0");
  return `${hh}:${mm}`;
}

export function dayClockParts({ day, minuteOfDay, period }: DayClockView) {
  return [`第${day}天`, formatDiaryTime(minuteOfDay), `· ${period}`] as const;
}

export function formatDayClock(clock: DayClockView): string {
  return dayClockParts(clock).join(" ");
}

export function formatDiaryExport(diary: DiaryView, note: string): string {
  const header = diary.playerName ? `第${diary.day}天（${diary.playerName}）` : `第${diary.day}天`;
  const autoLines =
    diary.entries.length > 0
      ? diary.entries.map((entry) => `${formatDiaryTime(entry.minuteOfDay)} ${entry.text}`).join("\n")
      : "今日暂无经历记录。";
  const trimmedNote = note.trim();
  const sections = [header, "", "【今日经历】", autoLines];
  if (trimmedNote.length > 0) sections.push("", "【个人附言】", trimmedNote);
  return `${sections.join("\n")}\n`;
}

export function diaryExportFilename(diary: DiaryView): string {
  const safeName = diary.playerName.replace(/[\\/:*?"<>|\s]+/g, "_");
  return safeName ? `${safeName}_第${diary.day}天_日记.txt` : `第${diary.day}天_日记.txt`;
}
