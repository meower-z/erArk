import { definePoint } from "@erark/base";
import type { ComponentChildren, ComponentType } from "preact";
import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";
import { createInputHistory, newerInput, olderInput, rememberInput } from "./input-history.ts";
import { CLOCK_HEADER, CrashBanner, PANELS, useGame, usePoint } from "./provider.tsx";
import { History, Result } from "./results.tsx";
import { formatGameTime } from "./rpc.ts";
import { SaveHeaderActions, StartMenu } from "./save-menu.tsx";

export function SectionRule({ title }: { readonly title: string }) {
  return (
    <div class="er-section-rule">
      <span class="er-section-rule-title">{title}</span>
    </div>
  );
}

export function DividerRule() {
  return <hr class="er-divider" />;
}

export const PLAY_LAYOUT = definePoint<ComponentType>("web.play_layout");
export type Placement = "inline" | "hidden" | "primary";
type Placements = ReadonlyMap<string, Placement>;

export function ChoiceButton({
  index,
  children,
  primary = false,
}: {
  index: number;
  children?: ComponentChildren;
  primary?: boolean;
}) {
  const { snapshot, waiting, crashed, act } = useGame();
  const choice = snapshot.choices[index];
  if (!choice) return null;
  return (
    <button
      type="button"
      class={children ? undefined : "er-choice"}
      aria-label={choice.label}
      data-primary={primary || undefined}
      data-choice-index={index}
      aria-keyshortcuts={String(index)}
      disabled={waiting || crashed}
      onClick={() => act(choice.id)}
    >
      <kbd>{index}</kbd>
      <span class="er-choice-label">{children ?? choice.label}</span>
    </button>
  );
}

export function Choices({ placements }: { placements?: Placements | undefined }) {
  const { snapshot } = useGame();
  const buttons = snapshot.choices.flatMap((choice, index) => {
    const place = placements?.get(choice.id);
    return place === "hidden" || place === "inline"
      ? []
      : [<ChoiceButton key={choice.id} index={index} primary={place === "primary"} />];
  });
  return (
    <section class="er-choices" aria-label="可执行指令">
      {buttons.length ? buttons : "暂无可用指令"}
    </section>
  );
}

function CommandInput({ placements }: { placements?: Placements | undefined }) {
  const { snapshot, waiting, crashed, act } = useGame();
  const inputRef = useRef<HTMLInputElement>(null);
  const history = useRef(createInputHistory());
  const [input, setInput] = useState("");
  useLayoutEffect(() => {
    if (window.matchMedia("(pointer: fine)").matches) inputRef.current?.focus({ preventScroll: true });
  }, [snapshot.rev]);
  useEffect(() => {
    function keydown(e: KeyboardEvent) {
      if (e.defaultPrevented || e.isComposing || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.target instanceof Element && e.target.closest("dialog, textarea, [contenteditable], input:not(.er-input)"))
        return;
      if (e.key === "PageUp" || e.key === "PageDown") {
        const log = document.querySelector(".er-log");
        if (log) {
          e.preventDefault();
          log.scrollTop += log.clientHeight * (e.key === "PageUp" ? -0.85 : 0.85);
        }
      } else if (/^\d$/.test(e.key) && e.target !== inputRef.current) {
        e.preventDefault();
        inputRef.current?.focus({ preventScroll: true });
        setInput((s) => s + e.key);
      }
    }
    window.addEventListener("keydown", keydown);
    return () => window.removeEventListener("keydown", keydown);
  }, []);
  function onInputKeyDown(e: KeyboardEvent) {
    if (e.defaultPrevented || e.isComposing || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "Enter") {
      e.preventDefault();
      const trimmed = input.trim();
      if (waiting || crashed || !/^\d+$/.test(trimmed)) return;
      const choice = snapshot.choices[Number(trimmed)];
      if (!choice || placements?.get(choice.id) === "hidden") return;
      history.current = rememberInput(history.current, trimmed);
      setInput("");
      act(choice.id);
    } else if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      e.preventDefault();
      const next = e.key === "ArrowUp" ? olderInput(history.current, input) : newerInput(history.current);
      history.current = next.state;
      if (next.text !== null) setInput(next.text);
    } else if (e.key === "Escape") setInput("");
  }
  return (
    <input
      ref={inputRef}
      class="er-input"
      type="text"
      inputMode="numeric"
      value={input}
      disabled={crashed}
      aria-label="指令输入"
      autoComplete="off"
      spellcheck={false}
      placeholder=" "
      onInput={(e) => setInput(e.currentTarget.value)}
      onKeyDown={onInputKeyDown}
    />
  );
}

interface PlayProps {
  title?: ComponentChildren;
  backdrop?: ComponentChildren;
  side?: ComponentChildren;
  status?: ComponentChildren;
  children?: ComponentChildren;
  placements?: Placements | undefined;
}

export function TailPanel({ title, backdrop, side, status, children, placements }: PlayProps) {
  const { snapshot, crashed, saves, error } = useGame();
  const panels = usePoint(PANELS);
  const ClockHeader = usePoint(CLOCK_HEADER).at(-1)?.[1];
  const [history, setHistory] = useState(false);
  return (
    <main class="er-app er-tail" aria-label="日常游玩主界面" data-rev={snapshot.rev}>
      {backdrop}
      <header class="er-top">
        {title}
        <div class="er-clock">{ClockHeader ? <ClockHeader /> : <time>{formatGameTime(snapshot.now)}</time>}</div>
        <div class="er-tools">
          <button type="button" aria-haspopup="dialog" aria-label="行动记录" onClick={() => setHistory(true)}>
            记录
          </button>
          {saves !== undefined && <SaveHeaderActions />}
        </div>
      </header>
      {crashed ? (
        <CrashBanner />
      ) : (
        <>
          <div class="er-play">
            {side}
            <div class="er-stage">
              {children}
              <Result />
            </div>
            <aside class="er-panel-slot">
              {panels.map(([key, Panel]) => (
                <Panel key={key} />
              ))}
              {status}
            </aside>
          </div>
          <Choices placements={placements} />
          <CommandInput placements={placements} />
        </>
      )}
      {error && <CrashBanner message={error} />}
      {history && <History onClose={() => setHistory(false)} />}
    </main>
  );
}

export function GameShell() {
  const Layout = usePoint(PLAY_LAYOUT).at(-1)?.[1] ?? TailPanel;
  return useGame().screen === "menu" ? <StartMenu /> : <Layout />;
}
