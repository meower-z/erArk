import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import { FAVORABILITY_VIEW, favorabilityPlugin } from "@erark/plugin-favorability";
import { STAMINA_ROOMS, STAMINA_VIEW, type StaminaView, staminaPlugin } from "@erark/plugin-stamina";
import { CHARACTERS, locationOf, ROOMS, worldPlugin } from "@erark/plugin-world";
import { createSession, DECIDE_NPC, INSTRUCTIONS, type Session } from "@erark/session";
import {
  CONFESSION_ACTION,
  DIALOGUES,
  EMBRACE_ACTION,
  endHChoiceId,
  GIVE_GIFT_ACTION,
  H_WAIT_ACTION,
  HAND_IN_HAND_ACTION,
  hWaitChoiceId,
  INTIMATE_VIEW,
  INVITE_H_ACTION,
  type IntimateView,
  intimateStateOf,
  inviteHChoiceId,
  isInIntimateSession,
  isPlayerAdult,
  KISS_ACTION,
  RELATION_PROFILES,
  RELATION_ROOMS,
  STROKE_ACTION,
  TALK_ACTION,
  talkPlugin,
} from "../index.ts";

function makeFixture(playerAdult: boolean | "omit" = true) {
  const playerProfile =
    playerAdult === "omit"
      ? []
      : [
          contribute(RELATION_PROFILES, "fixture.profile.player", {
            characterId: "player",
            adult: playerAdult,
            romanceEligible: playerAdult,
          }),
        ];
  return definePlugin({
    id: "fixture",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "fixture.private_room", { id: "private_room", name: "私密室", exits: [["hall", 1]] }),
      contribute(ROOMS, "fixture.quiet_room", { id: "quiet_room", name: "静室", exits: [["hall", 1]] }),
      contribute(ROOMS, "fixture.hall", {
        id: "hall",
        name: "大厅",
        exits: [
          ["private_room", 1],
          ["quiet_room", 1],
        ],
      }),
      contribute(RELATION_ROOMS, "fixture.room.private", { roomId: "private_room", privacy: "private" }),
      contribute(RELATION_ROOMS, "fixture.room.quiet", { roomId: "quiet_room", privacy: "quiet" }),
      contribute(RELATION_ROOMS, "fixture.room.hall", { roomId: "hall", privacy: "public" }),
      contribute(CHARACTERS, "fixture.adult", { id: "adult", name: "成年恋人", startRoom: "private_room" }),
      contribute(CHARACTERS, "fixture.minor", { id: "minor", name: "未成年干员", startRoom: "hall" }),
      contribute(CHARACTERS, "fixture.undeclared", { id: "undeclared", name: "未声明干员", startRoom: "quiet_room" }),
      contribute(CHARACTERS, "fixture.non_romance", { id: "non_romance", name: "成年同事", startRoom: "private_room" }),
      ...playerProfile,
      contribute(RELATION_PROFILES, "fixture.profile.adult", {
        characterId: "adult",
        adult: true,
        romanceEligible: true,
      }),
      contribute(RELATION_PROFILES, "fixture.profile.minor", {
        characterId: "minor",
        adult: false,
        romanceEligible: false,
      }),
      contribute(RELATION_PROFILES, "fixture.profile.non_romance", {
        characterId: "non_romance",
        adult: true,
        romanceEligible: false,
      }),
      contribute(DIALOGUES, "fixture.adult.h_wait.1", {
        characterId: "adult",
        action: H_WAIT_ACTION,
        outcome: "accept",
        pieces: [{ kind: "speech", speaker: "成年恋人", text: "第一段温柔互动。" }],
      }),
      contribute(DIALOGUES, "fixture.adult.h_wait.2", {
        characterId: "adult",
        action: H_WAIT_ACTION,
        outcome: "accept",
        pieces: [{ kind: "speech", speaker: "成年恋人", text: "第二段温柔互动。" }],
      }),
    ],
  });
}

