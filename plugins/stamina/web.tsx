import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { companionChoiceId } from "@erark/plugin-world/shared";
import { CHARACTER_CHOICES } from "@erark/plugin-world/web";
import { FEATURED_STORIES, PANELS, useView } from "@erark/web-kit";
import "./status.css";
import { STAMINA_VIEW } from "./shared.ts";

function StaminaPanel() {
  const { pendingWork, energy, maxEnergy, fatigueLabel, satiety, maxSatiety, satietyLabel } = useView(STAMINA_VIEW);
  const meters = [
    ["体力", energy, maxEnergy, fatigueLabel],
    ["饱腹", satiety, maxSatiety, satietyLabel],
  ] as const;
  return (
    <section class="er-stamina" aria-label="博士状态">
      <h2>
        博士<small>{fatigueLabel}</small>
      </h2>
      {meters.map(([name, value, max, label]) => (
        <div key={name}>
          {name}
          <meter
            aria-label={`博士${name}`}
            min={0}
            max={max}
            value={value}
            aria-valuetext={`${value}/${max}，${label}`}
          />
          {value}/{max}
        </div>
      ))}
      <div>
        今日公务<small>{pendingWork ? `待办 ${pendingWork} 项` : "已完成"}</small>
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
  contributions: [
    contribute(PANELS, STAMINA_VIEW.id, StaminaPanel),
    contribute(FEATURED_STORIES, "stamina.read", true),
    ...Object.entries({
      "stamina.work": "共同办公",
      "stamina.meal": "一起吃饭",
      "stamina.read": "一起阅读",
      "stamina.chess": "下棋",
      "stamina.exercise": "一起锻炼",
      "stamina.movie": "一起看电影",
      "stamina.deck_walk": "一起散步",
      "stamina.garden_walk": "一起散步",
    }).map(([solo, label]) =>
      contribute(CHARACTER_CHOICES, solo, { solo, label, id: (actor) => companionChoiceId(solo, actor) }),
    ),
  ],
});

export default staminaWebPlugin;
