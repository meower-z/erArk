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
  type SourceFile,
  type TypeParameterDeclaration,
} from "typescript/unstable/ast";
import {
  NodeBuilderFlags,
  ObjectFlags,
  type Project,
  SignatureKind,
  SymbolFlags,
  type Symbol as TsSymbol,
  type Type,
  TypeFlags,
} from "typescript/unstable/sync";
import { inspectSyntheticTypeNode, isLibOrExt, unalias } from "./type_node_check.ts";

export { unalias };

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
const MAPPED_NODE_FLAGS =
  NodeBuilderFlags.NoTruncation | NodeBuilderFlags.InTypeAlias | NodeBuilderFlags.UseOnlyExternalAliasing;

interface CheckCtx {
  readonly anyField: Type | undefined;
  readonly anyMap: Type | undefined;
  readonly baseSf: SourceFile | undefined;
  readonly exportSf: SourceFile;
  readonly pluginDir: string | undefined;
}

function collectTypeParamTypes(
  project: Project,
  params: readonly TypeParameterDeclaration[] | undefined,
  out: Type[],
  skipDefaultSymIds?: ReadonlySet<number>,
): void {
  if (params === undefined) return;
  for (const tp of params) {
    if (tp.constraint !== undefined) {
      const ct = project.checker.getTypeFromTypeNode(tp.constraint);
      if (ct !== undefined) out.push(ct);
    }
    if (tp.defaultType !== undefined) {
      const tpSym = project.checker.getSymbolAtLocation(tp.name);
      if (tpSym === undefined || !skipDefaultSymIds?.has(tpSym.id)) {
        const dt = project.checker.getTypeFromTypeNode(tp.defaultType);
        if (dt !== undefined) out.push(dt);
      }
    }
  }
}

