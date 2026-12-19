import { type Assembly, contribute, definePlugin, definePoint, type PluginDef, type Point } from "@erark/base";
import { type EntityId, globalField, type Json, type TriggerView, WATCH_ACTIONS } from "@erark/kernel";
import { dayCyclePlugin, getDayClock } from "@erark/plugin-day-cycle";
import {
  canEnterRoom,
  locationOf,
  moveTowardFor,
  nameOf,
  npcs,
  npcsInRoom,
  resolveWorld,
  sameRoom,
  stayedWithPlayer,
  worldPlugin,
} from "@erark/plugin-world";
import type { StoryPacket } from "@erark/protocol";
import { ACTIONS, contributeView, DECIDE_NPC, EVENTS, FIELDS, INSTRUCTIONS, NARRATE } from "@erark/session";
import {
  END_FOLLOW_ACTION,
  END_FOLLOW_LABEL,
  endFollowChoiceId,
  FOLLOW_ACTION,
  FOLLOW_LABEL,
  FOLLOW_VIEW,
  FOLLOWING_STATUS,
  followChoiceId,
  NPC_ACTIVITY_VIEW,
} from "./shared.ts";

export {
  END_FOLLOW_ACTION,
  END_FOLLOW_LABEL,
  endFollowChoiceId,
  FOLLOW_ACTION,
  FOLLOW_LABEL,
  FOLLOW_VIEW,
  FOLLOWING_STATUS,
  type FollowView,
  followChoiceId,
  NPC_ACTIVITY_VIEW,
  type NpcActivityView,
} from "./shared.ts";

export interface ScheduleSlot {
  readonly from: number;
  readonly to: number;
  readonly room: string;
  readonly label: string;
}

export interface CharacterSchedule {
  readonly characterId: EntityId;
  readonly days: readonly (readonly ScheduleSlot[])[];
}

export const SCHEDULES: Point<CharacterSchedule> = definePoint<CharacterSchedule>("schedule.entries");
export const END_FOLLOW_ON = definePoint<true>("schedule.end_follow_on");
export const SCHEDULE_PAUSES =
  definePoint<(r: TriggerView, actor: EntityId, assembly: Assembly) => string | undefined>("schedule.pauses");

function pauseFor(r: TriggerView, actor: EntityId, assembly: Assembly) {
  for (const [, read] of assembly.entries(SCHEDULE_PAUSES)) {
    const label = read(r, actor, assembly);
    if (label !== undefined) return label;
  }
  return undefined;
}

const SCHEDULE_CACHE = new WeakMap<Assembly, ReadonlyMap<EntityId, CharacterSchedule["days"]>>();
const ROUTINE = "schedule.routine";
const FOLLOWER = globalField<string>("schedule.follower", "");
const FOLLOW_MINUTES = 5;

function schedules(assembly: Assembly) {
  const cached = SCHEDULE_CACHE.get(assembly);
  if (cached !== undefined) return cached;
  const world = resolveWorld(assembly);
  const entries = new Map<EntityId, CharacterSchedule["days"]>();
  for (const [, { characterId, days }] of assembly.entries(SCHEDULES)) {
    if (!world.characters.has(characterId)) throw new Error(`Unknown schedule character "${characterId}"`);
    if (entries.has(characterId)) throw new Error(`Duplicate schedule for "${characterId}"`);
    if (days.length === 0 || days.some((slots) => !slots.length))
      throw new Error(`Empty schedule for "${characterId}"`);
    for (const slots of days) {
      let previousEnd = 0;
      for (const { from, to, room, label } of slots) {
        if (!Number.isInteger(from) || !Number.isInteger(to) || from < previousEnd || from >= to || to > 1440) {
          throw new RangeError(`Invalid schedule interval [${from}, ${to}) for "${characterId}"`);
        }
        if (!world.rooms.has(room)) throw new Error(`Unknown schedule room "${room}" for "${characterId}"`);
        if (!label || label.trim() !== label) throw new Error(`Invalid schedule label for "${characterId}"`);
        previousEnd = to;
      }
    }
    entries.set(characterId, days);
  }
  SCHEDULE_CACHE.set(assembly, entries);
  return entries;
}

function activeSlot(
  days: CharacterSchedule["days"] | undefined,
  { day, minuteOfDay: minute }: ReturnType<typeof getDayClock>,
) {
  const slots = days?.[(day - 1) % days.length];
  return slots?.find(({ from, to }) => from <= minute && minute < to);
}

