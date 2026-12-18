import type { Assembly, OwnedContribution, Point } from "@erark/base";
import {
  createKernel,
  type DecideNpc,
  type EventDef,
  freezeJson,
  type InitHook,
  type Json,
  type Kernel,
  type KernelSpec,
  type ReadView,
} from "@erark/kernel";
import {
  type Choice,
  type ClientMsg,
  type DeltaEntry,
  type Frame,
  MANUAL_SAVE_SLOTS,
  type RpcResult,
  SAVE_SLOTS,
  type SaveSlot,
  type SaveSlotInfo,
  type Snapshot,
  type StoryPacket,
  type SummaryPacket,
  type TurnPacket,
} from "@erark/protocol";
import {
  ACTIONS,
  AUTOSAVE_BEFORE,
  CLAMP_TIME_ELAPSE,
  COMMANDS,
  DECIDE_NPC,
  EVENTS,
  type EventContribution,
  FIELDS,
  INDEXES,
  INSTRUCTIONS,
  type Instruction,
  type InstructionProvider,
  MAPS,
  NARRATE,
  type NarrateContext,
  type Narrator,
  NEW_GAME,
  ON_TIME_ELAPSE,
  SAVE_SUMMARY,
  type SaveSummaryProvider,
  type SessionOptions,
  type SlotStorage,
  STATS,
  type StatCollector,
  type StatReading,
  VIEWS,
  type ViewBuilder,
} from "./points.ts";

export * from "./points.ts";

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

interface SaveRecord {
  readonly version: 1;
  readonly savedAt: string;
  readonly enabledPlugins: readonly string[];
  readonly now: number;
  readonly summary: string;
  readonly state: Json;
}

interface Game {
  readonly kernel: Kernel;
  readonly snapshot: Snapshot;
  readonly available: ReadonlyMap<string, Instruction>;
  mode: "playing" | "paused";
}

const TITLE = Object.freeze({ rev: 0, now: 0, views: Object.freeze({}), choices: Object.freeze([]) });

