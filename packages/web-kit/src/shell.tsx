import type { NarrativePiece, StoryPacket, SummaryPacket, TurnPacket } from "@erark/protocol";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";
import {
  createInputHistory,
  type InputHistoryState,
  newerInput,
  nextMergeCandidate,
  olderInput,
  type PagerState,
  rememberInput,
  shouldPinTop,
  type ViewMode,
} from "./pager.ts";
import { CrashBanner, PANELS, useGame, usePager, usePoint } from "./provider.tsx";
import { formatGameTime } from "./rpc.ts";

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

export function Scrollback({
  viewportHeight,
  unreadRef,
}: {
  readonly viewportHeight?: number;
  readonly unreadRef?: { current: HTMLDivElement | null };
} = {}) {
  const { pager } = usePager();
  const hasContent = pager.historyRounds.length > 0 || pager.activePackets.length > 0 || pager.slot === "spacer";
  return (
    <div class="er-scrollback" role="log" aria-live="polite">
      {hasContent && (
        <>
          {pager.historyRounds.map((round, roundIdx) => (
            <div class="er-round" data-round={roundIdx} key={roundIdx}>
              {round.map((packet, idx) => renderPacket(packet, idx))}
            </div>
          ))}
          {pager.slot === "spacer" && (
            <div
              class="er-spacer"
              data-slot="spacer"
              aria-hidden="true"
              style={{ height: `${Math.max(0, viewportHeight ?? 0)}px` }}
            />
          )}
          {pager.activePackets.length > 0 && (
            <div class="er-round er-round-active" data-round="active">
              {pager.activePackets.slice(0, pager.unreadIndex).map((packet, idx) => renderPacket(packet, idx))}
              <div class="er-unread" ref={unreadRef ?? null}>
                {pager.activePackets
                  .slice(pager.unreadIndex)
                  .map((packet, idx) => renderPacket(packet, pager.unreadIndex + idx))}
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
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

function isFinePointer(): boolean {
  return typeof window !== "undefined" && window.matchMedia?.("(pointer: fine)").matches;
}

export function GameShell() {
  const { snapshot, waiting, crashed, act } = useGame();
  const { pager, reconcile, proceed, skip } = usePager();
  const viewportRef = useRef<HTMLDivElement>(null);
  const unreadRef = useRef<HTMLDivElement>(null);
  const probeRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const expectedScrollRef = useRef<number | null>(null);
  const pinnedRef = useRef(false);
  const historyRef = useRef<InputHistoryState>(createInputHistory());
  const prevRevRef = useRef(snapshot.rev);

  const [viewMode, setViewMode] = useState<ViewMode>("follow");
  const [viewportHeight, setViewportHeight] = useState(0);
  const [input, setInput] = useState("");
  const viewModeRef = useRef<ViewMode>(viewMode);
  viewModeRef.current = viewMode;
  const pagerRef = useRef<PagerState>(pager);
  pagerRef.current = pager;

  const focusInput = useCallback(() => {
    if (isFinePointer()) inputRef.current?.focus({ preventScroll: true });
  }, []);

  const alignViewport = useCallback((mode: ViewMode, cur: PagerState) => {
    const vp = viewportRef.current;
    if (vp === null) return;
    const vh = vp.clientHeight;
    const unreadEl = unreadRef.current;
    const unreadH = unreadEl ? unreadEl.getBoundingClientRect().height : 0;
    const pin = cur.activePackets.length > 0 && shouldPinTop(vh, unreadH, cur.pageOffset);
    pinnedRef.current = pin;
    if (mode !== "follow") return;
    const maxScroll = Math.max(0, vp.scrollHeight - vh);
    let target = maxScroll;
    if (pin && unreadEl !== null) {
      const top = unreadEl.getBoundingClientRect().top - vp.getBoundingClientRect().top + vp.scrollTop;
      target = Math.max(0, Math.min(maxScroll, Math.round(top + cur.pageOffset)));
    }
    if (Math.abs(vp.scrollTop - target) > 0.5) {
      expectedScrollRef.current = target;
      vp.scrollTop = target;
    } else if (pin) {
      expectedScrollRef.current = target;
    }
  }, []);

  useEffect(() => {
    const vp = viewportRef.current;
    if (vp === null || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => {
      const h = vp.clientHeight;
      if (h > 0) setViewportHeight((prev) => (prev === h ? prev : h));
    });
    ro.observe(vp);
    return () => ro.disconnect();
  }, []);

  useLayoutEffect(() => {
    const vp = viewportRef.current;
    if (vp === null) return;
    const vh = vp.clientHeight;
    if (vh > 0 && vh !== viewportHeight) setViewportHeight(vh);
    let mode = viewMode;
    if (prevRevRef.current !== snapshot.rev) {
      prevRevRef.current = snapshot.rev;
      if (viewMode !== "follow") {
        mode = "follow";
        viewModeRef.current = "follow";
        setViewMode("follow");
      }
    }
    if (pager.settling) {
      const unreadEl = unreadRef.current;
      const unreadH = unreadEl ? unreadEl.getBoundingClientRect().height : 0;
      const probeEl = probeRef.current;
      const gap = unreadEl ? Number.parseFloat(getComputedStyle(unreadEl).rowGap) || 0 : 0;
      const nextPacketHeight = probeEl ? probeEl.getBoundingClientRect().height + gap : undefined;
      reconcile({
        viewportHeight: vh,
        unreadHeight: unreadH,
        ...(nextPacketHeight === undefined ? {} : { nextPacketHeight }),
      });
      return;
    }
    alignViewport(mode, pager);
  }, [pager, snapshot.rev, viewMode, viewportHeight, reconcile, alignViewport]);

  useEffect(() => {
    if (pager.slot === "panel" && !waiting && !crashed) focusInput();
  }, [pager.slot, waiting, crashed, snapshot.rev, focusInput]);

  const follow = useCallback(() => {
    viewModeRef.current = "follow";
    setViewMode("follow");
    alignViewport("follow", pagerRef.current);
    focusInput();
  }, [alignViewport, focusInput]);

  const advance = useCallback(() => {
    const vp = viewportRef.current;
    const unreadEl = unreadRef.current;
    proceed(vp?.clientHeight ?? 0, unreadEl ? unreadEl.getBoundingClientRect().height : 0);
  }, [proceed]);

  const onScroll = useCallback(() => {
    const vp = viewportRef.current;
    if (vp === null) return;
    const expected = expectedScrollRef.current;
    if (expected !== null && Math.abs(vp.scrollTop - expected) <= 2) {
      expectedScrollRef.current = null;
      return;
    }
    expectedScrollRef.current = null;
    const atBottom = vp.scrollTop + vp.clientHeight >= vp.scrollHeight - 2;
    const nextMode: ViewMode = atBottom && !pinnedRef.current ? "follow" : "browsing";
    viewModeRef.current = nextMode;
    setViewMode((prev) => (prev === nextMode ? prev : nextMode));
  }, []);

  useEffect(() => {
    const vp = viewportRef.current;
    if (vp === null) return;
    const onClick = (e: MouseEvent) => {
      if (e.button !== 0) return;
      if (e.target instanceof Element && e.target.closest("button, a, input, textarea, select, [role='button']")) {
        return;
      }
      const rect = vp.getBoundingClientRect();
      if (e.clientX >= rect.left + vp.clientWidth || e.clientY >= rect.top + vp.clientHeight) return;
      if (window.getSelection()?.toString()) return;
      if (viewModeRef.current === "browsing") {
        follow();
        return;
      }
      focusInput();
      if (pagerRef.current.paused) advance();
    };
    const onContextMenu = (e: MouseEvent) => {
      e.preventDefault();
      viewModeRef.current = "follow";
      setViewMode("follow");
      skip();
      focusInput();
    };
    vp.addEventListener("click", onClick);
    vp.addEventListener("contextmenu", onContextMenu);
    return () => {
      vp.removeEventListener("click", onClick);
      vp.removeEventListener("contextmenu", onContextMenu);
    };
  }, [follow, focusInput, advance, skip]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "PageUp" || e.key === "PageDown") {
        const vp = viewportRef.current;
        if (vp !== null) {
          e.preventDefault();
          const step = Math.max(1, Math.floor(vp.clientHeight * 0.85));
          vp.scrollTop += e.key === "PageUp" ? -step : step;
        }
        return;
      }
      if (e.key !== "Enter" && e.key !== " ") return;
      const active = document.activeElement;
      if (active instanceof Element && active.closest("input, textarea, select, button, a, [contenteditable='true']")) {
        return;
      }
      if (viewModeRef.current === "browsing") {
        e.preventDefault();
        follow();
      } else if (pagerRef.current.paused) {
        e.preventDefault();
        advance();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [follow, advance]);

  const onInputKeyDown = useCallback(
    (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "Enter") {
        e.preventDefault();
        const trimmed = input.trim();
        if (trimmed === "") {
          if (viewModeRef.current === "browsing") follow();
          else if (pagerRef.current.paused) advance();
          return;
        }
        if (pagerRef.current.slot !== "panel" || waiting || crashed || !/^\d+$/.test(trimmed)) return;
        const choice = snapshot.choices[Number.parseInt(trimmed, 10)];
        if (choice === undefined) return;
        historyRef.current = rememberInput(historyRef.current, trimmed);
        setInput("");
        viewModeRef.current = "follow";
        setViewMode("follow");
        act(choice.id);
        return;
      }
      if (e.key === " " && input === "" && (viewModeRef.current === "browsing" || pagerRef.current.paused)) {
        e.preventDefault();
        if (viewModeRef.current === "browsing") follow();
        else advance();
        return;
      }
      if (e.key === "ArrowUp" || e.key === "ArrowDown") {
        e.preventDefault();
        const next = e.key === "ArrowUp" ? olderInput(historyRef.current, input) : newerInput(historyRef.current);
        historyRef.current = next.state;
        if (next.text !== null) setInput(next.text);
      }
    },
    [act, advance, crashed, follow, input, snapshot.choices, waiting],
  );

  const probePacket = pager.settling ? nextMergeCandidate(pager) : null;
  const effectiveVh = viewportHeight || viewportRef.current?.clientHeight || 0;
  const isBrowsing = viewMode === "browsing";
  const showCue = pager.paused && !crashed;

  return (
    <main class="er-app" data-slot={pager.slot} data-view-mode={viewMode}>
      <div class="er-viewport" ref={viewportRef} onScroll={onScroll}>
        <div class="er-stream">
          <Scrollback viewportHeight={effectiveVh} unreadRef={unreadRef} />
          {probePacket !== null && (
            <div class="er-measure" aria-hidden="true" ref={probeRef}>
              {renderPacket(probePacket, 0)}
            </div>
          )}
          {pager.slot === "panel" && <TailPanel />}
        </div>
      </div>
      <div class="er-command-bar">
        <span class="er-prompt" aria-hidden="true">
          ~$
        </span>
        <input
          ref={inputRef}
          class="er-input"
          type="text"
          value={input}
          disabled={crashed}
          aria-label="指令输入"
          autoComplete="off"
          spellcheck={false}
          onInput={(e) => setInput((e.currentTarget as HTMLInputElement).value)}
          onKeyDown={onInputKeyDown}
        />
        <button
          type="button"
          class="er-badge"
          data-active={isBrowsing ? "true" : "false"}
          tabIndex={isBrowsing ? 0 : -1}
          aria-hidden={isBrowsing ? undefined : "true"}
          onClick={(e) => {
            e.stopPropagation();
            if (isBrowsing) follow();
          }}
        >
          ↓最新
        </button>
        <button
          type="button"
          class="er-cue"
          data-active={showCue ? "true" : "false"}
          tabIndex={showCue ? 0 : -1}
          aria-hidden={showCue ? undefined : "true"}
          onClick={(e) => {
            e.stopPropagation();
            if (isBrowsing) follow();
            else if (showCue) advance();
          }}
        >
          ▼继续
        </button>
      </div>
    </main>
  );
}
