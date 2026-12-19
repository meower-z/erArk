import assert from "node:assert/strict";
import test from "node:test";
import { waitMinutes } from "./daily-actions.ts";
import { choose, openGame } from "./daily-game.ts";

test("only the selected operator can be addressed by the talk command", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 320, height: 568 });
  const status = page.getByRole("region", { name: "博士状态" });
  assert.equal(await status.textContent(), "博士体力100/100");
  assert.equal(await status.getByRole("meter").count(), 1);
  assert.equal(await status.getByRole("img").count(), 0);
  assert.equal(await page.locator(".er-choices").getByText(/前往/).count(), 0);
  await choose(page, "前往走廊");
  await choose(page, "前往博士办公室");
  await waitMinutes(page, 90);
  await choose(page, "聊天");
  const portraits = page.getByRole("region", { name: "同房角色" });
  const commands = page.getByRole("region", { name: "可执行指令" });
  const talk = commands.getByRole("button", { name: "聊天", exact: true });
  const clock = await page.locator(".er-clock").textContent();
  assert.equal(await page.getByRole("log").count(), 1);
  await page.setViewportSize({ width: 568, height: 320 });
  assert.ok(await page.locator(".er-side").evaluate((side) => side.scrollHeight <= side.clientHeight));
  const amiya = portraits.getByRole("button", { name: "阿米娅" });
  await amiya.click({ trial: true });
  await page.setViewportSize({ width: 320, height: 568 });
  await portraits.getByRole("button", { name: "阿米娅" }).click();
  assert.equal(await page.getByRole("log").count(), 0);
  assert.equal(await talk.innerText(), "聊天");
  await portraits.getByRole("button", { name: "凯尔希" }).click();
  assert.equal(await portraits.getByRole("button", { name: "凯尔希", pressed: true }).count(), 1);
  assert.equal(await talk.count(), 1);
  assert.deepEqual(
    (await commands.getByRole("button").allTextContents()).sort(),
    ["聊天", "邀请同行", "休息", "处理公务", "锁上门内侧锁", "等待五分钟", "等待一个小时"].sort(),
  );
  assert.equal(await page.locator(".er-clock").textContent(), clock);
  await talk.click();
  await page.getByRole("region", { name: "凯尔希状态" }).getByText("好感度:2(G)").waitFor();
  assert.match(await page.getByRole("log").innerText(), /凯尔希/);
  assert.equal(await page.locator(".er-result button").count(), 0);
  const before = await commands.boundingBox();
  for (let i = 0; i < 4 && (await page.getByRole("log").isVisible()); i++) {
    await page.getByRole("log").click();
  }
  assert.equal(await page.getByRole("log").count(), 0);
  assert.deepEqual(await commands.boundingBox(), before);
  await page.getByRole("button", { name: "行动记录" }).click();
  assert.equal(await page.getByRole("dialog").locator(".er-round").count(), 11);
  await page.keyboard.press("Escape");
  const slot = await talk.boundingBox();
  assert.ok(slot);
  const clickSlot = () => page.mouse.click(slot.x + slot.width / 2, slot.y + slot.height / 2);
  await clickSlot();
  await page.locator(".er-clock").getByText(/09:02/).waitFor();
  assert.equal(await portraits.getByRole("button", { pressed: true }).count(), 0);
  assert.ok(await talk.isDisabled());
  assert.deepEqual(await talk.boundingBox(), slot);
  await clickSlot();
  await clickSlot();
  await portraits.getByRole("button", { name: "阿米娅" }).click();
  assert.match(await page.locator(".er-clock").innerText(), /09:02/);
  await choose(page, "聊天");
  assert.match(await page.locator(".er-clock").innerText(), /09:12/);
});

