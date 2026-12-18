import { type Assembly, contribute } from "@erark/base";
import { type Activity, entityField, globalField, globalMap, type TriggerView, type WriteHandle } from "@erark/kernel";
import { getDayClock } from "@erark/plugin-day-cycle";
import { addFavorability, favorabilityPlugin } from "@erark/plugin-favorability";
import { companionOf } from "@erark/plugin-world";
import { FIELDS, MAPS } from "@erark/session";

type Chapter = readonly [title: string, text: string];
export interface Book {
  readonly kind: "read";
  readonly id: string;
  readonly title: string;
  readonly chapters: readonly [Chapter, ...Chapter[]];
}

export const INITIAL_ENERGY = 100;
const READ = globalMap<number>("stamina.chapters_read");
const TRAINING = globalField<{ day: number; bonus: number }>("stamina.training", { day: 0, bonus: 0 });
const SHARED_DAY = entityField<number>("stamina.shared_day", 0);

export const leisureFields = [
  contribute(MAPS, READ.id, READ),
  contribute(FIELDS, TRAINING.id, TRAINING),
  contribute(FIELDS, SHARED_DAY.id, SHARED_DAY),
];

export const leisure = [
  { kind: "read", minutes: 30, recovery: 4 },
  {
    kind: "chess",
    label: "摆谱研棋",
    together: "下棋",
    minutes: 45,
    recovery: 6,
    notice: "你在棋盘前独自拆了几手残局，打发了一段安静的时光。",
    sharedNotice: (name: string) => `你和${name}在棋牌室手谈一局，落子声清脆而从容。`,
  },
  {
    kind: "exercise",
    label: "锻炼身体",
    together: "一起锻炼",
    minutes: 45,
    effort: 2,
    recovery: 0,
    notice: "你在健身区做完一组训练，出了一身畅快的汗。",
    sharedNotice: (name: string) => `你和${name}结伴做完一组训练，节奏配合得很稳。`,
  },
  {
    kind: "deck_walk",
    label: "甲板散步",
    together: "甲板散步",
    minutes: 20,
    recovery: 8,
    notice: "你在甲板上吹着荒原的风走了几圈，胸口敞亮了许多。",
    sharedNotice: (name: string) => `你和${name}并肩在甲板上吹风散步，远处的云影缓缓掠过。`,
  },
  {
    kind: "garden_walk",
    label: "庭院散步",
    together: "庭院散步",
    minutes: 20,
    recovery: 8,
    notice: "你沿着疗养庭院的绿荫小径慢慢走了一圈，心神安定下来。",
    sharedNotice: (name: string) => `你和${name}在疗养庭院里并肩缓步，草木气息令人放松。`,
  },
  {
    kind: "movie",
    label: "看电影",
    together: "一起看电影",
    minutes: 120,
    recovery: 40,
    notice: "灯光暗下，你完整看完了一部旧片，难得放空了思绪。",
    sharedNotice: (name: string) => `你和${name}一起看完一部影片，散场时顺口聊起了结局。`,
  },
] as const;

export function maxEnergy(r: TriggerView) {
  return INITIAL_ENERGY + r.getGlobal(TRAINING).bonus;
}

export function finishLeisure(w: WriteHandle, performed: Activity, assembly: Assembly) {
  const day = getDayClock(performed.start).day;
  if (performed.action === "stamina.exercise") {
    const training = w.getGlobal(TRAINING);
    if (training.day !== day && training.bonus < 10) w.setGlobal(TRAINING, { day, bonus: training.bonus + 1 });
  }
  const partner = companionOf(w, performed);
  if (!partner?.present || !assembly.plugins.includes(favorabilityPlugin)) return;
  if (w.getEntity(SHARED_DAY, partner.id) === day) return;
  addFavorability(w, partner.id, 1);
  w.setEntity(SHARED_DAY, partner.id, day);
}

export function readChapter(w: WriteHandle, book: Book) {
  w.putGlobalMap(READ, book.id, (w.getGlobalMap(READ, book.id) ?? 0) + 1);
}

export function readingProgress(r: TriggerView, book: Book) {
  const count = r.getGlobalMap(READ, book.id) ?? 0;
  if (!count) return undefined;
  const index = (count - 1) % book.chapters.length;
  const chapter = book.chapters[index];
  if (!chapter) throw new RangeError(`Missing chapter for ${book.id}`);
  return { index, chapter, rereading: count > book.chapters.length };
}

export function readingLabels(r: TriggerView, book: Book) {
  const read = readingProgress(r, book);
  if (!read) return { label: "阅读", together: "一起阅读" };
  const label = read.index + 1 === book.chapters.length ? "重读" : "继续阅读";
  return { label, together: label };
}

export function readingResult(r: TriggerView, book: Book, companion: ReturnType<typeof companionOf>) {
  const read = readingProgress(r, book);
  if (!read) throw new RangeError(`No chapter read for ${book.id}`);
  const [title, body] = read.chapter;
  const current = read.index + 1;
  const total = book.chapters.length;
  const heading = `${read.rereading ? "重读" : ""}${book.title}· 第${current}章 ${title}`;
  const progress = current === total ? `已读完（${current}/${total}）` : `阅读进度 ${current}/${total}`;
  const note =
    companion && !companion.present ? `${companion.name}中途按日程先离开了，你独自把这一章读完。` : undefined;
  return {
    notice: [{ kind: "text", text: heading }],
    story: [body, ...(note ? [note] : []), progress].map((text) => ({ kind: "text" as const, text })),
  } as const;
}
