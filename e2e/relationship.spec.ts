import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import type { Page } from "playwright-core";
import type { Frame } from "../packages/protocol/src/index.ts";
import { waitMinutes } from "./daily-actions.ts";
import { choose, openGame, travel } from "./daily-game.ts";

const ADULT_LABELS = ["身体接触", "按摩", "牵手", "拥抱", "亲吻", "告白"] as const;

async function favorability(page: Page): Promise<Record<string, number>> {
  const res = await page.request.post(new URL("rpc", page.url()).href, { data: { t: "hello" } });
  assert.equal(res.status(), 200);
  const { snapshot } = (await res.json()) as Frame;
  return snapshot.views["favorability.values"] as Record<string, number>;
}

async function dismissDialogs(page: Page) {
  const dialog = page.getByRole("dialog", { name: "行动结果" });
  for (let i = 0; i < 8 && (await dialog.isVisible()); i++) {
    await dialog.locator(".er-scrollback").click();
  }
  await dialog.waitFor({ state: "hidden" });
}

async function selectPerson(page: Page, name: string) {
  const button = page.getByRole("region", { name: "同房角色" }).getByRole("button", { name, exact: true });
  await button.waitFor();
  if ((await button.getAttribute("aria-pressed")) !== "true") await button.click();
}

async function dismissResult(page: Page) {
  const log = page.getByRole("log");
  for (let i = 0; i < 24 && (await log.isVisible()); i++) {
    await log.click();
  }
  assert.equal(await log.count(), 0);
}

async function commandLabels(page: Page): Promise<string[]> {
  return page.getByRole("region", { name: "可执行指令" }).getByRole("button").allTextContents();
}

test("chatting when an operator leaves mid-talk settles as interrupted with zero favorability gain", async (t) => {
  const page = await openGame(t);
  await choose(page, "前往博士办公室");
  await waitMinutes(page, 105);
  assert.equal((await favorability(page)).kaltsit, 0);
  await choose(page, "聊天");
  assert.equal((await favorability(page)).kaltsit, 1);
  await choose(page, "聊天");
  assert.equal((await favorability(page)).kaltsit, 1);
  assert.match(await page.getByRole("log").innerText(), /凯尔希中途离开了，交谈只好暂告一段落/);
  assert.equal(await page.getByRole("region", { name: "同房角色" }).getByRole("button", { name: "凯尔希" }).count(), 0);
});

test("Amiya stays limited to colleague interactions and afternoon complaints even at high favorability", async (t) => {
  const page = await openGame(t);
  await waitMinutes(page, 405);
  await choose(page, "前往博士办公室");
  await selectPerson(page, "阿米娅");
  const afternoonLabels = await commandLabels(page);
  assert.ok(afternoonLabels.includes("听牢骚"));
  for (const label of ADULT_LABELS) assert.equal(afternoonLabels.includes(label), false);

  await choose(page, "听牢骚");
  assert.match(await page.getByRole("log").innerText(), /心情好转/);
  assert.equal((await favorability(page)).amiya, 1);

  await choose(page, "聊天", 2);
  await dismissDialogs(page);
  assert.equal((await favorability(page)).amiya, 3);
  const closeLabels = await commandLabels(page);
  assert.ok(closeLabels.includes("赠送礼物"));
  for (const label of ADULT_LABELS) assert.equal(closeLabels.includes(label), false);

  await choose(page, "赠送礼物");
  assert.match(await page.getByRole("log").innerText(), /贴纸|日程本/);
  assert.equal((await favorability(page)).amiya, 5);
  assert.ok(await page.getByRole("button", { name: "赠送礼物", exact: true }).isDisabled());
  await dismissResult(page);
  assert.equal((await commandLabels(page)).includes("赠送礼物"), false);
  for (const label of ADULT_LABELS) assert.equal((await commandLabels(page)).includes(label), false);
});

test("declining to hold hands in private does not imply there are other people present", async (t) => {
  const page = await openGame(t);
  await choose(page, "前往博士办公室");
  await choose(page, "聊天", 3);
  await dismissDialogs(page);
  await choose(page, "赠送礼物");
  await choose(page, "邀请同行");
  await choose(page, "前往博士房间");
  assert.equal(await page.getByRole("region", { name: "同房角色" }).getByRole("button").count(), 1);
  assert.equal((await favorability(page)).kaltsit, 5);
  await choose(page, "牵手");
  const reply = await page.getByRole("log").innerText();
  assert.match(reply, /凯尔希/);
  assert.doesNotMatch(reply, /等独处|旁人|人来人往/);
  assert.equal((await favorability(page)).kaltsit, 5);
});

