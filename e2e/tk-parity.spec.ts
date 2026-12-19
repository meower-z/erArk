import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { extname, resolve, sep } from "node:path";
import test from "node:test";
import { chromium, type Page } from "playwright-core";
import type { ClientMsg, Frame, StoryPacket, SummaryPacket, TurnPacket } from "../packages/protocol/src/index.ts";
import { choose } from "./daily-game.ts";

const REPO_ROOT = resolve(import.meta.dirname, "..");
const MIME: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
};

function launchBrowser() {
  const executablePath = process.env.CHROMIUM_PATH;
  return chromium.launch(executablePath ? { executablePath, headless: true } : { headless: true });
}

async function startMockWebServer(
  onRpc: (msg: ClientMsg) => { readonly status: number; readonly body: Frame | string },
) {
  const distDir = resolve(REPO_ROOT, "apps/web/dist");
  const server = createServer(async (req: IncomingMessage, res: ServerResponse) => {
    const path = (req.url ?? "/").split("?")[0] ?? "/";
    if (req.method === "POST" && path === "/rpc") {
      const chunks: Buffer[] = [];
      for await (const c of req) chunks.push(Buffer.isBuffer(c) ? c : Buffer.from(c));
      const reply = onRpc(JSON.parse(Buffer.concat(chunks).toString("utf8")) as ClientMsg);
      const isText = typeof reply.body === "string";
      res.writeHead(reply.status, {
        "content-type": isText ? "text/plain; charset=utf-8" : "application/json; charset=utf-8",
      });
      res.end(isText ? reply.body : JSON.stringify(reply.body));
      return;
    }
    const filePath = resolve(distDir, path.slice(1) || "index.html");
    if (filePath !== distDir && !filePath.startsWith(`${distDir}${sep}`)) {
      res.writeHead(403);
      res.end();
      return;
    }
    try {
      res.writeHead(200, { "content-type": MIME[extname(filePath)] ?? "application/octet-stream" });
      res.end(await readFile(filePath));
    } catch {
      res.writeHead(404);
      res.end("not found");
    }
  });
  await new Promise<void>((ok) => server.listen(0, "127.0.0.1", ok));
  const addr = server.address();
  assert(addr !== null && typeof addr !== "string");
  return {
    url: `http://127.0.0.1:${addr.port}/`,
    close: () =>
      new Promise<void>((ok, fail) => {
        server.close((err) => (err ? fail(err) : ok()));
        server.closeAllConnections();
      }),
  };
}

async function checkLayout(page: Page) {
  const m = await page.evaluate(() => ({
    overflow: document.documentElement.scrollWidth > window.innerWidth,
    minFont: Math.min(
      ...Array.from(document.querySelectorAll("body *"))
        .filter((el) => el.textContent?.trim())
        .map((el) => Number.parseFloat(getComputedStyle(el).fontSize)),
    ),
    minBtn: Math.min(
      ...Array.from(document.querySelectorAll<HTMLButtonElement>(".er-choice")).map(
        (b) => b.getBoundingClientRect().height,
      ),
    ),
  }));
  assert.equal(m.overflow, false);
  assert.ok(m.minFont >= 14);
  assert.ok(m.minBtn >= 44);
}

