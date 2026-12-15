import { type EventDef, EventPlan } from "./events.ts";
import { type AnyField, type AnyIndex, type AnyMap, checkId, checkPluginId, type EntityId } from "./fields.ts";
import { checkIndex, IndexPlan } from "./indexes.ts";
import { freezeJson, type Json } from "./json.ts";
import { exportWorld, type RawGameState, restoreWorld } from "./raw.ts";
import { checkSeed } from "./rng.ts";
import { ReadView, scoped, TriggerView, WriteHandle } from "./views.ts";
import { type Activity, World } from "./world.ts";

export interface ActionCall {
  readonly action: string;
  readonly args?: Json;
}

export interface ActionDef {
  readonly id: string;
  readonly owner: string;
  duration(r: ReadView, actor: EntityId, args: Json): number;
  start?(w: WriteHandle, actor: EntityId, activity: Activity): void;
  end(w: WriteHandle, actor: EntityId, activity: Activity): void;
}

export interface CommandDef {
  readonly id: string;
  readonly owner: string;
  run(w: WriteHandle, params: Json): void;
}

export interface InitHook {
  readonly owner: string;
  run(w: WriteHandle): void;
}

export interface TimeHook {
  readonly owner: string;
  run(w: WriteHandle, from: number, to: number): void;
}

export type ClampTime = (v: TriggerView, from: number, to: number) => number;
export type DecideNpc = (r: ReadView, actor: EntityId) => ActionCall | null;

export interface KernelSpec {
  readonly playerId: EntityId;
  readonly seed?: bigint;
  readonly fields?: readonly AnyField[];
  readonly maps?: readonly AnyMap[];
  readonly indexes?: readonly AnyIndex[];
  readonly actions: readonly ActionDef[];
  readonly commands?: readonly CommandDef[];
  readonly events?: readonly EventDef[];
  readonly onTimeElapse?: readonly TimeHook[];
  readonly clampTimeElapse?: readonly ClampTime[];
  readonly decideNpc?: DecideNpc;
}

export interface ActorActivity {
  readonly who: EntityId;
  readonly activity: Activity;
}

export interface TurnReport {
  readonly started: readonly ActorActivity[];
  readonly settled: readonly ActorActivity[];
  readonly interrupted: readonly ActorActivity[];
}

function ofKinds<T extends { readonly kind: string }>(
  items: readonly T[],
  kinds: readonly string[],
  what: string,
): T[] {
  for (const item of items) if (!kinds.includes(item.kind)) throw new TypeError(`${what} cannot hold a ${item.kind}`);
  return [...items];
}

function byId<T extends { readonly id: string; readonly owner: string }>(
  items: readonly T[],
  what: string,
): ReadonlyMap<string, T> {
  const out = new Map<string, T>();
  for (const item of items) {
    checkId(item.id, what);
    checkPluginId(item.owner);
    if (out.has(item.id)) throw new Error(`duplicate ${what} ${item.id}`);
    out.set(item.id, item);
  }
  return out;
}

function owned<T extends { readonly owner: string }>(hooks: readonly T[]): readonly T[] {
  for (const hook of hooks) checkPluginId(hook.owner);
  return Object.freeze([...hooks]);
}

export class Kernel {
  readonly #world: World;
  readonly #indexes: IndexPlan;
  readonly #events: EventPlan;
  readonly #actions: ReadonlyMap<string, ActionDef>;
  readonly #commands: ReadonlyMap<string, CommandDef>;
  readonly #elapse: readonly TimeHook[];
  readonly #clamps: readonly ClampTime[];
  readonly #decide: DecideNpc | undefined;
  #busy = false;
  #ready = false;
  #started: ActorActivity[] = [];
  #settled: ActorActivity[] = [];

