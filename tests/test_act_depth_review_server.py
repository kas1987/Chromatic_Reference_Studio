"""Tests for the unified :8199 Act-Depth Review server, Quiet Rig nav, and guards."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from PIL import Image

from reference_studio.act_depth import (
    latest_corrections,
    mount_act_depth_routes,
    resolve_media,
)
from reference_studio.library import ReferenceLibrary
from reference_studio.path_guard import PathTraversalError
from reference_studio.server import create_app


def _seed_review_library(tmp_path: Path, plates: list[dict]) -> ReferenceLibrary:
    ref_lib = tmp_path / "ref_lib"
    review = ref_lib / "prototypes" / "act_depth_review"
    review.mkdir(parents=True, exist_ok=True)
    img_path = ref_lib / "shoots" / "shoot" / "plates" / "plate.jpg"
    img_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (150, 90, 90)).save(img_path, format="JPEG")
    (ref_lib / "notes.txt").write_text("not an image", encoding="utf-8")

    (review / "act_depth_plates.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in plates),
        encoding="utf-8",
    )
    (review / "act_depth_albums.jsonl").write_text(
        json.dumps(
            {
                "shoot_key": "shoot",
                "primary_act_group": "fluid_result",
                "act_mix": {"fluid_result": len(plates)},
                "plate_count": len(plates),
            }
        )
        + "\n",
        encoding="utf-8",
    )

    db_path = ref_lib / "reference_library.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE act_groups (
            act_group TEXT PRIMARY KEY,
            target_min INTEGER NOT NULL,
            target_max INTEGER NOT NULL
        );
        CREATE TABLE plates (
            id TEXT PRIMARY KEY,
            canonical_slug TEXT UNIQUE NOT NULL,
            act_group TEXT NOT NULL,
            visual_act TEXT NOT NULL DEFAULT '',
            body_view TEXT NOT NULL DEFAULT '',
            framing TEXT NOT NULL DEFAULT '',
            expression TEXT NOT NULL DEFAULT '',
            setting TEXT NOT NULL DEFAULT '',
            styling TEXT NOT NULL DEFAULT '',
            plate_file TEXT NOT NULL,
            pose_file TEXT NOT NULL DEFAULT '',
            depth_file TEXT NOT NULL DEFAULT '',
            outline_file TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL,
            source_profile TEXT NOT NULL DEFAULT '',
            prompt_fragment TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE shoot_plates (
            id TEXT PRIMARY KEY,
            canonical_slug TEXT NOT NULL DEFAULT '',
            album_id INTEGER NOT NULL DEFAULT 1,
            shoot_key TEXT NOT NULL,
            act_group TEXT NOT NULL,
            visual_act TEXT NOT NULL DEFAULT '',
            plate_file TEXT NOT NULL,
            pose_file TEXT NOT NULL DEFAULT '',
            depth_file TEXT NOT NULL DEFAULT '',
            outline_file TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL DEFAULT ''
        );
        """
    )
    conn.execute(
        "INSERT INTO shoot_plates VALUES (?, ?, 1, ?, ?, ?, ?, '', '', '', ?)",
        (
            "shoot/plate",
            "oral__shoot__plate",
            "shoot",
            "oral",
            "blowjob",
            "shoots/shoot/plates/plate.jpg",
            "sha_plate_001",
        ),
    )
    conn.commit()
    conn.close()

    lib = ReferenceLibrary(ref_lib_root=ref_lib, db_path=db_path)
    lib.ensure_schema()
    return lib


def test_latest_correction_wins() -> None:
    rows = [
        {"record_id": "a/1", "depth_verdict": "flat"},
        {"record_id": "a/1", "depth_verdict": "good"},
    ]
    assert latest_corrections(rows)["a/1"]["depth_verdict"] == "good"


def test_resolve_media_rejects_escape(tmp_path: Path) -> None:
    (tmp_path / "shoots").mkdir()
    with pytest.raises(PathTraversalError):
        resolve_media(tmp_path, "../secret.png")


