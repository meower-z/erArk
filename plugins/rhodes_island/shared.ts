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
          ["core_restroom", 1],
        ],
        image: "corridor",
      },
      { id: "office", name: "博士办公室", exits: [["corridor", 1]], door: "room", owner: "player", image: "office" },
      { id: "dorm", name: "博士房间", exits: [["corridor", 1]], door: "room", owner: "player", image: "dorm" },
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
      { id: "pantry", name: "茶水间", exits: [["command", 1]], door: "room" },
      { id: "lounge", name: "休息室", exits: [["command", 1]], door: "cubicle", image: "lounge" },
      { id: "core_restroom", name: "男士洗手间", exits: [["corridor", 1]], door: "cubicle" },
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
          ["admin_gate", 4],
        ],
        image: "upper",
      },
      {
        id: "library",
        name: "图书馆",
        exits: [
          ["library_gate", 1],
          ["library_restroom", 1],
        ],
      },
      { id: "library_restroom", name: "男士洗手间", exits: [["library", 1]], door: "cubicle" },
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
          ["admin_gate", 4],
        ],
        image: "upper",
      },
      {
        id: "garden_path",
        name: "过道",
        exits: [
          ["garden_gate", 1],
          ["greenhouse", 1],
          ["aromatherapy", 1],
          ["garden_restroom", 1],
        ],
        image: "garden",
      },
      { id: "greenhouse", name: "温室", exits: [["garden_path", 1]], door: "room", image: "greenhouse" },
      { id: "garden_restroom", name: "男士洗手间", exits: [["garden_path", 1]], door: "cubicle" },
      { id: "aromatherapy", name: "香熏治疗室", exits: [["garden_path", 1]], door: "cubicle", image: "lounge" },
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
          ["leisure_restroom", 1],
        ],
      },
      {
        id: "canteen",
        name: "食堂",
        exits: [
          ["hall_a", 1],
          ["kitchen", 1],
          ["pickup", 1],
          ["bar", 1],
        ],
        image: "canteen",
      },
      {
        id: "kitchen",
        name: "厨房",
        exits: [
          ["canteen", 1],
          ["pickup", 1],
        ],
        door: "room",
        image: "canteen",
      },
      {
        id: "hall_b",
        name: "走廊B",
        exits: [
          ["hall_a", 1],
          ["cinema", 1],
          ["games", 1],
          ["aquapit", 1],
          ["banquet", 1],
          ["photo_studio", 1],
          ["rehearsal", 1],
          ["sunset_music", 1],
          ["leisure_restroom", 1],
        ],
      },
      { id: "cinema", name: "多媒体室", exits: [["hall_b", 1]], door: "room" },
      { id: "games", name: "棋牌室", exits: [["hall_b", 1]], door: "room", image: "games" },
      {
        id: "pickup",
        name: "取餐区",
        exits: [
          ["canteen", 1],
          ["kitchen", 1],
        ],
        image: "canteen",
      },
      { id: "sunset_music", name: "夕照区印象音乐室", exits: [["hall_b", 1]], door: "room" },
      { id: "aquapit", name: "大水坑快活体验屋", exits: [["hall_b", 1]], door: "room" },
      { id: "photo_studio", name: "摄影爱好者影棚", exits: [["hall_b", 1]], door: "room" },
      { id: "rehearsal", name: "现代音乐排练室", exits: [["hall_b", 1]], door: "room" },
      {
        id: "leisure_restroom",
        name: "男士洗手间",
        exits: [
          ["hall_a", 1],
          ["hall_b", 1],
        ],
        door: "cubicle",
      },
      { id: "banquet", name: "糖果仙子宴会厅", exits: [["hall_b", 1]], door: "room", image: "lounge" },
      { id: "bar", name: "“再来一杯”酒吧", exits: [["canteen", 1]], image: "lounge" },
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
          ["education_gate", 4],
        ],
        image: "upper",
      },
      {
        id: "medical_hall",
        name: "外走廊",
        exits: [
          ["medical_gate", 1],
          ["medical_office", 1],
          ["medical_restroom", 1],
        ],
        image: "corridor",
      },
      { id: "medical_office", name: "办公室", exits: [["medical_hall", 1]], door: "room", image: "medical" },
      { id: "medical_restroom", name: "男士洗手间", exits: [["medical_hall", 1]], door: "cubicle" },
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
          ["admin_gate", 4],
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
          ["dummy_room", 1],
          ["shooting_range", 1],
          ["training_changing", 1],
        ],
        image: "corridor",
      },
      { id: "training_lounge", name: "休息室", exits: [["training_hall", 1]], door: "cubicle", image: "lounge" },
      {
        id: "gym",
        name: "健身区",
        exits: [
          ["training_hall", 1],
          ["training_restroom", 1],
        ],
        image: "gym",
      },
      { id: "shooting_range", name: "射击房", exits: [["training_hall", 1]], image: "gym" },
      {
        id: "training_changing",
        name: "更衣室",
        exits: [
          ["training_hall", 1],
          ["training_shower", 1],
        ],
      },
      { id: "dummy_room", name: "木桩房", exits: [["training_hall", 1]], image: "gym" },
      {
        id: "training_shower",
        name: "淋浴",
        exits: [
          ["training_changing", 1],
          ["pool", 1],
        ],
      },
      { id: "pool", name: "游泳池", exits: [["training_shower", 1]] },
      { id: "training_restroom", name: "男士洗手间", exits: [["gym", 1]], door: "cubicle" },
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
          ["bath_restroom", 1],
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
          ["hot_spring", 1],
        ],
      },
      {
        id: "bath_lounge",
        name: "浴场休息区",
        exits: [
          ["shower", 1],
          ["changing", 1],
          ["foot_bath", 1],
        ],
        door: "cubicle",
      },
      { id: "sauna", name: "蒸汽桑拿房", exits: [["hot_spring", 1]], door: "room", image: "lounge" },
      { id: "spa", name: "多索雷斯私人水疗室", exits: [["hot_spring", 1]], door: "room", image: "lounge" },
      {
        id: "hot_spring",
        name: "恒温热泵温泉",
        exits: [
          ["shower", 1],
          ["spa", 1],
          ["sauna", 1],
        ],
        image: "lounge",
      },
      { id: "bath_restroom", name: "男士洗手间", exits: [["bath_hall", 1]], door: "cubicle" },
      { id: "foot_bath", name: "足浴区", exits: [["bath_lounge", 1]], image: "lounge" },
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
  {
    key: "trade",
    name: "贸易区",
    rooms: [
      {
        id: "trade_gate",
        name: "贸易区入口",
        exits: [
          ["admin_gate", 4],
          ["plaza", 1],
        ],
        image: "upper",
      },
      {
        id: "shopping_street",
        name: "商店街",
        exits: [
          ["plaza", 1],
          ["columbia_hotel", 1],
          ["kjerag_inn", 1],
          ["arcade", 1],
          ["iberia_resort", 1],
          ["tribal_inn", 1],
          ["styling_studio", 1],
          ["hair_salon", 1],
        ],
      },
      {
        id: "plaza",
        name: "小广场",
        exits: [
          ["trade_gate", 1],
          ["food_street", 1],
          ["shopping_street", 1],
          ["trade_restroom", 1],
        ],
      },
      {
        id: "food_street",
        name: "美食街",
        exits: [
          ["plaza", 1],
          ["seven_cities", 1],
          ["cake_shop", 1],
          ["teahouse", 1],
          ["cafe", 1],
          ["healthy_diner", 1],
          ["lungmen_diner", 1],
          ["burger_shop", 1],
          ["pizzeria", 1],
        ],
      },
      { id: "seven_cities", name: "七城风情餐厅", exits: [["food_street", 1]], door: "room", image: "canteen" },
      {
        id: "iberia_resort",
        name: "伊比利亚度假村",
        exits: [["shopping_street", 1]],
        door: "cubicle",
        image: "lounge",
      },
      { id: "healthy_diner", name: "健康快餐店", exits: [["food_street", 1]], door: "room", image: "canteen" },
      { id: "arcade", name: "前卫街机厅", exits: [["shopping_street", 1]], door: "room", image: "games" },
      { id: "cafe", name: "哥伦比亚咖啡馆", exits: [["food_street", 1]], door: "room", image: "canteen" },
      { id: "columbia_hotel", name: "哥伦比亚酒店", exits: [["shopping_street", 1]], door: "cubicle", image: "lounge" },
      { id: "teahouse", name: "山城茶馆", exits: [["food_street", 1]], door: "room", image: "canteen" },
      { id: "pizzeria", name: "快捷连锁披萨店", exits: [["food_street", 1]], door: "room", image: "canteen" },
      { id: "hair_salon", name: "理发店", exits: [["shopping_street", 1]], door: "room" },
      { id: "cake_shop", name: "瓦莱丽蛋糕店", exits: [["food_street", 1]], door: "room", image: "canteen" },
      { id: "trade_restroom", name: "男士洗手间", exits: [["plaza", 1]], door: "cubicle" },
      { id: "burger_shop", name: "约翰老妈汉堡店", exits: [["food_street", 1]], door: "room", image: "canteen" },
      { id: "kjerag_inn", name: "谢拉格风情旅店", exits: [["shopping_street", 1]], door: "cubicle", image: "lounge" },
      { id: "styling_studio", name: "造型工作室", exits: [["shopping_street", 1]], door: "room" },
      { id: "tribal_inn", name: "部落风情旅舍", exits: [["shopping_street", 1]], door: "cubicle", image: "lounge" },
      { id: "lungmen_diner", name: "龙门食坊", exits: [["food_street", 1]], door: "room", image: "canteen" },
    ],
  },
  {
    key: "admin",
    name: "文职区",
    rooms: [
      {
        id: "admin_gate",
        name: "文职办公部入口",
        exits: [
          ["trade_gate", 4],
          ["library_gate", 4],
          ["garden_gate", 4],
          ["training_gate", 4],
          ["admin_hall", 2],
        ],
        door: "room",
        image: "upper",
      },
      {
        id: "admin_hall",
        name: "外走廊",
        exits: [
          ["admin_gate", 1],
          ["admin_restroom", 1],
        ],
      },
      { id: "admin_restroom", name: "男士洗手间", exits: [["admin_hall", 1]], door: "cubicle" },
    ],
  },
  {
    key: "education",
    name: "教育区",
    rooms: [
      {
        id: "education_gate",
        name: "教育区入口",
        exits: [
          ["medical_gate", 4],
          ["education_hall", 1],
        ],
        image: "upper",
      },
      {
        id: "education_hall",
        name: "走廊",
        exits: [
          ["education_gate", 1],
          ["education_restroom", 1],
          ["golden_games", 1],
        ],
      },
      { id: "golden_games", name: "黄澄澄游戏室", exits: [["education_hall", 1]], door: "room", image: "games" },
      { id: "education_restroom", name: "男士洗手间", exits: [["education_hall", 1]], door: "cubicle" },
    ],
  },
];

export const rooms = new Map(regions.flatMap((region) => region.rooms.map((room) => [room.id, room] as const)));
