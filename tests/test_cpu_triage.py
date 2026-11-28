"""Tests for reference_studio.triage."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from reference_studio.triage import cli_main, run_cpu_triage


def _seed_triage_db(tmp_path: Path) -> tuple[Path, Path]:
    ref_lib = tmp_path / "ref_lib"
    shoot_dir = ref_lib / "shoots" / "album_1" / "plates"
    shoot_dir.mkdir(parents=True)

    # Frame 1: >512px crisp checkerboard/lines (exercises >max_edge resize path)
    img1 = Image.new("RGB", (640, 640), (40, 40, 40))
    draw1 = ImageDraw.Draw(img1)
    for x in range(16, 624, 16):
        draw1.line([(x, 10), (x, 630)], fill=(230, 230, 230), width=4)
    draw1.rectangle([120, 120, 500, 500], outline=(240, 80, 80), width=6)
    img1.save(shoot_dir / "001.jpg", format="JPEG", quality=95)

    # Frame 2: near-identical burst frame (tiny 1-pixel dot change)
    img2 = img1.copy()
    ImageDraw.Draw(img2).point((5, 5), fill=(255, 255, 255))
    img2.save(shoot_dir / "002.jpg", format="JPEG", quality=95)

    # Frame 3: distinct gradient (blurry / low Laplacian variance)
    grad = np.linspace(30, 120, 256, dtype=np.uint8)[None, :]
    img3 = Image.fromarray(np.repeat(grad, 256, axis=0), mode="L").convert("RGB")
    img3.save(shoot_dir / "003.jpg", format="JPEG", quality=95)

    db_path = ref_lib / "reference_library.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE shoot_plates (
            id TEXT PRIMARY KEY,
            shoot_key TEXT,
            act_group TEXT,
            plate_file TEXT,
            depth_file TEXT,
            sha256 TEXT
        );
        CREATE TABLE plate_metadata_audit (
            plate_id TEXT PRIMARY KEY,
            source_table TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            primary_act_group TEXT
        );
        """
    )
    rows = [
        ("sp:1", "album_1", "one_site_penetration", "shoots/album_1/plates/001.jpg", "", "sha1"),
        ("sp:2", "album_1", "one_site_penetration", "shoots/album_1/plates/002.jpg", "", "sha2"),
        ("sp:3", "album_1", "one_site_penetration", "shoots/album_1/plates/003.jpg", "", "sha3"),
    ]
    for pid, sk, ag, pf, df, sha in rows:
        conn.execute(
            "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?)",
            (pid, sk, ag, pf, df, sha),
        )
        conn.execute(
            "INSERT INTO plate_metadata_audit VALUES (?, 'shoot_plates', ?, ?)",
            (pid, sha, ag),
        )
    conn.commit()
    conn.close()
    return ref_lib, db_path


def test_cpu_triage_flags_near_dup_bursts_and_low_sharpness(tmp_path: Path) -> None:
    ref_lib, db_path = _seed_triage_db(tmp_path)

    res = run_cpu_triage(
        ref_lib_root=ref_lib,
        db_path=db_path,
        dhash_threshold=5,
        sharpness_floor=80.0,
    )
    assert res["total_unique_scanned"] == 3
    assert res["counts"]["keep"] == 1
    assert res["counts"]["near_dup_burst"] == 1
    assert res["counts"]["low_sharpness"] == 1

    with sqlite3.connect(str(db_path)) as c:
        flags = dict(
            c.execute("SELECT plate_id, cpu_triage_flag FROM plate_metadata_audit").fetchall()
        )
        near_of = c.execute(
            "SELECT near_dup_of FROM plate_metadata_audit WHERE plate_id = 'sp:2'"
        ).fetchone()[0]
    assert flags == {"sp:1": "keep", "sp:2": "near_dup_burst", "sp:3": "low_sharpness"}
    assert near_of == "sp:1"


def test_cpu_triage_cli_main_writes_summary(tmp_path: Path, capsys: object) -> None:
    ref_lib, db_path = _seed_triage_db(tmp_path)

    exit_code = cli_main(
        [
            "--ref-lib",
            str(ref_lib),
            "--db",
            str(db_path),
            "--dhash-threshold",
            "5",
            "--sharpness-floor",
            "80.0",
        ]
    )
    assert exit_code == 0
    summary_path = ref_lib / "cpu_triage_summary.json"
    assert summary_path.is_file()
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["total_unique_scanned"] == 3
    assert summary["counts"] == {"keep": 1, "near_dup_burst": 1, "low_sharpness": 1}
