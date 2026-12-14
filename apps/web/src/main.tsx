import { createRpcTransport, GameProvider, GameShell } from "@erark/web-kit";
import { render } from "preact";
import { plugins } from "./plugins.ts";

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
