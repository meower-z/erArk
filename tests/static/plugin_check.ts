import { resolve } from "node:path";
import {
  type CallExpression,
  isArrayLiteralExpression,
  isCallExpression,
  isExportAssignment,
  isIdentifier,
  isObjectLiteralExpression,
  isPropertyAssignment,
  isShorthandPropertyAssignment,
  isSpreadAssignment,
  isStringLiteral,
  isVariableDeclaration,
  isVariableDeclarationList,
  isVariableStatement,
  type Node,
  NodeFlags,
  type SourceFile,
} from "typescript/unstable/ast";
import type { Project, Symbol as TsSymbol } from "typescript/unstable/sync";
import type { OverlayFs } from "./overlay_fs.ts";
import {
  type CanonicalDecl,
  checkPluginFileReferencesAndDefs,
  isDefinePluginCall,
  walkAst,
} from "./plugin_def_check.ts";
import { unalias } from "./type_node_check.ts";

export { isDefinePluginCall, walkAst };

export type PluginEntryKind = "server" | "shared" | "web";
export type PluginImportMap = Map<string, Map<string, Set<PluginEntryKind>>>;

interface RequireRef {
  readonly sf: SourceFile;
  readonly elem: Node;
  readonly dep: string;
  readonly sym: TsSymbol;
}

export interface PluginCheckContext {
  readonly root: string;
  readonly baseIndex: string;
  readonly rel: (filePath: string) => string;
}

function pluginFromDeclPath(rel: (p: string) => string, path: string, expected: "index.ts" | "web.tsx"): string | null {
  const m = /^plugins\/([^/]+)\/(.+)$/.exec(rel(path));
  return m?.[1] && m[2] === expected ? m[1] : null;
}

function topLevelPluginSymbol(project: Project, sf: SourceFile, call: CallExpression): TsSymbol | undefined {
  const parent = call.parent;
  if (parent === undefined) return undefined;
  if (isVariableDeclaration(parent) && isIdentifier(parent.name)) {
    const list = parent.parent;
    if (
      list !== undefined &&
      isVariableDeclarationList(list) &&
      (list.flags & NodeFlags.Const) !== 0 &&
      list.parent !== undefined &&
      isVariableStatement(list.parent) &&
      list.parent.parent === sf
    ) {
      return project.checker.getSymbolAtLocation(parent.name);
    }
  }
  if (isExportAssignment(parent) && parent.parent === sf) {
    const mod = project.checker.getSymbolAtLocation(sf);
    return mod !== undefined ? project.checker.getMemberInModuleExports(mod, "default") : undefined;
  }
  return undefined;
}

