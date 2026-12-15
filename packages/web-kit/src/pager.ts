import type { TurnPacket } from "@erark/protocol";

export type BeatKind = "notice" | "story" | "summary";
export type SlotState = "idle" | "panel" | "spacer";
export type ViewMode = "follow" | "browsing";

export const PAGE_FILL_RATIO = 0.85;
export const SUMMARY_FILL_RATIO = 0.4;
export const INPUT_HISTORY_LIMIT = 21;

export interface PagerState {
  readonly historyRounds: readonly (readonly TurnPacket[])[];
  readonly activePackets: readonly TurnPacket[];
  readonly pendingPackets: readonly TurnPacket[];
  readonly unreadIndex: number;
  readonly activeBeat: BeatKind | null;
  readonly pageOffset: number;
  readonly slot: SlotState;
  readonly paused: boolean;
  readonly settling: boolean;
}

export interface PagerMetrics {
  readonly viewportHeight: number;
  readonly unreadHeight: number;
  readonly nextPacketHeight?: number;
}

export interface InputHistoryState {
  readonly entries: readonly string[];
  readonly position: number;
  readonly draft: string;
  readonly browsing: boolean;
}

export function pageBudget(viewportHeight: number): number {
  return Math.max(1, Math.floor(viewportHeight * PAGE_FILL_RATIO));
}

export function summaryRoom(viewportHeight: number): number {
  return Math.floor(viewportHeight * SUMMARY_FILL_RATIO);
}

function hasVisiblePieces(pieces?: readonly { readonly text: string }[]): boolean {
  return Boolean(pieces?.some((p) => p.text.trim().length > 0));
}

export function packetBeat(packet: TurnPacket): BeatKind | null {
  if (packet.kind === "summary") {
    return packet.deltas.length > 0 ? "summary" : null;
  }
  if (hasVisiblePieces(packet.story)) return "story";
  if (hasVisiblePieces(packet.notice)) return "notice";
  return null;
}

export function shouldPinTop(viewportHeight: number, unreadHeight: number, pageOffset: number): boolean {
  return viewportHeight > 0 && unreadHeight - pageOffset > viewportHeight;
}

export function nextMergeCandidate(state: PagerState): TurnPacket | null {
  if (state.activeBeat === null || state.activeBeat === "story") return null;
  const next = state.pendingPackets[0];
  if (next === undefined) return null;
  return packetBeat(next) === state.activeBeat ? next : null;
}

export function createPagerState(): PagerState {
  return {
    historyRounds: [],
    activePackets: [],
    pendingPackets: [],
    unreadIndex: 0,
    activeBeat: null,
    pageOffset: 0,
    slot: "idle",
    paused: false,
    settling: false,
  };
}

export function replayPager(packets: readonly TurnPacket[], packetTurns?: readonly (number | undefined)[]): PagerState {
  const historyRounds: TurnPacket[][] = [];
  let currentTurn: number | undefined;
  for (const [i, packet] of packets.entries()) {
    if (packetBeat(packet) === null) continue;
    const turn = packetTurns?.[i];
    const last = historyRounds[historyRounds.length - 1];
    if (last !== undefined && turn === currentTurn) last.push(packet);
    else {
      historyRounds.push([packet]);
      currentTurn = turn;
    }
  }
  return {
    historyRounds,
    activePackets: [],
    pendingPackets: [],
    unreadIndex: 0,
    activeBeat: null,
    pageOffset: 0,
    slot: "panel",
    paused: false,
    settling: false,
  };
}

function startBeat(
  historyRounds: readonly (readonly TurnPacket[])[],
  activePackets: readonly TurnPacket[],
  pendingPackets: readonly TurnPacket[],
  slot: SlotState,
): PagerState {
  const first = pendingPackets[0];
  if (first === undefined) {
    const nextHistory = activePackets.length > 0 ? [...historyRounds, activePackets] : historyRounds;
    return {
      historyRounds: nextHistory,
      activePackets: [],
      pendingPackets: [],
      unreadIndex: 0,
      activeBeat: null,
      pageOffset: 0,
      slot: "panel",
      paused: false,
      settling: false,
    };
  }
  const beat = packetBeat(first);
  const nextActive = [...activePackets, first];
  const nextPending = pendingPackets.slice(1);
  const draft: PagerState = {
    historyRounds,
    activePackets: nextActive,
    pendingPackets: nextPending,
    unreadIndex: activePackets.length,
    activeBeat: beat,
    pageOffset: 0,
    slot,
    paused: false,
    settling: false,
  };
  const canMerge = nextMergeCandidate(draft) !== null;
  return { ...draft, paused: !canMerge, settling: canMerge };
}

export function receiveTurn(state: PagerState, packets: readonly TurnPacket[]): PagerState {
  const visible = packets.filter((p) => packetBeat(p) !== null);
  if (visible.length === 0) {
    return state.slot === "panel" && !state.paused && !state.settling
      ? state
      : { ...state, slot: "panel", paused: false, settling: false };
  }
  const historyRounds =
    state.activePackets.length > 0 ? [...state.historyRounds, state.activePackets] : state.historyRounds;
  const nextSlot: SlotState = state.slot === "panel" && historyRounds.length > 0 ? "spacer" : "idle";
  return startBeat(historyRounds, [], visible, nextSlot);
}

