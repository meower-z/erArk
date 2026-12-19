import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import { addFavorability, favorabilityPlugin } from "@erark/plugin-favorability";
import { STAMINA_ROOMS, staminaPlugin } from "@erark/plugin-stamina";
import { CHARACTERS, locationOf, PLAYER_START, ROOMS, worldPlugin } from "@erark/plugin-world";
import { COMMANDS, createSession, DECIDE_NPC, INSTRUCTIONS, type Session } from "@erark/session";
import {
  CONFESSION_ACTION,
  chooseKojo,
  EMBRACE_ACTION,
  GIVE_GIFT_ACTION,
  HAND_IN_HAND_ACTION,
  hasIntimateConsent,
  isAdultRelationAction,
  KISS_ACTION,
  KOJO_BANKS,
  type KojoEntry,
  LISTEN_COMPLAINT_ACTION,
  MASSAGE_ACTION,
  RELATION_PROFILES,
  RELATION_ROOMS,
  STROKE_ACTION,
  TALK_ACTION,
  talkPlugin,
} from "../index.ts";

function act(session: Session, choice: string) {
  const res = session.handle({ t: "act", rev: session.snapshot.rev, choice });
  assert.equal(res.status, 200, `expected 200 for ${choice}`);
  return res;
}

function storyText(res: ReturnType<typeof act>): string {
  return res.frame.packets
    .filter((packet) => packet.kind === "story")
    .flatMap((packet) => packet.story ?? [])
    .map((piece) => piece.text)
    .join("\n");
}

