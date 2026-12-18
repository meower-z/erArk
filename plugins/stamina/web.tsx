import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { PANELS, useView } from "@erark/web-kit";
import "./status.css";
import { STAMINA_VIEW } from "./shared.ts";

function StaminaPanel() {
  const { energy, maxEnergy, fatigueLabel } = useView(STAMINA_VIEW);
  return (
    <section class="er-stamina" aria-label="博士状态">
      <h2>
        博士<small>{fatigueLabel}</small>
      </h2>
      <div>
        体力
        <meter
          aria-label="博士体力"
          min={0}
          max={maxEnergy}
          value={energy}
          aria-valuetext={`${energy}/${maxEnergy}，${fatigueLabel}`}
        />
        {energy}/{maxEnergy}
      </div>
      {["气力", "理智", "快感"].map((label) => (
        <div role="img" key={label} aria-label={`博士${label}，暂无数据`}>
          {label}
          <span />—
        </div>
      ))}
    </section>
  );
}

export const staminaWebPlugin: PluginDef = definePlugin({
  id: "stamina",
  contributions: [contribute(PANELS, STAMINA_VIEW.id, StaminaPanel)],
});

export default staminaWebPlugin;