function makeSoloFixture(playerAdult: boolean | "omit" = true) {
  const playerProfile =
    playerAdult === "omit"
      ? []
      : [
          contribute(RELATION_PROFILES, "solo.profile.player", {
            characterId: "player",
            adult: playerAdult,
            romanceEligible: playerAdult,
          }),
        ];
  return definePlugin({
    id: "solo_fixture",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "solo.private_room", { id: "private_room", name: "私密室", exits: [["hall", 1]] }),
      contribute(ROOMS, "solo.hall", { id: "hall", name: "大厅", exits: [["private_room", 1]] }),
      contribute(RELATION_ROOMS, "solo.room.private", { roomId: "private_room", privacy: "private" }),
      contribute(RELATION_ROOMS, "solo.room.hall", { roomId: "hall", privacy: "public" }),
      contribute(STAMINA_ROOMS, "solo.stamina.private", { roomId: "private_room", activities: ["sleep", "rest"] }),
      contribute(CHARACTERS, "solo.adult", { id: "adult", name: "成年恋人", startRoom: "private_room" }),
      contribute(CHARACTERS, "solo.guest", { id: "guest", name: "来客", startRoom: "hall" }),
      ...playerProfile,
      contribute(RELATION_PROFILES, "solo.profile.adult", {
        characterId: "adult",
        adult: true,
        romanceEligible: true,
      }),
      contribute(RELATION_PROFILES, "solo.profile.guest", {
        characterId: "guest",
        adult: false,
        romanceEligible: false,
      }),
    ],
  });
}

function act(session: Session, choice: string) {
  const res = session.handle({ t: "act", rev: session.snapshot.rev, choice });
  assert.equal(res.status, 200, `expected 200 for ${choice}`);
  return res;
}

function ids(session: Session): string[] {
  return session.snapshot.choices.map((c) => c.id);
}

function intimateOf(session: Session): IntimateView {
  return session.snapshot.views[INTIMATE_VIEW.id] as IntimateView;
}

function favOf(session: Session, id: string): number {
  return (session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>)[id] ?? 0;
}

function becomeLover(session: Session, target = "adult") {
  for (let i = 0; i < 3; i++) act(session, `${TALK_ACTION}.${target}`);
  act(session, `${GIVE_GIFT_ACTION}.${target}`);
  act(session, `${STROKE_ACTION}.${target}`);
  act(session, `${HAND_IN_HAND_ACTION}.${target}`);
  act(session, `${EMBRACE_ACTION}.${target}`);
  act(session, `${KISS_ACTION}.${target}`);
  act(session, `${CONFESSION_ACTION}.${target}`);
}

test("strictly excludes undeclared or non-adult players and ineligible targets", () => {
  for (const playerAdult of ["omit", false] as const) {
    let playerOk: boolean | undefined;
    const probe = definePlugin({
      id: "probe",
      requires: [talkPlugin],
      contributions: [
        contribute(INSTRUCTIONS, "probe.read", (r, asm) => {
          playerOk = isPlayerAdult(r, asm);
          return [{ id: "forced.invite", label: "bad", action: INVITE_H_ACTION, args: { target: "adult" } }];
        }),
      ],
    });
    const assembly = assemble([worldPlugin, makeSoloFixture(playerAdult), favorabilityPlugin, talkPlugin, probe]);
    const session = createSession({ assembly });
    becomeLover(session);
    assert.equal(playerOk, false);
    assert.equal(ids(session).includes(inviteHChoiceId("adult")), false);
    assert.throws(() => session.handle({ t: "act", rev: session.snapshot.rev, choice: "forced.invite" }), /adult/);
    assert.equal(session.crashed, true);
  }

  for (const target of ["minor", "undeclared", "non_romance"] as const) {
    const forced = definePlugin({
      id: "forced_target",
      requires: [talkPlugin],
      contributions: [
        contribute(INSTRUCTIONS, "forced_target.try", () => [
          { id: "forced.invite", label: "bad", action: INVITE_H_ACTION, args: { target } },
        ]),
      ],
    });
    const assembly = assemble([worldPlugin, makeFixture(true), favorabilityPlugin, talkPlugin, forced]);
    const session = createSession({ assembly });
    if (target === "minor") act(session, "world.move.hall");
    if (target === "undeclared") {
      act(session, "world.move.hall");
      act(session, "world.move.quiet_room");
    }
    assert.equal(ids(session).includes(inviteHChoiceId(target)), false);
    assert.throws(
      () => session.handle({ t: "act", rev: session.snapshot.rev, choice: "forced.invite" }),
      /not eligible/,
    );
    assert.equal(session.crashed, true);
  }

  const nonLover = createSession({
    assembly: assemble([worldPlugin, makeSoloFixture(true), favorabilityPlugin, talkPlugin]),
  });
  for (let i = 0; i < 6; i++) act(nonLover, `${TALK_ACTION}.adult`);
  assert.equal(ids(nonLover).includes(inviteHChoiceId("adult")), false);
});

