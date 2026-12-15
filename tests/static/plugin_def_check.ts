import { resolve } from "node:path";
import {
  type CallExpression,
  isAssertionExpression,
  isBindingElement,
  isCallExpression,
  isElementAccessExpression,
  isIdentifier,
  isImportSpecifier,
  isImportTypeNode,
  isLiteralTypeNode,
  isMappedTypeNode,
  isNewExpression,
  isObjectBindingPattern,
  isPropertyAccessExpression,
  isPropertyAssignment,
  isQualifiedName,
  isSatisfiesExpression,
  isShorthandPropertyAssignment,
  isStringLiteral,
  isTypeReferenceNode,
  type Node,
  type SourceFile,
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
} from "typescript/unstable/sync";
import { isLibOrExt, unalias } from "./type_node_check.ts";

export interface CanonicalDecl {
  readonly sym: TsSymbol;
  readonly call: CallExpression;
}

export interface PluginDefCheckContext {
  readonly root: string;
  readonly baseIndex: string;
  readonly rel: (filePath: string) => string;
}

const MAPPED_FLAGS =
  NodeBuilderFlags.NoTruncation | NodeBuilderFlags.InTypeAlias | NodeBuilderFlags.UseOnlyExternalAliasing;

export function walkAst(node: Node, fn: (n: Node) => void): void {
  fn(node);
  node.forEachChild((c) => walkAst(c, fn));
}

export function isDefinePluginSym(checker: Checker, baseIndex: string, sym: TsSymbol | undefined): boolean {
  const target = unalias(checker, sym);
  return target?.name === "definePlugin" && target.declarations.some((d) => resolve(d.path) === baseIndex);
}

export function isDefinePluginCall(checker: Checker, baseIndex: string, node: CallExpression): boolean {
  if (!isIdentifier(node.expression) && !isPropertyAccessExpression(node.expression)) return false;
  return isDefinePluginSym(checker, baseIndex, checker.getSymbolAtLocation(node.expression));
}

function isPluginDefSym(baseIndex: string, sym: TsSymbol | undefined): boolean {
  return sym !== undefined && sym.name === "PluginDef" && sym.declarations.some((d) => resolve(d.path) === baseIndex);
}

function isDirectPluginDefType(baseIndex: string, type: Type): boolean {
  return isPluginDefSym(baseIndex, type.getSymbol()) || isPluginDefSym(baseIndex, type.getAliasSymbol());
}

function isDirectCallTarget(node: Node): boolean {
  return node.parent !== undefined && isCallExpression(node.parent) && node.parent.expression === node;
}

function syntheticNodeMentionsPluginDef(project: Project, baseIndex: string, node: Node, scope: Node): boolean {
  if (isImportTypeNode(node)) {
    if (isLiteralTypeNode(node.argument) && isStringLiteral(node.argument.literal)) {
      const spec = node.argument.literal.text;
      const q = node.qualifier;
      const last =
        q === undefined ? undefined : isIdentifier(q) ? q.text : isQualifiedName(q) ? q.right.text : undefined;
      if (
        (spec === "@erark/base" ||
          spec.endsWith("/packages/base/src/index") ||
          spec.endsWith("/packages/base/src/index.ts")) &&
        last === "PluginDef"
      ) {
        return true;
      }
    }
  } else if (isTypeReferenceNode(node)) {
    const first = isIdentifier(node.typeName) ? node.typeName.text : undefined;
    if (first !== undefined) {
      const resolved = unalias(
        project.checker,
        project.checker.resolveName(first, SymbolFlags.Type | SymbolFlags.Alias, scope, false),
      );
      if (isPluginDefSym(baseIndex, resolved)) return true;
    }
  }
  let found = false;
  node.forEachChild((c) => {
    if (!found && syntheticNodeMentionsPluginDef(project, baseIndex, c, scope)) found = true;
  });
  return found;
}

