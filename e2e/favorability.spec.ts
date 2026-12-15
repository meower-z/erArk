import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { copyFile, mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { promisify } from "node:util";
import { chromium, type Page } from "playwright-core";
import { startServer } from "../apps/server/src/server.ts";
import { assemble, contribute, definePlugin } from "../packages/base/src/index.ts";
import { ACTIONS, createSession, INSTRUCTIONS } from "../packages/session/src/index.ts";
import { addFavorability, favorabilityPlugin } from "../plugins/favorability/index.ts";
import { rhodesIslandPlugin } from "../plugins/rhodes_island/index.ts";
import { PLAYER_START, worldPlugin } from "../plugins/world/index.ts";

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

async function move(page: Page, name: string, room: string) {
  const rev = Number(await page.locator(".er-tail").getAttribute("data-rev"));
  await page.getByRole("button", { name }).click();
  const next = page.locator(`.er-tail[data-rev="${rev + 1}"]`);
  const cue = page.locator('.er-cue[data-active="true"]');
  for (;;) {
    await next.or(cue).first().waitFor();
    if ((await next.count()) > 0) break;
    await page.locator(".er-viewport").click();
  }
  await page.locator(`.er-scene[data-room="${room}"]`).waitFor();
}

test("favorability badge renders on default startup and stays layout-safe on desktop and mobile", async (t) => {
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
  await page.locator('.er-scene[data-room="dorm"]').waitFor();
  assert.equal(await page.locator(".er-favorability-badge").count(), 0);
  await checkLayout(page);

  await move(page, "前往罗德岛走廊", "corridor");
  await move(page, "前往罗德岛食堂", "canteen");
  const badge = page.locator('[data-actor="amiya"] .er-favorability-badge');
  assert.equal(await badge.textContent(), "好感度 0");
  await checkLayout(page);

  await move(page, "前往罗德岛走廊", "corridor");
  assert.equal(await page.locator(".er-favorability-badge").count(), 0);

  await move(page, "前往博士办公室", "office");
  assert.equal(await page.locator('[data-actor="kaltsit"] .er-favorability-badge').textContent(), "好感度 0");

  const mobile = await (
    await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, colorScheme: "dark" })
  ).newPage();
  mobile.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  mobile.on("pageerror", (e) => pageErrors.push(String(e)));
  await mobile.goto(running.url, { waitUntil: "networkidle" });
  await mobile.locator('[data-actor="kaltsit"] .er-favorability-badge').waitFor();
  await checkLayout(mobile);

  assert.deepEqual(consoleErrors, []);
  assert.deepEqual(pageErrors, []);
});

test("favorability badge and automatic SummaryPacket update when downstream actions change favorability", async (t) => {
  const probe = definePlugin({
    id: "probe",
    requires: [worldPlugin, favorabilityPlugin],
    contributions: [
      contribute(PLAYER_START, "probe.start", { startRoom: "canteen" }),
      contribute(ACTIONS, "probe.adjust", {
        duration: () => 5,
        end: (w, _who, activity) => {
          addFavorability(w, "amiya", typeof activity.args === "number" ? activity.args : 0);
        },
      }),
      contribute(INSTRUCTIONS, "probe.choices", () => [
        { id: "probe.up", label: "增进交流", action: "probe.adjust", args: 2 },
        { id: "probe.down", label: "冷场离开", action: "probe.adjust", args: -1 },
      ]),
    ],
  });

  const running = await startServer({
    session: createSession({ assembly: assemble([worldPlugin, rhodesIslandPlugin, favorabilityPlugin, probe]) }),
  });
  t.after(() => running.close());

  const browser = await launchBrowser();
  t.after(() => browser.close());
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];

  const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
  page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  await page.goto(running.url, { waitUntil: "networkidle" });
  const badge = page.locator('[data-actor="amiya"] .er-favorability-badge');
  await badge.waitFor();
  assert.equal(await badge.textContent(), "好感度 0");

  await page.getByRole("button", { name: "增进交流" }).click();
  await page.locator('.er-packet[data-packet="summary"]').waitFor();
  await page.locator(".er-viewport").click();
  await page.locator(".er-tail").waitFor();
  assert.equal(await badge.textContent(), "好感度 2");
  const firstSummary = (await page.locator('.er-packet[data-packet="summary"]').first().textContent()) ?? "";
  assert.match(firstSummary, /阿米娅 好感度/);
  assert.match(firstSummary, /\+2/);
  assert.match(firstSummary, /0 → 2/);

  await page.getByRole("button", { name: "冷场离开" }).click();
  await page.locator('.er-packet[data-packet="summary"]').nth(1).waitFor();
  await page.locator(".er-viewport").click();
  await page.locator(".er-tail").waitFor();
  assert.equal(await badge.textContent(), "好感度 1");
  const secondSummary = (await page.locator('.er-packet[data-packet="summary"]').nth(1).textContent()) ?? "";
  assert.match(secondSummary, /阿米娅 好感度/);
  assert.match(secondSummary, /-1/);
  assert.match(secondSummary, /2 → 1/);

  assert.deepEqual(consoleErrors, []);
  assert.deepEqual(pageErrors, []);
});

