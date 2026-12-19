import { contribute } from "@erark/base";
import { SCHEDULE_PAUSES } from "@erark/plugin-schedule";
import { RELATION_PROFILES, RELATION_ROOMS, type RoomPrivacy, takingSpace, talkPlugin } from "@erark/plugin-talk";

const ROOM_PRIVACY: readonly (readonly [string, RoomPrivacy])[] = [
  ["dorm", "private"],
  ["office", "private"],
  ["medical_office", "private"],
  ["lounge", "private"],
  ["bath_lounge", "private"],
  ["greenhouse", "private"],
  ["changing", "private"],
  ["shower", "private"],
  ["library", "quiet"],
  ["games", "quiet"],
  ["garden_path", "quiet"],
  ["deck", "quiet"],
  ["cinema", "quiet"],
  ["training_lounge", "quiet"],
  ["pantry", "quiet"],
  ["canteen", "public"],
  ["kitchen", "public"],
  ["corridor", "public"],
  ["command", "public"],
  ["gym", "public"],
  ["core_gate", "public"],
  ["deck_gate", "public"],
  ["library_gate", "public"],
  ["garden_gate", "public"],
  ["leisure_gate", "public"],
  ["hall_a", "public"],
  ["hall_b", "public"],
  ["medical_gate", "public"],
  ["medical_hall", "public"],
  ["training_gate", "public"],
  ["training_hall", "public"],
  ["bath_gate", "public"],
  ["bath_hall", "public"],
  ["housing_gate", "public"],
  ["housing_one", "public"],
  ["housing_hall", "public"],
];

export const relationContent = [
  contribute(SCHEDULE_PAUSES, "rhodes_island.space", (v, actor, assembly) =>
    assembly.plugins.includes(talkPlugin) && takingSpace(v, actor) ? "独处中" : undefined,
  ),
  contribute(RELATION_PROFILES, "rhodes_island.amiya", {
    characterId: "amiya",
    advId: 1,
    adult: false,
    romanceEligible: false,
    giftItem: "热茶与手账贴纸",
  }),
  contribute(RELATION_PROFILES, "rhodes_island.kaltsit", {
    characterId: "kaltsit",
    advId: 3,
    adult: true,
    romanceEligible: true,
    giftItem: "单品手冲咖啡豆",
  }),
  ...ROOM_PRIVACY.map(([roomId, privacy]) =>
    contribute(RELATION_ROOMS, `rhodes_island.room.${roomId}`, { roomId, privacy }),
  ),
];
