import assert from "node:assert/strict";
import test from "node:test";
import { assemble } from "@erark/base";
import { STAMINA_ROOMS } from "@erark/plugin-stamina";
import { DIALOGUES, talkPlugin } from "@erark/plugin-talk";
import { resolveWorld, worldPlugin } from "@erark/plugin-world";
import { libraryBooks } from "../books.ts";
import { rhodesIslandPlugin } from "../index.ts";
import { journal } from "../journal.ts";

const EXPECTED_SEATED_ROOMS = new Set([
  "office",
  "dorm",
  "command",
  "pantry",
  "lounge",
  "library",
  "aromatherapy",
  "kitchen",
  "cinema",
  "games",
  "sunset_music",
  "aquapit",
  "photo_studio",
  "rehearsal",
  "banquet",
  "bar",
  "medical_office",
  "training_lounge",
  "bath_lounge",
  "seven_cities",
  "iberia_resort",
  "healthy_diner",
  "arcade",
  "cafe",
  "columbia_hotel",
  "teahouse",
  "pizzeria",
  "hair_salon",
  "cake_shop",
  "burger_shop",
  "kjerag_inn",
  "styling_studio",
  "tribal_inn",
  "lungmen_diner",
  "golden_games",
]);

test("rhodes_island registers the library catalog and matches legacy seated rooms (Have_Furniture >= 2)", () => {
  const assembly = assemble([worldPlugin, rhodesIslandPlugin]);
  const world = resolveWorld(assembly);
  const byRoom = new Map(assembly.entries(STAMINA_ROOMS).map(([, def]) => [def.roomId, def.activities]));
  const seated = new Set<string>();
  for (const [roomId, activities] of byRoom) {
    if (activities.some((a) => a === "seat" || (typeof a === "object" && a.kind === "library"))) {
      seated.add(roomId);
    }
  }
  assert.deepEqual(seated, EXPECTED_SEATED_ROOMS);
  for (const roomId of EXPECTED_SEATED_ROOMS) {
    assert.ok(world.rooms.has(roomId), `unknown seated room ${roomId}`);
  }
  const libraryEntry = byRoom
    .get("library")
    ?.find(
      (item): item is Extract<typeof item, { kind: "library" }> => typeof item === "object" && item.kind === "library",
    );
  assert.ok(libraryEntry, "library room must register a library shelf");
  assert.deepEqual(libraryEntry.books, libraryBooks);
  assert.equal(libraryEntry.books[0], journal);
  assert.equal(new Set(libraryEntry.books.map((book) => book.id)).size, libraryBooks.length);
  for (const book of libraryEntry.books) {
    assert.ok(book.chapters.length > 0, `${book.id} must have chapters`);
  }
});

test("existing shared reading kojo stays bound to the Rhodes Island journal", () => {
  const assembly = assemble([worldPlugin, rhodesIslandPlugin, talkPlugin]);
  const readDialogues = assembly
    .entries(DIALOGUES)
    .map(([, entry]) => entry)
    .filter((entry) => entry.action === "stamina.read");
  assert.equal(readDialogues.length, journal.chapters.length * 2);
  for (const entry of readDialogues) {
    assert.equal(entry.chapter?.bookId, journal.id);
    assert.equal(entry.together, true);
  }
});
