import { type Assembly, assemble, definePoint, type PluginDef, type Point } from "@erark/base";
import type { ClientMsg, Frame, GameScreen, Json, SaveSlotInfo, Snapshot, TurnPacket, ViewKey } from "@erark/protocol";
import { Component, type ComponentChildren, type ComponentType, createContext } from "preact";
import { useCallback, useContext, useEffect, useMemo, useRef, useState } from "preact/hooks";
import {
  createPagerState,
  type PagerMetrics,
  type PagerState,
  proceedPager,
  receiveTurn,
  reconcilePager,
  replayPager,
  skipPager,
} from "./pager.ts";
import { applyFrame, applyPacketTurns, type RpcTransport, selectEnabledPlugins, shouldReplayActFrame } from "./rpc.ts";

export const PANELS: Point<ComponentType> = definePoint<ComponentType>("web.panels");
export const CLOCK_HEADER: Point<ComponentType> = definePoint<ComponentType>("web.clock_header");

export interface Game {
  readonly snapshot: Snapshot;
  readonly packets: readonly TurnPacket[];
  readonly waiting: boolean;
  readonly crashed: boolean;
  readonly assembly: Assembly;
  readonly screen: GameScreen;
  readonly canResume: boolean;
  readonly saves: readonly SaveSlotInfo[] | undefined;
  readonly error: string | undefined;
  readonly sendSession: (msg: Exclude<ClientMsg, { t: "hello" | "act" }>) => Promise<boolean>;
  readonly act: (choiceId: string) => void;
}

export interface PagerContextValue {
  readonly pager: PagerState;
  readonly reconcile: (metrics: PagerMetrics) => void;
  readonly proceed: (viewportHeight: number, unreadHeight: number) => void;
  readonly skip: () => void;
}

export interface GameProviderProps {
  readonly send: RpcTransport;
  readonly plugins?: readonly PluginDef[];
  readonly assembly?: Assembly;
  readonly children: ComponentChildren;
}

const GameContext = createContext<Game | null>(null);
const PagerContext = createContext<PagerContextValue | null>(null);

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
        <div class="er-viewport">
          <div class="er-stream">
            <CrashBanner message="界面发生错误" />
          </div>
        </div>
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

const INITIAL_PROVIDER_STATE: {
  readonly frame: Frame | null;
  readonly packets: readonly TurnPacket[];
  readonly packetTurns: readonly (number | undefined)[];
  readonly pager: PagerState;
  readonly waiting: boolean;
  readonly crashed: boolean;
} = { frame: null, packets: [], packetTurns: [], pager: createPagerState(), waiting: true, crashed: false };

function GameProviderInner({ send, plugins, assembly: fixedAssembly, children }: GameProviderProps) {
  const [state, setState] = useState(INITIAL_PROVIDER_STATE);
  const sessionRef = useRef(0);
  const stateRef = useRef(state);
  stateRef.current = state;

  useEffect(() => {
    const session = ++sessionRef.current;
    stateRef.current = INITIAL_PROVIDER_STATE;
    setState(INITIAL_PROVIDER_STATE);
    send({ t: "hello" }).then(
      ({ frame }) => {
        if (sessionRef.current !== session) return;
        const packets = applyFrame([], frame);
        const packetTurns = applyPacketTurns([], frame);
        const pager = replayPager(packets, packetTurns);
        setState({ frame, packets, packetTurns, pager, waiting: false, crashed: false });
      },
      () => sessionRef.current === session && setState((s) => ({ ...s, waiting: false, crashed: true })),
    );
    return () => {
      sessionRef.current += 1;
    };
  }, [send]);

  const sendSession = useCallback(
    async (msg: Exclude<ClientMsg, { t: "hello" }>) => {
      const cur = stateRef.current;
      if (cur.frame === null || cur.waiting || cur.crashed) return false;
      const session = sessionRef.current;
      stateRef.current = { ...cur, waiting: true };
      setState((s) => ({ ...s, waiting: true }));
      try {
        const reply = await send(msg);
        if (sessionRef.current !== session) return false;
        const { frame } = reply;
        setState((s) => {
          if (msg.t !== "act" && frame.offset === s.packets.length && frame.packets.length === 0) {
            return { ...s, frame, waiting: false };
          }
          const packets = applyFrame(s.packets, frame);
          const packetTurns = applyPacketTurns(s.packetTurns, frame);
          const pager =
            msg.t === "act" && !shouldReplayActFrame(s.packets.length, msg.rev, reply)
              ? receiveTurn(s.pager, frame.packets)
              : replayPager(packets, packetTurns);
          return { frame, packets, packetTurns, pager, waiting: false, crashed: false };
        });
        return reply.status === 200;
      } catch {
        if (sessionRef.current === session) setState((s) => ({ ...s, waiting: false, crashed: true }));
        return false;
      }
    },
    [send],
  );

  const act = useCallback(
    (choice: string) => {
      const { frame, pager } = stateRef.current;
      if (frame === null || frame.screen === "menu" || pager.slot !== "panel") return;
      void sendSession({ t: "act", rev: frame.snapshot.rev, choice });
    },
    [sendSession],
  );

  const reconcile = useCallback((metrics: PagerMetrics) => {
    setState((s) => {
      const next = reconcilePager(s.pager, metrics);
      return next === s.pager ? s : { ...s, pager: next };
    });
  }, []);

  const proceed = useCallback((viewportHeight: number, unreadHeight: number) => {
    setState((s) => {
      const next = proceedPager(s.pager, viewportHeight, unreadHeight);
      return next === s.pager ? s : { ...s, pager: next };
    });
  }, []);

  const skip = useCallback(() => {
    setState((s) => {
      const next = skipPager(s.pager);
      return next === s.pager ? s : { ...s, pager: next };
    });
  }, []);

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
            screen: state.frame.screen ?? "playing",
            canResume: state.frame.canResume ?? false,
            saves: state.frame.saves,
            error: state.frame.error,
            sendSession,
            act,
          }
        : null,
    [state.frame, state.packets, state.waiting, state.crashed, resolvedAssembly, sendSession, act],
  );

  const pagerContext = useMemo<PagerContextValue>(
    () => ({
      pager: state.pager,
      reconcile,
      proceed,
      skip,
    }),
    [state.pager, reconcile, proceed, skip],
  );

  if (game === null) {
    return (
      <main class="er-app">
        <div class="er-viewport">
          <div class="er-stream">{state.crashed ? <CrashBanner /> : <p class="er-status">正在连接…</p>}</div>
        </div>
      </main>
    );
  }
  return (
    <GameContext.Provider value={game}>
      <PagerContext.Provider value={pagerContext}>{children}</PagerContext.Provider>
    </GameContext.Provider>
  );
}

export function useGame(): Game {
  const game = useContext(GameContext);
  if (game === null) throw new Error("useGame() must be called inside GameProvider");
  return game;
}

export function usePager(): PagerContextValue {
  const ctx = useContext(PagerContext);
  if (ctx === null) throw new Error("usePager() must be called inside GameProvider");
  return ctx;
}

export function useView<T extends Json>(key: ViewKey<T>): T {
  const { views } = useGame().snapshot;
  if (!Object.hasOwn(views, key.id)) throw new Error(`Missing view "${key.id}" in snapshot`);
  return views[key.id] as T;
}

export function usePoint<T>(point: Point<T>): readonly (readonly [key: string, value: T])[] {
  return useGame().assembly.entries(point);
}
