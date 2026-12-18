import {
  type Assembly,
  type Contribution,
  contribute,
  definePoint,
  type OwnedContribution,
  type Point,
} from "@erark/base";
import {
  type ActionCall,
  type Activity,
  type AnyField,
  type AnyIndex,
  type AnyMap,
  createKernel,
  type DecideNpc,
  type EntityId,
  type EventDef,
  freezeJson,
  type Json,
  type Kernel,
  type ReadView,
  type TriggerView,
  type TurnReport,
  type WatchTarget,
  type WriteHandle,
} from "@erark/kernel";
import type {
  Choice,
  ClientMsg,
  DeltaEntry,
  Frame,
  RpcResult,
  Snapshot,
  StoryPacket,
  SummaryPacket,
  TurnPacket,
  ViewKey,
} from "@erark/protocol";

export type TimeFn = (w: WriteHandle, from: number, to: number, assembly: Assembly) => void;
export type ClampTimeFn = (v: TriggerView, from: number, to: number, assembly: Assembly) => number;
export type DecideNpcFn = (r: ReadView, actor: EntityId, assembly: Assembly) => ActionCall | null;
export type NewGameHook = (w: WriteHandle, assembly: Assembly) => void;
export type ViewBuilder<T extends Json = Json> = (r: ReadView, assembly: Assembly) => T;
export interface ActionContribution {
  readonly duration: (r: ReadView, actor: EntityId, args: Json, assembly: Assembly) => number;
  readonly start?: (w: WriteHandle, actor: EntityId, activity: Activity, assembly: Assembly) => void;
  readonly end: (w: WriteHandle, actor: EntityId, activity: Activity, assembly: Assembly) => void;
}
export interface CommandContribution {
  readonly run: (w: WriteHandle, params: Json, assembly: Assembly) => void;
}
interface EventContributionBase {
  readonly priority: number;
  readonly watch: readonly WatchTarget[];
}
export interface GlobalEventContribution extends EventContributionBase {
  readonly scope: "global";
  readonly trigger: (v: TriggerView, assembly: Assembly) => boolean;
  readonly handle: (w: WriteHandle, assembly: Assembly) => void;
}
export interface ActorEventContribution extends EventContributionBase {
  readonly scope: "per-actor";
  readonly trigger: (v: TriggerView, actor: EntityId, assembly: Assembly) => boolean;
  readonly handle: (w: WriteHandle, actor: EntityId, assembly: Assembly) => void;
}
export type EventContribution = GlobalEventContribution | ActorEventContribution;
export type Instruction =
  | {
      readonly id: string;
      readonly label: string;
      readonly kind?: "action";
      readonly action: string;
      readonly args?: Json;
    }
  | {
      readonly id: string;
      readonly label: string;
      readonly kind: "command";
      readonly command: string;
      readonly params?: Json;
    };
export type InstructionProvider = (r: ReadView, assembly: Assembly) => readonly Instruction[];
export interface StatReading {
  readonly target: string;
  readonly targetName: string;
  readonly stat: string;
  readonly label: string;
  readonly value: number;
}
export type StatCollector = (r: ReadView, assembly: Assembly) => readonly StatReading[];
export interface NarrateContext {
  readonly instruction: Instruction;
  readonly report: TurnReport;
  readonly beforeNow: number;
  readonly afterNow: number;
  readonly deltas: readonly DeltaEntry[];
}
export type Narrator = (
  r: ReadView,
  ctx: NarrateContext,
  assembly: Assembly,
) => StoryPacket | readonly StoryPacket[] | null | undefined;
export interface SessionOptions {
  readonly assembly: Assembly;
  readonly playerId?: EntityId;
  readonly seed?: bigint;
}

