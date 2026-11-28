"""Tests for ReferenceLibrary deep module and unified :8199 review routes."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

from reference_studio.acts import CANONICAL_ACTS
from reference_studio.library import ReferenceLibrary
from reference_studio.server import SECONDARY_ACT_OPTIONS, WEB_DIR, create_app


def _seed_library(tmp_path: Path) -> ReferenceLibrary:
    ref_lib = tmp_path / "ref_lib"
    review_dir = ref_lib / "prototypes" / "act_depth_review"
    cov_dir = ref_lib / "prototypes" / "profile_coverage"
    review_dir.mkdir(parents=True)
    cov_dir.mkdir(parents=True)

    img_path = ref_lib / "shoots" / "s_alpha" / "plates" / "001.jpg"
    img_path.parent.mkdir(parents=True)
    Image.new("RGB", (64, 64), (160, 80, 90)).save(img_path, format="JPEG")

    (review_dir / "act_depth_albums.jsonl").write_text(
        json.dumps({"shoot_key": "s_alpha", "plate_count": 1, "primary_act_group": "oral"})
        + "\n",
        encoding="utf-8",
    )
    (review_dir / "act_depth_plates.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "record_id": "shoot:s_alpha:001.jpg",
                        "shoot_key": "s_alpha",
                        "act_group": "oral",
                        "visual_act": "blowjob",
                        "paths": {"raw_rel": "shoots/s_alpha/plates/001.jpg"},
                        "flags": ["missing_depth"],
                        "tags": ["pov"],
                        "confidence_tier": "verified_cpu",
                        "written_by": "builder",
                    }
                ),
                json.dumps(
                    {
                        "record_id": "shoot:s_alpha:002.jpg",
                        "shoot_key": "s_alpha",
                        "act_group": "fluid_result",
                        "paths": {"raw_rel": "shoots/s_alpha/plates/002.jpg"},
                        "flags": [],
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (review_dir / "act_depth_corrections.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "record_id": "shoot:s_alpha:001.jpg",
                        "corrected_act_group": "one_site_penetration",
                        "insertion_depth": "4",
                        "fluid_presence": "visible",
                        "notes": "legacy import",
                    }
                ),
                json.dumps(
                    {
                        "record_id": "shoot:s_alpha:002.jpg",
                        "corrected_act_group": "oral",
                        "notes": "should not overwrite locked",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    db_path = ref_lib / "reference_library.db"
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
            body_view TEXT NOT NULL DEFAULT '',
            framing TEXT NOT NULL DEFAULT '',
            expression TEXT NOT NULL DEFAULT '',
            setting TEXT NOT NULL DEFAULT '',
            styling TEXT NOT NULL DEFAULT '',
            plate_file TEXT NOT NULL,
            pose_file TEXT NOT NULL DEFAULT '',
            depth_file TEXT NOT NULL DEFAULT '',
            outline_file TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL,
            source_profile TEXT NOT NULL DEFAULT '',
            prompt_fragment TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE shoots (
            album_id INTEGER PRIMARY KEY,
            shoot_key TEXT NOT NULL,
            lanes_json TEXT NOT NULL DEFAULT '[]'
        );
        CREATE TABLE shoot_plates (
            id TEXT PRIMARY KEY,
            canonical_slug TEXT NOT NULL,
            album_id INTEGER NOT NULL,
            shoot_key TEXT NOT NULL,
            act_group TEXT NOT NULL,
            visual_act TEXT NOT NULL DEFAULT '',
            plate_file TEXT NOT NULL UNIQUE,
            pose_file TEXT NOT NULL DEFAULT '',
            depth_file TEXT NOT NULL DEFAULT '',
            outline_file TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL,
            atlas_profile TEXT NOT NULL DEFAULT ''
        );
        """
    )
    conn.execute("INSERT INTO act_groups VALUES ('oral', 3, 5)")
    conn.execute("INSERT INTO shoots VALUES (1, 's_alpha', '[\"oral\"]')")
    conn.execute(
        "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "shoot:s_alpha:001.jpg",
            "s_alpha_001",
            1,
            "s_alpha",
            "oral",
            "blowjob",
            "shoots/s_alpha/plates/001.jpg",
            "",
            "",
            "",
            "abc12345deadbeef",
            "kayden_kross",
        ),
    )
    conn.commit()
    conn.close()

    lib = ReferenceLibrary(ref_lib_root=ref_lib, db_path=db_path)
    lib.ensure_schema()
    with lib.connect() as c:
        c.execute(
            """
            INSERT INTO plate_depth_tags (
                plate_id, source_table, sha256, plate_file, act_group,
                review_status, written_by, source_evidence, confidence_tier,
                supersedes_id, updated_at
            ) VALUES (?, 'shoot_plates', 'def', 'shoots/s_alpha/plates/002.jpg',
                      'fluid_result', 'locked', 'human_tagger', 'orig', 'locked_human',
                      'orig', '2026-11-28')
            """,
            ("shoot:s_alpha:002.jpg",),
        )
        c.commit()
    return lib


