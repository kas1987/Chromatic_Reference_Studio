"""CPU-only perceptual near-duplicate burst & Laplacian sharpness triage for reference plates.

Usage:
    ref-studio triage
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from .library import ReferenceLibrary, default_ref_lib_root
from .path_guard import PathTraversalError, validate_relative_path

DEFAULT_DHASH_THRESHOLD = 5
DEFAULT_SHARPNESS_FLOOR = 80.0


def ensure_triage_columns(conn: sqlite3.Connection) -> None:
    """Idempotently ensure dHash/sharpness triage columns exist on plate_metadata_audit."""
    ReferenceLibrary().ensure_schema(conn)


def compute_dhash64(image_rgb: Image.Image) -> tuple[int, str]:
    """Compute a 64-bit grayscale difference hash (9x8 -> 8x8 horizontal diffs)."""
    gray = image_rgb.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
    arr = np.asarray(gray, dtype=np.int16)
    diff = arr[:, 1:] > arr[:, :-1]
    bits = 0
    for val in diff.flatten():
        bits = (bits << 1) | int(bool(val))
    return bits, f"{bits:016x}"


def compute_laplacian_sharpness(image_rgb: Image.Image, max_edge: int = 512) -> float:
    """Compute resolution-normalized OpenCV Laplacian variance on a <=512px gray copy."""
    w, h = image_rgb.size
    if max(w, h) > max_edge:
        scale = max_edge / float(max(w, h))
        nw = max(8, int(round(w * scale)))
        nh = max(8, int(round(h * scale)))
        resized = image_rgb.resize((nw, nh), Image.Resampling.BILINEAR)
    else:
        resized = image_rgb
    gray = np.asarray(resized.convert("L"), dtype=np.uint8)
    lap = cv2.Laplacian(gray, cv2.CV_64F)
    return round(float(lap.var()), 2)


def hamming_distance(a: int, b: int) -> int:
    """Return Hamming distance between two 64-bit integer hashes."""
    return (a ^ b).bit_count()


def run_cpu_triage(
    *,
    ref_lib_root: Path | None = None,
    db_path: Path | None = None,
    dhash_threshold: int = DEFAULT_DHASH_THRESHOLD,
    sharpness_floor: float = DEFAULT_SHARPNESS_FLOOR,
    force: bool = False,
) -> dict[str, Any]:
    """Scan unique reference plates on CPU for burst near-duplicates and low sharpness."""
    lib = ReferenceLibrary(ref_lib_root=ref_lib_root, db_path=db_path)
    resolved_ref = lib.ref_lib_root

    with lib.connect() as conn:
        lib.ensure_schema(conn)

        rows: list[dict[str, Any]] = []
        seen_sha: set[str] = set()
        # Scan shoot_plates first so shoot_key burst ordering stays deterministic
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='shoot_plates'"
        ).fetchone():
            for r in conn.execute(
                """
                SELECT sp.id AS plate_id, 'shoot_plates' AS source_table, sp.shoot_key,
                       sp.act_group, sp.plate_file, sp.sha256,
                       COALESCE(sp.depth_file, '') != '' AS has_depth,
                       ma.dhash_hex, ma.laplacian_var, ma.cpu_triage_flag
                FROM shoot_plates sp
                LEFT JOIN plate_metadata_audit ma ON ma.plate_id = sp.id
                ORDER BY sp.shoot_key, sp.id
                """
            ):
                rec = dict(r)
                sha = str(rec.get("sha256") or "") or rec["plate_id"]
                if sha not in seen_sha:
                    seen_sha.add(sha)
                    rows.append(rec)

        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='plates'"
        ).fetchone():
            for r in conn.execute(
                """
                SELECT p.id AS plate_id, 'plates' AS source_table,
                       COALESCE(p.source_profile, 'catalog') AS shoot_key,
                       p.act_group, p.plate_file, p.sha256,
                       COALESCE(p.depth_file, '') != '' AS has_depth,
                       ma.dhash_hex, ma.laplacian_var, ma.cpu_triage_flag
                FROM plates p
                LEFT JOIN plate_metadata_audit ma ON ma.plate_id = p.id
                ORDER BY p.id
                """
            ):
                rec = dict(r)
                sha = str(rec.get("sha256") or "") or rec["plate_id"]
                if sha not in seen_sha:
                    seen_sha.add(sha)
                    rows.append(rec)

        # Group by shoot_key and compute dHash + Laplacian sharpness where needed
        per_shoot_kept: dict[str, list[tuple[str, int]]] = defaultdict(list)
        updates: list[tuple[Any, ...]] = []
        counts: Counter[str] = Counter()
        by_act: dict[str, Counter[str]] = defaultdict(Counter)

        for rec in rows:
            plate_id = str(rec["plate_id"])
            shoot_key = str(rec.get("shoot_key") or "catalog")
            act_group = str(rec.get("act_group") or "uncategorized")
            rel_file = str(rec.get("plate_file") or "").strip()

            cached_hex = str(rec.get("dhash_hex") or "").strip()
            cached_lap = rec.get("laplacian_var")
            if not force and len(cached_hex) == 16 and cached_lap is not None:
                d_int = int(cached_hex, 16)
                d_hex = cached_hex
                lap_var = float(cached_lap)
            else:
                try:
                    img_path, _ = validate_relative_path(rel_file, resolved_ref)
                except (PathTraversalError, ValueError):
                    img_path = Path("")
                if not img_path or not img_path.is_file():
                    counts["missing_file"] += 1
                    by_act[act_group]["missing_file"] += 1
                    updates.append(("", "", None, "missing_file", plate_id))
                    continue
                try:
                    with Image.open(img_path) as opened:
                        rgb = opened.convert("RGB")
                        d_int, d_hex = compute_dhash64(rgb)
                        lap_var = compute_laplacian_sharpness(rgb)
                except Exception:
                    counts["unreadable"] += 1
                    by_act[act_group]["unreadable"] += 1
                    updates.append(("", "", None, "unreadable", plate_id))
                    continue

            near_dup_of = ""
            for kept_id, kept_hash in per_shoot_kept[shoot_key]:
                if hamming_distance(d_int, kept_hash) <= dhash_threshold:
                    near_dup_of = kept_id
                    break

            if near_dup_of:
                flag = "near_dup_burst"
            elif lap_var < sharpness_floor:
                flag = "low_sharpness"
            else:
                flag = "keep"
                per_shoot_kept[shoot_key].append((plate_id, d_int))

            counts[flag] += 1
            by_act[act_group][flag] += 1
            updates.append((d_hex, near_dup_of, lap_var, flag, plate_id))

        # Apply updates by sha256 when available so duplicate rows mirror the same triage
        by_sha_updates: list[tuple[Any, ...]] = []
        id_to_sha = {str(r["plate_id"]): str(r.get("sha256") or "") for r in rows}
        for d_hex, near_dup_of, lap_var, flag, plate_id in updates:
            sha = id_to_sha.get(plate_id, "")
            if sha:
                by_sha_updates.append((d_hex, near_dup_of, lap_var, flag, sha))

        conn.executemany(
            """
            UPDATE plate_metadata_audit
            SET dhash_hex = ?, near_dup_of = ?, laplacian_var = ?, cpu_triage_flag = ?
            WHERE plate_id = ?
            """,
            updates,
        )
        if by_sha_updates:
            conn.executemany(
                """
                UPDATE plate_metadata_audit
                SET dhash_hex = ?, near_dup_of = ?, laplacian_var = ?, cpu_triage_flag = ?
                WHERE sha256 = ?
                """,
                by_sha_updates,
            )
        conn.commit()

    summary = {
        "schema_version": "1.0.0",
        "written_by": "reference_studio.triage",
        "source_evidence": str(lib.db_path),
        "confidence_tier": "verified_cpu",
        "supersedes_id": None,
        "total_unique_scanned": len(rows),
        "dhash_threshold": dhash_threshold,
        "sharpness_floor": sharpness_floor,
        "counts": dict(counts),
        "by_act_group": {k: dict(v) for k, v in sorted(by_act.items())},
    }
    out_path = resolved_ref / "cpu_triage_summary.json"
    out_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    summary["summary_path"] = str(out_path)
    return summary


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `ref-studio triage`."""
    parser = argparse.ArgumentParser(
        prog="ref-studio triage",
        description="Run CPU dHash & sharpness triage on plates.",
    )
    parser.add_argument("--ref-lib", type=Path, default=default_ref_lib_root())
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--dhash-threshold", type=int, default=DEFAULT_DHASH_THRESHOLD)
    parser.add_argument("--sharpness-floor", type=float, default=DEFAULT_SHARPNESS_FLOOR)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    res = run_cpu_triage(
        ref_lib_root=args.ref_lib,
        db_path=args.db,
        dhash_threshold=args.dhash_threshold,
        sharpness_floor=args.sharpness_floor,
        force=args.force,
    )
    print(
        f"[OK] CPU triage scanned {res['total_unique_scanned']} unique plates: "
        f"{res['counts']} -> {res['summary_path']}"
    )
    return 0


main = cli_main


if __name__ == "__main__":
    raise SystemExit(cli_main())
