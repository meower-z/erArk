import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import { FAVORABILITY_VIEW, favorabilityPlugin } from "@erark/plugin-favorability";
import { CHARACTERS, ROOMS, worldPlugin } from "@erark/plugin-world";
import { defineView } from "@erark/protocol";
import { ACTIONS, contributeView, createSession, DECIDE_NPC, type Session } from "@erark/session";
import {
  type Book,
  currentBookTitle,
  lastReadChapter,
  STAMINA_ROOMS,
  STAMINA_VIEW,
  type StaminaView,
  staminaPlugin,
} from "../index.ts";
import {
  BORROW_PANEL_COMMAND,
  borrowChoiceId,
  READ_PANEL_COMMAND,
  readPickChoiceId,
  returnChoiceId,
} from "../shared.ts";

const book = (id: string, title: string, chapters: Book["chapters"]): Book => ({
  kind: "read",
  id,
  title,
  chapters,
});

const BOOK_A = book("fixture.book_a", "《甲卷》", [
  ["开篇", "甲卷第一章正文"],
  ["续章", "甲卷第二章正文"],
]);
const BOOK_B = book("fixture.book_b", "《乙卷》", [
  ["起手", "乙卷第一章正文"],
  ["收束", "乙卷第二章正文"],
]);
const BOOK_C = book("fixture.book_c", "《丙卷》", [["单篇", "丙卷正文"]]);
const BOOK_D = book("fixture.book_d", "《丁卷》", [["补记", "丁卷正文"]]);

type LastChapterView = { readonly a: number; readonly b: number; readonly title: string };
const LAST_CHAPTER_VIEW = defineView<LastChapterView>("fixture.last_chapter");

function play({ leave = false } = {}) {
  const fixture = definePlugin({
    id: "fixture",
    contributions: [
      contributeView(LAST_CHAPTER_VIEW, (r, a) => ({
        a: lastReadChapter(r, a, BOOK_A.id) ?? -1,
        b: lastReadChapter(r, a, BOOK_B.id) ?? -1,
        title: currentBookTitle(r, a) ?? "",
      })),
      contribute(ROOMS, "fixture.library", {
        id: "library",
        name: "图书馆",
        exits: [
          ["corridor", 5],
          ["study", 5],
        ],
      }),
      contribute(ROOMS, "fixture.corridor", {
        id: "corridor",
        name: "走廊",
        exits: [
          ["library", 5],
          ["study", 5],
        ],
      }),
      contribute(ROOMS, "fixture.study", {
        id: "study",
        name: "书房",
        exits: [
          ["corridor", 5],
          ["library", 5],
        ],
      }),
      contribute(STAMINA_ROOMS, "fixture.library", {
        roomId: "library",
        activities: [{ kind: "library", books: [BOOK_A, BOOK_B, BOOK_C, BOOK_D] }],
      }),
      contribute(STAMINA_ROOMS, "fixture.study", {
        roomId: "study",
        activities: ["seat", "sleep"],
      }),
      contribute(CHARACTERS, "fixture.ally", { id: "ally", name: "同伴", startRoom: "study" }),
      contribute(ACTIONS, "fixture.pause", { duration: () => 5, end: () => {} }),
      contribute(DECIDE_NPC, "fixture.leave", (r, actor) => {
        if (!leave || actor !== "ally" || r.clock >= 20) return null;
        if (r.clock < 10) return { action: "fixture.pause" };
        return { action: "world.move", args: { to: r.clock === 10 ? "corridor" : "study" } };
      }),
    ],
  });
  const slots = new Map<string, string>();
  const assembly = assemble([worldPlugin, dayCyclePlugin, favorabilityPlugin, staminaPlugin, fixture]);
  const session = createSession({
    assembly,
    saveStorage: {
      read: (slot) => slots.get(slot) ?? null,
      write: (slot, content) => void slots.set(slot, content),
      delete: (slot) => slots.delete(slot),
    },
  });
  assert.equal(session.handle({ t: "new_game" }).status, 200);
  return { session, slots, assembly };
}

function act(session: Session, choice: string) {
  const result = session.handle({ t: "act", rev: session.snapshot.rev, choice });
  assert.equal(result.status, 200, choice);
  return JSON.stringify(result.frame.packets);
}

function choiceIds(session: Session) {
  return new Set(session.snapshot.choices.map((c) => c.id));
}

