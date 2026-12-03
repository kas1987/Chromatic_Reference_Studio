"""Reference Library validator, blueprint coverage audit, and CLI runner."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

from .acts import CANONICAL_ACTS, EXCLUDED_NON_CANVAS_TERMS, normalize_act_bucket
from .library import default_ref_lib_root, default_shoots_db, is_training_act_locked
from .path_guard import PathTraversalError, normalize_relative_posix, validate_relative_path
from .prompt_guardrails import find_retired_checkpoint, has_unguarded_hood_near_genital
from .route_helpers import ALLOWED_IMAGE_EXTENSIONS


def _resolve_library_root(library_root: Path | str | None) -> Path:
    if library_root is not None:
        return Path(library_root)
    return default_ref_lib_root()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _inspect_image(path: Path) -> tuple[tuple[int, int] | None, str | None]:
    """Return ((width, height), error_message) using Pillow when available."""
    try:
        from PIL import Image
    except ImportError:
        return None, None

    try:
        with Image.open(path) as img:
            size = (int(img.width), int(img.height))
            img.verify()
        return size, None
    except Exception as exc:
        return None, str(exc)


def _collect_item_tokens(entry: dict[str, Any]) -> list[str]:
    tokens: list[str] = []
    raw_tags = entry.get("tags") or ()
    if isinstance(raw_tags, list | tuple):
        tokens.extend(str(t).strip() for t in raw_tags if str(t).strip())
    axes = entry.get("axes")
    if isinstance(axes, dict):
        for val in axes.values():
            if isinstance(val, str) and val.strip():
                tokens.append(val.strip())
    return tokens


def _check_guardrails(item_id: str, entry: dict[str, Any], errors: list[str]) -> None:
    tokens = _collect_item_tokens(entry)
    prompt_fragment = str(entry.get("prompt_fragment") or "").strip()
    combined = " ".join([prompt_fragment, *tokens]).strip()
    if not combined:
        return

    retired_hit = find_retired_checkpoint(combined)
    if retired_hit is not None:
        errors.append(f"[{item_id}] retired checkpoint reference forbidden: {retired_hit!r}")

    if has_unguarded_hood_near_genital(combined):
        errors.append(
            f"[{item_id}] unguarded 'hood' near genital/piercing context "
            "(use 'VCH piercing, curved barbell piercing')"
        )


def _check_asset_field(
    *,
    item_id: str,
    field_name: str,
    raw_path: Any,
    root: Path,
    errors: list[str],
    required: bool = False,
) -> Path | None:
    if not raw_path or not str(raw_path).strip():
        if required:
            errors.append(f"[{item_id}] missing required '{field_name}' path")
        return None
    try:
        resolved, _ = validate_relative_path(str(raw_path), root)
    except PathTraversalError as exc:
        errors.append(f"[{item_id}] {field_name} path rejected: {exc}")
        return None
    except ValueError as exc:
        errors.append(f"[{item_id}] invalid {field_name} path: {exc}")
        return None

    if not resolved.is_file():
        errors.append(f"[{item_id}] {field_name} missing on disk: {raw_path!r}")
        return None
    if resolved.suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
        errors.append(f"[{item_id}] unsupported {field_name} extension: {resolved.suffix!r}")
        return None
    return resolved


def item_matches_slot(entry: dict[str, Any], spec: dict[str, Any]) -> bool:
    """Return True when a catalog item satisfies a blueprint slot spec."""
    raw_match = spec.get("match")
    if isinstance(raw_match, dict) and raw_match:
        axes = entry.get("axes")
        axes_map = axes if isinstance(axes, dict) else {}
        for key, expected in raw_match.items():
            actual = str(axes_map.get(key) or "").strip()
            if not actual and key == "act_group":
                actual = str(entry.get("act") or "").strip()
            if actual != str(expected):
                return False
        return True

    slot_id = str(spec.get("id") or "")
    want_act = str(spec.get("act") or spec.get("act_group") or "").strip().lower()
    want_cat = str(spec.get("category") or "").strip().lower()
    want_tag = str(spec.get("tag") or slot_id).strip().lower()

    if want_act and str(entry.get("act") or "").strip().lower() != want_act:
        return False
    if want_cat and str(entry.get("category") or "").strip().lower() != want_cat:
        return False
    tokens_l = {t.lower() for t in _collect_item_tokens(entry)}
    return want_tag in tokens_l or str(entry.get("category") or "").strip().lower() == want_tag


def audit_blueprint_coverage(
    blueprint: dict[str, Any],
    items: list[dict[str, Any]],
    *,
    blueprint_label: str = "",
) -> dict[str, Any] | None:
    """Compute slot-by-slot blueprint coverage for catalog items."""
    slot_specs: list[dict[str, Any]] = []
    if isinstance(blueprint, dict):
        if isinstance(blueprint.get("slots"), list):
            for s in blueprint["slots"]:
                if isinstance(s, dict) and s.get("id"):
                    slot_specs.append(s)
        elif isinstance(blueprint.get("targets"), dict):
            for slot_id, spec in blueprint["targets"].items():
                if isinstance(spec, int):
                    slot_specs.append({"id": str(slot_id), "tag": str(slot_id), "target": spec})
                elif isinstance(spec, dict):
                    slot_specs.append({"id": str(slot_id), **spec})

    if not slot_specs:
        return None

    default_min = max(1, int(blueprint.get("target_min") or 3))
    default_max = int(blueprint.get("target_max") or max(default_min, 5))

    gaps: list[dict[str, Any]] = []
    slot_rows: list[dict[str, Any]] = []
    met = 0
    for spec in slot_specs:
        slot_id = str(spec["id"])
        raw_target = spec.get("target_min")
        if raw_target is None:
            raw_target = spec.get("target")
        if raw_target is None:
            raw_target = default_min
        target = max(1, int(raw_target))

        count = sum(
            1 for entry in items if isinstance(entry, dict) and item_matches_slot(entry, spec)
        )
        pct = min(100, int(round(100 * count / target))) if target else 0
        if count >= target:
            status = "complete"
            met += 1
        elif count == 0:
            status = "missing"
            gaps.append({"slot": slot_id, "count": count, "target": target})
        else:
            status = "partial"
            gaps.append({"slot": slot_id, "count": count, "target": target})

        slot_rows.append(
            {
                "id": slot_id,
                "kind": str(spec.get("kind") or ""),
                "count": count,
                "target": target,
                "pct": pct,
                "status": status,
            }
        )

    return {
        "blueprint": blueprint_label,
        "target_min": default_min,
        "target_max": default_max,
        "slots_total": len(slot_specs),
        "slots_met": met,
        "slots": slot_rows,
        "gaps": gaps,
    }


def _audit_blueprint_coverage(
    blueprint_path: Path,
    items: list[dict[str, Any]],
    warnings: list[str],
) -> dict[str, Any] | None:
    if not blueprint_path.is_file():
        return None
    try:
        blueprint = json.loads(blueprint_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        warnings.append(f"blueprint unreadable ({blueprint_path.name}): {exc}")
        return None

    result = audit_blueprint_coverage(blueprint, items, blueprint_label=str(blueprint_path))
    if result is None:
        return None
    for gap in result["gaps"]:
        warnings.append(f"coverage gap [{gap['slot']}]: {gap['count']}/{gap['target']} items")
    return result


def _validate_shoots_db(
    db_path: Path,
    root: Path,
    errors: list[str],
    warnings: list[str],
    *,
    check_images: bool = True,
    min_short_side: int = 512,
) -> dict[str, Any] | None:
    if not db_path.is_file():
        warnings.append(f"shoots DB not found: {db_path}")
        return None
    try:
        conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        errors.append(f"[shoots] unreadable read-only SQLite DB {db_path}: {exc}")
        return None

    try:
        conn.row_factory = sqlite3.Row
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(nsfw_plate)").fetchall()}
        if not cols:
            return {
                "total_plates": 0,
                "with_pose": 0,
                "with_depth": 0,
                "missing_sidecars": 0,
            }
        pk_col = "plate_id" if "plate_id" in cols else ("id" if "id" in cols else "rowid")
        select_shoot = "shoot_key" if "shoot_key" in cols else "'' AS shoot_key"
        select_pose = "pose_file" if "pose_file" in cols else "NULL AS pose_file"
        select_depth = "depth_file" if "depth_file" in cols else "NULL AS depth_file"
        rows = conn.execute(
            f"SELECT {pk_col} AS plate_pk, {select_shoot}, filename, path, "
            f"{select_pose}, {select_depth} "
            f"FROM nsfw_plate ORDER BY {pk_col}"
        ).fetchall()
    except sqlite3.Error as exc:
        errors.append(f"[shoots] SQL query failed on {db_path}: {exc}")
        return None
    finally:
        conn.close()

    with_pose = 0
    with_depth = 0
    missing_sidecars = 0
    for row in rows:
        shoot_key = str(row["shoot_key"] or "").strip()
        filename = str(row["filename"] or f"plate_{row['plate_pk']}").strip()
        item_id = f"shoot:{shoot_key}/{filename}" if shoot_key else f"shoot:{filename}"
        img_path = _check_asset_field(
            item_id=item_id,
            field_name="path",
            raw_path=row["path"],
            root=root,
            errors=errors,
            required=True,
        )
        pose_path = _check_asset_field(
            item_id=item_id,
            field_name="pose_file",
            raw_path=row["pose_file"],
            root=root,
            errors=errors,
        )
        depth_path = _check_asset_field(
            item_id=item_id,
            field_name="depth_file",
            raw_path=row["depth_file"],
            root=root,
            errors=errors,
        )
        if pose_path is not None:
            with_pose += 1
        if depth_path is not None:
            with_depth += 1
        if pose_path is None or depth_path is None:
            missing_sidecars += 1
            missing_parts = [
                name
                for name, p in (("pose_file", pose_path), ("depth_file", depth_path))
                if p is None
            ]
            warnings.append(f"[{item_id}] missing sidecar(s): {', '.join(missing_parts)}")

        if check_images and img_path is not None:
            size, img_err = _inspect_image(img_path)
            if img_err is not None:
                errors.append(f"[{item_id}] unreadable/corrupt image: {img_err}")
            elif size is not None and min(size) < min_short_side:
                warnings.append(
                    f"[{item_id}] low resolution {size[0]}x{size[1]} "
                    f"(short side < {min_short_side}px)"
                )

    return {
        "total_plates": len(rows),
        "with_pose": with_pose,
        "with_depth": with_depth,
        "missing_sidecars": missing_sidecars,
    }


def validate_reference_library_db(
    db_path: Path,
    errors: list[str] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any] | None:
    """Validate `reference_library.db` Training Act lock gate, joins, and shoot provenance."""
    if not db_path.is_file():
        return None
    err_out = errors if errors is not None else []
    warn_out = warnings if warnings is not None else []
    try:
        conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        err_out.append(f"[db] unreadable read-only SQLite DB {db_path}: {exc}")
        return None

    try:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        known_by_file: dict[str, str] = {}
        known_ids: set[str] = set()
        for tbl in ("shoot_plates", "plates"):
            if tbl not in tables:
                continue
            for r in conn.execute(f"SELECT id, plate_file FROM {tbl}").fetchall():
                pid = str(r["id"] or "")
                pf = normalize_relative_posix(r["plate_file"])
                if pid:
                    known_ids.add(pid)
                if pf and pf not in known_by_file:
                    known_by_file[pf] = pid

        total_tags = 0
        locked_training_acts = 0
        blocked_unlocked_tags = 0
        rejected_or_archived = 0
        mismatched_plate_ids = 0
        orphaned_depth_tags = 0

        if "plate_depth_tags" in tables:
            dcols = {
                str(r[1]) for r in conn.execute("PRAGMA table_info(plate_depth_tags)").fetchall()
            }
            for r in conn.execute("SELECT * FROM plate_depth_tags").fetchall():
                total_tags += 1
                pid = str(r["plate_id"] or "")
                pf = normalize_relative_posix(r["plate_file"]) if "plate_file" in dcols else ""
                act = str(r["act_group"] or "").strip() if "act_group" in dcols else ""
                disp = str(r["disposition"] or "").strip() if "disposition" in dcols else ""
                qtier = str(r["quality_tier"] or "").strip() if "quality_tier" in dcols else ""
                status = str(r["review_status"] or "").strip() if "review_status" in dcols else ""
                tier = (
                    str(r["confidence_tier"] or "").strip() if "confidence_tier" in dcols else ""
                )

                if disp or qtier == "reject_bad":
                    rejected_or_archived += 1
                elif is_training_act_locked(status, tier):
                    if act:
                        if act not in CANONICAL_ACTS:
                            err_out.append(
                                f"[db:{pid}] locked Training Act {act!r} is not in CANONICAL_ACTS"
                            )
                        else:
                            locked_training_acts += 1
                elif act:
                    blocked_unlocked_tags += 1

                if known_by_file or known_ids:
                    if pf and pf in known_by_file:
                        if known_by_file[pf] != pid:
                            mismatched_plate_ids += 1
                    elif pid not in known_ids:
                        orphaned_depth_tags += 1

            if mismatched_plate_ids:
                warn_out.append(
                    f"[db] {mismatched_plate_ids} plate_depth_tags row(s) have mismatched "
                    "plate_id for an existing plate_file (run `ref-studio organize`)"
                )
            if orphaned_depth_tags:
                warn_out.append(
                    f"[db] {orphaned_depth_tags} plate_depth_tags row(s) do not match any "
                    "plate_file or plate_id in plates/shoot_plates"
                )

        total_shoots = 0
        shoots_with_provenance = 0
        missing_prov_cols: list[str] = []
        expected_prov = (
            "source",
            "external_gallery_id",
            "external_url",
            "channel",
            "external_tags_json",
        )
        if "shoots" in tables:
            scols = {str(r[1]) for r in conn.execute("PRAGMA table_info(shoots)").fetchall()}
            missing_prov_cols = [c for c in expected_prov if c not in scols]
            total_shoots = int(conn.execute("SELECT COUNT(*) FROM shoots").fetchone()[0])
            if not missing_prov_cols:
                shoots_with_provenance = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM shoots "
                        "WHERE COALESCE(source, '') != '' "
                        "   OR COALESCE(external_gallery_id, '') != '' "
                        "   OR COALESCE(external_url, '') != '' "
                        "   OR COALESCE(channel, '') != '' "
                        "   OR COALESCE(external_tags_json, '[]') NOT IN ('', '[]')"
                    ).fetchone()[0]
                )

        return {
            "db_path": str(db_path),
            "total_depth_tags": total_tags,
            "locked_training_acts": locked_training_acts,
            "blocked_unlocked_tags": blocked_unlocked_tags,
            "rejected_or_archived_tags": rejected_or_archived,
            "mismatched_plate_ids": mismatched_plate_ids,
            "orphaned_depth_tags": orphaned_depth_tags,
            "total_shoots": total_shoots,
            "shoots_with_provenance": shoots_with_provenance,
            "missing_shoots_provenance_columns": missing_prov_cols,
        }
    except sqlite3.Error as exc:
        err_out.append(f"[db] SQL query failed on {db_path}: {exc}")
        return None
    finally:
        conn.close()


def validate_reference_library(
    library_root: Path | str | None = None,
    *,
    min_short_side: int = 512,
    check_images: bool = True,
    shoots_db_path: Path | str | None = None,
    include_shoots: bool = False,
) -> dict[str, Any]:
    """Validate and review a Reference Library directory against studio contracts."""
    root = _resolve_library_root(library_root)
    index_path = root / "index.json"

    if not index_path.is_file():
        return {
            "status": "skip",
            "ok": True,
            "root": str(root),
            "index_path": str(index_path),
            "reason": "reference-library/index.json not present",
            "total_items": 0,
            "unique_profiles": [],
            "act_counts": {},
            "sidecar_stats": {"with_pose": 0, "with_depth": 0, "missing_sidecars": 0},
            "errors": [],
            "warnings": [],
            "coverage": None,
        }

    errors: list[str] = []
    warnings: list[str] = []
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "status": "fail",
            "ok": False,
            "root": str(root),
            "index_path": str(index_path),
            "total_items": 0,
            "unique_profiles": [],
            "act_counts": {},
            "sidecar_stats": {"with_pose": 0, "with_depth": 0, "missing_sidecars": 0},
            "errors": [f"Malformed index.json: {exc}"],
            "warnings": [],
            "coverage": None,
        }

    raw_items = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(raw_items, list):
        return {
            "status": "fail",
            "ok": False,
            "root": str(root),
            "index_path": str(index_path),
            "total_items": 0,
            "unique_profiles": [],
            "act_counts": {},
            "sidecar_stats": {"with_pose": 0, "with_depth": 0, "missing_sidecars": 0},
            "errors": ["index.json must contain a list or {'items': [...]} array"],
            "warnings": [],
            "coverage": None,
        }

    seen_ids: dict[str, int] = {}
    seen_hashes: dict[str, str] = {}
    act_counts: Counter[str] = Counter()
    profiles: set[str] = set()
    with_pose = 0
    with_depth = 0
    missing_sidecars = 0
    valid_entries: list[dict[str, Any]] = []

    for idx, entry in enumerate(raw_items):
        if not isinstance(entry, dict):
            errors.append(f"[index {idx}] entry must be a JSON object")
            continue

        valid_entries.append(entry)
        item_id = str(entry.get("id") or f"item_{idx}").strip()
        if item_id in seen_ids:
            errors.append(
                f"[{item_id}] duplicate item id (first seen at index {seen_ids[item_id]})"
            )
        else:
            seen_ids[item_id] = idx

        profile = str(entry.get("profile") or "").strip()
        if profile:
            profiles.add(profile)

        raw_act = str(entry.get("act") or "").strip()
        if raw_act:
            act_l = raw_act.lower()
            if act_l in EXCLUDED_NON_CANVAS_TERMS:
                errors.append(f"[{item_id}] career/loose term forbidden as act: {raw_act!r}")
            else:
                canonical = normalize_act_bucket(raw_act)
                if canonical not in CANONICAL_ACTS:
                    errors.append(f"[{item_id}] unmapped act {raw_act!r}")
                else:
                    act_counts[canonical] += 1

        _check_guardrails(item_id, entry, errors)

        img_path = _check_asset_field(
            item_id=item_id,
            field_name="file",
            raw_path=entry.get("file") or entry.get("image") or entry.get("image_path"),
            root=root,
            errors=errors,
            required=True,
        )
        pose_path = _check_asset_field(
            item_id=item_id,
            field_name="pose_file",
            raw_path=entry.get("pose_file") or entry.get("map_file") or entry.get("pose"),
            root=root,
            errors=errors,
        )
        depth_path = _check_asset_field(
            item_id=item_id,
            field_name="depth_file",
            raw_path=entry.get("depth_file") or entry.get("depth"),
            root=root,
            errors=errors,
        )

        if pose_path is not None:
            with_pose += 1
        if depth_path is not None:
            with_depth += 1

        category_l = str(entry.get("category") or "").strip().lower()
        expects_sidecars = bool(raw_act) or category_l.startswith(("acts/", "poses/"))
        if expects_sidecars and (pose_path is None or depth_path is None):
            missing_sidecars += 1
            missing_parts = [
                name
                for name, p in (("pose_file", pose_path), ("depth_file", depth_path))
                if p is None
            ]
            warnings.append(f"[{item_id}] missing sidecar(s): {', '.join(missing_parts)}")

        prompt_fragment = str(entry.get("prompt_fragment") or "").strip()
        if raw_act and len(prompt_fragment) < 10:
            warnings.append(
                f"[{item_id}] short or empty prompt_fragment ({len(prompt_fragment)} chars)"
            )

        if img_path is not None:
            actual_sha = _sha256_file(img_path)
            if actual_sha in seen_hashes:
                dup_of = seen_hashes[actual_sha]
                errors.append(f"[{item_id}] duplicate image content SHA-256 matching {dup_of!r}")
            else:
                seen_hashes[actual_sha] = item_id

            declared_sha = str(entry.get("sha256") or "").strip().lower()
            if declared_sha and declared_sha != actual_sha:
                warnings.append(
                    f"[{item_id}] sha256 mismatch "
                    f"(declared {declared_sha[:12]} != {actual_sha[:12]})"
                )

            if check_images:
                size, img_err = _inspect_image(img_path)
                if img_err is not None:
                    errors.append(f"[{item_id}] unreadable/corrupt image: {img_err}")
                elif size is not None and min(size) < min_short_side:
                    warnings.append(
                        f"[{item_id}] low resolution {size[0]}x{size[1]} "
                        f"(short side < {min_short_side}px)"
                    )

    coverage = _audit_blueprint_coverage(root / "taxonomy_blueprint.json", valid_entries, warnings)
    shoots_stats: dict[str, Any] | None = None
    effective_shoots_db: Path | None = None
    if shoots_db_path is not None:
        effective_shoots_db = Path(shoots_db_path)
    elif include_shoots:
        effective_shoots_db = default_shoots_db()
    if effective_shoots_db is not None:
        shoots_stats = _validate_shoots_db(
            effective_shoots_db,
            root,
            errors,
            warnings,
            check_images=check_images,
            min_short_side=min_short_side,
        )

    db_stats = validate_reference_library_db(
        root / "reference_library.db",
        errors=errors,
        warnings=warnings,
    )

    status = "fail" if errors else ("warn" if warnings else "pass")
    return {
        "status": status,
        "ok": len(errors) == 0,
        "root": str(root),
        "index_path": str(index_path),
        "total_items": len(raw_items),
        "unique_profiles": sorted(profiles, key=str.lower),
        "act_counts": dict(sorted(act_counts.items())),
        "sidecar_stats": {
            "with_pose": with_pose,
            "with_depth": with_depth,
            "missing_sidecars": missing_sidecars,
        },
        "shoots_stats": shoots_stats,
        "db_stats": db_stats,
        "errors": errors,
        "warnings": warnings,
        "coverage": coverage,
    }


def format_review_markdown(report: dict[str, Any]) -> str:
    """Format validation and review findings into a readable Markdown summary."""
    lines = [
        "# Reference Library Validation & Review Report",
        "",
        f"- **Status:** `{report['status'].upper()}`",
        f"- **Root:** `{report['root']}`",
        f"- **Total items:** `{report['total_items']}`",
        f"- **Unique profiles:** `{len(report['unique_profiles'])}`",
        (
            f"- **Sidecars:** `pose={report['sidecar_stats']['with_pose']}`, "
            f"`depth={report['sidecar_stats']['with_depth']}`, "
            f"`missing_on_act_or_pose={report['sidecar_stats']['missing_sidecars']}`"
        ),
        f"- **Errors:** `{len(report['errors'])}` | **Warnings:** `{len(report['warnings'])}`",
    ]
    shoots = report.get("shoots_stats")
    if isinstance(shoots, dict):
        lines.append(
            f"- **Shoots:** `plates={shoots['total_plates']}`, "
            f"`pose={shoots['with_pose']}`, `depth={shoots['with_depth']}`, "
            f"`missing_sidecars={shoots['missing_sidecars']}`"
        )
    db_stats = report.get("db_stats")
    if isinstance(db_stats, dict):
        lines.append(
            f"- **DB Ledger:** `depth_tags={db_stats['total_depth_tags']}`, "
            f"`locked_training_acts={db_stats['locked_training_acts']}`, "
            f"`blocked_unlocked={db_stats['blocked_unlocked_tags']}`, "
            f"`shoots_with_provenance={db_stats['shoots_with_provenance']}/{db_stats['total_shoots']}`"
        )
    if report.get("reason"):
        lines.append(f"- **Note:** {report['reason']}")

    if report.get("act_counts"):
        lines.extend(["", "## Act Distribution", ""])
        for act_id, count in report["act_counts"].items():
            lines.append(f"- `{act_id}`: {count}")

    cov = report.get("coverage")
    if cov:
        lines.extend(
            [
                "",
                "## Blueprint Coverage",
                "",
                f"- **Slots met:** `{cov['slots_met']} / {cov['slots_total']}`",
            ]
        )
        for gap in cov.get("gaps", [])[:25]:
            lines.append(f"- `{gap['slot']}`: {gap['count']} / {gap['target']}")

    if report["errors"]:
        lines.extend(["", "## Hard Errors", ""])
        lines.extend(f"- {err}" for err in report["errors"])

    if report["warnings"]:
        lines.extend(["", "## Review Warnings", ""])
        lines.extend(f"- {warn}" for warn in report["warnings"])

    lines.append("")
    return "\n".join(lines)


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `ref-studio validate`."""
    parser = argparse.ArgumentParser(
        description="Validate and review the studio Reference Library."
    )
    parser.add_argument("--root", type=Path, default=None, help="Override reference library root")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report")
    parser.add_argument("--markdown-out", type=Path, default=None, help="Write Markdown review")
    parser.add_argument("--strict", action="store_true", help="Fail on warnings or missing index")
    parser.add_argument("--min-short-side", type=int, default=512, help="Min short-side px")
    parser.add_argument("--ci", action="store_true", help="Skip cleanly when index.json is absent")
    parser.add_argument(
        "--include-shoots",
        action="store_true",
        help="Also validate shoots plates and maps from reference_shoots.db",
    )
    parser.add_argument(
        "--shoots-db",
        type=Path,
        default=None,
        help="Override reference_shoots.db path",
    )
    args = parser.parse_args(argv)

    report = validate_reference_library(
        args.root,
        min_short_side=max(1, args.min_short_side),
        check_images=True,
        shoots_db_path=args.shoots_db,
        include_shoots=args.include_shoots,
    )

    if args.markdown_out is not None:
        args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_out.write_text(format_review_markdown(report), encoding="utf-8")

    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        status = report["status"].upper()
        if status == "SKIP":
            print(f"[SKIP] reference_library ({report.get('reason', 'missing')})")
        else:
            print(
                f"[{status}] reference_library: {report['total_items']} items, "
                f"{len(report['errors'])} error(s), {len(report['warnings'])} warning(s)"
            )
            for err in report["errors"]:
                print(f"  ERROR: {err}")
            for warn in report["warnings"]:
                print(f"  WARN: {warn}")

    if report["status"] == "fail":
        return 1
    if args.strict and not args.ci and report["status"] in ("warn", "skip"):
        return 1
    if args.strict and args.ci and report["status"] == "warn":
        return 1
    return 0