function checkDefinePluginFile(
  ctx: PluginCheckContext,
  project: Project,
  sf: SourceFile,
  name: string,
  expectedFile: "index.ts" | "web.tsx",
  requiredDeps: ReadonlySet<string>,
  pendingRequires: RequireRef[],
  violations: string[],
): CanonicalDecl | undefined {
  const { checker } = project;
  const { baseIndex, rel } = ctx;
  let calls = 0;
  let canonical: CanonicalDecl | undefined;
  walkAst(sf, (node) => {
    if (!isCallExpression(node) || !isDefinePluginCall(checker, baseIndex, node)) return;
    calls += 1;
    const binding = topLevelPluginSymbol(project, sf, node);
    if (binding === undefined) {
      violations.push(`${rel(sf.fileName)}: definePlugin() must be initialized by a top-level const declaration`);
    } else if (calls === 1) {
      canonical = { sym: binding, call: node };
    }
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
          const dep = sym?.declarations
            .map((d) => pluginFromDeclPath(rel, d.path, expectedFile))
            .find((p) => p !== null);
          if (!dep || sym === undefined) {
            violations.push(`${rel(sf.fileName)}: requires element "${elem.getText(sf)}" is not a plugin`);
          } else {
            reqSet.add(dep);
            pendingRequires.push({ sf, elem, dep, sym });
          }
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
  else if (calls > 1) {
    violations.push(`${rel(sf.fileName)}: expected exactly one definePlugin() call, found ${calls}`);
    canonical = undefined;
  }
  return canonical;
}

function readRegistryEntries(
  ctx: PluginCheckContext,
  project: Project,
  filePath: string,
  expectedFile: "index.ts" | "web.tsx",
  canonical: ReadonlyMap<string, TsSymbol>,
  violations: string[],
): { readonly ids: string[]; readonly symbolsById: Map<string, TsSymbol> } {
  const { rel } = ctx;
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
    return { ids: [], symbolsById: new Map() };
  }
  const ids: string[] = [];
  const symbolsById = new Map<string, TsSymbol>();
  for (const elem of decl.initializer.elements) {
    const target = unalias(project.checker, project.checker.getSymbolAtLocation(elem));
    const name = target?.declarations.map((d) => pluginFromDeclPath(rel, d.path, expectedFile)).find((p) => p !== null);
    if (!name || target === undefined)
      violations.push(`${rel(filePath)}: entry "${elem.getText(sf)}" does not resolve to plugins/*/${expectedFile}`);
    else if (symbolsById.has(name)) violations.push(`${rel(filePath)}: duplicate plugin "${name}"`);
    else {
      const expected = canonical.get(name);
      if (expected !== undefined && target.id !== expected.id) {
        violations.push(
          `${rel(filePath)}: entry "${elem.getText(sf)}" is not the canonical plugin instance of "${name}"`,
        );
      }
      symbolsById.set(name, target);
      ids.push(name);
    }
  }
  return { ids, symbolsById };
}

function verifyRequireInstances(
  rel: (p: string) => string,
  reqs: readonly RequireRef[],
  canonical: ReadonlyMap<string, TsSymbol>,
  registered: ReadonlyMap<string, TsSymbol>,
  violations: string[],
): void {
  for (const { sf, elem, dep, sym } of reqs) {
    const expected = canonical.get(dep);
    const reg = registered.get(dep);
    if (expected !== undefined && sym.id !== expected.id) {
      violations.push(
        `${rel(sf.fileName)}: requires element "${elem.getText(sf)}" is not the canonical plugin instance of "${dep}"`,
      );
    } else if (reg !== undefined && sym.id !== reg.id) {
      violations.push(
        `${rel(sf.fileName)}: requires element "${elem.getText(sf)}" does not match registered plugin instance of "${dep}"`,
      );
    }
  }
}

export function checkPluginsAndRegistries(
  ctx: PluginCheckContext,
  nodeProj: Project,
  webProj: Project,
  pluginNames: readonly string[],
  pluginImports: PluginImportMap,
  overlay: OverlayFs,
  violations: string[],
): void {
  const { root, rel } = ctx;
  const serverCanonical = new Map<string, TsSymbol>();
  const webCanonical = new Map<string, TsSymbol>();
  const canonicalByFile = new Map<string, CanonicalDecl>();
  const serverRequires: RequireRef[] = [];
  const webRequires: RequireRef[] = [];

  for (const name of pluginNames) {
    const serverMap = pluginImports.get(`plugin-server:${name}`);
    const sharedMap = pluginImports.get(`plugin-shared:${name}`);
    const webMap = pluginImports.get(`plugin-web:${name}`);

    const serverSf = nodeProj.program.getSourceFile(resolve(root, "plugins", name, "index.ts"));
    if (serverSf !== undefined) {
      const required = new Set<string>([
        ...(serverMap?.keys() ?? []),
        ...(sharedMap?.keys() ?? []),
        ...(webMap?.keys() ?? []),
      ]);
      const decl = checkDefinePluginFile(
        ctx,
        nodeProj,
        serverSf,
        name,
        "index.ts",
        required,
        serverRequires,
        violations,
      );
      if (decl !== undefined) {
        serverCanonical.set(name, decl.sym);
        canonicalByFile.set(resolve(serverSf.fileName), decl);
      }
    }

    const webSf = webProj.program.getSourceFile(resolve(root, "plugins", name, "web.tsx"));
    if (webSf !== undefined) {
      const required = new Set<string>();
      for (const map of [webMap, sharedMap]) {
        if (map === undefined) continue;
        for (const [dep, entries] of map) {
          if (entries.has("web") || overlay.hasFile(resolve(root, "plugins", dep, "web.tsx"))) {
            required.add(dep);
          }
        }
      }
      const decl = checkDefinePluginFile(ctx, webProj, webSf, name, "web.tsx", required, webRequires, violations);
      if (decl !== undefined) {
        webCanonical.set(name, decl.sym);
        canonicalByFile.set(resolve(webSf.fileName), decl);
      }
    }
  }

  const seenPluginFiles = new Set<string>();
  for (const project of [nodeProj, webProj]) {
    for (const fileName of project.program.getSourceFileNames()) {
      const abs = resolve(fileName);
      if (seenPluginFiles.has(abs)) continue;
      const m = /^plugins\/([^/]+)\/(.+)$/.exec(rel(abs));
      if (!m?.[1] || !m[2] || m[2].startsWith("test/") || m[2].endsWith(".test.ts")) continue;
      seenPluginFiles.add(abs);
      const sf = project.program.getSourceFile(fileName);
      if (sf === undefined) continue;
      const isEntry = m[2] === "index.ts" || m[2] === "web.tsx";
      checkPluginFileReferencesAndDefs(ctx, project, sf, isEntry, canonicalByFile.get(abs), violations);
    }
  }

  const serverReg = readRegistryEntries(
    ctx,
    nodeProj,
    resolve(root, "apps/server/src/plugins.ts"),
    "index.ts",
    serverCanonical,
    violations,
  );
  const webReg = readRegistryEntries(
    ctx,
    webProj,
    resolve(root, "apps/web/src/plugins.ts"),
    "web.tsx",
    webCanonical,
    violations,
  );
  verifyRequireInstances(rel, serverRequires, serverCanonical, serverReg.symbolsById, violations);
  verifyRequireInstances(rel, webRequires, webCanonical, webReg.symbolsById, violations);

  const serverIds = serverReg.ids;
  const webIds = webReg.ids;
  const serverSet = new Set(serverIds);
  const webSet = new Set(webIds);
  for (const name of pluginNames) {
    if (overlay.hasFile(resolve(root, "plugins", name, "index.ts")) && !serverSet.has(name)) {
      violations.push(`apps/server/src/plugins.ts: missing plugin "${name}"`);
    }
    if (overlay.hasFile(resolve(root, "plugins", name, "web.tsx")) && !webSet.has(name)) {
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
  const raw = overlay.readText(resolve(root, "config/plugins.json"));
  if (typeof raw === "string") {
    const parsed = JSON.parse(raw) as { readonly enabled?: readonly string[] };
    for (const id of parsed.enabled ?? []) {
      if (!serverSet.has(id))
        violations.push(`config/plugins.json: enabled plugin "${id}" is not registered on server`);
    }
  }
}