test("The scene stays playable while scrolling the current result on desktop and mobile", async (t) => {
  const history: TurnPacket[] = [];
  let rev = 0;
  let now = 0;
  const baseChoices = [
    { id: "short", label: "短剧情测试" },
    { id: "long", label: "超长分页测试" },
    { id: "silent", label: "静默切换面板" },
  ];

  const longParagraphs = Array.from({ length: 40 }, (_, i) => ({
    kind: "text" as const,
    text: `第 ${i + 1} 段长篇叙事内容，用于验证超过一屏高度时的零点八五倍视口步长翻页与重叠展示效果。`,
  }));

  const server = await startMockWebServer((msg) => {
    if (msg.t === "hello") {
      return {
        status: 200,
        body: {
          enabledPlugins: [],
          snapshot: { rev, now, views: {}, choices: baseChoices },
          packets: history,
          offset: 0,
        },
      };
    }
    assert.equal(msg.t, "act");
    const offset = history.length;
    rev += 1;
    now += 10;
    if (msg.choice === "silent") {
      return {
        status: 200,
        body: {
          enabledPlugins: [],
          snapshot: { rev, now, views: {}, choices: baseChoices },
          packets: [],
          offset,
        },
      };
    }
    if (msg.choice === "long") {
      const turn: readonly TurnPacket[] = [
        {
          kind: "story",
          facts: { now, actor: "p1", action: "test.long" },
          story: longParagraphs,
        } satisfies StoryPacket,
      ];
      history.push(...turn);
      return {
        status: 200,
        body: { enabledPlugins: [], snapshot: { rev, now, views: {}, choices: baseChoices }, packets: turn, offset },
      };
    }
    const turn: readonly TurnPacket[] = [
      {
        kind: "story",
        facts: { now, actor: "p1", action: "test.short" },
        notice: [{ kind: "text", text: `第 ${rev} 回合提示。` }],
        story: [{ kind: "speech", speaker: "甲", text: `这是第 ${rev} 回合的对话。` }],
      } satisfies StoryPacket,
      {
        kind: "summary",
        now,
        deltas: [{ target: "a1", targetName: "甲", stat: "s1", label: "记录", before: rev - 1, after: rev, delta: 1 }],
      } satisfies SummaryPacket,
    ];
    history.push(...turn);
    return {
      status: 200,
      body: { enabledPlugins: [], snapshot: { rev, now, views: {}, choices: baseChoices }, packets: turn, offset },
    };
  });
  const browser = await launchBrowser();
  t.after(async () => {
    try {
      await browser.close();
    } finally {
      await server.close();
    }
  });
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];

  const page = await (await browser.newContext({ viewport: { width: 1280, height: 600 } })).newPage();
  page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  await page.goto(server.url, { waitUntil: "networkidle" });
  await page.locator(".er-tail").waitFor();

  const log = page.getByRole("log");
  assert.equal(await log.count(), 0);
  await checkLayout(page);

  await page.getByRole("button", { name: "短剧情测试" }).press("Enter");
  await page.locator('.er-packet[data-packet="story"]').waitFor();
  assert.equal(await page.locator(".er-tail").count(), 1);
  assert.equal(await page.locator(".er-summary").count(), 1);
  await page.getByRole("button", { name: "静默切换面板" }).click();
  await page.locator('.er-tail[data-rev="2"]').waitFor();
  assert.equal(await log.count(), 0);
  for (const size of [
    { width: 1280, height: 600 },
    { width: 390, height: 844 },
  ]) {
    await page.setViewportSize(size);
    await checkLayout(page);
    await choose(page, "超长分页测试");
    assert.ok(
      await log.evaluate((el) => {
        const first = el.querySelector(".er-round:last-child p");
        const rect = el.getBoundingClientRect();
        return (
          first && first.getBoundingClientRect().top >= rect.top && first.getBoundingClientRect().bottom <= rect.bottom
        );
      }),
    );
    const choices = page.locator(".er-choices");
    const before = await choices.boundingBox();
    assert.ok(before && before.y >= 0 && before.y + before.height <= size.height);
    await page.keyboard.press("PageDown");
    assert.ok(await log.evaluate((el) => el.scrollTop > 0));
    assert.deepEqual(await choices.boundingBox(), before);
    await page.keyboard.press("PageUp");
    assert.equal(await log.evaluate((el) => el.scrollTop), 0);
    await log.evaluate((el) => {
      el.scrollTop = el.scrollHeight;
    });
    assert.ok(await log.evaluate((el) => el.scrollTop > 0));
    await choose(page, "短剧情测试");
    assert.equal(await log.evaluate((el) => el.scrollTop), 0);
    assert.match(await log.locator(".er-round").last().innerText(), /回合的对话.*记录/s);
    await page.getByRole("button", { name: "行动记录" }).click();
    await page.keyboard.press("Escape");
    await page.getByRole("dialog").waitFor({ state: "hidden" });
    assert.ok(await log.isVisible());
    await page.keyboard.press("Escape");
    assert.equal(await log.count(), 0);
  }
  assert.deepEqual(consoleErrors, []);
  assert.deepEqual(pageErrors, []);
});

