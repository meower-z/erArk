import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import type { Page } from "playwright-core";
import { waitMinutes } from "./daily-actions.ts";
import { choose, openGame, travel } from "./daily-game.ts";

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
  await waitMinutes(page, 90);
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
    assert.ok(await page.getByRole("button", { name: "等待五分钟", exact: true }).isDisabled());
    assert.ok(await page.getByRole("button", { name: "等待一个小时", exact: true }).isDisabled());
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
  await waitMinutes(page, 22 * 60 + 30);
  await choose(page, "休息");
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
    assert.doesNotMatch(await page.getByRole("navigation", { name: "地图" }).ariaSnapshot(), /分钟/);
    await open.click();
    assert.equal(await regions.getByRole("button").count(), 22);
    assert.equal(await regions.getByRole("button", { disabled: true }).count(), 10);
    assert.ok(await regions.getByRole("button", { name: "控制中枢，当前所在区域", pressed: true }).isVisible());
    assert.ok(await regions.getByRole("button", { name: "访客区，暂不开放" }).isDisabled());
    await regions.getByRole("button", { name: "查看医疗部" }).click();
    assert.ok(await atlas.getByRole("button", { name: "体检科，暂不开放" }).isDisabled());
    await regions.getByRole("button", { name: "查看生活娱乐区" }).click();
    assert.ok(await atlas.getByRole("button", { name: "前往食堂" }).isEnabled());
    assert.doesNotMatch(await atlas.ariaSnapshot(), /分钟/);
    assert.doesNotMatch(await atlas.innerText(), /分钟/);
    for (const marker of await atlas.getByRole("button", { name: /^前往/ }).all()) {
      await marker.click({ trial: true });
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
  await atlas.getByRole("button", { name: "前往图书馆", exact: true }).click();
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

test("the map takes the player to the selected district even when room names repeat", async (t) => {
  const page = await openGame(t);
  await travel(page, "瓦莱丽蛋糕店", "贸易区");
  assert.match(await page.locator(".er-clock").innerText(), /07:25/);
  await travel(page, "男士洗手间", "文职区");
  await page.locator('.er-scene[data-room="admin_restroom"]').waitFor();
  await travel(page, "男士洗手间", "教育区");
  await page.locator('.er-scene[data-room="education_restroom"]').waitFor();
  assert.match(await page.locator(".er-clock").innerText(), /07:55/);
});

test("all twelve districts show the original plans with every reachable room and entrance", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 320, height: 568 });
  await page.getByRole("button", { name: "打开全舰地图" }).click();
  const atlas = page.getByRole("dialog");
  for (const [name, count] of [
    ["控制中枢", 7],
    ["甲板", 2],
    ["图书馆", 3],
    ["疗养庭院", 5],
    ["生活娱乐区", 15],
    ["医疗部", 4],
    ["训练场", 10],
    ["大浴场", 10],
    ["贸易区", 20],
    ["文职区", 3],
    ["教育区", 4],
    ["宿舍区", 3],
  ] as const) {
    if (name !== "控制中枢") await atlas.getByRole("button", { name: `查看${name}`, exact: true }).click();
    const area = atlas.getByRole("region", { name, exact: true });
    const destinations = await area
      .getByRole("button", { name: /^前往/ })
      .evaluateAll((buttons) => buttons.map((button) => button.getAttribute("aria-label")));
    assert.equal(new Set(destinations).size, count);
    assert.doesNotMatch(await area.ariaSnapshot(), /分钟/);
    const drawings = atlas.locator("img");
    assert.equal(await drawings.count(), name === "宿舍区" ? 3 : 2);
    await drawings.evaluateAll((images: HTMLImageElement[]) => Promise.all(images.map((image) => image.decode())));
    for (const [width, height] of [
      [320, 320],
      [480, 320],
      [520, 320],
      [568, 320],
      [320, 568],
      [390, 844],
      [1440, 900],
      [844, 390],
    ] as const) {
      await page.setViewportSize({ width, height });
      const issues = await atlas.locator(".ri-viewport").evaluateAll((views) =>
        views.flatMap((view) => {
          const box = view.getBoundingClientRect();
          const errors: string[] = [];
          const labels: DOMRect[] = [];
          const overlaps = (rect: DOMRect) =>
            labels.some(
              (r) => r.left < rect.right && r.right > rect.left && r.top < rect.bottom && r.bottom > rect.top,
            );
          for (const item of view.querySelectorAll("img,button:enabled,button[aria-current]")) {
            const image = item instanceof HTMLImageElement;
            const rect = (item.firstElementChild ?? item).getBoundingClientRect();
            if (rect.left < box.left || rect.right > box.right || rect.top < box.top || rect.bottom > box.bottom) {
              errors.push(`clipped ${image ? item.src : item.textContent}`);
            }
            if (image) continue;
            if (overlaps(rect)) errors.push(`overlap at ${item.textContent}`);
            labels.push(rect);
            for (const r of [rect, item.getBoundingClientRect()]) {
              const hit = document.elementFromPoint(Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 2));
              if (!item.contains(hit)) errors.push(`obscured ${item.textContent}`);
            }
          }
          for (const closed of view.querySelectorAll("button:disabled:not([aria-current])")) {
            const text = document.createRange();
            text.selectNodeContents(closed);
            if (overlaps(text.getBoundingClientRect())) errors.push(`covered ${closed.textContent}`);
          }
          return errors;
        }),
      );
      assert.deepEqual(issues, [], `${name} ${width}×${height}`);
    }
  }
  const hull = atlas.getByRole("region", { name: "全舰地图", exact: true }).locator("img");
  const compact = await hull.boundingBox();
  await atlas.getByRole("button", { name: "放大" }).click();
  const full = await hull.boundingBox();
  assert.ok(compact && full && full.width > compact.width && full.height > compact.height);
  await atlas.getByRole("button", { name: "前往宿舍1区外走廊" }).click();
  await page.getByRole("heading", { name: "宿舍1区外走廊" }).waitFor();
  await page.getByRole("button", { name: "打开全舰地图" }).click();
  assert.ok(await atlas.getByRole("button", { name: "宿舍1区外走廊，当前位置" }).isDisabled());
  await atlas.getByRole("button", { name: "前往宿舍1区入口" }).first().click();
  await page.getByRole("heading", { name: "宿舍1区入口" }).waitFor();
});
