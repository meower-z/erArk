import assert from "node:assert/strict";
import { test } from "node:test";
import {
  type AnyEntityField,
  type AnyEntityMap,
  type AnyGlobalField,
  type AnyGlobalMap,
  createKernel,
  type EntityField,
  type EntityMap,
  entityField,
  entityMap,
  type GlobalField,
  type GlobalMap,
  globalField,
  globalMap,
  type Json,
  type KernelSpec,
  type ReadView,
  type WriteHandle,
} from "@erark/kernel";
import { BAG, DAY, FAVOR, harness, LOCATION, makeKernel, NOTES } from "./fixture.ts";

test("unwritten fields read their initial values and writes land immediately", () => {
  const { kernel, write } = makeKernel();
  write((w) => {
    assert.equal(w.getEntity(FAVOR, "amiya"), 0);
    assert.equal(w.getGlobal(DAY), 1);
    w.setEntity(FAVOR, "amiya", 3);
    w.setGlobal(DAY, 2);
    w.putGlobalMap(NOTES, "a", { text: "hi" });
    w.putEntityMap(BAG, "amiya", "apple", 2);
    assert.equal(w.getEntity(FAVOR, "amiya"), 3);
    assert.equal(w.getGlobal(DAY), 2);
    assert.deepEqual(w.getGlobalMap(NOTES, "a"), { text: "hi" });
    assert.equal(w.getEntityMap(BAG, "amiya", "apple"), 2);
    assert.equal(w.getEntityMap(BAG, "amiya", "pear"), undefined);
  });
  kernel.read("favor", (r) => {
    assert.deepEqual(r.entityEntries(FAVOR), [["amiya", 3]]);
    assert.deepEqual(r.globalMapEntries(NOTES), [["a", { text: "hi" }]]);
    assert.deepEqual(r.entityMapEntries(BAG, "amiya"), [["apple", 2]]);
    assert.ok(Object.isFrozen(r.getGlobalMap(NOTES, "a")));
  });
});

test("writes copy and freeze values, and same-value writes mark nothing", () => {
  const h = makeKernel();
  const note = { text: "x" };
  h.write((w) => {
    w.putGlobalMap(NOTES, "n", note);
    note.text = "mutated";
    assert.deepEqual(w.getGlobalMap(NOTES, "n"), { text: "x" });
  });
  assert.deepEqual(h.takeChanges(), ["world.notes||n"]);
  const triggers = h.triggers;
  h.write((w) => {
    w.putGlobalMap(NOTES, "n", { text: "x" });
    w.setGlobal(DAY, 1);
    w.deleteEntity(FAVOR, "nobody");
    w.deleteGlobalMap(NOTES, "missing");
    w.deleteEntityMap(BAG, "amiya", "missing");
    w.removeActor("ghost");
    w.interrupt("doctor");
  });
  assert.deepEqual(h.takeChanges(), []);
  assert.equal(h.triggers, triggers);
  h.write((w) => {
    w.setEntity(LOCATION, "amiya", "office");
    w.setEntity(LOCATION, "amiya", "office");
  });
  assert.deepEqual(h.takeChanges(), ["world.location|amiya|"]);
  assert.equal(h.triggers, triggers + 1);
});

test("delete operations remove entries and record precise changes", () => {
  const h = makeKernel();
  h.write((w) => {
    w.setEntity(FAVOR, "amiya", 1);
    w.putEntityMap(BAG, "amiya", "apple", 1);
    w.putGlobalMap(NOTES, "k", { text: "t" });
  });
  h.takeChanges();
  h.write((w) => {
    w.deleteEntity(FAVOR, "amiya");
    w.deleteEntityMap(BAG, "amiya", "apple");
    w.deleteGlobalMap(NOTES, "k");
    assert.equal(w.getEntity(FAVOR, "amiya"), 0);
    assert.deepEqual(w.entityEntries(FAVOR), []);
    assert.deepEqual(w.entityMapEntries(BAG, "amiya"), []);
    assert.deepEqual(w.globalMapEntries(NOTES), []);
  });
  assert.deepEqual(h.takeChanges(), ["favor.value|amiya|", "items.bag|amiya|apple", "world.notes||k"]);
  assert.deepEqual(h.kernel.exportState().entityMaps, {});
});

