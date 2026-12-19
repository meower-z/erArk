import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import type { Page } from "playwright-core";
import { loadEnabledPluginIds } from "../apps/server/src/server.ts";
import { dailyStatus, waitMinutes } from "./daily-actions.ts";
import { choose, dismissResultDialog, openGame, travel } from "./daily-game.ts";

async function checkLayout(page: Page) {
  const metrics = await page.evaluate(() => ({
    overflow: document.documentElement.scrollWidth > window.innerWidth,
    minFont: Math.min(
      ...Array.from(document.querySelectorAll("body *"))
        .filter((el) => el.textContent?.trim())
        .map((el) => Number.parseFloat(getComputedStyle(el).fontSize)),
    ),
    minBtn: Math.min(
      ...Array.from(document.querySelectorAll<HTMLButtonElement>(".er-choice, .er-roster-open"))
        .filter((el) => el.offsetParent !== null)
        .map((el) => el.getBoundingClientRect().height),
    ),
  }));
  assert.equal(metrics.overflow, false);
  assert.ok(metrics.minFont >= 14, `minFont ${metrics.minFont} < 14`);
  assert.ok(metrics.minBtn >= 44, `minBtn ${metrics.minBtn} < 44`);
}

test("roster travel, follow movement, shared activities, double-click safety, and ending follow work end-to-end", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 1280, height: 800 });
  const commands = page.getByRole("region", { name: "可执行指令" });
  const portraits = page.getByRole("region", { name: "同房角色" });
  const roster = page.getByRole("dialog", { name: "干员位置一览" });

  await page.getByRole("button", { name: "干员位置一览", exact: true }).click();
  await roster.waitFor();
  assert.match(await roster.locator('[data-actor="amiya"]').innerText(), /阿米娅.*享用早餐.*食堂/s);
  assert.match(await roster.locator('[data-actor="kaltsit"]').innerText(), /凯尔希.*核对舰务报告.*博士办公室/s);
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 07:00 · 清晨");
  await checkLayout(page);

  await roster.getByRole("button", { name: "前往阿米娅所在的食堂" }).click();
  await roster.waitFor({ state: "hidden" });
  await page.locator('.er-scene[data-room="canteen"]').waitFor();
  assert.equal(await portraits.getByRole("button", { name: "阿米娅", pressed: true }).count(), 1);

  assert.equal(await commands.getByRole("button", { name: "邀请同行", exact: true }).count(), 1);
  assert.equal(await commands.getByRole("button", { name: "结束同行", exact: true }).count(), 0);
  await portraits.getByRole("button", { name: "阿米娅" }).click();
  assert.equal(await commands.getByRole("button", { name: "邀请同行", exact: true }).count(), 0);
  assert.equal(await commands.getByRole("button", { name: "结束同行", exact: true }).count(), 0);
  assert.ok(await commands.getByRole("button", { name: "聊天", exact: true }).isDisabled());
  await portraits.getByRole("button", { name: "阿米娅" }).click();

  const invite = commands.getByRole("button", { name: "邀请同行", exact: true });
  const inviteSlot = await invite.boundingBox();
  assert.ok(inviteSlot);
  const revBeforeInvite = Number(await page.locator(".er-tail").getAttribute("data-rev"));
  await page.mouse.dblclick(inviteSlot.x + inviteSlot.width / 2, inviteSlot.y + inviteSlot.height / 2, { delay: 90 });
  await page.locator(".er-choice:enabled").first().waitFor();
  assert.equal(await page.locator(".er-tail").getAttribute("data-rev"), String(revBeforeInvite + 1));
  assert.ok(await invite.isDisabled());
  assert.deepEqual(await invite.boundingBox(), inviteSlot);
  assert.match(await page.getByRole("region", { name: "阿米娅状态" }).innerText(), /同行中/);

  await page.getByRole("log").click();
  assert.equal(await commands.getByRole("button", { name: "邀请同行", exact: true }).count(), 0);
  assert.equal(await commands.getByRole("button", { name: "结束同行", exact: true }).count(), 1);
  assert.equal((await dailyStatus(page)).activity?.amiya, "同行中");

  await choose(page, "前往博士办公室");
  assert.equal(await portraits.getByRole("button", { name: "阿米娅", pressed: true }).count(), 1);
  assert.equal(await portraits.getByRole("button", { name: "凯尔希", pressed: false }).count(), 1);
  assert.match(await page.getByRole("region", { name: "阿米娅状态" }).innerText(), /同行中/);

  assert.equal((await dailyStatus(page)).stamina.pendingWork, 4);
  await choose(page, "处理公务");
  assert.equal((await dailyStatus(page)).stamina.pendingWork, 2);
  assert.match(await page.getByRole("log").innerText(), /阿米娅：「(博士，今天信使们|博士，辛苦了|稍微休息一下)/);

  await travel(page, "棋牌室", "生活娱乐区");
  assert.equal(await portraits.getByRole("button", { name: "阿米娅", pressed: true }).count(), 1);
  await choose(page, "下棋");
  assert.equal(await page.locator(".er-favorability-badge").textContent(), "好感度:1(G)");
  await page.getByRole("log").click();

  const endFollow = commands.getByRole("button", { name: "结束同行", exact: true });
  const endSlot = await endFollow.boundingBox();
  assert.ok(endSlot);
  const revBeforeEnd = Number(await page.locator(".er-tail").getAttribute("data-rev"));
  await page.mouse.dblclick(endSlot.x + endSlot.width / 2, endSlot.y + endSlot.height / 2, { delay: 90 });
  await page.locator(".er-choice:enabled").first().waitFor();
  assert.equal(await page.locator(".er-tail").getAttribute("data-rev"), String(revBeforeEnd + 1));
  assert.ok(await endFollow.isDisabled());
  assert.deepEqual(await endFollow.boundingBox(), endSlot);
  await page.getByRole("log").click();
  assert.equal(await commands.getByRole("button", { name: "结束同行", exact: true }).count(), 0);
  assert.equal(await commands.getByRole("button", { name: "邀请同行", exact: true }).count(), 1);
  assert.doesNotMatch(await page.getByRole("region", { name: "阿米娅状态" }).innerText(), /同行中/);

  await waitMinutes(page, 5);
  assert.equal(await portraits.getByRole("button", { name: "阿米娅" }).count(), 0);
  assert.match(await page.getByRole("log").innerText(), /阿米娅离开了棋牌室。/);
});

