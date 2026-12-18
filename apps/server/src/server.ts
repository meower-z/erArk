import { readdirSync, readFileSync } from "node:fs";
import { readFile, realpath, stat } from "node:fs/promises";
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import { extname, resolve, sep } from "node:path";
import { pathToFileURL } from "node:url";
import { assemble, type PluginDef } from "@erark/base";
import type { ClientMsg } from "@erark/protocol";
import { createSession, type Session, type SlotStorage } from "@erark/session";
import { createFileSlotStorage } from "./saves.ts";

export const DEFAULT_SAVE_DIR = resolve(import.meta.dirname, "../../../saves");

export const DEFAULT_CONFIG_PATH: string = resolve(import.meta.dirname, "../../../config/plugins.json");
export const DEFAULT_DIST_DIR: string = resolve(import.meta.dirname, "../../web/dist");
export const PLUGINS_DIR: string = resolve(import.meta.dirname, "../../../plugins");

const MAX_BODY_BYTES = 65536;
const MIME: Readonly<Record<string, string>> = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon",
};

export interface SessionConfigOptions {
  readonly configPath?: string;
  readonly playerId?: string;
  readonly seed?: bigint;
  readonly saveDir?: string;
  readonly saveStorage?: SlotStorage;
}

export interface ServerOptions extends SessionConfigOptions {
  readonly session?: Session;
  readonly distDir?: string;
  readonly host?: string;
  readonly port?: number;
}

export interface RunningServer {
  readonly server: Server;
  readonly url: string;
  readonly port: number;
  readonly close: () => Promise<void>;
}

export function loadEnabledPluginIds(configPath: string = DEFAULT_CONFIG_PATH): readonly string[] {
  const raw: unknown = JSON.parse(readFileSync(configPath, "utf8"));
  if (
    typeof raw !== "object" ||
    raw === null ||
    Array.isArray(raw) ||
    !("enabled" in raw) ||
    !Array.isArray(raw.enabled) ||
    !raw.enabled.every((id): id is string => typeof id === "string")
  ) {
    throw new Error(`Invalid plugin config "${configPath}": expected { "enabled": string[] }`);
  }
  return Object.freeze([...raw.enabled]);
}

export function loadPlugins(configPath: string, pluginsDir: string = PLUGINS_DIR): Promise<PluginDef[]> {
  const folders = readdirSync(pluginsDir, { withFileTypes: true }).flatMap((d) => (d.isDirectory() ? [d.name] : []));
  return Promise.all(
    loadEnabledPluginIds(configPath).map(async (id) => {
      if (!folders.includes(id)) throw new Error(`Unknown enabled plugin "${id}": no folder in "${pluginsDir}"`);
      const url = pathToFileURL(resolve(pluginsDir, id, "index.ts")).href;
      const plugin: PluginDef | undefined = (await import(url)).default;
      if (plugin?.id !== id) throw new Error(`Plugin folder "${id}" must default-export a plugin with id "${id}"`);
      return plugin;
    }),
  );
}

export async function createSessionFromConfig(options: SessionConfigOptions = {}): Promise<Session> {
  const saveStorage =
    options.saveStorage ?? (options.saveDir === undefined ? undefined : createFileSlotStorage(options.saveDir));
  return createSession({
    ...(saveStorage && { saveStorage }),
    assembly: assemble(await loadPlugins(options.configPath ?? DEFAULT_CONFIG_PATH)),
    ...(options.playerId === undefined ? {} : { playerId: options.playerId }),
    ...(options.seed === undefined ? {} : { seed: options.seed }),
  });
}

function replyJson(res: ServerResponse, status: number, body: unknown, headers?: Record<string, string>): void {
  res.writeHead(status, { ...headers, "content-type": "application/json; charset=utf-8" });
  res.end(JSON.stringify(body));
}

function replyText(res: ServerResponse, status: number, text: string, headers?: Record<string, string>): void {
  res.writeHead(status, headers);
  res.end(text);
}

