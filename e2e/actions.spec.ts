import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import type { Page } from "playwright-core";
import { assemble, contribute, definePlugin } from "../packages/base/src/index.ts";
import type { Frame } from "../packages/protocol/src/index.ts";
import { createSession, DECIDE_NPC } from "../packages/session/src/index.ts";
import { dayCyclePlugin } from "../plugins/day_cycle/index.ts";
import { FAVORABILITY_VIEW, favorabilityPlugin } from "../plugins/favorability/index.ts";
import { rhodesIslandPlugin } from "../plugins/rhodes_island/index.ts";
import { staminaPlugin } from "../plugins/stamina/index.ts";
import type { StaminaView } from "../plugins/stamina/shared.ts";
import { talkPlugin } from "../plugins/talk/index.ts";
import { locationOf, resolveWorld, worldPlugin } from "../plugins/world/index.ts";
import { choose, openGame, travel } from "./daily-game.ts";

async function snapshotOf(page: Page) {
  const response = await page.request.post(new URL("rpc", page.url()).href, { data: { t: "hello" } });
  assert.equal(response.status(), 200);
  const { snapshot } = (await response.json()) as Frame;
  return { now: snapshot.now, stamina: snapshot.views["stamina.status"] as StaminaView };
}

test("all seven venue actions work across rooms, sleep into Day 2 and restore cleanly from save", async (t) => {
  const saveDir = await mkdtemp(join(tmpdir(), "erark-actions-"));
  t.after(() => rm(saveDir, { recursive: true, force: true }));
  const page = await openGame(t, { saveDir });
  await page.setViewportSize({ width: 1280, height: 800 });

  const meter = page.getByRole("meter", { name: "博士体力" });
  const log = page.getByRole("log");
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const dialog = page.getByRole("dialog");
  const slot = dialog.getByRole("listitem").filter({ hasText: "存档 1" });

  // 2004: 战斗训练 in 木桩房 (120m, -48 energy, +2 maxEnergy) and available in 射击房
  await travel(page, "木桩房", "训练场");
  const beforeTrain = await snapshotOf(page);
  await choose(page, "战斗训练");
  const afterTrain = await snapshotOf(page);
  assert.equal(afterTrain.now - beforeTrain.now, 120);
  assert.equal(beforeTrain.stamina.energy - afterTrain.stamina.energy, 48);
  assert.equal(await meter.getAttribute("max"), "102");
  assert.match(await log.innerText(), /你在木桩房.*累计完成 1 次战斗训练.*体力上限提升至 102/);

  await travel(page, "射击房");
  assert.ok(await button("战斗训练").isEnabled());

  // 3017: 游泳 in 游泳池 (60m, -12 energy, +1 maxEnergy)
  await travel(page, "游泳池");
  const beforeSwim = await snapshotOf(page);
  await choose(page, "游泳");
  const afterSwim = await snapshotOf(page);
  assert.equal(afterSwim.now - beforeSwim.now, 60);
  assert.equal(beforeSwim.stamina.energy - afterSwim.stamina.energy, 12);
  assert.equal(await meter.getAttribute("max"), "103");
  assert.match(await log.innerText(), /累计游泳 1 次.*体力上限提升至 103/);

  await choose(page, "前往食堂");
  await choose(page, "品尝美食");

  await travel(page, "摄影爱好者影棚");
  const beforePhoto = await snapshotOf(page);
  await choose(page, "摄影");
  const afterPhoto = await snapshotOf(page);
  assert.equal(afterPhoto.now - beforePhoto.now, 60);
  assert.equal(beforePhoto.stamina.energy - afterPhoto.stamina.energy, 12);
  assert.match(await log.innerText(), /相册进度 1\/4/);

  await travel(page, "大水坑快活体验屋");
  const beforeWater = await snapshotOf(page);
  await choose(page, "玩水");
  const afterWater = await snapshotOf(page);
  assert.equal(afterWater.now - beforeWater.now, 60);
  assert.equal(beforeWater.stamina.energy - afterWater.stamina.energy, 12);
  assert.match(await log.innerText(), /累计玩水 1 次/);

  await travel(page, "糖果仙子宴会厅");
  const beforeDance = await snapshotOf(page);
  await choose(page, "排演舞剧");
  const afterDance = await snapshotOf(page);
  assert.equal(afterDance.now - beforeDance.now, 120);
  assert.equal(beforeDance.stamina.energy - afterDance.stamina.energy, 24);
  assert.ok(await button("排演舞剧").isDisabled());
  assert.match(await log.innerText(), /排演进度 1\/4/);

  await travel(page, "前卫街机厅", "贸易区");
  const beforeArcade = await snapshotOf(page);
  await choose(page, "玩街机游戏");
  const afterArcade = await snapshotOf(page);
  assert.equal(afterArcade.now - beforeArcade.now, 60);
  assert.equal(beforeArcade.stamina.energy - afterArcade.stamina.energy, 12);
  assert.ok(await button("玩街机游戏").isDisabled());
  assert.match(await log.innerText(), /街机纪录：第 1 阶段/);

  await choose(page, "前往食堂");
  await choose(page, "品尝美食");
  await choose(page, "休息");

  await travel(page, "黄澄澄游戏室", "教育区");
  const beforeHouse = await snapshotOf(page);
  await choose(page, "过家家");
  const afterHouse = await snapshotOf(page);
  assert.equal(afterHouse.now - beforeHouse.now, 60);
  assert.equal(beforeHouse.stamina.energy - afterHouse.stamina.energy, 12);
  assert.match(await log.innerText(), /小剧场第 1 幕/);

  await button("存档").click();
  await slot.getByRole("button", { name: "保存" }).click();
  await dialog.getByText("已保存至存档 1。").waitFor();
  await page.keyboard.press("Escape");

  await choose(page, "前往博士房间");
  if ((await button("睡觉").count()) === 0) await choose(page, "等待一个小时");
  await choose(page, "睡觉");
  for (let i = 0; i < 6 && (await dialog.isVisible()); i++) {
    await dialog.locator(".er-scrollback").click();
  }
  await dialog.waitFor({ state: "hidden" });
  assert.match(await page.locator(".er-clock").innerText(), /第2天/);
  assert.equal(await meter.getAttribute("aria-valuetext"), "103/103");

  // Day 2: combat training in 射击房 grows maxEnergy to 105 and continues count; leisure continues progression
  await travel(page, "射击房", "训练场");
  await choose(page, "战斗训练");
  assert.equal(await meter.getAttribute("max"), "105");
  assert.match(await log.innerText(), /你在射击房.*累计完成 2 次战斗训练.*体力上限提升至 105/);

  await travel(page, "糖果仙子宴会厅", "生活娱乐区");
  await choose(page, "排演舞剧");
  assert.match(await log.innerText(), /排演进度 2\/4/);

  await travel(page, "前卫街机厅", "贸易区");
  await choose(page, "玩街机游戏");
  assert.match(await log.innerText(), /街机纪录：第 2 阶段/);

  // Load Day 1 save: conditioning and activity progress restore cleanly
  await button("读档").click();
  await slot.getByRole("button", { name: "读取" }).click();
  await dialog.waitFor({ state: "hidden" });
  assert.match(await page.locator(".er-clock").innerText(), /第1天/);
  assert.equal(await meter.getAttribute("max"), "103");
  await travel(page, "糖果仙子宴会厅", "生活娱乐区");
  await choose(page, "排演舞剧");
  assert.match(await log.innerText(), /排演进度 2\/4/);
});

