import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import type { Page } from "playwright-core";
import { choose, openGame } from "./daily-game.ts";

function room(page: Page, name: string) {
  return page.getByRole("navigation", { name: "地图" }).getByRole("button", { name });
}

async function go(page: Page, name: string) {
  await room(page, name).click();
  await page.locator('[aria-current="location"]').filter({ hasText: name }).waitFor();
}

async function checkPortrait(page: Page, name: string) {
  const image = page.getByRole("button", { name, exact: true }).locator("img");
  await image.evaluate((el: HTMLImageElement) => el.decode());
  const bounds = await image.boundingBox();
  const size = page.viewportSize();
  assert.ok(bounds && size && bounds.height > 0 && bounds.y >= 0 && bounds.y + bounds.height <= size.height);
  assert.ok(Math.abs(bounds.x + bounds.width / 2 - size.width / 2) <= 1);
}

test("the map follows the current exits and portraits follow the occupants", async (t) => {
  const saveDir = await mkdtemp(join(tmpdir(), "erark-scene-"));
  t.after(() => rm(saveDir, { recursive: true, force: true }));
  const page = await openGame(t, { saveDir });
  assert.equal(await room(page, "博士宿舍").getAttribute("aria-current"), "location");
  assert.ok(await room(page, "博士宿舍").isDisabled());
  assert.ok(await room(page, "罗德岛食堂").isDisabled());
  assert.ok(await room(page, "博士办公室").isDisabled());
  assert.equal(await page.locator(".er-person img").count(), 0);
  await go(page, "罗德岛走廊");
  assert.equal(await room(page, "罗德岛走廊").getAttribute("aria-current"), "location");
  assert.match(await page.locator(".er-clock").innerText(), /07:05/);
  assert.ok(await room(page, "博士宿舍").isEnabled());
  assert.ok(await room(page, "博士办公室").isEnabled());
  await go(page, "罗德岛食堂");
  await checkPortrait(page, "阿米娅");
  await page.setViewportSize({ width: 1280, height: 800 });
  await checkPortrait(page, "阿米娅");
  const command = page.getByRole("textbox", { name: "指令输入" });
  await command.fill("0");
  await command.press("Enter");
  await page.locator('[aria-current="location"]').filter({ hasText: "罗德岛走廊" }).waitFor();
  assert.match(await page.locator(".er-clock").innerText(), /07:15/);
  assert.equal(await page.locator(".er-person img").count(), 0);
  await go(page, "博士办公室");
  await checkPortrait(page, "凯尔希");
  await choose(page, "消磨一会儿", 3);
  for (const [width, height] of [
    [1280, 760],
    [390, 844],
    [320, 640],
  ] as const) {
    await page.setViewportSize({ width, height });
    const portraits = await page
      .locator(".er-person img")
      .evaluateAll((images) => images.map((image) => image.getBoundingClientRect()));
    assert.equal(portraits.length, 2);
    const [left, right] = portraits;
    assert.ok(left && right && left.top >= 0 && Math.abs(left.bottom - right.bottom) < 1 && left.right <= right.left);
    assert.ok(Math.abs((left.left + right.right) / 2 - width / 2) <= 1);
    const stamina = await page.locator(".er-stamina").boundingBox();
    const action = await page.locator(".er-choices").boundingBox();
    const map = await room(page, "罗德岛走廊").boundingBox();
    assert.ok(stamina && map && action);
    assert.ok(map.y + map.height <= action.y && stamina.y + stamina.height <= action.y);
    assert.ok(map.x + map.width <= stamina.x || map.y + map.height <= stamina.y);
    assert.ok(action.y + action.height <= height);
  }
});
