import { defineView, type ViewKey } from "@erark/protocol";

export type NpcActivityView = Readonly<Record<string, string>>;
export const NPC_ACTIVITY_VIEW: ViewKey<NpcActivityView> = defineView<NpcActivityView>("schedule.activity");
