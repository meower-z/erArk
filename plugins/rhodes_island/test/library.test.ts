import assert from "node:assert/strict";
import test from "node:test";
import { assemble } from "@erark/base";
import { favorabilityPlugin } from "@erark/plugin-favorability";
import { followChoiceId, schedulePlugin } from "@erark/plugin-schedule";
import { STAMINA_ROOMS, staminaPlugin } from "@erark/plugin-stamina";
import { borrowChoiceId, readPickChoiceId } from "@erark/plugin-stamina/shared";
import { DIALOGUES, talkPlugin } from "@erark/plugin-talk";
import { resolveWorld, SCENE_VIEW, type SceneView, worldPlugin } from "@erark/plugin-world";
import { createSession } from "@erark/session";
import { catastropheGuide, libraryBooks } from "../books.ts";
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

test("shared reading of borrowed books in a seated room renders Amiya original kojo with the chosen book title", () => {
  const assembly = assemble([
    ...(staminaPlugin.requires ?? []),
    favorabilityPlugin,
    staminaPlugin,
    schedulePlugin,
    talkPlugin,
    rhodesIslandPlugin,
  ]);
  const world = resolveWorld(assembly);
  const session = createSession({ assembly });

  function act(choice: string) {
    const res = session.handle({ t: "act", rev: session.snapshot.rev, choice });
    assert.equal(res.status, 200, choice);
    return res;
  }

  function walkTo(roomId: string) {
    while (true) {
      const here = (session.snapshot.views[SCENE_VIEW.id] as SceneView).roomId;
      if (here === roomId) break;
      const step = world.moveToward(here, roomId);
      const args = step?.args;
      assert.ok(args && typeof args === "object" && "to" in args && typeof args.to === "string");
      act(`world.move.${args.to}`);
    }
  }

  function readAndCollectAmiyaKojo(bookId: string, turns: number) {
    const lines: string[] = [];
    for (let i = 0; i < turns; i++) {
      const res = act(readPickChoiceId(bookId, "amiya"));
      const reaction = res.frame.packets.find(
        (p) => p.kind === "story" && p.facts.action === "stamina.read" && p.facts.target === "amiya" && !p.notice,
      );
      assert.ok(reaction?.kind === "story" && reaction.story && reaction.story.length > 0, `turn ${i}`);
      lines.push(reaction.story.map((piece) => piece.text).join("\n"));
    }
    assert.equal(session.crashed, false);
    return lines;
  }

  walkTo("library");
  act(borrowChoiceId(journal.id));
  act(borrowChoiceId(catastropheGuide.id));
  walkTo("canteen");
  act(followChoiceId("amiya"));
  walkTo("dorm");

  const guideLines = readAndCollectAmiyaKojo(catastropheGuide.id, 3);
  assert.ok(guideLines.some((text) => text.includes(catastropheGuide.title)));
  for (const text of guideLines) {
    assert.doesNotMatch(text, /\{BookName\}|undefined/);
    assert.equal(text.includes(journal.title), false);
  }

  const journalLines = readAndCollectAmiyaKojo(journal.id, 3);
  assert.ok(journalLines.some((text) => text.includes(journal.title)));
  for (const text of journalLines) {
    assert.doesNotMatch(text, /\{BookName\}|undefined/);
    assert.equal(text.includes(catastropheGuide.title), false);
  }
});