test("saving preserves follow state, sleeping separates the follower, and mobile layouts stay clean", async (t) => {
  const saveDir = await mkdtemp(join(tmpdir(), "erark-follow-"));
  t.after(() => rm(saveDir, { recursive: true, force: true }));
  const page = await openGame(t, { saveDir });
  const roster = page.getByRole("dialog", { name: "干员位置一览" });
  const portraits = page.getByRole("region", { name: "同房角色" });

  await page.getByRole("button", { name: "干员位置一览", exact: true }).click();
  await roster.waitFor();
  await checkLayout(page);
  await roster.getByRole("button", { name: "前往凯尔希所在的博士办公室" }).click();
  await page.locator('.er-scene[data-room="office"]').waitFor();
  assert.equal(await portraits.getByRole("button", { name: "凯尔希", pressed: true }).count(), 1);

  await choose(page, "邀请同行");
  assert.match(await page.getByRole("region", { name: "凯尔希状态" }).innerText(), /同行中/);

  const dialog = page.getByRole("dialog");
  await page.getByRole("button", { name: "存档", exact: true }).click();
  await dialog.getByRole("listitem").filter({ hasText: "存档 1" }).getByRole("button", { name: "保存" }).click();
  await dialog.getByText("已保存至存档 1。").waitFor();
  await page.keyboard.press("Escape");

  await choose(page, "前往走廊");
  assert.equal(await portraits.getByRole("button", { name: "凯尔希", pressed: true }).count(), 1);

  await page.getByRole("button", { name: "读档", exact: true }).click();
  await dialog.getByRole("listitem").filter({ hasText: "存档 1" }).getByRole("button", { name: "读取" }).click();
  await dialog.waitFor({ state: "hidden" });
  await page.locator('.er-scene[data-room="office"]').waitFor();
  assert.match(await page.getByRole("region", { name: "凯尔希状态" }).innerText(), /同行中/);

  await choose(page, "前往博士房间");
  assert.equal(await portraits.getByRole("button", { name: "凯尔希", pressed: true }).count(), 1);
  await waitMinutes(page, 12 * 60);
  await choose(page, "睡觉");
  await dismissResultDialog(page);
  assert.equal(await page.locator(".er-clock").textContent(), "第2天 07:00 · 清晨");
  assert.equal(await portraits.getByRole("button").count(), 0);

  await page.getByRole("button", { name: "干员位置一览", exact: true }).click();
  await roster.waitFor();
  assert.match(await roster.locator('[data-actor="kaltsit"]').innerText(), /凯尔希.*核对舰务报告.*博士办公室/s);
  assert.doesNotMatch(await roster.innerText(), /同行中/);
  await page.keyboard.press("Escape");

  await page.setViewportSize({ width: 320, height: 568 });
  await checkLayout(page);
});

test("干员位置一览 still works from world when schedule is toggled off", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "erark-follow-nosched-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const configPath = join(dir, "plugins.json");
  const enabled = loadEnabledPluginIds().filter((id) => id !== "schedule");
  await writeFile(configPath, JSON.stringify({ enabled }));

  const page = await openGame(t, { configPath });
  const roster = page.getByRole("dialog", { name: "干员位置一览" });
  await page.getByRole("button", { name: "干员位置一览", exact: true }).click();
  await roster.waitFor();
  assert.match(await roster.locator('[data-actor="amiya"]').innerText(), /阿米娅.*食堂/s);
  await roster.getByRole("button", { name: "前往阿米娅所在的食堂" }).click();
  await page.locator('.er-scene[data-room="canteen"]').waitFor();
  assert.equal(await page.getByRole("button", { name: "邀请同行", exact: true }).count(), 0);
  assert.equal(await page.getByRole("button", { name: "结束同行", exact: true }).count(), 0);
});
