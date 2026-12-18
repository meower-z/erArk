import assert from "node:assert/strict";
import { createServer } from "node:http";
import test from "node:test";
import { assemble, contribute, definePlugin, definePoint } from "@erark/base";
import type { Frame, StoryPacket, SummaryPacket } from "@erark/protocol";
import {
  applyFrame,
  applyPacketTurns,
  createRpcTransport,
  formatGameTime,
  type RpcTransport,
  selectEnabledPlugins,
  shouldReplayActFrame,
} from "../src/rpc.ts";

const story1: StoryPacket = {
  kind: "story",
  facts: { now: 5, actor: "p1", action: "demo.step" },
  notice: [{ kind: "text", text: "步入新区域。" }],
  story: [{ kind: "speech", speaker: "甲", text: "你好。" }],
};

const summary1: SummaryPacket = {
  kind: "summary",
  now: 5,
  deltas: [{ target: "a1", targetName: "甲", stat: "s1", label: "指标", before: 0, after: 1, delta: 1 }],
};

const story2: StoryPacket = {
  kind: "story",
  facts: { now: 15, actor: "p1", action: "demo.next" },
  story: [{ kind: "text", text: "时间向前推移。" }],
};

function makeFrame(partial: Partial<Frame> = {}): Frame {
  return {
    enabledPlugins: [],
    snapshot: { rev: 1, now: 5, views: {}, choices: [] },
    packets: [],
    offset: 0,
    ...partial,
  };
}

test("applyFrame replays full history at offset 0 and appends idempotently at positive offsets", () => {
  const initial = applyFrame([], makeFrame({ offset: 0, packets: [story1, summary1] }));
  assert.deepEqual(initial, [story1, summary1]);

  const appended = applyFrame(initial, makeFrame({ offset: 2, packets: [story2] }));
  assert.deepEqual(appended, [story1, summary1, story2]);

  const idempotent = applyFrame(appended, makeFrame({ offset: 2, packets: [story2] }));
  assert.deepEqual(idempotent, [story1, summary1, story2]);

  const resynced = applyFrame(appended, makeFrame({ offset: 0, packets: [story2] }));
  assert.deepEqual(resynced, [story2]);

  const turns0 = applyPacketTurns([], makeFrame({ offset: 0, packets: [story1, summary1], packetTurns: [1, 1] }));
  assert.deepEqual(turns0, [1, 1]);
  const turns1 = applyPacketTurns(turns0, makeFrame({ offset: 2, packets: [story2], packetTurns: [2] }));
  assert.deepEqual(turns1, [1, 1, 2]);
  const turnsOverlap = applyPacketTurns(
    turns1,
    makeFrame({ offset: 1, packets: [summary1, story2], packetTurns: [1, 3] }),
  );
  assert.deepEqual(turnsOverlap, [1, 1, 3]);
  const turnsOmitted = applyPacketTurns(turns1, makeFrame({ offset: 0, packets: [story1, story2] }));
  assert.deepEqual(turnsOmitted, [undefined, undefined]);
});

