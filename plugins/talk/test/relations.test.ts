import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import { FAVORABILITY_VIEW, favorabilityPlugin } from "@erark/plugin-favorability";
import { CHARACTERS, locationOf, ROOMS, worldPlugin } from "@erark/plugin-world";
import { createSession, DECIDE_NPC, INSTRUCTIONS, type Session } from "@erark/session";
import {
  APOLOGIZE_ACTION,
  CONFESSION_ACTION,
  DIALOGUES,
  EMBRACE_ACTION,
  GIVE_GIFT_ACTION,
  HAND_IN_HAND_ACTION,
  isAdultRomanceEligible,
  KISS_ACTION,
  LISTEN_COMPLAINT_ACTION,
  MASSAGE_ACTION,
  moodOf,
  RELATION_PROFILES,
  RELATION_ROOMS,
  type RelationshipSnapshot,
  type RoomContext,
  relationOf,
  relationshipStageOf,
  roomPrivacyOf,
  STROKE_ACTION,
  TALK_ACTION,
  talkPlugin,
} from "../index.ts";

interface ProbeState {
  readonly relations: Record<string, RelationshipSnapshot>;
  readonly moods: Record<string, ReturnType<typeof moodOf>>;
  readonly stages: Record<string, ReturnType<typeof relationshipStageOf>>;
  readonly room: RoomContext;
}

function createProbe() {
  let state: ProbeState | undefined;
  const plugin = definePlugin({
    id: "probe",
    requires: [worldPlugin, talkPlugin],
    contributions: [
      contribute(INSTRUCTIONS, "probe.relations", (r, assembly) => {
        const ids = ["adult", "minor", "undeclared"];
        state = {
          relations: Object.fromEntries(ids.map((id) => [id, relationOf(r, assembly, id)])),
          moods: Object.fromEntries(ids.map((id) => [id, moodOf(r, id)])),
          stages: Object.fromEntries(ids.map((id) => [id, relationshipStageOf(r, assembly, id)])),
          room: roomPrivacyOf(r, assembly, locationOf(r, r.playerId)),
        };
        return [];
      }),
    ],
  });
  return {
    plugin,
    read(): ProbeState {
      assert.ok(state);
      return state;
    },
  };
}

const relationFixture = definePlugin({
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
    contribute(CHARACTERS, "fixture.adult", { id: "adult", name: "成年干员", startRoom: "private_room" }),
    contribute(CHARACTERS, "fixture.minor", { id: "minor", name: "未成年干员", startRoom: "hall" }),
    contribute(CHARACTERS, "fixture.undeclared", { id: "undeclared", name: "未声明干员", startRoom: "quiet_room" }),
    contribute(RELATION_PROFILES, "fixture.profile.adult", {
      characterId: "adult",
      adult: true,
      romanceEligible: true,
      giftItem: "手冲咖啡豆",
    }),
    contribute(RELATION_PROFILES, "fixture.profile.minor", {
      characterId: "minor",
      adult: false,
      romanceEligible: false,
      giftItem: "热茶",
    }),
    contribute(DIALOGUES, "fixture.adult.angry", {
      characterId: "adult",
      action: TALK_ACTION,
      moods: ["angry"],
      pieces: [{ kind: "speech", speaker: "成年干员", text: "现在不是闲聊的时候。" }],
    }),
    contribute(DIALOGUES, "fixture.adult.lover", {
      characterId: "adult",
      action: TALK_ACTION,
      stages: ["lover"],
      pieces: [{ kind: "speech", speaker: "成年干员", text: "只有我们两个人的时候，不用拘谨。" }],
    }),
  ],
});

function createRelationSession(extra: readonly ReturnType<typeof definePlugin>[] = []) {
  const probe = createProbe();
  const assembly = assemble([
    worldPlugin,
    relationFixture,
    favorabilityPlugin,
    dayCyclePlugin,
    talkPlugin,
    probe.plugin,
    ...extra,
  ]);
  const session = createSession({ assembly });
  return { assembly, session, probe };
}

