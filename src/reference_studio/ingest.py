"""Register on-disk shoot plates into reference_library.db.

Retired ``reference_shoots.db`` is not written. Fresh downloads stay HOLD.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from PIL import Image

from .library import default_ref_lib_root
from .path_guard import is_path_under, validate_relative_path

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
WRITTEN_BY = "reference_studio.ingest"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ingest_shoot_directory(
    *,
    ref_lib: Path | None = None,
    library_db: Path | None = None,
    shoot_key: str,
    atlas_profile: str = "",
) -> dict[str, Any]:
    """Upsert one on-disk shoot into ``shoots`` + ``shoot_plates``."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", shoot_key):
        raise ValueError(f"Invalid shoot key: {shoot_key!r}")
    ref_lib = (Path(ref_lib) if ref_lib is not None else default_ref_lib_root()).resolve()
    library_db = Path(library_db) if library_db is not None else ref_lib / "reference_library.db"
    library_db = library_db.resolve()
    if library_db.name.casefold() == "reference_shoots.db":
        raise ValueError("Cannot ingest into the retired reference_shoots.db")
    if not library_db.is_file():
        raise FileNotFoundError(f"Reference Library database does not exist: {library_db}")
    shoot_rel = f"shoots/{shoot_key}"
    shoot_dir, _rel = validate_relative_path(shoot_rel, ref_lib)
    if shoot_dir != ref_lib / "shoots" / shoot_key or not shoot_dir.is_dir():
        raise ValueError(f"Expected an on-disk shoot directory: {shoot_rel}")
    plates_dir = shoot_dir / "plates"
    if not plates_dir.is_dir():
        plates_dir = shoot_dir
    meta: dict[str, Any] = {}
    meta_path = shoot_dir / "scrape_meta.json"
    if meta_path.is_file():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                meta = loaded
        except (OSError, json.JSONDecodeError):
            meta = {}

    plate_paths = sorted(
        p for p in plates_dir.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    )
    if any(not is_path_under(plate, shoot_dir) for plate in plate_paths):
        raise ValueError(f"A plate path escapes the shoot directory: {shoot_rel}")
    conn = sqlite3.connect(str(library_db))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        with conn:
            album_id = int(meta.get("gallery_id") or 0) or 0
            existing = conn.execute(
                "SELECT album_id FROM shoots WHERE shoot_key = ?",
                (shoot_key,),
            ).fetchone()
            if existing is not None:
                album_id = int(existing[0])
                conn.execute(
                    """
                    UPDATE shoots
                    SET title = ?, photo_count = ?, plates_on_disk = ?,
                        local_path = ?, source = ?, external_gallery_id = ?,
                        external_url = ?, channel = ?, external_tags_json = ?
                    WHERE shoot_key = ?
                    """,
                    (
                        str(meta.get("title") or shoot_key),
                        len(plate_paths),
                        len(plate_paths),
                        shoot_rel,
                        str(meta.get("source") or "pornpics"),
                        str(meta.get("gallery_id") or ""),
                        str(meta.get("url") or meta.get("external_url") or ""),
                        str(meta.get("channel") or ""),
                        json.dumps(meta.get("external_tags") or [], ensure_ascii=False),
                        shoot_key,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO shoots(
                        album_id, shoot_key, title, status, photo_count, plates_on_disk,
                        canonical_act_group, lanes_json, local_path, notes,
                        source, external_gallery_id, external_url, channel, external_tags_json
                    ) VALUES (?, ?, ?, 'ingested', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        album_id,
                        shoot_key,
                        str(meta.get("title") or shoot_key),
                        len(plate_paths),
                        len(plate_paths),
                        str(meta.get("canonical_act_group") or ""),
                        json.dumps(meta.get("lanes") or [], ensure_ascii=False),
                        shoot_rel,
                        str(meta.get("notes") or ""),
                        str(meta.get("source") or "pornpics"),
                        str(meta.get("gallery_id") or ""),
                        str(meta.get("url") or meta.get("external_url") or ""),
                        str(meta.get("channel") or ""),
                        json.dumps(meta.get("external_tags") or [], ensure_ascii=False),
                    ),
                )
            written = 0
            for plate in plate_paths:
                rel = plate.relative_to(ref_lib).as_posix()
                digest = _sha256_file(plate)
                with Image.open(plate) as image:
                    width, height = image.size
                plate_id = f"shoot:{shoot_key}:{plate.name}"
                prior = conn.execute(
                    "SELECT sha256 FROM shoot_plates WHERE id = ?", (plate_id,)
                ).fetchone()
                if prior and prior[0] and prior[0].lower() != digest:
                    raise ValueError(f"Existing plate has different bytes: {rel}")
                conn.execute(
                    """
                    INSERT INTO shoot_plates(
                        id, canonical_slug, album_id, shoot_key, act_group, visual_act,
                        plate_file, pose_file, depth_file, outline_file, sha256,
                        width, height, atlas_profile, catalog_file, axes_json, tags_json
                    ) VALUES (?, ?, ?, ?, '', '', ?, '', '', '', ?, ?, ?, ?, '', '{}', '[]')
                    ON CONFLICT(id) DO UPDATE SET
                        plate_file=excluded.plate_file,
                        sha256=excluded.sha256,
                        width=excluded.width,
                        height=excluded.height
                    """,
                    (
                        plate_id,
                        f"{shoot_key}__{plate.stem}",
                        album_id,
                        shoot_key,
                        rel,
                        digest,
                        int(width),
                        int(height),
                        atlas_profile,
                    ),
                )
                written += 1
    finally:
        conn.close()
    return {
        "shoot_key": shoot_key,
        "plates": written,
        "written_by": WRITTEN_BY,
        "library_db": str(library_db),
        "source_evidence": shoot_rel,
        "confidence_tier": "verified_cpu",
        "supersedes_id": None,
    }


def cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shoot_key")
    parser.add_argument("--ref-lib", type=Path, required=True)
    parser.add_argument("--library-db", type=Path, required=True)
    parser.add_argument("--atlas-profile", default="")
    args = parser.parse_args(argv)
    try:
        result = ingest_shoot_directory(
            ref_lib=args.ref_lib,
            library_db=args.library_db,
            shoot_key=args.shoot_key,
            atlas_profile=args.atlas_profile,
        )
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result))
    return 0