test("createRpcTransport handles 200 frames, 409 resync frames, and throws on unexpected status or invalid payloads", async () => {
  const received: unknown[] = [];
  let mode: "ok" | "conflict" | "created" | "error" | "bad_json" | "bad_turns" = "ok";

  const server = createServer(async (req, res) => {
    const chunks: Buffer[] = [];
    for await (const chunk of req) {
      chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
    }
    received.push(JSON.parse(Buffer.concat(chunks).toString("utf8")));

    if (mode === "ok") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify(makeFrame({ packets: [story1], packetTurns: [1], offset: 0 })));
      return;
    }
    if (mode === "conflict") {
      res.writeHead(409, { "content-type": "application/json" });
      res.end(
        JSON.stringify(
          makeFrame({
            snapshot: { rev: 4, now: 20, views: {}, choices: [] },
            packets: [story1, story2],
            packetTurns: [1, 4],
            offset: 0,
          }),
        ),
      );
      return;
    }
    if (mode === "created") {
      res.writeHead(201, { "content-type": "application/json" });
      res.end(JSON.stringify(makeFrame({ packets: [story1], packetTurns: [1], offset: 0 })));
      return;
    }
    if (mode === "bad_turns") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify(makeFrame({ packets: [story1, story2], packetTurns: [1], offset: 0 })));
      return;
    }
    if (mode === "bad_json") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ invalid: true }));
      return;
    }
    res.writeHead(500, { "content-type": "text/plain" });
    res.end("boom");
  });

  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  assert(address !== null && typeof address !== "string");
  const transport = createRpcTransport(`http://127.0.0.1:${address.port}/rpc`);

  try {
    const r1 = await transport({ t: "hello" });
    assert.equal(r1.status, 200);
    assert.equal(r1.frame.snapshot.rev, 1);
    assert.equal(r1.frame.packets.length, 1);
    assert.equal(shouldReplayActFrame(0, 0, r1), false);

    mode = "conflict";
    const r2 = await transport({ t: "act", rev: 1, choice: "c1" });
    assert.equal(r2.status, 409);
    assert.equal(r2.frame.snapshot.rev, 4);
    assert.equal(r2.frame.packets.length, 2);
    assert.equal(shouldReplayActFrame(0, 3, r2), true);

    mode = "created";
    await assert.rejects(() => transport({ t: "hello" }), /HTTP 201/);

    mode = "error";
    await assert.rejects(() => transport({ t: "act", rev: 4, choice: "c1" }), /HTTP 500/);

    mode = "bad_json";
    await assert.rejects(() => transport({ t: "hello" }), /Invalid frame payload/);

    mode = "bad_turns";
    await assert.rejects(() => transport({ t: "hello" }), /Invalid frame payload/);

    assert.deepEqual(received[0], { t: "hello" });
    assert.deepEqual(received[1], { t: "act", rev: 1, choice: "c1" });
  } finally {
    await new Promise<void>((resolve, reject) => server.close((err) => (err ? reject(err) : resolve())));
  }
});

test("selectEnabledPlugins filters web plugins by enabledPlugins and preserves DAG assembly", () => {
  const SLOT = definePoint<string>("test.slot");
  const base = definePlugin({ id: "core", contributions: [contribute(SLOT, "a", "A")] });
  const addon = definePlugin({ id: "addon", requires: [base], contributions: [contribute(SLOT, "b", "B")] });
  const duplicate = definePlugin({ id: "core" });

  const assembledAll = assemble(selectEnabledPlugins([addon, base], ["core", "backend_only", "addon"]));
  assert.deepEqual(
    assembledAll.entries(SLOT).map(([k, v]) => [k, v]),
    [
      ["a", "A"],
      ["b", "B"],
    ],
  );

  const assembledToggleOff = assemble(selectEnabledPlugins([base, addon], ["core"]));
  assert.deepEqual(
    assembledToggleOff.entries(SLOT).map(([k, v]) => [k, v]),
    [["a", "A"]],
  );

  assert.throws(() => assemble(selectEnabledPlugins([base, duplicate], ["core"])), /Duplicate plugin id/);
  assert.throws(() => assemble(selectEnabledPlugins([base], ["core", "core"])), /Duplicate plugin id/);
});

