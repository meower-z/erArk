import assert from "node:assert/strict";
import { dirname, relative, resolve } from "node:path";
import { isCallExpression, isStringLiteral, type Node, SyntaxKind } from "typescript/unstable/ast";
import { API, type Project } from "typescript/unstable/sync";
import { checkPluginDescriptorExports } from "./descriptor_check.ts";
import { createOverlayFs, type OverlayFs } from "./overlay_fs.ts";
import {
  checkPluginsAndRegistries,
  isDefinePluginCall,
  type PluginEntryKind,
  type PluginImportMap,
  walkAst,
} from "./plugin_check.ts";

const ROOT = resolve(import.meta.dirname, "../..");
const BASE_INDEX = resolve(ROOT, "packages/base/src/index.ts");

interface Layer {
  readonly kind: "package" | "plugin-server" | "plugin-shared" | "plugin-web" | "app";
  readonly name: string;
  readonly root: string;
}

const rel = (p: string) => relative(ROOT, p).replaceAll("\\", "/");
const isPreact = (s: string) => s === "preact" || s.startsWith("preact/");

function classifyFile(filePath: string): Layer | null {
  const r = rel(filePath);
  const pkg = /^packages\/([^/]+)\/src\/.+$/.exec(r);
  if (pkg?.[1]) return { kind: "package", name: pkg[1], root: resolve(ROOT, "packages", pkg[1], "src") };
  const app = /^apps\/([^/]+)\/src\/.+$/.exec(r);
  if (app?.[1]) return { kind: "app", name: app[1], root: resolve(ROOT, "apps", app[1], "src") };
  const plg = /^plugins\/([^/]+)\/(.+)$/.exec(r);
  if (!plg?.[1] || !plg[2] || plg[2].startsWith("test/") || plg[2].endsWith(".test.ts")) return null;
  const root = resolve(ROOT, "plugins", plg[1]);
  const kind = plg[2] === "shared.ts" ? "plugin-shared" : plg[2] === "web.tsx" ? "plugin-web" : "plugin-server";
  return { kind, name: plg[1], root };
}

function parsePluginSpec(spec: string): { readonly name: string; readonly entry: PluginEntryKind } | null {
  const m = /^@erark\/plugin-([a-z][a-z0-9_]*)(?:\/(shared|web))?$/.exec(spec);
  return m?.[1] ? { name: m[1], entry: (m[2] as "shared" | "web" | undefined) ?? "server" } : null;
}

function isAllowedImport(layer: Layer, spec: string): boolean {
  const p = parsePluginSpec(spec);
  if (layer.kind === "package") {
    if (layer.name === "session")
      return spec === "@erark/base" || spec === "@erark/kernel" || spec === "@erark/protocol";
    if (layer.name === "web-kit") return spec === "@erark/base" || spec === "@erark/protocol" || isPreact(spec);
    return false;
  }
  if (layer.kind === "plugin-shared") {
    return (
      spec === "@erark/protocol" ||
      spec === "@erark/base" ||
      (p !== null && p.entry === "shared" && p.name !== layer.name)
    );
  }
  if (layer.kind === "plugin-server") {
    return (
      spec === "@erark/base" ||
      spec === "@erark/kernel" ||
      spec === "@erark/protocol" ||
      spec === "@erark/session" ||
      (p !== null && p.entry !== "web" && p.name !== layer.name)
    );
  }
  if (layer.kind === "plugin-web") {
    return (
      spec === "@erark/base" ||
      spec === "@erark/protocol" ||
      spec === "@erark/web-kit" ||
      isPreact(spec) ||
      (p !== null && p.entry !== "server" && p.name !== layer.name)
    );
  }
  if (layer.name === "server") {
    return (
      spec.startsWith("node:") ||
      spec === "@erark/base" ||
      spec === "@erark/protocol" ||
      spec === "@erark/session" ||
      (p !== null && p.entry !== "web")
    );
  }
  return (
    layer.name === "web" &&
    (spec === "@erark/base" ||
      spec === "@erark/protocol" ||
      spec === "@erark/web-kit" ||
      isPreact(spec) ||
      (p !== null && p.entry !== "server"))
  );
}

function resolveRelativeTarget(
  project: Project,
  imp: Node,
  fromFile: string,
  spec: string,
  overlay: OverlayFs,
): string {
  const symPath = project.checker.getSymbolAtLocation(imp)?.declarations[0]?.path;
  if (symPath !== undefined) return resolve(symPath);
  const base = resolve(dirname(fromFile), spec);
  for (const candidate of [base, `${base}.ts`, `${base}.tsx`, resolve(base, "index.ts"), resolve(base, "index.tsx")]) {
    if (overlay.hasFile(candidate)) return candidate;
  }
  return base;
}

