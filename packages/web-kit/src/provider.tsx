import { type Assembly, assemble, definePoint, type PluginDef, type Point } from "@erark/base";
import type {
  Choice,
  ClientMsg,
  Frame,
  GameScreen,
  Json,
  SaveSlotInfo,
  Snapshot,
  TurnPacket,
  ViewKey,
} from "@erark/protocol";
import { Component, type ComponentChildren, type ComponentType, createContext } from "preact";
import { useCallback, useContext, useEffect, useMemo, useRef, useState } from "preact/hooks";
import { filterTopLevelChoices, hasResultPanel } from "./panels.ts";
import { applyFrame, applyPacketTurns, type RpcTransport, selectEnabledPlugins } from "./rpc.ts";

export const PANELS: Point<ComponentType> = definePoint<ComponentType>("web.panels");
export const CLOCK_HEADER: Point<ComponentType> = definePoint<ComponentType>("web.clock_header");

type SessionCommand = Exclude<ClientMsg, { t: "hello" | "act" }>;

type ActionResult = readonly (readonly TurnPacket[])[];

export interface Game {
  readonly result: ActionResult;
  readonly dismissResult: () => void;
  readonly snapshot: Snapshot;
  readonly allChoices: readonly Choice[];
  readonly packets: readonly TurnPacket[];
  readonly packetTurns: readonly number[];
  readonly waiting: boolean;
  readonly crashed: boolean;
  readonly assembly: Assembly;
  readonly screen: GameScreen;
  readonly canResume: boolean;
  readonly saves: readonly SaveSlotInfo[] | undefined;
  readonly error: string | undefined;
  readonly sendSession: (msg: SessionCommand) => Promise<boolean>;
  readonly act: (...choices: string[]) => void;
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
  readonly result: ActionResult;
  readonly packets: readonly TurnPacket[];
  readonly packetTurns: readonly number[];
  readonly waiting: boolean;
  readonly crashed: boolean;
  readonly generation: number;
} = { frame: null, result: [], packets: [], packetTurns: [], waiting: true, crashed: false, generation: 0 };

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
        setState({ frame, packets, packetTurns, result: [], waiting: false, crashed: false, generation: 0 });
      },
      () => sessionRef.current === session && setState((s) => ({ ...s, waiting: false, crashed: true })),
    );
    return () => {
      sessionRef.current += 1;
    };
  }, [send]);

  const enabledKey = state.frame === null ? null : JSON.stringify(state.frame.enabledPlugins);
  const resolvedAssembly = useMemo(() => {
    if (fixedAssembly !== undefined) return fixedAssembly;
    if (enabledKey === null) return null;
    return assemble(selectEnabledPlugins(plugins ?? [], JSON.parse(enabledKey) as readonly string[]));
  }, [fixedAssembly, plugins, enabledKey]);

  const sendSession = useCallback(
    async (...steps: [SessionCommand] | string[]) => {
      const cur = stateRef.current;
      if (cur.frame === null || cur.waiting || cur.crashed) return false;
      const session = sessionRef.current;
      const acting = typeof steps[0] === "string";
      const completed: (readonly TurnPacket[])[] = [];
      stateRef.current = { ...cur, waiting: true, result: acting ? [] : cur.result };
      setState(stateRef.current);
      let frame = cur.frame;
      let { packets, packetTurns, generation } = cur;
      let result: ActionResult | undefined = acting ? completed : undefined;
      let crashed = false;
      try {
        for (const step of steps) {
          let msg: ClientMsg;
          if (typeof step === "string") {
            if (frame.screen === "menu" || !frame.snapshot.choices.some(({ id }) => id === step)) return false;
            msg = { t: "act", rev: frame.snapshot.rev, choice: step };
          } else {
            msg = step;
          }
          const reply = await send(msg);
          if (sessionRef.current !== session) return false;
          frame = reply.frame;
          const accepted = reply.status === 200 && frame.error === undefined;
          if (reply.status === 409) completed.length = 0;
          else if (accepted && msg.t === "act") completed.push(frame.packets);
          if (frame.offset !== packets.length || frame.packets.length > 0) {
            packets = applyFrame(packets, frame);
            packetTurns = applyPacketTurns(packetTurns, frame);
          }
          if (accepted && msg.t === "load") {
            result = [frame.packets.filter((p) => p.kind === "story" && !p.story?.length)];
            generation += 1;
          }
          if (msg.t === "new_game") result = [];
          if (accepted && msg.t === "open_menu" && resolvedAssembly && hasResultPanel(resolvedAssembly, cur.result))
            result = [];
          if (!accepted) return false;
        }
        return true;
      } catch {
        crashed = true;
        return false;
      } finally {
        if (sessionRef.current === session) {
          setState((s) => ({
            frame,
            packets,
            packetTurns,
            waiting: false,
            crashed,
            result: result ?? s.result,
            generation,
          }));
        }
      }
    },
    [send, resolvedAssembly],
  );

  const game = useMemo<Game | null>(() => {
    if (!state.frame || !resolvedAssembly) return null;
    const rawSnapshot = state.frame.snapshot;
    const choices = filterTopLevelChoices(resolvedAssembly, rawSnapshot.choices);
    const snapshot = choices === rawSnapshot.choices ? rawSnapshot : { ...rawSnapshot, choices };
    return {
      snapshot,
      allChoices: rawSnapshot.choices,
      result: state.result,
      dismissResult: () => setState((s) => ({ ...s, result: [] })),
      packets: state.packets,
      packetTurns: state.packetTurns,
      waiting: state.waiting,
      crashed: state.crashed,
      assembly: resolvedAssembly,
      screen: state.frame.screen ?? "playing",
      canResume: state.frame.canResume ?? false,
      saves: state.frame.saves,
      error: state.frame.error,
      sendSession,
      act: sendSession,
    };
  }, [state, resolvedAssembly, sendSession]);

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
    <GameContext.Provider key={state.generation} value={game}>
      {children}
    </GameContext.Provider>
  );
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
