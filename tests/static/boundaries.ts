import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { dirname, relative, resolve } from "node:path";
import {
  isArrayLiteralExpression,
  isCallExpression,
  isIdentifier,
  isObjectLiteralExpression,
  isPropertyAssignment,
  isStringLiteral,
  isVariableDeclaration,
  type Node,
  type SourceFile,
  SyntaxKind,
} from "typescript/unstable/ast";
import type { FileSystem } from "typescript/unstable/fs";
import {
  API,
  type Checker,
  type Project,
  SignatureKind,
  SymbolFlags,
  type Symbol as TsSymbol,
  type Type,
  TypeFlags,
} from "typescript/unstable/sync";

const ROOT = resolve(import.meta.dirname, "../..");
const KERNEL_FIELDS = resolve(ROOT, "packages/kernel/src/fields.ts");
const BASE_INDEX = resolve(ROOT, "packages/base/src/index.ts");
const STOP_TYPE_FILES = new Set([
  resolve(ROOT, "packages/kernel/src/views.ts"),
  resolve(ROOT, "packages/kernel/src/engine.ts"),
  resolve(ROOT, "packages/kernel/src/store.ts"),
  BASE_INDEX,
]);
const FORBIDDEN_DESCRIPTORS = new Set([
  "GlobalField",
  "EntityField",
  "GlobalMap",
  "EntityMap",
  "AnyGlobalField",
  "AnyEntityField",
  "AnyGlobalMap",
  "AnyEntityMap",
  "AnyField",
  "AnyMap",
]);
const SKIP_ASSIGNABLE_FLAGS =
  TypeFlags.Any | TypeFlags.Never | TypeFlags.Unknown | TypeFlags.Void | TypeFlags.Undefined | TypeFlags.Null;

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