test("roster, actions and clock changes are tracked and removeActor interrupts in order", () => {
  let doomed = false;
  const h = makeKernel(7n, {
    decideNpc: (_r, who) => (who === "amiya" ? { action: "world.wait", args: 5 } : null),
    onTimeElapse: [
      {
        owner: "world",
        run(w) {
          if (!doomed) return;
          w.interrupt("doctor");
          w.removeActor("amiya");
          assert.equal(w.actionOf("doctor"), undefined);
          assert.equal(w.hasActor("amiya"), false);
        },
      },
    ],
  });
  h.write((w) => {
    w.addActor("amiya");
    w.addActor("amiya");
    assert.deepEqual(w.actors(), ["amiya", "doctor"]);
    assert.ok(Object.isFrozen(w.actors()));
    assert.ok(w.hasActor("amiya"));
    assert.throws(() => w.removeActor("doctor"), /player/);
    assert.throws(() => w.addActor(""), TypeError);
  });
  assert.deepEqual(h.takeChanges(), ["roster|amiya|", "world.counts||", "world.rooms||"]);
  doomed = true;
  const report = h.kernel.play({ action: "world.wait", args: 3 });
  assert.deepEqual(
    report.started.map((s) => `${s.who}:${s.activity.start}-${s.activity.end}`),
    ["doctor:0-3", "amiya:0-5"],
  );
  assert.deepEqual(
    report.interrupted.map((i) => [i.who, i.activity.end]),
    [
      ["doctor", 3],
      ["amiya", 5],
    ],
  );
  assert.deepEqual(report.settled, []);
  assert.deepEqual(h.takeChanges(), [
    "actions|amiya|",
    "actions|doctor|",
    "clock||",
    "roster|amiya|",
    "world.busy||",
    "world.counts||",
    "world.rooms||",
  ]);
  assert.deepEqual(h.write(() => {}).interrupted, []);
});

test("views die with their scope and scopes cannot nest", () => {
  const h = makeKernel();
  let leaked: WriteHandle | undefined;
  let leakedRead: ReadView | undefined;
  h.write((w) => {
    leaked = w;
    leakedRead = w.forPlugin("talk");
    assert.throws(() => h.kernel.read("world", () => 0), /busy/);
    assert.throws(() => h.kernel.exportState(), /busy/);
    assert.throws(() => h.kernel.runCommand("test.write"), /busy/);
  });
  assert.equal(h.kernel.crashed, false);
  assert.throws(() => leaked?.setGlobal(DAY, 5), /scope ended/);
  assert.throws(() => leaked?.getGlobal(DAY), /scope ended/);
  assert.throws(() => leakedRead?.rng("x"), /scope ended/);
  const { sub } = h.kernel.exportState();
  h.kernel.read("world", (r) => {
    assert.equal((r as unknown as { setGlobal?: unknown }).setGlobal, undefined);
    assert.ok(Object.isFrozen(r));
    assert.equal(r.sub, sub);
    const talk = r.forPlugin("talk");
    assert.equal(typeof talk.rng, "function");
    assert.equal((talk as unknown as { setGlobal?: unknown }).setGlobal, undefined);
    assert.throws(() => r.forPlugin("Bad Id"), TypeError);
  });
  const seen: unknown[] = [];
  const clamped = makeKernel(7n, {
    clampTimeElapse: [
      (v, _from, to) => {
        const loose = v as unknown as { rng?: unknown; sub?: unknown };
        seen.push([loose.rng, loose.sub, v.playerId, v.clock]);
        return to;
      },
    ],
  });
  clamped.kernel.play({ action: "world.wait", args: 2 });
  assert.deepEqual(seen, [[undefined, undefined, "doctor", 0]]);
});

