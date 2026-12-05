"""Sub-second boundary & contract preflight for Chromatic_Reference_Studio.

Enforces locked write-side invariants without gating throwaway prototyping:
  1. files_encoding: no UTF-8 BOM or NUL/ESC control bytes in tracked source/docs.
  2. no_conflict_markers: no unresolved git merge conflict markers.
  3. canonical_acts_contract: CANONICAL_ACTS has 7 items and matches canonical_acts.json if present.
  4. no_comfyui_pack_leak: src/reference_studio/ stays 100% standalone (no ComfyUI imports/nodes).
  5. review_tables_protected: no DROP TABLE or unscoped DELETE FROM on human-review tables.
  6. loopback_and_path_guard: :8199 server retains is_loopback_remote + validate_relative_path.
  7. agents_cursorrules_sync: AGENTS.md and .cursorrules stay mirrored when both exist.
"""

from __future__ import annotations

import ast
import json
import os
import re
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
        "node_modules",
        "data",
        ".worktrees",
    }
)
_TEXT_SUFFIXES = frozenset(
    {".py", ".mjs", ".js", ".css", ".html", ".json", ".toml", ".yml", ".yaml", ".md"}
)
_CONFLICT_MARKER_RE = re.compile(r"^(?:<{7}\s|={7}$|>{7}\s)", re.MULTILINE)
_BANNED_COMFY_IMPORTS = frozenset({"comfy", "comfy_api", "folder_paths", "nodes"})
_BANNED_COMFY_SYMBOLS = frozenset(
    {
        "NODE_CLASS_MAPPINGS",
        "NODE_DISPLAY_NAME_MAPPINGS",
        "INPUT_TYPES",
        "comfy_entrypoint",
    }
)
_PROTECTED_REVIEW_TABLES = (
    "plate_depth_tags",
    "plate_metadata_audit",
    "archived_plates_log",
)
_DROP_REVIEW_TABLE_RE = re.compile(
    r"\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:plate_depth_tags|plate_metadata_audit|archived_plates_log)\b",
    re.IGNORECASE,
)
_DELETE_REVIEW_TABLE_RE = re.compile(
    r"\bDELETE\s+FROM\s+(plate_depth_tags|plate_metadata_audit|archived_plates_log)\b",
    re.IGNORECASE,
)


def _iter_repo_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        if any(part in _SKIP_DIRS or part.startswith(".venv") for part in rel_parts):
            continue
        out.append(path)
    return sorted(out)


def check_files_encoding(root: Path) -> list[str]:
    """Reject UTF-8 BOM and NUL/ESC control bytes in tracked text files."""
    errors: list[str] = []
    for path in _iter_repo_files(root):
        if path.suffix not in _TEXT_SUFFIXES:
            continue
        raw = path.read_bytes()
        rel = path.relative_to(root)
        if raw.startswith(b"\xef\xbb\xbf"):
            errors.append(f"{rel}: contains UTF-8 BOM")
        if b"\x00" in raw or b"\x1b" in raw:
            errors.append(f"{rel}: contains forbidden control byte (NUL or ESC)")
    return errors


def check_no_conflict_markers(root: Path) -> list[str]:
    """Reject unresolved git merge conflict markers in tracked text files."""
    errors: list[str] = []
    for path in _iter_repo_files(root):
        if path.suffix not in _TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if _CONFLICT_MARKER_RE.search(text):
            errors.append(f"{path.relative_to(root)}: unresolved merge conflict marker")
    return errors


def _extract_canonical_acts_tuple(acts_py: Path) -> tuple[str, ...] | None:
    tree = ast.parse(acts_py.read_text(encoding="utf-8"), filename=str(acts_py))
    for stmt in tree.body:
        target_name = None
        value = None
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            target_name = stmt.target.id
            value = stmt.value
        elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            if isinstance(stmt.targets[0], ast.Name):
                target_name = stmt.targets[0].id
                value = stmt.value
        if target_name == "CANONICAL_ACTS" and isinstance(value, (ast.Tuple, ast.List)):
            items: list[str] = []
            for elt in value.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    items.append(elt.value)
            return tuple(items)
    return None


