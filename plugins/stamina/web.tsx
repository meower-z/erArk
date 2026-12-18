import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { PANELS, useView } from "@erark/web-kit";
import { STAMINA_VIEW } from "./shared.ts";

function StaminaPanel() {
  const { energy, maxEnergy, fatigueLabel } = useView(STAMINA_VIEW);
  return <div class="er-stamina">{`体力 ${energy}/${maxEnergy} · ${fatigueLabel}`}</div>;
}

export const staminaWebPlugin: PluginDef = definePlugin({
  id: "stamina",
  contributions: [contribute(PANELS, STAMINA_VIEW.id, StaminaPanel)],
});

export default staminaWebPlugin;
