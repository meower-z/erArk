import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { Agent, request as httpRequest, type IncomingHttpHeaders } from "node:http";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { PassThrough, Readable } from "node:stream";
import test from "node:test";
import { promisify } from "node:util";
import { assemble, contribute, definePlugin } from "@erark/base";
import type { Frame } from "@erark/protocol";
import { ACTIONS, createSession, INSTRUCTIONS, NARRATE, NEW_GAME, STATS } from "@erark/session";
import { runCli } from "../src/cli.ts";
import { createSessionFromConfig, DEFAULT_CONFIG_PATH, loadPlugins, startServer } from "../src/server.ts";

const execFileAsync = promisify(execFile);

function makeSamplePlugin() {
  return definePlugin({
    id: "sample",
    contributions: [
      contribute(NEW_GAME, "sample.init", (w) => {
        w.addActor("e1");
      }),
      contribute(ACTIONS, "sample.step", {
        duration: () => 5,
        end: () => {},
      }),
      contribute(ACTIONS, "sample.fail", {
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
  await mkdir(distDir, { recursive: true });
  await mkdir(siblingDir, { recursive: true });
  await writeFile(join(distDir, "index.html"), "<!doctype html><h1>ok</h1>");
  await writeFile(join(siblingDir, "secret.txt"), "top-secret");

  const running = await startServer({ session: createSession({ assembly: assemble([makeSamplePlugin()]) }), distDir });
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

test("plugins load from plugins/<id>/index.ts in config order and invalid entries fail fast", async (t) => {
  const root = await mkdtemp(join(tmpdir(), "erark-plugins-test-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  let n = 0;
  const config = async (enabled: readonly string[]) => {
    const configPath = join(root, `plugins-${n++}.json`);
    await writeFile(configPath, JSON.stringify({ enabled }));
    return configPath;
  };

  const frame = (await createSessionFromConfig()).handle({ t: "hello" }).frame;
  assert.deepEqual(frame.enabledPlugins, [
    "world",
    "rhodes_island",
    "favorability",
    "talk",
    "day_cycle",
    "stamina",
    "schedule",
  ]);
  assert.deepEqual(
    (await loadPlugins(await config(["talk", "favorability", "world"]))).map((p) => p.id),
    ["talk", "favorability", "world"],
  );
  const worldOnly = await createSessionFromConfig({ configPath: await config(["world"]) });
  assert.deepEqual(worldOnly.handle({ t: "hello" }).frame.enabledPlugins, ["world"]);

  await assert.rejects(loadPlugins(await config(["missing"])), /Unknown enabled plugin "missing"/);
  await assert.rejects(
    loadPlugins(await config(["../plugins/world"])),
    /Unknown enabled plugin "\.\.\/plugins\/world"/,
  );
  await assert.rejects(
    createSessionFromConfig({ configPath: await config(["world", "world"]) }),
    /Duplicate plugin id "world"/,
  );

  const pluginsDir = join(root, "plugins");
  await mkdir(join(pluginsDir, "alpha"), { recursive: true });
  await mkdir(join(pluginsDir, "bare"), { recursive: true });
  await writeFile(join(pluginsDir, "alpha", "index.ts"), 'export default { id: "beta" };\n');
  await writeFile(join(pluginsDir, "bare", "index.ts"), "export const id = 1;\n");
  await writeFile(join(pluginsDir, "loose"), "");
  await assert.rejects(loadPlugins(await config(["loose"]), pluginsDir), /Unknown enabled plugin "loose"/);
  await assert.rejects(
    loadPlugins(await config(["alpha"]), pluginsDir),
    /"alpha" must default-export a plugin with id "alpha"/,
  );
  await assert.rejects(
    loadPlugins(await config(["bare"]), pluginsDir),
    /"bare" must default-export a plugin with id "bare"/,
  );
});

test("talk starts and talks cleanly from config with favorability disabled", async (t) => {
  const root = await mkdtemp(join(tmpdir(), "erark-talk-only-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const configPath = join(root, "plugins.json");
  await writeFile(configPath, JSON.stringify({ enabled: ["world", "rhodes_island", "talk"] }));
  const session = await createSessionFromConfig({ configPath });
  assert.deepEqual(session.handle({ t: "hello" }).frame.enabledPlugins, ["world", "rhodes_island", "talk"]);
  for (const choice of [
    "world.move.corridor",
    "world.move.core_gate",
    "world.move.medical_gate",
    "world.move.leisure_gate",
    "world.move.hall_a",
    "world.move.canteen",
  ]) {
    assert.equal(session.handle({ t: "act", rev: session.snapshot.rev, choice }).status, 200);
  }
  const lines = new Set<string>();
  for (let i = 0; i < 2; i += 1) {
    const res = session.handle({ t: "act", rev: session.snapshot.rev, choice: "talk.talk.amiya" });
    assert.equal(res.status, 200);
    assert.deepEqual(
      res.frame.packets.map((p) => p.kind),
      ["story"],
    );
    const packet = res.frame.packets[0];
    assert.ok(packet?.kind === "story" && packet.story && packet.story.length > 0);
    assert.equal(
      packet.story.every((item) => item.kind === "text"),
      true,
    );
    const rendered = packet.story.map((item) => item.text).join("\n");
    assert.doesNotMatch(rendered, /\{[^}]+\}/);
    lines.add(rendered);
  }
  assert.equal(lines.size, 2);
  assert.equal(session.crashed, false);
  session.verifyIndexes();
});

test("CLI driver executes choices, reports 409 resync, and runs standalone smoke test", async () => {
  const session = createSession({ assembly: assemble([makeSamplePlugin()]) });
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

interface RawResponse {
  readonly status: number;
  readonly headers: IncomingHttpHeaders;
  readonly body: string;
}

function padJson(msg: unknown, targetBytes: number): string {
  const base = JSON.stringify(msg);
  assert.ok(Buffer.byteLength(base) <= targetBytes);
  return base + " ".repeat(targetBytes - Buffer.byteLength(base));
}

function sendRpc(
  port: number,
  agent: Agent,
  payload: string,
  options: { readonly contentType?: string; readonly finish?: boolean } = {},
): Promise<RawResponse> {
  const { contentType = "application/json", finish = true } = options;
  return new Promise<RawResponse>((ok, fail) => {
    let settled = false;
    let gotResponse = false;
    const done = (fn: () => void) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      fn();
    };
    const req = httpRequest(
      {
        host: "127.0.0.1",
        port,
        agent,
        path: "/rpc",
        method: "POST",
        headers: {
          "content-type": contentType,
          ...(finish ? { "content-length": String(Buffer.byteLength(payload)) } : {}),
        },
      },
      (res) => {
        gotResponse = true;
        const chunks: Buffer[] = [];
        res.on("data", (chunk: Buffer) => chunks.push(chunk));
        res.on("error", (err) => done(() => fail(err)));
        res.on("end", () => {
          const body = Buffer.concat(chunks).toString("utf8");
          if (!finish) req.destroy();
          done(() => ok({ status: res.statusCode ?? 0, headers: res.headers, body }));
        });
      },
    );
    const timer = setTimeout(() => {
      req.destroy();
      done(() => fail(new Error("Timed out waiting for /rpc response")));
    }, 2_000);
    req.on("error", (err) => {
      if (!gotResponse) done(() => fail(err));
    });
    if (finish) {
      req.end(payload);
    } else {
      req.write(payload);
    }
  });
}

function assertTooLarge413(res: RawResponse): void {
  assert.equal(res.status, 413);
  assert.equal(res.headers["content-type"], "application/json; charset=utf-8");
  assert.equal(res.headers.connection, "close");
  assert.deepEqual(JSON.parse(res.body), { error: "request body too large" });
}

test("POST /rpc enforces 65,536 B body limit with immediate 413 without mutating session", async (t) => {
  const session = createSession({ assembly: assemble([makeSamplePlugin()]) });
  const running = await startServer({ session });
  const agent = new Agent({ keepAlive: true });
  let abortedBeforeReply = 0;
  running.server.on("request", (req, res) => {
    req.on("aborted", () => {
      if (!res.headersSent) abortedBeforeReply += 1;
    });
  });
  t.after(async () => {
    agent.destroy();
    await running.close();
  });

  const actMsg = { t: "act", rev: 0, choice: "step" };

  await t.test("accepts 65,535 B and 65,536 B JSON bodies", async () => {
    for (const size of [65_535, 65_536]) {
      const okRes = await sendRpc(running.port, agent, padJson({ t: "hello" }, size));
      assert.equal(okRes.status, 200);
      const frame = JSON.parse(okRes.body) as Frame;
      assert.equal(frame.snapshot.rev, 0);
    }
  });

  await t.test("rejects 65,537 B JSON body with 413 and connection: close", async () => {
    assertTooLarge413(await sendRpc(running.port, agent, padJson(actMsg, 65_537)));
    assert.equal(abortedBeforeReply, 0);
    assert.equal(session.snapshot.rev, 0);
  });

  await t.test("rejects 256 KiB complete POST with 413", async () => {
    assertTooLarge413(await sendRpc(running.port, agent, padJson(actMsg, 256 * 1024)));
    assert.equal(abortedBeforeReply, 0);
    assert.equal(session.snapshot.rev, 0);
  });

  await t.test("rejects 70 KiB unfinished streaming upload immediately with 413", async () => {
    assertTooLarge413(await sendRpc(running.port, agent, padJson(actMsg, 70 * 1024), { finish: false }));
    assert.equal(abortedBeforeReply, 0);
    assert.equal(session.snapshot.rev, 0);
  });

  await t.test("returns 415 control for non-JSON oversized body", async () => {
    const nonJsonRes = await sendRpc(running.port, agent, padJson(actMsg, 70 * 1024), { contentType: "text/plain" });
    assert.equal(nonJsonRes.status, 415);
    assert.deepEqual(JSON.parse(nonJsonRes.body), { error: "unsupported media type" });
    assert.equal(session.snapshot.rev, 0);
  });

  await t.test("leaves session unchanged and serves subsequent valid /rpc", async () => {
    const helloAfter = await sendRpc(running.port, agent, JSON.stringify({ t: "hello" }));
    assert.equal(helloAfter.status, 200);
    assert.equal((JSON.parse(helloAfter.body) as Frame).snapshot.rev, 0);

    const actAfter = await sendRpc(running.port, agent, JSON.stringify(actMsg));
    assert.equal(actAfter.status, 200);
    const actFrame = JSON.parse(actAfter.body) as Frame;
    assert.equal(actFrame.snapshot.rev, 1);
    assert.equal(actFrame.packets.length, 2);
  });
});