test("Kal'tsit progresses through adult consensual interactions, public leave, apology, confession, and save/load", async (t) => {
  const saveDir = await mkdtemp(join(tmpdir(), "erark-relation-"));
  t.after(() => rm(saveDir, { recursive: true, force: true }));
  const page = await openGame(t, { saveDir });

  await choose(page, "前往博士办公室");
  await choose(page, "聊天", 3);
  await dismissDialogs(page);
  assert.equal((await favorability(page)).kaltsit, 3);
  const closeLabels = await commandLabels(page);
  for (const label of ["赠送礼物", "身体接触", "按摩"]) assert.ok(closeLabels.includes(label));

  await choose(page, "赠送礼物");
  assert.equal((await favorability(page)).kaltsit, 5);
  assert.ok((await commandLabels(page)).includes("牵手"));

  await choose(page, "身体接触");
  await dismissDialogs(page);
  assert.equal((await favorability(page)).kaltsit, 6);
  for (const label of ["拥抱", "亲吻", "告白"]) assert.ok((await commandLabels(page)).includes(label));

  await choose(page, "牵手");
  await choose(page, "拥抱");
  await choose(page, "亲吻");
  assert.equal((await favorability(page)).kaltsit, 10);

  // Wait for Amiya to enter the office so Kal'tsit is no longer alone (effective privacy -> public)
  await waitMinutes(page, 30);
  await choose(page, "邀请同行");
  await page.locator(".er-target").getByText("同行中").waitFor();
  await selectPerson(page, "凯尔希");
  await choose(page, "告白");
  const refuseConfession = await page.getByRole("log").innerText();
  assert.match(refuseConfession, /告白失败了|无论场合还是心境都不够妥当/);
  assert.doesNotMatch(refuseConfession, /从凯尔希的视野里消失|转身离开|凯尔希离开了/);
  assert.equal(await page.getByRole("region", { name: "同房角色" }).getByRole("button", { name: "凯尔希" }).count(), 1);
  assert.ok((await commandLabels(page)).includes("告白"));

  // Embracing in non-alone room at affection triggers leave + anger
  await choose(page, "拥抱");
  assert.match(await page.getByRole("log").innerText(), /在这种场合贸然靠近实在失礼|离开了房间/);
  assert.equal((await favorability(page)).kaltsit, 9);
  assert.equal(await page.getByRole("region", { name: "同房角色" }).getByRole("button", { name: "凯尔希" }).count(), 0);

  // Follow angry Kal'tsit to corridor: romantic actions hidden, angry chat gives no fav, apology forgives
  await choose(page, "前往走廊");
  await selectPerson(page, "凯尔希");
  const angryLabels = await commandLabels(page);
  assert.ok(angryLabels.includes("道歉"));
  assert.equal(angryLabels.includes("结束同行"), false);
  assert.equal(angryLabels.includes("邀请同行"), false);
  assert.doesNotMatch(await page.locator(".er-target").innerText(), /同行中/);
  for (const label of ADULT_LABELS) assert.equal(angryLabels.includes(label), false);
  await choose(page, "聊天");
  const angryReply = await page.getByRole("log").innerText();
  assert.match(angryReply, /凯尔希/);
  assert.doesNotMatch(angryReply, /转身离开|凯尔希离开了/);
  assert.equal(await page.getByRole("region", { name: "同房角色" }).getByRole("button", { name: "凯尔希" }).count(), 1);
  assert.equal((await favorability(page)).kaltsit, 9);
  await choose(page, "道歉");
  assert.match(await page.getByRole("log").innerText(), /气消了下来/);
  assert.ok(await page.getByRole("button", { name: "道歉", exact: true }).isDisabled());
  await dismissResult(page);
  assert.equal((await commandLabels(page)).includes("道歉"), false);
  assert.ok((await commandLabels(page)).includes("邀请同行"));

  // Meet Kal'tsit alone in medical office (private), warm mood with massage, then confess
  await travel(page, "办公室", "医疗部");
  await selectPerson(page, "凯尔希");
  await choose(page, "按摩");
  assert.equal((await favorability(page)).kaltsit, 10);
  await choose(page, "告白");
  assert.match(await page.getByRole("log").innerText(), /以恋人的身份|成为了恋人/);
  assert.equal((await favorability(page)).kaltsit, 13);
  assert.ok(await page.getByRole("button", { name: "告白", exact: true }).isDisabled());
  await dismissResult(page);
  assert.equal((await commandLabels(page)).includes("告白"), false);

  // Save, reload, and verify lover state persists across reload and sleep to day 2
  const dialog = page.getByRole("dialog");
  const slot = dialog.getByRole("listitem").filter({ hasText: "存档 1" });
  await page.getByRole("button", { name: "存档", exact: true }).click();
  await slot.getByRole("button", { name: "保存" }).click();
  await dialog.getByText("已保存至存档 1。").waitFor();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "读档", exact: true }).click();
  await slot.getByRole("button", { name: "读取" }).click();
  await dialog.waitFor({ state: "hidden" });
  assert.equal((await favorability(page)).kaltsit, 13);
  assert.equal((await commandLabels(page)).includes("告白"), false);

  await travel(page, "博士房间", "控制中枢");
  await waitMinutes(page, 600);
  await choose(page, "睡觉");
  await dismissDialogs(page);
  await choose(page, "前往博士办公室");
  assert.ok((await commandLabels(page)).includes("赠送礼物"));
  assert.equal((await commandLabels(page)).includes("告白"), false);
});

