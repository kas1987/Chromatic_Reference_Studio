"""Tests for the unified :8199 Depth Tagger server and Quiet Rig UI."""

from __future__ import annotations

import base64
import io
import sqlite3
import sys
import types
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

from reference_studio.library import PlatePage, ReferenceLibrary
from reference_studio.server import create_app


def _seed_temp_db(ref_lib: Path) -> Path:
    ref_lib.mkdir(parents=True, exist_ok=True)
    plate_rel = "shoots/album_test/plates/001.jpg"
    depth_rel = "shoots/album_test/depth/001_depth.png"
    (ref_lib / plate_rel).parent.mkdir(parents=True, exist_ok=True)
    (ref_lib / depth_rel).parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (120, 80, 90)).save(ref_lib / plate_rel, format="JPEG")
    Image.new("L", (64, 64), 180).save(ref_lib / depth_rel, format="PNG")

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
        "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "shoot:album_test:001.jpg",
            "album_test",
            "one_site_penetration",
            "vaginal_penetration",
            plate_rel,
            "",
            depth_rel,
            "",
            "abc123def4567890",
        ),
    )
    conn.execute(
        "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "shoot:album_test:002.jpg",
            "album_test",
            "one_site_penetration",
            "vaginal_penetration",
            plate_rel,
            "",
            depth_rel,
            "",
            "burst999888777",
        ),
    )
    conn.executescript(
        """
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
            updated_at TEXT NOT NULL DEFAULT '',
            dhash_hex TEXT DEFAULT '',
            near_dup_of TEXT DEFAULT '',
            laplacian_var REAL,
            cpu_triage_flag TEXT DEFAULT 'keep'
        );
        INSERT INTO plate_metadata_audit VALUES (
            'shoot:album_test:001.jpg', 'shoot_plates', 'abc123def4567890',
            'kayden_kross', 'kayden_kross', 1, 0, 'one_site_penetration',
            '["fluid_result"]', 1, 1, '2026-11-28T00:00:00Z',
            '0123456789abcdef', '', 240.0, 'keep'
        );
        INSERT INTO plate_metadata_audit VALUES (
            'shoot:album_test:002.jpg', 'shoot_plates', 'burst999888777',
            'sabrina_blond', '', 0, 0, 'one_site_penetration',
            '[]', 0, 1, '2026-11-28T00:00:00Z',
            '0123456789abcdef', 'shoot:album_test:001.jpg', 180.0, 'near_dup_burst'
        );
        """
    )
    # Duplicate SHA in catalog table + unique catalog-only row
    conn.execute(
        "INSERT INTO plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "cat:dup:001",
            "profile_a",
            "one_site_penetration",
            "vaginal_penetration",
            plate_rel,
            "",
            depth_rel,
            "",
            "abc123def4567890",
        ),
    )
    conn.execute(
        "INSERT INTO plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "cat:only:002",
            "profile_b",
            "catalog_only_act",
            "anal_penetration",
            plate_rel,
            "",
            "",
            "",
            "unique999888777",
        ),
    )
    conn.commit()
    conn.close()
    return db_path


