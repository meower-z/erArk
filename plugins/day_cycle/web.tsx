import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { CLOCK_HEADER, useView } from "@erark/web-kit";
import { DAY_CLOCK_VIEW, dayClockParts } from "./shared.ts";

function DayClock() {
  const [day, time, period] = dayClockParts(useView(DAY_CLOCK_VIEW));
  return (
    <time>
      {day} <b>{time}</b> {period}
    </time>
  );
}

export const dayCycleWebPlugin: PluginDef = definePlugin({
  id: "day_cycle",
  contributions: [contribute(CLOCK_HEADER, DAY_CLOCK_VIEW.id, DayClock)],
});

export default dayCycleWebPlugin;
