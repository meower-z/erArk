import assert from "node:assert/strict";
import test from "node:test";
import { chromium, type Page } from "playwright-core";
import { startServer } from "../apps/server/src/server.ts";
import { assemble, contribute, definePlugin } from "../packages/base/src/index.ts";
import { createSession } from "../packages/session/src/index.ts";
import { favorabilityPlugin } from "../plugins/favorability/index.ts";
import { rhodesIslandPlugin } from "../plugins/rhodes_island/index.ts";
import { talkPlugin } from "../plugins/talk/index.ts";
import { PLAYER_START, worldPlugin } from "../plugins/world/index.ts";

function launchBrowser() {
  const executablePath = process.env.CHROMIUM_PATH;
  return chromium.launch(executablePath ? { executablePath, headless: true } : { headless: true });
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

function geometry(page: Page) {
  return page.evaluate(() => {
    const vp = document.querySelector(".er-viewport") as HTMLElement;
    const box = (sel: string) => document.querySelector(sel)?.getBoundingClientRect().toJSON() ?? null;
    const vpRect = vp.getBoundingClientRect();
    return {
      vh: vp.clientHeight,
      vpTop: vpRect.top,
      vpBottom: vpRect.top + vp.clientHeight,
      scrollTop: vp.scrollTop,
      maxScroll: vp.scrollHeight - vp.clientHeight,
      spacer: box(".er-spacer") as DOMRect | null,
      unread: box(".er-unread") as DOMRect | null,
      tail: box(".er-tail") as DOMRect | null,
      rounds: Array.from(document.querySelectorAll(".er-round")).map(
        (r) => r.getBoundingClientRect().toJSON() as DOMRect,
      ),
    };
  });
}

async function counts(page: Page) {
  return page.evaluate(() => ({
    tail: document.querySelectorAll(".er-tail").length,
    spacer: document.querySelectorAll(".er-spacer").length,
    cue: document.querySelectorAll('.er-cue[data-active="true"]').length,
    summary: document.querySelectorAll('.er-packet[data-packet="summary"]').length,
    panelInScrollback: document.querySelectorAll(".er-scrollback .er-scene, .er-scrollback .er-choice").length,
  }));
}

async function assertRoundBoundaries(page: Page, expectedPacketCounts: readonly number[]) {
  const actual = await page.evaluate(() =>
    Array.from(document.querySelectorAll(".er-round")).map((el) => {
      const rect = el.getBoundingClientRect();
      return { packets: el.querySelectorAll(".er-packet").length, top: rect.top, bottom: rect.bottom };
    }),
  );
  assert.deepEqual(
    actual.map((r) => r.packets),
    expectedPacketCounts,
  );
  for (let i = 1; i < actual.length; i += 1) {
    const prev = actual[i - 1];
    const cur = actual[i];
    assert.ok(prev !== undefined && cur !== undefined);
    const gap = cur.top - prev.bottom;
    assert.ok(gap >= 20 && gap <= 32, `expected a 1-line gap between rounds ${i - 1} and ${i}, got ${gap}`);
  }
}

async function talk(page: Page, turn: number, storyCount = 1) {
  await page.getByRole("button", { name: "与阿米娅交谈" }).click();
  await page.locator('.er-cue[data-active="true"]').waitFor();
  for (let i = 0; i < storyCount; i++) {
    await page.locator(".er-round").last().locator('.er-packet[data-packet="story"]').nth(i).waitFor();
    await page.locator(".er-viewport").click();
  }
  await page.locator('.er-packet[data-packet="summary"]').nth(turn).waitFor();
  await page.locator(".er-viewport").click();
  await page.locator(".er-tail").waitFor();
  return {
    story: (await page.locator('.er-packet[data-packet="story"]').last().textContent()) ?? "",
    summary: (await page.locator('.er-packet[data-packet="summary"]').nth(turn).textContent()) ?? "",
  };
}

test("Amiya canteen demo meets the 5-point Tk-parity layout and pacing on desktop and mobile", async (t) => {
  const canteenStart = definePlugin({
    id: "demo_start",
    requires: [worldPlugin],
    contributions: [contribute(PLAYER_START, "demo_start.canteen", { startRoom: "canteen" })],
  });
  const running = await startServer({
    session: createSession({
      assembly: assemble([worldPlugin, rhodesIslandPlugin, favorabilityPlugin, talkPlugin, canteenStart]),
    }),
  });
  t.after(() => running.close());

  const browser = await launchBrowser();
  t.after(() => browser.close());
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  const watch = (p: Page) => {
    p.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
    p.on("pageerror", (e) => pageErrors.push(String(e)));
    return p;
  };

  const desktop = await browser.newContext({ viewport: { width: 1280, height: 800 }, colorScheme: "light" });
  const page = watch(await desktop.newPage());

  await page.goto(running.url, { waitUntil: "networkidle" });
  await page.locator('.er-scene[data-room="canteen"]').waitFor();
  const badge = page.locator('[data-actor="amiya"] .er-favorability-badge');
  assert.equal(await badge.textContent(), "好感度 0");
  await checkLayout(page);

  const shell = await page.evaluate(() => {
    const q = (sel: string) => document.querySelector(sel) as HTMLElement;
    const style = (sel: string) => getComputedStyle(q(sel));
    return {
      rootOverflow: getComputedStyle(document.body).overflow,
      bg: style(".er-app").backgroundColor,
      fg: style(".er-app").color,
      font: style(".er-app").fontFamily,
      vpWidth: q(".er-viewport").getBoundingClientRect().width,
      vpOverflowY: style(".er-viewport").overflowY,
      barBottom: q(".er-command-bar").getBoundingClientRect().bottom,
      prompt: q(".er-prompt").textContent?.trim(),
      badgeVis: style(".er-badge").visibility,
      cueVis: style(".er-cue").visibility,
      badgeWidth: q(".er-badge").getBoundingClientRect().width,
      cueWidth: q(".er-cue").getBoundingClientRect().width,
      focused: document.activeElement === q(".er-input"),
    };
  });
  assert.equal(shell.rootOverflow, "hidden");
  assert.equal(shell.bg, "rgb(0, 0, 0)");
  assert.equal(shell.fg, "rgb(200, 200, 200)");
  assert.match(shell.font, /Sarasa Mono SC/);
  assert.equal(shell.vpWidth, 1280);
  assert.equal(shell.vpOverflowY, "auto");
  assert.equal(Math.round(shell.barBottom), 800);
  assert.equal(shell.prompt, "~$");
  assert.equal(shell.badgeVis, "hidden");
  assert.equal(shell.cueVis, "hidden");
  assert.ok(shell.badgeWidth > 50 && shell.cueWidth > 50);
  assert.equal(shell.focused, true);

  const scene = await page.evaluate(() => {
    const el = document.querySelector(".er-scene") as HTMLElement;
    const color = (sel: string) => getComputedStyle(el.querySelector(sel) as HTMLElement).color;
    return {
      first: el.firstElementChild?.className,
      last: el.lastElementChild?.className,
      rule: el.querySelector(".er-section-rule")?.textContent,
      location: el.querySelector(".er-scene-location")?.textContent,
      rosterTitle: el.querySelector(".er-scene-roster-title")?.textContent,
      row: el.querySelector('[data-actor="amiya"]')?.textContent,
      roomColor: color(".er-scene-room"),
      nameColor: color(".er-scene-name"),
      badgeColor: color(".er-favorability-badge"),
      sceneWidth: el.getBoundingClientRect().width,
    };
  });
  assert.equal(scene.first, "er-section-rule");
  assert.equal(scene.last, "er-divider");
  assert.equal(scene.rule, "场景");
  assert.equal(scene.location, "当前位置：罗德岛食堂");
  assert.equal(scene.rosterTitle, "当前位置的角色一览：");
  assert.equal(scene.row, "阿米娅好感度 0");
  assert.equal(scene.roomColor, "rgb(218, 165, 32)");
  assert.equal(scene.nameColor, "rgb(200, 200, 200)");
  assert.equal(scene.badgeColor, "rgb(255, 192, 203)");
  assert.ok(scene.sceneWidth > 1200);

  const controls = await page.evaluate(() =>
    Array.from(document.querySelectorAll<HTMLElement>(".er-choice")).map((b) => ({
      index: b.querySelector(".er-choice-index")?.textContent,
      indexColor: getComputedStyle(b.querySelector(".er-choice-index") as HTMLElement).color,
      top: Math.round(b.getBoundingClientRect().top),
      radius: Number.parseFloat(getComputedStyle(b).borderTopLeftRadius),
    })),
  );
  assert.deepEqual(
    controls.map((c) => c.index),
    ["[0]", "[1]"],
  );
  assert.ok(controls.every((c) => c.indexColor === "rgb(138, 145, 153)" && c.radius > 0));
  assert.equal(controls[0]?.top, controls[1]?.top);

  const talkIndex = await page.locator(".er-choice", { hasText: "与阿米娅交谈" }).getAttribute("data-choice-index");
  assert.ok(talkIndex !== null);
  const input = page.locator(".er-input");
  await input.fill(talkIndex);
  await input.press("Enter");
  await page.locator('.er-cue[data-active="true"]').waitFor();
  assert.deepEqual(await counts(page), { tail: 0, spacer: 0, cue: 1, summary: 0, panelInScrollback: 0 });
  await page.locator(".er-viewport").click();
  await page.locator('.er-packet[data-packet="summary"]').waitFor();
  assert.deepEqual(await counts(page), { tail: 0, spacer: 0, cue: 1, summary: 1, panelInScrollback: 0 });
  await page.locator(".er-viewport").click();
  await page.locator(".er-tail").waitFor();
  assert.deepEqual(await counts(page), { tail: 1, spacer: 0, cue: 0, summary: 1, panelInScrollback: 0 });
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:10");
  assert.equal(await badge.textContent(), "好感度 1");
  const first = {
    story: (await page.locator('.er-packet[data-packet="story"]').last().textContent()) ?? "",
    summary: (await page.locator('.er-packet[data-packet="summary"]').first().textContent()) ?? "",
  };
  assert.match(first.story, /你与阿米娅交谈了一会儿。/);
  assert.match(first.story, /阿米娅：「博士也来吃饭吗？食堂的厨师们最近换了新菜式，趁热吃才好补充体力哦。」/);
  assert.match(first.summary, /阿米娅 好感度/);
  assert.match(first.summary, /\+1/);
  assert.match(first.summary, /0 → 1/);

  await page.getByRole("button", { name: "前往罗德岛走廊" }).click();
  await page.locator('.er-spacer[data-slot="spacer"]').waitFor();
  const spaced = await geometry(page);
  assert.ok(spaced.spacer !== null && spaced.unread !== null);
  assert.ok(Math.abs(spaced.spacer.height - spaced.vh) <= 1);
  assert.ok((spaced.rounds[0]?.bottom ?? Number.POSITIVE_INFINITY) <= spaced.vpTop + 1);
  assert.ok(spaced.vpBottom - spaced.unread.bottom <= 16);
  assert.deepEqual(await counts(page), { tail: 0, spacer: 1, cue: 1, summary: 1, panelInScrollback: 0 });

  await page.evaluate(() => {
    (document.querySelector(".er-viewport") as HTMLElement).scrollTop = 0;
  });
  await page.locator('.er-badge[data-active="true"]').waitFor();
  const inverted = await page.evaluate(() => {
    const b = getComputedStyle(document.querySelector(".er-badge") as HTMLElement);
    return { fg: b.color, bg: b.backgroundColor };
  });
  assert.deepEqual(inverted, { fg: "rgb(0, 0, 0)", bg: "rgb(200, 200, 200)" });
  await page.locator(".er-viewport").click({ position: { x: 8, y: 8 } });
  await page.locator('.er-badge[data-active="false"]').waitFor({ state: "attached" });
  assert.equal(await page.locator(".er-badge").evaluate((b) => getComputedStyle(b).visibility), "hidden");
  assert.deepEqual(await counts(page), { tail: 0, spacer: 1, cue: 1, summary: 1, panelInScrollback: 0 });

  await page.evaluate(() => {
    const w = window as unknown as { erFrames: number[][] };
    w.erFrames = [];
    new MutationObserver(() =>
      w.erFrames.push([document.querySelectorAll(".er-spacer").length, document.querySelectorAll(".er-tail").length]),
    ).observe(document.body, { subtree: true, childList: true });
  });
  await page.locator(".er-viewport").click();
  await page.locator('.er-scene[data-room="corridor"]').waitFor();
  const frames = await page.evaluate(() => (window as unknown as { erFrames: number[][] }).erFrames);
  assert.ok(frames.length > 0);
  assert.ok(frames.every(([spacer, tail]) => !(spacer && tail)));
  const collapsed = await geometry(page);
  const [r0, r1] = collapsed.rounds;
  assert.ok(collapsed.spacer === null && collapsed.tail !== null && r0 !== undefined && r1 !== undefined);
  const gap = r1.top - r0.bottom;
  assert.ok(gap >= 20 && gap <= 32, `expected a 1-line gap, got ${gap}`);
  assert.ok(collapsed.tail.top - r1.bottom >= 0 && collapsed.tail.top - r1.bottom <= 40);
  assert.ok(collapsed.tail.bottom <= collapsed.vpBottom + 1);
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:15");
  assert.equal(await page.locator(".er-scene-location").textContent(), "当前位置：罗德岛走廊");
  assert.equal(await page.locator(".er-scene-empty").textContent(), "（这里没有其他角色）");
  assert.equal(await page.locator(".er-favorability-badge").count(), 0);
  assert.equal(await page.getByRole("button", { name: "与阿米娅交谈" }).count(), 0);

  const other = watch(await desktop.newPage());
  await other.goto(running.url, { waitUntil: "networkidle" });
  await other.locator('.er-scene[data-room="corridor"]').waitFor();
  await other.getByRole("button", { name: "前往罗德岛食堂" }).click();
  await other.locator('.er-cue[data-active="true"]').waitFor();
  await other.locator(".er-viewport").click();
  await other.locator('.er-scene[data-room="canteen"]').waitFor();
  await other.close();

  await page.evaluate(() => Object.assign(document.querySelector(".er-tail") as HTMLElement, { erMark: true }));
  await page.getByRole("button", { name: "前往罗德岛食堂" }).click();
  await page.locator('.er-scene[data-room="canteen"]').waitFor();
  assert.equal(await page.evaluate(() => "erMark" in (document.querySelector(".er-tail") as HTMLElement)), true);
  assert.deepEqual(await counts(page), { tail: 1, spacer: 0, cue: 0, summary: 1, panelInScrollback: 0 });
  assert.equal(await page.locator(".er-scene").count(), 1);
  assert.match((await page.locator(".er-scrollback").textContent()) ?? "", /来到了罗德岛食堂。/);
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:20");
  await assertRoundBoundaries(page, [2, 1, 1]);

  await page.getByRole("button", { name: "与阿米娅交谈" }).click();
  await page.locator('.er-cue[data-active="true"]').waitFor();
  assert.equal(await page.locator(".er-tail").count(), 0);
  await page.locator(".er-viewport").click({ button: "right" });
  await page.locator(".er-tail").waitFor();
  assert.deepEqual(await counts(page), { tail: 1, spacer: 0, cue: 0, summary: 2, panelInScrollback: 0 });
  assert.match(
    (await page.locator('.er-packet[data-packet="story"]').last().textContent()) ?? "",
    /阿米娅：「(博士，今天的日程|外勤干员们|虽然偶尔)/,
  );
  assert.match((await page.locator('.er-packet[data-packet="summary"]').nth(1).textContent()) ?? "", /1 → 2/);

  const third = await talk(page, 2, 2);
  assert.match(third.story, /【干员事件】阿米娅的咖啡/);
  assert.match(third.summary, /2 → 3/);
  assert.equal(await badge.textContent(), "好感度 3");
  await assertRoundBoundaries(page, [2, 1, 1, 2, 3]);
  assert.equal(await page.locator(".er-clock").textContent(), "第1天 00:40");
  await checkLayout(page);

  await page.reload({ waitUntil: "networkidle" });
  await page.locator('.er-packet[data-packet="summary"]').nth(2).waitFor();
  await page.locator(".er-tail").waitFor();
  assert.equal(await page.locator('.er-packet[data-packet="story"]').count(), 6);
  assert.deepEqual(await counts(page), { tail: 1, spacer: 0, cue: 0, summary: 3, panelInScrollback: 0 });
  assert.equal(await badge.textContent(), "好感度 3");
  await assertRoundBoundaries(page, [2, 1, 1, 2, 3]);

  const mobile = watch(
    await (
      await browser.newContext({
        viewport: { width: 390, height: 844 },
        deviceScaleFactor: 2,
        colorScheme: "dark",
        hasTouch: true,
      })
    ).newPage(),
  );
  await mobile.goto(running.url, { waitUntil: "networkidle" });
  await mobile.locator('.er-packet[data-packet="summary"]').nth(2).waitFor();
  await talk(mobile, 3);
  assert.equal(await mobile.locator('[data-actor="amiya"] .er-favorability-badge').textContent(), "好感度 4");
  const mobileShell = await mobile.evaluate(() => ({
    focused: document.activeElement === document.querySelector(".er-input"),
    lefts: Array.from(document.querySelectorAll(".er-choice")).map((b) => Math.round(b.getBoundingClientRect().left)),
    widths: Array.from(document.querySelectorAll(".er-choice")).map((b) => b.getBoundingClientRect().width),
  }));
  assert.equal(mobileShell.focused, false);
  assert.equal(new Set(mobileShell.lefts).size, 1);
  assert.ok(mobileShell.widths.every((w) => w > 300));
  await checkLayout(mobile);

  await mobile.setViewportSize({ width: 320, height: 110 });
  await mobile.getByRole("button", { name: "与阿米娅交谈" }).click();
  await mobile.locator('.er-cue[data-active="true"]').waitFor();
  const page1 = await geometry(mobile);
  assert.ok(page1.unread !== null && page1.unread.height > page1.vh);
  assert.ok(Math.abs(page1.unread.top - page1.vpTop) <= 2);
  await mobile.locator(".er-viewport").click({ position: { x: 8, y: 8 } });
  const page2 = await geometry(mobile);
  const stride = Math.min(Math.floor(page1.vh * 0.85), page1.maxScroll - page1.scrollTop);
  assert.ok(Math.abs(page2.scrollTop - page1.scrollTop - stride) <= 3, `stride ${page2.scrollTop - page1.scrollTop}`);
  assert.deepEqual(await counts(mobile), { tail: 0, spacer: 1, cue: 1, summary: 4, panelInScrollback: 0 });
  await mobile.locator(".er-viewport").click({ position: { x: 8, y: 8 }, button: "right" });
  await mobile.locator(".er-tail").waitFor();
  await mobile.setViewportSize({ width: 390, height: 844 });
  assert.equal(await mobile.locator('[data-actor="amiya"] .er-favorability-badge').textContent(), "好感度 5");
  await checkLayout(mobile);

  assert.deepEqual(consoleErrors, ["Failed to load resource: the server responded with a status of 409 (Conflict)"]);
  assert.deepEqual(pageErrors, []);
});
