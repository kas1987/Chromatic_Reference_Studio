"""Integration tests for Issue #22: plate_file join, Training Act lock gate, shoots provenance."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from PIL import Image

from reference_studio import audit, organize, validator
from reference_studio.acts import CANONICAL_ACTS
from reference_studio.library import PlatePage, ReferenceLibrary


def _write_img(path: Path, color: tuple[int, int, int] = (40, 60, 80)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (640, 640), color).save(path, format="JPEG")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_slice1_fixture(tmp_path: Path) -> tuple[Path, Path, str]:
    root = tmp_path / "ref_lib"
    cat_img = root / "catalog" / "acts" / "oral" / "eliza__001.jpg"
    cat_sha = _write_img(cat_img, (20, 30, 40))

    s1 = root / "shoots" / "s_alpha" / "plates" / "001.jpg"
    s2 = root / "shoots" / "s_alpha" / "plates" / "002.jpg"
    s3 = root / "shoots" / "s_alpha" / "plates" / "003.jpg"
    sha1 = _write_img(s1, (50, 60, 70))
    sha2 = _write_img(s2, (80, 90, 100))
    sha3 = _write_img(s3, (110, 120, 130))

    d1 = root / "maps" / "depth" / "shoots" / "s_alpha" / "001.png"
    d1.parent.mkdir(parents=True, exist_ok=True)
    Image.new("L", (64, 64), 128).save(d1, format="PNG")

    (root / "taxonomy_blueprint.json").write_text(
        json.dumps({"target_min": 3, "target_max": 5}),
        encoding="utf-8",
    )
    (root / "index.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0.0",
                "items": [
                    {
                        "id": "eliza__001",
                        "file": "catalog/acts/oral/eliza__001.jpg",
                        "act": "oral",
                        "category": "acts/oral",
                        "profile": "eliza_ibarra",
                        "tags": ["upper_body"],
                        "axes": {
                            "act_group": "oral",
                            "visual_act": "blowjob",
                            "framing": "upper_body",
                        },
                        "prompt_fragment": "kneeling oral frame",
                        "sha256": cat_sha,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    shoots_db = tmp_path / "reference_shoots.db"
    with sqlite3.connect(str(shoots_db)) as sconn:
        sconn.executescript(
            """
            CREATE TABLE nsfw_album (
                album_id INTEGER PRIMARY KEY,
                shoot_key TEXT,
                url TEXT,
                title TEXT,
                status TEXT,
                photo_count INTEGER,
                plates_on_disk INTEGER,
                canonical_act_group TEXT,
                lanes_json TEXT,
                local_path TEXT,
                notes TEXT
            );
            CREATE TABLE nsfw_plate (
                plate_id INTEGER PRIMARY KEY,
                album_id INTEGER,
                shoot_key TEXT,
                canonical_slug TEXT,
                filename TEXT,
                path TEXT,
                pose_file TEXT,
                depth_file TEXT,
                outline_file TEXT,
                sha256 TEXT,
                width INTEGER,
                height INTEGER,
                atlas_profile TEXT,
                catalog_file TEXT,
                axes_json TEXT,
                tags_json TEXT
            );
            INSERT INTO nsfw_album VALUES (
                10, 's_alpha', 'https://www.pornpics.com/galleries/demo-12345678/',
                'Alpha Shoot', 'ingested', 3, 3, 'oral', '["oral"]',
                'shoots/s_alpha', ''
            );
            INSERT INTO nsfw_plate VALUES (
                1, 10, 's_alpha', 'oral__s_alpha__001', '001.jpg',
                'shoots/s_alpha/plates/001.jpg', '',
                'maps/depth/shoots/s_alpha/001.png', '', ?, 640, 640,
                'kayden_kross', '', '{"act_group": "oral", "visual_act": "blowjob"}', '["oral"]'
            );
            INSERT INTO nsfw_plate VALUES (
                2, 10, 's_alpha', 'oral__s_alpha__002', '002.jpg',
                'shoots/s_alpha/plates/002.jpg', '', '', '', ?, 640, 640,
                'kayden_kross', '', '{"act_group": "oral", "visual_act": "blowjob"}', '["oral"]'
            );
            INSERT INTO nsfw_plate VALUES (
                3, 10, 's_alpha', 'oral__s_alpha__003', '003.jpg',
                'shoots/s_alpha/plates/003.jpg', '', '', '', ?, 640, 640,
                'kayden_kross', '', '{"act_group": "oral", "visual_act": "blowjob"}', '["oral"]'
            );
            """
        )
        # Re-insert with sha parameters cleanly
        sconn.execute("DELETE FROM nsfw_plate")
        sconn.executemany(
            "INSERT INTO nsfw_plate VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    1,
                    10,
                    "s_alpha",
                    "oral__s_alpha__001",
                    "001.jpg",
                    "shoots/s_alpha/plates/001.jpg",
                    "",
                    "maps/depth/shoots/s_alpha/001.png",
                    "",
                    sha1,
                    640,
                    640,
                    "kayden_kross",
                    "",
                    '{"act_group": "oral", "visual_act": "blowjob"}',
                    '["oral"]',
                ),
                (
                    2,
                    10,
                    "s_alpha",
                    "oral__s_alpha__002",
                    "002.jpg",
                    "shoots/s_alpha/plates/002.jpg",
                    "",
                    "",
                    "",
                    sha2,
                    640,
                    640,
                    "kayden_kross",
                    "",
                    '{"act_group": "oral", "visual_act": "blowjob"}',
                    '["oral"]',
                ),
                (
                    3,
                    10,
                    "s_alpha",
                    "oral__s_alpha__003",
                    "003.jpg",
                    "shoots/s_alpha/plates/003.jpg",
                    "",
                    "",
                    "",
                    sha3,
                    640,
                    640,
                    "kayden_kross",
                    "",
                    '{"act_group": "oral", "visual_act": "blowjob"}',
                    '["oral"]',
                ),
            ],
        )

    # Pre-seed reference_library.db with legacy plate_depth_tags + pre-migration audit table
    db_path = root / "reference_library.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE plate_depth_tags (
                plate_id TEXT PRIMARY KEY,
                source_table TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                plate_file TEXT NOT NULL,
                act_group TEXT,
                act_site TEXT,
                depth_level INTEGER,
                camera_angle TEXT,
                quality_tier TEXT,
                notes TEXT,
                annotations_json TEXT,
                insertion_mask_file TEXT,
                shaft_mask_file TEXT,
                fluid_mask_file TEXT,
                avoid_mask_file TEXT,
                review_status TEXT NOT NULL DEFAULT 'draft',
                locked_export_file TEXT,
                confirmed_secondary_acts_json TEXT DEFAULT '[]',
                fluid_presence TEXT,
                disposition TEXT,
                corrected_tags_json TEXT DEFAULT '[]',
                depth_verdict TEXT,
                outline_verdict TEXT,
                written_by TEXT NOT NULL DEFAULT 'human_tagger',
                source_evidence TEXT NOT NULL DEFAULT '',
                confidence_tier TEXT NOT NULL DEFAULT 'verified_cpu',
                supersedes_id TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE plate_metadata_audit (
                plate_id TEXT PRIMARY KEY,
                source_table TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                resolved_profile TEXT,
                atlas_slug TEXT,
                atlas_linked INTEGER NOT NULL DEFAULT 0,
                lora_linked INTEGER NOT NULL DEFAULT 0,
                primary_act_group TEXT,
                secondary_acts_json TEXT NOT NULL DEFAULT '[]',
                is_multi_use INTEGER NOT NULL DEFAULT 0,
                has_depth INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL DEFAULT ''
            );
            """
        )
        # Row 1: mismatched act_depth_review plate_id + Windows backslashes in plate_file
        conn.execute(
            """
            INSERT INTO plate_depth_tags (
                plate_id, source_table, sha256, plate_file, act_group,
                review_status, confidence_tier, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "s_alpha/001",
                "act_depth_review",
                "",
                "shoots\\s_alpha\\plates\\001.jpg",
                "one_site_penetration",
                "review_queue",
                "locked_human",
                "2026-12-01T00:00:00Z",
            ),
        )
        # Row 2a & 2b: collision on same plate_file (locked act_depth_review vs draft shoot_plates)
        conn.execute(
            """
            INSERT INTO plate_depth_tags (
                plate_id, source_table, sha256, plate_file, act_group,
                review_status, confidence_tier, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "shoot:s_alpha:002.jpg",
                "shoot_plates",
                sha2,
                "shoots/s_alpha/plates/002.jpg",
                "oral",
                "draft",
                "verified_cpu",
                "2026-11-30T00:00:00Z",
            ),
        )
        conn.execute(
            """
            INSERT INTO plate_depth_tags (
                plate_id, source_table, sha256, plate_file, act_group,
                review_status, confidence_tier, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "s_alpha/002",
                "act_depth_review",
                sha2,
                "shoots/s_alpha/plates/002.jpg",
                "body_only",
                "locked",
                "locked_human",
                "2026-12-02T00:00:00Z",
            ),
        )
        # Row 3: catalog plate that will be renamed by organize
        conn.execute(
            """
            INSERT INTO plate_depth_tags (
                plate_id, source_table, sha256, plate_file, act_group,
                review_status, confidence_tier, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "eliza__001",
                "plates",
                cat_sha,
                "catalog/acts/oral/eliza__001.jpg",
                "oral",
                "locked",
                "locked_human",
                "2026-12-01T00:00:00Z",
            ),
        )
        # Pre-migration audit row missing plate_file column
        conn.execute(
            """
            INSERT INTO plate_metadata_audit (
                plate_id, source_table, sha256, resolved_profile, primary_act_group, updated_at
            ) VALUES (?, 'shoot_plates', ?, 'kayden_kross', 'oral', '2026-12-01T00:00:00Z')
            """,
            ("shoot:s_alpha:001.jpg", sha1),
        )

    return root, shoots_db, cat_sha


