import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import { FAVORABILITY_VIEW, favorabilityPlugin } from "@erark/plugin-favorability";
import { CHARACTERS, ROOMS, worldPlugin } from "@erark/plugin-world";
import { ACTIONS, createSession, DECIDE_NPC, type Session } from "@erark/session";
import { STAMINA_ROOMS, STAMINA_VIEW, type StaminaView, staminaPlugin } from "../index.ts";

function play({ leave = false, favor = true } = {}) {
  const fixture = definePlugin({
    id: "fixture",
    contributions: [
      contribute(ROOMS, "fixture.room", { id: "room", name: "Room", exits: [["hall", 5]] }),
      contribute(ROOMS, "fixture.hall", { id: "hall", name: "Hall", exits: [["room", 5]] }),
      contribute(STAMINA_ROOMS, "fixture.room", {
        roomId: "room",
        activities: [
          {
            kind: "read",
            id: "fixture.book",
            title: "Book",
            chapters: [
              ["first", "page one"],
              ["last", "page two"],
            ],
          },
          "chess",
          "exercise",
          "deck_walk",
          "garden_walk",
          "movie",
          "rest",
          "sleep",
        ],
      }),
      ...["a", "b"].map((id) => contribute(CHARACTERS, `fixture.${id}`, { id, name: id, startRoom: "room" })),
      contribute(ACTIONS, "fixture.pause", { duration: () => 5, end: () => {} }),
      contribute(DECIDE_NPC, "fixture.leave", (r, actor) => {
        if (!leave || actor !== "a" || r.clock >= 15) return null;
        if (r.clock === 0) return { action: "fixture.pause" };
        return { action: "world.move", args: { to: r.clock === 5 ? "hall" : "room" } };
      }),
    ],
  });
  const assembly = assemble([
    worldPlugin,
    dayCyclePlugin,
    staminaPlugin,
    fixture,
    ...(favor ? [favorabilityPlugin] : []),
  ]);
  return createSession({ assembly });
}

function act(session: Session, choice: string) {
  const result = session.handle({ t: "act", rev: session.snapshot.rev, choice });
  assert.equal(result.status, 200, choice);
  return JSON.stringify(result.frame.packets);
}

function status(s: Session) {
  return s.snapshot.views[STAMINA_VIEW.id] as StaminaView;
}

test("reading advances one chapter at a time and a reread starts at the beginning", () => {
  const s = play({ favor: false });
  assert.match(act(s, "stamina.read.b"), /page one/);
  assert.equal(s.snapshot.now, 30);
  assert.equal(s.snapshot.choices.find((c) => c.id === "stamina.read")?.label, "读书");
  const last = act(s, "stamina.read");
  assert.match(last, /page two/);
  assert.match(last, /已读完（2\/2）/);
  assert.equal(s.snapshot.choices.find((c) => c.id === "stamina.read")?.label, "读书");
  assert.match(act(s, "stamina.read"), /重读Book.*page one/);
});

test("only the uninterrupted selected partner gains favor, once per day across activities", () => {
  const s = play({ leave: true });
  const first = act(s, "stamina.read.a");
  assert.match(first, /a中途.*独自/);
  assert.match(first, /page one/);
  const scores = () => s.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>;
  assert.deepEqual({ ...scores() }, { a: 0, b: 0 });
  act(s, "stamina.chess.b");
  act(s, "stamina.read.b");
  assert.deepEqual({ ...scores() }, { a: 0, b: 1 });
  act(s, "stamina.chess.a");
  for (let i = 0; i < 12; i++) act(s, "day_cycle.wait_1_hour");
  act(s, "stamina.sleep");
  act(s, "stamina.read.b");
  assert.deepEqual({ ...scores() }, { a: 1, b: 2 });
});

test("training costs stamina and raises its limit once per day, even across repeated workouts", () => {
  const s = play();
  act(s, "stamina.exercise");
  assert.equal(s.snapshot.now, 45);
  assert.equal(status(s).energy, 82);
  assert.equal(status(s).maxEnergy, 101);
  act(s, "stamina.exercise");
  assert.equal(status(s).maxEnergy, 101);
  for (let i = 0; i < 12; i++) {
    for (let j = 0; j < 4; j++) act(s, "stamina.movie");
    for (let j = 0; j < 4; j++) act(s, "day_cycle.wait_1_hour");
    act(s, "stamina.sleep");
    assert.equal(status(s).energy, status(s).maxEnergy);
    act(s, "stamina.exercise");
  }
  assert.equal(status(s).maxEnergy, 110);
});

test("walking and movies allow tired players to recover, with less rest when hungry", () => {
  const s = play();
  for (let i = 0; i < 8; i++) act(s, "day_cycle.wait_1_hour");
  for (let i = 0; i < 6; i++) act(s, "day_cycle.wait");
  assert.equal(status(s).energy, 0);
  assert.ok(!s.snapshot.choices.some((c) => c.id === "stamina.exercise"));
  act(s, "stamina.deck_walk");
  assert.equal(status(s).energy, 4);
  act(s, "stamina.garden_walk");
  assert.equal(status(s).energy, 8);
  act(s, "stamina.movie");
  assert.equal(s.snapshot.now, 670);
  assert.equal(status(s).energy, 28);
  act(s, "stamina.chess");
  assert.equal(status(s).energy, 31);
});
