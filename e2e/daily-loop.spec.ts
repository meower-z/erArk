import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { loadEnabledPluginIds } from "../apps/server/src/server.ts";
import { choose, openGame } from "./daily-game.ts";

test("the Doctor follows both operators from breakfast through work, lunch and sleep to the next morning", async (t) => {
  const page = await openGame(t);
  const clock = page.locator(".er-clock");
  const stamina = page.getByRole("meter", { name: "博士体力" });
  const amiya = page.locator('[data-actor="amiya"] .er-activity-badge');
  const kaltsit = page.locator('[data-actor="kaltsit"] .er-activity-badge');
  const work = page.locator(".er-stamina").getByText("今日公务");
  const notices = page.locator(".er-round").last().locator(".er-notice");
  assert.equal(await clock.textContent(), "第1天 07:00 · 清晨");
  await choose(page, "前往走廊");
  await choose(page, "前往食堂");
  assert.equal(await amiya.textContent(), "享用早餐");
  await choose(page, "与阿米娅交谈");
  assert.equal(await page.locator(".er-favorability-badge").textContent(), "好感度 1");
  await choose(page, "前往走廊");
  await choose(page, "前往博士办公室");
  assert.equal(await kaltsit.textContent(), "核对舰务报告");
  await choose(page, "消磨一会儿", 2);
  await page.getByRole("button", { name: "打开全舰地图" }).click();
  await choose(page, "前往茶水间");
  await choose(page, "前往博士办公室");
  await choose(page, "前往走廊");
  assert.equal(await clock.textContent(), "第1天 08:41 · 清晨");
  assert.equal(await amiya.textContent(), "移动中");
  assert.ok((await notices.allTextContents()).includes("阿米娅来到了走廊。"));
  await choose(page, "前往博士办公室");
  assert.equal(await amiya.textContent(), "协助处理日常事务");
  assert.ok((await notices.allTextContents()).includes("阿米娅来到了博士办公室。"));
  await page.getByRole("button", { name: "凯尔希", exact: true }).click();
  await choose(page, "与凯尔希交谈");
  assert.match(await work.innerText(), /待办 4 项/);
  await choose(page, "与凯尔希共同办公");
  assert.match(await work.innerText(), /待办 3 项/);
  assert.match(await page.getByRole("log").innerText(), /凯尔希中途离开/);
  assert.doesNotMatch(await page.getByRole("log").innerText(), /阿米娅|关键风险项/);
  assert.equal(await kaltsit.count(), 0);
  assert.ok((await notices.allTextContents()).includes("凯尔希离开了博士办公室。"));
  assert.equal(await page.getByRole("button", { name: "与凯尔希交谈" }).count(), 0);
  assert.ok(await page.getByRole("button", { name: "共同办公", exact: true }).isDisabled());
  await page.getByRole("button", { name: "阿米娅", exact: true }).click();
  await choose(page, "与阿米娅共同办公");
  assert.match(await work.innerText(), /待办 1 项/);
  assert.match(await page.getByRole("log").innerText(), /我先核过数据/);
  await choose(page, "处理日常事务");
  assert.match(await work.innerText(), /已完成/);
  assert.equal(await stamina.getAttribute("aria-valuetext"), "42/100，略显疲惫");
  await choose(page, "小憩片刻");
  assert.equal(await stamina.getAttribute("aria-valuetext"), "52/100，略显疲惫");
  assert.equal(await amiya.count(), 0);
  await choose(page, "前往走廊");
  await choose(page, "前往食堂");
  assert.equal(await clock.textContent(), "第1天 12:34 · 下午");
  assert.equal(await amiya.textContent(), "享用午餐");
  await page.getByRole("button", { name: "凯尔希", exact: true }).click();
  assert.equal(await kaltsit.textContent(), "简餐");
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
  assert.equal(await page.getByRole("button", { name: "与阿米娅共进午餐" }).count(), 0);
  await page.getByRole("button", { name: "阿米娅", exact: true }).click();
  await choose(page, "与阿米娅共进午餐");
  assert.match(await page.getByRole("log").innerText(), /和博士一起吃饭/);
  assert.equal(await stamina.getAttribute("aria-valuetext"), "85/100，精力充沛");
  await choose(page, "前往走廊");
  await choose(page, "前往博士办公室");
  await choose(page, "消磨一会儿", 12);
  assert.equal(await clock.textContent(), "第1天 19:16 · 傍晚");
  assert.equal(await page.getByRole("button", { pressed: true }).count(), 0);
  await page.getByRole("button", { name: "凯尔希", exact: true }).click();
  assert.equal(await kaltsit.textContent(), "夜间值班");
  assert.equal(await stamina.getAttribute("aria-valuetext"), "10/100，精疲力竭");
  await choose(page, "前往走廊");
  await choose(page, "前往博士房间");
  await choose(page, "回床睡觉（至次日 07:00）");
  assert.equal(await clock.textContent(), "第2天 07:00 · 清晨");
  assert.equal(await stamina.getAttribute("aria-valuetext"), "100/100，精力充沛");
  assert.match(await work.innerText(), /待办 4 项/);
  assert.deepEqual(await notices.allTextContents(), ["【日常事件】新的一天"]);
  await page.getByRole("button", { name: "关闭结果并继续" }).click();
  await page.getByRole("button", { name: "行动记录" }).click();
  assert.deepEqual(await notices.allTextContents(), [
    "你躺回床上沉沉睡去。次日清晨醒来时，体力已经完全恢复。",
    "【日常事件】新的一天",
  ]);
  await page.keyboard.press("Escape");
  await choose(page, "前往走廊");
  await choose(page, "前往食堂");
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
    const page = await openGame(t, { configPath });
    await choose(page, "消磨一会儿");
    assert.equal(await page.locator(".er-clock").textContent(), "第1天 07:30 · 清晨");
    if (disabled === "rhodes_island") {
      assert.equal(await page.locator(".er-scene-room").textContent(), "未设定");
      return;
    }
    await choose(page, "前往走廊");
    await choose(page, "前往食堂");
    assert.equal(await page.locator(".er-scene-name").textContent(), "阿米娅");
    assert.equal(await page.locator(".er-stamina").isVisible(), disabled !== "stamina");
    assert.equal(await page.locator(".er-activity-badge").isVisible(), disabled !== "schedule");
    assert.equal(await page.locator(".er-favorability-badge").isVisible(), disabled !== "favorability");
    assert.equal(await page.getByRole("button", { name: "与阿米娅交谈" }).isVisible(), disabled !== "talk");
    await choose(page, "消磨一会儿", 2);
    assert.equal(await page.locator(".er-scene-name").isVisible(), disabled === "schedule");
    if (disabled === "talk") assert.equal(await page.getByRole("button", { name: /交谈/ }).count(), 0);
  });
}

