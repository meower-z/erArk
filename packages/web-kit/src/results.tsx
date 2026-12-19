import { definePoint } from "@erark/base";
import type { DeltaEntry, NarrativePiece, StoryPacket, SummaryPacket, TurnPacket } from "@erark/protocol";
import type { ComponentChildren } from "preact";
import { useEffect, useLayoutEffect, useMemo, useRef } from "preact/hooks";
import { type Game, useGame } from "./provider.tsx";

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

export const FEATURED_STORIES = definePoint<true>("web.featured_stories");

function visible(packet: TurnPacket) {
  return packet.kind === "summary"
    ? packet.deltas.length > 0
    : packet.notice?.some((p) => p.text.trim()) || packet.story?.some((p) => p.text.trim());
}

function useRounds() {
  const { packets, packetTurns } = useGame();
  return useMemo(() => {
    const rounds: TurnPacket[][] = [];
    let turn: number | undefined;
    for (const [i, packet] of packets.entries()) {
      if (!visible(packet)) continue;
      const last = rounds.at(-1);
      if (last && turn === packetTurns[i]) last.push(packet);
      else rounds.push([packet]);
      turn = packetTurns[i];
    }
    return rounds;
  }, [packets, packetTurns]);
}

function renderRound(round: readonly TurnPacket[], key = 0) {
  return (
    <div class="er-round" key={key}>
      {round.map(renderPacket)}
    </div>
  );
}

export function Scrollback() {
  const rounds = useRounds();
  return (
    <div class="er-scrollback">
      {!rounds.length && <p>暂无记录</p>}
      {rounds.map(renderRound)}
    </div>
  );
}

interface PointerStart {
  readonly x: number;
  readonly y: number;
  readonly scrollTop: number;
  readonly scrollLeft: number;
  readonly selection: string;
}

function selectedText(): string {
  const selection = window.getSelection();
  return selection && !selection.isCollapsed ? selection.toString() : "";
}

function advanceReading(el: HTMLElement): boolean {
  const maxScroll = el.scrollHeight - el.clientHeight;
  if (maxScroll - el.scrollTop <= 1) return false;
  const line = Number.parseFloat(getComputedStyle(el.querySelector("p") ?? el).lineHeight);
  const overlap = Number.isFinite(line) ? line : 0;
  const step = Math.max(
    1,
    Math.round(Math.min(el.clientHeight * 0.85, Math.max(el.clientHeight * 0.5, el.clientHeight - overlap))),
  );
  const before = el.scrollTop;
  el.scrollTop = Math.min(maxScroll, before + step);
  return el.scrollTop > before;
}

function ReadingBox({
  class: className,
  role,
  onDismiss,
  children,
}: {
  readonly class: string;
  readonly role?: "log";
  readonly onDismiss: () => void;
  readonly children: ComponentChildren;
}) {
  const box = useRef<HTMLDivElement>(null);
  const dismissRef = useRef(onDismiss);
  dismissRef.current = onDismiss;
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    let down: PointerStart | null = null;
    const onPointerDown = (e: PointerEvent) => {
      if (e.button !== 0 || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) {
        down = null;
        return;
      }
      down = {
        x: e.clientX,
        y: e.clientY,
        scrollTop: el.scrollTop,
        scrollLeft: el.scrollLeft,
        selection: selectedText(),
      };
    };
    const onPointerCancel = () => {
      down = null;
    };
    const onMouseDown = (e: MouseEvent) => {
      if (e.button === 0 && e.detail >= 2) e.preventDefault();
    };
    const onClick = (e: MouseEvent) => {
      const start = down;
      down = null;
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
      if (e.target instanceof Element && e.target.closest("button, a, input, textarea, select")) return;
      if (e.detail !== 0) {
        const rect = el.getBoundingClientRect();
        if (
          (el.scrollHeight > el.clientHeight && e.clientX >= rect.left + el.clientLeft + el.clientWidth) ||
          (el.scrollWidth > el.clientWidth && e.clientY >= rect.top + el.clientTop + el.clientHeight)
        ) {
          return;
        }
        if (
          start &&
          (Math.hypot(e.clientX - start.x, e.clientY - start.y) > 8 ||
            Math.abs(el.scrollTop - start.scrollTop) > 1 ||
            Math.abs(el.scrollLeft - start.scrollLeft) > 1)
        ) {
          return;
        }
      }
      const selection = selectedText();
      if (selection && (!start || selection !== start.selection)) return;
      e.stopPropagation();
      if (!advanceReading(el)) dismissRef.current();
    };
    el.addEventListener("pointerdown", onPointerDown);
    el.addEventListener("pointercancel", onPointerCancel);
    el.addEventListener("mousedown", onMouseDown);
    el.addEventListener("click", onClick);
    return () => {
      el.removeEventListener("pointerdown", onPointerDown);
      el.removeEventListener("pointercancel", onPointerCancel);
      el.removeEventListener("mousedown", onMouseDown);
      el.removeEventListener("click", onClick);
    };
  }, []);
  return (
    <div ref={box} role={role} class={`${className} er-reading`}>
      {children}
    </div>
  );
}

