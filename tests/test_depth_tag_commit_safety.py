"""Safety seams for ReferenceLibrary.commit_depth_tag and POST /api/tag."""

from __future__ import annotations

import base64
import io
import os
import sqlite3
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

from reference_studio.library import (
    ReferenceLibrary,
    is_training_act_locked,
    resolve_training_act,
)
from reference_studio.server import create_app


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


def _row(lib: ReferenceLibrary, plate_id: str) -> sqlite3.Row:
    conn = lib.connect()
    try:
        return conn.execute(
            "SELECT * FROM plate_depth_tags WHERE plate_id = ?",
            (plate_id,),
        ).fetchone()
    finally:
        conn.close()


def _good_lock(lib: ReferenceLibrary) -> dict:
    return lib.commit_depth_tag(
        {
            "plate_id": "shoot:album_test:001.jpg",
            "source_table": "shoot_plates",
            "sha256": "deadbeefcafe01",
            "plate_file": "shoots/album_test/plates/001.jpg",
            "human_act": "one_site_penetration",
            "act_site": "vaginal_single",
            "depth_level": 3,
            "insertion_site": "vaginal",
            "cast_scale": "couple",
            "fluid_presence": "visible",
            "fluid_sources": "single",
            "fluid_amount": "normal",
            "quality_tier": "gold_reference",
            "review_status": "locked",
            "fluid_mask_data_url": _mask_url(),
        }
    )


def test_rejected_human_act_card_leaves_mask_lock_and_row(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    locked = _good_lock(lib)
    mask_rel = locked["saved_masks"]["fluid"]
    lock_rel = locked["locked_export_file"]
    mask_path = lib.ref_lib_root / mask_rel
    lock_path = lib.ref_lib_root / lock_rel
    before = _row(lib, "shoot:album_test:001.jpg")
    assert mask_path.is_file()
    assert lock_path.is_file()

    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": "shoot:album_test:001.jpg",
                "source_table": "shoot_plates",
                "sha256": "deadbeefcafe01",
                "plate_file": "shoots/album_test/plates/001.jpg",
                "human_act": "not_an_act",
                "act_site": "vaginal_single",
                "depth_level": 3,
                "review_status": "draft",
                "fluid_mask_data_url": "",
            }
        )

    assert mask_path.is_file()
    assert lock_path.is_file()
    after = _row(lib, "shoot:album_test:001.jpg")
    assert after["act_group"] == "one_site_penetration"
    assert after["fluid_mask_file"] == mask_rel
    assert after["locked_export_file"] == lock_rel
    assert after["review_status"] == "locked"
    assert after["fluid_presence"] == before["fluid_presence"]
    assert after["insertion_site"] == "vaginal"
    assert after["updated_at"] == before["updated_at"]


def test_non_png_mask_is_rejected_and_inserts_nothing(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (1, 2, 3)).save(buf, format="JPEG")
    jpeg_url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": "shoot:album_test:001.jpg",
                "plate_file": "shoots/album_test/plates/001.jpg",
                "sha256": "deadbeefcafe01",
                "human_act": "solo",
                "review_status": "draft",
                "fluid_mask_data_url": jpeg_url,
            }
        )
    assert _row(lib, "shoot:album_test:001.jpg") is None
    assert list((lib.ref_lib_root / "maps" / "depth_tags").glob("*")) == []


def test_oversized_mask_payload_is_rejected(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    huge = "data:image/png;base64," + ("A" * (16 * 1024 * 1024 + 1))
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": "shoot:album_test:001.jpg",
                "plate_file": "shoots/album_test/plates/001.jpg",
                "human_act": "solo",
                "fluid_mask_data_url": huge,
            }
        )
    assert _row(lib, "shoot:album_test:001.jpg") is None


def _assert_closed(connections: list[sqlite3.Connection]) -> None:
    assert connections
    for conn in connections:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