@pytest.mark.asyncio
async def test_depth_tagger_four_masks_studio_ok_review_and_lock_in(tmp_path: Path) -> None:
    ref_lib = tmp_path / "ref_lib"
    db_path = _seed_temp_db(ref_lib)
    app = create_app(db_path=db_path, ref_lib_root=ref_lib)

    buf = io.BytesIO()
    Image.new("L", (32, 32), 255).save(buf, format="PNG")
    mask_data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    async with TestClient(TestServer(app)) as client:
        html_resp = await client.get("/")
        assert html_resp.status == 200
        html_body = await html_resp.text()
        assert "studio_ok" in html_body
        assert 'aria-label="Tagger home"' in html_body
        assert "Human Act" in html_body
        assert "Cast scale" in html_body
        assert "Fluid sources" in html_body
        assert "#111318" in html_body
        assert "#181b22" in html_body
        assert "#38bdf8" in html_body

        f_resp = await client.get("/api/filters")
        assert f_resp.status == 200
        filters = await f_resp.json()
        act_names = {g["act_group"]: g["count"] for g in filters["act_groups"]}
        assert act_names["one_site_penetration"] == 2
        assert act_names["catalog_only_act"] == 1
        assert filters["stats"]["total_tagged"] == 0

        p_resp = await client.get(
            "/api/plates?act_group=one_site_penetration&has_depth=1&status_filter=untagged"
            "&profile=atlas_only&multi_use_only=1&hide_bursts=1"
        )
        assert p_resp.status == 200
        plates = (await p_resp.json())["plates"]
        assert len(plates) == 1
        assert plates[0]["atlas_slug"] == "kayden_kross"
        assert plates[0]["cpu_triage_flag"] == "keep"

        bad_resp = await client.get("/api/image?file=../../secret.png")
        assert bad_resp.status == 403

        # Save & Review with shaft + insertion + studio_ok
        rev_resp = await client.post(
            "/api/tag",
            json={
                "plate_id": plates[0]["id"],
                "source_table": "shoot_plates",
                "sha256": plates[0]["sha256"],
                "plate_file": plates[0]["plate_file"],
                "act_group": "one_site_penetration",
                "human_act": "one_site_penetration",
                "cast_tier": "partner",
                "pov": True,
                "actions": ["toy", "toy"],
                "act_site": "vaginal_single",
                "depth_level": 3,
                "camera_angle": "doggy_rear",
                "quality_tier": "studio_ok",
                "review_status": "review_queue",
                "confirmed_secondary_acts_json": ["fluid_result", "oral"],
                "notes": "visible shaft clean, check edge on second pass",
                "annotations_json": [
                    {"channel": "insertion", "kind": "circle", "cx": 0.5, "cy": 0.5, "r": 0.1},
                    {"channel": "shaft", "kind": "brush", "points": [[0.4, 0.5], [0.5, 0.5]]},
                ],
                "insertion_mask_data_url": mask_data_url,
                "shaft_mask_data_url": mask_data_url,
                "fluid_mask_data_url": mask_data_url,
                "avoid_mask_data_url": mask_data_url,
            },
        )
        assert rev_resp.status == 200
        rev_json = await rev_resp.json()
        assert rev_json["review_status"] == "review_queue"
        assert rev_json["stats"]["by_status"]["review_queue"] == 1
        assert (ref_lib / rev_json["saved_masks"]["insertion"]).is_file()
        assert (ref_lib / rev_json["saved_masks"]["shaft"]).is_file()
        assert (ref_lib / rev_json["saved_masks"]["fluid"]).is_file()
        assert (ref_lib / rev_json["saved_masks"]["avoid"]).is_file()

        # Verify review_queue filter picks it up, untagged drops it for one_site_penetration
        assert (await (await client.get("/api/plates?status_filter=review_queue")).json())[
            "count"
        ] == 1
        untagged_url = (
            "/api/plates?act_group=one_site_penetration&status_filter=untagged&hide_bursts=1"
        )
        assert (await (await client.get(untagged_url)).json())["count"] == 0

        queue = await (await client.get("/api/plates?status_filter=review_queue")).json()
        assert queue["plates"][0]["cast_tier"] == "partner"
        assert queue["plates"][0]["actions"] == ["toy"]
        assert queue["plates"][0]["pov"] is True

        # Lock-In hardlinks into user_reviewed/<bucket>/ and keeps the source plate.
        source_plate = plates[0]["plate_file"]
        lock_resp = await client.post(
            "/api/tag",
            json={
                "plate_id": plates[0]["id"],
                "source_table": "shoot_plates",
                "sha256": plates[0]["sha256"],
                "plate_file": source_plate,
                "act_group": "one_site_penetration",
                "act_site": "vaginal_single",
                "depth_level": 4,
                "camera_angle": "doggy_rear",
                "quality_tier": "gold_reference",
                "review_status": "locked",
            },
        )
        assert lock_resp.status == 200
        lock_json = await lock_resp.json()
        assert lock_json["review_status"] == "locked"
        first_lock_rel = lock_json["locked_export_file"]
        assert first_lock_rel.startswith("user_reviewed/vaginal_single/")
        assert (ref_lib / first_lock_rel).is_file()
        assert (ref_lib / source_plate).is_file()
        assert lock_json["stats"]["by_status"]["locked"] == 1

        # Clearing avoid mask + re-locking to reject bucket; stale mask file is removed.
        reclass_resp = await client.post(
            "/api/tag",
            json={
                "plate_id": plates[0]["id"],
                "source_table": "shoot_plates",
                "sha256": plates[0]["sha256"],
                "plate_file": source_plate,
                "act_group": "one_site_penetration",
                "act_site": "vaginal_single",
                "depth_level": 4,
                "quality_tier": "reject_bad",
                "review_status": "locked",
                "avoid_mask_data_url": "",
            },
        )
        assert reclass_resp.status == 200
        reclass_json = await reclass_resp.json()
        assert reclass_json["locked_export_file"].startswith("user_reviewed/_rejected/")
        assert (ref_lib / reclass_json["locked_export_file"]).is_file()
        assert (ref_lib / source_plate).is_file()
        assert not (ref_lib / first_lock_rel).exists()
        assert not (ref_lib / rev_json["saved_masks"]["avoid"]).exists()

        # Verify unified catalog-only act appears and duplicate SHA in catalog is deduped
        all_resp = await client.get("/api/plates?status_filter=all")
        all_ids = [r["id"] for r in (await all_resp.json())["plates"]]
        assert "shoot:album_test:001.jpg" in all_ids
        assert "cat:dup:001" not in all_ids
        assert "cat:only:002" in all_ids

        exp_resp = await client.get("/api/export")
        assert exp_resp.status == 200
        exp = await exp_resp.json()
        assert exp["records"][0]["depth_level"] == 4
        assert exp["records"][0]["avoid_mask_file"] == ""
        assert exp["records"][0]["review_status"] == "locked"
        assert "fluid_result" in exp["records"][0]["confirmed_secondary_acts_json"]


