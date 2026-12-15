import { type AnyIndex, checkId, checkPluginId, type DirtyChange, type WatchTarget } from "./fields.ts";
import { freezeJson, type Json, sameJson } from "./json.ts";
import { scoped, TriggerView } from "./views.ts";
import { isTarget, type World } from "./world.ts";

export interface IndexDef<T extends Json> extends AnyIndex {
  build(v: TriggerView): T;
  update?(v: TriggerView, prev: T, changed: ReadonlySet<DirtyChange>): T;
}

export type IndexSpec<T extends Json> = Omit<IndexDef<T>, "kind">;

export function checkIndex(
  spec: Omit<AnyIndex, "kind"> & { readonly build?: unknown; readonly update?: unknown },
): void {
  checkId(spec.id, "index");
  checkPluginId(spec.owner);
  if (!Array.isArray(spec.sources) || spec.sources.length === 0) {
    throw new TypeError(`index ${spec.id} needs at least one source`);
  }
  if (typeof spec.build !== "function") throw new TypeError(`index ${spec.id} needs a build function`);
  if (spec.update !== undefined && typeof spec.update !== "function") {
    throw new TypeError(`index ${spec.id} update must be a function`);
  }
}

export function defineIndex<T extends Json>(spec: IndexSpec<T>): IndexDef<T> {
  checkIndex(spec);
  const def: IndexDef<T> = {
    kind: "index",
    id: spec.id,
    owner: spec.owner,
    sources: Object.freeze([...spec.sources]),
    build: spec.build,
  };
  return Object.freeze(spec.update === undefined ? def : { ...def, update: spec.update });
}

interface Planned {
  readonly def: IndexDef<Json>;
  readonly sources: ReadonlySet<WatchTarget>;
}

function order(world: World, indexes: readonly AnyIndex[]): Planned[] {
  const position = new Map(indexes.map((idx, pos) => [idx, pos]));
  const dependents: number[][] = indexes.map(() => []);
  const inDegree = indexes.map(() => 0);
  indexes.forEach((idx, pos) => {
    for (const source of new Set(idx.sources)) {
      if (!isTarget(world, source)) throw new Error(`index ${idx.id} watches an unregistered target`);
      if (source.kind !== "index") continue;
      if (source === idx) throw new Error(`index ${idx.id} depends on itself`);
      inDegree[pos] = (inDegree[pos] ?? 0) + 1;
      dependents[position.get(source) as number]?.push(pos);
    }
  });
  const ready = inDegree.flatMap((deg, pos) => (deg === 0 ? [pos] : []));
  const planned: Planned[] = [];
  while (ready.length > 0) {
    const cur = ready.shift() as number;
    const def = indexes[cur] as IndexDef<Json>;
    planned.push({ def, sources: new Set(def.sources) });
    for (const next of dependents[cur] ?? []) {
      inDegree[next] = (inDegree[next] ?? 0) - 1;
      if (inDegree[next] === 0) {
        ready.push(next);
        ready.sort((a, b) => a - b);
      }
    }
  }
  if (planned.length !== indexes.length) {
    const cycle = indexes.filter((_, pos) => (inDegree[pos] ?? 0) > 0).map((idx) => idx.id);
    throw new Error(`cyclic index dependency: ${cycle.sort().join(", ")}`);
  }
  return planned;
}

export class IndexPlan {
  readonly #world: World;
  readonly #planned: readonly Planned[];
  #running = false;

  constructor(world: World, indexes: readonly AnyIndex[]) {
    this.#world = world;
    this.#planned = order(world, indexes);
    world.refresh = () => this.refresh();
  }

  rebuildAll(): void {
    const world = this.#world;
    world.pendingIndex = new Map();
    world.indexValues = new Map();
    this.#running = true;
    try {
      for (const { def } of this.#planned) {
        world.indexValues.set(
          def.id,
          freezeJson(
            scoped(
              (scope) => new TriggerView(world, scope),
              (v) => def.build(v),
            ),
          ),
        );
      }
    } catch (err) {
      world.crashed = true;
      throw err;
    } finally {
      this.#running = false;
    }
  }

  refresh(): void {
    const world = this.#world;
    if (this.#running || world.pendingIndex.size === 0) return;
    this.#running = true;
    const pending = world.pendingIndex;
    world.pendingIndex = new Map();
    try {
      for (const { def, sources } of this.#planned) {
        const changed = new Set<DirtyChange>();
        for (const change of pending.values()) if (sources.has(change.target)) changed.add(change);
        if (changed.size === 0) continue;
        const prev = world.indexValues.get(def.id) as Json;
        const update = def.update;
        const next = freezeJson(
          scoped(
            (scope) => new TriggerView(world, scope),
            (v) => (update === undefined ? def.build(v) : update.call(def, v, prev, changed)),
          ),
        );
        if (sameJson(prev, next)) continue;
        world.indexValues.set(def.id, next);
        world.markIndex(def, pending);
      }
    } catch (err) {
      world.crashed = true;
      throw err;
    } finally {
      this.#running = false;
    }
  }

  verify(): void {
    this.refresh();
    for (const { def } of this.#planned) {
      const expected = freezeJson(
        scoped(
          (scope) => new TriggerView(this.#world, scope),
          (v) => def.build(v),
        ),
      );
      const actual = this.#world.indexValues.get(def.id) as Json;
      if (!sameJson(actual, expected)) {
        throw new Error(`index ${def.id} drifted: ${JSON.stringify(actual)} != ${JSON.stringify(expected)}`);
      }
    }
  }
}
