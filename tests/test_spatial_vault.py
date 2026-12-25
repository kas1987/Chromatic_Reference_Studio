"""Contract and unit tests for reference_studio.spatial_vault (ADR-0007)."""

from __future__ import annotations

import json
import sqlite3
import struct
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from reference_studio.acts import CANONICAL_ACTS
from reference_studio.spatial_vault import (
    GpuMutexStatus,
    SpatialVaultDB,
    compute_depth_dhash,
    dhash_hamming,
    import_existing_assets,
    ingest_4d_clip_dir,
    map_interaction_bucket,
    mine_spatial_rigs,
    parse_router_status,
    query_mining_candidates,
    validate_clay_glb,
    validate_trajectory_npz,
)


def _write_synthetic_glb(
    path: Path,
    *,
    min_y: float = 0.0,
    height_m: float = 1.65,
    with_uv: bool = False,
    with_texture: bool = False,
    vertex_colors: list[tuple[float, float, float]] | None = None,
) -> Path:
    """Build a minimal valid glTF 2.0 binary (.glb) file in pure Python."""
    pos_bytes = struct.pack(
        "<9f",
        -0.25,
        min_y,
        -0.15,
        0.25,
        min_y,
        0.15,
        0.0,
        min_y + height_m,
        0.0,
    )
    bin_parts = [pos_bytes]
    buffer_views = [
        {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes)},
    ]
    accessors: list[dict[str, object]] = [
        {
            "bufferView": 0,
            "componentType": 5126,
            "count": 3,
            "type": "VEC3",
            "min": [-0.25, min_y, -0.15],
            "max": [0.25, min_y + height_m, 0.15],
        }
    ]
    attrs: dict[str, int] = {"POSITION": 0}

    if with_uv:
        attrs["TEXCOORD_0"] = 0

    if vertex_colors is not None:
        vcol_offset = sum(len(p) for p in bin_parts)
        vcol_bytes = b"".join(struct.pack("<3f", r, g, b) for r, g, b in vertex_colors)
        bin_parts.append(vcol_bytes)
        buffer_views.append({"buffer": 0, "byteOffset": vcol_offset, "byteLength": len(vcol_bytes)})
        accessors.append(
            {
                "bufferView": len(buffer_views) - 1,
                "componentType": 5126,
                "count": len(vertex_colors),
                "type": "VEC3",
            }
        )
        attrs["COLOR_0"] = len(accessors) - 1

    bin_blob = b"".join(bin_parts)
    while len(bin_blob) % 4 != 0:
        bin_blob += b"\x00"

    gltf: dict[str, object] = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(bin_blob)}],
        "bufferViews": buffer_views,
        "accessors": accessors,
        "meshes": [{"primitives": [{"attributes": attrs}]}],
    }
    if with_texture:
        gltf["textures"] = [{"source": 0}]
        gltf["images"] = [{"uri": "skin.png"}]

    json_blob = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(json_blob) % 4 != 0:
        json_blob += b" "

    total_len = 12 + 8 + len(json_blob) + 8 + len(bin_blob)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    chunk_json = struct.pack("<I4s", len(json_blob), b"JSON") + json_blob
    chunk_bin = struct.pack("<I4s", len(bin_blob), b"BIN\x00") + bin_blob
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + chunk_json + chunk_bin)
    return path


def _write_depth_png(path: Path, pattern: str = "gradient_h") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if pattern == "gradient_h":
        arr = np.tile(np.linspace(1000, 60000, 64, dtype=np.uint16), (64, 1))
    elif pattern == "gradient_v":
        arr = np.tile(np.linspace(1000, 60000, 64, dtype=np.uint16)[:, None], (1, 64))
    else:
        arr = np.zeros((64, 64), dtype=np.uint16)
        arr[::2, ::2] = 55000
    Image.fromarray(arr).save(path)
    return path


