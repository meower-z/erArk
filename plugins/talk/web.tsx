import { contribute, definePlugin } from "@erark/base";
import { ACTOR_STATUS, CHARACTER_CHOICES, PREFERRED_TARGET, worldWebPlugin } from "@erark/plugin-world/web";
import {
  INTIMATE_STATUS,
  INTIMATE_VIEW,
  INVITE_H_ACTION,
  INVITE_H_LABEL,
  type IntimateView,
  inviteHChoiceId,
  RELATION_ACTIONS,
  relationChoiceId,
  TALK_LABEL,
  talkChoiceId,
} from "./shared.ts";

export { INTIMATE_STATUS, INTIMATE_VIEW, type IntimateView } from "./shared.ts";

export default definePlugin({
  id: "talk",
  requires: [worldWebPlugin],
  contributions: [
    contribute(CHARACTER_CHOICES, "talk", { id: talkChoiceId, label: TALK_LABEL }),
    ...RELATION_ACTIONS.map(({ action, label }) =>
      contribute(CHARACTER_CHOICES, action, {
        optional: true,
        label,
        id: (actor) => relationChoiceId(action, actor),
      }),
    ),
    contribute(CHARACTER_CHOICES, INVITE_H_ACTION, {
      id: inviteHChoiceId,
      label: INVITE_H_LABEL,
      optional: true,
    }),
    contribute(ACTOR_STATUS, "talk.intimate", (views, actorId) => {
      const view = views[INTIMATE_VIEW.id] as IntimateView | undefined;
      return view?.partner === actorId ? { label: INTIMATE_STATUS, active: true } : undefined;
    }),
    contribute(PREFERRED_TARGET, "talk.intimate", (views) => {
      const view = views[INTIMATE_VIEW.id] as IntimateView | undefined;
      return view?.partner ?? null;
    }),
  ],
});
