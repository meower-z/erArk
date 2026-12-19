import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { CHOICE_DIALOGS, type ChoiceDialogProps, CLOCK_HEADER, PINNED_COMMANDS, useView } from "@erark/web-kit";
import { useLayoutEffect, useRef, useState } from "preact/hooks";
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
const fallbackNotes = new Map<string, string>();

function diaryStorageKey(journalId: string, day: number): string | null {
  return journalId.length > 0 ? `${STORAGE_PREFIX}${journalId}:${day}` : null;
}

function readDiaryNote(key: string | null): string {
  if (key === null) return "";
  try {
    return window.localStorage.getItem(key) ?? fallbackNotes.get(key) ?? "";
  } catch {
    return fallbackNotes.get(key) ?? "";
  }
}

function writeDiaryNote(key: string | null, value: string): void {
  if (key === null) return;
  if (value.length === 0) fallbackNotes.delete(key);
  else fallbackNotes.set(key, value);
  try {
    if (value.length === 0) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, value);
  } catch {
    return;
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
  const [note, setNote] = useState(() => readDiaryNote(storageKey));
  const [status, setStatus] = useState("");

  function updateNote(next: string) {
    setNote(next);
    writeDiaryNote(storageKey, next);
    setStatus("");
  }

  function clearNote() {
    setNote("");
    writeDiaryNote(storageKey, "");
    setStatus("已清空个人附言。");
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
    setStatus(`已导出 ${filename}。`);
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