test("non-relation adultOnly kojo enforces mutual consent across stage, mood, room privacy, and refusals", () => {
  const entries: readonly KojoEntry[] = [
    {
      id: "movie.adult",
      action: "stamina.movie",
      requiresTarget: true,
      togetherOnly: true,
      adultOnly: true,
      premises: ["high_999"],
      template: "{Name}紧紧抓住了{TargetName}的手。",
    },
    {
      id: "movie.safe",
      action: "stamina.movie",
      requiresTarget: true,
      togetherOnly: true,
      premises: ["high_1"],
      template: "{Name}和{TargetName}安静地看完了一部老电影。",
    },
    {
      id: "complaint.adult",
      action: LISTEN_COMPLAINT_ACTION,
      outcome: "accept",
      requiresTarget: true,
      adultOnly: true,
      premises: ["high_999"],
      template: "亲密安抚{TargetName}。",
    },
    {
      id: "complaint.safe",
      action: LISTEN_COMPLAINT_ACTION,
      outcome: "accept",
      requiresTarget: true,
      premises: ["high_1"],
      template: "温和倾听{TargetName}的烦恼。",
    },
    {
      id: "hand.refuse",
      action: HAND_IN_HAND_ACTION,
      outcome: "refuse",
      requiresTarget: true,
      adultOnly: true,
      premises: ["high_1"],
      template: "{TargetName}婉拒了牵手。",
    },
  ];

  let bystanderInCinema = false;
  let boostTarget = "";
  let boostDelta = 0;

  const fixture = definePlugin({
    id: "ck",
    requires: [worldPlugin, favorabilityPlugin, talkPlugin],
    contributions: [
      contribute(ROOMS, "ck.cinema", {
        id: "cinema",
        name: "多媒体室",
        exits: [
          ["plaza", 1],
          ["office", 1],
        ],
      }),
      contribute(ROOMS, "ck.plaza", {
        id: "plaza",
        name: "广场",
        exits: [
          ["cinema", 1],
          ["office", 1],
        ],
      }),
      contribute(ROOMS, "ck.office", {
        id: "office",
        name: "办公室",
        exits: [
          ["cinema", 1],
          ["plaza", 1],
        ],
      }),
      contribute(PLAYER_START, "ck.start", { name: "博士", startRoom: "cinema" }),
      contribute(STAMINA_ROOMS, "ck.cinema.act", { roomId: "cinema", activities: ["movie"] }),
      contribute(STAMINA_ROOMS, "ck.plaza.act", { roomId: "plaza", activities: ["movie"] }),
      contribute(STAMINA_ROOMS, "ck.office.act", { roomId: "office", activities: ["movie"] }),
      contribute(RELATION_ROOMS, "ck.room.cinema", { roomId: "cinema", privacy: "quiet" }),
      contribute(RELATION_ROOMS, "ck.room.plaza", { roomId: "plaza", privacy: "public" }),
      contribute(RELATION_ROOMS, "ck.room.office", { roomId: "office", privacy: "private" }),
      contribute(CHARACTERS, "ck.adult", { id: "adult", name: "凯尔希", startRoom: "cinema" }),
      contribute(CHARACTERS, "ck.minor", { id: "minor", name: "阿米娅", startRoom: "plaza" }),
      contribute(CHARACTERS, "ck.undeclared", { id: "undeclared", name: "访客", startRoom: "plaza" }),
      contribute(RELATION_PROFILES, "ck.profile.adult", {
        characterId: "adult",
        adult: true,
        romanceEligible: true,
      }),
      contribute(RELATION_PROFILES, "ck.profile.minor", {
        characterId: "minor",
        adult: false,
        romanceEligible: false,
      }),
      contribute(KOJO_BANKS, "ck.bank", { id: "ck.bank", entries }),
      contribute(DECIDE_NPC, "ck.bystander", (r, actor) => {
        if (actor !== "minor") return null;
        const room = locationOf(r, actor);
        if (bystanderInCinema && room === "plaza") return { action: "world.move", args: { to: "cinema" } };
        if (!bystanderInCinema && room === "cinema") return { action: "world.move", args: { to: "plaza" } };
        return null;
      }),
      contribute(COMMANDS, "ck.boost", {
        run: (w) => {
          if (boostTarget && boostDelta !== 0) addFavorability(w, boostTarget, boostDelta);
        },
      }),
      contribute(INSTRUCTIONS, "ck.boost.choice", () => [
        { id: "ck.boost", label: "调整好感", kind: "command", command: "ck.boost" },
      ]),
    ],
  });

  let latestConsent: Record<string, boolean> = {};
  let latestPicks: Record<string, string | undefined> = {};
  const probe = definePlugin({
    id: "consent_probe",
    requires: [worldPlugin, talkPlugin],
    contributions: [
      contribute(INSTRUCTIONS, "consent_probe.read", (r, asm) => {
        const room = locationOf(r, r.playerId);
        latestConsent = {
          adult: hasIntimateConsent(r, asm, "adult", room),
          minor: hasIntimateConsent(r, asm, "minor", room),
          undeclared: hasIntimateConsent(r, asm, "undeclared", room),
        };
        latestPicks = {
          movieAdult: chooseKojo(r, asm, { action: "stamina.movie", target: "adult", together: true })?.id,
          movieMinor: chooseKojo(r, asm, { action: "stamina.movie", target: "minor", together: true })?.id,
          movieUndeclared: chooseKojo(r, asm, { action: "stamina.movie", target: "undeclared", together: true })?.id,
          handRefuseAdult: chooseKojo(r, asm, { action: HAND_IN_HAND_ACTION, outcome: "refuse", target: "adult" })?.id,
          complaintAdult: chooseKojo(r, asm, { action: LISTEN_COMPLAINT_ACTION, outcome: "accept", target: "adult" })
            ?.id,
        };
        return [];
      }),
    ],
  });

  for (const action of [
    STROKE_ACTION,
    MASSAGE_ACTION,
    HAND_IN_HAND_ACTION,
    EMBRACE_ACTION,
    KISS_ACTION,
    CONFESSION_ACTION,
  ]) {
    assert.equal(isAdultRelationAction(action), true);
  }
  for (const action of [TALK_ACTION, GIVE_GIFT_ACTION, LISTEN_COMPLAINT_ACTION, "stamina.movie", "stamina.rest"]) {
    assert.equal(isAdultRelationAction(action), false);
  }

  const assembly = assemble([
    worldPlugin,
    dayCyclePlugin,
    staminaPlugin,
    favorabilityPlugin,
    talkPlugin,
    fixture,
    probe,
  ]);
  const session = createSession({ assembly });
  assert.equal(session.handle({ t: "hello" }).status, 200);

  assert.equal(latestConsent.adult, false);
  assert.equal(latestPicks.movieAdult, "movie.safe");
  assert.equal(latestPicks.handRefuseAdult, "hand.refuse");
  assert.equal(latestPicks.complaintAdult, "complaint.safe");

  boostTarget = "adult";
  boostDelta = 5;
  act(session, "ck.boost");
  assert.equal(latestConsent.adult, false);
  const handRefuse = act(session, `${HAND_IN_HAND_ACTION}.adult`);
  assert.match(storyText(handRefuse), /婉拒了牵手/);
  const movieAfterRefuse = act(session, "stamina.movie.adult");
  assert.match(storyText(movieAfterRefuse), /安静地看完了一部老电影/);
  assert.doesNotMatch(storyText(movieAfterRefuse), /抓住了凯尔希的手/);

  assert.equal(latestConsent.adult, true);
  assert.equal(latestPicks.movieAdult, "movie.adult");
  assert.equal(latestPicks.complaintAdult, "complaint.adult");

  bystanderInCinema = true;
  act(session, "day_cycle.wait");
  assert.equal(latestConsent.adult, false);
  assert.equal(latestPicks.movieAdult, "movie.safe");
  assert.equal(latestPicks.complaintAdult, "complaint.safe");
  const movieNotAlone = act(session, "stamina.movie.adult");
  assert.match(storyText(movieNotAlone), /安静地看完了一部老电影/);

  bystanderInCinema = false;
  act(session, "day_cycle.wait");
  assert.equal(latestConsent.adult, true);

  const embraceRefuse = act(session, `${EMBRACE_ACTION}.adult`);
  assert.match(storyText(embraceRefuse), /现在不太适合这样/);
  assert.equal(latestConsent.adult, false);
  assert.equal(latestPicks.movieAdult, "movie.safe");
  const movieWhileUpset = act(session, "stamina.movie.adult");
  assert.match(storyText(movieWhileUpset), /安静地看完了一部老电影/);

  act(session, `${GIVE_GIFT_ACTION}.adult`);
  assert.equal(latestConsent.adult, true);
  const movieConsented = act(session, "stamina.movie.adult");
  assert.match(storyText(movieConsented), /紧紧抓住了凯尔希的手/);

  boostTarget = "minor";
  boostDelta = 20;
  act(session, "ck.boost");
  boostTarget = "undeclared";
  boostDelta = 20;
  act(session, "ck.boost");
  assert.equal(latestConsent.minor, false);
  assert.equal(latestConsent.undeclared, false);
  assert.equal(latestPicks.movieMinor, "movie.safe");
  assert.equal(latestPicks.movieUndeclared, "movie.safe");

  session.verifyIndexes();
});

