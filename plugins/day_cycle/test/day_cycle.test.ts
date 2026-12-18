import assert from "node:assert/strict";
import test from "node:test";
import { assemble } from "@erark/base";
import { createSession } from "@erark/session";
import { DAY_CLOCK_VIEW, dayCyclePlugin, formatDayClock, getDayClock } from "../index.ts";

test("the day starts at 07:00 and the calendar rolls over at midnight", () => {
  for (const [elapsed, label] of [
    [0, "第1天 07:00 · 清晨"],
    [119, "第1天 08:59 · 清晨"],
    [120, "第1天 09:00 · 上午"],
    [299, "第1天 11:59 · 上午"],
    [300, "第1天 12:00 · 下午"],
    [659, "第1天 17:59 · 下午"],
    [660, "第1天 18:00 · 傍晚"],
    [839, "第1天 20:59 · 傍晚"],
    [840, "第1天 21:00 · 夜晚"],
    [1019, "第1天 23:59 · 夜晚"],
    [1020, "第2天 00:00 · 深夜"],
    [1379, "第2天 05:59 · 深夜"],
    [1380, "第2天 06:00 · 清晨"],
    [1440, "第2天 07:00 · 清晨"],
  ] as const) {
    assert.equal(formatDayClock(getDayClock(elapsed)), label);
  }
});

test("waiting five minutes or an hour works without other plugins", () => {
  const session = createSession({ assembly: assemble([dayCyclePlugin]) });
  assert.deepEqual(session.snapshot.choices, [
    { id: "day_cycle.wait", label: "等待五分钟" },
    { id: "day_cycle.wait_1_hour", label: "等待一个小时" },
  ]);
  for (const [choice, now] of [
    ["day_cycle.wait", 5],
    ["day_cycle.wait_1_hour", 65],
  ] as const) {
    const { frame } = session.handle({ t: "act", choice, rev: session.snapshot.rev });
    assert.equal(frame.snapshot.now, now);
    assert.deepEqual(frame.snapshot.views[DAY_CLOCK_VIEW.id], { day: 1, minuteOfDay: 420 + now, period: "清晨" });
    assert.deepEqual(frame.packets, [
      {
        kind: "story",
        facts: { now, actor: "player", action: "day_cycle.wait" },
        notice: [{ kind: "text", text: "你在原地消磨了一会儿时间。" }],
      },
    ]);
  }
});
