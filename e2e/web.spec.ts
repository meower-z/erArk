import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { extname, join, resolve, sep } from "node:path";
import test from "node:test";
import { promisify } from "node:util";
import { chromium } from "playwright-core";
import type { ClientMsg, Frame, StoryPacket, SummaryPacket, TurnPacket } from "../packages/protocol/src/index.ts";

const execFileAsync = promisify(execFile);
const REPO_ROOT = resolve(import.meta.dirname, "..");
const MIME: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
};

function launchBrowser() {
  const executablePath = process.env.CHROMIUM_PATH;
  return chromium.launch(executablePath ? { executablePath, headless: true } : { headless: true });
}

async function startServer(
  distDir: string,
  prefix: string,
  onRpc: (msg: ClientMsg) => { readonly status: number; readonly body: Frame | string },
) {
  const server = createServer(async (req: IncomingMessage, res: ServerResponse) => {
    const path = (req.url ?? "/").split("?")[0] ?? "/";
    if (req.method === "POST" && path === `${prefix}/rpc`) {
      const chunks: Buffer[] = [];
      for await (const c of req) chunks.push(Buffer.isBuffer(c) ? c : Buffer.from(c));
      const reply = onRpc(JSON.parse(Buffer.concat(chunks).toString("utf8")) as ClientMsg);
      const isText = typeof reply.body === "string";
      res.writeHead(reply.status, {
        "content-type": isText ? "text/plain; charset=utf-8" : "application/json; charset=utf-8",
      });
      res.end(isText ? reply.body : JSON.stringify(reply.body));
      return;
    }
    if (req.method === "GET" && path.startsWith(`${prefix}/`)) {
      const filePath = resolve(distDir, path.slice(`${prefix}/`.length) || "index.html");
      if (filePath !== distDir && !filePath.startsWith(`${distDir}${sep}`)) {
        res.writeHead(403);
        res.end();
        return;
      }
      try {
        res.writeHead(200, { "content-type": MIME[extname(filePath)] ?? "application/octet-stream" });
        res.end(await readFile(filePath));
      } catch {
        res.writeHead(404);
        res.end("not found");
      }
      return;
    }
    res.writeHead(404);
    res.end("not found");
  });
  await new Promise<void>((ok) => server.listen(0, "127.0.0.1", ok));
  const addr = server.address();
  assert(addr !== null && typeof addr !== "string");
  return {
    url: `http://127.0.0.1:${addr.port}${prefix}/`,
    close: () =>
      new Promise<void>((ok, fail) => {
        server.close((err) => (err ? fail(err) : ok()));
        server.closeAllConnections();
      }),
  };
}