def test_append_correction_roundtrip(tmp_path: Path) -> None:
    lib = _seed_review_library(
        tmp_path,
        [{"record_id": "shoot/plate", "shoot_key": "shoot", "act_group": "oral", "tags": ["pov"]}],
    )
    saved = lib.save_review_correction(
        {
            "record_id": "shoot/plate",
            "corrected_act_group": "fluid_result",
            "fluid_presence": "subject",
            "corrected_tags": ["facial"],
            "depth_verdict": "flat",
            "outline_verdict": "good",
            "notes": "close crop",
        }
    )
    assert saved["confidence_tier"] == "locked_human"
    assert saved["supersedes_id"] == "shoot/plate"
    merged = lib.load_review_plates()[0]
    assert merged["system"]["act_group"] == "oral"
    assert merged["human"]["corrected_act_group"] == "fluid_result"
    assert merged["human"]["fluid_presence"] == "subject"
    assert merged["training_act"] == "fluid_result"
    assert merged["human"]["disposition"] is None


def test_pill_fields_roundtrip(tmp_path: Path) -> None:
    lib = _seed_review_library(
        tmp_path,
        [{"record_id": "shoot/plate", "shoot_key": "shoot", "act_group": "fluid_result"}],
    )
    saved = lib.save_review_correction(
        {
            "record_id": "shoot/plate",
            "corrected_act_group": "multi_insertion",
            "insertion_depth": "5",
            "fluid_presence": "none",
            "disposition": "archive",
        }
    )
    assert saved["disposition"] == "archive"
    assert saved["corrected_act_group"] is None
    assert saved["insertion_depth"] is None
    assert saved["fluid_presence"] is None
    merged = lib.load_review_plates()[0]
    assert merged["training_act"] is None
    with pytest.raises(ValueError):
        lib.save_review_correction(
            {"record_id": "shoot/plate", "corrected_act_group": "oral", "insertion_depth": "9"}
        )


def test_album_corrections_append_together(tmp_path: Path) -> None:
    lib = _seed_review_library(
        tmp_path,
        [
            {"record_id": "shoot/a", "shoot_key": "shoot", "act_group": "fluid_result"},
            {"record_id": "shoot/b", "shoot_key": "shoot", "act_group": "fluid_result"},
        ],
    )
    untouched = lib.load_review_plates()
    assert all(row["training_act"] is None for row in untouched)
    saved = lib.save_review_corrections(
        [
            {
                "record_id": "shoot/a",
                "corrected_act_group": "multi_insertion",
                "fluid_presence": "none",
                "insertion_depth": 5,
            },
            {"record_id": "shoot/b", "corrected_act_group": "body_only"},
        ]
    )
    assert [row["record_id"] for row in saved] == ["shoot/a", "shoot/b"]
    merged = {row["record_id"]: row for row in lib.load_review_plates()}
    assert merged["shoot/a"]["human"]["fluid_presence"] == "none"
    assert merged["shoot/a"]["human"]["insertion_depth"] == 5
    assert merged["shoot/a"]["training_act"] == "multi_insertion"
    assert merged["shoot/b"]["training_act"] == "body_only"
    albums = lib.load_review_albums()
    assert albums[0]["corrected_act_mix"]["multi_insertion"] == 1
    assert albums[0]["primary_act_group"] == "fluid_result"
    with pytest.raises(ValueError):
        lib.save_review_correction(
            {"record_id": "shoot/b", "corrected_act_group": "body_only", "insertion_depth": 1}
        )


