import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { CHARACTER_BADGES, type CharacterBadgeProps, worldWebPlugin } from "@erark/plugin-world/web";
import { useView } from "@erark/web-kit";
import { FAVORABILITY_LABEL, FAVORABILITY_VIEW } from "./shared.ts";

export { FAVORABILITY_LABEL, FAVORABILITY_STAT, FAVORABILITY_VIEW, type FavorabilityView } from "./shared.ts";

const GRADES = [
  [100000, "EX"],
  [50000, "S"],
  [10000, "A"],
  [5000, "B"],
  [2500, "C"],
  [1000, "D"],
  [500, "E"],
  [100, "F"],
] as const;

function FavorabilityBadge({ character }: CharacterBadgeProps) {
  const values = useView(FAVORABILITY_VIEW);
  if (!Object.hasOwn(values, character.id)) return null;
  const value = values[character.id];
  if (value === undefined) return null;
  const grade = GRADES.find(([threshold]) => value >= threshold)?.[1] ?? "G";
  return (
    <span
      class="er-favorability-badge"
      data-stat="favorability"
      style={{ color: "var(--accent-pink)", fontVariantNumeric: "tabular-nums" }}
    >
      {`${FAVORABILITY_LABEL}:${Math.trunc(value)}(${grade})`}
    </span>
  );
}

export const favorabilityWebPlugin: PluginDef = definePlugin({
  id: "favorability",
  requires: [worldWebPlugin],
  contributions: [contribute(CHARACTER_BADGES, "favorability.badge", FavorabilityBadge)],
});

export default favorabilityWebPlugin;
