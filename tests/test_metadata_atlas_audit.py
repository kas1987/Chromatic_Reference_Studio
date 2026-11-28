"""Tests for reference_studio.audit metadata, Atlas linkage, and coverage audit."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from reference_studio.audit import (
    _classify_act_verdict,
    _load_default_atlas_profiles,
    _load_default_lora_entries,
    cli_main,
    run_metadata_atlas_audit,
)


def test_classify_act_verdict_distinguishes_depth_short_skewed_and_overkill() -> None:
    assert _classify_act_verdict(unique_count=250, depth_pct=60.0, top_share_pct=20.0) == "HEALTHY"
    assert (
        _classify_act_verdict(unique_count=500, depth_pct=20.0, top_share_pct=20.0)
        == "DEPTH_SHORT"
    )
    assert _classify_act_verdict(unique_count=305, depth_pct=55.0, top_share_pct=44.6) == "SKEWED"
    assert _classify_act_verdict(unique_count=800, depth_pct=60.0, top_share_pct=15.0) == "OVERKILL"


def test_metadata_atlas_audit_links_profiles_and_finds_multi_use(tmp_path: Path) -> None:
    ref_lib = tmp_path / "ref_lib"
    shoot_dir = ref_lib / "shoots" / "pornpics_999"
    shoot_dir.mkdir(parents=True)
    (shoot_dir / "scrape_meta.json").write_text(
        json.dumps({"shoot_key": "pornpics_999", "title": "Kayden Kross facial after doggy"}),
        encoding="utf-8",
    )

    db_path = ref_lib / "reference_library.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE shoots (
            album_id INTEGER,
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
        CREATE TABLE shoot_plates (
            id TEXT PRIMARY KEY,
            shoot_key TEXT,
            act_group TEXT,
            visual_act TEXT,
            plate_file TEXT,
            pose_file TEXT,
            depth_file TEXT,
            outline_file TEXT,
            sha256 TEXT,
            atlas_profile TEXT,
            tags_json TEXT,
            axes_json TEXT
        );
        CREATE TABLE plates (
            id TEXT PRIMARY KEY,
            source_profile TEXT,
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
        "INSERT INTO shoots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            1,
            "pornpics_999",
            "Kayden Kross takes a facial after doggystyle",
            "ingested",
            2,
            2,
            "fluid_result",
            '["fluid_result", "one_site_penetration", "facial_cumshot"]',
            "shoots/pornpics_999",
            "",
        ),
    )
    conn.execute(
        "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "sp:1",
            "pornpics_999",
            "fluid_result",
            "ejaculation_on_face",
            "shoots/pornpics_999/01.jpg",
            "",
            "shoots/pornpics_999/01_depth.png",
            "",
            "sha_kk_1",
            "kayden_kross",
            "[]",
            "{}",
        ),
    )
    # Duplicate SHA in catalog + distinct unlinked performer plate
    conn.execute(
        "INSERT INTO plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("p:dup", "kayden_kross", "fluid_result", "", "cat/01.jpg", "", "", "", "sha_kk_1"),
    )
    conn.execute(
        "INSERT INTO plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "p:2",
            "eva_elfie",
            "one_site_penetration",
            "vaginal_penetration",
            "cat/02.jpg",
            "",
            "",
            "",
            "sha_ee_2",
        ),
    )
    conn.commit()
    conn.close()

    report = run_metadata_atlas_audit(
        ref_lib_root=ref_lib,
        db_path=db_path,
        atlas_profiles=[("kayden_kross", "Kayden Kross"), ("mila_azul", "Mila Azul")],
        lora_entries=[("eva_elfie", "Krea2\\eva_elfie.safetensors")],
    )

    s = report["summary"]
    assert s["total_rows"] == 3
    assert s["unique_sha_count"] == 2
    assert s["atlas_linked_sha"] == 1
    assert s["lora_linked_sha"] == 1
    assert s["multi_use_sha"] == 1
    assert report["multi_use_matrix"][0]["primary"] == "fluid_result"
    assert report["multi_use_matrix"][0]["secondary"] == "one_site_penetration"

    # Verify plate_metadata_audit table populated
    with sqlite3.connect(str(db_path)) as c:
        rows = c.execute(
            "SELECT plate_id, atlas_linked, is_multi_use, secondary_acts_json "
            "FROM plate_metadata_audit ORDER BY plate_id"
        ).fetchall()
    assert len(rows) == 3
    by_id = {r[0]: r for r in rows}
    assert by_id["sp:1"][1] == 1
    assert by_id["sp:1"][2] == 1
    assert "one_site_penetration" in json.loads(by_id["sp:1"][3])
    assert Path(report["markdown_path"]).is_file()
    assert Path(report["json_path"]).is_file()


def test_audit_cli_and_local_atlas_lora_discovery(tmp_path: Path, capsys) -> None:
    atlas_root = tmp_path / "atlas"
    lr_dir = atlas_root / "kayden_kross" / "media" / "images" / "lane_review" / "Face"
    lr_dir.mkdir(parents=True)
    (lr_dir / "01.jpg").write_bytes(b"img")
    prof_dir = atlas_root / "kayden_kross" / "metadata" / "profile"
    prof_dir.mkdir(parents=True)
    (prof_dir / "CHARACTER_PROFILE.json").write_text(
        json.dumps({"character_name": "Kayden Kross"}),
        encoding="utf-8",
    )
    # Hidden directory and empty lane_review should be ignored
    (atlas_root / ".hidden").mkdir()
    (atlas_root / "empty_prof" / "media" / "images" / "lane_review").mkdir(parents=True)

    profiles = _load_default_atlas_profiles(atlas_root)
    assert profiles == [("kayden_kross", "Kayden Kross")]

    loras_root = tmp_path / "loras"
    rly_char = loras_root / "Krea2" / "characters" / "RLY_Thot" / "Eva_Elfie"
    rly_char.mkdir(parents=True)
    (rly_char / "eva_elfie_v1.safetensors").write_bytes(b"weights")
    loras = _load_default_lora_entries(loras_root)
    assert any(name == "Eva_Elfie" for name, _ in loras)

    ref_lib = tmp_path / "ref_lib"
    ref_lib.mkdir()
    db_path = ref_lib / "reference_library.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE plates (
                id TEXT PRIMARY KEY,
                source_profile TEXT,
                act_group TEXT,
                visual_act TEXT,
                plate_file TEXT,
                pose_file TEXT,
                depth_file TEXT,
                outline_file TEXT,
                sha256 TEXT
            );
            INSERT INTO plates VALUES (
                'p:1', 'kayden_kross', 'body_only', '', 'cat/01.jpg', '', '', '', 'sha1'
            );
            """
        )

    rc = cli_main(
        [
            "--root",
            str(ref_lib),
            "--db",
            str(db_path),
            "--atlas-root",
            str(atlas_root),
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["atlas_profile_count"] == 1
    assert payload["summary"]["atlas_linked_sha"] == 1
