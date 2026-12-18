export type Json = null | boolean | number | string | readonly Json[] | { readonly [key: string]: Json };

declare const VIEW: unique symbol;

export type ViewKey<T extends Json> = {
  readonly id: string;
  readonly [VIEW]?: (value: T) => T;
};

export function defineView<T extends Json>(id: string): ViewKey<T> {
  return Object.freeze({ id });
}

export const MANUAL_SAVE_SLOTS = Object.freeze(["slot-1", "slot-2", "slot-3", "slot-4", "slot-5", "slot-6"] as const);
export const SAVE_SLOTS = Object.freeze(["auto", ...MANUAL_SAVE_SLOTS] as const);
export type ManualSaveSlot = (typeof MANUAL_SAVE_SLOTS)[number];
export type SaveSlot = (typeof SAVE_SLOTS)[number];
export type GameScreen = "menu" | "playing";
export type SaveSlotInfo = {
  readonly id: SaveSlot;
  readonly kind: "auto" | "manual";
  readonly savedAt: string;
  readonly summary: string;
  readonly now: number;
};

export type ClientMsg =
  | { readonly t: "hello" }
  | { readonly t: "act"; readonly rev: number; readonly choice: string }
  | { readonly t: "new_game" }
  | { readonly t: "open_menu" }
  | { readonly t: "resume_game" }
  | { readonly t: "save"; readonly slot: string }
  | { readonly t: "load"; readonly slot: string }
  | { readonly t: "delete_save"; readonly slot: string };

export type Choice = {
  readonly id: string;
  readonly label: string;
};

export type Snapshot = {
  readonly rev: number;
  readonly now: number;
  readonly views: { readonly [viewId: string]: Json };
  readonly choices: readonly Choice[];
};

export type EventFacts = {
  readonly now: number;
  readonly actor: string;
  readonly action: string;
  readonly target?: string;
  readonly room?: string;
};

export type NarrativePiece =
  | { readonly kind: "text"; readonly text: string }
  | { readonly kind: "speech"; readonly speaker: string; readonly text: string };

export type StoryPacket = {
  readonly kind: "story";
  readonly facts: EventFacts;
  readonly notice?: readonly NarrativePiece[];
  readonly story?: readonly NarrativePiece[];
};

export type DeltaEntry = {
  readonly target: string;
  readonly targetName: string;
  readonly stat: string;
  readonly label: string;
  readonly before: number;
  readonly after: number;
  readonly delta: number;
};

export type SummaryPacket = {
  readonly kind: "summary";
  readonly now: number;
  readonly deltas: readonly DeltaEntry[];
};

export type TurnPacket = StoryPacket | SummaryPacket;

export type Frame = {
  readonly enabledPlugins: readonly string[];
  readonly snapshot: Snapshot;
  readonly packets: readonly TurnPacket[];
  readonly packetTurns?: readonly number[];
  readonly offset: number;
  readonly screen?: GameScreen;
  readonly canResume?: boolean;
  readonly saves?: readonly SaveSlotInfo[];
  readonly error?: string;
};

export interface RpcResult {
  readonly status: 200 | 409;
  readonly frame: Frame;
}
