"""Tests for scripts/preflight.py write-side boundary & contract checks."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.preflight import run_all_checks  # noqa: E402


def _make_clean_fixture_repo(root: Path) -> Path:
    pkg = root / "src" / "reference_studio"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text('"""pkg"""\n', encoding="utf-8")
    (pkg / "acts.py").write_text(
        "CANONICAL_ACTS = (\n"
        '    "body_only", "solo", "oral", "hands_and_feet",\n'
        '    "one_site_penetration", "multi_insertion", "fluid_result",\n'
        ")\n",
        encoding="utf-8",
    )
    (pkg / "server.py").write_text(
        "def h(req, rel):\n"
        "    is_loopback_remote(req)\n"
        "    validate_relative_path(rel)\n",
        encoding="utf-8",
    )
    ref_lib = root / "_ref_lib"
    ref_lib.mkdir(exist_ok=True)
    (ref_lib / "canonical_acts.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "canonical_acts": [
                    "body_only",
                    "solo",
                    "oral",
                    "hands_and_feet",
                    "one_site_penetration",
                    "multi_insertion",
                    "fluid_result",
                ],
            }
        ),
        encoding="utf-8",
    )
    return ref_lib


def test_preflight_passes_on_repo() -> None:
    report = run_all_checks(REPO_ROOT)
    assert report["ok"] is True, report["errors"]


def test_preflight_catches_negative_fixtures(tmp_path: Path) -> None:
    ref_lib = _make_clean_fixture_repo(tmp_path)
    assert run_all_checks(tmp_path, ref_lib_root=ref_lib)["ok"] is True

    # 1. UTF-8 BOM
    bom_py = tmp_path / "src" / "reference_studio" / "bom.py"
    bom_py.write_bytes(b"\xef\xbb\xbfx = 1\n")
    assert run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"]["files_encoding"]["ok"] is False
    bom_py.unlink()

    # 2. Merge conflict markers
    conflict_md = tmp_path / "NOTES.md"
    conflict_md.write_text("<<<<<<< HEAD\na\n=======\nb\n>>>>>>> x\n", encoding="utf-8")
    assert (
        run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"]["no_conflict_markers"]["ok"]
        is False
    )
    conflict_md.unlink()

    # 3. Canonical acts drift vs canonical_acts.json
    (ref_lib / "canonical_acts.json").write_text(
        json.dumps({"canonical_acts": ["body_only", "selfie_pov"]}),
        encoding="utf-8",
    )
    assert (
        run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"]["canonical_acts_contract"]["ok"]
        is False
    )
    ref_lib = _make_clean_fixture_repo(tmp_path)

    # 4. ComfyUI pack leak
    leak_py = tmp_path / "src" / "reference_studio" / "leak.py"
    leak_py.write_text("import folder_paths\nNODE_CLASS_MAPPINGS = {}\n", encoding="utf-8")
    assert (
        run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"]["no_comfyui_pack_leak"]["ok"]
        is False
    )
    leak_py.unlink()

    # 5. Review table wipe (DROP TABLE, multiline unscoped DELETE FROM, os.replace on ref DB)
    wipe_py = tmp_path / "src" / "reference_studio" / "wipe.py"
    wipe_py.write_text('SQL = "DROP TABLE IF EXISTS plate_depth_tags"\n', encoding="utf-8")
    assert (
        run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"]["review_tables_protected"]["ok"]
        is False
    )
    wipe_py.write_text(
        'SQL = """\nDELETE FROM archived_plates_log\n"""\n',
        encoding="utf-8",
    )
    assert (
        run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"]["review_tables_protected"]["ok"]
        is False
    )
    wipe_py.write_text(
        "import os\ndef swap(tmp):\n    os.replace(tmp, 'reference_library.db')\n",
        encoding="utf-8",
    )
    assert (
        run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"]["review_tables_protected"]["ok"]
        is False
    )
    # Scoped WHERE delete is allowed
    wipe_py.write_text(
        'conn.execute("DELETE FROM plate_depth_tags WHERE plate_id = ?", (pid,))\n',
        encoding="utf-8",
    )
    assert (
        run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"]["review_tables_protected"]["ok"]
        is True
    )
    wipe_py.unlink()

    # 6. Loopback/path guard: comment-only or unused import MUST fail (actual call required)
    (tmp_path / "src" / "reference_studio" / "server.py").write_text(
        "# is_loopback_remote validate_relative_path\n"
        "from .path_guard import is_loopback_remote, validate_relative_path\n"
        "def h():\n    return None\n",
        encoding="utf-8",
    )
    assert (
        run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"]["loopback_and_path_guard"]["ok"]
        is False
    )
