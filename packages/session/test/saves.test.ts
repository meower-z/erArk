import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { entityField } from "@erark/kernel";
import type { ClientMsg, SaveSlot } from "@erark/protocol";
import {
  ACTIONS,
  AUTOSAVE_BEFORE,
  createSession,
  FIELDS,
  INSTRUCTIONS,
  NARRATE,
  NEW_GAME,
  SAVE_SUMMARY,
  type SlotStorage,
  STATS,
  VIEWS,
} from "@erark/session";

function fixture() {
  const files = new Map<SaveSlot, string>();
  const storage: SlotStorage = {
    read: (id) => files.get(id) ?? null,
    write: (id, content) => files.set(id, content),
    delete: (id) => files.delete(id),
  };
  const setup: unknown[] = [];
  const assembly = assemble([
    definePlugin({
      id: "demo",
      contributions: [
        contribute(NEW_GAME, "demo.init", (w, startup) => {
          setup.push(startup);
          w.addActor("npc");
        }),
        contribute(ACTIONS, "demo.step", { duration: () => 5, end: () => {} }),
        contribute(AUTOSAVE_BEFORE, "demo.step", "demo.step"),
        contribute(INSTRUCTIONS, "demo.choices", (r) => [{ id: String(r.clock), label: "Step", action: "demo.step" }]),
        contribute(NARRATE, "demo.step", (r) => ({
          kind: "story",
          facts: { now: r.clock, actor: r.playerId, action: "demo.step" },
          notice: [{ kind: "text", text: "Done." }],
        })),
        contribute(VIEWS, "demo.time", (r) => r.clock),
        contribute(SAVE_SUMMARY, "demo.time", (r, startup) => (startup === assembly ? String(r.clock) : null)),
      ],
    }),
  ]);
  return { files, storage, assembly, setup };
}

test("menu, saves and resume preserve turns until load or new game replaces the history", () => {
  const { storage, assembly, setup } = fixture();
  const session = createSession({ assembly, saveStorage: storage, playerId: "doctor" });
  const send = (msg: ClientMsg, status = 200) => {
    const result = session.handle(msg);
    assert.equal(result.status, status);
    return result.frame;
  };
  const title = send({ t: "hello" });
  assert.equal(title.screen, "menu");
  assert.equal(title.canResume, false);
  assert.deepEqual(title.saves, []);
  send({ t: "resume_game" }, 409);
  send({ t: "save", slot: "slot-1" }, 409);
  send({ t: "act", rev: 0, choice: "0" }, 409);
  const start = send({ t: "new_game" });
  assert.equal(start.screen, "playing");
  assert.equal(start.snapshot.rev, 1);
  assert.deepEqual(start.packets, []);
  send({ t: "save", slot: "auto" }, 409);
  send({ t: "save", slot: "slot-7" }, 409);
  send({ t: "act", rev: 1, choice: "0" });
  const saved = send({ t: "save", slot: "slot-6" });
  assert.equal(saved.offset, 1);
  assert.deepEqual(saved.packets, []);
  assert.deepEqual(saved.packetTurns, []);
  const paused = send({ t: "open_menu" });
  assert.equal(paused.screen, "menu");
  assert.equal(paused.canResume, true);
  assert.equal(paused.offset, 1);
  assert.deepEqual(paused.packets, []);
  send({ t: "save", slot: "slot-1" }, 409);
  const rejected = send({ t: "act", rev: 2, choice: "5" }, 409);
  assert.equal(rejected.offset, 0);
  assert.equal(rejected.packets.length, 1);
  const resumed = send({ t: "resume_game" });
  assert.equal(resumed.screen, "playing");
  assert.equal(resumed.canResume, false);
  assert.equal(resumed.offset, 1);
  assert.deepEqual(resumed.packets, []);
  send({ t: "act", rev: 2, choice: "5" });
  const latest = send({ t: "save", slot: "slot-1" });
  assert.deepEqual(
    latest.saves?.map(({ id, now, summary }) => [id, now, summary]),
    [
      ["auto", 5, "5"],
      ["slot-1", 10, "10"],
      ["slot-6", 5, "5"],
    ],
  );
  send({ t: "open_menu" });
  const loaded = send({ t: "load", slot: "slot-6" });
  assert.equal(loaded.screen, "playing");
  assert.equal(loaded.offset, 0);
  assert.deepEqual(loaded.snapshot, { ...saved.snapshot, rev: 4 });
  assert.deepEqual(loaded.packetTurns, [4]);
  assert.deepEqual(loaded.packets, [
    {
      kind: "story",
      facts: { now: 5, actor: "doctor", action: "session.load" },
      notice: [{ kind: "text", text: "已读取存档（5）。" }],
    },
  ]);
  assert.deepEqual(send({ t: "hello" }), loaded);
  send({ t: "act", rev: 2, choice: "5" }, 409);
  send({ t: "act", rev: 4, choice: "5" });
  const fresh = send({ t: "new_game" });
  assert.equal(fresh.offset, 0);
  assert.deepEqual(fresh.packets, []);
  assert.deepEqual(fresh.packetTurns, []);
  assert.deepEqual(fresh.snapshot, { ...start.snapshot, rev: 6 });
  assert.equal(setup.length, 2);
  for (const startup of setup) assert.equal(startup, assembly);
  assert.equal(send({ t: "delete_save", slot: "auto" }).saves?.length, 2);
  send({ t: "delete_save", slot: "auto" }, 409);
});

