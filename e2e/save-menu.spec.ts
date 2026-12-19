import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { chromium, type Page } from "playwright-core";
import { createFileSlotStorage } from "../apps/server/src/saves.ts";
import { startServer } from "../apps/server/src/server.ts";
import { dailyStatus, waitMinutes } from "./daily-actions.ts";
import { choose } from "./daily-game.ts";

async function checkLayout(page: Page, view: string) {
  const overflow = await page.evaluate(() =>
    Array.from(document.querySelectorAll("html, main, dialog, li, button"))
      .filter((el) => el.scrollWidth > el.clientWidth || el.getBoundingClientRect().right > innerWidth)
      .map((el) => el.tagName),
  );
  assert.deepEqual(overflow, []);
  const dir = process.env.ERARK_SCREENSHOTS;
  if (dir) await page.screenshot({ path: join(dir, `${view}-${page.viewportSize()?.width}.png`) });
}

for (const viewport of [
  { width: 1280, height: 800 },
  { width: 390, height: 844 },
]) {
  test(`manual and pre-sleep saves survive a restart and paused games resume at ${viewport.width}px`, async (t) => {
    const saveDir = await mkdtemp(join(tmpdir(), "erark-menu-"));
    t.after(() => rm(saveDir, { recursive: true, force: true }));
    let server = await startServer({ saveDir });
    t.after(() => server.close());
    const executablePath = process.env.CHROMIUM_PATH;
    const browser = await chromium.launch(executablePath ? { executablePath } : {});
    t.after(() => browser.close());
    const mobile = viewport.width === 390;
    const page = await browser.newPage({ viewport, isMobile: mobile, hasTouch: mobile });
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const button = (name: string) => page.getByRole("button", { name, exact: true });
    const dialog = page.getByRole("dialog");
    const slot = dialog.getByRole("listitem").filter({ hasText: "存档 1" });
    const clock = page.locator(".er-clock > time");
    const log = page.getByRole("log");

    await page.goto(server.url);
    await page.getByRole("heading", { name: "erArk" }).waitFor();
    assert.equal(await button("读取存档").isDisabled(), true);
    assert.equal(await button("继续游戏").count(), 0);
    assert.equal(await button("返回当前游戏").count(), 0);
    await checkLayout(page, "start");
    if (mobile) await button("开始新游戏").tap();
    else await button("开始新游戏").click();
    await choose(page, "前往走廊");
    const savedClock = await clock.innerText();
    const history = await log.innerText();
    await button("存档").click();
    await dialog.getByRole("heading", { name: "保存进度" }).waitFor();
    assert.equal(await dialog.getByText("空槽位").count(), 6);
    assert.equal(await dialog.getByText("自动存档（睡前）").count(), 0);
    await slot.getByRole("button", { name: "保存" }).click();
    await dialog.getByText("已保存至存档 1。").waitFor();
    await checkLayout(page, "save");
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    assert.equal(await log.innerText(), history);

    await choose(page, "前往博士办公室");
    assert.notEqual(await clock.innerText(), savedClock);
    await button("读档").click();
    await slot.getByRole("button", { name: "读取" }).click();
    await dialog.waitFor({ state: "hidden" });
    assert.equal(await clock.innerText(), savedClock);
    assert.equal(await page.locator(".er-scene-room").innerText(), "走廊");
    assert.equal(await log.innerText(), `已读取存档（走廊 · ${savedClock}）。`);

    await choose(page, "前往博士办公室");
    await page.getByRole("button", { name: "凯尔希", pressed: true }).click();
    await choose(page, "处理公务", 3);
    await waitMinutes(page, 180);
    const work = async () => (await dailyStatus(page)).stamina.pendingWork;
    assert.equal(await work(), 1);
    await choose(page, "前往走廊");
    await choose(page, "前往博士房间");
    const beforeSleep = await clock.innerText();
    await choose(page, "睡觉");
    assert.equal(await clock.innerText(), "第2天 07:00 · 清晨");

    assert.equal(await work(), 5);
    await server.close();
    server = await startServer({ saveDir });
    await page.goto(server.url);
    await button("继续游戏").waitFor();
    await checkLayout(page, "continue");
    await button("继续游戏").click();
    assert.equal(await clock.innerText(), beforeSleep);
    assert.equal(await work(), 1);
    assert.equal(await page.locator(".er-scene-room").innerText(), "博士房间");
    await button("主菜单").click();
    await button("读取存档").click();
    await dialog.getByText("自动存档（睡前）").waitFor();
    await checkLayout(page, "load");
    await slot.getByRole("button", { name: "读取" }).click();
    assert.equal(await clock.innerText(), savedClock);

    await choose(page, "前往博士办公室");
    const officeClock = await clock.innerText();
    await button("存档").click();
    await slot.getByRole("button", { name: "覆盖" }).click();
    await dialog.getByText("已保存至存档 1。").waitFor();
    await dialog.getByRole("button", { name: "关闭" }).click();
    await button("主菜单").click();
    await button("继续游戏").click();
    assert.equal(await clock.innerText(), officeClock);
    await button("读档").click();
    await slot.getByRole("button", { name: "删除" }).click();
    await dialog.getByText("已删除存档。").waitFor();
    await slot.getByText("空槽位").waitFor();
    await dialog.getByRole("button", { name: "关闭" }).click();

    await waitMinutes(page, 30);
    const progress = await clock.innerText();
    const scrollback = await log.innerText();
    await button("主菜单").click();
    await button("返回当前游戏").click();
    assert.equal(await clock.innerText(), progress);
    assert.equal(await log.innerText(), scrollback);

    await button("读档").click();
    await dialog.getByText("自动存档（睡前）").waitFor();
    assert.ok(createFileSlotStorage(saveDir).delete("auto"));
    await button("读取").click();
    await dialog.getByText("该存档无法读取，当前进度未受影响。").waitFor();
    await dialog.getByRole("button", { name: "关闭" }).click();
    assert.equal(await clock.innerText(), progress);
    assert.equal(await log.innerText(), scrollback);
    await button("主菜单").click();
    await button("开始新游戏").click();
    assert.equal(await clock.innerText(), "第1天 07:00 · 清晨");
    assert.equal(await page.getByRole("log").count(), 0);
    assert.deepEqual(errors, []);
  });
}