def test_commit_closes_db_connection_on_success_and_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = _seed(tmp_path / "ref")
    opened: list[sqlite3.Connection] = []
    real_connect = lib.connect

    def _track() -> sqlite3.Connection:
        conn = real_connect()
        opened.append(conn)
        return conn

    monkeypatch.setattr(lib, "connect", _track)
    lib.commit_depth_tag(
        {
            "plate_id": "shoot:album_test:001.jpg",
            "plate_file": "shoots/album_test/plates/001.jpg",
            "sha256": "deadbeefcafe01",
            "human_act": "solo",
            "review_status": "draft",
        }
    )
    _assert_closed(opened)
    opened.clear()
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": "shoot:album_test:001.jpg",
                "plate_file": "shoots/album_test/plates/001.jpg",
                "human_act": "not_an_act",
            }
        )
    _assert_closed(opened)


def test_decompression_bomb_mask_is_rejected(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    sig = b"\x89PNG\r\n\x1a\n"
    width = (100_000).to_bytes(4, "big")
    height = (100_000).to_bytes(4, "big")
    chunk = width + height + bytes([8, 0, 0, 0, 0])
    blob = sig + len(chunk).to_bytes(4, "big") + b"IHDR" + chunk + b"\x00\x00\x00\x00"
    bomb = "data:image/png;base64," + base64.b64encode(blob).decode("ascii")
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": "shoot:album_test:001.jpg",
                "plate_file": "shoots/album_test/plates/001.jpg",
                "human_act": "solo",
                "fluid_mask_data_url": bomb,
            }
        )
    assert _row(lib, "shoot:album_test:001.jpg") is None


def test_invalid_base64_mask_is_rejected(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": "shoot:album_test:001.jpg",
                "plate_file": "shoots/album_test/plates/001.jpg",
                "human_act": "solo",
                "fluid_mask_data_url": "data:image/png;base64,****",
            }
        )
    assert _row(lib, "shoot:album_test:001.jpg") is None


async def test_post_tag_maps_file_and_database_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = tmp_path / "ref"

    def _boom(self: ReferenceLibrary, body: dict) -> dict:
        del self
        if body.get("boom") == "os":
            raise OSError(32, "file in use")
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(ReferenceLibrary, "commit_depth_tag", _boom)
    app = create_app(db_path=ref / "reference_library.db", ref_lib_root=ref)
    async with TestClient(TestServer(app)) as client:
        for kind, needle in (("os", "file in use"), ("sql", "database is locked")):
            resp = await client.post(
                "/api/tag",
                json={
                    "plate_id": "shoot:album_test:001.jpg",
                    "plate_file": "shoots/album_test/plates/001.jpg",
                    "boom": kind,
                },
            )
            assert resp.status in (400, 409)
            payload = await resp.json()
            assert needle in payload["error"]


async def test_post_tag_stays_loopback_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = tmp_path / "ref"
    app = create_app(db_path=ref / "reference_library.db", ref_lib_root=ref)
    monkeypatch.setattr(
        "reference_studio.server.is_loopback_remote", lambda _remote: False
    )
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/tag",
            json={
                "plate_id": "shoot:album_test:001.jpg",
                "plate_file": "shoots/album_test/plates/001.jpg",
                "human_act": "solo",
            },
        )
        assert resp.status == 403
        assert (await resp.json())["error"] == "Loopback clients only"