test("an exception inside a write latches the kernel, closes leaked views, and validation errors do not brick it", () => {
  const h = makeKernel();
  let leaked: WriteHandle | undefined;
  assert.throws(
    () =>
      h.write((w) => {
        leaked = w;
        throw new Error("boom");
      }),
    /boom/,
  );
  assert.equal(h.kernel.crashed, true);
  assert.throws(() => leaked?.setGlobal(DAY, 2), /scope ended/);
  assert.throws(() => h.kernel.read("world", () => 0), /crashed/);
  assert.throws(() => h.kernel.exportState(), /crashed/);

  const healthy = makeKernel();
  assert.throws(() => healthy.kernel.restoreState([] as Json), TypeError);
  assert.throws(() => healthy.kernel.play({ action: "world.nope" }), /unknown action/);
  assert.equal(healthy.kernel.crashed, false);
  healthy.write((w) => w.setGlobal(DAY, 2));
  assert.equal(
    healthy.kernel.read("world", (r) => r.getGlobal(DAY)),
    2,
  );
});

test("explicit null values override non-null initial values on global and entity fields", () => {
  const g = globalField<number | null>("null.global", 7);
  const e = entityField<string | null>("null.entity", "init");
  const h = harness({ playerId: "p", fields: [g, e] });
  h.write((w) => {
    w.setGlobal(g, null);
    w.setEntity(e, "p", null);
    assert.equal(w.getGlobal(g), null);
    assert.equal(w.getEntity(e, "p"), null);
  });
  h.takeChanges();
  h.write((w) => {
    w.setGlobal(g, 7);
    assert.equal(w.getGlobal(g), 7);
  });
  assert.deepEqual(h.takeChanges(), ["null.global||"]);
});

test("runtime accessor checks distinguish entityField vs globalMap and block prototype capability escalation", () => {
  const h = makeKernel();
  let writeProto: WriteHandle | undefined;
  let readProto: ReadView | undefined;
  h.write((w) => {
    writeProto = Object.getPrototypeOf(w) as WriteHandle;
  });
  h.kernel.read("world", (r) => {
    readProto = Object.getPrototypeOf(r) as ReadView;
    assert.throws(() => r.getGlobalMap(FAVOR as never, "doctor"), /wrong accessor/);
    assert.throws(() => r.getEntity(NOTES as never, "k"), /wrong accessor/);
    assert.throws(() => r.lookup(FAVOR as never), /not an index/);
    assert.throws(() => Reflect.apply(writeProto?.setGlobal as () => void, r, [DAY, 9]), /lacks capability/);
    assert.throws(() => writeProto?.forPlugin.call(r, "talk"), /lacks capability/);
  });
  const checked: string[] = [];
  const clamped = makeKernel(7n, {
    clampTimeElapse: [
      (v, _from, to) => {
        assert.throws(() => readProto?.rng.call(v, "x"), /lacks capability/);
        assert.throws(() => readProto?.forPlugin.call(v, "talk"), /lacks capability/);
        assert.throws(() => Object.getOwnPropertyDescriptor(readProto, "sub")?.get?.call(v), /lacks capability/);
        checked.push("clamp");
        return to;
      },
    ],
  });
  clamped.kernel.play({ action: "world.wait", args: 1 });
  assert.deepEqual(checked, ["clamp"]);
});

test("rng streams depend on plugin, tag, who, clock and sub", () => {
  const h = makeKernel(99n);
  const draw = (plugin: string, tag: string, who?: string) => h.kernel.read(plugin, (r) => r.rng(tag, who).nextU64());
  const at = () => {
    const raw = h.kernel.exportState();
    return [raw.clock, raw.sub];
  };
  h.write(() => {});
  assert.deepEqual(at(), [0, 2]);
  const first = draw("talk", "mood");
  assert.equal(draw("talk", "mood"), first);
  assert.notEqual(draw("world", "mood"), first);
  assert.notEqual(draw("talk", "mood", "amiya"), first);
  assert.equal(
    h.kernel.read("world", (r) => r.forPlugin("talk").rng("mood").nextU64()),
    first,
  );
  h.write(() => {});
  assert.deepEqual(at(), [0, 3]);
  const later = draw("talk", "mood");
  assert.notEqual(later, first);
  h.kernel.play({ action: "world.wait", args: 1 });
  assert.deepEqual(at(), [1, 2]);
  assert.notEqual(draw("talk", "mood"), first);
  assert.throws(() => h.kernel.read("talk", (r) => r.rng("")), TypeError);
});

