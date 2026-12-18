import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { extname, resolve, sep } from "node:path";
import test from "node:test";
import { chromium, type Page } from "playwright-core";
import type { ClientMsg, Frame, StoryPacket, SummaryPacket, TurnPacket } from "../packages/protocol/src/index.ts";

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
    close: () => new Promise<void>((ok, fail) => server.close((err) => (err ? fail(err) : ok()))),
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

test("Tk-parity shell: full-width layout, beat pacing, l-076 spacer collapse, 0.85h overflow, ~$ input, browsing mode, and mobile", async (t) => {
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
  t.after(() => server.close());

  const browser = await launchBrowser();
  t.after(() => browser.close());
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];

  const page = await (await browser.newContext({ viewport: { width: 1280, height: 600 } })).newPage();
  page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  await page.goto(server.url, { waitUntil: "networkidle" });
  await page.locator(".er-tail").waitFor();

  const shellMetrics = await page.evaluate(() => {
    const app = document.querySelector(".er-app");
    const vp = document.querySelector(".er-viewport");
    const bar = document.querySelector(".er-command-bar");
    const prompt = document.querySelector(".er-prompt");
    const badge = document.querySelector(".er-badge");
    const cue = document.querySelector(".er-cue");
    if (!app || !vp || !bar || !prompt || !badge || !cue) throw new Error("Missing shell elements");
    return {
      bg: getComputedStyle(app).backgroundColor,
      fg: getComputedStyle(app).color,
      vpWidth: vp.getBoundingClientRect().width,
      barBottom: bar.getBoundingClientRect().bottom,
      promptText: prompt.textContent?.trim(),
      badgeVis: getComputedStyle(badge).visibility,
      cueVis: getComputedStyle(cue).visibility,
      badgeWidth: badge.getBoundingClientRect().width,
      cueWidth: cue.getBoundingClientRect().width,
      focusedInput: document.activeElement === document.querySelector(".er-input"),
    };
  });
  assert.equal(shellMetrics.bg, "rgb(0, 0, 0)");
  assert.equal(shellMetrics.fg, "rgb(200, 200, 200)");
  assert.equal(shellMetrics.vpWidth, 1280);
  assert.equal(Math.round(shellMetrics.barBottom), 600);
  assert.equal(shellMetrics.promptText, "~$");
  assert.equal(shellMetrics.badgeVis, "hidden");
  assert.equal(shellMetrics.cueVis, "hidden");
  assert.ok(shellMetrics.badgeWidth > 50);
  assert.ok(shellMetrics.cueWidth > 50);
  assert.equal(shellMetrics.focusedInput, true);
  await checkLayout(page);

  const input = page.locator(".er-input");
  await input.fill("0");
  await input.press("Enter");
  await page.locator('.er-packet[data-packet="story"]').waitFor();
  assert.equal(await page.locator(".er-spacer").count(), 0);
  assert.equal(await page.locator(".er-tail").count(), 0);
  assert.equal(await page.locator('.er-packet[data-packet="summary"]').count(), 0);
  assert.equal(await page.locator('.er-cue[data-active="true"]').count(), 1);
  assert.equal(await input.inputValue(), "");

  const imeIgnored = await page.evaluate(() => {
    const el = document.querySelector(".er-input");
    if (!el) throw new Error("Missing input");
    const composingEnter = new KeyboardEvent("keydown", { key: "Enter", isComposing: true, cancelable: true });
    const ctrlSpace = new KeyboardEvent("keydown", { key: " ", ctrlKey: true, cancelable: true });
    el.dispatchEvent(composingEnter);
    el.dispatchEvent(ctrlSpace);
    return { composingPrevented: composingEnter.defaultPrevented, ctrlPrevented: ctrlSpace.defaultPrevented };
  });
  assert.equal(imeIgnored.composingPrevented, false);
  assert.equal(imeIgnored.ctrlPrevented, false);
  assert.equal(await page.locator('.er-packet[data-packet="summary"]').count(), 0);

  await input.press("Enter");
  await page.locator('.er-packet[data-packet="summary"]').waitFor();
  assert.equal(await page.locator(".er-tail").count(), 0);

  await input.press(" ");
  await page.locator(".er-tail").waitFor();
  assert.equal(await page.locator('.er-cue[data-active="false"]').count(), 1);

  await input.press("Meta+ArrowUp");
  assert.equal(await input.inputValue(), "");
  await input.press("Control+ArrowUp");
  assert.equal(await input.inputValue(), "");
  await input.press("Alt+ArrowUp");
  assert.equal(await input.inputValue(), "");
  await input.press("ArrowUp");
  assert.equal(await input.inputValue(), "0");
  await input.press("Control+Enter");
  assert.equal(await input.inputValue(), "0");
  assert.equal(await page.locator('.er-tail[data-rev="1"]').count(), 1);
  await input.press("ArrowDown");
  assert.equal(await input.inputValue(), "");

  await page.getByRole("button", { name: "静默切换面板" }).click();
  await page.locator('.er-tail[data-rev="2"]').waitFor();
  assert.equal(await page.locator(".er-spacer").count(), 0);
  assert.equal(await page.locator('.er-cue[data-active="true"]').count(), 0);

  await page.getByRole("button", { name: "短剧情测试" }).click();
  await page.locator('.er-spacer[data-slot="spacer"]').waitFor();
  const spacerMetrics = await page.evaluate(() => {
    const vp = document.querySelector(".er-viewport");
    const spacer = document.querySelector(".er-spacer");
    const round0 = document.querySelector('.er-round[data-round="0"]');
    if (!vp || !spacer || !round0) throw new Error("Missing spacer elements");
    return {
      vpHeight: vp.clientHeight,
      spacerHeight: spacer.getBoundingClientRect().height,
      round0Bottom: round0.getBoundingClientRect().bottom,
      vpTop: vp.getBoundingClientRect().top,
    };
  });
  assert.ok(Math.abs(spacerMetrics.spacerHeight - spacerMetrics.vpHeight) <= 1);
  assert.ok(spacerMetrics.round0Bottom <= spacerMetrics.vpTop + 1);

  await page.locator(".er-viewport").click({ button: "right" });
  await page.locator(".er-tail").waitFor();
  assert.equal(await page.locator(".er-spacer").count(), 0);
  const collapseGap = await page.evaluate(() => {
    const r0 = document.querySelector('.er-round[data-round="0"]');
    const r1 = document.querySelector('.er-round[data-round="1"]');
    if (!r0 || !r1) throw new Error("Missing rounds");
    return r1.getBoundingClientRect().top - r0.getBoundingClientRect().bottom;
  });
  assert.ok(collapseGap >= 20 && collapseGap <= 32, `Expected 1-line gap ~24.8px, got ${collapseGap}`);

  await page.getByRole("button", { name: "超长分页测试" }).click();
  await page.locator('.er-cue[data-active="true"]').waitFor();
  const page0 = await page.evaluate(() => {
    const vp = document.querySelector(".er-viewport") as HTMLElement;
    const unread = document.querySelector(".er-unread") as HTMLElement;
    return {
      vh: vp.clientHeight,
      scrollTop: vp.scrollTop,
      unreadHeight: unread.getBoundingClientRect().height,
      maxScroll: vp.scrollHeight - vp.clientHeight,
    };
  });
  assert.ok(page0.unreadHeight > page0.vh * 2);
  assert.ok(page0.scrollTop < page0.maxScroll - 100);

  await page.locator(".er-viewport").click();
  const page1Top = await page.evaluate(() => (document.querySelector(".er-viewport") as HTMLElement).scrollTop);
  const expectedStride = Math.floor(page0.vh * 0.85);
  assert.ok(
    Math.abs(page1Top - page0.scrollTop - expectedStride) <= 3,
    `Expected stride ~${expectedStride}, got ${page1Top - page0.scrollTop}`,
  );
  assert.equal(await page.locator(".er-tail").count(), 0);

  await page.evaluate(() => {
    const vp = document.querySelector(".er-viewport") as HTMLElement;
    vp.scrollTop = 0;
  });
  await page.locator('.er-badge[data-active="true"]').waitFor();
  const badgeColors = await page.evaluate(() => {
    const badge = document.querySelector(".er-badge") as HTMLElement;
    return {
      fg: getComputedStyle(badge).color,
      bg: getComputedStyle(badge).backgroundColor,
    };
  });
  assert.equal(badgeColors.fg, "rgb(0, 0, 0)");
  assert.equal(badgeColors.bg, "rgb(200, 200, 200)");

  await page.locator(".er-viewport").click();
  await page.locator('.er-badge[data-active="false"]').waitFor({ state: "hidden" });
  assert.equal(await page.locator(".er-tail").count(), 0);
  assert.equal(await page.locator('.er-cue[data-active="true"]').count(), 1);
  const afterFollowTop = await page.evaluate(() => (document.querySelector(".er-viewport") as HTMLElement).scrollTop);
  assert.ok(Math.abs(afterFollowTop - page1Top) <= 3);

  await page.evaluate(() => {
    const vp = document.querySelector(".er-viewport") as HTMLElement;
    vp.scrollTop = 0;
  });
  await page.locator('.er-badge[data-active="true"]').waitFor();
  await page.locator(".er-badge").click();
  await page.locator('.er-badge[data-active="false"]').waitFor({ state: "hidden" });

  await page.locator(".er-viewport").click({ button: "right" });
  await page.locator(".er-tail").waitFor();

  const mobile = await (
    await browser.newContext({
      viewport: { width: 390, height: 844 },
      deviceScaleFactor: 2,
      hasTouch: true,
    })
  ).newPage();
  mobile.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  mobile.on("pageerror", (e) => pageErrors.push(String(e)));
  await mobile.goto(server.url, { waitUntil: "networkidle" });
  await mobile.locator(".er-tail").waitFor();
  const mobileMetrics = await mobile.evaluate(() => ({
    focusedInput: document.activeElement === document.querySelector(".er-input"),
    choiceWidth: (document.querySelector(".er-choice") as HTMLElement).getBoundingClientRect().width,
  }));
  assert.equal(mobileMetrics.focusedInput, false);
  assert.ok(mobileMetrics.choiceWidth > 300);
  await checkLayout(mobile);

  assert.deepEqual(consoleErrors, []);
  assert.deepEqual(pageErrors, []);
});