def _add_plate(lib: ReferenceLibrary, plate_id: str, plate_file: str, sha256: str) -> None:
    dest = lib.ref_lib_root / plate_file
    dest.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), (20, 80, 40)).save(dest, format="JPEG")
    conn = lib.connect()
    try:
        conn.execute(
            "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                plate_id,
                "album_test",
                "solo",
                "solo",
                plate_file,
                "",
                "",
                "",
                sha256,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _solo_lock(plate_id: str, plate_file: str, sha256: str, *, clear_mask: bool = False) -> dict:
    body = {
        "plate_id": plate_id,
        "source_table": "shoot_plates",
        "sha256": sha256,
        "plate_file": plate_file,
        "human_act": "solo",
        "act_site": "non_penetrative",
        "depth_level": 1,
        "quality_tier": "studio_ok",
        "review_status": "locked",
    }
    if clear_mask:
        body["fluid_mask_data_url"] = ""
        body["review_status"] = "draft"
    else:
        body["fluid_mask_data_url"] = _mask_url()
    return body


def test_clearing_one_plate_keeps_the_other_mask_and_reviewed_file(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    _add_plate(
        lib,
        "shoot:album_test:002.jpg",
        "shoots/album_test/plates/002.jpg",
        "deadbeefcafe02",
    )
    first = lib.commit_depth_tag(
        _solo_lock(
            "shoot:album_test:001.jpg",
            "shoots/album_test/plates/001.jpg",
            "deadbeefcafe01",
        )
    )
    second = lib.commit_depth_tag(
        _solo_lock(
            "shoot:album_test:002.jpg",
            "shoots/album_test/plates/002.jpg",
            "deadbeefcafe02",
        )
    )
    assert first["saved_masks"]["fluid"] != second["saved_masks"]["fluid"]
    assert first["locked_export_file"] != second["locked_export_file"]
    lib.commit_depth_tag(
        _solo_lock(
            "shoot:album_test:001.jpg",
            "shoots/album_test/plates/001.jpg",
            "deadbeefcafe01",
            clear_mask=True,
        )
    )
    assert not (lib.ref_lib_root / first["saved_masks"]["fluid"]).exists()
    assert (lib.ref_lib_root / second["saved_masks"]["fluid"]).is_file()
    assert (lib.ref_lib_root / second["locked_export_file"]).is_file()


def test_resave_updates_plate_file_source_table_and_sha256(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "source_table": "shoot_plates",
            "sha256": "deadbeefcafe01",
            "plate_file": "shoots/album_test/plates/001.jpg",
            "human_act": "solo",
            "review_status": "draft",
        }
    )
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "source_table": "plates",
            "sha256": "abc123updated",
            "plate_file": "shoots/album_test/plates/001-renamed.jpg",
            "review_status": "draft",
        }
    )
    row = _row(lib, plate_id)
    assert row["plate_file"] == "shoots/album_test/plates/001-renamed.jpg"
    assert row["source_table"] == "plates"
    assert row["sha256"] == "abc123updated"


def test_commit_refuses_a_different_live_plate_and_returns_written_id(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    _add_plate(
        lib,
        "shoot:album_test:002.jpg",
        "shoots/album_test/plates/002.jpg",
        "cafef00d0002",
    )
    saved = lib.commit_depth_tag(
        {
            "plate_id": "shoot:album_test:002.jpg",
            "source_table": "shoot_plates",
            "sha256": "cafef00d0002",
            "plate_file": "shoots/album_test/plates/001.jpg",
            "human_act": "solo",
            "notes": "kept",
            "review_status": "draft",
        }
    )
    assert saved["plate_id"] == "shoot:album_test:002.jpg"
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": "shoot:album_test:001.jpg",
                "source_table": "shoot_plates",
                "sha256": "deadbeefcafe01",
                "plate_file": "shoots/album_test/plates/001.jpg",
                "human_act": "oral",
                "notes": "stolen",
                "review_status": "draft",
            }
        )
    other = _row(lib, "shoot:album_test:002.jpg")
    assert other["act_group"] == "solo"
    assert other["notes"] == "kept"
    assert other["plate_file"] == "shoots/album_test/plates/001.jpg"
    assert _row(lib, "shoot:album_test:001.jpg") is None


def test_broken_secondary_acts_payload_keeps_the_stored_list(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": "shoots/album_test/plates/001.jpg",
            "sha256": "deadbeefcafe01",
            "human_act": "solo",
            "confirmed_secondary_acts_json": ["oral", "hands_and_feet"],
            "review_status": "draft",
        }
    )
    for bad in ({"bad": True}, "not-json", '"oral"'):
        with pytest.raises(ValueError):
            lib.commit_depth_tag(
                {
                    "plate_id": plate_id,
                    "plate_file": "shoots/album_test/plates/001.jpg",
                    "human_act": "body_only",
                    "confirmed_secondary_acts_json": bad,
                    "review_status": "draft",
                }
            )
        row = _row(lib, plate_id)
        assert row["confirmed_secondary_acts_json"] == '["hands_and_feet", "oral"]'
        assert row["act_group"] == "solo"


