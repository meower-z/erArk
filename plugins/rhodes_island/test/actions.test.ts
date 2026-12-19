import assert from "node:assert/strict";
import test from "node:test";
import { assemble } from "@erark/base";
import { STAMINA_ROOMS } from "@erark/plugin-stamina";
import { DIALOGUES, talkPlugin } from "@erark/plugin-talk";
import { resolveWorld, worldPlugin } from "@erark/plugin-world";
import { rhodesIslandPlugin } from "../index.ts";

const EXPECTED_ROOMS: Record<string, string> = {
  dummy_room: "training",
  shooting_range: "training",
  pool: "swimming",
  photo_studio: "photography",
  aquapit: "play_water",
  banquet: "rehearse_dance",
  arcade: "play_arcade_game",
  golden_games: "play_house",
};

test("rhodes_island maps all eight action venues to their exact legacy activities without leakage", () => {
  const assembly = assemble([worldPlugin, rhodesIslandPlugin]);
  const world = resolveWorld(assembly);
  const byRoom = new Map(assembly.entries(STAMINA_ROOMS).map(([, def]) => [def.roomId, def.activities]));
  const targetActivities = new Set(Object.values(EXPECTED_ROOMS));

  for (const [roomId, activity] of Object.entries(EXPECTED_ROOMS)) {
    assert.ok(world.rooms.has(roomId), `missing room ${roomId}`);
    assert.deepEqual(byRoom.get(roomId), [activity], `wrong activities for ${roomId}`);
  }

  for (const [roomId, activities] of byRoom) {
    if (roomId in EXPECTED_ROOMS) continue;
    for (const item of activities) {
      const kind = typeof item === "string" ? item : item.kind;
      assert.equal(targetActivities.has(kind), false, `unexpected ${kind} in ${roomId}`);
    }
  }
});

test("rhodes_island registers shared kojo reactions for Amiya and Kal'tsit across all seven activities", () => {
  const assembly = assemble([worldPlugin, rhodesIslandPlugin, talkPlugin]);
  const entries = assembly.entries(DIALOGUES).map(([, entry]) => entry);
  const sharedActions = [
    "stamina.photography",
    "stamina.play_water",
    "stamina.rehearse_dance",
    "stamina.play_arcade_game",
    "stamina.swimming",
    "stamina.play_house",
  ];

  for (const characterId of ["amiya", "kaltsit"] as const) {
    for (const room of ["dummy_room", "shooting_range"] as const) {
      assert.ok(
        entries.some(
          (e) =>
            e.characterId === characterId &&
            e.action === "stamina.training" &&
            e.together === true &&
            e.rooms?.includes(room),
        ),
        `missing training reaction for ${characterId} in ${room}`,
      );
    }
    for (const action of sharedActions) {
      assert.ok(
        entries.some((e) => e.characterId === characterId && e.action === action && e.together === true),
        `missing reaction for ${characterId} on ${action}`,
      );
    }
  }
});