test("full consensual H cycle (5201 -> 6001 -> 6002) holds schedule, caps daily fav, and resumes routine cleanly", () => {
  let probeActive: boolean | undefined;
  let probeState: IntimateView | undefined;
  const routine = definePlugin({
    id: "routine_stub",
    requires: [worldPlugin],
    contributions: [
      contribute(DECIDE_NPC, "routine_stub.move", (r, actor) =>
        actor === "adult" && r.clock >= 80 && locationOf(r, actor) === "private_room"
          ? { action: "world.move", args: { to: "hall" } }
          : null,
      ),
    ],
  });
  const probe = definePlugin({
    id: "probe_h",
    requires: [talkPlugin],
    contributions: [
      contribute(INSTRUCTIONS, "probe_h.read", (r, asm) => {
        probeActive = isInIntimateSession(r, asm, "adult");
        probeState = intimateStateOf(r, asm);
        return [];
      }),
    ],
  });
  const assembly = assemble([
    worldPlugin,
    makeSoloFixture(true),
    favorabilityPlugin,
    dayCyclePlugin,
    staminaPlugin,
    talkPlugin,
    routine,
    probe,
  ]);
  const session = createSession({ assembly });
  becomeLover(session);
  assert.equal(probeActive, false);
  assert.ok(ids(session).includes(inviteHChoiceId("adult")));

  const favBefore = favOf(session, "adult");
  const energyBefore = (session.snapshot.views[STAMINA_VIEW.id] as StaminaView).energy;
  const invited = act(session, inviteHChoiceId("adult"));
  assert.match(JSON.stringify(invited.frame.packets), /只属于两人的亲密时光/);
  assert.equal(probeActive, true);
  assert.deepEqual(probeState, { partner: "adult", roomId: "private_room", steps: 0 });
  assert.equal(favOf(session, "adult"), favBefore + 1);
  assert.equal((session.snapshot.views[STAMINA_VIEW.id] as StaminaView).energy, energyBefore - 1);
  assert.equal(ids(session).includes(inviteHChoiceId("adult")), false);
  assert.ok(ids(session).includes(endHChoiceId("adult")));
  assert.equal(session.snapshot.choices.filter((c) => c.label === "等待五分钟").length, 1);

  const w1 = act(session, "day_cycle.wait");
  assert.match(JSON.stringify(w1.frame.packets), /等待了五分钟.*仍在亲密独处中/);
  assert.deepEqual(intimateOf(session), { partner: "adult", roomId: "private_room", steps: 1 });
  assert.equal(favOf(session, "adult"), favBefore + 2);

  const w2 = act(session, "day_cycle.wait");
  assert.match(JSON.stringify(w2.frame.packets), /等待了五分钟.*仍在亲密独处中/);
  assert.deepEqual(intimateOf(session), { partner: "adult", roomId: "private_room", steps: 2 });
  assert.equal(favOf(session, "adult"), favBefore + 2);

  const ended = act(session, endHChoiceId("adult"));
  assert.match(JSON.stringify(ended.frame.packets), /结束了亲密时光/);
  assert.deepEqual(intimateOf(session), { partner: null, roomId: null, steps: 0 });
  assert.equal(ids(session).includes(endHChoiceId("adult")), false);

  act(session, "day_cycle.wait");
  assert.equal(ids(session).includes(`${TALK_ACTION}.adult`), false);
  session.verifyIndexes();
});