test("failed loads preserve the paused game, its choices, revision and history", () => {
  const { files, storage, assembly } = fixture();
  const session = createSession({ assembly, saveStorage: storage });
  session.handle({ t: "new_game" });
  session.handle({ t: "save", slot: "slot-1" });
  const original = files.get("slot-1");
  assert.ok(original);
  const record: Record<string, unknown> = JSON.parse(original);
  session.handle({ t: "act", rev: 1, choice: "0" });
  session.handle({ t: "open_menu" });
  const previous = session.handle({ t: "hello" }).frame;
  for (const raw of [
    "{",
    "null",
    ...[
      { version: 2 },
      { enabledPlugins: ["other"] },
      { enabledPlugins: [] },
      { now: -1 },
      { now: 1.5 },
      { savedAt: "invalid" },
      { savedAt: "2026-02-31T00:00:00.000Z" },
      { summary: 12 },
      { state: undefined },
      { state: null },
      { state: {} },
      { now: 1 },
      { state: { ...(record.state as Record<string, unknown>), seed: "bad" } },
      { state: { ...(record.state as Record<string, unknown>), actors: undefined } },
      { state: { ...(record.state as Record<string, unknown>), playerId: "other" } },
    ].map((change) => JSON.stringify({ ...record, ...change })),
  ]) {
    files.set("slot-1", raw);
    assert.deepEqual(
      session.handle({ t: "hello" }).frame.saves?.map((slot) => slot.id),
      ["auto"],
    );
    checkFailure();
  }
  storage.read = () => {
    throw new Error("unreadable");
  };
  checkFailure();
  session.handle({ t: "resume_game" });
  assert.equal(session.handle({ t: "act", rev: 2, choice: "5" }).frame.snapshot.now, 10);

  function checkFailure() {
    const { status, frame } = session.handle({ t: "load", slot: "slot-1" });
    assert.equal(status, 409);
    assert.equal(frame.error, "该存档无法读取，当前进度未受影响。");
    assert.equal(frame.canResume, true);
    assert.equal(frame.offset, 1);
    assert.deepEqual(frame.packets, []);
    assert.deepEqual(frame.packetTurns, []);
    const current = session.handle({ t: "hello" }).frame;
    assert.deepEqual(current, { ...previous, saves: current.saves });
  }
});

test("a view that rejects the saved game leaves the current game playable", () => {
  const { storage, assembly } = fixture();
  const original = createSession({ assembly, saveStorage: storage });
  original.handle({ t: "new_game" });
  original.handle({ t: "act", rev: 1, choice: "0" });
  original.handle({ t: "save", slot: "slot-1" });
  const plugin = definePlugin({
    id: "demo",
    contributions: [
      ...(assembly.plugins[0]?.contributions ?? []),
      contribute(VIEWS, "demo.guard", (r) => {
        if (r.clock === 5) throw new Error("unsupported view");
        return true;
      }),
    ],
  });
  const active = createSession({ assembly: assemble([plugin]), saveStorage: storage });
  const fresh = active.handle({ t: "new_game" });
  assert.deepEqual(
    fresh.frame.saves?.map((slot) => slot.id),
    ["auto"],
  );
  assert.equal(active.handle({ t: "load", slot: "slot-1" }).status, 409);
  assert.deepEqual(active.handle({ t: "hello" }), fresh);
  assert.equal(active.handle({ t: "save", slot: "slot-2" }).frame.saves?.at(-1)?.now, 0);
});

