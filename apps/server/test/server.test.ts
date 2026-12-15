import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { request as httpRequest } from "node:http";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { PassThrough, Readable } from "node:stream";
import test from "node:test";
import { promisify } from "node:util";
import { contribute, definePlugin } from "@erark/base";
import type { Frame } from "@erark/protocol";
import { ACTIONS, INSTRUCTIONS, NARRATE, NEW_GAME, STATS } from "@erark/session";
import { runCli } from "../src/cli.ts";
import { createSessionFromConfig, DEFAULT_CONFIG_PATH, loadEnabledPluginIds, startServer } from "../src/server.ts";

const execFileAsync = promisify(execFile);

function makeSamplePlugin() {
  return definePlugin({
    id: "sample",
    contributions: [
      contribute(NEW_GAME, "sample.init", (w) => {
        w.addActor("e1");
      }),
      contribute(ACTIONS, "sample.step", {
        id: "sample.step",
        owner: "sample",
        duration: () => 5,
        end: () => {},
      }),
      contribute(ACTIONS, "sample.fail", {
        id: "sample.fail",
        owner: "sample",
        duration: () => 1,
        end: () => {
          throw new Error("kernel fail");
        },
      }),
      contribute(INSTRUCTIONS, "sample.choices", () => [
        { id: "step", label: "Advance", action: "sample.step" },
        { id: "fail", label: "Crash", action: "sample.fail" },
      ]),
      contribute(STATS, "sample.stats", (r) => [
        { target: "e1", targetName: "Entity 1", stat: "sample.meter", label: "Meter", value: r.clock },
      ]),
      contribute(NARRATE, "sample.narrate", (r, ctx) => {
        if (!ctx.report.settled.some((s) => s.activity.action === "sample.step")) return null;
        return {
          kind: "story",
          facts: { now: ctx.afterNow, actor: r.playerId, action: "sample.step" },
          notice: [{ kind: "text", text: "Stepped forward." }],
        };
      }),
    ],
  });
}

test("HTTP server serves static files with strict containment and handles POST /rpc 200, 409, 400, 500", async (t) => {
  const root = await mkdtemp(join(tmpdir(), "erark-server-test-"));
  t.after(() => rm(root, { recursive: true, force: true }));

  const distDir = join(root, "dist");
  const siblingDir = join(root, "dist-sibling");
  const configPath = join(root, "plugins.json");
  await mkdir(distDir, { recursive: true });
  await mkdir(siblingDir, { recursive: true });
  await writeFile(join(distDir, "index.html"), "<!doctype html><h1>ok</h1>");
  await writeFile(join(siblingDir, "secret.txt"), "top-secret");
  await writeFile(configPath, JSON.stringify({ enabled: ["sample"] }));

  const running = await startServer({
    plugins: [makeSamplePlugin()],
    configPath,
    distDir,
  });
  t.after(() => running.close());

  const home = await fetch(running.url);
  assert.equal(home.status, 200);
  assert.match(home.headers.get("content-type") ?? "", /text\/html/);
  assert.equal(await home.text(), "<!doctype html><h1>ok</h1>");

  const rawGet = (path: string) =>
    new Promise<number>((ok, fail) => {
      const req = httpRequest({ host: "127.0.0.1", port: running.port, path, method: "GET" }, (res) => {
        res.resume();
        ok(res.statusCode ?? 0);
      });
      req.on("error", fail);
      req.end();
    });

  assert.equal(await rawGet("/../dist-sibling/secret.txt"), 403);
  assert.equal(await rawGet("/."), 403);
  assert.equal(await rawGet("/%2e%2e%2fdist-sibling%2fsecret.txt"), 403);
  const missing = await fetch(`${running.url}nope.js`);
  assert.equal(missing.status, 404);

  const post = (body: unknown) =>
    fetch(`${running.url}rpc`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: typeof body === "string" ? body : JSON.stringify(body),
    });

  const badMedia = await fetch(`${running.url}rpc`, {
    method: "POST",
    headers: { "content-type": "text/plain" },
    body: JSON.stringify({ t: "hello" }),
  });
  assert.equal(badMedia.status, 415);

  const bad = await post("{bad json");
  assert.equal(bad.status, 400);

  const helloRes = await post({ t: "hello" });
  assert.equal(helloRes.status, 200);
  const helloFrame = (await helloRes.json()) as Frame;
  assert.deepEqual(helloFrame.enabledPlugins, ["sample"]);
  assert.equal(helloFrame.snapshot.rev, 0);

  const actRes = await post({ t: "act", rev: 0, choice: "step" });
  assert.equal(actRes.status, 200);
  const actFrame = (await actRes.json()) as Frame;
  assert.equal(actFrame.snapshot.rev, 1);
  assert.equal(actFrame.packets.length, 2);

  const staleRes = await post({ t: "act", rev: 0, choice: "step" });
  assert.equal(staleRes.status, 409);
  const staleFrame = (await staleRes.json()) as Frame;
  assert.equal(staleFrame.offset, 0);
  assert.equal(staleFrame.snapshot.rev, 1);

  const badChoiceRes = await post({ t: "act", rev: 1, choice: "unknown" });
  assert.equal(badChoiceRes.status, 409);

  const crashRes = await post({ t: "act", rev: 1, choice: "fail" });
  assert.equal(crashRes.status, 500);
  const afterCrash = await post({ t: "hello" });
  assert.equal(afterCrash.status, 500);
});

test("config/plugins.json loads cleanly and unknown plugin IDs fail fast", () => {
  const enabled = loadEnabledPluginIds(DEFAULT_CONFIG_PATH);
  assert.ok(enabled.length >= 1);
  assert.equal(createSessionFromConfig().snapshot.rev, 0);
  assert.throws(
    () => createSessionFromConfig({ plugins: [], enabledIds: ["missing"] }),
    /Unknown enabled plugin "missing"/,
  );
});

test("CLI driver executes choices, reports 409 resync, and runs standalone smoke test", async () => {
  const session = createSessionFromConfig({ plugins: [makeSamplePlugin()], enabledIds: ["sample"] });
  const output = new PassThrough();
  let captured = "";
  output.on("data", (chunk: Buffer) => {
    captured += chunk.toString("utf8");
  });

  await runCli(session, Readable.from(["1\n", "unknown\n", "q\n"]), output);
  assert.match(captured, /\[rev=0 now=0\]/);
  assert.match(captured, /Stepped forward\./);
  assert.match(captured, /Entity 1 Meter: \+5 \(0 -> 5\)/);
  assert.match(captured, /\[resync 409\]/);

  const cliPath = resolve(import.meta.dirname, "../src/cli.ts");
  const child = execFileAsync(process.execPath, [cliPath], {
    env: { ...process.env, ERARK_PLUGINS_CONFIG: DEFAULT_CONFIG_PATH },
  });
  child.child.stdin?.end("q\n");
  const { stdout } = await child;
  assert.match(stdout, /\[rev=0 now=0\]/);
  assert.match(stdout, /1\. /);
});
