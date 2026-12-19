import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import type { Page } from "playwright-core";
import { assemble } from "../packages/base/src/index.ts";
import { createSession, type Session } from "../packages/session/src/index.ts";
import { dayCyclePlugin } from "../plugins/day_cycle/index.ts";
import { favorabilityPlugin } from "../plugins/favorability/index.ts";
import { rhodesIslandPlugin } from "../plugins/rhodes_island/index.ts";
import { schedulePlugin } from "../plugins/schedule/index.ts";
import { staminaPlugin } from "../plugins/stamina/index.ts";
import { EMBRACE_ACTION, KISS_ACTION, talkPlugin } from "../plugins/talk/index.ts";
import { relationChoiceId } from "../plugins/talk/shared.ts";
import {
  DOOR_VIEW,
  type DoorView,
  LOCK_DOOR_ACTION,
  SCENE_VIEW,
  type SceneView,
  worldPlugin,
} from "../plugins/world/index.ts";
import { waitMinutes } from "./daily-actions.ts";
import { choose, openGame, travel } from "./daily-game.ts";

async function checkLayout(page: Page) {
  const metrics = await page.evaluate(() => ({
    overflow: document.documentElement.scrollWidth > window.innerWidth,
    minFont: Math.min(
      ...Array.from(document.querySelectorAll("body *"))
        .filter((el) => el.textContent?.trim())
        .map((el) => Number.parseFloat(getComputedStyle(el).fontSize)),
    ),
    minBtn: Math.min(
      ...Array.from(document.querySelectorAll<HTMLButtonElement>(".er-choice"))
        .filter((el) => el.offsetParent !== null)
        .map((el) => el.getBoundingClientRect().height),
    ),
  }));
  assert.equal(metrics.overflow, false);
  assert.ok(metrics.minFont >= 14, `minFont ${metrics.minFont} < 14`);
  assert.ok(metrics.minBtn >= 44, `minBtn ${metrics.minBtn} < 44`);
}

function step(session: Session, choice: string) {
  const res = session.handle({ t: "act", rev: session.snapshot.rev, choice });
  assert.equal(res.status, 200, `choice ${choice}`);
  return res;
}

test("locking a room in Rhodes Island never blocks departure on refusal or bypasses consent", () => {
  const assembly = assemble([
    worldPlugin,
    dayCyclePlugin,
    favorabilityPlugin,
    staminaPlugin,
    schedulePlugin,
    talkPlugin,
    rhodesIslandPlugin,
  ]);
  const session = createSession({ assembly });

  step(session, "world.move.corridor");
  step(session, "world.move.office");
  for (let i = 0; i < 6; i++) step(session, "talk.talk.kaltsit");
  for (let i = 0; i < 9; i++) step(session, "day_cycle.wait");
  const before = session.snapshot.views[SCENE_VIEW.id] as SceneView;
  assert.equal(
    before.characters.some((c) => c.id === "amiya"),
    true,
  );
  assert.equal(
    before.characters.some((c) => c.id === "kaltsit"),
    true,
  );

  step(session, LOCK_DOOR_ACTION);
  assert.equal((session.snapshot.views[DOOR_VIEW.id] as DoorView).state, "room");
  assert.equal(
    session.snapshot.choices.some((c) => c.id === relationChoiceId(EMBRACE_ACTION, "amiya")),
    false,
  );
  assert.equal(
    session.snapshot.choices.some((c) => c.id === relationChoiceId(KISS_ACTION, "amiya")),
    false,
  );

  // Attempting embrace on Kal'tsit with Amiya present triggers refusal + leave; the lock must not trap her
  step(session, relationChoiceId(EMBRACE_ACTION, "kaltsit"));
  const after = session.snapshot.views[SCENE_VIEW.id] as SceneView;
  assert.equal(
    after.characters.some((c) => c.id === "kaltsit"),
    false,
  );
  assert.equal((session.snapshot.views[DOOR_VIEW.id] as DoorView).state, "open");
  session.verifyIndexes();
});