def test_clay_validator_accepts_grounded_and_uniform_clay(tmp_path: Path) -> None:
    clean = _write_synthetic_glb(tmp_path / "q1.glb", min_y=0.0384, height_m=1.618)
    res_clean = validate_clay_glb(clean)
    assert res_clean.is_verified is True
    assert res_clean.confidence_tier == "high"
    assert res_clean.height_m == pytest.approx(1.618, abs=1e-3)

    clay_vcol = _write_synthetic_glb(
        tmp_path / "hmr2.glb",
        min_y=0.0,
        height_m=1.71,
        vertex_colors=[(0.72, 0.72, 0.72), (0.72, 0.72, 0.72), (0.72, 0.72, 0.72)],
    )
    res_clay = validate_clay_glb(clay_vcol)
    assert res_clay.is_verified is True
    assert res_clay.has_vertex_colors is True
    assert res_clay.vertex_colors_uniform_clay is True


def test_clay_validator_rejects_textures_skin_vcol_and_bad_bounds(tmp_path: Path) -> None:
    textured = _write_synthetic_glb(tmp_path / "tex.glb", with_uv=True, with_texture=True)
    res_tex = validate_clay_glb(textured)
    assert res_tex.is_verified is False
    assert any("UV" in r for r in res_tex.reasons)
    assert any("textures" in r for r in res_tex.reasons)

    skin_vcol = _write_synthetic_glb(
        tmp_path / "skin.glb",
        vertex_colors=[(0.85, 0.62, 0.51), (0.82, 0.60, 0.49), (0.88, 0.65, 0.55)],
    )
    res_skin = validate_clay_glb(skin_vcol)
    assert res_skin.is_verified is False
    assert res_skin.vertex_colors_uniform_clay is False

    floating = _write_synthetic_glb(tmp_path / "float.glb", min_y=0.25, height_m=2.30)
    res_float = validate_clay_glb(floating)
    assert res_float.is_verified is False
    assert any("height_m" in r for r in res_float.reasons)
    assert any("floor offset" in r for r in res_float.reasons)


def test_dhash_16bit_depth_and_hamming(tmp_path: Path) -> None:
    p1 = _write_depth_png(tmp_path / "d1.png", "gradient_h")
    p2 = _write_depth_png(tmp_path / "d2.png", "gradient_h")
    p3 = _write_depth_png(tmp_path / "d3.png", "checker")

    h1 = compute_depth_dhash(p1)
    h2 = compute_depth_dhash(p2)
    h3 = compute_depth_dhash(p3)
    assert len(h1) == 16
    assert dhash_hamming(h1, h2) == 0
    assert dhash_hamming(h1, h3) > 4


