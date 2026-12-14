import {
  checkName,
  checkPluginId,
  type EntityField,
  type EntityId,
  type EntityMap,
  type GlobalField,
  type GlobalMap,
} from "./fields.ts";
import type { IndexDef } from "./indexes.ts";
import { freezeJson, type Json, sameJson } from "./json.ts";
import { deriveKeyedRng, type KeyedRng } from "./rng.ts";
import type { Activity, World } from "./world.ts";

export interface Scope {
  open: boolean;
}

interface Binding {
  readonly world: World;
  readonly scope: Scope;
  readonly pluginId: string;
  readonly level: 0 | 1 | 2;
}

const BINDINGS = new WeakMap<TriggerView, Binding>();

export function scoped<V, R>(make: (scope: Scope) => V, fn: (view: V) => R): R {
  const scope: Scope = { open: true };
  try {
    return fn(make(scope));
  } finally {
    scope.open = false;
  }
}

function bound(view: TriggerView, minLevel: 0 | 1 | 2): Binding {
  const binding = BINDINGS.get(view);
  if (binding === undefined || !binding.scope.open) throw new Error("kernel view used after its scope ended");
  if (binding.world.crashed) throw new Error("kernel store is crashed");
  if (binding.level < minLevel) throw new TypeError("kernel view lacks capability for this operation");
  return binding;
}

function live(view: TriggerView, minLevel: 0 | 1 | 2 = 0): World {
  return bound(view, minLevel).world;
}

export class TriggerView {
  constructor(world: World, scope: Scope, pluginId = "kernel") {
    BINDINGS.set(this, { world, scope, pluginId, level: 0 });
    Object.freeze(this);
  }

  get clock(): number {
    return live(this).clock;
  }

  get playerId(): EntityId {
    return live(this).playerId;
  }

  actors(): readonly EntityId[] {
    return live(this).actorList();
  }

  hasActor(who: EntityId): boolean {
    return live(this).actors.has(who);
  }

  actionOf(who: EntityId): Activity | undefined {
    return live(this).actions.get(who);
  }

  getGlobal<T extends Json>(field: GlobalField<T>): T {
    const stored = live(this).read(field, "globalField", []);
    return (stored === undefined ? field.initial : stored) as T;
  }

  getEntity<T extends Json>(field: EntityField<T>, who: EntityId): T {
    const stored = live(this).read(field, "entityField", [who]);
    return (stored === undefined ? field.initial : stored) as T;
  }

  entityEntries<T extends Json>(field: EntityField<T>): readonly (readonly [EntityId, T])[] {
    return live(this).entries(field, "entityField", []) as (readonly [EntityId, T])[];
  }

  getGlobalMap<T extends Json>(map: GlobalMap<T>, key: string): T | undefined {
    return live(this).read(map, "globalMap", [key]) as T | undefined;
  }

  globalMapEntries<T extends Json>(map: GlobalMap<T>): readonly (readonly [string, T])[] {
    return live(this).entries(map, "globalMap", []) as (readonly [string, T])[];
  }

  getEntityMap<T extends Json>(map: EntityMap<T>, who: EntityId, key: string): T | undefined {
    return live(this).read(map, "entityMap", [who, key]) as T | undefined;
  }

  entityMapEntries<T extends Json>(map: EntityMap<T>, who: EntityId): readonly (readonly [string, T])[] {
    return live(this).entries(map, "entityMap", [who]) as (readonly [string, T])[];
  }

  lookup<T extends Json>(index: IndexDef<T>): T {
    return live(this).lookup(index) as T;
  }
}

export class ReadView extends TriggerView {
  constructor(world: World, scope: Scope, pluginId = "kernel") {
    super(world, scope, pluginId);
    BINDINGS.set(this, { world, scope, pluginId, level: 1 });
  }

  get sub(): number {
    return live(this, 1).sub;
  }

  rng(tag: string, who?: EntityId): KeyedRng {
    const { world, pluginId } = bound(this, 1);
    checkName(tag, "rng tag");
    return deriveKeyedRng(world.seed, world.clock, world.sub, pluginId, tag, who);
  }

  forPlugin(pluginId: string): ReadView {
    const { world, scope } = bound(this, 1);
    checkPluginId(pluginId);
    return new ReadView(world, scope, pluginId);
  }
}

export class WriteHandle extends ReadView {
  constructor(world: World, scope: Scope, pluginId = "kernel") {
    super(world, scope, pluginId);
    BINDINGS.set(this, { world, scope, pluginId, level: 2 });
  }

  override forPlugin(pluginId: string): WriteHandle {
    const { world, scope } = bound(this, 2);
    checkPluginId(pluginId);
    return new WriteHandle(world, scope, pluginId);
  }

  setGlobal<T extends Json>(field: GlobalField<T>, value: NoInfer<T>): void {
    const world = live(this, 2);
    const next = freezeJson(value);
    const stored = world.read(field, "globalField", []);
    const current = stored === undefined ? field.initial : stored;
    if (!sameJson(current, next)) world.write(field, "globalField", [], next);
  }

  setEntity<T extends Json>(field: EntityField<T>, who: EntityId, value: NoInfer<T>): void {
    live(this, 2).write(field, "entityField", [who], value);
  }

  deleteEntity<T extends Json>(field: EntityField<T>, who: EntityId): void {
    live(this, 2).erase(field, "entityField", [who]);
  }

  putGlobalMap<T extends Json>(map: GlobalMap<T>, key: string, value: NoInfer<T>): void {
    live(this, 2).write(map, "globalMap", [key], value);
  }

  deleteGlobalMap<T extends Json>(map: GlobalMap<T>, key: string): void {
    live(this, 2).erase(map, "globalMap", [key]);
  }

  putEntityMap<T extends Json>(map: EntityMap<T>, who: EntityId, key: string, value: NoInfer<T>): void {
    live(this, 2).write(map, "entityMap", [who, key], value);
  }

  deleteEntityMap<T extends Json>(map: EntityMap<T>, who: EntityId, key: string): void {
    live(this, 2).erase(map, "entityMap", [who, key]);
  }

  addActor(who: EntityId): void {
    live(this, 2).addActor(who);
  }

  removeActor(who: EntityId): void {
    live(this, 2).removeActor(who);
  }

  interrupt(who: EntityId): void {
    live(this, 2).interrupt(who);
  }
}
