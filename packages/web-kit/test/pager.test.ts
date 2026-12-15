import assert from "node:assert/strict";
import test from "node:test";
import type { StoryPacket, SummaryPacket } from "@erark/protocol";
import {
  createInputHistory,
  createPagerState,
  INPUT_HISTORY_LIMIT,
  newerInput,
  nextMergeCandidate,
  olderInput,
  packetBeat,
  pageBudget,
  proceedPager,
  receiveTurn,
  reconcilePager,
  rememberInput,
  replayPager,
  shouldPinTop,
  skipPager,
  summaryRoom,
} from "../src/pager.ts";

function makeNotice(text: string): StoryPacket {
  return {
    kind: "story",
    facts: { now: 5, actor: "p1", action: "demo.notice" },
    notice: [{ kind: "text", text }],
  };
}

function makeStory(text: string, noticeText?: string): StoryPacket {
  return {
    kind: "story",
    facts: { now: 10, actor: "p1", action: "demo.story" },
    ...(noticeText === undefined ? {} : { notice: [{ kind: "text", text: noticeText }] }),
    story: [{ kind: "text", text }],
  };
}

function makeSummary(delta: number, stat = "s1"): SummaryPacket {
  return {
    kind: "summary",
    now: 10,
    deltas: [{ target: "a1", targetName: "甲", stat, label: "指标", before: 0, after: delta, delta }],
  };
}

test("packetBeat classifies notice, story, summary, and blank packets", () => {
  assert.equal(packetBeat(makeNotice("提示")), "notice");
  assert.equal(packetBeat(makeStory("剧情")), "story");
  assert.equal(packetBeat(makeStory("剧情", "提示")), "story");
  assert.equal(packetBeat(makeSummary(1)), "summary");
  assert.equal(
    packetBeat({ kind: "story", facts: { now: 0, actor: "p1", action: "a" }, notice: [{ kind: "text", text: "  " }] }),
    null,
  );
  assert.equal(packetBeat({ kind: "summary", now: 0, deltas: [] }), null);
});

test("replayPager confirms history immediately and opens tail panel with zero pauses", () => {
  const empty = replayPager([]);
  assert.equal(empty.slot, "panel");
  assert.equal(empty.paused, false);
  assert.equal(empty.historyRounds.length, 0);

  const replayed = replayPager([makeStory("旧剧情"), makeSummary(1)]);
  assert.equal(replayed.slot, "panel");
  assert.equal(replayed.paused, false);
  assert.equal(replayed.historyRounds.length, 1);
  assert.equal(replayed.historyRounds[0]?.length, 2);

  const s1 = makeStory("第一回合");
  const d1 = makeSummary(1);
  const n2 = makeNotice("移动到走廊");
  const n3 = makeNotice("回到办公室");
  const blank: SummaryPacket = { kind: "summary", now: 12, deltas: [] };
  const s4 = makeStory("第四回合");
  const d4 = makeSummary(2);
  const grouped = replayPager([s1, d1, n2, n3, blank, s4, d4], [1, 1, 2, 3, 3, 4, 4]);
  assert.equal(grouped.slot, "panel");
  assert.equal(grouped.paused, false);
  assert.deepEqual(grouped.historyRounds, [[s1, d1], [n2], [n3], [s4, d4]]);
});

test("story and summary pause separately with idle slot on empty history and spacer on non-empty history", () => {
  let state = replayPager([]);
  const story1 = makeStory("第一段剧情", "触发事件");
  const summary1 = makeSummary(1);

  state = receiveTurn(state, [story1, summary1]);
  assert.equal(state.slot, "idle");
  assert.equal(state.paused, true);
  assert.equal(state.settling, false);
  assert.deepEqual(state.activePackets, [story1]);
  assert.deepEqual(state.pendingPackets, [summary1]);

  state = proceedPager(state, 500, 120);
  assert.equal(state.slot, "idle");
  assert.equal(state.paused, true);
  assert.equal(state.unreadIndex, 1);
  assert.deepEqual(state.activePackets, [story1, summary1]);

  state = proceedPager(state, 500, 60);
  assert.equal(state.slot, "panel");
  assert.equal(state.paused, false);
  assert.equal(state.historyRounds.length, 1);
  assert.equal(state.activePackets.length, 0);

  const silent = receiveTurn(state, []);
  assert.equal(silent.slot, "panel");
  assert.equal(silent.paused, false);

  const story2 = makeStory("第二段剧情");
  state = receiveTurn(state, [story2]);
  assert.equal(state.slot, "spacer");
  assert.equal(state.paused, true);
  assert.equal(state.historyRounds.length, 1);

  state = proceedPager(state, 500, 100);
  assert.equal(state.slot, "panel");
  assert.equal(state.paused, false);
  assert.equal(state.historyRounds.length, 2);
});

