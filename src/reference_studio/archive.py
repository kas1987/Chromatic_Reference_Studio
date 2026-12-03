"""Reversibly archive CPU-triaged reject reference plates (`near_dup_burst`, `low_sharpness`).

Usage:
    ref-studio archive-rejects            # dry-run (default)
    ref-studio archive-rejects --apply      # move files & update DB
    ref-studio archive-rejects --restore <archive_manifest.json>
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .library import ReferenceLibrary, default_ref_lib_root
from .path_guard import PathTraversalError, normalize_relative_posix, validate_relative_path

DEFAULT_FLAGS: tuple[str, ...] = ("near_dup_burst", "low_sharpness")
SCHEMA_VERSION = "1.0.0"


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [str(r["name"]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def ensure_archive_log_table(conn: sqlite3.Connection) -> None:
    """Idempotently ensure archived_plates_log exists."""
    ReferenceLibrary().ensure_schema(conn)


def _normalize_rel(rel: str) -> str:
    return str(rel or "").strip().replace("\\", "/")


def _move_rel_file(ref_lib: Path, src_rel: str, dst_rel: str) -> tuple[bool, bool]:
    """Safely move src_rel -> dst_rel inside ref_lib. Return (moved, missing)."""
    src_path, _ = validate_relative_path(src_rel, ref_lib)
    dst_path, _ = validate_relative_path(dst_rel, ref_lib)
    if not src_path.is_file():
        return (False, not dst_path.is_file())
    if src_path.resolve() == dst_path.resolve():
        return (False, False)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src_path), str(dst_path))
    return (True, False)


def _collect_candidates(
    conn: sqlite3.Connection,
    flags: tuple[str, ...],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (candidates_to_archive, skipped_locked) across shoot_plates and plates."""
    if not flags or not _table_exists(conn, "plate_metadata_audit"):
        return ([], [])

    locked_ids: set[str] = set()
    locked_shas: set[str] = set()
    locked_files: set[str] = set()
    if _table_exists(conn, "plate_depth_tags"):
        dcols = set(_table_columns(conn, "plate_depth_tags"))
        where_locked = (
            "WHERE review_status = 'locked' OR confidence_tier = 'locked_human'"
            if "confidence_tier" in dcols
            else "WHERE review_status = 'locked'"
        )
        file_sel = "plate_file" if "plate_file" in dcols else "'' AS plate_file"
        for r in conn.execute(
            f"SELECT plate_id, sha256, {file_sel} FROM plate_depth_tags {where_locked}"
        ):
            if r["plate_id"]:
                locked_ids.add(str(r["plate_id"]))
            if r["sha256"]:
                locked_shas.add(str(r["sha256"]))
            pf = normalize_relative_posix(r["plate_file"])
            if pf:
                locked_files.add(pf)

    placeholders = ",".join("?" for _ in flags)
    raw_rows: list[dict[str, Any]] = []

    if _table_exists(conn, "shoot_plates"):
        query = (
            "SELECT ma.cpu_triage_flag AS reason, 'shoot_plates' AS source_table, sp.* "
            "FROM plate_metadata_audit ma "
            "JOIN shoot_plates sp ON ma.source_table = 'shoot_plates' AND ma.plate_id = sp.id "
            f"WHERE ma.cpu_triage_flag IN ({placeholders}) "
            "ORDER BY sp.shoot_key, sp.id"
        )
        for r in conn.execute(query, flags):
            raw_rows.append(dict(r))

    if _table_exists(conn, "plates"):
        query = (
            "SELECT ma.cpu_triage_flag AS reason, 'plates' AS source_table, p.* "
            "FROM plate_metadata_audit ma "
            "JOIN plates p ON ma.source_table = 'plates' AND ma.plate_id = p.id "
            f"WHERE ma.cpu_triage_flag IN ({placeholders}) "
            "ORDER BY p.id"
        )
        for r in conn.execute(query, flags):
            raw_rows.append(dict(r))

    to_archive: list[dict[str, Any]] = []
    skipped_locked: list[dict[str, Any]] = []
    for rec in raw_rows:
        pid = str(rec["id"])
        sha = str(rec.get("sha256") or "")
        pf = normalize_relative_posix(rec.get("plate_file"))
        if pid in locked_ids or (sha and sha in locked_shas) or (pf and pf in locked_files):
            skipped_locked.append(
                {
                    "plate_id": pid,
                    "source_table": rec["source_table"],
                    "sha256": sha,
                    "reason": rec["reason"],
                }
            )
            continue
        to_archive.append(rec)
    return (to_archive, skipped_locked)


