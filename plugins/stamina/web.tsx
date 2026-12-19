import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { companionChoiceId } from "@erark/plugin-world/shared";
import { CHARACTER_CHOICES } from "@erark/plugin-world/web";
import { FEATURED_STORIES, PANELS, RESULT_PANELS, useView } from "@erark/web-kit";
import "./status.css";
import {
  BORROW_CHOICE_PREFIX,
  BORROW_PANEL_COMMAND,
  HUNGRY,
  READ_PANEL_COMMAND,
  READ_PICK_PREFIX,
  RETURN_CHOICE_PREFIX,
  readPickPrefix,
  SHARED_ACTIVITIES,
  STAMINA_VIEW,
} from "./shared.ts";

function StaminaPanel() {
  const { energy, maxEnergy, satiety } = useView(STAMINA_VIEW);
  const amount = `${energy}/${maxEnergy}`;
  return (
    <section class="er-stamina" aria-label="博士状态">
      <h2>
        博士
        {satiety <= HUNGRY && <small>{"<饿>"}</small>}
        {energy === 0 && <small>{"<累>"}</small>}
      </h2>
      <div>
        体力
        <meter aria-label="博士体力" min={0} max={maxEnergy} value={energy} aria-valuetext={amount} />
        {amount}
      </div>
    </section>
  );
}

export const staminaWebPlugin: PluginDef = definePlugin({
  id: "stamina",
  contributions: [
    contribute(PANELS, STAMINA_VIEW.id, StaminaPanel),
    contribute(FEATURED_STORIES, "stamina.read", true),
    contribute(CHARACTER_CHOICES, "stamina.food_bag", {
      solo: "stamina.food_bag",
      label: "食物背包",
      id: (actor) => companionChoiceId("stamina.food_bag", actor),
    }),
    contribute(RESULT_PANELS, "stamina.food_bag", {
      owns: (id) => id === "stamina.eat" || id.startsWith("stamina.eat."),
      matches: (packet, id) => {
        const wanted = packet.facts.target ? companionChoiceId("stamina.eat", packet.facts.target) : "stamina.eat";
        return id === wanted;
      },
    }),
    contribute(RESULT_PANELS, "stamina.fridge", {
      owns: (id) => id === "stamina.store_food" || id === "stamina.take_food",
    }),
    contribute(RESULT_PANELS, BORROW_PANEL_COMMAND, {
      owns: (id) => id.startsWith(BORROW_CHOICE_PREFIX) || id.startsWith(RETURN_CHOICE_PREFIX),
    }),
    contribute(RESULT_PANELS, READ_PANEL_COMMAND, {
      owns: (id) => id.startsWith(READ_PICK_PREFIX),
      matches: (packet, id) => id.startsWith(readPickPrefix(packet.facts.target)),
    }),
    contribute(CHARACTER_CHOICES, READ_PANEL_COMMAND, {
      solo: READ_PANEL_COMMAND,
      group: "stamina.read",
      label: SHARED_ACTIVITIES.read,
      id: (actor) => companionChoiceId(READ_PANEL_COMMAND, actor),
    }),
    ...Object.entries(SHARED_ACTIVITIES)
      .filter(([kind]) => kind !== "eat")
      .map(([kind, label]) => {
        const solo = `stamina.${kind}`;
        return contribute(CHARACTER_CHOICES, solo, { solo, label, id: (actor) => companionChoiceId(solo, actor) });
      }),
  ],
});

export default staminaWebPlugin;
