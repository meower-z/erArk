import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { END_FOLLOW_ON, SCHEDULES, type ScheduleSlot } from "@erark/plugin-schedule";
import { STAMINA_ROOMS, type StaminaActivity } from "@erark/plugin-stamina";
import { STORY_EVENTS } from "@erark/plugin-talk";
import { CHARACTERS, PLAYER_START, ROOMS, worldPlugin } from "@erark/plugin-world";
import { libraryBooks } from "./books.ts";
import { events } from "./events.ts";
import { kojo } from "./kojo.ts";
import { rooms } from "./shared.ts";

function amiyaDay(alternate: boolean): ScheduleSlot[] {
  return [
    { from: 0, to: 405, room: "lounge", label: "小憩片刻" },
    { from: 405, to: 510, room: "canteen", label: "享用早餐" },
    { from: 510, to: 720, room: "office", label: "协助处理日常事务" },
    { from: 720, to: 810, room: "canteen", label: "享用午餐" },
    alternate
      ? { from: 810, to: 960, room: "command", label: "协调部门排班" }
      : { from: 810, to: 960, room: "office", label: "整理外勤简报" },
    alternate
      ? { from: 960, to: 1080, room: "garden_path", label: "庭院散步透气" }
      : { from: 960, to: 1080, room: "deck", label: "在甲板吹风" },
    { from: 1080, to: 1170, room: "canteen", label: "享用晚餐" },
    alternate
      ? { from: 1170, to: 1320, room: "games", label: "整理棋具小憩" }
      : { from: 1170, to: 1320, room: "library", label: "安静阅读" },
    { from: 1320, to: 1380, room: "office", label: "整理次日日程" },
    { from: 1380, to: 1440, room: "lounge", label: "小憩片刻" },
  ];
}

function kaltsitDay(alternate: boolean): ScheduleSlot[] {
  return [
    { from: 0, to: 360, room: "lounge", label: "小憩片刻" },
    { from: 360, to: 405, room: "canteen", label: "享用早餐" },
    { from: 405, to: 540, room: "office", label: "核对舰务报告" },
    { from: 540, to: 720, room: "medical_office", label: "审阅诊疗记录" },
    { from: 720, to: 780, room: "canteen", label: "简餐" },
    { from: 780, to: 930, room: "office", label: "审阅医疗与行动记录" },
    alternate
      ? { from: 930, to: 1050, room: "library", label: "查阅古籍文献" }
      : { from: 930, to: 1050, room: "games", label: "静坐复盘棋局" },
    { from: 1050, to: 1140, room: "canteen", label: "晚餐" },
    { from: 1140, to: 1380, room: "office", label: "夜间值班" },
    { from: 1380, to: 1440, room: "lounge", label: "小憩片刻" },
  ];
}

const facilities = {
  dorm: ["sleep", "rest", "seat"],
  iberia_resort: ["hotel", "seat"],
  columbia_hotel: ["hotel", "seat"],
  kjerag_inn: ["hotel", "seat"],
  tribal_inn: ["hotel", "seat"],
  office: ["rest", "work", "seat"],
  command: ["work", "seat"],
  canteen: ["rest", "meal"],
  pickup: ["counter"],
  kitchen: ["cook", "fridge", "seat"],
  pantry: ["coffee", "seat"],
  shower: ["shower"],
  lounge: ["rest", "seat"],
  training_lounge: ["rest", "seat"],
  bath_lounge: ["rest", "seat"],
  library: [{ kind: "library", books: libraryBooks }],
  games: ["chess", "seat"],
  gym: ["exercise"],
  dummy_room: ["training"],
  shooting_range: ["training"],
  pool: ["swimming"],
  photo_studio: ["photography", "seat"],
  aquapit: ["play_water", "seat"],
  banquet: ["rehearse_dance", "seat"],
  arcade: ["play_arcade_game", "seat"],
  golden_games: ["play_house", "seat"],
  deck: ["deck_walk"],
  garden_path: ["garden_walk"],
  greenhouse: ["garden_walk"],
  cinema: ["movie", "seat"],
  aromatherapy: ["seat"],
  sunset_music: ["seat"],
  rehearsal: ["seat"],
  bar: ["seat"],
  medical_office: ["seat"],
  seven_cities: ["seat"],
  healthy_diner: ["seat"],
  cafe: ["seat"],
  teahouse: ["seat"],
  pizzeria: ["seat"],
  hair_salon: ["seat"],
  cake_shop: ["seat"],
  burger_shop: ["seat"],
  styling_studio: ["seat"],
  lungmen_diner: ["seat"],
} satisfies Record<string, StaminaActivity[]>;

export const rhodesIslandPlugin: PluginDef = definePlugin({
  id: "rhodes_island",
  requires: [worldPlugin],
  contributions: [
    contribute(PLAYER_START, "rhodes_island.start", { name: "博士", startRoom: "dorm" }),
    ...Array.from(rooms.values(), (room) => contribute(ROOMS, `rhodes_island.${room.id}`, room)),
    ...Object.entries(facilities).map(([roomId, activities]) =>
      contribute(STAMINA_ROOMS, `rhodes_island.${roomId}`, { roomId, activities }),
    ),
    contribute(CHARACTERS, "rhodes_island.amiya", {
      id: "amiya",
      name: "阿米娅",
      startRoom: "canteen",
    }),
    contribute(CHARACTERS, "rhodes_island.kaltsit", {
      id: "kaltsit",
      name: "凯尔希",
      startRoom: "office",
    }),
    contribute(END_FOLLOW_ON, "stamina.sleep", true),
    contribute(SCHEDULES, "rhodes_island.amiya", {
      characterId: "amiya",
      days: [amiyaDay(false), amiyaDay(true)],
    }),
    contribute(SCHEDULES, "rhodes_island.kaltsit", {
      characterId: "kaltsit",
      days: [kaltsitDay(false), kaltsitDay(true)],
    }),
    ...kojo,
    ...Object.entries(events).map(([id, event]) => contribute(STORY_EVENTS, id, event)),
  ],
});

export default rhodesIslandPlugin;