test("on mobile, new venue actions display clean legacy titles without digits or overflow", async (t) => {
  const page = await openGame(t);
  await travel(page, "木桩房", "训练场");
  await choose(page, "战斗训练");
  const layout = await page.evaluate(() => ({
    overflow: document.documentElement.scrollWidth > window.innerWidth,
    hasDigits: /\d/.test(document.querySelector(".er-choices")?.textContent ?? ""),
  }));
  assert.equal(layout.overflow, false);
  assert.equal(layout.hasDigits, false);
  assert.equal(await page.getByRole("meter", { name: "博士体力" }).getAttribute("max"), "102");
});

test("Amiya and Kal'tsit react with room- and action-specific kojo across all seven new activities", () => {
  let targetRoom = "dummy_room";
  const escort = definePlugin({
    id: "test_escort",
    contributions: [
      contribute(DECIDE_NPC, "test_escort.walk", (r, actor, asm) => {
        const step = resolveWorld(asm).moveToward(locationOf(r, actor), targetRoom);
        return step ?? null;
      }),
    ],
  });
  const assembly = assemble([
    worldPlugin,
    dayCyclePlugin,
    favorabilityPlugin,
    staminaPlugin,
    talkPlugin,
    rhodesIslandPlugin,
    escort,
  ]);
  const session = createSession({ assembly });
  const world = resolveWorld(assembly);
  const act = (choice: string) => {
    const res = session.handle({ t: "act", rev: session.snapshot.rev, choice });
    assert.equal(res.status, 200, choice);
    return JSON.stringify(res.frame.packets);
  };
  const goTo = (room: string) => {
    targetRoom = room;
    while (true) {
      const here = (session.snapshot.views["world.scene"] as { roomId: string }).roomId;
      const step = world.moveToward(here, room);
      const args = step?.args;
      if (!args || typeof args !== "object" || !("to" in args) || typeof args.to !== "string") break;
      act(`world.move.${args.to}`);
    }
    for (let i = 0; i < 6; i++) act("day_cycle.wait");
  };

  const cases: readonly [string, string, "amiya" | "kaltsit", RegExp][] = [
    ["dummy_room", "training", "amiya", /博士的节奏比之前更稳了/],
    ["shooting_range", "training", "kaltsit", /判断果断，呼吸控制也在合格线以上/],
    ["photo_studio", "photography", "amiya", /(相机|光线).*阿米娅|阿米娅.*照片/],
    ["aquapit", "play_water", "kaltsit", /适度降温对调节疲劳确有益处/],
    ["banquet", "rehearse_dance", "amiya", /下次排练我们把下一幕也连起来吧/],
    ["arcade", "play_arcade_game", "kaltsit", /博士与凯尔希(并肩作战|对战|背靠背)/],
    ["pool", "swimming", "amiya", /游完几个来回之后肩膀松快多了呢/],
    [
      "golden_games",
      "play_house",
      "kaltsit",
      /凯尔希.*(过家家|沙坑|跳绳|折纸|蝴蝶|沙堡|植物|捉迷藏|画画|沙包|玩具飞机)|(积木|秋千).*凯尔希/,
    ],
  ];

  for (const [room, kind, who, line] of cases) {
    if ((session.snapshot.views["stamina.status"] as StaminaView).energy < 70) {
      goTo("canteen");
      if (session.snapshot.choices.some((c) => c.id === "stamina.meal")) act("stamina.meal");
      while ((session.snapshot.views["stamina.status"] as StaminaView).energy < 85) act("stamina.rest");
    }
    goTo(room);
    const output = act(`stamina.${kind}.${who}`);
    assert.match(output, line, `${kind} with ${who} in ${room}`);
    assert.doesNotMatch(output, /\{[A-Za-z]+\}/, `unresolved placeholder in ${kind} with ${who}`);
  }
  const scores = session.snapshot.views[FAVORABILITY_VIEW.id] as Record<string, number>;
  assert.ok((scores.amiya ?? 0) >= 1 && (scores.kaltsit ?? 0) >= 1);
});