def test_omitted_card_fields_stay_and_empty_string_clears_one(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": "shoots/album_test/plates/001.jpg",
            "human_act": "one_site_penetration",
            "insertion_site": "vaginal",
            "cast_scale": "couple",
            "fluid_presence": "visible",
            "fluid_sources": "single",
            "fluid_amount": "normal",
            "act_site": "vaginal_single",
            "depth_level": 2,
            "review_status": "draft",
        }
    )
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": "shoots/album_test/plates/001.jpg",
            "notes": "second pass",
            "review_status": "draft",
        }
    )
    kept = _row(lib, plate_id)
    assert kept["act_group"] == "one_site_penetration"
    assert kept["fluid_presence"] == "visible"
    assert kept["insertion_site"] == "vaginal"
    assert kept["cast_scale"] == "couple"
    assert kept["fluid_sources"] == "single"
    assert kept["fluid_amount"] == "normal"
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": "shoots/album_test/plates/001.jpg",
            "cast_scale": "",
            "review_status": "draft",
        }
    )
    cleared = _row(lib, plate_id)
    assert cleared["cast_scale"] == ""
    assert cleared["fluid_presence"] == "visible"
    assert cleared["insertion_site"] == "vaginal"
    assert cleared["fluid_sources"] == "single"
    assert cleared["fluid_amount"] == "normal"
    assert cleared["act_group"] == "one_site_penetration"


def test_reject_and_archive_clear_the_human_act_card(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    for disposition in ("reject", "archive"):
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": "shoots/album_test/plates/001.jpg",
                "human_act": "one_site_penetration",
                "insertion_site": "anal",
                "cast_scale": "gang",
                "fluid_presence": "visible",
                "fluid_sources": "multi",
                "fluid_amount": "excess",
                "review_status": "draft",
            }
        )
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": "shoots/album_test/plates/001.jpg",
                "disposition": disposition,
                "human_act": "oral",
                "fluid_presence": "visible",
                "review_status": "draft",
            }
        )
        row = _row(lib, plate_id)
        assert row["disposition"] == disposition
        assert row["act_group"] == ""
        assert row["fluid_presence"] == ""
        assert row["insertion_site"] == ""
        assert row["cast_scale"] == ""
        assert row["fluid_sources"] == ""
        assert row["fluid_amount"] == ""


def test_fluid_subject_pairs_only_with_fluid_result(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    plate_file = "shoots/album_test/plates/001.jpg"
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": plate_file,
                "human_act": "fluid_result",
                "review_status": "draft",
            }
        )
    assert _row(lib, plate_id) is None
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": plate_file,
                "human_act": "solo",
                "fluid_presence": "subject",
                "review_status": "draft",
            }
        )
    assert _row(lib, plate_id) is None
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": plate_file,
                "fluid_presence": "subject",
                "review_status": "draft",
            }
        )
    assert _row(lib, plate_id) is None
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "fluid_result",
            "fluid_presence": "subject",
            "review_status": "draft",
        }
    )
    row = _row(lib, plate_id)
    assert row["act_group"] == "fluid_result"
    assert row["fluid_presence"] == "subject"


def test_insertion_site_only_for_one_site_penetration(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    plate_file = "shoots/album_test/plates/001.jpg"
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": plate_file,
                "human_act": "oral",
                "insertion_site": "vaginal",
                "review_status": "draft",
            }
        )
    assert _row(lib, plate_id) is None
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": plate_file,
                "insertion_site": "anal",
                "review_status": "draft",
            }
        )
    assert _row(lib, plate_id) is None
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "one_site_penetration",
            "insertion_site": "anal",
            "review_status": "draft",
        }
    )
    row = _row(lib, plate_id)
    assert row["act_group"] == "one_site_penetration"
    assert row["insertion_site"] == "anal"


