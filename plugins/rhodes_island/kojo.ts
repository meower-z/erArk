import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { contribute } from "@erark/base";
import { DIALOGUES, KOJO_BANKS, KOJO_ROOM_TAGS, parseKojoJsonl } from "@erark/plugin-talk";
import { relationContent } from "./profiles.ts";

const ROOM_KOJO_TAGS: readonly (readonly [string, readonly string[]])[] = [
  ["office", ["in_dr_off", "in_office", "place_furniture_ge_1"]],
  ["dorm", ["in_dr_room", "in_dor", "place_furniture_ge_1"]],
  ["command", ["in_command_room"]],
  ["lounge", ["place_furniture_ge_1"]],
  ["canteen", ["in_din", "place_furniture_ge_1"]],
  ["kitchen", ["in_kitchen"]],
  ["pickup", ["in_take_food"]],
  ["deck", ["in_deck"]],
  ["deck_gate", ["in_deck"]],
  ["library", ["in_library", "in_library_zone", "place_furniture_ge_1"]],
  ["library_gate", ["in_library_zone"]],
  ["games", ["in_board_games_room", "place_furniture_ge_1"]],
  ["cinema", ["in_multimedia_room", "place_furniture_ge_1"]],
  ["gym", ["in_gym_room", "in_training_room"]],
  ["shooting_range", ["in_shoot_room", "in_training_room"]],
  ["dummy_room", ["in_fight_room", "in_training_room"]],
  ["pool", ["in_swimming_pool"]],
  ["training_lounge", ["place_furniture_ge_1"]],
  ["greenhouse", ["in_greenhouse"]],
  ["medical_office", ["in_medical_zone", "in_office"]],
  ["medical_hall", ["in_medical_zone", "in_corridor"]],
  ["medical_gate", ["in_medical_zone"]],
  ["corridor", ["in_corridor"]],
  ["hall_a", ["in_corridor"]],
  ["hall_b", ["in_corridor"]],
  ["training_hall", ["in_corridor"]],
  ["bath_hall", ["in_corridor"]],
  ["housing_hall", ["in_corridor"]],
  ["admin_hall", ["in_corridor"]],
  ["education_hall", ["in_corridor"]],
  ["shower", ["in_bathroom"]],
  ["training_shower", ["in_bathroom"]],
  ["hot_spring", ["in_onsen"]],
  ["sauna", ["in_sauna"]],
  ["spa", ["in_spa_room"]],
  ["foot_bath", ["in_foot_bath"]],
  ["changing", ["in_bathzone_locker_room", "in_locker_room"]],
  ["training_changing", ["in_training_locker_room", "in_locker_room"]],
  ["bath_lounge", ["in_bathzone_rest_room", "place_furniture_ge_1"]],
  ["bar", ["in_bar"]],
  ["banquet", ["in_fairy_banquet"]],
  ["photo_studio", ["in_photography_studio"]],
  ["aquapit", ["in_aquapit_experientorium"]],
  ["rehearsal", ["in_moden_music_room", "in_music_room"]],
  ["sunset_music", ["in_classic_music_room", "in_music_room"]],
  ["arcade", ["in_avant_garde_arcade"]],
  ["golden_games", ["in_golden_game_room"]],
  ["hair_salon", ["in_hair_salon"]],
  ["styling_studio", ["in_styling_studio"]],
  ["cake_shop", ["in_walyria_cake_shop"]],
  ["teahouse", ["in_teahouse"]],
  ["cafe", ["in_café"]],
  ["seven_cities", ["in_restaurant", "in_food_shop"]],
  ["lungmen_diner", ["in_restaurant", "in_food_shop"]],
  ["healthy_diner", ["in_restaurant", "in_food_shop"]],
  ["burger_shop", ["in_restaurant", "in_food_shop"]],
  ["pizzeria", ["in_restaurant", "in_food_shop"]],
  ["core_restroom", ["in_restroom"]],
  ["library_restroom", ["in_restroom"]],
  ["garden_restroom", ["in_restroom"]],
  ["leisure_restroom", ["in_restroom"]],
  ["medical_restroom", ["in_restroom"]],
  ["training_restroom", ["in_restroom"]],
  ["bath_restroom", ["in_restroom"]],
  ["trade_restroom", ["in_restroom"]],
  ["admin_restroom", ["in_restroom"]],
  ["education_restroom", ["in_restroom"]],
];

function loadKojoBanks() {
  const dir = join(import.meta.dirname, "kojo");
  const files = readdirSync(dir)
    .filter((name) => name.endsWith(".jsonl"))
    .sort();
  return files.map((file) => {
    const bankName = file.slice(0, -".jsonl".length);
    const id = `rhodes_island.kojo.${bankName}`;
    const entries = parseKojoJsonl(readFileSync(join(dir, file), "utf8"));
    return contribute(KOJO_BANKS, id, { id, entries });
  });
}

export const kojo = [
  ...relationContent,
  contribute(DIALOGUES, "rhodes_island.amiya.react.deck_walk", {
    characterId: "amiya",
    action: "stamina.deck_walk",
    together: true,
    pieces: [
      { kind: "text", text: "荒原上的风扬起阿米娅的发梢，她扶着栏杆望向远方。" },
      {
        kind: "speech",
        speaker: "阿米娅",
        text: "每次站到甲板上，都会觉得虽然前路还很长，但罗德岛一直在稳稳向前走呢。",
      },
    ],
  }),
  contribute(DIALOGUES, "rhodes_island.amiya.react.garden_walk", {
    characterId: "amiya",
    action: "stamina.garden_walk",
    together: true,
    pieces: [
      { kind: "text", text: "阿米娅在小径旁停下脚步，轻声细数新抽芽的绿植。" },
      { kind: "speech", speaker: "阿米娅", text: "疗养庭院总是这么安静。博士累了的时候，随时都可以来这里走走。" },
    ],
  }),
  ...ROOM_KOJO_TAGS.map(([roomId, tags]) =>
    contribute(KOJO_ROOM_TAGS, `rhodes_island.kojo_tags.${roomId}`, { roomId, tags }),
  ),
  ...loadKojoBanks(),
];