test("a save whose stat value is corrupted is omitted from saves and rejected before mutating live play", () => {
  const { files, storage, assembly } = fixture();
  const energy = entityField<number>("demo.energy", 100);
  const plugin = definePlugin({
    id: "demo",
    contributions: [
      ...(assembly.plugins[0]?.contributions ?? []),
      contribute(FIELDS, energy.id, energy),
      contribute(STATS, energy.id, (r) => [
        {
          target: r.playerId,
          targetName: "Doctor",
          stat: energy.id,
          label: "Energy",
          value: r.getEntity(energy, r.playerId),
        },
      ]),
    ],
  });
  const session = createSession({ assembly: assemble([plugin]), saveStorage: storage });
  session.handle({ t: "new_game" });
  session.handle({ t: "act", rev: 1, choice: "0" });
  session.handle({ t: "save", slot: "slot-1" });
  session.handle({ t: "act", rev: 2, choice: "5" });
  const live = session.handle({ t: "hello" });
  assert.equal(live.frame.snapshot.now, 10);
  const raw = JSON.parse(files.get("slot-1") ?? "{}") as {
    state: { entities: Record<string, Record<string, unknown>> };
  };
  raw.state.entities["demo.energy"] = { player: null };
  files.set("slot-1", JSON.stringify(raw));
  assert.deepEqual(
    session.handle({ t: "hello" }).frame.saves?.map((slot) => slot.id),
    ["auto"],
  );
  assert.equal(session.handle({ t: "load", slot: "slot-1" }).status, 409);
  assert.equal(session.snapshot.now, 10);
  assert.equal(session.handle({ t: "act", rev: 3, choice: "10" }).status, 200);
  assert.equal(session.handle({ t: "new_game" }).status, 200);
});

test("write and delete failures surface visible errors and keep the game retryable", () => {
  const { storage, assembly } = fixture();
  const realWrite = storage.write;
  const realDelete = storage.delete;
  const session = createSession({ assembly, saveStorage: storage });
  session.handle({ t: "new_game" });
  assert.equal(session.handle({ t: "act", rev: 1, choice: "0" }).status, 200);
  const beforeFail = session.handle({ t: "hello" });
  assert.equal(beforeFail.frame.packets.length, 1);
  storage.write = () => {
    throw new Error("full");
  };
  const saveFail = session.handle({ t: "save", slot: "slot-1" });
  assert.equal(saveFail.status, 409);
  assert.equal(saveFail.frame.error, "保存失败，请检查存储后重试。");
  assert.equal(saveFail.frame.offset, 1);
  assert.deepEqual(saveFail.frame.packets, []);
  const autoFail = session.handle({ t: "act", rev: 2, choice: "5" });
  assert.equal(autoFail.status, 409);
  assert.equal(autoFail.frame.error, "睡前自动存档失败，尚未入睡，请检查存储后重试。");
  assert.equal(autoFail.frame.offset, 1);
  assert.deepEqual(autoFail.frame.packets, []);
  assert.deepEqual(session.handle({ t: "hello" }), beforeFail);
  storage.write = realWrite;
  assert.equal(session.handle({ t: "save", slot: "slot-1" }).status, 200);
  assert.equal(session.handle({ t: "act", rev: 2, choice: "5" }).status, 200);
  storage.delete = () => {
    throw new Error("locked");
  };
  const deleteFail = session.handle({ t: "delete_save", slot: "slot-1" });
  assert.equal(deleteFail.status, 409);
  assert.equal(deleteFail.frame.error, "删除存档失败，请重试。");
  assert.equal(deleteFail.frame.offset, 2);
  assert.deepEqual(deleteFail.frame.packets, []);
  storage.delete = realDelete;
  assert.equal(session.handle({ t: "delete_save", slot: "slot-1" }).status, 200);
});

test("sessions without storage start in play and reject all menu operations with a full frame", () => {
  const { assembly } = fixture();
  const session = createSession({ assembly });
  assert.equal(session.handle({ t: "act", rev: 0, choice: "0" }).status, 200);
  const frame = session.handle({ t: "hello" }).frame;
  assert.deepEqual(Object.keys(frame).sort(), ["enabledPlugins", "offset", "packetTurns", "packets", "snapshot"]);
  assert.equal(frame.packets.length, 1);
  for (const msg of [
    { t: "open_menu" },
    { t: "resume_game" },
    { t: "new_game" },
    { t: "save", slot: "slot-1" },
    { t: "load", slot: "slot-1" },
    { t: "delete_save", slot: "slot-1" },
  ] as const) {
    assert.deepEqual(session.handle(msg), { status: 409, frame });
  }
});
