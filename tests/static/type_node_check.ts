import { dirname, resolve } from "node:path";
import {
  type EntityName,
  isClassDeclaration,
  isComputedPropertyName,
  isIdentifier,
  isImportTypeNode,
  isInterfaceDeclaration,
  isLiteralTypeNode,
  isPropertySignatureDeclaration,
  isQualifiedName,
  isStringLiteral,
  isTypeAliasDeclaration,
  isTypeLiteralNode,
  isTypeQueryNode,
  isTypeReferenceNode,
  isUnionTypeNode,
  type Node,
  type SourceFile,
  type TypeNode,
} from "typescript/unstable/ast";
import { type Checker, type Project, SymbolFlags, type Symbol as TsSymbol, type Type } from "typescript/unstable/sync";

const DESCRIPTOR_KINDS = new Set(["globalField", "entityField", "globalMap", "entityMap"]);

export interface SyntheticCheckContext {
  readonly kernelFields: string;
  readonly kernelIndex: string;
  readonly forbiddenDescriptors: ReadonlySet<string>;
  readonly baseSf: SourceFile | undefined;
  readonly exportSf: SourceFile;
  readonly pluginDir: string | undefined;
  readonly isForbiddenSym: (s: TsSymbol | undefined) => boolean;
  readonly checkType: (type: Type, skipDefaultSymIds?: ReadonlySet<number>) => string | null;
}

export function unalias(checker: Checker, sym: TsSymbol | undefined): TsSymbol | undefined {
  if (sym === undefined || (sym.flags & SymbolFlags.Alias) === 0) return sym;
  const resolved = checker.getAliasedSymbol(sym);
  return checker.isUnknownSymbol(resolved) ? sym : resolved;
}

