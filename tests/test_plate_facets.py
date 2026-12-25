"""Contract and persistence tests for Pure-Facet Plate Taxonomy (ADR-0006)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from reference_studio.library import ReferenceLibrary


def _seed_library(tmp_path: Path) -> ReferenceLibrary:
    ref_root = tmp_path / "ref_media"
    ref_root.mkdir(parents=True, exist_ok=True)
    db_path = ref_root / "reference_library.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE shoot_plates (
            id TEXT PRIMARY KEY,
            shoot_key TEXT,
            act_group TEXT,
            visual_act TEXT,
            plate_file TEXT,
            sha256 TEXT
        )
        """
    )
    conn.execute(
        """
        INSERT INTO shoot_plates (id, shoot_key, act_group, visual_act, plate_file, sha256)
        VALUES (
            'p_001', 's_demo', 'oral', 'oral_penetration_penis',
            'shoots/s_demo/plates/001.jpg', 'abc123'
        )
        """
    )
    conn.commit()
    conn.close()

    lib = ReferenceLibrary(ref_root)
    lib.review_dir.mkdir(parents=True, exist_ok=True)
    plate_record = {
        "record_id": "p_001",
        "shoot_key": "s_demo",
        "act_group": "oral",
        "visual_act": "oral_penetration_penis",
        "paths": {"raw_rel": "shoots/s_demo/plates/001.jpg"},
        "sha256": "abc123",
    }
    (lib.review_dir / "act_depth_plates.jsonl").write_text(
        json.dumps(plate_record) + "\n", encoding="utf-8"
    )
    (lib.review_dir / "act_depth_albums.jsonl").write_text(
        json.dumps(
            {
                "shoot_key": "s_demo",
                "primary_act_group": "oral",
                "act_mix": {"oral": 1},
                "plate_count": 1,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return lib


def test_plate_facets_schema_and_roundtrip_without_act_group(tmp_path: Path) -> None:
    lib = _seed_library(tmp_path)

    # Save pure facets without setting any legacy corrected_act_group.
    res = lib.save_review_corrections(
        [
            {
                "record_id": "p_001",
                "cast_tier": "partner",
                "actions": ["blowjob", "handjob"],
                "pov": True,
            }
        ]
    )
    assert len(res) == 1
    saved = res[0]
    assert saved["corrected_act_group"] is None
    assert saved["cast_tier"] == "partner"
    assert saved["actions"] == ["blowjob", "handjob"]
    assert saved["pov"] is True

    # Reload via load_review_plates and verify SQLite columns + API payload.
    plates = lib.load_review_plates(shoot="s_demo")
    assert len(plates) == 1
    human = plates[0]["human"]
    assert human["cast_tier"] == "partner"
    assert human["actions"] == ["blowjob", "handjob"]
    assert human["pov"] is True


def test_plate_facets_rejects_invalid_values_and_clears_on_disposition(
    tmp_path: Path,
) -> None:
    lib = _seed_library(tmp_path)

    with pytest.raises(ValueError, match="cast_tier"):
        lib.save_review_corrections([{"record_id": "p_001", "cast_tier": "group"}])

    with pytest.raises(ValueError, match="actions"):
        lib.save_review_corrections([{"record_id": "p_001", "actions": ["not_a_real_action"]}])

    res = lib.save_review_corrections(
        [
            {
                "record_id": "p_001",
                "cast_tier": "solo",
                "actions": ["masturbation"],
                "pov": True,
                "disposition": "reject",
            }
        ]
    )
    assert len(res) == 1
    saved = res[0]
    assert saved["disposition"] == "reject"
    assert saved["cast_tier"] is None
    assert saved["actions"] == []
    assert saved["pov"] is False


def test_album_labeled_count_includes_facet_only_plate(tmp_path: Path) -> None:
    lib = _seed_library(tmp_path)
    lib.save_review_corrections([{"record_id": "p_001", "cast_tier": "solo"}])

    albums = lib.load_review_albums()
    assert len(albums) == 1
    assert albums[0]["corrected_act_mix"] == {}
    assert albums[0]["facet_only_labeled_count"] == 1


@pytest.mark.parametrize("bad", [{"actions": {}}, {"actions": [1]}, {"pov": "maybe"}])
def test_invalid_facet_data_is_rejected_consistently(tmp_path: Path, bad: dict) -> None:
    lib = _seed_library(tmp_path)
    with pytest.raises(ValueError):
        lib.save_review_correction({"record_id": "p_001", **bad})
    with pytest.raises(ValueError):
        lib.commit_depth_tag({"plate_id": "p_001", "plate_file": "a.jpg", **bad})


def test_machine_act_never_locks_and_omitted_facets_survive(tmp_path: Path) -> None:
    lib = _seed_library(tmp_path)
    tag = {"plate_id": "p_001", "plate_file": "shoots/s_demo/plates/001.jpg", "act_group": "oral"}
    with pytest.raises(ValueError, match="Human Act"):
        lib.commit_depth_tag({**tag, "review_status": "locked"})
    lib.commit_depth_tag({**tag, "actions": ["toy", "toy"], "pov": True, "cast_tier": "solo"})
    lib.commit_depth_tag(tag)
    plate = lib.load_review_plates()[0]
    assert plate["human"]["actions"] == ["toy"]
    assert plate["human"]["pov"] is True
    assert plate["human"]["corrected_act_group"] is None
    assert plate["training_act"] is None
    assert lib.load_review_albums()[0]["facet_only_labeled_count"] == 0
    lib.commit_depth_tag({**tag, "disposition": "archive"})
    assert lib.load_review_plates()[0]["human"]["actions"] == []


def test_legacy_partial_update_preserves_facets_and_rejection_clears_them(tmp_path: Path) -> None:
    lib = _seed_library(tmp_path)
    lib.commit_depth_tag(
        {
            "plate_id": "p_001",
            "plate_file": "shoots/s_demo/plates/001.jpg",
            "cast_tier": "partner",
            "actions": ["toy"],
            "pov": True,
        }
    )
    legacy = tmp_path / "legacy.jsonl"
    legacy.write_text('{"record_id":"p_001","notes":"checked"}\n', encoding="utf8")
    assert lib.import_legacy_corrections(legacy) == 1
    human = lib.load_review_plates()[0]["human"]
    assert human["cast_tier"] == "partner" and human["pov"] and human["actions"] == ["toy"]
    legacy.write_text('{"record_id":"p_001","disposition":"reject"}\n', encoding="utf8")
    assert lib.import_legacy_corrections(legacy) == 1
    human = lib.load_review_plates()[0]["human"]
    assert not human["cast_tier"] and not human["pov"] and not human["actions"]


def test_restart_cannot_replay_review_over_new_tagger_draft(tmp_path: Path) -> None:
    lib = _seed_library(tmp_path)
    lib.save_review_correction({"record_id": "p_001", "cast_tier": "partner"})
    lib.commit_depth_tag(
        {"plate_id": "p_001", "plate_file": "shoots/s_demo/plates/001.jpg", "cast_tier": "solo"}
    )
    reopened = ReferenceLibrary(lib.ref_lib_root)
    human = reopened.load_review_plates()[0]["human"]
    assert human["cast_tier"] == "solo"
    assert human["review_status"] == "draft"


def test_clearing_last_facet_keeps_review_notes(tmp_path: Path) -> None:
    lib = _seed_library(tmp_path)
    lib.save_review_correction({"record_id": "p_001", "cast_tier": "partner"})
    lib.save_review_correction({"record_id": "p_001", "cast_tier": None, "notes": "check"})
    assert lib.load_review_plates()[0]["human"]["notes"] == "check"