test("manual save, delete, and pre-sleep autosave failures show visible errors and recover on retry", async (t) => {
  const saveDir = await mkdtemp(join(tmpdir(), "erark-menu-err-"));
  t.after(() => rm(saveDir, { recursive: true, force: true }));
  const real = createFileSlotStorage(saveDir);
  let failWrite = false;
  let failDelete = false;
  const server = await startServer({
    saveStorage: {
      read: (id) => real.read(id),
      write: (id, data) => {
        if (failWrite) throw new Error("disk full");
        real.write(id, data);
      },
      delete: (id) => {
        if (failDelete) throw new Error("locked");
        return real.delete(id);
      },
    },
  });
  t.after(() => server.close());
  const executablePath = process.env.CHROMIUM_PATH;
  const browser = await chromium.launch(executablePath ? { executablePath } : {});
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const dialog = page.getByRole("dialog");
  const slot = dialog.getByRole("listitem").filter({ hasText: "存档 1" });
  const clock = page.locator(".er-clock > time");

  await page.goto(server.url);
  await button("开始新游戏").click();
  await page.locator(".er-tail").waitFor();

  failWrite = true;
  await button("存档").click();
  await slot.getByRole("button", { name: "保存" }).click();
  await dialog.getByText("保存失败，请检查存储后重试。").waitFor();
  failWrite = false;
  await slot.getByRole("button", { name: "保存" }).click();
  await dialog.getByText("已保存至存档 1。").waitFor();
  await dialog.getByRole("button", { name: "关闭" }).click();

  failDelete = true;
  await button("读档").click();
  await slot.getByRole("button", { name: "删除" }).click();
  await dialog.getByText("删除存档失败，请重试。").waitFor();
  failDelete = false;
  await slot.getByRole("button", { name: "删除" }).click();
  await dialog.getByText("已删除存档。").waitFor();
  await dialog.getByRole("button", { name: "关闭" }).click();

  await waitMinutes(page, 720);
  const bedtime = await clock.innerText();
  failWrite = true;
  await page.getByRole("button", { name: "睡觉" }).click();
  await page.getByRole("alert").filter({ hasText: "睡前自动存档失败，尚未入睡，请检查存储后重试。" }).waitFor();
  assert.equal(await clock.innerText(), bedtime);
  failWrite = false;
  await choose(page, "睡觉");
  assert.equal(await clock.innerText(), "第2天 07:00 · 清晨");
  assert.equal(await page.getByRole("alert").count(), 0);
});