def test_fluid_volume_needs_source_and_amount_together(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    plate_file = "shoots/album_test/plates/001.jpg"
    for partial in (
        {"fluid_presence": "visible", "fluid_sources": "single"},
        {"fluid_presence": "visible", "fluid_amount": "normal"},
        {"fluid_presence": "none", "fluid_sources": "single", "fluid_amount": "normal"},
        {"fluid_sources": "multi", "fluid_amount": "excess"},
    ):
        with pytest.raises(ValueError):
            lib.commit_depth_tag(
                {
                    "plate_id": plate_id,
                    "plate_file": plate_file,
                    "human_act": "solo",
                    "review_status": "draft",
                    **partial,
                }
            )
        assert _row(lib, plate_id) is None
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "solo",
            "fluid_presence": "visible",
            "fluid_sources": "single",
            "fluid_amount": "normal",
            "review_status": "draft",
        }
    )
    row = _row(lib, plate_id)
    assert row["fluid_presence"] == "visible"
    assert row["fluid_sources"] == "single"
    assert row["fluid_amount"] == "normal"
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "fluid_sources": "",
            "fluid_amount": "",
            "review_status": "draft",
        }
    )
    cleared = _row(lib, plate_id)
    assert cleared["fluid_presence"] == "visible"
    assert cleared["fluid_sources"] == ""
    assert cleared["fluid_amount"] == ""


def test_unknown_tokens_and_noncanonical_act_insert_no_row(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    plate_file = "shoots/album_test/plates/001.jpg"
    rejected = (
        {"human_act": "not_an_act"},
        {"human_act": "solo", "fluid_presence": "soaked"},
        {"human_act": "solo", "disposition": "maybe"},
        {"human_act": "one_site_penetration", "insertion_site": "urethral"},
        {"human_act": "solo", "act_site": "sideways"},
        {"human_act": "solo", "cast_scale": "army"},
    )
    for extra in rejected:
        with pytest.raises(ValueError):
            lib.commit_depth_tag(
                {
                    "plate_id": plate_id,
                    "plate_file": plate_file,
                    "review_status": "draft",
                    **extra,
                }
            )
        assert _row(lib, plate_id) is None


def test_second_commit_replaces_the_act_and_a_third_keeps_it(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    plate_file = "shoots/album_test/plates/001.jpg"
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "oral",
            "review_status": "draft",
        }
    )
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "solo",
            "review_status": "draft",
        }
    )
    assert _row(lib, plate_id)["act_group"] == "solo"
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "act_group": "one_site_penetration",
            "notes": "third",
            "review_status": "draft",
        }
    )
    assert _row(lib, plate_id)["act_group"] == "solo"
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "corrected_act_group": "hands_and_feet",
            "review_status": "draft",
        }
    )
    assert _row(lib, plate_id)["act_group"] == "hands_and_feet"
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "review_status": "draft",
        }
    )
    assert _row(lib, plate_id)["act_group"] == "hands_and_feet"


def test_lock_without_a_canonical_act_writes_no_export(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    plate_file = "shoots/album_test/plates/001.jpg"
    locked = lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "sha256": "deadbeefcafe01",
            "human_act": "solo",
            "act_site": "non_penetrative",
            "depth_level": 1,
            "quality_tier": "studio_ok",
            "review_status": "locked",
        }
    )
    lock_path = lib.ref_lib_root / locked["locked_export_file"]
    assert lock_path.is_file()
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": plate_file,
                "human_act": "",
                "act_site": "non_penetrative",
                "depth_level": 1,
                "review_status": "locked",
            }
        )
    assert lock_path.is_file()
    assert _row(lib, plate_id)["act_group"] == "solo"
    assert _row(lib, plate_id)["locked_export_file"] == locked["locked_export_file"]
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": plate_file,
                "human_act": "fluid_result",
                "review_status": "locked",
            }
        )
    reviewed = lib.ref_lib_root / "user_reviewed"
    exports = [p for p in reviewed.rglob("*") if p.is_file()] if reviewed.exists() else []
    assert exports == [lock_path]
    assert _row(lib, plate_id)["act_group"] == "solo"


def _training_act(row: sqlite3.Row) -> str | None:
    return resolve_training_act(
        act_group=row["act_group"],
        review_status=row["review_status"],
        confidence_tier=row["confidence_tier"],
        disposition=row["disposition"],
        quality_tier=row["quality_tier"],
    )


