import { resolve } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import type { Frame, NarrativePiece, TurnPacket } from "@erark/protocol";
import type { Session } from "@erark/session";
import { createSessionFromConfig, DEFAULT_CONFIG_PATH } from "./server.ts";

function formatPiece(piece: NarrativePiece): string {
  return piece.kind === "speech" ? `${piece.speaker}: 「${piece.text}」` : piece.text;
}

function formatPacket(packet: TurnPacket): string[] {
  if (packet.kind === "story") {
    const lines: string[] = [];
    for (const p of packet.notice ?? []) lines.push(formatPiece(p));
    for (const p of packet.story ?? []) lines.push(formatPiece(p));
    return lines;
  }
  return packet.deltas.map(
    (d) => `${d.targetName} ${d.label}: ${d.delta > 0 ? `+${d.delta}` : d.delta} (${d.before} -> ${d.after})`,
  );
}

export function formatFrame(frame: Frame): string {
  const lines: string[] = [];
  for (const packet of frame.packets) lines.push(...formatPacket(packet));
  lines.push(`[rev=${frame.snapshot.rev} now=${frame.snapshot.now}]`);
  if (frame.snapshot.choices.length === 0) {
    lines.push("(no choices)");
  } else {
    for (const [idx, choice] of frame.snapshot.choices.entries()) {
      lines.push(`${idx + 1}. ${choice.label}`);
    }
  }
  return `${lines.join("\n")}\n`;
}

export async function runCli(
  session: Session,
  input: NodeJS.ReadableStream,
  output: NodeJS.WritableStream,
): Promise<void> {
  let frame = session.handle({ t: "hello" }).frame;
  output.write(formatFrame(frame));
  const rl = createInterface({ input, crlfDelay: Number.POSITIVE_INFINITY });
  try {
    for await (const raw of rl) {
      const text = raw.trim();
      if (text.length === 0) continue;
      if (text === "q" || text === "quit" || text === "exit") break;
      const num = Number(text);
      const indexed =
        Number.isInteger(num) && num >= 1 && num <= frame.snapshot.choices.length
          ? frame.snapshot.choices[num - 1]?.id
          : undefined;
      const choice = indexed ?? text;
      const reply = session.handle({ t: "act", rev: frame.snapshot.rev, choice });
      frame = reply.frame;
      if (reply.status === 409) output.write("[resync 409]\n");
      output.write(formatFrame(frame));
    }
  } finally {
    rl.close();
  }
}

const isEntry = process.argv[1] !== undefined && resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isEntry) {
  const session = await createSessionFromConfig({
    configPath: process.env.ERARK_PLUGINS_CONFIG ?? DEFAULT_CONFIG_PATH,
  });
  await runCli(session, process.stdin, process.stdout);
}
