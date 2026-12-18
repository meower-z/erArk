export const rooms = {
  dorm: { name: "博士宿舍", exits: ["corridor"] },
  corridor: { name: "罗德岛走廊", exits: ["dorm", "office", "canteen"] },
  office: { name: "博士办公室", exits: ["corridor"] },
  canteen: { name: "罗德岛食堂", exits: ["corridor"] },
} as const;
