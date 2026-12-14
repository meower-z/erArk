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
}

const BINDINGS = new WeakMap<TriggerView, Binding>();

function bound(view: TriggerView): Binding {
  const binding = BINDINGS.get(view);
  if (binding === undefined || !binding.scope.open) throw new Error("kernel view used after its scope ended");
  return binding;
}

function live(view: TriggerView): World {
  return bound(view).world;
}

export class TriggerView {
  constructor(world: World, scope: Scope, pluginId = "kernel") {
    BINDINGS.set(this, { world, scope, pluginId });
    Object.freeze(this);
  }

  get clock(): number {
    return live(this).clock;
  }

  get sub(): number {
    return live(this).sub;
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
    return (live(this).read(field, []) ?? field.initial) as T;
  }

  getEntity<T extends Json>(field: EntityField<T>, who: EntityId): T {
    return (live(this).read(field, [who]) ?? field.initial) as T;
  }

  entityEntries<T extends Json>(field: EntityField<T>): readonly (readonly [EntityId, T])[] {
    return live(this).entries(field, []) as (readonly [EntityId, T])[];
  }

  getGlobalMap<T extends Json>(map: GlobalMap<T>, key: string): T | undefined {
    return live(this).read(map, [key]) as T | undefined;
  }

  globalMapEntries<T extends Json>(map: GlobalMap<T>): readonly (readonly [string, T])[] {
    return live(this).entries(map, []) as (readonly [string, T])[];
  }

  getEntityMap<T extends Json>(map: EntityMap<T>, who: EntityId, key: string): T | undefined {
    return live(this).read(map, [who, key]) as T | undefined;
  }

  entityMapEntries<T extends Json>(map: EntityMap<T>, who: EntityId): readonly (readonly [string, T])[] {
    return live(this).entries(map, [who]) as (readonly [string, T])[];
  }

  lookup<T extends Json>(index: IndexDef<T>): T {
    return live(this).lookup(index) as T;
  }
}

export class ReadView extends TriggerView {
  rng(tag: string, who?: EntityId): KeyedRng {
    const { world, pluginId } = bound(this);
    checkName(tag, "rng tag");
    return deriveKeyedRng(world.seed, world.clock, world.sub, pluginId, tag, who);
  }

  forPlugin(pluginId: string): ReadView {
    const { world, scope } = bound(this);
    checkPluginId(pluginId);
    return new ReadView(world, scope, pluginId);
  }
}

export class WriteHandle extends ReadView {
  override forPlugin(pluginId: string): WriteHandle {
    const { world, scope } = bound(this);
    checkPluginId(pluginId);
    return new WriteHandle(world, scope, pluginId);
  }

  setGlobal<T extends Json>(field: GlobalField<T>, value: NoInfer<T>): void {
    const world = live(this);
    const next = freezeJson(value);
    if (!sameJson(world.read(field, []) ?? field.initial, next)) world.write(field, [], next);
  }

  setEntity<T extends Json>(field: EntityField<T>, who: EntityId, value: NoInfer<T>): void {
    live(this).write(field, [who], value);
  }

  deleteEntity<T extends Json>(field: EntityField<T>, who: EntityId): void {
    live(this).erase(field, [who]);
  }

  putGlobalMap<T extends Json>(map: GlobalMap<T>, key: string, value: NoInfer<T>): void {
    live(this).write(map, [key], value);
  }

  deleteGlobalMap<T extends Json>(map: GlobalMap<T>, key: string): void {
    live(this).erase(map, [key]);
  }

  putEntityMap<T extends Json>(map: EntityMap<T>, who: EntityId, key: string, value: NoInfer<T>): void {
    live(this).write(map, [who, key], value);
  }

  deleteEntityMap<T extends Json>(map: EntityMap<T>, who: EntityId, key: string): void {
    live(this).erase(map, [who, key]);
  }

  addActor(who: EntityId): void {
    live(this).addActor(who);
  }

  removeActor(who: EntityId): void {
    live(this).removeActor(who);
  }

  interrupt(who: EntityId): void {
    live(this).interrupt(who);
  }
}
