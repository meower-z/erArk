import { contribute } from "@erark/base";
import { RELATION_PROFILES } from "@erark/plugin-talk";

export const intimateContent = [
  contribute(RELATION_PROFILES, "rhodes_island.player", {
    characterId: "player",
    adult: true,
    romanceEligible: true,
  }),
];
