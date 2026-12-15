/// <reference types="vite/client" />
import type { PluginDef } from "@erark/base";
import { createRpcTransport, GameProvider, GameShell } from "@erark/web-kit";
import { render } from "preact";

const found = import.meta.glob<PluginDef | undefined>("../../../plugins/*/web.tsx", { eager: true, import: "default" });
const plugins = Object.entries(found).map(([path, plugin]) => {
  if (!plugin || plugin.id !== path.split("/").at(-2)) throw new Error(`${path}: default export id must match folder`);
  return plugin;
});

const root = document.getElementById("app");
if (root === null) {
  throw new Error('Missing "#app" mount element');
}

const send = createRpcTransport("./rpc");

render(
  <GameProvider send={send} plugins={plugins}>
    <GameShell />
  </GameProvider>,
  root,
);
