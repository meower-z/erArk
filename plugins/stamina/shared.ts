import { defineView, type ViewKey } from "@erark/protocol";

export const HUNGRY = 25;
export const SHARED_ACTIVITIES = {
  work: "处理公务",
  meal: "品尝美食",
  eat: "食用",
  read: "读书",
  chess: "下棋",
  exercise: "锻炼身体",
  training: "战斗训练",
  photography: "摄影",
  play_water: "玩水",
  rehearse_dance: "排演舞剧",
  play_arcade_game: "玩街机游戏",
  swimming: "游泳",
  play_house: "过家家",
  movie: "看电影",
  deck_walk: "休息",
  garden_walk: "休息",
} as const;

export type StaminaView = {
  readonly energy: number;
  readonly maxEnergy: number;
  readonly satiety: number;
  readonly maxSatiety: number;
  readonly satietyLabel: string;
  readonly level: "fresh" | "tired" | "exhausted";
  readonly fatigueLabel: string;
  readonly pendingWork: number;
  readonly sleepCount: number;
};

export const STAMINA_VIEW: ViewKey<StaminaView> = defineView<StaminaView>("stamina.status");