test("short dialogue stays on stage, one-time stories open first and close by clicking text", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 320, height: 568 });
  await choose(page, "前往走廊");
  await choose(page, "前往食堂");
  const preview = page.getByRole("log");
  await preview.locator("p").first().click();
  assert.equal(await preview.count(), 0);
  await choose(page, "聊天");
  assert.equal(await page.locator(".er-result button").count(), 0);
  assert.match(await preview.innerText(), /阿米娅：.*好感度.*\+1/s);
  assert.doesNotMatch(await preview.innerText(), /交谈了一会儿|→/);
  assert.ok(
    await preview.evaluate((el) => {
      const first = el.querySelector(".er-story-body p");
      return first && first.getBoundingClientRect().bottom <= el.getBoundingClientRect().bottom;
    }),
  );
  async function readPreview(selector: string) {
    const overflows = await preview.evaluate((el) => el.scrollHeight > el.clientHeight + 1);
    await preview.locator(selector).first().click();
    if (overflows) {
      assert.ok(await preview.isVisible());
      assert.ok(await preview.evaluate((el) => el.scrollTop > 0));
      await preview.click();
    }
    assert.equal(await preview.count(), 0);
  }
  await readPreview(".er-speaker");
  await page.getByRole("button", { name: "行动记录" }).click();
  const history = page.getByRole("dialog", { name: "行动记录" });
  assert.equal(await history.locator("header h2").innerText(), "行动记录");
  assert.equal(await history.getByRole("button", { name: "关闭行动记录" }).count(), 1);
  assert.match(await history.locator(".er-round").last().innerText(), /博士也来吃饭吗/);
  await history.locator("p").last().click();
  assert.ok(await history.isVisible());
  const historyBox = await history.boundingBox();
  assert.ok(historyBox && historyBox.y > 4);
  await page.mouse.click(historyBox.x + historyBox.width / 2, historyBox.y / 2);
  assert.ok(await history.isVisible());
  await page.keyboard.press("Escape");
  await choose(page, "聊天", 2);
  const dialog = page.getByRole("dialog", { name: "行动结果" });
  await dialog.waitFor();
  assert.equal(await dialog.locator("header, h2, button").count(), 0);
  assert.doesNotMatch(await dialog.innerText(), /行动结果|关闭/);
  assert.match(await dialog.innerText(), /阿米娅的咖啡.*我学会了.*2 → 3.*94 → 92/s);
  assert.match(await dialog.locator(".er-round p").first().innerText(), /阿米娅的咖啡/);
  for (let i = 0; i < 6 && (await dialog.isVisible()); i++) {
    await dialog.locator(".er-scrollback").click();
  }
  await dialog.waitFor({ state: "hidden" });
  assert.equal(await preview.count(), 0);
  await choose(page, "休息");
  assert.equal(await preview.count(), 1);
  await readPreview("p");
});

test("shared activities show the whole reply first and keep the original turn in history", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 320, height: 568 });
  await choose(page, "前往食堂");
  await choose(page, "品尝美食");
  const preview = page.getByRole("log");
  assert.equal(await page.locator(".er-result button").count(), 0);
  assert.match(await preview.innerText(), /^阿米娅：「和博士一起吃饭.*体力.*\+2/s);
  assert.doesNotMatch(await preview.innerText(), /坐在桌对面|吃完了早餐/);
  await page.getByRole("button", { name: "行动记录" }).click();
  const dialog = page.getByRole("dialog");
  const full = await dialog.locator(".er-round").last().innerText();
  assert.match(full, /坐在桌对面.*和博士一起吃饭.*98 → 100/s);
  assert.match(full, /吃完了早餐/);
  await page.keyboard.press("Escape");
  await choose(page, "前往博士办公室");
  await choose(page, "处理公务");
  assert.match(await preview.innerText(), /^凯尔希：「思路很清晰/);
  assert.match(await preview.innerText(), /体力.*-12.*阿米娅来到了博士办公室/s);
  assert.ok(
    await preview.evaluate((log) => {
      const changes = log.querySelector(".er-deltas");
      return changes && changes.getBoundingClientRect().bottom <= log.getBoundingClientRect().bottom;
    }),
  );
  await page.getByRole("button", { name: "阿米娅", exact: true }).click();
  assert.equal(await preview.count(), 0);
});

test("a second click on a finished lunch cannot select the remaining operator", async (t) => {
  const page = await openGame(t);
  await waitMinutes(page, 240);
  await choose(page, "休息", 3);
  await choose(page, "前往食堂");
  await page.getByRole("button", { name: "凯尔希", pressed: false }).click();
  const meal = page.getByRole("button", { name: "品尝美食", exact: true });
  const slot = await meal.boundingBox();
  assert.ok(slot);
  const repeat = () => page.mouse.click(slot.x + slot.width * 0.4, slot.y + slot.height / 2);
  await repeat();
  await page.locator(".er-clock").getByText(/13:12/).waitFor();
  assert.ok(await meal.isDisabled());
  await repeat();
  assert.equal(await page.getByRole("button", { pressed: true }).count(), 0);
  assert.deepEqual(await meal.boundingBox(), slot);
});

test("a double-click cannot replace a finished meal or rest with a wait", async (t) => {
  const page = await openGame(t);
  const finish = async (label: string, time: string) => {
    const action = page.getByRole("button", { name: label, exact: true });
    const slot = await action.boundingBox();
    assert.ok(slot);
    const rev = Number(await page.locator(".er-tail").getAttribute("data-rev"));
    await page.mouse.dblclick(slot.x + slot.width / 2, slot.y + slot.height / 2, { delay: 90 });
    await page.locator(".er-choice:enabled").first().waitFor();
    assert.equal(await page.locator(".er-tail").getAttribute("data-rev"), String(rev + 1));
    assert.ok((await page.locator(".er-clock").innerText()).includes(time));
    assert.ok(await action.isDisabled());
    assert.deepEqual(await action.boundingBox(), slot);
  };
  await choose(page, "前往食堂");
  await choose(page, "休息");
  await waitMinutes(page, 30);
  await finish("休息", "08:42");
  await waitMinutes(page, 240);
  await page.getByRole("button", { name: "阿米娅", pressed: false }).click();
  await finish("品尝美食", "13:12");
});

