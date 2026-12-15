import assert from "node:assert/strict";
import test from "node:test";
import { chromium, type Page } from "playwright-core";
import { startServer } from "../apps/server/src/server.ts";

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

async function talk(page: Page, turn: number) {
  await page.getByRole("button", { name: "与阿米娅交谈" }).click();
  await page.locator('.er-cue[data-active="true"]').waitFor();
  await page.locator(".er-viewport").click();
  await page.locator('.er-packet[data-packet="summary"]').nth(turn).waitFor();
  await page.locator(".er-viewport").click();
  await page.locator(".er-tail").waitFor();
  return {
    story: (await page.locator('.er-packet[data-packet="story"]').last().textContent()) ?? "",
    summary: (await page.locator('.er-packet[data-packet="summary"]').nth(turn).textContent()) ?? "",
  };
}

test("full two-room Amiya demo: move, talk, favorability, story and summary on desktop and mobile", async (t) => {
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
  const badge = page.locator('[data-actor="amiya"] .er-favorability-badge');
  assert.equal(await badge.textContent(), "好感度 0");
  await checkLayout(page);

  const first = await talk(page, 0);
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:10");
  assert.equal(await badge.textContent(), "好感度 1");
  assert.match(first.story, /你与阿米娅交谈了一会儿。/);
  assert.match(first.story, /阿米娅：「博士，刚才整理完今天的日程，正好能和您多聊一会儿。」/);
  assert.match(first.summary, /阿米娅 好感度/);
  assert.match(first.summary, /\+1/);
  assert.match(first.summary, /0 → 1/);

  await page.getByRole("button", { name: "前往罗德岛走廊" }).click();
  await page.locator('.er-cue[data-active="true"]').waitFor();
  await page.locator(".er-viewport").click();
  await page.locator('.er-scene[data-room="corridor"]').waitFor();
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:15");
  assert.equal(await page.getByRole("button", { name: "与阿米娅交谈" }).count(), 0);

  await page.getByRole("button", { name: "前往博士办公室" }).click();
  await page.locator('.er-cue[data-active="true"]').waitFor();
  await page.locator(".er-viewport").click();
  await page.locator('.er-scene[data-room="office"]').waitFor();

  const second = await talk(page, 1);
  assert.match(second.story, /博士，罗德岛的大家都很放心您坐镇在这里呢。/);
  assert.match(second.summary, /1 → 2/);
  const third = await talk(page, 2);
  assert.match(third.story, /博士，只要能和您这样聊聊天，再忙也不觉得累了。/);
  assert.match(third.summary, /2 → 3/);
  assert.equal(await badge.textContent(), "好感度 3");
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:40");
  await checkLayout(page);

  await page.reload({ waitUntil: "networkidle" });
  await page.locator('.er-packet[data-packet="summary"]').nth(2).waitFor();
  assert.equal(await page.locator('.er-packet[data-packet="story"]').count(), 5);
  assert.equal(await badge.textContent(), "好感度 3");

  const mobile = await (
    await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, colorScheme: "dark" })
  ).newPage();
  mobile.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  mobile.on("pageerror", (e) => pageErrors.push(String(e)));
  await mobile.goto(running.url, { waitUntil: "networkidle" });
  await mobile.locator('.er-packet[data-packet="summary"]').nth(2).waitFor();
  await talk(mobile, 3);
  assert.equal(await mobile.locator('[data-actor="amiya"] .er-favorability-badge').textContent(), "好感度 4");
  await checkLayout(mobile);

  assert.deepEqual(consoleErrors, []);
  assert.deepEqual(pageErrors, []);
});
