import assert from "node:assert/strict";
import { test } from "node:test";
import { type ClientMsg, defineView, type Frame, type Json, type ViewKey } from "@erark/protocol";

const frame: Frame = {
  enabledPlugins: ["world", "favorability", "talk"],
  snapshot: {
    rev: 3,
    now: 15,
    views: { "world.scene": { room: "office", here: ["doctor", "amiya"] }, "favorability.values": { amiya: 1 } },
    choices: [{ id: "c0", label: "x" }],
  },
  packets: [
    {
      kind: "story",
      facts: { now: 15, actor: "doctor", action: "talk.talk", target: "amiya", room: "office" },
      notice: [{ kind: "text", text: "n" }],
      story: [{ kind: "speech", speaker: "amiya", text: "s" }],
    },
    {
      kind: "summary",
      now: 15,
      deltas: [{ target: "amiya", targetName: "a", stat: "favorability", label: "f", before: 0, after: 1, delta: 1 }],
    },
  ],
  packetTurns: [3, 3],
  offset: 2,
};

const messages: readonly ClientMsg[] = [{ t: "hello" }, { t: "act", rev: 3, choice: "c0" }];

test("wire values are plain JSON that survives a round trip", () => {
  const wire: readonly Json[] = [frame, ...messages];
  assert.deepEqual(JSON.parse(JSON.stringify(wire)), wire);
});

test("defineView returns a frozen key carrying its id", () => {
  const key = defineView<number>("favorability.values");
  const broad = defineView<Json>("world.scene");
  assert.equal(key.id, "favorability.values");
  assert.ok(Object.isFrozen(key));
  // @ts-expect-error ViewKey is invariant: subtype cannot widen to supertype
  const widened: ViewKey<Json> = key;
  // @ts-expect-error ViewKey is invariant: supertype cannot narrow to subtype
  const narrowed: ViewKey<number> = broad;
  assert.equal(widened.id, key.id);
  assert.equal(narrowed.id, broad.id);
});
