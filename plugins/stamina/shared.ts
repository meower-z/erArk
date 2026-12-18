import { defineView, type ViewKey } from "@erark/protocol";

export type StaminaView = {
  readonly energy: number;
  readonly maxEnergy: number;
  readonly level: "fresh" | "tired" | "exhausted";
  readonly fatigueLabel: string;
  readonly sleepCount: number;
};

export const STAMINA_VIEW: ViewKey<StaminaView> = defineView<StaminaView>("stamina.status");
