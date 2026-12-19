import type { Assembly, OwnedContribution } from "@erark/base";
import {
  createKernel,
  type DecideNpc,
  freezeJson,
  type InitHook,
  type Json,
  type Kernel,
  type KernelSpec,
  type WriteHandle,
} from "@erark/kernel";
import {
  type Choice,
  type ClientMsg,
  type Frame,
  MANUAL_SAVE_SLOTS,
  type RpcResult,
  SAVE_SLOTS,
  type SaveSlot,
  type SaveSlotInfo,
  type Snapshot,
  type SummaryPacket,
  type TurnPacket,
} from "@erark/protocol";
import {
  bindEvent,
  checkDesc,
  checkKey,
  collect,
  collectStats,
  diffStats,
  encodeTurnPayload,
  normalizeStories,
  parseLoadContext,
  type TurnPayload,
} from "./helpers.ts";
import {
  ACTIONS,
  AUTOSAVE_BEFORE,
  CLAMP_TIME_ELAPSE,
  COMMANDS,
  DECIDE_NPC,
  EVENTS,
  FIELDS,
  INDEXES,
  INSTRUCTIONS,
  type Instruction,
  type InstructionProvider,
  type LoadContext,
  type LoadHook,
  MAPS,
  NARRATE,
  type NarrateContext,
  type Narrator,
  NEW_GAME,
  ON_LOAD,
  ON_TIME_ELAPSE,
  ON_TURN,
  SAVE_SUMMARY,
  type SaveSummaryProvider,
  type SessionOptions,
  type SlotStorage,
  STATS,
  type StatCollector,
  type TurnContext,
  type TurnHook,
  VIEWS,
  type ViewBuilder,
} from "./points.ts";

export * from "./points.ts";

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
  readonly #loadHooks: readonly OwnedContribution<LoadHook>[];
  readonly #turnHooks: readonly OwnedContribution<TurnHook>[];
  readonly #loadHookCommand: string | undefined;
  readonly #turnHookCommand: string | undefined;
  readonly #internalCommands: ReadonlySet<string>;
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
    this.#loadHooks = collect(assembly, ON_LOAD, checkKey);
    this.#turnHooks = collect(assembly, ON_TURN, checkKey);
    const commands = collect(assembly, COMMANDS, (pid, key, pointId) => checkDesc(pid, key, key, pointId)).map(
      ({ owner, key, value }) => ({
        id: key,
        owner,
        run: (w: WriteHandle, params: Json) => value.run(w, params, assembly),
      }),
    );
    const enabledSet = new Set(this.enabledPlugins);
    let internalOwner = "session";
    while (enabledSet.has(internalOwner)) internalOwner = `${internalOwner}_`;
    this.#loadHookCommand = this.#loadHooks.length > 0 ? `${internalOwner}.on_load` : undefined;
    this.#turnHookCommand = this.#turnHooks.length > 0 ? `${internalOwner}.on_turn` : undefined;
    const internalCommands = new Set<string>();
    if (this.#loadHookCommand !== undefined) {
      internalCommands.add(this.#loadHookCommand);
      commands.push({
        id: this.#loadHookCommand,
        owner: internalOwner,
        run: (w, params) => {
          const ctx = parseLoadContext(params);
          for (const { owner, value } of this.#loadHooks) value(w.forPlugin(owner), ctx, assembly);
        },
      });
    }
    if (this.#turnHookCommand !== undefined) {
      internalCommands.add(this.#turnHookCommand);
      commands.push({
        id: this.#turnHookCommand,
        owner: internalOwner,
        run: (w, params) => {
          const { instruction, report, beforeNow, prepared } = params as unknown as TurnPayload;
          const ctx: TurnContext = Object.freeze({ instruction, report, beforeNow, afterNow: w.clock });
          for (const [i, { owner, value }] of this.#turnHooks.entries()) {
            value.after(w.forPlugin(owner), ctx, prepared[i] ?? null, assembly);
          }
        },
      });
    }
    this.#internalCommands = internalCommands;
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
      commands,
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
          if (inst.kind === "command" && this.#internalCommands.has(inst.command)) {
            throw new Error(`Instruction "${inst.id}" cannot invoke internal command "${inst.command}"`);
          }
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

  #restore(record: SaveRecord, rev: number, load?: LoadContext): Game | null {
    try {
      const kernel = createKernel(this.#spec);
      kernel.restoreState(record.state);
      if (kernel.read("session", (r) => r.clock) !== record.now) return null;
      if (load !== undefined && this.#loadHookCommand !== undefined) kernel.runCommand(this.#loadHookCommand, load);
      const game = this.#buildSnapshot(kernel, rev);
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

  #load(slot: SaveSlot, record: SaveRecord): boolean {
    const load: LoadContext = Object.freeze({
      slot,
      savedAt: record.savedAt,
      now: record.now,
      summary: record.summary,
    });
    const game = this.#restore(record, this.snapshot.rev + 1, load);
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
        return slot && record && this.#load(slot, record)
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
        prepared: this.#turnHooks.map(
          ({ owner, value }) => value.before?.(r.forPlugin(owner), inst, this.#assembly) ?? null,
        ),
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
      if (this.#turnHooks.length > 0) {
        if (this.#turnHookCommand !== undefined) {
          kernel.runCommand(this.#turnHookCommand, encodeTurnPayload(inst, report, before.now, before.prepared));
        }
      }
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
