import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import type { Page } from "playwright-core";
import { waitMinutes } from "./daily-actions.ts";
import { choose, openGame } from "./daily-game.ts";

async function openDiary(page: Page) {
  const button = page.getByRole("button", { name: "日记", exact: true });
  await button.waitFor();
  await button.click();
  const dialog = page.getByRole("dialog", { name: "日记" });
  await dialog.waitFor();
  return dialog;
}

test("diary reviews today's automatic log, saves personal notes separately, exports txt, and costs no game time", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 1280, height: 800 });

  const diaryButton = page.getByRole("button", { name: "日记", exact: true });
  assert.equal(await diaryButton.getAttribute("aria-haspopup"), "dialog");

  await choose(page, "前往食堂");
  assert.equal(await diaryButton.count(), 0);
  await choose(page, "聊天");
  await choose(page, "品尝美食");
  await choose(page, "前往博士办公室");
  assert.equal(await diaryButton.count(), 0);
  await page.getByRole("button", { name: "凯尔希", pressed: true }).click();
  await choose(page, "处理公务");
  await choose(page, "前往博士房间");
  assert.equal(await diaryButton.count(), 1);

  const clockBefore = await page.locator(".er-clock > time").innerText();
  const revBefore = await page.locator(".er-tail").getAttribute("data-rev");
  await page.getByRole("button", { name: "行动记录" }).click();
  const logBefore = await page.getByRole("dialog", { name: "行动记录" }).innerText();
  await page.keyboard.press("Escape");
  await page.getByRole("dialog", { name: "行动记录" }).waitFor({ state: "hidden" });

  const dialog = await openDiary(page);
  assert.match(await dialog.locator(".dc-diary-date").innerText(), /^第1天$/);
  const autoText = await dialog.getByRole("region", { name: "今日经历" }).innerText();
  assert.match(autoText, /07:00[\s\S]*博士房间 → 食堂/);
  assert.match(autoText, /聊天 · 阿米娅/);
  assert.match(autoText, /品尝美食/);
  assert.match(autoText, /食堂 → 博士办公室/);
  assert.match(autoText, /处理公务/);
  assert.doesNotMatch(autoText, /处理公务 · /);
  assert.match(autoText, /博士办公室 → 博士房间/);
  assert.doesNotMatch(autoText, /进行了|移动至/);

  const noteBox = dialog.getByLabel("个人附言");
  assert.equal(await noteBox.inputValue(), "");
  assert.equal(await dialog.getByRole("button", { name: "清空附言" }).isDisabled(), true);

  const personalNote = "今天和阿米娅在食堂吃早饭。\n回房间整理完了一批批文。";
  await noteBox.fill(personalNote);
  assert.equal(await dialog.getByRole("button", { name: "清空附言" }).isDisabled(), false);

  const [download] = await Promise.all([
    page.waitForEvent("download"),
    dialog.getByRole("button", { name: "导出文本" }).click(),
  ]);
  assert.equal(download.suggestedFilename(), "博士_第1天_日记.txt");
  const exportedPath = await download.path();
  assert.ok(exportedPath);
  const exported = await readFile(exportedPath, "utf8");
  assert.match(exported, /^第1天（博士）\n\n【今日经历】\n/);
  assert.match(exported, /07:00 博士房间 → 食堂/);
  assert.match(exported, /聊天 · 阿米娅/);
  assert.match(exported, /\n\d{2}:\d{2} 处理公务\n/);
  assert.doesNotMatch(exported, /进行了|移动至/);
  assert.match(exported, /\n\n【个人附言】\n今天和阿米娅在食堂吃早饭。\n回房间整理完了一批批文。\n$/);
  assert.match(await dialog.getByRole("status").innerText(), /已导出 博士_第1天_日记\.txt。/);

  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });
  assert.equal(await page.locator(".er-clock > time").innerText(), clockBefore);
  assert.equal(await page.locator(".er-tail").getAttribute("data-rev"), revBefore);

  await page.getByRole("button", { name: "行动记录" }).click();
  assert.equal(await page.getByRole("dialog", { name: "行动记录" }).innerText(), logBefore);
  await page.keyboard.press("Escape");
  await page.getByRole("dialog", { name: "行动记录" }).waitFor({ state: "hidden" });

  const reopened = await openDiary(page);
  assert.equal(await reopened.getByLabel("个人附言").inputValue(), personalNote);
  await reopened.getByRole("button", { name: "清空附言" }).click();
  assert.equal(await reopened.getByLabel("个人附言").inputValue(), "");
  await reopened.getByRole("button", { name: "关闭" }).click();
  await reopened.waitFor({ state: "hidden" });

  const afterClear = await openDiary(page);
  assert.equal(await afterClear.getByLabel("个人附言").inputValue(), "");
  await afterClear.getByRole("button", { name: "关闭" }).click();
});