async function buildPanelHarness(): Promise<{ readonly dir: string; readonly distDir: string }> {
  const dir = await mkdtemp(join(tmpdir(), "erark-web-e2e-"));
  const distDir = join(dir, "dist");
  const webRequire = createRequire(resolve(REPO_ROOT, "apps/web/package.json"));

  await writeFile(
    join(dir, "index.html"),
    `<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8" /><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" /><meta name="color-scheme" content="dark" /><title>erArk 测试</title><link rel="icon" href="data:," /><link rel="stylesheet" href="./style.css" /></head><body><div id="app"></div><script type="module" src="./entry.tsx"></script></body></html>`,
  );
  await writeFile(join(dir, "style.css"), await readFile(resolve(REPO_ROOT, "apps/web/src/style.css"), "utf8"));
  await writeFile(
    join(dir, "entry.tsx"),
    `import { contribute, definePlugin } from "@erark/base";
import { defineView } from "@erark/protocol";
import { CLOCK_HEADER, createRpcTransport, DividerRule, GameProvider, GameShell, PANELS, SectionRule, useView } from "@erark/web-kit";
import { render } from "preact";

const TEST_VIEW = defineView<{ readonly heading: string; readonly detail: string }>("test.panel");
function SamplePanel() {
  const d = useView(TEST_VIEW);
  return (
    <div data-testid="sample-panel">
      <SectionRule title={d.heading} />
      <p style={{ margin: 0, color: "var(--text-muted)", fontSize: "0.9375rem" }}>{d.detail}</p>
      <DividerRule />
    </div>
  );
}
const sample = definePlugin({ id: "sample", contributions: [
  contribute(PANELS, "sample.main", SamplePanel),
  contribute(CLOCK_HEADER, "sample.first", () => <time>01:00</time>),
  contribute(CLOCK_HEADER, "sample.last", () => <time>02:00</time>),
] });
render(<GameProvider send={createRpcTransport("./rpc")} plugins={[sample]}><GameShell /></GameProvider>, document.getElementById("app")!);
`,
  );
  await writeFile(
    join(dir, "vite.config.mjs"),
    `export default {
  root: ${JSON.stringify(dir)},
  base: "./",
  esbuild: { jsx: "automatic", jsxImportSource: "preact" },
  resolve: {
    alias: {
      "@erark/base": ${JSON.stringify(resolve(REPO_ROOT, "packages/base/src/index.ts"))},
      "@erark/protocol": ${JSON.stringify(resolve(REPO_ROOT, "packages/protocol/src/index.ts"))},
      "@erark/web-kit": ${JSON.stringify(resolve(REPO_ROOT, "packages/web-kit/src/index.tsx"))},
      "preact/hooks": ${JSON.stringify(webRequire.resolve("preact/hooks"))},
      "preact/jsx-runtime": ${JSON.stringify(webRequire.resolve("preact/jsx-runtime"))},
      "preact": ${JSON.stringify(webRequire.resolve("preact"))},
    },
  },
  build: { outDir: ${JSON.stringify(distDir)}, emptyOutDir: true },
};
`,
  );
  await execFileAsync(
    "pnpm",
    ["--filter", "@erark/web", "exec", "vite", "build", "--config", join(dir, "vite.config.mjs")],
    {
      cwd: REPO_ROOT,
    },
  );
  return { dir, distDir };
}

test("apps/web dist renders behind path prefix, handles choices, 409 resync, reload replay, and crash banner", async (t) => {
  const history: TurnPacket[] = [];
  let rev = 0;
  let now = 0;
  let failNext = false;
  let choices = [
    { id: "first", label: "执行记录" },
    { id: "conflict", label: "触发同步" },
  ];
  const p1: readonly TurnPacket[] = [
    {
      kind: "story",
      facts: { now: 5, actor: "p1", action: "demo.first" },
      notice: [{ kind: "text", text: "完成了第一项操作。" }],
      story: [{ kind: "speech", speaker: "向导", text: "系统运行正常。" }],
    } satisfies StoryPacket,
    {
      kind: "summary",
      now: 5,
      deltas: [{ target: "n1", targetName: "向导", stat: "trust", label: "记录值", before: 0, after: 1, delta: 1 }],
    } satisfies SummaryPacket,
  ];
  const p2: StoryPacket = {
    kind: "story",
    facts: { now: 15, actor: "p1", action: "demo.sync" },
    story: [{ kind: "text", text: "已在最新状态下同步记录。" }],
  };

  const server = await startServer(resolve(REPO_ROOT, "apps/web/dist"), "/prefix/sub", (msg) => {
    if (failNext) return { status: 500, body: "server crashed" };
    if (msg.t === "hello") {
      return {
        status: 200,
        body: { enabledPlugins: [], snapshot: { rev, now, views: {}, choices }, packets: history, offset: 0 },
      };
    }
    assert.equal(msg.t, "act");
    if (msg.choice === "first") {
      const offset = history.length;
      rev += 1;
      now += 5;
      history.push(...p1);
      choices = [{ id: "conflict", label: "触发同步" }];
      return {
        status: 200,
        body: { enabledPlugins: [], snapshot: { rev, now, views: {}, choices }, packets: p1, offset },
      };
    }
    rev += 2;
    now += 10;
    history.push(p2);
    choices = [{ id: "crash", label: "断开连接" }];
    return {
      status: 409,
      body: { enabledPlugins: [], snapshot: { rev, now, views: {}, choices }, packets: history, offset: 0 },
    };
  });
  const browser = await launchBrowser();
  t.after(async () => {
    try {
      await browser.close();
    } finally {
      await server.close();
    }
  });
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
  page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  await page.goto(server.url, { waitUntil: "networkidle" });
  await page.getByRole("button", { name: "执行记录" }).waitFor();
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:00");

  await page.getByRole("button", { name: "执行记录" }).click();
  await page.locator('.er-packet[data-packet="story"]').waitFor();
  assert.equal(await page.locator('.er-packet[data-packet="summary"]').count(), 1);
  assert.equal(await page.locator(".er-tail").count(), 1);
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:05");
  assert.match((await page.locator(".er-log").textContent()) ?? "", /向导：「系统运行正常。」/);
  assert.deepEqual(consoleErrors, []);

  await page.getByRole("button", { name: "触发同步" }).click();
  await page.getByRole("button", { name: "断开连接" }).waitFor();
  await page.getByRole("button", { name: "行动记录" }).click();
  assert.equal(await page.getByRole("dialog").locator(".er-packet").count(), 3);
  await page.keyboard.press("Escape");

  consoleErrors.length = 0;
  await page.reload({ waitUntil: "networkidle" });
  await page.getByRole("button", { name: "断开连接" }).waitFor();
  await page.getByRole("button", { name: "行动记录" }).click();
  assert.equal(await page.getByRole("dialog").locator(".er-packet").count(), 3);
  await page.keyboard.press("Escape");
  assert.deepEqual(consoleErrors, []);

  failNext = true;
  await page.getByRole("button", { name: "断开连接" }).click();
  await page.getByRole("alert").waitFor();
  assert.equal(await page.getByRole("alert").textContent(), "后端已停止运行");
  await page.getByRole("button", { name: "行动记录" }).click();
  assert.equal(await page.getByRole("dialog").locator(".er-packet").count(), 3);
  await page.keyboard.press("Escape");
  assert.deepEqual(pageErrors, []);
});

