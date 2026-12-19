import { type Assembly, contribute, definePlugin, type PluginDef } from "@erark/base";
import { type EntityId, type Json, type TriggerView, WATCH_ACTIONS, WATCH_CLOCK } from "@erark/kernel";
import { addFavorability, favorabilityPlugin } from "@erark/plugin-favorability";
import { locationOf, nameOf, npcsInRoom, sameRoom, stayedWithPlayer, worldPlugin } from "@erark/plugin-world";
import type { StoryPacket } from "@erark/protocol";
import {
  ACTIONS,
  contributeView,
  DECIDE_NPC,
  EVENTS,
  FIELDS,
  INSTRUCTIONS,
  MAPS,
  NARRATE,
  ON_LOAD,
  ON_TIME_ELAPSE,
  ON_TURN,
} from "@erark/session";
import {
  chooseLineId,
  LAST_TALK,
  nextEvent,
  RECENT_LINES,
  recordLineId,
  resolveLinePieces,
  SEEN_EVENTS,
  STORY_EVENTS,
  selectReactions,
  TURN_REACTIONS,
} from "./dialogue.ts";
import {
  advanceHStep,
  decideHStay,
  endHAction,
  endHDuration,
  endInviteH,
  H_PARTNER,
  H_STAY_ACTION,
  handleGuardIntimate,
  hasIntimateEventAt,
  hWaitDuration,
  INTIMATE_FIELDS,
  intimateInstructions,
  intimateStateOf,
  inviteHDuration,
  type LinePicker,
  narrateIntimate,
  resetIntimateOnLoad,
  shouldGuardIntimate,
} from "./intimate.ts";
import {
  COOL_OFF_ACTION,
  clearLeave,
  coolOffDuration,
  decideLeave,
  hasIntimateConsent,
  isTalkInterrupted,
  moodOf,
  onRelationTimeElapse,
  RELATION_FIELDS,
  setTalkInterrupted,
} from "./relation-state.ts";
import {
  endRelationAction,
  isRelationAction,
  narrateRelationAction,
  relationDuration,
  relationInstructions,
  startRelationAction,
  targetFromArgs,
} from "./relations.ts";
import {
  END_H_ACTION,
  H_WAIT_ACTION,
  INTIMATE_VIEW,
  INVITE_H_ACTION,
  isIntimateAction,
  RELATION_ACTIONS,
  TALK_ACTION,
  TALK_LABEL,
  talkChoiceId,
} from "./shared.ts";

export { DIALOGUES, type DialogueEntry, STORY_EVENTS, type StoryEventDef } from "./dialogue.ts";
export { interpolateKojo, type KojoTemplateVars, parseKojoPieces } from "./format.ts";
export { intimateStateOf, isInIntimateSession } from "./intimate.ts";
export {
  chooseKojo,
  KOJO_BANKS,
  type KojoBank,
  type KojoCatalog,
  type KojoEntry,
  type KojoQuery,
  type KojoRenderContext,
  parseKojoJsonl,
  renderKojo,
  resolveKojoCatalog,
} from "./kojo.ts";
export { evaluatePremises, KOJO_ROOM_TAGS, type KojoRoomTagsDef, type PremiseContext } from "./premises.ts";
export {
  characterIdByAdv,
  hasIntimateConsent,
  isAdultRomanceEligible,
  isIntimateWilling,
  isPlayerAdult,
  moodOf,
  RELATION_PROFILES,
  RELATION_ROOMS,
  type RelationProfile,
  type RelationRoomDef,
  type RelationshipSnapshot,
  type RoomContext,
  relationOf,
  relationshipStageOf,
  roomPrivacyOf,
  takingSpace,
} from "./relation-state.ts";
export {
  APOLOGIZE_ACTION,
  CONFESSION_ACTION,
  EMBRACE_ACTION,
  END_H_ACTION,
  END_H_LABEL,
  endHChoiceId,
  GIVE_GIFT_ACTION,
  H_WAIT_ACTION,
  H_WAIT_LABEL,
  HAND_IN_HAND_ACTION,
  hWaitChoiceId,
  INTIMATE_STATUS,
  INTIMATE_VIEW,
  INVITE_H_ACTION,
  INVITE_H_LABEL,
  type InteractionOutcome,
  type IntimateView,
  inviteHChoiceId,
  isAdultRelationAction,
  isIntimateAction,
  KISS_ACTION,
  LISTEN_COMPLAINT_ACTION,
  MASSAGE_ACTION,
  type MoodState,
  type RelationActionId,
  type RelationshipStage,
  type RoomPrivacy,
  STROKE_ACTION,
  TALK_ACTION,
} from "./shared.ts";

const FALLBACK_LINE = "谢谢您抽空陪我聊一会儿，博士。";
const ANGRY_FALLBACK_LINE = "现在我没什么心情闲聊，博士。";

