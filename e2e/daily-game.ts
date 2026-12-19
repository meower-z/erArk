import assert from "node:assert/strict";
import type { TestContext } from "node:test";
import { chromium, type Page } from "playwright-core";
import { type ServerOptions, startServer } from "../apps/server/src/server.ts";

export async function openGame(t: TestContext, options: ServerOptions = {}) {
  const executablePath = process.env.CHROMIUM_PATH;
  const browser = await chromium.launch(executablePath ? { executablePath } : {});
  const running = await startServer(options).catch(async (error) => {
    await browser.close();
    throw error;
  });
  const errors: string[] = [];
  t.after(async () => {
    try {
      await browser.close();
    } finally {
      await running.close();
    }
    assert.deepEqual(errors, []);
  });
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => message.type() === "error" && errors.push(message.text()));
  await page.goto(running.url);
  if (options.saveDir) await page.getByRole("button", { name: "开始新游戏" }).click();
  await page.locator(".er-tail").waitFor();
  return page;
}

export async function choose(page: Page, name: string, times = 1) {
  for (let i = 0; i < times; i++) {
    const rev = Number(await page.locator(".er-tail").getAttribute("data-rev"));
    await page.getByRole("button", { name, exact: true }).click();
    if (name.startsWith("前往")) {
      await page.getByRole("heading", { name: name.slice(2), exact: true }).waitFor();
    } else {
      await page.locator(`.er-tail[data-rev="${rev + 1}"]`).waitFor();
    }
  }
}

export async function travel(page: Page, room: string, region?: string) {
  await page.getByRole("button", { name: "打开全舰地图" }).click();
  if (region) await page.getByRole("button", { name: `查看${region}`, exact: true }).click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: `前往${room}`, exact: true })
    .click();
  await page.getByRole("heading", { name: room, exact: true }).waitFor();
}

export async function dismissResultDialog(page: Page) {
  const dialog = page.getByRole("dialog", { name: "行动结果" });
  await dialog.waitFor();
  for (let i = 0; i < 8 && (await dialog.isVisible()); i++) {
    await dialog.locator(".er-scrollback").click();
  }
  await dialog.waitFor({ state: "hidden" });
}
