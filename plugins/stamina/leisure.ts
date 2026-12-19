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

type Conditioning = {
  readonly day: number;
  readonly bonus: number;
  readonly raisedAt: number;
};

interface Progression {
  readonly stages: readonly [string, ...string[]];
  readonly format: (count: number) => string;
  readonly cycle?: boolean;
}

export const INITIAL_ENERGY = 100;
const READ = globalMap<number>("stamina.chapters_read");
const TRAINING = globalField<{ day: number; bonus: number }>("stamina.training", { day: 0, bonus: 0 });
const CONDITIONING = globalMap<Conditioning>("stamina.conditioning");
const PROGRESS = globalMap<number>("stamina.activity_progress");
const SHARED_DAY = entityField<number>("stamina.shared_day", 0);

const CONDITIONING_RULES = {
  training: { gain: 2, cap: 10 },
  swimming: { gain: 1, cap: 5 },
} as const satisfies Record<string, { readonly gain: number; readonly cap: number }>;

const PROGRESSIONS: Partial<Record<LeisureKind, Progression>> = {
  training: {
    stages: [
      "完成了一轮基础战斗训练，重新找回了发力与站位的手感。",
      "完成了一轮进阶战斗训练，攻防衔接比先前稳了不少。",
      "完成了一轮高强度战斗训练，出招与掩体切换已经顺畅自如。",
      "保持着高强度的战斗训练节奏，动作与判断愈发干练。",
    ],
    format: (count) => `累计完成 ${count} 次战斗训练。`,
  },
  swimming: {
    stages: [
      "你在泳道里缓缓游过几个来回，筋骨随之舒展开来。",
      "划水与换气的节奏比上次更稳，你一口气多游了几趟。",
      "你在泳池中稳稳游完一程，水感与耐力都愈发扎实。",
    ],
    format: (count) => `累计游泳 ${count} 次。`,
  },
  photography: {
    stages: [
      "你在影棚里调好光圈与布光，拍下了第一组光影试片。",
      "你换了组暖色灯位，仔细构图拍下一组人像与静物习作。",
      "你试着用慢门定格流动的光影，成片质感比先前更利落。",
      "你整理好这一阶段的拍摄主题，收齐了一整套舰内光影选集。",
    ],
    cycle: true,
    format: (count) => {
      const step = ((count - 1) % 4) + 1;
      const round = Math.floor((count - 1) / 4) + 1;
      if (round === 1) return step === 4 ? "相册进度 4/4（已拍满一套）。" : `相册进度 ${step}/4。`;
      return `第 ${round} 卷相册进度 ${step}/4。`;
    },
  },
  play_water: {
    stages: [
      "你在水池边踩水冲凉，清凉的水花很快冲散了倦意。",
      "你摸熟了水道和浮垫的玩法，畅快地玩了一阵水，浑身轻松不少。",
      "你轻车熟路地在浅池里戏水放松，神清气爽地收了尾。",
    ],
    format: (count) => `累计玩水 ${count} 次。`,
  },
  rehearse_dance: {
    stages: [
      "你在宴会厅舞台对照节拍走完第一幕站位，记熟了开场调度。",
      "你配合舞台灯光反复打磨第二幕的转身与衔接，步伐顺畅了许多。",
      "你连贯排完第三幕的高潮段与转场，整场舞剧的轮廓已经成形。",
      "你从头到尾完整合排了一遍舞剧，在终曲落幕时舒了口气。",
    ],
    cycle: true,
    format: (count) => {
      const act = ((count - 1) % 4) + 1;
      const round = Math.floor((count - 1) / 4) + 1;
      if (round === 1) return act === 4 ? "排演进度 4/4（已完成整场彩排）。" : `排演进度 ${act}/4。`;
      return `第 ${round} 轮排演进度 ${act}/4。`;
    },
  },
  play_arcade_game: {
    stages: [
      "你在街机前摸清了按键和节奏，顺利打通了前几关，留下一笔初始纪录。",
      "你接续上次的手感连过中盘难关，刷新了自己的街机高分纪录。",
      "你在密集弹幕里稳稳撑过隐藏关，成绩冲进了机台前列。",
      "你一币通关并登上机台榜首，畅快地松开摇杆。",
      "你再次稳稳守住机台榜首，顺手把最高分又推高了一截。",
    ],
    format: (count) => {
      if (count <= 3) return `街机纪录：第 ${count} 阶段。`;
      if (count === 4) return "街机纪录：登顶榜首。";
      return `街机纪录：榜首连胜第 ${count - 3} 次。`;
    },
  },
  play_house: {
    stages: [
      "你在游戏室摆好迷你茶具和小道具，悠闲地演了一段轻松的日常小剧场。",
      "你顺着上次的设定添了新道具，把轻松的日常戏码接着演了下去。",
      "你熟练地换了套角色剧本即兴收尾，紧绷的神经彻底松弛下来。",
    ],
    format: (count) => (count <= 2 ? `小剧场第 ${count} 幕。` : `累计演完 ${count} 场小剧场。`),
  },
};

