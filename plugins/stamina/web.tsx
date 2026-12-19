import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { companionChoiceId } from "@erark/plugin-world/shared";
import { CHARACTER_CHOICES } from "@erark/plugin-world/web";
import { FEATURED_STORIES, PANELS, RESULT_PANELS, useView } from "@erark/web-kit";
import "./status.css";
import { HUNGRY, SHARED_ACTIVITIES, STAMINA_VIEW } from "./shared.ts";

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
    ...Object.entries(SHARED_ACTIVITIES)
      .filter(([kind]) => kind !== "eat")
      .map(([kind, label]) => {
        const solo = `stamina.${kind}`;
        return contribute(CHARACTER_CHOICES, solo, { solo, label, id: (actor) => companionChoiceId(solo, actor) });
      }),
  ],
});

export default staminaWebPlugin;