function parseTalkTarget(v: TriggerView, actor: EntityId, args: Json): EntityId {
  const target = targetFromArgs(args);
  if (typeof target !== "string") throw new TypeError(`${TALK_ACTION} requires { target: EntityId }`);
  if (target === actor || target === v.playerId || !v.hasActor(target) || !sameRoom(v, actor, target)) {
    throw new RangeError(`"${actor}" cannot talk to "${target}"`);
  }
  return target;
}

function intimateLinePicker(assembly: Assembly): LinePicker {
  return (w, target, action, outcome, clock) => {
    const id = chooseLineId(w, assembly, target, action, {
      outcome,
      ...(clock !== undefined ? { clock } : {}),
      intimateConsented: outcome === "accept",
    });
    w.setEntity(LAST_TALK, target, id ?? "");
    recordLineId(w, target, action, id);
    return id ?? "";
  };
}

export const talkPlugin: PluginDef = definePlugin({
  id: "talk",
  requires: [worldPlugin],
  contributions: [
    contribute(FIELDS, LAST_TALK.id, LAST_TALK),
    contribute(FIELDS, TURN_REACTIONS.id, TURN_REACTIONS),
    ...RELATION_FIELDS.map((field) => contribute(FIELDS, field.id, field)),
    ...INTIMATE_FIELDS.map((field) => contribute(FIELDS, field.id, field)),
    contribute(MAPS, RECENT_LINES.id, RECENT_LINES),
    contribute(MAPS, SEEN_EVENTS.id, SEEN_EVENTS),
    contributeView(INTIMATE_VIEW, (r, assembly) => intimateStateOf(r, assembly)),
    contribute(ON_LOAD, "talk.intimate_reset", (w) => resetIntimateOnLoad(w)),
    contribute(ON_TIME_ELAPSE, "talk.mood_cycle", (w, from, to, assembly) =>
      onRelationTimeElapse(w, from, to, assembly),
    ),
    contribute(ON_TURN, "talk.reactions", {
      before(r, _instruction, assembly) {
        const room = locationOf(r, r.playerId);
        return npcsInRoom(r, room).filter((id) => hasIntimateConsent(r, assembly, id, room));
      },
      after(w, ctx, prepared, assembly) {
        const settled = ctx.report.settled.find((s) => s.who === w.playerId);
        if (
          !settled ||
          settled.activity.action === TALK_ACTION ||
          isRelationAction(settled.activity.action) ||
          isIntimateAction(settled.activity.action) ||
          hasIntimateEventAt(w, w.clock, settled.activity.action)
        ) {
          w.setGlobal(TURN_REACTIONS, []);
          return;
        }
        const preConsented = new Set(
          Array.isArray(prepared) ? prepared.filter((id): id is EntityId => typeof id === "string") : [],
        );
        w.setGlobal(TURN_REACTIONS, selectReactions(w, settled.activity, assembly, preConsented));
      },
    }),
    contribute(DECIDE_NPC, "talk.leave", (r, actor, assembly) => decideLeave(r, actor, assembly)),
    contribute(DECIDE_NPC, "talk.h_stay", (r, actor, assembly) => decideHStay(r, actor, assembly)),
    contribute(EVENTS, "talk.h_guard", {
      scope: "global",
      priority: 1,
      watch: [WATCH_CLOCK, WATCH_ACTIONS, H_PARTNER],
      trigger: (v, assembly) => shouldGuardIntimate(v, assembly),
      handle(w, assembly) {
        handleGuardIntimate(w, assembly, intimateLinePicker(assembly));
      },
    }),
    contribute(EVENTS, "talk.events", {
      scope: "global",
      priority: 0,
      watch: [WATCH_CLOCK, WATCH_ACTIONS, SEEN_EVENTS],
      trigger: (v, assembly) =>
        v.clock > 0 && v.actionOf(v.playerId) === undefined && nextEvent(v, assembly) !== undefined,
      handle(w, assembly) {
        const event = nextEvent(w, assembly);
        if (event) w.putGlobalMap(SEEN_EVENTS, event[0], w.clock);
      },
    }),
    contribute(ACTIONS, COOL_OFF_ACTION, {
      duration: (r, _actor, args) => coolOffDuration(r, args),
      end: (w, actor) => clearLeave(w, actor),
    }),
    contribute(ACTIONS, H_STAY_ACTION, {
      duration: () => 5,
      end: () => {},
    }),
    contribute(ACTIONS, INVITE_H_ACTION, {
      duration: (r, actor, args, assembly) => inviteHDuration(r, actor, args, assembly),
      end: (w, _actor, activity, assembly) => endInviteH(w, activity, assembly, intimateLinePicker(assembly)),
    }),
    contribute(ACTIONS, H_WAIT_ACTION, {
      duration: (r, actor, args, assembly) => hWaitDuration(r, actor, args, assembly),
      end: (w, _actor, activity, assembly) =>
        advanceHStep(w, assembly, H_WAIT_ACTION, intimateLinePicker(assembly), activity.start),
    }),
    contribute(ACTIONS, END_H_ACTION, {
      duration: (r, actor, args, assembly) => endHDuration(r, actor, args, assembly),
      end: (w, _actor, activity, assembly) => endHAction(w, activity, intimateLinePicker(assembly)),
    }),
    contribute(ACTIONS, TALK_ACTION, {
      duration: (r, actor, args) => {
        parseTalkTarget(r, actor, args);
        return 10;
      },
      end: (w, _actor, activity, assembly) => {
        const target = targetFromArgs(activity.args);
        if (typeof target !== "string") return;
        if (!stayedWithPlayer(w, target, activity.start)) {
          setTalkInterrupted(w, target, true);
          w.setEntity(LAST_TALK, target, "");
          return;
        }
        setTalkInterrupted(w, target, false);
        const angry = moodOf(w, target) === "angry";
        const consented = hasIntimateConsent(w, assembly, target, locationOf(w, w.playerId));
        if (!angry && assembly.plugins.includes(favorabilityPlugin)) addFavorability(w, target, 1);
        const id = chooseLineId(w, assembly, target, TALK_ACTION, {
          clock: activity.start,
          intimateConsented: consented,
        });
        w.setEntity(LAST_TALK, target, id ?? "");
        recordLineId(w, target, TALK_ACTION, id);
      },
    }),
    ...RELATION_ACTIONS.map(({ action }) =>
      contribute(ACTIONS, action, {
        duration: (r, actor, args, assembly) => relationDuration(r, actor, args, assembly, action),
        start: (w, _actor, activity, assembly) => startRelationAction(w, activity, assembly, action),
        end: (w, _actor, activity, assembly) =>
          endRelationAction(w, activity, assembly, action, (target, outcome) => {
            const id = outcome
              ? chooseLineId(w, assembly, target, action, { outcome, clock: activity.start })
              : undefined;
            w.setEntity(LAST_TALK, target, id ?? "");
            recordLineId(w, target, action, id);
          }),
      }),
    ),
    contribute(INSTRUCTIONS, TALK_ACTION, (r) =>
      npcsInRoom(r, locationOf(r, r.playerId)).map((target) => ({
        id: talkChoiceId(target),
        label: TALK_LABEL,
        action: TALK_ACTION,
        args: { target },
      })),
    ),
    contribute(INSTRUCTIONS, "talk.relations", (r, assembly) => relationInstructions(r, assembly)),
    contribute(INSTRUCTIONS, "talk.intimate", (r, assembly) => intimateInstructions(r, assembly)),
    contribute(NARRATE, TALK_ACTION, (r, ctx, assembly) => {
      const settled = ctx.report.settled.find((s) => s.who === r.playerId);
      if (!settled) return null;
      const { action, args } = settled.activity;
      const room = locationOf(r, r.playerId);
      const facts = { now: ctx.afterNow, actor: r.playerId, action, room };
      if (action === TALK_ACTION) {
        const target = targetFromArgs(args);
        if (typeof target !== "string") return null;
        const speaker = nameOf(r, target);
        if (isTalkInterrupted(r, target)) {
          return {
            kind: "story",
            facts: { ...facts, target },
            notice: [{ kind: "text", text: `${speaker}中途离开了，交谈只好暂告一段落。` }],
          };
        }
        const pieces = resolveLinePieces(r, assembly, r.getEntity(LAST_TALK, target), settled.activity, room, target);
        const angry = moodOf(r, target) === "angry";
        return {
          kind: "story",
          facts: { ...facts, target },
          notice: [{ kind: "text", text: `你与${speaker}交谈了一会儿。` }],
          story: pieces ?? [{ kind: "speech", speaker, text: angry ? ANGRY_FALLBACK_LINE : FALLBACK_LINE }],
        };
      }
      if (isRelationAction(action)) {
        const target = targetFromArgs(args);
        if (typeof target !== "string") return null;
        const pieces = resolveLinePieces(r, assembly, r.getEntity(LAST_TALK, target), settled.activity, room, target);
        return narrateRelationAction(r, assembly, action, target, ctx.afterNow, room, pieces);
      }
      const reactions: StoryPacket[] = [];
      for (const { target, id } of r.getGlobal(TURN_REACTIONS)) {
        const pieces = resolveLinePieces(r, assembly, id, settled.activity, room, target ?? undefined);
        if (pieces) reactions.push({ kind: "story", facts: target ? { ...facts, target } : facts, story: pieces });
      }
      return reactions;
    }),
    contribute(NARRATE, "talk.intimate", (r, ctx, assembly) =>
      narrateIntimate(r, ctx, (id, act, room, target) => resolveLinePieces(r, assembly, id, act, room, target)),
    ),
    contribute(NARRATE, "talk.events", (r, { beforeNow, afterNow }, assembly) => {
      const stories: StoryPacket[] = [];
      for (const [id, event] of assembly.entries(STORY_EVENTS)) {
        const now = r.getGlobalMap(SEEN_EVENTS, id);
        if (now === undefined || now <= beforeNow || now > afterNow) continue;
        stories.push({
          kind: "story",
          facts: { now, actor: r.playerId, action: id },
          notice: [{ kind: "text", text: event.notice }],
          story: event.story,
        });
      }
      return stories;
    }),
  ],
});

export default talkPlugin;