function act(session: Session, choice: string) {
  const res = session.handle({ t: "act", rev: session.snapshot.rev, choice });
  assert.equal(res.status, 200, `expected 200 for ${choice}`);
  return res;
}

function choiceIds(session: Session): string[] {
  return session.snapshot.choices.map((c) => c.id);
}

function waitHours(session: Session, hours: number) {
  for (let i = 0; i < hours; i++) act(session, "day_cycle.wait_1_hour");
}

test("adult-only gating strictly excludes non-adult and undeclared characters while allowing colleague actions", () => {
  const { assembly, session, probe } = createRelationSession();
  assert.equal(isAdultRomanceEligible(assembly, "adult"), true);
  assert.equal(isAdultRomanceEligible(assembly, "minor"), false);
  assert.equal(isAdultRomanceEligible(assembly, "undeclared"), false);

  act(session, "world.move.hall");
  for (let i = 0; i < 6; i++) act(session, `${TALK_ACTION}.minor`);
  assert.ok(choiceIds(session).includes(`${GIVE_GIFT_ACTION}.minor`));
  for (const adultAction of [
    STROKE_ACTION,
    MASSAGE_ACTION,
    HAND_IN_HAND_ACTION,
    EMBRACE_ACTION,
    KISS_ACTION,
    CONFESSION_ACTION,
  ]) {
    assert.equal(choiceIds(session).includes(`${adultAction}.minor`), false);
  }
  const gift = act(session, `${GIVE_GIFT_ACTION}.minor`);
  assert.match(JSON.stringify(gift.frame.packets), /热茶/);
  assert.equal(choiceIds(session).includes(`${GIVE_GIFT_ACTION}.minor`), false);
  assert.equal((session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>).minor, 8);

  const minorRel = probe.read().relations.minor;
  assert.equal(minorRel?.adult, false);
  assert.equal(minorRel?.romanceEligible, false);
  assert.equal(minorRel?.stage, "close");
  assert.equal(minorRel?.intimateReady, false);

  act(session, "world.move.quiet_room");
  for (let i = 0; i < 6; i++) act(session, `${TALK_ACTION}.undeclared`);
  assert.ok(choiceIds(session).includes(`${GIVE_GIFT_ACTION}.undeclared`));
  for (const adultAction of [
    STROKE_ACTION,
    MASSAGE_ACTION,
    HAND_IN_HAND_ACTION,
    EMBRACE_ACTION,
    KISS_ACTION,
    CONFESSION_ACTION,
  ]) {
    assert.equal(choiceIds(session).includes(`${adultAction}.undeclared`), false);
  }

  for (const target of ["minor", "undeclared"]) {
    const path = target === "minor" ? ["hall"] : ["hall", "quiet_room"];
    const forced = definePlugin({
      id: "forced",
      requires: [talkPlugin],
      contributions: [
        contribute(INSTRUCTIONS, "forced.try", () => [
          { id: "forced.stroke", label: "bad", action: STROKE_ACTION, args: { target } },
        ]),
      ],
    });
    const bad = createRelationSession([forced]).session;
    for (const room of path) act(bad, `world.move.${room}`);
    assert.throws(() => bad.handle({ t: "act", rev: bad.snapshot.rev, choice: "forced.stroke" }), /not eligible/);
    assert.equal(bad.crashed, true);
  }
});