def test_organize_enforces_plate_file_join_and_backfills_depth_tags(tmp_path: Path) -> None:
    root, shoots_db, cat_sha = _seed_slice1_fixture(tmp_path)

    summary = organize.organize_reference_library(root, apply=True, shoots_db_path=shoots_db)
    assert summary["backfilled_depth_tags"] >= 2

    expected_cat_slug = f"oral__blowjob__upper_body__{cat_sha[:8]}"
    expected_cat_file = f"catalog/acts/oral/{expected_cat_slug}.jpg"

    with sqlite3.connect(str(root / "reference_library.db")) as conn:
        conn.row_factory = sqlite3.Row
        tags = {
            r["plate_file"]: dict(r)
            for r in conn.execute("SELECT * FROM plate_depth_tags").fetchall()
        }
        assert set(tags) == {
            "shoots/s_alpha/plates/001.jpg",
            "shoots/s_alpha/plates/002.jpg",
            expected_cat_file,
        }
        t1 = tags["shoots/s_alpha/plates/001.jpg"]
        assert t1["plate_id"] == "shoot:s_alpha:001.jpg"
        assert t1["source_table"] == "shoot_plates"
        assert t1["act_group"] == "one_site_penetration"

        # Locked row survived collision against draft row
        t2 = tags["shoots/s_alpha/plates/002.jpg"]
        assert t2["plate_id"] == "shoot:s_alpha:002.jpg"
        assert t2["act_group"] == "body_only"
        assert t2["review_status"] == "locked"

        # Relocated catalog plate updated both plate_file and plate_id
        t3 = tags[expected_cat_file]
        assert t3["plate_id"] == expected_cat_slug
        assert t3["source_table"] == "plates"

        # plate_metadata_audit has plate_file column migrated and populated as POSIX
        audit_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(plate_metadata_audit)").fetchall()
        }
        assert "plate_file" in audit_cols
        a1 = conn.execute(
            "SELECT plate_file FROM plate_metadata_audit WHERE plate_id = ?",
            ("shoot:s_alpha:001.jpg",),
        ).fetchone()
        assert a1["plate_file"] == "shoots/s_alpha/plates/001.jpg"

    # Re-running organize is idempotent
    summary2 = organize.organize_reference_library(root, apply=True, shoots_db_path=shoots_db)
    assert summary2["backfilled_depth_tags"] == 0