def _active_referenced_paths(
    conn: sqlite3.Connection,
    archived_keys: set[tuple[str, str]],
) -> set[str]:
    """Collect all plate_file and sidecar paths still used by non-archived rows."""
    active: set[str] = set()
    for table in ("shoot_plates", "plates"):
        if not _table_exists(conn, table):
            continue
        for r in conn.execute(
            f"SELECT id, plate_file, depth_file, pose_file, outline_file FROM {table}"
        ):
            key = (table, str(r["id"]))
            if key in archived_keys:
                continue
            for col in ("plate_file", "depth_file", "pose_file", "outline_file"):
                val = _normalize_rel(str(r[col] or ""))
                if val:
                    active.add(val)
    return active


def archive_triage_rejects(
    *,
    ref_lib_root: Path | None = None,
    db_path: Path | None = None,
    flags: Sequence[str] = DEFAULT_FLAGS,
    apply: bool = False,
    archive_tag: str | None = None,
) -> dict[str, Any]:
    """Dry-run or apply reversible archival for CPU-triaged reject plates."""
    lib = ReferenceLibrary(ref_lib_root=ref_lib_root, db_path=db_path)
    resolved_ref = lib.ref_lib_root
    resolved_db = lib.db_path
    norm_flags = tuple(str(f).strip() for f in flags if str(f).strip())
    tag = (
        archive_tag.strip()
        if archive_tag and archive_tag.strip()
        else f"cpu_triage_{datetime.now(UTC).strftime('%Y-%m-%d')}"
    )
    archive_rel_dir = f"archive/{tag}"
    manifest_rel = f"{archive_rel_dir}/archive_manifest.json"
    manifest_path, _ = validate_relative_path(manifest_rel, resolved_ref)

    with lib.connect() as conn:
        to_archive, skipped_locked = _collect_candidates(conn, norm_flags)
        archived_keys = {(str(r["source_table"]), str(r["id"])) for r in to_archive}
        active_paths = _active_referenced_paths(conn, archived_keys)

        plate_tags_by_id: dict[str, list[str]] = {}
        if _table_exists(conn, "plate_tags"):
            for r in conn.execute("SELECT plate_id, tag FROM plate_tags ORDER BY plate_id, tag"):
                plate_tags_by_id.setdefault(str(r["plate_id"]), []).append(str(r["tag"]))

        plan_entries: list[dict[str, Any]] = []
        reason_counts: Counter[str] = Counter()
        table_counts: Counter[str] = Counter()
        unique_shas: set[str] = set()

        for rec in to_archive:
            reason = str(rec["reason"])
            source_table = str(rec["source_table"])
            plate_id = str(rec["id"])
            sha = str(rec.get("sha256") or "")
            orig_rel = _normalize_rel(str(rec.get("plate_file") or ""))
            dst_rel = f"{archive_rel_dir}/{reason}/{orig_rel}"

            # Validate path safety up front for both dry-run and apply
            validate_relative_path(orig_rel, resolved_ref)
            validate_relative_path(dst_rel, resolved_ref)

            sidecars: list[dict[str, Any]] = []
            for col in ("depth_file", "pose_file", "outline_file"):
                sc_rel = _normalize_rel(str(rec.get(col) or ""))
                if not sc_rel:
                    continue
                validate_relative_path(sc_rel, resolved_ref)
                if sc_rel in active_paths:
                    sidecars.append(
                        {
                            "kind": col,
                            "original_rel_path": sc_rel,
                            "archived_rel_path": "",
                            "shared_kept": True,
                            "moved": False,
                        }
                    )
                else:
                    sc_dst = f"{archive_rel_dir}/{reason}/{sc_rel}"
                    validate_relative_path(sc_dst, resolved_ref)
                    sidecars.append(
                        {
                            "kind": col,
                            "original_rel_path": sc_rel,
                            "archived_rel_path": sc_dst,
                            "shared_kept": False,
                            "moved": False,
                        }
                    )

            row_snapshot = {k: v for k, v in rec.items() if k not in ("reason", "source_table")}
            extra_tags = plate_tags_by_id.get(plate_id, []) if source_table == "plates" else []

            plan_entries.append(
                {
                    "plate_id": plate_id,
                    "source_table": source_table,
                    "sha256": sha,
                    "reason": reason,
                    "original_rel_path": orig_rel,
                    "archived_rel_path": dst_rel,
                    "plate_shared_kept": orig_rel in active_paths,
                    "plate_moved": False,
                    "plate_missing": False,
                    "sidecars": sidecars,
                    "extra_tags": extra_tags,
                    "row": row_snapshot,
                }
            )
            reason_counts[reason] += 1
            table_counts[source_table] += 1
            if sha:
                unique_shas.add(sha)

        files_moved = 0
        sidecars_moved = 0
        sidecars_preserved = 0
        missing_files = 0
        now_iso = datetime.now(UTC).isoformat()

        if apply and plan_entries:
            moved_sidecar_srcs: set[str] = set()
            for entry in plan_entries:
                if not entry["plate_shared_kept"] and entry["original_rel_path"]:
                    moved, missing = _move_rel_file(
                        resolved_ref,
                        entry["original_rel_path"],
                        entry["archived_rel_path"],
                    )
                    entry["plate_moved"] = moved
                    entry["plate_missing"] = missing
                    if moved:
                        files_moved += 1
                    elif missing:
                        missing_files += 1

                for sc in entry["sidecars"]:
                    if sc["shared_kept"]:
                        sidecars_preserved += 1
                        continue
                    sc_orig = sc["original_rel_path"]
                    if sc_orig in moved_sidecar_srcs:
                        continue
                    moved, _missing = _move_rel_file(resolved_ref, sc_orig, sc["archived_rel_path"])
                    sc["moved"] = moved
                    if moved:
                        sidecars_moved += 1
                        moved_sidecar_srcs.add(sc_orig)

            lib.ensure_schema(conn)
            affected_albums: set[int] = set()
            has_plate_tags = _table_exists(conn, "plate_tags")
            has_audit = _table_exists(conn, "plate_metadata_audit")
            has_shoots = _table_exists(conn, "shoots")

            for entry in plan_entries:
                conn.execute(
                    """
                    INSERT INTO archived_plates_log (
                        plate_id, source_table, sha256, reason,
                        original_rel_path, archived_rel_path,
                        row_json, extra_tags_json, sidecars_json,
                        manifest_path, archived_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entry["plate_id"],
                        entry["source_table"],
                        entry["sha256"],
                        entry["reason"],
                        entry["original_rel_path"],
                        entry["archived_rel_path"],
                        json.dumps(entry["row"], ensure_ascii=False),
                        json.dumps(entry["extra_tags"], ensure_ascii=False),
                        json.dumps(entry["sidecars"], ensure_ascii=False),
                        manifest_rel,
                        now_iso,
                    ),
                )
                if entry["source_table"] == "plates":
                    if has_plate_tags:
                        conn.execute(
                            "DELETE FROM plate_tags WHERE plate_id = ?",
                            (entry["plate_id"],),
                        )
                    conn.execute("DELETE FROM plates WHERE id = ?", (entry["plate_id"],))
                elif entry["source_table"] == "shoot_plates":
                    alb = entry["row"].get("album_id")
                    if alb is not None:
                        affected_albums.add(int(alb))
                    conn.execute(
                        "DELETE FROM shoot_plates WHERE id = ?",
                        (entry["plate_id"],),
                    )

                if has_audit:
                    conn.execute(
                        """
                        UPDATE plate_metadata_audit
                        SET cpu_triage_flag = ?, updated_at = ?
                        WHERE source_table = ? AND plate_id = ?
                        """,
                        (
                            f"archived_{entry['reason']}",
                            now_iso,
                            entry["source_table"],
                            entry["plate_id"],
                        ),
                    )

            if has_shoots and affected_albums and _table_exists(conn, "shoot_plates"):
                for alb_id in sorted(affected_albums):
                    remaining = conn.execute(
                        "SELECT COUNT(*) FROM shoot_plates WHERE album_id = ?",
                        (alb_id,),
                    ).fetchone()[0]
                    conn.execute(
                        "UPDATE shoots SET plates_on_disk = ? WHERE album_id = ?",
                        (int(remaining), alb_id),
                    )
            conn.commit()
        else:
            sidecars_preserved = sum(
                1 for e in plan_entries for sc in e["sidecars"] if sc["shared_kept"]
            )

    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "applied": bool(apply),
        "archived_at": now_iso if apply else "",
        "ref_lib_root": str(resolved_ref),
        "db_path": str(resolved_db),
        "flags": list(norm_flags),
        "archive_dir": archive_rel_dir,
        "manifest_path": str(manifest_path),
        "manifest_rel_path": manifest_rel,
        "candidate_rows": len(plan_entries),
        "unique_sha_count": len(unique_shas),
        "skipped_locked_count": len(skipped_locked),
        "skipped_locked": skipped_locked,
        "by_reason": dict(sorted(reason_counts.items())),
        "by_table": dict(sorted(table_counts.items())),
        "files_moved": files_moved,
        "sidecars_moved": sidecars_moved,
        "sidecars_preserved_shared": sidecars_preserved,
        "missing_files": missing_files,
        "entries": plan_entries,
    }

    if apply:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps(result, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return result


def restore_from_manifest(
    manifest_path: Path,
    *,
    ref_lib_root: Path | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Restore archived plates and sidecars from an archive_manifest.json back to active DB/disk."""
    mpath = Path(manifest_path).resolve()
    manifest = json.loads(mpath.read_text(encoding="utf-8"))

    if ref_lib_root is not None:
        resolved_ref = Path(ref_lib_root).resolve()
    else:
        raw_root = str(manifest.get("ref_lib_root") or "").strip()
        resolved_ref = Path(raw_root).resolve() if raw_root else default_ref_lib_root()

    if db_path is not None:
        resolved_db = Path(db_path).resolve()
    else:
        raw_db = str(manifest.get("db_path") or "").strip()
        resolved_db = (
            Path(raw_db).resolve() if raw_db else (resolved_ref / "reference_library.db").resolve()
        )

    entries = list(manifest.get("entries") or [])
    files_restored = 0
    sidecars_restored = 0
    rows_restored = 0
    now_iso = datetime.now(UTC).isoformat()

    lib = ReferenceLibrary(ref_lib_root=resolved_ref, db_path=resolved_db)
    with lib.connect() as conn:
        plates_cols = (
            set(_table_columns(conn, "plates")) if _table_exists(conn, "plates") else set()
        )
        shoot_cols = (
            set(_table_columns(conn, "shoot_plates"))
            if _table_exists(conn, "shoot_plates")
            else set()
        )
        has_tags = _table_exists(conn, "plate_tags")
        has_audit = _table_exists(conn, "plate_metadata_audit")
        has_log = _table_exists(conn, "archived_plates_log")
        has_shoots = _table_exists(conn, "shoots")
        affected_albums: set[int] = set()

        for entry in entries:
            orig_rel = _normalize_rel(str(entry.get("original_rel_path") or ""))
            arch_rel = _normalize_rel(str(entry.get("archived_rel_path") or ""))
            if orig_rel and arch_rel:
                try:
                    moved, _missing = _move_rel_file(resolved_ref, arch_rel, orig_rel)
                    if moved:
                        files_restored += 1
                except (PathTraversalError, ValueError):
                    pass

            for sc in entry.get("sidecars") or []:
                sc_orig = _normalize_rel(str(sc.get("original_rel_path") or ""))
                sc_arch = _normalize_rel(str(sc.get("archived_rel_path") or ""))
                if sc_orig and sc_arch and not sc.get("shared_kept"):
                    try:
                        moved, _missing = _move_rel_file(resolved_ref, sc_arch, sc_orig)
                        if moved:
                            sidecars_restored += 1
                    except (PathTraversalError, ValueError):
                        pass

            source_table = str(entry.get("source_table") or "")
            plate_id = str(entry.get("plate_id") or "")
            row = dict(entry.get("row") or {})
            valid_cols = shoot_cols if source_table == "shoot_plates" else plates_cols
            insert_cols = [c for c in row.keys() if c in valid_cols]
            if insert_cols and source_table in ("shoot_plates", "plates"):
                cols_sql = ", ".join(insert_cols)
                ph_sql = ", ".join("?" for _ in insert_cols)
                conn.execute(
                    f"INSERT OR REPLACE INTO {source_table} ({cols_sql}) VALUES ({ph_sql})",
                    [row[c] for c in insert_cols],
                )
                rows_restored += 1
                if source_table == "shoot_plates" and row.get("album_id") is not None:
                    affected_albums.add(int(row["album_id"]))

            if source_table == "plates" and has_tags:
                for tag in entry.get("extra_tags") or []:
                    conn.execute(
                        "INSERT OR IGNORE INTO plate_tags (plate_id, tag) VALUES (?, ?)",
                        (plate_id, str(tag)),
                    )

            if has_audit:
                conn.execute(
                    """
                    UPDATE plate_metadata_audit
                    SET cpu_triage_flag = ?, updated_at = ?
                    WHERE source_table = ? AND plate_id = ?
                    """,
                    (str(entry.get("reason") or "keep"), now_iso, source_table, plate_id),
                )

            if has_log:
                conn.execute(
                    "DELETE FROM archived_plates_log WHERE source_table = ? AND plate_id = ?",
                    (source_table, plate_id),
                )

        if has_shoots and affected_albums and _table_exists(conn, "shoot_plates"):
            for alb_id in sorted(affected_albums):
                remaining = conn.execute(
                    "SELECT COUNT(*) FROM shoot_plates WHERE album_id = ?",
                    (alb_id,),
                ).fetchone()[0]
                conn.execute(
                    "UPDATE shoots SET plates_on_disk = ? WHERE album_id = ?",
                    (int(remaining), alb_id),
                )
        conn.commit()

    return {
        "restored_at": now_iso,
        "manifest_path": str(mpath),
        "entries_count": len(entries),
        "rows_restored": rows_restored,
        "files_restored": files_restored,
        "sidecars_restored": sidecars_restored,
    }


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `ref-studio archive-rejects`."""
    parser = argparse.ArgumentParser(
        prog="ref-studio archive-rejects",
        description="Reversibly archive CPU-triaged reject plates (dry-run by default).",
    )
    parser.add_argument("--apply", action="store_true", help="Move files and update SQLite DB.")
    parser.add_argument(
        "--restore",
        type=Path,
        default=None,
        help="Restore archived plates from an archive_manifest.json file.",
    )
    parser.add_argument(
        "--flags",
        nargs="+",
        default=list(DEFAULT_FLAGS),
        help="cpu_triage_flag values to archive (default: near_dup_burst low_sharpness).",
    )
    parser.add_argument("--ref-lib", type=Path, default=default_ref_lib_root())
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--tag", type=str, default=None, help="Override archive subfolder name.")
    args = parser.parse_args(argv)

    if args.restore is not None:
        res = restore_from_manifest(
            args.restore,
            ref_lib_root=args.ref_lib,
            db_path=args.db,
        )
        print(
            f"[RESTORED] {res['rows_restored']} rows, {res['files_restored']} plates, "
            f"{res['sidecars_restored']} sidecars from {res['manifest_path']}"
        )
        return 0

    res = archive_triage_rejects(
        ref_lib_root=args.ref_lib,
        db_path=args.db,
        flags=args.flags,
        apply=args.apply,
        archive_tag=args.tag,
    )
    mode = "APPLIED" if res["applied"] else "DRY-RUN"
    print(
        f"[{mode}] candidates={res['candidate_rows']} rows "
        f"({res['unique_sha_count']} unique SHAs), "
        f"by_reason={res['by_reason']}, by_table={res['by_table']}, "
        f"skipped_locked={res['skipped_locked_count']}, "
        f"files_moved={res['files_moved']}, sidecars_moved={res['sidecars_moved']}, "
        f"sidecars_preserved_shared={res['sidecars_preserved_shared']}, "
        f"archive_dir={res['archive_dir']}"
    )
    return 0


main = cli_main


if __name__ == "__main__":
    raise SystemExit(cli_main())