export function reconcilePager(state: PagerState, metrics: PagerMetrics): PagerState {
  if (!state.settling) return state;
  const { viewportHeight, unreadHeight, nextPacketHeight } = metrics;
  if (viewportHeight <= 0) {
    return { ...state, paused: true, settling: false };
  }
  const unconfirmed = Math.max(0, unreadHeight - state.pageOffset);
  if (unconfirmed > viewportHeight) {
    return { ...state, paused: true, settling: false };
  }
  const candidate = nextMergeCandidate(state);
  if (candidate === null || nextPacketHeight === undefined) {
    return { ...state, paused: true, settling: false };
  }
  const budget = pageBudget(viewportHeight);
  const projected = unconfirmed + Math.max(0, nextPacketHeight);
  const roomOk = state.activeBeat !== "summary" || unconfirmed < summaryRoom(viewportHeight);
  const fits = nextPacketHeight <= 0 || projected <= budget;
  if (roomOk && fits) {
    const merged: PagerState = {
      ...state,
      activePackets: [...state.activePackets, candidate],
      pendingPackets: state.pendingPackets.slice(1),
    };
    const more = nextMergeCandidate(merged) !== null;
    return { ...merged, paused: !more, settling: more };
  }
  return { ...state, paused: true, settling: false };
}

export function proceedPager(state: PagerState, viewportHeight: number, unreadHeight: number): PagerState {
  if (!state.paused) return state;
  const unconfirmed = Math.max(0, unreadHeight - state.pageOffset);
  if (viewportHeight > 0 && unconfirmed > viewportHeight) {
    const nextOffset = state.pageOffset + pageBudget(viewportHeight);
    const remaining = Math.max(0, unreadHeight - nextOffset);
    if (remaining > viewportHeight) {
      return { ...state, pageOffset: nextOffset, paused: true, settling: false };
    }
    const next: PagerState = { ...state, pageOffset: nextOffset };
    const canMerge = nextMergeCandidate(next) !== null;
    return { ...next, paused: !canMerge, settling: canMerge };
  }
  return startBeat(state.historyRounds, state.activePackets, state.pendingPackets, state.slot);
}

export function skipPager(state: PagerState): PagerState {
  const combined =
    state.activePackets.length > 0 || state.pendingPackets.length > 0
      ? [...state.activePackets, ...state.pendingPackets]
      : [];
  const historyRounds = combined.length > 0 ? [...state.historyRounds, combined] : state.historyRounds;
  return {
    historyRounds,
    activePackets: [],
    pendingPackets: [],
    unreadIndex: 0,
    activeBeat: null,
    pageOffset: 0,
    slot: "panel",
    paused: false,
    settling: false,
  };
}

export function createInputHistory(): InputHistoryState {
  return { entries: [], position: 0, draft: "", browsing: false };
}

export function rememberInput(state: InputHistoryState, text: string): InputHistoryState {
  if (text === "") {
    return { ...state, draft: "", browsing: false };
  }
  const trimmed = state.entries.length >= INPUT_HISTORY_LIMIT ? state.entries.slice(1) : state.entries;
  return { entries: [...trimmed, text], position: 0, draft: "", browsing: false };
}

export function olderInput(
  state: InputHistoryState,
  current: string,
): { readonly state: InputHistoryState; readonly text: string | null } {
  const { entries } = state;
  if (entries.length === 0) return { state, text: null };
  let draft = state.draft;
  let position = state.position;
  if (!state.browsing) {
    draft = current;
    position = entries.length;
  }
  position = Math.min(position, entries.length);
  if (position === entries.length) {
    const nextPos = position - 1;
    const text = entries[nextPos] ?? null;
    return { state: { entries, position: nextPos, draft, browsing: true }, text };
  }
  const currentEntry = entries[position];
  let idx = position - 1;
  while (idx >= 0 && entries[idx] === currentEntry) idx -= 1;
  if (idx >= 0) {
    return { state: { entries, position: idx, draft, browsing: true }, text: entries[idx] ?? null };
  }
  return { state: { entries, position, draft, browsing: true }, text: null };
}

export function newerInput(state: InputHistoryState): {
  readonly state: InputHistoryState;
  readonly text: string | null;
} {
  const { entries } = state;
  if (entries.length === 0 || !state.browsing) return { state, text: null };
  const currentEntry = entries[state.position];
  let idx = state.position + 1;
  while (idx < entries.length && entries[idx] === currentEntry) idx += 1;
  if (idx < entries.length) {
    return { state: { ...state, position: idx }, text: entries[idx] ?? null };
  }
  return {
    state: { entries, position: 0, draft: "", browsing: false },
    text: state.draft,
  };
}