test("explicit adult consensual progression covers accept, refuse, confession, lover state, and save/load", () => {
  const storage = new Map<string, string>();
  const saveStorage = {
    read: (slot: string) => storage.get(slot) ?? null,
    write: (slot: string, content: string) => {
      storage.set(slot, content);
    },
    delete: (slot: string) => storage.delete(slot),
  };
  const probe = createProbe();
  const assembly = assemble([
    worldPlugin,
    relationFixture,
    favorabilityPlugin,
    dayCyclePlugin,
    talkPlugin,
    probe.plugin,
  ]);
  const session = createSession({ assembly, saveStorage });
  assert.equal(session.handle({ t: "new_game" }).status, 200);

  assert.equal(choiceIds(session).includes(`${GIVE_GIFT_ACTION}.adult`), false);
  assert.equal(choiceIds(session).includes(`${STROKE_ACTION}.adult`), false);

  for (let i = 0; i < 3; i++) act(session, `${TALK_ACTION}.adult`);
  assert.ok(choiceIds(session).includes(`${GIVE_GIFT_ACTION}.adult`));
  assert.ok(choiceIds(session).includes(`${STROKE_ACTION}.adult`));
  assert.ok(choiceIds(session).includes(`${MASSAGE_ACTION}.adult`));

  const strokeRefuse = act(session, `${STROKE_ACTION}.adult`);
  assert.match(JSON.stringify(strokeRefuse.frame.packets), /避开了你的触碰/);

  act(session, `${GIVE_GIFT_ACTION}.adult`);
  assert.ok(choiceIds(session).includes(`${HAND_IN_HAND_ACTION}.adult`));

  act(session, `${STROKE_ACTION}.adult`);
  assert.ok(choiceIds(session).includes(`${EMBRACE_ACTION}.adult`));
  assert.ok(choiceIds(session).includes(`${KISS_ACTION}.adult`));
  assert.ok(choiceIds(session).includes(`${CONFESSION_ACTION}.adult`));

  const confRefuse = act(session, `${CONFESSION_ACTION}.adult`);
  assert.match(JSON.stringify(confRefuse.frame.packets), /更合适的时机/);
  assert.equal(probe.read().stages.adult, "affection");

  act(session, `${HAND_IN_HAND_ACTION}.adult`);
  act(session, `${EMBRACE_ACTION}.adult`);
  const kiss = act(session, `${KISS_ACTION}.adult`);
  assert.match(JSON.stringify(kiss.frame.packets), /轻吻/);
  const confAccept = act(session, `${CONFESSION_ACTION}.adult`);
  assert.match(JSON.stringify(confAccept.frame.packets), /成为了恋人/);
  assert.equal(choiceIds(session).includes(`${CONFESSION_ACTION}.adult`), false);

  const loverSnap = probe.read().relations.adult;
  assert.equal(loverSnap?.stage, "lover");
  assert.equal(loverSnap?.mood, "good");
  assert.equal(loverSnap?.intimateReady, true);
  assert.equal(loverSnap?.favorability, 13);

  const talkLover = act(session, `${TALK_ACTION}.adult`);
  assert.match(JSON.stringify(talkLover.frame.packets), /不用拘谨/);

  assert.equal(session.handle({ t: "save", slot: "slot-1" }).status, 200);
  const reloadedProbe = createProbe();
  const reloadedAssembly = assemble([
    worldPlugin,
    relationFixture,
    favorabilityPlugin,
    dayCyclePlugin,
    talkPlugin,
    reloadedProbe.plugin,
  ]);
  const reloaded = createSession({ assembly: reloadedAssembly, saveStorage });
  assert.equal(reloaded.handle({ t: "load", slot: "slot-1" }).status, 200);
  const afterLoad = reloadedProbe.read().relations.adult;
  assert.equal(afterLoad?.stage, "lover");
  assert.equal(afterLoad?.favorability, 14);
  assert.equal(choiceIds(reloaded).includes(`${CONFESSION_ACTION}.adult`), false);
  reloaded.verifyIndexes();
});

