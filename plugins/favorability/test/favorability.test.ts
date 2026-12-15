import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { CHARACTERS, ROOMS, worldPlugin } from "@erark/plugin-world";
import { ACTIONS, COMMANDS, createSession, INSTRUCTIONS } from "@erark/session";
import * as favorabilityExports from "../index.ts";
import {
  addFavorability,
  FAVORABILITY_LABEL,
  FAVORABILITY_STAT,
  FAVORABILITY_VIEW,
  type FavorabilityView,
  favorabilityOf,
  favorabilityPlugin,
} from "../index.ts";
import * as sharedExports from "../shared.ts";

const tinyMap = definePlugin({
  id: "tiny",
  requires: [worldPlugin],
  contributions: [
    contribute(ROOMS, "tiny.office", { id: "office", name: "博士办公室", exits: ["corridor"], tags: ["start"] }),
    contribute(ROOMS, "tiny.corridor", { id: "corridor", name: "罗德岛走廊", exits: ["office"] }),
    contribute(CHARACTERS, "tiny.amiya", { id: "amiya", name: "阿米娅", startRoom: "office" }),
  ],
});

function makeProbePlugin(
  onRead?: (value: number) => void,
  onInvalid?: (kind: "nan" | "inf" | "player" | "missing", err: unknown) => void,
) {
  return definePlugin({
    id: "probe",
    requires: [worldPlugin, favorabilityPlugin],
    contributions: [
      contribute(ACTIONS, "probe.delta", {
        duration: () => 5,
        end: (w, _who, activity) => {
          const delta = typeof activity.args === "number" ? activity.args : 0;
          const next = addFavorability(w, "amiya", delta);
          onRead?.(next);
          assert.equal(favorabilityOf(w, "amiya"), next);
        },
      }),
      contribute(COMMANDS, "probe.check_errors", {
        run: (w) => {
          const cases: readonly (readonly ["nan" | "inf" | "player" | "missing", () => void])[] = [
            ["nan", () => addFavorability(w, "amiya", Number.NaN)],
            ["inf", () => addFavorability(w, "amiya", Number.POSITIVE_INFINITY)],
            ["player", () => addFavorability(w, w.playerId, 1)],
            ["missing", () => addFavorability(w, "ghost", 1)],
          ];
          for (const [kind, fn] of cases) {
            try {
              fn();
              assert.fail(`Expected ${kind} to throw`);
            } catch (err) {
              onInvalid?.(kind, err);
            }
          }
        },
      }),
      contribute(INSTRUCTIONS, "probe.choices", () => [
        { id: "probe.plus2", label: "加二", action: "probe.delta", args: 2 },
        { id: "probe.minus3", label: "减三", action: "probe.delta", args: -3 },
        { id: "probe.zero", label: "零变动", action: "probe.delta", args: 0 },
        { id: "probe.neg_zero", label: "负零", action: "probe.delta", args: -0 },
        { id: "probe.errors", label: "校验", kind: "command", command: "probe.check_errors" },
      ]),
    ],
  });
}

test("favorability initializes NPC view at 0 and emits no summary on unchanged turns", () => {
  const session = createSession({ assembly: assemble([worldPlugin, tinyMap, favorabilityPlugin]) });
  session.verifyIndexes();

  const initial = session.handle({ t: "hello" });
  assert.equal(initial.status, 200);
  assert.deepEqual(initial.frame.enabledPlugins, ["world", "tiny", "favorability"]);
  assert.deepEqual(initial.frame.snapshot.views[FAVORABILITY_VIEW.id], {
    amiya: 0,
  } satisfies FavorabilityView);

  const moved = session.handle({ t: "act", rev: 0, choice: "world.move.corridor" });
  assert.equal(moved.status, 200);
  assert.equal(
    moved.frame.packets.some((p) => p.kind === "summary"),
    false,
  );
  assert.deepEqual(moved.frame.snapshot.views[FAVORABILITY_VIEW.id], {
    amiya: 0,
  } satisfies FavorabilityView);

  const returned = session.handle({ t: "act", rev: 1, choice: "world.move.office" });
  assert.equal(returned.status, 200);
  assert.equal(
    returned.frame.packets.some((p) => p.kind === "summary"),
    false,
  );
});