def test_site_cast_scale_and_fluid_volume(tmp_path: Path) -> None:
    lib = _seed_review_library(
        tmp_path,
        [{"record_id": "shoot/plate", "shoot_key": "shoot", "act_group": "fluid_result"}],
    )
    saved = lib.save_review_correction(
        {
            "record_id": "shoot/plate",
            "corrected_act_group": "one_site_penetration",
            "fluid_presence": "none",
            "insertion_site": "vaginal",
            "cast_scale": "couple",
        }
    )
    assert saved["insertion_site"] == "vaginal"
    assert saved["cast_scale"] == "couple"
    assert lib.load_review_plates()[0]["human"]["insertion_site"] == "vaginal"
    with pytest.raises(ValueError):
        lib.save_review_correction(
            {
                "record_id": "shoot/plate",
                "corrected_act_group": "multi_insertion",
                "fluid_presence": "none",
                "insertion_site": "anal",
            }
        )
    with pytest.raises(ValueError):
        lib.save_review_correction(
            {
                "record_id": "shoot/plate",
                "corrected_act_group": "one_site_penetration",
                "fluid_presence": "none",
                "insertion_site": "other",
            }
        )
    crowd = lib.save_review_correction(
        {
            "record_id": "shoot/plate",
            "corrected_act_group": "fluid_result",
            "fluid_presence": "subject",
            "fluid_sources": "extreme",
            "fluid_amount": "excess",
            "cast_scale": "crowd",
        }
    )
    assert crowd["fluid_sources"] == "extreme"
    assert crowd["fluid_amount"] == "excess"
    assert crowd["cast_scale"] == "crowd"
    assert crowd["insertion_site"] is None
    with pytest.raises(ValueError):
        lib.save_review_correction(
            {
                "record_id": "shoot/plate",
                "corrected_act_group": "oral",
                "fluid_presence": "none",
                "fluid_sources": "single",
                "fluid_amount": "normal",
            }
        )


@pytest.mark.asyncio
async def test_unified_server_mounts_act_depth_and_depth_tagger_cleanly(tmp_path: Path) -> None:
    lib = _seed_review_library(
        tmp_path,
        [
            {
                "record_id": "shoot/plate",
                "shoot_key": "shoot",
                "act_group": "oral",
                "paths": {"raw_rel": "shoots/shoot/plates/plate.jpg"},
                "flags": ["missing_depth"],
                "tags": ["pov"],
            }
        ],
    )
    app = create_app(db_path=lib.db_path, ref_lib_root=lib.ref_lib_root)

    async with TestClient(TestServer(app)) as client:
        # Depth Tagger is the HITL home; /act-depth and /review redirect into it.
        tagger_resp = await client.get("/")
        assert tagger_resp.status == 200
        tagger_html = await tagger_resp.text()
        assert 'aria-label="Tagger home"' in tagger_html
        assert "Human Act" in tagger_html
        assert "Cast scale" in tagger_html
        assert 'data-facet="cast_tier" data-value="partner"' in tagger_html
        assert 'data-facet="actions" data-value="fisting"' in tagger_html
        assert 'data-facet="pov"' in tagger_html
        assert 'return String(cur.act_group || "");' not in tagger_html
        assert "Fluid amount" in tagger_html

        act_resp = await client.get("/act-depth", allow_redirects=False)
        assert act_resp.status == 302
        assert act_resp.headers["Location"].startswith("/?")
        assert "from=act-depth" in act_resp.headers["Location"]

        review_resp = await client.get("/review", allow_redirects=False)
        assert review_resp.status == 302
        assert review_resp.headers["Location"].startswith("/?")

        # Zero route collision: /api/plates belongs to Depth Tagger; /api/act-depth/plates to Review
        dt_plates = await (await client.get("/api/plates")).json()
        assert "count" in dt_plates

        ad_albums = await client.get("/api/act-depth/albums")
        assert ad_albums.status == 200
        assert (await ad_albums.json())["albums"][0]["shoot_key"] == "shoot"

        ad_plates = await client.get("/api/act-depth/plates?shoot=shoot")
        assert ad_plates.status == 200
        ad_payload = await ad_plates.json()
        assert ad_payload["total"] == 1
        assert ad_payload["plates"][0]["record_id"] == "shoot/plate"

        # Image endpoint + path traversal & extension guards
        ok_img = await client.get("/api/act-depth/image?rel=shoots/shoot/plates/plate.jpg")
        assert ok_img.status == 200
        assert (await client.get("/api/act-depth/image?rel=../../secret.png")).status == 403
        assert (await client.get("/api/act-depth/image?rel=notes.txt")).status == 403
        assert (await client.get("/api/act-depth/image?rel=shoots/shoot/missing.jpg")).status == 404

        # Single & batch correction save + export
        one_save = await client.post(
            "/api/act-depth/correction",
            json={
                "record_id": "shoot/plate",
                "corrected_act_group": "oral",
                "insertion_depth": 3,
                "fluid_presence": "none",
                "notes": "clean depth",
            },
        )
        assert one_save.status == 200
        assert (await one_save.json())["saved"]["insertion_depth"] == 3

        batch_save = await client.post(
            "/api/act-depth/corrections",
            json={
                "corrections": [
                    {
                        "record_id": "shoot/plate",
                        "corrected_act_group": "one_site_penetration",
                        "insertion_site": "vaginal",
                        "insertion_depth": 4,
                        "fluid_presence": "visible",
                    }
                ]
            },
        )
        assert batch_save.status == 200
        batch_json = await batch_save.json()
        assert batch_json["count"] == 1
        assert batch_json["saved"][0]["insertion_site"] == "vaginal"

        exp_json_resp = await client.get("/api/act-depth/export")
        assert exp_json_resp.status == 200
        exp_data = await exp_json_resp.json()
        assert exp_data["count"] == 1
        assert exp_data["records"][0]["act_group"] == "one_site_penetration"

        exp_jsonl_resp = await client.get("/api/act-depth/export?format=jsonl")
        assert exp_jsonl_resp.status == 200
        assert "one_site_penetration" in await exp_jsonl_resp.text()