test("diary stays isolated across saves, new games, day rollover, and legacy saves", async (t) => {
  const saveDir = await mkdtemp(join(tmpdir(), "erark-diary-saves-"));
  t.after(() => rm(saveDir, { recursive: true, force: true }));
  const page = await openGame(t, { saveDir });
  await page.setViewportSize({ width: 1280, height: 800 });

  const saveButton = (name: string) => page.getByRole("button", { name, exact: true });
  const saveSlot = (slotNum: number) =>
    page
      .getByRole("dialog")
      .getByRole("listitem")
      .filter({ hasText: `存档 ${slotNum}` });

  // Game A: do an action, write Day 1 note, save to slot 1
  await choose(page, "前往博士办公室");
  await page.getByRole("button", { name: "凯尔希", pressed: true }).click();
  await choose(page, "处理公务");
  await choose(page, "前往博士房间");

  let diary = await openDiary(page);
  await diary.getByLabel("个人附言").fill("存档A-第1天附言");
  await diary.getByRole("button", { name: "关闭" }).click();
  await diary.waitFor({ state: "hidden" });

  await saveButton("存档").click();
  await saveSlot(1).getByRole("button", { name: "保存" }).click();
  await page.getByText("已保存至存档 1。").waitFor();
  await page.keyboard.press("Escape");

  // Game B: fresh game must not inherit Game A's entries or note
  await saveButton("主菜单").click();
  await saveButton("开始新游戏").click();
  await page.locator(".er-tail").waitFor();

  diary = await openDiary(page);
  assert.match(await diary.getByRole("region", { name: "今日经历" }).innerText(), /今日暂无经历记录/);
  assert.equal(await diary.getByLabel("个人附言").inputValue(), "");
  await diary.getByRole("button", { name: "关闭" }).click();
  await diary.waitFor({ state: "hidden" });

  await choose(page, "等待五分钟");
  diary = await openDiary(page);
  await diary.getByLabel("个人附言").fill("存档B-第1天附言");
  await diary.getByRole("button", { name: "关闭" }).click();
  await diary.waitFor({ state: "hidden" });

  await saveButton("存档").click();
  await saveSlot(2).getByRole("button", { name: "保存" }).click();
  await page.getByText("已保存至存档 2。").waitFor();
  await page.keyboard.press("Escape");

  // Reload Game A (slot 1): restores Game A's log and note only
  await saveButton("读档").click();
  await saveSlot(1).getByRole("button", { name: "读取" }).click();
  await page.getByRole("dialog").waitFor({ state: "hidden" });

  diary = await openDiary(page);
  assert.match(await diary.getByRole("region", { name: "今日经历" }).innerText(), /处理公务/);
  assert.equal(await diary.getByLabel("个人附言").inputValue(), "存档A-第1天附言");
  await diary.getByRole("button", { name: "关闭" }).click();
  await diary.waitFor({ state: "hidden" });

  // Reload Game B (slot 2): restores Game B's log and note only
  await saveButton("读档").click();
  await saveSlot(2).getByRole("button", { name: "读取" }).click();
  await page.getByRole("dialog").waitFor({ state: "hidden" });

  diary = await openDiary(page);
  const gameBAuto = await diary.getByRole("region", { name: "今日经历" }).innerText();
  assert.match(gameBAuto, /等待五分钟/);
  assert.doesNotMatch(gameBAuto, /处理公务/);
  assert.equal(await diary.getByLabel("个人附言").inputValue(), "存档B-第1天附言");
  await diary.getByRole("button", { name: "关闭" }).click();
  await diary.waitFor({ state: "hidden" });

  // Return to Game A, sleep into Day 2: Day 2 starts clean without Day 1 entries or notes
  await saveButton("读档").click();
  await saveSlot(1).getByRole("button", { name: "读取" }).click();
  await page.getByRole("dialog").waitFor({ state: "hidden" });

  await waitMinutes(page, 720);
  await choose(page, "睡觉");
  assert.equal(await page.locator(".er-clock > time").innerText(), "第2天 07:00 · 清晨");
  if (await page.getByRole("dialog").isVisible()) {
    await page.keyboard.press("Escape");
    await page.getByRole("dialog").waitFor({ state: "hidden" });
  }

  diary = await openDiary(page);
  assert.match(await diary.locator(".dc-diary-date").innerText(), /^第2天$/);
  assert.match(await diary.getByRole("region", { name: "今日经历" }).innerText(), /今日暂无经历记录/);
  assert.equal(await diary.getByLabel("个人附言").inputValue(), "");
  await diary.getByLabel("个人附言").fill("存档A-第2天附言");
  await diary.getByRole("button", { name: "关闭" }).click();
  await diary.waitFor({ state: "hidden" });

  // Load pre-sleep autosave (Day 1 evening): returns to Day 1 entries & Day 1 note, not Day 2
  await saveButton("读档").click();
  await page
    .getByRole("dialog")
    .getByRole("listitem")
    .filter({ hasText: "自动存档（睡前）" })
    .getByRole("button", { name: "读取" })
    .click();
  await page.getByRole("dialog").waitFor({ state: "hidden" });

  diary = await openDiary(page);
  assert.match(await diary.locator(".dc-diary-date").innerText(), /^第1天$/);
  assert.match(await diary.getByRole("region", { name: "今日经历" }).innerText(), /处理公务/);
  assert.equal(await diary.getByLabel("个人附言").inputValue(), "存档A-第1天附言");
  await diary.getByRole("button", { name: "关闭" }).click();
  await diary.waitFor({ state: "hidden" });

  const slot1Raw = JSON.parse(await readFile(join(saveDir, "slot-1.json"), "utf8")) as {
    state: { globals: Record<string, unknown> };
  };
  for (const key of Object.keys(slot1Raw.state.globals)) {
    if (key.startsWith("day_cycle.")) delete slot1Raw.state.globals[key];
  }
  await writeFile(join(saveDir, "slot-3.json"), JSON.stringify(slot1Raw));
  const slot2Raw = JSON.parse(await readFile(join(saveDir, "slot-2.json"), "utf8")) as {
    state: { globals: Record<string, unknown> };
  };
  for (const key of Object.keys(slot2Raw.state.globals)) {
    if (key.startsWith("day_cycle.")) delete slot2Raw.state.globals[key];
  }
  await writeFile(join(saveDir, "slot-4.json"), JSON.stringify(slot2Raw));

  await saveButton("主菜单").click();
  await saveButton("读取存档").click();
  await saveSlot(3).getByRole("button", { name: "读取" }).click();
  await page.getByRole("dialog").waitFor({ state: "hidden" });

  diary = await openDiary(page);
  assert.match(await diary.getByRole("region", { name: "今日经历" }).innerText(), /今日暂无经历记录/);
  assert.equal(await diary.getByLabel("个人附言").inputValue(), "");
  await diary.getByLabel("个人附言").fill("旧档附言");
  await diary.getByRole("button", { name: "关闭" }).click();
  await diary.waitFor({ state: "hidden" });

  // Reloading the same untouched legacy save keeps its personal note
  await saveButton("读档").click();
  await saveSlot(3).getByRole("button", { name: "读取" }).click();
  await page.getByRole("dialog").waitFor({ state: "hidden" });

  diary = await openDiary(page);
  assert.equal(await diary.getByLabel("个人附言").inputValue(), "旧档附言");
  await diary.getByRole("button", { name: "关闭" }).click();
  await diary.waitFor({ state: "hidden" });

  // Loading another legacy save stays isolated and keeps its own note
  await saveButton("读档").click();
  await saveSlot(4).getByRole("button", { name: "读取" }).click();
  await page.getByRole("dialog").waitFor({ state: "hidden" });

  diary = await openDiary(page);
  assert.equal(await diary.getByLabel("个人附言").inputValue(), "");
  await diary.getByLabel("个人附言").fill("旧档4附言");
  await diary.getByRole("button", { name: "关闭" }).click();
  await diary.waitFor({ state: "hidden" });

  // Returning to legacy slot 3 still restores slot 3's note only
  await saveButton("读档").click();
  await saveSlot(3).getByRole("button", { name: "读取" }).click();
  await page.getByRole("dialog").waitFor({ state: "hidden" });

  diary = await openDiary(page);
  assert.equal(await diary.getByLabel("个人附言").inputValue(), "旧档附言");
  await diary.getByRole("button", { name: "关闭" }).click();
  await diary.waitFor({ state: "hidden" });
});

