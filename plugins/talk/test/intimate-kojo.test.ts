import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import { addFavorability, FAVORABILITY_VIEW, favorabilityPlugin } from "@erark/plugin-favorability";
import { STAMINA_ROOMS, staminaPlugin } from "@erark/plugin-stamina";
import { CHARACTERS, locationOf, PLAYER_START, ROOMS, worldPlugin } from "@erark/plugin-world";
import { ACTIONS, createSession, DECIDE_NPC, INSTRUCTIONS, type Session } from "@erark/session";
import {
  CONFESSION_ACTION,
  chooseKojo,
  EMBRACE_ACTION,
  END_H_ACTION,
  endHChoiceId,
  GIVE_GIFT_ACTION,
  H_WAIT_ACTION,
  HAND_IN_HAND_ACTION,
  hWaitChoiceId,
  INTIMATE_VIEW,
  INVITE_H_ACTION,
  type IntimateView,
  inviteHChoiceId,
  isIntimateAction,
  KISS_ACTION,
  KOJO_BANKS,
  KOJO_ROOM_TAGS,
  type KojoEntry,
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

function storyPackets(res: ReturnType<typeof act>) {
  return res.frame.packets.filter((packet) => packet.kind === "story");
}

function storyTexts(res: ReturnType<typeof act>): string[] {
  return storyPackets(res)
    .map((packet) => (packet.story ?? []).map((piece) => piece.text).join("\n"))
    .filter(Boolean);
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

test("KOJO_BANKS renders adult H entries without ON_TURN duplication, rotates wait lines, and keeps daily reactions on exit", () => {
  assert.equal(isIntimateAction(INVITE_H_ACTION), true);
  assert.equal(isIntimateAction(`${INVITE_H_ACTION}.not_alone`), true);
  assert.equal(isIntimateAction(H_WAIT_ACTION), true);
  assert.equal(isIntimateAction(END_H_ACTION), true);
  assert.equal(isIntimateAction(`${END_H_ACTION}.tired`), true);
  assert.equal(isIntimateAction(TALK_ACTION), false);

  const entries: readonly KojoEntry[] = [
    {
      id: "h.invite.accept",
      action: INVITE_H_ACTION,
      outcome: "accept",
      characterId: "adult",
      requiresTarget: true,
      adultOnly: true,
      premises: ["sys_0", "love_ge_3"],
      template: "{Name}与{TargetName}在{SceneName}确认彼此心意，温和地靠近。",
    },
    {
      id: "h.wait.1",
      action: H_WAIT_ACTION,
      outcome: "accept",
      characterId: "adult",
      requiresTarget: true,
      adultOnly: true,
      premises: ["sys_0", "love_ge_3"],
      template: "{TargetName}在{SceneName}安静依偎着{Name}（片段一）。",
    },
    {
      id: "h.wait.2",
      action: H_WAIT_ACTION,
      outcome: "accept",
      characterId: "adult",
      requiresTarget: true,
      adultOnly: true,
      premises: ["sys_0", "love_ge_3"],
      template: "{TargetName}握紧{Name}的手放缓呼吸（片段二）。",
    },
    {
      id: "h.end.voluntary",
      action: END_H_ACTION,
      outcome: "accept",
      characterId: "adult",
      requiresTarget: true,
      adultOnly: true,
      premises: ["sys_0", "love_ge_3"],
      template: "{Name}与{TargetName}在{SceneName}从容收尾，回到日常。",
    },
    {
      id: "wait.generic",
      action: "day_cycle.wait",
      soloOnly: true,
      premises: ["high_1"],
      template: "不应在亲密等待时重复触发的独自等待文本。",
    },
    {
      id: "rest.daily",
      action: "stamina.rest",
      characterId: "adult",
      requiresTarget: true,
      premises: ["high_1"],
      template: "{TargetName}陪{Name}在{SceneName}安静歇息了一会儿。",
    },
  ];

  const fixture = definePlugin({
    id: "hk_fixture",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "hk.private", { id: "private_room", name: "私密室", exits: [] }),
      contribute(PLAYER_START, "hk.player", { name: "博士", startRoom: "private_room" }),
      contribute(STAMINA_ROOMS, "hk.stamina", { roomId: "private_room", activities: ["rest"] }),
      contribute(RELATION_ROOMS, "hk.room", { roomId: "private_room", privacy: "private" }),
      contribute(CHARACTERS, "hk.adult", { id: "adult", name: "成年恋人", startRoom: "private_room" }),
      contribute(RELATION_PROFILES, "hk.profile.player", {
        characterId: "player",
        adult: true,
        romanceEligible: true,
      }),
      contribute(RELATION_PROFILES, "hk.profile.adult", {
        characterId: "adult",
        adult: true,
        romanceEligible: true,
      }),
      contribute(KOJO_BANKS, "hk.bank", { id: "hk.bank", entries }),
    ],
  });

  const session = createSession({
    assembly: assemble([worldPlugin, fixture, favorabilityPlugin, dayCyclePlugin, staminaPlugin, talkPlugin]),
  });
  becomeLover(session);

  const invited = act(session, inviteHChoiceId("adult"));
  const inviteTexts = storyTexts(invited);
  assert.equal(inviteTexts.length, 1);
  assert.equal(inviteTexts[0], "博士与成年恋人在私密室确认彼此心意，温和地靠近。");

  const wait1 = act(session, "day_cycle.wait");
  const wait1Texts = storyTexts(wait1);
  assert.equal(wait1Texts.length, 1);
  assert.doesNotMatch(wait1Texts[0] ?? "", /不应在亲密等待时重复触发/);
  assert.match(wait1Texts[0] ?? "", /片段一|片段二/);

  const wait2 = act(session, "day_cycle.wait");
  const wait2Texts = storyTexts(wait2);
  assert.equal(wait2Texts.length, 1);
  assert.notEqual(wait2Texts[0], wait1Texts[0]);

  const ended = act(session, endHChoiceId("adult"));
  const endTexts = storyTexts(ended);
  assert.equal(endTexts.length, 1);
  assert.equal(endTexts[0], "博士与成年恋人在私密室从容收尾，回到日常。");

  // Switching to a daily action (stamina.rest) mid-H ends H and still plays the daily reaction kojo
  act(session, inviteHChoiceId("adult"));
  assert.equal((session.snapshot.views[INTIMATE_VIEW.id] as IntimateView).partner, "adult");
  const rested = act(session, "stamina.rest");
  assert.equal((session.snapshot.views[INTIMATE_VIEW.id] as IntimateView).partner, null);
  assert.match(JSON.stringify(rested.frame.packets), /结束了刚才的亲密独处/);
  assert.match(storyTexts(rested).join("\n"), /成年恋人陪博士在私密室安静歇息了一会儿/);
  session.verifyIndexes();
});