  constructor(spec: KernelSpec) {
    const fields = ofKinds(spec.fields ?? [], ["globalField", "entityField"], "fields");
    const maps = ofKinds(spec.maps ?? [], ["globalMap", "entityMap"], "maps");
    const indexes = ofKinds(spec.indexes ?? [], ["index"], "indexes");
    for (const index of indexes) checkIndex(index);
    this.#world = new World(spec.playerId, [...fields, ...maps, ...indexes]);
    this.#world.seed = checkSeed(spec.seed ?? 0n);
    this.#indexes = new IndexPlan(this.#world, indexes);
    this.#events = new EventPlan(this.#world, spec.events ?? []);
    this.#actions = byId(spec.actions, "action");
    this.#commands = byId(spec.commands ?? [], "command");
    this.#elapse = owned(spec.onTimeElapse ?? []);
    this.#clamps = Object.freeze([...(spec.clampTimeElapse ?? [])]);
    this.#decide = spec.decideNpc;
    this.#indexes.rebuildAll();
  }

  get crashed(): boolean {
    return this.#world.crashed;
  }

  #enter(): World {
    if (this.#world.crashed) throw new Error("kernel is crashed");
    if (this.#busy) throw new Error("kernel is busy");
    return this.#world;
  }

  #guard<R>(fn: (world: World) => R): R {
    const world = this.#enter();
    this.#busy = true;
    try {
      return fn(world);
    } finally {
      this.#busy = false;
    }
  }

  #op(check: () => void, run: () => void): TurnReport {
    const world = this.#enter();
    check();
    this.#busy = true;
    this.#started = [];
    this.#settled = [];
    try {
      run();
    } catch (err) {
      world.crashed = true;
      throw err;
    } finally {
      this.#busy = false;
    }
    const interrupted = world.interrupted;
    world.interrupted = [];
    return Object.freeze({
      started: Object.freeze(this.#started),
      settled: Object.freeze(this.#settled),
      interrupted: Object.freeze(interrupted),
    });
  }

  #idle(): void {
    if (!this.#ready) throw new Error("kernel needs setup or restoreState first");
    if (this.#world.actions.has(this.#world.playerId)) throw new Error("the player is not idle");
  }

  #action(id: string): ActionDef {
    const def = this.#actions.get(id);
    if (def === undefined) throw new Error(`unknown action ${id}`);
    return def;
  }

  #command(id: string): CommandDef {
    const def = this.#commands.get(id);
    if (def === undefined) throw new Error(`unknown command ${id}`);
    return def;
  }

  #write(owner: string, fn: (w: WriteHandle) => void): void {
    scoped((scope) => new WriteHandle(this.#world, scope, owner), fn);
    if (this.#world.crashed) throw new Error("kernel is crashed");
  }

  #commit(): void {
    this.#indexes.refresh();
    this.#world.setSub(this.#world.sub + 1);
  }

  readonly #step = (owner: string, fn: (w: WriteHandle) => void): void => {
    this.#write(owner, fn);
    this.#commit();
  };

