from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from reference_studio.quality import (  # noqa: E402
    build_quality_ledger,
    estimate_jpeg_quality,
    master_rank_key,
    measure_plate,
    pick_master,
)


def _jpeg(
    path: Path,
    color: tuple[int, int, int],
    quality: int,
    size: tuple[int, int] = (64, 96),
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="JPEG", quality=quality)


def test_q_est_ranks_higher_jpeg_quality_above_reencode(tmp_path: Path) -> None:
    high = tmp_path / "high.jpg"
    low = tmp_path / "low.jpg"
    _jpeg(high, (40, 80, 120), quality=92, size=(80, 120))
    _jpeg(low, (40, 80, 120), quality=40, size=(160, 240))
    high_m = measure_plate(high)
    low_m = measure_plate(low)
    assert high_m["q_est"] is not None and low_m["q_est"] is not None
    assert high_m["q_est"] > low_m["q_est"]
    # Resolution-first would pick the larger re-encode; locked rank must not.
    assert low_m["resolution"] > high_m["resolution"]
    winner = pick_master(
        [
            {**high_m, "present": True, "plate_file": "high.jpg"},
            {**low_m, "present": True, "plate_file": "low.jpg"},
        ]
    )
    assert winner is not None
    assert winner["plate_file"] == "high.jpg"
    assert master_rank_key(high_m) > master_rank_key(low_m)


def test_estimate_jpeg_quality_tracks_pillow_quality(tmp_path: Path) -> None:
    path = tmp_path / "q.jpg"
    _jpeg(path, (10, 20, 30), quality=85)
    metrics = measure_plate(path)
    assert metrics["q_est"] is not None
    assert abs(int(metrics["q_est"]) - 85) <= 8
    assert estimate_jpeg_quality([1] * 64) == 100


def test_quality_ledger_reports_missing_without_writing_db(tmp_path: Path) -> None:
    ref = tmp_path / "lib"
    present = ref / "shoots" / "album_1" / "plates" / "a.jpg"
    _jpeg(present, (12, 24, 36), quality=80)
    db = ref / "reference_library.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE shoot_plates (
            id TEXT, shoot_key TEXT, plate_file TEXT, sha256 TEXT,
            atlas_profile TEXT, width INTEGER, height INTEGER
        );
        CREATE TABLE plates (
            id TEXT, plate_file TEXT, sha256 TEXT, source_profile TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("1", "album_1", "shoots/album_1/plates/a.jpg", "", "x", 64, 96),
    )
    conn.execute(
        "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "2",
            "album_851261",
            "shoots/album_851261/plates/missing.jpg",
            "",
            "y",
            10,
            10,
        ),
    )
    conn.commit()
    conn.close()
    before = db.read_bytes()
    out = tmp_path / "out"
    summary = build_quality_ledger(ref_lib=ref, library_db=db, out_dir=out)
    assert summary["shoot_plates_present"] == 1
    assert summary["shoot_plates_missing"] == 1
    assert summary["missing_by_shoot"] == {"album_851261": 1}
    missing = json.loads((out / "p0_missing_files.json").read_text(encoding="utf-8"))
    assert missing["missing"][0]["plate_file"] == "shoots/album_851261/plates/missing.jpg"
    assert db.read_bytes() == before