test("web-kit PANELS atomic overwrite, desktop/mobile layout checks, and enabledPlugins toggle-off", async (t) => {
  const harness = await buildPanelHarness();
  t.after(() => rm(harness.dir, { recursive: true, force: true }));

  let stage: 0 | 1 = 0;
  let enabledPlugins: readonly string[] = ["sample"];
  const history: TurnPacket[] = [];
  const viewFor = (s: 0 | 1) =>
    s === 0
      ? { heading: "阶段甲", detail: "当前位于初始面板，等待下一步操作。" }
      : { heading: "阶段乙", detail: "当前位于第二面板，上一面板已被整体替换。" };

  const server = await startServer(harness.distDir, "", (msg) => {
    if (msg.t === "act" && msg.choice === "switch") {
      stage = 1;
      const offset = history.length;
      const turn: readonly TurnPacket[] = [
        {
          kind: "story",
          facts: { now: 10, actor: "p1", action: "demo.switch" },
          notice: [{ kind: "text", text: "已切换到第二阶段。" }],
          story: [
            { kind: "text", text: "走廊尽头的灯光安静地亮着，空气里带着微凉的气息。" },
            { kind: "speech", speaker: "测试角色", text: "各项状态已经就绪，可以继续下一步。" },
          ],
        },
        {
          kind: "summary",
          now: 10,
          deltas: [
            { target: "c1", targetName: "测试角色", stat: "m1", label: "指标甲", before: 0, after: 1, delta: 1 },
            { target: "c1", targetName: "测试角色", stat: "m2", label: "指标乙", before: 5, after: 4, delta: -1 },
          ],
        },
      ];
      history.push(...turn);
      return {
        status: 200,
        body: {
          enabledPlugins,
          snapshot: {
            rev: 1,
            now: 10,
            views: { "test.panel": viewFor(1) },
            choices: [
              { id: "opt_a", label: "查看下一条记录" },
              { id: "opt_b", label: "返回上一处" },
            ],
          },
          packets: turn,
          offset,
        },
      };
    }
    return {
      status: 200,
      body: {
        enabledPlugins,
        snapshot: {
          rev: stage,
          now: stage * 10,
          views: enabledPlugins.length ? { "test.panel": viewFor(stage) } : {},
          choices:
            stage === 0
              ? [
                  { id: "switch", label: "进入下一阶段" },
                  { id: "stay", label: "原地等待" },
                ]
              : [
                  { id: "opt_a", label: "查看下一条记录" },
                  { id: "opt_b", label: "返回上一处" },
                ],
        },
        packets: history,
        offset: 0,
      },
    };
  });

  const browser = await launchBrowser();
  t.after(async () => {
    try {
      await browser.close();
    } finally {
      await server.close();
    }
  });
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  const checkLayout = async (target: import("playwright-core").Page) => {
    const m = await target.evaluate(() => ({
      overflow: document.documentElement.scrollWidth > window.innerWidth,
      minFont: Math.min(
        ...Array.from(document.querySelectorAll("body *"))
          .filter((el) => el.textContent?.trim())
          .map((el) => Number.parseFloat(getComputedStyle(el).fontSize)),
      ),
      minBtn: Math.min(
        ...Array.from(document.querySelectorAll<HTMLButtonElement>(".er-choice")).map(
          (b) => b.getBoundingClientRect().height,
        ),
      ),
    }));
    assert.equal(m.overflow, false);
    assert.ok(m.minFont >= 14);
    assert.ok(m.minBtn >= 44);
  };

  const page = await (
    await browser.newContext({ viewport: { width: 1280, height: 800 }, colorScheme: "light" })
  ).newPage();
  page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  await page.goto(server.url, { waitUntil: "networkidle" });
  assert.match((await page.getByTestId("sample-panel").textContent()) ?? "", /阶段甲/);
  assert.equal(await page.locator(".er-clock").textContent(), "02:00");
  const ruleMetrics = await page.evaluate(() => {
    const rule = document.querySelector(".er-section-rule");
    const divider = document.querySelector(".er-divider");
    if (!rule || !divider) throw new Error("Missing SectionRule or DividerRule");
    return {
      title: rule.textContent?.trim(),
      ruleWidth: rule.getBoundingClientRect().width,
      dividerTag: divider.tagName,
      dividerWidth: divider.getBoundingClientRect().width,
      dividerBorderTop: Number.parseFloat(getComputedStyle(divider).borderTopWidth),
    };
  });
  assert.equal(ruleMetrics.title, "阶段甲");
  assert.ok(ruleMetrics.ruleWidth > 200);
  assert.equal(ruleMetrics.dividerTag, "HR");
  assert.ok(ruleMetrics.dividerWidth > 200);
  assert.ok(ruleMetrics.dividerBorderTop >= 1);
  await page.getByRole("button", { name: "进入下一阶段" }).click();
  await page.locator('.er-packet[data-packet="summary"]').waitFor();
  await page.locator(".er-tail").waitFor();

  assert.equal(await page.locator(".er-tail").count(), 1);
  assert.equal(await page.locator(".er-panel-slot").count(), 1);
  assert.equal(await page.locator(".er-scrollback button").count(), 0);
  const panelText = (await page.getByTestId("sample-panel").textContent()) ?? "";
  assert.match(panelText, /阶段乙/);
  assert.doesNotMatch(panelText, /阶段甲/);
  await checkLayout(page);

  enabledPlugins = [];
  await page.reload({ waitUntil: "networkidle" });
  await page.getByRole("button", { name: "查看下一条记录" }).waitFor();
  assert.equal(await page.getByTestId("sample-panel").count(), 0);
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:10");

  enabledPlugins = ["sample"];
  const mPage = await (
    await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, colorScheme: "dark" })
  ).newPage();
  mPage.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  mPage.on("pageerror", (e) => pageErrors.push(String(e)));
  await mPage.goto(server.url, { waitUntil: "networkidle" });
  await mPage.getByTestId("sample-panel").waitFor();
  await checkLayout(mPage);

  assert.deepEqual(consoleErrors, []);
  assert.deepEqual(pageErrors, []);
});
