import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { CHARACTER_BADGES, type CharacterBadgeProps, worldWebPlugin } from "@erark/plugin-world/web";
import { useView } from "@erark/web-kit";
import { FAVORABILITY_LABEL, FAVORABILITY_VIEW } from "./shared.ts";

export { FAVORABILITY_LABEL, FAVORABILITY_STAT, FAVORABILITY_VIEW, type FavorabilityView } from "./shared.ts";

function FavorabilityBadge({ character }: CharacterBadgeProps) {
  const values = useView(FAVORABILITY_VIEW);
  if (!Object.hasOwn(values, character.id)) return null;
  const value = values[character.id];
  if (value === undefined) return null;
  return (
    <span
      class="er-favorability-badge"
      data-stat="favorability"
      style={{
        fontSize: "0.875rem",
        color: "var(--text-muted)",
        fontVariantNumeric: "tabular-nums",
      }}
    >
      {FAVORABILITY_LABEL} {value}
    </span>
  );
}

export const favorabilityWebPlugin: PluginDef = definePlugin({
  id: "favorability",
  requires: [worldWebPlugin],
  contributions: [contribute(CHARACTER_BADGES, "favorability.badge", FavorabilityBadge)],
});