test("Kal'tsit accepted office interactions stay consensual and never narrate an unperformed departure", async (t) => {
  const page = await openGame(t, { seed: 12n });
  await page.setViewportSize({ width: 320, height: 568 });
  await choose(page, "前往博士办公室");
  const actions = ["聊天", "聊天", "聊天", "赠送礼物", "身体接触", "身体接触", "身体接触", "亲吻", "拥抱", "拥抱"];
  for (const action of actions) {
    await choose(page, action);
    const text = await page.locator(".er-round").last().innerText();
    assert.doesNotMatch(text, /凯尔希离开了|摸摸鼻子，转身离开|转身就跑|被医疗干员叫走/);
    assert.doesNotMatch(text, /强硬的把凯尔希抱在怀里|发现落单的凯尔希，袭击|飞快的啄了一下|无法躲避|略微的不适/);
    if (await page.getByRole("dialog", { name: "行动结果" }).isVisible()) {
      await dismissDialogs(page);
    } else if (await page.getByRole("log").isVisible()) {
      await dismissResult(page);
    }
    const kaltsit = page.getByRole("region", { name: "同房角色" }).getByRole("button", { name: "凯尔希", exact: true });
    assert.equal(await kaltsit.getAttribute("aria-pressed"), "true");
    assert.equal(await page.getByRole("button", { name: "聊天", exact: true }).isEnabled(), true);
  }
  assert.equal((await favorability(page)).kaltsit, 12);
});

test("watching a movie with Kal'tsit after a hand-holding refusal never narrates hand-holding", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 1280, height: 800 });
  const actAndClear = async (name: string) => {
    await choose(page, name);
    const text = await page.locator(".er-round").last().innerText();
    if (await page.getByRole("dialog", { name: "行动结果" }).isVisible()) {
      await dismissDialogs(page);
    } else if (await page.getByRole("log").isVisible()) {
      await dismissResult(page);
    }
    return text;
  };

  await choose(page, "前往博士办公室");
  await actAndClear("邀请同行");
  await travel(page, "图书馆", "图书馆");
  await selectPerson(page, "凯尔希");
  for (const name of ["读书", "聊天", "聊天", "赠送礼物"]) await actAndClear(name);
  await travel(page, "多媒体室", "生活娱乐区");
  await waitMinutes(page, 15);
  assert.equal((await favorability(page)).kaltsit, 5);

  const refusal = await actAndClear("牵手");
  assert.match(refusal, /手就不必牵了/);

  for (let i = 0; i < 3; i++) {
    const movie = await actAndClear("看电影");
    assert.doesNotMatch(movie, /抓住了凯尔希的手|握住了博士的手|将头埋在博士的肩上/);
  }
  assert.equal((await favorability(page)).kaltsit, 5);

  await actAndClear("聊天");
  assert.equal((await favorability(page)).kaltsit, 6);
  const acceptedHand = await actAndClear("牵手");
  assert.doesNotMatch(acceptedHand, /手就不必牵了/);
  assert.equal((await favorability(page)).kaltsit, 7);
});
