"""Tests for reference_studio.archive."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from PIL import Image

from reference_studio.archive import (
    archive_triage_rejects,
    cli_main,
    restore_from_manifest,
)
from reference_studio.library import ReferenceLibrary


def _make_img(path: Path, color: tuple[int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), color).save(path, format="JPEG")


def _seed_test_library(root: Path) -> Path:
    db_path = root / "reference_library.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE act_groups (
            act_group TEXT PRIMARY KEY,
            target_min INTEGER NOT NULL,
            target_max INTEGER NOT NULL
        );
        CREATE TABLE plates (
            id TEXT PRIMARY KEY,
            canonical_slug TEXT UNIQUE NOT NULL,
            act_group TEXT NOT NULL,
            visual_act TEXT NOT NULL DEFAULT '',
            plate_file TEXT NOT NULL,
            pose_file TEXT NOT NULL DEFAULT '',
            depth_file TEXT NOT NULL DEFAULT '',
            outline_file TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL,
            source_profile TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE plate_tags (
            plate_id TEXT NOT NULL,
            tag TEXT NOT NULL,
            PRIMARY KEY (plate_id, tag)
        );
        CREATE TABLE shoots (
            album_id INTEGER PRIMARY KEY,
            shoot_key TEXT NOT NULL,
            plates_on_disk INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE shoot_plates (
            id TEXT PRIMARY KEY,
            canonical_slug TEXT NOT NULL,
            album_id INTEGER NOT NULL,
            shoot_key TEXT NOT NULL,
            act_group TEXT NOT NULL,
            plate_file TEXT NOT NULL UNIQUE,
            pose_file TEXT NOT NULL DEFAULT '',
            depth_file TEXT NOT NULL DEFAULT '',
            outline_file TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL
        );
        CREATE TABLE plate_depth_tags (
            plate_id TEXT PRIMARY KEY,
            source_table TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            plate_file TEXT NOT NULL,
            review_status TEXT NOT NULL DEFAULT 'draft',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE plate_metadata_audit (
            plate_id TEXT PRIMARY KEY,
            source_table TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            primary_act_group TEXT,
            cpu_triage_flag TEXT DEFAULT 'keep',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        """
    )

    _make_img(root / "shoots/s1/plates/001.jpg", (200, 10, 10))
    _make_img(root / "shoots/s1/plates/002_dup.jpg", (200, 10, 10))
    _make_img(root / "shoots/s1/plates/003_blur.jpg", (120, 120, 120))
    _make_img(root / "shoots/s1/plates/004_locked.jpg", (80, 80, 80))
    _make_img(root / "catalog/acts/oral/cat_blur.jpg", (110, 110, 110))
    _make_img(root / "maps/shared_depth.png", (50, 50, 50))
    _make_img(root / "maps/blur_depth.png", (20, 20, 20))

    conn.execute("INSERT INTO act_groups VALUES ('oral', 3, 5)")
    conn.execute("INSERT INTO shoots VALUES (101, 's1', 4)")

    conn.executemany(
        "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "sp_keep",
                "s1_001",
                101,
                "s1",
                "oral",
                "shoots/s1/plates/001.jpg",
                "",
                "maps/shared_depth.png",
                "",
                "sha_keep",
            ),
            (
                "sp_dup",
                "s1_002",
                101,
                "s1",
                "oral",
                "shoots/s1/plates/002_dup.jpg",
                "",
                "maps/shared_depth.png",
                "",
                "sha_dup",
            ),
            (
                "sp_blur",
                "s1_003",
                101,
                "s1",
                "oral",
                "shoots/s1/plates/003_blur.jpg",
                "",
                "maps/blur_depth.png",
                "",
                "sha_blur",
            ),
            (
                "sp_locked",
                "s1_004",
                101,
                "s1",
                "oral",
                "shoots/s1/plates/004_locked.jpg",
                "",
                "",
                "",
                "sha_locked",
            ),
        ],
    )
    # catalog plate linked to same blur sha
    conn.execute(
        "INSERT INTO plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "cat_blur",
            "oral_blur",
            "oral",
            "blowjob",
            "catalog/acts/oral/cat_blur.jpg",
            "",
            "maps/blur_depth.png",
            "",
            "sha_blur",
            "clara_g",
        ),
    )
    conn.execute("INSERT INTO plate_tags VALUES ('cat_blur', 'close_up')")
    conn.execute(
        "INSERT INTO plate_depth_tags VALUES (?, ?, ?, ?, ?, ?)",
        (
            "sp_locked",
            "shoot_plates",
            "sha_locked",
            "shoots/s1/plates/004_locked.jpg",
            "locked",
            "2026-11-28",
        ),
    )

    conn.executemany(
        "INSERT INTO plate_metadata_audit VALUES (?, ?, ?, 'oral', ?, '2026-11-28')",
        [
            ("sp_keep", "shoot_plates", "sha_keep", "keep"),
            ("sp_dup", "shoot_plates", "sha_dup", "near_dup_burst"),
            ("sp_blur", "shoot_plates", "sha_blur", "low_sharpness"),
            ("sp_locked", "shoot_plates", "sha_locked", "low_sharpness"),
            ("cat_blur", "plates", "sha_blur", "low_sharpness"),
        ],
    )
    conn.commit()
    conn.close()
    return db_path


