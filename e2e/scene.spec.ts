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
  assert.equal(await room(page, "博士房间").getAttribute("aria-current"), "location");
  assert.ok(await room(page, "博士房间").isDisabled());
  assert.ok(await room(page, "食堂").isEnabled());
  assert.ok(await room(page, "博士办公室").isEnabled());
  assert.equal(await page.locator(".er-person img").count(), 0);
  await go(page, "走廊");
  assert.equal(await room(page, "走廊").getAttribute("aria-current"), "location");
  assert.match(await page.locator(".er-clock").innerText(), /07:01/);
  assert.ok(await room(page, "博士房间").isEnabled());
  assert.ok(await room(page, "博士办公室").isEnabled());
  await go(page, "食堂");
  await checkPortrait(page, "阿米娅");
  await page.setViewportSize({ width: 1280, height: 800 });
  await checkPortrait(page, "阿米娅");
  await go(page, "博士办公室");
  assert.match(await page.locator(".er-clock").innerText(), /07:24/);
  assert.match(await page.locator(".er-stamina").innerText(), /96\/100/);
  const result = page.getByRole("log");
  assert.match(await result.innerText(), /来到了博士办公室.*-2/s);
  assert.doesNotMatch(await result.innerText(), /走廊|-1/);
  assert.equal(await page.getByRole("button", { name: /关闭|行动结果/ }).count(), 0);
  await page.getByRole("button", { name: "行动记录" }).click();
  const history = await page.getByRole("dialog").innerText();
  assert.match(history, /来到了走廊.*来到了食堂.*来到了走廊.*来到了博士办公室/s);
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
    const map = await room(page, "走廊").boundingBox();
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
      frame.snapshot.choices = frame.snapshot.choices.filter(({ id }: { id: string }) => id !== "world.move.core_gate");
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
  assert.match(await story.innerText(), /走廊。.*新的一天.*来到了食堂/s);
  await room(other, "博士房间").click();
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

test("the ship map previews regions without walking, then takes one click to travel", async (t) => {
  const page = await openGame(t);
  const atlas = page.getByRole("dialog", { name: "罗德岛全舰地图" });
  const regions = atlas.getByRole("region", { name: "全舰地图", exact: true });
  const open = page.getByRole("button", { name: "打开全舰地图" });
  for (const [width, height] of [
    [1280, 800],
    [320, 568],
    [640, 350],
    [390, 844],
  ] as const) {
    await page.setViewportSize({ width, height });
    await open.click();
    assert.equal(await regions.getByRole("button").count(), 22);
    assert.equal(await regions.getByRole("button", { disabled: true }).count(), 13);
    assert.ok(await regions.getByRole("button", { name: "控制中枢，当前所在区域", pressed: true }).isVisible());
    assert.ok(await regions.getByRole("button", { name: "教育区，暂不开放" }).isDisabled());
    await regions.getByRole("button", { name: "查看医疗部" }).click();
    assert.ok(await atlas.getByRole("button", { name: "体检科，暂不开放" }).isDisabled());
    await regions.getByRole("button", { name: "查看生活娱乐区" }).click();
    assert.ok(await atlas.getByRole("button", { name: "前往食堂，约 12 分钟" }).isEnabled());
    if (height >= width) {
      assert.ok(
        await atlas.locator(".ri-places").evaluate((el) => {
          const bottom = el.getBoundingClientRect().bottom;
          return Array.from(el.querySelectorAll("button:enabled")).every(
            (b) => b.getBoundingClientRect().bottom <= bottom,
          );
        }),
      );
    }
    assert.ok(
      await atlas.evaluate(
        (el) =>
          el.scrollWidth <= el.clientWidth &&
          el.scrollHeight <= el.clientHeight &&
          Array.from(el.querySelectorAll("button")).every(
            (button) => button.scrollHeight <= button.clientHeight + 1 && button.scrollWidth <= button.clientWidth + 1,
          ),
      ),
    );
    await atlas.getByRole("button", { name: "关闭" }).click();
    assert.match(await page.locator(".er-clock").innerText(), /07:00/);
  }
  await open.click();
  await regions.getByRole("button", { name: "查看图书馆" }).click();
  await atlas.getByRole("button", { name: "前往图书馆，约 19 分钟" }).click();
  await page.locator('.er-scene[data-room="library"]').waitFor();
  assert.match(await page.locator(".er-clock").innerText(), /07:19/);
  assert.equal(await atlas.isVisible(), false);
  assert.doesNotMatch(await page.locator(".er-choices").innerText(), /前往/);
  await open.click();
  assert.ok(await regions.getByRole("button", { name: "图书馆，当前所在区域", pressed: true }).isVisible());
  await page.keyboard.press("Escape");
  await go(page, "博士房间");
  assert.match(await page.locator(".er-clock").innerText(), /07:38/);
});
