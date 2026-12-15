import type { PluginDef } from "@erark/base";
import { favorabilityWebPlugin } from "@erark/plugin-favorability/web";
import { worldWebPlugin } from "@erark/plugin-world/web";

export const plugins: readonly PluginDef[] = [worldWebPlugin, favorabilityWebPlugin];