def test_dry_run_and_apply_and_restore_round_trip(tmp_path: Path) -> None:
    db_path = _seed_test_library(tmp_path)

    # 1. Dry-run touches nothing
    dry = archive_triage_rejects(
        ref_lib_root=tmp_path, db_path=db_path, apply=False, archive_tag="test_batch"
    )
    assert dry["applied"] is False
    assert dry["candidate_rows"] == 3  # sp_dup, sp_blur, cat_blur (sp_locked skipped)
    assert dry["unique_sha_count"] == 2
    assert dry["skipped_locked_count"] == 1
    assert dry["by_reason"] == {"low_sharpness": 2, "near_dup_burst": 1}
    assert (tmp_path / "shoots/s1/plates/002_dup.jpg").is_file()
    assert not (tmp_path / "archive/test_batch/archive_manifest.json").exists()

    # 2. Apply archives files + unshared sidecars, keeps shared sidecar & locked row
    applied = archive_triage_rejects(
        ref_lib_root=tmp_path, db_path=db_path, apply=True, archive_tag="test_batch"
    )
    assert applied["applied"] is True
    assert applied["files_moved"] == 3
    assert applied["sidecars_moved"] == 1  # maps/blur_depth.png moved once
    assert applied["sidecars_preserved_shared"] == 1  # maps/shared_depth.png kept for sp_keep

    assert (tmp_path / "maps/shared_depth.png").is_file()
    assert not (tmp_path / "maps/blur_depth.png").exists()
    assert (tmp_path / "archive/test_batch/low_sharpness/maps/blur_depth.png").is_file()
    assert not (tmp_path / "shoots/s1/plates/002_dup.jpg").exists()
    assert (
        tmp_path / "archive/test_batch/near_dup_burst/shoots/s1/plates/002_dup.jpg"
    ).is_file()
    assert (tmp_path / "shoots/s1/plates/004_locked.jpg").is_file()

    manifest_file = Path(applied["manifest_path"])
    assert manifest_file.is_file()
    manifest_data = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert manifest_data["candidate_rows"] == 3

    lib = ReferenceLibrary(ref_lib_root=tmp_path, db_path=db_path)
    with lib.connect() as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM shoot_plates").fetchone()[0] == 2
        )  # sp_keep + sp_locked
        assert conn.execute("SELECT COUNT(*) FROM plates").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM plate_tags").fetchone()[0] == 0
        assert (
            conn.execute("SELECT plates_on_disk FROM shoots WHERE album_id=101").fetchone()[0] == 2
        )
        assert conn.execute("SELECT COUNT(*) FROM archived_plates_log").fetchone()[0] == 3
        flags = dict(
            conn.execute("SELECT plate_id, cpu_triage_flag FROM plate_metadata_audit").fetchall()
        )
        assert flags["sp_dup"] == "archived_near_dup_burst"
        assert flags["cat_blur"] == "archived_low_sharpness"
        assert flags["sp_locked"] == "low_sharpness"

    # 3. Restore brings every file, row, tag, and triage flag cleanly back
    restored = restore_from_manifest(manifest_file, ref_lib_root=tmp_path, db_path=db_path)
    assert restored["rows_restored"] == 3
    assert restored["files_restored"] == 3
    assert restored["sidecars_restored"] == 1
    assert (tmp_path / "shoots/s1/plates/002_dup.jpg").is_file()
    assert (tmp_path / "catalog/acts/oral/cat_blur.jpg").is_file()
    assert (tmp_path / "maps/blur_depth.png").is_file()

    with lib.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM shoot_plates").fetchone()[0] == 4
        assert conn.execute("SELECT COUNT(*) FROM plates").fetchone()[0] == 1
        assert (
            conn.execute("SELECT tag FROM plate_tags WHERE plate_id='cat_blur'").fetchone()[0]
            == "close_up"
        )
        assert (
            conn.execute("SELECT plates_on_disk FROM shoots WHERE album_id=101").fetchone()[0] == 4
        )
        assert conn.execute("SELECT COUNT(*) FROM archived_plates_log").fetchone()[0] == 0
        flags_after = dict(
            conn.execute("SELECT plate_id, cpu_triage_flag FROM plate_metadata_audit").fetchall()
        )
        assert flags_after["sp_dup"] == "near_dup_burst"
        assert flags_after["cat_blur"] == "low_sharpness"


def test_archive_cli_main_dry_run_apply_and_restore(tmp_path: Path) -> None:
    db_path = _seed_test_library(tmp_path)

    assert (
        cli_main(
            [
                "--ref-lib",
                str(tmp_path),
                "--db",
                str(db_path),
                "--tag",
                "cli_batch",
            ]
        )
        == 0
    )
    manifest_file = tmp_path / "archive" / "cli_batch" / "archive_manifest.json"
    assert not manifest_file.exists()

    assert (
        cli_main(
            [
                "--ref-lib",
                str(tmp_path),
                "--db",
                str(db_path),
                "--tag",
                "cli_batch",
                "--apply",
            ]
        )
        == 0
    )
    assert manifest_file.is_file()
    assert not (tmp_path / "shoots/s1/plates/002_dup.jpg").exists()

    assert (
        cli_main(
            [
                "--ref-lib",
                str(tmp_path),
                "--db",
                str(db_path),
                "--restore",
                str(manifest_file),
            ]
        )
        == 0
    )
    assert (tmp_path / "shoots/s1/plates/002_dup.jpg").is_file()
