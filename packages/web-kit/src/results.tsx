import { definePoint } from "@erark/base";
import type { DeltaEntry, NarrativePiece, StoryPacket, SummaryPacket, TurnPacket } from "@erark/protocol";
import { useLayoutEffect, useMemo, useRef, useState } from "preact/hooks";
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
      {round ? <div class="er-scrollback">{renderRound(round)}</div> : <Scrollback />}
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
      <Dialogue
        preview={[...(replies.length ? replies : lines), ...summary, ...notices]}
        round={[...stories, ...summary]}
        onClose={dismissResult}
      />
    );
  }
  if (!stories.length && !summary.length) return null;
  return (
    <div role="log" class="er-log er-feedback">
      {renderRound([...stories, ...summary])}
    </div>
  );
}

function Dialogue({
  preview,
  round,
  onClose,
}: {
  preview: readonly TurnPacket[];
  round: readonly TurnPacket[];
  onClose: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  if (expanded) return <LogDialog round={round} onClose={onClose} />;
  return (
    <aside class="er-result" aria-label="行动结果">
      <div class="er-log" role="log">
        {renderRound(preview)}
      </div>
      <button type="button" aria-label="关闭" onClick={onClose}>
        ×
      </button>
      <button
        type="button"
        class="er-expand"
        aria-label="行动结果"
        aria-haspopup="dialog"
        onClick={() => setExpanded(true)}
      >
        <svg width="20" height="20" aria-hidden="true">
          <path d="M3 10v7h7M10 3h7v7M3 17 17 3" fill="none" stroke="currentColor" stroke-width="1.7" />
        </svg>
      </button>
    </aside>
  );
}