def test_queries_promote_and_audit_join_on_plate_file_even_with_mismatched_id(
    tmp_path: Path,
) -> None:
    root, shoots_db, _cat_sha = _seed_slice1_fixture(tmp_path)
    # Build DB without running backfill yet: populate tables, leave mismatched plate_id
    db_path = root / "reference_library.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE act_groups (
                act_group TEXT PRIMARY KEY, target_min INTEGER, target_max INTEGER
            );
            CREATE TABLE plates (
                id TEXT PRIMARY KEY, canonical_slug TEXT UNIQUE NOT NULL, act_group TEXT NOT NULL,
                visual_act TEXT NOT NULL DEFAULT '', plate_file TEXT NOT NULL,
                pose_file TEXT NOT NULL DEFAULT '', depth_file TEXT NOT NULL DEFAULT '',
                outline_file TEXT NOT NULL DEFAULT '', sha256 TEXT NOT NULL,
                source_profile TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE shoots (
                album_id INTEGER PRIMARY KEY,
                shoot_key TEXT NOT NULL,
                lanes_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE shoot_plates (
                id TEXT PRIMARY KEY, canonical_slug TEXT NOT NULL, album_id INTEGER NOT NULL,
                shoot_key TEXT NOT NULL, act_group TEXT NOT NULL,
                visual_act TEXT NOT NULL DEFAULT '',
                plate_file TEXT NOT NULL UNIQUE, pose_file TEXT NOT NULL DEFAULT '',
                depth_file TEXT NOT NULL DEFAULT '', outline_file TEXT NOT NULL DEFAULT '',
                sha256 TEXT NOT NULL, atlas_profile TEXT NOT NULL DEFAULT ''
            );
            """
        )
        conn.execute("INSERT INTO shoots VALUES (10, 's_alpha', '[\"oral\"]')")
        conn.execute(
            """
            INSERT INTO shoot_plates VALUES (
                'shoot:s_alpha:001.jpg', 'oral__s_alpha__001', 10, 's_alpha',
                'oral', 'blowjob', 'shoots/s_alpha/plates/001.jpg', '',
                'maps/depth/shoots/s_alpha/001.png', '', 'sha_001', 'kayden_kross'
            )
            """
        )
        # Normalize row 1 plate_file to POSIX while leaving plate_id mismatched ('s_alpha/001')
        conn.execute(
            "UPDATE plate_depth_tags SET plate_file = 'shoots/s_alpha/plates/001.jpg' "
            "WHERE plate_id = 's_alpha/001'"
        )
        conn.commit()

    lib = ReferenceLibrary(ref_lib_root=root, db_path=db_path)

    # 1. Depth Tagger query joins on plate_file when plate_id mismatches
    page = lib.depth_tagger_plates(PlatePage(shoot_key="s_alpha", status="review_queue"))
    assert page.count == 1
    assert page.plates[0].id == "shoot:s_alpha:001.jpg"
    assert page.plates[0].review_status == "review_queue"

    # 2. Export resolves sidecar paths via plate_file
    exported = {r["plate_id"]: r for r in lib.export_reviews_jsonl()}
    assert exported["s_alpha/001"]["depth_file"] == "maps/depth/shoots/s_alpha/001.png"

    # 3. promote_to_anchor finds locked_human tag via plate_file
    promo = lib.promote_to_anchor("shoot:s_alpha:001.jpg")
    assert promo["promoted"] is True
    assert promo["act_group"] == "one_site_penetration"

    # 4. audit populates plate_metadata_audit.plate_file and counts user_tagged via plate_file
    rep = audit.run_metadata_atlas_audit(
        ref_lib_root=root,
        db_path=db_path,
        atlas_profiles=[("kayden_kross", "Kayden Kross")],
        lora_entries=[],
    )
    assert rep["act_coverage"][0]["user_tagged"] == 1
    with sqlite3.connect(str(db_path)) as conn:
        pf = conn.execute(
            "SELECT plate_file FROM plate_metadata_audit WHERE plate_id = 'shoot:s_alpha:001.jpg'"
        ).fetchone()[0]
        assert pf == "shoots/s_alpha/plates/001.jpg"


def _seed_slice2_lock_gate_fixture(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "ref_lock"
    review_dir = root / "prototypes" / "act_depth_review"
    review_dir.mkdir(parents=True)
    plate_rows = []
    for idx in range(1, 6):
        rel = f"shoots/s_gate/plates/00{idx}.jpg"
        _write_img(root / rel, (20 * idx, 40, 60))
        plate_rows.append(
            {
                "record_id": f"shoot:s_gate:00{idx}.jpg",
                "shoot_key": "s_gate",
                "act_group": "body_only",
                "paths": {"raw_rel": rel},
                "flags": [],
            }
        )
    (review_dir / "act_depth_plates.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in plate_rows),
        encoding="utf-8",
    )
    (review_dir / "act_depth_albums.jsonl").write_text(
        json.dumps({"shoot_key": "s_gate", "plate_count": 5, "primary_act_group": "body_only"})
        + "\n",
        encoding="utf-8",
    )
    (root / "index.json").write_text(
        json.dumps({"schema_version": "1.0.0", "items": []}), encoding="utf-8"
    )

    db_path = root / "reference_library.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE act_groups (
                act_group TEXT PRIMARY KEY, target_min INTEGER, target_max INTEGER
            );
            CREATE TABLE plates (
                id TEXT PRIMARY KEY, canonical_slug TEXT UNIQUE NOT NULL, act_group TEXT NOT NULL,
                visual_act TEXT NOT NULL DEFAULT '', plate_file TEXT NOT NULL,
                pose_file TEXT NOT NULL DEFAULT '', depth_file TEXT NOT NULL DEFAULT '',
                outline_file TEXT NOT NULL DEFAULT '', sha256 TEXT NOT NULL,
                source_profile TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE shoots (
                album_id INTEGER PRIMARY KEY,
                shoot_key TEXT NOT NULL,
                lanes_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE shoot_plates (
                id TEXT PRIMARY KEY, canonical_slug TEXT NOT NULL, album_id INTEGER NOT NULL,
                shoot_key TEXT NOT NULL, act_group TEXT NOT NULL,
                visual_act TEXT NOT NULL DEFAULT '',
                plate_file TEXT NOT NULL UNIQUE, pose_file TEXT NOT NULL DEFAULT '',
                depth_file TEXT NOT NULL DEFAULT '', outline_file TEXT NOT NULL DEFAULT '',
                sha256 TEXT NOT NULL, atlas_profile TEXT NOT NULL DEFAULT ''
            );
            """
        )
        for act in CANONICAL_ACTS:
            conn.execute("INSERT INTO act_groups VALUES (?, 3, 5)", (act,))
        conn.execute("INSERT INTO shoots VALUES (1, 's_gate', '[\"body_only\"]')")
        for idx in range(1, 6):
            conn.execute(
                "INSERT INTO shoot_plates VALUES "
                "(?, ?, 1, 's_gate', 'body_only', '', ?, '', '', '', ?, 'kayden_kross')",
                (
                    f"shoot:s_gate:00{idx}.jpg",
                    f"body_only__s_gate__00{idx}",
                    f"shoots/s_gate/plates/00{idx}.jpg",
                    f"sha_gate_{idx}",
                ),
            )

    lib = ReferenceLibrary(ref_lib_root=root, db_path=db_path)
    lib.ensure_schema()
    with lib.connect() as conn:
        tags = [
            # 1: draft + verified_cpu -> MUST BE BLOCKED
            (
                "shoot:s_gate:001.jpg",
                "shoots/s_gate/plates/001.jpg",
                "oral",
                "draft",
                "verified_cpu",
                "",
                "",
            ),
            # 2: review_queue + verified_cpu -> MUST BE BLOCKED
            (
                "shoot:s_gate:002.jpg",
                "shoots/s_gate/plates/002.jpg",
                "oral",
                "review_queue",
                "verified_cpu",
                "",
                "",
            ),
            # 3: review_queue + locked_human -> MUST PASS
            (
                "shoot:s_gate:003.jpg",
                "shoots/s_gate/plates/003.jpg",
                "oral",
                "review_queue",
                "locked_human",
                "",
                "",
            ),
            # 4: locked + verified_cpu -> MUST PASS
            (
                "shoot:s_gate:004.jpg",
                "shoots/s_gate/plates/004.jpg",
                "solo",
                "locked",
                "verified_cpu",
                "",
                "",
            ),
            # 5: locked + locked_human + reject -> MUST BE BLOCKED
            (
                "shoot:s_gate:005.jpg",
                "shoots/s_gate/plates/005.jpg",
                "oral",
                "locked",
                "locked_human",
                "reject",
                "reject_bad",
            ),
        ]
        for pid, pf, act, status, tier, disp, qtier in tags:
            conn.execute(
                """
                INSERT INTO plate_depth_tags (
                    plate_id, source_table, sha256, plate_file, act_group,
                    review_status, confidence_tier, disposition, quality_tier, updated_at
                ) VALUES (?, 'shoot_plates', ?, ?, ?, ?, ?, ?, ?, '2026-12-03T00:00:00Z')
                """,
                (pid, f"sha_{pid}", pf, act, status, tier, disp, qtier),
            )
        conn.commit()
    return root, db_path


def test_training_act_lock_gate_blocks_draft_and_unverified_queue(tmp_path: Path) -> None:
    root, db_path = _seed_slice2_lock_gate_fixture(tmp_path)
    lib = ReferenceLibrary(ref_lib_root=root, db_path=db_path)

    # 1. load_review_plates & load_review_albums honor lock gate
    by_id = {row["record_id"]: row for row in lib.load_review_plates(shoot="s_gate")}
    assert by_id["shoot:s_gate:001.jpg"]["training_act"] is None
    assert by_id["shoot:s_gate:002.jpg"]["training_act"] is None
    assert by_id["shoot:s_gate:003.jpg"]["training_act"] == "oral"
    assert by_id["shoot:s_gate:004.jpg"]["training_act"] == "solo"
    assert by_id["shoot:s_gate:005.jpg"]["training_act"] is None

    albums = lib.load_review_albums()
    assert albums[0]["corrected_act_mix"] == {"oral": 1, "solo": 1}

    # 2. depth_tagger_plates reviewed_only=1 honors lock gate & training_act field
    reviewed_page = lib.depth_tagger_plates(PlatePage(reviewed_only=True))
    assert {p.id for p in reviewed_page.plates} == {
        "shoot:s_gate:003.jpg",
        "shoot:s_gate:004.jpg",
    }
    all_page = {p.id: p for p in lib.depth_tagger_plates().plates}
    assert all_page["shoot:s_gate:001.jpg"].training_act is None
    assert all_page["shoot:s_gate:002.jpg"].training_act is None
    assert all_page["shoot:s_gate:003.jpg"].training_act == "oral"
    assert all_page["shoot:s_gate:004.jpg"].training_act == "solo"
    assert all_page["shoot:s_gate:005.jpg"].training_act is None

    # 3. promote_to_anchor blocks draft & unverified queue, allows locked / locked_human
    with pytest.raises(ValueError, match="no Training Act"):
        lib.promote_to_anchor("shoot:s_gate:001.jpg")
    with pytest.raises(ValueError, match="no Training Act"):
        lib.promote_to_anchor("shoot:s_gate:002.jpg")
    with pytest.raises(ValueError, match="no Training Act"):
        lib.promote_to_anchor("shoot:s_gate:005.jpg")
    assert lib.promote_to_anchor("shoot:s_gate:003.jpg")["promoted"] is True
    assert lib.promote_to_anchor("shoot:s_gate:004.jpg")["promoted"] is True

    # 4. validator enforces the same lock gate on reference_library.db
    report = validator.validate_reference_library(root, check_images=False)
    assert report["db_stats"]["total_depth_tags"] == 5
    assert report["db_stats"]["locked_training_acts"] == 2
    assert report["db_stats"]["blocked_unlocked_tags"] == 2
    assert report["db_stats"]["rejected_or_archived_tags"] == 1


def test_shoots_external_provenance_populated_idempotently_without_act_overwrite(
    tmp_path: Path,
) -> None:
    root = tmp_path / "ref_prov"
    p1 = root / "shoots" / "pornpics_90778867" / "plates" / "001.jpg"
    p2 = root / "shoots" / "album_402502" / "plates" / "001.jpg"
    sha1 = _write_img(p1, (30, 50, 70))
    sha2 = _write_img(p2, (90, 110, 130))

    # scrape_meta.json with channel + external tags ('cumshot' must NOT overwrite plate act)
    (p1.parent.parent / "scrape_meta.json").write_text(
        json.dumps(
            {
                "source": "pornpics",
                "gallery_id": 90778867,
                "shoot_key": "pornpics_90778867",
                "url": "https://www.pornpics.com/galleries/rachel-starr-90778867/",
                "channel": "Brazzers",
                "external_tags": ["blowjob", "cumshot", "big_tits"],
            }
        ),
        encoding="utf-8",
    )

    (root / "taxonomy_blueprint.json").write_text(
        json.dumps({"target_min": 3, "target_max": 5}),
        encoding="utf-8",
    )
    (root / "index.json").write_text(
        json.dumps({"schema_version": "1.0.0", "items": []}),
        encoding="utf-8",
    )

    shoots_db = tmp_path / "reference_shoots.db"
    with sqlite3.connect(str(shoots_db)) as sconn:
        sconn.executescript(
            """
            CREATE TABLE nsfw_album (
                album_id INTEGER PRIMARY KEY,
                shoot_key TEXT,
                url TEXT,
                title TEXT,
                status TEXT,
                photo_count INTEGER,
                plates_on_disk INTEGER,
                canonical_act_group TEXT,
                lanes_json TEXT,
                local_path TEXT,
                notes TEXT
            );
            CREATE TABLE nsfw_plate (
                plate_id INTEGER PRIMARY KEY,
                album_id INTEGER,
                shoot_key TEXT,
                canonical_slug TEXT,
                filename TEXT,
                path TEXT,
                pose_file TEXT,
                depth_file TEXT,
                outline_file TEXT,
                sha256 TEXT,
                width INTEGER,
                height INTEGER,
                atlas_profile TEXT,
                catalog_file TEXT,
                axes_json TEXT,
                tags_json TEXT
            );
            INSERT INTO nsfw_album VALUES (
                1, 'pornpics_90778867',
                'https://www.pornpics.com/galleries/rachel-starr-90778867/',
                'Rachel Starr shoot', 'ingested', 1, 1, 'body_only',
                '["oral", "fluid_result"]', 'shoots/pornpics_90778867', ''
            );
            INSERT INTO nsfw_album VALUES (
                2, 'album_402502',
                'https://nsfwalbum.com/album/402502/',
                'Tushy Aidra Fox', 'ingested', 1, 1, 'one_site_penetration',
                '["one_site_penetration"]', 'shoots/album_402502', ''
            );
            """
        )
        sconn.executemany(
            "INSERT INTO nsfw_plate VALUES "
            "(?, ?, ?, ?, ?, ?, '', '', '', ?, 640, 640, '', '', ?, '[]')",
            [
                (
                    101,
                    1,
                    "pornpics_90778867",
                    "oral__pp__001",
                    "001.jpg",
                    "shoots/pornpics_90778867/plates/001.jpg",
                    sha1,
                    '{"act_group": "oral", "visual_act": "blowjob"}',
                ),
                (
                    102,
                    2,
                    "album_402502",
                    "one_site_penetration__alb__001",
                    "001.jpg",
                    "shoots/album_402502/plates/001.jpg",
                    sha2,
                    '{"act_group": "one_site_penetration", "visual_act": "anal"}',
                ),
            ],
        )

    # Pre-seed an older 10-column shoots table to verify non-destructive schema migration
    db_path = root / "reference_library.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE shoots (
                album_id INTEGER PRIMARY KEY,
                shoot_key TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'unknown',
                photo_count INTEGER NOT NULL DEFAULT 0,
                plates_on_disk INTEGER NOT NULL DEFAULT 0,
                canonical_act_group TEXT NOT NULL DEFAULT '',
                lanes_json TEXT NOT NULL DEFAULT '[]',
                local_path TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT ''
            );
            """
        )

    organize.organize_reference_library(root, apply=True, shoots_db_path=shoots_db)

    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        shoots = {
            r["shoot_key"]: dict(r)
            for r in conn.execute("SELECT * FROM shoots").fetchall()
        }
        pp = shoots["pornpics_90778867"]
        assert pp["source"] == "pornpics"
        assert pp["external_gallery_id"] == "90778867"
        assert pp["external_url"] == "https://www.pornpics.com/galleries/rachel-starr-90778867/"
        assert pp["channel"] == "Brazzers"
        assert json.loads(pp["external_tags_json"]) == ["blowjob", "cumshot", "big_tits"]

        alb = shoots["album_402502"]
        assert alb["source"] == "nsfwalbum"
        assert alb["external_gallery_id"] == "402502"
        assert alb["external_url"] == "https://nsfwalbum.com/album/402502/"
        assert alb["channel"] == ""
        assert json.loads(alb["external_tags_json"]) == []

        # Plate acts MUST NOT be overwritten by external tags ('cumshot') or album act
        plate_acts = {
            r["shoot_key"]: r["act_group"]
            for r in conn.execute("SELECT shoot_key, act_group FROM shoot_plates").fetchall()
        }
        assert plate_acts["pornpics_90778867"] == "oral"
        assert plate_acts["album_402502"] == "one_site_penetration"

        # Simulate Issue #23 backfill updating channel/external_tags_json directly on shoots
        conn.execute(
            "UPDATE shoots SET channel = 'Tushy', external_tags_json = ? WHERE shoot_key = ?",
            ('["anal", "brunette"]', "album_402502"),
        )
        conn.commit()

    # Re-running organize WITH and WITHOUT shoots_db preserves existing provenance idempotently
    organize.organize_reference_library(root, apply=True, shoots_db_path=shoots_db)
    organize.write_reference_library_db(
        root, [], {"target_min": 3, "target_max": 5}, shoots_db_path=None
    )

    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        alb2 = dict(
            conn.execute("SELECT * FROM shoots WHERE shoot_key = 'album_402502'").fetchone()
        )
        assert alb2["channel"] == "Tushy"
        assert json.loads(alb2["external_tags_json"]) == ["anal", "brunette"]
        assert (
            conn.execute(
                "SELECT act_group FROM shoot_plates WHERE shoot_key = 'pornpics_90778867'"
            ).fetchone()[0]
            == "oral"
        )

    rep = validator.validate_reference_library(root, check_images=False)
    assert rep["db_stats"]["missing_shoots_provenance_columns"] == []
    assert rep["db_stats"]["shoots_with_provenance"] == 2


