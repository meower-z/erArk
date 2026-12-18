import assert from "node:assert/strict";
import test from "node:test";
import { openGame, travel } from "./daily-game.ts";

test("a single destination click changes the room heading once and keeps every leg in the log", async (t) => {
  const page = await openGame(t);
  const headings = await page.evaluateHandle(() => {
    const seen: string[] = [];
    function record() {
      const room = document.querySelector("h1")?.textContent;
      if (room && room !== seen.at(-1)) seen.push(room);
    }
    record();
    new MutationObserver(record).observe(document.body, { subtree: true, childList: true, characterData: true });
    return seen;
  });
  await travel(page, "食堂", "生活娱乐区");
  assert.deepEqual(await headings.jsonValue(), ["博士房间", "食堂"]);
  assert.match(await page.locator(".er-clock").innerText(), /07:12/);
  await page.getByRole("button", { name: "行动记录" }).click();
  assert.match(
    await page.getByRole("dialog").innerText(),
    /来到了走廊.*来到了控制中枢入口.*来到了医疗部入口.*来到了生活娱乐区入口.*来到了走廊A.*来到了食堂/s,
  );
});