test("toggling favorability off in plugins.json cleanly removes its view and web badge", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "erark-fav-toggle-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const configPath = join(dir, "plugins.json");
  await writeFile(configPath, JSON.stringify({ enabled: ["world", "rhodes_island"] }));

  const running = await startServer({ configPath });
  t.after(() => running.close());

  const browser = await launchBrowser();
  t.after(() => browser.close());
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];

  const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
  page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  await page.goto(running.url, { waitUntil: "networkidle" });
  await page.locator('.er-scene[data-room="dorm"]').waitFor();
  await move(page, "前往罗德岛走廊", "corridor");
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:05");
  await move(page, "前往罗德岛食堂", "canteen");
  const sceneText = (await page.locator(".er-scene").textContent()) ?? "";
  assert.match(sceneText, /罗德岛食堂/);
  assert.match(sceneText, /阿米娅/);
  assert.doesNotMatch(sceneText, /好感度/);
  assert.equal(await page.locator(".er-favorability-badge").count(), 0);
  assert.equal(await page.getByRole("button", { name: "与阿米娅交谈" }).count(), 0);

  assert.deepEqual(consoleErrors, []);
  assert.deepEqual(pageErrors, []);
});

test("web plugin discovery fails loudly when a plugins/*/web.tsx default export id differs from its folder", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "erark-web-discovery-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const appDir = join(dir, "apps/web");
  const distDir = join(appDir, "dist");
  const webRequire = createRequire(resolve(REPO_ROOT, "apps/web/package.json"));

  await mkdir(join(appDir, "src"), { recursive: true });
  await mkdir(join(dir, "plugins/world"), { recursive: true });
  for (const file of ["index.html", "src/main.tsx", "src/style.css"]) {
    await copyFile(resolve(REPO_ROOT, "apps/web", file), join(appDir, file));
  }
  await writeFile(
    join(dir, "plugins/world/web.tsx"),
    'export default { id: "other", requires: [], contributions: [] };\n',
  );
  await writeFile(
    join(dir, "vite.config.mjs"),
    `export default {
  root: ${JSON.stringify(appDir)},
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
    { cwd: REPO_ROOT },
  );

  const running = await startServer({ distDir });
  t.after(() => running.close());

  const browser = await launchBrowser();
  t.after(() => browser.close());
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
  const pageErrors: string[] = [];
  page.on("pageerror", (e) => pageErrors.push(String(e)));
  await page.goto(running.url, { waitUntil: "networkidle" });

  assert.equal(pageErrors.length, 1);
  assert.match(pageErrors[0] ?? "", /\.\.\/plugins\/world\/web\.tsx: default export id must match folder/);
  assert.equal(await page.locator(".er-choice").count(), 0);
});