@pytest.mark.asyncio
async def test_act_depth_write_endpoints_reject_non_loopback(tmp_path: Path) -> None:
    from aiohttp import web

    lib = _seed_review_library(
        tmp_path,
        [{"record_id": "shoot/plate", "shoot_key": "shoot", "act_group": "oral"}],
    )
    app = web.Application()
    mount_act_depth_routes(app, lib)

    handlers: dict[str, object] = {}
    for route in app.router.routes():
        if route.resource is not None and route.method == "POST":
            handlers[route.resource.canonical] = route.handler

    for path in ("/api/act-depth/correction", "/api/act-depth/corrections"):
        req = make_mocked_request("POST", path).clone(remote="10.0.0.5")
        resp = await handlers[path](req)  # type: ignore[operator]
        assert resp.status == 403


def _redirect_query(location: str) -> dict[str, list[str]]:
    parsed = urlparse(location)
    assert parsed.path == "/"
    return parse_qs(parsed.query)


@pytest.mark.asyncio
async def test_old_act_depth_links_open_the_same_plate(tmp_path: Path) -> None:
    """Old Act-Depth and Review links land on the tagger with the plate query kept."""
    lib = _seed_review_library(
        tmp_path,
        [{"record_id": "shoot/plate", "shoot_key": "shoot", "act_group": "oral"}],
    )
    app = create_app(db_path=lib.db_path, ref_lib_root=lib.ref_lib_root)

    async with TestClient(TestServer(app)) as client:
        for path in ("/act-depth", "/review"):
            resp = await client.get(
                path,
                params={"shoot": "shoot", "plate": "shoot/plate", "act": "oral"},
                allow_redirects=False,
            )
            assert resp.status == 302
            query = _redirect_query(resp.headers["Location"])
            assert query["shoot"] == ["shoot"]
            assert query["plate"] == ["shoot/plate"]
            assert query["act"] == ["oral"]
            assert query["act_group"] == ["oral"]

        kept = await client.get(
            "/review",
            params={
                "shoot": "shoot",
                "plate": "shoot/plate",
                "act": "oral",
                "act_group": "fluid_result",
            },
            allow_redirects=False,
        )
        assert kept.status == 302
        kept_query = _redirect_query(kept.headers["Location"])
        assert kept_query["act"] == ["oral"]
        assert kept_query["act_group"] == ["fluid_result"]
        assert kept_query["shoot"] == ["shoot"]
        assert kept_query["plate"] == ["shoot/plate"]