export class Session {
  readonly enabledPlugins: readonly string[];
  readonly #assembly: Assembly;
  readonly #spec: KernelSpec;
  readonly #setup: readonly InitHook[];
  readonly #storage: SlotStorage | undefined;
  readonly #slotCache = new Map<SaveSlot, { readonly raw: string; readonly info: SaveSlotInfo | null }>();
  readonly #autosaveBefore: ReadonlySet<string>;
  readonly #summaries: readonly OwnedContribution<SaveSummaryProvider>[];
  readonly #views: readonly OwnedContribution<ViewBuilder>[];
  readonly #instructions: readonly OwnedContribution<InstructionProvider>[];
  readonly #stats: readonly OwnedContribution<StatCollector>[];
  readonly #narrators: readonly OwnedContribution<Narrator>[];
  readonly #history: TurnPacket[] = [];
  readonly #packetTurns: number[] = [];
  #game: Game | undefined;
  #crashed = false;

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
    this.#storage = options.saveStorage;
    this.#autosaveBefore = new Set(collect(assembly, AUTOSAVE_BEFORE, checkKey).map((entry) => entry.value));
    this.#summaries = collect(assembly, SAVE_SUMMARY, checkKey);
    this.#setup = collect(assembly, NEW_GAME, checkKey).map(({ owner, value }) => ({
      owner,
      run: (w) => value(w, assembly),
    }));
    this.#spec = {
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
    };
    if (!this.#storage) this.#game = this.#newGame(0);
  }

  #newGame(rev: number): Game {
    const kernel = createKernel(this.#spec);
    kernel.setup(this.#setup);
    return this.#buildSnapshot(kernel, rev);
  }

  get crashed(): boolean {
    return this.#crashed || this.#game?.kernel.crashed === true;
  }

  get snapshot(): Snapshot {
    return this.#game?.snapshot ?? TITLE;
  }

  get history(): readonly TurnPacket[] {
    return Object.freeze([...this.#history]);
  }

  #buildSnapshot(kernel: Kernel, rev: number): Game {
    return kernel.read<Game>("session", (r) => {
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
        mode: "playing",
        kernel,
        snapshot: Object.freeze({ rev, now: r.clock, views: Object.freeze(views), choices: Object.freeze(choices) }),
        available,
      };
    });
  }

  #parseSave(raw: string): SaveRecord | null {
    try {
      const record: Partial<SaveRecord> = JSON.parse(raw);
      const { version, savedAt, enabledPlugins, now, summary, state } = record;
      if (
        version !== 1 ||
        typeof savedAt !== "string" ||
        new Date(savedAt).toISOString() !== savedAt ||
        !Array.isArray(enabledPlugins) ||
        enabledPlugins.length !== this.enabledPlugins.length ||
        !enabledPlugins.every((id, i) => id === this.enabledPlugins[i]) ||
        typeof now !== "number" ||
        !Number.isSafeInteger(now) ||
        now < 0 ||
        typeof summary !== "string" ||
        state === undefined
      )
        return null;
      return { version, savedAt, enabledPlugins, now, summary, state };
    } catch {
      return null;
    }
  }

  #readSave(storage: SlotStorage, slot: SaveSlot): SaveRecord | null {
    try {
      const raw = storage.read(slot);
      return raw === null ? null : this.#parseSave(raw);
    } catch {
      return null;
    }
  }

  #restore(record: SaveRecord, rev: number): Game | null {
    try {
      const kernel = createKernel(this.#spec);
      kernel.restoreState(record.state);
      const game = this.#buildSnapshot(kernel, rev);
      if (game.snapshot.now !== record.now) return null;
      kernel.read("session", (r) => collectStats(r, this.#stats, this.#assembly));
      return game;
    } catch {
      return null;
    }
  }

  #save(storage: SlotStorage, slot: SaveSlot, kernel: Kernel): boolean {
    try {
      const summary = kernel.read("session", (r) =>
        this.#summaries
          .map(({ owner, value }) => value(r.forPlugin(owner), this.#assembly))
          .filter(Boolean)
          .join(" · "),
      );
      const state = kernel.exportState();
      const record: SaveRecord = {
        version: 1,
        savedAt: new Date().toISOString(),
        enabledPlugins: this.enabledPlugins,
        now: state.clock,
        summary,
        state,
      };
      storage.write(slot, JSON.stringify(record));
      return true;
    } catch {
      return false;
    }
  }

  #load(record: SaveRecord): boolean {
    const game = this.#restore(record, this.snapshot.rev + 1);
    if (game === null) return false;
    const text = record.summary ? `已读取存档（${record.summary}）。` : "已读取存档。";
    const notice = normalizeStories({
      kind: "story",
      facts: { now: record.now, actor: this.#spec.playerId, action: "session.load" },
      notice: [{ kind: "text", text }],
    });
    this.#game = game;
    this.#history.splice(0, this.#history.length, ...notice);
    this.#packetTurns.splice(0, this.#packetTurns.length, game.snapshot.rev);
    return true;
  }

  #list(storage: SlotStorage): readonly SaveSlotInfo[] {
    const saves: SaveSlotInfo[] = [];
    for (const id of SAVE_SLOTS) {
      let raw: string | null;
      try {
        raw = storage.read(id);
      } catch {
        this.#slotCache.delete(id);
        continue;
      }
      if (raw === null) {
        this.#slotCache.delete(id);
        continue;
      }
      const cached = this.#slotCache.get(id);
      if (cached?.raw === raw) {
        if (cached.info !== null) saves.push(cached.info);
        continue;
      }
      const record = this.#parseSave(raw);
      const info =
        record && this.#restore(record, 0) !== null
          ? Object.freeze<SaveSlotInfo>({
              id,
              kind: id === "auto" ? "auto" : "manual",
              savedAt: record.savedAt,
              summary: record.summary,
              now: record.now,
            })
          : null;
      this.#slotCache.set(id, { raw, info });
      if (info !== null) saves.push(info);
    }
    return Object.freeze(saves);
  }

  #reply(status: RpcResult["status"], offset = 0, error?: string): RpcResult {
    const frame: Frame = {
      enabledPlugins: this.enabledPlugins,
      snapshot: this.snapshot,
      packets: Object.freeze(this.#history.slice(offset)),
      packetTurns: Object.freeze(this.#packetTurns.slice(offset)),
      offset,
      ...(this.#storage && {
        screen: this.#game?.mode === "playing" ? "playing" : "menu",
        canResume: this.#game?.mode === "paused",
        saves: this.#list(this.#storage),
      }),
      ...(error === undefined ? {} : { error }),
    };
    return Object.freeze({ status, frame: Object.freeze(frame) });
  }

  handle(msg: ClientMsg): RpcResult {
    if (this.crashed) throw new Error("session is crashed");
    if (msg.t === "hello") return this.#reply(200);
    const game = this.#game;
    const storage = this.#storage;
    if (msg.t === "act") {
      if (game?.mode !== "playing" || msg.rev !== game.snapshot.rev) return this.#reply(409);
      const inst = game.available.get(msg.choice);
      return inst ? this.#act(game.kernel, inst) : this.#reply(409);
    }
    if (!storage) return this.#reply(409);
    const offset = this.#history.length;
    switch (msg.t) {
      case "new_game":
        this.#game = this.#newGame(this.snapshot.rev + 1);
        this.#history.length = 0;
        this.#packetTurns.length = 0;
        return this.#reply(200);
      case "open_menu":
        if (game) game.mode = "paused";
        return this.#reply(200, offset);
      case "resume_game":
        if (game?.mode !== "paused") return this.#reply(409, offset);
        game.mode = "playing";
        return this.#reply(200, offset);
      case "save": {
        const slot = MANUAL_SAVE_SLOTS.find((id) => id === msg.slot);
        if (game?.mode !== "playing" || !slot) return this.#reply(409, offset);
        return this.#save(storage, slot, game.kernel)
          ? this.#reply(200, offset)
          : this.#reply(409, offset, "保存失败，请检查存储后重试。");
      }
      case "load": {
        const slot = SAVE_SLOTS.find((id) => id === msg.slot);
        const record = slot && this.#readSave(storage, slot);
        return record && this.#load(record)
          ? this.#reply(200)
          : this.#reply(409, offset, "该存档无法读取，当前进度未受影响。");
      }
      case "delete_save": {
        const slot = SAVE_SLOTS.find((id) => id === msg.slot);
        if (!slot) return this.#reply(409, offset);
        try {
          return storage.delete(slot) ? this.#reply(200, offset) : this.#reply(409, offset, "删除存档失败，请重试。");
        } catch {
          return this.#reply(409, offset, "删除存档失败，请重试。");
        }
      }
      default:
        return this.#reply(409);
    }
  }

  #act(kernel: Kernel, inst: Instruction): RpcResult {
    try {
      const before = kernel.read("session", (r) => ({
        now: r.clock,
        stats: collectStats(r, this.#stats, this.#assembly),
      }));
      if (
        this.#storage &&
        inst.kind !== "command" &&
        this.#autosaveBefore.has(inst.action) &&
        !this.#save(this.#storage, "auto", kernel)
      )
        return this.#reply(409, this.#history.length, "睡前自动存档失败，尚未入睡，请检查存储后重试。");
      const report =
        inst.kind === "command"
          ? kernel.runCommand(inst.command, inst.params ?? null)
          : kernel.play({ action: inst.action, ...(inst.args === undefined ? {} : { args: inst.args }) });
      const turnPackets = kernel.read("session", (r) => {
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
        for (const { owner, key, value } of this.#narrators) {
          const stories = normalizeStories(value(r.forPlugin(owner), ctx, this.#assembly));
          if (inst.kind !== "command" && key === inst.action) packets.unshift(...stories);
          else packets.push(...stories);
        }
        if (deltas.length > 0) {
          const summary: SummaryPacket = { kind: "summary", now: afterNow, deltas };
          packets.push(freezeJson(summary as unknown as Json) as unknown as SummaryPacket);
        }
        return Object.freeze(packets);
      });
      const nextRev = this.snapshot.rev + 1;
      this.#game = this.#buildSnapshot(kernel, nextRev);
      const offset = this.#history.length;
      this.#history.push(...turnPackets);
      this.#packetTurns.push(...turnPackets.map(() => nextRev));
      return this.#reply(200, offset);
    } catch (err) {
      this.#crashed = true;
      throw err;
    }
  }

  verifyIndexes(): void {
    if (this.crashed) throw new Error("session is crashed");
    this.#game?.kernel.verifyIndexes();
  }
}

export function createSession(options: SessionOptions): Session {
  return new Session(options);
}
