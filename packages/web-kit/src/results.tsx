import { definePoint } from "@erark/base";
import type { Choice, DeltaEntry, NarrativePiece, StoryPacket, SummaryPacket, TurnPacket } from "@erark/protocol";
import type { ComponentChildren } from "preact";
import { useCallback, useLayoutEffect, useMemo, useRef } from "preact/hooks";
import { panelActionsFor } from "./panels.ts";
import { type Game, useGame } from "./provider.tsx";
import "./results.css";

function clauses(text: string) {
  const parts = text.split(/(?<=[。！？；，])(?=[^”」。！？；，])/u);
  return parts.map((part, i) => (i ? [<span class="er-pause" key={i} />, part] : part));
}

function renderParagraph(parts: readonly string[]) {
  return parts.map((part, i) => {
    if (i % 2 === 0) {
      const afterQuote = /[。！？][”」]$/u.test(parts[i - 1] ?? "") && /^\p{L}/u.test(part);
      return afterQuote ? [<span class="er-pause" key={i} />, clauses(part)] : clauses(part);
    }
    const separate = /[：:]\s*$/u.test(parts[i - 1] ?? "") && i === parts.length - 2 && !parts[i + 1];
    return (
      <span class="er-quote" data-separate={separate} key={i}>
        {clauses(part)}
      </span>
    );
  });
}

function renderText(lines: readonly string[], first: number) {
  // 在连续正文中配对引号，再按原段落边界交替取出旁白与引语。
  const quotes = lines.join("").matchAll(/“[^“”]+”|「[^「」]+」/gu);
  let quote = quotes.next().value;
  let offset = 0;
  return lines.map((line, i) => {
    const parts: string[] = [];
    let cursor = 0;
    while (quote && quote.index < offset + line.length) {
      const open = Math.max(0, quote.index - offset);
      const end = quote.index + quote[0].length - offset;
      parts.push(line.slice(cursor, open), line.slice(open, end));
      cursor = end;
      if (end > line.length) break;
      quote = quotes.next().value;
    }
    parts.push(line.slice(cursor));
    offset += line.length;
    return <p key={first + i}>{renderParagraph(parts)}</p>;
  });
}