function parsePluginSpec(spec: string): { readonly name: string; readonly entry: "server" | "shared" | "web" } | null {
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

function checkImportFences(projects: readonly Project[], violations: string[]): Map<string, Set<string>> {
  const seen = new Set<string>();
  const pluginImports = new Map<string, Set<string>>();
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
          const target = resolve(dirname(fileName), spec);
          const inside = relative(layer.root, target);
          if (inside.length === 0 || inside.startsWith("..") || inside.startsWith("/")) {
            violations.push(`${rel(fileName)}: relative import "${spec}" escapes unit boundary`);
          } else if (
            (layer.kind === "plugin-web" && target === resolve(layer.root, "index.ts")) ||
            (layer.kind === "plugin-server" && target === resolve(layer.root, "web.tsx")) ||
            (layer.kind === "plugin-shared" &&
              (target === resolve(layer.root, "index.ts") || target === resolve(layer.root, "web.tsx")))
          ) {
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
          const key = `${layer.kind}:${layer.name}`;
          const set = pluginImports.get(key) ?? new Set<string>();
          set.add(ps.name);
          pluginImports.set(key, set);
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
  imported: ReadonlySet<string>,
  violations: string[],
): void {
  const { checker } = project;
  let found = false;
  walk(sf, (node) => {
    if (found || !isCallExpression(node)) return;
    const callee = unalias(checker, checker.getSymbolAtLocation(node.expression));
    if (callee?.name !== "definePlugin" || !callee.declarations.some((d) => resolve(d.path) === BASE_INDEX)) return;
    found = true;
    const arg = node.arguments[0];
    if (!arg || !isObjectLiteralExpression(arg)) {
      violations.push(`${rel(sf.fileName)}: definePlugin() must take an object literal`);
      return;
    }
    let id: string | null = null;
    const reqSet = new Set<string>();
    for (const prop of arg.properties) {
      if (!isPropertyAssignment(prop) || !isIdentifier(prop.name)) continue;
      if (prop.name.text === "id" && isStringLiteral(prop.initializer)) id = prop.initializer.text;
      if (prop.name.text === "requires") {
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
    for (const dep of imported) {
      if (!reqSet.has(dep))
        violations.push(`${rel(sf.fileName)}: imports plugin "${dep}" without listing it in requires`);
    }
  });
  if (!found) violations.push(`${rel(sf.fileName)}: missing definePlugin() call`);
}

function checkPluginRequires(
  nodeProj: Project,
  webProj: Project,
  pluginNames: readonly string[],
  pluginImports: ReadonlyMap<string, ReadonlySet<string>>,
  violations: string[],
): void {
  for (const name of pluginNames) {
    const shared = pluginImports.get(`plugin-shared:${name}`) ?? new Set<string>();
    const serverSf = nodeProj.program.getSourceFile(resolve(ROOT, "plugins", name, "index.ts"));
    if (serverSf !== undefined) {
      const imported = new Set([...(pluginImports.get(`plugin-server:${name}`) ?? []), ...shared]);
      checkDefinePluginFile(nodeProj, serverSf, name, "index.ts", imported, violations);
    }
    const webSf = webProj.program.getSourceFile(resolve(ROOT, "plugins", name, "web.tsx"));
    if (webSf !== undefined) {
      const imported = new Set([...(pluginImports.get(`plugin-web:${name}`) ?? []), ...shared]);
      checkDefinePluginFile(webProj, webSf, name, "web.tsx", imported, violations);
    }
  }
}

function isLibOrExt(project: Project, sym: TsSymbol | undefined): boolean {
  return (
    sym !== undefined &&
    sym.declarations.length > 0 &&
    sym.declarations.every((d) => {
      const sf = project.program.getSourceFile(d.path);
      return (
        sf !== undefined &&
        (project.program.isSourceFileDefaultLibrary(sf) || project.program.isSourceFileFromExternalLibrary(sf))
      );
    })
  );
}

function checkPluginDescriptorExports(nodeProj: Project, webProj: Project, violations: string[]): void {
  const fieldsSf = nodeProj.program.getSourceFile(KERNEL_FIELDS);
  assert(fieldsSf !== undefined);
  const fieldsMod = nodeProj.checker.getSymbolAtLocation(fieldsSf);
  assert(fieldsMod !== undefined);
  const anyField = nodeProj.checker.getDeclaredTypeOfSymbol(
    nodeProj.checker.getMemberInModuleExports(fieldsMod, "AnyField") as TsSymbol,
  );
  const anyMap = nodeProj.checker.getDeclaredTypeOfSymbol(
    nodeProj.checker.getMemberInModuleExports(fieldsMod, "AnyMap") as TsSymbol,
  );

  function findForbidden(project: Project, type: Type, visited: Set<number>, checkAssignable: boolean): string | null {
    if (visited.has(type.id)) return null;
    visited.add(type.id);
    const { checker } = project;
    const sym = type.getSymbol();
    const alias = type.getAliasSymbol();
    const isForbiddenSym = (s: TsSymbol | undefined) =>
      s !== undefined &&
      FORBIDDEN_DESCRIPTORS.has(s.name) &&
      s.declarations.some((d) => resolve(d.path) === KERNEL_FIELDS);
    if (isForbiddenSym(sym) || isForbiddenSym(alias)) return checker.typeToString(type);
    if (
      checkAssignable &&
      (type.flags & SKIP_ASSIGNABLE_FLAGS) === 0 &&
      (checker.isTypeAssignableTo(type, anyField) || checker.isTypeAssignableTo(type, anyMap))
    ) {
      return checker.typeToString(type);
    }
    if (sym?.declarations.some((d) => STOP_TYPE_FILES.has(resolve(d.path)))) return null;

    const children: Type[] = [];
    if (type.isUnionType() || type.isIntersectionType()) children.push(...(type.getTypes() ?? []));
    if (type.isTypeReference()) children.push(...checker.getTypeArguments(type));
    children.push(...type.getAliasTypeArguments());
    if (type.isObjectType()) {
      for (const kind of [SignatureKind.Call, SignatureKind.Construct]) {
        for (const sig of checker.getSignaturesOfType(type, kind)) {
          const ret = checker.getReturnTypeOfSignature(sig);
          if (ret !== undefined) children.push(ret);
          for (const p of sig.getParameters()) {
            const pt = checker.getTypeOfSymbol(p);
            if (pt !== undefined) children.push(pt);
          }
        }
      }
      for (const info of checker.getIndexInfosOfType(type)) children.push(info.valueType);
      if (!isLibOrExt(project, sym)) {
        for (const prop of checker.getPropertiesOfType(type)) {
          if (isLibOrExt(project, prop)) continue;
          const pt = checker.getTypeOfSymbol(prop);
          if (pt !== undefined) children.push(pt);
        }
      }
    }
    for (const child of children) {
      const hit = findForbidden(project, child, visited, checkAssignable);
      if (hit !== null) return hit;
    }
    return null;
  }

  for (const [project, checkAssignable] of [
    [nodeProj, true],
    [webProj, false],
  ] as const) {
    for (const fileName of project.program.getSourceFileNames()) {
      const layer = classifyFile(fileName);
      if (!layer?.kind.startsWith("plugin-")) continue;
      const sf = project.program.getSourceFile(fileName);
      const modSym = sf ? project.checker.getSymbolAtLocation(sf) : undefined;
      if (modSym === undefined) continue;
      for (const exp of project.checker.getExportsOfModule(modSym)) {
        const target = unalias(project.checker, exp) ?? exp;
        const types: Type[] = [];
        if ((target.flags & SymbolFlags.Value) !== 0) {
          const vt = project.checker.getTypeOfSymbol(target);
          if (vt !== undefined) types.push(vt);
        }
        if ((target.flags & SymbolFlags.Type) !== 0) types.push(project.checker.getDeclaredTypeOfSymbol(target));
        for (const t of types) {
          const hit = findForbidden(project, t, new Set(), checkAssignable);
          if (hit !== null) {
            violations.push(`${rel(fileName)}: export "${exp.name}" leaks forbidden descriptor type "${hit}"`);
            break;
          }
        }
      }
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
  overrides: Readonly<Record<string, string | null>> | undefined,
  violations: string[],
): void {
  const serverIds = readRegistryIds(nodeProj, resolve(ROOT, "apps/server/src/plugins.ts"), "index.ts", violations);
  const webIds = readRegistryIds(webProj, resolve(ROOT, "apps/web/src/plugins.ts"), "web.tsx", violations);
  const serverSet = new Set(serverIds);
  const webSet = new Set(webIds);
  for (const name of pluginNames) {
    if (existsSync(resolve(ROOT, "plugins", name, "index.ts")) && !serverSet.has(name)) {
      violations.push(`apps/server/src/plugins.ts: missing plugin "${name}"`);
    }
    if (existsSync(resolve(ROOT, "plugins", name, "web.tsx")) && !webSet.has(name)) {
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
  const configPath = resolve(ROOT, "config/plugins.json");
  const raw =
    overrides && Object.hasOwn(overrides, configPath) ? overrides[configPath] : readFileSync(configPath, "utf8");
  if (typeof raw === "string") {
    const parsed = JSON.parse(raw) as { readonly enabled?: readonly string[] };
    for (const id of parsed.enabled ?? []) {
      if (!serverSet.has(id))
        violations.push(`config/plugins.json: enabled plugin "${id}" is not registered on server`);
    }
  }
}

export function runBoundaryCheck(overrides?: Readonly<Record<string, string | null>>): readonly string[] {
  const normalized =
    overrides === undefined
      ? undefined
      : Object.fromEntries(Object.entries(overrides).map(([k, v]) => [resolve(ROOT, k), v]));
  const fs: FileSystem | undefined =
    normalized === undefined
      ? undefined
      : {
          readFile(fileName) {
            const abs = resolve(fileName);
            return Object.hasOwn(normalized, abs) ? normalized[abs] : undefined;
          },
        };
  const api = new API(fs === undefined ? { cwd: ROOT } : { cwd: ROOT, fs });
  try {
    const snap = api.updateSnapshot({ openProjects: ["tsconfig.json", "tsconfig.web.json"] });
    try {
      const nodeProj = snap.getProject(resolve(ROOT, "tsconfig.json"));
      const webProj = snap.getProject(resolve(ROOT, "tsconfig.web.json"));
      assert(nodeProj !== undefined && webProj !== undefined);
      const pluginsDir = resolve(ROOT, "plugins");
      const pluginNames = existsSync(pluginsDir)
        ? readdirSync(pluginsDir, { withFileTypes: true })
            .filter((d) => d.isDirectory())
            .map((d) => d.name)
            .sort()
        : [];
      const violations: string[] = [];
      const pluginImports = checkImportFences([nodeProj, webProj], violations);
      checkPluginRequires(nodeProj, webProj, pluginNames, pluginImports, violations);
      checkPluginDescriptorExports(nodeProj, webProj, violations);
      checkPluginRegistries(nodeProj, webProj, pluginNames, normalized, violations);
      return violations;
    } finally {
      snap.dispose();
    }
  } finally {
    api.close();
  }
}
