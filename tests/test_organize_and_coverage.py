"""Tests for reference_studio.organize, coverage, and audit CLI workflows."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from reference_studio import audit, coverage, organize
from reference_studio.library import ReferenceLibrary


def _write_rgb(path: Path, size: tuple[int, int] = (96, 128), color: tuple[int, int, int] = (30, 40, 50)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="PNG")


def test_organize_reference_library_dry_run_apply_and_cli(tmp_path: Path, capsys) -> None:
    root = tmp_path / "reference-library"
    plate_dir = root / "catalog" / "acts" / "oral"
    plate_dir.mkdir(parents=True)
    plate_path = plate_dir / "eliza_ibarra__001.jpg"
    img = Image.new("RGB", (96, 128), (20, 24, 32))
    draw = ImageDraw.Draw(img)
    draw.rectangle([16, 16, 80, 112], outline=(240, 240, 240), width=3)
    img.save(plate_path, format="JPEG")
    digest = hashlib.sha256(plate_path.read_bytes()).hexdigest()

    (plate_dir / "eliza_ibarra__001.meta.json").write_text(
        json.dumps(
            {
                "id": "eliza_ibarra__001",
                "profile": "eliza_ibarra",
                "act": "oral",
                "axes": {"act_group": "oral", "visual_act": "blowjob", "framing": "upper_body"},
            }
        ),
        encoding="utf-8",
    )
    (plate_dir / "eliza_ibarra__001.txt").write_text("kneeling oral", encoding="utf-8")
    _write_rgb(root / "maps" / "pose" / "eliza_ibarra__001.png")
    _write_rgb(root / "maps" / "depth" / "eliza_ibarra__001.png")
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
                        "id": "eliza_ibarra__001",
                        "file": "catalog/acts/oral/eliza_ibarra__001.jpg",
                        "act": "oral",
                        "category": "acts/oral",
                        "profile": "eliza_ibarra",
                        "tags": ["upper_body", "bedroom"],
                        "axes": {
                            "act_group": "oral",
                            "visual_act": "blowjob",
                            "framing": "upper_body",
                        },
                        "prompt_fragment": "kneeling oral angle, bedroom",
                        "sha256": digest,
                        "pose_file": "maps/pose/eliza_ibarra__001.png",
                        "depth_file": "maps/depth/eliza_ibarra__001.png",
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
                1, 'album_100', 'Oral shoot', 'ingested', 1, 1, 'oral',
                '["oral"]', 'shoots/album_100', ''
            );
            INSERT INTO nsfw_plate VALUES (
                10, 1, 'album_100', '', '01.jpg', 'shoots/album_100/01.jpg',
                '', '', '', 'sha_shoot_01', 1024, 1024, 'kayden_kross', '',
                '{"act_group": "oral", "visual_act": "blowjob"}', '["oral"]'
            );
            """
        )

    assert organize.cli_main(["--root", str(root), "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["mode"] == "dry_run"
    assert dry["total_items"] == 1
    assert dry["moved_plates"] == 1
    assert plate_path.is_file()

    assert (
        organize.cli_main(
            ["--root", str(root), "--apply", "--shoots-db", str(shoots_db)]
        )
        == 0
    )
    applied = json.loads(capsys.readouterr().out)
    assert applied["mode"] == "apply"
    assert applied["moved_plates"] == 1
    assert applied["moved_pose"] == 1
    assert applied["moved_depth"] == 1
    assert applied["generated_outlines"] == 1

    expected_slug = f"oral__blowjob__upper_body__{digest[:8]}"
    assert "eliza_ibarra" not in expected_slug
    assert (root / "catalog" / "acts" / "oral" / f"{expected_slug}.jpg").is_file()
    assert (root / "catalog" / "acts" / "oral" / f"{expected_slug}.txt").is_file()
    assert (root / "catalog" / "acts" / "oral" / f"{expected_slug}.meta.json").is_file()
    assert (root / "maps" / "pose" / "oral" / f"{expected_slug}.png").is_file()
    assert (root / "maps" / "depth" / "oral" / f"{expected_slug}.png").is_file()
    assert (root / "maps" / "outline" / "oral" / f"{expected_slug}.png").is_file()
    assert (root / "reference_library.db").is_file()

    out_img = organize.generate_outline_image(img)
    assert out_img.size == (96, 128)

    with sqlite3.connect(str(root / "reference_library.db")) as conn:
        row = conn.execute(
            "SELECT id, act_group, visual_act, framing, depth_file, outline_file, source_profile "
            "FROM plates WHERE act_group = 'oral'"
        ).fetchone()
        assert row == (
            expected_slug,
            "oral",
            "blowjob",
            "upper_body",
            f"maps/depth/oral/{expected_slug}.png",
            f"maps/outline/oral/{expected_slug}.png",
            "eliza_ibarra",
        )
        tags = [
            r[0]
            for r in conn.execute(
                "SELECT tag FROM plate_tags WHERE plate_id = ? ORDER BY tag",
                (expected_slug,),
            ).fetchall()
        ]
        assert tags == ["bedroom", "upper_body"]
        all_media_count = conn.execute("SELECT COUNT(*) FROM all_media").fetchone()[0]
        assert all_media_count == 2


def test_profile_coverage_bands_and_untested_lanes() -> None:
    assert coverage.coverage_band(0, 3, 5) == "absent"
    assert coverage.coverage_band(2, 3, 5) == "short"
    assert coverage.coverage_band(4, 3, 5) == "in_band"
    assert coverage.coverage_band(16, 3, 5) == "overkill"

    rows = coverage.build_profile_coverage(
        shoot_counts={"clara_g": {"oral": 163}, "kayden_kross": {"oral": 25}},
        catalog_counts={"": {"oral": 10}, "melissa_moore": {"fluid_result": 4}},
        lane_acts={"clara_g": {"oral", "hands_and_feet", "penis_worship"}},
        atlas_slugs={"melissa_moore", "kayden_kross"},
        lane_review_slugs={"melissa_moore"},
        targets={"oral": (3, 5), "hands_and_feet": (3, 5), "fluid_result": (3, 5)},
        source_evidence="db",
    )
    by_slug = {r["atlas_slug"]: r for r in rows}
    clara = by_slug["clara_g"]
    assert clara["atlas_link"]["value"] == "name_only"
    assert clara["atlas_link"]["reliable"] is False
    assert "atlas_missing" in clara["flags"]
    assert clara["acts"]["oral"]["general_band"] == "overkill"
    assert clara["acts"]["hands_and_feet"]["general_band"] == "absent"
    uses = [u["value"] for u in clara["untested_lane_uses"]]
    assert uses == ["hands_and_feet"]
    assert clara["untested_lane_uses"][0]["reliable"] is False
    assert "penis_worship" not in uses

    kayden = by_slug["kayden_kross"]
    assert kayden["acts"]["oral"]["general_band"] == "in_band"
    assert "general_overkill" not in kayden["flags"]

    melissa = by_slug["melissa_moore"]
    assert melissa["atlas_link"]["value"] == "linked"
    assert melissa["atlas_link"]["reliable"] is True
    assert melissa["atlas_lane_review"] is True
    assert melissa["acts"]["fluid_result"]["best_band"] == "in_band"
    assert melissa["best_plates"] == 4

    untagged = by_slug[None]
    assert untagged["atlas_link"]["confidence"] == "abstained"
    assert untagged["atlas_link"]["value"] is None
    assert "untagged_catalog" in untagged["flags"]
    assert "best_overkill" not in untagged["flags"]
    assert untagged["acts"]["oral"]["best_band"] == "pooled"
    assert untagged["best_plates"] == 10


def test_resolve_atlas_root_load_coverage_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    atlas_root = tmp_path / "atlas_profiles"
    (atlas_root / "kayden_kross" / "media" / "images" / "lane_review" / "Act").mkdir(
        parents=True
    )
    (
        atlas_root / "kayden_kross" / "media" / "images" / "lane_review" / "Act" / "01.jpg"
    ).write_bytes(b"img")
    (atlas_root / "staged_only").mkdir()

    monkeypatch.setenv("CHROMATIC_ATLAS_PROFILES_ROOT", str(atlas_root))
    assert coverage.resolve_atlas_profiles_root() == atlas_root
    assert coverage.resolve_atlas_profiles_root(tmp_path / "missing") is None

    lib_root = tmp_path / "ref_lib"
    cat_img = lib_root / "catalog" / "acts" / "oral" / "oral__blowjob__pov__12345678.jpg"
    _write_rgb(cat_img, (640, 640), (10, 20, 30))
    sha = hashlib.sha256(cat_img.read_bytes()).hexdigest()

    (lib_root / "taxonomy_blueprint.json").write_text(
        json.dumps(
            {
                "target_min": 3,
                "target_max": 5,
                "slots": [
                    {
                        "id": "acts/oral/blowjob",
                        "kind": "visual_act",
                        "match": {"act_group": "oral", "visual_act": "blowjob"},
                        "target": 3,
                    },
                    {
                        "id": "lighting/natural_window",
                        "kind": "lighting",
                        "tag": "natural_window",
                        "target": 3,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    (lib_root / "index.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0.0",
                "items": [
                    {
                        "id": "oral__blowjob__pov__12345678",
                        "canonical_slug": "oral__blowjob__pov__12345678",
                        "file": "catalog/acts/oral/oral__blowjob__pov__12345678.jpg",
                        "act": "oral",
                        "profile": "kayden_kross",
                        "source_profile": "kayden_kross",
                        "tags": ["pov"],
                        "axes": {"act_group": "oral", "visual_act": "blowjob", "framing": "pov"},
                        "sha256": sha,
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
                1, 's_kk', 'Kayden oral', 'ingested', 1, 1, 'oral',
                '["oral", "hands_and_feet", "camera_angles"]', 'shoots/s_kk', ''
            );
            INSERT INTO nsfw_plate VALUES (
                1, 1, 's_kk', 'oral__s_kk__01', '01.jpg', 'shoots/s_kk/01.jpg',
                '', '', '', 'sha_s1', 800, 600, 'kayden_kross', '',
                '{"act_group": "oral"}', '[]'
            );
            """
        )

    organize.organize_reference_library(lib_root, apply=True, shoots_db_path=shoots_db)

    lib = ReferenceLibrary(ref_lib_root=lib_root)
    rows = lib.load_coverage(atlas_root, refresh=True)
    by_slug = {r["atlas_slug"]: r for r in rows}
    assert by_slug["kayden_kross"]["atlas_link"]["value"] == "linked"
    assert by_slug["kayden_kross"]["atlas_lane_review"] is True
    assert by_slug["kayden_kross"]["best_plates"] == 1
    assert by_slug["kayden_kross"]["general_plates"] == 1
    assert [u["value"] for u in by_slug["kayden_kross"]["untested_lane_uses"]] == [
        "hands_and_feet"
    ]
    assert by_slug["staged_only"]["atlas_lane_review"] is False
    assert "no_reference_plates" in by_slug["staged_only"]["flags"]

    report_out = tmp_path / "custom_coverage.md"
    rc = coverage.cli_main(
        [
            "--root",
            str(lib_root),
            "--out",
            str(report_out),
            "--atlas-root",
            str(atlas_root),
            "--json",
        ]
    )
    assert rc == 0
    cli_summary = json.loads(capsys.readouterr().out)
    assert Path(cli_summary["report_path"]) == report_out
    assert report_out.is_file()
    report_text = report_out.read_text(encoding="utf-8")
    assert "Reference Library & Shoots Evidence Coverage Report" in report_text
    assert "acts/oral/blowjob" in report_text
    assert Path(cli_summary["out"]).is_file()
    assert cli_summary["atlas_linked_folders"] == 2

    # Audit CLI integrates cleanly with the organized DB
    assert audit.cli_main(["--root", str(lib_root), "--atlas-root", str(atlas_root), "--json"]) == 0
    audit_rep = json.loads(capsys.readouterr().out)
    assert audit_rep["summary"]["total_rows"] == 2
    assert audit_rep["summary"]["atlas_linked_sha"] == 2
