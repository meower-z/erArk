import { type AnyField, type AnyIndex, type AnyMap, checkPluginId, type DirtyChange, type EntityId } from "./fields.ts";
import { IndexPlan } from "./indexes.ts";
import type { Json } from "./json.ts";
import { exportWorld, type RawGameState, restoreWorld } from "./raw.ts";
import { checkSeed } from "./rng.ts";
import { ReadView, type Scope, TriggerView, WriteHandle } from "./views.ts";
import { type Activity, type Interrupted, World } from "./world.ts";

export interface StoreSpec {
  readonly playerId: EntityId;
  readonly seed?: bigint;
  readonly fields?: readonly AnyField[];
  readonly maps?: readonly AnyMap[];
  readonly indexes?: readonly AnyIndex[];
}

function ofKinds<T extends { readonly kind: string }>(
  items: readonly T[],
  kinds: readonly string[],
  what: string,
): T[] {
  for (const item of items) if (!kinds.includes(item.kind)) throw new TypeError(`${what} cannot hold a ${item.kind}`);
  return [...items];
}

export function openWorld(spec: StoreSpec): readonly [World, IndexPlan] {
  const fields = ofKinds(spec.fields ?? [], ["globalField", "entityField"], "fields");
  const maps = ofKinds(spec.maps ?? [], ["globalMap", "entityMap"], "maps");
  const indexes = ofKinds(spec.indexes ?? [], ["index"], "indexes");
  for (const index of indexes) checkPluginId(index.owner);
  const world = new World(spec.playerId, [...fields, ...maps, ...indexes]);
  world.seed = checkSeed(spec.seed ?? 0n);
  const plan = new IndexPlan(world, indexes);
  plan.rebuildAll();
  return [world, plan];
}

export class Store {
  readonly #world: World;
  readonly #indexes: IndexPlan;
  #busy = false;

  constructor(spec: StoreSpec) {
    [this.#world, this.#indexes] = openWorld(spec);
  }

  #idle(): World {
    if (this.#world.crashed || this.#busy) throw new Error("kernel store is busy or crashed");
    return this.#world;
  }

  #guard<R>(fn: (world: World) => R, latchOnThrow = false): R {
    const world = this.#idle();
    this.#busy = true;
    try {
      return fn(world);
    } catch (err) {
      if (latchOnThrow) world.crashed = true;
      throw err;
    } finally {
      this.#busy = false;
    }
  }

  #scoped<V, R>(make: (world: World, scope: Scope) => V, fn: (view: V) => R, latchOnThrow = false): R {
    return this.#guard((world) => {
      const scope: Scope = { open: true };
      try {
        return fn(make(world, scope));
      } finally {
        scope.open = false;
      }
    }, latchOnThrow);
  }

  get clock(): number {
    return this.#idle().clock;
  }

  get sub(): number {
    return this.#idle().sub;
  }

  get seed(): bigint {
    return this.#idle().seed;
  }

  get playerId(): EntityId {
    return this.#world.playerId;
  }

  setClock(clock: number): void {
    this.#guard((world) => world.setClock(clock));
  }

  setSub(sub: number): void {
    this.#guard((world) => world.setSub(sub));
  }

  setActivity(who: EntityId, activity: Activity | undefined): void {
    this.#guard((world) => world.setActivity(who, activity));
  }

  trigger<R>(fn: (v: TriggerView) => R): R {
    return this.#scoped((world, scope) => new TriggerView(world, scope), fn);
  }

  read<R>(pluginId: string, fn: (r: ReadView) => R): R {
    checkPluginId(pluginId);
    return this.#scoped((world, scope) => new ReadView(world, scope, pluginId), fn);
  }

  write<R>(pluginId: string, fn: (w: WriteHandle) => R): R {
    checkPluginId(pluginId);
    return this.#scoped((world, scope) => new WriteHandle(world, scope, pluginId), fn, true);
  }

  refreshIndexes(): void {
    this.#guard(() => this.#indexes.refresh());
  }

  verifyIndexes(): void {
    this.#guard(() => this.#indexes.verify());
  }

  takeChanges(): ReadonlySet<DirtyChange> {
    return this.#guard((world) => {
      this.#indexes.refresh();
      const changes = new Set(world.journal.values());
      world.journal = new Map();
      return changes;
    });
  }

  takeInterrupted(): readonly Interrupted[] {
    return this.#guard((world) => {
      const interrupted = world.interrupted;
      world.interrupted = [];
      return interrupted;
    });
  }

  exportState(): RawGameState {
    return this.#guard((world) => exportWorld(world));
  }

  restoreState(raw: Json): void {
    this.#guard((world) => {
      restoreWorld(world, raw);
      this.#indexes.rebuildAll();
    });
  }
}