test("chooseKojo blocks adultOnly H kojo when player is not explicitly adult or target is ineligible", () => {
  const entries: readonly KojoEntry[] = [
    {
      id: "h.adult_only",
      action: INVITE_H_ACTION,
      outcome: "accept",
      requiresTarget: true,
      adultOnly: true,
      premises: ["high_1"],
      template: "仅限明确成年双方的文本。",
    },
  ];

  let pickedWithNonAdultPlayer: string | undefined;
  let pickedForMinor: string | undefined;

  const nonAdultPlayerFixture = definePlugin({
    id: "hkb",
    requires: [worldPlugin, talkPlugin],
    contributions: [
      contribute(ROOMS, "hkb.room", { id: "room", name: "房间", exits: [] }),
      contribute(CHARACTERS, "hkb.adult", { id: "adult", name: "成年人", startRoom: "room" }),
      contribute(RELATION_PROFILES, "hkb.profile.adult", {
        characterId: "adult",
        adult: true,
        romanceEligible: true,
      }),
      contribute(KOJO_BANKS, "hkb.bank", { id: "hkb.bank", entries }),
      contribute(INSTRUCTIONS, "hkb.probe", (r, asm) => {
        pickedWithNonAdultPlayer = chooseKojo(r, asm, {
          action: INVITE_H_ACTION,
          outcome: "accept",
          target: "adult",
        })?.id;
        return [];
      }),
    ],
  });

  createSession({ assembly: assemble([worldPlugin, talkPlugin, nonAdultPlayerFixture]) });
  assert.equal(pickedWithNonAdultPlayer, undefined);

  const minorTargetFixture = definePlugin({
    id: "hkm",
    requires: [worldPlugin, talkPlugin],
    contributions: [
      contribute(ROOMS, "hkm.room", { id: "room", name: "房间", exits: [] }),
      contribute(CHARACTERS, "hkm.minor", { id: "minor", name: "未成年干员", startRoom: "room" }),
      contribute(RELATION_PROFILES, "hkm.profile.player", {
        characterId: "player",
        adult: true,
        romanceEligible: true,
      }),
      contribute(RELATION_PROFILES, "hkm.profile.minor", {
        characterId: "minor",
        adult: false,
        romanceEligible: false,
      }),
      contribute(KOJO_BANKS, "hkm.bank", { id: "hkm.bank", entries }),
      contribute(INSTRUCTIONS, "hkm.probe", (r, asm) => {
        pickedForMinor = chooseKojo(r, asm, {
          action: INVITE_H_ACTION,
          outcome: "accept",
          target: "minor",
        })?.id;
        return [];
      }),
    ],
  });

  createSession({ assembly: assemble([worldPlugin, talkPlugin, minorTargetFixture]) });
  assert.equal(pickedForMinor, undefined);
});