function containsPluginDefType(
  project: Project,
  root: string,
  baseIndex: string,
  type: Type,
  scope: Node,
  visited: Set<number>,
): boolean {
  if (visited.has(type.id)) return false;
  visited.add(type.id);
  const { checker } = project;
  if (isDirectPluginDefType(baseIndex, type)) return true;

  const children: Type[] = [];
  if (type.isUnionType() || type.isIntersectionType()) children.push(...(type.getTypes() ?? []));
  if (type.isTypeReference()) children.push(...checker.getTypeArguments(type));
  children.push(...type.getAliasTypeArguments());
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
  if (type.isSubstitutionType()) {
    children.push(type.getBaseType(), type.getConstraint());
    const bc = checker.getBaseConstraintOfType(type);
    if (bc !== undefined) children.push(bc);
  }
  if (type.isTypeParameter()) {
    const c = checker.getConstraintOfTypeParameter(type);
    if (c !== undefined) children.push(c);
  }

  const sym = type.getSymbol();
  const stopPkgPrefix = resolve(root, "packages");
  const stopProps = sym?.declarations.some((d) => resolve(d.path).startsWith(`${stopPkgPrefix}/`)) === true;
  if (!stopProps && type.isObjectType()) {
    const isMapped = (type.objectFlags & ObjectFlags.Mapped) !== 0;
    if (type.isClassOrInterface() && !isLibOrExt(project, sym)) {
      children.push(...(type.getBaseTypes() ?? []));
    }
    for (const kind of [SignatureKind.Call, SignatureKind.Construct]) {
      for (const sig of checker.getSignaturesOfType(type, kind)) {
        const ret = checker.getReturnTypeOfSignature(sig);
        if (ret !== undefined) children.push(ret);
        const pred = checker.getTypePredicateOfSignature(sig);
        if (pred?.type !== undefined) children.push(pred.type);
      }
    }
    for (const info of checker.getIndexInfosOfType(type)) children.push(info.valueType);
    const props = !isMapped && isLibOrExt(project, sym) ? [] : checker.getPropertiesOfType(type);
    for (const prop of props) {
      if (!isMapped && isLibOrExt(project, prop)) continue;
      const pt = checker.getTypeOfSymbol(prop);
      if (pt !== undefined) children.push(pt);
    }
    if (isMapped) {
      const bc = checker.getBaseConstraintOfType(type);
      if (bc !== undefined) children.push(bc);
      const tn = checker.typeToTypeNode(type, undefined, MAPPED_FLAGS);
      if (tn !== undefined && isMappedTypeNode(tn) && syntheticNodeMentionsPluginDef(project, baseIndex, tn, scope)) {
        return true;
      }
    }
  }
  return children.some((child) => containsPluginDefType(project, root, baseIndex, child, scope, visited));
}

