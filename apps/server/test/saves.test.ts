import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";
import test, { type TestContext } from "node:test";
import type { Frame, SaveSlot } from "@erark/protocol";
import { createFileSlotStorage } from "../src/saves.ts";

function tempRoot(t: TestContext) {
  const root = mkdtempSync(join(tmpdir(), "erark-saves-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  return root;
}

test("slot storage atomically replaces opaque text and only reads regular files", (t) => {
  const root = tempRoot(t);
  const dir = join(root, "slots");
  const storage = createFileSlotStorage(dir);
  assert.equal(storage.read("slot-1"), null);
  assert.equal(storage.delete("slot-1"), false);
  for (const input of ["../slot-1", "slot-7", "slot-1/other", "/absolute"]) {
    const invalid = input as SaveSlot;
    assert.throws(() => storage.read(invalid), RangeError);
    assert.throws(() => storage.write(invalid, ""), RangeError);
    assert.throws(() => storage.delete(invalid), RangeError);
  }
  assert.equal(existsSync(dir), false);
  storage.write("slot-1", "plain text");
  assert.equal(storage.read("slot-1"), "plain text");
  storage.write("slot-1", "替换\n");
  assert.equal(storage.read("slot-1"), "替换\n");
  const [file] = readdirSync(dir);
  assert.ok(file);
  assert.equal(storage.delete("slot-1"), true);
  const outside = join(root, "outside");
  writeFileSync(outside, "original");
  const target = join(dir, file);
  symlinkSync(outside, target);
  assert.equal(storage.read("slot-1"), null);
  storage.write("slot-1", "save");
  assert.equal(readFileSync(outside, "utf8"), "original");
  assert.equal(storage.read("slot-1"), "save");
  storage.delete("slot-1");
  mkdirSync(target);
  assert.equal(storage.read("slot-1"), null);
  assert.throws(() => storage.write("slot-1", "failed"));
  assert.deepEqual(readdirSync(dir), [file]);
});

async function withServer<T>(dir: string, run: (rpc: (msg: unknown, status?: number) => Promise<Frame>) => Promise<T>) {
  const server = spawn(process.execPath, [resolve(import.meta.dirname, "../src/main.ts")], {
    env: { ...process.env, HOST: "127.0.0.1", PORT: "0", ERARK_SAVE_DIR: dir },
    stdio: ["ignore", "pipe", "inherit"],
  });
  const exited = once(server, "exit");
  try {
    const lines = createInterface({ input: server.stdout });
    const line = await lines[Symbol.asyncIterator]().next();
    assert.ok(!line.done);
    const url = /^listening on (http:\/\/127\.0\.0\.1:\d+\/)$/u.exec(line.value)?.[1];
    assert.ok(url);
    return await run(async (msg, status = 200) => {
      const response = await fetch(`${url}rpc`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(msg),
      });
      assert.equal(response.status, status, JSON.stringify(msg));
      return (await response.json()) as Frame;
    });
  } finally {
    server.kill();
    await exited;
  }
}

test("the standalone server restores manual and pre-sleep saves after a process restart", async (t) => {
  const dir = tempRoot(t);
  const before = await withServer(dir, async (rpc) => {
    const hello = await rpc({ t: "hello" });
    assert.equal(hello.screen, "menu");
    assert.deepEqual(hello.saves, []);
    for (const op of ["save", "load", "delete_save"]) {
      await rpc({ t: op, slot: 1 }, 400);
      await rpc({ t: op, slot: "../other" }, 409);
    }
    const start = await rpc({ t: "new_game" });
    const saved = await rpc({ t: "save", slot: "slot-3" });
    const info = saved.saves?.[0];
    assert.ok(info);
    assert.equal(info.id, "slot-3");
    assert.equal(info.kind, "manual");
    assert.equal(info.summary, "博士房间 · 第1天 07:00 · 清晨");
    assert.equal(new Date(info.savedAt).toISOString(), info.savedAt);
    let current = start;
    for (let i = 0; i < 6; i++)
      current = await rpc({ t: "act", rev: current.snapshot.rev, choice: "day_cycle.wait_1_hour" });
    assert.equal(current.snapshot.now, 360);
    assert.deepEqual(current.saves, saved.saves);
    const slept = await rpc({ t: "act", rev: current.snapshot.rev, choice: "stamina.sleep" });
    assert.equal(slept.snapshot.now, 1440);
    assert.deepEqual(
      slept.saves?.map(({ id, kind, now }) => [id, kind, now]),
      [
        ["auto", "auto", 360],
        ["slot-3", "manual", 0],
      ],
    );
    return { start: start.snapshot, bedtime: current.snapshot, saves: slept.saves };
  });

  await withServer(dir, async (rpc) => {
    const hello = await rpc({ t: "hello" });
    assert.equal(hello.screen, "menu");
    assert.equal(hello.canResume, false);
    assert.deepEqual(hello.saves, before.saves);
    const loaded = await rpc({ t: "load", slot: "auto" });
    assert.deepEqual(loaded.snapshot, { ...before.bedtime, rev: 1 });
    assert.equal(loaded.packets.length, 1);
    const paused = await rpc({ t: "open_menu" });
    assert.equal(paused.canResume, true);
    assert.equal(paused.offset, 1);
    const resumed = await rpc({ t: "resume_game" });
    assert.deepEqual(resumed.snapshot, loaded.snapshot);
    assert.equal(resumed.screen, "playing");
    const slept = await rpc({ t: "act", rev: 1, choice: "stamina.sleep" });
    assert.equal(slept.snapshot.now, 1440);
    const manual = await rpc({ t: "load", slot: "slot-3" });
    assert.deepEqual(manual.snapshot, { ...before.start, rev: 3 });
    const removed = await rpc({ t: "delete_save", slot: "slot-3" });
    assert.equal(removed.offset, 1);
    assert.deepEqual(
      removed.saves?.map(({ id }) => id),
      ["auto"],
    );
    await rpc({ t: "delete_save", slot: "slot-3" }, 409);
    const missing = await rpc({ t: "load", slot: "slot-3" }, 409);
    assert.equal(missing.error, "该存档无法读取，当前进度未受影响。");
    assert.deepEqual(missing.snapshot, manual.snapshot);
  });
});