test("library borrowing enforces a 3-book limit, allows returning, and only works in the library", () => {
  const { session } = play();
  assert.ok(choiceIds(session).has(BORROW_PANEL_COMMAND));
  assert.equal(session.snapshot.choices.find((c) => c.id === BORROW_PANEL_COMMAND)?.label, "借阅书籍");

  const panel = act(session, BORROW_PANEL_COMMAND);
  assert.match(panel, /已借 0\/3 本/);
  assert.match(panel, /《甲卷》.*未读（共2章）/);
  assert.equal(session.snapshot.now, 0);

  assert.match(act(session, borrowChoiceId(BOOK_A.id)), /已借阅《甲卷》.*1\/3/);
  assert.match(act(session, borrowChoiceId(BOOK_B.id)), /已借阅《乙卷》.*2\/3/);
  assert.match(act(session, borrowChoiceId(BOOK_C.id)), /已借阅《丙卷》.*3\/3.*上限/);
  assert.equal(choiceIds(session).has(borrowChoiceId(BOOK_D.id)), false);
  assert.equal(session.handle({ t: "act", rev: session.snapshot.rev, choice: borrowChoiceId(BOOK_D.id) }).status, 409);

  assert.match(act(session, returnChoiceId(BOOK_B.id)), /已归还《乙卷》.*2\/3/);
  assert.ok(choiceIds(session).has(borrowChoiceId(BOOK_D.id)));
  assert.match(act(session, borrowChoiceId(BOOK_D.id)), /已借阅《丁卷》.*3\/3/);

  act(session, "world.move.corridor");
  assert.equal(choiceIds(session).has(BORROW_PANEL_COMMAND), false);
  assert.equal(choiceIds(session).has(returnChoiceId(BOOK_A.id)), false);
  assert.equal(choiceIds(session).has("stamina.read"), false);
  assert.equal(choiceIds(session).has(READ_PANEL_COMMAND), false);
});

test("borrowed books can be read in seated rooms with independent per-book progress preserved across return and saves", () => {
  const { session } = play();
  // Direct in-library read works with zero borrowed books.
  assert.ok(choiceIds(session).has("stamina.read"));
  assert.equal(choiceIds(session).has(READ_PANEL_COMMAND), false);
  assert.match(act(session, "stamina.read"), /甲卷第一章正文/);

  // Outside the library with zero borrowed books, reading is hidden even in seated rooms.
  act(session, "world.move.study");
  assert.equal(choiceIds(session).has("stamina.read"), false);
  assert.equal(choiceIds(session).has(READ_PANEL_COMMAND), false);

  // Borrow one non-default book: seated room offers direct 1-click reading, corridor hides it.
  act(session, "world.move.library");
  act(session, borrowChoiceId(BOOK_B.id));
  // Inside library, holding B plus in-library default A shows the multi-book picker.
  assert.ok(choiceIds(session).has(READ_PANEL_COMMAND));
  assert.match(act(session, READ_PANEL_COMMAND), /《乙卷》.*《甲卷》（馆内阅览）/);

  act(session, "world.move.corridor");
  assert.equal(choiceIds(session).has("stamina.read"), false);
  assert.equal(choiceIds(session).has(READ_PANEL_COMMAND), false);

  act(session, "world.move.study");
  assert.ok(choiceIds(session).has("stamina.read"));
  assert.ok(choiceIds(session).has("stamina.read.ally"));
  assert.equal(choiceIds(session).has(READ_PANEL_COMMAND), false);
  assert.match(act(session, "stamina.read.ally"), /乙卷第一章正文/);
  assert.equal((session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>).ally, 1);

  // Borrow a second book and use the multi-book picker in the seated room.
  act(session, "world.move.library");
  act(session, borrowChoiceId(BOOK_C.id));
  act(session, "world.move.study");
  assert.ok(choiceIds(session).has(READ_PANEL_COMMAND));
  assert.ok(choiceIds(session).has(`${READ_PANEL_COMMAND}.ally`));
  const picker = act(session, `${READ_PANEL_COMMAND}.ally`);
  assert.match(picker, /和同伴一起读的书/);
  assert.match(picker, /《乙卷》 — 阅读进度 1\/2/);
  assert.match(picker, /《丙卷》 — 未读（共1章）/);
  assert.match(act(session, readPickChoiceId(BOOK_C.id, "ally")), /丙卷正文.*已读完（1\/1）/);
  // Reading recovers energy (+4 when not hungry) and advances 30 minutes.
  assert.ok((session.snapshot.views[STAMINA_VIEW.id] as StaminaView).energy > 0);

  // Save, advance BOOK_B, return BOOK_B, re-borrow BOOK_B, and verify progress persists.
  assert.equal(session.handle({ t: "save", slot: "slot-1" }).status, 200);
  assert.match(act(session, readPickChoiceId(BOOK_B.id)), /乙卷第二章正文.*已读完（2\/2）/);
  act(session, "world.move.library");
  act(session, returnChoiceId(BOOK_B.id));
  assert.match(act(session, BORROW_PANEL_COMMAND), /《乙卷》 — 已读完（2\/2）/);
  act(session, borrowChoiceId(BOOK_B.id));
  act(session, "world.move.study");
  assert.match(act(session, readPickChoiceId(BOOK_B.id)), /重读《乙卷》· 第1章 起手/);

  // Reloading restores borrowed list and per-book chapter counts prior to finishing BOOK_B.
  assert.equal(session.handle({ t: "load", slot: "slot-1" }).status, 200);
  assert.match(act(session, readPickChoiceId(BOOK_B.id)), /乙卷第二章正文.*已读完（2\/2）/);

  // Returning BOOK_B and BOOK_C leaves zero borrowed books; library direct read resumes BOOK_A chapter 2.
  act(session, "world.move.library");
  act(session, returnChoiceId(BOOK_B.id));
  act(session, returnChoiceId(BOOK_C.id));
  assert.match(act(session, "stamina.read"), /甲卷第二章正文.*已读完（2\/2）/);
});

