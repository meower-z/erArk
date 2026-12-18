import { contribute, definePlugin } from "@erark/base";
import { CHARACTER_CHOICES, worldWebPlugin } from "@erark/plugin-world/web";
import { talkChoiceId } from "./shared.ts";

export default definePlugin({
  id: "talk",
  requires: [worldWebPlugin],
  contributions: [contribute(CHARACTER_CHOICES, "talk", { id: talkChoiceId, label: "交谈" })],
});
