import type { NarrativePiece, StoryPacket, SummaryPacket, TurnPacket } from "@erark/protocol";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "preact/hooks";
import { createInputHistory, newerInput, olderInput, rememberInput } from "./input-history.ts";
import { CLOCK_HEADER, CrashBanner, PANELS, useGame, usePoint } from "./provider.tsx";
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

function renderPacket(packet: TurnPacket, key: number) {
  return packet.kind === "story" ? (
    <StoryPacketView key={key} packet={packet} />
  ) : (
    <SummaryPacketView key={key} packet={packet} />
  );
}

export function Scrollback() {
  const { packets, packetTurns } = useGame();
  return useMemo(() => {
    const rounds: TurnPacket[][] = [];
    let turn: number | undefined;
    for (const [i, packet] of packets.entries()) {
      const visible =
        packet.kind === "summary"
          ? packet.deltas.length > 0
          : packet.notice?.some((p) => p.text.trim()) || packet.story?.some((p) => p.text.trim());
      if (!visible) continue;
      const last = rounds.at(-1);
      if (last && turn === packetTurns[i]) last.push(packet);
      else rounds.push([packet]);
      turn = packetTurns[i];
    }
    return (
      <div class="er-scrollback">
        {rounds.map((round, i) => (
          <div class="er-round" key={i}>
            {round.map(renderPacket)}
          </div>
        ))}
      </div>
    );
  }, [packets, packetTurns]);
}

export function Choices() {
  const { snapshot, waiting, crashed, act } = useGame();
  if (snapshot.choices.length === 0) return null;
  return (
    <div class="er-choices">
      {snapshot.choices.map((c, idx) => (
        <button
          type="button"
          class="er-choice"
          key={c.id}
          data-choice-index={idx}
          disabled={waiting || crashed}
          onClick={() => act(c.id)}
        >
          <span class="er-choice-index">[{idx}]</span>
          <span class="er-choice-label">{c.label}</span>
        </button>
      ))}
    </div>
  );
}

export function TailPanel() {
  const { snapshot, crashed, saves, error } = useGame();
  const panels = usePoint(PANELS);
  const ClockHeader = usePoint(CLOCK_HEADER).at(-1)?.[1];
  return (
    <section class="er-tail" data-rev={snapshot.rev}>
      <header class="er-clock">
        {ClockHeader ? <ClockHeader /> : <time>{formatGameTime(snapshot.now)}</time>}
        {saves !== undefined && <SaveHeaderActions />}
      </header>
      {crashed ? (
        <CrashBanner />
      ) : (
        <>
          {error && <CrashBanner message={error} />}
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

function isFinePointer(): boolean {
  return typeof window !== "undefined" && window.matchMedia?.("(pointer: fine)").matches;
}

export function GameShell() {
  return useGame().screen === "menu" ? <StartMenu /> : <PlayingGame />;
}

function PlayingGame() {
  const { snapshot, waiting, crashed, act } = useGame();
  const logRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const history = useRef(createInputHistory());
  const [input, setInput] = useState("");
  const [browsing, setBrowsing] = useState(false);

  function follow() {
    logRef.current?.scrollTo({ top: 0 });
    setBrowsing(false);
    if (isFinePointer()) inputRef.current?.focus({ preventScroll: true });
  }

  useLayoutEffect(() => {
    logRef.current?.querySelector(".er-round:last-child")?.scrollIntoView({ block: "start" });
    if (isFinePointer()) inputRef.current?.focus({ preventScroll: true });
  }, [snapshot.rev]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.target instanceof Element && e.target.closest("dialog")) return;
      if (e.defaultPrevented || e.isComposing || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key !== "PageUp" && e.key !== "PageDown") return;
      const log = logRef.current;
      if (!log) return;
      e.preventDefault();
      log.scrollTop += log.clientHeight * (e.key === "PageUp" ? -0.85 : 0.85);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  function onInputKeyDown(e: KeyboardEvent) {
    if (e.defaultPrevented || e.isComposing || e.metaKey || e.ctrlKey || e.altKey) return;
    if (input === "" && (e.key === "Enter" || e.key === " ")) {
      e.preventDefault();
      follow();
    } else if (e.key === "Enter") {
      e.preventDefault();
      const trimmed = input.trim();
      if (waiting || crashed || !/^\d+$/.test(trimmed)) return;
      const choice = snapshot.choices[Number(trimmed)];
      if (!choice) return;
      history.current = rememberInput(history.current, trimmed);
      setInput("");
      act(choice.id);
    } else if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      e.preventDefault();
      const next = e.key === "ArrowUp" ? olderInput(history.current, input) : newerInput(history.current);
      history.current = next.state;
      if (next.text !== null) setInput(next.text);
    }
  }

  return (
    <main class="er-app">
      <TailPanel />
      <div
        class="er-log"
        role="log"
        aria-live="polite"
        ref={logRef}
        onScroll={(e) => setBrowsing(e.currentTarget.scrollTop < -1)}
      >
        <Scrollback />
      </div>
      <div class="er-command-bar">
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
          onInput={(e) => setInput(e.currentTarget.value)}
          onKeyDown={onInputKeyDown}
        />
        {browsing && (
          <button type="button" class="er-badge" onClick={follow}>
            ↓最新
          </button>
        )}
      </div>
    </main>
  );
}
