import type { PluginDef } from "@erark/base";
import { type ClientMsg, type Frame, type RpcResult, SAVE_SLOTS, type TurnPacket } from "@erark/protocol";

export type RpcTransport = (msg: ClientMsg) => Promise<RpcResult>;

function isSaveSlotInfo(value: unknown): boolean {
  if (typeof value !== "object" || value === null) return false;
  const slot = value as Record<string, unknown>;
  return (
    SAVE_SLOTS.some((id) => id === slot.id) &&
    slot.kind === (slot.id === "auto" ? "auto" : "manual") &&
    typeof slot.savedAt === "string" &&
    Number.isFinite(Date.parse(slot.savedAt)) &&
    new Date(slot.savedAt).toISOString() === slot.savedAt &&
    typeof slot.summary === "string" &&
    typeof slot.now === "number" &&
    Number.isSafeInteger(slot.now) &&
    slot.now >= 0
  );
}

function isFrame(v: unknown): v is Frame {
  if (typeof v !== "object" || v === null) return false;
  const f = v as Record<string, unknown>;
  const s = f.snapshot as Record<string, unknown> | null | undefined;
  return (
    (f.screen === undefined || f.screen === "menu" || f.screen === "playing") &&
    (f.canResume === undefined || typeof f.canResume === "boolean") &&
    (f.saves === undefined || (Array.isArray(f.saves) && f.saves.every(isSaveSlotInfo))) &&
    (f.error === undefined || typeof f.error === "string") &&
    Array.isArray(f.enabledPlugins) &&
    f.enabledPlugins.every((id) => typeof id === "string") &&
    Array.isArray(f.packets) &&
    (f.packetTurns === undefined ||
      (Array.isArray(f.packetTurns) &&
        f.packetTurns.length === f.packets.length &&
        f.packetTurns.every((t) => typeof t === "number" && Number.isInteger(t) && t >= 0))) &&
    typeof f.offset === "number" &&
    Number.isInteger(f.offset) &&
    f.offset >= 0 &&
    typeof s === "object" &&
    s !== null &&
    typeof s.rev === "number" &&
    typeof s.now === "number" &&
    typeof s.views === "object" &&
    s.views !== null &&
    Array.isArray(s.choices)
  );
}

export function shouldReplayActFrame(prevCount: number, sentRev: number, reply: RpcResult): boolean {
  return (
    reply.status === 409 ||
    reply.frame.offset < prevCount ||
    (reply.frame.offset === 0 && reply.frame.snapshot.rev !== sentRev + 1)
  );
}

export function createRpcTransport(url = "./rpc"): RpcTransport {
  return async (msg) => {
    const res = await fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(msg),
    });
    const { status } = res;
    if (status !== 200 && status !== 409) throw new Error(`RPC failed with HTTP ${status}`);
    const data: unknown = await res.json();
    if (!isFrame(data)) throw new Error("Invalid frame payload");
    return { status, frame: data };
  };
}

export function applyFrame(prev: readonly TurnPacket[], frame: Frame): readonly TurnPacket[] {
  return frame.offset === 0 ? [...frame.packets] : prev.slice(0, frame.offset).concat(frame.packets);
}

export function applyPacketTurns(prev: readonly (number | undefined)[], frame: Frame): readonly (number | undefined)[] {
  const incoming =
    frame.packetTurns?.length === frame.packets.length ? frame.packetTurns : frame.packets.map(() => undefined);
  return frame.offset === 0 ? [...incoming] : prev.slice(0, frame.offset).concat(incoming);
}

export function selectEnabledPlugins(
  available: readonly PluginDef[],
  enabledIds: readonly string[],
): readonly PluginDef[] {
  return enabledIds.flatMap((id) => available.filter((plugin) => plugin.id === id));
}

export function formatGameTime(minutes: number): string {
  const safe = Math.max(0, Math.floor(minutes));
  const day = Math.floor(safe / 1440) + 1;
  const hh = String(Math.floor((safe % 1440) / 60)).padStart(2, "0");
  const mm = String(safe % 60).padStart(2, "0");
  return `第${day}天 ${hh}:${mm}`;
}
