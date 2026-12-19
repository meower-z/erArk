import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import type { Page } from "playwright-core";
import { waitMinutes } from "./daily-actions.ts";
import { choose, dismissResultDialog, openGame, travel } from "./daily-game.ts";

async function dismissLogPanel(page: Page) {
  const log = page.getByRole("log");
  await log.waitFor();
  for (let i = 0; i < 6 && (await log.isVisible()); i++) {
    await log.click({ position: { x: 16, y: 16 } });
  }
  await log.waitFor({ state: "hidden" });
}

test("library borrowing, 3-book limit, seated-room reading, and per-book progress persist across saves and sleep", async (t) => {
  const saveDir = await mkdtemp(join(tmpdir(), "erark-library-e2e-"));
  t.after(() => rm(saveDir, { recursive: true, force: true }));
  const page = await openGame(t, { saveDir });
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const bottomBar = () => page.locator(".er-choices button").allInnerTexts();
  const stageButton = (name: string) => page.locator(".er-stage").getByRole("button", { name, exact: true });
  const log = page.getByRole("log");
  const dialog = page.getByRole("dialog");

  // At game start with zero borrowed books, neither borrow nor read appears in dorm.
  assert.equal(await button("借阅书籍").count(), 0);
  assert.equal(await button("读书").count(), 0);

  // Visit library: borrow 3 books to hit cap, then swap one via return + borrow.
  await travel(page, "图书馆", "图书馆");
  assert.equal(await button("借阅书籍").count(), 1);
  assert.equal(await button("读书").count(), 1);
  assert.ok(!(await bottomBar()).some((label) => label.startsWith("借阅《") || label.startsWith("归还《")));

  await choose(page, "借阅书籍");
  assert.match(await log.innerText(), /已借 0\/3 本/);
  assert.equal(await stageButton("借阅《天灾详解》").count(), 1);
  assert.ok(!(await bottomBar()).includes("借阅《天灾详解》"));

  await choose(page, "借阅《天灾详解》");
  assert.match(await log.innerText(), /已借阅《天灾详解》.*1\/3/);
  await choose(page, "借阅《急救说明》");
  await choose(page, "借阅《杜林地上环游记》");
  assert.match(await log.innerText(), /3\/3.*上限/);
  assert.equal(await stageButton("借阅《罗德岛慢行札记》").count(), 0);

  await choose(page, "归还《杜林地上环游记》");
  assert.match(await log.innerText(), /已归还《杜林地上环游记》.*2\/3/);
  assert.equal(await stageButton("借阅《罗德岛慢行札记》").count(), 1);

  // Clicking the panel text dismisses the borrow panel without leaking sub-actions.
  await dismissLogPanel(page);
  assert.equal(await button("归还《天灾详解》").count(), 0);

  // Main menu also closes an open borrow panel without leaking sub-actions.
  await choose(page, "借阅书籍");
  assert.equal(await stageButton("归还《天灾详解》").count(), 1);
  await button("主菜单").click();
  await button("返回当前游戏").click();
  assert.equal(await button("归还《天灾详解》").count(), 0);

  // Non-seated room (食堂) hides reading even while carrying 2 books.
  await travel(page, "食堂", "生活娱乐区");
  assert.equal(await button("借阅书籍").count(), 0);
  assert.equal(await button("读书").count(), 0);

  // Seated room (博士房间) offers multi-book picker via 读书 with scoped choices.
  await travel(page, "博士房间", "控制中枢");
  assert.equal(await button("读书").count(), 1);
  assert.ok(!(await bottomBar()).includes("《天灾详解》"));

  await choose(page, "读书");
  assert.match(await log.innerText(), /选择要读的书/);
  assert.equal(await stageButton("《天灾详解》").count(), 1);
  assert.equal(await stageButton("《急救说明》").count(), 1);
  assert.ok(!(await bottomBar()).includes("《天灾详解》"));

  // Check narrow landscape mobile layout keeps buttons visible without horizontal overflow.
  await page.setViewportSize({ width: 568, height: 320 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false);
  await page.setViewportSize({ width: 320, height: 568 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false);
  await page.setViewportSize({ width: 390, height: 844 });

  // Read chapter 1 of 《天灾详解》 and chapter 1 of 《急救说明》 independently.
  await choose(page, "《天灾详解》");
  assert.match(await dialog.innerText(), /《天灾详解》· 第1章 天灾云与气压骤降/);
  assert.match(await dialog.innerText(), /阅读进度 1\/3/);
  assert.equal(await dialog.locator("header").count(), 0);
  assert.equal(await dialog.getByRole("button").count(), 0);
  await dismissResultDialog(page);

  await choose(page, "读书");
  assert.match(await log.innerText(), /《天灾详解》 — 阅读进度 1\/3/);
  assert.match(await log.innerText(), /《急救说明》 — 未读（共3章）/);
  await choose(page, "《急救说明》");
  assert.match(await dialog.innerText(), /《急救说明》· 第1章 现场检伤与止血顺序/);
  assert.match(await dialog.innerText(), /阅读进度 1\/3/);
  await dismissResultDialog(page);

  // Sleep overnight (creates auto-save) and verify progress & borrowed books survive into day 2.
  await waitMinutes(page, 1080);
  await choose(page, "睡觉");
  await dismissResultDialog(page);
  assert.match(await page.locator(".er-clock").innerText(), /第2天/);

  // Save manually, return 《急救说明》 so only 1 book remains, then verify 1-click direct reading in dorm.
  await travel(page, "图书馆", "图书馆");
  await choose(page, "借阅书籍");
  await choose(page, "归还《急救说明》");
  await page.keyboard.press("Escape");
  await log.waitFor({ state: "hidden" });

  await travel(page, "博士房间", "控制中枢");
  await choose(page, "读书");
  assert.match(await dialog.innerText(), /《天灾详解》· 第2章 行进路线与掩体规避/);
  assert.match(await dialog.innerText(), /阅读进度 2\/3/);
  await dismissResultDialog(page);

  // Loading the pre-sleep auto-save restores both borrowed books and their chapter-1 progress.
  await button("读档").click();
  await dialog.getByRole("listitem").filter({ hasText: "自动存档" }).getByRole("button", { name: "读取" }).click();
  await dialog.waitFor({ state: "hidden" });
  await choose(page, "读书");
  assert.match(await log.innerText(), /《天灾详解》 — 阅读进度 1\/3/);
  assert.match(await log.innerText(), /《急救说明》 — 阅读进度 1\/3/);
  await page.keyboard.press("Escape");

  // History log never renders scoped borrow/return or book-pick buttons.
  await button("行动记录").click();
  const history = page.getByRole("dialog", { name: "行动记录" });
  assert.equal(await history.getByRole("button", { name: "借阅《天灾详解》", exact: true }).count(), 0);
  assert.equal(await history.getByRole("button", { name: "《天灾详解》", exact: true }).count(), 0);
});

test("book picker closes on target switch and shares reading with the selected companion on desktop", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 1280, height: 800 });
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const dialog = page.getByRole("dialog");
  const log = page.getByRole("log");

  await travel(page, "图书馆", "图书馆");
  await choose(page, "借阅书籍");
  await choose(page, "借阅《天灾详解》");
  await choose(page, "借阅《罗德岛慢行札记》");
  await page.keyboard.press("Escape");

  await travel(page, "博士办公室", "控制中枢");
  await waitMinutes(page, 360);
  assert.equal(await button("凯尔希").getAttribute("aria-pressed"), "false");
  await button("凯尔希").click();
  assert.equal(await button("凯尔希").getAttribute("aria-pressed"), "true");

  // Open picker with Kal'tsit selected, then deselect Kal'tsit to verify picker closes cleanly.
  await choose(page, "读书");
  assert.match(await log.innerText(), /和凯尔希一起读的书/);
  await button("凯尔希").click();
  assert.equal(await log.count(), 0);

  // Solo picker opens when no companion is selected.
  await choose(page, "读书");
  assert.match(await log.innerText(), /选择要读的书/);
  await page.keyboard.press("Escape");
  await log.waitFor({ state: "hidden" });

  // Re-select Kal'tsit and read 《罗德岛慢行札记》 together; Kal'tsit reacts with chapter 1 kojo.
  await button("凯尔希").click();
  await choose(page, "读书");
  await choose(page, "《罗德岛慢行札记》");
  assert.match(await dialog.innerText(), /《罗德岛慢行札记》· 第1章/);
  assert.match(await dialog.innerText(), /保留纸质文献习惯的人不多了/);
  assert.equal(await page.locator(".er-favorability-badge").innerText(), "好感度:1(G)");
  await dismissResultDialog(page);

  // Reading 《天灾详解》 together with Kal'tsit must not misfire journal kojo while she stays.
  await choose(page, "读书");
  await choose(page, "《天灾详解》");
  assert.match(await dialog.innerText(), /《天灾详解》· 第1章/);
  assert.doesNotMatch(await dialog.innerText(), /保留纸质文献习惯的人不多了/);
  assert.doesNotMatch(await dialog.innerText(), /凯尔希中途按日程先离开了/);
  await dismissResultDialog(page);

  // Switch to Amiya in the office and read both borrowed books with original kojo intact.
  await button("阿米娅").click();
  await choose(page, "读书");
  assert.match(await log.innerText(), /和阿米娅一起读的书/);
  await choose(page, "《天灾详解》");
  assert.match(await dialog.innerText(), /《天灾详解》· 第2章/);
  assert.match(await dialog.innerText(), /阿米娅/);
  assert.doesNotMatch(await dialog.innerText(), /\{BookName\}|undefined|《罗德岛慢行札记》/);
  await dismissResultDialog(page);

  await choose(page, "读书");
  await choose(page, "《罗德岛慢行札记》");
  assert.match(await dialog.innerText(), /《罗德岛慢行札记》· 第2章/);
  assert.match(await dialog.innerText(), /阿米娅/);
  assert.doesNotMatch(await dialog.innerText(), /\{BookName\}|undefined|《天灾详解》/);
  await dismissResultDialog(page);
});
