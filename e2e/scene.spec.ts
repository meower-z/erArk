import assert from "node:assert/strict";
import test from "node:test";
import type { Page } from "playwright-core";
import { choose, openGame } from "./daily-game.ts";

function room(page: Page, name: string) {
  return page.getByRole("button", { name, exact: true });
}

async function go(page: Page, name: string) {
  await room(page, name).click();
  await page.locator('.er-cue[data-active="true"]').waitFor();
  await page.locator(".er-viewport").click({ button: "right" });
  await page.locator(".er-tail").waitFor();
}

async function checkPortrait(page: Page, name: string) {
  const image = page.getByRole("img", { name, exact: true });
  await image.evaluate((el: HTMLImageElement) => el.decode());
  const bounds = await image.boundingBox();
  const size = page.viewportSize();
  assert.ok(bounds && size && bounds.height > 0 && bounds.y >= 0 && bounds.y + bounds.height <= size.height);
  assert.ok(Math.abs(bounds.x + bounds.width / 2 - size.width / 2) <= 1);
}

test("the map follows the current exits and portraits follow the occupants", async (t) => {
  const page = await openGame(t);
  assert.equal(await room(page, "博士宿舍").getAttribute("aria-current"), "location");
  assert.ok(await room(page, "博士宿舍").isDisabled());
  assert.ok(await room(page, "罗德岛食堂").isDisabled());
  assert.ok(await room(page, "博士办公室").isDisabled());
  assert.equal(await page.getByRole("img").count(), 0);
  await go(page, "罗德岛走廊");
  assert.equal(await room(page, "罗德岛走廊").getAttribute("aria-current"), "location");
  assert.match(await page.locator(".er-clock").innerText(), /07:05/);
  assert.ok(await room(page, "博士宿舍").isEnabled());
  assert.ok(await room(page, "博士办公室").isEnabled());
  await go(page, "罗德岛食堂");
  await checkPortrait(page, "阿米娅");
  await page.setViewportSize({ width: 1280, height: 800 });
  await checkPortrait(page, "阿米娅");
  await choose(page, "前往罗德岛走廊");
  assert.equal(await page.getByRole("img").count(), 0);
  await go(page, "博士办公室");
  await checkPortrait(page, "凯尔希");
  await choose(page, "消磨一会儿", 3);
  await page.setViewportSize({ width: 320, height: 640 });
  const portraits = await page
    .getByRole("img")
    .evaluateAll((images) => images.map((image) => image.getBoundingClientRect()));
  assert.equal(portraits.length, 2);
  const [left, right] = portraits;
  assert.ok(left && right && left.top >= 0 && left.top === right.top && left.right <= right.left);
  assert.ok(Math.abs((left.left + right.right) / 2 - 160) <= 1);
});
