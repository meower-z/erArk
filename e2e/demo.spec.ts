import assert from "node:assert/strict";
import test from "node:test";
import { chromium, type Page } from "playwright-core";
import { startServer } from "../apps/server/src/server.ts";
import { assemble, contribute, definePlugin } from "../packages/base/src/index.ts";
import { createSession } from "../packages/session/src/index.ts";
import { favorabilityPlugin } from "../plugins/favorability/index.ts";
import { rhodesIslandPlugin } from "../plugins/rhodes_island/index.ts";
import { talkPlugin } from "../plugins/talk/index.ts";
import { PLAYER_START, worldPlugin } from "../plugins/world/index.ts";
import { waitMinutes } from "./daily-actions.ts";
import { choose, dismissResultDialog, openGame } from "./daily-game.ts";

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
  assert.doesNotMatch(await page.locator("main").innerText(), /~\$/);
  assert.equal(m.overflow, false);
  assert.ok(m.minFont >= 14);
  assert.ok(m.minBtn >= 44);
}

async function assertRoundBoundaries(page: Page, expectedPacketCounts: readonly number[]) {
  await page.getByRole("button", { name: "行动记录" }).click();
  const actual = await page
    .getByRole("dialog")
    .locator(".er-round")
    .evaluateAll((rounds) => rounds.map((r) => r.querySelectorAll(".er-packet").length));
  assert.deepEqual(actual, expectedPacketCounts);
  await page.getByRole("button", { name: "关闭行动记录" }).click();
}

