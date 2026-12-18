import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { ACTIONS, contributeView, INSTRUCTIONS, NARRATE, SAVE_SUMMARY } from "@erark/session";
import { DAY_CLOCK_VIEW, formatDayClock, getDayClock } from "./shared.ts";

export { DAY_CLOCK_VIEW, type DayClockView, formatDayClock, getDayClock } from "./shared.ts";

const WAIT_ACTION = "day_cycle.wait";

export const dayCyclePlugin: PluginDef = definePlugin({
  id: "day_cycle",
  requires: [],
  contributions: [
    contribute(SAVE_SUMMARY, "day_cycle.clock", (r) => formatDayClock(getDayClock(r.clock))),
    contributeView(DAY_CLOCK_VIEW, (r) => getDayClock(r.clock)),
    contribute(ACTIONS, WAIT_ACTION, { duration: (_r, _actor, unit) => (unit === "hour" ? 60 : 5), end: () => {} }),
    contribute(INSTRUCTIONS, WAIT_ACTION, () => [
      { id: WAIT_ACTION, label: "等待五分钟", action: WAIT_ACTION },
      { id: "day_cycle.wait_1_hour", label: "等待一个小时", action: WAIT_ACTION, args: "hour" },
    ]),
    contribute(NARRATE, WAIT_ACTION, (r, ctx) => {
      if (!ctx.report.settled.some((s) => s.who === r.playerId && s.activity.action === WAIT_ACTION)) return null;
      return {
        kind: "story",
        facts: { now: ctx.afterNow, actor: r.playerId, action: WAIT_ACTION },
        notice: [{ kind: "text", text: "你在原地消磨了一会儿时间。" }],
      };
    }),
  ],
});

export default dayCyclePlugin;
