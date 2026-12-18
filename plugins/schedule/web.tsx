import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { CHARACTER_BADGES, type CharacterBadgeProps, worldWebPlugin } from "@erark/plugin-world/web";
import { useView } from "@erark/web-kit";
import { NPC_ACTIVITY_VIEW } from "./shared.ts";

function ActivityBadge({ character }: CharacterBadgeProps) {
  const activities = useView(NPC_ACTIVITY_VIEW);
  return Object.hasOwn(activities, character.id) ? (
    <span class="er-activity-badge">{activities[character.id]}</span>
  ) : null;
}

export const scheduleWebPlugin: PluginDef = definePlugin({
  id: "schedule",
  requires: [worldWebPlugin],
  contributions: [contribute(CHARACTER_BADGES, "schedule.badge", ActivityBadge)],
});

export default scheduleWebPlugin;
