import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import type { Page } from "playwright-core";
import type { Frame } from "../packages/protocol/src/index.ts";
import { dailyStatus, waitMinutes } from "./daily-actions.ts";
import { choose, openGame, travel } from "./daily-game.ts";

async function snapshotOf(page: Page) {
  const res = await page.request.post(new URL("rpc", page.url()).href, { data: { t: "hello" } });
  assert.equal(res.status(), 200);
  return ((await res.json()) as Frame).snapshot;
}

async function favorabilityOf(page: Page): Promise<Record<string, number>> {
  return (await snapshotOf(page)).views["favorability.values"] as Record<string, number>;
}

async function dismissDialogs(page: Page) {
  const dialog = page.getByRole("dialog", { name: "行动结果" });
  for (let i = 0; i < 8 && (await dialog.isVisible()); i++) {
    await dialog.locator(".er-scrollback").click();
  }
  await dialog.waitFor({ state: "hidden" });
}

async function dismissResult(page: Page) {
  const log = page.getByRole("log");
  for (let i = 0; i < 24 && (await log.isVisible()); i++) {
    await log.click();
  }
  assert.equal(await log.count(), 0);
}

async function selectPerson(page: Page, name: string) {
  const button = page.getByRole("region", { name: "同房角色" }).getByRole("button", { name, exact: true });
  await button.waitFor();
  if ((await button.getAttribute("aria-pressed")) !== "true") await button.click();
}

async function commandLabels(page: Page): Promise<string[]> {
  return page.getByRole("region", { name: "可执行指令" }).getByRole("button").allTextContents();
}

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

