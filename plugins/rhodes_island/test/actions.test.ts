import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { STAMINA_ROOMS } from "@erark/plugin-stamina";
import { chooseKojo, DIALOGUES, resolveKojoCatalog, talkPlugin } from "@erark/plugin-talk";
import { locationOf, resolveWorld, worldPlugin } from "@erark/plugin-world";
import { createSession, INSTRUCTIONS } from "@erark/session";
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

const SHARED_KOJO_ACTIVITIES = new Set(["photography", "play_arcade_game", "play_house"]);

test("rhodes_island maps all eight action venues to their exact legacy activities without leakage", () => {
  const assembly = assemble([worldPlugin, rhodesIslandPlugin]);
  const world = resolveWorld(assembly);
  const byRoom = new Map(assembly.entries(STAMINA_ROOMS).map(([, def]) => [def.roomId, def.activities]));
  const targetActivities = new Set(Object.values(EXPECTED_ROOMS));

  for (const [roomId, activity] of Object.entries(EXPECTED_ROOMS)) {
    assert.ok(world.rooms.has(roomId), `missing room ${roomId}`);
    const activities = byRoom.get(roomId)?.filter((item) => item !== "seat");
    assert.deepEqual(activities, [activity], `wrong activities for ${roomId}`);
  }

  for (const [roomId, activities] of byRoom) {
    if (roomId in EXPECTED_ROOMS) continue;
    for (const item of activities) {
      const kind = typeof item === "string" ? item : item.kind;
      assert.equal(targetActivities.has(kind), false, `unexpected ${kind} in ${roomId}`);
    }
  }
});

test("rhodes_island aligns venue kojo perspectives and preserves Amiya and Kal'tsit reactions across all seven activities", () => {
  const checked = new Set<string>();
  const probe = definePlugin({
    id: "actions_kojo_probe",
    requires: [worldPlugin, talkPlugin],
    contributions: [
      contribute(INSTRUCTIONS, "actions_kojo_probe.check", (r, asm) => {
        const room = locationOf(r, r.playerId);
        const activity = EXPECTED_ROOMS[room];
        if (!activity || checked.has(room)) return [];
        const action = `stamina.${activity}`;
        assert.equal(chooseKojo(r, asm, { action }), undefined, `unexpected solo kojo for ${action}`);
        if (SHARED_KOJO_ACTIVITIES.has(activity)) {
          for (const characterId of ["amiya", "kaltsit"] as const) {
            const entry = chooseKojo(r, asm, { action, target: characterId, together: true });
            assert.ok(entry, `missing shared kojo for ${characterId} on ${action} in ${room}`);
            if (characterId === "amiya") {
              assert.equal(entry.adultOnly ?? false, false, `Amiya matched adultOnly entry ${entry.id}`);
            }
          }
        } else {
          for (const characterId of ["amiya", "kaltsit"] as const) {
            assert.equal(
              chooseKojo(r, asm, { action, target: characterId, together: true }),
              undefined,
              `player ${action} must not match single-actor or sys_1 kojo`,
            );
            if (activity === "rehearse_dance") {
              const npcEntry = chooseKojo(r, asm, { action, target: characterId, perspective: "npc" });
              assert.ok(npcEntry, `missing npc kojo for ${action}`);
            }
          }
        }
        checked.add(room);
        return [];
      }),
    ],
  });
  const assembly = assemble([worldPlugin, rhodesIslandPlugin, talkPlugin, probe]);
  const catalog = resolveKojoCatalog(assembly);
  for (const activity of [...SHARED_KOJO_ACTIVITIES, "rehearse_dance"]) {
    assert.ok((catalog.byAction.get(`stamina.${activity}`)?.length ?? 0) > 0, `missing kojo for stamina.${activity}`);
  }
  const dialogues = assembly.entries(DIALOGUES).map(([, entry]) => entry);
  for (const characterId of ["amiya", "kaltsit"] as const) {
    for (const [room, activity] of Object.entries(EXPECTED_ROOMS)) {
      assert.ok(
        dialogues.some(
          (d) =>
            d.characterId === characterId &&
            d.action === `stamina.${activity}` &&
            d.together === true &&
            (!d.rooms || d.rooms.includes(room)),
        ),
        `missing dialogue reaction for ${characterId} on stamina.${activity} in ${room}`,
      );
    }
  }
  const session = createSession({ assembly });
  const world = resolveWorld(assembly);
  for (const room of Object.keys(EXPECTED_ROOMS)) {
    while (true) {
      const here = (session.snapshot.views["world.scene"] as { roomId: string }).roomId;
      const step = world.moveToward(here, room);
      const args = step?.args;
      if (!args || typeof args !== "object" || !("to" in args) || typeof args.to !== "string") break;
      const res = session.handle({ t: "act", rev: session.snapshot.rev, choice: `world.move.${args.to}` });
      assert.equal(res.status, 200);
    }
  }
  assert.deepEqual([...checked].sort(), Object.keys(EXPECTED_ROOMS).sort());
});
