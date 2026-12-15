import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { type EntityId, entityField, type TriggerView, type WriteHandle } from "@erark/kernel";
import { nameOf, npcs, worldPlugin } from "@erark/plugin-world";
import { contributeView, FIELDS, STATS } from "@erark/session";
import { FAVORABILITY_LABEL, FAVORABILITY_STAT, FAVORABILITY_VIEW, type FavorabilityView } from "./shared.ts";

export { FAVORABILITY_LABEL, FAVORABILITY_STAT, FAVORABILITY_VIEW, type FavorabilityView } from "./shared.ts";

const FAVORABILITY = entityField<number>(FAVORABILITY_STAT, 0);

export function favorabilityOf(v: TriggerView, who: EntityId): number {
  return v.getEntity(FAVORABILITY, who);
}

export function addFavorability(w: WriteHandle, who: EntityId, delta: number): number {
  if (!Number.isFinite(delta)) throw new TypeError("Favorability delta must be a finite number");
  if (who === w.playerId || !w.hasActor(who)) {
    throw new RangeError(`Cannot change favorability for non-NPC actor "${who}"`);
  }
  const current = favorabilityOf(w, who);
  if (delta === 0) return current;
  const raw = current + delta;
  if (!Number.isFinite(raw)) throw new RangeError(`Favorability overflow for "${who}"`);
  const next = raw === 0 ? 0 : raw;
  w.setEntity(FAVORABILITY, who, next);
  return next;
}

function buildFavorabilityView(v: TriggerView): FavorabilityView {
  const byActor = Object.create(null) as Record<string, number>;
  for (const id of npcs(v)) {
    byActor[id] = favorabilityOf(v, id);
  }
  return byActor;
}

export const favorabilityPlugin: PluginDef = definePlugin({
  id: "favorability",
  requires: [worldPlugin],
  contributions: [
    contribute(FIELDS, FAVORABILITY.id, FAVORABILITY),
    contribute(STATS, "favorability.stats", (r) =>
      npcs(r).map((id) => ({
        target: id,
        targetName: nameOf(r, id),
        stat: FAVORABILITY_STAT,
        label: FAVORABILITY_LABEL,
        value: favorabilityOf(r, id),
      })),
    ),
    contributeView(FAVORABILITY_VIEW, buildFavorabilityView),
  ],
});

export default favorabilityPlugin;
