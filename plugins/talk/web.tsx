import { contribute, definePlugin } from "@erark/base";
import { CHARACTER_CHOICES, worldWebPlugin } from "@erark/plugin-world/web";
import { RELATION_ACTIONS, relationChoiceId, TALK_LABEL, talkChoiceId } from "./shared.ts";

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
  ],
});