test("diary dialog fits desktop and compact mobile viewports without overflow", async (t) => {
  const page = await openGame(t);
  for (const [width, height] of [
    [1280, 800],
    [390, 844],
    [320, 568],
    [568, 320],
  ] as const) {
    await page.setViewportSize({ width, height });
    await choose(page, "等待五分钟");

    const dialog = await openDiary(page);
    await dialog.getByLabel("个人附言").fill("测试布局是否完整展示。");
    const metrics = await page.evaluate(() => {
      const el = document.querySelector<HTMLDialogElement>("dialog.dc-diary");
      if (!el) return null;
      const box = el.getBoundingClientRect();
      const buttons = Array.from(el.querySelectorAll<HTMLButtonElement>("button"));
      return {
        pageOverflow: document.documentElement.scrollWidth > window.innerWidth,
        dialogOverflowX: el.scrollWidth > el.clientWidth + 1,
        fitsWidth: box.left >= -1 && box.right <= window.innerWidth + 1,
        fitsHeight: box.top >= -1 && box.bottom <= window.innerHeight + 1,
        minButtonHeight: Math.min(...buttons.map((b) => b.getBoundingClientRect().height)),
      };
    });
    assert.ok(metrics);
    assert.equal(metrics.pageOverflow, false, `${width}x${height} page overflow`);
    assert.equal(metrics.dialogOverflowX, false, `${width}x${height} dialog horizontal overflow`);
    assert.equal(metrics.fitsWidth, true, `${width}x${height} dialog exceeds viewport width`);
    assert.equal(metrics.fitsHeight, true, `${width}x${height} dialog exceeds viewport height`);
    assert.ok(metrics.minButtonHeight >= 44, `${width}x${height} button too short: ${metrics.minButtonHeight}`);
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
  }
});