test("companion departure mid-read from the book picker withholds favor and reports the interruption", () => {
  const { session } = play({ leave: true });
  act(session, borrowChoiceId(BOOK_B.id));
  act(session, borrowChoiceId(BOOK_C.id));
  act(session, "world.move.study");
  const out = act(session, readPickChoiceId(BOOK_C.id, "ally"));
  assert.match(out, /同伴中途按日程先离开了/);
  assert.match(out, /丙卷正文/);
  assert.equal((session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>).ally, 0);
});

test("old saves missing borrowed_books and last_read_book load cleanly and preserve direct library reading", () => {
  const { session, slots } = play();
  const chapters = () => session.snapshot.views[LAST_CHAPTER_VIEW.id] as LastChapterView;
  assert.equal(chapters().title, BOOK_A.title);
  // Read chapter 1 of BOOK_A, save, then strip the new fields to simulate a pre-library save.
  act(session, "stamina.read");
  assert.equal(session.handle({ t: "save", slot: "slot-1" }).status, 200);
  const raw = JSON.parse(slots.get("slot-1") ?? "{}") as {
    state: { globals: Record<string, unknown>; globalMaps: Record<string, unknown> };
  };
  assert.equal(raw.state.globals["stamina.last_read_book"], BOOK_A.id);
  delete raw.state.globals["stamina.borrowed_books"];
  delete raw.state.globals["stamina.last_read_book"];
  slots.set("slot-1", JSON.stringify(raw));

  assert.equal(session.handle({ t: "load", slot: "slot-1" }).status, 200);
  assert.deepEqual(chapters(), { a: 0, b: -1, title: BOOK_A.title });
  assert.match(act(session, "stamina.read"), /甲卷第二章正文/);
  assert.deepEqual(chapters(), { a: 1, b: -1, title: BOOK_A.title });

  // Borrowing and reading another book switches lastReadChapter and currentBookTitle cleanly.
  act(session, borrowChoiceId(BOOK_B.id));
  act(session, readPickChoiceId(BOOK_B.id));
  assert.deepEqual(chapters(), { a: -1, b: 0, title: BOOK_B.title });
});

test("currentBookTitle tracks the actual borrowed book read in seated rooms and omits titles when stamina is off", () => {
  const { session } = play();
  const title = () => (session.snapshot.views[LAST_CHAPTER_VIEW.id] as LastChapterView).title;
  assert.equal(title(), BOOK_A.title);

  act(session, "world.move.study");
  assert.equal(title(), "");

  act(session, "world.move.library");
  act(session, borrowChoiceId(BOOK_B.id));
  act(session, borrowChoiceId(BOOK_C.id));
  act(session, "world.move.study");
  act(session, readPickChoiceId(BOOK_B.id));
  assert.equal(title(), BOOK_B.title);
  act(session, readPickChoiceId(BOOK_C.id));
  assert.equal(title(), BOOK_C.title);

  act(session, "world.move.library");
  act(session, readPickChoiceId(BOOK_B.id));
  assert.equal(title(), BOOK_B.title);

  const TITLE_ONLY = defineView<string>("no_stamina_probe.title_only");
  const withoutStamina = createSession({
    assembly: assemble([
      worldPlugin,
      definePlugin({
        id: "no_stamina_probe",
        contributions: [contributeView(TITLE_ONLY, (r, a) => currentBookTitle(r, a) ?? "")],
      }),
    ]),
  });
  assert.equal(withoutStamina.snapshot.views[TITLE_ONLY.id], "");
});