test("pure notices merge up to 0.85h and pause before story or overflow", () => {
  const n1 = makeNotice("提示一");
  const n2 = makeNotice("提示二");
  const n3 = makeNotice("提示三");
  const s1 = makeStory("剧情");

  assert.equal(pageBudget(500), 425);
  let state = receiveTurn(replayPager([]), [n1, n2, n3, s1]);
  assert.equal(state.settling, true);
  assert.equal(nextMergeCandidate(state), n2);

  state = reconcilePager(state, { viewportHeight: 500, unreadHeight: 150, nextPacketHeight: 180 });
  assert.equal(state.activePackets.length, 2);
  assert.equal(state.settling, true);
  assert.equal(nextMergeCandidate(state), n3);

  state = reconcilePager(state, { viewportHeight: 500, unreadHeight: 330, nextPacketHeight: 150 });
  assert.equal(state.activePackets.length, 2);
  assert.equal(state.settling, false);
  assert.equal(state.paused, true);

  state = proceedPager(state, 500, 330);
  assert.equal(state.activePackets.length, 3);
  assert.equal(state.unreadIndex, 2);
  assert.equal(state.paused, true);
  assert.equal(state.settling, false);

  state = proceedPager(state, 500, 150);
  assert.equal(state.activePackets.length, 4);
  assert.equal(state.activeBeat, "story");
  assert.equal(state.paused, true);

  state = proceedPager(state, 500, 100);
  assert.equal(state.slot, "panel");
  assert.equal(state.paused, false);
});

test("adjacent summaries merge while unread < 0.40h and projected <= 0.85h", () => {
  const s1 = makeSummary(1, "a");
  const s2 = makeSummary(2, "b");
  const s3 = makeSummary(3, "c");

  assert.equal(summaryRoom(500), 200);
  let state = receiveTurn(replayPager([]), [s1, s2, s3]);
  assert.equal(state.settling, true);

  state = reconcilePager(state, { viewportHeight: 500, unreadHeight: 100, nextPacketHeight: 120 });
  assert.equal(state.activePackets.length, 2);
  assert.equal(state.settling, true);

  state = reconcilePager(state, { viewportHeight: 500, unreadHeight: 220, nextPacketHeight: 80 });
  assert.equal(state.activePackets.length, 2);
  assert.equal(state.paused, true);
  assert.equal(state.settling, false);

  state = proceedPager(state, 500, 220);
  assert.equal(state.activePackets.length, 3);
  assert.equal(state.unreadIndex, 2);
  assert.equal(state.paused, true);
});

test("long unread content paginates with 0.85h stride until remainder fits viewport", () => {
  const longStory = makeStory("超长文本");
  const summary = makeSummary(1);
  let state = receiveTurn(replayPager([]), [longStory, summary]);

  assert.equal(state.pageOffset, 0);
  assert.equal(shouldPinTop(500, 1100, state.pageOffset), true);

  state = proceedPager(state, 500, 1100);
  assert.equal(state.pageOffset, 425);
  assert.equal(state.paused, true);
  assert.equal(state.activePackets.length, 1);
  assert.equal(shouldPinTop(500, 1100, state.pageOffset), true);

  state = proceedPager(state, 500, 1100);
  assert.equal(state.pageOffset, 850);
  assert.equal(state.paused, true);
  assert.equal(state.activePackets.length, 1);
  assert.equal(shouldPinTop(500, 1100, state.pageOffset), false);

  state = proceedPager(state, 500, 1100);
  assert.equal(state.pageOffset, 0);
  assert.equal(state.activePackets.length, 2);
  assert.equal(state.unreadIndex, 1);
  assert.equal(state.activeBeat, "summary");
  assert.equal(state.paused, true);
});

test("skipPager flushes remaining turn packets into history and restores tail panel", () => {
  const initial = replayPager([makeStory("历史")]);
  let state = receiveTurn(initial, [makeStory("新剧情"), makeSummary(2)]);
  assert.equal(state.slot, "spacer");
  assert.equal(state.pendingPackets.length, 1);

  state = skipPager(state);
  assert.equal(state.slot, "panel");
  assert.equal(state.paused, false);
  assert.equal(state.activePackets.length, 0);
  assert.equal(state.pendingPackets.length, 0);
  assert.equal(state.historyRounds.length, 2);
  assert.equal(state.historyRounds[1]?.length, 2);

  assert.equal(createPagerState().slot, "idle");
});

test("input history navigates older/newer skipping consecutive duplicates and restoring draft", () => {
  let hist = createInputHistory();
  hist = rememberInput(hist, "0");
  hist = rememberInput(hist, "1");
  hist = rememberInput(hist, "1");

  let step = olderInput(hist, "draft");
  hist = step.state;
  assert.equal(step.text, "1");

  step = olderInput(hist, "1");
  hist = step.state;
  assert.equal(step.text, "0");

  step = olderInput(hist, "0");
  hist = step.state;
  assert.equal(step.text, null);

  step = newerInput(hist);
  hist = step.state;
  assert.equal(step.text, "1");

  step = newerInput(hist);
  hist = step.state;
  assert.equal(step.text, "draft");
  assert.equal(hist.browsing, false);

  for (let i = 0; i < INPUT_HISTORY_LIMIT + 5; i += 1) {
    hist = rememberInput(hist, String(i));
  }
  assert.equal(hist.entries.length, INPUT_HISTORY_LIMIT);
});