export const FIELDS: Point<AnyField> = definePoint<AnyField>("kernel.fields");
export const MAPS: Point<AnyMap> = definePoint<AnyMap>("kernel.maps");
export const INDEXES: Point<AnyIndex> = definePoint<AnyIndex>("kernel.indexes");
export const ACTIONS: Point<ActionContribution> = definePoint<ActionContribution>("kernel.actions");
export const COMMANDS: Point<CommandContribution> = definePoint<CommandContribution>("kernel.commands");
export const EVENTS: Point<EventContribution> = definePoint<EventContribution>("kernel.events");
export const ON_TIME_ELAPSE: Point<TimeFn> = definePoint<TimeFn>("kernel.on_time_elapse");
export const CLAMP_TIME_ELAPSE: Point<ClampTimeFn> = definePoint<ClampTimeFn>("kernel.clamp_time_elapse");
export const DECIDE_NPC: Point<DecideNpcFn> = definePoint<DecideNpcFn>("kernel.decide_npc");
export const NEW_GAME: Point<NewGameHook> = definePoint<NewGameHook>("session.new_game");
export const VIEWS: Point<ViewBuilder> = definePoint<ViewBuilder>("session.views");
export const INSTRUCTIONS: Point<InstructionProvider> = definePoint<InstructionProvider>("session.instructions");
export const STATS: Point<StatCollector> = definePoint<StatCollector>("session.stats");
export const NARRATE: Point<Narrator> = definePoint<Narrator>("session.narrate");

export function contributeView<T extends Json>(key: ViewKey<T>, build: ViewBuilder<T>): Contribution<ViewBuilder> {
  return contribute(VIEWS, key.id, build);
}

function checkKey(pid: string, key: string, pointId: string): void {
  if (key !== pid && !key.startsWith(`${pid}.`)) {
    throw new Error(`Plugin "${pid}" contributed key "${key}" to "${pointId}" without "${pid}." prefix`);
  }
}

function checkDesc(pid: string, key: string, id: string, pointId: string): void {
  checkKey(pid, key, pointId);
  if (!id.startsWith(`${pid}.`)) {
    throw new Error(`Plugin "${pid}" contributed "${id}" to "${pointId}" without "${pid}." prefix`);
  }
}

function collect<T>(
  assembly: Assembly,
  point: Point<T>,
  validate: (pid: string, key: string, pointId: string, value: NoInfer<T>) => void,
): readonly OwnedContribution<T>[] {
  const entries = assembly.contributions(point);
  for (const { owner, key, value } of entries) validate(owner, key, point.id, value);
  return entries;
}

function collectStats(
  r: ReadView,
  collectors: readonly OwnedContribution<StatCollector>[],
  assembly: Assembly,
): Map<string, StatReading> {
  const out = new Map<string, StatReading>();
  for (const { owner, value } of collectors) {
    for (const reading of value(r.forPlugin(owner), assembly)) {
      if (!Number.isFinite(reading.value)) throw new TypeError(`Non-finite stat ${reading.target}:${reading.stat}`);
      const key = `${reading.target}\0${reading.stat}`;
      if (out.has(key)) throw new Error(`Duplicate stat reading for ${reading.target}:${reading.stat}`);
      out.set(key, reading);
    }
  }
  return out;
}

function diffStats(before: ReadonlyMap<string, StatReading>, after: ReadonlyMap<string, StatReading>): DeltaEntry[] {
  const deltas: DeltaEntry[] = [];
  for (const [key, cur] of after) {
    const prev = before.get(key);
    if (prev !== undefined && prev.value !== cur.value) {
      deltas.push({
        target: cur.target,
        targetName: cur.targetName,
        stat: cur.stat,
        label: cur.label,
        before: prev.value,
        after: cur.value,
        delta: cur.value - prev.value,
      });
    }
  }
  return deltas;
}

function normalizeStories(raw: StoryPacket | readonly StoryPacket[] | null | undefined): StoryPacket[] {
  if (raw === null || raw === undefined) return [];
  return (Array.isArray(raw) ? raw : [raw]).map((item) => {
    const frozen = freezeJson(item as unknown as Json) as unknown as StoryPacket;
    if (frozen.kind !== "story" || ((frozen.notice?.length ?? 0) === 0 && (frozen.story?.length ?? 0) === 0)) {
      throw new Error("NARRATE must return a StoryPacket with non-empty notice or story");
    }
    return frozen;
  });
}

