import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { CHOICE_DIALOGS, type ChoiceDialogProps, CLOCK_HEADER, PINNED_COMMANDS, useView } from "@erark/web-kit";
import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";
import "./diary.css";
import {
  DAY_CLOCK_VIEW,
  DIARY_COMMAND,
  DIARY_LABEL,
  DIARY_VIEW,
  type DiaryView,
  dayClockParts,
  diaryExportFilename,
  formatDiaryExport,
  formatDiaryTime,
  WAIT_ACTION,
  WAIT_HOUR,
} from "./shared.ts";

const STORAGE_PREFIX = "erark.diary.note.v1:";
const UNSAVED_DRAFT_WARNING = "未能写入浏览器存储，当前仅为未保存草稿。";
const unsavedDrafts = new Map<string, string>();

type NoteSnapshot = {
  readonly text: string;
  readonly unsaved: boolean;
};

function diaryStorageKey(journalId: string, day: number): string | null {
  return journalId.length > 0 ? `${STORAGE_PREFIX}${journalId}:${day}` : null;
}

function browserStorage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function readDiaryNote(key: string | null): NoteSnapshot {
  if (key === null) return { text: "", unsaved: false };
  const draft = unsavedDrafts.get(key);
  if (draft !== undefined) return { text: draft, unsaved: true };
  try {
    return { text: window.localStorage.getItem(key) ?? "", unsaved: false };
  } catch {
    return { text: "", unsaved: true };
  }
}

function writeDiaryNote(key: string | null, value: string): boolean {
  if (key === null) return value.length === 0;
  try {
    if (value.length === 0) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, value);
    unsavedDrafts.delete(key);
    return true;
  } catch {
    unsavedDrafts.set(key, value);
    return false;
  }
}

function DayClock() {
  const [day, time, period] = dayClockParts(useView(DAY_CLOCK_VIEW));
  return (
    <time>
      {day} <b>{time}</b> {period}
    </time>
  );
}

function DiaryContent({
  diary,
  storageKey,
  onClose,
}: {
  readonly diary: DiaryView;
  readonly storageKey: string | null;
  readonly onClose: () => void;
}) {
  const [{ note, status }, setState] = useState(() => {
    const initial = readDiaryNote(storageKey);
    return {
      note: initial.text,
      unsaved: initial.unsaved,
      status: initial.unsaved ? UNSAVED_DRAFT_WARNING : "",
    };
  });

  useEffect(() => {
    if (storageKey === null) return;
    const storage = browserStorage();
    if (storage === null) return;
    const key = storageKey;
    function onStorage(event: StorageEvent) {
      if (event.storageArea !== storage) return;
      if (event.key !== null && event.key !== key) return;
      if (unsavedDrafts.has(key)) return;
      setState({ note: event.key === null ? "" : (event.newValue ?? ""), unsaved: false, status: "" });
    }
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [storageKey]);

  function updateNote(next: string) {
    const saved = writeDiaryNote(storageKey, next);
    setState({ note: next, unsaved: !saved, status: saved ? "" : UNSAVED_DRAFT_WARNING });
  }

  function clearNote() {
    const saved = writeDiaryNote(storageKey, "");
    setState({ note: "", unsaved: !saved, status: saved ? "已清空个人附言。" : UNSAVED_DRAFT_WARNING });
  }

  function exportDiary() {
    const filename = diaryExportFilename(diary);
    const content = formatDiaryExport(diary, note);
    const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.style.display = "none";
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    setState((cur) => ({
      ...cur,
      status: cur.unsaved ? `已导出 ${filename}。${UNSAVED_DRAFT_WARNING}` : `已导出 ${filename}。`,
    }));
  }

  return (
    <>
      <header>
        <div class="dc-diary-heading">
          <h2 id="dc-diary-title">{DIARY_LABEL}</h2>
          <span class="dc-diary-date">第{diary.day}天</span>
        </div>
        <button type="button" onClick={onClose}>
          关闭
        </button>
      </header>
      <div class="dc-diary-body">
        <section class="dc-diary-section" aria-labelledby="dc-diary-auto-title">
          <h3 id="dc-diary-auto-title">今日经历</h3>
          {diary.entries.length > 0 ? (
            <ol class="dc-diary-list">
              {diary.entries.map((entry, idx) => (
                <li key={`${entry.minuteOfDay}-${idx}`}>
                  <time>{formatDiaryTime(entry.minuteOfDay)}</time>
                  <span>{entry.text}</span>
                </li>
              ))}
            </ol>
          ) : (
            <p class="dc-diary-empty">今日暂无经历记录。</p>
          )}
        </section>
        <section class="dc-diary-section">
          <label for="dc-diary-note">个人附言</label>
          <textarea
            id="dc-diary-note"
            class="dc-diary-note"
            value={note}
            placeholder="写下今天的个人记录…"
            onInput={(event) => updateNote(event.currentTarget.value)}
          />
        </section>
      </div>
      <footer class="dc-diary-footer">
        <button type="button" disabled={note.length === 0} onClick={clearNote}>
          清空附言
        </button>
        <button type="button" class="dc-diary-export" onClick={exportDiary}>
          导出文本
        </button>
        <div role="status">{status}</div>
      </footer>
    </>
  );
}

function DiaryDialog({ onClose }: ChoiceDialogProps) {
  const diary = useView(DIARY_VIEW);
  const dialog = useRef<HTMLDialogElement>(null);
  const storageKey = diaryStorageKey(diary.journalId, diary.day);

  useLayoutEffect(() => {
    dialog.current?.showModal();
  }, []);

  return (
    <dialog class="dc-diary" ref={dialog} aria-labelledby="dc-diary-title" onClose={onClose}>
      <DiaryContent
        key={storageKey ?? `ephemeral:${diary.day}`}
        diary={diary}
        storageKey={storageKey}
        onClose={() => dialog.current?.close()}
      />
    </dialog>
  );
}

export const dayCycleWebPlugin: PluginDef = definePlugin({
  id: "day_cycle",
  contributions: [
    contribute(CLOCK_HEADER, DAY_CLOCK_VIEW.id, DayClock),
    contribute(PINNED_COMMANDS, WAIT_ACTION, true),
    contribute(PINNED_COMMANDS, WAIT_HOUR, true),
    contribute(CHOICE_DIALOGS, DIARY_COMMAND, DiaryDialog),
  ],
});

export default dayCycleWebPlugin;