export function checkPluginFileReferencesAndDefs(
  ctx: PluginDefCheckContext,
  project: Project,
  sf: SourceFile,
  isEntry: boolean,
  canonical: CanonicalDecl | undefined,
  violations: string[],
): void {
  const { checker } = project;
  const { root, baseIndex, rel } = ctx;
  const r = rel(sf.fileName);

  walkAst(sf, (node) => {
    if (isIdentifier(node)) {
      const parent = node.parent;
      const skip =
        parent !== undefined &&
        (isImportSpecifier(parent) ||
          (isPropertyAccessExpression(parent) && parent.name === node) ||
          (isPropertyAssignment(parent) && parent.name === node) ||
          (isShorthandPropertyAssignment(parent) && parent.name === node) ||
          isBindingElement(parent));
      if (!skip && isDefinePluginSym(checker, baseIndex, checker.getSymbolAtLocation(node))) {
        if (!isDirectCallTarget(node)) {
          violations.push(`${r}: definePlugin must be called directly, not aliased or referenced`);
        } else if (!isEntry) {
          violations.push(`${r}: definePlugin() is only allowed in plugin index.ts or web.tsx`);
        }
      }
    } else if (isPropertyAccessExpression(node)) {
      if (isDefinePluginSym(checker, baseIndex, checker.getSymbolAtLocation(node))) {
        if (!isDirectCallTarget(node)) {
          violations.push(`${r}: definePlugin must be called directly, not aliased or referenced`);
        } else if (!isEntry) {
          violations.push(`${r}: definePlugin() is only allowed in plugin index.ts or web.tsx`);
        }
      }
    } else if (isShorthandPropertyAssignment(node)) {
      if (isDefinePluginSym(checker, baseIndex, checker.getShorthandAssignmentValueSymbol(node))) {
        violations.push(`${r}: definePlugin must be called directly, not aliased or referenced`);
      }
    } else if (isBindingElement(node)) {
      const targetNode = node.propertyName ?? node.name;
      let refsDefine =
        targetNode !== undefined && isDefinePluginSym(checker, baseIndex, checker.getSymbolAtLocation(targetNode));
      if (
        !refsDefine &&
        node.propertyName === undefined &&
        node.name !== undefined &&
        isIdentifier(node.name) &&
        node.parent !== undefined &&
        isObjectBindingPattern(node.parent)
      ) {
        const patType = checker.getTypeAtLocation(node.parent);
        const prop = patType !== undefined ? checker.getPropertyOfType(patType, node.name.text) : undefined;
        refsDefine = isDefinePluginSym(checker, baseIndex, prop);
      }
      if (refsDefine) {
        violations.push(`${r}: definePlugin must be called directly, not aliased or referenced`);
      }
    } else if (isElementAccessExpression(node)) {
      if (checker.getConstantValue(node.argumentExpression) === "definePlugin") {
        const objType = checker.getTypeAtLocation(node.expression);
        const prop = objType !== undefined ? checker.getPropertyOfType(objType, "definePlugin") : undefined;
        if (isDefinePluginSym(checker, baseIndex, prop)) {
          violations.push(`${r}: definePlugin must be called directly, not aliased or referenced`);
        }
      }
    }

    if (isCallExpression(node) || isNewExpression(node)) {
      if (node !== canonical?.call && !(isCallExpression(node) && isDefinePluginCall(checker, baseIndex, node))) {
        const t = checker.getTypeAtLocation(node);
        if (t !== undefined && containsPluginDefType(project, root, baseIndex, t, sf, new Set())) {
          violations.push(`${r}: expression "${node.getText(sf)}" produces non-canonical PluginDef`);
        }
      }
    } else if (isSatisfiesExpression(node) || isAssertionExpression(node)) {
      const t = checker.getTypeFromTypeNode(node.type);
      if (t !== undefined && containsPluginDefType(project, root, baseIndex, t, sf, new Set())) {
        violations.push(`${r}: expression "${node.getText(sf)}" produces non-canonical PluginDef`);
      }
    }
  });

  const modSym = checker.getSymbolAtLocation(sf);
  if (modSym === undefined) return;
  let canonicalExports = 0;
  for (const exp of checker.getExportsOfModule(modSym)) {
    const target = unalias(checker, exp);
    if (target === undefined) continue;
    if (isDefinePluginSym(checker, baseIndex, target)) {
      violations.push(`${r}: export "${exp.name}" must not export definePlugin`);
      continue;
    }
    if ((target.flags & SymbolFlags.Value) === 0) continue;
    const vt = checker.getTypeOfSymbol(target);
    if (vt === undefined || !containsPluginDefType(project, root, baseIndex, vt, sf, new Set())) continue;
    if (isEntry && canonical !== undefined && target.id === canonical.sym.id && isDirectPluginDefType(baseIndex, vt)) {
      canonicalExports += 1;
      if (canonicalExports > 1) {
        violations.push(`${r}: export "${exp.name}" duplicates canonical PluginDef export`);
      }
    } else {
      violations.push(`${r}: export "${exp.name}" exposes non-canonical PluginDef`);
    }
  }
}