def test_only_a_complete_lock_is_a_training_act(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    plate_file = "shoots/album_test/plates/001.jpg"
    source = lib.ref_lib_root / plate_file
    locked = lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "sha256": "deadbeefcafe01",
            "human_act": "solo",
            "act_site": "non_penetrative",
            "depth_level": 1,
            "quality_tier": "gold_reference",
            "review_status": "locked",
        }
    )
    row = _row(lib, plate_id)
    export = lib.ref_lib_root / locked["locked_export_file"]
    assert row["confidence_tier"] == "locked_human"
    assert is_training_act_locked(row["review_status"], row["confidence_tier"]) is True
    assert _training_act(row) == "solo"
    assert locked["locked_export_file"].startswith("user_reviewed/non_penetrative/")
    assert source.is_file()
    assert export.is_file()
    assert os.path.samefile(source, export)
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "solo",
            "act_site": "non_penetrative",
            "depth_level": 1,
            "quality_tier": "reject_bad",
            "review_status": "locked",
        }
    )
    rejected = _row(lib, plate_id)
    assert rejected["confidence_tier"] == "verified_cpu"
    assert rejected["quality_tier"] == "reject_bad"
    assert _training_act(rejected) is None
    assert rejected["locked_export_file"].startswith("user_reviewed/_rejected/")
    assert source.is_file()
    assert (lib.ref_lib_root / rejected["locked_export_file"]).is_file()
    assert os.path.samefile(source, lib.ref_lib_root / rejected["locked_export_file"])
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "disposition": "archive",
            "act_site": "non_penetrative",
            "depth_level": 1,
            "quality_tier": "studio_ok",
            "review_status": "locked",
        }
    )
    archived = _row(lib, plate_id)
    assert archived["disposition"] == "archive"
    assert archived["act_group"] == ""
    assert archived["confidence_tier"] == "verified_cpu"
    assert _training_act(archived) is None
    assert source.is_file()
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "solo",
            "disposition": "reject",
            "act_site": "non_penetrative",
            "depth_level": 1,
            "quality_tier": "studio_ok",
            "review_status": "locked",
        }
    )
    refused = _row(lib, plate_id)
    assert refused["disposition"] == "reject"
    assert refused["act_group"] == ""
    assert refused["confidence_tier"] == "verified_cpu"
    assert _training_act(refused) is None
    assert source.is_file()


def test_supersedes_id_is_empty_until_a_previous_record_exists(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    plate_file = "shoots/album_test/plates/001.jpg"
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "solo",
            "review_status": "draft",
        }
    )
    first = _row(lib, plate_id)
    assert first["supersedes_id"] == ""
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "notes": "again",
            "review_status": "draft",
        }
    )
    second = _row(lib, plate_id)
    assert second["supersedes_id"] == "shoot:album_test:001.jpg"
    assert second["act_group"] == "solo"


def test_commit_rejects_a_depth_the_site_does_not_allow(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    plate_file = "shoots/album_test/plates/001.jpg"
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "solo",
            "act_site": "non_penetrative",
            "depth_level": 1,
            "review_status": "draft",
        }
    )
    for site, depth in (
        ("non_penetrative", 2),
        ("oral_single", 4),
        ("oral_single", 5),
    ):
        with pytest.raises(ValueError):
            lib.commit_depth_tag(
                {
                    "plate_id": plate_id,
                    "plate_file": plate_file,
                    "human_act": "solo",
                    "act_site": site,
                    "depth_level": depth,
                    "review_status": "draft",
                }
            )
        row = _row(lib, plate_id)
        assert row["act_site"] == "non_penetrative"
        assert row["depth_level"] == 1
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "oral",
            "act_site": "oral_single",
            "depth_level": 3,
            "review_status": "draft",
        }
    )
    oral = _row(lib, plate_id)
    assert oral["act_site"] == "oral_single"
    assert oral["depth_level"] == 3
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "solo",
            "act_site": "",
            "depth_level": 5,
            "review_status": "draft",
        }
    )
    open_site = _row(lib, plate_id)
    assert open_site["act_site"] == ""
    assert open_site["depth_level"] == 5


