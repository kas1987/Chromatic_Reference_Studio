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
    (root / "contracts").mkdir(exist_ok=True)
    contract = REPO_ROOT / "contracts" / "plate_facets.json"
    (root / "contracts" / contract.name).write_bytes(contract.read_bytes())
    return ref_lib


def test_preflight_passes_on_repo(tmp_path: Path) -> None:
    report = run_all_checks(REPO_ROOT, ref_lib_root=tmp_path)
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
    leak_py.write_text(
        'import importlib\nimportlib.import_module("comfy_extras.nodes_depth_anything_3")\n',
        encoding="utf-8",
    )
    assert (
        run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"]["no_comfyui_pack_leak"]["ok"]
        is False
    )
    leak_py.write_text(
        'from importlib import import_module\nimport_module("folder_paths")\n',
        encoding="utf-8",
    )
    assert (
        run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"]["no_comfyui_pack_leak"]["ok"]
        is False
    )
    leak_py.write_text(
        'import importlib\nimportlib.import_module("comfyui_controlnet_aux")\n',
        encoding="utf-8",
    )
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


def test_preflight_plate_facets_contract_negative_cases(tmp_path: Path) -> None:
    contracts_dir = tmp_path / "contracts"
    contracts_dir.mkdir(parents=True)
    ref_lib = tmp_path / "ref_lib"
    ref_lib.mkdir()

    valid = {
        "facets": {
            "cast": {"values": {"solo": "1", "partner": "2", "multi": "3+"}},
            "actions": {"values": ["blowjob", "handjob"]},
            "anatomy_fluid": {},
            "camera_pose": {},
            "scene_style": {},
        },
        "legacy_visual_act_migration": {"oral_penetration_penis": ["blowjob"]},
    }
    (contracts_dir / "plate_facets.json").write_text(json.dumps(valid), encoding="utf-8")
    (ref_lib / "plate_facets.json").write_text(json.dumps(valid), encoding="utf-8")
    assert run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"]["plate_facets_contract"]["ok"]

    # 1. Invalid cast_tiers
    bad_cast = json.loads(json.dumps(valid))
    bad_cast["facets"]["cast"]["values"] = {"solo": "1"}
    (contracts_dir / "plate_facets.json").write_text(json.dumps(bad_cast), encoding="utf-8")
    assert (
        not run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"][
            "plate_facets_contract"
        ]["ok"]
    )

    # 2. Unknown legacy migration action tag
    bad_mig = json.loads(json.dumps(valid))
    bad_mig["legacy_visual_act_migration"]["oral_penetration_penis"] = ["not_valid"]
    (contracts_dir / "plate_facets.json").write_text(json.dumps(bad_mig), encoding="utf-8")
    assert (
        not run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"][
            "plate_facets_contract"
        ]["ok"]
    )

    # 3. Ref_Media divergence
    (contracts_dir / "plate_facets.json").write_text(json.dumps(valid), encoding="utf-8")
    (ref_lib / "plate_facets.json").write_text(json.dumps(bad_cast), encoding="utf-8")
    assert (
        not run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"][
            "plate_facets_contract"
        ]["ok"]
    )

    # 4. library.py fallback drift
    (ref_lib / "plate_facets.json").write_text(json.dumps(valid), encoding="utf-8")
    lib_dir = tmp_path / "src" / "reference_studio"
    lib_dir.mkdir(parents=True)
    (lib_dir / "library.py").write_text(
        '_DEFAULT_CAST_TIERS = frozenset({"solo", "partner", "multi"})\n'
        '_DEFAULT_ACTION_TAGS = frozenset({"blowjob"})\n',
        encoding="utf-8",
    )
    assert (
        not run_all_checks(tmp_path, ref_lib_root=ref_lib)["checks"][
            "plate_facets_contract"
        ]["ok"]
    )


def test_missing_and_malformed_facets_are_reported(tmp_path: Path) -> None:
    from scripts.preflight import check_plate_facets_contract

    fixture = tmp_path / "contracts" / "plate_facets.json"
    fixture.parent.mkdir()
    assert check_plate_facets_contract(tmp_path, ref_lib_root=tmp_path)
    valid = json.loads((REPO_ROOT / "contracts" / fixture.name).read_text(encoding="utf8"))
    valid["facets"]["actions"]["values"] = [{}]
    for bad in ([], {"facets": {"actions": 42}}, valid):
        fixture.write_text(json.dumps(bad), encoding="utf8")
        assert check_plate_facets_contract(tmp_path, ref_lib_root=tmp_path)


def test_adr_index_matches_decisions() -> None:
    import re

    directory = REPO_ROOT / "docs" / "adr"
    index = (directory / "README.md").read_text(encoding="utf-8")
    links = re.findall(r"\]\((\d{4}-[^)]+\.md)\)", index)
    assert sorted(links) == sorted(p.name for p in directory.glob("[0-9][0-9][0-9][0-9]-*.md"))