function bindEvent(owner: string, key: string, value: EventContribution, assembly: Assembly): EventDef {
  const { priority, watch } = value;
  return value.scope === "global"
    ? {
        id: key,
        owner,
        priority,
        watch,
        scope: "global",
        trigger: (v) => value.trigger(v, assembly),
        handle: (w) => value.handle(w, assembly),
      }
    : {
        id: key,
        owner,
        priority,
        watch,
        scope: "per-actor",
        trigger: (v, actor) => value.trigger(v, actor, assembly),
        handle: (w, actor) => value.handle(w, actor, assembly),
      };
}

export class Session {
  readonly enabledPlugins: readonly string[];
  readonly #assembly: Assembly;
  readonly #kernel: Kernel;
  readonly #views: readonly OwnedContribution<ViewBuilder>[];
  readonly #instructions: readonly OwnedContribution<InstructionProvider>[];
  readonly #stats: readonly OwnedContribution<StatCollector>[];
  readonly #narrators: readonly OwnedContribution<Narrator>[];
  readonly #history: TurnPacket[] = [];
  readonly #packetTurns: number[] = [];
  #rev = 0;
  #crashed = false;
  #snapshot: Snapshot;
  #available = new Map<string, Instruction>();

  constructor(options: SessionOptions) {
    const { assembly } = options;
    const deciders = collect(assembly, DECIDE_NPC, checkKey);
    const decideNpc: DecideNpc | undefined =
      deciders.length === 0
        ? undefined
        : (r, actor) => {
            for (const { owner, value } of deciders) {
              const call = value(r.forPlugin(owner), actor, assembly);
              if (call !== null) return call;
            }
            return null;
          };

    this.enabledPlugins = Object.freeze(assembly.plugins.map((p) => p.id));
    this.#assembly = assembly;
    this.#views = collect(assembly, VIEWS, (pid, key, pointId) => checkDesc(pid, key, key, pointId));
    this.#instructions = collect(assembly, INSTRUCTIONS, checkKey);
    this.#stats = collect(assembly, STATS, checkKey);
    this.#narrators = collect(assembly, NARRATE, checkKey);
    this.#kernel = createKernel({
      playerId: options.playerId ?? "player",
      ...(options.seed === undefined ? {} : { seed: options.seed }),
      fields: collect(assembly, FIELDS, (pid, key, pointId, v) => checkDesc(pid, key, v.id, pointId)).map(
        (e) => e.value,
      ),
      maps: collect(assembly, MAPS, (pid, key, pointId, v) => checkDesc(pid, key, v.id, pointId)).map((e) => e.value),
      indexes: collect(assembly, INDEXES, (pid, key, pointId, v) => checkDesc(pid, key, v.id, pointId)).map(
        (e) => e.value,
      ),
      actions: collect(assembly, ACTIONS, (pid, key, pointId) => checkDesc(pid, key, key, pointId)).map(
        ({ owner, key, value: { duration, start, end } }) => ({
          id: key,
          owner,
          duration: (r, actor, args) => duration(r, actor, args, assembly),
          ...(start === undefined ? {} : { start: (w, actor, act) => start(w, actor, act, assembly) }),
          end: (w, actor, act) => end(w, actor, act, assembly),
        }),
      ),
      commands: collect(assembly, COMMANDS, (pid, key, pointId) => checkDesc(pid, key, key, pointId)).map(
        ({ owner, key, value }) => ({ id: key, owner, run: (w, params) => value.run(w, params, assembly) }),
      ),
      events: collect(assembly, EVENTS, (pid, key, pointId) => checkDesc(pid, key, key, pointId)).map(
        ({ owner, key, value }) => bindEvent(owner, key, value, assembly),
      ),
      onTimeElapse: collect(assembly, ON_TIME_ELAPSE, checkKey).map(({ owner, value }) => ({
        owner,
        run: (w, from, to) => value(w, from, to, assembly),
      })),
      clampTimeElapse: collect(assembly, CLAMP_TIME_ELAPSE, checkKey).map(
        ({ value }) =>
          (v, from, to) =>
            value(v, from, to, assembly),
      ),
      ...(decideNpc === undefined ? {} : { decideNpc }),
    });
    this.#kernel.setup(
      collect(assembly, NEW_GAME, checkKey).map(({ owner, value }) => ({ owner, run: (w) => value(w, assembly) })),
    );
    const initial = this.#buildSnapshot(0);
    this.#snapshot = initial.snapshot;
    this.#available = initial.available;
  }

  get crashed(): boolean {
    return this.#crashed || this.#kernel.crashed;
  }

  get snapshot(): Snapshot {
    return this.#snapshot;
  }

  get history(): readonly TurnPacket[] {
    return Object.freeze([...this.#history]);
  }

  #buildSnapshot(rev: number): { readonly snapshot: Snapshot; readonly available: Map<string, Instruction> } {
    return this.#kernel.read("session", (r) => {
      const views: Record<string, Json> = {};
      for (const { owner, key, value } of this.#views) {
        views[key] = freezeJson(value(r.forPlugin(owner), this.#assembly));
      }
      const available = new Map<string, Instruction>();
      const choices: Choice[] = [];
      for (const { owner, value } of this.#instructions) {
        for (const inst of value(r.forPlugin(owner), this.#assembly)) {
          if (available.has(inst.id)) throw new Error(`Duplicate instruction id "${inst.id}"`);
          available.set(inst.id, inst);
          choices.push(Object.freeze({ id: inst.id, label: inst.label }));
        }
      }
      return {
        snapshot: Object.freeze({ rev, now: r.clock, views: Object.freeze(views), choices: Object.freeze(choices) }),
        available,
      };
    });
  }

  #frame(
    packets: readonly TurnPacket[],
    offset: number,
    packetTurns: readonly number[] = Object.freeze([...this.#packetTurns]),
  ): Frame {
    return Object.freeze({
      enabledPlugins: this.enabledPlugins,
      snapshot: this.#snapshot,
      packets,
      packetTurns,
      offset,
    });
  }

  handle(msg: ClientMsg): RpcResult {
    if (this.crashed) throw new Error("session is crashed");
    if (msg.t === "hello") return Object.freeze({ status: 200, frame: this.#frame(this.history, 0) });
    const inst = msg.rev === this.#rev ? this.#available.get(msg.choice) : undefined;
    if (inst === undefined) return Object.freeze({ status: 409, frame: this.#frame(this.history, 0) });
    try {
      const before = this.#kernel.read("session", (r) => ({
        now: r.clock,
        stats: collectStats(r, this.#stats, this.#assembly),
      }));
      const report =
        inst.kind === "command"
          ? this.#kernel.runCommand(inst.command, inst.params ?? null)
          : this.#kernel.play({ action: inst.action, ...(inst.args === undefined ? {} : { args: inst.args }) });
      const turnPackets = this.#kernel.read("session", (r) => {
        const afterNow = r.clock;
        const deltas = diffStats(before.stats, collectStats(r, this.#stats, this.#assembly));
        const ctx: NarrateContext = Object.freeze({
          instruction: inst,
          report,
          beforeNow: before.now,
          afterNow,
          deltas: Object.freeze(deltas),
        });
        const packets: TurnPacket[] = [];
        for (const { owner, value } of this.#narrators)
          packets.push(...normalizeStories(value(r.forPlugin(owner), ctx, this.#assembly)));
        if (deltas.length > 0) {
          const summary: SummaryPacket = { kind: "summary", now: afterNow, deltas };
          packets.push(freezeJson(summary as unknown as Json) as unknown as SummaryPacket);
        }
        return Object.freeze(packets);
      });
      const nextRev = this.#rev + 1;
      const next = this.#buildSnapshot(nextRev);
      const offset = this.#history.length;
      const packetTurns = Object.freeze(turnPackets.map(() => nextRev));
      this.#history.push(...turnPackets);
      this.#packetTurns.push(...packetTurns);
      this.#rev = nextRev;
      this.#snapshot = next.snapshot;
      this.#available = next.available;
      return Object.freeze({ status: 200, frame: this.#frame(turnPackets, offset, packetTurns) });
    } catch (err) {
      this.#crashed = true;
      throw err;
    }
  }

  verifyIndexes(): void {
    if (this.crashed) throw new Error("session is crashed");
    this.#kernel.verifyIndexes();
  }
}

export function createSession(options: SessionOptions): Session {
  return new Session(options);
}