def test_commit_rejects_a_secondary_act_the_site_forbids(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    plate_file = "shoots/album_test/plates/001.jpg"
    lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "one_site_penetration",
            "insertion_site": "vaginal",
            "act_site": "vaginal_single",
            "depth_level": 2,
            "confirmed_secondary_acts_json": ["oral"],
            "review_status": "draft",
        }
    )
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": plate_file,
                "human_act": "one_site_penetration",
                "insertion_site": "vaginal",
                "act_site": "vaginal_single",
                "depth_level": 2,
                "confirmed_secondary_acts_json": ["multi_insertion", "oral"],
                "review_status": "draft",
            }
        )
    assert _row(lib, plate_id)["confirmed_secondary_acts_json"] == '["oral"]'
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": plate_file,
                "human_act": "one_site_penetration",
                "insertion_site": "vaginal",
                "act_site": "vaginal_single",
                "depth_level": 2,
                "confirmed_secondary_acts_json": ["one_site_penetration"],
                "review_status": "draft",
            }
        )
    assert _row(lib, plate_id)["confirmed_secondary_acts_json"] == '["oral"]'
    assert _row(lib, plate_id)["act_group"] == "one_site_penetration"


def test_invalid_mask_does_not_write_or_delete_sibling_masks(tmp_path: Path) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    plate_file = "shoots/album_test/plates/001.jpg"
    saved = lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "solo",
            "review_status": "draft",
            "fluid_mask_data_url": _mask_url(),
        }
    )
    fluid_path = lib.ref_lib_root / saved["saved_masks"]["fluid"]
    assert fluid_path.is_file()
    jpeg = io.BytesIO()
    Image.new("RGB", (4, 4), (9, 9, 9)).save(jpeg, format="JPEG")
    jpeg_url = "data:image/jpeg;base64," + base64.b64encode(jpeg.getvalue()).decode("ascii")
    with pytest.raises(ValueError):
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": plate_file,
                "human_act": "solo",
                "review_status": "draft",
                "insertion_mask_data_url": _mask_url(),
                "fluid_mask_data_url": "",
                "avoid_mask_data_url": jpeg_url,
            }
        )
    assert fluid_path.is_file()
    assert _row(lib, plate_id)["fluid_mask_file"] == saved["saved_masks"]["fluid"]
    masks = list((lib.ref_lib_root / "maps" / "depth_tags").glob("*"))
    assert masks == [fluid_path]


def test_failed_lock_replace_keeps_previous_export_and_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = _seed(tmp_path / "ref")
    plate_id = "shoot:album_test:001.jpg"
    plate_file = "shoots/album_test/plates/001.jpg"
    first = lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "sha256": "deadbeefcafe01",
            "human_act": "solo",
            "act_site": "non_penetrative",
            "depth_level": 1,
            "quality_tier": "gold_reference",
            "review_status": "locked",
        }
    )
    first_export = lib.ref_lib_root / first["locked_export_file"]
    assert first_export.is_file()
    before_row = dict(_row(lib, plate_id))

    def _fail_link(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("reference_studio.library.os.link", _fail_link)
    monkeypatch.setattr("reference_studio.library.shutil.copy2", _fail_link)

    with pytest.raises(OSError, match="disk full"):
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": plate_file,
                "human_act": "oral",
                "act_site": "oral_single",
                "depth_level": 2,
                "review_status": "locked",
            }
        )
    assert first_export.is_file()
    assert dict(_row(lib, plate_id)) == before_row

    # Also protect an existing non-hardlinked export at the same destination path.
    first_export.unlink()
    first_export.write_bytes(b"prior-export")
    with pytest.raises(OSError, match="disk full"):
        lib.commit_depth_tag(
            {
                "plate_id": plate_id,
                "plate_file": plate_file,
                "human_act": "solo",
                "act_site": "non_penetrative",
                "depth_level": 1,
                "review_status": "locked",
            }
        )
    assert first_export.is_file()
    assert first_export.read_bytes() == b"prior-export"
    assert dict(_row(lib, plate_id)) == before_row

    monkeypatch.undo()
    relocked = lib.commit_depth_tag(
        {
            "plate_id": plate_id,
            "plate_file": plate_file,
            "human_act": "oral",
            "act_site": "oral_single",
            "depth_level": 2,
            "review_status": "locked",
        }
    )
    second_export = lib.ref_lib_root / relocked["locked_export_file"]
    assert relocked["locked_export_file"].startswith("user_reviewed/oral_single/")
    assert second_export.is_file()
    assert not first_export.exists()