test("standalone talk.h_wait (without day_cycle) runs 5-min steps and exits automatically at the step limit", () => {
  const assembly = assemble([worldPlugin, makeSoloFixture(true), favorabilityPlugin, talkPlugin]);
  const session = createSession({ assembly });
  becomeLover(session);
  act(session, inviteHChoiceId("adult"));
  assert.ok(ids(session).includes(hWaitChoiceId("adult")));

  for (let step = 1; step <= 5; step++) {
    const res = act(session, hWaitChoiceId("adult"));
    assert.deepEqual(intimateOf(session), { partner: "adult", roomId: "private_room", steps: step });
    assert.match(JSON.stringify(res.frame.packets), /五分钟/);
  }
  const capped = act(session, hWaitChoiceId("adult"));
  const cappedJson = JSON.stringify(capped.frame.packets);
  assert.match(cappedJson, /回合上限/);
  assert.doesNotMatch(cappedJson, /体力耗尽|太累/);
  assert.deepEqual(intimateOf(session), { partner: null, roomId: null, steps: 0 });
  assert.equal(ids(session).includes(hWaitChoiceId("adult")), false);
  assert.equal(ids(session).includes(endHChoiceId("adult")), false);
  assert.ok(ids(session).includes(inviteHChoiceId("adult")));
  session.verifyIndexes();
});

test("refuses cleanly when not alone or exhausted; exits on stamina exhaustion, privacy break, departure, and daily switch", () => {
  let guestEnter = false;
  let forcePartnerLeave = false;
  const mover = definePlugin({
    id: "mover",
    requires: [worldPlugin],
    contributions: [
      contribute(DECIDE_NPC, "mover.run", (r, actor) => {
        if (guestEnter && actor === "guest" && locationOf(r, actor) === "hall") {
          return { action: "world.move", args: { to: "private_room" } };
        }
        if (!guestEnter && actor === "guest" && locationOf(r, actor) === "private_room") {
          return { action: "world.move", args: { to: "hall" } };
        }
        if (forcePartnerLeave && actor === "adult" && locationOf(r, actor) === "private_room") {
          return { action: "world.move", args: { to: "hall" } };
        }
        return null;
      }),
    ],
  });

  const assembly = assemble([
    worldPlugin,
    makeSoloFixture(true),
    favorabilityPlugin,
    dayCyclePlugin,
    staminaPlugin,
    mover,
    talkPlugin,
  ]);
  const session = createSession({ assembly });
  becomeLover(session);

  guestEnter = true;
  act(session, "day_cycle.wait");
  const notAlone = act(session, inviteHChoiceId("adult"));
  assert.match(JSON.stringify(notAlone.frame.packets), /旁人.*并非独处/);
  assert.equal(intimateOf(session).partner, null);

  guestEnter = false;
  act(session, "day_cycle.wait");
  act(session, inviteHChoiceId("adult"));
  assert.equal(intimateOf(session).partner, "adult");
  guestEnter = true;
  const privacyEnd = act(session, "day_cycle.wait");
  assert.match(JSON.stringify(privacyEnd.frame.packets), /有人来到了房间/);
  assert.equal(intimateOf(session).partner, null);

  guestEnter = false;
  act(session, "day_cycle.wait");
  act(session, inviteHChoiceId("adult"));
  forcePartnerLeave = true;
  const leftEnd = act(session, "day_cycle.wait");
  assert.match(JSON.stringify(leftEnd.frame.packets), /离开了房间/);
  assert.equal(intimateOf(session).partner, null);

  forcePartnerLeave = false;
  const session2 = createSession({ assembly });
  becomeLover(session2);
  act(session2, inviteHChoiceId("adult"));
  assert.equal(intimateOf(session2).partner, "adult");
  const switched = act(session2, `${TALK_ACTION}.adult`);
  assert.match(JSON.stringify(switched.frame.packets), /结束了刚才的亲密独处/);
  assert.equal(intimateOf(session2).partner, null);

  for (let i = 0; i < 6; i++) act(session2, "day_cycle.wait_1_hour");
  assert.equal((session2.snapshot.views[STAMINA_VIEW.id] as StaminaView).level, "exhausted");
  const tiredRefuse = act(session2, inviteHChoiceId("adult"));
  assert.match(JSON.stringify(tiredRefuse.frame.packets), /精疲力竭|太累/);
  assert.equal(intimateOf(session2).partner, null);

  act(session2, "stamina.sleep");
  for (let i = 0; i < 6; i++) act(session2, "day_cycle.wait_1_hour");
  act(session2, "day_cycle.wait");
  act(session2, "day_cycle.wait");
  assert.equal((session2.snapshot.views[STAMINA_VIEW.id] as StaminaView).energy, 26);
  act(session2, inviteHChoiceId("adult"));
  assert.equal((session2.snapshot.views[STAMINA_VIEW.id] as StaminaView).energy, 25);
  assert.equal(intimateOf(session2).partner, "adult");
  const exhaustedEnd = act(session2, "day_cycle.wait");
  assert.equal((session2.snapshot.views[STAMINA_VIEW.id] as StaminaView).energy, 24);
  assert.match(JSON.stringify(exhaustedEnd.frame.packets), /体力耗尽/);
  assert.doesNotMatch(JSON.stringify(exhaustedEnd.frame.packets), /回合上限/);
  assert.equal(intimateOf(session2).partner, null);
  session2.verifyIndexes();
});

