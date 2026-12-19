import assert from "node:assert/strict";
import test from "node:test";
import { choose, dismissResultDialog, openGame, travel } from "./daily-game.ts";

test("one room reservation covers all four Trade District lodgings until noon", async (t) => {
  const page = await openGame(t);
  const sleep = page.getByRole("button", { name: "睡觉", exact: true });
  const log = page.getByRole("log");
  await travel(page, "哥伦比亚酒店", "贸易区");
  await choose(page, "等待一个小时", 12);
  assert.equal(await sleep.count(), 0);
  await choose(page, "预定房间");
  assert.match(await log.innerText(), /第2天12:00/);
  assert.ok(await sleep.isEnabled());
  for (const room of ["部落风情旅舍", "谢拉格风情旅店", "伊比利亚度假村"]) {
    await travel(page, room);
    assert.ok(await sleep.isEnabled());
  }
  await choose(page, "睡觉");
  if (await page.getByRole("dialog", { name: "行动结果" }).isVisible()) await dismissResultDialog(page);
  assert.match(await page.locator(".er-clock").innerText(), /第2天 07:00/);
  await choose(page, "等待一个小时", 5);
  assert.match(await log.innerText(), /自动退房/);
  await choose(page, "预定房间");
  assert.match(await log.innerText(), /第3天12:00/);
});
