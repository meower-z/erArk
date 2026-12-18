import { definePoint } from "@erark/base";
import type { ComponentChildren, ComponentType } from "preact";
import { useEffect, useState } from "preact/hooks";
import { CLOCK_HEADER, CrashBanner, PANELS, useGame, usePoint } from "./provider.tsx";
import { LogDialog, Stage, type StageContent } from "./results.tsx";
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
export type Placement = "hidden" | "primary";
type Placements = ReadonlyMap<string, Placement>;

export function Choices({ placements }: { placements?: Placements | undefined }) {
  const { snapshot, waiting, crashed, act } = useGame();
  const choices = snapshot.choices.filter(({ id }) => placements?.get(id) !== "hidden");
  return (
    <section class="er-choices" aria-label="可执行指令">
      {choices.length
        ? choices.map(({ id, label }) => (
            <button
              key={id}
              type="button"
              class="er-choice"
              data-primary={placements?.get(id) === "primary" || undefined}
              disabled={waiting || crashed}
              onClick={() => act(id)}
            >
              {label}
            </button>
          ))
        : "暂无可用指令"}
    </section>
  );
}

interface PlayProps {
  title?: ComponentChildren;
  backdrop?: ComponentChildren;
  side?: ComponentChildren;
  status?: ComponentChildren;
  children?: StageContent;
  placements?: Placements | undefined;
}

export function TailPanel({ title, backdrop, side, status, children, placements }: PlayProps) {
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
            <Stage>{children}</Stage>
            <aside class="er-panel-slot">
              {panels.map(([key, Panel]) => (
                <Panel key={key} />
              ))}
              {status}
            </aside>
          </div>
          <Choices placements={placements} />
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
