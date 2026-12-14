import { type Assembly, assemble, definePoint, type PluginDef, type Point } from "@erark/base";
import type {
  Frame,
  Json,
  NarrativePiece,
  Snapshot,
  StoryPacket,
  SummaryPacket,
  TurnPacket,
  ViewKey,
} from "@erark/protocol";
import { Component, type ComponentChildren, type ComponentType, createContext } from "preact";
import { useCallback, useContext, useEffect, useMemo, useRef, useState } from "preact/hooks";
import { applyFrame, formatGameTime, type RpcTransport, selectEnabledPlugins } from "./rpc.ts";

export { applyFrame, createRpcTransport, formatGameTime, type RpcTransport, selectEnabledPlugins } from "./rpc.ts";

export const PANELS: Point<ComponentType> = definePoint<ComponentType>("web.panels");

export interface Game {
  readonly snapshot: Snapshot;
  readonly packets: readonly TurnPacket[];
  readonly waiting: boolean;
  readonly crashed: boolean;
  readonly assembly: Assembly;
  readonly act: (choiceId: string) => void;
}

export interface GameProviderProps {
  readonly send: RpcTransport;
  readonly plugins?: readonly PluginDef[];
  readonly assembly?: Assembly;
  readonly children: ComponentChildren;
}

const GameContext = createContext<Game | null>(null);

export function CrashBanner({ message = "后端已停止运行" }: { readonly message?: string }) {
  return (
    <div class="er-crash" role="alert">
      {message}
    </div>
  );
}

class CrashBoundary extends Component<{ readonly children: ComponentChildren }, { readonly crashed: boolean }> {
  override state = { crashed: false };
  static override getDerivedStateFromError() {
    return { crashed: true };
  }
  render() {
    return this.state.crashed ? (
      <main class="er-app">
        <CrashBanner message="界面发生错误" />
      </main>
    ) : (
      this.props.children
    );
  }
}

export function GameProvider(props: GameProviderProps) {
  return (
    <CrashBoundary>
      <GameProviderInner {...props} />
    </CrashBoundary>
  );
}

function GameProviderInner({ send, plugins, assembly: fixedAssembly, children }: GameProviderProps) {
  const [state, setState] = useState<{
    readonly frame: Frame | null;
    readonly packets: readonly TurnPacket[];
    readonly waiting: boolean;
    readonly crashed: boolean;
  }>({ frame: null, packets: [], waiting: true, crashed: false });
  const sessionRef = useRef(0);
  const stateRef = useRef(state);
  stateRef.current = state;

  useEffect(() => {
    const session = ++sessionRef.current;
    const init = { frame: null, packets: [], waiting: true, crashed: false };
    stateRef.current = init;
    setState(init);
    send({ t: "hello" }).then(
      (frame) =>
        sessionRef.current === session &&
        setState({ frame, packets: applyFrame([], frame), waiting: false, crashed: false }),
      () => sessionRef.current === session && setState((s) => ({ ...s, waiting: false, crashed: true })),
    );
    return () => {
      sessionRef.current += 1;
    };
  }, [send]);

  const act = useCallback(
    (choiceId: string) => {
      const cur = stateRef.current;
      if (cur.frame === null || cur.waiting || cur.crashed) return;
      const session = sessionRef.current;
      stateRef.current = { ...cur, waiting: true };
      setState((s) => ({ ...s, waiting: true }));
      send({ t: "act", rev: cur.frame.snapshot.rev, choice: choiceId }).then(
        (frame) =>
          sessionRef.current === session &&
          setState((s) => ({ frame, packets: applyFrame(s.packets, frame), waiting: false, crashed: false })),
        () => sessionRef.current === session && setState((s) => ({ ...s, waiting: false, crashed: true })),
      );
    },
    [send],
  );

  const enabledKey = state.frame === null ? null : JSON.stringify(state.frame.enabledPlugins);
  const resolvedAssembly = useMemo(() => {
    if (fixedAssembly !== undefined) return fixedAssembly;
    if (enabledKey === null) return null;
    return assemble(selectEnabledPlugins(plugins ?? [], JSON.parse(enabledKey) as readonly string[]));
  }, [fixedAssembly, plugins, enabledKey]);

  const game = useMemo<Game | null>(
    () =>
      state.frame && resolvedAssembly
        ? {
            snapshot: state.frame.snapshot,
            packets: state.packets,
            waiting: state.waiting,
            crashed: state.crashed,
            assembly: resolvedAssembly,
            act,
          }
        : null,
    [state.frame, state.packets, state.waiting, state.crashed, resolvedAssembly, act],
  );

  if (game === null) {
    return <main class="er-app">{state.crashed ? <CrashBanner /> : <p class="er-status">正在连接…</p>}</main>;
  }
  return <GameContext.Provider value={game}>{children}</GameContext.Provider>;
}