def check_canonical_acts_contract(
    root: Path, *, ref_lib_root: Path | None = None
) -> list[str]:
    """Verify CANONICAL_ACTS has 7 entries and matches canonical_acts.json when available."""
    acts_py = root / "src" / "reference_studio" / "acts.py"
    if not acts_py.is_file():
        return ["src/reference_studio/acts.py is missing"]
    try:
        acts = _extract_canonical_acts_tuple(acts_py)
    except SyntaxError as exc:
        return [f"src/reference_studio/acts.py: SyntaxError: {exc}"]
    if not acts or len(acts) != 7:
        return [f"CANONICAL_ACTS must contain exactly 7 items, found {acts!r}"]

    if ref_lib_root is not None:
        lib_root = ref_lib_root
    else:
        env_root = os.environ.get("REFERENCE_LIBRARY_ROOT", "").strip()
        if env_root:
            lib_root = Path(env_root)
        else:
            anchor = root.resolve().anchor or "D:\\"
            lib_root = Path(anchor) / ".116_Ref_Media"

    contract_path = lib_root / "canonical_acts.json"
    if contract_path.is_file():
        try:
            payload = json.loads(contract_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return [f"{contract_path}: failed to parse JSON: {exc}"]
        raw = payload.get("canonical_acts") if isinstance(payload, dict) else None
        if not isinstance(raw, list) or tuple(raw) != acts:
            return [
                f"CANONICAL_ACTS {acts!r} diverged from {contract_path} {raw!r} (ADR-0002)"
            ]
    return []


def check_no_comfyui_pack_leak(root: Path) -> list[str]:
    """Ensure src/reference_studio/ stays standalone without ComfyUI runtime imports/nodes."""
    errors: list[str] = []
    pkg_dir = root / "src" / "reference_studio"
    if not pkg_dir.is_dir():
        return errors
    for py_path in sorted(pkg_dir.rglob("*.py")):
        if "__pycache__" in py_path.parts:
            continue
        rel = py_path.relative_to(root)
        try:
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        except SyntaxError as exc:
            errors.append(f"{rel}: SyntaxError: {exc}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top in _BANNED_COMFY_IMPORTS:
                        errors.append(
                            f"{rel}:{node.lineno} banned ComfyUI import {alias.name!r}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                if top in _BANNED_COMFY_IMPORTS:
                    errors.append(
                        f"{rel}:{node.lineno} banned ComfyUI import from {node.module!r}"
                    )
            elif (
                isinstance(node, ast.FunctionDef) and node.name in _BANNED_COMFY_SYMBOLS
            ):
                errors.append(f"{rel}:{node.lineno} banned ComfyUI symbol {node.name}")
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if (
                        isinstance(target, ast.Name)
                        and target.id in _BANNED_COMFY_SYMBOLS
                    ):
                        errors.append(
                            f"{rel}:{node.lineno} banned ComfyUI assign {target.id}"
                        )
    return errors


def _is_db_replace_call(node: ast.AST, source: str) -> bool:
    """Return True if node is os.replace(src, dst) targeting reference_library.db / a db_path."""
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "replace"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "os"
        and len(node.args) >= 2
    ):
        return False
    dst_src = (ast.get_source_segment(source, node.args[1]) or "").lower()
    return "reference_library" in dst_src or "db_path" in dst_src or ".db" in dst_src


def check_review_tables_protected(root: Path) -> list[str]:
    """Block DROP TABLE, unscoped DELETE FROM on review tables, and os.replace on ref DB."""
    errors: list[str] = []
    pkg_dir = root / "src" / "reference_studio"
    if not pkg_dir.is_dir():
        return errors
    for py_path in sorted(pkg_dir.rglob("*.py")):
        if "__pycache__" in py_path.parts:
            continue
        rel = py_path.relative_to(root)
        text = py_path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(text, filename=str(py_path))
        except SyntaxError as exc:
            errors.append(f"{rel}: SyntaxError: {exc}")
            continue

        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                sval = node.value
                if _DROP_REVIEW_TABLE_RE.search(sval):
                    errors.append(
                        f"{rel}:{node.lineno} forbidden DROP TABLE on protected human-review table"
                    )
                for match in _DELETE_REVIEW_TABLE_RE.finditer(sval):
                    tail = sval[match.end() :]
                    stmt_tail = tail.split(";", 1)[0]
                    if not re.search(r"\bWHERE\b", stmt_tail, re.IGNORECASE):
                        errors.append(
                            f"{rel}:{node.lineno} forbidden unscoped DELETE FROM "
                            f"{match.group(1)} (must scope with WHERE)"
                        )
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                seg = ast.get_source_segment(text, node) or ""
                if "reference_library.db" in seg:
                    for sub in ast.walk(node):
                        if _is_db_replace_call(sub, text):
                            errors.append(
                                f"{rel}:{sub.lineno} forbidden os.replace() on "
                                "reference_library.db (use in-place WAL transaction)"
                            )
    return errors


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def check_loopback_and_path_guard(root: Path) -> list[str]:
    """Ensure :8199 server.py actually calls is_loopback_remote and validate_relative_path."""
    server_py = root / "src" / "reference_studio" / "server.py"
    if not server_py.is_file():
        return []
    text = server_py.read_text(encoding="utf-8")
    try:
        tree = ast.parse(text, filename=str(server_py))
    except SyntaxError as exc:
        return [f"src/reference_studio/server.py: SyntaxError: {exc}"]
    called = {_call_name(n) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    errors: list[str] = []
    if "is_loopback_remote" not in called:
        errors.append(
            "src/reference_studio/server.py: missing call to is_loopback_remote()"
        )
    if "validate_relative_path" not in called:
        errors.append(
            "src/reference_studio/server.py: missing call to validate_relative_path()"
        )
    return errors


def check_agents_cursorrules_sync(root: Path) -> list[str]:
    """If .cursorrules exists alongside AGENTS.md, keep them byte-identical."""
    agents = root / "AGENTS.md"
    rules = root / ".cursorrules"
    if not rules.is_file():
        return []
    if not agents.is_file():
        return ["AGENTS.md is missing while .cursorrules exists"]
    a_txt = agents.read_text(encoding="utf-8").replace("\r\n", "\n")
    r_txt = rules.read_text(encoding="utf-8").replace("\r\n", "\n")
    if a_txt != r_txt:
        return ["AGENTS.md and .cursorrules diverged; keep them byte-identical"]
    return []


def run_all_checks(
    root: Path | None = None, *, ref_lib_root: Path | None = None
) -> dict[str, Any]:
    """Run all write-side boundary preflight checks and return a structured report."""
    target = (root or REPO_ROOT).resolve()
    checkers = {
        "files_encoding": check_files_encoding,
        "no_conflict_markers": check_no_conflict_markers,
        "canonical_acts_contract": lambda r: check_canonical_acts_contract(
            r, ref_lib_root=ref_lib_root
        ),
        "no_comfyui_pack_leak": check_no_comfyui_pack_leak,
        "review_tables_protected": check_review_tables_protected,
        "loopback_and_path_guard": check_loopback_and_path_guard,
        "agents_cursorrules_sync": check_agents_cursorrules_sync,
    }
    checks_out: dict[str, dict[str, Any]] = {}
    all_errors: list[str] = []
    for name, fn in checkers.items():
        errs = fn(target)
        checks_out[name] = {"ok": len(errs) == 0, "errors": errs}
        all_errors.extend(errs)
    return {
        "ok": len(all_errors) == 0,
        "root": str(target),
        "checks": checks_out,
        "errors": all_errors,
    }


def main() -> int:
    report = run_all_checks()
    for name, result in report["checks"].items():
        status = "PASS" if result["ok"] else "FAIL"
        print(f"[{status}] {name}")
        for err in result["errors"]:
            print(f"  - {err}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
