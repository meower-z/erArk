import assert from "node:assert/strict";
import { dirname, relative, resolve } from "node:path";
import {
  isArrayLiteralExpression,
  isCallExpression,
  isIdentifier,
  isObjectLiteralExpression,
  isPropertyAssignment,
  isShorthandPropertyAssignment,
  isSpreadAssignment,
  isStringLiteral,
  isVariableDeclaration,
  type Node,
  type SourceFile,
  SyntaxKind,
} from "typescript/unstable/ast";
import { API, type Checker, type Project, SymbolFlags, type Symbol as TsSymbol } from "typescript/unstable/sync";
import { checkPluginDescriptorExports } from "./descriptor_check.ts";
import { createOverlayFs, type OverlayFs } from "./overlay_fs.ts";

const ROOT = resolve(import.meta.dirname, "../..");
const BASE_INDEX = resolve(ROOT, "packages/base/src/index.ts");

interface Layer {
  readonly kind: "package" | "plugin-server" | "plugin-shared" | "plugin-web" | "app";
  readonly name: string;
  readonly root: string;
}

type PluginEntryKind = "server" | "shared" | "web";
type PluginImportMap = Map<string, Map<string, Set<PluginEntryKind>>>;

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

function walk(node: Node, fn: (n: Node) => void): void {
  fn(node);
  node.forEachChild((c) => walk(c, fn));
}

function unalias(checker: Checker, sym: TsSymbol | undefined): TsSymbol | undefined {
  if (sym === undefined || (sym.flags & SymbolFlags.Alias) === 0) return sym;
  const resolved = checker.getAliasedSymbol(sym);
  return checker.isUnknownSymbol(resolved) ? sym : resolved;
}

