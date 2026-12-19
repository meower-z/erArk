import { contribute } from "@erark/base";
import { SCHEDULE_PAUSES } from "@erark/plugin-schedule";
import {
  DIALOGUES,
  type DialogueEntry,
  EMBRACE_ACTION,
  GIVE_GIFT_ACTION,
  HAND_IN_HAND_ACTION,
  KISS_ACTION,
  MASSAGE_ACTION,
  RELATION_PROFILES,
  RELATION_ROOMS,
  type RoomPrivacy,
  STROKE_ACTION,
  takingSpace,
  talkPlugin,
} from "@erark/plugin-talk";

type CharacterId = "amiya" | "kaltsit";

function speechLine(
  characterId: CharacterId,
  key: string,
  conditions: Omit<DialogueEntry, "characterId" | "pieces">,
  text: string,
  speech: string,
) {
  const speaker = characterId === "amiya" ? "阿米娅" : "凯尔希";
  return contribute(DIALOGUES, `rhodes_island.${characterId}.${key}`, {
    ...conditions,
    characterId,
    pieces: [
      { kind: "text", text },
      { kind: "speech", speaker, text: speech },
    ],
  });
}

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
  speechLine(
    "amiya",
    "gift.accept",
    { action: GIVE_GIFT_ACTION, outcome: "accept" },
    "阿米娅接过温热的茶包和精致的贴纸，眼睛顿时亮了起来。",
    "哇，正好是我一直在找的款式！谢谢博士，我会好好收进日程本里的！",
  ),
  speechLine(
    "kaltsit",
    "gift.accept",
    { action: GIVE_GIFT_ACTION, outcome: "accept" },
    "凯尔希端详片刻你递上的咖啡豆，神色略微缓和，将它收入随身文件袋中。",
    "烘焙度很合我平时值班的习惯。你有心了，博士。",
  ),
  speechLine(
    "kaltsit",
    "gift.accept.lover",
    { action: GIVE_GIFT_ACTION, outcome: "accept", stages: ["lover"] },
    "凯尔希接过咖啡豆，指尖不经意擦过你的掌心，眼底浮起一抹难得的暖意。",
    "每次你总能挑到我正好缺的那一样。晚上有空的话，一起煮一壶吧。",
  ),
  speechLine(
    "kaltsit",
    "stroke.refuse",
    { action: STROKE_ACTION, outcome: "refuse" },
    "凯尔希不动声色地退开半步，冷静地避开了你的触碰。",
    "注意场合与分寸，博士。现在不合适。",
  ),
  speechLine(
    "kaltsit",
    "stroke.leave",
    { action: STROKE_ACTION, outcome: "leave" },
    "凯尔希眉峰一蹙，利落地拨开你的手，合上文件夹转身走向门外。",
    "我说过现在没有心情。失陪了。",
  ),
  speechLine(
    "kaltsit",
    "massage.refuse",
    { action: MASSAGE_ACTION, outcome: "refuse" },
    "凯尔希微微侧身，神色克制地摇了摇头。",
    "不必费心了，博士。我想自己歇一会儿。",
  ),
  speechLine(
    "kaltsit",
    "hand_in_hand.refuse",
    { action: HAND_IN_HAND_ACTION, outcome: "refuse" },
    "凯尔希低头看了眼你的手，克制地向后收回了自己的指尖。",
    "博士，手就不必牵了。陪我说说话吧。",
  ),
  speechLine(
    "kaltsit",
    "hand_in_hand.leave",
    { action: HAND_IN_HAND_ACTION, outcome: "leave" },
    "凯尔希干脆利落地抽回手，冷冷看了你一眼后径直推门离去。",
    "到此为止，博士。我还有事要处理。",
  ),
  speechLine(
    "kaltsit",
    "embrace.refuse",
    { action: EMBRACE_ACTION, outcome: "refuse" },
    "凯尔希抬手轻抵住你的肩膀，神情平静却不容置疑。",
    "先别抱我，博士。给我一点空间。",
  ),
  speechLine(
    "kaltsit",
    "embrace.leave",
    { action: EMBRACE_ACTION, outcome: "leave" },
    "凯尔希迅速推开你的手臂，神色微冷，毫不迟疑地离开了房间。",
    "在这种场合贸然靠近实在失礼。在你冷静下来之前，别跟着我。",
  ),
  speechLine(
    "kaltsit",
    "kiss.leave",
    { action: KISS_ACTION, outcome: "leave" },
    "凯尔希骤然偏头避开，眼神冷了下来，转身快步离开房间并带上了门。",
    "越界了，博士。在你想清楚尊重两个字怎么写之前，我不想再谈。",
  ),
];