test("diary keeps roundtrips, reflects cross-tab clears, and warns on storage quota failure", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 1280, height: 800 });

  // Immediate multi-hop round-trip preserves the turnaround destination instead of collapsing to corridor hops
  await choose(page, "前往食堂");
  await choose(page, "前往博士房间");

  let dialog = await openDiary(page);
  const items = await dialog.getByRole("listitem").allInnerTexts();
  assert.deepEqual(
    items.map((line) => line.replace(/\s+/g, " ").trim()),
    ["07:00 博士房间 → 食堂", "07:12 食堂 → 博士房间"],
  );
  await dialog.getByLabel("个人附言").fill("书架边的记录");
  await dialog.getByRole("button", { name: "关闭" }).click();
  await dialog.waitFor({ state: "hidden" });

  // Clearing the note in a second tab must not resurface from an in-memory mirror in the first tab
  const tab = await page.context().newPage();
  await tab.setViewportSize({ width: 1280, height: 800 });
  await tab.goto(page.url());
  await tab.locator(".er-tail").waitFor();
  const tabDialog = await openDiary(tab);
  assert.equal(await tabDialog.getByLabel("个人附言").inputValue(), "书架边的记录");
  await tabDialog.getByRole("button", { name: "清空附言" }).click();
  assert.equal(await tabDialog.getByRole("status").innerText(), "已清空个人附言。");
  await tabDialog.getByRole("button", { name: "关闭" }).click();
  await tabDialog.waitFor({ state: "hidden" });
  await tab.close();

  dialog = await openDiary(page);
  assert.equal(await dialog.getByLabel("个人附言").inputValue(), "");
  await dialog.getByLabel("个人附言").fill("一");
  await dialog.getByRole("button", { name: "关闭" }).click();
  await dialog.waitFor({ state: "hidden" });

  // Quota failure must warn and keep the unsaved draft across reopen instead of reverting to stale storage
  await page.evaluate(() => {
    let amount = 0;
    for (let step = 1024 * 1024; step > 0; step = Math.floor(step / 2)) {
      for (;;) {
        try {
          window.localStorage.setItem("erark.test.quota", "q".repeat(amount + step));
          amount += step;
        } catch {
          break;
        }
      }
    }
  });
  try {
    dialog = await openDiary(page);
    await dialog.getByLabel("个人附言").fill("我的新日记内容被保存了吗？");
    assert.equal(await dialog.getByLabel("个人附言").inputValue(), "我的新日记内容被保存了吗？");
    assert.match(await dialog.getByRole("status").innerText(), /未保存草稿/);
    await dialog.getByRole("button", { name: "关闭" }).click();
    await dialog.waitFor({ state: "hidden" });

    dialog = await openDiary(page);
    assert.equal(await dialog.getByLabel("个人附言").inputValue(), "我的新日记内容被保存了吗？");
    assert.match(await dialog.getByRole("status").innerText(), /未保存草稿/);
    await dialog.getByRole("button", { name: "关闭" }).click();
    await dialog.waitFor({ state: "hidden" });
  } finally {
    await page.evaluate(() => {
      window.localStorage.removeItem("erark.test.quota");
    });
  }

  // Once storage space returns, editing persists again and clears the unsaved-draft warning
  dialog = await openDiary(page);
  await dialog.getByLabel("个人附言").fill("恢复保存后的附言");
  assert.equal(await dialog.getByRole("status").innerText(), "");
  await dialog.getByRole("button", { name: "关闭" }).click();
  await dialog.waitFor({ state: "hidden" });

  dialog = await openDiary(page);
  assert.equal(await dialog.getByLabel("个人附言").inputValue(), "恢复保存后的附言");
  assert.equal(await dialog.getByRole("status").innerText(), "");
  await dialog.getByRole("button", { name: "关闭" }).click();
  await dialog.waitFor({ state: "hidden" });
});
