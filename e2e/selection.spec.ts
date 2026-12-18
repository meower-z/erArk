import assert from "node:assert/strict";
import test from "node:test";
import { choose, openGame } from "./daily-game.ts";

test("only the selected operator can be addressed by the talk command", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 320, height: 568 });
  for (const stat of ["气力", "理智", "快感"]) {
    const missing = page.getByRole("img", { name: `博士${stat}，暂无数据` });
    assert.equal(await missing.textContent(), `${stat}—`);
    assert.equal(await missing.getAttribute("aria-valuenow"), null);
  }
  assert.equal(await page.locator(".er-choices").getByText(/前往/).count(), 0);
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往博士办公室");
  await choose(page, "消磨一会儿", 3);
  const portraits = page.getByRole("region", { name: "同房角色" });
  const commands = page.getByRole("region", { name: "可执行指令" });
  const talk = commands.getByRole("button", { name: /交谈/ });
  const clock = await page.locator(".er-clock").textContent();
  assert.equal(await page.getByRole("log").count(), 1);
  await portraits.getByRole("button", { name: "阿米娅" }).click();
  assert.equal(await page.getByRole("log").count(), 0);
  assert.equal(await talk.innerText(), "与阿米娅交谈");
  await portraits.getByRole("button", { name: "凯尔希" }).click();
  assert.equal(await portraits.getByRole("button", { name: "凯尔希", pressed: true }).count(), 1);
  assert.equal(await talk.count(), 1);
  assert.equal(await commands.getByRole("button", { name: "与凯尔希交谈" }).count(), 1);
  assert.equal(await page.locator(".er-clock").textContent(), clock);
  await talk.click();
  await page.getByRole("region", { name: "凯尔希状态" }).getByText("好感度 1").waitFor();
  assert.match(await page.getByRole("log").innerText(), /凯尔希/);
  const before = await commands.boundingBox();
  await page.getByRole("button", { name: "关闭", exact: true }).click();
  assert.deepEqual(await commands.boundingBox(), before);
  await page.getByRole("button", { name: "行动记录" }).click();
  assert.equal(await page.getByRole("dialog").locator(".er-round").count(), 6);
  await page.keyboard.press("Escape");
  await choose(page, "处理日常事务");
  assert.equal(await portraits.getByRole("button", { name: "阿米娅", pressed: true }).count(), 1);
  assert.equal(await page.getByRole("log").count(), 1);
});

test("long results open from the start of this turn without blocking the next command", async (t) => {
  const page = await openGame(t);
  await page.setViewportSize({ width: 320, height: 568 });
  await choose(page, "前往罗德岛走廊");
  const expand = page.getByRole("button", { name: "行动结果" });
  assert.equal(await expand.count(), 0);
  await choose(page, "前往博士办公室");
  await choose(page, "处理日常事务");
  await choose(page, "消磨一会儿");
  await page.getByRole("button", { name: "阿米娅", exact: true }).click();
  await choose(page, "与阿米娅交谈", 3);
  const preview = page.getByRole("log");
  const story = await preview.innerText();
  assert.match(story, /好感度/);
  await preview.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  assert.ok(await preview.evaluate((el) => el.scrollTop > 0 && el.clientHeight >= 66));
  await expand.click();
  const dialog = page.getByRole("dialog", { name: "行动结果" });
  assert.ok((await dialog.innerText()).endsWith(story));
  assert.equal(await dialog.getByText(/来到了罗德岛走廊/).count(), 0);
  const heading = await dialog.getByRole("heading").boundingBox();
  const first = await dialog.getByText(/你与阿米娅交谈/).boundingBox();
  assert.ok(heading && first && first.y >= heading.y + heading.height);
  await dialog.getByText(/博士 体力/).scrollIntoViewIfNeeded();
  assert.match(story, /2 → 3.*76 → 74/s);
  await dialog.getByRole("button", { name: "关闭结果并继续" }).click();
  await dialog.waitFor({ state: "hidden" });
  assert.equal(await preview.count(), 0);
  await choose(page, "小憩片刻");
  assert.equal(await preview.count(), 1);
});