export function useGame(): Game {
  const game = useContext(GameContext);
  if (game === null) throw new Error("useGame() must be called inside GameProvider");
  return game;
}

export function useView<T extends Json>(key: ViewKey<T>): T {
  const { views } = useGame().snapshot;
  if (!Object.hasOwn(views, key.id)) throw new Error(`Missing view "${key.id}" in snapshot`);
  return views[key.id] as T;
}

export function usePoint<T>(point: Point<T>): readonly (readonly [key: string, value: T])[] {
  return useGame().assembly.entries(point);
}

function renderPieces(pieces: readonly NarrativePiece[]) {
  return pieces.map((p, i) =>
    p.kind === "speech" ? (
      <p key={i}>
        <span class="er-speaker">{p.speaker}：</span>「{p.text}」
      </p>
    ) : (
      <p key={i}>{p.text}</p>
    ),
  );
}

export function StoryPacketView({ packet }: { readonly packet: StoryPacket }) {
  const notice = packet.notice?.length ? packet.notice : null;
  const story = packet.story?.length ? packet.story : null;
  if (!notice && !story) return null;
  return (
    <article class="er-packet er-story" data-packet="story">
      {notice && <div class="er-notice">{renderPieces(notice)}</div>}
      {story && <div class="er-story-body">{renderPieces(story)}</div>}
    </article>
  );
}

export function SummaryPacketView({ packet }: { readonly packet: SummaryPacket }) {
  if (packet.deltas.length === 0) return null;
  return (
    <article class="er-packet er-summary" data-packet="summary">
      <ul class="er-deltas">
        {packet.deltas.map((d) => (
          <li class="er-delta" key={`${d.target}:${d.stat}`}>
            <span>
              {d.targetName} {d.label}
            </span>
            <span class="er-delta-num" data-sign={d.delta > 0 ? "pos" : d.delta < 0 ? "neg" : "zero"}>
              {d.delta > 0 ? `+${d.delta}` : d.delta}
            </span>
            <span class="er-delta-range">
              {d.before} → {d.after}
            </span>
          </li>
        ))}
      </ul>
    </article>
  );
}

export function Scrollback() {
  const { packets } = useGame();
  if (packets.length === 0) return null;
  return (
    <div class="er-scrollback" role="log" aria-live="polite">
      {packets.map((packet, idx) =>
        packet.kind === "story" ? (
          <StoryPacketView key={idx} packet={packet} />
        ) : (
          <SummaryPacketView key={idx} packet={packet} />
        ),
      )}
    </div>
  );
}

export function Choices() {
  const { snapshot, waiting, crashed, act } = useGame();
  if (snapshot.choices.length === 0) return null;
  return (
    <div class="er-choices">
      {snapshot.choices.map((c) => (
        <button type="button" class="er-choice" key={c.id} disabled={waiting || crashed} onClick={() => act(c.id)}>
          {c.label}
        </button>
      ))}
    </div>
  );
}

export function TailPanel() {
  const { snapshot, crashed } = useGame();
  const panels = usePoint(PANELS);
  return (
    <section class="er-tail" data-rev={snapshot.rev}>
      <header class="er-clock">
        <time>{formatGameTime(snapshot.now)}</time>
      </header>
      {crashed ? (
        <CrashBanner />
      ) : (
        <>
          <div class="er-panel-slot">
            {panels.map(([key, Panel]) => (
              <Panel key={key} />
            ))}
          </div>
          <Choices />
        </>
      )}
    </section>
  );
}

export function GameShell() {
  const { snapshot, packets } = useGame();
  const tailRef = useRef<HTMLDivElement>(null);
  const nearBottomRef = useRef(true);
  const readyRef = useRef(false);

  useEffect(() => {
    const onScroll = () => {
      nearBottomRef.current = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 80;
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => {
    if (!readyRef.current) {
      readyRef.current = true;
      return;
    }
    if (nearBottomRef.current) tailRef.current?.scrollIntoView({ block: "end" });
  }, [snapshot.rev, packets.length]);

  return (
    <main class="er-app">
      <Scrollback />
      <div ref={tailRef}>
        <TailPanel />
      </div>
    </main>
  );
}