for (const viewport of [
  { width: 1280, height: 800 },
  { width: 390, height: 844 },
]) {
  test(`loading a save in the same room resets scene selection while save, delete, actions, and failed loads preserve it at ${viewport.width}px`, async (t) => {
    const saveDir = await mkdtemp(join(tmpdir(), "erark-restore-"));
    t.after(() => rm(saveDir, { recursive: true, force: true }));
    const server = await startServer({ saveDir });
    t.after(() => server.close());
    const executablePath = process.env.CHROMIUM_PATH;
    const browser = await chromium.launch(executablePath ? { executablePath } : {});
    t.after(() => browser.close());
    const mobile = viewport.width === 390;
    const page = await browser.newPage({ viewport, isMobile: mobile, hasTouch: mobile });
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const button = (name: string) => page.getByRole("button", { name, exact: true });
    const dialog = page.getByRole("dialog");
    const slot1 = dialog.getByRole("listitem").filter({ hasText: "存档 1" });
    const slot2 = dialog.getByRole("listitem").filter({ hasText: "存档 2" });
    const clock = page.locator(".er-clock > time");
    const log = page.getByRole("log");
    const selected = () => page.locator('.er-person[aria-pressed="true"]').allInnerTexts();

    await page.goto(server.url);
    await button("开始新游戏").click();
    await choose(page, "前往博士办公室");
    const savedClock = await clock.innerText();
    assert.deepEqual(await selected(), ["凯尔希"]);
    assert.equal(await button("聊天").isEnabled(), true);

    await button("存档").click();
    await slot1.getByRole("button", { name: "保存" }).click();
    await dialog.getByText("已保存至存档 1。").waitFor();
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });

    await page.locator(".er-person").first().click();
    assert.deepEqual(await selected(), []);
    assert.equal(await button("聊天").isEnabled(), false);

    await button("存档").click();
    await slot2.getByRole("button", { name: "保存" }).click();
    await dialog.getByText("已保存至存档 2。").waitFor();
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    assert.deepEqual(await selected(), []);

    await button("读档").click();
    await slot2.getByRole("button", { name: "删除" }).click();
    await dialog.getByText("已删除存档。").waitFor();
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    assert.deepEqual(await selected(), []);

    await choose(page, "等待五分钟");
    assert.deepEqual(await selected(), []);

    await button("存档").click();
    await slot2.getByRole("button", { name: "保存" }).click();
    await dialog.getByText("已保存至存档 2。").waitFor();
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });

    await button("读档").click();
    assert.ok(createFileSlotStorage(saveDir).delete("slot-2"));
    await slot2.getByRole("button", { name: "读取" }).click();
    await dialog.getByText("该存档无法读取，当前进度未受影响。").waitFor();
    await dialog.getByRole("button", { name: "关闭" }).click();
    await dialog.waitFor({ state: "hidden" });
    assert.deepEqual(await selected(), []);

    await button("读档").click();
    await slot1.getByRole("button", { name: "读取" }).click();
    await dialog.waitFor({ state: "hidden" });
    assert.equal(await clock.innerText(), savedClock);
    assert.deepEqual(await selected(), ["凯尔希"]);
    assert.equal(await button("聊天").isEnabled(), true);
    assert.equal(await log.innerText(), `已读取存档（博士办公室 · ${savedClock}）。`);
    await page.keyboard.press("Escape");
    assert.equal(await log.count(), 0);
    assert.deepEqual(errors, []);
  });
}
