import { definePoint } from "@erark/base";
import type { ComponentChildren, ComponentType } from "preact";
import { useCallback, useLayoutEffect, useRef, useState } from "preact/hooks";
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

export interface ChoiceDialogProps {
  readonly onClose: () => void;
}

export const PLAY_LAYOUT = definePoint<ComponentType>("web.play_layout");
export const PINNED_COMMANDS = definePoint<true>("web.pinned_commands");
export const CHOICE_DIALOGS = definePoint<ComponentType<ChoiceDialogProps>>("web.choice_dialogs");

export interface Command {
  readonly id: string | null;
  readonly label: string;
  readonly primary?: boolean;
}

export function Choices({ commands }: { commands?: readonly Command[] | undefined }) {
  const { assembly, snapshot, waiting, crashed, act } = useGame();
  const choices: readonly Command[] = commands ?? snapshot.choices;
  const [openDialog, setOpenDialog] = useState<string | null>(null);
  const Dialog =
    !crashed && openDialog !== null && choices.some((choice) => choice.id === openDialog)
      ? assembly.get(CHOICE_DIALOGS, openDialog)
      : undefined;
  useLayoutEffect(() => {
    if (openDialog !== null && Dialog === undefined) setOpenDialog(null);
  }, [openDialog, Dialog]);
  const pinned: ComponentChildren[] = [];
  const local: ComponentChildren[] = [];
  for (const { id, label, primary } of choices) {
    const group = id && assembly.get(PINNED_COMMANDS, id) ? pinned : local;
    const hasDialog = id !== null && assembly.get(CHOICE_DIALOGS, id) !== undefined;
    group.push(
      <button
        key={id ?? label}
        type="button"
        class="er-choice"
        data-primary={primary}
        aria-haspopup={hasDialog ? "dialog" : undefined}
        disabled={id === null || waiting || crashed}
        onClick={id === null ? undefined : hasDialog ? () => setOpenDialog(id) : () => act(id)}
      >
        {label}
      </button>,
    );
  }
  const localRef = useRef<HTMLDivElement>(null);
  const syncOverflow = useCallback(() => {
    const el = localRef.current;
    if (!el) return;
    el.toggleAttribute("data-more-up", el.scrollTop > 1);
    el.toggleAttribute("data-more-down", el.scrollTop + el.clientHeight < el.scrollHeight - 1);
  }, []);
  useLayoutEffect(() => {
    const el = localRef.current;
    if (!el) return;
    syncOverflow();
    const observer = new ResizeObserver(syncOverflow);
    observer.observe(el);
    return () => observer.disconnect();
  }, [choices, syncOverflow]);
  return (
    <>
      <section class="er-choices" aria-label="可执行指令" data-pinned={pinned.length > 0 || undefined}>
        {choices.length ? (
          <>
            <div ref={localRef} class="er-local" onScroll={syncOverflow}>
              {local}
            </div>
            {pinned.length > 0 && <div class="er-pinned">{pinned}</div>}
          </>
        ) : (
          "暂无可用指令"
        )}
      </section>
      {Dialog && <Dialog onClose={() => setOpenDialog(null)} />}
    </>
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
