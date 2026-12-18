import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test, { type TestContext } from "node:test";
import { chromium, type Page } from "playwright-core";
import { loadEnabledPluginIds, startServer } from "../apps/server/src/server.ts";

async function openGame(t: TestContext, configPath?: string) {
  const running = await startServer(configPath ? { configPath } : {});
  t.after(() => running.close());
  const executablePath = process.env.CHROMIUM_PATH;
  const browser = await chromium.launch(executablePath ? { executablePath } : {});
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => message.type() === "error" && errors.push(message.text()));
  t.after(() => assert.deepEqual(errors, []));
  await page.goto(running.url);
  await page.locator(".er-tail").waitFor();
  return page;
}

async function choose(page: Page, name: string, times = 1) {
  for (let i = 0; i < times; i++) {
    await page.getByRole("button", { name }).click();
    await page.locator('.er-cue[data-active="true"]').waitFor();
    await page.locator(".er-viewport").click({ button: "right" });
    await page.locator(".er-tail").waitFor();
  }
}

test("the Doctor follows both operators from breakfast through work, lunch and sleep to the next morning", async (t) => {
  const page = await openGame(t);
  const clock = page.locator(".er-clock");
  const stamina = page.locator(".er-stamina");
  const amiya = page.locator('[data-actor="amiya"] .er-activity-badge');
  const kaltsit = page.locator('[data-actor="kaltsit"] .er-activity-badge');
  const notices = page.locator(".er-round").last().locator(".er-notice");
  assert.equal(await clock.textContent(), "第1天 07:00 · 清晨");
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往罗德岛食堂");
  assert.equal(await amiya.textContent(), "享用早餐");
  await choose(page, "与阿米娅交谈");
  assert.equal(await page.locator(".er-favorability-badge").textContent(), "好感度 1");
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往博士办公室");
  assert.equal(await kaltsit.textContent(), "核对舰务报告");
  await choose(page, "消磨一会儿", 2);
  await choose(page, "前往罗德岛走廊");
  assert.equal(await clock.textContent(), "第1天 08:35 · 清晨");
  assert.equal(await amiya.textContent(), "移动中");
  assert.ok((await notices.allTextContents()).includes("阿米娅来到了罗德岛走廊。"));
  await choose(page, "前往博士办公室");
  assert.equal(await amiya.textContent(), "协助处理日常事务");
  assert.ok((await notices.allTextContents()).includes("阿米娅来到了博士办公室。"));
  await choose(page, "与凯尔希交谈");
  await choose(page, "处理日常事务");
  assert.equal(await kaltsit.count(), 0);
  assert.ok((await notices.allTextContents()).includes("凯尔希离开了博士办公室。"));
  assert.equal(await page.getByRole("button", { name: "与凯尔希交谈" }).count(), 0);
  await choose(page, "处理日常事务", 2);
  assert.equal(await stamina.textContent(), "体力 42/100 · 略显疲惫");
  await choose(page, "小憩片刻");
  assert.equal(await stamina.textContent(), "体力 62/100 · 精力充沛");
  assert.equal(await amiya.count(), 0);
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往罗德岛食堂");
  assert.equal(await clock.textContent(), "第1天 12:30 · 下午");
  assert.equal(await amiya.textContent(), "享用午餐");
  assert.equal(await kaltsit.textContent(), "简餐");
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
  await choose(page, "享用简餐");
  assert.equal(await stamina.textContent(), "体力 95/100 · 精力充沛");
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往博士办公室");
  await choose(page, "处理日常事务", 6);
  assert.equal(await clock.textContent(), "第1天 19:10 · 傍晚");
  assert.equal(await kaltsit.textContent(), "夜间值班");
  assert.equal(await stamina.textContent(), "体力 21/100 · 精疲力竭");
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往博士宿舍");
  await choose(page, "回床睡觉（至次日 07:00）");
  assert.equal(await clock.textContent(), "第2天 07:00 · 清晨");
  assert.equal(await stamina.textContent(), "体力 100/100 · 精力充沛");
  assert.deepEqual(await notices.allTextContents(), ["你躺回床上沉沉睡去。次日清晨醒来时，体力已经完全恢复。"]);
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往罗德岛食堂");
  assert.equal(await amiya.textContent(), "享用早餐");
  assert.equal(await page.locator(".er-favorability-badge").textContent(), "好感度 1");
});

for (const disabled of ["schedule", "stamina", "talk", "favorability", "rhodes_island"]) {
  test(`the daily loop starts and advances without ${disabled}`, async (t) => {
    const dir = await mkdtemp(join(tmpdir(), "erark-daily-loop-"));
    t.after(() => rm(dir, { recursive: true, force: true }));
    const configPath = join(dir, "plugins.json");
    const enabled = loadEnabledPluginIds().filter((id) => id !== disabled);
    await writeFile(configPath, JSON.stringify({ enabled }));
    const page = await openGame(t, configPath);
    await choose(page, "消磨一会儿");
    assert.equal(await page.locator(".er-clock").textContent(), "第1天 07:30 · 清晨");
    if (disabled === "rhodes_island") {
      assert.equal(await page.locator(".er-scene-room").textContent(), "未设定");
      return;
    }
    await choose(page, "前往罗德岛走廊");
    await choose(page, "前往罗德岛食堂");
    assert.equal(await page.locator(".er-scene-name").textContent(), "阿米娅");
    assert.equal(await page.locator(".er-stamina").isVisible(), disabled !== "stamina");
    assert.equal(await page.locator(".er-activity-badge").isVisible(), disabled !== "schedule");
    assert.equal(await page.locator(".er-favorability-badge").isVisible(), disabled !== "favorability");
    assert.equal(await page.getByRole("button", { name: "与阿米娅交谈" }).isVisible(), disabled !== "talk");
    await choose(page, "消磨一会儿", 2);
    assert.equal(await page.locator(".er-scene-name").isVisible(), disabled === "schedule");
  });
}
