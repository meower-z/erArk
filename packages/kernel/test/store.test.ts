import assert from "node:assert/strict";
import { test } from "node:test";
import {
  type AnyEntityField,
  type AnyEntityMap,
  type AnyGlobalField,
  type AnyGlobalMap,
  type DirtyChange,
  type EntityField,
  type EntityMap,
  entityField,
  entityMap,
  type GlobalField,
  type GlobalMap,
  globalField,
  globalMap,
  type Json,
  type ReadView,
  type WriteHandle,
} from "@erark/kernel";
import { Store } from "../src/store.ts";
import { ReadView as ReadViewClass, WriteHandle as WriteHandleClass } from "../src/views.ts";
import { activity, BAG, DAY, FAVOR, LOCATION, makeStore, NOTES } from "./fixture.ts";

function describe(changes: ReadonlySet<DirtyChange>): string[] {
  return [...changes]
    .map((c) => `${"id" in c.target ? c.target.id : c.target.kind}|${c.who ?? ""}|${c.key ?? ""}`)
    .sort();
}

test("unwritten fields read their initial values and writes land immediately", () => {
  const store = makeStore();
  store.write("favor", (w) => {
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
  store.read("favor", (r) => {
    assert.deepEqual(r.entityEntries(FAVOR), [["amiya", 3]]);
    assert.deepEqual(r.globalMapEntries(NOTES), [["a", { text: "hi" }]]);
    assert.deepEqual(r.entityMapEntries(BAG, "amiya"), [["apple", 2]]);
    assert.ok(Object.isFrozen(r.getGlobalMap(NOTES, "a")));
  });
});

test("writes copy and freeze values, and same-value writes mark nothing", () => {
  const store = makeStore();
  store.takeChanges();
  const note = { text: "x" };
  store.write("world", (w) => {
    w.putGlobalMap(NOTES, "n", note);
    note.text = "mutated";
    assert.deepEqual(w.getGlobalMap(NOTES, "n"), { text: "x" });
  });
  assert.deepEqual(describe(store.takeChanges()), ["world.notes||n"]);
  store.write("world", (w) => {
    w.putGlobalMap(NOTES, "n", { text: "x" });
    w.setGlobal(DAY, 1);
    w.deleteEntity(FAVOR, "nobody");
    w.deleteGlobalMap(NOTES, "missing");
    w.deleteEntityMap(BAG, "amiya", "missing");
    w.removeActor("ghost");
    w.interrupt("doctor");
  });
  assert.equal(store.takeChanges().size, 0);
  store.write("world", (w) => {
    w.setEntity(LOCATION, "amiya", "office");
    w.setEntity(LOCATION, "amiya", "office");
  });
  assert.deepEqual(describe(store.takeChanges()), ["world.location|amiya|"]);
});

test("delete operations remove entries and record precise changes", () => {
  const store = makeStore();
  store.write("items", (w) => {
    w.setEntity(FAVOR, "amiya", 1);
    w.putEntityMap(BAG, "amiya", "apple", 1);
    w.putGlobalMap(NOTES, "k", { text: "t" });
  });
  store.takeChanges();
  store.write("items", (w) => {
    w.deleteEntity(FAVOR, "amiya");
    w.deleteEntityMap(BAG, "amiya", "apple");
    w.deleteGlobalMap(NOTES, "k");
    assert.equal(w.getEntity(FAVOR, "amiya"), 0);
    assert.deepEqual(w.entityEntries(FAVOR), []);
    assert.deepEqual(w.entityMapEntries(BAG, "amiya"), []);
    assert.deepEqual(w.globalMapEntries(NOTES), []);
  });
  assert.deepEqual(describe(store.takeChanges()), ["favor.value|amiya|", "items.bag|amiya|apple", "world.notes||k"]);
  assert.deepEqual(store.exportState().entityMaps, {});
});

test("roster, actions and clock changes are tracked with interrupts", () => {
  const store = makeStore();
  store.write("world", (w) => {
    w.addActor("amiya");
    w.addActor("amiya");
    assert.deepEqual(w.actors(), ["amiya", "doctor"]);
    assert.ok(Object.isFrozen(w.actors()));
    assert.ok(w.hasActor("amiya"));
    assert.throws(() => w.removeActor("doctor"), /player/);
    assert.throws(() => w.addActor(""), TypeError);
  });
  store.setActivity("amiya", activity(0, 5));
  store.setActivity("doctor", activity(0, 3));
  store.setClock(2);
  assert.deepEqual(describe(store.takeChanges()), [
    "actions|amiya|",
    "actions|doctor|",
    "clock||",
    "roster|amiya|",
    "world.busy||",
    "world.counts||",
    "world.rooms||",
  ]);
  store.write("world", (w) => {
    assert.deepEqual(w.actionOf("amiya"), activity(0, 5));
    w.interrupt("doctor");
    w.removeActor("amiya");
    assert.equal(w.actionOf("doctor"), undefined);
    assert.equal(w.hasActor("amiya"), false);
  });
  assert.deepEqual(
    store.takeInterrupted().map((i) => [i.who, i.activity.end]),
    [
      ["doctor", 3],
      ["amiya", 5],
    ],
  );
  assert.deepEqual(store.takeInterrupted(), []);
  store.setClock(2);
  assert.equal(store.clock, 2);
  assert.deepEqual(describe(store.takeChanges()), [
    "actions|amiya|",
    "actions|doctor|",
    "roster|amiya|",
    "world.busy||",
    "world.counts||",
    "world.rooms||",
  ]);
  assert.throws(() => makeStore().setActivity("ghost", activity(0, 1)), /not an actor/);
  assert.throws(() => makeStore().setActivity("doctor", activity(3, 3)), RangeError);
  assert.throws(() => makeStore().setActivity("doctor", { ...activity(0, 1), extra: 1 } as never), TypeError);
  assert.throws(() => store.setClock(1), RangeError);
});

test("views die with their scope and scopes cannot nest", () => {
  const store = makeStore();
  let leaked: WriteHandle | undefined;
  let leakedRead: ReadView | undefined;
  store.write("world", (w) => {
    leaked = w;
    leakedRead = w.forPlugin("talk");
    assert.throws(() => store.read("world", () => 0), /busy/);
    assert.throws(() => store.exportState(), /busy/);
    assert.throws(() => store.setClock(5), /busy/);
  });
  assert.throws(() => leaked?.setGlobal(DAY, 5), /scope ended/);
  assert.throws(() => leaked?.getGlobal(DAY), /scope ended/);
  assert.throws(() => leakedRead?.rng("x"), /scope ended/);
  store.read("world", (r) => {
    assert.ok(!(r instanceof WriteHandleClass));
    assert.equal((r as unknown as { setGlobal?: unknown }).setGlobal, undefined);
    assert.ok(Object.isFrozen(r));
    assert.equal(r.sub, 0);
    assert.ok(r.forPlugin("talk") instanceof ReadViewClass);
    assert.throws(() => r.forPlugin("Bad Id"), TypeError);
  });
  store.trigger((v) => {
    assert.equal((v as unknown as { rng?: unknown }).rng, undefined);
    assert.equal((v as unknown as { sub?: unknown }).sub, undefined);
    assert.equal(v.playerId, "doctor");
    assert.equal(v.clock, 0);
  });
});

test("an exception inside a write latches the store, closes leaked views, and validation errors do not brick it", () => {
  const store = makeStore();
  let leaked: WriteHandle | undefined;
  assert.throws(() =>
    store.write("world", (w) => {
      leaked = w;
      throw new Error("boom");
    }),
  );
  assert.throws(() => leaked?.setGlobal(DAY, 2), /scope ended/);
  assert.throws(() => store.read("world", () => 0), /busy or crashed/);
  assert.throws(() => store.exportState(), /busy or crashed/);

  const healthy = makeStore();
  assert.throws(() => healthy.setClock(-1), RangeError);
  assert.throws(() => healthy.setSub(-1), RangeError);
  assert.throws(() => healthy.setActivity("ghost", activity(0, 1)), /not an actor/);
  assert.throws(() => healthy.restoreState([] as Json), TypeError);
  assert.equal(healthy.clock, 0);
  healthy.write("world", (w) => w.setGlobal(DAY, 2));
  assert.equal(
    healthy.read("world", (r) => r.getGlobal(DAY)),
    2,
  );
});

test("explicit null values override non-null initial values on global and entity fields", () => {
  const g = globalField<number | null>("null.global", 7);
  const e = entityField<string | null>("null.entity", "init");
  const store = new Store({ playerId: "p", fields: [g, e] });
  store.write("null", (w) => {
    w.setGlobal(g, null);
    w.setEntity(e, "p", null);
    assert.equal(w.getGlobal(g), null);
    assert.equal(w.getEntity(e, "p"), null);
  });
  store.takeChanges();
  store.write("null", (w) => {
    w.setGlobal(g, 7);
    assert.equal(w.getGlobal(g), 7);
  });
  assert.deepEqual(describe(store.takeChanges()), ["null.global||"]);
});

test("runtime accessor checks distinguish entityField vs globalMap and block prototype capability escalation", () => {
  const store = makeStore();
  store.read("world", (r) => {
    assert.throws(() => r.getGlobalMap(FAVOR as never, "doctor"), /wrong accessor/);
    assert.throws(() => r.getEntity(NOTES as never, "k"), /wrong accessor/);
    assert.throws(() => r.lookup(FAVOR as never), /not an index/);
    assert.throws(() => Reflect.apply(WriteHandleClass.prototype.setGlobal, r, [DAY, 9]), /lacks capability/);
    assert.throws(() => WriteHandleClass.prototype.forPlugin.call(r, "talk"), /lacks capability/);
  });
  store.trigger((v) => {
    assert.throws(() => ReadViewClass.prototype.rng.call(v, "x"), /lacks capability/);
    assert.throws(() => ReadViewClass.prototype.forPlugin.call(v, "talk"), /lacks capability/);
    assert.throws(
      () => Object.getOwnPropertyDescriptor(ReadViewClass.prototype, "sub")?.get?.call(v),
      /lacks capability/,
    );
  });
});

test("rng streams depend on plugin, tag, who, clock and sub", () => {
  const store = makeStore(99n);
  const draw = (plugin: string, tag: string, who?: string) => store.read(plugin, (r) => r.rng(tag, who).nextU64());
  const first = draw("talk", "mood");
  assert.equal(draw("talk", "mood"), first);
  assert.notEqual(draw("world", "mood"), first);
  assert.notEqual(draw("talk", "mood", "amiya"), first);
  assert.equal(
    store.read("world", (r) => r.forPlugin("talk").rng("mood").nextU64()),
    first,
  );
  store.setSub(1);
  assert.notEqual(draw("talk", "mood"), first);
  store.setSub(0);
  store.setClock(1);
  assert.notEqual(draw("talk", "mood"), first);
  assert.throws(() => store.read("talk", (r) => r.rng("")), TypeError);
});

test("descriptors are frozen, validated and bound to their kernel by identity", () => {
  assert.ok(Object.isFrozen(FAVOR));
  assert.throws(() => entityField("NoDot", 0), TypeError);
  assert.throws(() => globalField("bad.value", Number.NaN), TypeError);
  const forged = entityField<number>("favor.value", 0);
  assert.throws(() => makeStore().read("favor", (r) => r.getEntity(forged, "amiya")), /not registered/);
  assert.throws(() => makeStore().write("favor", (w) => w.setEntity(forged, "amiya", 1)), /not registered/);
  const twin = globalField<number>("favor.value", 0);
  assert.throws(() => makeStore().write("favor", (w) => w.setGlobal(FAVOR as never, 1)), /wrong accessor/);
  assert.throws(() => makeStore().read("favor", (r) => r.globalMapEntries(BAG as never)), /wrong accessor/);
  assert.throws(() => new Store({ playerId: "p", fields: [FAVOR, twin] }), /duplicate/);
  assert.throws(() => new Store({ playerId: "p", fields: [NOTES as never] }), TypeError);
  assert.throws(() => new Store({ playerId: "" }), TypeError);
  assert.throws(() => new Store({ playerId: "p", seed: -1n }), RangeError);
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
