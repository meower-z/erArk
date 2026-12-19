import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin } from "@erark/plugin-day-cycle";
import { favorabilityPlugin } from "@erark/plugin-favorability";
import { STAMINA_ROOMS, staminaPlugin } from "@erark/plugin-stamina";
import { CHARACTERS, PLAYER_START, ROOMS, worldPlugin } from "@erark/plugin-world";
import { createSession, INSTRUCTIONS, type Session } from "@erark/session";
import {
  CONFESSION_ACTION,
  chooseKojo,
  EMBRACE_ACTION,
  END_H_ACTION,
  endHChoiceId,
  GIVE_GIFT_ACTION,
  H_WAIT_ACTION,
  HAND_IN_HAND_ACTION,
  INTIMATE_VIEW,
  INVITE_H_ACTION,
  type IntimateView,
  inviteHChoiceId,
  isIntimateAction,
  KISS_ACTION,
  KOJO_BANKS,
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
    id: "hk_block_player",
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
    id: "hk_block_minor",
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
