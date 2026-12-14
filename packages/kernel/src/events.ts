import { checkId, checkPluginId, type EntityId, type WatchTarget } from "./fields.ts";
import { compareKeys } from "./json.ts";
import { scoped, TriggerView, type WriteHandle } from "./views.ts";
import { isTarget, type World } from "./world.ts";

interface EventBase {
  readonly id: string;
  readonly owner: string;
  readonly priority: number;
  readonly watch: readonly WatchTarget[];
}

export interface GlobalEvent extends EventBase {
  readonly scope: "global";
  trigger(v: TriggerView): boolean;
  handle(w: WriteHandle): void;
}

export interface ActorEvent extends EventBase {
  readonly scope: "per-actor";
  trigger(v: TriggerView, actor: EntityId): boolean;
  handle(w: WriteHandle, actor: EntityId): void;
}

export type EventDef = GlobalEvent | ActorEvent;

export type Step = (owner: string, fn: (w: WriteHandle) => void) => void;

export const EVENT_LIMIT = 1000;

interface Hit {
  readonly event: EventDef;
  readonly handle: (w: WriteHandle) => void;
}

export class EventPlan {
  readonly #world: World;
  readonly #ordered: readonly EventDef[];
  readonly #watchers = new Map<WatchTarget, EventDef[]>();

  constructor(world: World, events: readonly EventDef[]) {
    this.#world = world;
    const ids = new Set<string>();
    for (const event of events) {
      checkId(event.id, "event");
      checkPluginId(event.owner);
      if (ids.has(event.id)) throw new Error(`duplicate event ${event.id}`);
      ids.add(event.id);
      if (!Number.isFinite(event.priority)) throw new TypeError(`event ${event.id} needs a finite priority`);
      const scope: string = event.scope;
      if (scope !== "global" && scope !== "per-actor")
        throw new TypeError(`event ${event.id} has unknown scope ${scope}`);
      if (event.watch.length === 0) throw new TypeError(`event ${event.id} must watch at least one target`);
      for (const target of new Set(event.watch)) {
        if (!isTarget(world, target)) throw new Error(`event ${event.id} watches an unregistered target`);
        this.#watchers.set(target, [...(this.#watchers.get(target) ?? []), event]);
      }
    }
    this.#ordered = Object.freeze([...events].sort((a, b) => b.priority - a.priority || compareKeys(a.id, b.id)));
  }

  #wake(live: Set<EventDef>): void {
    const world = this.#world;
    for (const change of world.journal.values()) {
      for (const event of this.#watchers.get(change.target) ?? []) live.add(event);
    }
    world.journal = new Map();
  }

  #test(event: EventDef, fn: (v: TriggerView) => boolean): boolean {
    return scoped((scope) => new TriggerView(this.#world, scope, event.owner), fn);
  }

  #first(live: Set<EventDef>): Hit | undefined {
    for (const event of this.#ordered) {
      if (!live.has(event)) continue;
      if (event.scope === "global") {
        if (this.#test(event, (v) => event.trigger(v))) return { event, handle: (w) => event.handle(w) };
      } else {
        for (const actor of this.#world.actorList()) {
          if (this.#test(event, (v) => event.trigger(v, actor)))
            return { event, handle: (w) => event.handle(w, actor) };
        }
      }
      live.delete(event);
    }
    return undefined;
  }

  drain(boot: boolean, step: Step): void {
    const live = new Set<EventDef>(boot ? this.#ordered : []);
    this.#wake(live);
    for (let fired = 0; ; fired++) {
      const hit = this.#first(live);
      if (hit === undefined) return;
      if (fired === EVENT_LIMIT) {
        throw new Error(`kernel events did not settle after ${EVENT_LIMIT} firings (last ${hit.event.id})`);
      }
      step(hit.event.owner, hit.handle);
      this.#wake(live);
    }
  }
}