def test_schema_enforces_wal_canonical_acts_and_dedup_rules(tmp_path: Path) -> None:
    db = SpatialVaultDB(tmp_path / "spatial_vault")
    db.initialize()
    summary = db.summary()
    assert summary["journal_mode"].lower() == "wal"

    # Reject non-canonical interaction_bucket via CHECK constraint.
    with pytest.raises(sqlite3.IntegrityError):
        db.register_rig(
            rig_id="rig_bad_bucket",
            mesh_sha256="a" * 64,
            glb_rel_path="01_meshes_3d/single_subject/stand/bad.glb",
            source_type="hmr2_extract",
            interaction_bucket="partner",
            pose_tag="stand",
            height_m=1.70,
            is_verified=True,
        )

    # Canonical parametric quadrants (Q1 & Q2) must NOT dedup each other even at Hamming 0.
    for q in ("Q1", "Q2"):
        db.register_rig(
            rig_id=f"rig_quadrant_{q.lower()}",
            mesh_sha256=q * 32,
            glb_rel_path=f"01_meshes_3d/parametric_quadrants/{q.lower()}.glb",
            source_type="parametric_quadrant",
            quadrant_fit=q,
            interaction_bucket="body_only",
            pose_tag="stand",
            height_m=1.62,
            is_verified=True,
        )
        status, dup = db.register_rendered_pass(
            pass_id=f"rig_quadrant_{q.lower()}__pov_steep_24mm",
            rig_id=f"rig_quadrant_{q.lower()}",
            preset_id="pov_steep_24mm",
            focal_mm=24.0,
            camera_pitch_deg=-42.0,
            camera_yaw_deg=0.0,
            foreground_fill_pct=11.0,
            foreshortening_ratio=2.6,
            depth_16bit_rel_path=f"maps/depth/solo/{q.lower()}_pov.png",
            normal_map_rel_path=f"maps/normal/solo/{q.lower()}_pov.png",
            depth_dhash="000000000000ffff",
        )
        assert status == "inserted"
        assert dup is None

    # Extracted rigs in the same (quadrant, bucket, pose, preset) MUST dedup at Hamming <= 4.
    for idx in (1, 2):
        db.register_rig(
            rig_id=f"rig_ext_{idx}",
            mesh_sha256=f"{idx}" * 64,
            glb_rel_path=f"01_meshes_3d/single_subject/stand/ext_{idx}.glb",
            source_type="hmr2_extract",
            quadrant_fit="unassigned",
            interaction_bucket="solo",
            pose_tag="stand",
            height_m=1.70,
            is_verified=True,
        )
    s1, _ = db.register_rendered_pass(
        pass_id="rig_ext_1__pov_steep_24mm",
        rig_id="rig_ext_1",
        preset_id="pov_steep_24mm",
        focal_mm=24.0,
        camera_pitch_deg=-42.0,
        camera_yaw_deg=0.0,
        foreground_fill_pct=12.0,
        foreshortening_ratio=2.5,
        depth_16bit_rel_path="maps/depth/solo/ext1.png",
        normal_map_rel_path="maps/normal/solo/ext1.png",
        depth_dhash="000000000000ffff",
    )
    assert s1 == "inserted"

    s2, dup2 = db.register_rendered_pass(
        pass_id="rig_ext_2__pov_steep_24mm",
        rig_id="rig_ext_2",
        preset_id="pov_steep_24mm",
        focal_mm=24.0,
        camera_pitch_deg=-42.0,
        camera_yaw_deg=0.0,
        foreground_fill_pct=12.1,
        foreshortening_ratio=2.5,
        depth_16bit_rel_path="maps/depth/solo/ext2.png",
        normal_map_rel_path="maps/normal/solo/ext2.png",
        depth_dhash="000000000000fffe",  # Hamming distance 1
    )
    assert s2 == "skipped_duplicate"
    assert dup2 is not None
    assert dup2["rig_id"] == "rig_ext_1"
    assert dup2["hamming_distance"] == 1


def test_legacy_bucket_mapping_targets_canonical_acts() -> None:
    assert map_interaction_bucket("templates/surface") == "body_only"
    assert map_interaction_bucket("partner") == "one_site_penetration"
    for act in CANONICAL_ACTS:
        assert map_interaction_bucket(act) == act


def test_import_existing_assets_non_destructive_and_idempotent(tmp_path: Path) -> None:
    media = tmp_path / "ref_media"
    rigs_dir = media / "assets" / "rigs"
    q1 = _write_synthetic_glb(rigs_dir / "q1.glb", min_y=0.03, height_m=1.62)
    ext = _write_synthetic_glb(rigs_dir / "atlas_pose_cam_abc.glb", min_y=0.0, height_m=1.71)
    (rigs_dir / "extracted_rigs_manifest.json").write_text(
        json.dumps(
            [
                {
                    "rig_stem": "atlas_pose_cam_abc",
                    "sha256": "deadbeef" * 8,
                    "pose": "stand",
                }
            ]
        ),
        encoding="utf-8",
    )

    depth_png = _write_depth_png(
        media / "maps" / "depth" / "templates" / "surface" / "q1_stand_profile_90deg_50mm.png"
    )
    normal_png = _write_depth_png(
        media / "maps" / "normal" / "templates" / "surface" / "q1_stand_profile_90deg_50mm.png"
    )
    tags_dir = media / "maps" / "depth_tags"
    tags_dir.mkdir(parents=True, exist_ok=True)
    (tags_dir / "q1_stand_profile_90deg_50mm.json").write_text(
        json.dumps(
            {
                "rig_id": "q1_stand_profile_90deg_50mm",
                "bucket": "templates/surface",
                "source_mesh": str(q1),
                "camera_intrinsics": {"focal_mm": 50.0, "pitch_deg": 0.0, "yaw_deg": -90.0},
                "spatial_metrics": {"foreground_fill_pct": 14.2, "foreshortening_ratio": 1.4},
                "paths": {"depth_16bit": str(depth_png), "normal_map": str(normal_png)},
            }
        ),
        encoding="utf-8",
    )

    first = import_existing_assets(media)
    assert first["rigs_discovered"] == 2
    assert first["rigs_inserted"] == 2
    assert first["rigs_verified"] == 2
    assert first["passes_inserted"] == 1
    # Legacy originals remain untouched on disk.
    assert q1.is_file() and ext.is_file() and depth_png.is_file()

    # Second run is idempotent (0 new files copied, 0 inserts).
    second = import_existing_assets(media)
    assert second["files_copied"] == 0
    assert second["rigs_inserted"] == 0
    assert second["rigs_updated"] == 2
    assert second["passes_inserted"] == 0
    assert second["passes_updated"] == 1

    # Read-only query works via ?mode=ro.
    db = SpatialVaultDB(media / "spatial_vault")
    rows = db.query_passes(quadrant_fit="Q1", preset_id="stand_profile_90deg_50mm")
    assert len(rows) == 1
    assert rows[0]["depth_16bit_rel_path"].startswith("maps/depth/body_only/")
    assert len(rows[0]["depth_dhash"]) == 16