test("inner lock, unlock, double-click safety, cubicle distinction, re-entry, and schedule blocking work end-to-end", async (t) => {
  const saveDir = await mkdtemp(join(tmpdir(), "erark-doors-"));
  t.after(() => rm(saveDir, { recursive: true, force: true }));
  const page = await openGame(t, { saveDir });
  await page.setViewportSize({ width: 1280, height: 800 });

  const commands = page.getByRole("region", { name: "可执行指令" });
  const scene = page.locator(".er-scene");
  assert.equal(await scene.getAttribute("data-room"), "dorm");
  assert.equal(await scene.getAttribute("data-door"), "open");

  // Double-clicking 锁上门内侧锁 locks once and keeps the button disabled in place until result is dismissed
  const lockBtn = commands.getByRole("button", { name: "锁上门内侧锁", exact: true });
  const lockSlot = await lockBtn.boundingBox();
  assert.ok(lockSlot);
  const revBeforeLock = Number(await page.locator(".er-tail").getAttribute("data-rev"));
  await page.mouse.dblclick(lockSlot.x + lockSlot.width / 2, lockSlot.y + lockSlot.height / 2, { delay: 90 });
  await page.locator(".er-choice:enabled").first().waitFor();
  assert.equal(await page.locator(".er-tail").getAttribute("data-rev"), String(revBeforeLock + 1));
  assert.equal(await scene.getAttribute("data-door"), "room");
  assert.ok(await lockBtn.isDisabled());
  assert.deepEqual(await lockBtn.boundingBox(), lockSlot);
  assert.match(await page.getByRole("log").innerText(), /你锁上了博士房间的内侧门锁。/);

  await page.getByRole("log").click();
  const unlockBtn = commands.getByRole("button", { name: "解开门内侧锁", exact: true });
  assert.equal(await unlockBtn.count(), 1);
  assert.equal(await lockBtn.count(), 0);
  assert.deepEqual(await unlockBtn.boundingBox(), lockSlot);

  // Double-clicking 解开门内侧锁 unlocks once and holds slot stable
  const revBeforeUnlock = Number(await page.locator(".er-tail").getAttribute("data-rev"));
  await page.mouse.dblclick(lockSlot.x + lockSlot.width / 2, lockSlot.y + lockSlot.height / 2, { delay: 90 });
  await page.locator(".er-choice:enabled").first().waitFor();
  assert.equal(await page.locator(".er-tail").getAttribute("data-rev"), String(revBeforeUnlock + 1));
  assert.equal(await scene.getAttribute("data-door"), "open");
  assert.ok(await unlockBtn.isDisabled());
  assert.match(await page.getByRole("log").innerText(), /你解开了博士房间的内侧门锁。/);
  await page.getByRole("log").click();
  assert.equal(await lockBtn.count(), 1);

  // Lock dorm, leave to corridor (door: "none"), and re-enter dorm unlocked
  await choose(page, "锁上门内侧锁");
  assert.equal(await scene.getAttribute("data-door"), "room");
  await choose(page, "前往走廊");
  assert.equal(await scene.getAttribute("data-room"), "corridor");
  assert.equal(await scene.getAttribute("data-door"), "open");
  assert.equal(await lockBtn.count(), 0);
  assert.equal(await unlockBtn.count(), 0);
  await choose(page, "前往博士房间");
  assert.equal(await scene.getAttribute("data-room"), "dorm");
  assert.equal(await scene.getAttribute("data-door"), "open");
  assert.equal(await lockBtn.count(), 1);

  // Visit a cubicle room (休息室, Close_Type=2): must NOT show whole-room lock/unlock commands
  await travel(page, "休息室");
  assert.equal(await scene.getAttribute("data-room"), "lounge");
  assert.equal(await scene.getAttribute("data-door"), "open");
  assert.equal(await lockBtn.count(), 0);
  assert.equal(await unlockBtn.count(), 0);

  // Go to office before Amiya's 08:30 shift, lock the door, and confirm Amiya waits in corridor
  await choose(page, "前往博士办公室");
  await waitMinutes(page, 60); // ~08:10
  await choose(page, "锁上门内侧锁");
  assert.equal(await scene.getAttribute("data-door"), "room");

  // Save locked state, unlock, reload, and confirm lock persists across save/load
  const dialog = page.getByRole("dialog");
  await page.getByRole("button", { name: "存档", exact: true }).click();
  await dialog.getByRole("listitem").filter({ hasText: "存档 1" }).getByRole("button", { name: "保存" }).click();
  await dialog.getByText("已保存至存档 1。").waitFor();
  await page.keyboard.press("Escape");

  await page.getByRole("log").click();
  await choose(page, "解开门内侧锁");
  assert.equal(await scene.getAttribute("data-door"), "open");

  await page.getByRole("button", { name: "读档", exact: true }).click();
  await dialog.getByRole("listitem").filter({ hasText: "存档 1" }).getByRole("button", { name: "读取" }).click();
  await dialog.waitFor({ state: "hidden" });
  assert.equal(await scene.getAttribute("data-room"), "office");
  assert.equal(await scene.getAttribute("data-door"), "room");
  assert.equal(await unlockBtn.count(), 1);

  // Wait past 08:45 while office is locked: Amiya should stay outside in corridor
  await waitMinutes(page, 40); // ~08:50
  const portraits = page.getByRole("region", { name: "同房角色" });
  assert.equal(await portraits.getByRole("button", { name: "阿米娅" }).count(), 0);
  assert.equal(await portraits.getByRole("button", { name: "凯尔希" }).count(), 1);
  await page.getByRole("button", { name: "干员位置一览", exact: true }).click();
  const roster = page.getByRole("dialog", { name: "干员位置一览" });
  assert.match(await roster.locator('[data-actor="amiya"]').innerText(), /走廊/);
  await page.keyboard.press("Escape");

  // Wait past 09:00: Kal'tsit leaves locked office freely, unlocking it so Amiya enters
  await waitMinutes(page, 15); // ~09:05
  assert.equal(await portraits.getByRole("button", { name: "凯尔希" }).count(), 0);
  assert.equal(await portraits.getByRole("button", { name: "阿米娅" }).count(), 1);
  assert.equal(await scene.getAttribute("data-door"), "open");

  await checkLayout(page);
  await page.setViewportSize({ width: 320, height: 568 });
  await checkLayout(page);
});
