"""File Atlas profile stills from stages/10_dup_clean into catalog/acts plates.

``ref-studio file-profile`` defaults to dry-run. ``--apply`` moves the image and
``<stem>.plate.json``. It ignores comma-line ``.txt`` files and does not move them.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .acts import CANONICAL_ACTS
from .audit import _resolve_atlas_root
from .library import default_ref_lib_root
from .organize import _sha256_file, compute_canonical_slug
from .path_guard import validate_relative_path

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
STAGE_REL = Path("media") / "images" / "stages" / "10_dup_clean"
LANE_REVIEW = Path("media") / "images" / "lane_review"
RETIRED_LANE_FOLDERS = ("Face", "Ptosis", "Act")


def _sha256_bytes(path: Path) -> str:
    return _sha256_file(path)


def plate_record_path(image_path: Path) -> Path:
    return image_path.with_name(f"{image_path.stem}.plate.json")


def _load_plate_record(image_path: Path) -> dict[str, Any]:
    path = plate_record_path(image_path)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _load_known_shas(ref_root: Path) -> set[str]:
    known: set[str] = set()
    index_path = ref_root / "index.json"
    if index_path.is_file():
        try:
            payload = json.loads(index_path.read_text(encoding="utf-8"))
            items = payload.get("items") if isinstance(payload, dict) else payload
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        sha = str(item.get("sha256") or "").strip().lower()
                        if sha:
                            known.add(sha)
        except (OSError, json.JSONDecodeError):
            pass
    db_path = ref_root / "reference_library.db"
    if db_path.is_file():
        import sqlite3

        with sqlite3.connect(str(db_path)) as conn:
            for table in ("plates", "shoot_plates"):
                try:
                    for row in conn.execute(f"SELECT sha256 FROM {table}"):
                        sha = str(row[0] or "").strip().lower()
                        if sha:
                            known.add(sha)
                except sqlite3.Error:
                    pass
    return known


def _atomic_write_json(dest: Path, payload: Any) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.stem}_", suffix=".tmp.json")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        os.replace(tmp_path, dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _find_lane_review_names(profile_dir: Path, stem: str) -> list[Path]:
    lr_root = profile_dir / LANE_REVIEW
    if not lr_root.is_dir():
        return []
    return [p for p in lr_root.rglob("*") if p.is_file() and p.stem == stem]


def _move_or_copy_verify(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    try:
        shutil.move(str(src), str(dest))
        return
    except OSError:
        pass
    digest = _sha256_bytes(src)
    shutil.copy2(src, dest)
    if _sha256_bytes(dest) != digest:
        dest.unlink(missing_ok=True)
        raise OSError(f"sha256 mismatch after copy: {src.name}")
    src.unlink(missing_ok=True)


def _remove_empty_lane_review_buckets(profile_dir: Path) -> None:
    lr_root = profile_dir / LANE_REVIEW
    for name in RETIRED_LANE_FOLDERS:
        bucket = lr_root / name
        if bucket.is_dir():
            try:
                next(bucket.iterdir())
            except StopIteration:
                bucket.rmdir()


@dataclass
class FilingItem:
    rel_path: str
    sha256: str
    act_group: str | None
    canonical_slug: str
    target_rel: str
    status: str
    reason: str = ""


def _iter_stage_images(stage_root: Path) -> list[Path]:
    if not stage_root.is_dir():
        return []
    return sorted(
        p for p in stage_root.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    )


def build_profile_filing_plan(
    profile_slug: str,
    *,
    atlas_root: Path,
    ref_root: Path,
) -> tuple[list[FilingItem], set[str]]:
    profile_dir = atlas_root / profile_slug
    stage_root = profile_dir / STAGE_REL
    images = _iter_stage_images(stage_root)
    known_shas = _load_known_shas(ref_root)
    seen_slugs: set[str] = set()
    planned: list[FilingItem] = []

    for image_path in images:
        rel = image_path.relative_to(profile_dir).as_posix()
        digest = _sha256_bytes(image_path)
        record = _load_plate_record(image_path)
        act = str(record.get("act_group") or "").strip()
        fine_act = str(record.get("fine_act") or "").strip()
        framing = str(record.get("framing") or "").strip() or "frame"
        if act not in CANONICAL_ACTS:
            act = ""

        if digest in known_shas:
            planned.append(
                FilingItem(
                    rel_path=rel,
                    sha256=digest,
                    act_group=act,
                    canonical_slug="",
                    target_rel="",
                    status="skipped_existing",
                    reason="sha256 already in library",
                )
            )
            continue

        if not act:
            planned.append(
                FilingItem(
                    rel_path=rel,
                    sha256=digest,
                    act_group=None,
                    canonical_slug="",
                    target_rel="",
                    status="waiting",
                    reason="no machine act",
                )
            )
            continue

        entry = {
            "axes": {
                "act_group": act,
                "visual_act": fine_act or "plate",
                "framing": framing,
            },
            "act": act,
        }
        _act, slug = compute_canonical_slug(entry, digest, seen_slugs=seen_slugs)
        ext = image_path.suffix.lower() or ".jpg"
        target_rel = f"catalog/acts/{_act}/{slug}{ext}"
        planned.append(
            FilingItem(
                rel_path=rel,
                sha256=digest,
                act_group=_act,
                canonical_slug=slug,
                target_rel=target_rel,
                status="pending",
            )
        )
    return planned, known_shas


def _write_plate_filing_manifest(profile_dir: Path, items: list[FilingItem]) -> Path:
    manifest_path = profile_dir / "metadata" / "plate_filing.json"
    payload = {
        "schema_version": "1.0.0",
        "moved": [
            {
                "relative_path": i.rel_path,
                "sha256": i.sha256,
                "act_group": i.act_group,
                "canonical_slug": i.canonical_slug,
                "target": i.target_rel,
            }
            for i in items
            if i.status == "moved"
        ],
        "waiting": [
            {
                "relative_path": i.rel_path,
                "sha256": i.sha256,
                "reason": i.reason or "no machine act",
            }
            for i in items
            if i.status in ("waiting", "pending") and i.act_group is None
        ],
        "skipped_existing": [
            {
                "relative_path": i.rel_path,
                "sha256": i.sha256,
                "reason": i.reason or "sha256 already in library",
            }
            for i in items
            if i.status == "skipped_existing"
        ],
    }
    _atomic_write_json(manifest_path, payload)
    return manifest_path


def file_profile(
    profile_slug: str,
    *,
    atlas_root: Path | None = None,
    ref_root: Path | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Dry-run or apply profile plate filing from Atlas stages into the reference library."""
    slug = str(profile_slug or "").strip()
    if not slug:
        raise ValueError("profile slug is required")

    eff_atlas = atlas_root if atlas_root is not None else _resolve_atlas_root()
    if eff_atlas is None or not eff_atlas.is_dir():
        raise FileNotFoundError("Atlas profiles root not found")
    eff_ref = (ref_root if ref_root is not None else default_ref_lib_root()).resolve()
    profile_dir = eff_atlas / slug
    if not profile_dir.is_dir():
        raise FileNotFoundError(f"Profile not found: {profile_dir}")

    plan, _known = build_profile_filing_plan(slug, atlas_root=eff_atlas, ref_root=eff_ref)
    results: list[FilingItem] = []

    if not apply:
        for item in plan:
            if item.status == "pending":
                results.append(
                    FilingItem(
                        rel_path=item.rel_path,
                        sha256=item.sha256,
                        act_group=item.act_group,
                        canonical_slug=item.canonical_slug,
                        target_rel=item.target_rel,
                        status="pending",
                    )
                )
            else:
                results.append(item)
        manifest_path = _write_plate_filing_manifest(profile_dir, results)
        return {
            "mode": "dry_run",
            "profile": slug,
            "plate_filing_json": str(manifest_path),
            "pending": sum(1 for i in results if i.status == "pending"),
            "waiting": sum(1 for i in results if i.status == "waiting"),
            "skipped_existing": sum(1 for i in results if i.status == "skipped_existing"),
            "items": [item.__dict__ for item in results],
        }

    moved_count = 0
    for item in plan:
        if item.status != "pending":
            results.append(item)
            continue
        src_image = profile_dir / Path(item.rel_path.replace("/", os.sep))
        try:
            dst_image, _ = validate_relative_path(item.target_rel, eff_ref)
            _move_or_copy_verify(src_image, dst_image)
            stem = src_image.stem
            plate_side = plate_record_path(src_image)
            if plate_side.is_file():
                _move_or_copy_verify(plate_side, plate_record_path(dst_image))
            for lr_name in _find_lane_review_names(profile_dir, stem):
                if lr_name.suffix.lower() not in IMAGE_EXTS:
                    continue
                try:
                    lr_name.unlink(missing_ok=True)
                except OSError:
                    pass
            results.append(
                FilingItem(
                    rel_path=item.rel_path,
                    sha256=item.sha256,
                    act_group=item.act_group,
                    canonical_slug=item.canonical_slug,
                    target_rel=item.target_rel,
                    status="moved",
                )
            )
            moved_count += 1
        except Exception as exc:
            manifest_path = _write_plate_filing_manifest(profile_dir, results)
            print(f"file-profile failed on {src_image.name}: {exc}", file=sys.stderr)
            return {
                "mode": "apply",
                "profile": slug,
                "plate_filing_json": str(manifest_path),
                "moved": moved_count,
                "failed_file": src_image.name,
                "error": str(exc),
                "exit_code": 1,
            }

    _remove_empty_lane_review_buckets(profile_dir)
    manifest_path = _write_plate_filing_manifest(profile_dir, results)
    return {
        "mode": "apply",
        "profile": slug,
        "plate_filing_json": str(manifest_path),
        "moved": moved_count,
        "waiting": sum(1 for i in results if i.status == "waiting"),
        "skipped_existing": sum(1 for i in results if i.status == "skipped_existing"),
        "items": [item.__dict__ for item in results],
        "exit_code": 0,
    }


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``ref-studio file-profile``."""
    parser = argparse.ArgumentParser(
        prog="ref-studio file-profile",
        description=(
            "File Atlas profile stills from stages/10_dup_clean into reference-library "
            "catalog/acts plates (dry-run by default)."
        ),
    )
    parser.add_argument("profile", help="Atlas profile slug (folder name).")
    parser.add_argument(
        "--atlas-root",
        type=Path,
        default=None,
        help="Atlas active profiles root (defaults to CHROMATIC_ATLAS_PROFILES_ROOT).",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Reference library root (defaults to REFERENCE_LIBRARY_ROOT).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Move image, .txt, and .meta.json into catalog/acts.",
    )
    args = parser.parse_args(argv)
    try:
        summary = file_profile(
            args.profile,
            atlas_root=args.atlas_root,
            ref_root=args.root,
            apply=bool(args.apply),
        )
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps({k: v for k, v in summary.items() if k != "exit_code"}, indent=2))
    print(f"plate_filing.json: {summary.get('plate_filing_json', '')}")
    return int(summary.get("exit_code", 0))