test("shouldReplayActFrame handles 409 resync from empty history and overlapping offsets", async () => {
  const server = createServer((_req, res) => {
    res.writeHead(409, { "content-type": "application/json" });
    res.end(
      JSON.stringify(makeFrame({ snapshot: { rev: 1, now: 5, views: {}, choices: [] }, packets: [story1], offset: 0 })),
    );
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  assert(address !== null && typeof address !== "string");
  const transport = createRpcTransport(`http://127.0.0.1:${address.port}/rpc`);

  try {
    const conflictFromEmpty = await transport({ t: "act", rev: 0, choice: "c1" });
    assert.equal(conflictFromEmpty.status, 409);
    assert.equal(shouldReplayActFrame(0, 0, conflictFromEmpty), true);
  } finally {
    await new Promise<void>((resolve, reject) => server.close((err) => (err ? reject(err) : resolve())));
  }

  const normalFirst = {
    status: 200 as const,
    frame: makeFrame({ snapshot: { rev: 1, now: 5, views: {}, choices: [] }, packets: [story1], offset: 0 }),
  };
  assert.equal(shouldReplayActFrame(0, 0, normalFirst), false);

  const normalAppend = {
    status: 200 as const,
    frame: makeFrame({
      snapshot: { rev: 2, now: 15, views: {}, choices: [] },
      packets: [story2],
      offset: 2,
    }),
  };
  assert.equal(shouldReplayActFrame(2, 1, normalAppend), false);

  const overlapping = {
    status: 200 as const,
    frame: makeFrame({
      snapshot: { rev: 2, now: 15, views: {}, choices: [] },
      packets: [summary1, story2],
      offset: 1,
    }),
  };
  assert.equal(shouldReplayActFrame(2, 1, overlapping), true);

  const fullOverwrite = {
    status: 200 as const,
    frame: makeFrame({
      snapshot: { rev: 2, now: 15, views: {}, choices: [] },
      packets: [story1, story2],
      offset: 0,
    }),
  };
  assert.equal(shouldReplayActFrame(2, 1, fullOverwrite), true);
});

test("shouldReplayActFrame preserves 409 resync when wrapper transports clone the reply", async () => {
  const server = createServer((_req, res) => {
    res.writeHead(409, { "content-type": "application/json" });
    res.end(
      JSON.stringify(makeFrame({ snapshot: { rev: 1, now: 5, views: {}, choices: [] }, packets: [story1], offset: 0 })),
    );
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  assert(address !== null && typeof address !== "string");
  const baseTransport = createRpcTransport(`http://127.0.0.1:${address.port}/rpc`);
  const structuredCloneTransport: RpcTransport = async (msg) => structuredClone(await baseTransport(msg));
  const spreadCloneTransport: RpcTransport = async (msg) => ({ ...(await baseTransport(msg)) });

  try {
    const deepCloned = await structuredCloneTransport({ t: "act", rev: 0, choice: "c1" });
    assert.equal(shouldReplayActFrame(0, 0, deepCloned), true);

    const shallowCloned = await spreadCloneTransport({ t: "act", rev: 0, choice: "c1" });
    assert.equal(shouldReplayActFrame(0, 0, shallowCloned), true);
  } finally {
    await new Promise<void>((resolve, reject) => server.close((err) => (err ? reject(err) : resolve())));
  }
});

test("formatGameTime formats minutes into day and 24-hour clock", () => {
  assert.equal(formatGameTime(0), "第1天 00:00");
  assert.equal(formatGameTime(20), "第1天 00:20");
  assert.equal(formatGameTime(1440), "第2天 00:00");
  assert.equal(formatGameTime(1505), "第2天 01:05");
  assert.equal(formatGameTime(-10), "第1天 00:00");
});

test("RPC rejects malformed menu metadata and invalid save slots", async () => {
  const save = { id: "auto", kind: "auto", savedAt: "2026-01-01T12:00:00.000Z", summary: "博士宿舍", now: 0 };
  const invalidSlots = [
    null,
    { ...save, id: "slot-7", kind: "manual" },
    { ...save, kind: "manual" },
    { ...save, savedAt: "yesterday" },
    { ...save, summary: 1 },
    { ...save, now: -1 },
  ];
  for (const fields of [
    { screen: "unknown" },
    { canResume: "false" },
    { error: 409 },
    { saves: {} },
    ...invalidSlots.map((slot) => ({ saves: [slot] })),
  ]) {
    const body = encodeURIComponent(JSON.stringify({ ...makeFrame(), ...fields }));
    const send = createRpcTransport(`data:application/json,${body}`);
    await assert.rejects(() => send({ t: "hello" }), /Invalid frame payload/);
  }
});