function moveTargetOf(args: Json): string | undefined {
  return args && typeof args === "object" && !Array.isArray(args) && "to" in args && typeof args.to === "string"
    ? args.to
    : undefined;
}

function targetOf(args: Json): EntityId | undefined {
  return args && typeof args === "object" && "target" in args && typeof args.target === "string"
    ? args.target
    : undefined;
}

export function followerOf(r: TriggerView): EntityId | undefined {
  const id = r.getGlobal(FOLLOWER);
  return id !== "" && r.hasActor(id) ? id : undefined;
}

export function isFollowing(r: TriggerView, actor: EntityId): boolean {
  return followerOf(r) === actor;
}

function activitiesFor(r: TriggerView, assembly: Assembly, actors: readonly EntityId[]) {
  const entries = schedules(assembly);
  const clock = getDayClock(r.clock);
  const follower = followerOf(r);
  const activities = Object.create(null) as Record<string, string>;
  for (const actor of actors) {
    const paused = pauseFor(r, actor, assembly);
    if (paused !== undefined) activities[actor] = paused;
    else if (actor === follower) activities[actor] = FOLLOWING_STATUS;
    else {
      const slot = activeSlot(entries.get(actor), clock);
      if (slot) activities[actor] = slot.room === locationOf(r, actor) ? slot.label : "移动中";
    }
  }
  return activities;
}