test("Amiya canteen demo keeps the scene separate from the turn log on desktop and mobile", async (t) => {
  const canteenStart = definePlugin({
    id: "demo_start",
    requires: [worldPlugin],
    contributions: [contribute(PLAYER_START, "demo_start.canteen", { startRoom: "canteen" })],
  });
  const running = await startServer({
    session: createSession({
      assembly: assemble([worldPlugin, rhodesIslandPlugin, favorabilityPlugin, talkPlugin, canteenStart]),
    }),
  });
  const browser = await launchBrowser();
  t.after(async () => {
    try {
      await browser.close();
    } finally {
      await running.close();
    }
  });
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  const watch = (p: Page) => {
    p.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
    p.on("pageerror", (e) => pageErrors.push(String(e)));
    return p;
  };

  const desktop = await browser.newContext({ viewport: { width: 1280, height: 800 }, colorScheme: "light" });
  const page = watch(await desktop.newPage());

  await page.goto(running.url, { waitUntil: "networkidle" });
  await page.locator('.er-scene[data-room="canteen"]').waitFor();
  const badge = page.locator('[data-actor="amiya"] .er-favorability-badge');
  assert.equal(await badge.textContent(), "好感度:0(G)");
  await checkLayout(page);

  const scene = page.locator(".er-play");
  assert.match(await scene.innerText(), /食堂/);
  assert.ok(await scene.evaluate((el) => el.clientWidth > 1200));
  assert.equal(await page.locator("kbd, [aria-keyshortcuts], input").count(), 0);
  assert.doesNotMatch(await page.getByRole("navigation", { name: "地图" }).innerText(), /\d/);
  assert.doesNotMatch(await page.locator(".er-choices").innerText(), /\d|前往/);
  await page.keyboard.press("1");
  await choose(page, "聊天");
  await page.locator(".er-summary").waitFor();
  assert.match(await page.getByRole("log").innerText(), /阿米娅：.*好感度.*\+1/s);
  assert.equal(await badge.textContent(), "好感度:1(G)");
  const other = watch(await desktop.newPage());
  await other.goto(running.url, { waitUntil: "networkidle" });
  await choose(other, "前往走廊");
  await other.close();

  await page.evaluate(() => Object.assign(document.querySelector(".er-tail") as HTMLElement, { erMark: true }));
  await page.getByRole("button", { name: "前往博士办公室" }).click();
  await page.getByRole("button", { name: "前往食堂", disabled: false }).waitFor();
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:21");
  assert.equal(await page.locator(".er-scene-room").textContent(), "走廊");
  assert.equal(await page.getByRole("region", { name: "同房角色" }).innerText(), "");
  assert.equal(await page.locator(".er-favorability-badge").count(), 0);
  assert.equal(await page.getByRole("button", { name: "聊天" }).count(), 0);
  await choose(page, "前往食堂");
  await page.locator('.er-scene[data-room="canteen"]').waitFor();
  assert.equal(await page.evaluate(() => "erMark" in (document.querySelector(".er-tail") as HTMLElement)), true);
  assert.equal(await page.locator(".er-scene").count(), 1);
  assert.match((await page.locator(".er-log").textContent()) ?? "", /来到了食堂。/);
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:32");
  await assertRoundBoundaries(page, [2, ...Array<number>(10).fill(1)]);

  await choose(page, "聊天");
  assert.match(
    (await page.locator('.er-packet[data-packet="story"]').last().textContent()) ?? "",
    /阿米娅：「(博士，今天的日程|外勤干员们|虽然偶尔)/,
  );
  assert.match((await page.locator('.er-packet[data-packet="summary"]').textContent()) ?? "", /1 → 2/);

  await choose(page, "聊天");
  assert.match(await page.locator(".er-round").last().innerText(), /【干员事件】阿米娅的咖啡.*2 → 3/s);
  assert.equal(await badge.textContent(), "好感度:3(G)");
  await dismissResultDialog(page);
  await assertRoundBoundaries(page, [2, ...Array<number>(10).fill(1), 2, 3]);
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:52");
  await checkLayout(page);

  await page.reload({ waitUntil: "networkidle" });
  await page.locator(".er-tail").waitFor();
  assert.equal(await page.getByRole("dialog").count(), 0);
  assert.equal(await page.getByRole("log").count(), 0);
  assert.equal(await badge.textContent(), "好感度:3(G)");
  await assertRoundBoundaries(page, [2, ...Array<number>(10).fill(1), 2, 3]);

  const mobile = watch(
    await (
      await browser.newContext({
        viewport: { width: 390, height: 844 },
        deviceScaleFactor: 2,
        colorScheme: "dark",
        hasTouch: true,
      })
    ).newPage(),
  );
  await mobile.goto(running.url, { waitUntil: "networkidle" });
  await mobile.locator(".er-tail").waitFor();
  await choose(mobile, "聊天");
  assert.equal(await mobile.locator('[data-actor="amiya"] .er-favorability-badge').textContent(), "好感度:4(G)");
  assert.equal(await mobile.getByRole("textbox").count(), 0);
  await mobile.setViewportSize({ width: 320, height: 568 });
  await choose(mobile, "聊天");
  assert.equal(await mobile.locator('[data-actor="amiya"] .er-favorability-badge').textContent(), "好感度:5(G)");
  await checkLayout(mobile);

  assert.deepEqual(consoleErrors, ["Failed to load resource: the server responded with a status of 409 (Conflict)"]);
  assert.deepEqual(pageErrors, []);
});

test("rest shows the whole turn and accepts the next choice without paging", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 1250, height: 706 });
  await choose(page, "前往走廊");
  await choose(page, "前往博士办公室");
  await page.getByRole("button", { name: "凯尔希", pressed: true }).click();
  for (let i = 0; i < 2; i++) {
    await waitMinutes(page, 30);
    await choose(page, "休息");
    await choose(page, "处理公务");
  }
  await waitMinutes(page, 30);
  await page.getByRole("button", { name: "打开全舰地图" }).click();
  await page.getByRole("button", { name: "查看医疗部" }).click();
  await choose(page, "前往医疗部入口");
  await choose(page, "前往博士办公室");
  assert.match(await page.locator(".er-clock").innerText(), /11:44/);
  assert.match(await page.locator(".er-stamina").innerText(), /72\/100/);
  await choose(page, "休息");
  assert.match(await page.locator(".er-clock").innerText(), /12:14/);
  const log = page.getByRole("log");
  assert.match(await log.locator(".er-round").last().innerText(), /稍作歇息.*阿米娅离开.*\+10/s);
  assert.equal(await log.locator("button").count(), 0);
  assert.equal(await page.locator(".er-spacer, .er-cue").count(), 0);
  await log
    .getByText(/稍作歇息/)
    .last()
    .dblclick();
  await choose(page, "处理公务");
  assert.match(await page.locator(".er-clock").innerText(), /13:14/);
});