function collectDeclTypeParams(
  project: Project,
  sym: TsSymbol | undefined,
  out: Type[],
  skipDefaultSymIds?: ReadonlySet<number>,
): void {
  if (sym === undefined || isLibOrExt(project, sym)) return;
  for (const d of sym.declarations) {
    const decl = d.resolve(project);
    if (decl === undefined) continue;
    if (isTypeParameterDeclaration(decl)) collectTypeParamTypes(project, [decl], out, skipDefaultSymIds);
    else if (
      isTypeAliasDeclaration(decl) ||
      isInterfaceDeclaration(decl) ||
      isClassDeclaration(decl) ||
      isFunctionDeclaration(decl)
    ) {
      collectTypeParamTypes(project, decl.typeParameters, out, skipDefaultSymIds);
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
  const kernelIndex = resolve(root, "packages/kernel/src/index.ts");
  const baseIndex = resolve(root, "packages/base/src/index.ts");
  const stopTypeFiles = new Set([
    resolve(root, "packages/kernel/src/views.ts"),
    resolve(root, "packages/kernel/src/engine.ts"),
    resolve(root, "packages/kernel/src/store.ts"),
    baseIndex,
  ]);

  const getProjectAnchors = (project: Project) => {
    const fieldsSf = project.program.getSourceFile(kernelFields);
    const fieldsMod = fieldsSf ? project.checker.getSymbolAtLocation(fieldsSf) : undefined;
    const anyFieldSym = fieldsMod ? project.checker.getMemberInModuleExports(fieldsMod, "AnyField") : undefined;
    const anyMapSym = fieldsMod ? project.checker.getMemberInModuleExports(fieldsMod, "AnyMap") : undefined;
    return {
      anyField: anyFieldSym ? project.checker.getDeclaredTypeOfSymbol(anyFieldSym) : undefined,
      anyMap: anyMapSym ? project.checker.getDeclaredTypeOfSymbol(anyMapSym) : undefined,
      baseSf: project.program.getSourceFile(baseIndex),
    };
  };

  const nodeAnchors = getProjectAnchors(nodeProj);
  assert(nodeAnchors.anyField !== undefined && nodeAnchors.anyMap !== undefined);

  const isForbiddenSym = (s: TsSymbol | undefined) =>
    s !== undefined &&
    FORBIDDEN_DESCRIPTORS.has(s.name) &&
    s.declarations.some((d) => resolve(d.path) === kernelFields);

  function findForbidden(
    project: Project,
    type: Type,
    ctx: CheckCtx,
    visited: Set<number>,
    visitedAliases: Set<number>,
    skipDefaultSymIds?: ReadonlySet<number>,
  ): string | null {
    if (visited.has(type.id)) return null;
    visited.add(type.id);
    const { checker } = project;
    const sym = type.getSymbol();
    const alias = type.getAliasSymbol();
    if (isForbiddenSym(sym) || isForbiddenSym(alias)) return checker.typeToString(type);
    if (
      ctx.anyField !== undefined &&
      ctx.anyMap !== undefined &&
      (type.flags & SKIP_ASSIGNABLE_FLAGS) === 0 &&
      (checker.isTypeAssignableTo(type, ctx.anyField) || checker.isTypeAssignableTo(type, ctx.anyMap))
    ) {
      return checker.typeToString(type);
    }

    const children: Type[] = [];
    const isMapped = type.isObjectType() && (type.objectFlags & ObjectFlags.Mapped) !== 0;
    const mappedTn = isMapped ? checker.typeToTypeNode(type, ctx.baseSf, MAPPED_NODE_FLAGS) : undefined;
    const isDeferredMapped = mappedTn !== undefined && isMappedTypeNode(mappedTn);
    if (type.isUnionType() || type.isIntersectionType()) children.push(...(type.getTypes() ?? []));
    if (type.isTypeReference()) children.push(...checker.getTypeArguments(type));
    if (!isMapped || isDeferredMapped) children.push(...type.getAliasTypeArguments());
    if (type.isIndexedAccessType()) {
      children.push(type.getObjectType(), type.getIndexType());
      const bc = checker.getBaseConstraintOfType(type);
      if (bc !== undefined) children.push(bc);
    }
    if (type.isConditionalType()) {
      children.push(type.getCheckType(), type.getExtendsType(), type.getTrueType(), type.getFalseType());
      const bc = checker.getBaseConstraintOfType(type);
      if (bc !== undefined) children.push(bc);
    }
    if (type.isIndexType()) children.push(type.getTarget());
    if (type.isSubstitutionType()) {
      children.push(type.getBaseType(), type.getConstraint());
      const bc = checker.getBaseConstraintOfType(type);
      if (bc !== undefined) children.push(bc);
    }
    if (type.isTemplateLiteralType()) children.push(...type.getTypes());
    if (type.isStringMappingType()) children.push(type.getTarget());
    if (type.isTypeParameter()) {
      const constraint = checker.getConstraintOfTypeParameter(type);
      if (constraint !== undefined) children.push(constraint);
      collectDeclTypeParams(project, sym, children, skipDefaultSymIds);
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
      for (const info of checker.getIndexInfosOfType(type)) children.push(info.keyType, info.valueType);
      const props = !isMapped && isLibOrExt(project, sym) ? [] : checker.getPropertiesOfType(type);
      for (const prop of props) {
        if (!isMapped && isLibOrExt(project, prop)) continue;
        const pt = checker.getTypeOfSymbol(prop);
        if (pt !== undefined) children.push(pt);
      }
      if (isMapped) {
        const bc = checker.getBaseConstraintOfType(type);
        if (bc !== undefined) children.push(bc);
        if (isDeferredMapped) {
          const scopes: Node[] = [];
          for (const s of [sym, alias]) {
            const d = s?.declarations[0]?.resolve(project);
            if (d !== undefined) scopes.push(d);
          }
          scopes.push(ctx.exportSf);
          const syntheticHit = inspectSyntheticTypeNode(project, mappedTn, scopes, {
            kernelFields,
            kernelIndex,
            forbiddenDescriptors: FORBIDDEN_DESCRIPTORS,
            baseSf: ctx.baseSf,
            exportSf: ctx.exportSf,
            pluginDir: ctx.pluginDir,
            isForbiddenSym,
            checkType: (t, skipIds) =>
              findForbidden(
                project,
                t,
                ctx,
                skipIds && skipIds.size > 0 ? new Set(visited) : visited,
                visitedAliases,
                skipIds,
              ),
          });
          if (syntheticHit !== null) return syntheticHit;
          if (sym !== undefined && !isLibOrExt(project, sym)) {
            for (const d of sym.declarations) {
              const decl = d.resolve(project);
              if (decl !== undefined) collectMappedNodeTypes(project, decl, children);
            }
          }
          if (alias !== undefined && !isLibOrExt(project, alias)) {
            collectAliasTypeNodeRefs(project, alias, visitedAliases, children);
          }
        }
      }
    }
    for (const child of children) {
      const hit = findForbidden(project, child, ctx, visited, visitedAliases, skipDefaultSymIds);
      if (hit !== null) return hit;
    }
    return null;
  }

  function checkExportSymbol(
    project: Project,
    fileName: string,
    exportName: string,
    sym: TsSymbol,
    ctx: CheckCtx,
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
      const hit = findForbidden(project, t, ctx, new Set(), new Set());
      if (hit !== null) {
        violations.push(`${rel(fileName)}: export "${exportName}" leaks forbidden descriptor type "${hit}"`);
        return;
      }
    }
    if ((target.flags & SymbolFlags.Module) !== 0) {
      for (const member of target.getExports().values()) {
        checkExportSymbol(project, fileName, `${exportName}.${member.name}`, member, ctx, visitedSyms);
      }
    }
  }

  const seen = new Set<string>();
  for (const [project, anchors] of [
    [nodeProj, nodeAnchors],
    [webProj, getProjectAnchors(webProj)],
  ] as const) {
    for (const fileName of project.program.getSourceFileNames()) {
      if (!isPluginFile(fileName) || seen.has(fileName)) continue;
      seen.add(fileName);
      const sf = project.program.getSourceFile(fileName);
      const modSym = sf ? project.checker.getSymbolAtLocation(sf) : undefined;
      if (sf === undefined || modSym === undefined) continue;
      const m = /^plugins\/([^/]+)\//.exec(rel(fileName));
      const pluginDir = m?.[1] ? `${resolve(root, "plugins", m[1])}/` : undefined;
      const ctx: CheckCtx = { ...anchors, exportSf: sf, pluginDir };
      for (const exp of project.checker.getExportsOfModule(modSym)) {
        checkExportSymbol(project, fileName, exp.name, exp, ctx, new Set());
      }
    }
  }
}
