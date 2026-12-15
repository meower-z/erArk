import { contribute, definePlugin, type PluginDef } from "@erark/base";
import type { EntityId, Json, TriggerView } from "@erark/kernel";
import { addFavorability, favorabilityOf, favorabilityPlugin } from "@erark/plugin-favorability";
import { AMIYA_ID, locationOf, nameOf, npcsInRoom, sameRoom, worldPlugin } from "@erark/plugin-world";
import { ACTIONS, INSTRUCTIONS, NARRATE } from "@erark/session";

export const TALK_ACTION = "talk.talk";

function talkTarget(args: Json): Json | undefined {
  return typeof args === "object" && args !== null && !Array.isArray(args)
    ? (args as { readonly [key: string]: Json }).target
    : undefined;
}

function parseTalkTarget(v: TriggerView, actor: EntityId, args: Json): EntityId {
  const target = talkTarget(args);
  if (typeof target !== "string") throw new TypeError(`${TALK_ACTION} requires { target: EntityId }`);
  if (target === actor || target === v.playerId || !v.hasActor(target) || !sameRoom(v, actor, target)) {
    throw new RangeError(`"${actor}" cannot talk to "${target}"`);
  }
  return target;
}

function speechFor(target: EntityId, next: number): string {
  if (target !== AMIYA_ID) return "谢谢您抽空陪我聊一会儿，博士。";
  if (next <= 1) return "博士，刚才整理完今天的日程，正好能和您多聊一会儿。";
  if (next === 2) return "博士，罗德岛的大家都很放心您坐镇在这里呢。";
  return "博士，只要能和您这样聊聊天，再忙也不觉得累了。";
}

export const talkPlugin: PluginDef = definePlugin({
  id: "talk",
  requires: [worldPlugin, favorabilityPlugin],
  contributions: [
    contribute(ACTIONS, TALK_ACTION, {
      id: TALK_ACTION,
      owner: "talk",
      duration: (r, actor, args) => {
        parseTalkTarget(r, actor, args);
        return 10;
      },
      end: (w, actor, activity) => {
        addFavorability(w, parseTalkTarget(w, actor, activity.args), 1);
      },
    }),
    contribute(INSTRUCTIONS, TALK_ACTION, (r) =>
      npcsInRoom(r, locationOf(r, r.playerId)).map((target) => ({
        id: `${TALK_ACTION}.${target}`,
        label: `与${nameOf(r, target)}交谈`,
        action: TALK_ACTION,
        args: { target },
      })),
    ),
    contribute(NARRATE, TALK_ACTION, (r, ctx) => {
      const settled = ctx.report.settled.find((s) => s.who === r.playerId && s.activity.action === TALK_ACTION);
      if (settled === undefined) return null;
      const target = talkTarget(settled.activity.args);
      if (typeof target !== "string") return null;
      const targetName = nameOf(r, target);
      return {
        kind: "story",
        facts: {
          now: ctx.afterNow,
          actor: r.playerId,
          action: TALK_ACTION,
          target,
          room: locationOf(r, r.playerId),
        },
        notice: [{ kind: "text", text: `你与${targetName}交谈了一会儿。` }],
        story: [{ kind: "speech", speaker: targetName, text: speechFor(target, favorabilityOf(r, target)) }],
      };
    }),
  ],
});

export default talkPlugin;