export function LogDialog({
  round,
  featured,
  onClose,
}: {
  round?: readonly TurnPacket[];
  featured?: boolean;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    dialog.current?.showModal();
    const log = dialog.current?.querySelector(".er-scrollback");
    if (log && !round) log.scrollTop = log.scrollHeight;
  }, [round]);
  return (
    <dialog onClose={onClose} ref={dialog} class="er-history" data-featured={featured} aria-labelledby="er-log-title">
      <header>
        <h2 id="er-log-title">{round ? "行动结果" : "行动记录"}</h2>
        <button
          type="button"
          aria-label={round ? "关闭结果并继续" : "关闭行动记录"}
          onClick={() => dialog.current?.close()}
        >
          关闭
        </button>
      </header>
      {round ? (
        <ReadingBox class="er-scrollback" onDismiss={() => dialog.current?.close()}>
          {renderRound(round)}
        </ReadingBox>
      ) : (
        <Scrollback />
      )}
    </dialog>
  );
}

function summaryOf(steps: Game["result"]): SummaryPacket[] {
  const changes = new Map<string, DeltaEntry>();
  let now = 0;
  for (const step of steps) {
    for (const packet of step) {
      if (packet.kind !== "summary") continue;
      now = packet.now;
      for (const delta of packet.deltas) {
        const key = `${delta.target}:${delta.stat}`;
        const first = changes.get(key);
        changes.set(key, first ? { ...delta, before: first.before, delta: first.delta + delta.delta } : delta);
      }
    }
  }
  return changes.size ? [{ kind: "summary", now, deltas: [...changes.values()] }] : [];
}

export function Result() {
  const { result, assembly, dismissResult } = useGame();
  if (!result.length) return null;
  const featured = result
    .flat()
    .filter((p) => p.kind === "story" && p.story?.length && assembly.get(FEATURED_STORIES, p.facts.action));
  const summary = summaryOf(result);
  if (featured.length) return <LogDialog featured round={[...featured, ...summary]} onClose={dismissResult} />;
  const stories = result.at(-1)?.filter((p): p is StoryPacket => p.kind === "story" && !!visible(p)) ?? [];
  const lines = stories.filter((packet) => packet.story?.length);
  if (lines.length) {
    const replies = lines.flatMap((packet) => {
      const story = packet.story?.filter((piece) => piece.kind === "speech");
      return story?.length ? [{ ...packet, story }] : [];
    });
    const notices = stories.filter(
      ({ story, facts }) =>
        !story?.length &&
        !lines.some(
          ({ facts: line }) =>
            line.actor === facts.actor &&
            line.action === facts.action &&
            line.target === facts.target &&
            line.now === facts.now,
        ),
    );
    return (
      <aside class="er-result" aria-label="行动结果">
        <ReadingBox class="er-log" role="log" onDismiss={dismissResult}>
          {renderRound([...(replies.length ? replies : lines), ...summary, ...notices])}
        </ReadingBox>
      </aside>
    );
  }
  if (!stories.length && !summary.length) return null;
  return (
    <ReadingBox role="log" class="er-log er-feedback" onDismiss={dismissResult}>
      {renderRound([...stories, ...summary])}
    </ReadingBox>
  );
}
