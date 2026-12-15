import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { promisify } from "node:util";
import { chromium, type Page } from "playwright-core";
import { startServer } from "../apps/server/src/server.ts";

const execFileAsync = promisify(execFile);
const REPO_ROOT = resolve(import.meta.dirname, "..");

function launchBrowser() {
  const executablePath = process.env.CHROMIUM_PATH;
  return chromium.launch(executablePath ? { executablePath, headless: true } : { headless: true });
}

async function checkLayout(page: Page) {
  const m = await page.evaluate(() => ({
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
}

test("world plugin runs end-to-end with real server and web dist across rooms and viewports", async (t) => {
  const running = await startServer();
  t.after(() => running.close());

  const browser = await launchBrowser();
  t.after(() => browser.close());
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];

  const page = await (
    await browser.newContext({ viewport: { width: 1280, height: 800 }, colorScheme: "light" })
  ).newPage();
  page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  await page.goto(running.url, { waitUntil: "networkidle" });
  await page.locator('.er-scene[data-room="office"]').waitFor();
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:00");
  assert.match((await page.locator(".er-scene").textContent()) ?? "", /博士办公室/);
  assert.match((await page.locator(".er-scene").textContent()) ?? "", /阿米娅/);
  await checkLayout(page);

  await page.getByRole("button", { name: "前往罗德岛走廊" }).click();
  await page.locator('.er-cue[data-active="true"]').waitFor();
  await page.locator(".er-viewport").click();
  await page.locator('.er-scene[data-room="corridor"]').waitFor();
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:05");
  const corridorText = (await page.locator(".er-scene").textContent()) ?? "";
  assert.match(corridorText, /罗德岛走廊/);
  assert.doesNotMatch(corridorText, /阿米娅/);
  assert.match((await page.locator(".er-scrollback").textContent()) ?? "", /来到了罗德岛走廊。/);

  await page.getByRole("button", { name: "前往博士办公室" }).click();
  await page.locator('.er-cue[data-active="true"]').waitFor();
  await page.locator(".er-viewport").click();
  await page.locator('.er-scene[data-room="office"]').waitFor();
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:10");
  assert.match((await page.locator(".er-scene").textContent()) ?? "", /阿米娅/);

  const mobile = await (
    await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, colorScheme: "dark" })
  ).newPage();
  mobile.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  mobile.on("pageerror", (e) => pageErrors.push(String(e)));
  await mobile.goto(running.url, { waitUntil: "networkidle" });
  await mobile.locator('.er-scene[data-room="office"]').waitFor();
  await checkLayout(mobile);

  assert.deepEqual(consoleErrors, []);
  assert.deepEqual(pageErrors, []);
});

test("world CHARACTER_BADGES extension point renders downstream character badges", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "erark-world-badge-e2e-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const distDir = join(dir, "dist");
  const webRequire = createRequire(resolve(REPO_ROOT, "apps/web/package.json"));

  await writeFile(
    join(dir, "index.html"),
    `<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8" /><meta name="viewport" content="width=device-width, initial-scale=1" /><title>erArk</title><link rel="stylesheet" href="./style.css" /></head><body><div id="app"></div><script type="module" src="./entry.tsx"></script></body></html>`,
  );
  await writeFile(join(dir, "style.css"), await readFile(resolve(REPO_ROOT, "apps/web/src/style.css"), "utf8"));
  await writeFile(
    join(dir, "entry.tsx"),
    `import { assemble, contribute, definePlugin } from "@erark/base";
import { CHARACTER_BADGES, type CharacterBadgeProps, worldWebPlugin } from "@erark/plugin-world/web";
import { createRpcTransport, GameProvider, GameShell } from "@erark/web-kit";
import { render } from "preact";

function SampleBadge({ character }: CharacterBadgeProps) {
  return <span data-testid="badge">{character.id}:ok</span>;
}
const extra = definePlugin({
  id: "extra",
  requires: [worldWebPlugin],
  contributions: [contribute(CHARACTER_BADGES, "extra.badge", SampleBadge)],
});
const assembly = assemble([worldWebPlugin, extra]);
render(<GameProvider send={createRpcTransport("./rpc")} assembly={assembly}><GameShell /></GameProvider>, document.getElementById("app")!);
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
      "@erark/plugin-world/web": ${JSON.stringify(resolve(REPO_ROOT, "plugins/world/web.tsx"))},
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
    { cwd: REPO_ROOT },
  );

  const running = await startServer({ distDir });
  t.after(() => running.close());

  const browser = await launchBrowser();
  t.after(() => browser.close());
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
  await page.goto(running.url, { waitUntil: "networkidle" });
  await page.getByTestId("badge").waitFor();
  assert.equal(await page.getByTestId("badge").textContent(), "amiya:ok");
});