test("addFavorability updates NPC favorability, emits automatic SummaryPacket deltas, and ignores zero deltas", () => {
  const observed: number[] = [];
  const probe = makeProbePlugin((v) => observed.push(v));
  const session = createSession({ assembly: assemble([worldPlugin, tinyMap, favorabilityPlugin, probe]) });

  const r1 = session.handle({ t: "act", rev: 0, choice: "probe.plus2" });
  assert.equal(r1.status, 200);
  assert.deepEqual(r1.frame.snapshot.views[FAVORABILITY_VIEW.id], { amiya: 2 });
  assert.deepEqual(r1.frame.packets, [
    {
      kind: "summary",
      now: 5,
      deltas: [
        {
          target: "amiya",
          targetName: "阿米娅",
          stat: FAVORABILITY_STAT,
          label: FAVORABILITY_LABEL,
          before: 0,
          after: 2,
          delta: 2,
        },
      ],
    },
  ]);

  const r2 = session.handle({ t: "act", rev: 1, choice: "probe.minus3" });
  assert.equal(r2.status, 200);
  assert.deepEqual(r2.frame.snapshot.views[FAVORABILITY_VIEW.id], { amiya: -1 });
  assert.deepEqual(r2.frame.packets, [
    {
      kind: "summary",
      now: 10,
      deltas: [
        {
          target: "amiya",
          targetName: "阿米娅",
          stat: FAVORABILITY_STAT,
          label: FAVORABILITY_LABEL,
          before: 2,
          after: -1,
          delta: -3,
        },
      ],
    },
  ]);

  const r3 = session.handle({ t: "act", rev: 2, choice: "probe.zero" });
  assert.equal(r3.status, 200);
  assert.deepEqual(r3.frame.packets, []);
  assert.deepEqual(r3.frame.snapshot.views[FAVORABILITY_VIEW.id], { amiya: -1 });

  const r4 = session.handle({ t: "act", rev: 3, choice: "probe.neg_zero" });
  assert.equal(r4.status, 200);
  assert.deepEqual(r4.frame.packets, []);
  assert.deepEqual(observed, [2, -1, -1, -1]);
});

test("addFavorability rejects non-finite deltas and non-NPC targets", () => {
  const errors = new Map<string, unknown>();
  const probe = makeProbePlugin(undefined, (kind, err) => errors.set(kind, err));
  const session = createSession({ assembly: assemble([worldPlugin, tinyMap, favorabilityPlugin, probe]) });

  const res = session.handle({ t: "act", rev: 0, choice: "probe.errors" });
  assert.equal(res.status, 200);
  assert.ok(errors.get("nan") instanceof TypeError);
  assert.ok(errors.get("inf") instanceof TypeError);
  assert.ok(errors.get("player") instanceof RangeError);
  assert.ok(errors.get("missing") instanceof RangeError);
  assert.deepEqual(res.frame.packets, []);
});

test("favorability keeps its entity field private and requires worldPlugin at startup", () => {
  const kernelKinds = new Set(["globalField", "entityField", "globalMap", "entityMap"]);
  for (const mod of [favorabilityExports, sharedExports]) {
    for (const value of Object.values(mod)) {
      if (typeof value === "object" && value !== null && "kind" in value) {
        assert.equal(kernelKinds.has(String((value as { kind: unknown }).kind)), false);
      }
    }
  }

  assert.throws(() => assemble([favorabilityPlugin]), /world/);

  const worldOnly = createSession({ assembly: assemble([worldPlugin]) });
  assert.deepEqual(worldOnly.enabledPlugins, ["world"]);
  assert.equal(Object.hasOwn(worldOnly.snapshot.views, FAVORABILITY_VIEW.id), false);
});