export const leisureFields = [
  contribute(MAPS, READ.id, READ),
  contribute(FIELDS, TRAINING.id, TRAINING),
  contribute(MAPS, CONDITIONING.id, CONDITIONING),
  contribute(MAPS, PROGRESS.id, PROGRESS),
  contribute(FIELDS, SHARED_DAY.id, SHARED_DAY),
];

export const leisure = [
  { kind: "read", minutes: 30, recovery: 4 },
  {
    kind: "chess",
    minutes: 45,
    recovery: 6,
    notice: "你在棋盘前独自拆了几手残局，打发了一段安静的时光。",
    sharedNotice: (name: string) => `你和${name}在棋牌室手谈一局，落子声清脆而从容。`,
  },
  {
    kind: "exercise",
    minutes: 45,
    effort: 2,
    recovery: 0,
    notice: "你在健身区做完一组训练，出了一身畅快的汗。",
    sharedNotice: (name: string) => `你和${name}结伴做完一组训练，节奏配合得很稳。`,
  },
  {
    kind: "training",
    minutes: 120,
    effort: 2,
    recovery: 0,
    notice: "你在训练室完成了一轮战斗训练。",
    sharedNotice: (name: string) => `你和${name}并肩完成了一轮高强度战斗训练，配合默契而稳健。`,
  },
  {
    kind: "photography",
    minutes: 60,
    effort: 1,
    recovery: 0,
    notice: "你在影棚里拍完了一组照片。",
    sharedNotice: (name: string) => `你和${name}在影棚里轮流掌镜与布光，定格下几张轻松自然的画面。`,
  },
  {
    kind: "play_water",
    minutes: 60,
    effort: 1,
    recovery: 0,
    notice: "你在水池边畅快地玩了一阵水。",
    sharedNotice: (name: string) => `你和${name}在水花四溅的体验屋里畅快玩水，笑声驱散了不少疲惫。`,
  },
  {
    kind: "rehearse_dance",
    minutes: 120,
    effort: 1,
    recovery: 0,
    notice: "你在宴会厅舞台完成了一段舞剧排演。",
    sharedNotice: (name: string) => `你和${name}随着音乐在宴会厅对排舞步，配合比想象中还要合拍。`,
  },
  {
    kind: "play_arcade_game",
    minutes: 60,
    effort: 1,
    recovery: 0,
    notice: "你在街机厅畅快地打了几局街机游戏。",
    sharedNotice: (name: string) => `你和${name}并排投币合作闯关，在欢快的机台音效里放松了一小时。`,
  },
  {
    kind: "swimming",
    minutes: 60,
    effort: 1,
    recovery: 0,
    notice: "你在泳池里游完了几个来回。",
    sharedNotice: (name: string) => `你和${name}在泳池里并排游了几个来回，水花与节拍配合得很默契。`,
  },
  {
    kind: "play_house",
    minutes: 60,
    effort: 1,
    recovery: 0,
    notice: "你在游戏室演完了一段轻松的小剧场。",
    sharedNotice: (name: string) => `你和${name}在游戏室里认真配合着演完一段温馨的小剧场，气氛格外轻快。`,
  },
  {
    kind: "deck_walk",
    minutes: 20,
    recovery: 8,
    notice: "你在甲板上吹着荒原的风走了几圈，胸口敞亮了许多。",
    sharedNotice: (name: string) => `你和${name}并肩在甲板上吹风散步，远处的云影缓缓掠过。`,
  },
  {
    kind: "garden_walk",
    minutes: 20,
    recovery: 8,
    notice: "你沿着疗养庭院的绿荫小径慢慢走了一圈，心神安定下来。",
    sharedNotice: (name: string) => `你和${name}在疗养庭院里并肩缓步，草木气息令人放松。`,
  },
  {
    kind: "movie",
    minutes: 120,
    recovery: 40,
    notice: "灯光暗下，你完整看完了一部旧片，难得放空了思绪。",
    sharedNotice: (name: string) => `你和${name}一起看完一部影片，散场时顺口聊起了结局。`,
  },
] as const;

