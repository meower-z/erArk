import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { dailyStatus, waitMinutes } from "./daily-actions.ts";
import { choose, dismissResultDialog, openGame, travel } from "./daily-game.ts";

test("a packed meal survives a night in the kitchen fridge and panels keep sub-actions scoped", async (t) => {
  const saveDir = await mkdtemp(join(tmpdir(), "erark-food-"));
  t.after(() => rm(saveDir, { recursive: true, force: true }));
  const page = await openGame(t, { saveDir });
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const bottomBar = () => page.locator(".er-choices button").allInnerTexts();
  const stageButton = (name: string) => page.locator(".er-stage").getByRole("button", { name, exact: true });
  const log = page.getByRole("log");

  assert.equal(await button("查看冰箱").count(), 0);
  await travel(page, "食堂", "生活娱乐区");
  assert.equal(await button("购买食物").count(), 0);
  await travel(page, "取餐区");
  await choose(page, "购买食物");
  assert.ok(!(await bottomBar()).includes("食用"));
  await choose(page, "放入正常食物");
  assert.match(await log.innerText(), /取餐区.*3份/);
  await choose(page, "购买食物");

  await choose(page, "食物背包");
  assert.equal(await stageButton("食用").count(), 1);
  assert.ok(!(await bottomBar()).includes("食用"));
  await log.locator("p").first().click();
  await log.waitFor({ state: "hidden" });
  assert.equal(await button("食用").count(), 0);

  await travel(page, "博士房间", "控制中枢");
  assert.equal(await button("查看冰箱").count(), 0);

  await travel(page, "厨房", "生活娱乐区");
  assert.ok(!(await bottomBar()).includes("放入正常食物"));
  assert.ok(!(await bottomBar()).includes("带走"));
  await choose(page, "查看冰箱");
  assert.match(await log.innerText(), /冰箱里有0份.*背包里有1份/);
  assert.equal(await stageButton("放入正常食物").count(), 1);
  assert.ok(!(await bottomBar()).includes("放入正常食物"));
  await log.locator("p").first().click();
  await log.waitFor({ state: "hidden" });
  assert.equal(await button("放入正常食物").count(), 0);

  await choose(page, "查看冰箱");
  await choose(page, "放入正常食物");
  assert.match(await log.innerText(), /冰箱里有1份.*背包里还剩0份/);
  assert.equal(await button("放入正常食物").count(), 0);

  await travel(page, "博士房间", "控制中枢");
  await waitMinutes(page, 720);
  await choose(page, "睡觉");
  await dismissResultDialog(page);

  await travel(page, "厨房", "生活娱乐区");
  await choose(page, "查看冰箱");
  assert.match(await log.innerText(), /冰箱里有1份/);
  assert.equal(await stageButton("带走").count(), 1);
  assert.ok(!(await bottomBar()).includes("带走"));
  await log.locator("p").first().click();
  await log.waitFor({ state: "hidden" });
  assert.equal(await button("带走").count(), 0);

  await choose(page, "查看冰箱");
  await choose(page, "带走");
  await choose(page, "食物背包");
  assert.equal(await stageButton("食用").count(), 1);
  await choose(page, "食用");
  assert.equal((await dailyStatus(page)).stamina.satiety, 100);

  await travel(page, "取餐区");
  await choose(page, "购买食物");
  await travel(page, "厨房");
  await choose(page, "查看冰箱");
  assert.equal(await stageButton("放入正常食物").count(), 1);
  await button("主菜单").click();
  await button("返回当前游戏").click();
  assert.equal(await button("放入正常食物").count(), 0);
  await choose(page, "查看冰箱");
  assert.equal(await stageButton("放入正常食物").count(), 1);
  await button("读档").click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("listitem").filter({ hasText: "自动存档" }).getByRole("button", { name: "读取" }).click();
  await dialog.waitFor({ state: "hidden" });
  assert.equal(await button("放入正常食物").count(), 0);
  assert.equal(await button("带走").count(), 0);
  assert.equal(await button("食用").count(), 0);

  await travel(page, "厨房", "生活娱乐区");
  await choose(page, "查看冰箱");
  assert.match(await log.innerText(), /冰箱里有1份.*背包里有0份/);
  await choose(page, "带走");
  await choose(page, "食物背包");
  await choose(page, "食用");
  assert.equal((await dailyStatus(page)).stamina.energy, 35);
  await log.click();
  assert.equal(await button("查看冰箱").count(), 0);
  assert.equal(await button("食物背包").count(), 0);

  await button("行动记录").click();
  const history = page.getByRole("dialog", { name: "行动记录" });
  assert.equal(await history.getByRole("button", { name: "食用", exact: true }).count(), 0);
  assert.equal(await history.getByRole("button", { name: "带走", exact: true }).count(), 0);
  assert.equal(await history.getByRole("button", { name: "放入正常食物", exact: true }).count(), 0);
});

test("food bag panel closes on target switch, targets the selected companion, and eats solo when none selected", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 1280, height: 800 });
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const stageButton = (name: string) => page.locator(".er-stage").getByRole("button", { name, exact: true });

  await travel(page, "取餐区", "生活娱乐区");
  await choose(page, "购买食物");
  await choose(page, "购买食物");
  await choose(page, "前往博士办公室");
  await waitMinutes(page, 80);

  await choose(page, "食物背包");
  assert.equal(await stageButton("食用").count(), 1);
  await button("阿米娅").click();
  assert.equal(await button("食用").count(), 0);

  await choose(page, "食物背包");
  assert.equal(await stageButton("食用").count(), 1);
  await choose(page, "食用");
  assert.match(await page.getByRole("log").innerText(), /和阿米娅分着吃完了一份便当/);
  assert.equal((await dailyStatus(page)).stamina.satiety, 100);

  await waitMinutes(page, 210);
  await choose(page, "前往食堂");
  await page.locator('.er-person[aria-pressed="true"]').click();
  assert.equal(await page.getByRole("button", { pressed: true }).count(), 0);
  await choose(page, "食物背包");
  assert.equal(await stageButton("食用").count(), 1);
  await choose(page, "食用");
  assert.match(await page.getByRole("log").innerText(), /吃完了随身带的便当/);
  assert.equal((await dailyStatus(page)).stamina.satiety, 100);
  await page.getByRole("log").click();
  assert.equal(await button("食物背包").count(), 0);
});
