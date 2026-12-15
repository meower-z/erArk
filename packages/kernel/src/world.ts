import {
  type AnyField,
  type AnyIndex,
  type AnyMap,
  checkName,
  type DirtyChange,
  type EntityId,
  WATCH_ACTIONS,
  WATCH_CLOCK,
  WATCH_ROSTER,
  type WatchTarget,
} from "./fields.ts";
import { compareKeys, freezeJson, type Json, sameJson } from "./json.ts";

export type Activity = {
  readonly action: string;
  readonly args: Json;
  readonly start: number;
  readonly end: number;
};

export interface Interrupted {
  readonly who: EntityId;
  readonly activity: Activity;
}

export type Stored = AnyField | AnyMap;
export type Node = Map<string, Node | Json>;

export const DEPTH: { readonly [kind in Stored["kind"]]: number } = {
  globalField: 0,
  entityField: 1,
  globalMap: 1,
  entityMap: 2,
};

function changeKey(change: DirtyChange): string {
  const target = change.target;
  const tag = "id" in target ? target.id : `$${target.kind}`;
  return JSON.stringify([tag, change.who ?? null, change.key ?? null]);
}

function changeOf(target: Stored, path: readonly string[]): DirtyChange {
  const who = target.kind === "entityField" || target.kind === "entityMap" ? path[0] : undefined;
  const key = target.kind === "globalMap" || target.kind === "entityMap" ? path[path.length - 1] : undefined;
  return Object.freeze({ target, ...(who === undefined ? {} : { who }), ...(key === undefined ? {} : { key }) });
}

export function checkActivity(activity: Activity): Activity {
  const frozen = freezeJson<Json>(activity) as Activity;
  const keys = Object.keys(frozen);
  if (keys.length !== 4 || !["action", "args", "start", "end"].every((k) => keys.includes(k))) {
    throw new TypeError("activity must have exactly action, args, start and end");
  }
  checkName(frozen.action, "activity action");
  if (
    !Number.isSafeInteger(frozen.start) ||
    !Number.isSafeInteger(frozen.end) ||
    frozen.start < 0 ||
    frozen.start >= frozen.end
  ) {
    throw new RangeError("activity needs integers 0 <= start < end");
  }
  return frozen;
}

export class World {
  readonly playerId: EntityId;
  readonly registry = new Map<string, Stored | AnyIndex>();
  seed = 0n;
  clock = 0;
  sub = 0;
  actors = new Set<EntityId>();
  actions = new Map<EntityId, Activity>();
  tables: Node = new Map();
  indexValues = new Map<string, Json>();
  pendingIndex = new Map<string, DirtyChange>();
  journal = new Map<string, DirtyChange>();
  interrupted: Interrupted[] = [];
  crashed = false;
  refresh: () => void = () => {};
  #actorList: readonly EntityId[] | undefined;

  constructor(playerId: EntityId, described: readonly (Stored | AnyIndex)[]) {
    checkName(playerId, "player id");
    this.playerId = playerId;
    this.actors.add(playerId);
    for (const item of described) {
      const prior = this.registry.get(item.id);
      if (prior !== undefined) throw new Error(`duplicate kernel id ${item.id} (${prior.kind} and ${item.kind})`);
      this.registry.set(item.id, item);
    }
  }

  require<D extends Stored | AnyIndex>(item: D): D {
    if (this.registry.get(item.id) !== item)
      throw new Error(`${item.kind} ${item.id} is not registered with this kernel`);
    return item;
  }

  mark(change: DirtyChange): void {
    const key = changeKey(change);
    this.pendingIndex.set(key, change);
    this.journal.set(key, change);
  }

  markIndex(index: AnyIndex, local: Map<string, DirtyChange>): void {
    const change: DirtyChange = Object.freeze({ target: index });
    const key = changeKey(change);
    local.set(key, change);
    this.journal.set(key, change);
  }

