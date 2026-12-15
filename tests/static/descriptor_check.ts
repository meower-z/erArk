import assert from "node:assert/strict";
import { resolve } from "node:path";
import {
  isClassDeclaration,
  isFunctionDeclaration,
  isInterfaceDeclaration,
  isMappedTypeNode,
  isTypeAliasDeclaration,
  isTypeParameterDeclaration,
  isTypeReferenceNode,
  type Node,
  type TypeParameterDeclaration,
} from "typescript/unstable/ast";
import {
  type Checker,
  NodeBuilderFlags,
  ObjectFlags,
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

function collectTypeParamTypes(
  project: Project,
  params: readonly TypeParameterDeclaration[] | undefined,
  out: Type[],
): void {
  if (params === undefined) return;
  for (const tp of params) {
    if (tp.constraint !== undefined) {
      const ct = project.checker.getTypeFromTypeNode(tp.constraint);
      if (ct !== undefined) out.push(ct);
    }
    if (tp.defaultType !== undefined) {
      const dt = project.checker.getTypeFromTypeNode(tp.defaultType);
      if (dt !== undefined) out.push(dt);
    }
  }
}

function collectDeclTypeParams(project: Project, sym: TsSymbol | undefined, out: Type[]): void {
  if (sym === undefined || isLibOrExt(project, sym)) return;
  for (const d of sym.declarations) {
    const decl = d.resolve(project);
    if (decl === undefined) continue;
    if (isTypeParameterDeclaration(decl)) collectTypeParamTypes(project, [decl], out);
    else if (
      isTypeAliasDeclaration(decl) ||
      isInterfaceDeclaration(decl) ||
      isClassDeclaration(decl) ||
      isFunctionDeclaration(decl)
    ) {
      collectTypeParamTypes(project, decl.typeParameters, out);
    }
  }
}

function collectMappedNodeTypes(project: Project, node: Node, out: Type[]): void {
  if (!isMappedTypeNode(node)) return;
  if (node.type !== undefined) {
    const t = project.checker.getTypeFromTypeNode(node.type);
    if (t !== undefined) out.push(t);
  }
  if (node.nameType !== undefined) {
    const nt = project.checker.getTypeFromTypeNode(node.nameType);
    if (nt !== undefined) out.push(nt);
  }
  if (node.typeParameter.constraint !== undefined) {
    const ct = project.checker.getTypeFromTypeNode(node.typeParameter.constraint);
    if (ct !== undefined) out.push(ct);
  }
}

function collectAliasTypeNodeRefs(
  project: Project,
  sym: TsSymbol | undefined,
  visitedAliases: Set<number>,
  out: Type[],
): void {
  if (sym === undefined || visitedAliases.has(sym.id) || isLibOrExt(project, sym)) return;
  visitedAliases.add(sym.id);
  const walkTypeNode = (node: Node): void => {
    if (isMappedTypeNode(node)) {
      collectMappedNodeTypes(project, node, out);
      return;
    }
    if (isTypeReferenceNode(node)) {
      for (const arg of node.typeArguments ?? []) {
        const at = project.checker.getTypeFromTypeNode(arg);
        if (at !== undefined) out.push(at);
      }
      const refSym = unalias(project.checker, project.checker.getSymbolAtLocation(node.typeName));
      collectAliasTypeNodeRefs(project, refSym, visitedAliases, out);
      return;
    }
    node.forEachChild(walkTypeNode);
  };
  for (const d of sym.declarations) {
    const decl = d.resolve(project);
    if (decl !== undefined && isTypeAliasDeclaration(decl)) walkTypeNode(decl.type);
  }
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

  function findForbidden(
    project: Project,
    type: Type,
    visited: Set<number>,
    visitedAliases: Set<number>,
    checkAssignable: boolean,
  ): string | null {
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
    if (type.isIndexedAccessType()) children.push(type.getObjectType(), type.getIndexType());
    if (type.isConditionalType()) {
      children.push(type.getCheckType(), type.getExtendsType(), type.getTrueType(), type.getFalseType());
    }
    if (type.isIndexType()) children.push(type.getTarget());
    if (type.isSubstitutionType()) children.push(type.getBaseType(), type.getConstraint());
    if (type.isTemplateLiteralType()) children.push(...type.getTypes());
    if (type.isStringMappingType()) children.push(type.getTarget());
    if (type.isTypeParameter()) {
      const constraint = checker.getConstraintOfTypeParameter(type);
      if (constraint !== undefined) children.push(constraint);
      collectDeclTypeParams(project, sym, children);
    }

    const stopProps = sym?.declarations.some((d) => stopTypeFiles.has(resolve(d.path))) === true;
    if (!stopProps && type.isObjectType()) {
      if (type.isClassOrInterface()) {
        children.push(...type.getTypeParameters());
        if (!isLibOrExt(project, sym)) children.push(...(type.getBaseTypes() ?? []));
      }
      for (const kind of [SignatureKind.Call, SignatureKind.Construct]) {
        for (const sig of checker.getSignaturesOfType(type, kind)) {
          children.push(...sig.getTypeParameters());
          const ret = checker.getReturnTypeOfSignature(sig);
          if (ret !== undefined) children.push(ret);
          const pred = checker.getTypePredicateOfSignature(sig);
          if (pred?.type !== undefined) children.push(pred.type);
          const thisParam = sig.getThisParameter();
          const thisType = thisParam !== undefined ? checker.getTypeOfSymbol(thisParam) : undefined;
          if (thisType !== undefined) children.push(thisType);
          const rest = checker.getRestTypeOfSignature(sig);
          if (rest !== undefined) children.push(rest);
          for (const p of sig.getParameters()) {
            const pt = checker.getTypeOfSymbol(p);
            if (pt !== undefined) children.push(pt);
          }
        }
      }
      const indexInfos = checker.getIndexInfosOfType(type);
      for (const info of indexInfos) children.push(info.valueType);
      const props = isLibOrExt(project, sym) ? [] : checker.getPropertiesOfType(type);
      for (const prop of props) {
        if (isLibOrExt(project, prop)) continue;
        const pt = checker.getTypeOfSymbol(prop);
        if (pt !== undefined) children.push(pt);
      }
      if ((type.objectFlags & ObjectFlags.Mapped) !== 0) {
        if (sym !== undefined && !isLibOrExt(project, sym)) {
          for (const d of sym.declarations) {
            const decl = d.resolve(project);
            if (decl !== undefined) collectMappedNodeTypes(project, decl, children);
          }
        } else if (
          alias !== undefined &&
          !isLibOrExt(project, alias) &&
          props.length === 0 &&
          indexInfos.length === 0
        ) {
          const tn = checker.typeToTypeNode(
            type,
            undefined,
            NodeBuilderFlags.NoTruncation | NodeBuilderFlags.InTypeAlias,
          );
          if (tn !== undefined && isMappedTypeNode(tn)) {
            collectAliasTypeNodeRefs(project, alias, visitedAliases, children);
          }
        }
      }
    }
    for (const child of children) {
      const hit = findForbidden(project, child, visited, visitedAliases, checkAssignable);
      if (hit !== null) return hit;
    }
    return null;
  }

  function checkExportSymbol(
    project: Project,
    fileName: string,
    exportName: string,
    sym: TsSymbol,
    checkAssignable: boolean,
    visitedSyms: Set<number>,
  ): void {
    const target = unalias(project.checker, sym);
    if (target === undefined || visitedSyms.has(target.id)) return;
    visitedSyms.add(target.id);
    const types: Type[] = [];
    if ((target.flags & SymbolFlags.Value) !== 0) {
      const vt = project.checker.getTypeOfSymbol(target);
      if (vt !== undefined) types.push(vt);
    }
    if ((target.flags & SymbolFlags.Type) !== 0) types.push(project.checker.getDeclaredTypeOfSymbol(target));
    collectDeclTypeParams(project, target, types);
    for (const t of types) {
      const hit = findForbidden(project, t, new Set(), new Set(), checkAssignable);
      if (hit !== null) {
        violations.push(`${rel(fileName)}: export "${exportName}" leaks forbidden descriptor type "${hit}"`);
        return;
      }
    }
    if ((target.flags & SymbolFlags.Module) !== 0) {
      for (const member of target.getExports().values()) {
        checkExportSymbol(project, fileName, `${exportName}.${member.name}`, member, checkAssignable, visitedSyms);
      }
    }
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
        checkExportSymbol(project, fileName, exp.name, exp, checkAssignable, new Set());
      }
    }
  }
}
