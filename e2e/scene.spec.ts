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

test("the map walks each exit on the route and portraits follow the occupants", async (t) => {
  const saveDir = await mkdtemp(join(tmpdir(), "erark-scene-"));
  t.after(() => rm(saveDir, { recursive: true, force: true }));
  const page = await openGame(t, { saveDir });
  assert.equal(await room(page, "博士宿舍").getAttribute("aria-current"), "location");
  assert.ok(await room(page, "博士宿舍").isDisabled());
  assert.ok(await room(page, "罗德岛食堂").isEnabled());
  assert.ok(await room(page, "博士办公室").isEnabled());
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
  await go(page, "博士办公室");
  assert.match(await page.locator(".er-clock").innerText(), /07:20/);
  assert.match(await page.locator(".er-stamina").innerText(), /96\/100/);
  const result = page.getByRole("log");
  assert.match(await result.innerText(), /来到了博士办公室.*-2/s);
  assert.doesNotMatch(await result.innerText(), /走廊|-1/);
  assert.equal(await page.getByRole("button", { name: /关闭|行动结果/ }).count(), 0);
  await page.getByRole("button", { name: "行动记录" }).click();
  const history = await page.getByRole("dialog").innerText();
  assert.match(history, /来到了罗德岛走廊.*来到了罗德岛食堂.*来到了罗德岛走廊.*来到了博士办公室/s);
  await page.keyboard.press("Escape");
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

test("a route stops when the next choice disappears and blocks concurrent commands", async (t) => {
  const page = await openGame(t);
  const hold = Promise.withResolvers<void>();
  const requests: string[] = [];
  await page.route("**/rpc", async (route) => {
    const { choice } = route.request().postDataJSON() as { choice: string };
    requests.push(choice);
    const response = await route.fetch();
    const frame = await response.json();
    if (choice === "world.move.corridor") {
      await hold.promise;
      frame.snapshot.choices = frame.snapshot.choices.filter(({ id }: { id: string }) => id !== "world.move.canteen");
    }
    await route.fulfill({ response, json: frame });
  });
  await room(page, "食堂").click();
  try {
    assert.ok(await room(page, "办公室").isDisabled());
    assert.ok(await page.getByRole("button", { name: "消磨一会儿" }).isDisabled());
  } finally {
    hold.resolve();
  }
  await page.getByRole("button", { name: "前往博士办公室", disabled: false }).waitFor();
  assert.equal(await room(page, "走廊").getAttribute("aria-current"), "location");
  assert.ok(await room(page, "食堂").isDisabled());
  await go(page, "博士办公室");
  assert.deepEqual(requests, ["world.move.corridor", "world.move.office"]);
});

test("a story on the first leg opens at the destination and never on another tab's resync", async (t) => {
  const page = await openGame(t);
  await go(page, "博士办公室");
  await choose(page, "消磨一会儿", 45);
  await choose(page, "小憩片刻");
  const browser = page.context().browser();
  assert.ok(browser);
  const other = await browser.newPage();
  await other.goto(page.url());
  await room(other, "食堂").waitFor();
  await room(page, "食堂").click();
  const story = page.getByRole("dialog");
  await story.waitFor();
  assert.match(await story.innerText(), /新的一天.*早安，博士.*-2/s);
  assert.match((await page.locator(".er-scene-room").textContent()) ?? "", /食堂/);
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "行动记录" }).click();
  assert.match(await story.innerText(), /走廊。.*新的一天.*来到了罗德岛食堂/s);
  await room(other, "宿舍").click();
  await room(other, "食堂，当前位置").waitFor();
  assert.equal(await other.getByRole("dialog").count(), 0);
  assert.equal(await other.getByRole("log").count(), 0);
});

test("a resync mid-route discards superseded arrival notices", async (t) => {
  const other = await openGame(t);
  const browser = other.context().browser();
  assert.ok(browser);
  const page = await browser.newPage();
  await page.goto(other.url());
  let steps = 0;
  await page.route("**/rpc", async (route) => {
    if (++steps === 2) {
      await other.reload();
      await go(other, "博士办公室");
    }
    await route.continue();
  });
  await room(page, "食堂").click();
  await room(page, "办公室，当前位置").waitFor();
  assert.equal(steps, 2);
  assert.equal(await page.getByRole("log").count(), 0);
  assert.equal(await page.getByRole("dialog").count(), 0);
});
