"""旧代码领域字段、前提与结算装饰器的 AST 扫描模块（纯标准库）。"""

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from tools.plugin_manifest_ast import resolve_import_from

WRITE_VERBS = frozenset(
    (
        "add append change clear delete drop fill put record "
        "remove replace reset set setdefault toggle update with"
    ).split()
)
KW_WRITE_METHODS = frozenset({"set", "update", "set_fields"})
IGNORED_KWARGS = frozenset({None, "game", "state", "min", "max", "default"})
SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


@dataclass(frozen=True, slots=True, order=True)
class FieldTarget:
    domain: str
    field: str | None = None


@dataclass(frozen=True, slots=True, order=True)
class FieldRef:
    path: str
    line: int
    domain: str
    field: str
    kind: str
    symbol: str


@dataclass(frozen=True, slots=True, order=True)
class PremiseRef:
    premise_id: str
    const_name: str
    handler_path: str
    handler_line: int
    handler_name: str


@dataclass(frozen=True, slots=True, order=True)
class EffectRef:
    effect_id: str
    const_name: str
    handler_path: str
    handler_line: int
    handler_name: str
    stage: str = "behavior"


def const_str(node: ast.AST | None) -> str | None:
    """若语法树节点为字符串常量则返回其值，否则返回 None。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def match_alias_attr(
    node: ast.AST, aliases: Mapping[str, str]
) -> tuple[str, str] | None:
    """匹配 <领域别名>.<属性> 节点并返回 (领域名, 属性名)。"""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        domain = aliases.get(node.value.id)
        if domain is not None:
            return (domain, node.attr)
    return None


def read_constants(
    path: Path, class_name: str = "", dotted_only: bool = False
) -> dict[str, str]:
    """从常量文件提取类体或模块顶层常量名到字面量值的映射。"""
    if not path.is_file():
        return {}
    tree = ast.parse(path.read_bytes(), path.as_posix())
    body: Sequence[ast.stmt] = tree.body
    if class_name:
        body = next(
            (
                node.body
                for node in tree.body
                if isinstance(node, ast.ClassDef) and node.name == class_name
            ),
            (),
        )
    found: dict[str, str] = {}
    for stmt in body:
        if isinstance(stmt, ast.Assign):
            targets: Sequence[ast.expr] = stmt.targets
            val_node: ast.expr | None = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            targets = (stmt.target,)
            val_node = stmt.value
        else:
            continue
        if not isinstance(val_node, ast.Constant) or isinstance(
            val_node.value, bool
        ):
            continue
        if isinstance(val_node.value, str):
            val = val_node.value
        elif class_name and isinstance(val_node.value, int):
            val = str(val_node.value)
        else:
            continue
        if dotted_only and "." not in val:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                found[target.id] = val
    return found


def parse_context(
    raw: bytes, relative: str, domains: set[str]
) -> tuple[set[int], dict[int, str], dict[str, str], list[ast.AST]]:
    """解析源码字节并返回文档字符串节点集合、行作用域表、领域别名表与全部节点。"""
    doc_ids: set[int] = set()
    scopes: dict[int, str] = {}
    aliases: dict[str, str] = {}
    nodes = list(ast.walk(ast.parse(raw, relative)))
    for node in nodes:
        if isinstance(node, (ast.Module, *SCOPE_NODES)) and node.body:
            if isinstance(first := node.body[0], ast.Expr):
                doc_ids.add(id(first.value))
        if isinstance(node, SCOPE_NODES):
            end_line = node.end_lineno or node.lineno
            for line in range(node.lineno, end_line + 1):
                scopes[line] = node.name
        elif domains and isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname and alias.name.startswith(
                    "Script.Modules.domains."
                ):
                    domain = alias.name.split(".")[3]
                    if domain in domains:
                        aliases[alias.asname] = domain
        elif domains and isinstance(node, ast.ImportFrom):
            if resolve_import_from(node, relative) == "Script.Modules.domains":
                for alias in node.names:
                    if alias.name in domains:
                        aliases[alias.asname or alias.name] = alias.name
    return doc_ids, scopes, aliases, nodes


def _collect_decorators(
    nodes: Sequence[ast.AST],
    hit_lines: set[int],
    relative: str,
    premise_consts: Mapping[str, str],
    effect_consts: Mapping[str, str],
    second_effect_consts: Mapping[str, str],
) -> tuple[set[PremiseRef], set[EffectRef]]:
    premises: set[PremiseRef] = set()
    effects: set[EffectRef] = set()
    for node in nodes:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        end_line = node.end_lineno or node.lineno
        if not any(node.lineno <= line <= end_line for line in hit_lines):
            continue
        for dec in node.decorator_list:
            if not (isinstance(dec, ast.Call) and dec.args):
                continue
            dec_name = getattr(dec.func, "attr", getattr(dec.func, "id", ""))
            arg0 = dec.args[0]
            const_name = getattr(arg0, "attr", getattr(arg0, "id", ""))
            fallback = (
                str(arg0.value)
                if isinstance(arg0, ast.Constant)
                else const_name
            )
            if dec_name == "add_premise":
                premises.add(
                    PremiseRef(
                        premise_consts.get(const_name, fallback),
                        const_name,
                        relative,
                        node.lineno,
                        node.name,
                    )
                )
            elif dec_name == "add_settle_behavior_effect":
                effects.add(
                    EffectRef(
                        effect_consts.get(const_name, fallback),
                        const_name,
                        relative,
                        node.lineno,
                        node.name,
                        "behavior",
                    )
                )
            elif dec_name == "add_settle_second_behavior_effect":
                effects.add(
                    EffectRef(
                        second_effect_consts.get(const_name, fallback),
                        const_name,
                        relative,
                        node.lineno,
                        node.name,
                        "second",
                    )
                )
    return premises, effects


def scan_script_file(
    raw: bytes,
    relative: str,
    target_map: Mapping[str, set[str] | None],
    premise_consts: Mapping[str, str],
    effect_consts: Mapping[str, str],
    second_effect_consts: Mapping[str, str] | None = None,
) -> tuple[set[FieldRef], set[PremiseRef], set[EffectRef]]:
    """扫描单个 Script 源码中的领域字段引用及关联的前提/结算装饰器。"""
    _, scopes, aliases, nodes = parse_context(raw, relative, set(target_map))
    domain_stem = Path(relative).stem if "/domains/" in relative else ""
    field_refs: set[FieldRef] = set()
    consumed: set[int] = set()

    def record(
        line: int, domain: str, field: str | None, method: str = "read"
    ) -> None:
        allowed = target_map[domain]
        if not field or (allowed is not None and field not in allowed):
            return
        kind = (
            method
            if method in ("def", "read")
            else ("write" if method.split("_", 1)[0] in WRITE_VERBS else "read")
        )
        sym = scopes.get(line, "<module>")
        field_refs.add(FieldRef(relative, line, domain, field, kind, sym))

    for node in nodes:
        if domain_stem in target_map:
            if isinstance(node, ast.ClassDef):
                for stmt in node.body:
                    if (
                        isinstance(stmt, ast.AnnAssign)
                        and isinstance(stmt.target, ast.Name)
                        and not stmt.target.id.startswith("_")
                    ):
                        record(stmt.lineno, domain_stem, stmt.target.id, "def")
            elif isinstance(node, ast.Dict):
                for key_node in node.keys:
                    line = getattr(key_node, "lineno", node.lineno)
                    record(line, domain_stem, const_str(key_node), "def")
            elif isinstance(node, ast.Tuple) and len(node.elts) > 1:
                record(node.lineno, domain_stem, const_str(node.elts[0]), "def")
        if not aliases:
            continue
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Call):
            if hit := match_alias_attr(node.value.func, aliases):
                record(node.lineno, hit[0], const_str(node.slice))
                consumed.add(id(node.value))
        elif isinstance(node, ast.Call) and id(node) not in consumed:
            if hit := match_alias_attr(node.func, aliases):
                domain, method = hit
                if method == "with_field":
                    fields = [
                        val
                        for arg in node.args[2:3]
                        if (val := const_str(arg)) is not None
                    ]
                    fields.extend(
                        val
                        for kw in node.keywords
                        if kw.arg == "field"
                        and (val := const_str(kw.value)) is not None
                    )
                else:
                    fields = [
                        kw.arg
                        for kw in node.keywords
                        if method in KW_WRITE_METHODS
                        and kw.arg not in IGNORED_KWARGS
                    ]
                    fields.extend(
                        val
                        for arg in node.args[:2]
                        if (val := const_str(arg)) is not None
                    )
                for field_name in fields:
                    record(node.lineno, domain, field_name, method)
            elif (
                isinstance(node.func, ast.Attribute) and node.func.attr == "get"
            ):
                if node.args and isinstance(call := node.func.value, ast.Call):
                    if hit := match_alias_attr(call.func, aliases):
                        record(node.lineno, hit[0], const_str(node.args[0]))
                        consumed.add(id(call))
        elif isinstance(node, ast.Tuple):
            hits = [
                h for el in node.elts if (h := match_alias_attr(el, aliases))
            ]
            if hits:
                for el in node.elts:
                    record(node.lineno, hits[0][0], const_str(el), hits[0][1])

    hit_lines = {ref.line for ref in field_refs}
    if not hit_lines:
        return field_refs, set(), set()
    premises, effects = _collect_decorators(
        nodes,
        hit_lines,
        relative,
        premise_consts,
        effect_consts,
        effect_consts if second_effect_consts is None else second_effect_consts,
    )
    return field_refs, premises, effects