test("facilities and rotating leisure destinations stay reachable even when the Doctor runs out of energy", async (t) => {
  const page = await openGame(t);
  const travel = async (room: string, region?: string) => {
    await page.getByRole("button", { name: "打开全舰地图" }).click();
    if (region) await page.getByRole("button", { name: `查看${region}`, exact: true }).click();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: `前往${room}，` })
      .click();
    await page.getByRole("heading", { name: room, exact: true }).waitFor();
  };
  await choose(page, "消磨一会儿");
  await travel("茶水间");
  await choose(page, "泡咖啡");
  await travel("厨房", "生活娱乐区");
  await choose(page, "做饭");
  assert.equal(await page.getByRole("meter", { name: "博士饱腹" }).getAttribute("value"), "100");
  await travel("自动淋浴区", "大浴场");
  await choose(page, "消磨一会儿", 3);
  await choose(page, "淋浴");
  await travel("浴场休息区");
  await choose(page, "小憩片刻");
  await choose(page, "消磨一会儿", 11);
  await travel("棋牌室", "生活娱乐区");
  assert.equal(await page.locator(".er-activity-badge").innerText(), "静坐复盘棋局");
  await choose(page, "消磨一会儿", 7);
  await travel("图书馆", "图书馆");
  assert.equal(await page.locator(".er-activity-badge").innerText(), "安静阅读");
  await choose(page, "前往博士办公室");
  assert.equal(await page.getByRole("meter", { name: "博士体力" }).getAttribute("value"), "0");
  assert.equal(await page.getByRole("button", { name: /处理日常事务|共同办公/ }).count(), 0);
  await choose(page, "前往博士房间");
  await choose(page, "回床睡觉");
  await page.getByRole("button", { name: "关闭结果并继续" }).click();
  await choose(page, "消磨一会儿", 18);
  await travel("图书馆", "图书馆");
  assert.equal(await page.locator(".er-activity-badge").innerText(), "查阅古籍文献");
  await choose(page, "消磨一会儿", 7);
  await travel("棋牌室", "生活娱乐区");
  assert.equal(await page.locator(".er-activity-badge").innerText(), "整理棋具小憩");
});
