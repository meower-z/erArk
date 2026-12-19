import type { RoomDef } from "@erark/plugin-world/shared";

interface Region {
  readonly key: string;
  readonly name: string;
  readonly rooms: readonly (RoomDef & { readonly image?: string })[];
}

export const regions: readonly Region[] = [
  {
    key: "deck",
    name: "甲板",
    rooms: [
      {
        id: "deck_gate",
        name: "甲板入口",
        exits: [
          ["deck", 1],
          ["leisure_gate", 4],
        ],
        image: "deck",
      },
      { id: "deck", name: "甲板", exits: [["deck_gate", 1]], image: "deck" },
    ],
  },
  {
    key: "core",
    name: "控制中枢",
    rooms: [
      {
        id: "core_gate",
        name: "控制中枢入口",
        exits: [
          ["corridor", 1],
          ["medical_gate", 4],
        ],
        image: "upper",
      },
      {
        id: "corridor",
        name: "走廊",
        exits: [
          ["core_gate", 1],
          ["dorm", 1],
          ["office", 1],
          ["command", 1],
        ],
        image: "corridor",
      },
      { id: "office", name: "博士办公室", exits: [["corridor", 1]], image: "office" },
      { id: "dorm", name: "博士房间", exits: [["corridor", 1]], image: "dorm" },
      {
        id: "command",
        name: "指挥室",
        exits: [
          ["corridor", 1],
          ["pantry", 1],
          ["lounge", 1],
        ],
        image: "command",
      },
      { id: "pantry", name: "茶水间", exits: [["command", 1]] },
      { id: "lounge", name: "休息室", exits: [["command", 1]], image: "lounge" },
    ],
  },
  {
    key: "library",
    name: "图书馆",
    rooms: [
      {
        id: "library_gate",
        name: "图书馆入口",
        exits: [
          ["library", 1],
          ["garden_gate", 4],
          ["training_gate", 4],
        ],
        image: "upper",
      },
      { id: "library", name: "图书馆", exits: [["library_gate", 1]] },
    ],
  },
  {
    key: "garden",
    name: "疗养庭院",
    rooms: [
      {
        id: "garden_gate",
        name: "疗养庭院入口",
        exits: [
          ["garden_path", 1],
          ["library_gate", 4],
          ["leisure_gate", 4],
          ["training_gate", 4],
        ],
        image: "upper",
      },
      {
        id: "garden_path",
        name: "过道",
        exits: [
          ["garden_gate", 1],
          ["greenhouse", 1],
        ],
        image: "garden",
      },
      { id: "greenhouse", name: "温室", exits: [["garden_path", 1]], image: "greenhouse" },
    ],
  },
  {
    key: "leisure",
    name: "生活娱乐区",
    rooms: [
      {
        id: "leisure_gate",
        name: "生活娱乐区入口",
        exits: [
          ["hall_a", 1],
          ["deck_gate", 4],
          ["bath_gate", 4],
          ["medical_gate", 4],
          ["garden_gate", 4],
          ["housing_gate", 4],
        ],
        image: "upper",
      },
      {
        id: "hall_a",
        name: "走廊A",
        exits: [
          ["leisure_gate", 1],
          ["hall_b", 1],
          ["canteen", 1],
        ],
      },
      {
        id: "canteen",
        name: "食堂",
        exits: [
          ["hall_a", 1],
          ["kitchen", 1],
        ],
        image: "canteen",
      },
      { id: "kitchen", name: "厨房", exits: [["canteen", 1]], image: "canteen" },
      {
        id: "hall_b",
        name: "走廊B",
        exits: [
          ["hall_a", 1],
          ["cinema", 1],
          ["games", 1],
        ],
      },
      { id: "cinema", name: "多媒体室", exits: [["hall_b", 1]] },
      { id: "games", name: "棋牌室", exits: [["hall_b", 1]], image: "games" },
    ],
  },
  {
    key: "medical",
    name: "医疗部",
    rooms: [
      {
        id: "medical_gate",
        name: "医疗部入口",
        exits: [
          ["medical_hall", 1],
          ["core_gate", 4],
          ["leisure_gate", 4],
          ["housing_gate", 4],
        ],
        image: "upper",
      },
      {
        id: "medical_hall",
        name: "外走廊",
        exits: [
          ["medical_gate", 1],
          ["medical_office", 1],
        ],
        image: "corridor",
      },
      { id: "medical_office", name: "办公室", exits: [["medical_hall", 1]], image: "medical" },
    ],
  },
  {
    key: "training",
    name: "训练场",
    rooms: [
      {
        id: "training_gate",
        name: "训练场入口",
        exits: [
          ["training_hall", 1],
          ["library_gate", 4],
          ["bath_gate", 4],
          ["garden_gate", 4],
        ],
        image: "lower",
      },
      {
        id: "training_hall",
        name: "走廊",
        exits: [
          ["training_gate", 1],
          ["gym", 1],
          ["training_lounge", 1],
        ],
        image: "corridor",
      },
      { id: "training_lounge", name: "休息室", exits: [["training_hall", 1]], image: "lounge" },
      { id: "gym", name: "健身区", exits: [["training_hall", 1]], image: "gym" },
    ],
  },
  {
    key: "baths",
    name: "大浴场",
    rooms: [
      {
        id: "bath_gate",
        name: "大浴场入口",
        exits: [
          ["bath_hall", 1],
          ["leisure_gate", 4],
          ["training_gate", 4],
        ],
        image: "lower",
      },
      {
        id: "bath_hall",
        name: "走廊",
        exits: [
          ["bath_gate", 1],
          ["changing", 1],
        ],
        image: "corridor",
      },
      {
        id: "changing",
        name: "更衣室",
        exits: [
          ["bath_hall", 1],
          ["shower", 1],
          ["bath_lounge", 1],
        ],
      },
      {
        id: "shower",
        name: "自动淋浴区",
        exits: [
          ["changing", 1],
          ["bath_lounge", 1],
        ],
      },
      {
        id: "bath_lounge",
        name: "浴场休息区",
        exits: [
          ["shower", 1],
          ["changing", 1],
        ],
      },
    ],
  },
  {
    key: "housing",
    name: "宿舍区",
    rooms: [
      {
        id: "housing_gate",
        name: "宿舍区入口",
        exits: [
          ["housing_one", 2],
          ["leisure_gate", 4],
          ["medical_gate", 4],
        ],
        image: "lower",
      },
      {
        id: "housing_one",
        name: "宿舍1区入口",
        exits: [
          ["housing_gate", 2],
          ["housing_hall", 1],
        ],
      },
      { id: "housing_hall", name: "宿舍1区外走廊", exits: [["housing_one", 1]], image: "corridor" },
    ],
  },
];

export const rooms = new Map(regions.flatMap((region) => region.rooms.map((room) => [room.id, room] as const)));
