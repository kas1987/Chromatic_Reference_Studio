"""Library-seam tests for ReferenceLibrary.commit_depth_tag (Phase 0)."""

from __future__ import annotations

import base64
import io
import sqlite3
from pathlib import Path

from PIL import Image

from reference_studio.library import ReferenceLibrary


def _seed(ref_lib: Path) -> ReferenceLibrary:
    ref_lib.mkdir(parents=True, exist_ok=True)
    plate_rel = "shoots/album_test/plates/001.jpg"
    (ref_lib / plate_rel).parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), (100, 40, 60)).save(ref_lib / plate_rel, format="JPEG")
    db_path = ref_lib / "reference_library.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE shoot_plates (
            id TEXT PRIMARY KEY,
            shoot_key TEXT,
            act_group TEXT,
            visual_act TEXT,
            plate_file TEXT,
            pose_file TEXT,
            depth_file TEXT,
            outline_file TEXT,
            sha256 TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "shoot:album_test:001.jpg",
            "album_test",
            "one_site_penetration",
            "vaginal_penetration",
            plate_rel,
            "",
            "",
            "",
            "deadbeefcafe01",
        ),
    )
    conn.commit()
    conn.close()
    lib = ReferenceLibrary(ref_lib_root=ref_lib, db_path=db_path)
    lib.ensure_schema()
    return lib


def _mask_url() -> str:
    buf = io.BytesIO()
    Image.new("L", (8, 8), 255).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def test_commit_depth_tag_lock_preserves_source_and_writes_user_reviewed(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_file = "shoots/album_test/plates/001.jpg"
    draft = lib.commit_depth_tag(
        {
            "plate_id": "shoot:album_test:001.jpg",
            "source_table": "shoot_plates",
            "sha256": "deadbeefcafe01",
            "plate_file": plate_file,
            "act_group": "one_site_penetration",
            "act_site": "vaginal_single",
            "depth_level": 2,
            "quality_tier": "studio_ok",
            "review_status": "draft",
            "fluid_mask_data_url": _mask_url(),
        }
    )
    assert draft["review_status"] == "draft"
    assert draft["saved_masks"]["fluid"].startswith("maps/depth_tags/")
    assert (lib.ref_lib_root / draft["saved_masks"]["fluid"]).is_file()

    locked = lib.commit_depth_tag(
        {
            "plate_id": "shoot:album_test:001.jpg",
            "source_table": "shoot_plates",
            "sha256": "deadbeefcafe01",
            "plate_file": plate_file,
            "act_group": "one_site_penetration",
            "act_site": "vaginal_single",
            "depth_level": 4,
            "human_act": "one_site_penetration",
            "quality_tier": "gold_reference",
            "review_status": "locked",
        }
    )
    assert locked["review_status"] == "locked"
    assert locked["locked_export_file"].startswith("user_reviewed/vaginal_single/")
    assert (lib.ref_lib_root / locked["locked_export_file"]).is_file()
    assert (lib.ref_lib_root / plate_file).is_file()
    assert locked["stats"]["by_status"]["locked"] == 1


def test_commit_depth_tag_persists_human_act_card(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref_card")
    out = lib.commit_depth_tag(
        {
            "plate_id": "shoot:album_test:001.jpg",
            "plate_file": "shoots/album_test/plates/001.jpg",
            "sha256": "deadbeefcafe01",
            "human_act": "one_site_penetration",
            "insertion_site": "vaginal",
            "cast_scale": "couple",
            "fluid_presence": "visible",
            "fluid_sources": "single",
            "fluid_amount": "normal",
            "act_site": "vaginal_single",
            "depth_level": 3,
            "review_status": "draft",
        }
    )
    assert out["ok"] is True
    with lib.connect() as conn:
        row = conn.execute(
            "SELECT act_group, insertion_site, cast_scale, fluid_presence, "
            "fluid_sources, fluid_amount FROM plate_depth_tags WHERE plate_id = ?",
            ("shoot:album_test:001.jpg",),
        ).fetchone()
    assert row["act_group"] == "one_site_penetration"
    assert row["insertion_site"] == "vaginal"
    assert row["cast_scale"] == "couple"
    assert row["fluid_presence"] == "visible"
    assert row["fluid_sources"] == "single"
    assert row["fluid_amount"] == "normal"

    page = lib.depth_tagger_plates()
    plate = next(p for p in page.plates if p.id == "shoot:album_test:001.jpg")
    assert plate.cast_scale == "couple"
    assert plate.fluid_sources == "single"
    assert plate.fluid_amount == "normal"
    assert plate.insertion_site == "vaginal"


def test_commit_depth_tag_rejects_bad_depth(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref_bad")
    try:
        lib.commit_depth_tag(
            {
                "plate_id": "shoot:album_test:001.jpg",
                "plate_file": "shoots/album_test/plates/001.jpg",
                "depth_level": 9,
            }
        )
    except ValueError as exc:
        assert "depth_level" in str(exc)
    else:
        raise AssertionError("expected ValueError for depth_level")