def test_parse_router_status_handles_idle_comfy_and_llama_fallback() -> None:
    idle = parse_router_status(
        {"holder": "idle", "device": {"memory_total_mib": 12282, "memory_used_mib": 600}}
    )
    assert idle.is_idle is True
    assert idle.free_vram_mib == 11682

    comfy = parse_router_status(
        {"holder": "comfy", "device": {"memory_total_mib": 12282, "memory_used_mib": 10772}}
    )
    assert comfy.is_idle is False
    assert comfy.holder == "comfy"

    lms = parse_router_status({"holder": "unknown", "vram_error": "llama-server.exe active"})
    assert lms.is_idle is False
    assert lms.holder == "lmstudio"


def test_miner_skips_registered_shas_and_blocks_when_gpu_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    media = tmp_path / "ref_media"
    img1 = media / "plates" / "a.jpg"
    img2 = media / "plates" / "b.jpg"
    img1.parent.mkdir(parents=True, exist_ok=True)
    img1.write_bytes(b"img-one")
    img2.write_bytes(b"img-two")

    src_db = media / "current.db"
    with sqlite3.connect(src_db) as conn:
        conn.execute(
            """
            CREATE TABLE image_file (
                rel_path TEXT, sha256 TEXT, slug TEXT, pose TEXT, camera TEXT,
                is_keeper INTEGER, frame INTEGER, sharpness REAL
            )
            """
        )
        conn.execute(
            "INSERT INTO image_file VALUES (?, ?, ?, ?, ?, 1, 1, 310.0)",
            ("plates/a.jpg", "sha_already_in_vault", "aria", "stand", "front"),
        )
        conn.execute(
            "INSERT INTO image_file VALUES (?, ?, ?, ?, ?, 1, 1, 295.0)",
            ("plates/b.jpg", "sha_new_keeper", "aria", "lean", "side"),
        )

    vault = SpatialVaultDB(media / "spatial_vault")
    vault.initialize()
    vault.register_rig(
        rig_id="rig_existing",
        mesh_sha256="e" * 64,
        glb_rel_path="01_meshes_3d/single_subject/stand/existing.glb",
        source_type="hmr2_extract",
        source_image_sha256="sha_already_in_vault",
        interaction_bucket="solo",
        pose_tag="stand",
        height_m=1.70,
        is_verified=True,
    )

    cands = query_mining_candidates(db_path=src_db, media_root=media, min_sharpness=280.0, limit=5)
    assert len(cands) == 1
    assert cands[0].sha256 == "sha_new_keeper"

    monkeypatch.setattr(
        "reference_studio.spatial_vault.miner.check_gpu_mutex",
        lambda **_: GpuMutexStatus(
            is_idle=False, holder="comfy", free_vram_mib=1510, reason="GPU busy", raw={}
        ),
    )
    report = mine_spatial_rigs(ref_media_root=media, db_path=src_db, dry_run=False, limit=5)
    assert report["status"] == "blocked_gpu_busy"
    assert report["gpu_mutex"]["holder"] == "comfy"


