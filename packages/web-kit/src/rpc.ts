import type { PluginDef } from "@erark/base";
import type { ClientMsg, Frame, TurnPacket } from "@erark/protocol";

export type RpcTransport = (msg: ClientMsg) => Promise<Frame>;

function isFrame(v: unknown): v is Frame {
  if (typeof v !== "object" || v === null) return false;
  const f = v as Record<string, unknown>;
  const s = f.snapshot as Record<string, unknown> | null | undefined;
  return (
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

const resyncFrames = new WeakSet<Frame>();

export function isResyncFrame(frame: Frame): boolean {
  return resyncFrames.has(frame);
}

export function shouldReplayActFrame(prevCount: number, sentRev: number, frame: Frame): boolean {
  return isResyncFrame(frame) || frame.offset < prevCount || (frame.offset === 0 && frame.snapshot.rev !== sentRev + 1);
}

export function createRpcTransport(url = "./rpc"): RpcTransport {
  return async (msg) => {
    const res = await fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(msg),
    });
    if (!res.ok && res.status !== 409) throw new Error(`RPC failed with HTTP ${res.status}`);
    const data: unknown = await res.json();
    if (!isFrame(data)) throw new Error("Invalid frame payload");
    if (res.status === 409) resyncFrames.add(data);
    return data;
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
  const byId = new Map<string, PluginDef>();
  for (const plugin of available) {
    if (byId.has(plugin.id)) throw new Error(`Duplicate web plugin id "${plugin.id}"`);
    byId.set(plugin.id, plugin);
  }
  return enabledIds.flatMap((id) => {
    const plugin = byId.get(id);
    return plugin ? [plugin] : [];
  });
}

export function formatGameTime(minutes: number): string {
  const safe = Math.max(0, Math.floor(minutes));
  const day = Math.floor(safe / 1440) + 1;
  const hh = String(Math.floor((safe % 1440) / 60)).padStart(2, "0");
  const mm = String(safe % 60).padStart(2, "0");
  return `第${day}天 ${hh}:${mm}`;
}