test("Tk-parity shell reconciles 409 resync from empty history and overlapping frames via replayPager", async (t) => {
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
  t.after(() => server.close());

  const browser = await launchBrowser();
  t.after(() => browser.close());
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 600 } })).newPage();
  const pageErrors: string[] = [];
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  await page.goto(server.url, { waitUntil: "networkidle" });
  await page.locator('.er-tail[data-rev="0"]').waitFor();

  await page.getByRole("button", { name: "空历史冲突同步" }).click();
  await page.locator('.er-tail[data-rev="1"]').waitFor();
  assert.equal(await page.locator('.er-cue[data-active="true"]').count(), 0);
  assert.equal(await page.locator(".er-packet").count(), 2);
  assert.equal(await page.locator(".er-round").count(), 2);

  await page.getByRole("button", { name: "重叠帧同步" }).click();
  await page.locator('.er-tail[data-rev="2"]').waitFor();
  assert.equal(await page.locator('.er-cue[data-active="true"]').count(), 0);
  assert.equal(await page.locator(".er-packet").count(), 3);
  assert.equal(await page.locator(".er-round").count(), 3);
  const text = (await page.locator(".er-scrollback").textContent()) ?? "";
  assert.equal(text.split("第二回合内容。").length - 1, 1);
  assert.match(text, /第三回合覆盖内容。/);
  assert.deepEqual(pageErrors, []);
});
