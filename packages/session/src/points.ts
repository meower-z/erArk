import { type Assembly, type Contribution, contribute, definePoint, type Point } from "@erark/base";
import type {
  ActionCall,
  Activity,
  AnyField,
  AnyIndex,
  AnyMap,
  EntityId,
  Json,
  ReadView,
  TriggerView,
  TurnReport,
  WatchTarget,
  WriteHandle,
} from "@erark/kernel";
import type { DeltaEntry, SaveSlot, StoryPacket, ViewKey } from "@erark/protocol";

export type TimeFn = (w: WriteHandle, from: number, to: number, assembly: Assembly) => void;
export type ClampTimeFn = (v: TriggerView, from: number, to: number, assembly: Assembly) => number;
export type DecideNpcFn = (r: ReadView, actor: EntityId, assembly: Assembly) => ActionCall | null;
export type NewGameHook = (w: WriteHandle, assembly: Assembly) => void;
export type LoadContext = {
  readonly slot: SaveSlot;
  readonly savedAt: string;
  readonly now: number;
  readonly summary: string;
};
export type LoadHook = (w: WriteHandle, ctx: LoadContext, assembly: Assembly) => void;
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
export interface TurnContext {
  readonly instruction: Instruction;
  readonly report: TurnReport;
  readonly beforeNow: number;
  readonly afterNow: number;
}
export interface TurnHook {
  readonly before?: (r: ReadView, instruction: Instruction, assembly: Assembly) => Json | undefined;
  readonly after: (w: WriteHandle, ctx: TurnContext, prepared: Json, assembly: Assembly) => void;
}
export interface NarrateContext extends TurnContext {
  readonly deltas: readonly DeltaEntry[];
}
export type Narrator = (
  r: ReadView,
  ctx: NarrateContext,
  assembly: Assembly,
) => StoryPacket | readonly StoryPacket[] | null | undefined;
export interface SlotStorage {
  read(slot: SaveSlot): string | null;
  write(slot: SaveSlot, content: string): void;
  delete(slot: SaveSlot): boolean;
}

export type SaveSummaryProvider = (r: ReadView, assembly: Assembly) => string | null;
export interface SessionOptions {
  readonly assembly: Assembly;
  readonly playerId?: EntityId;
  readonly seed?: bigint;
  readonly saveStorage?: SlotStorage;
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
export const AUTOSAVE_BEFORE: Point<string> = definePoint<string>("session.autosave_before");
export const SAVE_SUMMARY: Point<SaveSummaryProvider> = definePoint<SaveSummaryProvider>("session.save_summary");
export const NEW_GAME: Point<NewGameHook> = definePoint<NewGameHook>("session.new_game");
export const ON_LOAD: Point<LoadHook> = definePoint<LoadHook>("session.on_load");
export const ON_TURN: Point<TurnHook> = definePoint<TurnHook>("session.on_turn");
export const VIEWS: Point<ViewBuilder> = definePoint<ViewBuilder>("session.views");
export const INSTRUCTIONS: Point<InstructionProvider> = definePoint<InstructionProvider>("session.instructions");
export const STATS: Point<StatCollector> = definePoint<StatCollector>("session.stats");
export const NARRATE: Point<Narrator> = definePoint<Narrator>("session.narrate");

export function contributeView<T extends Json>(key: ViewKey<T>, build: ViewBuilder<T>): Contribution<ViewBuilder> {
  return contribute(VIEWS, key.id, build);
}