test("save/load never restores active intimate state, preserves daily fav cap, and loads legacy saves cleanly", () => {
  const store = new Map<string, string>();
  const saveStorage = {
    read: (slot: string) => store.get(slot) ?? null,
    write: (slot: string, content: string) => {
      store.set(slot, content);
    },
    delete: (slot: string) => store.delete(slot),
  };
  let allowRoutineMove = false;
  const routine = definePlugin({
    id: "reload_routine",
    requires: [worldPlugin],
    contributions: [
      contribute(DECIDE_NPC, "reload_routine.move", (r, actor) =>
        allowRoutineMove && actor === "adult" && locationOf(r, actor) === "private_room"
          ? { action: "world.move", args: { to: "hall" } }
          : null,
      ),
    ],
  });
  const build = () =>
    createSession({
      assembly: assemble([
        worldPlugin,
        makeSoloFixture(true),
        favorabilityPlugin,
        dayCyclePlugin,
        staminaPlugin,
        talkPlugin,
        routine,
      ]),
      saveStorage,
    });

  const session = build();
  assert.equal(session.handle({ t: "new_game" }).status, 200);
  becomeLover(session);
  assert.equal(session.handle({ t: "save", slot: "slot-1" }).status, 200);

  act(session, inviteHChoiceId("adult"));
  act(session, "day_cycle.wait");
  assert.deepEqual(intimateOf(session), { partner: "adult", roomId: "private_room", steps: 1 });
  const cappedFav = favOf(session, "adult");
  assert.equal(session.handle({ t: "save", slot: "slot-2" }).status, 200);

  // Loading pre-consent save clears active H state
  assert.equal(session.handle({ t: "load", slot: "slot-1" }).status, 200);
  assert.equal(intimateOf(session).partner, null);
  assert.equal(ids(session).includes(endHChoiceId("adult")), false);
  assert.ok(ids(session).includes(inviteHChoiceId("adult")));

  // Loading mid-H save also does NOT restore active H state, preserves daily fav cap, and frees partner routine
  assert.equal(session.handle({ t: "load", slot: "slot-2" }).status, 200);
  assert.equal(intimateOf(session).partner, null);
  assert.equal(ids(session).includes(endHChoiceId("adult")), false);
  assert.ok(ids(session).includes(inviteHChoiceId("adult")));
  act(session, inviteHChoiceId("adult"));
  assert.equal(favOf(session, "adult"), cappedFav);

  allowRoutineMove = true;
  assert.equal(session.handle({ t: "load", slot: "slot-2" }).status, 200);
  assert.equal(intimateOf(session).partner, null);
  act(session, "day_cycle.wait");
  assert.equal(ids(session).includes(`${TALK_ACTION}.adult`), false);

  // Legacy saves without talk.h_* fields load cleanly with inactive intimate state
  const legacyRaw = JSON.parse(store.get("slot-1") ?? "{}") as {
    state: { globals: Record<string, unknown>; entities: Record<string, unknown> };
  };
  for (const key of Object.keys(legacyRaw.state.globals)) {
    if (key.startsWith("talk.h_")) delete legacyRaw.state.globals[key];
  }
  for (const key of Object.keys(legacyRaw.state.entities)) {
    if (key.startsWith("talk.h_")) delete legacyRaw.state.entities[key];
  }
  store.set("slot-3", JSON.stringify(legacyRaw));
  const fresh = build();
  allowRoutineMove = false;
  assert.equal(fresh.handle({ t: "load", slot: "slot-3" }).status, 200);
  assert.equal(intimateOf(fresh).partner, null);
  assert.equal(ids(fresh).includes(endHChoiceId("adult")), false);
  assert.ok(ids(fresh).includes(inviteHChoiceId("adult")));
  fresh.verifyIndexes();
});
