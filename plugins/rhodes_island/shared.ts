import type { RoomDef } from "@erark/plugin-world/shared";

interface Region {
  readonly key: string;
  readonly name: string;
  readonly rooms: readonly (RoomDef & { readonly image?: string })[];
  readonly closed: readonly string[];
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
    closed: ["弹射口", "停机坪", "桅杆"],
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
    closed: ["会议室", "女士洗手间", "男士洗手间"],
  },
  { key: "visitors", name: "访客区", rooms: [], closed: [] },
  { key: "trade", name: "贸易区", rooms: [], closed: [] },
  { key: "civil", name: "文职区", rooms: [], closed: [] },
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
    closed: ["图书馆办公室", "藏品馆", "影像厅", "女士洗手间", "男士洗手间"],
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
    closed: ["香熏治疗室", "莱娜的憩所", "工具间", "药田", "磐蟹养殖场", "小树林", "女士洗手间", "男士洗手间"],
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
    closed: [
      "取餐区",
      "“再来一杯”酒吧",
      "魂灵秘会",
      "大水坑快活体验屋",
      "糖果仙子宴会厅",
      "摄影爱好者影棚",
      "卡西米尔直播间",
      "现代音乐排练室",
      "夕照区印象音乐室",
      "走廊C",
      "萨米印象",
      "愚人号会客室",
      "红松骑士团休息室",
      "萨卡兹佣兵休息室",
      "拉特兰公证所休息室",
      "黑钢国际安全屋",
      "企鹅物流安全屋",
      "仿临光家客厅",
      "炎式厅堂",
      "龙门休息室",
      "近卫局休息室",
      "凝思庭",
      "兰赛拉尔宴会厅",
      "阿尔萨兰旅行营帐",
      "莱塔尼亚之夜",
      "伦蒂尼姆火车站台",
      "“叙拉古往事”",
      "男士洗手间",
      "女士洗手间",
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
    closed: [
      "住院部",
      "急诊室",
      "手术室",
      "门诊室",
      "注射室",
      "药房",
      "血库",
      "女士洗手间",
      "男士洗手间",
      "内走廊",
      "体检科",
      "更衣室",
    ],
  },
  { key: "education", name: "教育区", rooms: [], closed: [] },
  { key: "guard", name: "保卫科", rooms: [], closed: [] },
  { key: "research", name: "科研部", rooms: [], closed: [] },
  { key: "power", name: "动力区", rooms: [], closed: [] },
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
    closed: ["木桩房", "射击房", "模拟对战室", "更衣室", "淋浴", "游泳池", "女士洗手间", "男士洗手间"],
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
    closed: ["足浴区", "恒温热泵温泉", "多索雷斯私人水疗室", "蒸汽桑拿房", "秘密通道", "男士洗手间", "女士洗手间"],
  },
  { key: "exit", name: "罗德岛出口", rooms: [], closed: [] },
  { key: "hangar", name: "机库", rooms: [], closed: [] },
  { key: "engineering", name: "工程区", rooms: [], closed: [] },
  { key: "factory", name: "制造加工区", rooms: [], closed: [] },
  { key: "storage", name: "仓储区", rooms: [], closed: [] },
  { key: "cells", name: "关押区", rooms: [], closed: [] },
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
    closed: [
      "宿舍2区入口",
      "宿舍3区入口",
      "宿舍4区入口",
      "宿舍5区入口",
      "宿舍6区入口",
      "宿舍7区入口",
      "宿舍8区入口",
      "宿舍9区入口",
      "宿舍1区内走廊",
      "宿舍1区管理员房间",
    ],
  },
];

export const rooms = new Map(regions.flatMap((region) => region.rooms.map((room) => [room.id, room] as const)));
