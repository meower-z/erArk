import assert from "node:assert/strict";
import { resolve } from "node:path";
import {
  type Checker,
  type Project,
  SignatureKind,
  SymbolFlags,
  type Symbol as TsSymbol,
  type Type,
  TypeFlags,
} from "typescript/unstable/sync";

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

export function unalias(checker: Checker, sym: TsSymbol | undefined): TsSymbol | undefined {
  if (sym === undefined || (sym.flags & SymbolFlags.Alias) === 0) return sym;
  const resolved = checker.getAliasedSymbol(sym);
  return checker.isUnknownSymbol(resolved) ? sym : resolved;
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

export function checkPluginDescriptorExports(
  root: string,
  nodeProj: Project,
  webProj: Project,
  isPluginFile: (filePath: string) => boolean,
  rel: (filePath: string) => string,
  violations: string[],
): void {
  const kernelFields = resolve(root, "packages/kernel/src/fields.ts");
  const stopTypeFiles = new Set([
    resolve(root, "packages/kernel/src/views.ts"),
    resolve(root, "packages/kernel/src/engine.ts"),
    resolve(root, "packages/kernel/src/store.ts"),
    resolve(root, "packages/base/src/index.ts"),
  ]);
  const fieldsSf = nodeProj.program.getSourceFile(kernelFields);
  assert(fieldsSf !== undefined);
  const fieldsMod = nodeProj.checker.getSymbolAtLocation(fieldsSf);
  assert(fieldsMod !== undefined);
  const anyFieldSym = nodeProj.checker.getMemberInModuleExports(fieldsMod, "AnyField");
  const anyMapSym = nodeProj.checker.getMemberInModuleExports(fieldsMod, "AnyMap");
  assert(anyFieldSym !== undefined && anyMapSym !== undefined);
  const anyField = nodeProj.checker.getDeclaredTypeOfSymbol(anyFieldSym);
  const anyMap = nodeProj.checker.getDeclaredTypeOfSymbol(anyMapSym);

  function findForbidden(project: Project, type: Type, visited: Set<number>, checkAssignable: boolean): string | null {
    if (visited.has(type.id)) return null;
    visited.add(type.id);
    const { checker } = project;
    const sym = type.getSymbol();
    const alias = type.getAliasSymbol();
    const isForbiddenSym = (s: TsSymbol | undefined) =>
      s !== undefined &&
      FORBIDDEN_DESCRIPTORS.has(s.name) &&
      s.declarations.some((d) => resolve(d.path) === kernelFields);
    if (isForbiddenSym(sym) || isForbiddenSym(alias)) return checker.typeToString(type);
    if (
      checkAssignable &&
      (type.flags & SKIP_ASSIGNABLE_FLAGS) === 0 &&
      (checker.isTypeAssignableTo(type, anyField) || checker.isTypeAssignableTo(type, anyMap))
    ) {
      return checker.typeToString(type);
    }

    const children: Type[] = [];
    if (type.isUnionType() || type.isIntersectionType()) children.push(...(type.getTypes() ?? []));
    if (type.isTypeReference()) children.push(...checker.getTypeArguments(type));
    children.push(...type.getAliasTypeArguments());

    const stopProps = sym?.declarations.some((d) => stopTypeFiles.has(resolve(d.path))) === true;
    if (!stopProps && type.isObjectType()) {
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

  const seen = new Set<string>();
  for (const [project, checkAssignable] of [
    [nodeProj, true],
    [webProj, false],
  ] as const) {
    for (const fileName of project.program.getSourceFileNames()) {
      if (!isPluginFile(fileName) || seen.has(fileName)) continue;
      seen.add(fileName);
      const sf = project.program.getSourceFile(fileName);
      const modSym = sf ? project.checker.getSymbolAtLocation(sf) : undefined;
      if (modSym === undefined) continue;
      for (const exp of project.checker.getExportsOfModule(modSym)) {
        const target = unalias(project.checker, exp);
        if (target === undefined) continue;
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
