"""CPU JPEG quality ledger for Reference Library plates.

Master rank (ADR / #15): SHA-256 identity, then Q_est / luma quant mean, then
bpp, then resolution, then Laplacian sharpness. Resolution-first is rejected.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image

from .library import default_ref_lib_root
from .path_guard import PathTraversalError, validate_relative_path
from .triage import compute_dhash64, compute_laplacian_sharpness, hamming_distance

WRITTEN_BY = "reference_studio.quality"
DHASH_NEAR_DUP = 5

# Independent JPEG Standard (IJG) luma quantization table at quality 50.
_IJG_LUMA_Q50: tuple[int, ...] = (
    16, 11, 10, 16, 24, 40, 51, 61,
    12, 12, 14, 19, 26, 58, 60, 55,
    14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77,
    24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101,
    72, 92, 95, 98, 112, 100, 103, 99,
)


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ijg_luma_table(quality: int) -> list[int]:
    q = min(100, max(1, int(quality)))
    scale = 5000 / q if q < 50 else 200 - 2 * q
    out: list[int] = []
    for sample in _IJG_LUMA_Q50:
        value = int((sample * scale + 50) // 100)
        out.append(min(255, max(1, value)))
    return out


def estimate_jpeg_quality(luma_table: Iterable[int]) -> int | None:
    """Return IJG quality 1-100 whose luma table is closest to ``luma_table``."""
    table = [int(v) for v in luma_table]
    if len(table) < 64:
        return None
    table = table[:64]
    best_q = 75
    best_err = None
    for quality in range(1, 101):
        estimated = _ijg_luma_table(quality)
        err = sum(abs(a - b) for a, b in zip(table, estimated, strict=True))
        if best_err is None or err < best_err:
            best_err = err
            best_q = quality
    return best_q


def luma_quant_mean(luma_table: Iterable[int] | None) -> float | None:
    if not luma_table:
        return None
    values = [int(v) for v in luma_table]
    if not values:
        return None
    return round(sum(values) / float(len(values)), 4)


def jpeg_luma_table(image: Image.Image) -> list[int] | None:
    tables = getattr(image, "quantization", None)
    if not tables:
        return None
    raw = tables.get(0) if isinstance(tables, dict) else None
    if raw is None and isinstance(tables, dict) and tables:
        raw = next(iter(tables.values()))
    if raw is None:
        return None
    return [int(v) for v in raw]


def measure_plate(path: Path) -> dict[str, Any]:
    """CPU metrics for one on-disk plate. Does not write the file."""
    size = path.stat().st_size
    digest = sha256_file(path)
    with Image.open(path) as image:
        image.load()
        rgb = image.convert("RGB")
        width, height = rgb.size
        dhash_int, dhash_hex = compute_dhash64(rgb)
        laplacian = compute_laplacian_sharpness(rgb)
        luma = jpeg_luma_table(image)
    pixels = max(1, int(width) * int(height))
    # Bytes per pixel, matching the 2026-12-19 audit (`bpp p50=0.090`).
    bpp = round(size / float(pixels), 6)
    q_est = estimate_jpeg_quality(luma) if luma else None
    return {
        "sha256": digest,
        "dhash_hex": dhash_hex,
        "dhash_int": dhash_int,
        "q_est": q_est,
        "luma_quant_mean": luma_quant_mean(luma),
        "bpp": bpp,
        "width": int(width),
        "height": int(height),
        "resolution": int(width) * int(height),
        "laplacian": laplacian,
        "bytes": int(size),
    }


def master_rank_key(row: dict[str, Any]) -> tuple:
    """Higher quality first. SHA-256 is identity, not a sort key."""
    q_est = row.get("q_est")
    luma = row.get("luma_quant_mean")
    bpp = row.get("bpp")
    resolution = row.get("resolution") or 0
    laplacian = row.get("laplacian") or 0.0
    # Lower luma quant mean is higher JPEG quality, so invert it.
    luma_score = 0.0 if luma is None else -float(luma)
    return (
        float(q_est) if q_est is not None else -1.0,
        luma_score,
        float(bpp) if bpp is not None else -1.0,
        int(resolution),
        float(laplacian),
    )


def pick_master(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    present = [row for row in rows if row.get("present")]
    if not present:
        return None
    return max(present, key=master_rank_key)


def _ro_connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _resolve_plate(ref_lib: Path, plate_file: str) -> Path | None:
    rel = (plate_file or "").replace("\\", "/").strip()
    if not rel:
        return None
    try:
        resolved, _rel = validate_relative_path(rel, ref_lib)
    except (PathTraversalError, ValueError, OSError):
        return None
    return resolved


def iter_library_plates(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    tables = {
        str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if "shoot_plates" in tables:
        for row in conn.execute(
            """
            SELECT id, shoot_key, plate_file, sha256, atlas_profile, width, height
            FROM shoot_plates
            ORDER BY shoot_key, plate_file
            """
        ):
            rows.append(
                {
                    "source_table": "shoot_plates",
                    "plate_id": str(row["id"]),
                    "shoot_key": str(row["shoot_key"] or ""),
                    "plate_file": str(row["plate_file"] or "").replace("\\", "/"),
                    "db_sha256": str(row["sha256"] or ""),
                    "atlas_profile": str(row["atlas_profile"] or ""),
                    "db_width": row["width"],
                    "db_height": row["height"],
                }
            )
    if "plates" in tables:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(plates)")}
        source_col = "source_profile" if "source_profile" in cols else "'' AS source_profile"
        for row in conn.execute(
            f"""
            SELECT id, plate_file, sha256, {source_col}
            FROM plates
            ORDER BY plate_file
            """
        ):
            rows.append(
                {
                    "source_table": "plates",
                    "plate_id": str(row["id"]),
                    "shoot_key": "",
                    "plate_file": str(row["plate_file"] or "").replace("\\", "/"),
                    "db_sha256": str(row["sha256"] or ""),
                    "atlas_profile": str(row["source_profile"] or ""),
                    "db_width": None,
                    "db_height": None,
                }
            )
    return rows


def build_quality_ledger(
    *,
    ref_lib: Path | None = None,
    library_db: Path | None = None,
    out_dir: Path,
) -> dict[str, Any]:
    """Scan live plates read-only and write ledger + missing-file report."""
    ref_lib = Path(ref_lib) if ref_lib is not None else default_ref_lib_root()
    library_db = Path(library_db) if library_db is not None else ref_lib / "reference_library.db"
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    conn = _ro_connect(library_db)
    try:
        catalog = iter_library_plates(conn)
    finally:
        conn.close()

    ledger_path = out_dir / "p0_quality_ledger.jsonl"
    missing: list[dict[str, Any]] = []
    present_n = 0
    missing_n = 0
    shoot_pool_present = 0
    shoot_pool_missing = 0
    q_values: list[float] = []
    bpp_values: list[float] = []
    measured: list[dict[str, Any]] = []

    with ledger_path.open("w", encoding="utf-8") as handle:
        for item in catalog:
            path = _resolve_plate(ref_lib, item["plate_file"])
            record: dict[str, Any] = {
                "source_table": item["source_table"],
                "plate_id": item["plate_id"],
                "shoot_key": item["shoot_key"],
                "plate_file": item["plate_file"],
                "path": str(path) if path is not None else "",
                "atlas_profile": item["atlas_profile"],
                "db_sha256": item["db_sha256"],
                "present": False,
                "written_by": WRITTEN_BY,
                "source_evidence": str(library_db),
                "confidence_tier": "verified_cpu",
                "supersedes_id": None,
            }
            if path is None or not path.is_file():
                missing_n += 1
                if item["source_table"] == "shoot_plates":
                    shoot_pool_missing += 1
                    missing.append(
                        {
                            "shoot_key": item["shoot_key"],
                            "plate_file": item["plate_file"],
                            "plate_id": item["plate_id"],
                            "atlas_profile": item["atlas_profile"],
                            "db_sha256": item["db_sha256"],
                        }
                    )
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                continue
            metrics = measure_plate(path)
            record.update(metrics)
            record["present"] = True
            record["sha256_matches_db"] = (
                bool(item["db_sha256"]) and item["db_sha256"] == metrics["sha256"]
            )
            present_n += 1
            if item["source_table"] == "shoot_plates":
                shoot_pool_present += 1
                if metrics["q_est"] is not None:
                    q_values.append(float(metrics["q_est"]))
                bpp_values.append(float(metrics["bpp"]))
            measured.append(record)
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    missing_by_shoot: dict[str, int] = {}
    for row in missing:
        missing_by_shoot[row["shoot_key"]] = missing_by_shoot.get(row["shoot_key"], 0) + 1

    def _median(values: list[float]) -> float | None:
        if not values:
            return None
        ordered = sorted(values)
        mid = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[mid]
        return round((ordered[mid - 1] + ordered[mid]) / 2.0, 6)

    collisions = find_near_dup_groups(measured)
    summary = {
        "schema_version": "1.0.0",
        "written_by": WRITTEN_BY,
        "source_evidence": str(library_db),
        "confidence_tier": "verified_cpu",
        "supersedes_id": None,
        "generated_at_utc": _utc_now(),
        "ref_lib": str(ref_lib),
        "library_db": str(library_db),
        "catalog_rows": len(catalog),
        "present": present_n,
        "missing": missing_n,
        "shoot_plates_present": shoot_pool_present,
        "shoot_plates_missing": shoot_pool_missing,
        "missing_by_shoot": dict(sorted(missing_by_shoot.items())),
        "shoot_plates_q_est_median": _median(q_values),
        "shoot_plates_bpp_median": _median(bpp_values),
        "near_dup_groups": len(collisions),
        "ledger_path": str(ledger_path),
    }
    (out_dir / "p0_quality_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    missing_report = {
        "schema_version": "1.0.0",
        "written_by": WRITTEN_BY,
        "source_evidence": str(library_db),
        "confidence_tier": "verified_cpu",
        "supersedes_id": None,
        "missing_count": len(missing),
        "missing_by_shoot": dict(sorted(missing_by_shoot.items())),
        "missing": missing,
    }
    (out_dir / "p0_missing_files.json").write_text(
        json.dumps(missing_report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (out_dir / "p0_near_dup_groups.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0.0",
                "written_by": WRITTEN_BY,
                "dhash_threshold": DHASH_NEAR_DUP,
                "groups": collisions,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return summary


def find_near_dup_groups(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group present plates by SHA-256 or dHash Hamming <= 5."""
    present = [row for row in rows if row.get("present") and row.get("dhash_hex")]
    parent = list(range(len(present)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    by_sha: dict[str, int] = {}
    hashes: list[int] = []
    for idx, row in enumerate(present):
        hashes.append(int(str(row["dhash_hex"]), 16))
        sha = str(row.get("sha256") or "")
        if sha:
            prev = by_sha.get(sha)
            if prev is None:
                by_sha[sha] = idx
            else:
                union(prev, idx)

    # 3k plates is ~5e6 Hamming comparisons, acceptable on CPU.
    for i in range(len(present)):
        for j in range(i + 1, len(present)):
            if hamming_distance(hashes[i], hashes[j]) <= DHASH_NEAR_DUP:
                union(i, j)

    grouped: dict[int, list[int]] = {}
    for idx in range(len(present)):
        grouped.setdefault(find(idx), []).append(idx)

    out: list[dict[str, Any]] = []
    for members in grouped.values():
        if len(members) < 2:
            continue
        group_rows = [present[i] for i in members]
        master = pick_master(group_rows)
        out.append(
            {
                "size": len(group_rows),
                "master_plate_file": None if master is None else master.get("plate_file"),
                "master_sha256": None if master is None else master.get("sha256"),
                "members": [
                    {
                        "plate_file": row.get("plate_file"),
                        "shoot_key": row.get("shoot_key"),
                        "sha256": row.get("sha256"),
                        "dhash_hex": row.get("dhash_hex"),
                        "q_est": row.get("q_est"),
                        "bpp": row.get("bpp"),
                        "resolution": row.get("resolution"),
                        "laplacian": row.get("laplacian"),
                    }
                    for row in group_rows
                ],
            }
        )
    out.sort(key=lambda g: (-int(g["size"]), str(g["master_plate_file"] or "")))
    return out
