import assert from "node:assert/strict";
import type { Page } from "playwright-core";
import type { Frame } from "../packages/protocol/src/index.ts";
import type { NpcActivityView } from "../plugins/schedule/shared.ts";
import type { StaminaView } from "../plugins/stamina/shared.ts";
import { choose } from "./daily-game.ts";

export async function waitMinutes(page: Page, minutes: number) {
  assert.equal(minutes % 5, 0);
  await choose(page, "等待一个小时", Math.floor(minutes / 60));
  await choose(page, "等待五分钟", (minutes % 60) / 5);
}

export async function dailyStatus(page: Page) {
  const response = await page.request.post(new URL("rpc", page.url()).href, { data: { t: "hello" } });
  assert.equal(response.status(), 200);
  const { snapshot } = (await response.json()) as Frame;
  return {
    activity: snapshot.views["schedule.activity"] as NpcActivityView | undefined,
    stamina: snapshot.views["stamina.status"] as StaminaView,
  };
}
