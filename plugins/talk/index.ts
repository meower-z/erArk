import { contribute, definePlugin, type PluginDef } from "@erark/base";
import type { EntityId, Json, TriggerView } from "@erark/kernel";
import { addFavorability, favorabilityOf, favorabilityPlugin } from "@erark/plugin-favorability";
import { locationOf, nameOf, npcsInRoom, resolveWorld, sameRoom, worldPlugin } from "@erark/plugin-world";
import { ACTIONS, INSTRUCTIONS, NARRATE } from "@erark/session";

export const TALK_ACTION = "talk.talk";
const FALLBACK_LINE = "谢谢您抽空陪我聊一会儿，博士。";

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

function speechFor(lines: readonly string[], favorability: number): string {
  return lines[Math.min(Math.max(0, Math.floor(favorability) - 1), lines.length - 1)] ?? FALLBACK_LINE;
}

export const talkPlugin: PluginDef = definePlugin({
  id: "talk",
  requires: [worldPlugin],
  contributions: [
    contribute(ACTIONS, TALK_ACTION, {
      duration: (r, actor, args) => {
        parseTalkTarget(r, actor, args);
        return 10;
      },
      end: (w, _actor, activity, assembly) => {
        const t = talkTarget(activity.args);
        if (typeof t === "string" && assembly.plugins.includes(favorabilityPlugin)) addFavorability(w, t, 1);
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
    contribute(NARRATE, TALK_ACTION, (r, ctx, assembly) => {
      const settled = ctx.report.settled.find((s) => s.who === r.playerId && s.activity.action === TALK_ACTION);
      if (settled === undefined) return null;
      const target = talkTarget(settled.activity.args);
      if (typeof target !== "string") return null;
      const targetName = nameOf(r, target);
      const lines = resolveWorld(assembly).characters.get(target)?.talkLines ?? [];
      const favorability = assembly.plugins.includes(favorabilityPlugin) ? favorabilityOf(r, target) : 1;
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
        story: [{ kind: "speech", speaker: targetName, text: speechFor(lines, favorability) }],
      };
    }),
  ],
});

export default talkPlugin;