def test_resolve_best_pass_tiered_fallback(tmp_path: Path) -> None:
    db = SpatialVaultDB(tmp_path / "spatial_vault")
    db.initialize()
    db.register_rig(
        rig_id="rig_quadrant_q1",
        mesh_sha256="1" * 64,
        glb_rel_path="01_meshes_3d/parametric_quadrants/q1.glb",
        source_type="parametric_quadrant",
        quadrant_fit="Q1",
        interaction_bucket="body_only",
        pose_tag="stand",
        height_m=1.62,
        is_verified=True,
    )
    db.register_rendered_pass(
        pass_id="rig_quadrant_q1__pov_steep_24mm",
        rig_id="rig_quadrant_q1",
        preset_id="pov_steep_24mm",
        focal_mm=24.0,
        camera_pitch_deg=-42.0,
        camera_yaw_deg=0.0,
        foreground_fill_pct=11.0,
        foreshortening_ratio=2.6,
        depth_16bit_rel_path="maps/depth/solo/q1_pov.png",
        normal_map_rel_path="maps/normal/solo/q1_pov.png",
    )
    db.register_rendered_pass(
        pass_id="rig_quadrant_q1__stand_profile_90deg_50mm",
        rig_id="rig_quadrant_q1",
        preset_id="stand_profile_90deg_50mm",
        focal_mm=50.0,
        camera_pitch_deg=0.0,
        camera_yaw_deg=-90.0,
        foreground_fill_pct=14.0,
        foreshortening_ratio=1.2,
        depth_16bit_rel_path="maps/depth/body_only/q1_profile.png",
        normal_map_rel_path="maps/normal/body_only/q1_profile.png",
    )

    # Tier 1: exact match.
    exact = db.resolve_best_pass(
        quadrant_fit="Q1",
        interaction_bucket="body_only",
        pose_tag="stand",
        preset_id="pov_steep_24mm",
    )
    assert exact is not None and exact["match_tier"] == "exact"

    # Tier 2: preset fallback onto parametric_quadrant when bucket/pose has no exact extracted rig.
    fb = db.resolve_best_pass(
        quadrant_fit="Q1",
        interaction_bucket="multi_insertion",
        pose_tag="all-fours",
        preset_id="pov_steep_24mm",
    )
    assert fb is not None and fb["match_tier"] == "quadrant_preset_fallback"
    assert fb["pass_id"] == "rig_quadrant_q1__pov_steep_24mm"

    # Tier 3: nearest camera (focal_mm, pitch_deg) fallback on parametric_quadrant.
    nearest = db.resolve_best_pass(
        quadrant_fit="Q1",
        interaction_bucket="oral",
        pose_tag="lean",
        focal_mm=26.0,
        camera_pitch_deg=-38.0,
    )
    assert nearest is not None and nearest["match_tier"] == "quadrant_camera_nearest"
    assert nearest["preset_id"] == "pov_steep_24mm"


