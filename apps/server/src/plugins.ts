import type { PluginDef } from "@erark/base";
import { favorabilityPlugin } from "@erark/plugin-favorability";
import { talkPlugin } from "@erark/plugin-talk";
import { worldPlugin } from "@erark/plugin-world";

export const plugins: readonly PluginDef[] = [worldPlugin, favorabilityPlugin, talkPlugin];
