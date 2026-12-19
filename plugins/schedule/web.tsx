import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { ACTOR_STATUS, CHARACTER_CHOICES, PREFERRED_TARGET, worldWebPlugin } from "@erark/plugin-world/web";
import {
  END_FOLLOW_ACTION,
  END_FOLLOW_LABEL,
  endFollowChoiceId,
  FOLLOW_ACTION,
  FOLLOW_LABEL,
  FOLLOW_VIEW,
  type FollowView,
  followChoiceId,
} from "./shared.ts";

export { FOLLOW_VIEW, type FollowView, NPC_ACTIVITY_VIEW, type NpcActivityView } from "./shared.ts";

export const scheduleWebPlugin: PluginDef = definePlugin({
  id: "schedule",
  requires: [worldWebPlugin],
  contributions: [
    contribute(CHARACTER_CHOICES, FOLLOW_ACTION, {
      id: followChoiceId,
      label: FOLLOW_LABEL,
      optional: true,
      group: FOLLOW_ACTION,
    }),
    contribute(CHARACTER_CHOICES, END_FOLLOW_ACTION, {
      id: endFollowChoiceId,
      label: END_FOLLOW_LABEL,
      optional: true,
      group: FOLLOW_ACTION,
    }),
    contribute(ACTOR_STATUS, "schedule.status", (views, actorId) => {
      const view = views[FOLLOW_VIEW.id] as FollowView | undefined;
      const label = view?.activities[actorId];
      if (!label) return undefined;
      return view.follower === actorId ? { label, active: true } : { label };
    }),
    contribute(PREFERRED_TARGET, "schedule.follower", (views) => {
      const view = views[FOLLOW_VIEW.id] as FollowView | undefined;
      return view?.follower ?? null;
    }),
  ],
});

export default scheduleWebPlugin;
