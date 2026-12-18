import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { CLOCK_HEADER, useView } from "@erark/web-kit";
import { DAY_CLOCK_VIEW, formatDayClock } from "./shared.ts";

function DayClock() {
  return <time>{formatDayClock(useView(DAY_CLOCK_VIEW))}</time>;
}

export const dayCycleWebPlugin: PluginDef = definePlugin({
  id: "day_cycle",
  contributions: [contribute(CLOCK_HEADER, DAY_CLOCK_VIEW.id, DayClock)],
});

export default dayCycleWebPlugin;
