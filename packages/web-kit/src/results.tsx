import type { NarrativePiece, StoryPacket, SummaryPacket, TurnPacket } from "@erark/protocol";
import { useLayoutEffect, useMemo, useRef, useState } from "preact/hooks";
import { useGame } from "./provider.tsx";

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

function useRounds() {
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
    return rounds;
  }, [packets, packetTurns]);
}

export function Scrollback() {
  const rounds = useRounds();
  return (
    <div class="er-scrollback">
      {!rounds.length && <p>暂无记录</p>}
      {rounds.map((round, i) => (
        <div class="er-round" key={i}>
          {round.map(renderPacket)}
        </div>
      ))}
    </div>
  );
}

export function History({ onClose }: { onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    dialog.current?.showModal();
    const log = dialog.current?.querySelector(".er-scrollback");
    if (log) log.scrollTop = log.scrollHeight;
  }, []);
  return (
    <dialog onClose={onClose} ref={dialog} class="er-history" aria-labelledby="er-log-title">
      <header>
        <h2 id="er-log-title">行动记录</h2>
        <button type="button" aria-label="关闭行动记录" onClick={() => dialog.current?.close()}>
          关闭
        </button>
      </header>
      <Scrollback />
    </dialog>
  );
}

export function Result() {
  const rounds = useRounds();
  const round = rounds.at(-1);
  const [dismissed, setDismissed] = useState<TurnPacket>();
  if (!round || dismissed === round[0]) return null;
  return (
    <aside class="er-result" aria-label="行动结果">
      <div class="er-log" role="log" key={rounds.length}>
        <div class="er-round">{round.map(renderPacket)}</div>
      </div>
      <button type="button" aria-label="关闭" onClick={() => setDismissed(round[0])}>
        ×
      </button>
    </aside>
  );
}