  #node(target: Stored, kind: Stored["kind"], path: readonly string[], leaf: boolean): Node | Json | undefined {
    const registered = this.require(target);
    if (registered.kind !== kind || path.length !== DEPTH[kind] - (leaf ? 0 : 1)) {
      throw new TypeError(`${target.kind} ${target.id} used through the wrong accessor`);
    }
    let node: Node | Json | undefined = this.tables.get(target.id);
    for (const step of path) node = node instanceof Map ? node.get(step) : undefined;
    return node;
  }

  read(target: Stored, kind: Stored["kind"], path: readonly string[]): Json | undefined {
    const node = this.#node(target, kind, path, true);
    return node instanceof Map ? undefined : node;
  }

  entries(target: Stored, kind: Stored["kind"], path: readonly string[]): (readonly [string, Json])[] {
    const node = this.#node(target, kind, path, false);
    if (!(node instanceof Map)) return [];
    return ([...node] as [string, Json][]).sort((a, b) => compareKeys(a[0], b[0]));
  }

  write(target: Stored, kind: Stored["kind"], path: readonly string[], value: Json): void {
    for (const step of path) checkName(step, `${target.id} key`);
    const next = freezeJson(value);
    const prev = this.read(target, kind, path);
    if (prev !== undefined && sameJson(prev, next)) return;
    let node = this.tables;
    let key = target.id;
    for (const step of path) {
      const child = node.get(key);
      const inner: Node = child instanceof Map ? child : new Map();
      node.set(key, inner);
      node = inner;
      key = step;
    }
    node.set(key, next);
    this.mark(changeOf(target, path));
  }

  erase(target: Stored, kind: Stored["kind"], path: readonly string[]): void {
    if (this.read(target, kind, path) === undefined) return;
    const trail: [Node, string][] = [];
    let node = this.tables;
    for (const key of [target.id, ...path]) {
      trail.push([node, key]);
      node = node.get(key) as Node;
    }
    for (const [parent, key] of trail.reverse()) {
      const child = parent.get(key);
      if (child instanceof Map && child.size > 0) break;
      parent.delete(key);
    }
    this.mark(changeOf(target, path));
  }

  lookup(index: AnyIndex): Json {
    if (index.kind !== "index")
      throw new TypeError(`${String((index as { kind?: unknown }).kind)} ${index.id} is not an index`);
    this.require(index);
    this.refresh();
    if (!this.indexValues.has(index.id)) throw new Error(`index ${index.id} is not initialized`);
    return this.indexValues.get(index.id) as Json;
  }

  setClock(clock: number): void {
    if (!Number.isSafeInteger(clock) || clock < this.clock) throw new RangeError(`clock cannot move to ${clock}`);
    if (clock === this.clock) return;
    for (const [who, act] of this.actions) {
      if (clock > act.end) throw new RangeError(`clock ${clock} passes ${who} activity end ${act.end}`);
    }
    this.clock = clock;
    this.mark(Object.freeze({ target: WATCH_CLOCK }));
  }

  setSub(sub: number): void {
    if (!Number.isSafeInteger(sub) || sub < 0) throw new RangeError(`bad sub ${sub}`);
    this.sub = sub;
  }

  actorList(): readonly EntityId[] {
    this.#actorList ??= Object.freeze([...this.actors].sort(compareKeys));
    return this.#actorList;
  }

  replaceActors(actors: readonly EntityId[]): void {
    this.actors = new Set(actors);
    this.#actorList = undefined;
  }

  addActor(who: EntityId): void {
    checkName(who, "actor id");
    if (this.actors.has(who)) return;
    this.actors.add(who);
    this.#actorList = undefined;
    this.mark(Object.freeze({ target: WATCH_ROSTER, who }));
  }

  removeActor(who: EntityId): void {
    if (who === this.playerId) throw new Error("the player cannot leave the roster");
    if (!this.actors.has(who)) return;
    this.interrupt(who);
    this.actors.delete(who);
    this.#actorList = undefined;
    this.mark(Object.freeze({ target: WATCH_ROSTER, who }));
  }

  setActivity(who: EntityId, activity: Activity | undefined): void {
    if (!this.actors.has(who)) throw new Error(`${who} is not an actor`);
    const prev = this.actions.get(who);
    if (activity === undefined) {
      if (prev === undefined) return;
      this.actions.delete(who);
    } else {
      const next = checkActivity(activity);
      if (next.start > this.clock || next.end <= this.clock) {
        throw new RangeError(`activity for ${who} must span clock ${this.clock}`);
      }
      if (prev !== undefined && sameJson(prev, next)) return;
      this.actions.set(who, next);
    }
    this.mark(Object.freeze({ target: WATCH_ACTIONS, who }));
  }

  interrupt(who: EntityId): void {
    const activity = this.actions.get(who);
    if (activity === undefined) return;
    this.setActivity(who, undefined);
    this.interrupted.push(Object.freeze({ who, activity }));
  }
}

export function isTarget(world: World, target: WatchTarget): boolean {
  return "id" in target
    ? world.registry.get(target.id) === target
    : [WATCH_CLOCK, WATCH_ROSTER, WATCH_ACTIONS].includes(target);
}
