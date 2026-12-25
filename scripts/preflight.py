"""Sub-second boundary & contract preflight for Chromatic_Reference_Studio.

Enforces locked write-side invariants without gating throwaway prototyping:
  1. files_encoding: no UTF-8 BOM or NUL/ESC control bytes in tracked source/docs.
  2. no_conflict_markers: no unresolved git merge conflict markers.
  3. canonical_acts_contract: CANONICAL_ACTS has 7 items and matches canonical_acts.json if present.
  4. no_comfyui_pack_leak: src/reference_studio/ stays 100% standalone (no ComfyUI imports/nodes).
  5. review_tables_protected: no DROP TABLE or unscoped DELETE FROM on human-review tables.
  6. loopback_and_path_guard: :8199 server retains is_loopback_remote + validate_relative_path.
  7. agents_cursorrules_sync: AGENTS.md and .cursorrules stay mirrored when both exist.
  8. plate_facets_contract: contracts/plate_facets.json is valid and synced to Ref_Media when present.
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
        ".scratch",
        "_per_Gemini",
        "_bmad",
        "_bmad-output",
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
_BANNED_COMFY_IMPORTS = frozenset(
    {"comfy", "comfy_api", "folder_paths", "nodes", "comfy_extras", "comfyui_controlnet_aux"}
)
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
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".venv")]
        out.extend(Path(current) / f for f in files if Path(f).suffix in _TEXT_SUFFIXES)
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


def _import_module_target(node: ast.Call) -> str | None:
    """Return the constant module name from importlib.import_module(...) calls."""
    func = node.func
    is_import_module = (isinstance(func, ast.Attribute) and func.attr == "import_module") or (
        isinstance(func, ast.Name) and func.id == "import_module"
    )
    if not is_import_module or not node.args:
        return None
    arg0 = node.args[0]
    if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
        return arg0.value
    return None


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
            elif isinstance(node, ast.Call):
                target = _import_module_target(node)
                if target is not None:
                    top = target.split(".", 1)[0]
                    if top in _BANNED_COMFY_IMPORTS:
                        errors.append(
                            f"{rel}:{node.lineno} banned ComfyUI import_module({target!r})"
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
            elif _is_db_replace_call(node, text):
                errors.append(
                    f"{rel}:{node.lineno} forbidden os.replace() on "
                    "reference_library.db or spatial_vault.db (use in-place WAL transaction)"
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


def _extract_frozenset_strings(py_file: Path, name: str) -> set[str] | None:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            tgt = stmt.targets[0]
            if isinstance(tgt, ast.Name) and tgt.id == name:
                val = stmt.value
                if (
                    isinstance(val, ast.Call)
                    and isinstance(val.func, ast.Name)
                    and val.func.id == "frozenset"
                    and len(val.args) == 1
                    and isinstance(val.args[0], (ast.Set, ast.List, ast.Tuple))
                ):
                    out: set[str] = set()
                    for elt in val.args[0].elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            out.add(elt.value)
                    return out
    return None


def check_plate_facets_contract(
    root: Path, *, ref_lib_root: Path | None = None
) -> list[str]:
    """Verify contracts/plate_facets.json structure, library fallback parity, and Ref_Media sync."""
    contract_path = root / "contracts" / "plate_facets.json"
    if not contract_path.is_file():
        return ["contracts/plate_facets.json is missing"]
    try:
        payload = json.loads(contract_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"contracts/plate_facets.json: invalid JSON ({exc})"]

    errors: list[str] = []
    facets = payload.get("facets") if isinstance(payload, dict) else None
    required_facets = {"cast", "actions", "anatomy_fluid", "camera_pose", "scene_style"}
    cast_keys: set[str] = set()
    valid_actions: set[str] = set()
    if not isinstance(facets, dict) or any(
        not isinstance(facets.get(key), dict) for key in required_facets
    ):
        errors.append(
            "contracts/plate_facets.json: facets must contain "
            "{cast, actions, anatomy_fluid, camera_pose, scene_style}"
        )
    else:
        cast_vals = (facets.get("cast") or {}).get("values")
        if not isinstance(cast_vals, dict) or set(cast_vals.keys()) != {
            "solo",
            "partner",
            "multi",
        }:
            errors.append(
                "contracts/plate_facets.json: facets.cast.values must be {solo, partner, multi}"
            )
        else:
            cast_keys = set(cast_vals.keys())
        actions_vals = (facets.get("actions") or {}).get("values")
        if (
            not isinstance(actions_vals, list)
            or not actions_vals
            or any(not isinstance(a, str) or not a.strip() for a in actions_vals)
            or len(set(actions_vals)) != len(actions_vals)
        ):
            errors.append("contracts/plate_facets.json: facets.actions.values must be a non-empty list")
        else:
            valid_actions = set(actions_vals)
            mig = payload.get("legacy_visual_act_migration")
            if not isinstance(mig, dict):
                errors.append("legacy_visual_act_migration must be an object")
            else:
                for legacy_key, mapped in mig.items():
                    if not isinstance(mapped, list) or any(
                        not isinstance(t, str) or t not in valid_actions for t in mapped
                    ):
                        errors.append(
                            f"contracts/plate_facets.json: legacy_visual_act_migration[{legacy_key!r}] contains unknown action tag"
                        )

    library_py = root / "src" / "reference_studio" / "library.py"
    if library_py.is_file() and cast_keys and valid_actions:
        try:
            lib_cast = _extract_frozenset_strings(library_py, "_DEFAULT_CAST_TIERS")
            lib_actions = _extract_frozenset_strings(library_py, "_DEFAULT_ACTION_TAGS")
        except SyntaxError as exc:
            return [f"src/reference_studio/library.py: {exc}"]
        if lib_cast != cast_keys:
            errors.append(
                "src/reference_studio/library.py: _DEFAULT_CAST_TIERS diverged from contracts/plate_facets.json"
            )
        if lib_actions != valid_actions:
            errors.append(
                "src/reference_studio/library.py: _DEFAULT_ACTION_TAGS diverged from contracts/plate_facets.json"
            )

    lib_root = ref_lib_root or (
        Path(os.environ["REFERENCE_LIBRARY_ROOT"])
        if os.environ.get("REFERENCE_LIBRARY_ROOT")
        else Path(root.resolve().anchor) / ".116_Ref_Media"
    )
    live_path = lib_root / "plate_facets.json"
    if live_path.is_file():
        try:
            live_payload = json.loads(live_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"{live_path}: invalid JSON ({exc})")
        else:
            if live_payload != payload:
                errors.append(f"contracts/plate_facets.json diverged from {live_path}")
    return errors


def check_spatial_vault_contract(root: Path) -> list[str]:
    """Verify spatial_vault uses single-sourced CANONICAL_ACTS and WAL mode (ADR-0007)."""
    schema_py = root / "src" / "reference_studio" / "spatial_vault" / "schema.py"
    if not schema_py.is_file():
        return []
    errors: list[str] = []
    text = schema_py.read_text(encoding="utf-8")
    if "from reference_studio.acts import CANONICAL_ACTS" not in text:
        errors.append(
            "src/reference_studio/spatial_vault/schema.py: must import CANONICAL_ACTS from reference_studio.acts"
        )
    if "PRAGMA journal_mode = WAL" not in text:
        errors.append(
            "src/reference_studio/spatial_vault/schema.py: must enable PRAGMA journal_mode = WAL"
        )
    if "PRAGMA foreign_keys = ON" not in text:
        errors.append(
            "src/reference_studio/spatial_vault/schema.py: must enable PRAGMA foreign_keys = ON"
        )
    return errors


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
        "plate_facets_contract": lambda r: check_plate_facets_contract(
            r, ref_lib_root=ref_lib_root
        ),
        "spatial_vault_contract": check_spatial_vault_contract,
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