function isAllowedRelativeLayer(from: Layer, to: Layer): boolean {
  if (from.kind === "plugin-web") return to.kind === "plugin-web" || to.kind === "plugin-shared";
  if (from.kind === "plugin-server") return to.kind === "plugin-server" || to.kind === "plugin-shared";
  if (from.kind === "plugin-shared") return to.kind === "plugin-shared";
  return true;
}

function recordPluginImport(map: PluginImportMap, layer: Layer, name: string, entry: PluginEntryKind): void {
  const key = `${layer.kind}:${layer.name}`;
  let byDep = map.get(key);
  if (byDep === undefined) {
    byDep = new Map();
    map.set(key, byDep);
  }
  let entries = byDep.get(name);
  if (entries === undefined) {
    entries = new Set();
    byDep.set(name, entries);
  }
  entries.add(entry);
}

function checkImportFences(projects: readonly Project[], overlay: OverlayFs, violations: string[]): PluginImportMap {
  const seen = new Set<string>();
  const pluginImports: PluginImportMap = new Map();
  for (const project of projects) {
    for (const fileName of project.program.getSourceFileNames()) {
      const layer = classifyFile(fileName);
      if (layer === null || seen.has(fileName)) continue;
      seen.add(fileName);
      const sf = project.program.getSourceFile(fileName);
      if (sf === undefined) continue;
      const r = rel(fileName);
      const isPluginEntry =
        layer.kind.startsWith("plugin-") &&
        (r === `plugins/${layer.name}/index.ts` || r === `plugins/${layer.name}/web.tsx`);
      walkAst(sf, (node) => {
        if (!isCallExpression(node)) return;
        if (node.expression.kind === SyntaxKind.ImportKeyword) {
          const first = node.arguments[0];
          if (!first || !isStringLiteral(first)) {
            violations.push(`${r}: dynamic import() must use a static string literal`);
          }
        } else if (
          layer.kind.startsWith("plugin-") &&
          !isPluginEntry &&
          isDefinePluginCall(project.checker, BASE_INDEX, node)
        ) {
          violations.push(`${r}: definePlugin() is only allowed in plugin index.ts or web.tsx`);
        }
      });
      for (const imp of sf.imports) {
        if (!isStringLiteral(imp)) continue;
        const spec = imp.text;
        if (spec.startsWith(".")) {
          const target = resolveRelativeTarget(project, imp, fileName, spec, overlay);
          const inside = relative(layer.root, target);
          if (inside.length === 0 || inside.startsWith("..") || inside.startsWith("/")) {
            violations.push(`${r}: relative import "${spec}" escapes unit boundary`);
            continue;
          }
          const targetLayer = classifyFile(target);
          if (targetLayer === null) {
            violations.push(`${r}: relative import "${spec}" targets non-production file`);
          } else if (!isAllowedRelativeLayer(layer, targetLayer)) {
            violations.push(`${r}: cross-target relative import "${spec}"`);
          }
          continue;
        }
        if (!isAllowedImport(layer, spec)) {
          violations.push(`${r}: forbidden import "${spec}" in layer ${layer.kind}:${layer.name}`);
          continue;
        }
        const ps = parsePluginSpec(spec);
        if (ps !== null && layer.kind.startsWith("plugin-")) {
          recordPluginImport(pluginImports, layer, ps.name, ps.entry);
        }
      }
    }
  }
  return pluginImports;
}

export function runBoundaryCheck(overrides?: Readonly<Record<string, string | null>>): readonly string[] {
  const overlay = createOverlayFs(ROOT, overrides);
  const api = new API(overlay.fs === undefined ? { cwd: ROOT } : { cwd: ROOT, fs: overlay.fs });
  try {
    const snap = api.updateSnapshot({ openProjects: ["tsconfig.json", "tsconfig.web.json"] });
    try {
      const nodeProj = snap.getProject(resolve(ROOT, "tsconfig.json"));
      const webProj = snap.getProject(resolve(ROOT, "tsconfig.web.json"));
      assert(nodeProj !== undefined && webProj !== undefined);
      const pluginNames = overlay.listSubdirs(resolve(ROOT, "plugins"));
      const violations: string[] = [];
      const pluginImports = checkImportFences([nodeProj, webProj], overlay, violations);
      checkPluginsAndRegistries(
        { root: ROOT, baseIndex: BASE_INDEX, rel },
        nodeProj,
        webProj,
        pluginNames,
        pluginImports,
        overlay,
        violations,
      );
      checkPluginDescriptorExports(
        ROOT,
        nodeProj,
        webProj,
        (fileName) => /^plugins\/[^/]+\/(?:index\.ts|shared\.ts|web\.tsx)$/.test(rel(fileName)),
        rel,
        violations,
      );
      return violations;
    } finally {
      snap.dispose();
    }
  } finally {
    api.close();
  }
}