test("descriptors are frozen, validated and bound to their kernel by identity", () => {
  assert.ok(Object.isFrozen(FAVOR));
  assert.throws(() => entityField("NoDot", 0), TypeError);
  assert.throws(() => globalField("bad.value", Number.NaN), TypeError);
  const forged = entityField<number>("favor.value", 0);
  assert.throws(() => makeKernel().kernel.read("favor", (r) => r.getEntity(forged, "amiya")), /not registered/);
  assert.throws(() => makeKernel().write((w) => w.setEntity(forged, "amiya", 1)), /not registered/);
  const twin = globalField<number>("favor.value", 0);
  assert.throws(() => makeKernel().write((w) => w.setGlobal(FAVOR as never, 1)), /wrong accessor/);
  assert.throws(() => makeKernel().kernel.read("favor", (r) => r.globalMapEntries(BAG as never)), /wrong accessor/);
  const open = (spec: Partial<KernelSpec>) => createKernel({ playerId: "p", actions: [], ...spec });
  assert.throws(() => open({ fields: [FAVOR, twin] }), /duplicate/);
  assert.throws(() => open({ fields: [NOTES as never] }), TypeError);
  assert.throws(() => open({ playerId: "" }), TypeError);
  assert.throws(() => open({ seed: -1n }), RangeError);
});

test("field and map types are invariant and writes reject inferred widening or registry aliasing", () => {
  const num = globalField<number>("t.num", 0);
  const json = globalField<Json>("t.json", null);
  const ent = entityField<string>("t.ent", "");
  const gmap = globalMap<number>("t.gmap");
  const emap = entityMap<number>("t.emap");
  const anyGlobal: AnyGlobalField = num;
  const anyEntity: AnyEntityField = ent;
  const anyGmap: AnyGlobalMap = gmap;
  const anyEmap: AnyEntityMap = emap;
  // @ts-expect-error GlobalField is invariant: number field cannot widen to Json
  const widened: GlobalField<Json> = num;
  // @ts-expect-error GlobalField is invariant: Json field cannot narrow to number
  const narrowed: GlobalField<number> = json;
  // @ts-expect-error EntityField and GlobalField are distinct kinds
  const crossed: GlobalField<string> = ent;
  // @ts-expect-error AnyGlobalField cannot re-narrow to GlobalField<string>
  const forgedGlobal: GlobalField<string> = anyGlobal;
  // @ts-expect-error AnyEntityField cannot re-narrow to EntityField<number>
  const forgedEntity: EntityField<number> = anyEntity;
  // @ts-expect-error AnyGlobalMap cannot re-narrow to GlobalMap<string>
  const forgedGmap: GlobalMap<string> = anyGmap;
  // @ts-expect-error AnyEntityMap cannot re-narrow to EntityMap<string>
  const forgedEmap: EntityMap<string> = anyEmap;
  const typed: EntityField<string> = ent;
  const typeOnly = (w: WriteHandle) => {
    // @ts-expect-error value type must match the field, not widen T
    w.setGlobal(num, "text");
    // @ts-expect-error entity fields need an entity id
    w.setEntity(ent, "x");
    // @ts-expect-error AnyGlobalField cannot be written directly
    w.setGlobal(anyGlobal, "bad");
    // @ts-expect-error AnyEntityField cannot be written directly
    w.setEntity(anyEntity, "p", "bad");
    // @ts-expect-error AnyGlobalMap cannot be written directly
    w.putGlobalMap(anyGmap, "k", "bad");
    // @ts-expect-error AnyEntityMap cannot be written directly
    w.putEntityMap(anyEmap, "p", "k", "bad");
  };
  assert.equal(typeof typeOnly, "function");
  assert.ok(widened && narrowed && crossed && typed && forgedGlobal && forgedEntity && forgedGmap && forgedEmap);
});
