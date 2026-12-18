export const INPUT_HISTORY_LIMIT = 21;

export interface InputHistoryState {
  readonly entries: readonly string[];
  readonly position: number;
  readonly draft: string;
  readonly browsing: boolean;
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