export const schedulePlugin: PluginDef = definePlugin({
  id: "schedule",
  requires: [worldPlugin, dayCyclePlugin],
  contributions: [
    contribute(FIELDS, FOLLOWER.id, FOLLOWER),
    contribute(EVENTS, "schedule.separate", {
      scope: "global",
      priority: 0,
      watch: [WATCH_ACTIONS, FOLLOWER],
      trigger(v, assembly) {
        const action = v.actionOf(v.playerId)?.action;
        const follower = followerOf(v);
        return (
          follower !== undefined &&
          ((action !== undefined && assembly.get(END_FOLLOW_ON, action) === true) ||
            pauseFor(v, follower, assembly) !== undefined)
        );
      },
      handle(w) {
        const follower = followerOf(w);
        if (follower === undefined) return;
        w.setGlobal(FOLLOWER, "");
        w.interrupt(follower);
      },
    }),
    contribute(DECIDE_NPC, "schedule.decide", (r, actor, assembly) => {
      if (pauseFor(r, actor, assembly) !== undefined) return null;
      const playerAction = r.actionOf(r.playerId);
      if (playerAction?.action === FOLLOW_ACTION && targetOf(playerAction.args) === actor) return null;
      if (isFollowing(r, actor)) {
        if (!sameRoom(r, r.playerId, actor)) {
          return moveTowardFor(r, assembly, actor, locationOf(r, r.playerId));
        }
        if (playerAction?.action === "world.move") {
          const to = moveTargetOf(playerAction.args);
          return to !== undefined && canEnterRoom(r, assembly, actor, to)
            ? { action: playerAction.action, args: playerAction.args }
            : null;
        }
        return null;
      }
      const slot = activeSlot(schedules(assembly).get(actor), getDayClock(r.clock));
      if (!slot) return null;
      const from = locationOf(r, actor);
      return from === slot.room ? { action: ROUTINE } : moveTowardFor(r, assembly, actor, slot.room);
    }),
    contribute(ACTIONS, ROUTINE, {
      duration(r, actor, _args, assembly) {
        const clock = getDayClock(r.clock);
        const slot = activeSlot(schedules(assembly).get(actor), clock);
        if (!slot || slot.room !== locationOf(r, actor)) throw new RangeError(`No routine here for "${actor}"`);
        return slot.to - clock.minuteOfDay;
      },
      end: () => {},
    }),
    contribute(ACTIONS, FOLLOW_ACTION, {
      duration(r, actor, args, assembly) {
        const target = targetOf(args);
        if (
          actor !== r.playerId ||
          target === undefined ||
          !stayedWithPlayer(r, target, r.clock) ||
          followerOf(r) === target ||
          pauseFor(r, target, assembly) !== undefined
        ) {
          throw new RangeError(`"${actor}" cannot invite "${String(target)}" to follow`);
        }
        return FOLLOW_MINUTES;
      },
      start(w, _actor, activity) {
        const target = targetOf(activity.args);
        if (target !== undefined) w.interrupt(target);
      },
      end(w, _actor, activity) {
        const target = targetOf(activity.args);
        if (target === undefined || !w.hasActor(target) || !sameRoom(w, w.playerId, target)) return;
        const previous = followerOf(w);
        if (previous !== undefined && previous !== target) w.interrupt(previous);
        w.setGlobal(FOLLOWER, target);
        w.interrupt(target);
      },
    }),
    contribute(ACTIONS, END_FOLLOW_ACTION, {
      duration(r, actor, args) {
        const target = targetOf(args);
        if (actor !== r.playerId || target === undefined || followerOf(r) !== target || !sameRoom(r, actor, target)) {
          throw new RangeError(`"${actor}" cannot end follow with "${String(target)}"`);
        }
        return FOLLOW_MINUTES;
      },
      end(w, _actor, activity) {
        const target = targetOf(activity.args);
        if (target === undefined || followerOf(w) !== target) return;
        w.setGlobal(FOLLOWER, "");
        w.interrupt(target);
      },
    }),
    contribute(INSTRUCTIONS, FOLLOW_ACTION, (r, assembly) => {
      const follower = followerOf(r);
      return npcsInRoom(r, locationOf(r, r.playerId))
        .filter(
          (target) =>
            target !== follower && stayedWithPlayer(r, target, r.clock) && pauseFor(r, target, assembly) === undefined,
        )
        .map((target) => ({
          id: followChoiceId(target),
          label: FOLLOW_LABEL,
          action: FOLLOW_ACTION,
          args: { target },
        }));
    }),
    contribute(INSTRUCTIONS, END_FOLLOW_ACTION, (r) => {
      const follower = followerOf(r);
      if (follower === undefined || !stayedWithPlayer(r, follower, r.clock)) return [];
      return [
        {
          id: endFollowChoiceId(follower),
          label: END_FOLLOW_LABEL,
          action: END_FOLLOW_ACTION,
          args: { target: follower },
        },
      ];
    }),
    contributeView(NPC_ACTIVITY_VIEW, (r, assembly) =>
      activitiesFor(r, assembly, npcsInRoom(r, locationOf(r, r.playerId))),
    ),
    contributeView(FOLLOW_VIEW, (r, assembly) => ({
      follower: followerOf(r) ?? null,
      activities: activitiesFor(r, assembly, npcs(r)),
    })),
    contribute(NARRATE, FOLLOW_ACTION, (r, ctx) => {
      const settled = ctx.report.settled.find((s) => s.who === r.playerId && s.activity.action === FOLLOW_ACTION);
      if (!settled) return null;
      const target = targetOf(settled.activity.args);
      if (target === undefined) return null;
      const name = nameOf(r, target);
      const text =
        followerOf(r) === target
          ? `你邀请${name}同行，${name}点了点头，跟在你身旁。`
          : `${name}已先一步离开，未能与你同行。`;
      return {
        kind: "story",
        facts: { now: ctx.afterNow, actor: r.playerId, action: FOLLOW_ACTION, target },
        notice: [{ kind: "text", text }],
      };
    }),
    contribute(NARRATE, END_FOLLOW_ACTION, (r, ctx) => {
      const settled = ctx.report.settled.find((s) => s.who === r.playerId && s.activity.action === END_FOLLOW_ACTION);
      if (!settled) return null;
      const target = targetOf(settled.activity.args);
      if (target === undefined) return null;
      const name = nameOf(r, target);
      return {
        kind: "story",
        facts: { now: ctx.afterNow, actor: r.playerId, action: END_FOLLOW_ACTION, target },
        notice: [{ kind: "text", text: `你与${name}结束了同行。` }],
      };
    }),
    contribute(NARRATE, "schedule.move", (r, ctx, assembly) => {
      if (ctx.afterNow - ctx.beforeNow > 60) return null;
      const world = resolveWorld(assembly);
      const roomId = locationOf(r, r.playerId);
      const follower = followerOf(r);
      const playerMoved = ctx.report.settled.some((s) => s.who === r.playerId && s.activity.action === "world.move");
      const stories: StoryPacket[] = [];
      for (const { who, activity } of ctx.report.settled) {
        if (who === r.playerId) continue;
        if (playerMoved && who === follower) continue;
        const movement = world.movementAt(roomId, activity);
        if (!movement) continue;
        const verb = movement.direction === "arrival" ? "来到了" : "离开了";
        stories.push({
          kind: "story",
          facts: { now: activity.end, actor: who, action: activity.action, room: roomId },
          notice: [{ kind: "text", text: `${nameOf(r, who)}${verb}${movement.roomName}。` }],
        });
      }
      return stories;
    }),
  ],
});

export default schedulePlugin;
