"""Read-model tests for Depth Tagger shoot progress and stored Human Act."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from PIL import Image

from reference_studio.library import ReferenceLibrary
from reference_studio.tagger_query import ShootCount, TaggerPlate

_SHARED_PLATE_FILE = "shoots/shared/plate.jpg"


def _library(tmp_path: Path) -> ReferenceLibrary:
    root = tmp_path / "ref"
    root.mkdir()
    plate = root / _SHARED_PLATE_FILE
    plate.parent.mkdir(parents=True)
    Image.new("RGB", (8, 8), (40, 20, 20)).save(plate, format="JPEG")
    db_path = root / "reference_library.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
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
        )
        """
    )
    rows = (
        ("north-tagged", "north", "solo", _SHARED_PLATE_FILE, "sha-north"),
        ("north-sibling", "north", "solo", _SHARED_PLATE_FILE, "sha-sibling"),
        ("south-only", "south", "oral", _SHARED_PLATE_FILE, "sha-south"),
        ("hollow-plate", "hollow", "solo", "shoots/hollow/plate.jpg", "sha-hollow"),
    )
    conn.executemany(
        "INSERT INTO shoot_plates VALUES (?, ?, ?, '', ?, '', '', '', ?)",
        rows,
    )
    conn.commit()
    conn.close()
    lib = ReferenceLibrary(ref_lib_root=root, db_path=db_path)
    lib.ensure_schema()
    with lib.connect() as conn:
        conn.execute(
            """
            INSERT INTO plate_depth_tags (
                plate_id, source_table, sha256, plate_file,
                review_status, updated_at
            ) VALUES (?, 'shoot_plates', ?, ?, 'draft', '2026-12-03T00:00:00Z')
            """,
            ("hollow-plate", "sha-hollow", "shoots/hollow/plate.jpg"),
        )
    return lib


def _shoot(lib: ReferenceLibrary, shoot_key: str) -> ShootCount:
    matches = [row for row in lib.depth_tagger_filters().shoots if row.shoot_key == shoot_key]
    assert len(matches) == 1
    return matches[0]


def test_shoot_progress_counts_only_plates_in_that_shoot(tmp_path: Path) -> None:
    lib = _library(tmp_path)
    lib.commit_depth_tag(
        {
            "plate_id": "north-tagged",
            "source_table": "shoot_plates",
            "sha256": "sha-north",
            "plate_file": _SHARED_PLATE_FILE,
            "human_act": "oral",
            "depth_level": 2,
            "act_site": "oral_single",
            "fluid_presence": "none",
            "review_status": "draft",
        }
    )

    north = _shoot(lib, "north")
    south = _shoot(lib, "south")
    hollow = _shoot(lib, "hollow")
    assert north.count == 2
    assert north.tagged_count == 1
    assert north.locked_count == 0
    assert south.tagged_count == 0
    assert south.locked_count == 0
    assert hollow.tagged_count == 0
    assert hollow.locked_count == 0

    lib.commit_depth_tag(
        {
            "plate_id": "north-tagged",
            "source_table": "shoot_plates",
            "sha256": "sha-north",
            "plate_file": _SHARED_PLATE_FILE,
            "human_act": "oral",
            "depth_level": 2,
            "act_site": "oral_single",
            "fluid_presence": "none",
            "review_status": "locked",
        }
    )

    north = _shoot(lib, "north")
    south = _shoot(lib, "south")
    assert north.tagged_count == 1
    assert north.locked_count == 1
    assert north.count == 2
    assert south.tagged_count == 0
    assert south.locked_count == 0


def _act_library(tmp_path: Path) -> ReferenceLibrary:
    root = tmp_path / "ref"
    root.mkdir()
    lock_file = root / "shoots" / "reel" / "lock.jpg"
    lock_file.parent.mkdir(parents=True)
    Image.new("RGB", (8, 8), (20, 40, 60)).save(lock_file, format="JPEG")
    db_path = root / "reference_library.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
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
        )
        """
    )
    conn.executemany(
        "INSERT INTO shoot_plates VALUES (?, 'reel', ?, '', ?, '', '', '', ?)",
        (
            ("draft-plate", "solo", "shoots/reel/draft.jpg", "sha-draft"),
            ("review-plate", "body_only", "shoots/reel/review.jpg", "sha-review"),
            ("lock-plate", "solo", "shoots/reel/lock.jpg", "sha-lock"),
            ("cleared-plate", "oral", "shoots/reel/cleared.jpg", "sha-cleared"),
            ("bare-plate", "hands_and_feet", "shoots/reel/bare.jpg", "sha-bare"),
        ),
    )
    conn.commit()
    conn.close()
    return ReferenceLibrary(ref_lib_root=root, db_path=db_path)


def _plate(lib: ReferenceLibrary, plate_id: str) -> TaggerPlate:
    matches = [row for row in lib.depth_tagger_plates().plates if row.id == plate_id]
    assert len(matches) == 1
    return matches[0]


def test_plate_list_returns_stored_human_act(tmp_path: Path) -> None:
    lib = _act_library(tmp_path)
    lib.commit_depth_tag(
        {
            "plate_id": "draft-plate",
            "source_table": "shoot_plates",
            "sha256": "sha-draft",
            "plate_file": "shoots/reel/draft.jpg",
            "human_act": "oral",
            "fluid_presence": "visible",
            "disposition": "",
            "review_status": "draft",
        }
    )
    lib.commit_depth_tag(
        {
            "plate_id": "review-plate",
            "source_table": "shoot_plates",
            "sha256": "sha-review",
            "plate_file": "shoots/reel/review.jpg",
            "human_act": "hands_and_feet",
            "review_status": "review_queue",
        }
    )
    lib.commit_depth_tag(
        {
            "plate_id": "lock-plate",
            "source_table": "shoot_plates",
            "sha256": "sha-lock",
            "plate_file": "shoots/reel/lock.jpg",
            "human_act": "one_site_penetration",
            "insertion_site": "vaginal",
            "act_site": "vaginal_single",
            "depth_level": 3,
            "fluid_presence": "none",
            "review_status": "locked",
        }
    )
    lib.commit_depth_tag(
        {
            "plate_id": "cleared-plate",
            "source_table": "shoot_plates",
            "sha256": "sha-cleared",
            "plate_file": "shoots/reel/cleared.jpg",
            "human_act": "",
            "review_status": "draft",
        }
    )

    draft = _plate(lib, "draft-plate")
    review = _plate(lib, "review-plate")
    locked = _plate(lib, "lock-plate")
    cleared = _plate(lib, "cleared-plate")
    bare = _plate(lib, "bare-plate")

    assert draft.act_group == "solo"
    assert draft.human_act == "oral"
    assert draft.training_act is None
    assert draft.fluid_presence == "visible"
    assert draft.disposition == ""
    assert draft.review_status == "draft"

    assert review.act_group == "body_only"
    assert review.human_act == "hands_and_feet"
    assert review.training_act is None
    assert review.review_status == "review_queue"
    assert review.disposition == ""
    assert review.fluid_presence == ""

    assert locked.act_group == "solo"
    assert locked.human_act == "one_site_penetration"
    assert locked.training_act == "one_site_penetration"
    assert locked.review_status == "locked"

    assert cleared.act_group == "oral"
    assert cleared.human_act == ""
    assert bare.act_group == "hands_and_feet"
    assert bare.human_act is None
