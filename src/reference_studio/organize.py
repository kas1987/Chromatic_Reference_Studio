"""Organize reference-library plates & maps by canonical act and build reference_library.db.

Replaces performer-coupled stems (e.g. ``eliza_ibarra__36404713_010_66ee.png``) with
character-agnostic slugs ``<act_group>__<visual_act_or_body_view>__<framing>__<sha8>``,
moves depth & pose maps into ``maps/{depth,pose}/<act_group>/``, generates soft-edge
outlines in ``maps/outline/<act_group>/``, updates sibling ``.meta.json`` files, writes
updated ``index.json``, and builds ``reference_library.db`` atomically.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageFilter, ImageOps

from .acts import CANONICAL_ACTS, normalize_act_bucket
from .library import ReferenceLibrary, default_ref_lib_root, default_shoots_db
from .path_guard import (
    PathTraversalError,
    normalize_relative_posix,
    rel_is_rooted,
    validate_relative_path,
)

_SAFE_TOKEN_RE = re.compile(r"[^a-z0-9]+")
_PORNPICS_GALLERY_ID_RE = re.compile(r"-(\d{5,12})/?(?:$|[?#])")
_NSFWALBUM_ID_RE = re.compile(r"/album/(\d{4,12})/?(?:$|[?#])")
_SHOOT_KEY_ID_RE = re.compile(r"(?:^(?:pornpics|album)_|_?)(\d{5,12})$")


def _clean_token(raw: str, fallback: str) -> str:
    text = _SAFE_TOKEN_RE.sub("_", str(raw or "").strip().lower()).strip("_")
    return text or fallback


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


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


def _resolve_map_scope(plate_rel: str | Path) -> tuple[str, str]:
    """Return ``(subdir, key)`` for a POSIX plate path without file extension."""
    raw = str(plate_rel).replace("\\", "/").strip()
    if not rel_is_rooted(raw):
        raise PathTraversalError(f"Unsafe plate relative path: {plate_rel!r}")
    rel = Path(raw)
    parts = rel.parts
    stem = rel.stem

    if parts and parts[0] == "catalog":
        if len(parts) >= 4 and parts[1] == "acts" and parts[2]:
            return parts[2], stem
        return "", stem

    if len(parts) >= 2 and parts[0] == "shoots":
        shoot_id = parts[1]
        middle = parts[2:-1]
        if not middle or middle == ("plates",):
            key = stem
        else:
            key = "__".join([*middle, stem])
        return f"shoots/{shoot_id}", key

    rel_stem = "__".join(rel.with_suffix("").parts)
    return "", rel_stem


def _join_map_rel(kind: str, subdir: str, key: str) -> str:
    if subdir:
        return f"maps/{kind}/{subdir}/{key}.png"
    return f"maps/{kind}/{key}.png"


def map_relative_paths(plate_rel: str | Path) -> tuple[str, str]:
    """Return canonical POSIX ``(pose_rel, depth_rel)`` paths for a library-relative plate."""
    subdir, key = _resolve_map_scope(plate_rel)
    return _join_map_rel("pose", subdir, key), _join_map_rel("depth", subdir, key)


def outline_relative_path(plate_rel: str | Path) -> str:
    """Return canonical POSIX ``maps/outline/...`` path for a library-relative plate."""
    subdir, key = _resolve_map_scope(plate_rel)
    return _join_map_rel("outline", subdir, key)


def _target_dimensions(
    width: int, height: int, size: int | tuple[int, int] | None
) -> tuple[int, int]:
    if size is None:
        return max(1, width), max(1, height)
    if isinstance(size, tuple):
        return max(1, int(size[0])), max(1, int(size[1]))
    target = int(size)
    if target <= 0 or width <= 0 or height <= 0:
        return max(1, width), max(1, height)
    if width >= height:
        scaled_h = max(1, round((height * target) / width))
        return target, scaled_h
    scaled_w = max(1, round((width * target) / height))
    return scaled_w, target


def generate_outline_image(
    src_img: Image.Image,
    *,
    size: int | tuple[int, int] | None = None,
) -> Image.Image:
    """Extract a crisp Difference-of-Gaussians (DoG) soft-edge outline PNG cleanly on CPU."""
    pil_img = src_img.copy()
    target_w, target_h = _target_dimensions(pil_img.width, pil_img.height, size)
    if (pil_img.width, pil_img.height) != (target_w, target_h):
        pil_img = pil_img.resize((target_w, target_h), Image.Resampling.LANCZOS)

    gray = ImageOps.grayscale(pil_img)
    blur_fine = gray.filter(ImageFilter.GaussianBlur(radius=1.0))
    blur_coarse = gray.filter(ImageFilter.GaussianBlur(radius=2.5))

    try:
        import numpy as np

        arr_fine = np.asarray(blur_fine, dtype=np.float32)
        arr_coarse = np.asarray(blur_coarse, dtype=np.float32)
        diff = np.abs(arr_fine - arr_coarse)
        peak = float(diff.max()) if diff.size else 0.0
        if peak <= 1e-6:
            return Image.fromarray(np.zeros((target_h, target_w), dtype=np.uint8), mode="L")
        norm = np.clip((diff / peak) * 255.0 * 1.4, 0.0, 255.0).astype(np.uint8)
        return Image.fromarray(norm, mode="L")
    except ImportError:
        diff_img = ImageChops.difference(blur_fine, blur_coarse)
        _, peak = diff_img.getextrema()
        if peak <= 0:
            return Image.new("L", (target_w, target_h), 0)
        scale = (255.0 / float(peak)) * 1.4
        return diff_img.point(lambda p: min(255, int(round(p * scale))))


def compute_canonical_slug(
    entry: dict[str, Any],
    digest: str,
    *,
    seen_slugs: set[str],
) -> tuple[str, str]:
    """Return ``(act_group, unique_canonical_slug)`` free of performer/character names."""
    axes = entry.get("axes") if isinstance(entry.get("axes"), dict) else {}
    raw_act = str(axes.get("act_group") or entry.get("act") or "body_only").strip()
    act_group = normalize_act_bucket(raw_act) if raw_act else "body_only"
    if act_group not in CANONICAL_ACTS:
        act_group = "body_only"

    sub_token = _clean_token(
        str(axes.get("visual_act") or axes.get("body_view") or "plate"),
        "plate",
    )
    frame_token = _clean_token(
        str(axes.get("framing") or axes.get("setting") or "frame"),
        "frame",
    )
    sha8 = _clean_token(digest[:8], "00000000")[:8]
    base_slug = f"{act_group}__{sub_token}__{frame_token}__{sha8}"

    slug = base_slug
    suffix = 2
    while slug in seen_slugs:
        slug = f"{base_slug}_{suffix}"
        suffix += 1
    seen_slugs.add(slug)
    return act_group, slug


@dataclass
class PlannedPlateMove:
    old_id: str
    canonical_slug: str
    act_group: str
    src_plate: Path
    dst_plate: Path
    src_pose: Path | None
    dst_pose: Path
    src_depth: Path | None
    dst_depth: Path
    dst_outline: Path
    updated_entry: dict[str, Any]
    meta_file_src: Path | None
    meta_file_dst: Path
    txt_file_src: Path | None
    txt_file_dst: Path


def build_reorganize_plan(
    root: Path,
) -> tuple[list[PlannedPlateMove], dict[str, Any], dict[str, Any]]:
    """Compute a complete, validated reorganization plan without mutating disk."""
    index_path = root / "index.json"
    if not index_path.is_file():
        raise FileNotFoundError(f"index.json not found under {root}")
    index_payload = json.loads(index_path.read_text(encoding="utf-8"))
    raw_items = index_payload.get("items") if isinstance(index_payload, dict) else index_payload
    if not isinstance(raw_items, list):
        raise ValueError("index.json must contain a list or {'items': [...]} array")

    blueprint_path = root / "taxonomy_blueprint.json"
    blueprint: dict[str, Any] = {}
    if blueprint_path.is_file():
        blueprint = json.loads(blueprint_path.read_text(encoding="utf-8"))

    plans: list[PlannedPlateMove] = []
    seen_slugs: set[str] = set()
    claimed_targets: set[Path] = set()

    for idx, entry in enumerate(raw_items):
        if not isinstance(entry, dict):
            raise ValueError(f"index.json entry #{idx} is not a JSON object")

        raw_plate = str(
            entry.get("file") or entry.get("image") or entry.get("image_path") or ""
        ).strip()
        if not raw_plate:
            raise ValueError(f"Entry #{idx} ({entry.get('id')}) missing 'file'")
        src_plate, _ = validate_relative_path(raw_plate, root)
        if not src_plate.is_file():
            raise FileNotFoundError(f"Missing source plate for {entry.get('id')}: {src_plate}")

        digest = str(entry.get("sha256") or "").strip().lower() or _sha256_file(src_plate)
        act_group, slug = compute_canonical_slug(entry, digest, seen_slugs=seen_slugs)

        plate_ext = src_plate.suffix.lower() or ".jpg"
        target_plate_rel = f"catalog/acts/{act_group}/{slug}{plate_ext}"
        target_pose_rel, target_depth_rel = map_relative_paths(target_plate_rel)
        target_outline_rel = outline_relative_path(target_plate_rel)

        dst_plate, _ = validate_relative_path(target_plate_rel, root)
        dst_pose, _ = validate_relative_path(target_pose_rel, root)
        dst_depth, _ = validate_relative_path(target_depth_rel, root)
        dst_outline, _ = validate_relative_path(target_outline_rel, root)

        for target_p in (dst_plate, dst_pose, dst_depth, dst_outline):
            if target_p in claimed_targets:
                raise RuntimeError(f"Target path collision: {target_p}")
            claimed_targets.add(target_p)

        raw_pose = str(
            entry.get("pose_file") or entry.get("map_file") or entry.get("pose") or ""
        ).strip()
        src_pose: Path | None = None
        if raw_pose:
            cand_pose, _ = validate_relative_path(raw_pose, root)
            if cand_pose.is_file():
                src_pose = cand_pose

        raw_depth = str(entry.get("depth_file") or entry.get("depth") or "").strip()
        src_depth: Path | None = None
        if raw_depth:
            cand_depth, _ = validate_relative_path(raw_depth, root)
            if cand_depth.is_file():
                src_depth = cand_depth

        axes = dict(entry.get("axes") or {}) if isinstance(entry.get("axes"), dict) else {}
        axes["act_group"] = act_group
        source_profile = str(entry.get("source_profile") or entry.get("profile") or "").strip()
        tags = [str(t).strip() for t in (entry.get("tags") or []) if str(t).strip()]

        updated_entry: dict[str, Any] = {
            "id": slug,
            "canonical_slug": slug,
            "file": target_plate_rel,
            "act": act_group,
            "category": f"acts/{act_group}",
            "profile": source_profile,
            "source_profile": source_profile,
            "tags": tags,
            "axes": axes,
            "prompt_fragment": str(entry.get("prompt_fragment") or "").strip(),
            "sha256": digest,
            "scores": dict(entry.get("scores") or {})
            if isinstance(entry.get("scores"), dict)
            else {},
        }
        if src_pose is not None or dst_pose.is_file():
            updated_entry["pose_file"] = target_pose_rel
        if src_depth is not None or dst_depth.is_file():
            updated_entry["depth_file"] = target_depth_rel
        updated_entry["outline_file"] = target_outline_rel

        meta_src = src_plate.with_name(f"{src_plate.stem}.meta.json")
        meta_dst = dst_plate.with_name(f"{slug}.meta.json")
        txt_src = src_plate.with_suffix(".txt")
        txt_dst = dst_plate.with_suffix(".txt")

        plans.append(
            PlannedPlateMove(
                old_id=str(entry.get("id") or src_plate.stem),
                canonical_slug=slug,
                act_group=act_group,
                src_plate=src_plate,
                dst_plate=dst_plate,
                src_pose=src_pose,
                dst_pose=dst_pose,
                src_depth=src_depth,
                dst_depth=dst_depth,
                dst_outline=dst_outline,
                updated_entry=updated_entry,
                meta_file_src=meta_src if meta_src.is_file() else None,
                meta_file_dst=meta_dst,
                txt_file_src=txt_src if txt_src.is_file() else None,
                txt_file_dst=txt_dst,
            )
        )

    return plans, index_payload if isinstance(index_payload, dict) else {}, blueprint


def _normalize_external_tag(token: str) -> str:
    return token.strip().lower().replace("-", "_")


def _parse_tags_list(raw: Any) -> list[str]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError:
            decoded = [part.strip() for part in raw.split(",") if part.strip()]
        raw_items = decoded if isinstance(decoded, list) else []
    elif isinstance(raw, (list, tuple)):
        raw_items = list(raw)
    else:
        raw_items = []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        token = str(item).strip()
        if token and token not in seen:
            seen.add(token)
            out.append(token)
    return out


def _load_shoot_scrape_meta(
    root: Path | None, shoot_key: str, local_path: str = ""
) -> dict[str, Any]:
    if root is None:
        return {}
    candidates = [root / "shoots" / shoot_key / "scrape_meta.json"]
    norm_local = normalize_relative_posix(local_path)
    if norm_local:
        candidates.append(root / norm_local / "scrape_meta.json")
    for cand in candidates:
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, json.JSONDecodeError):
                continue
    return {}


def _derive_shoot_provenance(
    *,
    shoot_key: str,
    album_row: dict[str, Any] | None = None,
    scrape_meta: dict[str, Any] | None = None,
    existing_prov: dict[str, Any] | None = None,
) -> dict[str, str]:
    alb = album_row or {}
    meta = scrape_meta or {}
    prev = existing_prov or {}

    external_url = next(
        (
            str(v).strip()
            for v in (
                alb.get("external_url"),
                alb.get("url"),
                meta.get("external_url"),
                meta.get("url"),
                prev.get("external_url"),
            )
            if str(v or "").strip()
        ),
        "",
    )
    source = next(
        (
            str(v).strip()
            for v in (
                alb.get("source"),
                meta.get("source"),
                prev.get("source"),
            )
            if str(v or "").strip()
        ),
        "",
    )
    if not source:
        url_l = external_url.lower()
        if "pornpics.com" in url_l or shoot_key.startswith(("pornpics_", "atlas_inv_")):
            source = "pornpics"
        elif "nsfwalbum.com" in url_l or shoot_key.startswith("album_"):
            source = "nsfwalbum"

    external_gallery_id = next(
        (
            str(v).strip()
            for v in (
                alb.get("external_gallery_id"),
                alb.get("gallery_id"),
                meta.get("external_gallery_id"),
                meta.get("gallery_id"),
                prev.get("external_gallery_id"),
            )
            if v not in (None, "") and str(v).strip()
        ),
        "",
    )
    if not external_gallery_id and external_url:
        m = _PORNPICS_GALLERY_ID_RE.search(external_url) or _NSFWALBUM_ID_RE.search(external_url)
        if m:
            external_gallery_id = m.group(1)
    if not external_gallery_id and shoot_key:
        m = _SHOOT_KEY_ID_RE.search(shoot_key)
        if m:
            external_gallery_id = m.group(1)

    channel = next(
        (
            str(v).strip()
            for v in (
                alb.get("channel"),
                meta.get("channel"),
                prev.get("channel"),
            )
            if str(v or "").strip()
        ),
        "",
    )

    tags: list[str] = []
    seen_tags: set[str] = set()
    for raw_source in (
        alb.get("external_tags_json"),
        alb.get("external_tags"),
        meta.get("external_tags_json"),
        meta.get("external_tags"),
        meta.get("categories"),
        meta.get("tags"),
    ):
        for tag in _parse_tags_list(raw_source):
            token = _normalize_external_tag(tag)
            if token and token not in seen_tags:
                seen_tags.add(token)
                tags.append(token)
    if not tags:
        for tag in _parse_tags_list(prev.get("external_tags_json")):
            token = _normalize_external_tag(tag)
            if token and token not in seen_tags:
                seen_tags.add(token)
                tags.append(token)

    return {
        "source": source,
        "external_gallery_id": external_gallery_id,
        "external_url": external_url,
        "channel": channel,
        "external_tags_json": json.dumps(tags, ensure_ascii=False),
    }


def backfill_shoots_provenance(
    conn: sqlite3.Connection,
    ref_lib_root: Path | None = None,
) -> int:
    """Idempotently populate `shoots` external provenance columns without touching plate acts."""
    has_shoots = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='shoots'"
        ).fetchone()
        is not None
    )
    if not has_shoots:
        return 0
    scols = {str(r[1]) for r in conn.execute("PRAGMA table_info(shoots)").fetchall()}
    required = ("source", "external_gallery_id", "external_url", "channel", "external_tags_json")
    if not set(required).issubset(scols):
        return 0
    sel_local = "local_path" if "local_path" in scols else "'' AS local_path"
    rows = conn.execute(
        f"SELECT album_id, shoot_key, {sel_local}, source, external_gallery_id, "
        "external_url, channel, external_tags_json FROM shoots"
    ).fetchall()
    updated = 0
    for r in rows:
        shoot_key = str(r["shoot_key"] or "")
        meta = _load_shoot_scrape_meta(ref_lib_root, shoot_key, str(r["local_path"] or ""))
        prev = {
            "source": str(r["source"] or ""),
            "external_gallery_id": str(r["external_gallery_id"] or ""),
            "external_url": str(r["external_url"] or ""),
            "channel": str(r["channel"] or ""),
            "external_tags_json": str(r["external_tags_json"] or "[]"),
        }
        derived = _derive_shoot_provenance(
            shoot_key=shoot_key,
            scrape_meta=meta,
            existing_prov=prev,
        )
        if derived != prev:
            conn.execute(
                "UPDATE shoots SET source = ?, external_gallery_id = ?, "
                "external_url = ?, channel = ?, external_tags_json = ? "
                "WHERE album_id = ?",
                (
                    derived["source"],
                    derived["external_gallery_id"],
                    derived["external_url"],
                    derived["channel"],
                    derived["external_tags_json"],
                    r["album_id"],
                ),
            )
            updated += 1
    return updated


def _sync_shoots_tables(
    conn: sqlite3.Connection,
    shoots_db_path: Path,
    *,
    ref_lib_root: Path | None = None,
    existing_provenance: dict[str, dict[str, str]] | None = None,
) -> None:
    """Import ``nsfw_album`` + ``nsfw_plate`` rows into ``shoots`` + ``shoot_plates``."""
    sconn = sqlite3.connect(f"file:{shoots_db_path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        sconn.row_factory = sqlite3.Row
        pcols = {r[1] for r in sconn.execute("PRAGMA table_info(nsfw_plate)").fetchall()}
        acols = {r[1] for r in sconn.execute("PRAGMA table_info(nsfw_album)").fetchall()}
        if not pcols or not acols:
            return

        sel_ashoot = "shoot_key" if "shoot_key" in acols else ("'album_' || album_id AS shoot_key")
        opt_cols = [
            f"{c}" if c in acols else f"'' AS {c}"
            for c in (
                "url",
                "source",
                "external_gallery_id",
                "external_url",
                "channel",
                "external_tags_json",
            )
        ]
        prev_map = existing_provenance or {}
        for row in sconn.execute(
            f"""
            SELECT album_id, {sel_ashoot}, title, status, photo_count, plates_on_disk,
                   canonical_act_group, lanes_json, local_path, notes,
                   {', '.join(opt_cols)}
            FROM nsfw_album
            ORDER BY album_id
            """
        ).fetchall():
            shoot_key = str(row["shoot_key"] or f"album_{row['album_id']}")
            local_path = str(row["local_path"] or "")
            meta = _load_shoot_scrape_meta(ref_lib_root, shoot_key, local_path)
            prev = prev_map.get(shoot_key) or prev_map.get(f"album_id:{row['album_id']}") or {}
            prov = _derive_shoot_provenance(
                shoot_key=shoot_key,
                album_row=dict(row),
                scrape_meta=meta,
                existing_prov=prev,
            )
            conn.execute(
                """
                INSERT INTO shoots (
                    album_id, shoot_key, title, status, photo_count, plates_on_disk,
                    canonical_act_group, lanes_json, local_path, notes,
                    source, external_gallery_id, external_url, channel, external_tags_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["album_id"],
                    shoot_key,
                    str(row["title"] or ""),
                    str(row["status"] or "unknown"),
                    int(row["photo_count"] or 0),
                    int(row["plates_on_disk"] or 0),
                    str(row["canonical_act_group"] or ""),
                    str(row["lanes_json"] or "[]"),
                    local_path,
                    str(row["notes"] or ""),
                    prov["source"],
                    prov["external_gallery_id"],
                    prov["external_url"],
                    prov["channel"],
                    prov["external_tags_json"],
                ),
            )

        sel_pshoot = "p.shoot_key" if "shoot_key" in pcols else "'' AS shoot_key"
        sel_slug = "p.canonical_slug" if "canonical_slug" in pcols else "'' AS canonical_slug"
        sel_pose = "p.pose_file" if "pose_file" in pcols else "'' AS pose_file"
        sel_depth = "p.depth_file" if "depth_file" in pcols else "'' AS depth_file"
        sel_outline = "p.outline_file" if "outline_file" in pcols else "'' AS outline_file"
        for row in sconn.execute(
            f"""
            SELECT p.plate_id, p.album_id, {sel_pshoot}, {sel_slug}, p.filename, p.path,
                   {sel_pose}, {sel_depth}, {sel_outline}, p.sha256,
                   p.width, p.height, p.atlas_profile, p.catalog_file,
                   p.axes_json, p.tags_json, a.canonical_act_group
            FROM nsfw_plate p
            LEFT JOIN nsfw_album a ON a.album_id = p.album_id
            ORDER BY p.plate_id
            """
        ).fetchall():
            try:
                axes = json.loads(row["axes_json"] or "{}")
            except (TypeError, ValueError):
                axes = {}
            if not isinstance(axes, dict):
                axes = {}
            act_group = str(
                axes.get("act_group") or row["canonical_act_group"] or "body_only"
            ).strip()
            if act_group not in CANONICAL_ACTS:
                act_group = "body_only"
            shoot_key = str(row["shoot_key"] or f"album_{row['album_id']}").strip()
            slug = str(row["canonical_slug"] or "").strip()
            if not slug:
                stem = _clean_token(Path(str(row["filename"])).stem, "plate")
                slug = f"{act_group}__{_clean_token(shoot_key, 'shoot')}__{stem}"
            conn.execute(
                """
                INSERT INTO shoot_plates (
                    id, canonical_slug, album_id, shoot_key, act_group, visual_act,
                    plate_file, pose_file, depth_file, outline_file,
                    sha256, width, height, atlas_profile, catalog_file, axes_json, tags_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"shoot:{shoot_key}:{row['filename']}",
                    slug,
                    int(row["album_id"]),
                    shoot_key,
                    act_group,
                    str(axes.get("visual_act") or ""),
                    str(row["path"] or "").replace("\\", "/").lstrip("/"),
                    str(row["pose_file"] or ""),
                    str(row["depth_file"] or ""),
                    str(row["outline_file"] or ""),
                    str(row["sha256"] or ""),
                    int(row["width"] or 0),
                    int(row["height"] or 0),
                    str(row["atlas_profile"] or ""),
                    str(row["catalog_file"] or ""),
                    str(row["axes_json"] or "{}"),
                    str(row["tags_json"] or "[]"),
                ),
            )
    finally:
        sconn.close()


def _tag_lock_priority(row: dict[str, Any]) -> tuple[int, str]:
    status = str(row.get("review_status") or "").strip().lower()
    tier = str(row.get("confidence_tier") or "").strip().lower()
    if status == "locked":
        rank = 3
    elif tier == "locked_human":
        rank = 2
    elif status == "review_queue":
        rank = 1
    else:
        rank = 0
    return (rank, str(row.get("updated_at") or ""))


def backfill_plate_file_joins(
    conn: sqlite3.Connection,
    *,
    relocated_files: dict[str, tuple[str, str]] | None = None,
) -> dict[str, int]:
    """Enforce library-relative POSIX `plate_file` and backfill `plate_depth_tags.plate_id`."""
    reloc = {
        normalize_relative_posix(old_f): (normalize_relative_posix(new_f), str(new_id))
        for old_f, (new_f, new_id) in (relocated_files or {}).items()
        if normalize_relative_posix(old_f)
    }

    has_shoot_plates = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='shoot_plates'"
        ).fetchone()
        is not None
    )
    has_plates = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='plates'"
        ).fetchone()
        is not None
    )

    shoot_by_file: dict[str, tuple[str, str, str]] = {}
    shoot_by_id: dict[str, tuple[str, str]] = {}
    shoot_by_sha: dict[str, tuple[str, str]] = {}
    if has_shoot_plates:
        for r in conn.execute("SELECT id, plate_file, sha256 FROM shoot_plates").fetchall():
            pid = str(r["id"])
            pf = normalize_relative_posix(r["plate_file"])
            sha = str(r["sha256"] or "")
            if pf and pf != str(r["plate_file"] or ""):
                conn.execute(
                    "UPDATE shoot_plates SET plate_file = ? WHERE id = ?",
                    (pf, pid),
                )
            if pf:
                shoot_by_file[pf] = (pid, "shoot_plates", sha)
            shoot_by_id[pid] = (pf, sha)
            if sha and sha not in shoot_by_sha:
                shoot_by_sha[sha] = (pid, pf)

    plate_by_file: dict[str, tuple[str, str, str]] = {}
    plate_by_id: dict[str, tuple[str, str]] = {}
    plate_by_sha: dict[str, tuple[str, str]] = {}
    if has_plates:
        for r in conn.execute("SELECT id, plate_file, sha256 FROM plates").fetchall():
            pid = str(r["id"])
            pf = normalize_relative_posix(r["plate_file"])
            sha = str(r["sha256"] or "")
            if pf and pf != str(r["plate_file"] or ""):
                conn.execute("UPDATE plates SET plate_file = ? WHERE id = ?", (pf, pid))
            if pf:
                plate_by_file[pf] = (pid, "plates", sha)
            plate_by_id[pid] = (pf, sha)
            if sha and sha not in plate_by_sha:
                plate_by_sha[sha] = (pid, pf)

    def _resolve_target(
        norm_pf: str, source_table: str, row_id: str
    ) -> tuple[str, str, str, str] | None:
        eff_pf = reloc[norm_pf][0] if norm_pf in reloc else norm_pf
        if eff_pf:
            if source_table == "plates" and eff_pf in plate_by_file:
                tid, ttbl, tsha = plate_by_file[eff_pf]
                return tid, ttbl, eff_pf, tsha
            if eff_pf in shoot_by_file:
                tid, ttbl, tsha = shoot_by_file[eff_pf]
                return tid, ttbl, eff_pf, tsha
            if eff_pf in plate_by_file:
                tid, ttbl, tsha = plate_by_file[eff_pf]
                return tid, ttbl, eff_pf, tsha
            return None
        if row_id in shoot_by_id:
            pf, sha = shoot_by_id[row_id]
            if pf:
                return row_id, "shoot_plates", pf, sha
        if row_id in plate_by_id:
            pf, sha = plate_by_id[row_id]
            if pf:
                return row_id, "plates", pf, sha
        return None

    backfilled_depth_tags = 0
    has_depth_tags = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='plate_depth_tags'"
        ).fetchone()
        is not None
    )
    if has_depth_tags:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_depth_tags_plate_file "
            "ON plate_depth_tags(plate_file)"
        )
        raw_rows = [
            dict(r) for r in conn.execute("SELECT * FROM plate_depth_tags").fetchall()
        ]
        rows_by_id: dict[str, dict[str, Any]] = {str(r["plate_id"]): r for r in raw_rows}
        for row in raw_rows:
            old_id = str(row["plate_id"])
            if old_id not in rows_by_id:
                continue
            raw_pf = str(row.get("plate_file") or "")
            norm_pf = normalize_relative_posix(raw_pf)
            cur_tbl = str(row.get("source_table") or "")
            cur_sha = str(row.get("sha256") or "")
            target = _resolve_target(norm_pf, cur_tbl, old_id)
            if target is None:
                if norm_pf != raw_pf:
                    conn.execute(
                        "UPDATE plate_depth_tags SET plate_file = ? WHERE plate_id = ?",
                        (norm_pf, old_id),
                    )
                    row["plate_file"] = norm_pf
                    backfilled_depth_tags += 1
                continue

            target_id, target_tbl, target_pf, target_sha = target
            eff_sha = cur_sha or target_sha
            if (
                target_id == old_id
                and cur_tbl == target_tbl
                and raw_pf == target_pf
                and cur_sha == eff_sha
            ):
                continue

            if target_id == old_id:
                conn.execute(
                    "UPDATE plate_depth_tags "
                    "SET source_table = ?, plate_file = ?, sha256 = ? "
                    "WHERE plate_id = ?",
                    (target_tbl, target_pf, eff_sha, old_id),
                )
                row.update(
                    {"source_table": target_tbl, "plate_file": target_pf, "sha256": eff_sha}
                )
                backfilled_depth_tags += 1
            elif target_id not in rows_by_id:
                conn.execute(
                    "UPDATE plate_depth_tags "
                    "SET plate_id = ?, source_table = ?, plate_file = ?, sha256 = ? "
                    "WHERE plate_id = ?",
                    (target_id, target_tbl, target_pf, eff_sha, old_id),
                )
                rows_by_id.pop(old_id, None)
                row.update(
                    {
                        "plate_id": target_id,
                        "source_table": target_tbl,
                        "plate_file": target_pf,
                        "sha256": eff_sha,
                    }
                )
                rows_by_id[target_id] = row
                backfilled_depth_tags += 1
            else:
                other = rows_by_id[target_id]
                if _tag_lock_priority(row) > _tag_lock_priority(other):
                    conn.execute(
                        "DELETE FROM plate_depth_tags WHERE plate_id = ?",
                        (target_id,),
                    )
                    conn.execute(
                        "UPDATE plate_depth_tags "
                        "SET plate_id = ?, source_table = ?, plate_file = ?, sha256 = ? "
                        "WHERE plate_id = ?",
                        (target_id, target_tbl, target_pf, eff_sha, old_id),
                    )
                    rows_by_id.pop(old_id, None)
                    row.update(
                        {
                            "plate_id": target_id,
                            "source_table": target_tbl,
                            "plate_file": target_pf,
                            "sha256": eff_sha,
                        }
                    )
                    rows_by_id[target_id] = row
                else:
                    conn.execute(
                        "DELETE FROM plate_depth_tags WHERE plate_id = ?",
                        (old_id,),
                    )
                    rows_by_id.pop(old_id, None)
                    other_sha = str(other.get("sha256") or "") or target_sha
                    if (
                        str(other.get("source_table") or "") != target_tbl
                        or str(other.get("plate_file") or "") != target_pf
                        or str(other.get("sha256") or "") != other_sha
                    ):
                        conn.execute(
                            "UPDATE plate_depth_tags "
                            "SET source_table = ?, plate_file = ?, sha256 = ? "
                            "WHERE plate_id = ?",
                            (target_tbl, target_pf, other_sha, target_id),
                        )
                        other.update(
                            {
                                "source_table": target_tbl,
                                "plate_file": target_pf,
                                "sha256": other_sha,
                            }
                        )
                backfilled_depth_tags += 1

    backfilled_audit_rows = 0
    has_audit = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='plate_metadata_audit'"
        ).fetchone()
        is not None
    )
    if has_audit:
        audit_cols = {
            str(r[1]) for r in conn.execute("PRAGMA table_info(plate_metadata_audit)").fetchall()
        }
        if "plate_file" not in audit_cols:
            conn.execute(
                "ALTER TABLE plate_metadata_audit ADD COLUMN plate_file TEXT NOT NULL DEFAULT ''"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_meta_audit_plate_file "
            "ON plate_metadata_audit(plate_file)"
        )
        audit_rows = [
            dict(r) for r in conn.execute("SELECT * FROM plate_metadata_audit").fetchall()
        ]
        audit_ids = {str(r["plate_id"]) for r in audit_rows}
        for row in audit_rows:
            old_id = str(row["plate_id"])
            raw_pf = str(row.get("plate_file") or "")
            norm_pf = normalize_relative_posix(raw_pf)
            sha = str(row.get("sha256") or "")
            src_tbl = str(row.get("source_table") or "")
            target = _resolve_target(norm_pf, src_tbl, old_id)
            if target is None and not norm_pf and sha:
                if sha in shoot_by_sha:
                    sid, spf = shoot_by_sha[sha]
                    if spf:
                        target = (sid, "shoot_plates", spf, sha)
                elif sha in plate_by_sha:
                    pid, ppf = plate_by_sha[sha]
                    if ppf:
                        target = (pid, "plates", ppf, sha)
            if target is None:
                if norm_pf != raw_pf:
                    conn.execute(
                        "UPDATE plate_metadata_audit SET plate_file = ? WHERE plate_id = ?",
                        (norm_pf, old_id),
                    )
                    backfilled_audit_rows += 1
                continue
            target_id, target_tbl, target_pf, _tsha = target
            if target_id == old_id and src_tbl == target_tbl and raw_pf == target_pf:
                continue
            if target_id != old_id and target_id not in audit_ids:
                conn.execute(
                    "UPDATE plate_metadata_audit "
                    "SET plate_id = ?, source_table = ?, plate_file = ? WHERE plate_id = ?",
                    (target_id, target_tbl, target_pf, old_id),
                )
                audit_ids.discard(old_id)
                audit_ids.add(target_id)
                backfilled_audit_rows += 1
            elif raw_pf != target_pf or src_tbl != target_tbl:
                conn.execute(
                    "UPDATE plate_metadata_audit "
                    "SET source_table = ?, plate_file = ? WHERE plate_id = ?",
                    (target_tbl, target_pf, old_id),
                )
                backfilled_audit_rows += 1

    return {
        "backfilled_depth_tags": backfilled_depth_tags,
        "backfilled_audit_rows": backfilled_audit_rows,
    }


def write_reference_library_db(
    root: Path,
    items: list[dict[str, Any]],
    blueprint: dict[str, Any],
    *,
    shoots_db_path: Path | None = None,
    relocated_files: dict[str, tuple[str, str]] | None = None,
    stats_out: dict[str, int] | None = None,
) -> Path:
    """Update ``reference_library.db`` in place via WAL without touching human-review tables."""
    db_path = root / "reference_library.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    target_min = int(blueprint.get("target_min") or 3)
    target_max = int(blueprint.get("target_max") or 5)
    eff_shoots_db = shoots_db_path
    if eff_shoots_db is None and root.resolve() == default_ref_lib_root().resolve():
        cand_shoots = default_shoots_db()
        if cand_shoots.is_file():
            eff_shoots_db = cand_shoots

    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS act_groups (
                act_group TEXT PRIMARY KEY,
                target_min INTEGER NOT NULL,
                target_max INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS plates (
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
                prompt_fragment TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (act_group) REFERENCES act_groups(act_group)
            );
            CREATE TABLE IF NOT EXISTS plate_tags (
                plate_id TEXT NOT NULL,
                tag TEXT NOT NULL,
                PRIMARY KEY (plate_id, tag),
                FOREIGN KEY (plate_id) REFERENCES plates(id)
            );
            CREATE TABLE IF NOT EXISTS shoots (
                album_id INTEGER PRIMARY KEY,
                shoot_key TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'unknown',
                photo_count INTEGER NOT NULL DEFAULT 0,
                plates_on_disk INTEGER NOT NULL DEFAULT 0,
                canonical_act_group TEXT NOT NULL DEFAULT '',
                lanes_json TEXT NOT NULL DEFAULT '[]',
                local_path TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                external_gallery_id TEXT NOT NULL DEFAULT '',
                external_url TEXT NOT NULL DEFAULT '',
                channel TEXT NOT NULL DEFAULT '',
                external_tags_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS shoot_plates (
                id TEXT PRIMARY KEY,
                canonical_slug TEXT NOT NULL,
                album_id INTEGER NOT NULL,
                shoot_key TEXT NOT NULL,
                act_group TEXT NOT NULL,
                visual_act TEXT NOT NULL DEFAULT '',
                plate_file TEXT NOT NULL UNIQUE,
                pose_file TEXT NOT NULL DEFAULT '',
                depth_file TEXT NOT NULL DEFAULT '',
                outline_file TEXT NOT NULL DEFAULT '',
                sha256 TEXT NOT NULL,
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                atlas_profile TEXT NOT NULL DEFAULT '',
                catalog_file TEXT NOT NULL DEFAULT '',
                axes_json TEXT NOT NULL DEFAULT '{}',
                tags_json TEXT NOT NULL DEFAULT '[]',
                FOREIGN KEY (album_id) REFERENCES shoots(album_id)
            );
            CREATE VIEW IF NOT EXISTS all_media AS
            SELECT 'catalog' AS source, id, canonical_slug, act_group, visual_act,
                   plate_file, pose_file, depth_file, outline_file, sha256, source_profile
            FROM plates
            UNION ALL
            SELECT 'shoot' AS source, id, canonical_slug, act_group, visual_act,
                   plate_file, pose_file, depth_file, outline_file, sha256,
                   atlas_profile AS source_profile
            FROM shoot_plates;
            CREATE INDEX IF NOT EXISTS idx_plates_act_framing ON plates(act_group, framing);
            CREATE INDEX IF NOT EXISTS idx_plates_visual_act ON plates(visual_act);
            CREATE INDEX IF NOT EXISTS idx_plates_sha256 ON plates(sha256);
            CREATE INDEX IF NOT EXISTS idx_plates_plate_file ON plates(plate_file);
            CREATE INDEX IF NOT EXISTS idx_shoot_plates_act ON shoot_plates(act_group);
            CREATE INDEX IF NOT EXISTS idx_shoot_plates_key ON shoot_plates(shoot_key);
            CREATE INDEX IF NOT EXISTS idx_shoot_plates_sha ON shoot_plates(sha256);
            """
        )
        ReferenceLibrary(ref_lib_root=root, db_path=db_path).ensure_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM plate_tags")
        conn.execute("DELETE FROM plates")
        syncing_shoots = eff_shoots_db is not None and eff_shoots_db.is_file()
        existing_provenance: dict[str, dict[str, str]] = {}
        if syncing_shoots:
            for srow in conn.execute(
                "SELECT album_id, shoot_key, source, external_gallery_id, "
                "external_url, channel, external_tags_json FROM shoots"
            ).fetchall():
                prov_entry = {
                    "source": str(srow["source"] or ""),
                    "external_gallery_id": str(srow["external_gallery_id"] or ""),
                    "external_url": str(srow["external_url"] or ""),
                    "channel": str(srow["channel"] or ""),
                    "external_tags_json": str(srow["external_tags_json"] or "[]"),
                }
                if srow["shoot_key"]:
                    existing_provenance[str(srow["shoot_key"])] = prov_entry
                existing_provenance[f"album_id:{srow['album_id']}"] = prov_entry
            conn.execute("DELETE FROM shoot_plates")
            conn.execute("DELETE FROM shoots")
        conn.execute("DELETE FROM act_groups")

        for act_group in CANONICAL_ACTS:
            conn.execute(
                "INSERT INTO act_groups (act_group, target_min, target_max) VALUES (?, ?, ?)",
                (act_group, target_min, target_max),
            )

        for item in items:
            axes = item.get("axes") if isinstance(item.get("axes"), dict) else {}
            conn.execute(
                """
                INSERT INTO plates (
                    id, canonical_slug, act_group, visual_act, body_view,
                    framing, expression, setting, styling,
                    plate_file, pose_file, depth_file, outline_file,
                    sha256, source_profile, prompt_fragment
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item["id"],
                    item["canonical_slug"],
                    item["act"],
                    str(axes.get("visual_act") or ""),
                    str(axes.get("body_view") or ""),
                    str(axes.get("framing") or ""),
                    str(axes.get("expression") or ""),
                    str(axes.get("setting") or ""),
                    str(axes.get("styling") or ""),
                    normalize_relative_posix(item["file"]),
                    str(item.get("pose_file") or ""),
                    str(item.get("depth_file") or ""),
                    str(item.get("outline_file") or ""),
                    item["sha256"],
                    str(item.get("source_profile") or item.get("profile") or ""),
                    str(item.get("prompt_fragment") or ""),
                ),
            )
            for tag in item.get("tags") or []:
                clean_tag = str(tag).strip()
                if clean_tag:
                    conn.execute(
                        "INSERT OR IGNORE INTO plate_tags (plate_id, tag) VALUES (?, ?)",
                        (item["id"], clean_tag),
                    )

        if syncing_shoots:
            _sync_shoots_tables(
                conn,
                eff_shoots_db,
                ref_lib_root=root,
                existing_provenance=existing_provenance,
            )
        else:
            backfill_shoots_provenance(conn, root)

        backfill_stats = backfill_plate_file_joins(
            conn, relocated_files=relocated_files
        )
        if stats_out is not None:
            stats_out.update(backfill_stats)

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return db_path


def _move_file_safe(src: Path, dst: Path) -> bool:
    if src.resolve() == dst.resolve():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return True


def organize_reference_library(
    root: Path,
    *,
    apply: bool = False,
    shoots_db_path: Path | None = None,
) -> dict[str, Any]:
    """Preview or apply character-agnostic reorganization + outline extraction + DB build."""
    base = Path(root).resolve()
    plans, existing_index, blueprint = build_reorganize_plan(base)

    moved_plates = 0
    moved_pose = 0
    moved_depth = 0
    generated_outlines = 0
    db_stats: dict[str, int] = {"backfilled_depth_tags": 0, "backfilled_audit_rows": 0}

    if apply:
        relocated_files: dict[str, tuple[str, str]] = {}
        for plan in plans:
            src_rel = normalize_relative_posix(plan.src_plate.relative_to(base).as_posix())
            dst_rel = normalize_relative_posix(plan.updated_entry["file"])
            if src_rel and dst_rel and src_rel != dst_rel:
                relocated_files[src_rel] = (dst_rel, plan.canonical_slug)
            if _move_file_safe(plan.src_plate, plan.dst_plate):
                moved_plates += 1
            if plan.txt_file_src is not None:
                _move_file_safe(plan.txt_file_src, plan.txt_file_dst)
            if plan.meta_file_src is not None:
                _move_file_safe(plan.meta_file_src, plan.meta_file_dst)
            if plan.meta_file_dst.is_file():
                try:
                    meta_payload = json.loads(plan.meta_file_dst.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    meta_payload = {}
                if isinstance(meta_payload, dict):
                    meta_payload["id"] = plan.canonical_slug
                    meta_payload["canonical_slug"] = plan.canonical_slug
                    meta_payload["act"] = plan.act_group
                    meta_payload["category"] = f"acts/{plan.act_group}"
                    if plan.updated_entry.get("source_profile"):
                        meta_payload["source_profile"] = plan.updated_entry["source_profile"]
                    _atomic_write_json(plan.meta_file_dst, meta_payload)

            if plan.src_pose is not None and _move_file_safe(plan.src_pose, plan.dst_pose):
                moved_pose += 1
            if plan.src_depth is not None and _move_file_safe(plan.src_depth, plan.dst_depth):
                moved_depth += 1

            if not plan.dst_outline.is_file():
                plan.dst_outline.parent.mkdir(parents=True, exist_ok=True)
                with Image.open(plan.dst_plate) as opened:
                    outline_img = generate_outline_image(opened.convert("RGB"))
                fd, tmp_png = tempfile.mkstemp(
                    dir=plan.dst_outline.parent, prefix=".tmp_outline_", suffix=".png"
                )
                tmp_png_path = Path(tmp_png)
                try:
                    with os.fdopen(fd, "wb") as handle:
                        outline_img.save(handle, format="PNG")
                    os.replace(tmp_png_path, plan.dst_outline)
                except Exception:
                    tmp_png_path.unlink(missing_ok=True)
                    raise
                generated_outlines += 1

        new_items = [p.updated_entry for p in plans]
        new_index = {
            "schema_version": str(existing_index.get("schema_version") or "1.0.0"),
            "items": new_items,
            "rejected": (
                existing_index.get("rejected")
                if isinstance(existing_index.get("rejected"), list)
                else []
            ),
        }
        _atomic_write_json(base / "index.json", new_index)
        db_path = write_reference_library_db(
            base,
            new_items,
            blueprint,
            shoots_db_path=shoots_db_path,
            relocated_files=relocated_files,
            stats_out=db_stats,
        )
    else:
        db_path = base / "reference_library.db"
        for plan in plans:
            if plan.src_plate.resolve() != plan.dst_plate.resolve():
                moved_plates += 1
            if plan.src_pose is not None and plan.src_pose.resolve() != plan.dst_pose.resolve():
                moved_pose += 1
            if plan.src_depth is not None and plan.src_depth.resolve() != plan.dst_depth.resolve():
                moved_depth += 1
            if not plan.dst_outline.is_file():
                generated_outlines += 1

    return {
        "mode": "apply" if apply else "dry_run",
        "root": str(base),
        "total_items": len(plans),
        "moved_plates": moved_plates,
        "moved_pose": moved_pose,
        "moved_depth": moved_depth,
        "generated_outlines": generated_outlines,
        "backfilled_depth_tags": db_stats["backfilled_depth_tags"],
        "backfilled_audit_rows": db_stats["backfilled_audit_rows"],
        "db_path": str(db_path),
        "sample": [
            {
                "old_id": p.old_id,
                "canonical_slug": p.canonical_slug,
                "act": p.act_group,
                "depth_file": p.updated_entry.get("depth_file", ""),
                "outline_file": p.updated_entry.get("outline_file", ""),
            }
            for p in plans[:5]
        ],
    }


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `ref-studio organize`."""
    parser = argparse.ArgumentParser(
        prog="ref-studio organize",
        description=(
            "Reorganize reference-library plates/maps by canonical act "
            "and build reference_library.db."
        ),
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Reference library root (defaults to REFERENCE_LIBRARY_ROOT).",
    )
    parser.add_argument(
        "--shoots-db",
        type=Path,
        default=None,
        help="Optional reference_shoots.db path to sync into shoots/shoot_plates.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Execute file moves, outline generation, and DB creation.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without modifying files (default).",
    )
    args = parser.parse_args(argv)

    root = args.root if args.root is not None else default_ref_lib_root()
    summary = organize_reference_library(
        root,
        apply=bool(args.apply and not args.dry_run),
        shoots_db_path=args.shoots_db,
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0
