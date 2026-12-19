import { definePoint } from "@erark/base";
import type { ComponentChildren, ComponentType } from "preact";
import { useEffect, useState } from "preact/hooks";
import { CLOCK_HEADER, CrashBanner, PANELS, useGame, usePoint } from "./provider.tsx";
import { LogDialog, Result } from "./results.tsx";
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
export const PINNED_COMMANDS = definePoint<true>("web.pinned_commands");

export interface Command {
  readonly id: string | null;
  readonly label: string;
  readonly primary?: boolean;
}

export function Choices({ commands }: { commands?: readonly Command[] | undefined }) {
  const { assembly, snapshot, waiting, crashed, act } = useGame();
  const choices: readonly Command[] = commands ?? snapshot.choices;
  const pinned: ComponentChildren[] = [];
  const local: ComponentChildren[] = [];
  for (const { id, label, primary } of choices) {
    const group = id && assembly.get(PINNED_COMMANDS, id) ? pinned : local;
    group.push(
      <button
        key={id ?? label}
        type="button"
        class="er-choice"
        data-primary={primary}
        disabled={id === null || waiting || crashed}
        onClick={id === null ? undefined : () => act(id)}
      >
        {label}
      </button>,
    );
  }
  return (
    <section class="er-choices" aria-label="可执行指令">
      {choices.length ? local : "暂无可用指令"}
      {pinned.length > 0 && <div class="er-pinned">{pinned}</div>}
    </section>
  );
}

interface PlayProps {
  title?: ComponentChildren;
  backdrop?: ComponentChildren;
  side?: ComponentChildren;
  status?: ComponentChildren;
  children?: ComponentChildren;
  commands?: readonly Command[] | undefined;
}

export function TailPanel({ title, backdrop, side, status, children, commands }: PlayProps) {
  const { snapshot, crashed, saves, error } = useGame();
  const panels = usePoint(PANELS);
  const ClockHeader = usePoint(CLOCK_HEADER).at(-1)?.[1];
  const [history, setHistory] = useState(false);
  useEffect(() => {
    function pageLog(e: KeyboardEvent) {
      if (e.key !== "PageUp" && e.key !== "PageDown") return;
      if (e.defaultPrevented || e.isComposing || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.target instanceof Element && e.target.closest("dialog, textarea, [contenteditable], input")) return;
      const log = document.querySelector(".er-log");
      if (!log) return;
      e.preventDefault();
      log.scrollTop += log.clientHeight * (e.key === "PageUp" ? -0.85 : 0.85);
    }
    window.addEventListener("keydown", pageLog);
    return () => window.removeEventListener("keydown", pageLog);
  }, []);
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
          <Choices commands={commands} />
        </>
      )}
      {error && <CrashBanner message={error} />}
      {history && <LogDialog onClose={() => setHistory(false)} />}
    </main>
  );
}

export function GameShell() {
  const Layout = usePoint(PLAY_LAYOUT).at(-1)?.[1] ?? TailPanel;
  return useGame().screen === "menu" ? <StartMenu /> : <Layout />;
}