function parseClientMsg(raw: string): ClientMsg | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return null;
  const obj = parsed as Record<string, unknown>;
  if (obj.t === "hello" || obj.t === "new_game" || obj.t === "open_menu" || obj.t === "resume_game")
    return { t: obj.t };
  if ((obj.t === "save" || obj.t === "load" || obj.t === "delete_save") && typeof obj.slot === "string")
    return { t: obj.t, slot: obj.slot };
  if (
    obj.t === "act" &&
    typeof obj.rev === "number" &&
    Number.isSafeInteger(obj.rev) &&
    typeof obj.choice === "string"
  ) {
    return { t: "act", rev: obj.rev, choice: obj.choice };
  }
  return null;
}

async function readBody(req: IncomingMessage): Promise<string | null> {
  const chunks: Buffer[] = [];
  let total = 0;
  for await (const chunk of req.iterator({ destroyOnReturn: false })) {
    const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    total += buf.length;
    if (total > MAX_BODY_BYTES) break;
    chunks.push(buf);
  }
  if (total > MAX_BODY_BYTES) {
    req.resume();
    return null;
  }
  return Buffer.concat(chunks).toString("utf8");
}

export function createRequestHandler(
  session: Session,
  distDir: string = DEFAULT_DIST_DIR,
): (req: IncomingMessage, res: ServerResponse) => Promise<void> {
  const distRoot = resolve(distDir);
  const distPrefix = distRoot.endsWith(sep) ? distRoot : `${distRoot}${sep}`;

  return async (req, res) => {
    const pathname = (req.url ?? "/").split("?")[0] ?? "/";
    if (pathname === "/rpc") {
      if (req.method !== "POST") return replyText(res, 405, "method not allowed", { allow: "POST" });
      const contentType = (req.headers["content-type"] ?? "").split(";", 1)[0]?.trim().toLowerCase();
      if (contentType !== "application/json") return replyJson(res, 415, { error: "unsupported media type" });
      const raw = await readBody(req);
      if (raw === null) return replyJson(res, 413, { error: "request body too large" }, { connection: "close" });
      const msg = parseClientMsg(raw);
      if (msg === null) return replyJson(res, 400, { error: "invalid rpc message" });
      try {
        const result = session.handle(msg);
        return replyJson(res, result.status, result.frame);
      } catch {
        return replyJson(res, 500, { error: "internal server error" });
      }
    }
    if (req.method !== "GET") return replyText(res, 405, "method not allowed", { allow: "GET" });
    let decoded: string;
    try {
      decoded = decodeURIComponent(pathname);
    } catch {
      return replyText(res, 400, "bad request");
    }
    if (decoded.includes("\0")) return replyText(res, 403, "forbidden");
    const filePath = resolve(distRoot, decoded.replace(/^\/+/, "") || "index.html");
    if (!filePath.startsWith(distPrefix)) return replyText(res, 403, "forbidden");
    try {
      const [realRoot, realFile] = await Promise.all([realpath(distRoot), realpath(filePath)]);
      const realPrefix = realRoot.endsWith(sep) ? realRoot : `${realRoot}${sep}`;
      if (!realFile.startsWith(realPrefix)) return replyText(res, 403, "forbidden");
      const info = await stat(realFile);
      if (!info.isFile()) return replyText(res, 404, "not found");
      const body = await readFile(realFile);
      res.writeHead(200, { "content-type": MIME[extname(realFile)] ?? "application/octet-stream" });
      res.end(body);
    } catch {
      replyText(res, 404, "not found");
    }
  };
}

export async function startServer(options: ServerOptions = {}): Promise<RunningServer> {
  const session = options.session ?? (await createSessionFromConfig(options));
  const handler = createRequestHandler(session, options.distDir ?? DEFAULT_DIST_DIR);
  const server = createServer((req, res) => {
    void handler(req, res).catch(() => {
      if (!res.headersSent) res.writeHead(500);
      res.end();
    });
  });
  const host = options.host ?? "127.0.0.1";
  await new Promise<void>((ok, fail) => {
    const onListening = () => {
      server.off("error", fail);
      ok();
    };
    server.once("error", fail);
    server.listen(options.port ?? 0, host, onListening);
  });
  const addr = server.address();
  if (addr === null || typeof addr === "string") throw new Error("Server did not bind to an IP address");
  const urlHost = host.includes(":") && !host.startsWith("[") ? `[${host}]` : host;
  return {
    server,
    url: `http://${urlHost}:${addr.port}/`,
    port: addr.port,
    close: () => new Promise<void>((ok, fail) => server.close((err) => (err ? fail(err) : ok()))),
  };
}
