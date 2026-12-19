import assert from "node:assert/strict";
import test from "node:test";
import type { Frame } from "../packages/protocol/src/index.ts";
import { choose, openGame } from "./daily-game.ts";

const EXTRA_COMMANDS = [
  { id: "sample.follow", label: "邀请同行" },
  { id: "sample.roster", label: "干员位置一览" },
  { id: "sample.bag", label: "食物背包" },
  { id: "sample.buy", label: "购买食物" },
  { id: "sample.store", label: "放入正常食物" },
  { id: "sample.cook", label: "做饭" },
  { id: "sample.gift", label: "送礼" },
] as const;

const VIEWPORTS = [
  [1280, 800],
  [390, 844],
  [320, 568],
  [568, 320],
  [740, 361],
  [667, 375],
  [844, 390],
] as const;

test("additional command rows keep existing actions and wait buttons fixed across viewports", async (t) => {
  for (const [width, height] of VIEWPORTS) {
    await t.test(`${width}x${height}`, async (sub) => {
      const page = await openGame(sub);
      await page.setViewportSize({ width, height });

      const waitHour = page.getByRole("button", { name: "等待一个小时", exact: true });
      const dormWait = await waitHour.boundingBox();
      assert.ok(dormWait);
      await choose(page, "等待一个小时");
      assert.deepEqual(await waitHour.boundingBox(), dormWait, `${width}x${height} 0->1 local shifted wait`);

      await choose(page, "前往博士办公室");
      const work = page.getByRole("button", { name: "处理公务", exact: true });
      const workBefore = await work.boundingBox();
      const waitBefore = await waitHour.boundingBox();
      const choicesBefore = await page.locator(".er-choices").boundingBox();
      assert.ok(workBefore && waitBefore && choicesBefore);

      let extraCount = 1;
      let lastExtraChoice: string | null = null;
      await page.route("**/rpc", async (route) => {
        const msg = route.request().postDataJSON() as { t: string; choice?: string };
        let response: Awaited<ReturnType<typeof route.fetch>>;
        if (msg.t === "act" && msg.choice?.startsWith("sample.")) {
          lastExtraChoice = msg.choice;
          response = await route.fetch({ postData: JSON.stringify({ ...msg, choice: "day_cycle.wait" }) });
        } else {
          response = await route.fetch();
        }
        const frame = (await response.json()) as Frame;
        await route.fulfill({
          response,
          json: {
            ...frame,
            snapshot: {
              ...frame.snapshot,
              choices: [...frame.snapshot.choices, ...EXTRA_COMMANDS.slice(0, extraCount)],
            },
          },
        });
      });

      await choose(page, "处理公务");
      assert.deepEqual(await work.boundingBox(), workBefore, `${width}x${height} 4th local shifted work`);
      assert.deepEqual(await waitHour.boundingBox(), waitBefore, `${width}x${height} 4th local shifted wait`);
      assert.deepEqual(await page.locator(".er-choices").boundingBox(), choicesBefore, `${width}x${height} dock grew`);
      const hitAfterFourth = await page.evaluate(
        (box) =>
          document.elementFromPoint(box.x + box.width * 0.3, box.y + box.height / 2)?.closest("button")?.textContent,
        workBefore,
      );
      assert.equal(hitAfterFourth, "处理公务", `${width}x${height} click target drifted`);

      extraCount = EXTRA_COMMANDS.length;
      await choose(page, "等待五分钟");
      assert.deepEqual(await work.boundingBox(), workBefore, `${width}x${height} 10 locals shifted work`);
      assert.deepEqual(await waitHour.boundingBox(), waitBefore, `${width}x${height} 10 locals shifted wait`);
      assert.deepEqual(await page.locator(".er-choices").boundingBox(), choicesBefore);

      const local = page.locator(".er-local");
      const metrics = await page.evaluate(() => {
        const container = document.querySelector(".er-local");
        const dock = document.querySelector(".er-choices");
        const stage = document.querySelector(".er-stage");
        const buttons = Array.from(document.querySelectorAll<HTMLButtonElement>(".er-choice"));
        const localButtons = Array.from(document.querySelectorAll<HTMLButtonElement>(".er-local .er-choice"));
        const containerRect = container?.getBoundingClientRect();
        const dockRect = dock?.getBoundingClientRect();
        const stageRect = stage?.getBoundingClientRect();
        const peeking = containerRect
          ? localButtons.some((button) => {
              const rect = button.getBoundingClientRect();
              return rect.top < containerRect.bottom - 1 && rect.bottom > containerRect.bottom + 1;
            })
          : false;
        const map = document.querySelector(".er-side");
        return {
          horizontalOverflow: document.documentElement.scrollWidth > window.innerWidth,
          hasDigits: /\d/.test(dock?.textContent ?? ""),
          minHeight: Math.min(...buttons.map((button) => button.getBoundingClientRect().height)),
          scrolls: Boolean(container && container.scrollHeight > container.clientHeight + 1),
          moreUp: container?.hasAttribute("data-more-up") ?? false,
          moreDown: container?.hasAttribute("data-more-down") ?? false,
          peeking,
          stageAboveDock: Boolean(stageRect && dockRect && stageRect.bottom <= dockRect.top + 1),
          mapFits: Boolean(map && map.scrollHeight <= map.clientHeight + 1),
        };
      });

      assert.equal(metrics.horizontalOverflow, false, `${width}x${height} horizontal overflow`);
      assert.equal(metrics.hasDigits, false, `${width}x${height} digits in choices`);
      assert.ok(metrics.minHeight >= 44, `${width}x${height} button too short: ${metrics.minHeight}`);
      assert.equal(metrics.scrolls, true, `${width}x${height} expected scrollable overflow`);
      assert.equal(metrics.moreUp, false, `${width}x${height} unexpected top overflow cue at top`);
      assert.equal(metrics.moreDown, true, `${width}x${height} missing bottom overflow cue`);
      assert.equal(metrics.peeking, true, `${width}x${height} next row should peek into view`);
      assert.equal(metrics.stageAboveDock, true, `${width}x${height} dock overlapped stage`);
      assert.equal(metrics.mapFits, true, `${width}x${height} map overflowed`);

      const portrait = page.getByRole("region", { name: "同房角色" }).getByRole("button").first();
      await portrait.click({ trial: true });

      const gift = page.getByRole("button", { name: "送礼", exact: true });
      await gift.scrollIntoViewIfNeeded();
      await page.locator(".er-local[data-more-up]").waitFor();
      assert.deepEqual(await waitHour.boundingBox(), waitBefore, `${width}x${height} wait moved after scrolling`);
      const scrollBeforeClick = await local.evaluate((el) => el.scrollTop);
      assert.ok(scrollBeforeClick > 0);

      await choose(page, "送礼");
      assert.equal(lastExtraChoice, "sample.gift");
      assert.equal(await local.evaluate((el) => el.scrollTop), scrollBeforeClick);
      assert.deepEqual(await waitHour.boundingBox(), waitBefore);

      extraCount = 0;
      await choose(page, "等待五分钟");
      await page.keyboard.press("Escape");
      await work.scrollIntoViewIfNeeded();
      assert.deepEqual(await work.boundingBox(), workBefore);
      assert.deepEqual(await waitHour.boundingBox(), waitBefore);
      await choose(page, "前往走廊");
      assert.ok((await local.locator(".er-choice").count()) <= 3);
      assert.equal(await local.evaluate((el) => el.hasAttribute("data-more-up")), false);
      assert.equal(await local.evaluate((el) => el.hasAttribute("data-more-down")), false);
      assert.deepEqual(await waitHour.boundingBox(), waitBefore);
    });
  }
});