function pluginFromDeclPath(path: string, expected: "index.ts" | "web.tsx"): string | null {
  const m = /^plugins\/([^/]+)\/(.+)$/.exec(rel(path));
  return m?.[1] && m[2] === expected ? m[1] : null;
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
      walk(sf, (node) => {
        if (isCallExpression(node) && node.expression.kind === SyntaxKind.ImportKeyword) {
          const first = node.arguments[0];
          if (!first || !isStringLiteral(first)) {
            violations.push(`${rel(fileName)}: dynamic import() must use a static string literal`);
          }
        }
      });
      for (const imp of sf.imports) {
        if (!isStringLiteral(imp)) continue;
        const spec = imp.text;
        if (spec.startsWith(".")) {
          const target = resolveRelativeTarget(project, imp, fileName, spec, overlay);
          const inside = relative(layer.root, target);
          if (inside.length === 0 || inside.startsWith("..") || inside.startsWith("/")) {
            violations.push(`${rel(fileName)}: relative import "${spec}" escapes unit boundary`);
            continue;
          }
          const targetLayer = classifyFile(target);
          if (targetLayer === null) {
            violations.push(`${rel(fileName)}: relative import "${spec}" targets non-production file`);
          } else if (!isAllowedRelativeLayer(layer, targetLayer)) {
            violations.push(`${rel(fileName)}: cross-target relative import "${spec}"`);
          }
          continue;
        }
        if (!isAllowedImport(layer, spec)) {
          violations.push(`${rel(fileName)}: forbidden import "${spec}" in layer ${layer.kind}:${layer.name}`);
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

function checkDefinePluginFile(
  project: Project,
  sf: SourceFile,
  name: string,
  expectedFile: "index.ts" | "web.tsx",
  requiredDeps: ReadonlySet<string>,
  violations: string[],
): void {
  const { checker } = project;
  let calls = 0;
  walk(sf, (node) => {
    if (!isCallExpression(node)) return;
    const callee = unalias(checker, checker.getSymbolAtLocation(node.expression));
    if (callee?.name !== "definePlugin" || !callee.declarations.some((d) => resolve(d.path) === BASE_INDEX)) return;
    calls += 1;
    const arg = node.arguments[0];
    if (!arg || !isObjectLiteralExpression(arg)) {
      violations.push(`${rel(sf.fileName)}: definePlugin() must take an object literal`);
      return;
    }
    let id: string | null = null;
    const reqSet = new Set<string>();
    for (const prop of arg.properties) {
      if (isSpreadAssignment(prop)) {
        violations.push(`${rel(sf.fileName)}: definePlugin object literal must not use spread`);
        continue;
      }
      if (isShorthandPropertyAssignment(prop)) {
        if (isIdentifier(prop.name) && (prop.name.text === "id" || prop.name.text === "requires")) {
          violations.push(`${rel(sf.fileName)}: definePlugin ${prop.name.text} must use explicit literal property`);
        }
        continue;
      }
      if (!isPropertyAssignment(prop)) continue;
      const key = isIdentifier(prop.name) ? prop.name.text : isStringLiteral(prop.name) ? prop.name.text : null;
      if (key === null) {
        violations.push(`${rel(sf.fileName)}: definePlugin property name must be a static identifier or string`);
        continue;
      }
      if (key === "id" && isStringLiteral(prop.initializer)) id = prop.initializer.text;
      if (key === "requires") {
        if (!isArrayLiteralExpression(prop.initializer)) {
          violations.push(`${rel(sf.fileName)}: definePlugin requires must be an array literal`);
          continue;
        }
        for (const elem of prop.initializer.elements) {
          const sym = unalias(checker, checker.getSymbolAtLocation(elem));
          const dep = sym?.declarations.map((d) => pluginFromDeclPath(d.path, expectedFile)).find((p) => p !== null);
          if (!dep) violations.push(`${rel(sf.fileName)}: requires element "${elem.getText(sf)}" is not a plugin`);
          else reqSet.add(dep);
        }
      }
    }
    if (id !== name) violations.push(`${rel(sf.fileName)}: plugin id "${String(id)}" must match "${name}"`);
    for (const dep of requiredDeps) {
      if (!reqSet.has(dep))
        violations.push(`${rel(sf.fileName)}: imports plugin "${dep}" without listing it in requires`);
    }
  });
  if (calls === 0) violations.push(`${rel(sf.fileName)}: missing definePlugin() call`);
}

function checkPluginRequires(
  nodeProj: Project,
  webProj: Project,
  pluginNames: readonly string[],
  pluginImports: PluginImportMap,
  overlay: OverlayFs,
  violations: string[],
): void {
  for (const name of pluginNames) {
    const serverMap = pluginImports.get(`plugin-server:${name}`);
    const sharedMap = pluginImports.get(`plugin-shared:${name}`);
    const webMap = pluginImports.get(`plugin-web:${name}`);

    const serverSf = nodeProj.program.getSourceFile(resolve(ROOT, "plugins", name, "index.ts"));
    if (serverSf !== undefined) {
      const required = new Set<string>([
        ...(serverMap?.keys() ?? []),
        ...(sharedMap?.keys() ?? []),
        ...(webMap?.keys() ?? []),
      ]);
      checkDefinePluginFile(nodeProj, serverSf, name, "index.ts", required, violations);
    }

    const webSf = webProj.program.getSourceFile(resolve(ROOT, "plugins", name, "web.tsx"));
    if (webSf !== undefined) {
      const required = new Set<string>();
      for (const map of [webMap, sharedMap]) {
        if (map === undefined) continue;
        for (const [dep, entries] of map) {
          if (entries.has("web") || overlay.hasFile(resolve(ROOT, "plugins", dep, "web.tsx"))) {
            required.add(dep);
          }
        }
      }
      checkDefinePluginFile(webProj, webSf, name, "web.tsx", required, violations);
    }
  }
}

function readRegistryIds(
  project: Project,
  filePath: string,
  expectedFile: "index.ts" | "web.tsx",
  violations: string[],
): string[] {
  const sf = project.program.getSourceFile(filePath);
  const modSym = sf ? project.checker.getSymbolAtLocation(sf) : undefined;
  const pluginsSym = modSym ? project.checker.getMemberInModuleExports(modSym, "plugins") : undefined;
  const decl = (pluginsSym?.valueDeclaration ?? pluginsSym?.declarations[0])?.resolve(project);
  if (
    !sf ||
    !decl ||
    !isVariableDeclaration(decl) ||
    !decl.initializer ||
    !isArrayLiteralExpression(decl.initializer)
  ) {
    violations.push(`${rel(filePath)}: exported "plugins" must be an array literal`);
    return [];
  }
  const ids: string[] = [];
  const seen = new Set<string>();
  for (const elem of decl.initializer.elements) {
    const target = unalias(project.checker, project.checker.getSymbolAtLocation(elem));
    const name = target?.declarations.map((d) => pluginFromDeclPath(d.path, expectedFile)).find((p) => p !== null);
    if (!name)
      violations.push(`${rel(filePath)}: entry "${elem.getText(sf)}" does not resolve to plugins/*/${expectedFile}`);
    else if (seen.has(name)) violations.push(`${rel(filePath)}: duplicate plugin "${name}"`);
    else {
      seen.add(name);
      ids.push(name);
    }
  }
  return ids;
}

function checkPluginRegistries(
  nodeProj: Project,
  webProj: Project,
  pluginNames: readonly string[],
  overlay: OverlayFs,
  violations: string[],
): void {
  const serverIds = readRegistryIds(nodeProj, resolve(ROOT, "apps/server/src/plugins.ts"), "index.ts", violations);
  const webIds = readRegistryIds(webProj, resolve(ROOT, "apps/web/src/plugins.ts"), "web.tsx", violations);
  const serverSet = new Set(serverIds);
  const webSet = new Set(webIds);
  for (const name of pluginNames) {
    if (overlay.hasFile(resolve(ROOT, "plugins", name, "index.ts")) && !serverSet.has(name)) {
      violations.push(`apps/server/src/plugins.ts: missing plugin "${name}"`);
    }
    if (overlay.hasFile(resolve(ROOT, "plugins", name, "web.tsx")) && !webSet.has(name)) {
      violations.push(`apps/web/src/plugins.ts: missing web plugin "${name}"`);
    }
  }
  for (const name of webIds) {
    if (!serverSet.has(name)) violations.push(`apps/web/src/plugins.ts: plugin "${name}" is not registered on server`);
  }
  const expectedWebOrder = serverIds.filter((id) => webSet.has(id));
  if (expectedWebOrder.join(",") !== webIds.join(",")) {
    violations.push(
      `apps/web/src/plugins.ts: order [${webIds.join(", ")}] does not match server [${expectedWebOrder.join(", ")}]`,
    );
  }
  const raw = overlay.readText(resolve(ROOT, "config/plugins.json"));
  if (typeof raw === "string") {
    const parsed = JSON.parse(raw) as { readonly enabled?: readonly string[] };
    for (const id of parsed.enabled ?? []) {
      if (!serverSet.has(id))
        violations.push(`config/plugins.json: enabled plugin "${id}" is not registered on server`);
    }
  }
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
      checkPluginRequires(nodeProj, webProj, pluginNames, pluginImports, overlay, violations);
      checkPluginDescriptorExports(
        ROOT,
        nodeProj,
        webProj,
        (fileName) => classifyFile(fileName)?.kind.startsWith("plugin-") === true,
        rel,
        violations,
      );
      checkPluginRegistries(nodeProj, webProj, pluginNames, overlay, violations);
      return violations;
    } finally {
      snap.dispose();
    }
  } finally {
    api.close();
  }
}
