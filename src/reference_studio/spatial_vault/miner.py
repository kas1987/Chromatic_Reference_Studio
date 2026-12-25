"""Pass 2 orchestrator: mine sharp keepers into spatial_vault.db with GPU mutex guard."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reference_studio.path_guard import safe_output_path
from reference_studio.spatial_vault.importer import import_existing_assets, media_path
from reference_studio.spatial_vault.schema import DEFAULT_VAULT_SUBDIR, SpatialVaultDB, sha256_file

DEFAULT_MIN_SHARPNESS = 280.0
DEFAULT_ROUTER_TIMEOUT_S = 30


@dataclass(frozen=True)
class GpuMutexStatus:
    """Parsed snapshot from `python -m chromatic_router status`."""

    is_idle: bool
    holder: str
    free_vram_mib: int | None
    reason: str
    raw: dict[str, Any]


@dataclass(frozen=True)
class ExtractionCandidate:
    """A single sharp keeper eligible for 3D rig extraction."""

    abs_path: str
    sha256: str
    slug: str
    pose: str
    camera: str
    interaction_bucket: str
    rig_stem: str
    sharpness: float | None = None


def parse_router_status(payload: dict[str, Any]) -> GpuMutexStatus:
    """Interpret chromatic_router JSON status per chromatic-router skill rules."""
    holder = str(payload.get("holder") or "unknown").strip().lower()
    vram_error = str(payload.get("vram_error") or "")
    if holder == "unknown" and "llama-server.exe" in vram_error.lower():
        holder = "lmstudio"

    device = payload.get("device") or {}
    free_vram: int | None = None
    if isinstance(device, dict):
        total = device.get("memory_total_mib")
        used = device.get("memory_used_mib")
        if isinstance(total, (int, float)) and isinstance(used, (int, float)):
            if math.isfinite(total) and math.isfinite(used):
                free_vram = max(0, int(total - used))

    if holder == "idle" and not vram_error and not payload.get("hold"):
        return GpuMutexStatus(
            is_idle=True,
            holder=holder,
            free_vram_mib=free_vram,
            reason="GPU router reports idle",
            raw=payload,
        )

    vram_note = f" (free_vram={free_vram} MiB)" if free_vram is not None else ""
    return GpuMutexStatus(
        is_idle=False,
        holder=holder,
        free_vram_mib=free_vram,
        reason=f"GPU busy: chromatic_router holder={holder!r}{vram_note}",
        raw=payload,
    )


def check_gpu_mutex(
    *,
    python_exe: str | Path = "python",
    timeout_s: int = DEFAULT_ROUTER_TIMEOUT_S,
) -> GpuMutexStatus:
    """Run read-only `python -m chromatic_router status` and fail-safe on errors."""
    try:
        proc = subprocess.run(
            [str(python_exe), "-m", "chromatic_router", "status"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return GpuMutexStatus(
            is_idle=False,
            holder="unknown",
            free_vram_mib=None,
            reason=f"Failed to run chromatic_router status: {exc}",
            raw={},
        )

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:240]
        return GpuMutexStatus(
            is_idle=False,
            holder="unknown",
            free_vram_mib=None,
            reason=f"chromatic_router status exited {proc.returncode}: {detail}",
            raw={},
        )

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return GpuMutexStatus(
            is_idle=False,
            holder="unknown",
            free_vram_mib=None,
            reason=f"Invalid JSON from chromatic_router status: {exc}",
            raw={},
        )
    if not isinstance(payload, dict):
        return GpuMutexStatus(
            is_idle=False,
            holder="unknown",
            free_vram_mib=None,
            reason="Unexpected non-object JSON from chromatic_router status",
            raw={},
        )
    return parse_router_status(payload)


def _existing_source_shas(vault_root: Path) -> set[str]:
    db = SpatialVaultDB(vault_root)
    if not db.db_path.is_file():
        return set()
    with closing(db.connect(read_only=True)) as conn:
        rows = conn.execute(
            "SELECT source_image_sha256 FROM spatial_rig_3d WHERE source_image_sha256 IS NOT NULL"
        ).fetchall()
    return {str(r[0]) for r in rows if r[0]}


def _discover_ledger_table(
    conn: sqlite3.Connection, *, prefer_table: str | None = None
) -> dict[str, Any]:
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    candidates = ["image_file", "images", "image_analysis_metrics", "plates", "shoot_plates"]
    if prefer_table is not None and (prefer_table not in candidates or prefer_table not in tables):
        raise ValueError(f"Unsupported or missing image table: {prefer_table!r}")
    table = (
        prefer_table
        if (prefer_table and prefer_table in tables)
        else next((t for t in candidates if t in tables), None)
    )
    if not table:
        raise RuntimeError(f"No recognized image table in DB. Tables: {sorted(tables)}")

    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    path_col = next(
        (c for c in ("plate_file", "relative_path", "rel_path", "filepath", "path") if c in cols),
        None,
    )
    if not path_col:
        raise RuntimeError(f"No path column found in `{table}`. Columns: {sorted(cols)}")

    slug_col = next(
        (c for c in ("slug", "source_profile", "atlas_profile", "canonical_slug") if c in cols),
        None,
    )
    pose_col = next((c for c in ("pose", "body_view", "framing") if c in cols), None)
    bucket_col = next((c for c in ("act_group", "visual_act") if c in cols), None)
    return {
        "table": table,
        "columns": cols,
        "path_col": path_col,
        "slug_col": slug_col,
        "pose_col": pose_col,
        "bucket_col": bucket_col,
        "has_sha256": "sha256" in cols,
        "has_keeper": "is_keeper" in cols,
        "has_frame": "frame" in cols,
        "has_sharpness": "sharpness" in cols,
        "has_camera": "camera" in cols,
        "has_shoot_key": "shoot_key" in cols,
    }


def query_mining_candidates(
    *,
    db_path: str | Path,
    media_root: str | Path,
    vault_root: str | Path | None = None,
    slug: str | None = None,
    shoot_key: str | None = None,
    pose: str | None = None,
    camera: str | None = None,
    act_group: str | None = None,
    min_sharpness: float = DEFAULT_MIN_SHARPNESS,
    limit: int = 10,
    prefer_table: str | None = None,
) -> list[ExtractionCandidate]:
    """Query source DB for sharp keepers not yet registered in spatial_vault.db."""
    if limit < 0 or not math.isfinite(min_sharpness) or min_sharpness < 0:
        raise ValueError("Invalid limit or sharpness")
    if limit == 0:
        return []
    source_db = Path(db_path).resolve()
    root_dir = Path(media_root).resolve()
    vault_dir = (
        Path(vault_root).resolve()
        if vault_root is not None
        else safe_output_path(root_dir, DEFAULT_VAULT_SUBDIR)
    )
    if not source_db.is_file():
        raise FileNotFoundError(f"Source database not found: {source_db}")

    already_registered = _existing_source_shas(vault_dir)

    uri = f"{source_db.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        meta = _discover_ledger_table(
            conn, prefer_table=prefer_table or ("shoot_plates" if shoot_key else None)
        )
        for value, column in (
            (shoot_key, "has_shoot_key"),
            (slug, "slug_col"),
            (pose, "pose_col"),
            (camera, "has_camera"),
            (act_group, "bucket_col"),
        ):
            if value and not meta[column]:
                raise ValueError(f"Filter unavailable in source ledger: {column}")
        where = ["1=1"]
        cols = meta["columns"]
        if "quality_tier" in cols:
            where.append("COALESCE(quality_tier, '') != 'reject_bad'")
        if "disposition" in cols:
            where.append("COALESCE(disposition, '') NOT IN ('archive','reject')")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "id" in cols:
            if "plate_depth_tags" in tables:
                where.append(
                    "NOT EXISTS (SELECT 1 FROM plate_depth_tags t "
                    f"WHERE t.plate_id = {meta['table']}.id "
                    "AND (t.disposition IN ('archive','reject') OR t.quality_tier = 'reject_bad'))"
                )
            if "archived_plates_log" in tables:
                where.append(
                    "NOT EXISTS (SELECT 1 FROM archived_plates_log a "
                    f"WHERE a.plate_id = {meta['table']}.id)"
                )
        params: list[Any] = []
        if meta["has_keeper"]:
            where.append("is_keeper = 1")
        if meta["has_frame"]:
            where.append("frame = 1")
        if "id" in cols and "plate_metadata_audit" in tables and not meta["has_sharpness"]:
            where.append(
                "EXISTS (SELECT 1 FROM plate_metadata_audit ma "
                f"WHERE ma.plate_id = {meta['table']}.id "
                "AND ma.cpu_triage_flag = 'keep' AND ma.laplacian_var >= ?)"
            )
            params.append(min_sharpness)
        if meta["has_sharpness"]:
            where.append("sharpness >= ?")
            params.append(min_sharpness)
        if shoot_key and meta["has_shoot_key"]:
            where.append("shoot_key = ?")
            params.append(shoot_key)
        if slug and meta["slug_col"]:
            where.append(f"{meta['slug_col']} = ?")
            params.append(slug)
        if pose and meta["pose_col"]:
            where.append(f"{meta['pose_col']} = ?")
            params.append(pose)
        if camera and meta["has_camera"]:
            where.append("camera = ?")
            params.append(camera)
        if act_group and meta["bucket_col"]:
            where.append(f"{meta['bucket_col']} = ?")
            params.append(act_group)

        select = [f"{meta['path_col']} AS img_path"]
        if meta["has_sha256"]:
            select.append("sha256")
        if meta["slug_col"]:
            select.append(f"{meta['slug_col']} AS slug")
        if meta["pose_col"]:
            select.append(f"{meta['pose_col']} AS pose")
        if meta["has_camera"]:
            select.append("camera")
        if meta["bucket_col"]:
            select.append(f"{meta['bucket_col']} AS interaction_bucket")
        if meta["has_sharpness"]:
            select.append("sharpness")

        order_by = "ORDER BY sharpness DESC" if meta["has_sharpness"] else "ORDER BY ROWID ASC"
        sql = f"""
            SELECT {", ".join(select)}
            FROM {meta["table"]}
            WHERE {" AND ".join(where)}
            {order_by}
        """
        return _eligible_rows(conn.execute(sql, params), root_dir, already_registered, slug, limit)
    finally:
        conn.close()


def _eligible_rows(rows, root_dir, already_registered, slug, limit):
    out: list[ExtractionCandidate] = []
    seen_sha: set[str] = set()
    for row in rows:
        if not row["img_path"]:
            continue
        abs_p = media_path(root_dir, str(row["img_path"]))
        if abs_p.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"} or not abs_p.is_file():
            continue

        row_keys = set(row.keys())
        sha = str(row["sha256"]) if "sha256" in row_keys and row["sha256"] else sha256_file(abs_p)
        if sha in already_registered or sha in seen_sha:
            continue
        seen_sha.add(sha)

        slug_val = str(row["slug"]) if "slug" in row_keys and row["slug"] else (slug or "atlas")
        pose_val = str(row["pose"]) if "pose" in row_keys and row["pose"] else "stand"
        cam_val = str(row["camera"]) if "camera" in row_keys and row["camera"] else "cam"
        bucket_val = (
            str(row["interaction_bucket"])
            if "interaction_bucket" in row_keys and row["interaction_bucket"]
            else "solo"
        )
        sharp_val = (
            float(row["sharpness"])
            if "sharpness" in row_keys and row["sharpness"] is not None
            else None
        )
        rig_stem = f"{slug_val}_{pose_val}_{cam_val}_{sha[:10]}"
        if not re.fullmatch(r"[\w.-]+", rig_stem) or len(rig_stem) > 200:
            raise ValueError("Unsafe rig stem from source ledger")
        out.append(
            ExtractionCandidate(
                abs_path=str(abs_p.resolve()),
                sha256=sha,
                slug=slug_val,
                pose=pose_val,
                camera=cam_val,
                interaction_bucket=bucket_val,
                rig_stem=rig_stem,
                sharpness=sharp_val,
            )
        )
        if len(out) >= limit:
            break
    return out


def mine_spatial_rigs(
    *,
    ref_media_root: str | Path,
    db_path: str | Path | None = None,
    vault_root: str | Path | None = None,
    slug: str | None = None,
    shoot_key: str | None = None,
    pose: str | None = None,
    camera: str | None = None,
    act_group: str | None = None,
    min_sharpness: float = DEFAULT_MIN_SHARPNESS,
    limit: int = 10,
    batch_size: int = 4,
    render_passes: bool = True,
    dry_run: bool = False,
    extractor_python: str | Path | None = None,
    router_python: str | Path = "python",
) -> dict[str, Any]:
    """Orchestrate Pass 2 mining: query keepers -> check GPU mutex -> extract -> register."""
    media_root = Path(ref_media_root).resolve()
    source_db = (
        Path(db_path).resolve() if db_path is not None else (media_root / "reference_library.db")
    )
    target_vault = (
        Path(vault_root).resolve()
        if vault_root is not None
        else safe_output_path(media_root, DEFAULT_VAULT_SUBDIR)
    )

    if batch_size < 1:
        raise ValueError("Invalid batch size")
    candidates = query_mining_candidates(
        db_path=source_db,
        media_root=media_root,
        vault_root=target_vault,
        slug=slug,
        shoot_key=shoot_key,
        pose=pose,
        camera=camera,
        act_group=act_group,
        min_sharpness=min_sharpness,
        limit=limit,
    )

    report: dict[str, Any] = {
        "ref_media_root": str(media_root),
        "source_db": str(source_db),
        "vault_root": str(target_vault),
        "dry_run": dry_run,
        "candidates_found": len(candidates),
        "candidates": [
            {
                "rig_stem": c.rig_stem,
                "sha256": c.sha256,
                "slug": c.slug,
                "pose": c.pose,
                "interaction_bucket": c.interaction_bucket,
                "sharpness": c.sharpness,
                "abs_path": c.abs_path,
            }
            for c in candidates
        ],
    }

    if dry_run or not candidates:
        report["status"] = "dry_run" if dry_run else "no_new_candidates"
        return report

    gpu_status = check_gpu_mutex(python_exe=router_python)
    report["gpu_mutex"] = {
        "is_idle": gpu_status.is_idle,
        "holder": gpu_status.holder,
        "free_vram_mib": gpu_status.free_vram_mib,
        "reason": gpu_status.reason,
    }
    if not gpu_status.is_idle:
        report["status"] = "blocked_gpu_busy"
        return report

    batch_script = safe_output_path(media_root, "scripts/batch_extract_3d_rigs.py")
    if not batch_script.is_file():
        raise FileNotFoundError(f"Extractor script not found: {batch_script}")

    py_exe = str(extractor_python or sys.executable)
    # The legacy extractor re-queries its database, ignores act_group and
    # clears its staging directory. Give it only the approved rows and a
    # private staging tree, never the source catalog or a previous run.
    with tempfile.TemporaryDirectory(prefix="spatial-mine-") as directory:
        work = Path(directory)
        selected_db = work / "selected.sqlite"
        with closing(sqlite3.connect(selected_db)) as conn, conn:
            conn.execute(
                "CREATE TABLE image_file (path TEXT, sha256 TEXT, "
                "slug TEXT, pose TEXT, camera TEXT)"
            )
            conn.executemany(
                "INSERT INTO image_file VALUES (?,?,?,?,?)",
                [(c.abs_path, c.sha256, c.slug, c.pose, c.camera) for c in candidates],
            )
        rigs = work / "assets" / "rigs"
        rigs.mkdir(parents=True)
        cmd = [
            py_exe,
            str(batch_script),
            "--db",
            str(selected_db),
            "--media-root",
            str(work),
            "--rigs-out",
            str(rigs),
            "--staging",
            str(work / "staging"),
            "--limit",
            str(len(candidates)),
            "--batch-size",
            str(batch_size),
        ]
        if render_passes:
            cmd.append("--render-passes")
        subprocess.run(cmd, check=True)
        manifest_path = rigs / "extracted_rigs_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        by_stem = {c.rig_stem: c for c in candidates}
        if not manifest:
            raise RuntimeError("Extractor produced no rigs")
        for item in manifest:
            candidate = by_stem[item["rig_stem"]]
            item["interaction_bucket"] = candidate.interaction_bucket
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        import_report = import_existing_assets(
            work,
            vault_root=target_vault,
            dry_run=False,
            written_by="mine_spatial_rigs",
        )
    report["status"] = "completed"
    report["vault_import"] = import_report
    return report
