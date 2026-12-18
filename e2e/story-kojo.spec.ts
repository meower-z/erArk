import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { choose, openGame } from "./daily-game.ts";

test("Amiya responds to daily life and remembers conversations and story events after loading", async (t) => {
  const saveDir = await mkdtemp(join(tmpdir(), "erark-story-"));
  t.after(() => rm(saveDir, { recursive: true, force: true }));
  const page = await openGame(t, { saveDir });
  const round = page.locator(".er-round").last();
  const talk = async () => {
    await choose(page, "与阿米娅交谈");
    return round.locator('.er-packet[data-packet="story"]').first().innerText();
  };
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往罗德岛食堂");
  const breakfast = await talk();
  assert.match(breakfast, /食堂里飘着热腾腾的饭菜香气/);
  assert.doesNotMatch(await talk(), /食堂里飘着热腾腾的饭菜香气/);
  assert.equal(await page.getByText("【干员事件】阿米娅的咖啡").count(), 0);
  assert.equal(await talk(), breakfast);
  assert.match(await round.innerText(), /【干员事件】阿米娅的咖啡/);
  assert.match(await round.innerText(), /我学会了您习惯的口味/);

  const dialog = page.getByRole("dialog");
  const slot = dialog.getByRole("listitem").filter({ hasText: "存档 1" });
  await page.getByRole("button", { name: "存档", exact: true }).click();
  await slot.getByRole("button", { name: "保存" }).click();
  await dialog.getByText("已保存至存档 1。").waitFor();
  await page.keyboard.press("Escape");
  const next = await talk();
  assert.match(next, /请分给我一点吧|第二个故乡/);
  await page.getByRole("button", { name: "读档", exact: true }).click();
  await slot.getByRole("button", { name: "读取" }).click();
  await dialog.waitFor({ state: "hidden" });
  assert.equal(await talk(), next);
  assert.doesNotMatch(await round.innerText(), /【干员事件】/);

  await choose(page, "享用简餐");
  assert.match(await round.innerText(), /和博士一起吃饭/);
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往博士办公室");
  await choose(page, "处理日常事务");
  assert.match(await round.innerText(), /悄悄把一杯温热的咖啡放到你手边/);
  await choose(page, "小憩片刻");
  assert.match(await round.innerText(), /阿米娅放轻了翻动文件的声音/);
  await choose(page, "处理日常事务", 6);
  await choose(page, "前往罗德岛走廊");
  await choose(page, "前往博士宿舍");
  await choose(page, "回床睡觉");
  assert.match(await round.innerText(), /【日常事件】新的一天/);
  assert.match(await round.innerText(), /早安，博士！昨晚睡得好吗？/);
  await choose(page, "前往罗德岛走廊");
  assert.doesNotMatch(await round.innerText(), /【日常事件】/);
});