async def test_server_spatial_api_endpoints_and_path_guard(tmp_path: Path) -> None:
    from aiohttp.test_utils import TestClient, TestServer

    from reference_studio.server import create_app

    media = tmp_path / "ref_media"
    media.mkdir(parents=True, exist_ok=True)
    ref_db = media / "reference_library.db"
    with sqlite3.connect(ref_db) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS plates (id INTEGER PRIMARY KEY)")

    vault_dir = media / "spatial_vault"
    depth_png = _write_depth_png(vault_dir / "maps" / "depth" / "solo" / "q1_pov.png")
    normal_png = _write_depth_png(vault_dir / "maps" / "normal" / "solo" / "q1_pov.png")
    db = SpatialVaultDB(vault_dir)
    db.initialize()
    db.register_rig(
        rig_id="rig_quadrant_q1",
        mesh_sha256="2" * 64,
        glb_rel_path="01_meshes_3d/parametric_quadrants/q1.glb",
        source_type="parametric_quadrant",
        quadrant_fit="Q1",
        interaction_bucket="body_only",
        pose_tag="stand",
        height_m=1.62,
        is_verified=True,
    )
    db.register_rendered_pass(
        pass_id="rig_quadrant_q1__pov_steep_24mm",
        rig_id="rig_quadrant_q1",
        preset_id="pov_steep_24mm",
        focal_mm=24.0,
        camera_pitch_deg=-42.0,
        camera_yaw_deg=0.0,
        foreground_fill_pct=10.5,
        foreshortening_ratio=2.6,
        depth_16bit_rel_path=depth_png.relative_to(vault_dir).as_posix(),
        normal_map_rel_path=normal_png.relative_to(vault_dir).as_posix(),
    )

    app = create_app(db_path=ref_db, ref_lib_root=media)
    async with TestClient(TestServer(app)) as client:
        r_sum = await client.get("/api/spatial/summary")
        assert r_sum.status == 200
        d_sum = await r_sum.json()
        assert d_sum["available"] is True
        assert d_sum["rigs_total"] == 1
        assert "Q1" in d_sum["facets"]["quadrants"]

        r_pass = await client.get("/api/spatial/passes?max_focal_mm=28&max_pitch_deg=-30")
        assert r_pass.status == 200
        d_pass = await r_pass.json()
        assert d_pass["count"] == 1
        depth_url = d_pass["passes"][0]["depth_url"]
        assert depth_url.startswith("/api/spatial/media?file=")

        r_res = await client.get("/api/spatial/resolve?quadrant_fit=Q1&focal_mm=24&pitch_deg=-40")
        assert r_res.status == 200
        d_res = await r_res.json()
        assert d_res["matched"] is True
        assert d_res["pass"]["preset_id"] == "pov_steep_24mm"

        r_img = await client.get(depth_url)
        assert r_img.status == 200

        assert (await client.get("/api/spatial/resolve?pitch_deg=nan")).status == 400
        assert (await client.get("/api/spatial/passes?max_focal_mm=inf")).status == 400
        assert (await client.get("/api/spatial/media?file=private.png")).status == 403
        # Path traversal must be rejected.
        r_esc = await client.get("/api/spatial/media?file=../reference_library.db")
        assert r_esc.status in (400, 403)


def test_validate_trajectory_npz_and_ingest_4d_clip_with_cap(tmp_path: Path) -> None:
    media = tmp_path / "ref_media"
    clip = tmp_path / "clip_lean_01"
    (clip / "keyframes_glb").mkdir(parents=True, exist_ok=True)

    npz_path = clip / "smpl_trajectory.npz"
    np.savez(npz_path, global_orient=np.zeros((30, 3), dtype=np.float32))
    ok_res = validate_trajectory_npz(npz_path, expected_frames=30)
    assert ok_res.ok is True
    assert ok_res.inferred_frames == 30

    bad_res = validate_trajectory_npz(npz_path, expected_frames=45)
    assert bad_res.ok is False

    corrupt = tmp_path / "corrupt.npz"
    corrupt.write_bytes(b"not-a-zip")
    assert validate_trajectory_npz(corrupt).ok is False

    # 4 candidate keyframes; default max_keyframes=3 should cap to 3.
    kf_entries = []
    for idx, phase in ((5, "onset"), (14, "mid_transition"), (22, "peak_hold"), (28, "settle")):
        glb_rel = f"keyframes_glb/t_{idx:03d}.glb"
        _write_synthetic_glb(clip / glb_rel, min_y=0.0, height_m=1.64 + idx * 0.001)
        kf_entries.append(
            {
                "frame_idx": idx,
                "motion_phase": phase,
                "glb_file": glb_rel,
                "interaction_bucket": "solo",
                "pose_tag": "lean",
                "quadrant_fit": "Q2",
            }
        )

    (clip / "motion_manifest.json").write_text(
        json.dumps(
            {
                "seq_id": "seq_4d_lean_01",
                "source_video_rel_path": "staging/videos/lean_01.mp4",
                "extractor_model": "4d_humans_track",
                "fps": 30.0,
                "total_frames": 30,
                "motion_tags": ["lean", "weight_shift"],
                "keyframes": kf_entries,
            }
        ),
        encoding="utf-8",
    )

    rep = ingest_4d_clip_dir(clip, ref_media_root=media, max_keyframes=3)
    assert rep["keyframes_registered"] == 3
    assert rep["keyframes_skipped_over_cap"] == 1
    assert rep["keyframes_rejected_clay"] == []

    db = SpatialVaultDB(media / "spatial_vault")
    seqs = db.query_sequences_4d(seq_id="seq_4d_lean_01")
    assert len(seqs) == 1
    assert len(seqs[0]["keyframes"]) == 3
    assert seqs[0]["motion_tags"] == ["lean", "weight_shift"]

    mid_only = db.query_sequences_4d(motion_phase="mid_transition")
    assert len(mid_only) == 1
    assert len(mid_only[0]["keyframes"]) == 1
    assert mid_only[0]["keyframes"][0]["frame_idx"] == 14


