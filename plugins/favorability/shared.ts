import { defineView, type ViewKey } from "@erark/protocol";

export const FAVORABILITY_STAT = "favorability.value";
export const FAVORABILITY_LABEL = "好感度";

export type FavorabilityView = {
  readonly [actorId: string]: number;
};

export const FAVORABILITY_VIEW: ViewKey<FavorabilityView> = defineView<FavorabilityView>("favorability.values");
