import { DEFAULT_CONFIG_PATH, DEFAULT_DIST_DIR, startServer } from "./server.ts";

const host = process.env.HOST ?? "127.0.0.1";
const rawPort = process.env.PORT;
const port = rawPort === undefined ? 3000 : rawPort.trim() === "" ? Number.NaN : Number(rawPort);
if (!Number.isInteger(port) || port < 0 || port > 65535) {
  throw new RangeError(`Invalid PORT "${String(rawPort)}"`);
}

const saveDir = process.env.ERARK_SAVE_DIR;
const running = await startServer({
  host,
  port,
  ...(saveDir === undefined ? {} : { saveDir }),
  configPath: process.env.ERARK_PLUGINS_CONFIG ?? DEFAULT_CONFIG_PATH,
  distDir: process.env.ERARK_WEB_DIST ?? DEFAULT_DIST_DIR,
});

process.stdout.write(`listening on ${running.url}\n`);