test("coincident arrival, step limit, and refusal reasons never get masked by mismatched kojo", () => {
  let guestGoal: "hall" | "private_room" = "hall";
  const entries: readonly KojoEntry[] = [
    {
      id: "co.invite.accept",
      action: INVITE_H_ACTION,
      outcome: "accept",
      requiresTarget: true,
      adultOnly: true,
      premises: ["high_1", "sys_0", "place_10", "place_covert", "place_furniture_3"],
      template: "{Name}邀请{TargetName}在{SceneName}共处。",
    },
    {
      id: "co.invite.refuse",
      action: INVITE_H_ACTION,
      outcome: "refuse",
      requiresTarget: true,
      adultOnly: true,
      premises: ["high_1"],
      template: "{TargetName}婉拒了{Name}的邀请。",
    },
    {
      id: "co.end.tired",
      action: `${END_H_ACTION}.tired`,
      outcome: "accept",
      requiresTarget: true,
      adultOnly: true,
      premises: ["high_1"],
      template: "{Name}体力耗尽，不得不停下。",
    },
    {
      id: "co.end.privacy",
      action: `${END_H_ACTION}.privacy`,
      outcome: "accept",
      requiresTarget: true,
      adultOnly: true,
      premises: ["high_1"],
      template: "{Name}和{TargetName}被{HInterruptCharaName}的闯入打断了。",
    },
  ];
  const fixture = definePlugin({
    id: "coincident_fixture",
    requires: [worldPlugin],
    contributions: [
      contribute(ROOMS, "co.private", { id: "private_room", name: "私密室", exits: [["hall", 5]] }),
      contribute(ROOMS, "co.hall", { id: "hall", name: "大厅", exits: [["private_room", 5]] }),
      contribute(PLAYER_START, "co.player", { name: "博士", startRoom: "private_room" }),
      contribute(RELATION_ROOMS, "co.room.private", { roomId: "private_room", privacy: "private" }),
      contribute(RELATION_ROOMS, "co.room.hall", { roomId: "hall", privacy: "public" }),
      contribute(KOJO_ROOM_TAGS, "co.tags.private", {
        roomId: "private_room",
        tags: ["place_covert", "place_furniture_3"],
      }),
      contribute(CHARACTERS, "co.adult", { id: "adult", name: "成年恋人", startRoom: "private_room" }),
      contribute(CHARACTERS, "co.guest", { id: "guest", name: "阿米娅", startRoom: "hall" }),
      contribute(RELATION_PROFILES, "co.profile.player", {
        characterId: "player",
        adult: true,
        romanceEligible: true,
      }),
      contribute(RELATION_PROFILES, "co.profile.adult", {
        characterId: "adult",
        adult: true,
        romanceEligible: true,
      }),
      contribute(KOJO_BANKS, "co.bank", { id: "co.bank", entries }),
      contribute(ACTIONS, "co.drop_fav", {
        duration: () => 5,
        end: (w) => {
          addFavorability(w, "adult", -10);
        },
      }),
      contribute(INSTRUCTIONS, "co.drop_fav", () => [{ id: "co.drop_fav", label: "drop", action: "co.drop_fav" }]),
      contribute(DECIDE_NPC, "co.guest_move", (r, actor) =>
        actor === "guest" && locationOf(r, actor) !== guestGoal
          ? { action: "world.move", args: { to: guestGoal } }
          : null,
      ),
    ],
  });

  const session = createSession({
    assembly: assemble([worldPlugin, fixture, favorabilityPlugin, talkPlugin]),
  });
  becomeLover(session);
  const favBefore = (session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>).adult ?? 0;

  // Guest moves into private_room (5 min) finishing at the exact same tick as invite_h (5 min):
  // generic do_h_fail must NOT mask the not_alone refusal reason
  guestGoal = "private_room";
  const coincident = act(session, inviteHChoiceId("adult"));
  assert.deepEqual(session.snapshot.views[INTIMATE_VIEW.id], { partner: null, roomId: null, steps: 0 });
  assert.equal((session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>).adult, favBefore);
  assert.match(JSON.stringify(coincident.frame.packets), /并非独处/);
  assert.deepEqual(storyTexts(coincident), []);

  // Once guest leaves, invite_h accepts with place_10 + place_covert + place_furniture_3 and grants +1 fav
  guestGoal = "hall";
  act(session, `${TALK_ACTION}.adult`);
  const favAfterTalk = (session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>).adult ?? 0;
  const accepted = act(session, inviteHChoiceId("adult"));
  assert.deepEqual(session.snapshot.views[INTIMATE_VIEW.id], { partner: "adult", roomId: "private_room", steps: 0 });
  assert.equal((session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>).adult, favAfterTalk + 1);
  assert.equal(storyTexts(accepted).join("\n"), "博士邀请成年恋人在私密室共处。");

  // Wait steps with no talk.h_wait kojo emit truthful settlement notices only, and step 6 hits limit (not tired kojo)
  for (let step = 1; step <= 5; step++) {
    const waited = act(session, hWaitChoiceId("adult"));
    assert.deepEqual(storyTexts(waited), []);
    assert.match(JSON.stringify(waited.frame.packets), /等待了五分钟.*成年恋人/);
  }
  const capped = act(session, hWaitChoiceId("adult"));
  assert.deepEqual(session.snapshot.views[INTIMATE_VIEW.id], { partner: null, roomId: null, steps: 0 });
  assert.deepEqual(storyTexts(capped), []);
  assert.match(JSON.stringify(capped.frame.packets), /回合上限/);
  assert.doesNotMatch(JSON.stringify(capped.frame.packets), /体力耗尽/);

  // Re-enter H, then guest arrives on same tick as standalone talk.h_wait -> privacy end renders {HInterruptCharaName}
  act(session, inviteHChoiceId("adult"));
  const favInH = (session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>).adult ?? 0;
  guestGoal = "private_room";
  const interrupted = act(session, hWaitChoiceId("adult"));
  assert.deepEqual(session.snapshot.views[INTIMATE_VIEW.id], { partner: null, roomId: null, steps: 0 });
  assert.equal((session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>).adult, favInH);
  assert.equal(storyTexts(interrupted).join("\n"), "博士和成年恋人被阿米娅的闯入打断了。");

  // Trust refusal uses generic refuse kojo AND emits a separate refusal-reason notice packet so it stays visible
  guestGoal = "hall";
  act(session, "co.drop_fav");
  const trustRefuse = act(session, inviteHChoiceId("adult"));
  assert.equal(storyTexts(trustRefuse).join("\n"), "成年恋人婉拒了博士的邀请。");
  const reasonNotice = storyPackets(trustRefuse).find((p) => p.facts.action === `${INVITE_H_ACTION}.trust`);
  assert.ok(reasonNotice);
  assert.equal(reasonNotice.story, undefined);
  assert.match(JSON.stringify(reasonNotice.notice), /状态更安稳些/);
  session.verifyIndexes();
});
