"""插件切片耦合扫描器 CLI（纯标准库，零 Script.* 导入）。"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import csv
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tools.plugin_manifest_ast import ImporterRef
    from tools.plugin_slice_ast import (
        EffectRef,
        FieldRef,
        FieldTarget,
        PremiseRef,
    )

ROOT = Path(__file__).resolve().parents[1]
TOKEN_RE = re.compile(r"[0-9A-Za-z_\u00C0-\u024F]+")
SAVE_PREFIXES = ("Script/Modules/save_load/", "Script/Core/save_handle.py")
META_TYPES = frozenset({"int", "str", "float", "bool"})
META_FLAGS = frozenset({"0", "1"})
SECOND_BEHAVIOR_CID_MIN = 1000


@dataclass(frozen=True, slots=True, order=True)
class DataRowRef:
    path: str
    token: str
    count: int
    sample_lines: tuple[int, ...]


@dataclass(frozen=True, slots=True, order=True)
class SaveKeyRef:
    path: str
    line: int
    match: str
    symbol: str


@dataclass(frozen=True, slots=True)
class SliceReport:
    targets: tuple[FieldTarget, ...]
    domain_keys: tuple[tuple[str, str], ...]
    field_refs: tuple[FieldRef, ...]
    premises: tuple[PremiseRef, ...]
    effects: tuple[EffectRef, ...]
    mirrored_premises: tuple[PremiseRef, ...]
    data_rows: tuple[DataRowRef, ...]
    save_keys: tuple[SaveKeyRef, ...]
    importers: tuple[ImporterRef, ...]
    toggle_ready: dict[str, bool]


def _ensure_repo_root() -> None:
    root_text = str(ROOT)
    if root_text not in sys.path:
        sys.path.insert(0, root_text)


def _is_meta_header(rows: Sequence[Sequence[str]]) -> bool:
    if len(rows) < 4:
        return False
    types = [cell.strip().lower() for cell in rows[1] if cell.strip()]
    flags = [cell.strip() for cell in rows[2] if cell.strip()]
    return (
        bool(types)
        and all(item in META_TYPES for item in types)
        and bool(flags)
        and all(item in META_FLAGS for item in flags)
    )


def _numeric_effect_tokens(cell: str, sep: str) -> set[str]:
    return {part for raw in cell.split(sep) if (part := raw.strip()).isdigit()}


def _scan_csv_rows(
    root: Path,
    premise_ids: set[str],
    behavior_effect_ids: set[str],
    second_effect_ids: set[str],
    second_behaviors: set[str],
) -> tuple[DataRowRef, ...]:
    _ensure_repo_root()
    from tools.plugin_manifest_ast import SKIP_DIRS, walk_repo_files

    if not (premise_ids or behavior_effect_ids or second_effect_ids):
        return ()
    premise_bytes = [tok.encode("utf-8") for tok in premise_ids]
    behavior_bytes = [tok.encode("utf-8") for tok in behavior_effect_ids]
    second_bytes = [tok.encode("utf-8") for tok in second_effect_ids]
    rows_out: list[DataRowRef] = []
    data_skip = (SKIP_DIRS - {"target"}) | {"po"}
    for rel in walk_repo_files(root, "data", ".csv", skip_dirs=data_skip):
        with (root / rel).open("rb") as handle:
            hdr_bytes = handle.readline()
            hdr_low = hdr_bytes.lower()
            can_premise = b"premise" in hdr_low or (
                b"target_id" in hdr_low and b"effect_id" in hdr_low
            )
            can_behavior = b"behavior_id" in hdr_low and b"effect_id" in hdr_low
            can_option = b"option_" in hdr_low and b"_effect" in hdr_low
            if not (can_premise or can_behavior or can_option):
                continue
            body_bytes = handle.read()
        want_premise = can_premise and any(
            b in body_bytes for b in premise_bytes
        )
        want_behavior = (can_behavior or can_option) and any(
            b in body_bytes for b in behavior_bytes
        )
        want_second = can_behavior and any(
            b in body_bytes for b in second_bytes
        )
        if not (want_premise or want_behavior or want_second):
            continue
        text = (hdr_bytes + body_bytes).decode("utf-8-sig", "replace")
        reader = csv.reader(text.splitlines())
        header = [col.strip().lower() for col in next(reader, ())]
        has_behavior_eff = "behavior_id" in header and "effect_id" in header
        has_target_eff = "target_id" in header and "effect_id" in header
        premise_cols = tuple(
            i
            for i, col in enumerate(header)
            if "premise" in col or (has_target_eff and col == "effect_id")
        )
        option_eff_cols = tuple(
            i
            for i, col in enumerate(header)
            if col.startswith("option_") and col.endswith("_effect")
        )
        behavior_eff_col = header.index("effect_id") if has_behavior_eff else -1
        behavior_col = header.index("behavior_id") if has_behavior_eff else -1
        cid_col = (
            header.index("cid") if has_behavior_eff and "cid" in header else -1
        )
        rows = list(reader)
        if _is_meta_header(rows):
            data_rows = rows[4:]
            start_line = 6
        else:
            data_rows = rows
            start_line = 2
        hits: dict[str, list[int]] = {}
        for line_no, row in enumerate(data_rows, start_line):
            matched: set[str] = set()
            row_len = len(row)
            if premise_ids:
                for idx in premise_cols:
                    if idx < row_len:
                        matched |= set(TOKEN_RE.findall(row[idx])) & premise_ids
            if behavior_effect_ids:
                for idx in option_eff_cols:
                    if idx < row_len:
                        matched |= (
                            _numeric_effect_tokens(row[idx], "&")
                            & behavior_effect_ids
                        )
            if 0 <= behavior_eff_col < row_len:
                cid_text = (
                    row[cid_col].strip() if 0 <= cid_col < row_len else ""
                )
                beh_text = (
                    row[behavior_col].strip()
                    if 0 <= behavior_col < row_len
                    else ""
                )
                is_second = (
                    cid_text.isdigit()
                    and int(cid_text) >= SECOND_BEHAVIOR_CID_MIN
                ) or beh_text in second_behaviors
                allowed = (
                    second_effect_ids if is_second else behavior_effect_ids
                )
                if allowed:
                    matched |= (
                        _numeric_effect_tokens(row[behavior_eff_col], " - ")
                        & allowed
                    )
            for token in matched:
                hits.setdefault(token, []).append(line_no)
        for token, lines in sorted(hits.items()):
            rows_out.append(
                DataRowRef(rel, token, len(lines), tuple(lines[:5]))
            )
    return tuple(sorted(rows_out))


def scan_slice(
    root: Path,
    targets: Sequence[FieldTarget],
    plugin_ids: Sequence[str] = (),
) -> SliceReport:
    """扫描目标字段的旧代码耦合面与指定插件的 Sever 就绪度。"""
    _ensure_repo_root()
    from tools.plugin_manifest_ast import (
        discover_plugins,
        scan_plugin_importers,
        walk_repo_files,
    )
    from tools.plugin_slice_ast import (
        PremiseRef,
        const_str,
        match_alias_attr,
        parse_context,
        read_constants,
        scan_script_file,
    )

    target_map: dict[str, set[str] | None] = {}
    for target in targets:
        cur = target_map.get(target.domain, set())
        target_map[target.domain] = (
            None if not target.field or cur is None else cur | {target.field}
        )
    premise_file = "Script/Core/constant_promise.py"
    domains_dir = root / "Script/Modules/domains"
    domain_keys = tuple(
        (domain, val)
        for domain in sorted(target_map)
        for val in read_constants(
            domains_dir / f"{domain}.py", dotted_only=True
        ).values()
    )
    premise_consts = read_constants(root / premise_file, "Premise")
    effect_path = root / "Script/Core/constant_effect.py"
    effect_consts = read_constants(effect_path, "BehaviorEffect")
    second_effect_consts = read_constants(effect_path, "SecondEffect")
    second_behaviors = set(
        read_constants(
            root / "Script/Core/constant/SecondBehavior.py", "SecondBehavior"
        ).values()
    )
    field_refs: set[FieldRef] = set()
    premises: set[PremiseRef] = set()
    effects: set[EffectRef] = set()
    script_files = walk_repo_files(root, "Script", ".py") if target_map else []
    raw_by_path = {rel: (root / rel).read_bytes() for rel in script_files}
    for rel, raw in raw_by_path.items():
        for domain, fields in target_map.items():
            ok = not fields or any(f.encode("utf-8") in raw for f in fields)
            is_domain_file = rel == f"Script/Modules/domains/{domain}.py"
            if ok and (is_domain_file or domain.encode("utf-8") in raw):
                fh, ph, eh = scan_script_file(
                    raw,
                    rel,
                    target_map,
                    premise_consts,
                    effect_consts,
                    second_effect_consts,
                )
                field_refs |= fh
                premises |= ph
                effects |= eh
                break
    target_fields = {target.field for target in targets if target.field} | {
        ref.field for ref in field_refs if target_map[ref.domain] is None
    }
    premise_ids = {ref.premise_id for ref in premises}
    behavior_effect_ids = {
        ref.effect_id for ref in effects if ref.stage != "second"
    }
    second_effect_ids = {
        ref.effect_id for ref in effects if ref.stage == "second"
    }
    premise_by_val = {val: key for key, val in premise_consts.items()}
    premise_bytes = [pid.encode("utf-8") for pid in premise_ids]
    exact_saves = {val for _, val in domain_keys} | target_fields
    save_probes = [
        tok.encode("utf-8") for tok in (exact_saves | set(target_map))
    ]
    mirrored: set[PremiseRef] = set()
    save_keys: set[SaveKeyRef] = set()
    for rel, raw in raw_by_path.items():
        is_save = rel.startswith(SAVE_PREFIXES) and any(
            b in raw for b in save_probes
        )
        is_mirror = rel != premise_file and any(b in raw for b in premise_bytes)
        if not (is_save or is_mirror):
            continue
        doc_ids, scopes, aliases, nodes = parse_context(
            raw, rel, set(target_map) if is_save else set()
        )
        for node in nodes:
            line = getattr(node, "lineno", 0)
            sym = scopes.get(line, "<module>")
            val = const_str(node)
            if val is not None and id(node) not in doc_ids:
                if is_mirror and val in premise_ids:
                    mirrored.add(
                        PremiseRef(
                            val, premise_by_val.get(val, ""), rel, line, sym
                        )
                    )
                if is_save and (
                    val in exact_saves
                    or bool(target_fields & set(val.split("_")))
                ):
                    save_keys.add(SaveKeyRef(rel, line, val, sym))
            elif is_save and (hit := match_alias_attr(node, aliases)):
                if hit[1].isupper():
                    save_keys.add(
                        SaveKeyRef(rel, line, f"{hit[0]}.{hit[1]}", sym)
                    )
    specs = discover_plugins(root)
    requested = sorted(set(plugin_ids))
    known = {spec.plugin_id for spec in specs}
    if unknown := [pid for pid in requested if pid not in known]:
        raise ValueError(f"unknown plugin id(s): {', '.join(unknown)}")
    importers = (
        scan_plugin_importers(root, specs, plugin_ids=requested)
        if requested
        else ()
    )
    blocked = {imp.plugin_id for imp in importers}
    return SliceReport(
        targets=tuple(targets),
        domain_keys=domain_keys,
        field_refs=tuple(sorted(field_refs)),
        premises=tuple(sorted(premises)),
        effects=tuple(sorted(effects)),
        mirrored_premises=tuple(sorted(mirrored)),
        data_rows=_scan_csv_rows(
            root,
            premise_ids,
            behavior_effect_ids,
            second_effect_ids,
            second_behaviors,
        ),
        save_keys=tuple(sorted(save_keys)),
        importers=importers,
        toggle_ready={pid: pid not in blocked for pid in requested},
    )


def main(argv: Sequence[str] | None = None, root: Path = ROOT) -> int:
    """运行插件切片扫描器 CLI 并返回退出码。"""
    _ensure_repo_root()
    from tools.plugin_manifest_ast import discover_plugins
    from tools.plugin_slice_ast import FieldTarget

    parser = argparse.ArgumentParser(prog="plugin_slice_scan")
    parser.add_argument("targets", nargs="*")
    parser.add_argument("--plugin", action="append", default=[], dest="plugins")
    parser.add_argument("--root", type=Path, default=None)
    parser.add_argument("--all-plugins", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--check-sever", action="store_true")
    args = parser.parse_args(argv)
    scan_root = root if args.root is None else args.root.resolve()
    try:
        if not (args.targets or args.plugins or args.all_plugins):
            raise ValueError("need target, --plugin, or --all-plugins")
        targets: list[FieldTarget] = []
        for raw in args.targets:
            parts = raw.split(".")
            if len(parts) not in (1, 2) or not all(
                p.isidentifier() for p in parts
            ):
                raise ValueError(f"invalid slice target: {raw!r}")
            targets.append(
                FieldTarget(parts[0], parts[1] if len(parts) == 2 else None)
            )
        pids = list(args.plugins)
        if args.all_plugins:
            pids.extend(spec.plugin_id for spec in discover_plugins(scan_root))
        report = scan_slice(scan_root, tuple(targets), plugin_ids=pids)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    else:
        for key, value in asdict(report).items():
            if key != "toggle_ready" and value:
                print(f"{key} ({len(value)}):", *value, sep="\n  ")
        for pid, ready in sorted(report.toggle_ready.items()):
            print(f"{pid}: {'toggle_ready' if ready else 'blocked'}")
    return (
        1 if args.check_sever and not all(report.toggle_ready.values()) else 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