function renderPieces(pieces: readonly NarrativePiece[]) {
  const lines: string[] = [];
  return pieces.flatMap((p, i) => {
    if (p.kind === "speech") {
      return (
        <p class="er-quote" key={i}>
          <span class="er-speaker">{p.speaker}：</span>「{clauses(p.text)}」
        </p>
      );
    }
    lines.push(p.text);
    if (pieces[i + 1]?.kind === "text") return [];
    const paragraphs = renderText(lines, i + 1 - lines.length);
    lines.length = 0;
    return paragraphs;
  });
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

function isPlainClick(event: MouseEvent) {
  return !(event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey);
}

function isOutside(el: Element, event: MouseEvent) {
  const { left, right, top, bottom } = el.getBoundingClientRect();
  return event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom;
}

function splitParagraph(block: HTMLElement, height: number, tail: number) {
  const pauses = [...block.querySelectorAll<HTMLElement>(".er-pause")];
  const line = Number.parseFloat(getComputedStyle(block).lineHeight);
  for (let start = 0; pauses.length; start += height) {
    const rect = block.getBoundingClientRect();
    const remaining = rect.height + tail - start;
    if (remaining <= height) return;
    const target = remaining / Math.ceil(remaining / height);
    let best: { pause: HTMLElement; end: number; cost: number } | undefined;
    for (const pause of pauses) {
      const bottom = pause.getBoundingClientRect().bottom - rect.top - start;
      const end = Math.round(bottom / line) * line;
      if (end > height) break;
      if (end <= 0) continue;
      const cost = Math.abs(end - target) + (pause.previousElementSibling?.matches(".er-quote") ? 0 : line);
      if (!best || cost <= best.cost) best = { pause, end, cost };
    }
    if (best) {
      best.pause.style.cssText = `display:block;height:${height - best.end}px`;
      pauses.splice(0, pauses.indexOf(best.pause) + 1);
    }
  }
}

function groupParagraphs(el: HTMLElement) {
  const round = el.querySelector<HTMLElement>(".er-round");
  if (!round) return;
  const blocks = [...round.querySelectorAll<HTMLElement>(".er-story-body p, .er-summary, .er-notice:only-child")];
  let anchor = 0;
  const remember = () => {
    const top = el.getBoundingClientRect().top;
    anchor = blocks.findIndex((p) => p.getBoundingClientRect().bottom > top + 1);
  };
  const layout = () => {
    for (const pause of round.querySelectorAll(".er-pause[style]")) pause.removeAttribute("style");
    for (const block of blocks) block.style.removeProperty("margin-block-start");
    round.style.removeProperty("padding-block-end");
    el.removeAttribute("data-expanded");
    if (el.scrollHeight <= el.clientHeight + 1) return;
    el.setAttribute("data-expanded", "");
    const height = el.clientHeight;
    if (!height || el.scrollHeight <= height + 1) return;
    for (const [i, block] of blocks.entries()) {
      if (!block.matches(".er-story-body p")) continue;
      const rect = block.getBoundingClientRect();
      const tail = blocks[i + 1]?.matches(".er-summary") ? round.getBoundingClientRect().bottom - rect.bottom : 0;
      if (rect.height + tail > height) splitParagraph(block, height, tail);
    }
    const rects = blocks.map((block) => block.getBoundingClientRect());
    const { top, bottom: end } = round.getBoundingClientRect();
    let start = top;
    let resume = 0;
    for (const [i, rect] of rects.entries()) {
      const bottom = end - rect.top <= height ? end : rect.bottom;
      if (rect.top > start && bottom > start + height) {
        blocks[i]?.style.setProperty("margin-block-start", `${start + height - rect.top}px`);
        start = rect.top;
        if (i <= anchor) resume = i;
      }
      while (rect.bottom > start + height) start += height;
    }
    round.style.paddingBlockEnd = `${Math.max(0, height - (end - start))}px`;
    const first = blocks[resume];
    if (first) el.scrollTop += first.getBoundingClientRect().top - el.getBoundingClientRect().top;
  };
  const observer = new ResizeObserver(layout);
  observer.observe(el);
  for (const block of blocks) observer.observe(block);
  el.addEventListener("scroll", remember);
  return () => {
    observer.disconnect();
    el.removeEventListener("scroll", remember);
  };
}

function advanceReading(el: HTMLElement, dismiss: () => void) {
  const remaining = el.scrollHeight - el.clientHeight - el.scrollTop;
  if (remaining <= 1) return dismiss();
  if (el.closest(".er-result")) {
    el.scrollTop = (Math.floor(el.scrollTop / el.clientHeight) + 1) * el.clientHeight;
    return;
  }
  const lineHeight = Number.parseFloat(getComputedStyle(el.querySelector("p") ?? el).lineHeight) || 0;
  el.scrollTop += Math.max(el.clientHeight / 2, el.clientHeight - lineHeight);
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
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const frame = el.closest<HTMLElement>(".er-result");
    const surface = frame ?? el;
    const stopGrouping = frame && groupParagraphs(el);
    let press: { x: number; y: number; top: number; selected: string | undefined } | undefined;
    const remember = (event: PointerEvent) => {
      press = { x: event.clientX, y: event.clientY, top: el.scrollTop, selected: window.getSelection()?.toString() };
    };
    const cancel = () => {
      press = undefined;
    };
    const preventWordSelection = (event: MouseEvent) => {
      if (event.target instanceof Element && event.target.closest("button, a, input, select, textarea")) return;
      if (event.button === 0 && event.detail >= 2) event.preventDefault();
    };
    const read = (event: MouseEvent) => {
      const start = press;
      cancel();
      if (!isPlainClick(event)) return;
      if (event.target instanceof Element && event.target.closest("button, a, input, select, textarea")) return;
      if (
        event.detail &&
        (!start || start.top !== el.scrollTop || Math.hypot(event.clientX - start.x, event.clientY - start.y) > 8)
      )
        return;
      if (
        el.scrollHeight > el.clientHeight &&
        event.clientX >= el.getBoundingClientRect().left + el.clientLeft + el.clientWidth
      )
        return;
      const selected = window.getSelection()?.toString();
      if (selected && selected !== start?.selected) return;
      advanceReading(el, onDismiss);
    };
    const pageLog = (event: KeyboardEvent) => {
      if (event.key !== "PageUp" && event.key !== "PageDown" && event.key !== "Escape") return;
      if (event.defaultPrevented || event.isComposing || event.metaKey || event.ctrlKey || event.altKey) return;
      if (document.querySelector(":modal")) return;
      if (event.target instanceof Element && event.target.closest("textarea, [contenteditable], input")) return;
      event.preventDefault();
      if (event.key === "Escape") onDismiss();
      else el.scrollTop += el.clientHeight * (event.key === "PageUp" ? -0.85 : 0.85);
    };
    const controller = new AbortController();
    const { signal } = controller;
    surface.addEventListener("pointerdown", remember, { signal });
    surface.addEventListener("pointercancel", cancel, { signal });
    surface.addEventListener("mousedown", preventWordSelection, { signal });
    surface.addEventListener("click", read, { signal });
    if (role === "log") window.addEventListener("keydown", pageLog, { signal });
    return () => {
      controller.abort();
      stopGrouping?.();
    };
  }, [onDismiss]);
  return (
    <div
      ref={box}
      role={role}
      aria-keyshortcuts={role === "log" ? "PageUp PageDown Escape" : undefined}
      class={`${className} er-reading`}
    >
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
  const close = useCallback(() => dialog.current?.close(), []);
  const isRound = round !== undefined;
  useLayoutEffect(() => {
    const el = dialog.current;
    if (!el) return;
    if (!el.open) el.showModal();
    if (!isRound) {
      const log = el.querySelector(".er-scrollback");
      if (log) log.scrollTop = log.scrollHeight;
      return;
    }
    let press: { x: number; y: number; selected: string | undefined } | undefined;
    const remember = (event: PointerEvent) => {
      press =
        event.target === el && isOutside(el, event)
          ? { x: event.clientX, y: event.clientY, selected: window.getSelection()?.toString() }
          : undefined;
    };
    const cancel = () => {
      press = undefined;
    };
    const dismissBackdrop = (event: MouseEvent) => {
      const start = press;
      cancel();
      if (event.target !== el || !isOutside(el, event) || !isPlainClick(event)) return;
      if (!start || Math.hypot(event.clientX - start.x, event.clientY - start.y) > 8) return;
      const selected = window.getSelection()?.toString();
      if (selected && selected !== start.selected) return;
      el.close();
    };
    const controller = new AbortController();
    const { signal } = controller;
    el.addEventListener("pointerdown", remember, { signal });
    el.addEventListener("pointercancel", cancel, { signal });
    el.addEventListener("click", dismissBackdrop, { signal });
    return () => controller.abort();
  }, [isRound]);
  return round ? (
    <dialog onClose={onClose} ref={dialog} class="er-history" data-featured={featured} aria-label="行动结果">
      <ReadingBox class="er-scrollback" onDismiss={close}>
        {renderRound(round)}
      </ReadingBox>
    </dialog>
  ) : (
    <dialog onClose={onClose} ref={dialog} class="er-history" aria-labelledby="er-log-title">
      <header>
        <h2 id="er-log-title">行动记录</h2>
        <button type="button" aria-label="关闭行动记录" onClick={close}>
          关闭
        </button>
      </header>
      <Scrollback />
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

function ResultActions({ actions }: { readonly actions: readonly Choice[] }) {
  const { act, waiting, crashed } = useGame();
  if (!actions.length) return null;
  return (
    <div class="er-result-actions">
      {actions.map((choice) => (
        <button key={choice.id} type="button" disabled={waiting || crashed} onClick={() => act(choice.id)}>
          {choice.label}
        </button>
      ))}
    </div>
  );
}

export function Result() {
  const { result, assembly, dismissResult, allChoices } = useGame();
  if (!result.length) return null;
  const featured = result
    .flat()
    .filter((p) => p.kind === "story" && p.story?.length && assembly.get(FEATURED_STORIES, p.facts.action));
  const summary = summaryOf(result);
  if (featured.length) return <LogDialog featured round={[...featured, ...summary]} onClose={dismissResult} />;
  const stories = result.at(-1)?.filter((p): p is StoryPacket => p.kind === "story" && !!visible(p)) ?? [];
  const actions = panelActionsFor(assembly, stories, allChoices);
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
          <ResultActions actions={actions} />
        </ReadingBox>
      </aside>
    );
  }
  if (!stories.length && !summary.length) return null;
  return (
    <ReadingBox role="log" class="er-log er-feedback" onDismiss={dismissResult}>
      {renderRound([...stories, ...summary])}
      <ResultActions actions={actions} />
    </ReadingBox>
  );
}