async def test_server_spatial_sequences_endpoint(tmp_path: Path) -> None:
    from aiohttp.test_utils import TestClient, TestServer

    from reference_studio.server import create_app

    media = tmp_path / "ref_media"
    media.mkdir(parents=True, exist_ok=True)
    ref_db = media / "reference_library.db"
    with sqlite3.connect(ref_db) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS plates (id INTEGER PRIMARY KEY)")

    clip = tmp_path / "clip_turn"
    (clip / "keyframes_glb").mkdir(parents=True, exist_ok=True)
    np.savez(clip / "smpl_trajectory.npz", poses=np.zeros((20, 72), dtype=np.float32))
    _write_synthetic_glb(clip / "keyframes_glb" / "t_010.glb", min_y=0.0, height_m=1.68)
    (clip / "motion_manifest.json").write_text(
        json.dumps(
            {
                "seq_id": "seq_4d_turn_01",
                "source_video_rel_path": "staging/videos/turn_01.mp4",
                "extractor_model": "4d_humans_track",
                "fps": 24.0,
                "total_frames": 20,
                "motion_tags": ["turn"],
                "keyframes": [
                    {
                        "frame_idx": 10,
                        "motion_phase": "settle",
                        "glb_file": "keyframes_glb/t_010.glb",
                        "interaction_bucket": "body_only",
                        "pose_tag": "stand",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    ingest_4d_clip_dir(clip, ref_media_root=media)

    app = create_app(db_path=ref_db, ref_lib_root=media)
    async with TestClient(TestServer(app)) as client:
        r = await client.get("/api/spatial/sequences?motion_phase=settle")
        assert r.status == 200
        data = await r.json()
        assert data["available"] is True
        assert data["count"] == 1
        assert data["sequences"][0]["seq_id"] == "seq_4d_turn_01"
        assert data["sequences"][0]["keyframes"][0]["motion_phase"] == "settle"


@pytest.mark.parametrize("raw", ["../bad", "a/../../b", "C:foo", "/root", "x:stream", "NUL"])
def test_vault_paths_cannot_escape(tmp_path: Path, raw: str) -> None:
    db = SpatialVaultDB(tmp_path)
    with pytest.raises(ValueError):
        db.register_rig(
            rig_id="a",
            mesh_sha256="a",
            glb_rel_path=raw,
            source_type="hmr2_extract",
            interaction_bucket="solo",
            pose_tag="stand",
            height_m=1.6,
            is_verified=True,
        )
    assert not db.db_path.exists()


def _clip(tmp_path: Path) -> tuple[Path, dict]:
    clip = tmp_path / "clip"
    _write_synthetic_glb(clip / "frame.glb")
    np.savez(clip / "smpl_trajectory.npz", poses=np.zeros((2, 3)))
    return clip, {
        "seq_id": "seq",
        "fps": 24,
        "total_frames": 2,
        "source_video_rel_path": "video.mp4",
        "keyframes": [
            {"frame_idx": i, "motion_phase": "settle", "glb_file": "frame.glb"} for i in range(2)
        ],
    }


@pytest.mark.parametrize("field", ["seq_id", "source_video_rel_path", "glb_file", "frame_idx"])
def test_manifest_validated_before_first_write(tmp_path: Path, field: str) -> None:
    clip, manifest = _clip(tmp_path)
    if field == "glb_file":
        manifest["keyframes"][1][field] = "../other.glb"
    elif field == "frame_idx":
        manifest["keyframes"][1][field] = 0
    else:
        manifest[field] = "../outside"
    (clip / "motion_manifest.json").write_text(json.dumps(manifest), encoding="utf8")
    with pytest.raises(ValueError):
        ingest_4d_clip_dir(clip, ref_media_root=tmp_path / "media")
    assert not (tmp_path / "media").exists()


def test_repeated_keyframe_reuses_mesh_and_conflicts_do_not_overwrite(tmp_path: Path) -> None:
    clip, manifest = _clip(tmp_path)
    (clip / "motion_manifest.json").write_text(json.dumps(manifest), encoding="utf8")
    media = tmp_path / "media"
    ingest_4d_clip_dir(clip, ref_media_root=media, dry_run=True)
    assert not media.exists()
    ingest_4d_clip_dir(clip, ref_media_root=media)
    db = SpatialVaultDB(media / "spatial_vault")
    assert db.summary()["rigs_total"] == 1
    assert db.summary()["keyframes_4d_total"] == 2
    assert ingest_4d_clip_dir(clip, ref_media_root=media)["files_copied"] == 0
    _write_synthetic_glb(clip / "frame.glb", height_m=1.75)
    with pytest.raises(FileExistsError):
        ingest_4d_clip_dir(clip, ref_media_root=media)
    assert db.summary()["rigs_total"] == 1


def test_invalid_clay_geometry_and_mixed_trajectories(tmp_path: Path) -> None:
    mesh = _write_synthetic_glb(tmp_path / "model.glb")
    data = mesh.read_bytes()
    mesh.write_bytes(data.replace(b'"POSITION":0', b'"POSITION":9'))
    assert not validate_clay_glb(mesh).is_verified
    mesh.write_bytes(data[:-8] + struct.pack("<f", float("nan")) + data[-4:])
    assert not validate_clay_glb(mesh).is_verified
    trajectory = tmp_path / "motion.npz"
    np.savez(trajectory, poses=np.zeros((10, 3)), translation=np.zeros((11, 3)))
    assert not validate_trajectory_npz(trajectory, expected_frames=10).ok
    np.savez(trajectory, poses=np.array([[float("nan")]]))
    assert not validate_trajectory_npz(trajectory).ok


def test_mining_filters_before_dispatch_and_never_passes_source_db(tmp_path, monkeypatch):
    from reference_studio.spatial_vault import miner

    source = tmp_path / "library.db"
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE TABLE plates (path TEXT, act_group TEXT, sharpness REAL)")
        conn.executemany(
            "INSERT INTO plates VALUES (?,?,?)",
            [("a.jpg", "solo", 300), ("b.jpg", "oral", 350)],
        )
    for name in ("a.jpg", "b.jpg"):
        (tmp_path / name).write_bytes(name.encode())
    args = dict(db_path=source, media_root=tmp_path)
    assert query_mining_candidates(**args, limit=0) == []
    with pytest.raises(ValueError):
        query_mining_candidates(**args, slug="unavailable")
    with pytest.raises(ValueError):
        query_mining_candidates(**args, prefer_table="unknown")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/batch_extract_3d_rigs.py").touch()
    monkeypatch.setattr(
        miner, "check_gpu_mutex", lambda **kw: parse_router_status({"holder": "idle"})
    )

    def fake_extract(cmd, check):
        from contextlib import closing

        snapshot = Path(cmd[cmd.index("--db") + 1])
        assert snapshot != source
        with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT path, sha256, slug, pose, camera FROM image_file").fetchall()
        assert len(rows) == 1 and Path(rows[0][0]).name == "a.jpg"
        _, sha, slug, pose, camera = rows[0]
        stem = f"{slug}_{pose}_{camera}_{sha[:10]}"
        rigs = Path(cmd[cmd.index("--rigs-out") + 1])
        _write_synthetic_glb(rigs / f"{stem}.glb")
        (rigs / "extracted_rigs_manifest.json").write_text(
            json.dumps([{"rig_stem": stem, "sha256": sha}]), encoding="utf8"
        )

    monkeypatch.setattr(miner.subprocess, "run", fake_extract)
    result = mine_spatial_rigs(ref_media_root=tmp_path, db_path=source, act_group="solo")
    assert result["vault_import"]["rigs_inserted"] == 1
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO plates VALUES ('../outside.jpg', 'oral', 500)")
    with pytest.raises(ValueError):
        query_mining_candidates(**args)