type LeisureEntry = (typeof leisure)[number];
type LeisureKind = LeisureEntry["kind"];
type ConditioningKind = keyof typeof CONDITIONING_RULES;

function isConditioningKind(kind: string): kind is ConditioningKind {
  return Object.hasOwn(CONDITIONING_RULES, kind);
}

export function maxEnergy(r: TriggerView) {
  let bonus = r.getGlobal(TRAINING).bonus;
  for (const key of Object.keys(CONDITIONING_RULES)) {
    bonus += r.getGlobalMap(CONDITIONING, key)?.bonus ?? 0;
  }
  return INITIAL_ENERGY + bonus;
}

export function finishLeisure(w: WriteHandle, performed: Activity, assembly: Assembly) {
  const day = getDayClock(performed.start).day;
  const kind = performed.action.startsWith("stamina.") ? performed.action.slice("stamina.".length) : "";
  if (kind === "exercise") {
    const training = w.getGlobal(TRAINING);
    if (training.day !== day && training.bonus < 10) w.setGlobal(TRAINING, { day, bonus: training.bonus + 1 });
  } else if (isConditioningKind(kind)) {
    const rule = CONDITIONING_RULES[kind];
    const current = w.getGlobalMap(CONDITIONING, kind);
    const bonus = current?.bonus ?? 0;
    if (current?.day !== day && bonus < rule.cap) {
      w.putGlobalMap(CONDITIONING, kind, {
        day,
        bonus: Math.min(rule.cap, bonus + rule.gain),
        raisedAt: performed.start,
      });
    }
  }
  if (kind in PROGRESSIONS) {
    w.putGlobalMap(PROGRESS, kind, (w.getGlobalMap(PROGRESS, kind) ?? 0) + 1);
  }
  const partner = companionOf(w, performed);
  if (!partner?.present || !assembly.plugins.includes(favorabilityPlugin)) return;
  if (w.getEntity(SHARED_DAY, partner.id) === day) return;
  addFavorability(w, partner.id, 1);
  w.setEntity(SHARED_DAY, partner.id, day);
}

export function leisureNotice(
  r: TriggerView,
  entry: Exclude<LeisureEntry, { readonly kind: "read" }>,
  performed: Activity,
  companion: ReturnType<typeof companionOf>,
  roomName?: string,
) {
  const { kind } = entry;
  const progression = PROGRESSIONS[kind];
  const count = progression ? (r.getGlobalMap(PROGRESS, kind) ?? 1) : 0;
  const stage = progression
    ? progression.stages[
        progression.cycle ? (count - 1) % progression.stages.length : Math.min(count - 1, progression.stages.length - 1)
      ]
    : undefined;
  const place = kind === "training" ? (roomName ?? "训练室") : undefined;
  let base: string;
  if (companion) {
    if (companion.present) {
      base =
        kind === "training"
          ? `你和${companion.name}在${place}并肩完成了一轮战斗训练，配合默契而稳健。`
          : entry.sharedNotice(companion.name);
    } else if (progression) {
      base =
        kind === "training"
          ? `${companion.name}中途有事先行离开，你独自在${place}完成了剩余的战斗训练。`
          : `${companion.name}中途有事先行离开，你独自完成了剩下的活动。`;
    } else {
      base = `${companion.name}中途有事先行离开，你独自待了片刻便结束了。`;
    }
  } else if (stage) {
    base = kind === "training" ? `你在${place}${stage}` : stage;
  } else {
    base = entry.notice;
  }
  const extras: string[] = [];
  if (progression) extras.push(progression.format(count));
  if (isConditioningKind(kind) && r.getGlobalMap(CONDITIONING, kind)?.raisedAt === performed.start) {
    extras.push(`体力上限提升至 ${maxEnergy(r)}。`);
  }
  return extras.length ? `${base}${extras.join("")}` : base;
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