  #run(body: () => void, boot = false): void {
    body();
    this.#commit();
    this.#events.drain(boot, this.#step);
  }

  #begin(who: EntityId, call: ActionCall): void {
    const world = this.#world;
    const def = this.#action(call.action);
    const args = freezeJson(call.args ?? null);
    const duration = scoped(
      (scope) => new ReadView(world, scope, def.owner),
      (r) => def.duration(r, who, args),
    );
    if (!Number.isSafeInteger(duration) || duration < 1) {
      throw new RangeError(`action ${def.id} duration must be an integer >= 1: ${duration}`);
    }
    world.setSub(world.sub + 1);
    this.#run(() =>
      this.#write(def.owner, (w) => {
        world.setActivity(who, { action: def.id, args, start: world.clock, end: world.clock + duration });
        const activity = world.actions.get(who) as Activity;
        this.#started.push(Object.freeze({ who, activity }));
        def.start?.(w, who, activity);
      }),
    );
  }

  #pickNpcs(untilPlayerIdle: boolean): void {
    const decide = this.#decide;
    const world = this.#world;
    if (decide === undefined) return;
    for (const who of world.actorList()) {
      if (untilPlayerIdle && !world.actions.has(world.playerId)) return;
      if (who === world.playerId || !world.actors.has(who) || world.actions.has(who)) continue;
      const call = scoped(
        (scope) => new ReadView(world, scope),
        (r) => decide(r, who),
      );
      if (call !== null) this.#begin(who, call);
    }
  }

  #advance(): void {
    const world = this.#world;
    const from = world.clock;
    let to = Math.min(...[...world.actions.values()].map((act) => act.end));
    for (const clamp of this.#clamps) {
      const next = scoped(
        (scope) => new TriggerView(world, scope),
        (v) => clamp(v, from, to),
      );
      if (!Number.isSafeInteger(next) || next <= from || next > to) {
        throw new RangeError(`clampTimeElapse must return an integer in (${from}, ${to}]: ${next}`);
      }
      to = next;
    }
    this.#run(() => {
      world.setClock(to);
      world.setSub(0);
      this.#indexes.refresh();
      for (const hook of this.#elapse) this.#write(hook.owner, (w) => hook.run(w, from, to));
    });
  }

  #settleDue(): void {
    const world = this.#world;
    const player = world.playerId;
    for (const who of [player, ...world.actorList().filter((id) => id !== player)]) {
      const activity = world.actions.get(who);
      if (activity === undefined || activity.end > world.clock) continue;
      const def = this.#action(activity.action);
      this.#run(() =>
        this.#write(def.owner, (w) => {
          world.setActivity(who, undefined);
          this.#settled.push(Object.freeze({ who, activity }));
          def.end(w, who, activity);
        }),
      );
    }
  }

  setup(hooks: readonly InitHook[] = []): TurnReport {
    const ordered = owned(hooks);
    return this.#op(
      () => {
        if (this.#ready) throw new Error("kernel is already set up");
      },
      () => {
        this.#ready = true;
        this.#run(() => {
          for (const hook of ordered) this.#write(hook.owner, (w) => hook.run(w));
        }, true);
        this.#pickNpcs(false);
      },
    );
  }

  play(call: ActionCall): TurnReport {
    return this.#op(
      () => {
        this.#idle();
        this.#action(call.action);
        freezeJson(call.args ?? null);
      },
      () => {
        const world = this.#world;
        this.#begin(world.playerId, call);
        while (world.actions.has(world.playerId)) {
          this.#pickNpcs(true);
          if (!world.actions.has(world.playerId)) break;
          this.#advance();
          this.#settleDue();
        }
      },
    );
  }

  runCommand(id: string, params: Json = null): TurnReport {
    return this.#op(
      () => {
        this.#idle();
        this.#command(id);
        freezeJson(params);
      },
      () => {
        const command = this.#command(id);
        const frozen = freezeJson(params);
        this.#run(() => this.#write(command.owner, (w) => command.run(w, frozen)));
      },
    );
  }

  read<R>(pluginId: string, fn: (r: ReadView) => R): R {
    checkPluginId(pluginId);
    return this.#guard((world) => scoped((scope) => new ReadView(world, scope, pluginId), fn));
  }

  exportState(): RawGameState {
    return this.#guard((world) => exportWorld(world));
  }

  restoreState(raw: Json): void {
    this.#guard((world) => {
      const scratch = new World(world.playerId, [...world.registry.values()]);
      restoreWorld(scratch, raw);
      if (scratch.actions.has(world.playerId)) throw new Error("raw state must have an idle player");
      for (const activity of scratch.actions.values()) this.#action(activity.action);
      restoreWorld(world, raw);
      this.#indexes.rebuildAll();
      this.#ready = true;
    });
  }

  verifyIndexes(): void {
    this.#guard(() => this.#indexes.verify());
  }
}

export function createKernel(spec: KernelSpec): Kernel {
  return new Kernel(spec);
}