test("adult consensual H cycle (5201/6001/6002) works end-to-end with refusal, stop, daily switch, save/load, sleep, and mobile layout", async (t) => {
  const saveDir = await mkdtemp(join(tmpdir(), "erark-intimate-"));
  t.after(() => rm(saveDir, { recursive: true, force: true }));
  const page = await openGame(t, { saveDir });
  await page.setViewportSize({ width: 1280, height: 800 });

  // Progress Kal'tsit to lover alone in private office (07:00-08:30)
  await choose(page, "前往博士办公室");
  await selectPerson(page, "凯尔希");
  await choose(page, "聊天", 3);
  await dismissDialogs(page);
  await choose(page, "赠送礼物");
  await choose(page, "身体接触");
  await dismissDialogs(page);
  await choose(page, "牵手");
  await choose(page, "拥抱");
  await choose(page, "亲吻");
  assert.equal((await commandLabels(page)).includes("邀请H"), false);

  await choose(page, "告白");
  await dismissResult(page);

  // Now Kal'tsit is lover, alone in private office (around 08:17)
  assert.ok((await commandLabels(page)).includes("邀请H"));
  assert.equal((await commandLabels(page)).includes("结束H"), false);

  // Wait for Amiya to arrive in office at 08:30 (+ travel -> 08:42) -> Amiya never gets H & Kal'tsit refuses when not alone
  await waitMinutes(page, 25);
  await selectPerson(page, "阿米娅");
  assert.equal((await commandLabels(page)).includes("邀请H"), false);
  assert.equal((await commandLabels(page)).includes("结束H"), false);

  await selectPerson(page, "凯尔希");
  await choose(page, "邀请H");
  const refuseText = await page.getByRole("log").innerText();
  assert.match(refuseText, /并非独处/);
  assert.doesNotMatch(refuseText, /并不领情|否决了这一提议|\{[^}]+\}/);
  assert.equal(((await snapshotOf(page)).views["talk.intimate"] as { partner: string | null }).partner, null);

  // Meet Kal'tsit alone in private medical office (09:00-12:00)
  await travel(page, "办公室", "医疗部");
  await waitMinutes(page, 20);
  await selectPerson(page, "凯尔希");
  await dismissResult(page);

  // Save pre-consent snapshot to slot-1
  const dialog = page.getByRole("dialog");
  const slot1 = dialog.getByRole("listitem").filter({ hasText: "存档 1" });
  const slot2 = dialog.getByRole("listitem").filter({ hasText: "存档 2" });
  await page.getByRole("button", { name: "存档", exact: true }).click();
  await slot1.getByRole("button", { name: "保存" }).click();
  await dialog.getByText("已保存至存档 1。").waitFor();
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });

  // Double-click safety on 邀请H
  const commands = page.getByRole("region", { name: "可执行指令" });
  const inviteBtn = commands.getByRole("button", { name: "邀请H", exact: true });
  await inviteBtn.scrollIntoViewIfNeeded();
  const inviteBox = await inviteBtn.boundingBox();
  assert.ok(inviteBox);
  const revBefore = Number(await page.locator(".er-tail").getAttribute("data-rev"));
  await page.mouse.dblclick(inviteBox.x + inviteBox.width / 2, inviteBox.y + inviteBox.height / 2, { delay: 90 });
  await page.getByRole("log").waitFor();
  await page.locator(".er-choice:enabled").first().waitFor();
  assert.equal(await page.locator(".er-tail").getAttribute("data-rev"), String(revBefore + 1));
  assert.ok(await inviteBtn.isDisabled());
  const inviteText = await page.getByRole("log").innerText();
  assert.match(inviteText, /凯尔希/);
  assert.doesNotMatch(inviteText, /\{[^}]+\}|属于我们|慢慢来/);
  assert.match(await page.getByRole("region", { name: "凯尔希状态" }).innerText(), /亲密中/);

  // Dismiss result -> 结束H replaces 邀请H in-place, and only ONE 等待五分钟 button exists
  await dismissResult(page);
  const hLabels = await commandLabels(page);
  assert.equal(hLabels.length, new Set(hLabels).size);
  assert.ok(hLabels.includes("结束H"));
  assert.equal(hLabels.includes("邀请H"), false);
  assert.equal(hLabels.filter((l) => l === "等待五分钟").length, 1);

  // Mobile layout check while in H mode
  await page.setViewportSize({ width: 390, height: 844 });
  await checkLayout(page);
  await page.setViewportSize({ width: 1280, height: 800 });

  // 6001: 等待五分钟 twice -> time advances, energy drains, dialogue plays, daily fav capped at +2
  const beforeWait = await dailyStatus(page);
  const favBeforeWait = (await favorabilityOf(page)).kaltsit ?? 0;
  await choose(page, "等待五分钟");
  const waitText = await page.getByRole("log").innerText();
  assert.match(waitText, /等待了五分钟.*凯尔希/);
  assert.doesNotMatch(waitText, /\{[^}]+\}|游走|锁骨|爱抚|性幻想|放下防备|听你的节奏|不用急着说话/);
  const afterWait1 = await dailyStatus(page);
  const favAfterWait1 = (await favorabilityOf(page)).kaltsit ?? 0;
  assert.equal(afterWait1.stamina.energy, beforeWait.stamina.energy - 1);
  assert.equal(favAfterWait1, favBeforeWait + 1);

  await choose(page, "等待五分钟");
  const afterWait2 = await dailyStatus(page);
  const favAfterWait2 = (await favorabilityOf(page)).kaltsit ?? 0;
  assert.equal(afterWait2.stamina.energy, afterWait1.stamina.energy - 1);
  assert.equal(favAfterWait2, favAfterWait1);
  await dismissResult(page);

  // Save mid-H to slot-2 and confirm loading a mid-H save does NOT restore active H state
  await page.getByRole("button", { name: "存档", exact: true }).click();
  await slot2.getByRole("button", { name: "保存" }).click();
  await dialog.getByText("已保存至存档 2。").waitFor();
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });

  await page.getByRole("button", { name: "读档", exact: true }).click();
  await slot2.getByRole("button", { name: "读取" }).click();
  await dialog.waitFor({ state: "hidden" });
  const midLoadedSnap = await snapshotOf(page);
  assert.equal((midLoadedSnap.views["talk.intimate"] as { partner: string | null }).partner, null);
  assert.equal(
    midLoadedSnap.choices.some((c) => c.label === "结束H"),
    false,
  );
  assert.equal(
    midLoadedSnap.choices.some((c) => c.label === "邀请H"),
    true,
  );
  assert.doesNotMatch(await page.getByRole("region", { name: "凯尔希状态" }).innerText(), /亲密中/);
  await dismissResult(page);
  assert.equal((await commandLabels(page)).includes("结束H"), false);
  assert.ok((await commandLabels(page)).includes("邀请H"));

  // Loading pre-consent save slot-1 also stays out of H mode
  await page.getByRole("button", { name: "读档", exact: true }).click();
  await slot1.getByRole("button", { name: "读取" }).click();
  await dialog.waitFor({ state: "hidden" });
  const loadedSnap = await snapshotOf(page);
  assert.equal((loadedSnap.views["talk.intimate"] as { partner: string | null }).partner, null);
  assert.equal(
    loadedSnap.choices.some((c) => c.label === "结束H"),
    false,
  );
  assert.equal(
    loadedSnap.choices.some((c) => c.label === "邀请H"),
    true,
  );
  await dismissResult(page);
  assert.equal((await commandLabels(page)).includes("结束H"), false);
  assert.ok((await commandLabels(page)).includes("邀请H"));

  // Deselecting partner mid-H keeps 结束H directly available even after waiting
  await choose(page, "邀请H");
  await dismissResult(page);
  const selectedKaltsit = page
    .getByRole("region", { name: "同房角色" })
    .getByRole("button", { name: "凯尔希", exact: true, pressed: true });
  assert.equal(await selectedKaltsit.count(), 1);
  await selectedKaltsit.click();
  assert.ok((await commandLabels(page)).includes("结束H"));
  assert.equal(await commands.getByRole("button", { name: "结束H", exact: true }).isEnabled(), true);
  await choose(page, "等待五分钟");
  assert.equal(((await snapshotOf(page)).views["talk.intimate"] as { steps: number }).steps, 1);
  assert.ok((await commandLabels(page)).includes("结束H"));
  assert.equal(await commands.getByRole("button", { name: "结束H", exact: true }).isEnabled(), true);
  await choose(page, "结束H");
  assert.equal(((await snapshotOf(page)).views["talk.intimate"] as { partner: string | null }).partner, null);
  assert.match(await page.getByRole("log").innerText(), /结束了和凯尔希的H|欲望均已消解|拥入怀中|告一段落/);
  assert.ok(await commands.getByRole("button", { name: "结束H", exact: true }).isDisabled());
  await dismissResult(page);
  assert.equal((await commandLabels(page)).includes("结束H"), false);
  await selectPerson(page, "凯尔希");
  assert.ok((await commandLabels(page)).includes("邀请H"));

  // Re-enter H and voluntarily stop with 结束H (6002, double-click safe)
  await choose(page, "邀请H");
  await dismissResult(page);
  const endBtn = commands.getByRole("button", { name: "结束H", exact: true });
  await endBtn.scrollIntoViewIfNeeded();
  const endBox = await endBtn.boundingBox();
  assert.ok(endBox);
  const revBeforeEnd = Number(await page.locator(".er-tail").getAttribute("data-rev"));
  await page.mouse.dblclick(endBox.x + endBox.width / 2, endBox.y + endBox.height / 2, { delay: 90 });
  await page.getByRole("log").waitFor();
  await page.locator(".er-choice:enabled").first().waitFor();
  assert.equal(await page.locator(".er-tail").getAttribute("data-rev"), String(revBeforeEnd + 1));
  assert.ok(await endBtn.isDisabled());
  assert.match(await page.getByRole("log").innerText(), /结束了和凯尔希的H|欲望均已消解|拥入怀中|告一段落/);
  await dismissResult(page);
  assert.equal((await commandLabels(page)).includes("结束H"), false);
  assert.ok((await commandLabels(page)).includes("邀请H"));

  // Re-enter H then switch directly to a daily action (聊天) -> H auto-ends cleanly
  await choose(page, "邀请H");
  await dismissResult(page);
  await choose(page, "聊天");
  assert.equal(((await snapshotOf(page)).views["talk.intimate"] as { partner: string | null }).partner, null);
  await dismissResult(page);
  assert.equal((await commandLabels(page)).includes("结束H"), false);

  // Return to dorm, sleep to Day 2, and confirm normal next-day schedule and loop
  await travel(page, "博士房间", "控制中枢");
  await waitMinutes(page, 600);
  await choose(page, "睡觉");
  await dismissDialogs(page);
  assert.match(await page.locator(".er-clock").innerText(), /第2天/);
  assert.equal(((await snapshotOf(page)).views["talk.intimate"] as { partner: string | null }).partner, null);
});
