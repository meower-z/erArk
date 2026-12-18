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
import { assemble, contribute, definePlugin } from "../packages/base/src/index.ts";
import { createSession } from "../packages/session/src/index.ts";
import { rhodesIslandPlugin } from "../plugins/rhodes_island/index.ts";
import { PLAYER_START, worldPlugin } from "../plugins/world/index.ts";
import { choose } from "./daily-game.ts";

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

async function sceneText(page: Page) {
  return (await page.locator(".er-scene-room, .er-scene").allTextContents()).join(" ");
}

test("Rhodes Island world runs end-to-end from the dorm to Amiya and Kal'tsit across viewports", async (t) => {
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
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 07:00 · 清晨");
  assert.match(await sceneText(page), /博士宿舍/);
  assert.equal(await page.getByRole("region", { name: "同房角色" }).innerText(), "");
  assert.deepEqual(await page.locator(".er-choice").allTextContents(), ["消磨一会儿"]);
  assert.equal(await page.getByRole("navigation").getByRole("button", { disabled: false }).count(), 3);
  await checkLayout(page);

  await choose(page, "前往罗德岛走廊");
  await page.locator('.er-scene[data-room="corridor"]').waitFor();
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 07:05 · 清晨");
  assert.deepEqual(await page.locator(".er-choice").allTextContents(), ["消磨一会儿"]);
  assert.equal(await page.getByRole("navigation").getByRole("button", { disabled: false }).count(), 3);
  assert.match((await page.locator(".er-log").textContent()) ?? "", /来到了罗德岛走廊。/);

  await choose(page, "前往罗德岛食堂");
  await page.locator('.er-scene[data-room="canteen"]').waitFor();
  assert.match(await sceneText(page), /罗德岛食堂/);
  assert.match(await sceneText(page), /阿米娅/);
  assert.doesNotMatch(await sceneText(page), /凯尔希/);
  await choose(page, "与阿米娅交谈");
  assert.match(
    (await page.locator('.er-packet[data-packet="story"]').last().textContent()) ?? "",
    /阿米娅：「博士也来吃饭吗？食堂的厨师们最近换了新菜式，趁热吃才好补充体力哦。」/,
  );

  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往博士办公室");
  await page.locator('.er-scene[data-room="office"]').waitFor();
  assert.match(await sceneText(page), /凯尔希/);
  assert.doesNotMatch(await sceneText(page), /阿米娅/);
  await choose(page, "与凯尔希交谈");
  assert.match(
    (await page.locator('.er-packet[data-packet="story"]').last().textContent()) ?? "",
    /凯尔希：「罗德岛的核心始终是医疗部门。无论外勤如何扩张，不要忽视后方的诊疗与药物储备。」/,
  );
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 07:40 · 清晨");

  await choose(page, "消磨一会儿");
  assert.equal(await page.locator(".er-notice").last().textContent(), "你在原地消磨了一会儿时间。");
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 08:10 · 清晨");

  const mobile = await (
    await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, colorScheme: "dark" })
  ).newPage();
  mobile.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  mobile.on("pageerror", (e) => pageErrors.push(String(e)));
  await mobile.goto(running.url, { waitUntil: "networkidle" });
  await mobile.locator('.er-scene[data-room="office"]').waitFor();
  assert.equal(await mobile.locator(".er-clock").textContent(), "第1天 08:10 · 清晨");
  await checkLayout(mobile);

  assert.deepEqual(consoleErrors, []);
  assert.deepEqual(pageErrors, []);
});

test("stamina follows the player from work to rest, meals and sleep", async (t) => {
  const running = await startServer();
  t.after(() => running.close());
  const browser = await launchBrowser();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  await page.goto(running.url);
  const stamina = page.getByRole("meter", { name: "博士体力" });
  assert.equal(await stamina.getAttribute("aria-valuetext"), "100/100，精力充沛");
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往博士办公室");
  for (let i = 0; i < 6; i++) await choose(page, "处理日常事务");
  assert.equal(await stamina.getAttribute("aria-valuetext"), "26/100，略显疲惫");
  await choose(page, "小憩片刻");
  assert.equal(await stamina.getAttribute("aria-valuetext"), "46/100，略显疲惫");
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往罗德岛食堂");
  await choose(page, "享用简餐");
  assert.equal(await stamina.getAttribute("aria-valuetext"), "79/100，精力充沛");
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往博士办公室");
  for (let i = 0; i < 4; i++) await choose(page, "处理日常事务");
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往博士宿舍");
  await checkLayout(page);
  await choose(page, "回床睡觉（至次日 07:00）");
  assert.equal(await page.locator(".er-clock").textContent(), "第2天 07:00 · 清晨");
  await page.getByRole("button", { name: "关闭结果并继续" }).click();
  await page.getByRole("button", { name: "行动记录" }).click();
  assert.equal(
    await page.locator(".er-round").last().locator(".er-notice").first().textContent(),
    "你躺回床上沉沉睡去。次日清晨醒来时，体力已经完全恢复。",
  );
  await page.keyboard.press("Escape");
  assert.equal(await stamina.getAttribute("aria-valuetext"), "100/100，精力充沛");
});

test("world runs cleanly in the browser with zero rooms when rhodes_island is toggled off", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "erark-world-empty-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const configPath = join(dir, "plugins.json");
  await writeFile(configPath, JSON.stringify({ enabled: ["world", "favorability", "talk"] }));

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
  await page.locator('.er-scene[data-room=""]').waitFor();
  assert.equal(await page.locator(".er-scene-room").textContent(), "未设定");
  assert.equal(await page.getByRole("region", { name: "同房角色" }).innerText(), "");
  assert.equal(await page.locator(".er-choice").count(), 0);
  assert.equal(await page.locator(".er-favorability-badge").count(), 0);
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:00");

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

  const canteenStart = definePlugin({
    id: "e2e_start",
    requires: [worldPlugin],
    contributions: [contribute(PLAYER_START, "e2e_start.canteen", { startRoom: "canteen" })],
  });
  const running = await startServer({
    distDir,
    session: createSession({ assembly: assemble([worldPlugin, rhodesIslandPlugin, canteenStart]) }),
  });
  t.after(() => running.close());

  const browser = await launchBrowser();
  t.after(() => browser.close());
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
  await page.goto(running.url, { waitUntil: "networkidle" });
  await page.getByTestId("badge").waitFor();
  assert.equal(await page.getByTestId("badge").textContent(), "amiya:ok");
  assert.equal(await page.getByRole("navigation", { name: "地图" }).count(), 0);
  assert.equal(await page.getByRole("button", { name: "阿米娅", pressed: true }).count(), 1);
  await choose(page, "前往罗德岛走廊");
  assert.equal(await page.locator(".er-scene-room").textContent(), "罗德岛走廊");
});