test("Tk-parity shell reconciles 409 resync from empty history and overlapping frames", async (t) => {
  const choices = [
    { id: "resync_empty", label: "空历史冲突同步" },
    { id: "overlap", label: "重叠帧同步" },
  ];
  const p1: StoryPacket = {
    kind: "story",
    facts: { now: 5, actor: "p1", action: "test.remote" },
    story: [{ kind: "text", text: "其他客户端已完成的第一回合。" }],
  };
  const p2: StoryPacket = {
    kind: "story",
    facts: { now: 10, actor: "p1", action: "test.second" },
    story: [{ kind: "text", text: "第二回合内容。" }],
  };
  const p3: StoryPacket = {
    kind: "story",
    facts: { now: 15, actor: "p1", action: "test.third" },
    story: [{ kind: "text", text: "第三回合覆盖内容。" }],
  };

  const server = await startMockWebServer((msg) => {
    if (msg.t === "hello") {
      return {
        status: 200,
        body: { enabledPlugins: [], snapshot: { rev: 0, now: 0, views: {}, choices }, packets: [], offset: 0 },
      };
    }
    assert.equal(msg.t, "act");
    if (msg.choice === "resync_empty") {
      return {
        status: 409,
        body: {
          enabledPlugins: [],
          snapshot: { rev: 1, now: 5, views: {}, choices },
          packets: [p1, p2],
          packetTurns: [1, 2],
          offset: 0,
        },
      };
    }
    return {
      status: 200,
      body: {
        enabledPlugins: [],
        snapshot: { rev: 2, now: 15, views: {}, choices },
        packets: [p2, p3],
        packetTurns: [2, 3],
        offset: 1,
      },
    };
  });
  const browser = await launchBrowser();
  t.after(async () => {
    try {
      await browser.close();
    } finally {
      await server.close();
    }
  });
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 600 } })).newPage();
  const pageErrors: string[] = [];
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  await page.goto(server.url, { waitUntil: "networkidle" });
  await page.locator('.er-tail[data-rev="0"]').waitFor();

  await page.getByRole("button", { name: "空历史冲突同步" }).click();
  await page.locator('.er-tail[data-rev="1"]').waitFor();
  await page.getByRole("button", { name: "行动记录" }).click();
  const records = page.getByRole("dialog");
  assert.equal(await records.locator(".er-packet").count(), 2);
  assert.equal(await records.locator(".er-round").count(), 2);
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "重叠帧同步" }).click();
  await page.locator('.er-tail[data-rev="2"]').waitFor();
  await page.getByRole("button", { name: "行动记录" }).click();
  assert.equal(await records.locator(".er-packet").count(), 3);
  assert.equal(await records.locator(".er-round").count(), 3);
  const text = (await page.locator(".er-scrollback").textContent()) ?? "";
  assert.equal(text.split("第二回合内容。").length - 1, 1);
  assert.match(text, /第三回合覆盖内容。/);
  assert.deepEqual(pageErrors, []);
});