export function isLibOrExt(project: Project, sym: TsSymbol | undefined): boolean {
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

export function entityNameParts(name: EntityName): string[] {
  if (isIdentifier(name)) return [name.text];
  if (isQualifiedName(name)) return [...entityNameParts(name.left), name.right.text];
  return [];
}

export function suppliedTypeParamSymIds(project: Project, sym: TsSymbol, argCount: number): Set<number> {
  const ids = new Set<number>();
  if (argCount <= 0) return ids;
  for (const d of sym.declarations) {
    const decl = d.resolve(project);
    if (
      decl !== undefined &&
      (isTypeAliasDeclaration(decl) || isInterfaceDeclaration(decl) || isClassDeclaration(decl)) &&
      decl.typeParameters !== undefined
    ) {
      for (let i = 0; i < Math.min(argCount, decl.typeParameters.length); i += 1) {
        const tp = decl.typeParameters[i];
        const tpSym = tp !== undefined ? project.checker.getSymbolAtLocation(tp.name) : undefined;
        if (tpSym !== undefined) ids.add(tpSym.id);
      }
    }
  }
  return ids;
}

function walkExportsChain(checker: Checker, rootSym: TsSymbol, parts: readonly string[]): TsSymbol | undefined {
  let cur: TsSymbol | undefined = unalias(checker, rootSym);
  for (const part of parts) {
    if (cur === undefined) return undefined;
    const next = cur.getExports().get(part as never) ?? checker.getMemberInModuleExports(cur, part);
    cur = unalias(checker, next);
  }
  return cur;
}

function findLocalTypeDeclSymbol(project: Project, sf: SourceFile, name: string): TsSymbol | undefined {
  let found: TsSymbol | undefined;
  const scan = (n: Node): void => {
    if (found !== undefined) return;
    if (
      (isInterfaceDeclaration(n) || isClassDeclaration(n) || isTypeAliasDeclaration(n)) &&
      n.name !== undefined &&
      isIdentifier(n.name) &&
      n.name.text === name
    ) {
      found = unalias(project.checker, project.checker.getSymbolAtLocation(n.name));
      return;
    }
    n.forEachChild(scan);
  };
  scan(sf);
  return found;
}

function resolveEntitySymbol(
  project: Project,
  parts: readonly string[],
  scopes: readonly Node[],
  pluginDir: string | undefined,
  meaning: SymbolFlags,
): TsSymbol | undefined {
  const first = parts[0];
  if (first === undefined) return undefined;
  const { checker } = project;
  for (const scope of scopes) {
    const found = checker.resolveName(first, meaning, scope, false);
    if (found !== undefined) {
      const target = walkExportsChain(checker, found, parts.slice(1));
      if (target !== undefined) return target;
    }
  }
  if (parts.length === 1 && pluginDir !== undefined) {
    for (const fileName of project.program.getSourceFileNames()) {
      if (!fileName.startsWith(pluginDir) || fileName.endsWith(".test.ts")) continue;
      const sf = project.program.getSourceFile(fileName);
      if (sf === undefined) continue;
      const found = checker.resolveName(first, meaning, sf, false);
      if (found !== undefined) return unalias(checker, found);
      const nested = findLocalTypeDeclSymbol(project, sf, first);
      if (nested !== undefined) return nested;
    }
  }
  return undefined;
}

function resolveImportSourceFile(project: Project, fromFile: string, spec: string): SourceFile | undefined {
  if (!spec.startsWith(".")) return undefined;
  const base = resolve(dirname(fromFile), spec);
  for (const candidate of [base, `${base}.ts`, `${base}.tsx`, resolve(base, "index.ts"), resolve(base, "index.tsx")]) {
    const sf = project.program.getSourceFile(candidate);
    if (sf !== undefined) return sf;
  }
  return undefined;
}

function collectStaticStringKeys(node: TypeNode): Set<string> | null {
  if (isLiteralTypeNode(node) && isStringLiteral(node.literal)) return new Set([node.literal.text]);
  if (isUnionTypeNode(node)) {
    const keys = new Set<string>();
    for (const t of node.types) {
      const sub = collectStaticStringKeys(t);
      if (sub === null) return null;
      for (const k of sub) keys.add(k);
    }
    return keys;
  }
  return null;
}

function isStructuralDescriptorLiteral(project: Project, node: Node, exportSf: SourceFile): boolean {
  if (!isTypeLiteralNode(node)) return false;
  let hasKind = false;
  let hasKernelBrand = false;
  for (const member of node.members) {
    if (!isPropertySignatureDeclaration(member)) continue;
    if (
      isIdentifier(member.name) &&
      member.name.text === "kind" &&
      member.type !== undefined &&
      isLiteralTypeNode(member.type) &&
      isStringLiteral(member.type.literal) &&
      DESCRIPTOR_KINDS.has(member.type.literal.text)
    ) {
      hasKind = true;
    }
    if (
      isComputedPropertyName(member.name) &&
      isIdentifier(member.name.expression) &&
      member.name.expression.text === "TYPE"
    ) {
      const localBrand = project.checker.resolveName("TYPE", SymbolFlags.Value | SymbolFlags.Alias, exportSf, false);
      if (localBrand === undefined) hasKernelBrand = true;
    }
  }
  return hasKind && hasKernelBrand;
}

function checkResolvedSymbol(
  project: Project,
  sym: TsSymbol,
  argCount: number,
  ctx: SyntheticCheckContext,
): string | null {
  const skipIds = suppliedTypeParamSymIds(project, sym, argCount);
  const t =
    (sym.flags & SymbolFlags.Type) !== 0
      ? project.checker.getDeclaredTypeOfSymbol(sym)
      : project.checker.getTypeOfSymbol(sym);
  return t !== undefined ? ctx.checkType(t, skipIds) : null;
}

export function inspectSyntheticTypeNode(
  project: Project,
  node: Node,
  scopes: readonly Node[],
  ctx: SyntheticCheckContext,
): string | null {
  const { checker } = project;
  if (isImportTypeNode(node)) {
    if (isLiteralTypeNode(node.argument) && isStringLiteral(node.argument.literal)) {
      const spec = node.argument.literal.text;
      const parts = node.qualifier !== undefined ? entityNameParts(node.qualifier) : [];
      const last = parts[parts.length - 1];
      const fromFile = ctx.baseSf?.fileName ?? ctx.exportSf.fileName;
      const resolvedSf = resolveImportSourceFile(project, fromFile, spec);
      const resolvedPath = resolvedSf ? resolve(resolvedSf.fileName) : undefined;
      const isKernelSpec =
        spec === "@erark/kernel" ||
        resolvedPath === ctx.kernelFields ||
        resolvedPath === ctx.kernelIndex ||
        spec.endsWith("/packages/kernel/src/fields") ||
        spec.endsWith("/packages/kernel/src/fields.ts");
      if (isKernelSpec && last !== undefined && ctx.forbiddenDescriptors.has(last)) {
        return project.emitter.printNode(node);
      }
      if (resolvedSf !== undefined && parts.length > 0) {
        const modSym = checker.getSymbolAtLocation(resolvedSf);
        const target =
          (modSym ? walkExportsChain(checker, modSym, parts) : undefined) ??
          (last !== undefined ? findLocalTypeDeclSymbol(project, resolvedSf, last) : undefined);
        if (target !== undefined) {
          const hit = checkResolvedSymbol(project, target, node.typeArguments?.length ?? 0, ctx);
          if (hit !== null) return hit;
        }
      }
    }
    for (const arg of node.typeArguments ?? []) {
      const hit = inspectSyntheticTypeNode(project, arg, scopes, ctx);
      if (hit !== null) return hit;
    }
    return null;
  }
  if (isTypeReferenceNode(node)) {
    const parts = entityNameParts(node.typeName);
    if (
      parts.length === 1 &&
      (parts[0] === "Omit" || parts[0] === "Pick") &&
      node.typeArguments?.length === 2 &&
      node.typeArguments[0] !== undefined &&
      node.typeArguments[1] !== undefined &&
      isTypeLiteralNode(node.typeArguments[0])
    ) {
      const keys = collectStaticStringKeys(node.typeArguments[1]);
      if (keys !== null) {
        const isOmit = parts[0] === "Omit";
        for (const member of node.typeArguments[0].members) {
          if (isPropertySignatureDeclaration(member)) {
            const name = isIdentifier(member.name)
              ? member.name.text
              : isStringLiteral(member.name)
                ? member.name.text
                : null;
            if (name !== null && (isOmit ? keys.has(name) : !keys.has(name))) continue;
          }
          const hit = inspectSyntheticTypeNode(project, member, scopes, ctx);
          if (hit !== null) return hit;
        }
        return null;
      }
    }
    for (const arg of node.typeArguments ?? []) {
      const hit = inspectSyntheticTypeNode(project, arg, scopes, ctx);
      if (hit !== null) return hit;
    }
    const refSym = resolveEntitySymbol(
      project,
      parts,
      scopes,
      ctx.pluginDir,
      SymbolFlags.Type | SymbolFlags.Namespace | SymbolFlags.Alias,
    );
    if (refSym !== undefined && (refSym.flags & SymbolFlags.TypeParameter) === 0) {
      if (ctx.isForbiddenSym(refSym)) return project.emitter.printNode(node);
      if (!isLibOrExt(project, refSym)) {
        const hit = checkResolvedSymbol(project, refSym, node.typeArguments?.length ?? 0, ctx);
        if (hit !== null) return hit;
      }
    }
    return null;
  }
  if (isTypeQueryNode(node)) {
    const parts = entityNameParts(node.exprName);
    const valSym = resolveEntitySymbol(
      project,
      parts,
      scopes,
      ctx.pluginDir,
      SymbolFlags.Value | SymbolFlags.Namespace | SymbolFlags.Alias,
    );
    const vt = valSym !== undefined ? checker.getTypeOfSymbol(valSym) : undefined;
    return vt !== undefined ? ctx.checkType(vt) : null;
  }
  if (isStructuralDescriptorLiteral(project, node, ctx.exportSf)) {
    return project.emitter.printNode(node);
  }
  let found: string | null = null;
  node.forEachChild((child) => {
    if (found === null) found = inspectSyntheticTypeNode(project, child, scopes, ctx);
  });
  return found;
}