test("lover stage permits non-relation adultOnly kojo in public when calm or good, but blocks when upset", () => {
  const entries: readonly KojoEntry[] = [
    {
      id: "movie.adult",
      action: "stamina.movie",
      requiresTarget: true,
      togetherOnly: true,
      adultOnly: true,
      premises: ["high_999"],
      template: "{Name}紧紧抓住了{TargetName}的手。",
    },
    {
      id: "movie.safe",
      action: "stamina.movie",
      requiresTarget: true,
      togetherOnly: true,
      premises: ["high_1"],
      template: "{Name}和{TargetName}讨论了剧情。",
    },
  ];

  let moveAdultToPlaza = false;
  let adultPick: string | undefined;
  let adultConsent = false;

  const fixture = definePlugin({
    id: "lc",
    requires: [worldPlugin, favorabilityPlugin, talkPlugin],
    contributions: [
      contribute(ROOMS, "lc.office", { id: "office", name: "办公室", exits: [["plaza", 1]] }),
      contribute(ROOMS, "lc.plaza", { id: "plaza", name: "广场", exits: [["office", 1]] }),
      contribute(PLAYER_START, "lc.start", { name: "博士", startRoom: "office" }),
      contribute(STAMINA_ROOMS, "lc.plaza.act", { roomId: "plaza", activities: ["movie"] }),
      contribute(RELATION_ROOMS, "lc.room.office", { roomId: "office", privacy: "private" }),
      contribute(RELATION_ROOMS, "lc.room.plaza", { roomId: "plaza", privacy: "public" }),
      contribute(CHARACTERS, "lc.adult", { id: "adult", name: "凯尔希", startRoom: "office" }),
      contribute(RELATION_PROFILES, "lc.profile.adult", {
        characterId: "adult",
        adult: true,
        romanceEligible: true,
      }),
      contribute(KOJO_BANKS, "lc.bank", { id: "lc.bank", entries }),
      contribute(DECIDE_NPC, "lc.move", (r, actor) =>
        moveAdultToPlaza && actor === "adult" && locationOf(r, actor) === "office"
          ? { action: "world.move", args: { to: "plaza" } }
          : null,
      ),
      contribute(COMMANDS, "lc.boost", {
        run: (w) => addFavorability(w, "adult", 8),
      }),
      contribute(INSTRUCTIONS, "lc.probe", (r, asm) => {
        const room = locationOf(r, r.playerId);
        adultConsent = hasIntimateConsent(r, asm, "adult", room);
        adultPick = chooseKojo(r, asm, { action: "stamina.movie", target: "adult", together: true })?.id;
        return [{ id: "lc.boost", label: "加好感", kind: "command", command: "lc.boost" }];
      }),
    ],
  });

  const assembly = assemble([worldPlugin, dayCyclePlugin, staminaPlugin, favorabilityPlugin, talkPlugin, fixture]);
  const session = createSession({ assembly });
  assert.equal(session.handle({ t: "hello" }).status, 200);

  act(session, "lc.boost");
  act(session, `${GIVE_GIFT_ACTION}.adult`);
  const conf = act(session, `${CONFESSION_ACTION}.adult`);
  assert.match(storyText(conf), /诚意回应你|恋人/);

  moveAdultToPlaza = true;
  act(session, "world.move.plaza");
  assert.equal(adultConsent, true);
  assert.equal(adultPick, "movie.adult");
  const moviePublicLover = act(session, "stamina.movie.adult");
  assert.match(storyText(moviePublicLover), /紧紧抓住了凯尔希的手/);

  for (let h = 0; h < 31; h++) act(session, "day_cycle.wait_1_hour");
  assert.equal(adultConsent, false);
  assert.equal(adultPick, "movie.safe");

  session.verifyIndexes();
});
