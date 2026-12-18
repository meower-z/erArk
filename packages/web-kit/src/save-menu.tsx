import { MANUAL_SAVE_SLOTS, SAVE_SLOTS, type SaveSlot } from "@erark/protocol";
import { useLayoutEffect, useRef, useState } from "preact/hooks";
import { CrashBanner, useGame } from "./provider.tsx";

type DialogMode = "save" | "load";

export function StartMenu() {
  const { canResume, saves, sendSession, waiting, crashed, error } = useGame();
  const [loading, setLoading] = useState(false);
  const latest = saves?.toSorted((a, b) => b.savedAt.localeCompare(a.savedAt))[0];
  const disabled = waiting || crashed;
  return (
    <main class="er-start">
      <h1>erArk</h1>
      {canResume && (
        <button type="button" disabled={disabled} onClick={() => void sendSession({ t: "resume_game" })}>
          返回当前游戏
        </button>
      )}
      {latest && (
        <button type="button" disabled={disabled} onClick={() => void sendSession({ t: "load", slot: latest.id })}>
          继续游戏
        </button>
      )}
      <button type="button" disabled={disabled} onClick={() => void sendSession({ t: "new_game" })}>
        开始新游戏
      </button>
      <button type="button" disabled={disabled || !latest} onClick={() => setLoading(true)}>
        读取存档
      </button>
      {loading ? (
        <SaveDialog mode="load" onClose={() => setLoading(false)} />
      ) : crashed ? (
        <CrashBanner />
      ) : (
        error && <p role="alert">{error}</p>
      )}
    </main>
  );
}

export function SaveHeaderActions() {
  const { waiting, crashed, sendSession } = useGame();
  const [mode, setMode] = useState<DialogMode | null>(null);
  const disabled = waiting || crashed;
  return (
    <div class="er-save-actions">
      <button type="button" disabled={disabled} onClick={() => setMode("save")}>
        存档
      </button>
      <button type="button" disabled={disabled} onClick={() => setMode("load")}>
        读档
      </button>
      <button type="button" disabled={disabled} onClick={() => void sendSession({ t: "open_menu" })}>
        主菜单
      </button>
      {mode && <SaveDialog mode={mode} onClose={() => setMode(null)} />}
    </div>
  );
}

function slotName(slot: SaveSlot) {
  return slot === "auto" ? "自动存档（睡前）" : `存档 ${MANUAL_SAVE_SLOTS.indexOf(slot) + 1}`;
}

function SaveDialog({ mode, onClose }: { readonly mode: DialogMode; readonly onClose: () => void }) {
  const { saves, sendSession, waiting, crashed, error } = useGame();
  const dialog = useRef<HTMLDialogElement>(null);
  const [feedback, setFeedback] = useState<string | undefined>("");
  const saving = mode === "save";
  const slots = saving ? MANUAL_SAVE_SLOTS : SAVE_SLOTS;
  const disabled = waiting || crashed;

  useLayoutEffect(() => {
    dialog.current?.showModal();
  }, []);

  async function submit(t: DialogMode | "delete_save", slot: SaveSlot) {
    setFeedback(undefined);
    if (!(await sendSession({ t, slot }))) return;
    if (t === "load") dialog.current?.close();
    else setFeedback(t === "save" ? `已保存至${slotName(slot)}。` : "已删除存档。");
  }

  return (
    <dialog class="er-save-dialog" ref={dialog} aria-labelledby="er-save-title" onClose={onClose}>
      <header>
        <h2 id="er-save-title">{saving ? "保存进度" : "读取存档"}</h2>
        <button type="button" onClick={() => dialog.current?.close()}>
          关闭
        </button>
      </header>
      <ul>
        {slots.map((slot) => {
          const save = saves?.find((item) => item.id === slot);
          return (
            <li key={slot}>
              <div>
                <strong>{slotName(slot)}</strong>
                {save ? (
                  <>
                    <span>{save.summary}</span>
                    <time dateTime={save.savedAt}>{new Date(save.savedAt).toLocaleString("zh-CN")}</time>
                  </>
                ) : (
                  <span>空槽位</span>
                )}
              </div>
              {(saving || save) && (
                <button type="button" disabled={disabled} onClick={() => void submit(mode, slot)}>
                  {saving ? (save ? "覆盖" : "保存") : "读取"}
                </button>
              )}
              {!saving && save && (
                <button type="button" disabled={disabled} onClick={() => void submit("delete_save", slot)}>
                  删除
                </button>
              )}
            </li>
          );
        })}
      </ul>
      {crashed ? <CrashBanner /> : <div role="status">{feedback ?? error}</div>}
    </dialog>
  );
}
