import type { PluginDef } from "@erark/base";
import { favorabilityPlugin } from "@erark/plugin-favorability";
import { worldPlugin } from "@erark/plugin-world";

export const plugins: readonly PluginDef[] = [worldPlugin, favorabilityPlugin];