test("clicking reading text pages by viewport height, dismisses at the end, and ignores drag-select and history", async (t) => {
  const history: TurnPacket[] = [];
  let rev = 0;
  let now = 0;
  let writes = 0;
  const choices = [
    { id: "short", label: "短反馈" },
    { id: "long", label: "长对白" },
  ];
  const longParagraphs = Array.from({ length: 18 }, (_, i) => ({
    kind: "text" as const,
    text: `第 ${i + 1} 段长篇对白，点击正文按可视高度翻页，读到末尾再次点击即可收起。`,
  }));

  const server = await startMockWebServer((msg) => {
    if (msg.t === "hello") {
      return {
        status: 200,
        body: { enabledPlugins: [], snapshot: { rev, now, views: {}, choices }, packets: history, offset: 0 },
      };
    }
    assert.equal(msg.t, "act");
    writes += 1;
    const offset = history.length;
    rev += 1;
    now += 10;
    const packets: readonly TurnPacket[] =
      msg.choice === "short"
        ? [
            {
              kind: "story",
              facts: { now, actor: "p1", action: "test.short" },
              notice: [{ kind: "text", text: "短提示。" }],
            },
          ]
        : [{ kind: "story", facts: { now, actor: "p1", action: "test.long" }, story: longParagraphs }];
    history.push(...packets);
    return {
      status: 200,
      body: { enabledPlugins: [], snapshot: { rev, now, views: {}, choices }, packets, offset },
    };
  });
  const browser = await launchBrowser();
  t.after(async () => {
    try {
      await browser.close();
    } finally {
      await server.close();
    }
  });
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 600 } })).newPage();
  const pageErrors: string[] = [];
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  await page.goto(server.url, { waitUntil: "networkidle" });
  await page.locator(".er-tail").waitFor();
  const log = page.getByRole("log");

  await choose(page, "短反馈");
  assert.equal(writes, 1);
  await log.locator("p").first().click();
  assert.equal(await log.count(), 0);
  assert.equal(writes, 1);

  await choose(page, "长对白");
  assert.equal(await page.locator(".er-result button").count(), 0);
  const firstLine = log.locator("p").first();
  const box = await firstLine.boundingBox();
  assert.ok(box);
  await page.mouse.move(box.x + 8, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + 120, box.y + box.height / 2, { steps: 6 });
  await page.mouse.up();
  assert.ok(await log.isVisible());
  assert.equal(await log.evaluate((el) => el.scrollTop), 0);
  assert.ok((await page.evaluate(() => window.getSelection()?.toString().length ?? 0)) > 0);

  await log.click();
  const afterFirstPage = await log.evaluate((el) => el.scrollTop);
  assert.ok(afterFirstPage > 0);

  await log.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  await log.evaluate((el) => {
    el.scrollTop = 0;
  });
  await log.click();
  assert.ok(await log.isVisible());
  assert.ok((await log.evaluate((el) => el.scrollTop)) > 0);

  for (let i = 0; i < 20 && (await log.isVisible()); i++) {
    const prev = await log.evaluate((el) => ({ top: el.scrollTop, h: el.clientHeight, size: el.scrollHeight }));
    await log.click();
    if (prev.top + prev.h >= prev.size - 1) {
      await log.waitFor({ state: "hidden" });
      break;
    }
    const next = await log.evaluate((el) => el.scrollTop);
    assert.ok(next > prev.top && next <= prev.top + prev.h + 1);
  }
  assert.equal(await log.count(), 0);
  assert.equal(writes, 2);

  await page.getByRole("button", { name: "行动记录" }).click();
  const records = page.getByRole("dialog");
  await records.locator("p").last().click();
  assert.ok(await records.isVisible());
  await page.keyboard.press("Escape");

  const mobile = await (
    await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true })
  ).newPage();
  mobile.on("pageerror", (e) => pageErrors.push(String(e)));
  await mobile.goto(server.url, { waitUntil: "networkidle" });
  await mobile.locator(".er-tail").waitFor();
  await choose(mobile, "短反馈");
  const mLog = mobile.getByRole("log");
  const mBox = await mLog.boundingBox();
  assert.ok(mBox);
  await mobile.mouse.move(mBox.x + mBox.width / 2, mBox.y + mBox.height / 2);
  await mobile.mouse.down();
  await mobile.mouse.move(mBox.x + mBox.width / 2, mBox.y + mBox.height / 2 + 24, { steps: 4 });
  await mobile.mouse.up();
  assert.ok(await mLog.isVisible());
  await mLog.locator("p").first().tap();
  assert.equal(await mLog.count(), 0);
  assert.deepEqual(pageErrors, []);
});