test("room privacy, public boundary leave, cool-off, angry talk, apology, and overnight cooling work end-to-end", () => {
  let companyInPrivate = false;
  const guest = definePlugin({
    id: "guest",
    requires: [worldPlugin],
    contributions: [
      contribute(DECIDE_NPC, "guest.move", (r, actor) => {
        if (actor !== "minor") return null;
        if (companyInPrivate && locationOf(r, actor) === "hall") {
          return { action: "world.move", args: { to: "private_room" } };
        }
        return null;
      }),
    ],
  });
  const { session, probe } = createRelationSession([guest]);

  for (let i = 0; i < 3; i++) act(session, `${TALK_ACTION}.adult`);
  act(session, `${GIVE_GIFT_ACTION}.adult`);
  act(session, `${STROKE_ACTION}.adult`);

  companyInPrivate = true;
  act(session, "day_cycle.wait");
  assert.deepEqual(probe.read().room, { configured: "private", effective: "public", alone: false });
  assert.equal(probe.read().moods.adult, "good");
  assert.equal(probe.read().stages.adult, "affection");

  const kissLeave = act(session, `${KISS_ACTION}.adult`);
  assert.match(JSON.stringify(kissLeave.frame.packets), /离开了房间/);
  assert.equal((session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>).adult, 4);

  act(session, "world.move.hall");
  assert.ok(choiceIds(session).includes(`${APOLOGIZE_ACTION}.adult`));
  assert.equal(choiceIds(session).includes(`${STROKE_ACTION}.adult`), false);
  const angryTalk = act(session, `${TALK_ACTION}.adult`);
  assert.match(JSON.stringify(angryTalk.frame.packets), /现在不是闲聊的时候/);
  assert.equal((session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>).adult, 4);

  const firstApology = act(session, `${APOLOGIZE_ACTION}.adult`);
  assert.match(JSON.stringify(firstApology.frame.packets), /未完全消气/);
  assert.equal(probe.read().relations.adult?.mood, "angry");
  assert.equal(probe.read().relations.adult?.anger, 25);

  const secondApology = act(session, `${APOLOGIZE_ACTION}.adult`);
  assert.match(JSON.stringify(secondApology.frame.packets), /气消了下来/);
  assert.equal(probe.read().relations.adult?.mood, "calm");
  assert.equal(probe.read().relations.adult?.anger, 0);

  // Same day (already comforted via gift on day 1) stays calm; day 2 afternoon triggers upset -> listen_complaint
  waitHours(session, 8);
  assert.equal(choiceIds(session).includes(`${LISTEN_COMPLAINT_ACTION}.adult`), false);
  waitHours(session, 22);
  assert.ok(choiceIds(session).includes(`${GIVE_GIFT_ACTION}.adult`));
  assert.ok(choiceIds(session).includes(`${LISTEN_COMPLAINT_ACTION}.adult`));
  const complaint = act(session, `${LISTEN_COMPLAINT_ACTION}.adult`);
  assert.match(JSON.stringify(complaint.frame.packets), /心情好转/);
  assert.equal(probe.read().relations.adult?.mood, "good");
  assert.equal(choiceIds(session).includes(`${LISTEN_COMPLAINT_ACTION}.adult`), false);

  waitHours(session, 10);
  assert.equal(probe.read().relations.adult?.mood, "calm");
  session.verifyIndexes();
});

test("relation action settles as interrupted without effect if target leaves mid-action", () => {
  let shouldLeave = false;
  const leaver = definePlugin({
    id: "leaver",
    requires: [worldPlugin],
    contributions: [
      contribute(DECIDE_NPC, "leaver.go", (r, actor) =>
        shouldLeave && actor === "adult" && locationOf(r, actor) === "private_room"
          ? { action: "world.move", args: { to: "hall" } }
          : null,
      ),
    ],
  });
  const { session } = createRelationSession([leaver]);
  for (let i = 0; i < 3; i++) act(session, `${TALK_ACTION}.adult`);
  shouldLeave = true;
  const interrupted = act(session, `${MASSAGE_ACTION}.adult`);
  assert.match(JSON.stringify(interrupted.frame.packets), /中途离开了，互动只好暂告一段落/);
  assert.equal((session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>).adult, 3);
  session.verifyIndexes();
});
