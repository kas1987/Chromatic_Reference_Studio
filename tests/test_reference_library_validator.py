"""Tests for ReferenceLibrary validator, path guards, and CLI runner."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from reference_studio.path_guard import is_loopback_remote
from reference_studio.prompt_guardrails import (
    find_retired_checkpoint,
    has_unguarded_hood_near_genital,
)
from reference_studio.validator import (
    cli_main,
    format_review_markdown,
    validate_reference_library,
)


def _write_png(
    path: Path,
    size: tuple[int, int] = (640, 640),
    color: tuple[int, int, int] = (10, 20, 30),
) -> str:
    image_mod = pytest.importorskip("PIL.Image")
    path.parent.mkdir(parents=True, exist_ok=True)
    img = image_mod.new("RGB", size, color=color)
    img.save(path, format="PNG")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_shared_prompt_guardrails_and_loopback() -> None:
    assert find_retired_checkpoint("rendered with ponyRealism_V23") == "ponyRealism"
    assert find_retired_checkpoint("cyberrealisticXL_v3") == "cyberrealisticXL"
    assert find_retired_checkpoint("Krea 2 Gonzales W4A8") is None

    assert has_unguarded_hood_near_genital("VCH hood piercing above vulva") is True
    assert has_unguarded_hood_near_genital("hooded jacket over nude pussy") is False

    assert is_loopback_remote("127.0.0.1") is True
    assert is_loopback_remote("::1") is True
    assert is_loopback_remote("192.168.1.50") is False


def test_validator_skips_when_missing(tmp_path: Path) -> None:
    report = validate_reference_library(tmp_path)
    assert report["status"] == "skip"
    assert report["ok"] is True
    assert cli_main(["--root", str(tmp_path)]) == 0
    assert cli_main(["--root", str(tmp_path), "--strict"]) == 1
    assert cli_main(["--root", str(tmp_path), "--strict", "--ci"]) == 0


def test_validator_passes_clean_library_with_sidecars(tmp_path: Path) -> None:
    img_path = tmp_path / "catalog" / "acts" / "oral" / "oral_01.png"
    pose_path = tmp_path / "maps" / "pose" / "oral_01.png"
    depth_path = tmp_path / "maps" / "depth" / "oral_01.png"
    sha = _write_png(img_path, (768, 768), (11, 22, 33))
    _write_png(pose_path, (768, 768), (44, 55, 66))
    _write_png(depth_path, (768, 768), (77, 88, 99))

    (tmp_path / "index.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0.0",
                "items": [
                    {
                        "id": "oral_01",
                        "file": "catalog/acts/oral/oral_01.png",
                        "pose_file": "maps/pose/oral_01.png",
                        "depth_file": "maps/depth/oral_01.png",
                        "act": "oral",
                        "category": "acts/oral",
                        "profile": "kayden_kross",
                        "tags": ["oral_penetration_penis", "natural_window"],
                        "prompt_fragment": "kneeling oral contact by sunlit window",
                        "sha256": sha,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    report = validate_reference_library(tmp_path)
    assert report["status"] == "pass"
    assert report["ok"] is True
    assert report["act_counts"] == {"oral": 1}
    assert report["sidecar_stats"] == {"with_pose": 1, "with_depth": 1, "missing_sidecars": 0}
    md_out = tmp_path / "REVIEW.md"
    assert cli_main(["--root", str(tmp_path), "--strict", "--markdown-out", str(md_out)]) == 0
    assert "Status:** `PASS`" in md_out.read_text(encoding="utf-8")


def test_validator_flags_hard_errors(tmp_path: Path) -> None:
    img_a = tmp_path / "catalog" / "a.png"
    img_b = tmp_path / "catalog" / "b.png"
    corrupt = tmp_path / "catalog" / "corrupt.png"
    _write_png(img_a, (600, 600), (1, 2, 3))
    _write_png(img_b, (600, 600), (1, 2, 3))
    corrupt.write_bytes(b"not-a-valid-png")

    (tmp_path / "index.json").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "id": "dup_id",
                        "file": "catalog/a.png",
                        "act": "onlyfans",
                        "prompt_fragment": "VCH hood piercing, ponyRealism_V23 test",
                    },
                    {
                        "id": "dup_id",
                        "file": "catalog/b.png",
                        "act": "oral",
                        "prompt_fragment": "valid oral description here",
                    },
                    {
                        "id": "bad_path",
                        "file": "../secret.png",
                    },
                    {
                        "id": "corrupt_item",
                        "file": "catalog/corrupt.png",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    report = validate_reference_library(tmp_path)
    assert report["status"] == "fail"
    assert report["ok"] is False
    joined = "\n".join(report["errors"])
    assert "career/loose term forbidden" in joined
    assert "unguarded 'hood' near genital/piercing context" in joined
    assert "retired checkpoint reference forbidden" in joined
    assert "duplicate item id" in joined
    assert "duplicate image content SHA-256" in joined
    assert "path rejected" in joined
    assert "unreadable/corrupt image" in joined
    assert cli_main(["--root", str(tmp_path)]) == 1


def test_validator_flags_review_warnings_and_blueprint_gaps(tmp_path: Path) -> None:
    img = tmp_path / "catalog" / "acts" / "solo" / "low.png"
    _write_png(img, (256, 256), (99, 10, 20))

    (tmp_path / "taxonomy_blueprint.json").write_text(
        json.dumps(
            {
                "slots": [
                    {
                        "id": "solo_masturbation",
                        "act": "solo",
                        "tag": "solo_masturbation",
                        "target": 3,
                    },
                    {"id": "natural_window", "tag": "natural_window", "target": 2},
                ]
            }
        ),
        encoding="utf-8",
    )

    (tmp_path / "index.json").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "id": "low_solo",
                        "file": "catalog/acts/solo/low.png",
                        "act": "solo",
                        "category": "acts/solo",
                        "tags": ["solo_masturbation"],
                        "prompt_fragment": "short",
                        "sha256": "0" * 64,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    report = validate_reference_library(tmp_path, min_short_side=512)
    assert report["status"] == "warn"
    assert report["ok"] is True
    joined = "\n".join(report["warnings"])
    assert "missing sidecar(s): pose_file, depth_file" in joined
    assert "short or empty prompt_fragment" in joined
    assert "sha256 mismatch" in joined
    assert "low resolution 256x256" in joined
    assert "coverage gap [solo_masturbation]: 1/3 items" in joined
    assert "coverage gap [natural_window]: 0/2 items" in joined
    assert report["coverage"]["slots_met"] == 0
    assert report["coverage"]["slots_total"] == 2

    md = format_review_markdown(report)
    assert "## Blueprint Coverage" in md
    assert cli_main(["--root", str(tmp_path)]) == 0
    assert cli_main(["--root", str(tmp_path), "--strict"]) == 1


def test_validator_checks_shoots_db_plates_and_maps(tmp_path: Path) -> None:
    import sqlite3

    lib_root = tmp_path / "reference-library"
    db_path = tmp_path / "reference_shoots.db"

    cat_img = lib_root / "catalog" / "poses" / "p1.png"
    cat_pose = lib_root / "maps" / "pose" / "p1.png"
    cat_depth = lib_root / "maps" / "depth" / "p1.png"
    sha = _write_png(cat_img, (640, 640), (1, 2, 3))
    _write_png(cat_pose, (640, 640), (4, 5, 6))
    _write_png(cat_depth, (640, 640), (7, 8, 9))
    (lib_root / "index.json").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "id": "p1",
                        "file": "catalog/poses/p1.png",
                        "pose_file": "maps/pose/p1.png",
                        "depth_file": "maps/depth/p1.png",
                        "category": "poses",
                        "sha256": sha,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    _write_png(lib_root / "shoots" / "yoga_poses" / "plates" / "y1.png", (640, 640), (12, 13, 14))
    _write_png(lib_root / "maps" / "pose" / "shoots" / "yoga_poses" / "y1.png", (640, 640), (1, 1, 1))
    _write_png(lib_root / "maps" / "depth" / "shoots" / "yoga_poses" / "y1.png", (640, 640), (2, 2, 2))
    _write_png(lib_root / "shoots" / "yoga_poses" / "plates" / "y2.png", (640, 640), (15, 16, 17))

    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE nsfw_plate (
            plate_id INTEGER PRIMARY KEY AUTOINCREMENT,
            album_id INTEGER,
            shoot_key TEXT,
            filename TEXT,
            path TEXT,
            pose_file TEXT,
            depth_file TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO nsfw_plate (album_id, shoot_key, filename, path, pose_file, depth_file) VALUES (?, ?, ?, ?, ?, ?)",
        (
            -1,
            "yoga_poses",
            "y1.png",
            "shoots/yoga_poses/plates/y1.png",
            "maps/pose/shoots/yoga_poses/y1.png",
            "maps/depth/shoots/yoga_poses/y1.png",
        ),
    )
    conn.commit()
    pass_report = validate_reference_library(lib_root, shoots_db_path=db_path)
    assert pass_report["status"] == "pass"
    assert pass_report["shoots_stats"] == {
        "total_plates": 1,
        "with_pose": 1,
        "with_depth": 1,
        "missing_sidecars": 0,
    }

    conn.execute(
        "INSERT INTO nsfw_plate (album_id, shoot_key, filename, path, pose_file, depth_file) VALUES (?, ?, ?, ?, ?, ?)",
        (-1, "yoga_poses", "y2.png", "shoots/yoga_poses/plates/y2.png", None, None),
    )
    conn.commit()
    warn_report = validate_reference_library(lib_root, shoots_db_path=db_path)
    assert warn_report["status"] == "warn"
    assert any("missing sidecar(s)" in w for w in warn_report["warnings"])

    conn.execute(
        "INSERT INTO nsfw_plate (album_id, shoot_key, filename, path, pose_file, depth_file) VALUES (?, ?, ?, ?, ?, ?)",
        (-1, "yoga_poses", "bad.png", "../outside.png", None, None),
    )
    conn.commit()
    conn.close()

    report = validate_reference_library(lib_root, shoots_db_path=db_path)
    assert report["status"] == "fail"
    assert report["shoots_stats"] == {
        "total_plates": 3,
        "with_pose": 1,
        "with_depth": 1,
        "missing_sidecars": 2,
    }
    assert any("path rejected" in err for err in report["errors"])
    md = format_review_markdown(report)
    assert "Shoots" in md