test("a double-click still waits twice when rest becomes available", async (t) => {
  const page = await openGame(t);
  const wait = page.getByRole("button", { name: "等待一个小时", exact: true });
  const slot = await wait.boundingBox();
  assert.ok(slot);
  await page.mouse.dblclick(slot.x + slot.width / 2, slot.y + slot.height / 2, { delay: 90 });
  await page.locator('.er-tail[data-rev="2"]').waitFor({ timeout: 3000 });
  assert.match(await page.locator(".er-clock").innerText(), /09:00/);
  assert.deepEqual(await wait.boundingBox(), slot);
});

test("a second click on interrupted work cannot start an hour of waiting", async (t) => {
  const page = await openGame(t);
  await choose(page, "前往博士办公室");
  await waitMinutes(page, 30);
  await choose(page, "休息");
  await page.getByRole("log").click();
  assert.equal(await page.getByRole("log").count(), 0);
  const work = page.getByRole("button", { name: "处理公务", exact: true });
  const slot = await work.boundingBox();
  assert.ok(slot);
  await choose(page, "处理公务");
  await page.mouse.click(slot.x + slot.width / 2, slot.y + slot.height / 2);
  await page.locator(".er-choice:enabled").first().waitFor();
  assert.match(await page.locator(".er-clock").innerText(), /09:02/);
  assert.ok(await work.isDisabled());
  assert.deepEqual(await work.boundingBox(), slot);
});

test("result modal omits chrome and dismisses on backdrop click or Escape, never on drags", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 1280, height: 800 });
  await choose(page, "前往食堂");
  await choose(page, "聊天", 3);
  const dialog = page.getByRole("dialog", { name: "行动结果" });
  await dialog.waitFor();
  assert.equal(await dialog.locator("header, h2, button").count(), 0);
  assert.doesNotMatch(await dialog.innerText(), /行动结果|关闭/);

  const box = await dialog.boundingBox();
  assert.ok(box && box.y > 16);
  const backdrop = { x: box.x + box.width / 2, y: box.y / 2 };
  const line = dialog.locator(".er-story-body p").first();
  const lineBox = await line.evaluate((el) => {
    const range = document.createRange();
    range.selectNodeContents(el);
    const rect = range.getClientRects()[0];
    return rect ? { x: rect.left, y: rect.top, width: rect.width, height: rect.height } : null;
  });
  assert.ok(lineBox);
  const lineY = lineBox.y + lineBox.height / 2;
  const lineEndX = Math.min(lineBox.x + 120, lineBox.x + lineBox.width - 12);

  await page.mouse.move(lineBox.x + 12, lineY);
  await page.mouse.down();
  await page.mouse.move(lineEndX, lineY, { steps: 6 });
  await page.mouse.up();
  assert.ok(await dialog.isVisible());
  assert.ok((await page.evaluate(() => window.getSelection()?.toString().length ?? 0)) > 0);

  await page.mouse.move(lineBox.x + 12, lineY);
  await page.mouse.down();
  await page.mouse.move(backdrop.x, backdrop.y, { steps: 6 });
  await page.mouse.up();
  assert.ok(await dialog.isVisible());

  await page.mouse.move(backdrop.x, backdrop.y);
  await page.mouse.down();
  await page.mouse.move(lineBox.x + 60, lineY, { steps: 6 });
  await page.mouse.up();
  assert.ok(await dialog.isVisible());

  await page.mouse.move(backdrop.x - 24, backdrop.y);
  await page.mouse.down();
  await page.mouse.move(backdrop.x + 24, backdrop.y, { steps: 4 });
  await page.mouse.up();
  assert.ok(await dialog.isVisible());

  await page.mouse.click(backdrop.x, backdrop.y);
  await dialog.waitFor({ state: "hidden" });

  await choose(page, "前往博士办公室");
  await choose(page, "聊天", 3);
  await dialog.waitFor();
  assert.equal(await dialog.locator("header, h2, button").count(), 0);
  assert.match(await dialog.innerText(), /凯尔希的医嘱/);
  await page.setViewportSize({ width: 320, height: 220 });
  const scrollback = dialog.locator(".er-scrollback");
  if (await scrollback.evaluate((el) => el.scrollHeight > el.clientHeight + 1)) {
    await scrollback.click();
    assert.ok(await dialog.isVisible());
    assert.ok(await scrollback.evaluate((el) => el.scrollTop > 0));
  }
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });
});