def _project_catalog_wal_inline(
    ref_lib_root: Path,
    items: list[dict[str, Any]],
) -> None:
    """In-place WAL projection matching `organize.write_reference_library_db`."""
    try:
        from reference_studio.organize import write_reference_library_db
    except ImportError:
        write_reference_library_db = None

    if write_reference_library_db is not None:
        write_reference_library_db(ref_lib_root, items, {})
        return

    db_path = ref_lib_root / "reference_library.db"
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM plates")
        conn.execute("DELETE FROM shoot_plates")
        conn.execute("DELETE FROM shoots")
        conn.execute("DELETE FROM act_groups")
        for act_group in CANONICAL_ACTS:
            conn.execute(
                "INSERT INTO act_groups (act_group, target_min, target_max) VALUES (?, 3, 5)",
                (act_group,),
            )
        for item in items:
            conn.execute(
                """
                INSERT INTO plates (
                    id, canonical_slug, act_group, plate_file, sha256
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    item["id"],
                    item["canonical_slug"],
                    item["act"],
                    item["file"],
                    item["sha256"],
                ),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def test_import_promote_and_export_round_trip(tmp_path: Path) -> None:
    lib = _seed_library(tmp_path)

    imported = lib.import_legacy_corrections()
    assert imported == 1  # 001 imported; 002 was already locked

    plates = lib.load_review_plates(shoot="s_alpha")
    by_id = {p["record_id"]: p for p in plates}
    assert by_id["shoot:s_alpha:001.jpg"]["human"]["corrected_act_group"] == "one_site_penetration"
    assert by_id["shoot:s_alpha:001.jpg"]["human"]["insertion_depth"] == 4
    assert by_id["shoot:s_alpha:002.jpg"]["human"]["corrected_act_group"] == "fluid_result"

    promo1 = lib.promote_to_anchor("shoot:s_alpha:001.jpg")
    assert promo1["promoted"] is True
    assert promo1["already_exists"] is False
    promo2 = lib.promote_to_anchor("shoot:s_alpha:001.jpg")
    assert promo2["promoted"] is False
    assert promo2["already_exists"] is True
    assert promo2["anchor_id"] == promo1["anchor_id"]

    export_path = tmp_path / "exported.jsonl"
    dumped = lib.export_reviews_jsonl(export_path)
    assert len(dumped) == 2
    assert export_path.is_file()


@pytest.mark.asyncio
async def test_unified_server_routes(tmp_path: Path) -> None:
    lib = _seed_library(tmp_path)
    app = create_app(db_path=lib.db_path, ref_lib_root=lib.ref_lib_root)

    async with TestClient(TestServer(app)) as client:
        cov_expected = 200 if (WEB_DIR / "profile_coverage.html").is_file() else 404
        rev_expected = 200 if (WEB_DIR / "act_depth_review.html").is_file() else 404
        assert (await client.get("/coverage")).status == cov_expected
        assert (await client.get("/review")).status == rev_expected

        cov_resp = await client.get("/api/coverage?refresh=1")
        assert cov_resp.status == 200
        assert isinstance((await cov_resp.json())["profiles"], list)

        alb_resp = await client.get("/api/albums")
        assert alb_resp.status == 200
        assert (await alb_resp.json())["albums"][0]["shoot_key"] == "s_alpha"

        rev_resp = await client.get("/api/review/plates?shoot=s_alpha")
        assert rev_resp.status == 200
        assert (await rev_resp.json())["total"] == 2

        media_resp = await client.get("/media?rel=shoots/s_alpha/plates/001.jpg")
        assert media_resp.status == 200

        corr_resp = await client.post(
            "/api/corrections",
            json={
                "corrections": [
                    {
                        "record_id": "shoot:s_alpha:001.jpg",
                        "corrected_act_group": "oral",
                        "insertion_depth": "2",
                        "fluid_presence": "none",
                        "corrected_tags": ["closeup"],
                    }
                ]
            },
        )
        assert corr_resp.status == 200
        saved = (await corr_resp.json())["saved"][0]
        assert saved["insertion_depth"] == 2
        assert saved["confidence_tier"] == "locked_human"

        prom_resp = await client.post(
            "/api/promote-anchor",
            json={"plate_id": "shoot:s_alpha:001.jpg", "source_table": "shoot_plates"},
        )
        assert prom_resp.status == 200
        assert (await prom_resp.json())["promoted"] is True


def test_wal_projection_preserves_locked_tags_and_archive_log(tmp_path: Path) -> None:
    """In-place WAL projection preserves review/archive tables and 7-act purity."""
    lib = _seed_library(tmp_path)
    with lib.connect() as conn:
        conn.execute(
            """
            INSERT INTO archived_plates_log (
                plate_id, source_table, sha256, reason,
                original_rel_path, archived_rel_path,
                row_json, manifest_path, archived_at
            ) VALUES (
                'arch:1', 'shoot_plates', 'deadbeef', 'low_sharpness',
                'shoots/s_alpha/plates/999.jpg', 'archive/t/999.jpg',
                '{}', 'archive/t/archive_manifest.json', '2026-11-28'
            )
            """
        )
        conn.commit()

    items = [
        {
            "id": "oral__curated__001",
            "canonical_slug": "oral__curated__001",
            "act": "oral",
            "file": "shoots/s_alpha/plates/001.jpg",
            "sha256": "abc12345deadbeef",
            "axes": {"act_group": "oral"},
            "tags": [],
        }
    ]
    _project_catalog_wal_inline(lib.ref_lib_root, items)

    with lib.connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        groups = [
            r[0] for r in conn.execute("SELECT act_group FROM act_groups ORDER BY act_group")
        ]
        assert set(groups) == set(CANONICAL_ACTS)
        assert "selfie_pov" not in groups
        assert (
            conn.execute("SELECT COUNT(*) FROM plate_depth_tags WHERE review_status='locked'")
            .fetchone()[0]
            == 1
        )
        assert conn.execute("SELECT COUNT(*) FROM archived_plates_log").fetchone()[0] == 1


def test_promote_anchor_resolves_sha_maps_and_7_act_options(tmp_path: Path) -> None:
    """Promoted anchors resolve maps by SHA-256 and secondary options stay 7-act."""
    assert SECONDARY_ACT_OPTIONS == CANONICAL_ACTS
    assert "selfie_pov" not in SECONDARY_ACT_OPTIONS

    lib = _seed_library(tmp_path)
    with lib.connect() as conn:
        conn.execute(
            "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "shoot:s_alpha:001_copy.jpg",
                "s_alpha_001_copy",
                1,
                "s_alpha",
                "oral",
                "blowjob",
                "shoots/s_alpha/plates/001_copy.jpg",
                "maps/pose_sha.png",
                "maps/depth_sha.png",
                "maps/outline_sha.png",
                "abc12345deadbeef",
                "kayden_kross",
            ),
        )
        conn.commit()

    lib.commit_reviews(
        [
            {
                "record_id": "shoot:s_alpha:001.jpg",
                "corrected_act_group": "oral",
                "insertion_depth": 2,
                "fluid_presence": "none",
            }
        ]
    )
    promo = lib.promote_to_anchor("shoot:s_alpha:001.jpg")
    assert promo["promoted"] is True
    with lib.connect() as conn:
        row = conn.execute(
            "SELECT pose_file, depth_file, outline_file FROM plates WHERE id = ?",
            (promo["anchor_id"],),
        ).fetchone()
    assert tuple(row) == ("maps/pose_sha.png", "maps/depth_sha.png", "maps/outline_sha.png")