@pytest.mark.asyncio
async def test_lazy_act_depth_mount_hook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ref_lib = tmp_path / "ref_lib_hook"
    db_path = _seed_temp_db(ref_lib)

    fake_mod = types.ModuleType("reference_studio.act_depth")

    def _mount(app: web.Application, lib: object) -> None:
        assert lib is not None

        async def _act_depth(request: web.Request) -> web.Response:
            del request
            return web.json_response({"mounted": True})

        app.router.add_get("/act-depth", _act_depth)

    fake_mod.mount_act_depth_routes = _mount  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "reference_studio.act_depth", fake_mod)

    app = create_app(db_path=db_path, ref_lib_root=ref_lib)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/act-depth")
        assert resp.status == 200
        assert (await resp.json())["mounted"] is True


@pytest.mark.asyncio
async def test_post_tag_sanitizes_traversal_in_mask_stem(tmp_path: Path) -> None:
    ref_lib = tmp_path / "ref_lib_mask_guard"
    db_path = _seed_temp_db(ref_lib)
    app = create_app(db_path=db_path, ref_lib_root=ref_lib)
    buf = io.BytesIO()
    Image.new("L", (16, 16), 255).save(buf, format="PNG")
    tiny_png_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/tag",
            json={
                "plate_id": "..\\..\\escape:id",
                "source_table": "shoot_plates",
                "sha256": "..\\..\\evil_sha",
                "plate_file": "shoots/album_test/plates/001.jpg",
                "act_site": "vaginal_single",
                "insertion_mask_data_url": tiny_png_url,
            },
        )
        assert resp.status == 200
        data = await resp.json()
        saved_rel = data["saved_masks"]["insertion"]
        assert saved_rel.startswith("maps/depth_tags/")
        assert ".." not in saved_rel
        assert (ref_lib / saved_rel).is_file()
        assert not (ref_lib / "maps" / "evil_sha_insertion.png").exists()


def test_missing_machine_act_round_trips_as_uncategorized(tmp_path: Path) -> None:
    """A missing Machine Act is counted and selected as uncategorized. The stored value stays."""
    ref_lib = tmp_path / "ref_lib"
    db_path = _seed_temp_db(ref_lib)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("shoot:album_test:blank.jpg", "album_test", None, "", "x.jpg", "", "", "", ""),
    )
    conn.execute(
        "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "shoot:album_test:empty.jpg",
            "album_test",
            "",
            "",
            "y.jpg",
            "",
            "",
            "",
            "emptyhash",
        ),
    )
    conn.execute(
        "INSERT INTO plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("cat:blank", "profile_c", None, "", "z.jpg", "", "", "", ""),
    )
    conn.commit()
    conn.close()

    lib = ReferenceLibrary(ref_lib_root=ref_lib, db_path=db_path)
    facets = lib.depth_tagger_filters()
    counts = {row.act_group: row.count for row in facets.act_groups}
    assert counts["one_site_penetration"] == 2
    assert counts["catalog_only_act"] == 1
    assert counts["uncategorized"] == 3

    page = lib.depth_tagger_plates(PlatePage(act_group="uncategorized"))
    assert page.count == 3
    by_id = {row.id: row.act_group for row in page.plates}
    assert set(by_id) == {
        "shoot:album_test:blank.jpg",
        "shoot:album_test:empty.jpg",
        "cat:blank",
    }
    assert by_id["shoot:album_test:blank.jpg"] is None
    assert by_id["shoot:album_test:empty.jpg"] == ""
    assert "cat:dup:001" not in {row.id for row in lib.depth_tagger_plates().plates}

    with pytest.raises(ValueError, match="Invalid source"):
        lib.depth_tagger_plates(PlatePage(source="elsewhere"))
